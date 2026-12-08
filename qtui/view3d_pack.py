"""qtui/view3d_pack.py — (27/11) a Minecraft shader pack (OptiFine / Iris format, e.g. Photon) drawing the 3D view.

The pack's own programs run as in the game: shadow pass → prepare → gbuffers (terrain, then water) → deferred
passes (+ their compute "_a" programs) → composite passes → final, with its buffers (colortex0…15, ping-pong
flipped after each full-screen pass), depth textures, custom textures and custom uniforms (shaderpack.py).

What the game gives a pack and how SSA gives it:
  - an OpenGL compatibility context (the packs use gl_Vertex, gl_ModelViewMatrix, ftransform…): View3DGL asks for
    4.5 compatibility when a pack is on (shader_pack setting) — client-state arrays feed gl_Vertex, gl_Color, …
  - the block textures in one atlas (gtexture): 64 × 64 tiles of 16 px, one per texture layer;
  - per vertex: atlas uv, lightmap (gl_MultiTexCoord1, 0…240), colour (biome tint, vanilla AO in alpha),
    normal, mc_Entity (block.properties id, found from the texture's block), mc_midTexCoord, at_tangent;
  - SSA's distance terrain: the far terrain and the horizon tiles go through gbuffers_terrain too; the detail
    mask still hides what lies under the nearer terrain (a small wrapper around the pack's main()).
"""
import math
import os
import re
import time

import numpy as np
from PySide6.QtGui import QImage, QMatrix4x4
from PySide6.QtOpenGL import (QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat, QOpenGLShader,
                              QOpenGLShaderProgram, QOpenGLTexture)
from PySide6.QtCore import QSize

import shaderpack as sp

GL_TEXTURE_2D, GL_TEXTURE_3D = 0x0DE1, 0x806F
GL_FRAMEBUFFER, GL_READ_FRAMEBUFFER, GL_DRAW_FRAMEBUFFER = 0x8D40, 0x8CA8, 0x8CA9
GL_COLOR_ATTACHMENT0, GL_DEPTH_ATTACHMENT = 0x8CE0, 0x8D00
GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT = 0x4000, 0x0100
GL_TRIANGLES, GL_UNSIGNED_INT, GL_FLOAT, GL_SHORT, GL_UNSIGNED_BYTE, GL_BYTE = 0x0004, 0x1405, 0x1406, 0x1402, 0x1401, 0x1400
GL_DEPTH_TEST, GL_CULL_FACE, GL_BLEND, GL_LEQUAL, GL_NEAREST = 0x0B71, 0x0B44, 0x0BE2, 0x0203, 0x2600
GL_VERTEX_ARRAY, GL_COLOR_ARRAY, GL_NORMAL_ARRAY, GL_TEXTURE_COORD_ARRAY = 0x8074, 0x8076, 0x8075, 0x8078
GL_MODELVIEW, GL_PROJECTION, GL_TEXTURE = 0x1700, 0x1701, 0x1702
GL_TEXTURE0 = 0x84C0
GL_ALL_BARRIER_BITS = 0xFFFFFFFF
GL_TEXTURE_COMPARE_MODE, GL_COMPARE_REF_TO_TEXTURE, GL_TEXTURE_COMPARE_FUNC = 0x884C, 0x884E, 0x884D
GL_TEXTURE_MAX_LEVEL = 0x813D

TF = QOpenGLTexture.TextureFormat
FORMATS = {   # pack format name → (Qt texture format, GL internal format, pixel format, pixel type)
    "R8": TF.R8_UNorm, "RG8": TF.RG8_UNorm, "RGB8": TF.RGB8_UNorm, "RGBA8": TF.RGBA8_UNorm,
    "R16": TF.R16_UNorm, "RG16": TF.RG16_UNorm, "RGB16": TF.RGB16_UNorm, "RGBA16": TF.RGBA16_UNorm,
    "R16F": TF.R16F, "RG16F": TF.RG16F, "RGB16F": TF.RGB16F, "RGBA16F": TF.RGBA16F,
    "R32F": TF.R32F, "RG32F": TF.RG32F, "RGB32F": TF.RGB32F, "RGBA32F": TF.RGBA32F,
    "R11F_G11F_B10F": TF.RG11B10F, "RGB10_A2": TF.RGB10A2, "RGBA16_SNORM": TF.RGBA16_SNorm,
    "R8_SNORM": TF.R8_SNorm, "RG8_SNORM": TF.RG8_SNorm, "RGBA8_SNORM": TF.RGBA8_SNorm,
    "R32I": TF.R32I, "R32UI": TF.R32U, "RG16_SNORM": TF.RG16_SNorm, "RGB16_SNORM": TF.RGB16_SNorm,
}
GL_INTERNAL = {"RGBA16F": 0x881A, "RGBA32F": 0x8814, "R32F": 0x822E, "RG16F": 0x822F, "R16F": 0x822D,
               "RGBA8": 0x8058, "RGBA16": 0x805B, "R11F_G11F_B10F": 0x8C3A, "RGB16F": 0x881B}

# vertex format of the pack's meshes (48 bytes)
PVERT = np.dtype([("pos", np.float32, 3), ("uv", np.float32, 2), ("lm", np.int16, 2), ("col", np.uint8, 4),
                  ("nrm", np.int8, 4), ("mid", np.float32, 2), ("tan", np.int8, 4), ("ent", np.int16, 2)])
ATTR_TANGENT, ATTR_ENTITY, ATTR_MID, ATTR_BLOCK = 10, 11, 12, 13

ATLAS_TILES = 64                       # 64 x 64 tiles of 16 px: 1024 x 1024
_INSET = 0.25 / 16.0                   # a quarter texel inside each tile (no bleeding from the neighbours)
# (06/12) the colour alpha per AO level 0..3 (convert's float32 arithmetic) and the C converter
_ALPHA4 = (np.clip(0.45 + 0.55 * (np.clip(np.arange(4, dtype=np.int8).astype(np.float32), 0, 3) / 3.0), 0, 1)
           * 255).astype(np.uint8)
_PACK_NATIVE = None


def _pack_native():
    global _PACK_NATIVE
    if _PACK_NATIVE is None:
        L = None
        try:
            if not os.environ.get("SSA_PACK_PY"):
                import ctypes as ct
                import deco_core
                from world3d_mesh import VERT
                L = deco_core.native_lib()
                ok = (PVERT.itemsize == 48 and VERT.itemsize == 36
                      and [VERT.fields[f][1] for f in ("pos", "uv", "layer", "layer2", "tint", "nrm", "light")]
                      == [0, 12, 20, 22, 24, 28, 32]
                      and [PVERT.fields[f][1] for f in ("pos", "uv", "lm", "col", "nrm", "mid", "tan", "ent")]
                      == [0, 12, 20, 24, 28, 32, 40, 44])
                if L is not None and ok and hasattr(L, "w3_pack_convert"):
                    vp, i64 = ct.c_void_p, ct.c_int64
                    L.w3_pack_convert.argtypes = [vp, i64, vp, i64, vp, vp, vp, i64]
                    L.w3_pack_convert.restype = i64
                else:
                    L = None
        except Exception:
            L = None
        _PACK_NATIVE = L if L is not None else False
    return _PACK_NATIVE or None

BUFFER_ALIASES = {"gcolor": 0, "gdepth": 1, "gnormal": 2, "composite": 3, "gaux1": 4, "gaux2": 5, "gaux3": 6,
                  "gaux4": 7}


def stage_of(name):
    if name.startswith("deferred"):
        return "deferred"
    if name.startswith("composite") or name == "final":
        return "composite"
    if name.startswith("prepare"):
        return "prepare"
    if name.startswith("shadow"):
        return "shadow"
    if name.startswith("begin"):
        return "begin"
    return "gbuffers"


def _mc_consts():
    """The named constants OptiFine / Iris define for custom uniforms (biome ids, categories, precipitation)."""
    cats = ["NONE", "TAIGA", "EXTREME_HILLS", "JUNGLE", "MESA", "PLAINS", "SAVANNA", "ICY", "THE_END", "BEACH",
            "FOREST", "OCEAN", "DESERT", "RIVER", "SWAMP", "MUSHROOM", "NETHER", "MOUNTAIN", "UNDERGROUND"]
    out = {f"CAT_{c}": i for i, c in enumerate(cats)}
    out.update(PPT_NONE=0, PPT_RAIN=1, PPT_SNOW=2)
    try:
        from colormaps import BIOME_NAME_TO_ID
        for name, bid in BIOME_NAME_TO_ID.items():
            out.setdefault("BIOME_" + name.upper(), int(bid) + 1)        # 0 stays "no biome"
    except Exception:       # noqa: BLE001
        pass
    out.setdefault("BIOME_PLAINS", 2)
    return out


_MC_CONSTS = _mc_consts()


def _vec4_const(c, name, default):
    """const vec4 NAME = vec4(a, b, c, d) / vec4(a) from the pack's consts, else default."""
    v = c.get(name)
    if not v:
        return default
    nums = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", re.sub(r"^\s*vec4\s*\(", "", str(v[1])))
    try:
        x = [float(n) for n in nums[:4]]
    except ValueError:
        return default
    if len(x) == 1:
        return (x[0],) * 4
    return tuple(x + list(default[len(x):]))[:4] if x else default


def _mat_cols(m):
    """numpy 4x4 (row-major maths) → tuple of columns (the GLSL / custom uniform indexing M[col][row])."""
    return tuple(tuple(float(m[r, c]) for r in range(4)) for c in range(4))


def _qm(m):
    return QMatrix4x4(*[float(x) for x in np.asarray(m, np.float64).reshape(-1)])


def _rot(axis, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    x, y, z = axis
    m = np.eye(4)
    m[:3, :3] = [[c + x * x * (1 - c), x * y * (1 - c) - z * s, x * z * (1 - c) + y * s],
                 [y * x * (1 - c) + z * s, c + y * y * (1 - c), y * z * (1 - c) - x * s],
                 [z * x * (1 - c) - y * s, z * y * (1 - c) + x * s, c + z * z * (1 - c)]]
    return m


def _trans(t):
    m = np.eye(4)
    m[:3, 3] = t
    return m


def _ortho(l, r, b, t, n, f):
    m = np.zeros((4, 4))
    m[0, 0] = 2 / (r - l)
    m[1, 1] = 2 / (t - b)
    m[2, 2] = -2 / (f - n)
    m[0, 3] = -(r + l) / (r - l)
    m[1, 3] = -(t + b) / (t - b)
    m[2, 3] = -(f + n) / (f - n)
    m[3, 3] = 1
    return m


def celestial_angle(world_time):
    """Minecraft's sky angle (0 noon … 0.5 midnight) from the time of day in ticks."""
    f = (world_time / 24000.0 - 0.25) % 1.0
    return f * 2.0 / 3.0 + (0.5 - math.cos(f * math.pi) / 2.0) / 3.0


# ── block ids from the texture names ────────────────────────────────────────
_SUFFIX = re.compile(r"_(top|bottom|side|front|back|end|inner|outer|overlay|still|flow|stage\d+|\d+|on|off|lit|"
                     r"open|closed|base|head|foot|stem|pivot|particle|tip|frustum|middle|merge|plant|tips?|"
                     r"upper|lower|snow|bloom|occupied|empty|full)$")


def entity_for_ref(ref, names, states):
    """The block.properties id of the block a texture belongs to (best guess from its name), or 0."""
    n = ref.split("/")[-1]
    tries = [n]
    m = n
    for _ in range(3):
        m2 = _SUFFIX.sub("", m)
        if m2 == m:
            break
        m = m2
        tries.append(m)
    for t in (n.replace("_top", "") if n.endswith("_top") else None,):
        if t:
            tries.append(t)
    half = "upper" if n.endswith("_top") else "lower" if n.endswith("_bottom") else None
    for t in tries:
        if half and (t, "half", half) in states:
            return states[(t, "half", half)]
        if t in names:
            return names[t]
        for suf in ("s", "_block", "_planks"):
            if t + suf in names:
                return names[t + suf]
    return 0


class PackRenderer:
    """Holds the pack's GL objects; render(gl) draws a frame of View3DGL with them."""

    def __init__(self, pack):
        self.pack = pack
        self.error = ""
        self.ready = False
        self.progs = {}             # name → _Prog
        self.size = None
        self.frame = 0
        self.t0 = time.time()
        self.last = time.time()
        self.state = {}             # smooth() states of the custom uniforms
        self.prev_view = None
        self.prev_proj = None
        self.prev_cam = None
        self._ent_names, self._ent_states = pack.block_ids()
        self._ent_cache = {}
        self.water_id = self._ent_names.get("water", 0)
        self.lava_id = self._ent_names.get("lava", 0)
        self.leaves_id = self._ent_names.get("oak_leaves", 0)
        self.plant_id = self._ent_names.get("short_grass", self._ent_names.get("grass", 0))
        self.custom = pack.custom_uniforms()
        self.props = pack.properties()

    # ── meshes (any thread) ──────────────────────────────────────────────
    def layer_entity(self, models, layer):
        e = self._ent_cache.get(layer)
        if e is None:
            refs = getattr(models, "refs", None)
            ref = refs[layer] if refs is not None and 0 <= layer < len(refs) else ""
            if ref.startswith("ssa_avg:"):            # (04/12) a far cell's plain colour: its block's entity
                ref = ref[8:]
            e = entity_for_ref(ref, self._ent_names, self._ent_states) if ref else 0
            self._ent_cache[layer] = e
        return e

    def convert(self, verts, models, water=False):
        """SSA's vertices (world3d_mesh.VERT) → the pack's (PVERT): atlas uv, lightmap, AO in the colour alpha,
        block ids; the overlay layer (grass sides) as a second quad drawn after, as the game does."""
        n = len(verts)
        if n == 0:
            return np.zeros(0, PVERT)
        out = self._convert_c(verts, models)          # (06/12) the same in C (3 s of the opening in numpy)
        if out is not None:
            return out
        from world3d_mesh import NO_LAYER, FL_TINT_OVERLAY, FL_LEAVES, FL_PLANT, FL_LAVA, FL_WATER
        q = n // 4
        v = verts[:q * 4]
        uv = v["uv"].reshape(q, 4, 2).astype(np.float64)
        lo = uv.min(axis=1, keepdims=True)
        rng = uv.max(axis=1, keepdims=True) - lo
        big = rng > 1.0001                      # repeated textures (distant cells): one texture, stretched
        uv = np.where(big, (uv - lo) / np.maximum(rng, 1e-6), uv)
        uv = np.where(~big & ((lo < -1e-4) | (lo + rng > 1.0001)), uv - np.floor(lo), uv)
        uv = np.clip(uv, 0.0, 1.0).reshape(-1, 2)
        flags = v["tint"][:, 3]
        layer = v["layer"].astype(np.int64)
        layer2 = v["layer2"].astype(np.int64)
        has2 = layer2 != NO_LAYER
        tint_ov = (flags & FL_TINT_OVERLAY) != 0

        def build(lay, white_mask):
            out = np.zeros(len(v), PVERT)
            out["pos"] = v["pos"]
            col, row = lay % ATLAS_TILES, lay // ATLAS_TILES
            u = (col + _INSET + uv[:, 0] * (1 - 2 * _INSET)) / ATLAS_TILES
            w = (row + _INSET + uv[:, 1] * (1 - 2 * _INSET)) / ATLAS_TILES
            out["uv"][:, 0] = u
            out["uv"][:, 1] = w
            out["mid"][:, 0] = (col + 0.5) / ATLAS_TILES
            out["mid"][:, 1] = (row + 0.5) / ATLAS_TILES
            li = v["light"].astype(np.int32)
            out["lm"][:, 0] = li[:, 1] * 240 // 255           # block light
            out["lm"][:, 1] = li[:, 0] * 240 // 255           # sky light
            rgb = v["tint"][:, :3].copy()
            rgb[white_mask] = 255
            out["col"][:, :3] = rgb
            ao = np.clip(v["nrm"][:, 3].astype(np.float32), 0, 3) / 3.0
            out["col"][:, 3] = (np.clip(0.45 + 0.55 * ao, 0, 1) * 255).astype(np.uint8)
            nr = v["nrm"][:, :3]
            out["nrm"][:, :3] = nr
            t = np.zeros((len(v), 4), np.int8)
            ny = np.abs(nr[:, 1]) > 60
            nx = np.abs(nr[:, 0]) > 60
            t[ny, 0] = 127
            t[nx, 2] = np.where(nr[nx, 0] > 0, -127, 127)
            other = ~(ny | nx)
            t[other, 0] = np.where(nr[other, 2] > 0, 127, -127)
            t[:, 3] = 127
            out["tan"] = t
            uq, inv = np.unique(lay, return_inverse=True)
            e = np.array([self.layer_entity(models, int(x)) for x in uq], np.int64)[inv]
            e = np.where((e == 0) & ((flags & FL_WATER) != 0), self.water_id, e)
            e = np.where((e == 0) & ((flags & FL_LAVA) != 0), self.lava_id, e)
            e = np.where((e == 0) & ((flags & FL_LEAVES) != 0), self.leaves_id, e)
            e = np.where((e == 0) & ((flags & FL_PLANT) != 0), self.plant_id, e)
            out["ent"][:, 0] = e.astype(np.int16)
            return out
        base = build(layer, tint_ov & has2)
        if not has2.any():
            return base
        # the overlays: their own quads (whole quads only), tinted when the flag says the tint is theirs
        qmask = has2.reshape(q, 4).all(axis=1)
        idx = np.repeat(qmask, 4)
        ov = build(np.where(has2, layer2, layer), ~tint_ov)[idx]
        return np.concatenate([base, ov])

    def _convert_c(self, verts, models):
        """(06/12) convert() by the terrain lib (world3d_native.c w3_pack_convert, byte for byte the numpy one;
        the GIL is released meanwhile), or None (an older lib: numpy)."""
        L = _pack_native()
        if L is None or verts.dtype.itemsize != 36:
            return None
        from world3d_mesh import NO_LAYER
        q = len(verts) // 4
        if q == 0:
            return np.zeros(0, PVERT)
        v = np.ascontiguousarray(verts[:q * 4])
        lay, lay2 = v["layer"], v["layer2"]
        has2 = lay2 != NO_LAYER
        l2 = lay2[has2]
        m = max(int(lay.max()), int(l2.max()) if len(l2) else 0) + 1
        pres = np.zeros(m, bool)
        pres[lay] = True
        pres[l2] = True
        lut = np.zeros(m, np.int64)
        for x in np.flatnonzero(pres).tolist():
            lut[x] = self.layer_entity(models, x)
        nov = int(has2.reshape(q, 4).all(axis=1).sum())
        out = np.empty(q * 4 + nov * 4, PVERT)
        ids = np.array([self.water_id, self.lava_id, self.leaves_id, self.plant_id], np.int64)
        k = L.w3_pack_convert(v.ctypes.data, q * 4, lut.ctypes.data, m, _ALPHA4.ctypes.data, ids.ctypes.data,
                              out.ctypes.data, len(out))
        return out if k == len(out) else None

    # ── GL setup ─────────────────────────────────────────────────────────
    def init(self, gl):
        """Compiles the programs and makes the custom textures (GL context current)."""
        self.f = gl.f
        self.world = "world0"
        try:
            self._compile_all(gl)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.error = f"shader pack: {e}"
            return False
        self._make_static_textures(gl)
        self._make_quad()
        self.ready = True
        return True

    def _make_quad(self):
        """The full-screen quad of the passes: gl_Vertex and gl_MultiTexCoord0 over [0, 1]², as the game draws."""
        from PySide6.QtOpenGL import QOpenGLVertexArrayObject, QOpenGLBuffer
        from shiboken6 import VoidPtr
        f = self.f
        q = np.array([0, 0, 0, 0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 1, 0, 0, 0, 0, 0, 1, 1, 0, 1, 1, 0, 1, 0, 0, 1],
                     np.float32)
        self.quad_vao = QOpenGLVertexArrayObject()
        self.quad_vao.create()
        self.quad_vao.bind()
        self.quad_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.quad_vbo.create()
        self.quad_vbo.bind()
        self.quad_vbo.allocate(q.tobytes(), q.nbytes)
        f.glEnableClientState(GL_VERTEX_ARRAY)
        f.glVertexPointer(3, GL_FLOAT, 20, VoidPtr(0))
        f.glClientActiveTexture(GL_TEXTURE0)
        f.glEnableClientState(GL_TEXTURE_COORD_ARRAY)
        f.glTexCoordPointer(2, GL_FLOAT, 20, VoidPtr(12))
        self.quad_vao.release()
        self.quad_vbo.release()

    def _draw_quad(self):
        f = self.f
        f.glMatrixMode(GL_PROJECTION)
        f.glLoadMatrixf(_glmat(_ortho(0, 1, 0, 1, -1, 1)))
        f.glMatrixMode(GL_MODELVIEW)
        f.glLoadIdentity()
        f.glMatrixMode(GL_TEXTURE)
        f.glLoadIdentity()
        f.glMatrixMode(GL_MODELVIEW)
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 6)
        self.quad_vao.release()

    def _program_names(self):
        p = self.pack
        names = []
        for f in p.files():
            if f.startswith(self.world + "/") and f.count("/") == 1:
                stem, ext = f.split("/")[1].rsplit(".", 1) if "." in f else (f, "")
                if ext in ("vsh", "fsh", "csh") and stem not in names:
                    names.append(stem)
        return names

    @staticmethod
    def _wanted(names):
        return ["shadow", "prepare", "gbuffers_terrain", "gbuffers_water", "final"] + \
            [n for n in names if re.fullmatch(r"(deferred|composite)\d*(_[a-z])?", n)]

    def _compile_all(self, gl):
        p = self.pack
        names = self._program_names()
        want = self._wanted(names)
        self.consts = {}
        self.order = {"deferred": [], "composite": []}
        retried = False
        while True:
            failed = []
            self.progs = {}
            for n in want:
                if n not in names or not p.program_enabled(self.world, n):
                    continue
                pr = _Prog(self, n)
                if not pr.ok:
                    failed.append((n, pr.log))
                    continue
                self.progs[n] = pr
                self.consts.update(pr.consts)
            # a compute program a GPU can't run (e.g. too much shared memory): its option off, once
            bad = [n for n, _ in failed if n.endswith("_a") or n.endswith("_b")]
            if bad and not retried and "SH_SKYLIGHT" in p.option_defaults():
                print("[shaderpack] compute failed:", bad, "— SH_SKYLIGHT off")
                p.option_overrides["SH_SKYLIGHT"] = False
                retried = True
                continue
            for n, log in failed:
                print(f"[shaderpack] {n} failed:\n{log[:2000]}")
            if "gbuffers_terrain" not in self.progs or "final" not in self.progs and "composite" not in self.progs:
                raise RuntimeError("the pack's main programs don't compile: " + ", ".join(n for n, _ in failed))
            break
        for kind in ("deferred", "composite"):
            ks = [n for n in self.progs if re.fullmatch(kind + r"\d*(_[a-z])?", n)]

            def key(n):
                m = re.fullmatch(kind + r"(\d*)(_([a-z]))?", n)
                return (int(m.group(1) or 0), 0 if m.group(3) else 1, m.group(3) or "")
            self.order[kind] = sorted(ks, key=key)
        # settings from the consts (any program)
        c = self.consts

        def cval(name, default, typ=float):
            v = c.get(name)
            if v is None:
                return default
            try:
                return typ(eval(v[1].replace("f", "") if typ is float else v[1], {"__builtins__": {}}, {}))
            except Exception:
                return default
        self.shadow_res = int(cval("shadowMapResolution", 2048, int))
        self.shadow_dist = cval("shadowDistance", 128.0)
        self.sun_path_rot = cval("sunPathRotation", 0.0)
        self.shadow_interval = cval("shadowIntervalSize", 2.0)
        self.noise_res = int(cval("noiseTextureResolution", 256, int))
        self.shadow_hw = str(c.get("shadowHardwareFiltering", ("", "false"))[1]) == "true" or \
            str(c.get("shadowHardwareFiltering1", ("", "false"))[1]) == "true"

    def _make_static_textures(self, gl):
        f = self.f
        self.tex_custom = {}            # (stage, name) → (QOpenGLTexture, target)
        props = self.props
        for k, v in props.items():
            m = re.fullmatch(r"texture\.(\w+)\.(\w+)(?:\.\d+)?", k)
            if k == "texture.noise":
                t = self._load_texture(gl, v)
                if t:
                    self.tex_custom[("*", "noisetex")] = t
            elif m:
                t = self._load_texture(gl, v)
                if t:
                    self.tex_custom[(m.group(1), m.group(2))] = t
        if ("*", "noisetex") not in self.tex_custom:
            rng = np.random.default_rng(1)
            a = rng.integers(0, 256, (self.noise_res, self.noise_res, 4), np.uint8)
            self.tex_custom[("*", "noisetex")] = (self._tex2d(a, linear=True), GL_TEXTURE_2D)
        # the atlas, and the default normal / specular / lightmap textures
        self.atlas = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
        self.atlas.setFormat(TF.RGBA8_UNorm)
        self.atlas.setSize(ATLAS_TILES * 16, ATLAS_TILES * 16)
        self.atlas.setMipLevels(5)
        self.atlas.allocateStorage()
        self.atlas.setMinMagFilters(QOpenGLTexture.Filter.NearestMipMapLinear, QOpenGLTexture.Filter.Nearest)
        self.atlas.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
        self.atlas.bind()
        f.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAX_LEVEL, 4)
        self.atlas.release()
        self._atlas_layers = 0
        self._atlas_models = None
        self.tex_normals = self._tex2d(np.full((4, 4, 4), (128, 128, 255, 255), np.uint8))
        self.tex_specular = self._tex2d(np.zeros((4, 4, 4), np.uint8))
        lm = np.zeros((16, 16, 4), np.uint8)
        for i in range(16):
            for j in range(16):
                lm[j, i] = (min(255, int(255 * max(i, j) / 15)),) * 3 + (255,)
        self.tex_lightmap = self._tex2d(lm, linear=True)
        self.tex_white = self._tex2d(np.full((4, 4, 4), 255, np.uint8))

    def _tex2d(self, a, linear=False):
        a = np.ascontiguousarray(a)
        t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
        t.setFormat(TF.RGBA8_UNorm)
        t.setSize(a.shape[1], a.shape[0])
        t.allocateStorage()
        t.setData(QOpenGLTexture.PixelFormat.RGBA, QOpenGLTexture.PixelType.UInt8, a.tobytes())
        flt = QOpenGLTexture.Filter.Linear if linear else QOpenGLTexture.Filter.Nearest
        t.setMinMagFilters(flt, flt)
        t.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
        return t

    def _load_texture(self, gl, spec):
        """texture.<stage>.<name> = path [TEXTURE_3D fmt w h d pixfmt type] (raw), a .png, or minecraft:…"""
        parts = spec.split()
        path = parts[0]
        try:
            if path.startswith("minecraft:"):
                models = gl.models
                a = getattr(models, "a", None)
                img = None
                if a is not None:
                    rel = path.split(":", 1)[1]
                    data = a.read(f"assets/minecraft/{rel}") if hasattr(a, "read") else None
                    if data:
                        img = QImage.fromData(data)
                if img is None or img.isNull():
                    return None
                return (self._qimage_tex(img), GL_TEXTURE_2D)
            data = self.pack.read_bytes(path.lstrip("/"))
            if data is None:
                return None
            if len(parts) >= 7 and parts[1] in ("TEXTURE_3D", "TEXTURE_2D", "TEXTURE_1D"):
                return self._raw_texture(parts, data)
            img = QImage.fromData(data)
            if img.isNull():
                return None
            return (self._qimage_tex(img), GL_TEXTURE_2D)
        except Exception as e:
            print(f"[shaderpack] texture {spec}: {e}")
            return None

    def _qimage_tex(self, img):
        img = img.convertToFormat(QImage.Format.Format_RGBA8888)
        a = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(img.height(),
                                                                                        img.bytesPerLine() // 4, 4)
        return self._tex2d(a[:, :img.width()].copy(), linear=True)

    def _raw_texture(self, parts, data):
        target, fmt = parts[1], parts[2]
        dims = [int(x) for x in parts[3:-2]]
        pixfmt, ptype = parts[-2], parts[-1]
        PF = QOpenGLTexture.PixelFormat
        PT = QOpenGLTexture.PixelType
        pf = {"RED": PF.Red, "RG": PF.RG, "RGB": PF.RGB, "RGBA": PF.RGBA, "BGRA": PF.BGRA}.get(pixfmt, PF.RGBA)
        pt = {"UNSIGNED_BYTE": PT.UInt8, "HALF_FLOAT": PT.Float16, "FLOAT": PT.Float32, "BYTE": PT.Int8,
              "UNSIGNED_SHORT": PT.UInt16}.get(ptype, PT.UInt8)
        tgt = {"TEXTURE_3D": QOpenGLTexture.Target.Target3D, "TEXTURE_2D": QOpenGLTexture.Target.Target2D,
               "TEXTURE_1D": QOpenGLTexture.Target.Target1D}[target]
        t = QOpenGLTexture(tgt)
        t.setFormat(FORMATS.get(fmt, TF.RGBA8_UNorm))
        if len(dims) == 3:
            t.setSize(*dims)
        elif len(dims) == 2:
            t.setSize(*dims)
        else:
            t.setSize(dims[0])
        t.allocateStorage(pf, pt)
        self.f.glPixelStorei(0x0CF5, 1)
        t.setData(pf, pt, data)
        t.setMinMagFilters(QOpenGLTexture.Filter.Linear, QOpenGLTexture.Filter.Linear)
        t.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
        return (t, GL_TEXTURE_3D if target == "TEXTURE_3D" else GL_TEXTURE_2D)

    def update_atlas(self, models):
        imgs = getattr(models, "images", None)
        if imgs is None:
            return
        if models is not self._atlas_models:
            self._atlas_models = models
            self._atlas_layers = 0
        n = min(len(imgs), ATLAS_TILES * ATLAS_TILES)
        if n == self._atlas_layers:
            return
        f = self.f
        self.atlas.bind()
        f.glPixelStorei(0x0CF5, 1)
        for i in range(self._atlas_layers, n):
            lev = imgs[i].astype(np.float32) / 255.0
            a0 = lev[..., 3:4]
            avg = (lev[..., :3] * a0).sum((0, 1), keepdims=True) / max(float(a0.sum()), 1e-4)
            lev[..., :3] = np.where(a0 > 0.01, lev[..., :3], avg)
            col, row = i % ATLAS_TILES, i // ATLAS_TILES
            for k in range(5):
                sz = 16 >> k
                data = (np.clip(lev, 0, 1) * 255 + 0.5).astype(np.uint8)
                f.glTexSubImage2D(GL_TEXTURE_2D, k, col * sz, row * sz, sz, sz, 0x1908, GL_UNSIGNED_BYTE,
                                  data.tobytes())
                if sz > 1:
                    a = lev[..., 3:4]
                    c = lev[..., :3] * a
                    a2 = a.reshape(sz // 2, 2, sz // 2, 2, 1).mean((1, 3))
                    c2 = c.reshape(sz // 2, 2, sz // 2, 2, 3).mean((1, 3)) / np.maximum(a2, 1e-4)
                    lev = np.concatenate([c2, np.clip(a2 * 1.35, 0, 1)], axis=-1)
        self.atlas.release()
        self._atlas_layers = n

    # ── buffers ──────────────────────────────────────────────────────────
    def _ensure_buffers(self, w, h):
        if self.size == (w, h):
            return
        self.size = (w, h)
        c = self.consts
        props = self.props
        self.fbos = getattr(self, "fbos", {})
        self.bufs = {}
        for i in range(16):
            fmt = c.get(f"colortex{i}Format", ("int", "RGBA8"))[1]
            if i < 8:
                alias = [k for k, v in BUFFER_ALIASES.items() if v == i]
                for al in alias:
                    if f"{al}Format" in c:
                        fmt = c[f"{al}Format"][1]
            sz = props.get(f"size.buffer.colortex{i}")
            bw, bh = w, h
            if sz:
                a, b = (float(x) for x in sz.split()[:2])
                if a <= 2.0 and b <= 2.0 and ("." in sz):
                    bw, bh = max(1, int(w * a)), max(1, int(h * b))
                else:
                    bw, bh = int(a), int(b)
            mip = str(c.get(f"colortex{i}MipmapEnabled", ("", "false"))[1]) == "true"
            clear = str(c.get(f"colortex{i}Clear", ("", "true"))[1]) != "false"
            ccol = _vec4_const(c, f"colortex{i}ClearColor", (0.0, 0.0, 0.0, 0.0))
            self.bufs[i] = _Buffer(self, i, fmt, bw, bh, mip, clear, ccol)
        self.depth0 = self._depth_tex(w, h)
        self.depth1 = self._depth_tex(w, h)
        self.depth2 = self.depth1
        r = self.shadow_res
        self.shadow0 = self._depth_tex(r, r, shadow=True)
        self.shadow1 = self._depth_tex(r, r, shadow=True)
        self.shadowcol = [_Buffer(self, 100 + k, "RGBA8", r, r, False, True, (1.0, 1.0, 1.0, 1.0)) for k in range(2)]

    def _depth_tex(self, w, h, shadow=False):
        t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
        t.setFormat(TF.D32F)
        t.setSize(w, h)
        t.allocateStorage(QOpenGLTexture.PixelFormat.Depth, QOpenGLTexture.PixelType.Float32)
        flt = QOpenGLTexture.Filter.Linear if shadow else QOpenGLTexture.Filter.Nearest
        t.setMinMagFilters(flt, flt)
        t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        return t

    def _fbo(self, w, h):
        k = (w, h)
        fb = self.fbos.get(k)
        if fb is None:
            ff = QOpenGLFramebufferObjectFormat()
            ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
            fb = QOpenGLFramebufferObject(QSize(w, h), ff)
            self.fbos[k] = fb
        return fb

    def _bind_targets(self, color_texs, depth=None, w=None, h=None):
        """Binds an FBO with these colour textures (and depth texture), sets the draw buffers and the viewport."""
        f = self.f
        fb = self._fbo(w, h)
        fb.bind()
        for k in range(8):
            tid = color_texs[k].textureId() if k < len(color_texs) else 0
            f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0 + k, GL_TEXTURE_2D, tid, 0)
        f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D,
                                 depth.textureId() if depth is not None else 0, 0)
        n = len(color_texs)
        f.glDrawBuffers(n, [GL_COLOR_ATTACHMENT0 + k for k in range(n)]) if n else f.glDrawBuffers(1, [0])
        f.glViewport(0, 0, w, h)
        return fb

    # ── a frame ──────────────────────────────────────────────────────────
    def render(self, gl, w, h, default_fbo):
        if not self.ready:
            return
        f = self.f
        now = time.time()
        dt = min(max(now - self.last, 1e-4), 0.25)
        self.last = now
        self._ensure_buffers(w, h)
        self.update_atlas(gl.models)
        env = self._uniforms(gl, w, h, dt)
        self.env = env
        self._stopped = False
        f.glDisable(GL_BLEND)
        # shadow
        if "shadow" in self.progs:
            self._shadow_pass(gl, env)
        # prepare
        self._fullscreen_passes(["prepare"] if "prepare" in self.progs else [], env)
        # gbuffers: clear, solid terrain
        for b in self.bufs.values():
            if b.clear:
                b.clear_cur()
        fb = None
        tp = self.progs.get("gbuffers_terrain")
        if tp is not None:
            targets = [self.bufs[i].cur_tex() for i in tp.drawbuffers]
            fb = self._bind_targets(targets, self.depth0, w, h)
        else:
            fb = self._bind_targets([], self.depth0, w, h)
        f.glClearDepth(1.0)
        f.glClear(GL_DEPTH_BUFFER_BIT)
        f.glEnable(GL_DEPTH_TEST)
        f.glDepthFunc(GL_LEQUAL)
        f.glEnable(GL_CULL_FACE)
        if tp is not None:
            self._draw_chunks(gl, tp, env, water=False, stage=8)
        for i in (tp.drawbuffers if tp else []):
            self.bufs[i].dirty = True
        fb.release()
        # depth before the translucents
        self._copy_depth(self.depth0, self.depth1, w, h)
        # deferred
        f.glDisable(GL_DEPTH_TEST)
        f.glDisable(GL_CULL_FACE)
        self._fullscreen_passes(self.order["deferred"], env)
        # translucent
        wp = self.progs.get("gbuffers_water")
        if wp is not None:
            targets = [self.bufs[i].cur_tex() for i in wp.drawbuffers]
            fb = self._bind_targets(targets, self.depth0, w, h)
            f.glEnable(GL_DEPTH_TEST)
            f.glDepthFunc(GL_LEQUAL)
            f.glDisable(GL_CULL_FACE)
            self._draw_chunks(gl, wp, env, water=True, stage=17)
            for i in wp.drawbuffers:
                self.bufs[i].dirty = True
            fb.release()
            f.glDisable(GL_DEPTH_TEST)
        # composite + final
        self._fullscreen_passes(self.order["composite"], env)
        fp = self.progs.get("final")
        f.glBindFramebuffer(GL_FRAMEBUFFER, default_fbo)
        f.glViewport(0, 0, w, h)
        if fp is not None and not self._stopped:
            self._run_fullscreen(fp, env, to_default=True)
        dbg = os.environ.get("SSA_PACK_SHOW")
        if dbg:
            self._debug_show(dbg, default_fbo, w, h)
        self.prev_view, self.prev_proj, self.prev_cam = env["_view"], env["_proj"], np.array(gl.cam)
        self.frame += 1

    def _debug_show(self, name, default_fbo, w, h):
        """SSA_PACK_SHOW=colortex3 / depthtex0 / shadowtex0: that texture on the screen (tests)."""
        f = self.f
        if not hasattr(self, "_dbgp"):
            pr = QOpenGLShaderProgram()
            pr.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, "#version 330 core\nout vec2 uv;\n"
                                       "void main(){vec2 p=vec2((gl_VertexID<<1)&2,gl_VertexID&2);uv=p;"
                                       "gl_Position=vec4(p*2.0-1.0,0.0,1.0);}")
            pr.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, "#version 330 core\nin vec2 uv;"
                                       "uniform sampler2D t;uniform float sc;uniform int ch;out vec4 o;void main(){vec4 c=texture(t,uv);"
                                       "if(ch>=0){float v=floor(c[ch]*65535.0+0.5);o=vec4(floor(v/256.0)/255.0,"
                                       "mod(v,256.0)/255.0,0.0,1.0);return;}"
                                       "o=vec4(abs(c.rgb)*sc,1.0);}")
            pr.link()
            self._dbgp = pr
        m = re.fullmatch(r"colortex(\d+)", name)
        tex = self.bufs[int(m.group(1))].cur_tex() if m else {"depthtex0": self.depth0, "depthtex1": self.depth1,
                                                               "shadowtex0": self.shadow0}.get(name, self.depth0)
        f.glBindFramebuffer(GL_FRAMEBUFFER, default_fbo)
        f.glViewport(0, 0, w, h)
        self._dbgp.bind()
        f.glActiveTexture(GL_TEXTURE0)
        f.glBindTexture(GL_TEXTURE_2D, tex.textureId())
        self._dbgp.setUniformValue1i("t", 0)
        import os
        if os.environ.get("SSA_PACK_PROBE"):            # tests: print texels (needs PyOpenGL)
            try:
                from OpenGL import GL as _G
                a = np.asarray(_G.glGetTexImage(GL_TEXTURE_2D, 0, _G.GL_RGBA, _G.GL_FLOAT))
                tw, th = (tex.width(), tex.height())
                a = a.reshape(th, tw, 4)
                print("probe", name, a.shape)
                for p in os.environ["SSA_PACK_PROBE"].split(";"):
                    x, y = (int(v) for v in p.split(","))
                    print("  ", (x, y), a[y, x])
            except Exception as ex:      # noqa: BLE001
                print("probe failed", ex)
        self._dbgp.setUniformValue1f("sc", float(os.environ.get("SSA_PACK_SCALE", "1")))
        self._dbgp.setUniformValue1i("ch", int(os.environ.get("SSA_PACK_UNPACK", "-1")))
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self._dbgp.release()

    def _copy_depth(self, src, dst, w, h):
        f = self.f
        a = self._fbo(w, h)
        a.bind()
        for k in range(8):
            f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0 + k, GL_TEXTURE_2D, 0, 0)
        f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, src.textureId(), 0)
        f.glCopyImageSubData(src.textureId(), GL_TEXTURE_2D, 0, 0, 0, 0, dst.textureId(), GL_TEXTURE_2D, 0, 0, 0, 0,
                             w, h, 1)
        a.release()

    def _fullscreen_passes(self, names, env):
        stop = os.environ.get("SSA_PACK_STOP")                 # tests: the pipeline up to that program only
        for n in names:
            pr = self.progs.get(n)
            if pr is None or self._stopped:
                continue
            if pr.compute:
                self._run_compute(pr, env)
            else:
                self._run_fullscreen(pr, env)
            if stop and n == stop:
                self._stopped = True

    def _run_fullscreen(self, pr, env, to_default=False):
        written = [] if to_default else list(pr.drawbuffers or [0])
        for b in self.bufs.values():
            if b.mip and b.dirty:
                b.make_mips()
        if not to_default:
            texs = [self.bufs[i].alt_tex() for i in written]
            w, h = self.bufs[written[0]].w, self.bufs[written[0]].h
            fb = self._bind_targets(texs, None, w, h)
        pr.bind(env, stage_of(pr.name))
        self._draw_quad()
        pr.release()
        if not to_default:
            fb.release()
            for i in written:
                self.bufs[i].flip()
            for k, v in self.props.items():
                m = re.fullmatch(rf"flip\.{pr.name}\.colortex(\d+)", k)
                if m and v.strip() == "true" and int(m.group(1)) not in written:
                    self.bufs[int(m.group(1))].flip()

    def _run_compute(self, pr, env):
        f = self.f
        pr.bind(env, stage_of(pr.name))
        gx, gy, gz = pr.groups
        f.glDispatchCompute(gx, gy, gz)
        f.glMemoryBarrier(GL_ALL_BARRIER_BITS)
        pr.release()
        for i in pr.images:
            self.bufs[i].dirty = True

    def _shadow_pass(self, gl, env):
        f = self.f
        pr = self.progs["shadow"]
        r = self.shadow_res
        fb = self._bind_targets([self.shadowcol[0].cur_tex(), self.shadowcol[1].cur_tex()][:max(1, len(pr.drawbuffers or [0]))],
                                self.shadow0, r, r)
        f.glClearColor(*_vec4_const(self.consts, "shadowcolor0ClearColor", (1.0, 1.0, 1.0, 1.0)))
        f.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        f.glEnable(GL_DEPTH_TEST)
        f.glDepthFunc(GL_LEQUAL)
        f.glDisable(GL_CULL_FACE)
        self._draw_chunks(gl, pr, env, water=False, stage=8, shadow=True)
        fb.release()
        self._copy_depth(self.shadow0, self.shadow1, r, r)
        fb = self._bind_targets([self.shadowcol[0].cur_tex()], self.shadow0, r, r)
        self._draw_chunks(gl, pr, env, water=True, stage=17, shadow=True)
        fb.release()
        f.glDisable(GL_DEPTH_TEST)

    def _draw_chunks(self, gl, pr, env, water, stage, shadow=False):
        f = self.f
        pr.bind(env, "shadow" if shadow else "gbuffers")
        pr.set1i("renderStage", stage)
        cam = np.asarray(gl.cam, np.float64)
        view = env["_shadow_view"] if shadow else env["_view"]
        proj = env["_shadow_proj"] if shadow else env["_proj"]
        f.glMatrixMode(GL_PROJECTION)
        f.glLoadMatrixf(_glmat(proj))
        f.glMatrixMode(GL_TEXTURE)
        f.glLoadIdentity()
        f.glMatrixMode(GL_MODELVIEW)
        reach = self.shadow_dist * 1.5 + 64 if shadow else None
        for ch in gl.chunks.values():
            vao = ch.pwvao if water else ch.pvao
            n = ch.pwn if water else ch.pn
            if vao is None or not n:
                continue
            o = ch.origin - cam
            hs = ch.size / 2
            if shadow:
                if ch.lod == 2 or abs(o[0] + hs) > reach + hs or abs(o[2] + hs) > reach + hs:
                    continue
            else:
                if math.hypot(o[0] + hs, o[2] + hs) > gl.far + ch.size:
                    continue
            f.glLoadMatrixf(_glmat(view @ _trans(o)))
            pr.set1f("ssa_lod", float(ch.lod))
            pr.set3f("ssa_offset", float(o[0]), float(o[1]), float(o[2]))
            vao.bind()
            f.glDrawElements(GL_TRIANGLES, n * 6, GL_UNSIGNED_INT, _vp0())
            vao.release()
        pr.release()

    # ── uniforms ─────────────────────────────────────────────────────────
    def _uniforms(self, gl, w, h, dt):
        cam = np.asarray(gl.cam, np.float64)
        fwd = gl.forward()
        from qtui.view3d_gl import look_dir, perspective
        view = look_dir(fwd)
        near, far = 0.05, max(gl.far * 1.6 + 200.0, 512.0)
        proj = perspective(gl.fov, w / max(h, 1), near, far)
        inv_view, inv_proj = np.linalg.inv(view), np.linalg.inv(proj)
        tod = gl.time_of_day
        world_time = int(((tod - 0.25) % 1.0) * 24000) % 24000
        ang = celestial_angle(world_time)
        sun_angle = ang + 0.25 if ang < 0.75 else ang - 0.75
        shadow_angle = sun_angle if sun_angle <= 0.5 else sun_angle - 0.5
        cel = view @ _rot((0, 1, 0), -90.0) @ _rot((0, 0, 1), self.sun_path_rot) @ _rot((1, 0, 0), ang * 360.0)
        sun = (cel @ np.array([0, 100, 0, 0.0]))[:3]
        moon = (cel @ np.array([0, -100, 0, 0.0]))[:3]
        up = (view @ np.array([0, 100, 0, 0.0]))[:3]
        sky_a = shadow_angle + 0.75 if shadow_angle < 0.25 else shadow_angle - 0.25      # Iris ShadowMatrices
        sv = _trans((0, 0, -100.0)) @ _rot((1, 0, 0), 90.0) @ _rot((0, 0, 1), sky_a * -360.0) @ \
            _rot((1, 0, 0), self.sun_path_rot)
        iv = self.shadow_interval
        if iv > 0:
            off = [(c % iv) for c in cam]
            sv = sv @ _trans((iv / 2 - off[0], iv / 2 - off[1], iv / 2 - off[2]))
        sp_ = _ortho(-self.shadow_dist, self.shadow_dist, -self.shadow_dist, self.shadow_dist, 0.05, 256.0)
        pv = self.prev_view if self.prev_view is not None else view
        pp = self.prev_proj if self.prev_proj is not None else proj
        pc = self.prev_cam if self.prev_cam is not None else cam
        t = time.time() - self.t0
        e = {
            "gbufferModelView": _mat_cols(view), "gbufferModelViewInverse": _mat_cols(inv_view),
            "gbufferProjection": _mat_cols(proj), "gbufferProjectionInverse": _mat_cols(inv_proj),
            "gbufferPreviousModelView": _mat_cols(pv), "gbufferPreviousProjection": _mat_cols(pp),
            "shadowModelView": _mat_cols(sv), "shadowModelViewInverse": _mat_cols(np.linalg.inv(sv)),
            "shadowProjection": _mat_cols(sp_), "shadowProjectionInverse": _mat_cols(np.linalg.inv(sp_)),
            "cameraPosition": tuple(float(x) for x in cam), "previousCameraPosition": tuple(float(x) for x in pc),
            "eyePosition": tuple(float(x) for x in cam), "relativeEyePosition": (0.0, 0.0, 0.0),
            "eyeAltitude": float(cam[1]), "sunPosition": tuple(sun), "moonPosition": tuple(moon),
            "upPosition": tuple(up), "shadowLightPosition": tuple(sun if sun_angle <= 0.5 else moon),
            "sunAngle": sun_angle, "shadowAngle": shadow_angle, "worldTime": world_time, "worldDay": 0,
            "moonPhase": 0, "frameCounter": self.frame % 720720, "frameTime": dt, "frameTimeCounter": t % 3600.0,
            "viewWidth": float(w), "viewHeight": float(h), "aspectRatio": w / max(h, 1), "near": near,
            "far": float(gl.far), "rainStrength": 0.0, "wetness": 0.0, "isEyeInWater": 0, "nightVision": 0.0,
            "blindness": 0.0, "darknessFactor": 0.0, "screenBrightness": 1.0, "heldItemId": 0,
            "heldBlockLightValue": 0, "heldItemId2": 0, "heldBlockLightValue2": 0, "eyeBrightness": (0, 240),
            "eyeBrightnessSmooth": (0, 240), "skyColor": (0.47, 0.65, 1.0), "fogColor": (0.7, 0.82, 1.0),
            "atlasSize": (ATLAS_TILES * 16, ATLAS_TILES * 16), "alphaTestRef": 0.1, "entityColor": (0, 0, 0, 0),
            "biome": _MC_CONSTS["BIOME_PLAINS"], "biome_category": _MC_CONSTS["CAT_PLAINS"], "biome_precipitation": 1, "temperature": 0.8, "rainfall": 0.4,
            "lightningBoltPosition": (0.0, 0.0, 0.0, 0.0), "playerMood": 0.0, "constantMood": 0.0,
            "centerDepthSmooth": 0.5, "blockEntityId": 0, "entityId": 0, "currentRenderedItemId": 0,
            "renderStage": 0, "dhRenderDistance": 0.0,
            "ssa_mask_org": tuple(float(x) for x in gl.mask_org), "ssa_cam": tuple(float(x) for x in cam),
        }
        env = dict(_MC_CONSTS)
        env.update(e)
        custom = sp.evaluate_uniforms(self.custom, env, self.state, dt)
        env["_custom"] = custom
        env["_view"], env["_proj"] = view, proj
        env["_shadow_view"], env["_shadow_proj"] = sv, sp_
        return env


def _vp0():
    from shiboken6 import VoidPtr
    return VoidPtr(0)


def _glmat(m):
    """numpy 4x4 → 16 floats in column-major order (glLoadMatrixf)."""
    return [float(x) for x in np.asarray(m, np.float64).T.reshape(-1)]


class _Buffer:
    """colortexN: two textures (the one read, the one written by a full-screen pass), flipped after it."""

    def __init__(self, r, idx, fmt, w, h, mip, clear, ccol):
        self.r, self.idx, self.fmt, self.w, self.h = r, idx, fmt, w, h
        self.mip, self.clear, self.ccol = mip, clear, ccol
        self.texs = [self._make() for _ in range(2)]
        self.cur = 0
        self.dirty = True
        for t in self.texs:                       # start from the clear colour (history buffers too)
            self._clear_tex(t)

    def _make(self):
        t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
        t.setFormat(FORMATS.get(self.fmt, TF.RGBA8_UNorm))
        t.setSize(self.w, self.h)
        if self.mip:
            t.setMipLevels(t.maximumMipLevels())
        t.allocateStorage()
        if self.mip:
            t.setMinMagFilters(QOpenGLTexture.Filter.LinearMipMapLinear, QOpenGLTexture.Filter.Linear)
        else:
            t.setMinMagFilters(QOpenGLTexture.Filter.Linear, QOpenGLTexture.Filter.Linear)
        t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        return t

    def _clear_tex(self, t):
        r = self.r
        f = r.f
        fb = r._bind_targets([t], None, self.w, self.h)
        f.glClearColor(*self.ccol)
        f.glClear(GL_COLOR_BUFFER_BIT)
        fb.release()

    def cur_tex(self):
        return self.texs[self.cur]

    def alt_tex(self):
        return self.texs[1 - self.cur]

    def flip(self):
        self.cur = 1 - self.cur
        self.dirty = True

    def clear_cur(self):
        self._clear_tex(self.cur_tex())
        self.dirty = True

    def make_mips(self):
        t = self.cur_tex()
        t.bind()
        self.r.f.glGenerateMipmap(GL_TEXTURE_2D)
        t.release()
        self.dirty = False


_SAMPLERS = ["colortex%d" % i for i in range(16)] + list(BUFFER_ALIASES) + [
    "depthtex0", "depthtex1", "depthtex2", "shadowtex0", "shadowtex1", "shadow", "watershadow", "shadowcolor",
    "shadowcolor0", "shadowcolor1", "noisetex", "gtexture", "texture", "tex", "lightmap", "normals", "specular",
    "ssa_mask"]
_WRAP_VS = """
uniform vec3 ssa_offset;
out vec3 ssa_rel;
void main() {
    ssa_main();
    ssa_rel = gl_Vertex.xyz + ssa_offset;
}
"""
_WRAP_FS = """
uniform sampler2D ssa_mask;
uniform vec2 ssa_mask_org;
uniform vec3 ssa_cam;
uniform float ssa_lod;
in vec3 ssa_rel;
void main() {
    if (ssa_lod > 0.5) {
        vec2 c = floor((ssa_rel.xz + ssa_cam.xz) / 16.0) - ssa_mask_org;
        if (c.x >= 0.0 && c.y >= 0.0 && c.x <= 255.0 && c.y <= 255.0) {
            float m = texelFetch(ssa_mask, ivec2(c), 0).r;
            if (ssa_lod < 1.5 ? m > 0.9 : m > 0.4) discard;
        }
    }
    ssa_main();
}
"""


class _Prog:
    def __init__(self, r, name):
        self.r, self.name = r, name
        p = r.pack
        self.ok, self.log = False, ""
        self.compute = p.exists(f"{r.world}/{name}.csh")
        self.drawbuffers = None
        self.consts = {}
        self.images = []
        self.groups = (1, 1, 1)
        prog = QOpenGLShaderProgram()
        try:
            srcs = _prog_sources(r, name)
        except Exception as e:
            self.log = str(e)
            return
        types = {"vsh": QOpenGLShader.ShaderTypeBit.Vertex, "fsh": QOpenGLShader.ShaderTypeBit.Fragment,
                 "csh": QOpenGLShader.ShaderTypeBit.Compute}
        for ext, src in srcs.items():
            if not prog.addShaderFromSourceCode(types[ext], src):
                self.log = f"{ext}: " + prog.log()
                return
        for nm, loc in (("at_tangent", ATTR_TANGENT), ("mc_Entity", ATTR_ENTITY), ("mc_midTexCoord", ATTR_MID),
                        ("at_midBlock", ATTR_BLOCK)):
            prog.bindAttributeLocation(nm, loc)
        if not prog.link():
            self.log = "link: " + prog.log()
            return
        self.prog = prog
        self.ok = True
        main = srcs.get("fsh") or srcs.get("csh") or ""
        act = _active_source(main)
        self.drawbuffers = sp.draw_buffers(act) or ([0] if not self.compute else [])
        allsrc = "\n".join(srcs.values())
        self.consts = sp.consts(_active_source(allsrc))
        self.decl3d = set(re.findall(r"uniform\s+sampler3D\s+(\w+)", allsrc))
        self.declshadow = set(re.findall(r"uniform\s+sampler2DShadow\s+(\w+)", _active_source(allsrc)))
        if self.compute:
            loc, groups, render = sp.compute_groups(srcs["csh"])
            if groups:
                self.groups = tuple(groups)
            elif render:
                w, h = r.size or (1, 1)
                self.groups = (max(1, math.ceil(w * render[0] / loc[0])), max(1, math.ceil(h * render[1] / loc[1])), 1)
            self.images = [int(m) for m in re.findall(r"uniform\s+image2D\s+colorimg(\d+)", srcs["csh"])]
        self.locs = {}
        for n in list(_SAMPLERS) + [f"colorimg{i}" for i in range(16)]:
            loc = prog.uniformLocation(n)
            if loc >= 0:
                self.locs[n] = loc
        self.ulocs = {}
        for m in re.finditer(r"uniform\s+(\w+)\s+(\w+)\s*;", allsrc):
            t, n = m.group(1), m.group(2)
            if n in self.ulocs or n in self.locs or t.startswith(("sampler", "image", "usampler", "isampler")):
                continue
            loc = prog.uniformLocation(n)
            if loc >= 0:
                self.ulocs[n] = (t, loc)
        self.unit_of = {}

    # uniforms
    def set1i(self, n, v):
        u = self.ulocs.get(n)
        if u:
            self.r.f.glUniform1i(u[1], int(v))

    def set1f(self, n, v):
        u = self.ulocs.get(n)
        if u:
            self.r.f.glUniform1f(u[1], float(v))

    def set3f(self, n, a, b, c):
        u = self.ulocs.get(n)
        if u:
            self.r.f.glUniform3f(u[1], a, b, c)

    def bind(self, env, stage):
        r = self.r
        f = r.f
        self.prog.bind()
        custom = env["_custom"]
        for n, (t, loc) in self.ulocs.items():
            if n in custom:
                v = custom[n][1]
            elif n in env:
                v = env[n]
            else:
                continue
            _set_uniform(f, t, loc, v)
        # textures by name
        unit = 0
        for n, loc in self.locs.items():
            if n.startswith("colorimg"):
                continue
            tex, target = self._texture_for(n, stage)
            if tex is None:
                continue
            f.glActiveTexture(GL_TEXTURE0 + unit)
            f.glBindTexture(target, tex.textureId())
            if n.startswith(("shadowtex", "depthtex", "watershadow")) and target == GL_TEXTURE_2D:
                # sampler2DShadow wants the depth comparison on, a plain sampler2D the raw depth
                f.glTexParameteri(target, GL_TEXTURE_COMPARE_MODE,
                                  GL_COMPARE_REF_TO_TEXTURE if n in self.declshadow else 0)
                f.glTexParameteri(target, GL_TEXTURE_COMPARE_FUNC, GL_LEQUAL)
            f.glUniform1i(loc, unit)
            unit += 1
        f.glActiveTexture(GL_TEXTURE0)
        # images (compute)
        for i in self.images:
            loc = self.locs.get(f"colorimg{i}")
            b = r.bufs[i]
            fmt = GL_INTERNAL.get(b.fmt, 0x881A)
            f.glBindImageTexture(i, b.cur_tex().textureId(), 0, False, 0, 0x88BA, fmt)
            if loc is not None:
                f.glUniform1i(loc, i)

    def release(self):
        self.prog.release()

    def _texture_for(self, n, stage):
        r = self.r
        c = r.tex_custom.get((stage, n))
        if c is not None:
            tex, tgt = c
            if tgt == GL_TEXTURE_2D or n in self.decl3d:
                return tex, tgt
        if n == "noisetex":
            c = r.tex_custom.get(("*", "noisetex"))
            return c if c else (None, GL_TEXTURE_2D)
        m = re.fullmatch(r"colortex(\d+)", n)
        idx = int(m.group(1)) if m else BUFFER_ALIASES.get(n)
        if idx is not None and idx in r.bufs:
            return r.bufs[idx].cur_tex(), GL_TEXTURE_2D
        if n in ("depthtex0",):
            return r.depth0, GL_TEXTURE_2D
        if n in ("depthtex1", "depthtex2"):
            return r.depth1, GL_TEXTURE_2D
        if n in ("shadowtex0", "shadow"):
            return r.shadow0, GL_TEXTURE_2D
        if n in ("shadowtex1", "watershadow"):
            return r.shadow1, GL_TEXTURE_2D
        if n in ("shadowcolor", "shadowcolor0"):
            return r.shadowcol[0].cur_tex(), GL_TEXTURE_2D
        if n == "shadowcolor1":
            return r.shadowcol[1].cur_tex(), GL_TEXTURE_2D
        if n in ("gtexture", "texture", "tex"):
            return r.atlas, GL_TEXTURE_2D
        if n == "lightmap":
            return r.tex_lightmap, GL_TEXTURE_2D
        if n == "normals":
            return r.tex_normals, GL_TEXTURE_2D
        if n == "specular":
            return r.tex_specular, GL_TEXTURE_2D
        if n == "ssa_mask":
            t = getattr(r, "mask_tex", None)
            return (t, GL_TEXTURE_2D) if t is not None else (None, GL_TEXTURE_2D)
        return None, GL_TEXTURE_2D


def _set_uniform(f, t, loc, v):
    try:
        if t in ("float",):
            f.glUniform1f(loc, float(v if not isinstance(v, (tuple, list)) else v[0]))
        elif t in ("int", "bool", "uint"):
            f.glUniform1i(loc, int(v if not isinstance(v, (tuple, list)) else v[0]))
        elif t == "vec2":
            f.glUniform2f(loc, float(v[0]), float(v[1]))
        elif t == "vec3":
            f.glUniform3f(loc, float(v[0]), float(v[1]), float(v[2]))
        elif t == "vec4":
            f.glUniform4f(loc, float(v[0]), float(v[1]), float(v[2]), float(v[3]))
        elif t == "ivec2":
            f.glUniform2i(loc, int(v[0]), int(v[1]))
        elif t == "ivec3":
            f.glUniform3i(loc, int(v[0]), int(v[1]), int(v[2]))
        elif t == "mat4":
            flat = [float(x) for col in v for x in col]
            f.glUniformMatrix4fv(loc, 1, False, flat)
        elif t == "mat3":
            flat = [float(v[c][r_]) for c in range(3) for r_ in range(3)]
            f.glUniformMatrix3fv(loc, 1, False, flat)
    except Exception:
        pass


def _wrap_main(src, wrapper):
    """The pack's main() renamed ssa_main() and SSA's main() (mask test, position out) appended."""
    out, n = re.subn(r"\bvoid\s+main\s*\(\s*(void)?\s*\)", "void ssa_main()", src)
    if n != 1:
        return src
    return out + "\n" + wrapper


_ACT = {}


def _active_source(src):
    """The lines the GLSL preprocessor keeps (for the directives inside #if branches). (06/12) Kept by source:
    the same texts come back at each opening (and twice per program)."""
    got = _ACT.get(src)
    if got is not None:
        return got
    try:
        got = "\n".join(sp.preprocess(src, {}))
    except Exception:
        got = src
    if len(_ACT) > 2048:
        _ACT.clear()
    _ACT[src] = got
    return got


def _prog_sources(r, name):
    """A program's sources by stage (vsh / fsh / csh), SSA's main() around the gbuffers' (text only)."""
    p = r.pack
    srcs = {}
    for ext in ("vsh", "fsh", "csh"):
        rel = f"{r.world}/{name}.{ext}"
        if p.exists(rel):
            srcs[ext] = p.program_source(rel)
    if name.startswith(("gbuffers", "shadow")) and "vsh" in srcs and "fsh" in srcs:
        srcs["vsh"] = _wrap_main(srcs["vsh"], _WRAP_VS)
        srcs["fsh"] = _wrap_main(srcs["fsh"], _WRAP_FS)
    return srcs


def prepare(path):
    """(06/12) the text work of a pack's programs done ahead (any thread: "View in 3D" hovered) — the 3D view's
    first image then only compiles (the pack was preprocessed in Python on the GUI thread: ~1 s)."""
    try:
        r = PackRenderer(sp.load(path))
        r.world = "world0"
        names = r._program_names()
        for n in r._wanted(names):
            if n not in names or not r.pack.program_enabled(r.world, n):
                continue
            srcs = _prog_sources(r, n)
            _active_source(srcs.get("fsh") or srcs.get("csh") or "")
            _active_source("\n".join(srcs.values()))
    except Exception:
        pass
