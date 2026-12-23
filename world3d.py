"""
world3d.py — (21/11) the blocks of a 1.18+ overworld chunk, for the 3D view.

    w = World3D(seed, mc)            # once per world
    c = w.chunk(cx, cz)              # Chunk: blocks uint16 [384, 16, 16] (palette w.palette),
                                     # its surface biome per column, its heights

Steps, as the game (NoiseBasedChunkGenerator):
  1. noise terrain (stone / air / water / lava): SSA's terrain library (cave118.c, the
     game's noise caves, aquifers), without the carvers;
  2. SURFACE: SurfaceSystem.buildSurface — the version's own surface rule (its data, from
     the game's data generator: loot_tables/world3d_<version>.json.gz), interpreted
     vectorially; eroded-badlands pillars; frozen-ocean icebergs (surface_ice.py);
  3. CARVERS: SSA's carvers (the difference with and without them);
  4. a few features that change the look a lot: the ice and snow of freeze_top_layer.

Exact per block, except: blocks the rules leave deep inside the stone (they cannot show),
the carvers' grass regrowth (approximate), and every other feature (trees, flowers, ores,
lakes, geodes…): the 3D view adds its own approximate vegetation.
"""
from __future__ import annotations

import ctypes
_ct = ctypes
import gzip
import hashlib
import json
import os
import struct
import threading

import numpy as np

import mcnoise as mn

HERE = os.path.dirname(os.path.abspath(__file__))
MIN_Y, HEIGHT = -64, 384

# cubiomes MC enum → the version whose worldgen data is used
_DATA_FOR_MC = {22: "1.18.2", 23: "1.19.2", 24: "1.19.4", 25: "1.20.6", 26: "1.21.1", 27: "1.21.3",
                28: "1.21.4", 29: "1.21.5", 30: "1.21.5", 31: "1.21.11", 32: "1.21.11", 33: "26.1",
                34: "26.2", 35: "26.3", 36: "26.4"}
_DATA_CACHE = {}
_DATA_LOCK = threading.Lock()


def data_version(mc: int):
    """The data set (version) the 3D view uses for cubiomes version `mc`, or None."""
    v = _DATA_FOR_MC.get(int(mc))
    if int(mc) == 35 and os.environ.get("SSA_W3_26_3_AS_26_2"):   # (03/12) 26.3 drawn with 26.2's data (before)
        v = "26.2"
    return v


def data_for(mc: int) -> dict:
    v = data_version(mc)
    if v is None:
        raise ValueError("the 3D view needs Java 1.18 or newer")
    with _DATA_LOCK:
        d = _DATA_CACHE.get(v)
        if d is None:
            p = os.path.join(HERE, "loot_tables", f"world3d_{v}.json.gz")
            with gzip.open(p, "rt", encoding="utf-8") as f:
                d = json.load(f)
            if d.get("material_rules"):              # (03/12) 26.3+: world3d_263 puts it in 26.2's form
                import world3d_263
                world3d_263.adapt(d)
            _DATA_CACHE[v] = d
        return d


# ── blocks: one palette for all worlds (names; their look is the renderer's) ──
from blocks3d import Palette, PALETTE  # noqa: E402  (block states: blocks3d)
AIR, STONE, WATER, LAVA, BEDROCK, DEEPSLATE, PACKED_ICE, SNOW_BLOCK, ICE, SNOW, GRASS, DIRT = range(12)


# ── biomes ──────────────────────────────────────────────────────────────────
def _biome_names(mc):
    import biome_catalog
    f = biome_catalog._lib_funcs()
    out = {}
    for i in range(256):
        try:
            s = f.biome2str(int(mc), i)
        except Exception:
            s = None
        if s:
            out[i] = "minecraft:" + s.decode()
    return out


def _zoom_seed(seed):
    d = hashlib.sha256(struct.pack("<q", mn_s64(seed))).digest()
    return struct.unpack("<q", d[:8])[0]


def mn_s64(v):
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >> 63 else v


_LCG_M, _LCG_A = np.int64(6364136223846793005), np.int64(1442695040888963407)


def _lcg(r, c):
    with np.errstate(over="ignore"):
        r = r * (r * _LCG_M + _LCG_A)
        return r + c


def _fiddle(r):
    return (((r >> 24) % 1024).astype(np.float64) / 1024.0 - 0.5) * 0.9


def fuzzy_biome_cell(zseed, x, y, z):
    """BiomeManager.getBiome's chosen quart cell for blocks (x, y, z): (qx, qy, qz)."""
    import deco_core
    L = deco_core.native_lib()
    if L is not None:
        xs = np.ascontiguousarray(np.broadcast_to(np.asarray(x, np.int32), np.broadcast(x, y, z).shape)).ravel()
        ys = np.ascontiguousarray(np.broadcast_to(np.asarray(y, np.int32), xs.shape)).ravel()
        zs = np.ascontiguousarray(np.broadcast_to(np.asarray(z, np.int32), xs.shape)).ravel()
        n = len(xs)
        qx, qy, qz = np.empty(n, np.int32), np.empty(n, np.int32), np.empty(n, np.int32)
        z64 = int(zseed) & ((1 << 64) - 1)
        z64 = z64 - (1 << 64) if z64 >> 63 else z64
        L.w3_fuzzy_cells(z64, n, xs.ctypes.data, ys.ctypes.data, zs.ctypes.data, qx.ctypes.data, qy.ctypes.data,
                         qz.ctypes.data)
        shp = np.broadcast(x, y, z).shape
        return qx.astype(np.int64).reshape(shp), qy.astype(np.int64).reshape(shp), qz.astype(np.int64).reshape(shp)
    x = np.asarray(x, np.int64) - 2
    y = np.asarray(y, np.int64) - 2
    z = np.asarray(z, np.int64) - 2
    px, py, pz = x >> 2, y >> 2, z >> 2
    fx, fy, fz = (x & 3) / 4.0, (y & 3) / 4.0, (z & 3) / 4.0
    seed = np.int64(zseed)
    best = np.full(x.shape, np.inf)
    bi = np.zeros(x.shape, np.int64)
    for i in range(8):
        cx = px + ((i >> 2) & 1)
        cy = py + ((i >> 1) & 1)
        cz = pz + (i & 1)
        dx = fx - ((i >> 2) & 1)
        dy = fy - ((i >> 1) & 1)
        dz = fz - (i & 1)
        r = _lcg(seed, cx)
        r = _lcg(r, cy)
        r = _lcg(r, cz)
        r = _lcg(r, cx)
        r = _lcg(r, cy)
        r = _lcg(r, cz)
        fxx = _fiddle(r)
        r = _lcg(r, seed)
        fyy = _fiddle(r)
        r = _lcg(r, seed)
        fzz = _fiddle(r)
        d = (dz + fzz) ** 2 + (dy + fyy) ** 2 + (dx + fxx) ** 2
        upd = best > d
        best = np.where(upd, d, best)
        bi = np.where(upd, i, bi)
    return px + ((bi >> 2) & 1), py + ((bi >> 1) & 1), pz + (bi & 1)


class _Range(ctypes.Structure):
    _fields_ = [("scale", ctypes.c_int), ("x", ctypes.c_int), ("z", ctypes.c_int),
                ("sx", ctypes.c_int), ("sz", ctypes.c_int), ("y", ctypes.c_int), ("sy", ctypes.c_int)]


class Biomes3D:
    """Noise biomes at quart resolution (cubiomes), 3D, by chunk-sized boxes."""

    def __init__(self, seed, mc, large=False):
        import cubiomes_wrap as cw
        self.lib = cw.CubiomesLib()
        self.lib.setup_and_seed(int(mc), int(seed), large_biomes=bool(large))
        L = self.lib._lib
        L.genBiomes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), _Range]
        L.genBiomes.restype = ctypes.c_int
        self.L = L

    def box(self, qx, qz, sx, sz, qy, sy, scale=4):
        """int32 [sy, sz, sx] of the quart biomes from (qx, qy, qz) (scale 1: the fuzzy block biomes)."""
        r = _Range(int(scale), int(qx), int(qz), int(sx), int(sz), int(qy), int(sy))
        with self.lib._lock:
            n = int(self.L.getMinCacheSize(self.lib._gen, int(scale), sx, sy, sz))
            buf = (ctypes.c_int * max(n, sx * sz * sy))()
            self.L.genBiomes(self.lib._gen, buf, r)
            a = np.frombuffer(buf, dtype=np.int32, count=sx * sz * sy).copy()
        return a.reshape(sy, sz, sx)


# ── the surface rule, compiled into vectorised functions ─────────────────────
class _Ctx:
    """The SurfaceRules.Context of N blocks at once (arrays)."""

    def __init__(self, world, x, y, z, col, sa, sb, wh, cols):
        self.w = world
        self.x, self.y, self.z, self.col = x, y, z, col
        self.sa, self.sb, self.wh = sa, sb, wh        # stone depth above / below, water height
        self.cols = cols                               # per column (256): dict of arrays
        self._biome = None
        self._temp = None
        self.n = len(x)

    def surface_depth(self):
        return self.cols["depth"][self.col]

    def secondary(self):
        c = self.cols
        if "secondary" not in c:
            c["secondary"] = self.w.rs.noise("surface_secondary").value(c["x"], 0.0, c["z"])
        return c["secondary"][self.col]

    def biome(self):
        if self._biome is None:
            self._biome = self.w.biome_at_blocks(self.x, self.y, self.z, self.cols)
        return self._biome

    def biome_c(self):
        """The biome ids clipped to 0..255 (the biome conditions' index)."""
        b = getattr(self, "_bc", None)
        if b is None:
            b = self._bc = np.clip(self.biome(), 0, 255)
        return b

    def cold(self):
        if self._temp is None:
            self._temp = self.w.cold_enough_to_snow(self.biome(), self.x, self.y, self.z)
        return self._temp


def _anchor(a):
    if "absolute" in a:
        return int(a["absolute"])
    if "above_bottom" in a:
        return MIN_Y + int(a["above_bottom"])
    if "below_top" in a:
        return MIN_Y + HEIGHT - 1 - int(a["below_top"])
    raise ValueError(a)


def _name(t):
    return t.split(":", 1)[-1]


class _SR(_ct.Structure):
    _fields_ = [("prog", _ct.c_void_p), ("btab", _ct.c_void_p), ("n", _ct.c_int)] + \
        [(k, _ct.c_void_p) for k in ("x", "y", "z", "col", "sa", "sb", "wh", "biome", "B", "depth", "minsurf", "steep",
                                     "colv", "colknown", "colneed", "cellv", "cellknown", "cellneed")]


class _SurfaceVM:
    """(22/11) the surface rule as a program for world3d_native.c w3_surface. Column values (2D noises) and
    cell values (3D noises, temperature, badlands bands) are filled here when the C side asks for them."""
    SR_BLOCK, SR_SEQ, SR_COND, SR_CELLVAL = 1, 2, 3, 4
    (SC_BIOME, SC_COL_RANGE, SC_CELL_RANGE, SC_VGRAD, SC_YABOVE, SC_WATER, SC_STONE, SC_NOT, SC_APS, SC_HOLE,
     SC_STEEP, SC_CELL_TRUE) = range(20, 32)

    def __init__(self, world, rule, lib):
        self.w = world
        self.L = lib
        self.prog = []
        self.btabs = []
        self.colk = {}              # noise name → column kind
        self.cellk = {}             # ("n3", name) / ("cold",) / ("band",) → cell kind
        self.root = self._rule(rule)
        self.prog = np.asarray(self.prog, np.int32)
        self.btab = np.ascontiguousarray(np.array(self.btabs, np.uint8).reshape(-1, 256)) if self.btabs \
            else np.zeros((1, 256), np.uint8)
        vp = _ct.c_void_p
        lib.w3_surface.argtypes = [vp, _ct.c_int, _ct.c_int, vp, vp]
        lib.w3_surface.restype = _ct.c_int
        lib.w3_sr_size.restype = _ct.c_int
        self.ok = lib.w3_sr_size() == _ct.sizeof(_SR)

    def emit(self, *v):
        n = len(self.prog)
        self.prog.extend(int(x) for x in v)
        return n

    @staticmethod
    def _dbl(v):
        return list(struct.unpack("<ii", struct.pack("<d", float(v))))

    def _ck(self, key):
        k = self.cellk.get(key)
        if k is None:
            k = self.cellk[key] = len(self.cellk)
        return k

    def _colk(self, name):
        k = self.colk.get(name)
        if k is None:
            k = self.colk[name] = len(self.colk)
        return k

    def _cond(self, c):
        t = _name(c["type"])
        w = self.w
        if t == "biome":
            names = c["biome_is"]
            names = [names] if isinstance(names, str) else names
            ids = np.zeros(256, np.uint8)
            for i, n in w.biome_names.items():
                if n in names and 0 <= i < 256:
                    ids[i] = 1
            self.btabs.append(ids)
            return self.emit(self.SC_BIOME, len(self.btabs) - 1)
        if t == "noise_threshold":
            lo, hi = float(c["min_threshold"]), float(c["max_threshold"])
            if c.get("is_3d"):
                return self.emit(self.SC_CELL_RANGE, self._ck(("n3", c["noise"])), *self._dbl(lo), *self._dbl(hi))
            return self.emit(self.SC_COL_RANGE, self._colk(c["noise"]), *self._dbl(lo), *self._dbl(hi))
        if t == "vertical_gradient":
            top, bot = _anchor(c["false_at_and_above"]), _anchor(c["true_at_and_below"])
            fac = w.rs.factory(c["random_name"])
            lo = list(struct.unpack("<ii", struct.pack("<Q", fac.lo)))
            hi = list(struct.unpack("<ii", struct.pack("<Q", fac.hi)))
            return self.emit(self.SC_VGRAD, top, bot, *lo, *hi)
        if t == "y_above":
            return self.emit(self.SC_YABOVE, _anchor(c["anchor"]), int(c["surface_depth_multiplier"]),
                             1 if c["add_stone_depth"] else 0)
        if t == "water":
            return self.emit(self.SC_WATER, int(c["offset"]), int(c["surface_depth_multiplier"]),
                             1 if c["add_stone_depth"] else 0)
        if t == "stone_depth":
            return self.emit(self.SC_STONE, int(c["offset"]), 1 if c["add_surface_depth"] else 0,
                             int(c["secondary_depth_range"]), 1 if c["surface_type"] == "ceiling" else 0,
                             self._colk("minecraft:surface_secondary"))
        if t == "not":
            inner = self._cond(c["invert"])
            return self.emit(self.SC_NOT, inner)
        if t == "above_preliminary_surface":
            return self.emit(self.SC_APS)
        if t == "hole":
            return self.emit(self.SC_HOLE)
        if t == "steep":
            return self.emit(self.SC_STEEP)
        if t == "temperature":
            return self.emit(self.SC_CELL_TRUE, self._ck(("cold",)))
        raise ValueError("unknown surface condition " + t)

    def _rule(self, r):
        t = _name(r["type"])
        if t == "block":
            return self.emit(self.SR_BLOCK, PALETTE.state(r["result_state"]["Name"], r["result_state"].get("Properties")))
        if t == "sequence":
            subs = [self._rule(x) for x in r["sequence"]]
            return self.emit(self.SR_SEQ, len(subs), *subs)
        if t == "condition":
            c = self._cond(r["if_true"])
            th = self._rule(r["then_run"])
            return self.emit(self.SR_COND, c, th)
        if t == "bandlands":
            return self.emit(self.SR_CELLVAL, self._ck(("band",)))
        raise ValueError("unknown surface rule " + t)

    def apply(self, ctx):
        w, cols, n = self.w, ctx.cols, ctx.n
        arr = lambda a, t=np.int64: np.ascontiguousarray(a, t)
        x, y, z, col, sa, sb, wh = (arr(v) for v in (ctx.x, ctx.y, ctx.z, ctx.col, ctx.sa, ctx.sb, ctx.wh))
        w.biome_at_blocks(x[:1], y[:1], z[:1], cols)                 # makes cols["nbio"]
        biome = np.full(n, np.iinfo(np.int32).min, np.int32)
        depth, minsurf = arr(cols["depth"]), arr(cols["minsurf"])
        steep = np.ascontiguousarray(cols["steep"], np.uint8)
        kc, kk = max(len(self.colk), 1), max(len(self.cellk), 1)
        colv = np.zeros((kc, 256), np.float64)
        colknown = np.zeros(kc, np.uint8)
        colneed = np.zeros(kc, np.uint8)
        cellv = np.zeros((kk, n), np.float64)
        cellknown = np.zeros((kk, n), np.uint8)
        cellneed = np.zeros((kk, n), np.uint8)
        s = _SR()
        s.prog, s.btab, s.n = self.prog.ctypes.data, self.btab.ctypes.data, n
        for k, a in (("x", x), ("y", y), ("z", z), ("col", col), ("sa", sa), ("sb", sb), ("wh", wh), ("biome", biome),
                     ("depth", depth), ("minsurf", minsurf), ("steep", steep), ("colv", colv), ("colknown", colknown),
                     ("colneed", colneed), ("cellv", cellv), ("cellknown", cellknown), ("cellneed", cellneed)):
            setattr(s, k, a.ctypes.data)
        s.B = _ct.addressof(cols["nbio"])
        out = np.full(n, -1, np.int32)
        pending = np.zeros(n, np.uint8)
        colnames = {k: nm for nm, k in self.colk.items()}
        cellkeys = {k: key for key, k in self.cellk.items()}
        only = 0
        for _ in range(64):
            npend = self.L.w3_surface(_ct.addressof(s), self.root, only, pending.ctypes.data, out.ctypes.data)
            if npend == 0:
                return out
            only = 1
            for k in np.nonzero(colneed)[0]:
                nm = colnames[int(k)]
                ck = "secondary" if nm == "minecraft:surface_secondary" else "n:" + nm
                if ck not in cols:
                    cols[ck] = w.rs.noise(nm).value(cols["x"], 0.0, cols["z"])
                colv[k] = cols[ck]
                colknown[k] = 1
                colneed[k] = 0
            for k in np.nonzero(cellneed.any(1))[0]:
                idx = np.nonzero(cellneed[k])[0]
                key = cellkeys[int(k)]
                if key[0] == "n3":
                    v = w.rs.noise(key[1]).value(x[idx].astype(float), y[idx].astype(float), z[idx].astype(float))
                elif key[0] == "cold":
                    b = biome[idx]
                    miss = b == np.iinfo(np.int32).min
                    if miss.any():
                        b = b.copy()
                        b[miss] = w.biome_at_blocks(x[idx][miss], y[idx][miss], z[idx][miss], cols)
                    v = w.cold_enough_to_snow(b, x[idx], y[idx], z[idx])
                else:
                    v = w.band_ids(x[idx], y[idx], z[idx], cols, col[idx])
                cellv[k, idx] = np.asarray(v, np.float64)
                cellknown[k, idx] = 1
                cellneed[k, idx] = 0
        raise RuntimeError("surface rules: values still missing")


class SurfaceRule:
    """SurfaceRules.RuleSource (the overworld's) → apply(ctx) = block ids (-1: none)."""

    def __init__(self, world, rule):
        self.w = world
        self.root = self._rule(rule)
        self.vm = None
        import deco_core
        L = deco_core.native_lib()
        if L is not None and hasattr(L, "w3_surface"):
            try:
                vm = _SurfaceVM(world, rule, L)
                self.vm = vm if vm.ok else None
            except ValueError:
                self.vm = None

    # conditions: functions ctx → bool array [N] (cached per context by node)
    def _cond(self, c):
        t = _name(c["type"])
        key = id(c)
        w = self.w

        def cached(fn):
            def f(ctx):
                cache = ctx.__dict__.setdefault("_cc", {})
                v = cache.get(key)
                if v is None:
                    v = fn(ctx)
                    cache[key] = v
                return v
            return f

        if t == "biome":
            names = c["biome_is"]
            names = [names] if isinstance(names, str) else names
            ids = np.zeros(256, bool)
            for i, n in w.biome_names.items():
                if n in names:
                    ids[i] = True
            def fb(ctx):
                bc = ctx.biome_c()
                u = ctx.__dict__.get("_bu")
                if u is None:
                    u = ctx._bu = np.unique(bc)
                hit = ids[u]
                if hit.all():
                    return np.ones(ctx.n, bool)
                if not hit.any():
                    return np.zeros(ctx.n, bool)
                return ids[bc]
            return cached(fb)
        if t == "noise_threshold":
            nz, lo, hi = c["noise"], float(c["min_threshold"]), float(c["max_threshold"])
            if c.get("is_3d"):
                def f3(ctx):
                    v = w.rs.noise(nz).value(ctx.x.astype(float), ctx.y.astype(float), ctx.z.astype(float))
                    return (v >= lo) & (v <= hi)
                return cached(f3)

            def f2(ctx):
                cc = ctx.cols
                k = "n:" + nz
                if k not in cc:
                    cc[k] = w.rs.noise(nz).value(cc["x"], 0.0, cc["z"])
                v = cc[k][ctx.col]
                return (v >= lo) & (v <= hi)
            return cached(f2)
        if t == "vertical_gradient":
            top, bot = _anchor(c["false_at_and_above"]), _anchor(c["true_at_and_below"])
            fac = w.rs.factory(c["random_name"])

            def fv(ctx):
                y = ctx.y
                out = y <= bot
                mid = (y > bot) & (y < top)
                if mid.any():
                    idx = np.nonzero(mid)[0]
                    yy = y[idx]
                    prob = 1.0 + (yy - bot) / float(top - bot) * (0.0 - 1.0)   # Mth.map(y, bot, top, 1, 0)
                    r = fac.at(ctx.x[idx], yy, ctx.z[idx]).next_float()
                    out[idx] = r.astype(np.float64) < prob
                return out
            return cached(fv)
        if t == "y_above":
            anc, mul, add = _anchor(c["anchor"]), int(c["surface_depth_multiplier"]), bool(c["add_stone_depth"])
            return cached(lambda ctx: ctx.y + (ctx.sa if add else 0) >= anc + ctx.surface_depth() * mul)
        if t == "water":
            off, mul, add = int(c["offset"]), int(c["surface_depth_multiplier"]), bool(c["add_stone_depth"])
            return cached(lambda ctx: (ctx.wh == np.iinfo(np.int64).min)
                          | (ctx.y + (ctx.sa if add else 0) >= ctx.wh + off + ctx.surface_depth() * mul))
        if t == "stone_depth":
            off, add, rng = int(c["offset"]), bool(c["add_surface_depth"]), int(c["secondary_depth_range"])
            ceil = c["surface_type"] == "ceiling"

            def fs(ctx):
                sd = ctx.sb if ceil else ctx.sa
                s = ctx.surface_depth() if add else 0
                sec = 0
                if rng:
                    v = ctx.secondary()
                    sec = np.trunc(0.0 + (v - -1.0) / (1.0 - -1.0) * (rng - 0.0)).astype(np.int64)
                return sd <= 1 + off + s + sec
            return cached(fs)
        if t == "not":
            inner = self._cond(c["invert"])
            return cached(lambda ctx: ~inner(ctx))
        if t == "above_preliminary_surface":
            return cached(lambda ctx: ctx.y >= ctx.cols["minsurf"][ctx.col])
        if t == "hole":
            return cached(lambda ctx: ctx.surface_depth() <= 0)
        if t == "steep":
            return cached(lambda ctx: ctx.cols["steep"][ctx.col])
        if t == "temperature":
            return cached(lambda ctx: ctx.cold())
        raise ValueError("unknown surface condition " + t)

    # rules: functions (ctx, idx) → ids for those idx (-1: none)
    def _rule(self, r):
        t = _name(r["type"])
        w = self.w
        if t == "block":
            bid = PALETTE.state(r["result_state"]["Name"], r["result_state"].get("Properties"))
            return lambda ctx, idx: np.full(len(idx), bid, np.int32)
        if t == "sequence":
            subs = [self._rule(s) for s in r["sequence"]]

            def seq(ctx, idx):
                out = np.full(len(idx), -1, np.int32)
                left = np.arange(len(idx))
                for s in subs:
                    if not len(left):
                        break
                    v = s(ctx, idx[left])
                    hit = v >= 0
                    out[left[hit]] = v[hit]
                    left = left[~hit]
                return out
            return seq
        if t == "condition":
            cond = self._cond(r["if_true"])
            then = self._rule(r["then_run"])

            def cnd(ctx, idx):
                out = np.full(len(idx), -1, np.int32)
                m = cond(ctx)[idx]
                if m.any():
                    out[m] = then(ctx, idx[m])
                return out
            return cnd
        if t == "bandlands":
            def band(ctx, idx):
                return w.band_ids(ctx.x[idx], ctx.y[idx], ctx.z[idx], ctx.cols, ctx.col[idx])
            return band
        raise ValueError("unknown surface rule " + t)

    def apply(self, ctx):
        if self.vm is not None:
            return self.vm.apply(ctx)
        return self.root(ctx, np.arange(ctx.n))


# ── a world ─────────────────────────────────────────────────────────────────
class Chunk:
    __slots__ = ("cx", "cz", "blocks", "biome", "height", "top")

    def __init__(self, cx, cz, blocks, biome, height, top):
        self.cx, self.cz = cx, cz
        self.blocks = blocks              # uint16 [384, 16, 16] (y + 64, z, x)
        self.biome = biome                # int32 [16, 16]: the biome of the top block (tints)
        self.height = height              # int32 [16, 16]: y of the highest non-air block
        self.top = top                    # uint16 [16, 16]: that block


class World3D:
    DEPTH_WINDOW = 64        # surface rules evaluated on stone this close to an air / fluid run

    def __init__(self, seed, mc, large=False):
        self.seed, self.mc, self.large = int(seed), int(mc), bool(large)
        self.data = data_for(mc)
        self.sea = int(self.data.get("sea_level", 63))
        self.rs = mn.RandomState(self.seed, self.data["noises"])
        self.biome_names = _biome_names(mc)
        self._name_ids = {v: k for k, v in self.biome_names.items()}
        self.biome_info = self.data["biomes"]
        self._btemp = np.full(256, 0.5, np.float32)
        self._bfrozen = np.zeros(256, bool)
        for i, n in self.biome_names.items():
            b = self.biome_info.get(n)
            if b:
                self._btemp[i] = np.float32(b["temperature"])
                self._bfrozen[i] = b.get("modifier") == "frozen"
        if self.data.get("surface_rule") is None:
            raise ValueError("this version's surface rules are not supported yet")
        self.rule = SurfaceRule(self, self.data["surface_rule"])
        self._deep_ids = self._deep_biomes(self.data["surface_rule"])
        self.zseed = _zoom_seed(self.seed)
        self._biomes = threading.local()
        self._bands = None
        self._temp_noise = None
        self._ice = None
        self._tiles = {}
        self.lock = threading.Lock()

    def _deep_biomes(self, rule):
        """(27/11) the biomes whose rules reach any depth (26.2 sulfur caves: cinnabar / sulfur bands in the whole
        cave biome): a top-level biome condition with no stone_depth / y condition under it. The chunks with
        one of them evaluate the rules on every stone cell (else only near air / fluids and under y 8)."""
        def depthless(o):
            if isinstance(o, dict):
                t = str(o.get("type", "")).split(":")[-1]
                if t in ("stone_depth", "y_above", "above_preliminary_surface", "water", "hole"):
                    return False
                return all(depthless(v) for v in o.values())
            if isinstance(o, list):
                return all(depthless(v) for v in o)
            return True
        names = set()

        def scan(seq):                     # (03/12) 26.3: also in the nested sequences ("underground")
            top = seq.get("sequence", []) if str(seq.get("type", "")).endswith("sequence") else []
            for r in top:
                if str(r.get("type", "")).endswith("sequence"):
                    scan(r)
                    continue
                c = r.get("if_true", {}) if str(r.get("type", "")).endswith("condition") else {}
                if str(c.get("type", "")).endswith("biome") and depthless(r.get("then_run")):
                    b = c.get("biome_is")
                    names.update([b] if isinstance(b, str) else b)
        scan(rule)
        return np.array(sorted(i for i, n in self.biome_names.items() if n in names and 0 <= i < 256), np.int64)

    def _has_deep(self, cx, cz):
        if not len(self._deep_ids):
            return False
        t = self.quart_tile(cx >> 2, cz >> 2)
        qx, qz = (cx & 3) * 4, (cz & 3) * 4
        sub = t[:, max(qz - 1, 0):qz + 5, max(qx - 1, 0):qx + 5]
        return bool(np.isin(sub, self._deep_ids).any())

    # biomes
    def _b3d(self):
        b = getattr(self._biomes, "b", None)
        if b is None:
            b = Biomes3D(self.seed, self.mc, self.large)
            self._biomes.b = b
        return b

    def quart_tile(self, tx, tz):
        """The noise biomes of a 16x16-quart tile (4x4 chunks), all heights: int32 [96, 16, 16] (cached)."""
        k = (tx, tz)
        with self.lock:
            t = self._tiles.get(k)
        if t is None:
            t = self._native_tile(tx, tz)
            if t is None:
                t = self._b3d().box(tx * 16, tz * 16, 16, 16, MIN_Y >> 2, HEIGHT >> 2)
            with self.lock:
                if len(self._tiles) > 400:
                    self._tiles.clear()
                self._tiles[k] = t
        return t

    def _native_tile(self, tx, tz):
        """(22/11) the tile in C (terrain lib): the climate once per column."""
        import deco_core
        L = deco_core.native_lib()
        if L is None or self.mc < 22:
            return None
        bn = getattr(self._biomes, "bn", None)
        if bn is None:
            bn = L.w3_bn_new(int(self.mc), int(self.seed) & ((1 << 64) - 1), 1 if self.large else 0)
            self._biomes.bn = bn
        out = np.empty((HEIGHT >> 2, 16, 16), np.int32)
        L.w3_quart_box_game(bn, int(self.mc), tx * 16, tz * 16, 16, 16, MIN_Y >> 2, HEIGHT >> 2, out.ctypes.data)
        return out

    def quart_points(self, qx, qy, qz):
        """The noise biomes at quarts (qy clamped to the world), int32 arrays; in C when possible."""
        qx, qz = np.ascontiguousarray(qx, np.int32).ravel(), np.ascontiguousarray(qz, np.int32).ravel()
        qy = np.ascontiguousarray(np.clip(qy, MIN_Y >> 2, (MIN_Y + HEIGHT - 1) >> 2), np.int32).ravel()
        import deco_core
        L = deco_core.native_lib()
        if L is not None and self.mc >= 22:
            bn = getattr(self._biomes, "bn", None)
            if bn is None:
                bn = L.w3_bn_new(int(self.mc), int(self.seed) & ((1 << 64) - 1), 1 if self.large else 0)
                self._biomes.bn = bn
            out = np.empty(len(qx), np.int32)
            L.w3_quart_points(bn, int(self.mc), len(qx), qx.ctypes.data, qy.ctypes.data, qz.ctypes.data, out.ctypes.data)
            return out
        out = np.empty(len(qx), np.int32)
        for k in range(len(qx)):
            t = self.quart_tile(int(qx[k]) >> 4, int(qz[k]) >> 4)
            out[k] = t[int(qy[k]) - (MIN_Y >> 2), int(qz[k]) & 15, int(qx[k]) & 15]
        return out

    def quart_box(self, qx0, qz0, sx, sz):
        """int32 [96, sz, sx] of the quart biomes from (qx0, qz0), all heights, from the tiles."""
        out = np.empty((HEIGHT >> 2, sz, sx), np.int32)
        for tz in range(qz0 >> 4, ((qz0 + sz - 1) >> 4) + 1):
            for tx in range(qx0 >> 4, ((qx0 + sx - 1) >> 4) + 1):
                t = self.quart_tile(tx, tz)
                ax, bx = max(qx0, tx * 16), min(qx0 + sx, tx * 16 + 16)
                az, bz = max(qz0, tz * 16), min(qz0 + sz, tz * 16 + 16)
                out[:, az - qz0:bz - qz0, ax - qx0:bx - qx0] = t[:, az - tz * 16:bz - tz * 16, ax - tx * 16:bx - tx * 16]
        return out

    def biome_at_blocks(self, x, y, z, cols):
        box = cols.get("qbox")
        if box is None:
            qx0, qz0 = cols["qx0"], cols["qz0"]
            qy0 = MIN_Y >> 2                                   # quart y clamped to the
            box = np.ascontiguousarray(self.quart_box(qx0, qz0, 6, 6), np.int32)   # world's (getNoiseBiome)
            cols["qbox"] = box
            cols["qy0"] = qy0
        import deco_core
        L = deco_core.native_lib()
        if L is not None:                                       # (22/11) in C: zoom + lookup
            nb = cols.get("nbio")
            if nb is None:
                nb = deco_core._W3Biomes()
                nb.q = box.ctypes.data
                nb.qx0, nb.qz0, nb.QW, nb.QD = cols["qx0"], cols["qz0"], 6, 6
                z64 = int(self.zseed) & ((1 << 64) - 1)
                nb.zseed = z64 - (1 << 64) if z64 >> 63 else z64
                cols["nbio"] = nb
            shp = np.broadcast(x, y, z).shape
            xs = np.ascontiguousarray(np.broadcast_to(np.asarray(x, np.int64), shp)).ravel()
            ys = np.ascontiguousarray(np.broadcast_to(np.asarray(y, np.int64), shp)).ravel()
            zs = np.ascontiguousarray(np.broadcast_to(np.asarray(z, np.int64), shp)).ravel()
            out = np.empty(len(xs), np.int32)
            L.w3_biomes_at(deco_core._ct.addressof(nb), len(xs), xs.ctypes.data, ys.ctypes.data, zs.ctypes.data,
                           out.ctypes.data)
            return out.reshape(shp)
        qx, qy, qz = fuzzy_biome_cell(self.zseed, x, y, z)
        iy = np.clip(qy - cols["qy0"], 0, box.shape[0] - 1)
        return box[iy, qz - cols["qz0"], qx - cols["qx0"]]

    def cold_enough_to_snow(self, biome, x, y, z):
        """Biome.coldEnoughToSnow at blocks: the height-adjusted temperature < 0.15 (float)."""
        b = np.clip(biome, 0, 255)
        t = self._btemp[b].astype(np.float32)
        fz = self._bfrozen[b]
        if fz.any():
            import surface_ice as si
            idx = np.nonzero(fz)[0]
            for k in idx:                                   # frozen oceans: a few columns
                t[k] = np.float32(si._temp(int(x[k]), int(z[k]), float(t[k])))
        snow_level = self.sea + 17
        hi = y > snow_level
        if hi.any():
            if self._temp_noise is None:
                self._temp_noise = mn.PerlinSimplex(1234, [0])
            idx = np.nonzero(hi)[0]
            xs = (x[idx].astype(np.float32) / np.float32(8.0)).astype(np.float64)
            zs = (z[idx].astype(np.float32) / np.float32(8.0)).astype(np.float64)
            v = (self._temp_noise.value(xs, zs) * 8.0).astype(np.float32)
            yy = y[idx].astype(np.float32)
            t[idx] = t[idx] - (v + yy - np.float32(snow_level)) * np.float32(0.05) / np.float32(40.0)
        return t < np.float32(0.15)

    # badlands bands
    def _clay_bands(self):
        if self._bands is None:
            r = self.rs.random.from_hash("minecraft:clay_bands")
            T = PALETTE.id("minecraft:terracotta")
            O = PALETTE.id("minecraft:orange_terracotta")
            Y = PALETTE.id("minecraft:yellow_terracotta")
            B = PALETTE.id("minecraft:brown_terracotta")
            R = PALETTE.id("minecraft:red_terracotta")
            W = PALETTE.id("minecraft:white_terracotta")
            G = PALETTE.id("minecraft:light_gray_terracotta")
            bands = [T] * 192
            i = 0
            while i < 192:
                i += r.next_int(5) + 1
                if i < 192:
                    bands[i] = O
                i += 1

            def make(base, st):
                n = r.next_int_between(6, 15)
                for _ in range(n):
                    width = base + r.next_int(3)
                    start = r.next_int(192)
                    p = 0
                    while start + p < 192 and p < width:
                        bands[start + p] = st
                        p += 1
            make(1, Y)
            make(2, B)
            make(1, R)
            wc = r.next_int_between(9, 15)
            i = start = 0
            while i < wc and start < 192:
                bands[start] = W
                if start - 1 > 0 and r.next_bool():
                    bands[start - 1] = G
                if start + 1 < 192 and r.next_bool():
                    bands[start + 1] = G
                i += 1
                start += r.next_int(16) + 4
            self._bands = np.array(bands, np.int32)
        return self._bands

    def band_ids(self, x, y, z, cols, col):
        k = "n:minecraft:clay_bands_offset"
        if k not in cols:
            cols[k] = self.rs.noise("clay_bands_offset").value(cols["x"], 0.0, cols["z"])
        off = np.floor(cols[k][col] * 4.0 + 0.5).astype(np.int64)
        b = self._clay_bands()
        return b[(y + off + 192) % 192]

    # ── a chunk ─────────────────────────────────────────────────────────────
    def chunk(self, cx, cz, freeze=True) -> Chunk:
        import terrain
        sw = getattr(self, "structures", None)                      # (27/11) the structures' Beardifier
        rig, jun = sw.beard(cx, cz) if sw is not None else ((), ())
        cset = None
        three = terrain.chunk_carve(self.seed, self.mc, cx, cz, rig, jun, large=self.large)  # (27/11) + the carvers' cells
        if three is not None:
            raw, car, cset = three
            both = (raw, car)
        else:
            both = terrain.chunk_both(self.seed, self.mc, cx, cz, rig, jun, large=self.large)  # (22/11) one pass: before / after
        if both is not None:
            raw, car = both
        else:
            raw = terrain.chunk_underground_ex(self.seed, self.mc, cx, cz, flags=2, large=self.large)   # no carvers
            car = terrain.chunk_underground_ex(self.seed, self.mc, cx, cz, flags=0, large=self.large)
        if raw is None or car is None:
            raise RuntimeError("terrain library unavailable")
        a = np.frombuffer(raw, np.uint8).reshape(HEIGHT, 16, 16).copy()        # [y, z, x]
        ac = np.frombuffer(car, np.uint8).reshape(HEIGHT, 16, 16)
        x0, z0 = cx * 16, cz * 16
        xs = (x0 + np.arange(16))[None, :].repeat(16, 0).ravel()               # column order z*16+x
        zs = (z0 + np.arange(16))[:, None].repeat(16, 1).ravel()
        cols = dict(x=xs.astype(np.float64), z=zs.astype(np.float64), xi=xs, zi=zs,
                    qx0=((x0 - 2) >> 2), qz0=((z0 - 2) >> 2))

        # surface biome (at the starting height, as buildSurface) for the extensions
        flat = a.reshape(HEIGHT, 256)
        nonair = flat != 1
        top0 = np.where(nonair.any(0), HEIGHT - 1 - np.argmax(nonair[::-1], axis=0), 0) + MIN_Y
        start_h = top0 + 1                         # (27/11) getHeight (the top block's y) + 1 (was + 2: pillars lost)
        sb = self.biome_at_blocks(xs, start_h, zs, cols)

        solid0 = flat == 0                         # (27/11) the noise's solid blocks (what the carvers saw)
        self._eroded_badlands(flat, xs, zs, sb, start_h)
        veins = self._ore_veins(cx, cz, flat)                  # (27/11) OreVeinifier: copper / iron veins

        nonair = flat != 1
        top = np.where(nonair.any(0), HEIGHT - 1 - np.argmax(nonair[::-1], axis=0), 0) + MIN_Y
        cols["wsh"] = top + 1                                                     # WORLD_SURFACE_WG
        cols["depth"] = self._surface_depth(cols)
        cols["steep"] = self._steep(cols["wsh"].reshape(16, 16)).ravel()
        cols["minsurf"] = self._min_surface(cx, cz, cols)

        blocks = np.where(flat == 0, STONE, np.where(flat == 2, WATER, np.where(flat == 3, LAVA, AIR)))
        blocks = blocks.astype(np.uint16)

        # stone depths and water heights, per column, from the top down
        import deco_core
        L = deco_core.native_lib()
        if L is not None and hasattr(L, "w3_surface_cells"):        # (22/11) the cells in C (column order:
            f8 = np.ascontiguousarray(flat, np.uint8)                 # sorted by column instead of by y,
            cap = HEIGHT * 256                                         # each cell's result is its own)
            yi, ci, sav, sbv, whv = (np.empty(cap, np.int64) for _ in range(5))
            win = HEIGHT * 2 if self._has_deep(cx, cz) else self.DEPTH_WINDOW
            k = L.w3_surface_cells(f8.ctypes.data, HEIGHT, 256, win, cap, yi.ctypes.data, ci.ctypes.data,
                                   sav.ctypes.data, sbv.ctypes.data, whv.ctypes.data)
            yi, ci, sav, sbv, whv = yi[:k], ci[:k], sav[:k], sbv[:k], whv[:k]
        else:
            sa, sbel, wh = self._depths(flat)
            solid = flat == 0
            dw = HEIGHT * 2 if self._has_deep(cx, cz) else self.DEPTH_WINDOW
            win = solid & ((sa <= dw) | (sbel <= dw)
                           | (np.arange(HEIGHT)[:, None] + MIN_Y <= 8))
            yi, ci = np.nonzero(win)
            sav, sbv, whv = sa[yi, ci], sbel[yi, ci], wh[yi, ci]
        if len(yi):
            ctx = _Ctx(self, xs[ci], yi + MIN_Y, zs[ci], ci, sav, sbv, whv, cols)
            ids = self.rule.apply(ctx)
            ok = ids >= 0
            blocks[yi[ok], ci[ok]] = ids[ok].astype(np.uint16)

        if veins is not None:                                   # the surface rules only touch the default block
            vm = veins != 0
            if self.data.get("_adapted_263"):                   # (03/12) 26.3: the bedrock floor rule comes first
                vm &= blocks != PALETTE.id("minecraft:bedrock")
            blocks[vm] = veins[vm]
        self._frozen_ocean(blocks, xs, zs, sb, start_h, cols)

        # carvers: what they removed
        cf = ac.reshape(HEIGHT, 256)
        if cset is not None:                      # (27/11) every cell a carver went through, whatever its block:
            cs = cset.reshape(HEIGHT, 256)          # the surface extensions (pillars, icebergs) are carved too
            carved = cs != 0
            cf = np.where(carved, cs - 1, cf)
        else:
            carved = solid0 & (cf != 0)           # (27/11) not the extensions' blocks over air (pillars, icebergs)
        if carved.any():
            carved &= self._carver_replaceable(blocks)      # (27/11) bedrock (the surface rules) stays
            prev = blocks.copy()
            blocks[carved] = np.where(cf[carved] == 2, WATER, np.where(cf[carved] == 3, LAVA, AIR))
            self._regrow(blocks, prev, carved)

        if freeze:
            self._freeze_top(blocks, xs, zs, cols)

        nonair = blocks != AIR
        h = np.where(nonair.any(0), HEIGHT - 1 - np.argmax(nonair[::-1], axis=0), 0)
        topb = blocks[h, np.arange(256)]
        tb = self.biome_at_blocks(xs, h + MIN_Y, zs, cols)
        return Chunk(cx, cz, blocks.reshape(HEIGHT, 16, 16), tb.reshape(16, 16).astype(np.int32),
                     (h + MIN_Y).reshape(16, 16).astype(np.int32), topb.reshape(16, 16))

    def _carver_replaceable(self, blocks):
        """WorldCarver.canReplaceBlock: the blocks of #overworld_carver_replaceables (after the surface rules);
        (03/12) 26.3: the carving mask's every block but #uncarvable (ore veins carved too)."""
        tag = self.__dict__.get("_carv_tag")
        if tag is None and self.data.get("_adapted_263"):
            unc = frozenset(self.data.get("block_tags", {}).get("minecraft:uncarvable", ()))
            tag = self._carv_tag = frozenset(b for b in PALETTE.block if b not in unc)
            self._carv_unc = unc
        if tag is None:
            t = self.data.get("block_tags", {}).get("minecraft:overworld_carver_replaceables")
            if t is None:              # (28/11) 1.18.2: the set is in WorldCarver's code; 1.19 made it this tag
                t = data_for(23).get("block_tags", {}).get("minecraft:overworld_carver_replaceables", ())
            tag = self._carv_tag = frozenset(t)
        n = len(PALETTE.block)
        lut = self.__dict__.get("_carv_lut")
        if lut is None or self.__dict__.get("_carv_n") != n:      # (03/12) rebuilt when the palette grew
            self._carv_n = n
            unc = self.__dict__.get("_carv_unc")
            lut = np.array([(PALETTE.block[i] not in unc) if unc is not None else (PALETTE.block[i] in tag)
                            for i in range(n)] + [False] * 1024, bool)
            self._carv_lut = lut
        return lut[blocks]

    # (27/11) ore veins: the noise step's material rule (aquifer, then OreVeinifier), on the default block only
    _VEIN_Y0, _VEIN_Y1 = -60, 51

    def _ore_veins(self, cx, cz, flat):
        """[384, 256] uint16 block ids of the copper / iron veins (0 elsewhere), as NoiseChunk computes them:
        vein_toggle / vein_a / vein_b interpolated over the 4×8×4 cells (rangeChoice −60…51 at the corners),
        vein_gap per block, the "minecraft:ore" positional random."""
        if not self.data.get("ore_veins", True):
            return None
        lo = self._VEIN_Y0 - MIN_Y
        hi = self._VEIN_Y1 - MIN_Y + 1
        sub = flat[lo:hi]
        if not (sub == 0).any():
            return None
        rs = self.rs
        x0, z0 = cx * 16, cz * 16
        nn = [rs.noise(k).native() for k in ("ore_veininess", "ore_vein_a", "ore_vein_b", "ore_gap")]
        if all(k is not None for k in nn):                      # (23/12) in C, the same blocks (30 times faster)
            P, fac = PALETTE, rs.factory("ore")
            ids = np.array([P.id("minecraft:" + k) for k in ("raw_copper_block", "copper_ore", "granite",
                                                             "raw_iron_block", "deepslate_iron_ore", "tuff")], np.int32)
            f8 = np.ascontiguousarray(flat, np.uint8)
            out = np.zeros((HEIGHT, 256), np.uint16)
            k = nn[0][0].w3_ore_veins(f8.ctypes.data, nn[0][2], nn[1][2], nn[2][2], nn[3][2], fac.lo, fac.hi, x0, z0,
                                      1 if self.data.get("_adapted_263") else 0, ids.ctypes.data, out.ctypes.data)
            return out if k else None
        # cell corners: x, z every 4 blocks, y every 8 from MIN_Y — (04/12) only the 16 rows the vein band's cells
        # use (y -64 … 56; the other 33 were computed for nothing)
        cy = np.arange(MIN_Y, MIN_Y + 16 * 8, 8, dtype=np.float64)
        cxs = x0 + np.arange(0, 17, 4, dtype=np.float64)
        czs = z0 + np.arange(0, 17, 4, dtype=np.float64)
        X, Y, Z = np.meshgrid(cxs, cy, czs, indexing="ij")              # [5, 49, 5]
        v263 = bool(self.data.get("_adapted_263"))
        # (03/12) 26.3: the veins are material rules over density functions — the interpolated noises are kept
        # for y in [-64, 57) (not [-60, 51]), vein_a / vein_b are 1.0 outside (no vein there), and the bands are
        # half-open: copper y in [0, 50), iron [-60, -8)
        inr = (Y >= -64) & (Y < 57) if v263 else (Y >= self._VEIN_Y0) & (Y < self._VEIN_Y1 + 1)

        def corner(name, sc, out=0.0):
            v = rs.noise(name).value(X * sc, Y * sc, Z * sc)
            return np.where(inr, v, out)
        tog_c = corner("ore_veininess", 1.5)
        a_c = corner("ore_vein_a", 4.0, 1.0 if v263 else 0.0)
        b_c = corner("ore_vein_b", 4.0, 1.0 if v263 else 0.0)
        # blocks of the vein band
        yb = np.arange(self._VEIN_Y0, self._VEIN_Y1 + 1)
        cell_y = (yb - MIN_Y) // 8
        fy = ((yb - MIN_Y) % 8) / 8.0
        bx = np.arange(16)
        cell_x, fx = bx // 4, (bx % 4) / 4.0
        cell_z, fz = cell_x, fx

        def interp(c):
            # NoiseInterpolator: y first, then x, then z (Mth.lerp: a + t·(b − a))
            iy, iyy = cell_y[:, None, None], fy[:, None, None]
            iz, izz = cell_z[None, :, None], fz[None, :, None]
            ix, ixx = cell_x[None, None, :], fx[None, None, :]

            def n(dx, dy, dz):
                return c[ix + dx, iy + dy, iz + dz]

            def ly(dx, dz):
                a, b = n(dx, 0, dz), n(dx, 1, dz)
                return a + iyy * (b - a)
            x00, x10 = ly(0, 0), ly(1, 0)
            x01, x11 = ly(0, 1), ly(1, 1)
            z0_ = x00 + ixx * (x10 - x00)
            z1_ = x01 + ixx * (x11 - x01)
            return z0_ + izz * (z1_ - z0_)                                # [y, z, x]
        tog = interp(tog_c)
        cand = (sub == 0).reshape(len(yb), 16, 16)
        copper = tog > 0.0
        e = np.abs(tog)
        Y3 = yb[:, None, None]
        vmax = np.where(copper, 50, -8)
        vmin = np.where(copper, 0, -60)
        j = vmax - Y3
        k = Y3 - vmin
        cand &= (k >= 0) & ((j > 0) if v263 else (j >= 0))
        l_ = np.minimum(j, k).astype(np.float64)
        t = np.clip(l_ / 20.0, 0.0, 1.0)
        f = -0.2 + t * (0.0 - -0.2)
        cand &= ~(e + f < float(np.float32(0.4)))
        if not cand.any():
            return None
        iy, iz, ix = np.nonzero(cand)
        wx, wy, wz = x0 + ix, yb[iy], z0 + iz
        r = rs.factory("ore").at(wx, wy, wz)
        r1 = r.next_float()
        keep = ~(r1 > np.float32(0.7))
        ridged = -0.08 + np.maximum(np.abs(interp(a_c)), np.abs(interp(b_c)))[iy, iz, ix]
        keep &= ~(ridged >= 0.0)
        ee = e[iy, iz, ix]
        tg = np.clip((ee - float(np.float32(0.4))) / (float(np.float32(0.6)) - float(np.float32(0.4))), 0.0, 1.0)
        g = float(np.float32(0.1)) + tg * (float(np.float32(0.3)) - float(np.float32(0.1)))
        r2 = r.next_float().astype(np.float64)
        gap = rs.noise("ore_gap").value(wx.astype(np.float64), wy.astype(np.float64), wz.astype(np.float64))
        ore = (r2 < g) & (gap > float(np.float32(-0.3)))
        r3 = r.next_float()
        raw = r3 < np.float32(0.02)
        cop = copper[iy, iz, ix]
        P = PALETTE
        ids = np.where(cop,
                       np.where(ore, np.where(raw, P.id("minecraft:raw_copper_block"), P.id("minecraft:copper_ore")),
                                P.id("minecraft:granite")),
                       np.where(ore, np.where(raw, P.id("minecraft:raw_iron_block"), P.id("minecraft:deepslate_iron_ore")),
                                P.id("minecraft:tuff")))
        out = np.zeros((HEIGHT, 256), np.uint16)
        sel = keep
        out[(iy + lo)[sel], (iz * 16 + ix)[sel]] = ids[sel]
        return out

    # pieces of buildSurface
    def _surface_depth(self, cols):
        v = self.rs.noise("surface").value(cols["x"], 0.0, cols["z"])
        r = self.rs.random.at(cols["xi"], np.zeros(256, np.int64), cols["zi"]).next_double()
        return np.trunc(v * 2.75 + 3.0 + r * 0.25).astype(np.int64)

    @staticmethod
    def _steep(h):
        """SteepMaterialCondition: the chunk's own WORLD_SURFACE_WG heights (clamped in it)."""
        zi = np.arange(16)
        n = h[np.maximum(zi - 1, 0), :]
        s = h[np.minimum(zi + 1, 15), :]
        out = s >= n + 4
        w = h[:, np.maximum(zi - 1, 0)]
        e = h[:, np.minimum(zi + 1, 15)]
        return out | (w >= e + 4)

    def _min_surface(self, cx, cz, cols):
        import terrain
        x0, z0 = cx * 16, cz * 16
        c = [terrain.prelim_surface(self.seed, self.mc, x0 + dx, z0 + dz, large=self.large) for dx, dz in
             ((0, 0), (16, 0), (0, 16), (16, 16))]
        if None in c:
            c = [cols["wsh"].max()] * 4
        fx = ((cols["xi"] & 15).astype(np.float32) / np.float32(16.0)).astype(np.float64)
        fz = ((cols["zi"] & 15).astype(np.float32) / np.float32(16.0)).astype(np.float64)
        a = c[0] + fx * (c[1] - c[0])
        b = c[2] + fx * (c[3] - c[2])
        p = np.floor(a + fz * (b - a)).astype(np.int64)
        return p + cols["depth"] - 8

    @staticmethod
    def _depths(flat):
        """stoneDepthAbove, stoneDepthBelow, waterHeight of every cell (columns: axis 1)."""
        import deco_core
        L = deco_core.native_lib()
        if L is not None:                                       # (22/11) in C
            f = np.ascontiguousarray(flat, np.uint8)
            sa, sb, wh = (np.empty(f.shape, np.int64) for _ in range(3))
            L.w3_depths(f.ctypes.data, f.shape[0], f.shape[1], sa.ctypes.data, sb.ctypes.data, wh.ctypes.data)
            return sa, sb, wh
        H = flat.shape[0]
        ys = np.arange(H)[:, None]
        solid = flat == 0
        air = flat == 1
        fluid = (flat == 2) | (flat == 3)
        # from the top down (index t = H-1-y)
        s_d = solid[::-1]
        a_d = air[::-1]
        f_d = fluid[::-1]
        cs = np.cumsum(s_d, axis=0)
        t = np.arange(H)[:, None]
        last_air = np.maximum.accumulate(np.where(a_d, t, -1), axis=0)        # index of the last air above (incl.)
        cs_at_air = np.where(last_air >= 0, np.take_along_axis(cs, np.maximum(last_air, 0), 0), 0)
        sa_d = cs - cs_at_air
        # water height: the first fluid after the last air above
        first_fluid = np.where(f_d, t, H + 1)
        # for each t, the minimum fluid index in (last_air, t]: running min reset at airs
        ff = np.full(f_d.shape, H + 1)
        cur = np.full(f_d.shape[1], H + 1)
        for k in range(H):
            cur = np.where(a_d[k], H + 1, cur)
            cur = np.minimum(cur, first_fluid[k])
            ff[k] = cur
        wh_d = np.where(ff <= H, (H - 1 - ff) + MIN_Y + 1, np.iinfo(np.int64).min)
        # stone depth below: y - bottom of the solid run + 1
        nons = ~solid
        idx_up = np.where(nons, ys, -1)
        last_nonstone_below = np.maximum.accumulate(idx_up, axis=0)          # bottom-up
        sb = ys - last_nonstone_below                                         # = y - (bottom - 1)... see below
        sa = sa_d[::-1]
        wh = wh_d[::-1]
        return sa, sb, wh

    def _eroded_badlands(self, flat, xs, zs, sb, start_h):
        idsb = [i for i, n in self.biome_names.items() if n == "minecraft:eroded_badlands"]
        if not idsb:
            return
        m = np.isin(sb, idsb)
        if not m.any():
            return
        idx = np.nonzero(m)[0]
        X, Z = xs[idx].astype(float), zs[idx].astype(float)
        surf = self.rs.noise("badlands_surface").value(X, 0.0, Z)
        pil = self.rs.noise("badlands_pillar").value(X * 0.2, 0.0, Z * 0.2)
        buf = np.minimum(np.abs(surf * 8.25), pil * 15.0)
        roof = np.abs(self.rs.noise("badlands_pillar_roof").value(X * 0.75, 0.0, Z * 0.75) * 1.5)
        for k, c in enumerate(idx):
            pb = buf[k]
            if pb <= 0.0:
                continue
            top = 64.0 + min(pb * pb * 2.5, np.ceil(roof[k] * 50.0) + 24.0)
            sy = int(np.floor(top))
            if start_h[c] > sy:
                continue
            y = sy
            stop = False
            while y >= MIN_Y:
                v = flat[y - MIN_Y, c]
                if v == 0:
                    break
                if v == 2:
                    stop = True
                    break
                y -= 1
            if stop:
                continue
            y = sy
            while y >= MIN_Y and flat[y - MIN_Y, c] == 1:
                flat[y - MIN_Y, c] = 0
                y -= 1

    def _frozen_ocean(self, blocks, xs, zs, sb, start_h, cols):
        ids = [i for i, n in self.biome_names.items() if n in ("minecraft:frozen_ocean", "minecraft:deep_frozen_ocean")]
        m = np.isin(sb, ids)
        if not m.any():
            return
        import surface_ice as si
        if self._ice is None:
            self._ice = si.Ice(self.seed, self.mc)
        ms = cols.get("minsurf")
        for c in np.nonzero(m)[0]:
            x, z = int(xs[c]), int(zs[c])

            def get(y, c=c):
                v = blocks[y - MIN_Y, c]
                return 1 if v == AIR else 2 if v == WATER else 0
            deep = self.biome_names.get(int(sb[c])) == "minecraft:deep_frozen_ocean"
            try:                                  # (27/11) the surface biome, startingHeight, min surface level
                res = self._ice.column(x, z, get, height=int(start_h[c]),
                                       minsurf=None if ms is None else int(ms[c]),
                                       biome=si.DEEP_FROZEN_OCEAN if deep else si.FROZEN_OCEAN)
            except Exception:
                res = {}
            for y, v in res.items():
                blocks[y - MIN_Y, c] = PACKED_ICE if v == si.PICE else SNOW_BLOCK

    def _regrow(self, blocks, prev, carved):
        """CaveWorldCarver: a carved grass / mycelium column regrows its top on the dirt below."""
        g = PALETTE.id("minecraft:grass_block")
        my = PALETTE.id("minecraft:mycelium")
        d = PALETTE.id("minecraft:dirt")
        top = (prev == g) | ((prev == my) if my is not None else False)
        hit = carved & top
        if not hit.any() or d is None:
            return
        yy, cc = np.nonzero(hit)
        for y, c in zip(yy, cc):
            k = y - 1
            while k >= 0 and carved[k, c]:
                k -= 1
            if k >= 0 and blocks[k, c] == d:
                blocks[k, c] = prev[y, c]

    def _freeze_top(self, blocks, xs, zs, cols):
        """freeze_top_layer: water at the top freezes, snow falls (cold enough at that height)."""
        nonair = blocks != AIR
        h = np.where(nonair.any(0), HEIGHT - 1 - np.argmax(nonair[::-1], axis=0), 0)
        top = blocks[h, np.arange(256)]
        ys = h + MIN_Y
        b_up = self.biome_at_blocks(xs, ys + 1, zs, cols)
        cold_up = self.cold_enough_to_snow(b_up, xs, ys + 1, zs)
        b_w = self.biome_at_blocks(xs, ys, zs, cols)
        cold_w = self.cold_enough_to_snow(b_w, xs, ys, zs)
        water = top == WATER
        frz = water & cold_w
        blocks[h[frz], np.nonzero(frz)[0]] = ICE
        snowable = cold_up & ~water & (top != LAVA) & (top != ICE) & (top != PACKED_ICE) & (h + 1 < HEIGHT)
        c = np.nonzero(snowable)[0]
        blocks[h[c] + 1, c] = SNOW
