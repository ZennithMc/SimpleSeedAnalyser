"""world3d_models.py — (21/11) block models of the 3D view, from the user's Minecraft jar (blockstates + models +
textures), baked into quads, and the texture array.

    bm = BlockModels(assets)                   # mc_assets.Assets
    q = bm.quads(state_id, x, y, z)            # [(4 corners (x,y,z in blocks), 4 uvs, layer, tint kind, cullface, normal)]
    bm.texture_array()                         # uint8 [layers, 16, 16, 4] (RGBA), built from the layers in use

Full cubes are recognised (bm.cube(state_id) → per face (layer, tint, rotation) or None) for the fast mesher.
Tint kinds: 0 none, 1 grass, 2 foliage, 3 water, 4 fixed colour (bm.fixed[state]), 5 dry foliage.
"""
import math
import threading
import time

import numpy as np

from blocks3d import PALETTE as P

FACES = ("down", "up", "north", "south", "west", "east")
F_DOWN, F_UP, F_NORTH, F_SOUTH, F_WEST, F_EAST = range(6)
NORMALS = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))

GRASS_TINT = {"grass_block", "short_grass", "tall_grass", "fern", "large_fern", "sugar_cane", "bush",
              "potted_fern", "grass"}
FOLIAGE_TINT = {"oak_leaves", "jungle_leaves", "acacia_leaves", "dark_oak_leaves", "mangrove_leaves", "vine"}
FIXED_TINT = {"birch_leaves": 0x80A755, "spruce_leaves": 0x619961, "lily_pad": 0x208030,
              "melon_stem": 0x60C030, "pumpkin_stem": 0x60C030, "attached_melon_stem": 0xE0C71C,
              "attached_pumpkin_stem": 0xE0C71C}
DRY_TINT = {"leaf_litter"}


def _corners(face, x1, y1, z1, x2, y2, z2):
    """The 4 corners (TL, TR, BR, BL seen from outside) of a face of the box."""
    if face == F_UP:
        return [(x1, y2, z1), (x2, y2, z1), (x2, y2, z2), (x1, y2, z2)]
    if face == F_DOWN:
        return [(x1, y1, z2), (x2, y1, z2), (x2, y1, z1), (x1, y1, z1)]
    if face == F_NORTH:
        return [(x2, y2, z1), (x1, y2, z1), (x1, y1, z1), (x2, y1, z1)]
    if face == F_SOUTH:
        return [(x1, y2, z2), (x2, y2, z2), (x2, y1, z2), (x1, y1, z2)]
    if face == F_WEST:
        return [(x1, y2, z1), (x1, y2, z2), (x1, y1, z2), (x1, y1, z1)]
    return [(x2, y2, z2), (x2, y2, z1), (x2, y1, z1), (x2, y1, z2)]


def _default_uv(face, x1, y1, z1, x2, y2, z2):
    if face == F_DOWN:
        return [x1, 16 - z2, x2, 16 - z1]
    if face == F_UP:
        return [x1, z1, x2, z2]
    if face == F_NORTH:
        return [16 - x2, 16 - y2, 16 - x1, 16 - y1]
    if face == F_SOUTH:
        return [x1, 16 - y2, x2, 16 - y1]
    if face == F_WEST:
        return [z1, 16 - y2, z2, 16 - y1]
    return [16 - z2, 16 - y2, 16 - z1, 16 - y1]


def _rot_point(p, axis, ang, origin, rescale):
    a = math.radians(ang)
    c, s = math.cos(a), math.sin(a)
    x, y, z = p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]
    if axis == "x":
        y, z = y * c - z * s, y * s + z * c
        if rescale:
            k = 1.0 / c
            y, z = y * k, z * k
    elif axis == "y":
        x, z = x * c + z * s, -x * s + z * c
        if rescale:
            k = 1.0 / c
            x, z = x * k, z * k
    else:
        x, y = x * c - y * s, x * s + y * c
        if rescale:
            k = 1.0 / c
            x, y = x * k, y * k
    return (x + origin[0], y + origin[1], z + origin[2])


def _rot_x90(p):          # model x rotation 90° (top → north)
    return (p[0], p[2], 16 - p[1])


def _rot_y90(p):          # model y rotation 90° (north → east), seen from above clockwise
    return (16 - p[2], p[1], p[0])


_DIR_X90 = {F_UP: F_NORTH, F_NORTH: F_DOWN, F_DOWN: F_SOUTH, F_SOUTH: F_UP, F_WEST: F_WEST, F_EAST: F_EAST}
_DIR_Y90 = {F_NORTH: F_EAST, F_EAST: F_SOUTH, F_SOUTH: F_WEST, F_WEST: F_NORTH, F_UP: F_UP, F_DOWN: F_DOWN}


def _cond_ok(props, when):
    if "OR" in when:
        return any(_cond_ok(props, w) for w in when["OR"])
    if "AND" in when:
        return all(_cond_ok(props, w) for w in when["AND"])
    for k, v in when.items():
        vals = str(v).lower().split("|")
        if props.get(k) not in vals:
            return False
    return True


def _variant_ok(props, key):
    if key in ("", "normal"):
        return True
    for kv in key.split(","):
        k, _, v = kv.partition("=")
        if props.get(k) != v:
            return False
    return True


class BlockModels:
    def __init__(self, assets, load_images=True):
        self.a = assets
        self.load_images = load_images      # False: worker processes (layer ids only, the main process loads them)
        self.refs = []                      # texture ref per layer
        self.lock = threading.RLock()
        self.layers = {}            # texture ref → layer
        self.images = []            # RGBA uint8 16x16x4 per layer
        self.anim = {}              # layer → frame count (animated strips: water, lava…)
        self._quads = {}            # (state, variant index) → quads
        self._cube = {}
        self._variants = {}
        self.missing = set()
        self.n_read, self.t_read = 0, 0.0   # (06/12) textures read from the jar and the time it took (3D view report)
        self.layer("block/stone")

    # textures
    def layer(self, ref):
        ref = ref.replace("minecraft:", "")
        i = self.layers.get(ref)
        if i is not None:
            return i
        with self.lock:
            i = self.layers.get(ref)
            if i is not None:
                return i
            if not self.load_images:
                i = len(self.refs)
                self.refs.append(ref)
                self.layers[ref] = i
                return i
            t0 = time.perf_counter()
            img = self.a.texture(ref)
            arr = np.zeros((16, 16, 4), np.uint8)
            arr[..., 0] = 255
            arr[..., 2] = 255
            arr[..., 3] = 255
            if img is not None:
                from PySide6.QtGui import QImage
                from PySide6.QtCore import Qt
                if img.width() != 16:
                    img = img.scaled(16, 16, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
                img = img.convertToFormat(QImage.Format.Format_RGBA8888)
                b = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(16, img.bytesPerLine() // 4, 4)
                arr = b[:, :16, :].copy()
            else:
                self.missing.add("texture:" + ref)
            self.n_read += 1
            self.t_read += time.perf_counter() - t0
            i = len(self.images)
            self.images.append(arr)
            self.refs.append(ref)
            self.layers[ref] = i
            return i

    def avg_layer(self, i):
        """(04/12) a layer of one colour, texture i's average (its opaque texels; opaque unless mostly transparent, as an
        overlay): the far terrain's cells of 2+ blocks and the horizon use it — like Distant Horizons, no texture
        stretched over 4 or 8 blocks (any pipeline: SSA's shaders or a shader pack's atlas)."""
        m = self.__dict__.setdefault("_avg", {})
        j = m.get(i)
        if j is not None:
            return j
        with self.lock:
            j = m.get(i)
            if j is not None:
                return j
            if not self.load_images or not 0 <= i < len(self.images):
                return i
            a = self.images[i].astype(np.float32)
            al = a[..., 3:4] / 255.0
            rgb = (a[..., :3] * al).sum((0, 1)) / max(float(al.sum()), 1e-4)
            ma = float(al.mean())
            arr = np.empty((16, 16, 4), np.uint8)
            arr[..., :3] = np.clip(rgb + 0.5, 0, 255).astype(np.uint8)
            arr[..., 3] = 255 if ma > 0.5 else int(ma * 255.0 + 0.5)
            ref = "ssa_avg:" + self.refs[i]
            j = len(self.images)
            self.images.append(arr)
            self.refs.append(ref)
            self.layers[ref] = j
            m[i] = j
        return j

    def texture_array(self):
        with self.lock:
            return np.stack(self.images) if self.images else np.zeros((1, 16, 16, 4), np.uint8)

    # blockstates → [(model ref, x, y, uvlock, weight)] lists
    def _models_for(self, s):
        name = P.block[s].replace("minecraft:", "")
        props = P.props[s]
        bs = self.a.json(f"assets/minecraft/blockstates/{name}.json")
        if bs is None:
            self.missing.add("blockstate:" + name)
            return []
        out = []
        if "variants" in bs:
            for key, v in bs["variants"].items():
                if _variant_ok(props, key):
                    out.append(v if isinstance(v, list) else [v])
                    break
        else:
            for part in bs.get("multipart", []):
                if "when" not in part or _cond_ok(props, part["when"]):
                    a = part["apply"]
                    out.append(a if isinstance(a, list) else [a])
        return out

    def quads(self, s, x=0, y=0, z=0):
        """The quads of a state at a block position (weighted variants picked by position)."""
        groups = self._variants.get(s)
        if groups is None:
            groups = self._models_for(s)
            self._variants[s] = groups
        out = []
        for gi, g in enumerate(groups):
            if len(g) == 1:
                k = 0
            else:
                h = (x * 3129871) ^ (z * 116129781) ^ y
                h = (h * h * 42317861 + h * 11) & 0xFFFFFFFF
                tot = sum(int(m.get("weight", 1)) for m in g)
                r = (h >> 16) % tot
                k = 0
                for i, m in enumerate(g):
                    r -= int(m.get("weight", 1))
                    if r < 0:
                        k = i
                        break
            key = (s, gi, k)
            q = self._quads.get(key)
            if q is None:
                q = self._bake(s, g[k])
                self._quads[key] = q
            out += q
        return out

    def _bake(self, s, v):
        m = self.a._model(v.get("model", "block/stone").replace("minecraft:", ""))
        els = m.get("elements") or []
        tex = m.get("textures", {})
        rx, ry = int(v.get("x", 0)) // 90 % 4, int(v.get("y", 0)) // 90 % 4
        name = P.block[s].replace("minecraft:", "")
        if name in GRASS_TINT:
            tk = 1
        elif name in FOLIAGE_TINT:
            tk = 2
        elif name in FIXED_TINT:
            tk = 4
        elif name in DRY_TINT:
            tk = 5
        elif name in ("water", "bubble_column"):
            tk = 3
        else:
            tk = 0
        out = []
        for el in els:
            x1, y1, z1 = el["from"]
            x2, y2, z2 = el["to"]
            rot = el.get("rotation")
            for fname, f in (el.get("faces") or {}).items():
                fi = FACES.index(fname)
                ref = Assets_resolve(tex, f.get("texture"))
                if ref is None:
                    continue
                layer = self.layer(ref)
                uv = f.get("uv") or _default_uv(fi, x1, y1, z1, x2, y2, z2)
                u1, v1, u2, v2 = uv
                uvs = [(u1, v1), (u2, v1), (u2, v2), (u1, v2)]
                k = int(f.get("rotation", 0)) // 90 % 4
                uvs = [uvs[(i - k) % 4] for i in range(4)]
                pts = _corners(fi, x1, y1, z1, x2, y2, z2)
                nf = fi
                if rot:
                    pts = [_rot_point(p, rot.get("axis", "y"), float(rot.get("angle", 0)), rot.get("origin", (8, 8, 8)),
                                      bool(rot.get("rescale", False))) for p in pts]
                for _ in range(rx):
                    pts = [_rot_x90(p) for p in pts]
                    nf = _DIR_X90[nf]
                for _ in range(ry):
                    pts = [_rot_y90(p) for p in pts]
                    nf = _DIR_Y90[nf]
                cf = f.get("cullface")
                cfi = None
                if cf:
                    cfi = FACES.index("north" if cf == "bottom" else cf) if cf in FACES or cf == "bottom" else None
                    if cfi is not None:
                        for _ in range(rx):
                            cfi = _DIR_X90[cfi]
                        for _ in range(ry):
                            cfi = _DIR_Y90[cfi]
                tint = tk if "tintindex" in f else 0
                # the real normal of the (possibly rotated) quad
                a, b, c = np.array(pts[0]), np.array(pts[1]), np.array(pts[3])
                n = np.cross(c - a, b - a)
                ln = np.linalg.norm(n)
                n = tuple((n / ln).tolist()) if ln > 0 else NORMALS[nf]
                out.append(([(p[0] / 16.0, p[1] / 16.0, p[2] / 16.0) for p in pts],
                            [(uu / 16.0, vv / 16.0) for uu, vv in uvs], layer, tint, cfi, n,
                            bool(el.get("shade", True))))
        return out

    def _cube_of(self, q):
        """6 full faces with cullfaces (and at most an overlay per face, like grass sides):
        [6 × (layer, tint, uvs, overlay layer or -1, overlay tint)] or None."""
        if not 6 <= len(q) <= 12:
            return None
        faces = [None] * 6
        for pts, uvs, layer, tint, cf, n, sh in q:
            xs = [p[0] for p in pts] + [p[1] for p in pts] + [p[2] for p in pts]
            if cf is None or any(v not in (0.0, 1.0) for v in xs):
                return None
            if faces[cf] is None:
                faces[cf] = (layer, tint, uvs, -1, 0)
            elif faces[cf][3] == -1:
                f = faces[cf]
                faces[cf] = (f[0], f[1], f[2], layer, tint)
            else:
                return None
        return faces if all(f is not None for f in faces) else None

    def cube_variants(self, s):
        """A full cube (one 0..16 element, 6 faces with cullfaces) in all its weighted variants:
        [(weight, [6 × (layer, tint, uvs)])], or None."""
        r = self._cube.get(s, 0)
        if r != 0:
            return r
        res = None
        groups = self._variants.get(s)
        if groups is None:
            groups = self._models_for(s)
            self._variants[s] = groups
        if len(groups) == 1:
            res = []
            for k, v in enumerate(groups[0]):
                key = (s, 0, k)
                q = self._quads.get(key)
                if q is None:
                    q = self._bake(s, v)
                    self._quads[key] = q
                f = self._cube_of(q)
                if f is None:
                    res = None
                    break
                res.append((int(v.get("weight", 1)), f))
        self._cube[s] = res
        return res


def Assets_resolve(tex, v):
    for _ in range(8):
        if v is None:
            return None
        if isinstance(v, dict):                 # (27/11) 26.x: {"sprite": …, "force_translucent": …}
            v = v.get("sprite")
            continue
        if v.startswith("#"):
            v = tex.get(v[1:])
        elif "/" not in v and v in tex:
            v = tex.get(v)
        else:
            return v.replace("minecraft:", "")
    return None
