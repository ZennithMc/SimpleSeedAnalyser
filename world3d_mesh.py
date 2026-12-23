"""world3d_mesh.py — (21/11) chunk meshes of the 3D view (numpy): faces between visible blocks, block models of
the user's jar (world3d_models), per-vertex ambient occlusion and smooth sky / block light, biome tints.

    m = Mesher(block_models)
    out = m.mesh(pad, tints, light)     # pad: uint16 [386, 18, 18] (the chunk + a 1-block border, y −65…320)
        → {"solid": vertices, "water": vertices}  (structured arrays, 4 vertices per quad)

Vertex: pos (chunk-local), uv, texture layers (base, overlay), tint rgb + flags, normal + ao, sky / block light.
"""
import ctypes as ct

import math

import numpy as np

from blocks3d import PALETTE as P, F_AIR, F_SOLID_RENDER, F_FULL
from world3d_models import NORMALS

VERT = np.dtype([("pos", np.float32, 3), ("uv", np.float32, 2), ("layer", np.uint16), ("layer2", np.uint16),
                 ("tint", np.uint8, 4), ("nrm", np.int8, 4), ("light", np.uint8, 4)])

FL_TINT_OVERLAY, FL_WATER, FL_LEAVES, FL_PLANT, FL_EMISSIVE, FL_LAVA, FL_TOP = 1, 2, 4, 8, 16, 32, 64
NO_LAYER = 65535

K_AIR, K_CUBE, K_MODEL, K_WATER, K_LAVA = range(5)

# per face: the 4 corners (TL, TR, BR, BL from outside) as offsets, and per corner the two side neighbours
_CORN = {
    0: [(0, 0, 1), (1, 0, 1), (1, 0, 0), (0, 0, 0)],     # down   (x, y, z)
    1: [(0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)],     # up
    2: [(1, 1, 0), (0, 1, 0), (0, 0, 0), (1, 0, 0)],     # north
    3: [(0, 1, 1), (1, 1, 1), (1, 0, 1), (0, 0, 1)],     # south
    4: [(0, 1, 0), (0, 1, 1), (0, 0, 1), (0, 0, 0)],     # west
    5: [(1, 1, 1), (1, 1, 0), (1, 0, 0), (1, 0, 1)],     # east
}


def _ao_offsets(face):
    """Per corner: the two in-plane side offsets and the corner offset (relative to the face's outer cell)."""
    n = NORMALS[face]
    out = []
    for c in _CORN[face]:
        # in-plane directions toward this corner
        dirs = []
        for ax in range(3):
            if n[ax] != 0:
                continue
            dirs.append(tuple((1 if c[ax] == 1 else -1) if k == ax else 0 for k in range(3)))
        s1, s2 = dirs
        out.append((s1, s2, (s1[0] + s2[0], s1[1] + s2[1], s1[2] + s2[2])))
    return out


_AO = {f: _ao_offsets(f) for f in range(6)}
_AO_C = {f: np.ascontiguousarray(_AO[f], np.int32) for f in range(6)}      # [4][3][x, y, z]
_NATIVE = None
_vp = ct.c_void_p


class _LodTab(ct.Structure):
    _fields_ = [(k, _vp) for k in ("kind", "face", "flags", "fixed")] + \
        [("nst", ct.c_int), ("water_layer", ct.c_int), ("lava_layer", ct.c_int)]


_THIN_TOPS = ("minecraft:snow", "minecraft:moss_carpet", "minecraft:pale_moss_carpet")
# (26/11) not leaf litter: its texture has holes, and the far terrain draws only the top of a column


class _ModelTab(ct.Structure):
    _fields_ = [(k, _vp) for k in ("st_g", "grp", "var", "qf", "qi", "plant")] + [("nst", ct.c_int)]


class _MeshIn(ct.Structure):
    _fields_ = [("pad", _vp), ("H", ct.c_int)] + \
        [(k, _vp) for k in ("kind", "opaque", "leaf", "water", "emissive")] + [("nstates", ct.c_int)] + \
        [(k, _vp) for k in ("cube_off", "cube_n", "cube_tot", "var_w", "var_face", "var_uv", "fixed_tint", "tints",
                            "sky", "blk", "ao")] + [("water_layer", ct.c_int),
                                                    ("lava_layer", ct.c_int)]


def _native():
    """The terrain lib's mesher light (world3d_native.c), or None (SSA_W3_PY=1: numpy)."""
    global _NATIVE
    if _NATIVE is None:
        import ctypes as ct
        import deco_core
        L = deco_core.native_lib()
        if L is not None and hasattr(L, "w3_light"):
            vp, i = ct.c_void_p, ct.c_int
            L.w3_light.argtypes = [vp, vp, vp, i, i, i, vp, vp]
            L.w3_light.restype = None
            L.w3_vert_light.argtypes = [i, vp, vp, vp, i, i, i, vp, vp, vp, vp, i, i, i, vp]
            L.w3_vert_light.restype = None
            if hasattr(L, "w3_light_st"):
                L.w3_light_st.argtypes = [vp, vp, vp, vp, i, i, i, i, vp, vp]
                L.w3_light_st.restype = None
            if hasattr(L, "w3_mesh"):
                L.w3_mesh.argtypes = [vp, i, vp, vp, vp]
                L.w3_mesh.restype = i
                L.w3_mesh_models.argtypes = [vp, vp, i, vp]
                L.w3_mesh_models.restype = i
            if hasattr(L, "w3_lod_mesh"):
                L.w3_lod_mesh.argtypes = [vp, i, i, i, i, i, i, i, i, vp, vp, i, vp, vp, vp]
                L.w3_lod_mesh.restype = i
        _NATIVE = L if (L is not None and hasattr(L, "w3_light")) else False
    return _NATIVE or None
_LEAF_NAMES = None


_PLANT_TAGS = ("minecraft:replaceable", "minecraft:flowers", "minecraft:small_flowers", "minecraft:saplings",
               "minecraft:crops", "minecraft:corals", "minecraft:cave_vines")
_NOT_PLANTS = {"minecraft:" + n for n in ("air", "cave_air", "void_air", "water", "lava", "bubble_column", "fire",
                                          "soul_fire", "snow", "light", "structure_void", "leaf_litter", "resin_clump",
                                          "glow_lichen")}
_PLANTS = {"minecraft:" + n for n in (
    "short_grass", "tall_grass", "fern", "large_fern", "dead_bush", "bush", "short_dry_grass", "tall_dry_grass",
    "seagrass", "tall_seagrass", "kelp", "kelp_plant", "sugar_cane", "sweet_berry_bush", "vine", "hanging_roots",
    "small_dripleaf", "mangrove_propagule", "bamboo_sapling", "brown_mushroom", "red_mushroom", "crimson_fungus",
    "warped_fungus", "crimson_roots", "warped_roots", "nether_sprouts", "twisting_vines", "twisting_vines_plant",
    "weeping_vines", "weeping_vines_plant", "cave_vines", "cave_vines_plant", "firefly_bush", "cactus_flower",
    "pitcher_plant", "pitcher_crop", "torchflower", "torchflower_crop", "pink_petals", "wildflowers", "red_shrub",
    "wheat", "carrots", "potatoes", "beetroots", "melon_stem", "pumpkin_stem", "attached_melon_stem",
    "attached_pumpkin_stem", "nether_wart")}


def _plant_names(tags):
    """(12/12) the blocks that are plants (swaying, lit like leaves): the game's plant tags, and a list."""
    s = set(_PLANTS)
    for t in _PLANT_TAGS:
        s.update(tags.get(t, ()))
    return s - _NOT_PLANTS


class Mesher:
    def __init__(self, bm, tags=None):
        self.bm = bm
        self.tags = tags or {}
        self._tab_n = 0
        self.kind = np.zeros(0, np.uint8)
        self.opaque = np.zeros(0, bool)
        self.leaf = np.zeros(0, bool)
        self.water = np.zeros(0, bool)
        self.emit = np.zeros(0, np.uint8)
        self.plant = np.zeros(0, bool)
        self.damp = np.zeros(0, np.uint8)

    # per-state tables (grown with the palette)
    def _tables(self):
        n = len(P.block)
        if n == self._tab_n:
            return
        leaves = set(self.tags.get("minecraft:leaves", ())) or {b for b in P.block if b.endswith("_leaves")}
        plants = _plant_names(self.tags)
        k = np.zeros(n, np.uint8)
        op = np.zeros(n, bool)
        lf = np.zeros(n, bool)
        wt = np.zeros(n, bool)
        em = np.zeros(n, np.uint8)
        pl = np.zeros(n, bool)
        dp = np.zeros(n, np.uint8)
        for i in range(n):
            name = P.block[i]
            f = P.flags[i]
            em[i] = P.light[i]
            if name in ("minecraft:water", "minecraft:bubble_column"):
                k[i] = K_WATER
                wt[i] = True
                dp[i] = 1
                continue
            if name == "minecraft:lava":
                k[i] = K_LAVA
                continue
            if f & F_AIR or name in ("minecraft:barrier", "minecraft:light", "minecraft:structure_void"):
                k[i] = K_AIR
                continue
            wt[i] = P.get_prop(i, "waterlogged") == "true" or name in ("minecraft:kelp", "minecraft:kelp_plant",
                                                                         "minecraft:seagrass", "minecraft:tall_seagrass")
            cv = self.bm.cube_variants(i)
            k[i] = K_CUBE if cv else K_MODEL
            op[i] = bool(f & F_SOLID_RENDER)
            lf[i] = name in leaves
            # (12/12) the plants only (they sway in the wind, lit like leaves): stairs, slabs, fences… are not
            pl[i] = not cv and not (f & F_FULL) and name in plants
            dp[i] = 15 if op[i] else (1 if lf[i] or wt[i] else 0)
        self.kind, self.opaque, self.leaf, self.water, self.emit, self.plant, self.damp = k, op, lf, wt, em, pl, dp
        self._tab_n = n
        self._mi = None

    # (22/11) the C mesher's tables (cubes, water, lava)
    def _mesh_in(self):
        mi = getattr(self, "_mi", None)
        if mi is not None:
            return mi
        from world3d_models import FIXED_TINT
        n = self._tab_n
        off = np.full(n, -1, np.int32)
        cnt = np.zeros(n, np.int32)
        tot = np.ones(n, np.int32)
        vw, vf, vu = [], [], []
        fixed = np.full((n, 3), 255, np.uint8)
        for i in np.nonzero(self.kind == K_CUBE)[0]:
            cv = self.bm.cube_variants(int(i))
            off[i], cnt[i], tot[i] = len(vw), len(cv), max(1, sum(w for w, _ in cv))
            for w, faces in cv:
                vw.append(w)
                for lay, tint, uvs, l2, t2 in faces:
                    vf.append((lay, tint, l2, t2))
                    vu.append(np.asarray(uvs, np.float32).reshape(4, 2))
            c = FIXED_TINT.get(P.block[int(i)].replace("minecraft:", ""))
            if c is not None:
                fixed[i] = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
        mi = self._mi = dict(
            kind=np.ascontiguousarray(self.kind), opaque=self.opaque.view(np.uint8).copy(),
            leaf=self.leaf.view(np.uint8).copy(), water=self.water.view(np.uint8).copy(),
            emissive=(np.asarray(P.light[:n], np.int32) >= 10).astype(np.uint8),
            cube_off=off, cube_n=cnt, cube_tot=tot, var_w=np.asarray(vw or [0], np.int32),
            var_face=np.asarray(vf or [(0, 0, -1, 0)], np.int32), var_uv=np.asarray(vu or [np.zeros((4, 2))], np.float32),
            fixed_tint=fixed, ao=np.ascontiguousarray([_AO[f] for f in range(6)], np.int32))
        return mi

    # (26/11) the far terrain (world3d_native.c w3_lod_mesh)
    def lod_tab(self):
        self._tables()
        lt = getattr(self, "_lt", None)
        if lt is not None and lt[0] == self._tab_n:
            return lt[1]
        from world3d_models import FIXED_TINT
        n = self._tab_n
        kind = np.zeros(n, np.uint8)
        face = np.full((n, 8), -1, np.int32)
        face[:, 0] = face[:, 4] = 0
        face[:, 1] = face[:, 5] = 0
        flags = np.zeros(n, np.uint8)
        fixed = np.full((n, 3), 255, np.uint8)
        for i in range(n):
            name = P.block[i]
            k = self.kind[i]
            if k == K_CUBE:
                cv = self.bm.cube_variants(i)
                if not cv:
                    continue
                f = cv[0][1]
                kind[i] = 1
                for j, fi in ((0, 1), (4, 2)):
                    lay, tint, _uv, l2, t2 = f[fi]
                    face[i, j:j + 4] = (lay, tint, l2, t2 if l2 >= 0 else -1)
            elif k == K_WATER or (k == K_MODEL and self.water[i]):
                kind[i] = 2
            elif k == K_LAVA:
                kind[i] = 3
            elif name in _THIN_TOPS or name.endswith("_carpet"):
                q = self.bm.quads(i)
                up = [e for e in q if e[5][1] > 0.5] or q
                if up:
                    kind[i] = 4
                    face[i, 0:4] = (up[0][2], up[0][3], -1, -1)
                    face[i, 4:8] = (up[0][2], up[0][3], -1, -1)
            else:
                continue
            flags[i] = (4 if self.leaf[i] else 0) | (16 if P.light[i] >= 10 else 0)
            c = FIXED_TINT.get(name.replace("minecraft:", ""))
            if c is not None:
                fixed[i] = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
        t = _LodTab()
        arr = (kind, np.ascontiguousarray(face), flags, np.ascontiguousarray(fixed))
        t.kind, t.face, t.flags, t.fixed = (a.ctypes.data for a in arr)
        t.nst = n
        t.water_layer = self.bm.layer("block/water_still")
        t.lava_layer = self.bm.layer("block/lava_still")
        self._lt = (n, t, arr)
        return t

    def lod_mesh_level(self, lv, x0, z0, size, s, tints):
        """The far mesh of the tile (x0, z0, size) at cells of s blocks from the level window lv (deco_core.Level).
        tints uint8 [(size/s+2)², 4, 3]. → (solid, water) vertices, positions relative to (x0, 0, z0)."""
        N = _native()
        t = self.lod_tab()
        b = np.ascontiguousarray(lv.b, np.uint16)
        tt = np.ascontiguousarray(tints, np.uint8)
        nw = ct.c_int(0)
        args = (b.ctypes.data, lv.W, lv.D, lv.bx0, lv.bz0, x0, z0, size, s, ct.addressof(t), tt.ctypes.data)
        ns = N.w3_lod_mesh(*args, 0, None, None, ct.byref(nw))
        solid = np.zeros(ns * 4, VERT)
        water = np.zeros(nw.value * 4, VERT)
        N.w3_lod_mesh(*args, 1, solid.ctypes.data, water.ctypes.data, ct.byref(nw))
        return solid, water

    def _model_tab(self, states):
        """(22/11) the C model tables, grown with the model states met (groups → variants → baked quads)."""
        mt = getattr(self, "_mt", None)
        if mt is None:
            mt = self._mt = {"st": {}, "grp": [], "var": [], "qf": [], "qi": [], "arr": None, "n": 0}
        new = [int(s) for s in states if int(s) not in mt["st"]]
        if new or mt["n"] != self._tab_n:
            for s in new:
                groups = self.bm._variants.get(s)
                if groups is None:
                    groups = self.bm._models_for(s)
                    self.bm._variants[s] = groups
                g0 = len(mt["grp"]) // 3
                for gi, g in enumerate(groups):
                    v0 = len(mt["var"]) // 3
                    tot = 0
                    for k, v in enumerate(g):
                        key = (s, gi, k)
                        q = self.bm._quads.get(key)
                        if q is None:
                            q = self.bm._bake(s, v)
                            self.bm._quads[key] = q
                        w = int(v.get("weight", 1))
                        tot += w
                        mt["var"] += [w, len(mt["qi"]) // 3, len(q)]
                        for pts, uvs, layer, tint, cf, nrm, shade in q:
                            mt["qf"] += list(np.asarray(pts, np.float32).ravel()) + \
                                list(np.asarray(uvs, np.float32).ravel()) + list(np.asarray(nrm, np.float32).ravel())
                            mt["qi"] += [int(layer), int(tint), -1 if cf is None else int(cf)]
                    mt["grp"] += [v0, len(g), max(1, tot)]
                mt["st"][s] = (g0, len(groups))
            n = self._tab_n
            stg = np.full((n, 2), -1, np.int32)
            for s, (g0, gn) in mt["st"].items():
                if s < n:
                    stg[s] = (g0, gn)
            arr = dict(st_g=stg, grp=np.asarray(mt["grp"] or [0, 0, 1], np.int32),
                       var=np.asarray(mt["var"] or [1, 0, 0], np.int32),
                       qf=np.asarray(mt["qf"] or [0.0] * 23, np.float32), qi=np.asarray(mt["qi"] or [0, 0, -1], np.int32),
                       plant=self.plant.view(np.uint8).copy())
            t = _ModelTab()
            for k, v in arr.items():
                setattr(t, k, v.ctypes.data)
            t.nst = n
            mt["arr"], mt["t"], mt["n"] = arr, t, n
        return mt["t"]

    def _models_native(self, pad, mm):
        N = _native()
        st = np.unique(pad[1:-1, 1:-1, 1:-1][mm])
        t = self._model_tab(st)
        m = self._last_m[0]
        n = N.w3_mesh_models(ct.addressof(m), ct.addressof(t), 0, None)
        out = np.zeros(n * 4, VERT)
        N.w3_mesh_models(ct.addressof(m), ct.addressof(t), 1, out.ctypes.data)
        return out

    def _mesh_native(self, pad, tints, sky, blk):
        N = _native()
        mi = self._mesh_in()
        tt = np.zeros((6, 16, 16, 3), np.uint8)
        tv = np.asarray(tints)
        tt[:len(tv)] = tv[:6]
        pad = np.ascontiguousarray(pad, np.uint16)
        sky, blk = np.ascontiguousarray(sky), np.ascontiguousarray(blk)
        m = _MeshIn()
        m.pad, m.H = pad.ctypes.data, pad.shape[0]
        for k in ("kind", "opaque", "leaf", "water", "emissive", "cube_off", "cube_n", "cube_tot", "var_w", "var_face",
                  "var_uv", "fixed_tint", "ao"):
            setattr(m, k, mi[k].ctypes.data)
        m.nstates = self._tab_n
        m.tints, m.sky, m.blk = tt.ctypes.data, sky.ctypes.data, blk.ctypes.data
        m.water_layer = self.bm.layer("block/water_still")
        m.lava_layer = self.bm.layer("block/lava_still")
        self._last_m = (m, tt, pad, sky, blk)            # keep the arrays alive for _models_native
        nw = ct.c_int(0)
        ns = N.w3_mesh(ct.addressof(m), 0, None, None, ct.byref(nw))
        solid = np.zeros(ns * 4, VERT)
        water = np.zeros(nw.value * 4, VERT)
        N.w3_mesh(ct.addressof(m), 1, solid.ctypes.data, water.ctypes.data, ct.byref(nw))
        return solid, water

    # ── light ───────────────────────────────────────────────────────────────
    def light(self, pad):
        """Approximate sky light (straight down, then a few steps sideways) and block light (emitters), uint8."""
        self._tables()
        L = _native()
        if L is not None and hasattr(L, "w3_light_st") and self.damp.dtype == np.uint8 and self.emit.dtype == np.uint8:
            pad = np.ascontiguousarray(pad, np.uint16)      # (23/12) the tables read there too
            dp, op, em = (np.ascontiguousarray(a) for a in (self.damp, self.opaque.view(np.uint8), self.emit))
            sky, blk = np.empty(pad.shape, np.uint8), np.empty(pad.shape, np.uint8)
            L.w3_light_st(pad.ctypes.data, dp.ctypes.data, op.ctypes.data, em.ctypes.data, len(dp), pad.shape[0],
                          pad.shape[1], pad.shape[2], sky.ctypes.data, blk.ctypes.data)
            return sky, blk
        if L is not None:                                   # (22/11) in C, same results
            dp = np.ascontiguousarray(self.damp[pad])
            op = np.ascontiguousarray(self.opaque[pad]).view(np.uint8)
            em = np.ascontiguousarray(self.emit[pad])
            sky, blk = np.empty(pad.shape, np.uint8), np.empty(pad.shape, np.uint8)
            L.w3_light(dp.ctypes.data, op.ctypes.data, em.ctypes.data, pad.shape[0], pad.shape[1], pad.shape[2],
                       sky.ctypes.data, blk.ctypes.data)
            return sky, blk
        dp = self.damp[pad].astype(np.int16)
        # straight down: 15 minus the dampening above (opaque: 0 below)
        cum = np.cumsum(dp[::-1], axis=0)[::-1]
        sky = np.clip(15 - (cum - dp), 0, 15).astype(np.int16)
        sky[self.opaque[pad]] = 0
        op = self.opaque[pad]
        for _ in range(6):
            s = sky.copy()
            m = np.maximum.reduce([np.roll(sky, 1, 1), np.roll(sky, -1, 1), np.roll(sky, 1, 2), np.roll(sky, -1, 2),
                                   np.roll(sky, 1, 0)]) - 1
            s = np.maximum(s, m)
            s[op] = 0
            sky = s
        blk = self.emit[pad].astype(np.int16)
        if blk.any():
            for _ in range(8):
                m = np.maximum.reduce([np.roll(blk, 1, 0), np.roll(blk, -1, 0), np.roll(blk, 1, 1), np.roll(blk, -1, 1),
                                       np.roll(blk, 1, 2), np.roll(blk, -1, 2)]) - 1
                blk = np.maximum(blk, m)
                blk[op] = np.minimum(blk[op], self.emit[pad][op])
        return sky.astype(np.uint8), blk.astype(np.uint8)

    # ── the mesh ────────────────────────────────────────────────────────────
    def mesh(self, pad, tints, light=None):
        """pad: uint16 [386, 18, 18] (y −65…320, z −1…16, x −1…16). tints: uint8 [5, 16, 16, 3] per tint kind."""
        self._tables()
        if light is None:
            light = self.light(pad)
        sky, blk = light
        N = _native()
        if N is not None and hasattr(N, "w3_mesh") and VERT.itemsize == 36:    # (22/11) cubes / water / lava in C
            solid, water = self._mesh_native(pad, tints, sky, blk)
            mm = self.kind[pad[1:-1, 1:-1, 1:-1]] == K_MODEL
            parts = [solid]
            if mm.any():
                parts.append(self._model_light(self._models_native(pad, mm), pad, sky, blk))
            parts = [p for p in parts if len(p)]
            return {"solid": np.concatenate(parts) if parts else np.zeros(0, VERT), "water": water,
                    "caps": self.caps(pad, sky)}
        kind = self.kind[pad]
        opaque = self.opaque[pad]
        leaf = self.leaf[pad]
        water = self.water[pad]
        solid, wat = [], []
        inner = (slice(1, -1), slice(1, -1), slice(1, -1))
        k_in = kind[inner]
        for f in range(6):
            dx, dy, dz = NORMALS[f]
            nb = (slice(1 + dy, pad.shape[0] - 1 + dy), slice(1 + dz, 17 + dz), slice(1 + dx, 17 + dx))
            nop = opaque[nb]
            # cubes
            m = (k_in == K_CUBE) & ~nop & ~(leaf[inner] & leaf[nb])
            if m.any():
                solid.append(self._cube_faces(pad, f, m, tints, opaque, sky, blk))
            # water faces
            wm = water[inner] & ~nop & ~water[nb]
            if f == 0:
                wm &= True
            if wm.any():
                wat.append(self._water_faces(pad, f, wm, tints, sky, blk, water))
            lm = (k_in == K_LAVA) & ~nop & (kind[nb] != K_LAVA)
            if lm.any():
                solid.append(self._lava_faces(pad, f, lm, sky, blk))
        mm = k_in == K_MODEL
        if mm.any():
            solid.append(self._model_light(self._models(pad, mm, tints, opaque, sky, blk), pad, sky, blk))
        cat = lambda L: np.concatenate([a for a in L if len(a)]) if any(len(a) for a in L) else np.zeros(0, VERT)
        return {"solid": cat(solid), "water": cat(wat), "caps": self.caps(pad, sky)}

    def caps(self, pad, sky):
        """(11/12) black faces where a cave's dark air (no sky light, ground above it) meets air the sky lights or
        that is open to the sky: from outside, a cave mouth goes into the dark — the caves' own faces are drawn
        only with the camera underground, and without these one saw through the mountain."""
        H = pad.shape[0]
        op = self.opaque[pad]
        solid_top = op & ~self.leaf[pad]
        # the highest ground cell of each column (pad y index; -1: none)
        any_ = solid_top.any(axis=0)
        top = np.where(any_, H - 1 - np.argmax(solid_top[::-1], axis=0), -1)
        yy = np.arange(H)[:, None, None]
        covered = yy < top[None, :, :]
        dark = (sky == 0) & ~op & covered
        open_ = ~op & ((sky > 0) | ~covered)
        inner = (slice(1, H - 1), slice(1, 17), slice(1, 17))
        a = dark[inner]
        if not a.any():
            return np.zeros(0, VERT)
        lay = self.bm.layer("block/black_concrete")
        out = []
        for f in range(6):
            dx, dy, dz = NORMALS[f]
            nb = (slice(1 + dy, H - 1 + dy), slice(1 + dz, 17 + dz), slice(1 + dx, 17 + dx))
            m = a & open_[nb]
            if not m.any():
                continue
            ys, zs, xs = np.nonzero(m)
            n = len(ys)
            base = np.stack([xs, ys - 64, zs], axis=1).astype(np.float32)
            pos = base[:, None, :] + np.asarray(_CORN[f], np.float32)[None, :, :]
            uv = np.tile(np.asarray([(0, 0), (1, 0), (1, 1), (0, 1)], np.float32), (n, 1, 1))
            L = np.zeros((n, 4, 3), np.uint8)
            L[:, :, 2] = 3
            nrm = np.tile(np.asarray(NORMALS[f], np.float32), (n, 1))
            out.append(self._emit(n, pos, uv, np.full(n, lay, np.uint16), np.full(n, NO_LAYER, np.uint16),
                                  np.full((n, 3), 255, np.uint8), np.zeros(n, np.uint8), nrm, L))
        return np.concatenate(out) if out else np.zeros(0, VERT)

    def _model_light(self, v, pad, sky, blk):
        """(11/12) the faces of opaque blocks drawn from models (mushroom blocks, …) took the light of their own cell —
        none inside an opaque block: black from afar, and taken for a cave's faces. Such a face (on the block's side)
        takes the light of the cell it looks into, as a cube's face does; other models (plants, torches…) unchanged."""
        if not len(v):
            return v
        q = v.reshape(-1, 4)
        c = q["pos"].mean(1)
        n = q["nrm"][:, 0, :3].astype(np.float32) / 127.0
        axis = np.abs(n).max(1) > 0.99
        if not axis.any():
            return v
        H = pad.shape[0]
        # pad cells: y index = y + 65, z / x index = local + 1
        def cell(p):
            return (np.floor(p[:, 1]).astype(np.int64) + 65, np.floor(p[:, 2]).astype(np.int64) + 1,
                    np.floor(p[:, 0]).astype(np.int64) + 1)
        iy, iz, ix = cell(c - n * 0.5)
        oy, oz, ox = cell(c + n * 0.5)
        ok = axis & (iy >= 0) & (iy < H) & (oy >= 0) & (oy < H) & (iz >= 0) & (iz < 18) & (ix >= 0) & (ix < 18) \
            & (oz >= 0) & (oz < 18) & (ox >= 0) & (ox < 18)
        if not ok.any():
            return v
        sel = np.nonzero(ok)[0]
        op = self.opaque[pad[iy[sel], iz[sel], ix[sel]]]
        sel = sel[op]
        if not len(sel):
            return v
        q = q.copy()
        sk = (sky[oy[sel], oz[sel], ox[sel]].astype(np.int16) * 17).clip(0, 255).astype(np.uint8)
        bl = (blk[oy[sel], oz[sel], ox[sel]].astype(np.int16) * 17).clip(0, 255).astype(np.uint8)
        q["light"][sel, :, 0] = sk[:, None]
        q["light"][sel, :, 1] = bl[:, None]
        return q.reshape(-1)

    def _vert_light(self, f, ys, zs, xs, sky, blk, opaque):
        """Smooth light and AO per corner: [n, 4] (sky, block, ao 0..3)."""
        dx, dy, dz = NORMALS[f]
        N = _native()
        if N is not None and sky.flags.c_contiguous and blk.flags.c_contiguous:   # (22/11) in C
            op = np.ascontiguousarray(opaque).view(np.uint8)
            y6, z6, x6 = (np.ascontiguousarray(a, np.int64) for a in (ys, zs, xs))
            L = np.empty((len(ys), 4, 3), np.uint8)
            N.w3_vert_light(len(ys), y6.ctypes.data, z6.ctypes.data, x6.ctypes.data, dx, dy, dz, _AO_C[f].ctypes.data,
                            sky.ctypes.data, blk.ctypes.data, op.ctypes.data, sky.shape[0], sky.shape[1], sky.shape[2],
                            L.ctypes.data)
            return L
        oy, oz, ox = ys + 1 + dy, zs + 1 + dz, xs + 1 + dx           # the face's outer cell (pad coords)
        H = sky.shape[0]
        L = np.empty((len(ys), 4, 3), np.uint8)
        s0 = sky[oy, oz, ox].astype(np.int16)
        b0 = blk[oy, oz, ox].astype(np.int16)
        for c, (s1, s2, cc) in enumerate(_AO[f]):
            def at(o, arr):
                yy = np.clip(oy + o[1], 0, H - 1)
                zz = np.clip(oz + o[2], 0, 17)
                xx = np.clip(ox + o[0], 0, 17)
                return arr[yy, zz, xx]
            o1, o2, o3 = at(s1, opaque), at(s2, opaque), at(cc, opaque)
            ao = np.where(o1 & o2, 0, 3 - (o1.astype(np.int16) + o2 + o3))
            ss, bs, n = s0.copy(), b0.copy(), np.ones(len(ys), np.int16)
            for o, oo in ((s1, o1), (s2, o2), (cc, o3)):
                ok = ~oo
                ss += np.where(ok, at(o, sky), 0)
                bs += np.where(ok, at(o, blk), 0)
                n += ok
            L[:, c, 0] = (ss * 17 // n).clip(0, 255)
            L[:, c, 1] = (bs * 17 // n).clip(0, 255)
            L[:, c, 2] = ao
        return L

    def _emit(self, n, pos4, uv4, layer, layer2, tint, flags, nrm, L):
        """n quads → 4n vertices."""
        v = np.zeros(n * 4, VERT)
        v["pos"] = pos4.reshape(-1, 3)
        v["uv"] = uv4.reshape(-1, 2)
        v["layer"] = np.repeat(layer, 4)
        v["layer2"] = np.repeat(layer2, 4)
        t = np.empty((n, 4), np.uint8)
        t[:, :3] = tint
        t[:, 3] = flags
        v["tint"] = np.repeat(t, 4, axis=0)
        nn = np.empty((n, 4, 4), np.int8)
        nn[:, :, :3] = (np.asarray(nrm, np.float32) * 127).astype(np.int8)[:, None, :] if np.ndim(nrm) == 2 else \
            (np.asarray(nrm, np.float32) * 127).astype(np.int8)
        nn[:, :, 3] = L[:, :, 2]
        v["nrm"] = nn.reshape(-1, 4)
        li = np.zeros((n, 4, 4), np.uint8)
        li[:, :, 0] = L[:, :, 0]
        li[:, :, 1] = L[:, :, 1]
        v["light"] = li.reshape(-1, 4)
        return v

    def _tint_of(self, kinds, zs, xs, tints, s=None):
        t = np.full((len(zs), 3), 255, np.uint8)
        for k in (1, 2, 3, 5):
            m = kinds == k
            if m.any():
                t[m] = tints[k][zs[m].clip(0, 15), xs[m].clip(0, 15)]
        m = kinds == 4
        if m.any() and s is not None:
            from world3d_models import FIXED_TINT
            for i in np.nonzero(m)[0]:
                c = FIXED_TINT.get(P.block[int(s[i])].replace("minecraft:", ""), 0xFFFFFF)
                t[i] = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
        return t

    def _cube_faces(self, pad, f, m, tints, opaque, sky, blk):
        ys, zs, xs = np.nonzero(m)
        st = pad[ys + 1, zs + 1, xs + 1]
        n = len(ys)
        layer = np.zeros(n, np.uint16)
        layer2 = np.full(n, NO_LAYER, np.uint16)
        tk = np.zeros(n, np.uint8)
        flags = np.zeros(n, np.uint8)
        uv = np.zeros((n, 4, 2), np.float32)
        for s in np.unique(st):
            cv = self.bm.cube_variants(int(s))
            sel = st == s
            if len(cv) > 1:
                idx = np.nonzero(sel)[0]
                wx, wy, wz = xs[idx].astype(np.int64), ys[idx].astype(np.int64), zs[idx].astype(np.int64)
                h = (wx * 3129871) ^ (wz * 116129781) ^ wy
                h = (h * h * 42317861 + h * 11) & 0xFFFFFFFF
                tot = sum(w for w, _ in cv)
                r = (h >> 16) % tot
                acc = np.zeros(len(idx), np.int64)
                choice = np.zeros(len(idx), np.int64)
                for vi, (w, _) in enumerate(cv):
                    choice = np.where((r >= acc) & (r < acc + w), vi, choice)
                    acc = acc + w
                groups = [(idx[choice == vi], cv[vi][1]) for vi in range(len(cv))]
            else:
                groups = [(np.nonzero(sel)[0], cv[0][1])]
            for ii, faces in groups:
                if len(ii) == 0:
                    continue
                lay, tint, uvs, l2, t2 = faces[f]
                layer[ii] = lay
                uv[ii] = np.asarray(uvs, np.float32)
                if l2 >= 0:
                    layer2[ii] = l2
                    tk[ii] = t2
                    flags[ii] |= FL_TINT_OVERLAY
                else:
                    tk[ii] = tint
                if self.leaf[int(s)]:
                    flags[ii] |= FL_LEAVES
                if P.light[int(s)] >= 10:
                    flags[ii] |= FL_EMISSIVE
        tint = self._tint_of(tk, zs, xs, tints, st)
        corners = np.asarray(_CORN[f], np.float32)                                   # [4, 3] (x, y, z)
        base = np.stack([xs, ys - 64, zs], axis=1).astype(np.float32)               # y: block y
        pos = base[:, None, :] + corners[None, :, :]
        L = self._vert_light(f, ys, zs, xs, sky, blk, opaque)
        nrm = np.tile(np.asarray(NORMALS[f], np.float32), (n, 1))
        if f == 1:
            flags |= FL_TOP
        return self._emit(n, pos, uv, layer, layer2, tint, flags, nrm, L)

    def _water_faces(self, pad, f, m, tints, sky, blk, water):
        ys, zs, xs = np.nonzero(m)
        n = len(ys)
        lay = self.bm.layer("block/water_still")
        corners = np.asarray(_CORN[f], np.float32)
        base = np.stack([xs, ys - 64, zs], axis=1).astype(np.float32)
        pos = base[:, None, :] + corners[None, :, :]
        # lowered surface where no water is above
        above = water[ys + 2, zs + 1, xs + 1]
        top = ~above
        hy = np.where(top, 0.875, 1.0).astype(np.float32)
        hi = corners[:, 1] == 1
        pos[:, hi, 1] = base[:, None, 1] + hy[:, None]
        uv = np.tile(np.asarray([(0, 0), (1, 0), (1, 1), (0, 1)], np.float32), (n, 1, 1))
        tint = tints[3][zs, xs]
        L = self._vert_light(f, ys, zs, xs, sky, blk, self.opaque[pad])
        nrm = np.tile(np.asarray(NORMALS[f], np.float32), (n, 1))
        fl = np.full(n, FL_WATER | (FL_TOP if f == 1 else 0), np.uint8)
        return self._emit(n, pos, uv, np.full(n, lay, np.uint16), np.full(n, NO_LAYER, np.uint16), tint, fl, nrm, L)

    def _lava_faces(self, pad, f, m, sky, blk):
        ys, zs, xs = np.nonzero(m)
        n = len(ys)
        lay = self.bm.layer("block/lava_still")
        corners = np.asarray(_CORN[f], np.float32)
        base = np.stack([xs, ys - 64, zs], axis=1).astype(np.float32)
        pos = base[:, None, :] + corners[None, :, :]
        if f != 0:
            above = self.kind[pad[ys + 2, zs + 1, xs + 1]] == K_LAVA
            hi = corners[:, 1] == 1
            pos[:, hi, 1] = base[:, None, 1] + np.where(above, 1.0, 0.875)[:, None]
        uv = np.tile(np.asarray([(0, 0), (1, 0), (1, 1), (0, 1)], np.float32), (n, 1, 1))
        L = np.full((n, 4, 3), 255, np.uint8)
        L[:, :, 2] = 3
        nrm = np.tile(np.asarray(NORMALS[f], np.float32), (n, 1))
        return self._emit(n, pos, uv, np.full(n, lay, np.uint16), np.full(n, NO_LAYER, np.uint16),
                          np.full((n, 3), 255, np.uint8), np.full(n, FL_EMISSIVE | FL_LAVA, np.uint8), nrm, L)

    def _models(self, pad, mm, tints, opaque, sky, blk):
        ys, zs, xs = np.nonzero(mm)
        st = pad[ys + 1, zs + 1, xs + 1]
        out = []
        for s in np.unique(st):
            idx = np.nonzero(st == s)[0]
            s = int(s)
            plant = bool(self.plant[s])
            leaf = bool(self.leaf[s])
            # positions with the same model variant together
            groups = {}
            for i in idx:
                q = self.bm.quads(s, int(xs[i]), int(ys[i]), int(zs[i]))
                groups.setdefault(id(q[0]) if q else 0, (q, []))[1].append(i)
            for q, ii in groups.values():
                if not q:
                    continue
                ii = np.asarray(ii)
                yy, zz, xx = ys[ii], zs[ii], xs[ii]
                for pts, uvs, layer, tint, cf, nrm, shade in q:
                    keep = np.ones(len(ii), bool)
                    if cf is not None:
                        dx, dy, dz = NORMALS[cf]
                        keep = ~opaque[yy + 1 + dy, zz + 1 + dz, xx + 1 + dx]
                    if not keep.any():
                        continue
                    y2, z2, x2 = yy[keep], zz[keep], xx[keep]
                    k = len(y2)
                    base = np.stack([x2, y2 - 64, z2], axis=1).astype(np.float32)
                    pos = base[:, None, :] + np.asarray(pts, np.float32)[None, :, :]
                    uv = np.tile(np.asarray(uvs, np.float32), (k, 1, 1))
                    tk = np.full(k, tint, np.uint8)
                    tcol = self._tint_of(tk, z2, x2, tints, np.full(k, s))
                    L = np.empty((k, 4, 3), np.uint8)
                    L[:, :, 0] = (sky[y2 + 1, z2 + 1, x2 + 1].astype(np.int16) * 17).clip(0, 255)[:, None]
                    L[:, :, 1] = (blk[y2 + 1, z2 + 1, x2 + 1].astype(np.int16) * 17).clip(0, 255)[:, None]
                    L[:, :, 2] = 3
                    fl = np.zeros(k, np.uint8)
                    if plant:
                        fl |= FL_PLANT
                    if leaf:
                        fl |= FL_LEAVES
                    if P.light[s] >= 10:
                        fl |= FL_EMISSIVE
                    out.append(self._emit(k, pos, uv, np.full(k, layer, np.uint16), np.full(k, NO_LAYER, np.uint16),
                                          tcol, fl, np.tile(np.asarray(nrm, np.float32), (k, 1)), L))
        return np.concatenate(out) if out else np.zeros(0, VERT)


# ── far terrain (LOD) ────────────────────────────────────────────────────────
_LOD_SURF = (
    (("desert", "beach", "snowy_beach"), "block/sand", 0),
    (("badlands",), "block/red_sand", 0),
    (("eroded_badlands", "wooded_badlands"), "block/orange_terracotta", 0),
    (("snowy", "ice_spikes", "frozen_peaks", "jagged_peaks", "grove", "frozen_river"), "block/snow", 0),
    (("stony_peaks", "stony_shore", "windswept_gravelly_hills"), "block/stone", 0),
    (("mushroom_fields",), "block/mycelium_top", 0),
    (("mangrove_swamp",), "block/mud", 0),
    (("ocean", "river"), "block/sand", 0),
)
_LOD_TREES = {"forest": ("block/oak_leaves", 2, 0.45), "flower_forest": ("block/oak_leaves", 2, 0.35),
              "birch_forest": ("block/birch_leaves", 4, 0.45), "old_growth_birch_forest": ("block/birch_leaves", 4, 0.55),
              "dark_forest": ("block/dark_oak_leaves", 2, 0.9), "taiga": ("block/spruce_leaves", 4, 0.5),
              "snowy_taiga": ("block/spruce_leaves", 4, 0.4), "old_growth_pine_taiga": ("block/spruce_leaves", 4, 0.6),
              "old_growth_spruce_taiga": ("block/spruce_leaves", 4, 0.6), "grove": ("block/spruce_leaves", 4, 0.3),
              "jungle": ("block/jungle_leaves", 2, 0.8), "sparse_jungle": ("block/jungle_leaves", 2, 0.25),
              "bamboo_jungle": ("block/jungle_leaves", 2, 0.4), "swamp": ("block/oak_leaves", 2, 0.25),
              "mangrove_swamp": ("block/mangrove_leaves", 2, 0.6), "cherry_grove": ("block/cherry_leaves", 0, 0.4),
              "pale_garden": ("block/pale_oak_leaves", 0, 0.8), "savanna": ("block/acacia_leaves", 2, 0.08),
              "savanna_plateau": ("block/acacia_leaves", 2, 0.12), "windswept_forest": ("block/spruce_leaves", 4, 0.35),
              "wooded_badlands": ("block/oak_leaves", 2, 0.15), "plains": ("block/oak_leaves", 2, 0.015),
              "meadow": ("block/oak_leaves", 2, 0.01), "windswept_savanna": ("block/acacia_leaves", 2, 0.06)}


def _vnoise(x, z, scale, k):
    """(04/12) a smooth value noise in [0, 1) of the world position (hashed lattice every `scale` blocks, smoothstep)."""
    fx, fz = x / scale, z / scale
    ix, iz = math.floor(fx), math.floor(fz)
    tx, tz = fx - ix, fz - iz
    tx, tz = tx * tx * (3.0 - 2.0 * tx), tz * tz * (3.0 - 2.0 * tz)

    def h(a, c):
        v = (a * 73856093 ^ c * 19349663 ^ k * 83492791) & 0xFFFFFFFF
        v = (v ^ (v >> 13)) * 1274126177 & 0xFFFFFFFF
        return ((v ^ (v >> 16)) & 0xFFFF) / 65536.0
    a0 = h(ix, iz) + tx * (h(ix + 1, iz) - h(ix, iz))
    a1 = h(ix, iz + 1) + tx * (h(ix + 1, iz + 1) - h(ix, iz + 1))
    return a0 + tz * (a1 - a0)


def _cover(d):
    """The threshold of the canopy noise for a share d of the cells under trees: the noise's quantile, from a fixed
    sample (made once)."""
    if d <= 0.0:
        return -1.0
    if d >= 1.0:
        return 2.0
    q = _COVER_Q
    if not q:
        q.extend(sorted(0.7 * _vnoise(x, z, 24.0, 1) + 0.3 * _vnoise(x, z, 8.0, 2)
                        for x in range(0, 4096, 37) for z in range(0, 4096, 41)))
    return q[min(len(q) - 1, int(d * len(q)))]


_COVER_Q = []


def lod_mesh(res, bm, tints_fn):
    """Blocky far terrain of a LOD tile (cells of step×step blocks): tops, cliffs, sea and forest canopies.
    tints_fn(biome name) → (grass, foliage, water, dry) colours. → {"solid": verts, "water": verts}"""
    h = res["h"].astype(np.int32)
    b = res["b"]
    names = res["biome_names"]
    st = int(res["step"])
    sea = int(res.get("sea", 63))
    n = h.shape[0] - 2
    x0, z0 = int(res["x0"]), int(res["z0"])
    top_y = h + 1
    lay_grass = bm.layer("block/grass_block_top")
    lay_stone = bm.layer("block/stone")
    cache = {}

    def surf(name):
        r = cache.get(name)
        if r is None:
            short = name.replace("minecraft:", "")
            r = (lay_grass, 1)
            for keys, tex, tk in _LOD_SURF:
                if any(k in short for k in keys):
                    r = (bm.layer(tex), tk)
                    break
            cache[name] = r
        return r
    P_ = {"top": [], "uv": [], "lay": [], "tint": [], "fl": [], "n": []}

    def add(pts, layer, tint, nrm, uvw, uvh, flags=0, dst=P_):
        dst["top"].append(pts)
        dst["uv"].append([(0, 0), (uvw, 0), (uvw, uvh), (0, uvh)])
        dst["lay"].append(layer)
        dst["tint"].append(tint)
        dst["fl"].append(flags)
        dst["n"].append(nrm)
    W_ = {"top": [], "uv": [], "lay": [], "tint": [], "fl": [], "n": []}
    lay_water = bm.layer("block/water_still")
    # (04/12) forests as canopies (like Distant Horizons from afar): a smooth noise of the world position decides
    # which cells are under trees (about the biome's density), their height varies slowly; a canopy covers its whole
    # cell, so a forest is one continuous mass with clearings — no more boxes on a grid (rows of dark squares)
    can = np.zeros((n + 2, n + 2), np.int32)          # canopy top (0: none)
    for j in range(n + 2):
        for i in range(n + 2):
            y = int(top_y[j, i])
            if y <= sea - 1:
                continue
            tr = _LOD_TREES.get(names.get(int(b[j, i]), "minecraft:plains").replace("minecraft:", ""))
            if tr is None:
                continue
            wx, wz = x0 + (i - 1) * st + st // 2, z0 + (j - 1) * st + st // 2
            v = 0.7 * _vnoise(wx, wz, 24.0, 1) + 0.3 * _vnoise(wx, wz, 8.0, 2)
            if v < _cover(tr[2]):
                can[j, i] = y + 3 + int(_vnoise(wx, wz, 16.0, 3) * 3.0 + 0.5)
    eff = np.where(can > 0, can, top_y)
    for j in range(1, n + 1):
        for i in range(1, n + 1):
            y = int(top_y[j, i])
            name = names.get(int(b[j, i]), "minecraft:plains")
            cols = tints_fn(name)
            x, z = (i - 1) * st, (j - 1) * st
            nb = (top_y[j, i - 1], top_y[j, i + 1], top_y[j - 1, i], top_y[j + 1, i])
            ne = (eff[j, i - 1], eff[j, i + 1], eff[j - 1, i], eff[j + 1, i])
            steep = max(abs(y - int(v)) for v in nb) > st + 1
            lay, tk = surf(name)
            if y <= sea - 1:
                lay, tk = (bm.layer("block/sand") if y > sea - 12 else bm.layer("block/gravel")), 0
            if steep:
                lay, tk = lay_stone, 0
            tcol = cols[0] if tk == 1 else (255, 255, 255)
            # (04/12) a slight change of shade from cell to cell (the textures' grain, seen from afar)
            wx, wz = x0 + x + st // 2, z0 + z + st // 2
            sh = 0.92 + 0.16 * _vnoise(wx, wz, 6.0, 4)
            tcol = tuple(min(255, int(v * sh)) for v in tcol)
            yc = int(can[j, i])
            sides = (([(x, 1, z), (x, 1, z + st), (x, 0, z + st), (x, 0, z)], (-1, 0, 0)),
                     ([(x + st, 1, z + st), (x + st, 1, z), (x + st, 0, z), (x + st, 0, z + st)], (1, 0, 0)),
                     ([(x + st, 1, z), (x, 1, z), (x, 0, z), (x + st, 0, z)], (0, 0, -1)),
                     ([(x, 1, z + st), (x + st, 1, z + st), (x + st, 0, z + st), (x, 0, z + st)], (0, 0, 1)))
            if yc:
                tr = _LOD_TREES.get(name.replace("minecraft:", ""))
                ly = bm.layer(tr[0])
                tc = tuple(int(v * 0.9) for v in cols[1]) if tr[1] == 2 else ((0x80, 0xA7, 0x55) if "birch" in tr[0] else
                                                (0x61, 0x99, 0x61) if tr[1] == 4 else (255, 255, 255))
                sh2 = 0.86 + 0.28 * _vnoise(wx, wz, 5.0, 5)              # crowns of different shades
                tc = tuple(min(255, int(v * sh2)) for v in tc)
                add([(x, yc, z), (x + st, yc, z), (x + st, yc, z + st), (x, yc, z + st)], ly, tc, (0, 1, 0), st, st,
                    FL_LEAVES)
                for (pts, nrm), e in zip(sides, ne):
                    lo = max(int(e), y)
                    if lo < yc:
                        add([(p[0], yc if p[1] else lo, p[2]) for p in pts], ly, tc, nrm, st, yc - lo, FL_LEAVES)
            else:
                add([(x, y, z), (x + st, y, z), (x + st, y, z + st), (x, y, z + st)], lay, tcol, (0, 1, 0), st, st, 64)
            # cliffs toward lower neighbours (their canopy hides what is under it)
            for (pts, nrm), e in zip(sides, ne):
                nh = int(e)
                if nh >= y:
                    continue
                add([(p[0], y if p[1] else nh, p[2]) for p in pts], lay, tcol, nrm, st, y - nh)
            if y <= sea - 1:
                wy = sea - 1 + 0.875
                add([(x, wy, z), (x + st, wy, z), (x + st, wy, z + st), (x, wy, z + st)], lay_water, cols[2], (0, 1, 0),
                    st, st, FL_WATER | 64, dst=W_)
    out = {}
    for key, D in (("solid", P_), ("water", W_)):
        if not D["top"]:
            out[key] = np.zeros(0, VERT)
            continue
        k = len(D["top"])
        L = np.zeros((k, 4, 3), np.uint8)
        L[:, :, 0] = 255
        L[:, :, 2] = 3
        nrm = np.asarray(D["n"], np.float32)
        fl = np.asarray(D["fl"], np.uint8)
        if key == "solid":
            fl = fl | np.uint8(128)            # (04/12) the horizon in plain colours (textures' averages)
        out[key] = Mesher._emit(None, k, np.asarray(D["top"], np.float32), np.asarray(D["uv"], np.float32),
                                np.asarray(D["lay"], np.uint16), np.full(k, NO_LAYER, np.uint16),
                                np.asarray(D["tint"], np.uint8), fl, nrm, L)
    return out


# ── biome colours ────────────────────────────────────────────────────────────
class BiomeTints:
    """Biome colours (grass, foliage, water, dry foliage) from the jar's colour maps and the version's biomes."""

    def __init__(self, maps, biomes):
        self.biomes = biomes
        self.maps = maps or {}
        self._cache = {}

    def _cmap(self, k, t, d, dflt):
        m = self.maps.get(k)
        if m is None:
            return dflt
        t = min(max(t, 0.0), 1.0)
        d = min(max(d, 0.0), 1.0) * t
        i, j = int((1.0 - t) * 255.0), int((1.0 - d) * 255.0)
        return tuple(int(v) for v in m[min(j, m.shape[0] - 1), min(i, m.shape[1] - 1)])

    def colors(self, name):
        c = self._cache.get(name)
        if c is not None:
            return c
        b = self.biomes.get(name) or self.biomes.get("minecraft:plains") or {"temperature": 0.8, "downfall": 0.4}
        t, d = float(b.get("temperature", 0.8)), float(b.get("downfall", 0.4))
        rgb = lambda v: ((v >> 16) & 255, (v >> 8) & 255, v & 255)
        grass = rgb(b["grass_color"]) if b.get("grass_color") is not None else self._cmap("grass", t, d, (121, 192, 90))
        fol = rgb(b["foliage_color"]) if b.get("foliage_color") is not None else self._cmap("foliage", t, d, (89, 174, 48))
        dry = rgb(b["dry_foliage_color"]) if b.get("dry_foliage_color") is not None else self._cmap("dry_foliage", t, d, (165, 135, 80))
        water = rgb(b["water_color"]) if b.get("water_color") is not None else (63, 118, 228)
        mod = b.get("grass_modifier", "none")
        if mod.endswith("dark_forest"):
            v = (grass[0] << 16) | (grass[1] << 8) | grass[2]
            v = ((v & 0xFEFEFE) + 0x28340A) >> 1
            grass = rgb(v)
        c = (grass, fol, water, dry, mod.endswith("swamp"))
        self._cache[name] = c
        return c

    def chunk(self, bio, names, cx, cz):
        """uint8 [6, 16, 16, 3]: per tint kind (1 grass, 2 foliage, 3 water, 5 dry) the 5x5-blended colours."""
        g = np.zeros((20, 20, 4, 3), np.float32)
        swamp = np.zeros((20, 20), bool)
        for i in np.unique(bio):
            col = self.colors(names.get(int(i), "minecraft:plains"))
            m = bio == i
            for k in range(4):
                g[m, k] = col[k]
            if col[4]:
                swamp[m] = True
        if swamp.any():
            import deco_core
            # (04/12) the swamp grass noise for all the cells at once (the same values, element by element)
            deco_core.biome_info_noise(0.0, 0.0)
            zz, xx = np.nonzero(swamp)
            x = (cx * 16 + xx - 2).astype(np.float64)
            z = (cz * 16 + zz - 2).astype(np.float64)
            v = deco_core._BIOME_INFO_NOISE.value(x * 0.0225, z * 0.0225)
            g[zz, xx, 0] = np.where((v < -0.1)[:, None], np.array((0x4C, 0x76, 0x3C), np.float32),
                                    np.array((0x6A, 0x70, 0x39), np.float32))
        cs = np.cumsum(np.cumsum(np.pad(g, ((1, 0), (1, 0), (0, 0), (0, 0))), 0), 1)
        s = (cs[5:, 5:] - cs[:-5, 5:] - cs[5:, :-5] + cs[:-5, :-5]) / 25.0        # [16, 16, 4, 3]
        out = np.full((6, 16, 16, 3), 255, np.uint8)
        out[1], out[2], out[3], out[5] = [np.clip(s[:, :, k], 0, 255).astype(np.uint8) for k in range(4)]
        return out


# ── (11/12) the detailed chunks prepared where they are made (the worker processes): the faces always drawn
# apart from the caves' ones, the ground's heights, by groups of 4 x 4 chunks ─────────────────────────────────
def column_tops(solid):
    """Per column of a chunk (z, x), the top of its highest block (the faces looking up; leaves and plants apart):
    the ground, for the caves under it and for telling when the camera is underground. -10000: none."""
    t = np.full((16, 16), -10000.0, np.float32)
    if len(solid):
        q = solid.reshape(-1, 4)
        fl = q["tint"][:, 0, 3]
        q = q[((fl & 12) == 0) & (q["nrm"][:, 0, 1] > 64)]
        if len(q):
            c = q["pos"].mean(1)
            x = np.clip(np.floor(c[:, 0]).astype(np.int64), 0, 15)
            z = np.clip(np.floor(c[:, 2]).astype(np.int64), 0, 15)
            np.maximum.at(t, (z, x), c[:, 1])
    return t


def split_dark(v, top):
    """A mesh (4 vertices per face) → (faces to draw always, faces of the caves): a cave's face has no sky light at
    any corner and looks into a cell with ground above it (top: column_tops) — the floor of a deep ocean, dark
    too, stays (water above it, not ground). The caves' faces are drawn only with the camera underground."""
    if not len(v):
        return v, v
    q = v.reshape(-1, 4)
    dark = q["light"][:, :, 0].max(1) == 0
    if dark.any():
        c = q["pos"].mean(1)
        f = c + q["nrm"][:, 0, :3].astype(np.float32) * (0.5 / 127.0)     # the cell the face looks into
        fx = np.floor(f[:, 0]).astype(np.int64)
        fz = np.floor(f[:, 2]).astype(np.int64)
        inside = (fx >= 0) & (fx < 16) & (fz >= 0) & (fz < 16)
        t = np.full(len(q), 1e9, np.float32)
        t[inside] = top[fz[inside], fx[inside]]
        dark &= inside & (f[:, 1] < t)
    if not dark.any():
        return v, v[:0]
    if dark.all():
        return v[:0], v
    return q[~dark].reshape(-1), q[dark].reshape(-1)


def merge_parts(parts):
    """[(dx, dz, array)] → one array, positions moved by (dx, 0, dz) (VERT or, 12/12, compact CVERT: ×32)."""
    sel = [(dx, dz, a) for dx, dz, a in parts if len(a)]
    if not sel:
        return np.zeros(0, parts[0][2].dtype if parts else VERT)
    o = np.empty(sum(len(a) for _, _, a in sel), sel[0][2].dtype)
    cmp = o.dtype == CVERT
    k = 0
    for dx, dz, a in sel:
        seg = o[k:k + len(a)]
        seg[...] = a
        pos = seg["pos"]
        if cmp:
            if dx:
                pos[:, 0] += np.int16(round(dx * 32.0))
            if dz:
                pos[:, 2] += np.int16(round(dz * 32.0))
        else:
            pos[:, 0] += np.float32(dx)
            pos[:, 2] += np.float32(dz)
        k += len(a)
    return o


# ── (12/12) what the 3D view draws, made in the workers: compact vertices, faces ordered ───────────────────────────
CVERT = np.dtype([("pos", "<i2", (4,)), ("uv", "<f2", (2,)), ("layer", "<u2"), ("layer2", "<u2"),
                  ("tint", "u1", (4,)), ("nrm", "i1", (4,))])


def compact(v):
    """(12/12) VERT → CVERT: the position ×32 in shorts (1/32 block: finer than the game's models, 1/16), the light
    (sky, block) in the position's 4th short, the texture coordinates as half floats — 24 bytes instead of 36."""
    if v.dtype == CVERT:
        return v
    c = np.empty(len(v), CVERT)
    if not len(v):
        return c
    p = c["pos"]
    p[:, :3] = np.clip(np.rint(v["pos"] * 32.0), -32768, 32767)
    li = v["light"]
    p[:, 3] = ((li[:, 0].astype(np.uint16) << 8) | li[:, 1].astype(np.uint16)).view(np.int16)
    c["uv"] = v["uv"].astype(np.float16)
    c["layer"] = v["layer"]
    c["layer2"] = v["layer2"]
    c["tint"] = v["tint"]
    c["nrm"] = v["nrm"]
    return c


def order_faces(solid, cut):
    """(12/12) the faces ordered: the opaque ones then the cut-out ones (cut: per face), each by facing (+x −x +y −y
    +z −z, then the others: plants, tilted models) — the view draws only the facings the camera can see. VERT or
    CVERT. → (reordered, (offsets [15], the planes' lowest [6], highest [6] coordinate per facing, in blocks))."""
    q = solid.reshape(-1, 4)
    n = q["nrm"][:, 0, :3].astype(np.int16)
    d = np.full(len(q), 6, np.int64)
    for k, (ax, sg) in enumerate(((0, 1), (0, -1), (1, 1), (1, -1), (2, 1), (2, -1))):
        d[(n[:, ax] * sg) > 120] = k
    key = np.asarray(cut).astype(np.int64) * 7 + d
    order = np.argsort(key, kind="stable")
    cnt = np.bincount(key, minlength=14)
    offs = np.zeros(15, np.int64)
    offs[1:] = np.cumsum(cnt)
    if solid.dtype == CVERT:
        c = q["pos"][:, :, :3].astype(np.float32).mean(1) * np.float32(1.0 / 32.0)
    else:
        c = q["pos"].mean(1)
    bmin = np.full(6, np.inf, np.float32)
    bmax = np.full(6, -np.inf, np.float32)
    for k in range(6):
        m = d == k
        if m.any():
            v = c[m, k // 2]
            bmin[k], bmax[k] = float(v.min()), float(v.max())
    return q[order].reshape(-1), (offs, bmin, bmax)


def prepare_groups(meshes, near=None, G=4):
    """{(cx, cz): mesh dict (solid, water, caps)} → (groups {(gx, gz): (solid, water, caps, [chunks])} merged with
    positions from the group's corner, deep {(cx, cz): (solid, water)} the caves' faces of the chunks within
    near = (ccx, ccz, keep) chunks (all when near is None), tops {(cx, cz): column_tops})."""
    groups, deep, tops = {}, {}, {}
    for (cx, cz), m in meshes.items():
        top = column_tops(m["solid"])
        tops[(cx, cz)] = top
        ls, ds = split_dark(m["solid"], top)
        lw, dw = split_dark(m["water"], top)
        if near is None or max(abs(cx - near[0]), abs(cz - near[1])) <= near[2]:
            deep[(cx, cz)] = (ds, dw)
        g = (cx // G, cz // G)
        groups.setdefault(g, []).append(((cx - g[0] * G) * 16.0, (cz - g[1] * G) * 16.0, ls, lw,
                                         m.get("caps", np.zeros(0, VERT)), (cx, cz)))
    out = {}
    for g, ps in groups.items():
        out[g] = (merge_parts([(dx, dz, a) for dx, dz, a, _, _, _ in ps]),
                  merge_parts([(dx, dz, a) for dx, dz, _, a, _, _ in ps]),
                  merge_parts([(dx, dz, a) for dx, dz, _, _, a, _ in ps]),
                  [k for *_, k in ps])
    return out, deep, tops
