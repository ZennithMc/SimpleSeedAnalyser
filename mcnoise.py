"""
mcnoise.py — (21/11) the noises and positional randoms of Minecraft 1.18+, vectorised with
numpy (exact: the game's double arithmetic, in the game's order). For the 3D view, which
needs them on whole chunks at once: SurfaceSystem's noises (surface, surface_secondary,
clay_bands_offset, badlands_*, iceberg_*, the surface rules' noise_threshold noises), the
positional randoms (surface depth, vertical gradients: bedrock, deepslate), the biomes'
temperature noise.

The scalar reference is surface_ice.py (checked against the game); test: tools/view3d/
check_mcnoise.py.
"""
from __future__ import annotations

import hashlib
import struct

import numpy as np

M64 = (1 << 64) - 1
SILVER, GOLDEN = 0x6A09E667F3BCC909, 0x9E3779B97F4A7C15
_U = np.uint64


# ── scalar Xoroshiro (initialisations) ───────────────────────────────────────
def _rotl(x, k):
    return ((x << k) | (x >> (64 - k))) & M64


def _mix13(z):
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


class Xoro:
    """XoroshiroRandomSource."""
    __slots__ = ("lo", "hi")

    def __init__(self, lo, hi):
        self.lo, self.hi = lo & M64, hi & M64
        if (self.lo | self.hi) == 0:
            self.lo, self.hi = GOLDEN, SILVER

    @classmethod
    def from_seed(cls, seed):
        lo = (int(seed) & M64) ^ SILVER
        return cls(_mix13(lo), _mix13((lo + GOLDEN) & M64))

    def next_long(self):
        lo, hi = self.lo, self.hi
        r = (_rotl((lo + hi) & M64, 17) + lo) & M64
        hi ^= lo
        self.lo = _rotl(lo, 49) ^ hi ^ ((hi << 21) & M64)
        self.hi = _rotl(hi, 28)
        return r

    def next_int(self, bound):
        l = self.next_long() & 0xFFFFFFFF
        m = l * bound
        n = m & 0xFFFFFFFF
        if n < bound:
            i = ((~bound + 1) & 0xFFFFFFFF) % bound
            while n < i:
                l = self.next_long() & 0xFFFFFFFF
                m = l * bound
                n = m & 0xFFFFFFFF
        return m >> 32

    def next_int_between(self, lo, hi):
        return self.next_int(hi - lo + 1) + lo

    def next_bool(self):
        return (self.next_long() & 1) != 0

    def next_double(self):
        return (self.next_long() >> 11) * 1.1102230246251565E-16

    def next_float(self):
        return float(np.float32((self.next_long() >> 40) * np.float32(5.9604645E-8)))

    def fork_positional(self):
        return Positional(self.next_long(), self.next_long())


def md5_pair(name: str):
    d = hashlib.md5(name.encode("utf-8")).digest()
    return struct.unpack(">QQ", d)


class Positional:
    """XoroshiroPositionalRandomFactory."""
    __slots__ = ("lo", "hi")

    def __init__(self, lo, hi):
        self.lo, self.hi = lo & M64, hi & M64

    def from_hash(self, name):
        a, b = md5_pair(name)
        return Xoro(a ^ self.lo, b ^ self.hi)

    def factory(self, name):
        """RandomState.getOrCreateRandomFactory(name)."""
        return self.from_hash(name).fork_positional()

    def at(self, x, y, z):
        """Vectorised at(x, y, z): a XoroV over the arrays' shape."""
        s = get_seed(x, y, z).astype(np.int64).view(_U) ^ _U(self.lo)
        return XoroV(s, np.full(s.shape, self.hi, dtype=_U))


# ── vectorised Xoroshiro (positional randoms) ────────────────────────────────
def _rotlv(x, k):
    return (x << _U(k)) | (x >> _U(64 - k))


class XoroV:
    """Many Xoroshiro states at once (uint64 arrays)."""
    __slots__ = ("lo", "hi")

    def __init__(self, lo, hi):
        z = (lo == 0) & (hi == 0)
        if z.any():
            lo = np.where(z, _U(GOLDEN), lo)
            hi = np.where(z, _U(SILVER), hi)
        self.lo, self.hi = lo, hi

    def next_long(self):
        with np.errstate(over="ignore"):
            lo, hi = self.lo, self.hi
            r = _rotlv(lo + hi, 17) + lo
            hi = hi ^ lo
            self.lo = _rotlv(lo, 49) ^ hi ^ (hi << _U(21))
            self.hi = _rotlv(hi, 28)
        return r

    def next_float(self):
        """float32 values (the game's nextFloat)."""
        return (self.next_long() >> _U(40)).astype(np.float32) * np.float32(5.9604645E-8)

    def next_double(self):
        return (self.next_long() >> _U(11)).astype(np.float64) * 1.1102230246251565E-16

    def next_int(self, bound):
        """nextInt(bound) — the rare rejection redrawn element by element."""
        l = self.next_long() & _U(0xFFFFFFFF)
        m = l * _U(bound)
        n = m & _U(0xFFFFFFFF)
        bad = n < _U(bound)
        if bad.any():
            thr = ((~bound + 1) & 0xFFFFFFFF) % bound
            bad &= n < _U(thr)
            while bad.any():
                l2 = self.next_long() & _U(0xFFFFFFFF)        # (draws for every element:
                m2 = l2 * _U(bound)                            # only the rejected keep theirs)
                m = np.where(bad, m2, m)
                n = m & _U(0xFFFFFFFF)
                bad &= n < _U(thr)
        return (m >> _U(32)).astype(np.int64)


def get_seed(x, y, z):
    """Mth.getSeed(x, y, z) on int arrays → int64."""
    x = np.asarray(x, dtype=np.int64)
    y = np.asarray(y, dtype=np.int64)
    z = np.asarray(z, dtype=np.int64)
    with np.errstate(over="ignore"):
        a = (x * 3129871) & 0xFFFFFFFF                   # (int) x * 3129871: 32-bit overflow
        a = np.where(a >= (1 << 31), a - (1 << 32), a)
        s = a ^ (z * 116129781) ^ y
        s = s * s * 42317861 + s * 11
    return s >> 16


# ── ImprovedNoise / PerlinNoise / NormalNoise (new initialisation) ───────────
_GRAD = np.array([(1, 1, 0), (-1, 1, 0), (1, -1, 0), (-1, -1, 0), (1, 0, 1), (-1, 0, 1), (1, 0, -1),
                  (-1, 0, -1), (0, 1, 1), (0, -1, 1), (0, 1, -1), (0, -1, -1), (1, 1, 0), (0, -1, 1),
                  (-1, 1, 0), (0, -1, -1)], dtype=np.float64)


def _smooth(t):
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def _lerp(a, p0, p1):
    return p0 + a * (p1 - p0)


class Improved:
    def __init__(self, r: Xoro):
        self.xo = r.next_double() * 256.0
        self.yo = r.next_double() * 256.0
        self.zo = r.next_double() * 256.0
        p = list(range(256))
        for i in range(256):
            j = r.next_int(256 - i)
            p[i], p[i + j] = p[i + j], p[i]
        self.p = np.array(p, dtype=np.int64)

    def _gd(self, h, x, y, z):
        g = _GRAD[h & 15]
        return g[..., 0] * x + g[..., 1] * y + g[..., 2] * z

    def noise(self, x, y, z):
        x = x + self.xo
        y = y + self.yo
        z = z + self.zo
        xf, yf, zf = np.floor(x), np.floor(y), np.floor(z)
        xr, yr, zr = x - xf, y - yf, z - zf
        xi, yi, zi = xf.astype(np.int64), yf.astype(np.int64), zf.astype(np.int64)
        P = self.p
        x0 = P[xi & 255]
        x1 = P[(xi + 1) & 255]
        y00 = P[(x0 + yi) & 255]
        y01 = P[(x0 + yi + 1) & 255]
        y10 = P[(x1 + yi) & 255]
        y11 = P[(x1 + yi + 1) & 255]
        d000 = self._gd(P[(y00 + zi) & 255], xr, yr, zr)
        d100 = self._gd(P[(y10 + zi) & 255], xr - 1.0, yr, zr)
        d010 = self._gd(P[(y01 + zi) & 255], xr, yr - 1.0, zr)
        d110 = self._gd(P[(y11 + zi) & 255], xr - 1.0, yr - 1.0, zr)
        d001 = self._gd(P[(y00 + zi + 1) & 255], xr, yr, zr - 1.0)
        d101 = self._gd(P[(y10 + zi + 1) & 255], xr - 1.0, yr, zr - 1.0)
        d011 = self._gd(P[(y01 + zi + 1) & 255], xr, yr - 1.0, zr - 1.0)
        d111 = self._gd(P[(y11 + zi + 1) & 255], xr - 1.0, yr - 1.0, zr - 1.0)
        a, b, c = _smooth(xr), _smooth(yr), _smooth(zr)
        return _lerp(c, _lerp(b, _lerp(a, d000, d100), _lerp(a, d010, d110)),
                     _lerp(b, _lerp(a, d001, d101), _lerp(a, d011, d111)))


def _wrap(d):
    return d - np.floor(d / 3.3554432E7 + 0.5) * 3.3554432E7


class Perlin:
    def __init__(self, r: Xoro, first, amps):
        pos = r.fork_positional()
        self.levels = [Improved(pos.from_hash(f"octave_{first + k}")) if a != 0.0 else None
                       for k, a in enumerate(amps)]
        self.amps = list(amps)
        self.f_in = 2.0 ** first
        n = len(amps)
        self.f_val = 2.0 ** (n - 1) / (2.0 ** n - 1.0)

    def value(self, x, y, z):
        d = 0.0
        e, f = self.f_in, self.f_val
        for a, lv in zip(self.amps, self.levels):
            if lv is not None:
                d = d + a * lv.noise(_wrap(x * e), _wrap(y * e), _wrap(z * e)) * f
            e *= 2.0
            f /= 2.0
        return d


class Normal:
    """NormalNoise (two PerlinNoise, the second at x 1.0181268882175227)."""

    def __init__(self, r: Xoro, first, amps):
        self.a = Perlin(r, first, amps)
        self.b = Perlin(r, first, amps)
        nz = [i for i, v in enumerate(amps) if v != 0]
        self.k = 0.16666666666666666 / (0.1 * (1.0 + 1.0 / (nz[-1] - nz[0] + 1)))
        self._c = None

    def native(self):
        """(23/12) (the terrain lib, this noise as its C structure, its address), or None (no lib, SSA_W3_PY)."""
        if self._c is None:
            self._c = False
            try:
                import ctypes
                import deco_core
                L = deco_core.native_lib()
                if L is not None and hasattr(L, "w3_noise_normal_n") and hasattr(L, "w3_ore_veins"):
                    import deco_vm
                    s = deco_vm._NNormal()
                    deco_vm._fill_normal(s, self)
                    self._c = (L, s, ctypes.addressof(s))
            except Exception:       # noqa: BLE001 (numpy below)
                self._c = False
        return self._c or None

    def value(self, x, y, z):
        c = self.native()
        if c is not None:                            # (23/12) in C, the same bits
            x, y, z = np.broadcast_arrays(np.asarray(x, np.float64), np.asarray(y, np.float64), np.asarray(z, np.float64))
            shp = x.shape
            x, y, z = (np.ascontiguousarray(a).ravel() for a in (x, y, z))
            out = np.empty(len(x), np.float64)
            c[0].w3_noise_normal_n(c[2], len(x), x.ctypes.data, y.ctypes.data, z.ctypes.data, out.ctypes.data)
            return out.reshape(shp)[()]
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        z = np.asarray(z, dtype=np.float64)
        q = 1.0181268882175227
        return (self.a.value(x, y, z) + self.b.value(x * q, y * q, z * q)) * self.k


# ── PerlinSimplexNoise (the biomes' TEMPERATURE_NOISE etc.: fixed seeds, legacy random) ──
_F2 = 0.5 * (3.0 ** 0.5 - 1.0)
_G2 = (3.0 - 3.0 ** 0.5) / 6.0


class _Simplex:
    def __init__(self, r):
        self.xo = r.next_double() * 256.0
        self.yo = r.next_double() * 256.0
        self.zo = r.next_double() * 256.0
        p = list(range(256))
        for i in range(256):
            j = r.next_int(256 - i)
            p[i], p[i + j] = p[i + j], p[i]
        self.p = np.array(p, dtype=np.int64)

    @staticmethod
    def _c(i, x, y):
        d = 0.5 - x * x - y * y
        g = _GRAD[i]
        dd = d * d
        return np.where(d < 0.0, 0.0, dd * dd * (g[..., 0] * x + g[..., 1] * y))

    def value(self, x, y):
        P = self.p
        d = (x + y) * _F2
        i, j = np.floor(x + d), np.floor(y + d)
        e = (i + j) * _G2
        h, k = x - (i - e), y - (j - e)
        hk = h > k
        l = np.where(hk, 1, 0)
        m = np.where(hk, 0, 1)
        n, o = h - l + _G2, k - m + _G2
        q, r = h - 1.0 + 2.0 * _G2, k - 1.0 + 2.0 * _G2
        s, t = i.astype(np.int64) & 255, j.astype(np.int64) & 255
        u = P[(s + P[t]) & 255] % 12
        v = P[(s + l + P[(t + m) & 255]) & 255] % 12
        w = P[(s + 1 + P[(t + 1) & 255]) & 255] % 12
        return 70.0 * (self._c(u, h, k) + self._c(v, n, o) + self._c(w, q, r))


class PerlinSimplex:
    """PerlinSimplexNoise(new WorldgenRandom(new LegacyRandomSource(seed)), octaves)."""

    def __init__(self, seed, octaves):
        import mineshaft118 as ms
        r = ms.Lcg(seed)
        i, j = -octaves[0], octaves[-1]
        k = i + j + 1
        first = _Simplex(r)
        lv = [None] * k
        if 0 <= j < k and 0 in octaves:
            lv[j] = first
        for m in range(j + 1, k):
            if j - m in octaves:
                lv[m] = _Simplex(r)
            else:
                for _ in range(262):
                    r.next(32)
        self.lv = lv
        self.f_in = 2.0 ** j
        self.f_val = 1.0 / (2.0 ** k - 1.0)

    def value(self, x, y):
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        d = 0.0
        e, f = self.f_in, self.f_val
        for s in self.lv:
            if s is not None:
                d = d + s.value(x * e, y * e) * f
            e /= 2.0
            f *= 2.0
        return d


# ── RandomState ─────────────────────────────────────────────────────────────
class RandomState:
    """The seed's random state: its positional factory, its NormalNoises by name
    (parameters from the version's worldgen/noise data)."""

    def __init__(self, seed, noise_params: dict):
        self.seed = int(seed)
        self.random = Xoro.from_seed(self.seed).fork_positional()
        self.params = noise_params
        self._noises = {}
        self._factories = {}

    def noise(self, name):
        name = name if ":" in name else "minecraft:" + name
        n = self._noises.get(name)
        if n is None:
            p = self.params[name]
            n = Normal(self.random.from_hash(name), int(p["firstOctave"]), [float(a) for a in p["amplitudes"]])
            self._noises[name] = n
        return n

    def factory(self, name):
        name = name if ":" in name else "minecraft:" + name
        f = self._factories.get(name)
        if f is None:
            f = self.random.factory(name)
            self._factories[name] = f
        return f
