"""deco_features.py — (21/11) the game's features (decoration), transcribed from its code (26.2) and read from
each version's data (1.18.2 → 26.x).  Registry FEATURES: type → function(ctx, lv, rnd, pos, config) → bool.
Trees: deco_trees.py.
"""
import math

from blocks3d import PALETTE as P, F_AIR, F_SOLID, F_FULL, F_STURDY_UP, F_REPLACEABLE
from deco_core import (MIN_Y, MAX_Y, DIRS, DOWN, UP, NORTH, SOUTH, WEST, EAST, DIR_NAMES, f32,
                       mth_sin, floor, int_provider, state_of, blocks_of, predicate, rule_test,
                       weighted, unwrap, HM_OF, HM_MB, HM_WS, HM_OF_WG, StateProvider)

FEATURES = {}


def feature(*names):
    def deco(f):
        for n in names:
            FEATURES["minecraft:" + n] = f
        return f
    return deco


def _c(ctx, cfg, key, make):
    """Compiled pieces of a config, cached on the context."""
    k = (id(cfg), key)
    v = ctx.cache.get(k)
    if v is None:
        v = make()
        ctx.cache[k] = v
    return v


def _is(lv, x, y, z, name):
    return P.block[lv.get(x, y, z)] == name


def _water_src(lv, x, y, z):
    s = lv.get(x, y, z)
    return P.fluid[s] == 1 and P.fluid_src[s]


def _waterlog(lv, s, x, y, z):
    if P.has_prop(s, "waterlogged"):
        return P.with_prop(s, "waterlogged", "true" if _water_src(lv, x, y, z) else "false")
    return s


# ── ores ─────────────────────────────────────────────────────────────────────
def _ore_cfg(ctx, cfg):
    def make():
        from deco_core import ore_target_specs, ore_y_ok   # (03/12) the same targets as the C form

        def mk(test, kd, pr):
            return lambda s, r, y: test(s) and ore_y_ok(kd, pr, y) and (kd != 1 or r.next_float() < pr)
        tg = [(mk(*sp), state_of(t["state"])) for t in cfg["targets"] for sp in ore_target_specs(t["target"], ctx)]
        return tg, int(cfg["size"]), f32(cfg.get("discard_chance_on_air_exposure", 0.0))
    return _c(ctx, cfg, "ore", make)


def _can_place_ore(lv, s, rnd, discard, test, x, y, z):
    if not test(s, rnd, y):
        return False
    if discard <= 0.0:
        return True
    if discard < 1.0 and rnd.next_float() >= discard:
        return True
    for d in DIRS:
        if P.flags[lv.get(x + d[0], y + d[1], z + d[2])] & F_AIR:
            return False
    return True


def _ore_native(ctx, cfg, lv, ore_like=False):
    """The C form of an ore config: (bitmap, kind, prob, state arrays, size, discard), refreshed when the
    palette grew."""
    import numpy as np
    from deco_core import _rule_spec
    n = len(P.flags)
    k = (id(cfg), "oren")
    v = ctx.cache.get(k)
    if v is None or v[0] != n:
        from deco_core import ore_target_specs        # (03/12) 26.3: any_of / all_of / not / height_match
        specs = [(sp, state_of(t["state"])) for t in cfg["targets"] for sp in ore_target_specs(t["target"], ctx)]
        nt = len(specs)
        bm = np.zeros((max(nt, 1), n), np.uint8)
        kind = np.zeros(max(nt, 1), np.int32)
        prob = np.zeros(max(nt, 1), np.float32)
        st = np.zeros(max(nt, 1), np.int32)
        for i, ((test, kd, pr), sid) in enumerate(specs):
            bm[i] = [1 if test(j) else 0 for j in range(n)]
            kind[i], st[i] = kd, sid
            if kd >= 2:
                prob.view(np.int32)[i] = pr
            else:
                prob[i] = pr
        big = 0x10000 if ctx.w.mc >= 36 else 0         # (22/12) 26.4's OreFeature (the C ORE_264)
        v = (n, nt, bm, kind, prob, st, int(cfg["size"]) | (big if ore_like else 0), f32(cfg.get("discard_chance_on_air_exposure", 0.0)))
        ctx.cache[k] = v
    return v


_ORE_BUF = None


def _native_rng(rnd):
    import numpy as np
    return np.array([rnd.lo, rnd.hi], np.uint64)


@feature("ore")
def ore(ctx, lv, rnd, pos, cfg):
    from deco_core import native_lib
    L = native_lib()
    if L is not None:
        import numpy as np
        global _ORE_BUF
        if _ORE_BUF is None:
            _ORE_BUF = np.zeros(1 << 20, np.uint8)
        n, nt, bm, kind, prob, st, size, discard = _ore_native(ctx, cfg, lv, True)
        nl = lv.native()
        r = _native_rng(rnd)
        res = L.w3_ore(ctypes_ref(nl), r.ctypes.data, pos[0], pos[1], pos[2], size, nt, n, bm.ctypes.data,
                       kind.ctypes.data, prob.ctypes.data, st.ctypes.data, float(discard),
                       _ORE_BUF.ctypes.data, len(_ORE_BUF))
        rnd.lo, rnd.hi = int(r[0]), int(r[1])
        return bool(res)
    targets, size, discard = _ore_cfg(ctx, cfg)
    ox, oy, oz = pos
    if ctx.w.mc >= 36:
        return _ore_264(ctx, lv, rnd, pos, cfg)
    d = f32(rnd.next_float() * f32(math.pi))
    spread = f32(size / f32(8.0))
    maxr = math.ceil(f32(f32(f32(size / f32(16.0)) * f32(2.0)) + f32(1.0)) / f32(2.0))
    sd, cd = math.sin(d), math.cos(d)
    x0, x1 = ox + sd * spread, ox - sd * spread
    z0, z1 = oz + cd * spread, oz - cd * spread
    y0 = oy + rnd.next_int(3) - 2
    y1 = oy + rnd.next_int(3) - 2
    cs = math.ceil(spread)
    xs, ys, zs = ox - cs - maxr, oy - 2 - maxr, oz - cs - maxr
    sxz, sy = 2 * (cs + maxr), 2 * (2 + maxr)
    ok = False
    for xp in range(xs, xs + sxz + 1):
        for zp in range(zs, zs + sxz + 1):
            if ys <= lv.height(HM_OF_WG, xp, zp):
                ok = True
                break
        if ok:
            break
    if not ok:
        return False
    data = []
    for i in range(size):
        st = f32(i / f32(size))
        xx = x0 + st * (x1 - x0)
        yy = y0 + st * (y1 - y0)
        zz = z0 + st * (z1 - z0)
        ss = rnd.next_double() * size / 16.0
        r = ((f32(mth_sin(f32(f32(math.pi) * st)) + f32(1.0))) * ss + 1.0) / 2.0
        data.append([xx, yy, zz, r])
    for i1 in range(size - 1):
        if data[i1][3] <= 0.0:
            continue
        for i2 in range(i1 + 1, size):
            if data[i2][3] <= 0.0:
                continue
            dr = data[i1][3] - data[i2][3]
            dx = data[i1][0] - data[i2][0]
            dy = data[i1][1] - data[i2][1]
            dz = data[i1][2] - data[i2][2]
            if dr * dr > dx * dx + dy * dy + dz * dz:
                if dr > 0.0:
                    data[i2][3] = -1.0
                else:
                    data[i1][3] = -1.0
    tested = set()
    placed = 0
    for xx, yy, zz, r in data:
        if r < 0.0:
            continue
        xmn = max(floor(xx - r), xs)
        ymn = max(floor(yy - r), ys)
        zmn = max(floor(zz - r), zs)
        xmx = max(floor(xx + r), xmn)
        ymx = max(floor(yy + r), ymn)
        zmx = max(floor(zz + r), zmn)
        for x in range(xmn, xmx + 1):
            xd = (x + 0.5 - xx) / r
            if not xd * xd < 1.0:
                continue
            for y in range(ymn, ymx + 1):
                yd = (y + 0.5 - yy) / r
                if not xd * xd + yd * yd < 1.0:
                    continue
                for z in range(zmn, zmx + 1):
                    zd = (z + 0.5 - zz) / r
                    if not xd * xd + yd * yd + zd * zd < 1.0 or y < MIN_Y or y >= MAX_Y:
                        continue
                    k = (x, y, z)
                    if k in tested:
                        continue
                    tested.add(k)
                    if not lv.can_write(x, y, z):
                        continue
                    s = lv.get(x, y, z)
                    for test, st in targets:
                        if _can_place_ore(lv, s, rnd, discard, test, x, y, z):
                            lv.set(x, y, z, st)
                            placed += 1
                            break
    return placed > 0


def _ore_264(ctx, lv, rnd, pos, cfg):
    """(22/12) 26.4's OreFeature: by columns, x then z then y (see ore_264 in world3d_native.c)."""
    targets, size, discard = _ore_cfg(ctx, cfg)
    ox, oy, oz = pos
    d = f32(rnd.next_float() * f32(math.pi))
    spread = f32(size / f32(8.0))
    maxr = math.ceil(f32(f32(f32(size / f32(16.0)) * f32(2.0)) + f32(1.0)) / f32(2.0))
    sd, cd = math.sin(d), math.cos(d)
    x0, x1 = ox + sd * spread, ox - sd * spread
    z0, z1 = oz + cd * spread, oz - cd * spread
    y0 = oy + rnd.next_int(3) - 2
    y1 = oy + rnd.next_int(3) - 2
    cs = math.ceil(spread)
    xs, ys, zs, n = ox - cs - maxr, oy - 2 - maxr, oz - cs - maxr, 2 * (cs + maxr)
    if not any(ys <= lv.height(HM_OF_WG, x, z) for x in range(xs, xs + n) for z in range(zs, zs + n)):
        return False
    data = []
    for i in range(size):
        st = f32(i / f32(size))
        ss = rnd.next_double() * size / 16.0
        data.append([x0 + st * (x1 - x0), y0 + st * (y1 - y0), z0 + st * (z1 - z0),
                     ((f32(mth_sin(f32(f32(math.pi) * st)) + f32(1.0))) * ss + 1.0) / 2.0])
    big = max([0.0] + [e[3] for e in data])
    step = math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) / size
    for i in range(size - 1):
        r = data[i][3]
        if r <= 0.0:
            continue
        for j in range(i + 1, size):
            o = data[j][3]
            if o <= 0.0:
                continue
            dr, dist = r - o, (j - i) * step
            if dr * dr > dist * dist:
                if dr > 0.0:
                    data[j][3] = -1.0
                else:
                    data[i][3] = -1.0
                    break
            if dist > big:
                break
    cols = {}
    for xx, yy, zz, r in data:
        if r < 0.0:
            continue
        xa, za = max(floor(xx - r), xs), max(floor(zz - r), zs)
        for x in range(xa, min(max(floor(xx + r), xa), xs + n - 1) + 1):
            a = r * r - (x + 0.5 - xx) * (x + 0.5 - xx)
            if a <= 0.0:
                continue
            for z in range(za, min(max(floor(zz + r), za), zs + n - 1) + 1):
                b = a - (z + 0.5 - zz) * (z + 0.5 - zz)
                if b <= 0.0:
                    continue
                h = math.sqrt(b)
                lo, hi = max(floor(yy - 0.5 - h) + 1, MIN_Y), min(math.ceil(yy - 0.5 + h) - 1, MAX_Y - 1)
                if lo <= hi:
                    c = cols.get((x, z))
                    cols[x, z] = (lo, hi) if c is None else (min(lo, c[0]), max(hi, c[1]))
    placed = 0
    for (x, z), (lo, hi) in sorted(cols.items()):
        for y in range(lo, hi + 1):
            if not lv.can_write(x, y, z):
                continue
            s = lv.get(x, y, z)
            for test, st in targets:
                if test(s, rnd, y):                       # (an ore refused for the air around it: no other target)
                    if _can_place_ore(lv, s, rnd, discard, lambda *_: True, x, y, z):
                        lv.set(x, y, z, st)
                        placed += 1
                    break
    return placed > 0


def ctypes_ref(nl):
    import ctypes
    return ctypes.addressof(nl)


@feature("scattered_ore")
def scattered_ore(ctx, lv, rnd, pos, cfg):
    from deco_core import native_lib
    L = native_lib()
    if L is not None:
        import numpy as np
        n, nt, bm, kind, prob, st, size, discard = _ore_native(ctx, cfg, lv)
        nl = lv.native()
        r = _native_rng(rnd)
        out = np.zeros((size + 1, 4), np.int32)
        k = L.w3_scattered_ore(ctypes_ref(nl), r.ctypes.data, pos[0], pos[1], pos[2], size, nt, n, bm.ctypes.data,
                               kind.ctypes.data, prob.ctypes.data, st.ctypes.data, float(discard),
                               out.ctypes.data, size + 1)
        rnd.lo, rnd.hi = int(r[0]), int(r[1])
        for x, y, z, sid in out[:k].tolist():
            lv.set(x, y, z, sid)
        return True
    targets, size, discard = _ore_cfg(ctx, cfg)
    n = rnd.next_int(size + 1)
    for i in range(n):
        m = min(i, 7)
        d = []
        for _ in range(3):
            a = rnd.next_float()
            b = rnd.next_float()
            d.append(int(math.floor(f32(f32(a - b) * m) + 0.5)))
        x, y, z = pos[0] + d[0], pos[1] + d[1], pos[2] + d[2]
        s = lv.get(x, y, z)
        for test, st in targets:
            if _can_place_ore(lv, s, rnd, discard, test, x, y, z):
                lv.set(x, y, z, st)
                break
    return True


# ── disks ────────────────────────────────────────────────────────────────────
@feature("disk")
def disk(ctx, lv, rnd, pos, cfg, base=False):
    def make():
        if "state_provider" in cfg:                          # 1.19.3+
            return StateProvider(cfg["state_provider"], ctx), predicate(cfg["target"], ctx), None
        st = state_of(cfg["state"])                          # 1.18.2 – 1.19.2: state + targets
        names = set()
        for t in cfg.get("targets", []):
            names.add(t["Name"] if isinstance(t, dict) else t)
        return st, None, names
    prov, target, old = _c(ctx, cfg, "disk", make)
    ox, oy, oz = pos
    hh = int(cfg.get("half_height", 1))
    if old is not None and not base and not (P.fluid[lv.get(ox, oy, oz)] == 1):
        return False                                         # DiskReplaceFeature (1.18): in water only
    top, bottom = oy + hh, oy - hh - 1
    r = int_provider(cfg["radius"])(rnd)
    any_ = False
    for z in range(oz - r, oz + r + 1):
        for x in range(ox - r, ox + r + 1):
            if (x - ox) ** 2 + (z - oz) ** 2 > r * r:
                continue
            for y in range(top, bottom, -1):
                if old is not None:
                    if P.block[lv.get(x, y, z)] in old:
                        lv.set(x, y, z, prov)
                        any_ = True
                    continue
                if target(lv, x, y, z):
                    s = prov.optional(lv, rnd, x, y, z)
                    if s is None:
                        continue
                    lv.set(x, y, z, s)
                    any_ = True
    return any_


# ── simple blocks, columns, patches ──────────────────────────────────────────
DOUBLE_PLANTS = {"minecraft:tall_grass", "minecraft:large_fern", "minecraft:sunflower", "minecraft:lilac",
                 "minecraft:rose_bush", "minecraft:peony", "minecraft:tall_seagrass", "minecraft:pitcher_plant",
                 "minecraft:small_dripleaf", "minecraft:tall_dry_grass"}


def place_double(lv, s, x, y, z):
    lo = _waterlog(lv, P.with_prop(s, "half", "lower"), x, y, z)
    hi = _waterlog(lv, P.with_prop(s, "half", "upper"), x, y + 1, z)
    lv.set(x, y, z, lo)
    lv.set(x, y + 1, z, hi)


@feature("simple_block")
def simple_block(ctx, lv, rnd, pos, cfg):
    prov = _c(ctx, cfg, "sb", lambda: StateProvider(cfg["to_place"], ctx))
    x, y, z = pos
    s = prov.optional(lv, rnd, x, y, z)
    if s is None or not ctx.survives(lv, s, x, y, z):
        return False
    if P.block[s] in DOUBLE_PLANTS and P.has_prop(s, "half"):
        if not lv.is_air(x, y + 1, z):
            # (03/12) 26.3: or the same fluid there (tall seagrass in water) in a replaceable block
            a = lv.get(x, y + 1, z)
            if ctx.w.mc < 35 or not (P.flags[a] & F_REPLACEABLE) \
                    or (P.fluid[a], bool(P.fluid_src[a]) if P.fluid[a] else False) != \
                    (P.fluid[s], bool(P.fluid_src[s]) if P.fluid[s] else False):
                return False
        place_double(lv, s, x, y, z)
    else:
        lv.set(x, y, z, s)
    return True


@feature("block_column")
def block_column(ctx, lv, rnd, pos, cfg):
    def make():
        layers = [(int_provider(l["height"]), StateProvider(l["provider"] if "provider" in l else l["state"], ctx))
                  for l in cfg["layers"]]
        return layers, DIRS[DIR_NAMES.index(cfg["direction"])], predicate(cfg["allowed_placement"], ctx)
    layers, d, allowed = _c(ctx, cfg, "bc", make)
    hs = [h(rnd) for h, _ in layers]
    tot = sum(hs)
    if tot == 0:
        return False
    tip = bool(cfg.get("prioritize_tip", False))
    x, y, z = pos
    nx, ny, nz = x + d[0], y + d[1], z + d[2]
    for i in range(tot):
        if not allowed(lv, nx, ny, nz):
            rem = tot - i
            rng = range(len(hs)) if tip else range(len(hs) - 1, -1, -1)
            for k in rng:
                if rem <= 0:
                    break
                t = min(hs[k], rem)
                hs[k] -= t
                rem -= t
            break
        nx, ny, nz = nx + d[0], ny + d[1], nz + d[2]
    for (h, prov), cnt in zip(layers, hs):
        for _ in range(cnt):
            lv.set(x, y, z, prov.get(lv, rnd, x, y, z))
            x, y, z = x + d[0], y + d[1], z + d[2]
    return True


@feature("random_patch", "flower", "no_bonemeal_flower")
def random_patch(ctx, lv, rnd, pos, cfg):
    tries = int(cfg.get("tries", 128))
    xz = int(cfg.get("xz_spread", 7)) + 1
    ys = int(cfg.get("y_spread", 3)) + 1
    pf = cfg["feature"]
    n = 0
    for _ in range(tries):
        dx = rnd.next_int(xz) - rnd.next_int(xz)
        dy = rnd.next_int(ys) - rnd.next_int(ys)
        dz = rnd.next_int(xz) - rnd.next_int(xz)
        if ctx.place_placed(lv, rnd, pf, (pos[0] + dx, pos[1] + dy, pos[2] + dz)):
            n += 1
    return n > 0


# ── selectors ────────────────────────────────────────────────────────────────
@feature("random_selector")
def random_selector(ctx, lv, rnd, pos, cfg):
    for e in cfg["features"]:
        if rnd.next_float() < f32(e["chance"]):
            return ctx.place_placed(lv, rnd, e["feature"], pos)
    return ctx.place_placed(lv, rnd, cfg["default"], pos)


@feature("simple_random_selector")
def simple_random_selector(ctx, lv, rnd, pos, cfg):
    fs = cfg["features"]
    if isinstance(fs, str):
        fs = [fs]
    return ctx.place_placed(lv, rnd, fs[rnd.next_int(len(fs))], pos)


@feature("random_boolean_selector")
def random_boolean_selector(ctx, lv, rnd, pos, cfg):
    return ctx.place_placed(lv, rnd, cfg["feature_true"] if rnd.next_bool() else cfg["feature_false"], pos)


@feature("weighted_random_selector")
def weighted_random_selector(ctx, lv, rnd, pos, cfg):
    fs = cfg["features"]
    if not fs:
        return False
    e = weighted([(int(f.get("weight", 1)), f["data"]) for f in fs], rnd)
    return ctx.place_placed(lv, rnd, e, pos)


@feature("sequence")
def sequence(ctx, lv, rnd, pos, cfg):
    for f in cfg["features"]:
        if not ctx.place_placed(lv, rnd, f, pos):
            return False
    return True


# ── snow and ice ─────────────────────────────────────────────────────────────
@feature("freeze_top_layer")
def freeze_top_layer(ctx, lv, rnd, pos, cfg):
    ox, _, oz = pos
    ice = P.id("minecraft:ice")
    snow = P.id("minecraft:snow")
    cols = [(ox + dx, oz + dz) for dx in range(16) for dz in range(16)]
    tops = [lv.height(HM_MB, x, z) for x, z in cols]
    cold_b, cold_t = ctx.cold_pairs(cols, tops, lv)
    for (x, z), y, cb, ct in zip(cols, tops, cold_b, cold_t):
        b = lv.get(x, y - 1, z)
        if cb and MIN_Y <= y - 1 < MAX_Y and P.block[b] == "minecraft:water" and P.fluid_src[b]:
            lv.set(x, y - 1, z, ice)
        if ct and MIN_Y <= y < MAX_Y:
            t = lv.get(x, y, z)
            if (P.flags[t] & F_AIR or P.block[t] == "minecraft:snow") and ctx.survives(lv, snow, x, y, z):
                lv.set(x, y, z, snow)
                b = lv.get(x, y - 1, z)
                if P.has_prop(b, "snowy"):
                    lv.set(x, y - 1, z, P.with_prop(b, "snowy", "true"))
    return True


@feature("ice_spike", "spike")
def spike(ctx, lv, rnd, pos, cfg):
    def make():
        if "state" in cfg:                                       # 26.x: spike {state, can_place_on, can_replace}
            return (state_of(cfg["state"]), predicate(cfg["can_place_on"], ctx), predicate(cfg["can_replace"], ctx))
        pi = P.id("minecraft:packed_ice")                        # ice_spike (≤ 1.21)
        # (28/11) Feature.isDirt = the #dirt tag (grass, podzol, mycelium, moss…), + snow block, ice (bytecode 1.21.11)
        ok = set(ctx.tags.get("minecraft:dirt", ())) | {"minecraft:dirt", "minecraft:snow_block", "minecraft:ice"}
        return (pi, lambda lv, x, y, z: P.block[lv.get(x, y, z)] == "minecraft:snow_block",
                lambda lv, x, y, z: P.block[lv.get(x, y, z)] in ok)
    st, can_on, can_rep = _c(ctx, cfg, "spike", make)
    x, y, z = pos
    while lv.is_air(x, y, z) and y > MIN_Y + 2:
        y -= 1
    if not can_on(lv, x, y, z):
        return False
    y += rnd.next_int(4)
    h = rnd.next_int(4) + 7
    w = h // 4 + rnd.next_int(2)
    if w > 1 and rnd.next_int(60) == 0:
        y += 10 + rnd.next_int(30)
    for yo in range(h):
        sc = f32(f32(1.0 - f32(yo / f32(h))) * w)
        nw = math.ceil(sc)
        for xo in range(-nw, nw + 1):
            dx = f32(abs(xo) - f32(0.25))
            for zo in range(-nw, nw + 1):
                dz = f32(abs(zo) - f32(0.25))
                if (xo != 0 or zo != 0) and f32(f32(dx * dx) + f32(dz * dz)) > f32(sc * sc):
                    continue
                if (xo == -nw or xo == nw or zo == -nw or zo == nw) and rnd.next_float() > 0.75:
                    continue
                s = lv.get(x + xo, y + yo, z + zo)
                if P.flags[s] & F_AIR or can_rep(lv, x + xo, y + yo, z + zo):
                    lv.set(x + xo, y + yo, z + zo, st)
                if yo != 0 and nw > 1:
                    s = lv.get(x + xo, y - yo, z + zo)
                    if P.flags[s] & F_AIR or can_rep(lv, x + xo, y - yo, z + zo):
                        lv.set(x + xo, y - yo, z + zo, st)
    pw = min(max(w - 1, 0), 1)
    for xo in range(-pw, pw + 1):
        for zo in range(-pw, pw + 1):
            cy = y - 1
            run = 50
            if abs(xo) == 1 and abs(zo) == 1:
                run = rnd.next_int(5)
            while cy > 50:
                s = lv.get(x + xo, cy, z + zo)
                if not (P.flags[s] & F_AIR or can_rep(lv, x + xo, cy, z + zo) or s == st):
                    break
                lv.set(x + xo, cy, z + zo, st)
                cy -= 1
                run -= 1
                if run <= 0:
                    cy -= rnd.next_int(5) + 1
                    run = rnd.next_int(5)
    return True


@feature("blue_ice")
def blue_ice(ctx, lv, rnd, pos, cfg):
    x, y, z = pos
    if y > ctx.sea - 1:
        return False
    if not _is(lv, x, y, z, "minecraft:water") and not _is(lv, x, y - 1, z, "minecraft:water"):
        return False
    if not any(_is(lv, x + d[0], y + d[1], z + d[2], "minecraft:packed_ice") for i, d in enumerate(DIRS) if i != DOWN):
        return False
    bi = P.id("minecraft:blue_ice")
    lv.set(x, y, z, bi)
    ok = {"minecraft:water", "minecraft:packed_ice", "minecraft:ice"}
    for _ in range(200):
        yo = rnd.next_int(5) - rnd.next_int(6)
        xz = 3
        if yo < 2:
            xz += int(yo / 2)
        if xz < 1:
            continue
        px = x + rnd.next_int(xz) - rnd.next_int(xz)
        pz = z + rnd.next_int(xz) - rnd.next_int(xz)
        py = y + yo
        s = lv.get(px, py, pz)
        if not (P.flags[s] & F_AIR) and P.block[s] not in ok:
            continue
        for d in DIRS:
            if lv.get(px + d[0], py + d[1], pz + d[2]) == bi:
                lv.set(px, py, pz, bi)
                break
    return True


@feature("ice_patch")
def ice_patch(ctx, lv, rnd, pos, cfg):
    """1.18 ice_patch (packed ice disk in ice spikes plains): snow block below, then a disk."""
    x, y, z = pos
    while lv.is_air(x, y, z) and y > MIN_Y + 2:
        y -= 1
    if P.block[lv.get(x, y, z)] != "minecraft:snow_block":
        return False
    return disk(ctx, lv, rnd, (x, y, z), cfg, base=True)    # (28/11) BaseDiskFeature: no water test


# ── water plants ─────────────────────────────────────────────────────────────
@feature("seagrass")
def seagrass(ctx, lv, rnd, pos, cfg):
    x = pos[0] + rnd.next_int(8) - rnd.next_int(8)
    z = pos[2] + rnd.next_int(8) - rnd.next_int(8)
    y = lv.height(HM_OF, x, z)
    if not _is(lv, x, y, z, "minecraft:water"):
        return False
    tall = rnd.next_double() < f32(cfg.get("probability", 0.0))
    s = P.id("minecraft:tall_seagrass" if tall else "minecraft:seagrass")
    if not ctx.survives(lv, s, x, y, z):
        return False
    if tall:
        if _is(lv, x, y + 1, z, "minecraft:water"):
            lv.set(x, y, z, P.with_prop(s, "half", "lower"))
            lv.set(x, y + 1, z, P.with_prop(s, "half", "upper"))
    else:
        lv.set(x, y, z, s)
    return True


@feature("kelp")
def kelp(ctx, lv, rnd, pos, cfg):
    x, z = pos[0], pos[2]
    y = lv.height(HM_OF, x, z)
    if not _is(lv, x, y, z, "minecraft:water"):
        return False
    top = P.id("minecraft:kelp")
    body = P.id("minecraft:kelp_plant")
    h = 1 + rnd.next_int(10)
    n = 0
    for i in range(h + 1):
        if _is(lv, x, y, z, "minecraft:water") and _is(lv, x, y + 1, z, "minecraft:water") \
                and ctx.survives(lv, body, x, y, z):
            if i == h:
                lv.set(x, y, z, P.with_prop(top, "age", rnd.next_int(4) + 20))
                n += 1
            else:
                lv.set(x, y, z, body)
        elif i > 0:
            if not ctx.survives(lv, top, x, y - 1, z) or _is(lv, x, y - 2, z, "minecraft:kelp"):
                break
            lv.set(x, y - 1, z, P.with_prop(top, "age", rnd.next_int(4) + 20))
            n += 1
            break
        y += 1
    return n > 0


@feature("sea_pickle")
def sea_pickle(ctx, lv, rnd, pos, cfg):
    cnt = int_provider(cfg["count"])(rnd)
    sp = P.id("minecraft:sea_pickle")
    n = 0
    for _ in range(cnt):
        x = pos[0] + rnd.next_int(8) - rnd.next_int(8)
        z = pos[2] + rnd.next_int(8) - rnd.next_int(8)
        y = lv.height(HM_OF, x, z)
        s = P.with_prop(sp, "pickles", rnd.next_int(4) + 1)
        if not _is(lv, x, y, z, "minecraft:water") or not ctx.survives(lv, s, x, y, z):
            continue
        lv.set(x, y, z, s)
        n += 1
    return n > 0


# ── springs, lakes ───────────────────────────────────────────────────────────
@feature("spring_feature")
def spring(ctx, lv, rnd, pos, cfg):
    valid = _c(ctx, cfg, "spr", lambda: blocks_of(cfg.get("valid_blocks"), ctx))
    x, y, z = pos
    if P.block[lv.get(x, y + 1, z)] not in valid:
        return False
    if cfg.get("requires_block_below", True) and P.block[lv.get(x, y - 1, z)] not in valid:
        return False
    s = lv.get(x, y, z)
    if not (P.flags[s] & F_AIR) and P.block[s] not in valid:
        return False
    nb = ((x - 1, y, z), (x + 1, y, z), (x, y, z - 1), (x, y, z + 1), (x, y - 1, z))
    rock = sum(1 for p in nb if P.block[lv.get(*p)] in valid)
    hole = sum(1 for p in nb if lv.is_air(*p))
    if rock == int(cfg.get("rock_count", 4)) and hole == int(cfg.get("hole_count", 1)):
        fl = cfg["state"]
        name = fl["Name"].replace("flowing_", "")
        lv.set(x, y, z, P.id(name))
        return True
    return False


@feature("lake")
def lake(ctx, lv, rnd, pos, cfg):
    def make():
        fluid = StateProvider(cfg["fluid"], ctx)
        barrier = StateProvider(cfg["barrier"], ctx)
        cannot = set(ctx.tags.get("minecraft:features_cannot_replace", ()))
        lava_cannot = set(ctx.tags.get("minecraft:lava_pool_stone_cannot_replace", ()))
        can_feat = predicate(cfg["can_place_feature"], ctx) if "can_place_feature" in cfg else (lambda lv, x, y, z: True)
        can_af = predicate(cfg["can_replace_with_air_or_fluid"], ctx) if "can_replace_with_air_or_fluid" in cfg \
            else (lambda lv, x, y, z: P.block[lv.get(x, y, z)] not in cannot)
        can_bar = predicate(cfg["can_replace_with_barrier"], ctx) if "can_replace_with_barrier" in cfg \
            else (lambda lv, x, y, z: P.block[lv.get(x, y, z)] not in lava_cannot)
        return fluid, barrier, can_feat, can_af, can_bar
    fluid_p, barrier_p, can_feat, can_af, can_bar = _c(ctx, cfg, "lake", make)
    x0, y0, z0 = pos
    if y0 <= MIN_Y + 4:
        return False
    h = 8 if ctx.w.mc >= 33 else 0           # (28/11) origin.offset(-8, -4, -8) from 26.1; ≤ 1.21.11: below(4)
    x0, y0, z0 = x0 - h, y0 - 4, z0 - h
    grid = bytearray(2048)
    for _ in range(rnd.next_int(4) + 4):
        xr = rnd.next_double() * 6.0 + 3.0
        yr = rnd.next_double() * 4.0 + 2.0
        zr = rnd.next_double() * 6.0 + 3.0
        xp = rnd.next_double() * (16.0 - xr - 2.0) + 1.0 + xr / 2.0
        yp = rnd.next_double() * (8.0 - yr - 4.0) + 2.0 + yr / 2.0
        zp = rnd.next_double() * (16.0 - zr - 2.0) + 1.0 + zr / 2.0
        for xx in range(1, 15):
            for zz in range(1, 15):
                for yy in range(1, 7):
                    xd = (xx - xp) / (xr / 2.0)
                    yd = (yy - yp) / (yr / 2.0)
                    zd = (zz - zp) / (zr / 2.0)
                    if xd * xd + yd * yd + zd * zd < 1.0:
                        grid[(xx * 16 + zz) * 8 + yy] = 1
    fluid = fluid_p.get(lv, rnd, x0, y0, z0)

    def g(a, b, c):
        return grid[(a * 16 + b) * 8 + c]

    def edge(a, b, c):
        return not g(a, b, c) and ((a < 15 and g(a + 1, b, c)) or (a > 0 and g(a - 1, b, c)) or (b < 15 and g(a, b + 1, c))
                                    or (b > 0 and g(a, b - 1, c)) or (c < 7 and g(a, b, c + 1)) or (c > 0 and g(a, b, c - 1)))
    for xx in range(16):
        for zz in range(16):
            for yy in range(8):
                if not edge(xx, zz, yy):
                    continue
                s = lv.get(x0 + xx, y0 + yy, z0 + zz)
                if yy >= 4 and P.fluid[s]:
                    return False
                if yy < 4 and not (P.flags[s] & F_SOLID) and s != fluid:
                    return False
                if not can_feat(lv, x0 + xx, y0 + yy, z0 + zz):
                    return False
    air = P.id("minecraft:cave_air")
    for xx in range(16):
        for zz in range(16):
            for yy in range(8):
                if g(xx, zz, yy) and can_af(lv, x0 + xx, y0 + yy, z0 + zz):
                    lv.set(x0 + xx, y0 + yy, z0 + zz, air if yy >= 4 else fluid)
    barrier = barrier_p.get(lv, rnd, x0, y0, z0)
    if not (P.flags[barrier] & F_AIR):
        for xx in range(16):
            for zz in range(16):
                for yy in range(8):
                    if not edge(xx, zz, yy):
                        continue
                    if yy >= 4 and rnd.next_int(2) == 0:
                        continue
                    s = lv.get(x0 + xx, y0 + yy, z0 + zz)
                    if not (P.flags[s] & F_SOLID) or not can_bar(lv, x0 + xx, y0 + yy, z0 + zz):
                        continue
                    lv.set(x0 + xx, y0 + yy, z0 + zz, barrier)
    if P.fluid[fluid] == 1:
        ice = P.id("minecraft:ice")
        for xx in range(16):
            for zz in range(16):
                p = (x0 + xx, y0 + 4, z0 + zz)
                if ctx.should_freeze(lv, *p) and can_af(lv, *p):
                    lv.set(*p, ice)
    return True


@feature("fossil")
def fossil(ctx, lv, rnd, pos, cfg):
    """(27/11) FossilFeature: a random template (rotation, then which) sunk 15–24 under the lowest ocean floor of its
    footprint, refused with more than max_empty_corners_allowed corners in air / water / lava; the fossil then its
    overlay, both with the feature's random (StructurePlaceSettings.setRandom). Needs the jar's templates (the
    structures of the 3D view): without them nothing is placed (its own feature seed: nothing else moves)."""
    sw = getattr(ctx, "structures", None)
    if sw is None:
        return False
    import struct3d as S
    import struct3d_tpl as stpl
    from deco_core import HM_OF_WG
    jar = sw.jar
    rot = rnd.next_int(4)                       # Rotation.getRandom: NONE, CW 90, CW 180, CCW 90
    fs, ov = cfg["fossil_structures"], cfg["overlay_structures"]
    i = rnd.next_int(len(fs))
    tf, to = jar.template(fs[i]), jar.template(ov[i])
    cx, cz = pos[0] >> 4, pos[2] >> 4
    bb = (cx * 16 - 16, MIN_Y, cz * 16 - 16, cx * 16 + 31, MAX_Y - 1, cz * 16 + 31)
    sx, _sy, sz = tf.size
    if rot in (1, 3):
        sx, sz = sz, sx
    c0 = (pos[0] - _idiv(sx, 2), pos[1], pos[2] - _idiv(sz, 2))
    y = pos[1]
    for dx in range(sx):
        for dz in range(sz):
            y = min(y, lv.height(HM_OF_WG, c0[0] + dx, c0[2] + dz))
    j = max(y - 15 - rnd.next_int(10), MIN_Y + 10)
    # getZeroPositionWithTransform(corner at j, NONE, rot) with the template's own size
    ex, ez = tf.size[0] - 1, tf.size[2] - 1
    off = {0: (0, 0), 1: (ez, 0), 2: (ex, ez), 3: (0, ex)}[rot]
    p0 = (c0[0] + off[0], j, c0[2] + off[1])
    b = stpl.tpl_box(tf, p0, rot, 0, (0, 0, 0))
    empty = 0
    for qx in (b[0], b[3]):
        for qy in (b[1], b[4]):
            for qz in (b[2], b[5]):
                st = lv.get(qx, qy, qz)
                if (P.flags[st] & F_AIR) or P.block[st] in ("minecraft:lava", "minecraft:water"):
                    empty += 1
    if empty > int(cfg.get("max_empty_corners_allowed", 0)):
        return False
    procs = S.processor_list(cfg.get("fossil_processors", {"processors": []}), ctx, jar)
    S.place_in_world(lv, tf, p0, p0, S.Settings(rot=rot, box=bb, procs=procs, random=rnd), rnd)
    procs = S.processor_list(cfg.get("overlay_processors", {"processors": []}), ctx, jar)
    S.place_in_world(lv, to, p0, p0, S.Settings(rot=rot, box=bb, procs=procs, random=rnd), rnd)
    return True


# (03/12) 26.3: TemplateFeature / OverlayFeature (the desert wells, the sulfur springs)
_ROT_W = ((-1, 0), (0, -1), (1, 0), (0, 1))      # Rotation (NONE, CW 90, CW 180, CCW 90).rotate(WEST): its unit x, z
_ROT_N = ((0, -1), (1, 0), (0, 1), (-1, 0))      # … .rotate(NORTH)


@feature("template")
def template(ctx, lv, rnd, pos, cfg):
    """TemplateFeature: a weighted template (a draw even for one), a random rotation of its list (all four by
    default), centred by half its size along x and z (rotated), placed with the feature's random and processors.
    Needs the jar's templates (the structures of the 3D view)."""
    sw = getattr(ctx, "structures", None)
    entries = [(int(e.get("weight", 1)), e["data"]) for e in cfg["templates"]]
    tot = sum(w for w, _ in entries)
    k = rnd.next_int(tot)
    ent = entries[-1][1]
    for w, e in entries:
        k -= w
        if k < 0:
            ent = e
            break
    rots = [("none", "clockwise_90", "180", "counterclockwise_90").index(r.split(":")[-1].lower()
            .replace("clockwise_180", "180")) for r in ent.get("rotations", ())] or [0, 1, 2, 3]
    rot = rots[rnd.next_int(len(rots))]
    if sw is None:
        return False
    import struct3d as S
    tpl = sw.jar.template(ent.get("id") or ent.get("Name"))     # (world3d_263._walk reads {"id"} as a state)
    sx, _sy, sz = tpl.size if tpl.palettes else (0, 0, 0)
    ox = _ROT_W[rot][0] * (sx // 2) + _ROT_N[rot][0] * (sz // 2)
    oz = _ROT_W[rot][1] * (sx // 2) + _ROT_N[rot][1] * (sz // 2)
    p0 = (pos[0] + ox, pos[1], pos[2] + oz)
    procs = S.processor_list(cfg.get("processors", {"processors": []}), ctx, sw.jar)
    return S.place_in_world(lv, tpl, p0, p0, S.Settings(rot=rot, procs=procs, random=rnd), rnd)


@feature("overlay")
def overlay(ctx, lv, rnd, pos, cfg):
    """OverlayFeature: each placed feature of the list at the same origin, with the same random."""
    any_ = False
    for pf in cfg["features"]:
        any_ |= bool(ctx.place_placed(lv, rnd, pf, pos))
    return any_


def _idiv(a, b):
    """Java int division (toward zero)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


@feature("void_start_platform", "bonus_chest", "end_gateway", "end_spike",
         "end_island", "end_platform", "end_podium", "chorus_plant", "basalt_columns", "basalt_pillar",
         "delta_feature", "glowstone_blob", "netherrack_replace_blobs", "nether_forest_vegetation",
         "huge_fungus", "twisting_vines", "weeping_vines", "replace_single_block", "fill_layer", "no_op")
def skipped(ctx, lv, rnd, pos, cfg):
    """Underground / other dimensions: not drawn (their own random seeds: skipping them changes nothing else)."""
    return False


# ── jungles, mushrooms, rocks ────────────────────────────────────────────────
@feature("bamboo")
def bamboo(ctx, lv, rnd, pos, cfg):
    x, y, z = pos
    if not lv.is_air(x, y, z):
        return False
    b = P.id("minecraft:bamboo")
    if not ctx.survives(lv, b, x, y, z):
        return True
    trunk = P.state("minecraft:bamboo", {"age": 1, "leaves": "none", "stage": 0})
    top_large = P.with_prop(trunk, "leaves", "large")
    final_large = P.with_prop(top_large, "stage", 1)
    top_small = P.with_prop(trunk, "leaves", "small")
    h = rnd.next_int(12) + 5
    if rnd.next_float() < f32(cfg.get("probability", 0.0)):
        r = rnd.next_int(4) + 1
        rep = _c(ctx, cfg, "bpz", lambda: set(ctx.tags.get("minecraft:beneath_bamboo_podzol_replaceable")
                                              or ctx.tags.get("minecraft:dirt", ())))
        pz = P.id("minecraft:podzol")
        for xx in range(x - r, x + r + 1):
            for zz in range(z - r, z + r + 1):
                if (xx - x) ** 2 + (zz - z) ** 2 > r * r:
                    continue
                py = lv.height(HM_WS, xx, zz) - 1
                if P.block[lv.get(xx, py, zz)] in rep:
                    lv.set(xx, py, zz, pz)
    i = 0
    yy = y
    while i < h and lv.is_air(x, yy, z):
        lv.set(x, yy, z, trunk)
        yy += 1
        i += 1
    if yy - y >= 3:
        lv.set(x, yy, z, final_large)
        lv.set(x, yy - 1, z, top_large)
        lv.set(x, yy - 2, z, top_small)
    return True


@feature("vines")
def vines(ctx, lv, rnd, pos, cfg):
    x, y, z = pos
    if not lv.is_air(x, y, z):
        return False
    for d in (UP, NORTH, SOUTH, WEST, EAST):
        dd = DIRS[d]
        if P.flags[lv.get(x + dd[0], y + dd[1], z + dd[2])] & F_FULL:
            lv.set(x, y, z, P.state("minecraft:vine", {DIR_NAMES[d]: "true"}))
            return True
    return False


def _huge_mushroom(ctx, lv, rnd, pos, cfg, red):
    def make():
        cap = StateProvider(cfg["cap_provider"], ctx)
        stem = StateProvider(cfg["stem_provider"], ctx)
        if "can_place_on" in cfg:
            can = predicate(cfg["can_place_on"], ctx)
        else:
            ok = set(ctx.tags.get("minecraft:dirt", ())) | set(ctx.tags.get("minecraft:mushroom_grow_block", ()))
            can = lambda lv, x, y, z: P.block[lv.get(x, y, z)] in ok
        rep = set(ctx.tags.get("minecraft:replaceable_by_mushrooms", ()))
        return cap, stem, can, rep
    cap, stem, can, rep = _c(ctx, cfg, "hm", make)
    fr = int(cfg.get("foliage_radius", 2))
    x, y, z = pos
    h = rnd.next_int(3) + 4
    if rnd.next_int(12) == 0:
        h *= 2
    if y < MIN_Y + 1 or y + h + 1 > MAX_Y - 1:
        return False
    if not can(lv, x, y - 1, z):
        return False
    for dy in range(h + 1):
        r = (0 if dy <= 3 else fr) if not red else (fr if dy == -1 else 0)
        for dx in range(-r, r + 1):
            for dz in range(-r, r + 1):
                s = lv.get(x + dx, y + dy, z + dz)
                if not (P.flags[s] & F_AIR) and P.block[s] not in ctx.leaves:
                    return False

    def put(p, s):
        c = lv.get(*p)
        if P.flags[c] & F_AIR or P.block[c] in rep:
            lv.set(*p, s)
    tf = lambda v: "true" if v else "false"
    if not red:
        for dx in range(-fr, fr + 1):
            for dz in range(-fr, fr + 1):
                mnx, mxx, mnz, mxz = dx == -fr, dx == fr, dz == -fr, dz == fr
                xe, ze = mnx or mxx, mnz or mxz
                if xe and ze:
                    continue
                s = cap.get(lv, rnd, x, y, z)
                if P.has_prop(s, "west"):
                    for k, v in (("west", mnx or (ze and dx == 1 - fr)), ("east", mxx or (ze and dx == fr - 1)),
                                 ("north", mnz or (xe and dz == 1 - fr)), ("south", mxz or (xe and dz == fr - 1))):
                        s = P.with_prop(s, k, tf(v))
                put((x + dx, y + h, z + dz), s)
    else:
        for dy in range(h - 3, h + 1):
            r = fr if dy < h else fr - 1
            ce = fr - 2
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    xe, ze = dx in (-r, r), dz in (-r, r)
                    if dy < h and xe == ze:
                        continue
                    s = cap.get(lv, rnd, x, y, z)
                    if P.has_prop(s, "up"):
                        for k, v in (("up", dy >= h - 1), ("west", dx < -ce), ("east", dx > ce),
                                     ("north", dz < -ce), ("south", dz > ce)):
                            s = P.with_prop(s, k, tf(v))
                    put((x + dx, y + dy, z + dz), s)
    for dy in range(h):
        put((x, y + dy, z), stem.get(lv, rnd, x, y, z))
    return True


@feature("huge_brown_mushroom")
def huge_brown(ctx, lv, rnd, pos, cfg):
    return _huge_mushroom(ctx, lv, rnd, pos, cfg, False)


@feature("huge_red_mushroom")
def huge_red(ctx, lv, rnd, pos, cfg):
    return _huge_mushroom(ctx, lv, rnd, pos, cfg, True)


@feature("block_blob", "forest_rock")
def block_blob(ctx, lv, rnd, pos, cfg):
    def make():
        st = state_of(cfg["state"])
        if "can_place_on" in cfg:
            can = predicate(cfg["can_place_on"], ctx)
            return st, lambda lv, x, y, z: can(lv, x, y - 1, z)
        ok = set(ctx.tags.get("minecraft:dirt", ())) | set(ctx.tags.get("minecraft:base_stone_overworld", ()))

        def old(lv, x, y, z):            # ForestRockFeature: the block below isn't empty and is dirt or stone
            s = lv.get(x, y - 1, z)
            return not (P.flags[s] & F_AIR) and P.block[s] in ok
        return st, old
    st, stop = _c(ctx, cfg, "bb", make)
    x, y, z = pos
    while y > MIN_Y + 3 and not stop(lv, x, y, z):
        y -= 1
    if y <= MIN_Y + 3:
        return False
    for _ in range(3):
        xr, yr, zr = rnd.next_int(2), rnd.next_int(2), rnd.next_int(2)
        tr = f32(f32(f32(xr + yr + zr) * f32(0.333)) + f32(0.5))
        t2 = float(f32(tr * tr))
        for zz in range(z - zr, z + zr + 1):
            for yy in range(y - yr, y + yr + 1):
                for xx in range(x - xr, x + xr + 1):
                    if (xx - x) ** 2 + (yy - y) ** 2 + (zz - z) ** 2 <= t2:
                        lv.set(xx, yy, zz, st)
        x += -1 + rnd.next_int(2)
        y -= rnd.next_int(2)
        z += -1 + rnd.next_int(2)
    return True


# ── patches ──────────────────────────────────────────────────────────────────
def _veg_cfg(ctx, cfg):
    def make():
        rep = blocks_of(cfg["replaceable"], ctx)
        ground = StateProvider(cfg["ground_state"], ctx)
        surf = DOWN if cfg.get("surface", "floor") == "floor" else UP
        return (rep, ground, surf, int(cfg.get("vertical_range", 1)), int_provider(cfg["depth"]),
                f32(cfg.get("extra_bottom_block_chance", 0.0)), f32(cfg.get("extra_edge_column_chance", 0.0)),
                f32(cfg.get("vegetation_chance", 0.0)), int_provider(cfg["xz_radius"]))
    return _c(ctx, cfg, "veg", make)


def _ground_patch(ctx, lv, rnd, pos, cfg):
    from deco_core import java_hashset_order, sturdy
    rep, ground, inw, vr, depth, ebc, eec, vc, xzr = _veg_cfg(ctx, cfg)
    xr = xzr(rnd) + 1
    zr = xzr(rnd) + 1
    out = DOWN if inw == UP else UP
    di, do = DIRS[inw], DIRS[out]
    surface = []
    for dx in range(-xr, xr + 1):
        xe = dx in (-xr, xr)
        for dz in range(-zr, zr + 1):
            ze = dz in (-zr, zr)
            edge, corner = xe or ze, xe and ze
            if corner or (edge and (eec == 0.0 or rnd.next_float() > eec)):
                continue
            p = [pos[0] + dx, pos[1], pos[2] + dz]
            k = 0
            while lv.is_air(*p) and k < vr:
                p = [p[0] + di[0], p[1] + di[1], p[2] + di[2]]
                k += 1
            k = 0
            while not lv.is_air(*p) and k < vr:
                p = [p[0] + do[0], p[1] + do[1], p[2] + do[2]]
                k += 1
            b = (p[0] + di[0], p[1] + di[1], p[2] + di[2])
            if not lv.is_air(*p) or not sturdy(lv.get(*b), out):
                continue
            dpt = depth(rnd) + (1 if ebc > 0.0 and rnd.next_float() < ebc else 0)
            q = list(b)
            ok = True
            for i in range(dpt):
                st = ground.get(lv, rnd, *q)
                cur = lv.get(*q)
                if P.block[st] == P.block[cur]:
                    continue
                if P.block[cur] not in rep:
                    ok = i != 0
                    break
                lv.set(*q, st)
                q = [q[0] + di[0], q[1] + di[1], q[2] + di[2]]
            if ok:
                surface.append(b)
    return java_hashset_order(surface)


@feature("vegetation_patch")
def vegetation_patch(ctx, lv, rnd, pos, cfg):
    surface = _ground_patch(ctx, lv, rnd, pos, cfg)
    _distribute(ctx, lv, rnd, cfg, surface, False)
    return bool(surface)


def _distribute(ctx, lv, rnd, cfg, surface, water):
    rep, ground, inw, vr, depth, ebc, eec, vc, xzr = _veg_cfg(ctx, cfg)
    do = DIRS[DOWN if inw == UP else UP]
    for p in surface:
        if not (vc > 0.0 and rnd.next_float() < vc):
            continue
        q = (p[0] + do[0], p[1] + do[1], p[2] + do[2])
        if water:
            q2 = (q[0], q[1] - 1, q[2])
            if ctx.place_placed(lv, rnd, cfg["vegetation_feature"], q2):
                s = lv.get(*q2)
                if P.get_prop(s, "waterlogged") == "false":
                    lv.set(*q2, P.with_prop(s, "waterlogged", "true"))
        else:
            ctx.place_placed(lv, rnd, cfg["vegetation_feature"], q)


@feature("waterlogged_vegetation_patch")
def waterlogged_vegetation_patch(ctx, lv, rnd, pos, cfg):
    from deco_core import java_hashset_order, sturdy
    surface = _ground_patch(ctx, lv, rnd, pos, cfg)
    sset = set(surface)
    wet = []
    for p in surface:
        exposed = False
        for d in (NORTH, EAST, SOUTH, WEST, DOWN):
            dd = DIRS[d]
            opp = {NORTH: SOUTH, SOUTH: NORTH, EAST: WEST, WEST: EAST, DOWN: UP}[d]
            if not sturdy(lv.get(p[0] + dd[0], p[1] + dd[1], p[2] + dd[2]), opp):
                exposed = True
                break
        if not exposed:
            wet.append(p)
    wet = java_hashset_order(wet)
    w = P.id("minecraft:water")
    for p in wet:
        lv.set(*p, w)
    _distribute(ctx, lv, rnd, cfg, wet, True)
    return bool(wet)


@feature("fallen_tree")
def fallen_tree(ctx, lv, rnd, pos, cfg):
    from deco_trees import Tree, run_decorators, rand_dir, STEP, AXIS
    from deco_core import java_hashset_order
    prov = _c(ctx, cfg, "ft", lambda: StateProvider(cfg["trunk_provider"], ctx))
    t = Tree.__new__(Tree)
    t.ctx, t.lv, t.rnd = ctx, lv, rnd
    tc = _c(ctx, cfg, "ftc", lambda: _FallenCfg(ctx, cfg))
    t.c = tc
    t.roots, t.trunks, t.foliage, t.decos = {}, {}, {}, {}

    def place(p, axis=None):
        s = prov.get(lv, rnd, *p)
        if axis:
            s = P.with_prop(s, "axis", axis)
        lv.set(*p, s)
        return p
    stump = place(pos)
    tc.decorators = tc.stump
    run_decorators(t, [stump], [], [])
    d = rand_dir(rnd)
    ln = int_provider(cfg["log_length"])(rnd) - 2
    k = 2 + rnd.next_int(2)
    st = STEP[d]
    p = (pos[0] + st[0] * k, pos[1] + 1, pos[2] + st[2] * k)

    def solid_below(q):
        return bool(P.flags[lv.get(q[0], q[1] - 1, q[2])] & F_STURDY_UP)
    for _ in range(6):
        if t.valid_pos(p) and solid_below(p):
            break
        p = (p[0], p[1] - 1, p[2])
    gap = 0
    q = p
    for _ in range(ln):
        if not t.valid_pos(q):
            return True
        if not solid_below(q):
            gap += 1
            if gap > 2:
                return True
        else:
            gap = 0
        q = (q[0] + st[0], q[1], q[2] + st[2])
    logs = []
    q = p
    for _ in range(ln):
        logs.append(place(q, AXIS[d]))
        q = (q[0] + st[0], q[1], q[2] + st[2])
    tc.decorators = tc.logd
    lo = sorted(java_hashset_order(logs), key=lambda v: v[1])
    run_decorators(t, lo, [], [])
    return True


class _FallenCfg:
    def __init__(self, ctx, cfg):
        T = ctx.tags
        self.logs = set(T.get("minecraft:logs", ()))
        self.leaves = set(T.get("minecraft:leaves", ()))
        rep = T.get("minecraft:replaceable_by_trees")
        self.replaceable = set(rep) if rep is not None else self.leaves | {"minecraft:water"}
        self.stump = [unwrap(d) for d in cfg.get("stump_decorators", [])]
        self.logd = [unwrap(d) for d in cfg.get("log_decorators", [])]
        self.decorators = []
        self.trunk = StateProvider(cfg["trunk_provider"], ctx)


# ── icebergs ─────────────────────────────────────────────────────────────────
_ICEB = ("minecraft:packed_ice", "minecraft:snow_block", "minecraft:blue_ice")


def _ceil(v):
    return math.ceil(v)


def _r_round(rnd, yo, h, w):
    k = f32(f32(3.5) - rnd.next_float())
    sc = f32(f32(f32(1.0) - f32(f32(yo * yo) / f32(f32(h) * k))) * w)
    if h > 15 + rnd.next_int(5):
        t = yo // 2 if yo < 3 + rnd.next_int(6) else yo
        sc = f32(f32(f32(1.0) - f32(f32(t) / f32(f32(f32(h) * k) * f32(0.4)))) * w)
    return _ceil(f32(sc / f32(2.0)))


def _r_ellipse(yo, h, w):
    sc = f32(f32(f32(1.0) - f32(f32(yo * yo) / f32(f32(h) * f32(1.0)))) * w)
    return _ceil(f32(sc / f32(2.0)))


def _r_steep(rnd, yo, h, w):
    k = f32(f32(1.0) + f32(rnd.next_float() / f32(2.0)))
    sc = f32(f32(f32(1.0) - f32(f32(yo) / f32(f32(h) * k))) * w)
    return _ceil(f32(sc / f32(2.0)))


def _jdiv(a, b):
    """Java double division (no exception on 0)."""
    if b == 0:
        if a == 0 or a != a:
            return float("nan")
        return math.copysign(float("inf"), a) * (1.0 if math.copysign(1.0, float(b)) > 0 else -1.0)
    return a / b


def _sd_ellipse(xo, zo, ox, oz, a, c, ang):
    dx, dz = xo - ox, zo - oz
    u = _jdiv(dx * math.cos(ang) - dz * math.sin(ang), float(a))
    v = _jdiv(dx * math.sin(ang) + dz * math.cos(ang), float(c))
    return u * u + v * v - 1.0


def _sd_circle(rnd, xo, zo, r):
    off = f32(_jdiv(f32(f32(10.0) * min(max(rnd.next_float(), f32(0.2)), f32(0.8))), f32(r)))   # Java: r = 0 → +inf
    return off + float(xo * xo) + float(zo * zo) - float(r * r)


@feature("iceberg")
def iceberg(ctx, lv, rnd, pos, cfg):
    main = state_of(cfg["state"])
    ox, oy, oz = pos[0], ctx.sea, pos[2]
    snow_top = rnd.next_double() > 0.7
    ang = rnd.next_double() * 2.0 * math.pi
    ea = 11 - rnd.next_int(5)
    ec = 3 + rnd.next_int(3)
    ell = rnd.next_double() > 0.7
    owh = rnd.next_int(6) + 6 if ell else rnd.next_int(15) + 3
    if not ell and rnd.next_double() > 0.9:
        owh += rnd.next_int(19) + 7
    uwh = min(owh + rnd.next_int(11), 18)
    w = min(owh + rnd.next_int(7) - rnd.next_int(5), 11)
    a = ea if ell else 11
    SB, ICE, WATER, AIR = P.id("minecraft:snow_block"), P.id("minecraft:ice"), P.id("minecraft:water"), P.id("minecraft:air")
    names_ok = ("minecraft:snow_block", "minecraft:ice", "minecraft:water")

    def set_block(x, y, z, hdiff, h):
        s = lv.get(x, y, z)
        n = P.block[s]
        if P.flags[s] & F_AIR or n in names_ok:
            rnd_ok = (not ell) or rnd.next_double() > 0.05
            div = 3 if ell else 2
            if snow_top and n != "minecraft:water" and hdiff <= rnd.next_int(max(1, h // div)) + h * 0.6 and rnd_ok:
                lv.set(x, y, z, SB)
            else:
                lv.set(x, y, z, main)

    def gen(h, xo, yo, zo, r, aa):
        if ell:
            c = ec
            if yo > 0 and h - yo <= 3:
                c -= 4 - (h - yo)
            sd = _sd_ellipse(xo, zo, 0, 0, aa, c, ang)
        else:
            sd = _sd_circle(rnd, xo, zo, r)
        if sd < 0.0:
            cmp = -0.5 if ell else float(-6 - rnd.next_int(3))
            if sd > cmp and rnd.next_double() > 0.9:
                return
            set_block(ox + xo, oy + yo, oz + zo, h - yo, h)
    for xo in range(-a, a):
        for zo in range(-a, a):
            for yo in range(owh):
                r = _r_ellipse(yo, owh, w) if ell else _r_round(rnd, yo, owh, w)
                if not ell and xo >= r:
                    continue
                gen(owh, xo, yo, zo, r, a)
    # smooth
    sa = ea if ell else w // 2
    for x in range(-sa, sa + 1):
        for z in range(-sa, sa + 1):
            for yo in range(owh + 1):
                px, py, pz = ox + x, oy + yo, oz + z
                n = P.block[lv.get(px, py, pz)]
                if n not in _ICEB and n != "minecraft:snow":
                    continue
                if lv.is_air(px, py - 1, pz):
                    lv.set(px, py, pz, AIR)
                    lv.set(px, py + 1, pz, AIR)
                    continue
                if n not in _ICEB:
                    continue
                cnt = sum(1 for q in ((px - 1, py, pz), (px + 1, py, pz), (px, py, pz - 1), (px, py, pz + 1))
                          if P.block[lv.get(*q)] not in _ICEB)
                if cnt >= 3:
                    lv.set(px, py, pz, AIR)
    for xo in range(-a, a):
        for zo in range(-a, a):
            for yo in range(-1, -uwh, -1):
                na = math.ceil(f32(f32(a) * f32(f32(1.0) - f32(f32(yo * yo) / f32(f32(uwh) * f32(8.0)))))) if ell else a
                r = _r_steep(rnd, -yo, uwh, w)
                if xo >= r:
                    continue
                gen(uwh, xo, yo, zo, r, na)
    cut = rnd.next_double() > 0.1 if ell else rnd.next_double() > 0.7
    if cut:
        sx = -1 if rnd.next_bool() else 1
        sz = -1 if rnd.next_bool() else 1
        xof = rnd.next_int(max(w // 2 - 2, 1))
        if rnd.next_bool():
            xof = w // 2 + 1 - rnd.next_int(max(w - w // 2 - 1, 1))
        zof = rnd.next_int(max(w // 2 - 2, 1))
        if rnd.next_bool():
            zof = w // 2 + 1 - rnd.next_int(max(w - w // 2 - 1, 1))
        if ell:
            xof = zof = rnd.next_int(max(ea - 5, 1))
        lx, lz = sx * xof, sz * zof
        cang = ang + 1.5707963267948966 if ell else rnd.next_double() * 2.0 * math.pi

        def carve(r, yo, under):
            ca = r + 1 + ea // 3
            cc = min(r - 3, 3) + ec // 2 - 1
            for xo in range(-ca, ca):
                for zo in range(-ca, ca):
                    if not _sd_ellipse(xo, zo, lx, lz, ca, cc, cang) < 0.0:
                        continue
                    px, py, pz = ox + xo, oy + yo, oz + zo
                    n = P.block[lv.get(px, py, pz)]
                    if n not in _ICEB:
                        continue
                    if under:
                        lv.set(px, py, pz, WATER)
                    else:
                        lv.set(px, py, pz, AIR)
                        if P.block[lv.get(px, py + 1, pz)] == "minecraft:snow":
                            lv.set(px, py + 1, pz, AIR)
        for yo in range(owh - 3):
            carve(_r_round(rnd, yo, owh, w), yo, False)
        yo = -1
        while yo > -owh + rnd.next_int(5):
            carve(_r_steep(rnd, -yo, owh, w), yo, True)
            yo -= 1
    return True


import deco_cave  # noqa: E402,F401  (registers the underground features)

import os as _os  # noqa: E402
for _n in filter(None, _os.environ.get("SSA_SKIPF", "").split(",")):      # tests: features left out
    FEATURES["minecraft:" + _n] = skipped
