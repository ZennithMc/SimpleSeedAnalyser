"""deco_noise.py — (21/11) the noise block-state providers of features (flower forests, plains flowers…):
NormalNoise.create(new WorldgenRandom(new LegacyRandomSource(seed)), parameters)."""
import math

import numpy as np

import mcnoise
from deco_core import LRand, f32, state_of, s32


def java_hash(s):
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return s32(h)


class _LegacyPos:
    def __init__(self, seed):
        self.seed = seed

    def from_hash(self, name):
        return LRand(java_hash(name) ^ self.seed)


class _LegacyForNoise(LRand):
    def fork_positional(self):
        return _LegacyPos(self.next_long())


def legacy_normal(seed, params):
    r = _LegacyForNoise(seed)
    return mcnoise.Normal(r, int(params["firstOctave"]), [float(a) for a in params["amplitudes"]])


# ── (03/12) 26.3: NormalNoise in floats (synth/NormalNoise, NoiseStack, PerlinNoise of 26.3) ──
_F = np.float32
_GRAD = ((1, 1, 0), (-1, 1, 0), (1, -1, 0), (-1, -1, 0), (1, 0, 1), (-1, 0, 1), (1, 0, -1), (-1, 0, -1),
         (0, 1, 1), (0, -1, 1), (0, 1, -1), (0, -1, -1), (1, 1, 0), (0, -1, 1), (-1, 1, 0), (0, -1, -1))
_HALF_ROUND_OFF = float(np.nextafter(1.6777216E7, 0))


def _wrap(x):
    if -_HALF_ROUND_OFF <= x < _HALF_ROUND_OFF:
        return x
    return x - math.floor(x / 3.3554432E7 + 0.5) * 3.3554432E7


def _smooth(t):
    return t * t * t * (t * (t * _F(6.0) - _F(15.0)) + _F(10.0))


def _lerp(a, p0, p1):
    return p0 + a * (p1 - p0)


class _Perlin263:
    def __init__(self, r):
        self.ox, self.oy, self.oz = r.next_double() * 256.0, r.next_double() * 256.0, r.next_double() * 256.0
        p = list(range(256))
        for i in range(256):
            j = r.next_int(256 - i)
            p[i], p[i + j] = p[i + j], p[i]
        self.p = p

    def get(self, x, y, z):
        x, y, z = _wrap(x) + self.ox, _wrap(y) + self.oy, _wrap(z) + self.oz
        fx, fy, fz = math.floor(x), math.floor(y), math.floor(z)
        rx, ry, rz = _F(x - fx), _F(y - fy), _F(z - fz)
        P = self.p

        def pm(i):
            return P[i & 255]

        def gd(h, a, b, c):
            g = _GRAD[h & 15]
            return _F(g[0]) * a + _F(g[1]) * b + _F(g[2]) * c
        x0, x1 = pm(fx), pm(fx + 1)
        a00, a01, a10, a11 = pm(x0 + fy), pm(x0 + fy + 1), pm(x1 + fy), pm(x1 + fy + 1)
        one = _F(1.0)
        d000 = gd(pm(a00 + fz), rx, ry, rz)
        d100 = gd(pm(a10 + fz), rx - one, ry, rz)
        d010 = gd(pm(a01 + fz), rx, ry - one, rz)
        d110 = gd(pm(a11 + fz), rx - one, ry - one, rz)
        d001 = gd(pm(a00 + fz + 1), rx, ry, rz - one)
        d101 = gd(pm(a10 + fz + 1), rx - one, ry, rz - one)
        d011 = gd(pm(a01 + fz + 1), rx, ry - one, rz - one)
        d111 = gd(pm(a11 + fz + 1), rx - one, ry - one, rz - one)
        ax, ay, az = _smooth(rx), _smooth(ry), _smooth(rz)
        l0 = _lerp(ay, _lerp(ax, d000, d100), _lerp(ax, d010, d110))
        l1 = _lerp(ay, _lerp(ax, d001, d101), _lerp(ax, d011, d111))
        return _lerp(az, l0, l1)


class Normal263:
    """NormalNoise(Parameters).create(WorldgenRandom(LegacyRandomSource(seed))) of 26.3: float layers."""

    def __init__(self, seed, prm):
        base_oct = int(prm["base_octave"])
        n = int(prm.get("octave_count", 1))
        base_amp = float(prm.get("base_amplitude", 1.0))
        mods = [float(a) for a in prm.get("amplitude_modifiers") or ()]
        norm = prm.get("normalize", True)
        if norm == "legacy":
            raise NotImplementedError("legacy normalization")
        freq, amp = 2.0 ** base_oct, base_amp
        if norm is not False:
            amp *= 0.5 ** (-(n - 1)) / (0.5 ** (-n) - 1.0)
        octs = []
        for i in range(n):
            m = mods[i] if mods else 1.0
            if m != 0.0:
                octs.append((base_oct + i, freq, amp * m))
            freq *= 2.0
            amp *= 0.5
        target = sum(abs(a) for _o, _f, a in octs)
        var = 0.0
        for _o, _f, a in octs:
            var += (0.2702247831245211 * abs(a)) ** 2
        dev = math.sqrt(var)
        nf = 0.0 if dev == 0.0 else (target * 0.3333333333333333) / (dev * math.sqrt(2.0))
        r = _LegacyForNoise(seed)
        first, second = r.fork_positional(), r.fork_positional()
        self.layers = []
        for o, f, a in octs:
            vf = _F(nf * a)
            p1 = _Perlin263(first.from_hash(f"octave_{o}"))
            p2 = _Perlin263(second.from_hash(f"octave_{o}"))
            self.layers.append((p1, f, vf))
            self.layers.append((p2, f * 1.0181268882175227, vf))

    def get(self, x, y, z):
        v = _F(0.0)
        for p, f, a in self.layers:
            v = v + a * p.get(x * f, y * f, z * f)
        return v


class NoiseStateProvider:
    def __init__(self, t, o, ctx):
        self.t = t
        self.seed = int(o["seed"])
        self.f263 = "base_octave" in o["noise"]                 # (03/12) 26.3's float NormalNoise
        if self.f263:
            self.noise = Normal263(self.seed, o["noise"])
            self.slow = Normal263(self.seed, o["slow_noise"]) if "slow_noise" in o else None
            self.scale = float(f32(o["scale"]))
            self.states = [state_of(s) for s in o.get("states", ())]
            if t == "minecraft:dual_noise_provider":
                v = o["variety"]
                self.vmin, self.vmax = (int(v[0]), int(v[1])) if isinstance(v, list) else (int(v["min_inclusive"]), int(v["max_inclusive"]))
                self.slow_scale = _F(f32(o["slow_scale"]))
            elif t == "minecraft:noise_threshold_provider":
                self.threshold = float(f32(o["threshold"]))
                self.high_chance = f32(o["high_chance"])
                self.default = state_of(o["default_state"])
                self.low = [state_of(s) for s in o["low_states"]]
                self.high = [state_of(s) for s in o["high_states"]]
            return
        self.noise = legacy_normal(self.seed, o["noise"])
        self.scale = float(f32(o["scale"]))
        if t == "minecraft:noise_provider":
            self.states = [state_of(s) for s in o["states"]]
        elif t == "minecraft:dual_noise_provider":
            self.states = [state_of(s) for s in o["states"]]
            v = o["variety"]
            self.vmin, self.vmax = (int(v[0]), int(v[1])) if isinstance(v, list) else (int(v["min_inclusive"]), int(v["max_inclusive"]))
            self.slow = legacy_normal(self.seed, o["slow_noise"])
            self.slow_scale = f32(o["slow_scale"])
        else:
            self.threshold = float(f32(o["threshold"]))
            self.high_chance = f32(o["high_chance"])
            self.default = state_of(o["default_state"])
            self.low = [state_of(s) for s in o["low_states"]]
            self.high = [state_of(s) for s in o["high_states"]]

    def _v(self, n, x, y, z):
        return float(n.value(np.array([x]), np.array([y]), np.array([z]))[0])

    @staticmethod
    def _pick(states, v):
        pv = min(max((1.0 + v) / 2.0, 0.0), 0.9999)
        return states[int(pv * len(states))]

    @staticmethod
    def _pick263(states, v):
        pv = min(max((_F(1.0) + v) / _F(2.0), _F(0.0)), _F(0.9999))
        return states[int(pv * _F(len(states)))]

    def _get263(self, lv, rnd, x, y, z):
        s = self.scale
        if self.t == "minecraft:noise_provider":
            return self._pick263(self.states, self.noise.get(x * s, y * s, z * s))
        if self.t == "minecraft:noise_threshold_provider":
            v = float(self.noise.get(x * s, y * s, z * s))
            if v < self.threshold:
                return self.low[rnd.next_int(len(self.low))]
            if rnd.next_float() < self.high_chance:
                return self.high[rnd.next_int(len(self.high))]
            return self.default

        def slow(px, py, pz):
            ss = self.slow_scale
            return self.slow.get(float(_F(px) * ss), float(_F(py) * ss), float(_F(pz) * ss))
        sv = float(slow(x, y, z))
        t = (sv + 1.0) / 2.0
        lo, hi = float(self.vmin), float(self.vmax + 1)
        var = int(lo if t < 0 else hi if t > 1 else lo + t * (hi - lo))
        poss = [self._pick263(self.states, slow(x + i * 54545, y, z + i * 34234)) for i in range(var)]
        return self._pick263(poss, self.noise.get(x * s, y * s, z * s))

    def get(self, lv, rnd, x, y, z):
        if self.f263:
            return self._get263(lv, rnd, x, y, z)
        if self.t == "minecraft:noise_provider":
            s = self.scale
            return self._pick(self.states, self._v(self.noise, x * s, y * s, z * s))
        if self.t == "minecraft:noise_threshold_provider":
            s = self.scale
            v = self._v(self.noise, x * s, y * s, z * s)
            if v < self.threshold:
                return self.low[rnd.next_int(len(self.low))]
            if rnd.next_float() < self.high_chance:
                return self.high[rnd.next_int(len(self.high))]
            return self.default

        def slow(px, py, pz):
            ss = self.slow_scale
            return self._v(self.slow, f32(px * ss), f32(py * ss), f32(pz * ss))
        sv = slow(x, y, z)
        t = (sv + 1.0) / 2.0
        lo, hi = float(self.vmin), float(self.vmax + 1)
        var = int(lo if t < 0 else hi if t > 1 else lo + t * (hi - lo))
        poss = [self._pick(self.states, slow(x + i * 54545, y, z + i * 34234)) for i in range(var)]
        s = self.scale
        return self._pick(poss, self._v(self.noise, x * s, y * s, z * s))
