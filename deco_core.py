"""deco_core.py — (21/11) the game's chunk decoration (features), core: the decoration random, the world access
(3x3 chunks around the decorated one, heightmaps), value / height / state providers, block predicates,
placement modifiers, the feature order (FeatureSorter) and the per-chunk loop (ChunkGenerator.applyBiomeDecoration).

Transcribed from the game's code (26.2), with the older data formats (1.18.2 → 1.21.x) read too.
Features themselves: deco_features.py, trees: deco_trees.py.
"""
import math
import os
import struct

import numpy as np

from blocks3d import PALETTE as P, F_AIR, F_MOTION, F_SOLID, F_REPLACEABLE, F_STURDY_UP, F_STURDY_DOWN, F_STURDY_SIDE

MIN_Y, HEIGHT = -64, 384
MAX_Y = MIN_Y + HEIGHT          # exclusive
M64 = (1 << 64) - 1
SILVER, GOLDEN = 0x6A09E667F3BCC909, 0x9E3779B97F4A7C15

# Direction.values(): DOWN UP NORTH SOUTH WEST EAST; horizontal plane: NORTH EAST SOUTH WEST
DOWN, UP, NORTH, SOUTH, WEST, EAST = range(6)
DIRS = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))
DIR_NAMES = ("down", "up", "north", "south", "west", "east")
HORIZONTAL = (NORTH, EAST, SOUTH, WEST)
OPPOSITE = (UP, DOWN, SOUTH, NORTH, EAST, WEST)


def f32(v):
    return struct.unpack("f", struct.pack("f", v))[0]


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


def s64(v):
    v &= M64
    return v - (1 << 64) if v & (1 << 63) else v


def _mix13(z):
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


# Mth.sin / cos: the 65536-entry float table
_SIN = None


def _sin_table():
    global _SIN
    if _SIN is None:
        _SIN = np.sin(np.arange(65536, dtype=np.float64) / 10430.378350470453).astype(np.float32).tolist()
    return _SIN


def mth_sin(v):
    return _sin_table()[int(v * 10430.378350470453) & 0xFFFF]


def mth_cos(v):
    return _sin_table()[int(v * 10430.378350470453 + 16384.0) & 0xFFFF]


def floor(v):
    return math.floor(v)


# ── randoms ──────────────────────────────────────────────────────────────────
class _Bits:
    """BitRandomSource on top of next(bits)."""
    _gauss = None

    def next_int(self, bound=None):
        if bound is None:
            return self.next(32)
        if bound <= 0:
            raise ValueError("bound must be positive")
        if bound & (bound - 1) == 0:
            return (bound * self.next(31)) >> 31
        while True:
            s = self.next(31)
            m = s % bound
            if s - m + (bound - 1) < 0x80000000:
                return m

    def next_int_between(self, a, b):           # nextIntBetweenInclusive
        return self.next_int(b - a + 1) + a

    def next_int_range(self, a, b):             # nextInt(origin, bound)
        return a + self.next_int(b - a)

    def next_long(self):
        return s64((self.next(32) << 32) + self.next(32))

    def next_bool(self):
        return self.next(1) != 0

    def next_float(self):
        return self.next(24) * 5.9604644775390625e-08

    def next_double(self):
        return ((self.next(26) << 27) + self.next(27)) * 1.1102230246251565e-16

    def next_gaussian(self):
        if self._gauss is not None:
            g, self._gauss = self._gauss, None
            return g
        while True:
            v1 = 2.0 * self.next_double() - 1.0
            v2 = 2.0 * self.next_double() - 1.0
            s = v1 * v1 + v2 * v2
            if s < 1.0 and s != 0.0:
                break
        m = math.sqrt(-2.0 * math.log(s) / s)
        self._gauss = v2 * m
        return v1 * m


class JRand(_Bits):
    """WorldgenRandom(new XoroshiroRandomSource(...)): setSeed upgrades the seed; next(bits) = nextLong >>> 64-bits."""
    __slots__ = ("lo", "hi", "_gauss")

    def __init__(self, seed=0):
        self._gauss = None
        self.set_seed(seed)

    def set_seed(self, seed):
        lo = (int(seed) & M64) ^ SILVER
        self.lo, self.hi = _mix13(lo), _mix13((lo + GOLDEN) & M64)
        if (self.lo | self.hi) == 0:
            self.lo, self.hi = GOLDEN, SILVER

    def _nl(self):
        lo, hi = self.lo, self.hi
        x = (lo + hi) & M64
        r = ((((x << 17) | (x >> 47)) & M64) + lo) & M64
        hi ^= lo
        self.lo = (((lo << 49) | (lo >> 15)) & M64) ^ hi ^ ((hi << 21) & M64)
        self.hi = ((hi << 28) | (hi >> 36)) & M64
        return r

    def next(self, bits):
        v = self._nl() >> (64 - bits)
        return s32(v) if bits == 32 else v

    def set_decoration_seed(self, seed, x, z):
        self.set_seed(seed)
        a = self.next_long() | 1
        b = self.next_long() | 1
        r = s64(x * a + z * b) ^ seed
        self.set_seed(r)
        return r

    def set_feature_seed(self, seed, index, step):
        self.set_seed(s64(seed + index + 10000 * step))


class LRand(_Bits):
    """LegacyRandomSource (java.util.Random's LCG)."""
    __slots__ = ("s", "_gauss")

    def __init__(self, seed):
        self._gauss = None
        self.s = (int(seed) ^ 0x5DEECE66D) & ((1 << 48) - 1)

    def next(self, bits):
        self.s = (self.s * 0x5DEECE66D + 0xB) & ((1 << 48) - 1)
        return s32(self.s >> (48 - bits))


# ── java.util.HashSet iteration order (BlockPos) ─────────────────────────────
def pos_hash(p):
    x, y, z = p
    return s32((s32(y + s32(z * 31)) * 31) + x)


# ── java.util.HashSet<BlockPos> ─────────────────────────────────────────────
class _N:
    __slots__ = ("h", "k", "next", "parent", "left", "right", "prev", "red", "tree")

    def __init__(self, h, k, nxt=None, tree=False):
        self.h, self.k, self.next = h, k, nxt
        self.parent = self.left = self.right = self.prev = None
        self.red = False
        self.tree = tree


def _rotl(root, p):
    r = p.right
    if r is not None:
        rl = p.right = r.left
        if rl is not None:
            rl.parent = p
        pp = r.parent = p.parent
        if pp is None:
            root = r
            r.red = False
        elif pp.left is p:
            pp.left = r
        else:
            pp.right = r
        r.left = p
        p.parent = r
    return root


def _rotr(root, p):
    l = p.left
    if l is not None:
        lr = p.left = l.right
        if lr is not None:
            lr.parent = p
        pp = l.parent = p.parent
        if pp is None:
            root = l
            l.red = False
        elif pp.right is p:
            pp.right = l
        else:
            pp.left = l
        l.right = p
        p.parent = l
    return root


def _balance(root, x):
    x.red = True
    while True:
        xp = x.parent
        if xp is None:
            x.red = False
            return x
        if not xp.red:
            return root
        xpp = xp.parent
        if xpp is None:
            return root
        xppl = xpp.left
        if xp is xppl:
            xppr = xpp.right
            if xppr is not None and xppr.red:
                xppr.red = False
                xp.red = False
                xpp.red = True
                x = xpp
            else:
                if x is xp.right:
                    x = xp
                    root = _rotl(root, x)
                    xp = x.parent
                    xpp = None if xp is None else xp.parent
                if xp is not None:
                    xp.red = False
                    if xpp is not None:
                        xpp.red = True
                        root = _rotr(root, xpp)
        else:
            if xppl is not None and xppl.red:
                xppl.red = False
                xp.red = False
                xpp.red = True
                x = xpp
            else:
                if x is xp.left:
                    x = xp
                    root = _rotr(root, x)
                    xp = x.parent
                    xpp = None if xp is None else xp.parent
                if xp is not None:
                    xp.red = False
                    if xpp is not None:
                        xpp.red = True
                        root = _rotl(root, xpp)


class JHashSet:
    def __init__(self):
        self.tab = None
        self.size = 0
        self.thr = 0

    @staticmethod
    def _hash(p):
        h = ((p[1] + p[2] * 31) * 31 + p[0]) & 0xFFFFFFFF
        return h ^ (h >> 16)

    def _resize(self):
        old = self.tab
        oc = 0 if old is None else len(old)
        if oc == 0:
            nc, self.thr = 16, 12
        else:
            nc, self.thr = oc * 2, self.thr * 2
        new = [None] * nc
        self.tab = new
        if old is None:
            return
        for j in range(oc):
            e = old[j]
            if e is None:
                continue
            old[j] = None
            if e.next is None:
                new[e.h & (nc - 1)] = e
            elif e.tree:
                self._split(e, j, oc)
            else:
                loH = loT = hiH = hiT = None
                while e is not None:
                    nx = e.next
                    if e.h & oc == 0:
                        if loT is None:
                            loH = e
                        else:
                            loT.next = e
                        loT = e
                    else:
                        if hiT is None:
                            hiH = e
                        else:
                            hiT.next = e
                        hiT = e
                    e = nx
                if loT is not None:
                    loT.next = None
                    new[j] = loH
                if hiT is not None:
                    hiT.next = None
                    new[j + oc] = hiH

    def _root_front(self, root):
        tab = self.tab
        i = root.h & (len(tab) - 1)
        first = tab[i]
        if root is not first:
            rn, rp = root.next, root.prev
            if rn is not None:
                rn.prev = rp
            if rp is not None:
                rp.next = rn
            if first is not None:
                first.prev = root
            root.next = first
            root.prev = None
            tab[i] = root

    def _treeify(self, hd):
        root = None
        x = hd
        while x is not None:
            nx = x.next
            x.left = x.right = None
            if root is None:
                x.parent = None
                x.red = False
                root = x
            else:
                p = root
                while True:
                    d = -1 if p.h > x.h else 1          # (no equal hashes: tieBreakOrder unused)
                    xp = p
                    p = p.left if d <= 0 else p.right
                    if p is None:
                        x.parent = xp
                        if d <= 0:
                            xp.left = x
                        else:
                            xp.right = x
                        root = _balance(root, x)
                        break
            x = nx
        self._root_front(root)

    def _untreeify(self, hd):
        h = t = None
        q = hd
        while q is not None:
            n = _N(q.h, q.k)
            if t is None:
                h = n
            else:
                t.next = n
            t = n
            q = q.next
        return h

    def _split(self, b, index, bit):
        loH = loT = hiH = hiT = None
        lc = hc = 0
        e = b
        while e is not None:
            nx = e.next
            e.next = None
            if e.h & bit == 0:
                e.prev = loT
                if loT is None:
                    loH = e
                else:
                    loT.next = e
                loT = e
                lc += 1
            else:
                e.prev = hiT
                if hiT is None:
                    hiH = e
                else:
                    hiT.next = e
                hiT = e
                hc += 1
            e = nx
        tab = self.tab
        if loH is not None:
            if lc <= 6:
                tab[index] = self._untreeify(loH)
            else:
                tab[index] = loH
                if hiH is not None:
                    self._treeify(loH)
        if hiH is not None:
            if hc <= 6:
                tab[index + bit] = self._untreeify(hiH)
            else:
                tab[index + bit] = hiH
                if loH is not None:
                    self._treeify(hiH)

    def _treeify_bin(self, h):
        tab = self.tab
        n = len(tab)
        if n < 64:
            self._resize()
            return
        i = (n - 1) & h
        e = tab[i]
        hd = tl = None
        while e is not None:
            p = _N(e.h, e.k, tree=True)
            if tl is None:
                hd = p
            else:
                p.prev = tl
                tl.next = p
            tl = p
            e = e.next
        tab[i] = hd
        if hd is not None:
            self._treeify(hd)

    def _put_tree(self, first, h, k):
        root = first
        while root.parent is not None:
            root = root.parent
        p = root
        while True:
            if p.h > h:
                d = -1
            elif p.h < h:
                d = 1
            elif p.k == k:
                return False
            else:
                d = 1                                   # (tie: not met with distinct hashes)
            xp = p
            p = p.left if d <= 0 else p.right
            if p is None:
                xpn = xp.next
                x = _N(h, k, xpn, tree=True)
                if d <= 0:
                    xp.left = x
                else:
                    xp.right = x
                xp.next = x
                x.parent = x.prev = xp
                if xpn is not None:
                    xpn.prev = x
                self._root_front(_balance(root, x))
                return True

    def add(self, k):
        h = self._hash(k)
        if self.tab is None:
            self._resize()
        tab = self.tab
        i = (len(tab) - 1) & h
        p = tab[i]
        if p is None:
            tab[i] = _N(h, k)
        elif p.h == h and p.k == k:
            return False
        elif p.tree:
            if not self._put_tree(p, h, k):
                return False
        else:
            bc = 0
            while True:
                e = p.next
                if e is None:
                    p.next = _N(h, k)
                    if bc >= 7:
                        self._treeify_bin(h)
                    break
                if e.h == h and e.k == k:
                    return False
                p = e
                bc += 1
        self.size += 1
        if self.size > self.thr:
            self._resize()
        return True

    def __iter__(self):
        for b in (self.tab or ()):
            e = b
            while e is not None:
                yield e.k
                e = e.next


def java_hashset_order(positions):
    """(27/11) the iteration order of a java.util.HashSet<BlockPos> filled in this order: a faithful HashMap
    (resizes, bins treeified past 8 entries — red-black trees, moveRootToFront, putTreeVal's links — splits,
    untreeify). Checked against java on random sets and dense boxes (the old model missed the tree bins)."""
    s = JHashSet()
    for p in positions:
        s.add(tuple(p))
    return list(s)


def shuffled(lst, rnd):
    """Util.shuffledCopy / Util.shuffle."""
    a = list(lst)
    for i in range(len(a), 1, -1):
        j = rnd.next_int(i)
        a[i - 1], a[j] = a[j], a[i - 1]
    return a


def pick(lst, rnd):
    return lst[rnd.next_int(len(lst))]


# ── JSON helpers (old and new formats) ───────────────────────────────────────
def unwrap(o):
    if isinstance(o, dict) and "value" in o and "type" in o and len(o) == 2 and isinstance(o["value"], dict):
        d = dict(o["value"])
        d["type"] = o["type"]
        return d
    return o


def tname(o):
    t = o.get("type", "") if isinstance(o, dict) else ""
    return t if ":" in t else "minecraft:" + t


def state_of(o):
    """A block state JSON ({Name, Properties}) → palette id."""
    if isinstance(o, str):
        return P.id(o)
    return P.state(o["Name"], o.get("Properties"))


def blocks_of(o, ctx):
    """A block list / tag / single id → set of block names."""
    if o is None:
        return set()
    if isinstance(o, str):
        if o.startswith("#"):
            return set(ctx.tags.get(o[1:], ()))
        return {o if ":" in o else "minecraft:" + o}
    if isinstance(o, dict) and "Name" in o:
        return {o["Name"]}
    out = set()
    for e in o:
        out |= blocks_of(e, ctx)
    return out


# ── int / float / height providers ───────────────────────────────────────────
def int_provider(o):
    """IntProvider JSON → function(rnd) → int."""
    if isinstance(o, (int, float)):
        v = int(o)
        return lambda r: v
    o = unwrap(o)
    t = tname(o)
    if t == "minecraft:constant":
        v = int(o["value"])
        return lambda r: v
    if t == "minecraft:uniform":
        a, b = int(o.get("min_inclusive", 0)), int(o.get("max_inclusive", 0))
        return lambda r: r.next_int(b - a + 1) + a
    if t == "minecraft:biased_to_bottom":
        a, b = int(o["min_inclusive"]), int(o["max_inclusive"])
        return lambda r: a + r.next_int(r.next_int(b - a + 1) + 1)
    if t == "minecraft:clamped":
        src = int_provider(o["source"])
        a, b = int(o["min_inclusive"]), int(o["max_inclusive"])
        return lambda r: min(max(src(r), a), b)
    if t == "minecraft:clamped_normal":
        mean, dev = f32(o["mean"]), f32(o["deviation"])
        a, b = f32(o["min_inclusive"]), f32(o["max_inclusive"])
        return lambda r: int(min(max(f32(mean + f32(f32(r.next_gaussian()) * dev)), a), b))
    if t == "minecraft:trapezoid":
        a = int(o["min"] if "min" in o else o["min_inclusive"])
        b = int(o["max"] if "max" in o else o["max_inclusive"])
        pl = int(o.get("plateau", 0))

        def tr(r):
            if pl == 0 and b == -a:
                return r.next_int(b + 1) - r.next_int(b + 1)
            rng = b - a
            if pl == rng:
                return r.next_int(b - a + 1) + a
            ps = (rng - pl) // 2
            pe = rng - ps
            return a + r.next_int(pe + 1) + r.next_int(ps + 1)
        return tr
    if t == "minecraft:weighted_list":
        items = [(int(e.get("weight", 1)), int_provider(e.get("data"))) for e in o["distribution"]]
        tot = sum(w for w, _ in items)

        def wl(r):
            k = r.next_int(tot)
            for w, f in items:
                k -= w
                if k < 0:
                    return f(r)
        return wl
    raise NotImplementedError(t)


def float_provider(o):
    if isinstance(o, (int, float)):
        v = f32(o)
        return lambda r: v
    o = unwrap(o)
    t = tname(o)
    if t == "minecraft:constant":
        v = f32(o["value"])
        return lambda r: v
    if t == "minecraft:uniform":
        a, b = f32(o.get("min_inclusive", 0.0)), f32(o.get("max_exclusive", 1.0))
        return lambda r: f32(f32(r.next_float() * f32(b - a)) + a)
    if t == "minecraft:clamped_normal":
        mean, dev, a, b = f32(o["mean"]), f32(o["deviation"]), f32(o["min"]), f32(o["max"])
        return lambda r: min(max(f32(mean + f32(f32(r.next_gaussian()) * dev)), a), b)
    if t == "minecraft:trapezoid":
        a, b, pl = f32(o["min"]), f32(o["max"]), f32(o.get("plateau", 0.0))
        rng = f32(b - a)
        ps = f32(f32(rng - pl) / f32(2.0))
        pe = f32(rng - ps)
        return lambda r: f32(f32(a + f32(r.next_float() * pe)) + f32(r.next_float() * ps))
    raise NotImplementedError(t)


def anchor(o):
    """VerticalAnchor JSON → absolute y (overworld: min -64, height 384)."""
    if "absolute" in o:
        return int(o["absolute"])
    if "above_bottom" in o:
        return MIN_Y + int(o["above_bottom"])
    if "below_top" in o:
        return HEIGHT - 1 + MIN_Y - int(o["below_top"])
    raise ValueError(o)


def height_provider(o):
    if isinstance(o, dict) and ("absolute" in o or "above_bottom" in o or "below_top" in o):
        v = anchor(o)
        return lambda r: v
    o = unwrap(o)
    t = tname(o)
    if t == "minecraft:constant":
        v = anchor(o["value"])
        return lambda r: v
    if t == "minecraft:uniform":
        a, b = anchor(o["min_inclusive"]), anchor(o["max_inclusive"])
        return lambda r: a if a > b else r.next_int(b - a + 1) + a
    if t == "minecraft:trapezoid":
        a, b, pl = anchor(o["min_inclusive"]), anchor(o["max_inclusive"]), int(o.get("plateau", 0))

        def tr(r):
            if a > b:
                return a
            rng = b - a
            if pl >= rng:
                return r.next_int(b - a + 1) + a
            ps = (rng - pl) // 2
            pe = rng - ps
            return a + r.next_int(pe + 1) + r.next_int(ps + 1)
        return tr
    if t == "minecraft:biased_to_bottom":
        a, b, inner = anchor(o["min_inclusive"]), anchor(o["max_inclusive"]), int(o.get("inner", 1))

        def bb(r):
            if b - a - inner + 1 <= 0:
                return a
            lim = r.next_int(b - a - inner + 1)
            return r.next_int(lim + inner) + a
        return bb
    if t == "minecraft:very_biased_to_bottom":
        a, b, inner = anchor(o["min_inclusive"]), anchor(o["max_inclusive"]), int(o.get("inner", 1))

        def mn(r, lo, hi):
            return lo if lo >= hi else r.next_int(hi - lo + 1) + lo

        def vb(r):
            if b - a - inner + 1 <= 0:
                return a
            up = mn(r, a + inner, b)
            bu = mn(r, a, up - 1)
            return mn(r, a, bu - 1 + inner)
        return vb
    if t == "minecraft:weighted_list":
        items = [(int(e.get("weight", 1)), height_provider(e.get("data"))) for e in o["distribution"]]
        tot = sum(w for w, _ in items)

        def wl(r):
            k = r.next_int(tot)
            for w, f in items:
                k -= w
                if k < 0:
                    return f(r)
        return wl
    raise NotImplementedError(t)


def weighted(entries, rnd):
    """WeightedList.getRandomOrThrow over [(weight, item)]."""
    tot = sum(w for w, _ in entries)
    k = rnd.next_int(tot)
    for w, it in entries:
        k -= w
        if k < 0:
            return it
    return entries[-1][1]


# ── the world being decorated ────────────────────────────────────────────────
HM_WS, HM_OF, HM_MB, HM_MBNL, HM_WS_WG, HM_OF_WG = range(6)
HM_NAMES = {"WORLD_SURFACE": HM_WS, "OCEAN_FLOOR": HM_OF, "MOTION_BLOCKING": HM_MB,
            "MOTION_BLOCKING_NO_LEAVES": HM_MBNL, "WORLD_SURFACE_WG": HM_WS_WG, "OCEAN_FLOOR_WG": HM_OF_WG}


class Level:
    """The blocks of a window of chunks (one dense array blocks[y, z, x] of palette ids), its heightmaps, and
    the write zone of the chunk being decorated (WorldGenRegion: its 3x3 chunks). chunks / hm: per-chunk views."""

    def __init__(self, ctx, cx0, cz0, nx, nz):
        self.ctx = ctx
        self.cx0, self.cz0, self.nx, self.nz = cx0, cz0, nx, nz
        self.bx0, self.bz0 = cx0 * 16, cz0 * 16
        self.W, self.D = nx * 16, nz * 16
        self.b = np.zeros((HEIGHT, self.D, self.W), np.uint16)
        self.h = np.full((6, self.D, self.W), MIN_Y, np.int32)
        self.loaded = np.zeros((nz, nx), np.uint8)
        self.chunks = {}        # (cx, cz) → view of b
        self.hm = {}            # (cx, cz) → view of h [6, 16, 16] (top y + 1, or MIN_Y)
        self._center = (0, 0)
        self._native = None
        self._nbio = None

    @property
    def center(self):
        return self._center

    @center.setter
    def center(self, c):
        self._center = c
        if self._native is not None:
            self._native.ccx, self._native.ccz = c

    def add(self, cx, cz, blocks):
        i, k = (cx - self.cx0) * 16, (cz - self.cz0) * 16
        v = self.b[:, k:k + 16, i:i + 16]
        v[...] = blocks
        self.chunks[(cx, cz)] = v
        hv = self.h[:, k:k + 16, i:i + 16]
        hv[...] = self._heightmaps(blocks)
        self.hm[(cx, cz)] = hv
        self.loaded[cz - self.cz0, cx - self.cx0] = 1

    def _heightmaps(self, b):
        L = native_lib()
        if L is not None and hasattr(L, "w3_heightmaps"):          # (22/11) in C
            n = len(P.flags)
            tab = self.ctx.__dict__.get("_hm_tabs")
            if tab is None or tab[0] != n:
                tab = (n, np.asarray(P.flags, np.uint16), (np.asarray(P.fluid, np.int64) != 0).astype(np.uint8),
                       self._leaf_mask()[:n].astype(np.uint8))
                self.ctx._hm_tabs = tab
            bb = np.ascontiguousarray(b, np.uint16)
            out = np.empty((6, 16, 16), np.int32)
            L.w3_heightmaps(bb.ctypes.data, bb.shape[0], 256, tab[1].ctypes.data, tab[2].ctypes.data,
                            tab[3].ctypes.data, n, out.ctypes.data)
            return out
        fl = np.asarray(P.flags, np.int64)
        fluid = np.asarray(P.fluid, np.int64) != 0
        leaves = self._leaf_mask()
        f = fl[b]
        nonair = (f & F_AIR) == 0
        motion = (f & F_MOTION) != 0
        mb = motion | fluid[b]
        mbnl = mb & ~leaves[b]
        out = np.empty((6, 16, 16), np.int32)
        for k, m in ((HM_WS, nonair), (HM_OF, motion), (HM_MB, mb), (HM_MBNL, mbnl)):
            any_ = m.any(0)
            top = HEIGHT - 1 - np.argmax(m[::-1], axis=0)
            out[k] = np.where(any_, top + MIN_Y + 1, MIN_Y)
        out[HM_WS_WG] = out[HM_WS]
        out[HM_OF_WG] = out[HM_OF]
        return out

    def _leaf_mask(self):
        lv = self.ctx.leaves
        return np.array([P.block[i] in lv for i in range(len(P.block))] + [False] * 4096, bool)

    # access
    def get(self, x, y, z):
        i, k = x - self.bx0, z - self.bz0
        if 0 <= i < self.W and 0 <= k < self.D and MIN_Y <= y < MAX_Y:
            return int(self.b[y - MIN_Y, k, i])
        return 0

    def can_write(self, x, y, z):
        cx, cz = x >> 4, z >> 4
        c = self._center
        if abs(cx - c[0]) > 1 or abs(cz - c[1]) > 1:
            return False
        i, k = cx - self.cx0, cz - self.cz0
        return 0 <= i < self.nx and 0 <= k < self.nz and self.loaded[k, i] != 0

    def set(self, x, y, z, s):
        if not self.can_write(x, y, z):
            return False
        if y < MIN_Y or y >= MAX_Y:
            return False
        self.b[y - MIN_Y, z - self.bz0, x - self.bx0] = s
        self._hm_update(x, y, z, s)
        return True

    def raw_set(self, x, y, z, s):
        """A section write (ores): no heightmap update."""
        self.b[y - MIN_Y, z - self.bz0, x - self.bx0] = s

    def _hm_pred(self, k, s):
        f = P.flags[s]
        if k == HM_WS:
            return not (f & F_AIR)
        if k == HM_OF:
            return bool(f & F_MOTION)
        mb = bool(f & F_MOTION) or P.fluid[s] != 0
        if k == HM_MB:
            return mb
        return mb and P.block[s] not in self.ctx.leaves

    def _hm_update(self, x, y, z, s):
        i, k = x - self.bx0, z - self.bz0
        h = self.h
        for t in (HM_WS, HM_OF, HM_MB, HM_MBNL):
            fa = int(h[t, k, i])
            if y <= fa - 2:
                continue
            if self._hm_pred(t, s):
                if y >= fa:
                    h[t, k, i] = y + 1
            elif fa - 1 == y:
                yy = y - 1
                col = self.b[:, k, i]
                while yy >= MIN_Y and not self._hm_pred(t, int(col[yy - MIN_Y])):
                    yy -= 1
                h[t, k, i] = yy + 1 if yy >= MIN_Y else MIN_Y

    def height(self, t, x, z):
        i, k = x - self.bx0, z - self.bz0
        if 0 <= i < self.W and 0 <= k < self.D:
            return int(self.h[t, k, i])
        return MIN_Y


    # the C side (terrain lib: world3d_native.c)
    def native(self):
        n = self._native
        if n is None:
            n = _native_level(self)
            self._native = n
        if n.nstates != len(P.flags):
            _native_flags(self, n)
        return n

    # block tests
    def is_air(self, x, y, z):
        return bool(P.flags[self.get(x, y, z)] & F_AIR)

    def name(self, x, y, z):
        return P.block[self.get(x, y, z)]

    def biome(self, x, y, z):
        if self.ctx.w.mc >= 36:                  # (22/12) 26.4: read in the chunk, block by block (y clamped to it)
            y = min(max(y, MIN_Y), MAX_Y - 1)
        nb = self._nbio
        if nb is None:
            nb = self._nbio = self._make_nbio()
        if nb:
            i = self._lib.w3_biome(self._nbio_ref, x, y, z)
            if i >= 0:
                return self.ctx.name_of.get(i, "minecraft:plains")
        return self.ctx.biome_at(x, y, z)

    def _make_nbio(self):
        L = native_lib()
        if L is None or not hasattr(self.ctx.w, "quart_box"):
            return False
        qx0, qz0 = (self.bx0 >> 2) - 4, (self.bz0 >> 2) - 4
        QW, QD = (self.W >> 2) + 8, (self.D >> 2) + 8
        self._q = np.ascontiguousarray(self.ctx.w.quart_box(qx0, qz0, QW, QD), np.int32)
        b = _W3Biomes()
        b.q = self._q.ctypes.data
        b.qx0, b.qz0, b.QW, b.QD = qx0, qz0, QW, QD
        b.zseed = self.ctx._zs
        self._nbio_obj = b
        self._nbio_ref = _ct.addressof(b)
        self._lib = L
        return True


# ── block state providers ────────────────────────────────────────────────────
def state_provider_json(o):
    """1.19.4 – 1.21.x write the rule-based providers of disks / ice patches without their type."""
    o = unwrap(o)
    if isinstance(o, dict) and "type" not in o and ("rules" in o or "fallback" in o):
        o = dict(o)
        o["type"] = "minecraft:rule_based_state_provider"
    return o


def _try_set(s, k, v):
    """BlockState.trySetValue: only when the block has the property and the value is one of its values."""
    if k not in P.props[s]:
        return s
    from blocks3d import block_info
    _n, info = block_info(P.block[s])
    if info is None or v not in dict(info["props"]).get(k, ()):
        return s
    return P.with_prop(s, k, v)


def sorted_blocks_of(o, ctx):
    """(03/12) a HolderSet<Block> in its order (a tag's order, a list's order) — for a random element."""
    if isinstance(o, str):
        if o.startswith("#"):
            return list(ctx.tags.get(o[1:], ()))
        return [o if ":" in o else "minecraft:" + o]
    out = []
    for e in o:
        out += sorted_blocks_of(e, ctx)
    return out


_DIR6 = (("down", "y"), ("up", "y"), ("north", "z"), ("south", "z"), ("west", "x"), ("east", "x"))


class StateProvider:
    def __init__(self, o, ctx):
        # (03/12) 26.3: a provider is a name (worldgen/block_state_provider), a block state, or a typed provider
        # ("minecraft:weighted", "rotated", "rule_based"… — the types lost their "_state_provider" suffix)
        if isinstance(o, str):
            n = o if ":" in o else "minecraft:" + o
            named = getattr(ctx, "bsp_defs", {}).get(n)
            o = named if named is not None else {"type": "minecraft:simple_state_provider", "state": n}
        elif isinstance(o, dict) and "Name" in o and "type" not in o:
            o = {"type": "minecraft:simple_state_provider", "state": o}
        o = state_provider_json(o)
        self.t = tname(o)
        self.o = o
        self.ctx = ctx
        t = self.t
        if t in ("minecraft:simple", "minecraft:weighted", "minecraft:randomized_int", "minecraft:rule_based",
                 "minecraft:rotated", "minecraft:random_block", "minecraft:copy_properties", "minecraft:noise",
                 "minecraft:noise_threshold", "minecraft:dual_noise"):
            self._init263(o, ctx)
        elif t == "minecraft:simple_state_provider":
            self.s = state_of(o["state"])
        elif t == "minecraft:weighted_state_provider":
            self.entries = [(int(e.get("weight", 1)), state_of(e["data"])) for e in o["entries"]]
        elif t == "minecraft:rotated_block_provider":
            self.s = state_of(o["state"])
        elif t == "minecraft:randomized_int_state_provider":
            self.src = StateProvider(o["source"], ctx)
            self.prop = o["property"]
            self.vals = int_provider(o["values"])
        elif t == "minecraft:rule_based_state_provider":
            self.fallback = StateProvider(o["fallback"], ctx) if o.get("fallback") else None
            self.rules = [(predicate(r["if_true"], ctx), StateProvider(r["then"], ctx)) for r in o.get("rules", [])]
        elif t in ("minecraft:noise_provider", "minecraft:noise_threshold_provider", "minecraft:dual_noise_provider"):
            from deco_noise import NoiseStateProvider
            self.noise = NoiseStateProvider(t, o, ctx)
        else:
            raise NotImplementedError(t)

    def _init263(self, o, ctx):
        """(03/12) the 26.3 providers (their semantics: stateproviders/*.java of 26.3)."""
        t = self.t
        if t == "minecraft:simple":
            self.t, self.s = "minecraft:simple_state_provider", state_of(o["state"])
        elif t == "minecraft:weighted":
            self.t = "minecraft:weighted_state_provider"
            self.entries = [(int(e.get("weight", 1)), state_of(e["data"])) for e in o["entries"]]
        elif t == "minecraft:randomized_int":
            self.t = "minecraft:randomized_int_state_provider"
            self.src = StateProvider(o["source"], ctx)
            self.prop = o["property"]
            self.vals = int_provider(o["values"])
        elif t == "minecraft:rule_based":
            self.fallback = StateProvider(o["fallback"], ctx) if o.get("fallback") is not None else None
            self.rules = [(predicate(r["if_true"], ctx), StateProvider(r["then"], ctx)) for r in o.get("rules", [])]
        elif t == "minecraft:rotated":
            self.src = StateProvider(o["state"], ctx)
            d = o.get("direction")
            self.dir = None if d is None else [n for n, _a in _DIR6].index(d.split(":")[-1])
        elif t == "minecraft:random_block":
            self.blocks = [state_of(b) for b in sorted_blocks_of(o["blocks"], ctx)]
        elif t == "minecraft:copy_properties":
            self.src = StateProvider(o["source"], ctx)
        else:
            from deco_noise import NoiseStateProvider
            self.noise = NoiseStateProvider(t + "_provider", o, ctx)

    def get(self, lv, rnd, x, y, z):
        t = self.t
        if t == "minecraft:simple_state_provider":
            return self.s
        if t == "minecraft:rotated":                       # (03/12) 26.3: a provider and a direction (6 ways)
            d = self.dir if self.dir is not None else rnd.next_int(6)
            name, ax = _DIR6[d]
            s = _try_set(self.src.get(lv, rnd, x, y, z), "axis", ax)
            return _try_set(s, "facing", name)             # FACING, or HORIZONTAL_FACING for a side
        if t == "minecraft:rule_based":
            r = self.optional(lv, rnd, x, y, z)
            return r if r is not None else lv.get(x, y, z)
        if t == "minecraft:random_block":
            return self.blocks[rnd.next_int(len(self.blocks))] if self.blocks else lv.get(x, y, z)
        if t == "minecraft:copy_properties":
            s, cur = self.src.get(lv, rnd, x, y, z), lv.get(x, y, z)
            for k, v in P.props[cur].items():
                s = P.with_prop(s, k, v)
            return s
        if t == "minecraft:weighted_state_provider":
            return weighted(self.entries, rnd)
        if t == "minecraft:rotated_block_provider":
            ax = "xyz"[rnd.next_int(3)]
            return P.with_prop(self.s, "axis", ax)
        if t == "minecraft:randomized_int_state_provider":
            s = self.src.get(lv, rnd, x, y, z)
            if P.has_prop(s, self.prop):
                return P.with_prop(s, self.prop, self.vals(rnd))
            return s
        if t == "minecraft:rule_based_state_provider":
            r = self.optional(lv, rnd, x, y, z)
            return r if r is not None else lv.get(x, y, z)
        return self.noise.get(lv, rnd, x, y, z)

    def optional(self, lv, rnd, x, y, z):
        if self.t == "minecraft:rule_based":               # (03/12) 26.3: a rule whose provider gives nothing
            for pred, prov in self.rules:                  # falls through to the next one
                if pred(lv, x, y, z):
                    r = prov.optional(lv, rnd, x, y, z)
                    if r is not None:
                        return r
            return None if self.fallback is None else self.fallback.optional(lv, rnd, x, y, z)
        if self.t == "minecraft:random_block":
            return self.blocks[rnd.next_int(len(self.blocks))] if self.blocks else None
        if self.t != "minecraft:rule_based_state_provider":
            return self.get(lv, rnd, x, y, z)
        for pred, prov in self.rules:
            if pred(lv, x, y, z):
                return prov.get(lv, rnd, x, y, z)
        return None if self.fallback is None else self.fallback.get(lv, rnd, x, y, z)


# ── block predicates ─────────────────────────────────────────────────────────
def _off(o):
    v = o.get("offset", (0, 0, 0))
    if isinstance(v, dict):
        return int(v.get("x", 0)), int(v.get("y", 0)), int(v.get("z", 0))
    return int(v[0]), int(v[1]), int(v[2])


def predicate(o, ctx):
    """BlockPredicate JSON → function(level, x, y, z) → bool."""
    o = unwrap(o)
    t = tname(o)
    if t == "minecraft:true":
        return lambda lv, x, y, z: True
    if t == "minecraft:not":
        p = predicate(o["predicate"], ctx)
        return lambda lv, x, y, z: not p(lv, x, y, z)
    if t == "minecraft:all_of":
        ps = [predicate(e, ctx) for e in o["predicates"]]
        return lambda lv, x, y, z: all(p(lv, x, y, z) for p in ps)
    if t == "minecraft:any_of":
        ps = [predicate(e, ctx) for e in o["predicates"]]
        return lambda lv, x, y, z: any(p(lv, x, y, z) for p in ps)
    dx, dy, dz = _off(o)
    if t == "minecraft:matching_blocks":
        names = blocks_of(o["blocks"], ctx)
        return lambda lv, x, y, z: P.block[lv.get(x + dx, y + dy, z + dz)] in names
    if t == "minecraft:matching_block_tag":
        names = set(ctx.tags.get(o["tag"].lstrip("#"), ()))
        return lambda lv, x, y, z: P.block[lv.get(x + dx, y + dy, z + dz)] in names
    if t == "minecraft:matching_fluids":
        fl = blocks_of(o["fluids"], ctx)
        want = set()
        empty = False
        for f in fl:
            if f == "minecraft:empty":                 # (27/11) Fluids.EMPTY: no fluid at all
                empty = True
                continue
            k = 1 if "water" in f else 2
            if ctx.w.mc >= 36:                         # (22/12) 26.4: one fluid, flowing or not (a state: "source")
                src = (o.get("state") or {}).get("source")
                want |= {(k, b) for b in (True, False) if src is None or b == (str(src).lower() == "true")}
            else:
                want.add((k, "flowing" not in f))

        def mf(lv, x, y, z):
            s = lv.get(x + dx, y + dy, z + dz)
            k = P.fluid[s]
            if k == 0:
                return empty
            return (k, bool(P.fluid_src[s])) in want
        return mf
    if t == "minecraft:replaceable":
        return lambda lv, x, y, z: bool(P.flags[lv.get(x + dx, y + dy, z + dz)] & F_REPLACEABLE)
    if t == "minecraft:solid":
        return lambda lv, x, y, z: bool(P.flags[lv.get(x + dx, y + dy, z + dz)] & F_SOLID)
    if t == "minecraft:inside_world_bounds":
        return lambda lv, x, y, z: MIN_Y <= y + dy < MAX_Y
    if t == "minecraft:would_survive":
        s = state_of(o["state"])
        return lambda lv, x, y, z: ctx.survives(lv, s, x + dx, y + dy, z + dz)
    if t == "minecraft:has_sturdy_face":
        d = DIR_NAMES.index(o["direction"])
        return lambda lv, x, y, z: sturdy(lv.get(x + dx, y + dy, z + dz), d)
    if t in ("minecraft:unobstructed",):
        return lambda lv, x, y, z: True
    if t == "minecraft:volume_match":              # (03/12) 26.3: every block of the box (x, z, then y) matches
        mn, mx = [int(v) for v in o["min"]], [int(v) for v in o["max"]]
        m = predicate(o["match"], ctx)

        def vol(lv, x, y, z):
            for ox in range(mn[0], mx[0] + 1):
                for oz in range(mn[2], mx[2] + 1):
                    for oy in range(mn[1], mx[1] + 1):
                        if not m(lv, x + ox, y + oy, z + oz):
                            return False
            return True
        return vol
    if t == "minecraft:below_heightmap":            # (19/12) 26.4: BelowHeightmapPredicate (no offset)
        hm = HM_NAMES[o["heightmap"]]
        return lambda lv, x, y, z: y < lv.height(hm, x, z)
    if t == "minecraft:matching_biomes":
        bs = blocks_of(o.get("biomes"), ctx)
        return lambda lv, x, y, z: lv.biome(x + dx, y + dy, z + dz) in bs
    raise NotImplementedError(t)


def sturdy(s, d):
    f = P.flags[s]
    if d == UP:
        return bool(f & F_STURDY_UP)
    if d == DOWN:
        return bool(f & F_STURDY_DOWN)
    return bool(f & F_STURDY_SIDE)


# ── rule tests (ores) ────────────────────────────────────────────────────────
def _rule_spec(o, ctx):
    """A RuleTest as (state predicate, kind 0 plain / 1 random, probability) for the C ores."""
    t = o.get("predicate_type", "")
    t = t if ":" in t else "minecraft:" + t
    if t == "minecraft:always_true":
        return (lambda s: True), 0, 0.0
    if t == "minecraft:tag_match":
        names = set(ctx.tags.get(o["tag"].lstrip("#"), ()))
        return (lambda s: P.block[s] in names), 0, 0.0
    if t == "minecraft:block_match":
        n = o["block"]
        return (lambda s: P.block[s] == n), 0, 0.0
    if t == "minecraft:blockstate_match":
        sid = state_of(o["block_state"])
        return (lambda s: s == sid), 0, 0.0
    if t == "minecraft:random_block_match":
        n = o["block"]
        return (lambda s: P.block[s] == n), 1, f32(o["probability"])
    if t == "minecraft:random_blockstate_match":
        sid = state_of(o["block_state"])
        return (lambda s: s == sid), 1, f32(o["probability"])
    raise NotImplementedError(t)


def _height_split(o):
    """(03/12) 26.3: the [min, max] of the height_match in a rule tree (one at most), else None."""
    hs = []

    def walk(n):
        t = n.get("predicate_type", "")
        t = t if ":" in t else "minecraft:" + t
        if t == "minecraft:height_match":
            hs.append((int(n.get("min_inclusive", -2032)), int(n.get("max_inclusive", 2031))))
        for k in ("rules",):
            for c in n.get(k, ()):
                walk(c)
        if "rule" in n:
            walk(n["rule"])
    walk(o)
    if len(set(hs)) > 1:
        raise NotImplementedError("several height_match")
    return hs[0] if hs else None


def _rule_y(o, ctx, y_in):
    """(03/12) the rule tree as a state test, its height_match fixed to y_in (True / False)."""
    t = o.get("predicate_type", "")
    t = t if ":" in t else "minecraft:" + t
    if t == "minecraft:height_match":
        return (lambda s: True) if y_in else (lambda s: False)
    if t == "minecraft:any_of":
        fs = [_rule_y(c, ctx, y_in) for c in o["rules"]]
        return lambda s: any(f(s) for f in fs)
    if t == "minecraft:all_of":
        fs = [_rule_y(c, ctx, y_in) for c in o["rules"]]
        return lambda s: all(f(s) for f in fs)
    if t == "minecraft:not":
        f = _rule_y(o["rule"], ctx, y_in)
        return lambda s: not f(s)
    test, kind, _p = _rule_spec(o, ctx)
    if kind:
        raise NotImplementedError("a random test under any_of / all_of")
    return test


def ore_y_ok(kind, prob, y):
    """(03/12) the height gate of the ore target kinds 2 / 3 (the C ore_y_ok)."""
    if kind < 2:
        return True
    b = prob                                       # kinds 2 / 3: the int bits (never through a float: NaN)
    lo, hi = (b & 0xffff), (b >> 16) & 0xffff
    lo, hi = lo - 0x10000 if lo >= 0x8000 else lo, hi - 0x10000 if hi >= 0x8000 else hi
    return (lo <= y <= hi) == (kind == 2)


def ore_target_specs(o, ctx):
    """(03/12) a RuleTest → [(state test, kind, prob)] for the C ores: one, or two halves gated by the height
    (kind 2: y in the range, 3: outside; the range packed as int bits in place of prob, stored in the C prob
    float's bits)."""
    import struct
    t = o.get("predicate_type", "")
    t = t if ":" in t else "minecraft:" + t
    if t not in ("minecraft:any_of", "minecraft:all_of", "minecraft:not", "minecraft:height_match"):
        return [_rule_spec(o, ctx)]
    hr = _height_split(o)
    if hr is None:
        return [(_rule_y(o, ctx, True), 0, 0.0)]
    lo, hi = max(-32768, hr[0]), min(32767, hr[1])
    packed = struct.unpack("<i", struct.pack("<I", (lo & 0xffff) | ((hi & 0xffff) << 16)))[0]   # int bits
    return [(_rule_y(o, ctx, True), 2, packed), (_rule_y(o, ctx, False), 3, packed)]


def rule_test(o, ctx):
    """RuleTest JSON → function(state id, rnd) → bool."""
    t = o.get("predicate_type", "")
    t = t if ":" in t else "minecraft:" + t
    if t == "minecraft:always_true":
        return lambda s, r: True
    if t == "minecraft:tag_match":
        names = set(ctx.tags.get(o["tag"].lstrip("#"), ()))
        return lambda s, r: P.block[s] in names
    if t == "minecraft:block_match":
        n = o["block"]
        return lambda s, r: P.block[s] == n
    if t == "minecraft:blockstate_match":
        sid = state_of(o["block_state"])
        return lambda s, r: s == sid
    if t == "minecraft:random_block_match":
        n, pr = o["block"], f32(o["probability"])
        return lambda s, r: P.block[s] == n and r.next_float() < pr
    if t == "minecraft:random_blockstate_match":
        sid, pr = state_of(o["block_state"]), f32(o["probability"])
        return lambda s, r: s == sid and r.next_float() < pr
    raise NotImplementedError(t)


# ── placement modifiers ──────────────────────────────────────────────────────
_BIOME_INFO_NOISE = None


def biome_info_noise(x, z):
    global _BIOME_INFO_NOISE
    if _BIOME_INFO_NOISE is None:
        import mcnoise
        _BIOME_INFO_NOISE = mcnoise.PerlinSimplex(2345, [0])
    return float(_BIOME_INFO_NOISE.value(np.array([x]), np.array([z]))[0])


def placement(o, ctx):
    """PlacementModifier JSON → function(lv, rnd, pos, top) → list of positions (computed eagerly)."""
    o = unwrap(o)
    t = tname(o)
    if t == "minecraft:count":
        n = int_provider(o["count"])
        return lambda lv, r, p, top: [p] * n(r)
    if t == "minecraft:in_square":
        return lambda lv, r, p, top: [(p[0] + r.next_int(16), p[1], p[2] + r.next_int(16))]
    if t == "minecraft:height_range":
        h = height_provider(o["height"])
        return lambda lv, r, p, top: [(p[0], h(r), p[2])]
    if t == "minecraft:heightmap":
        k = HM_NAMES[o["heightmap"]]

        def hm(lv, r, p, top):
            h = lv.height(k, p[0], p[2])
            return [(p[0], h, p[2])] if h > MIN_Y else []
        return hm
    if t == "minecraft:biome":
        def bf(lv, r, p, top):
            return [p] if ctx.biome_has(lv.biome(*p), top) else []
        return bf
    if t == "minecraft:rarity_filter":
        ch = f32(1.0 / f32(int(o["chance"])))
        return lambda lv, r, p, top: [p] if r.next_float() < ch else []
    if t == "minecraft:surface_water_depth_filter":
        d = int(o["max_water_depth"])
        return lambda lv, r, p, top: [p] if lv.height(HM_WS, p[0], p[2]) - lv.height(HM_OF, p[0], p[2]) <= d else []
    if t == "minecraft:surface_relative_threshold_filter":
        k = HM_NAMES[o["heightmap"]]
        lo, hi = int(o.get("min_inclusive", -(1 << 31))), int(o.get("max_inclusive", (1 << 31) - 1))

        def srt(lv, r, p, top):
            h = lv.height(k, p[0], p[2])
            return [p] if h + lo <= p[1] <= h + hi else []
        return srt
    if t == "minecraft:block_predicate_filter":
        pr = predicate(o["predicate"], ctx)
        return lambda lv, r, p, top: [p] if pr(lv, *p) else []
    if t == "minecraft:environment_scan":
        d = DIRS[DIR_NAMES.index(o["direction_of_search"])]
        tgt = predicate(o["target_condition"], ctx)
        allow = predicate(o["allowed_search_condition"], ctx) if "allowed_search_condition" in o else (lambda lv, x, y, z: True)
        steps = int(o["max_steps"])

        def es(lv, r, p, top):
            x, y, z = p
            if not allow(lv, x, y, z):
                return []
            for _ in range(steps):
                if tgt(lv, x, y, z):
                    return [(x, y, z)]
                x, y, z = x + d[0], y + d[1], z + d[2]
                if y < MIN_Y or y >= MAX_Y:
                    return []
                if not allow(lv, x, y, z):
                    break
            return [(x, y, z)] if tgt(lv, x, y, z) else []
        return es
    if t == "minecraft:random_offset":
        xz = int_provider(o["xz_spread"])
        yy = int_provider(o["y_spread"])

        def ro(lv, r, p, top):
            a = p[0] + xz(r)
            b = p[1] + yy(r)
            c = p[2] + xz(r)
            return [(a, b, c)]
        return ro
    if t == "minecraft:offset":
        if "x" in o:                                   # (03/12) 26.3: three IntProviders, sampled x, y, z
            fx, fy, fz = int_provider(o["x"]), int_provider(o["y"]), int_provider(o["z"])

            def off(lv, r, p, top):
                a = p[0] + fx(r)
                b = p[1] + fy(r)
                c = p[2] + fz(r)
                return [(a, b, c)]
            return off
        ox, oy, oz = _off({"offset": o.get("offset", (0, 0, 0))})
        return lambda lv, r, p, top: [(p[0] + ox, p[1] + oy, p[2] + oz)]
    if t == "minecraft:random_chance":                 # (03/12) 26.3
        ch = f32(o["chance"])
        return lambda lv, r, p, top: [p] if r.next_float() < ch else []
    if t == "minecraft:randomly_selected":             # (03/12) 26.3: Util.getRandom of the modifiers
        subs = [placement(q, ctx) for q in o["placements"]]
        return lambda lv, r, p, top: subs[r.next_int(len(subs))](lv, r, p, top)
    if t == "minecraft:cuboid":                        # (03/12) 26.3 (feature/CuboidPlacement)
        ys, xzs = int_provider(o["y_size"]), int_provider(o["xz_size"])
        edges, inner = bool(o.get("include_edges", False)), bool(o.get("include_interior", False))

        def cub(lv, r, p, top):
            h = ys(r)
            w = xzs(r)
            ln = xzs(r)
            out = []
            for x in range(w + 1):
                ex = x == 0 or x == w
                for y in range(h + 1):
                    ey = y == 0 or y == h
                    for z in range(ln + 1):
                        ez = z == 0 or z == ln
                        if not edges and ((ex and ey) or (ez and ey) or (ex and ez)):
                            continue
                        if not inner and not (ex or ey or ez):
                            continue
                        out.append((p[0] + x, p[1] + y, p[2] + z))
            return out
        return cub
    if t == "minecraft:noise_based_count":
        ratio, fac, off = int(o["noise_to_count_ratio"]), float(o["noise_factor"]), float(o.get("noise_offset", 0.0))

        def nbc(lv, r, p, top):
            v = biome_info_noise(p[0] / fac, p[2] / fac)
            return [p] * max(0, math.ceil((v + off) * ratio))
        return nbc
    if t == "minecraft:noise_threshold_count":
        lvl, below, above = float(o["noise_level"]), int(o["below_noise"]), int(o["above_noise"])

        def ntc(lv, r, p, top):
            v = biome_info_noise(p[0] / 200.0, p[2] / 200.0)
            return [p] * max(0, below if v < lvl else above)
        return ntc
    if t == "minecraft:count_on_every_layer":
        n = int_provider(o["count"])

        def empty(s):
            return bool(P.flags[s] & F_AIR) or P.block[s] in ("minecraft:water", "minecraft:lava")

        def find(lv, x, y0, z, layer):
            cur = lv.get(x, y0, z)
            k = 0
            for y in range(y0, MIN_Y, -1):
                below = lv.get(x, y - 1, z)
                if not empty(below) and empty(cur) and P.block[below] != "minecraft:bedrock":
                    if k == layer:
                        return y
                    k += 1
                cur = below
            return None

        def coel(lv, r, p, top):
            out = []
            layer = 0
            while True:
                found = False
                i = 0
                while i < n(r):
                    x = r.next_int(16) + p[0]
                    z = r.next_int(16) + p[2]
                    y = find(lv, x, lv.height(HM_MB, x, z), z, layer)
                    i += 1
                    if y is None:
                        continue
                    out.append((x, y, z))
                    found = True
                layer += 1
                if not found:
                    return out
        return coel
    if t == "minecraft:fixed_placement":
        pts = [tuple(int(v) for v in q) for q in o.get("positions", [])]

        def fx(lv, r, p, top):
            cx, cz = p[0] >> 4, p[2] >> 4
            return [q for q in pts if q[0] >> 4 == cx and q[2] >> 4 == cz]
        return fx
    if t == "minecraft:carving_mask":
        return lambda lv, r, p, top: []
    raise NotImplementedError(t)


# ── the feature order (FeatureSorter.buildFeaturesPerStep) ───────────────────
def _steps_of(b):
    st = b.get("features", [])
    return [[s] if isinstance(s, str) else list(s) for s in st]


def feature_order(biomes, order):
    """[(step → [placed feature names])] for the biome source of these biome names, in the game's order."""
    import sys
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
    fidx = {}
    names = {}
    edges = {}
    max_step = 0
    for bn in order:
        b = biomes.get(bn)
        if b is None:
            continue
        steps = _steps_of(b)
        max_step = max(max_step, len(steps))
        lst = []
        for i, st in enumerate(steps):
            for f in st:
                if f not in fidx:
                    fidx[f] = len(fidx)
                k = (i, fidx[f])
                names[k] = f
                lst.append(k)
        for i, k in enumerate(lst):
            e = edges.setdefault(k, set())
            if i < len(lst) - 1:
                e.add(lst[i + 1])
    discovered, visiting, out = set(), set(), []

    def dfs(k):
        if k in discovered:
            return False
        if k in visiting:
            return True
        visiting.add(k)
        for n in sorted(edges.get(k, ())):
            if dfs(n):
                return True
        visiting.discard(k)
        discovered.add(k)
        out.append(k)
        return False
    for k in sorted(edges):
        if k not in discovered and dfs(k):
            raise ValueError("feature order cycle")
    out.reverse()
    return [[names[k] for k in out if k[0] == s] for s in range(max_step)]


# ── the C side ───────────────────────────────────────────────────────────────
import ctypes as _ct


class _W3Biomes(_ct.Structure):
    _fields_ = [("q", _ct.c_void_p), ("qx0", _ct.c_int), ("qz0", _ct.c_int), ("QW", _ct.c_int), ("QD", _ct.c_int),
                ("zseed", _ct.c_int64)]


class _W3Level(_ct.Structure):
    _fields_ = [("b", _ct.c_void_p), ("hm", _ct.c_void_p), ("bx0", _ct.c_int), ("bz0", _ct.c_int),
                ("W", _ct.c_int), ("D", _ct.c_int), ("ccx", _ct.c_int), ("ccz", _ct.c_int),
                ("flags", _ct.c_void_p), ("nstates", _ct.c_int), ("loaded", _ct.c_void_p)]


_LIB = None


def native_lib():
    """The terrain lib with the 3D view's C functions, or None."""
    global _LIB
    if _LIB is None and os.environ.get("SSA_W3_PY"):
        _LIB = False
    if _LIB is None:
        try:
            import terrain
            terrain._load()
            L = terrain._LIB
            if L is None or not hasattr(L, "w3_ore"):
                _LIB = False
            else:
                vp, i32, f32_ = _ct.c_void_p, _ct.c_int, _ct.c_float
                L.w3_ore.argtypes = [vp, vp, i32, i32, i32, i32, i32, i32, vp, vp, vp, vp, f32_, vp, i32]
                L.w3_ore.restype = i32
                L.w3_scattered_ore.argtypes = [vp, vp, i32, i32, i32, i32, i32, i32, vp, vp, vp, vp, f32_, vp, i32]
                L.w3_scattered_ore.restype = i32
                L.w3_fuzzy_cells.argtypes = [_ct.c_int64, i32, vp, vp, vp, vp, vp, vp]
                L.w3_fuzzy_cells.restype = None
                L.w3_biome.argtypes = [vp, i32, i32, i32]
                L.w3_biome.restype = i32
                L.w3_bn_new.argtypes = [i32, _ct.c_uint64, i32]
                L.w3_bn_new.restype = vp
                L.w3_quart_box.argtypes = [vp, i32, i32, i32, i32, i32, i32, i32, vp]
                L.w3_quart_box.restype = None
                if hasattr(L, "w3_surface_cells"):
                    L.w3_surface_cells.argtypes = [vp, i32, i32, i32, i32, vp, vp, vp, vp, vp]
                    L.w3_surface_cells.restype = i32
                if hasattr(L, "w3_noise_normal_n") and hasattr(L, "w3_ore_veins"):       # (23/12)
                    L.w3_noise_normal_n.argtypes = [vp, i32, vp, vp, vp, vp]
                    L.w3_noise_normal_n.restype = None
                    L.w3_ore_veins.argtypes = [vp, vp, vp, vp, vp, _ct.c_uint64, _ct.c_uint64, i32, i32, i32, vp, vp]
                    L.w3_ore_veins.restype = i32
                if hasattr(L, "w3_heightmaps"):
                    L.w3_heightmaps.argtypes = [vp, i32, i32, vp, vp, vp, i32, vp]
                    L.w3_heightmaps.restype = None
                if hasattr(L, "w3_quart_box_game"):
                    L.w3_quart_box_game.argtypes = [vp, i32, i32, i32, i32, i32, i32, i32, vp]
                    L.w3_quart_box_game.restype = None
                if hasattr(L, "w3_depths") and hasattr(L, "w3_quart_points") and hasattr(L, "w3_quart_box_game"):
                    L.w3_quart_points.argtypes = [vp, i32, i32, vp, vp, vp, vp]
                    L.w3_quart_points.restype = None
                    L.w3_biomes_at.argtypes = [vp, i32, vp, vp, vp, vp]
                    L.w3_biomes_at.restype = None
                    L.w3_depths.argtypes = [vp, i32, i32, vp, vp, vp]
                    L.w3_depths.restype = None
                    _LIB = L
                else:
                    _LIB = False
        except Exception:
            _LIB = False
    return _LIB or None


def _native_level(lv):
    n = _W3Level()
    n.b = lv.b.ctypes.data
    n.hm = lv.h.ctypes.data
    n.bx0, n.bz0, n.W, n.D = lv.bx0, lv.bz0, lv.W, lv.D
    n.ccx, n.ccz = lv.center
    n.loaded = lv.loaded.ctypes.data
    n.nstates = -1
    n._keep = []
    return n


def _native_flags(lv, n):
    fl = np.asarray(P.flags, np.uint16)
    n._flags = fl
    n.flags = fl.ctypes.data
    n.nstates = len(fl)
