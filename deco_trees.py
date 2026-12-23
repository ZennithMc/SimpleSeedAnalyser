"""deco_trees.py — (21/11) TreeFeature: trunk placers, foliage placers, root placers, decorators (game code, 26.2;
1.18 → 1.21 dirt_provider / force_dirt read too)."""
import math

from blocks3d import PALETTE as P, F_AIR, F_SOLID_RENDER, F_REPLACEABLE
from deco_core import (MIN_Y, MAX_Y, HORIZONTAL, DOWN, UP, NORTH, SOUTH, WEST, EAST, f32, mth_sin, mth_cos,
                       int_provider, blocks_of, java_hashset_order, shuffled, pick,
                       StateProvider, HM_MBNL, unwrap, tname)
from deco_features import feature, _c, _water_src

STEP = {NORTH: (0, 0, -1), SOUTH: (0, 0, 1), WEST: (-1, 0, 0), EAST: (1, 0, 0), UP: (0, 1, 0), DOWN: (0, -1, 0)}
CLOCKWISE = {NORTH: EAST, EAST: SOUTH, SOUTH: WEST, WEST: NORTH}
OPP = {NORTH: SOUTH, SOUTH: NORTH, EAST: WEST, WEST: EAST, UP: DOWN, DOWN: UP}
AXIS = {NORTH: "z", SOUTH: "z", EAST: "x", WEST: "x", UP: "y", DOWN: "y"}


def rand_dir(rnd):
    return HORIZONTAL[rnd.next_int(4)]


def add(p, d, n=1):
    s = STEP[d]
    return (p[0] + s[0] * n, p[1] + s[1] * n, p[2] + s[2] * n)


class Tree:
    """One tree being placed: its config pieces and the sets of positions it wrote."""

    def __init__(self, ctx, lv, rnd, cfg):
        self.ctx, self.lv, self.rnd, self.cfg = ctx, lv, rnd, cfg
        c = _c(ctx, cfg, "tree", lambda: TreeConfig(ctx, cfg))
        self.c = c
        self.roots, self.trunks, self.foliage, self.decos = {}, {}, {}, {}

    # setters (level.setBlock(…, 19) + the position sets)
    def set_root(self, p, s):
        self.roots[p] = 1
        self.lv.set(*p, s)

    def set_trunk(self, p, s):
        self.trunks[p] = 1
        self.lv.set(*p, s)

    def set_leaf(self, p, s):
        self.foliage[p] = 1
        self.lv.set(*p, s)

    def set_deco(self, p, s):
        self.decos[p] = 1
        self.lv.set(*p, s)

    # tests
    def valid_pos(self, p):
        s = self.lv.get(*p)
        return bool(P.flags[s] & F_AIR) or P.block[s] in self.c.replaceable

    def is_free(self, p):
        """TrunkPlacer.isFree: its validTreePos or a log; (27/11) UpwardsBranchingTrunkPlacer's validTreePos also
        takes its can_grow_through (mangroves: roots, mud, moss carpets, vines, propagules…)."""
        if self.valid_pos(p):
            return True
        b = P.block[self.lv.get(*p)]
        if b in self.c.logs:
            return True
        th = self.c.grow_through
        return th is not None and b in th

    def air_or_leaves(self, p):
        s = self.lv.get(*p)
        return bool(P.flags[s] & F_AIR) or P.block[s] in self.c.leaves

    # trunk helpers
    def below_trunk(self, p):
        c = self.c
        if c.below is not None:
            s = c.below.optional(self.lv, self.rnd, *p)
            if s is not None:
                self.set_trunk(p, s)
            return
        s = self.lv.get(*p)
        is_dirt = P.block[s] in c.dirt_tag and P.block[s] not in ("minecraft:grass_block", "minecraft:mycelium")
        if c.force_dirt or not is_dirt:
            self.set_trunk(p, c.dirt.get(self.lv, self.rnd, *p))

    def place_log(self, p, axis=None):
        if self.valid_pos(p):
            s = self.c.trunk.get(self.lv, self.rnd, *p)
            if axis is not None:
                s = P.with_prop(s, "axis", axis)
            self.set_trunk(p, s)
            return True
        return False

    def place_log_if_free(self, p):
        if self.is_free(p):
            self.place_log(p)


class TreeConfig:
    def __init__(self, ctx, cfg):
        T = ctx.tags
        self.trunk = StateProvider(cfg["trunk_provider"], ctx)
        self.leaf = StateProvider(cfg["foliage_provider"], ctx)
        self.tp = unwrap(cfg["trunk_placer"])
        self.grow_through = (blocks_of(self.tp.get("can_grow_through"), ctx)
                             if tname(self.tp) == "minecraft:upwards_branching_trunk_placer" else None)
        self.fp = unwrap(cfg["foliage_placer"])
        self.ttype = tname(self.tp)
        self.ftype = tname(self.fp)
        self.root = unwrap(cfg["root_placer"]) if cfg.get("root_placer") else None
        self.size = unwrap(cfg.get("minimum_size", {"type": "two_layers_feature_size", "limit": 1, "lower_size": 0, "upper_size": 1}))
        self.decorators = [unwrap(d) for d in cfg.get("decorators", [])]
        self.ignore_vines = bool(cfg.get("ignore_vines", False))
        self.force_dirt = bool(cfg.get("force_dirt", False))
        self.below = StateProvider(cfg["below_trunk_provider"], ctx) if "below_trunk_provider" in cfg else None
        self.dirt = StateProvider(cfg.get("dirt_provider", {"type": "minecraft:simple_state_provider",
                                                           "state": {"Name": "minecraft:dirt"}}), ctx)
        self.dirt_tag = set(T.get("minecraft:dirt", ()))
        self.logs = set(T.get("minecraft:logs", ()))
        self.leaves = set(T.get("minecraft:leaves", ()))
        rep = T.get("minecraft:replaceable_by_trees")
        if rep is None:          # ≤ 1.19: air or leaves, replaceable plants, water
            rep = set(T.get("minecraft:leaves", ())) | set(T.get("minecraft:replaceable_plants", ())) | {"minecraft:water"}
        self.replaceable = set(rep)
        tp, fp = self.tp, self.fp
        self.base = int(tp.get("base_height", 0))
        self.ra, self.rb = int(tp.get("height_rand_a", 0)), int(tp.get("height_rand_b", 0))
        self.radius = int_provider(fp.get("radius", 0))
        self.offset = int_provider(fp.get("offset", 0))
        sz = self.size
        mch = sz.get("min_clipped_height")
        self.min_clipped = None if mch is None else int(mch)
        self.st = sz
        if self.root is not None:
            r = self.root
            self.r_offy = int_provider(r.get("trunk_offset_y", 0))
            self.r_prov = StateProvider(r["root_provider"], ctx)
            ab = r.get("above_root_placement")
            self.r_above = (StateProvider(ab["above_root_provider"], ctx), f32(ab["above_root_placement_chance"])) if ab else None
            mp = r.get("mangrove_root_placement", {})
            self.m_through = blocks_of(mp.get("can_grow_through"), ctx)
            self.m_muddy_in = blocks_of(mp.get("muddy_roots_in"), ctx)
            self.m_muddy = StateProvider(mp["muddy_roots_provider"], ctx) if "muddy_roots_provider" in mp else None
            self.m_width = int(mp.get("max_root_width", 8))
            self.m_len = int(mp.get("max_root_length", 15))
            self.m_skew = f32(mp.get("random_skew_chance", 0.2))

    def size_at(self, h, y):
        s = self.st
        t = tname(s)
        if t == "minecraft:three_layers_feature_size":
            if y < int(s.get("limit", 1)):
                return int(s.get("lower_size", 0))
            if y >= h - int(s.get("upper_limit", 1)):
                return int(s.get("upper_size", 1))
            return int(s.get("middle_size", 1))
        return int(s.get("lower_size", 0)) if y < int(s.get("limit", 1)) else int(s.get("upper_size", 1))


# ── foliage ──────────────────────────────────────────────────────────────────
def try_leaf(t, p):
    s = t.lv.get(*p)
    if P.get_prop(s, "persistent") == "true" or not t.valid_pos(p):
        return False
    st = t.c.leaf.get(t.lv, t.rnd, *p)
    if P.has_prop(st, "waterlogged"):
        st = P.with_prop(st, "waterlogged", "true" if _water_src(t.lv, *p) else "false")
    t.set_leaf(p, st)
    return True


def skip(t, dx, y, dz, r, dbl):
    """shouldSkipLocation of the foliage placer (dx, dz absolute)."""
    ft, fp, rnd = t.c.ftype, t.c.fp, t.rnd
    if ft in ("minecraft:blob_foliage_placer",):
        return dx == r and dz == r and (rnd.next_int(2) == 0 or y == 0)
    if ft == "minecraft:bush_foliage_placer":
        return dx == r and dz == r and rnd.next_int(2) == 0
    if ft == "minecraft:fancy_foliage_placer":
        return f32(f32((dx + 0.5) ** 2) + f32((dz + 0.5) ** 2)) > r * r
    if ft in ("minecraft:spruce_foliage_placer", "minecraft:pine_foliage_placer"):
        return dx == r and dz == r and r > 0
    if ft == "minecraft:acacia_foliage_placer":
        if y == 0:
            return (dx > 1 or dz > 1) and dx != 0 and dz != 0
        return dx == r and dz == r and r > 0
    if ft == "minecraft:dark_oak_foliage_placer":
        if y == -1 and not dbl:
            return dx == r and dz == r
        if y == 1:
            return dx + dz > r * 2 - 2
        return False
    if ft in ("minecraft:jungle_foliage_placer", "minecraft:mega_pine_foliage_placer"):
        if dx + dz >= 7:
            return True
        return dx * dx + dz * dz > r * r
    if ft == "minecraft:cherry_foliage_placer":
        if y == -1 and (dx == r or dz == r) and rnd.next_float() < f32(fp["wide_bottom_layer_hole_chance"]):
            return True
        corner = dx == r and dz == r
        if r > 2:
            return corner or (dx + dz > r * 2 - 2 and rnd.next_float() < f32(fp["corner_hole_chance"]))
        return corner and rnd.next_float() < f32(fp["corner_hole_chance"])
    return False


def skip_signed(t, dx, y, dz, r, dbl):
    if t.c.ftype == "minecraft:dark_oak_foliage_placer":
        if y == 0 and dbl and (dx == -r or dx >= r) and (dz == -r or dz >= r):
            return True
    if dbl:
        mx, mz = min(abs(dx), abs(dx - 1)), min(abs(dz), abs(dz - 1))
    else:
        mx, mz = abs(dx), abs(dz)
    return skip(t, mx, y, mz, r, dbl)


def leaves_row(t, o, r, y, dbl):
    off = 1 if dbl else 0
    for dx in range(-r, r + off + 1):
        for dz in range(-r, r + off + 1):
            if skip_signed(t, dx, y, dz, r, dbl):
                continue
            try_leaf(t, (o[0] + dx, o[1] + y, o[2] + dz))


def leaves_row_hanging(t, o, r, y, dbl, ch, ext):
    leaves_row(t, o, r, y, dbl)
    off = 1 if dbl else 0
    logp = (o[0], o[1] - 1, o[2])
    for along in HORIZONTAL:
        to = CLOCKWISE[along]
        ote = r + off if to in (SOUTH, EAST) else r
        p = add(add((o[0], o[1] + y - 1, o[2]), to, ote), along, -r)
        for _ in range(-r, r + off):
            above = (p[0], p[1] + 1, p[2]) in t.foliage
            if above and _try_ext(t, ch, logp, p):
                q = (p[0], p[1] - 1, p[2])
                _try_ext(t, ext, logp, q)
            p = add(p, along)


def _try_ext(t, ch, logp, p):
    if abs(p[0] - logp[0]) + abs(p[1] - logp[1]) + abs(p[2] - logp[2]) >= 7:
        return False
    if t.rnd.next_float() > ch:
        return False
    return try_leaf(t, p)


def foliage_height(t, h):
    c, fp, rnd = t.c, t.c.fp, t.rnd
    ft = c.ftype
    if ft in ("minecraft:blob_foliage_placer", "minecraft:bush_foliage_placer", "minecraft:fancy_foliage_placer",
              "minecraft:jungle_foliage_placer"):
        return int(fp.get("height", 3))
    if ft == "minecraft:acacia_foliage_placer":
        return 0
    if ft == "minecraft:dark_oak_foliage_placer":
        return 4
    if ft == "minecraft:spruce_foliage_placer":
        return max(4, h - int_provider(fp["trunk_height"])(rnd))
    if ft == "minecraft:pine_foliage_placer":
        return int_provider(fp["height"])(rnd)
    if ft == "minecraft:mega_pine_foliage_placer":
        return int_provider(fp["crown_height"])(rnd)
    if ft == "minecraft:random_spread_foliage_placer":
        return int_provider(fp["foliage_height"])(rnd)
    if ft in ("minecraft:cherry_foliage_placer", "minecraft:poplar_foliage_placer"):
        return int_provider(fp["height"])(rnd)
    return 0


def foliage_radius(t, trunk_h):
    r = t.c.radius(t.rnd)
    if t.c.ftype == "minecraft:pine_foliage_placer":
        r += t.rnd.next_int(max(trunk_h + 1, 1))
    return r


def create_foliage(t, h, att, fh, lr):
    off = t.c.offset(t.rnd)
    (p, ro, dbl) = att
    ft, fp, rnd = t.c.ftype, t.c.fp, t.rnd
    if ft == "minecraft:blob_foliage_placer":
        for yo in range(off, off - fh - 1, -1):
            r = max(lr + ro - 1 - int(yo / 2), 0)
            leaves_row(t, p, r, yo, dbl)
    elif ft == "minecraft:bush_foliage_placer":
        for yo in range(off, off - fh - 1, -1):
            leaves_row(t, p, lr + ro - 1 - yo, yo, dbl)
    elif ft == "minecraft:fancy_foliage_placer":
        for yo in range(off, off - fh - 1, -1):
            r = lr + (0 if yo == off or yo == off - fh else 1)
            leaves_row(t, p, r, yo, dbl)
    elif ft == "minecraft:acacia_foliage_placer":
        fpos = (p[0], p[1] + off, p[2])
        leaves_row(t, fpos, lr + ro, -1 - fh, dbl)
        leaves_row(t, fpos, lr - 1, -fh, dbl)
        leaves_row(t, fpos, lr + ro - 1, 0, dbl)
    elif ft == "minecraft:dark_oak_foliage_placer":
        q = (p[0], p[1] + off, p[2])
        if dbl:
            leaves_row(t, q, lr + 2, -1, dbl)
            leaves_row(t, q, lr + 3, 0, dbl)
            leaves_row(t, q, lr + 2, 1, dbl)
            if rnd.next_bool():
                leaves_row(t, q, lr, 2, dbl)
        else:
            leaves_row(t, q, lr + 2, -1, dbl)
            leaves_row(t, q, lr + 1, 0, dbl)
    elif ft == "minecraft:spruce_foliage_placer":
        cur = rnd.next_int(2)
        mx, mn = 1, 0
        for yo in range(off, -fh - 1, -1):
            leaves_row(t, p, cur, yo, dbl)
            if cur >= mx:
                cur = mn
                mn = 1
                mx = min(mx + 1, lr + ro)
            else:
                cur += 1
    elif ft == "minecraft:pine_foliage_placer":
        cur = 0
        for yo in range(off, off - fh - 1, -1):
            leaves_row(t, p, cur, yo, dbl)
            if cur >= 1 and yo == off - fh + 1:
                cur -= 1
            elif cur < lr + ro:
                cur += 1
    elif ft == "minecraft:jungle_foliage_placer":
        lh = fh if dbl else 1 + rnd.next_int(2)
        for yo in range(off, off - lh - 1, -1):
            leaves_row(t, p, lr + ro + 1 - yo, yo, dbl)
    elif ft == "minecraft:mega_pine_foliage_placer":
        prev = 0
        for yy in range(p[1] - fh + off, p[1] + off + 1):
            yo = p[1] - yy
            smooth = lr + ro + math.floor(f32(f32(yo / f32(fh)) * f32(3.5)))
            jag = smooth + 1 if (yo > 0 and smooth == prev and (yy & 1) == 0) else smooth
            leaves_row(t, (p[0], yy, p[2]), jag, 0, dbl)
            prev = smooth
    elif ft == "minecraft:random_spread_foliage_placer":
        n = int(fp.get("leaf_placement_attempts", 128))
        for _ in range(n):
            dx = rnd.next_int(lr) - rnd.next_int(lr)
            dy = rnd.next_int(fh) - rnd.next_int(fh)
            dz = rnd.next_int(lr) - rnd.next_int(lr)
            try_leaf(t, (p[0] + dx, p[1] + dy, p[2] + dz))
    elif ft == "minecraft:poplar_foliage_placer":                # (03/12) 26.3
        _poplar_foliage(t, att, fh, lr, off)
    elif ft == "minecraft:cherry_foliage_placer":
        fpos = (p[0], p[1] + off, p[2])
        cr = lr + ro - 1
        leaves_row(t, fpos, cr - 2, fh - 3, dbl)
        leaves_row(t, fpos, cr - 1, fh - 4, dbl)
        for y in range(fh - 5, -1, -1):
            leaves_row(t, fpos, cr, y, dbl)
        hc, he = f32(fp["hanging_leaves_chance"]), f32(fp["hanging_leaves_extension_chance"])
        leaves_row_hanging(t, fpos, cr, -1, dbl, hc, he)
        leaves_row_hanging(t, fpos, cr - 1, -2, dbl, hc, he)


# ── trunks ───────────────────────────────────────────────────────────────────
def place_trunk(t, h, o):
    tt, tp, rnd = t.c.ttype, t.c.tp, t.rnd
    x, y, z = o
    if tt == "minecraft:straight_trunk_placer":
        t.below_trunk((x, y - 1, z))
        for i in range(h):
            t.place_log((x, y + i, z))
        return [((x, y + h, z), 0, False)]
    if tt == "minecraft:forking_trunk_placer":
        t.below_trunk((x, y - 1, z))
        out = []
        lean = rand_dir(rnd)
        lh = h - rnd.next_int(4) - 1
        ls = 3 - rnd.next_int(3)
        tx, tz = x, z
        ey = None
        for yo in range(h):
            yy = y + yo
            if yo >= lh and ls > 0:
                tx += STEP[lean][0]
                tz += STEP[lean][2]
                ls -= 1
            if t.place_log((tx, yy, tz)):
                ey = yy + 1
        if ey is not None:
            out.append(((tx, ey, tz), 1, False))
        tx, tz = x, z
        bd = rand_dir(rnd)
        if bd != lean:
            bp = lh - rnd.next_int(2) - 1
            bs = 1 + rnd.next_int(3)
            ey = None
            yo = bp
            while yo < h and bs > 0:
                if yo >= 1:
                    yy = y + yo
                    tx += STEP[bd][0]
                    tz += STEP[bd][2]
                    if t.place_log((tx, yy, tz)):
                        ey = yy + 1
                yo += 1
                bs -= 1
            if ey is not None:
                out.append(((tx, ey, tz), 0, False))
        return out
    if tt in ("minecraft:giant_trunk_placer", "minecraft:mega_jungle_trunk_placer"):
        b = (x, y - 1, z)
        t.below_trunk(b)
        t.below_trunk((x + 1, y - 1, z))
        t.below_trunk((x, y - 1, z + 1))
        t.below_trunk((x + 1, y - 1, z + 1))
        for hh in range(h):
            t.place_log_if_free((x, y + hh, z))
            if hh >= h - 1:
                continue
            t.place_log_if_free((x + 1, y + hh, z))
            t.place_log_if_free((x + 1, y + hh, z + 1))
            t.place_log_if_free((x, y + hh, z + 1))
        out = [((x, y + h, z), 0, True)]
        if tt == "minecraft:mega_jungle_trunk_placer":
            bh = h - 2 - rnd.next_int(4)
            while bh > h // 2:
                ang = f32(rnd.next_float() * f32(math.pi * 2))
                bx = bz = 0
                for b in range(5):
                    bx = int(f32(f32(1.5) + f32(mth_cos(ang) * b)))
                    bz = int(f32(f32(1.5) + f32(mth_sin(ang) * b)))
                    t.place_log((x + bx, y + bh - 3 + b // 2, z + bz))
                out.append(((x + bx, y + bh, z + bz), -2, False))
                bh -= 2 + rnd.next_int(4)
        return out
    if tt == "minecraft:dark_oak_trunk_placer":
        out = []
        for dx, dz in ((0, 0), (1, 0), (0, 1), (1, 1)):
            t.below_trunk((x + dx, y - 1, z + dz))
        lean = rand_dir(rnd)
        lh = h - rnd.next_int(4)
        ls = 2 - rnd.next_int(3)
        tx, tz = x, z
        ey = y + h - 1
        for dy in range(h):
            if dy >= lh and ls > 0:
                tx += STEP[lean][0]
                tz += STEP[lean][2]
                ls -= 1
            yy = y + dy
            if t.air_or_leaves((tx, yy, tz)):
                t.place_log((tx, yy, tz))
                t.place_log((tx + 1, yy, tz))
                t.place_log((tx, yy, tz + 1))
                t.place_log((tx + 1, yy, tz + 1))
        out.append(((tx, ey, tz), 0, True))
        for ox in range(-1, 3):
            for oz in range(-1, 3):
                if (0 <= ox <= 1 and 0 <= oz <= 1) or rnd.next_int(3) > 0:
                    continue
                ln = rnd.next_int(3) + 2
                for by in range(ln):
                    t.place_log((x + ox, ey - by - 1, z + oz))
                if t.ctx.w.mc <= 27:     # (28/11) ≤ 1.21.3 (bytecode): around the leaning top, not the base
                    out.append(((tx + ox, ey, tz + oz), 0, False))
                else:
                    out.append(((x + ox, ey, z + oz), 0, False))
        return out
    if tt == "minecraft:fancy_trunk_placer":
        return _fancy(t, h, o)
    if tt == "minecraft:bending_trunk_placer":
        d = rand_dir(rnd)
        lh = h - 1
        p = o
        t.below_trunk((x, y - 1, z))
        out = []
        mh = int(tp.get("min_height_for_leaves", 1))
        for i in range(lh + 1):
            if i + 1 >= lh + rnd.next_int(2):
                p = add(p, d)
            if t.valid_pos(p):
                t.place_log(p)
            if i >= mh:
                out.append((p, 0, False))
            p = (p[0], p[1] + 1, p[2])
        dl = int_provider(tp["bend_length"])(rnd)
        for i in range(dl + 1):
            if t.valid_pos(p):
                t.place_log(p)
            out.append((p, 0, False))
            p = add(p, d)
        return out
    if tt == "minecraft:upwards_branching_trunk_placer":
        return _upwards(t, h, o)
    if tt == "minecraft:cherry_trunk_placer":
        return _cherry(t, h, o)
    if tt == "minecraft:poplar_trunk_placer":                 # (03/12) 26.3
        return _poplar_trunk(t, h, o)
    t.ctx.missing.add("trunk:" + tt)
    return []


def _limb(t, a, b, place):
    if not place and a == b:
        return True
    dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    steps = max(abs(dx), abs(dy), abs(dz))
    if steps == 0:
        fx = fy = fz = float("nan")
    else:
        fx, fy, fz = f32(dx / f32(steps)), f32(dy / f32(steps)), f32(dz / f32(steps))

    def fl(i, f):
        v = f32(f32(0.5) + f32(i * f))
        return 0 if v != v else math.floor(v)
    for i in range(steps + 1):
        p = (a[0] + fl(i, fx), a[1] + fl(i, fy), a[2] + fl(i, fz))
        if place:
            xd, zd = abs(p[0] - a[0]), abs(p[2] - a[2])
            m = max(xd, zd)
            ax = "y" if m == 0 else ("x" if xd == m else "z")
            if t.valid_pos(p):
                s = t.c.trunk.get(t.lv, t.rnd, *p)
                t.set_trunk(p, P.with_prop(s, "axis", ax))
            continue
        if not t.is_free(p):
            return False
    return True


def _fancy(t, th, o):
    rnd = t.rnd
    height = th + 2
    trunk_h = math.floor(height * 0.618)
    t.below_trunk((o[0], o[1] - 1, o[2]))
    clusters = min(1, math.floor(1.382 + math.pow(1.0 * height / 13.0, 2.0)))
    trunk_top = o[1] + trunk_h
    ry = height - 5
    coords = [((o[0], o[1] + ry, o[2]), trunk_top)]

    def shape(y):
        if f32(y) < f32(f32(height) * f32(0.3)):
            return -1.0
        rad = f32(height / f32(2.0))
        adj = f32(rad - y)
        dist = f32(math.sqrt(f32(f32(rad * rad) - f32(adj * adj))))
        if adj == 0.0:
            dist = rad
        elif abs(adj) >= rad:
            return 0.0
        return f32(dist * f32(0.5))
    while ry >= 0:
        sh = shape(ry)
        if sh >= 0.0:
            for _ in range(clusters):
                rad = 1.0 * sh * (rnd.next_float() + 0.328)
                ang = f32(rnd.next_float() * f32(2.0)) * math.pi
                xx = rad * math.sin(ang) + 0.5
                zz = rad * math.cos(ang) + 0.5
                cs = (o[0] + math.floor(xx), o[1] + ry - 1, o[2] + math.floor(zz))
                if not _limb(t, cs, (cs[0], cs[1] + 5, cs[2]), False):
                    continue
                dx, dz = o[0] - cs[0], o[2] - cs[2]
                bh = cs[1] - math.sqrt(dx * dx + dz * dz) * 0.381
                bt = trunk_top if bh > trunk_top else int(bh)
                base = (o[0], bt, o[2])
                if not _limb(t, base, cs, False):
                    continue
                coords.append((cs, bt))
        ry -= 1
    _limb(t, o, (o[0], o[1] + trunk_h, o[2]), True)
    for p, bb in coords:
        base = (o[0], bb, o[2])
        if base == p or not (bb - o[1] >= height * 0.2):
            continue
        _limb(t, base, p, True)
    return [(p, 0, False) for p, bb in coords if bb - o[1] >= height * 0.2]


def _upwards(t, h, o):
    tp, rnd = t.c.tp, t.rnd
    through = _c(t.ctx, tp, "ub", lambda: blocks_of(tp.get("can_grow_through"), t.ctx))
    steps_p = int_provider(tp["extra_branch_steps"])
    prob = f32(tp["place_branch_per_log_probability"])
    blen = int_provider(tp["extra_branch_length"])

    def place(p):
        s = t.lv.get(*p)
        if t.valid_pos(p) or P.block[s] in through:
            t.set_trunk(p, t.c.trunk.get(t.lv, rnd, *p))
            return True
        return False
    out = []
    for hp in range(h):
        cy = o[1] + hp
        if place((o[0], cy, o[2])) and hp < h - 1 and rnd.next_float() < prob:
            bd = rand_dir(rnd)
            bl = blen(rnd)
            bpos = max(0, bl - blen(rnd) - 1)
            bs = steps_p(rnd)
            hab = cy + bpos
            lx, lz = o[0], o[2]
            i = bpos
            last = (lx, cy, lz)
            while i < h and bs > 0:
                if i >= 1:
                    ph = cy + i
                    hab = ph
                    lx += STEP[bd][0]
                    lz += STEP[bd][2]
                    last = (lx, ph, lz)
                    if place(last):
                        hab += 1
                    out.append((last, 0, False))
                i += 1
                bs -= 1
            if hab - cy > 1:
                fpos = (lx, hab, lz)
                out.append((fpos, 0, False))
                out.append(((lx, hab - 2, lz), 0, False))
        if hp == h - 1:
            out.append(((o[0], cy + 1, o[2]), 0, False))
    return out


def _cherry(t, h, o):
    tp, rnd = t.c.tp, t.rnd
    t.below_trunk((o[0], o[1] - 1, o[2]))
    bso = unwrap(tp["branch_start_offset_from_top"])
    a, b = int(bso["min_inclusive"]), int(bso["max_inclusive"])
    first = max(0, h - 1 + rnd.next_int(b - a + 1) + a)
    second = max(0, h - 1 + rnd.next_int(b - 1 - a + 1) + a)
    if second >= first:
        second += 1
    bc = int_provider(tp["branch_count"])(rnd)
    mid = bc == 3
    both = bc >= 2
    th = h if mid else (max(first, second) + 1 if both else first + 1)
    for y in range(th):
        t.place_log((o[0], o[1] + y, o[2]))
    out = []
    if mid:
        out.append(((o[0], o[1] + th, o[2]), 0, False))
    d = rand_dir(rnd)
    hl = int_provider(tp["branch_horizontal_length"])
    eo = int_provider(tp["branch_end_offset_from_top"])

    def branch(bd, off, cont):
        lp = (o[0], o[1] + off, o[2])
        endo = h - 1 + eo(rnd)
        away = cont or endo < off
        dist = hl(rnd) + (1 if away else 0)
        end = add(o, bd, dist)
        end = (end[0], end[1] + endo, end[2])
        for _ in range(2 if away else 1):
            lp = add(lp, bd)
            t.place_log(lp, AXIS[bd])
        vd = UP if end[1] > lp[1] else DOWN
        while True:
            dist = abs(end[0] - lp[0]) + abs(end[1] - lp[1]) + abs(end[2] - lp[2])
            if dist == 0:
                break
            ch = f32(abs(end[1] - lp[1]) / f32(dist))
            gv = rnd.next_float() < ch
            lp = add(lp, vd if gv else bd)
            t.place_log(lp, None if gv else AXIS[bd])
        return ((end[0], end[1] + 1, end[2]), 0, False)
    out.append(branch(d, first, first < th - 1))
    if both:
        out.append(branch(OPP[d], second, second < th - 1))
    return out


def _poplar_trunk(t, h, o):
    """(03/12) 26.3 PoplarTrunkPlacer: a straight trunk, 1–4 side logs below the top of the trunk; the 6
    directions are shuffled at every log (Direction.allShuffled), the horizontal ones taken in that order."""
    tp, rnd = t.c.tp, t.rnd
    t.below_trunk((o[0], o[1] - 1, o[2]))
    up_to = h - int_provider(tp["trunk_height_above_branches"])(rnd)
    nb = int_provider(tp["branch_amount"])
    for y in range(h):
        t.place_log((o[0], o[1] + y, o[2]))
        dirs = [d for d in shuffled(range(6), rnd) if d not in (UP, DOWN)]
        if up_to - 1 != y:
            continue
        for i in range(nb(rnd)):
            d = dirs[i]
            t.place_log(add((o[0], o[1] + y, o[2]), d), AXIS[d])
    return [((o[0], o[1] + up_to, o[2]), 0, False)]


def _poplar_corner(dx, dz, r, partial, flip):
    small = (dx > 0 and dz > 0 or dz < 0 and dx < 0) if flip else (dx > 0 and dz < 0 or dz > 0 and dx < 0)
    return r - 1 if small else (r + 1 if partial else r)


def _poplar_row(t, o, r, y, dbl, fh, flip, side_hole):
    off = 1 if dbl else 0
    for dx in range(-r, r + off + 1):
        for dz in range(-r, r + off + 1):
            partial = fh - 1 == y or fh - 2 == y
            corner = _poplar_corner(dx, dz, r, partial, flip)
            ax, az = abs(dx), abs(dz)
            if partial and (ax == r or az == r):
                continue
            extra = 1 if t.rnd.next_float() <= side_hole else 0
            if not ax + az <= r * 2 - (corner + extra):
                continue
            try_leaf(t, (o[0] + dx, o[1] + y, o[2] + dz))


def _poplar_foliage(t, att, fh, lr, off):
    """(03/12) 26.3 PoplarFoliagePlacer: rhombus rows, logs inside the crown where the leaves are."""
    (p, ro, dbl) = att
    fp, rnd = t.c.fp, t.rnd
    side_hole = f32(fp["side_hole_chance"])
    fpos = (p[0], p[1] + off, p[2])
    r = lr + ro - 1
    flip = rnd.next_bool()
    _poplar_row(t, fpos, r - 2, fh - 1, dbl, fh, flip, side_hole)
    _poplar_row(t, fpos, r - 1, fh - 2, dbl, fh, flip, side_hole)
    _poplar_row(t, fpos, r - 1, fh - 3, dbl, fh, flip, side_hole)
    for y in range(fh - 4, 0, -1):
        _poplar_row(t, fpos, r, y, dbl, fh, flip, side_hole)
    # replaceLeavesWithLog
    y = fh - 4
    o2 = 1 if dbl else 0
    for dx in range(-r, r + o2 + 1):
        for dz in range(-r, r + o2 + 1):
            ax, az = abs(dx), abs(dz)
            corner = _poplar_corner(dx, dz, r, fh - 1 == y or fh - 2 == y, flip)
            if not ax + az <= r * 2 - (corner + 2) or ((az != 0 or r - ax < 4) and (ax != 0 or r - az < 4)):
                continue
            q = (fpos[0] + dx, fpos[1] + y, fpos[2] + dz)
            if t.lv.get(*q) == t.c.leaf.get(t.lv, rnd, *q):
                t.set_leaf(q, P.with_prop(t.c.trunk.get(t.lv, rnd, *q), "axis", "x" if az == 0 else "z"))
    _poplar_row(t, fpos, r - 1, 0, dbl, fh, flip, side_hole)
    _poplar_row(t, fpos, min(max(r - 2, 1), 2), -1, dbl, fh, flip, side_hole)


def _shelf_ok(t, q):
    """isBlockReplaceableWithShelfMushroom: replaceable, no water there nor on a side."""
    lv = t.lv
    if not P.flags[lv.get(*q)] & F_REPLACEABLE:
        return False
    for d in (None, EAST, WEST, NORTH, SOUTH):
        if P.block[lv.get(*(q if d is None else add(q, d)))] == "minecraft:water":
            return False
    return True


def _shelf_near(t, q):
    return any(P.block[t.lv.get(*add(q, d))] == SHELF for d in HORIZONTAL)


def _shelf_place(t, q, facing):
    age = t.rnd.next_int(2)
    t.set_deco(q, P.state(SHELF, {"age": age, "facing": ("down", "up", "north", "south", "west", "east")[facing]}))


SHELF = "minecraft:shelf_mushroom"


def _shelf_mushrooms(t, d, logs):
    """(03/12) 26.3 ShelfMushroomDecorator."""
    rnd = t.rnd
    if rnd.next_float() >= f32(d["probability"]) or not logs:
        return
    if logs[0][1] == logs[-1][1]:                              # a fallen log
        dirs = (NORTH, SOUTH) if logs[0][0] != logs[-1][0] else (EAST, WEST)
        for lp in logs:
            for f in dirs:
                if rnd.next_float() > 0.25:
                    continue
                q = (lp[0] + STEP[f][0], lp[1], lp[2] + STEP[f][2])
                if not _shelf_ok(t, q) or _shelf_near(t, q) or _shelf_near(t, lp):
                    continue
                _shelf_place(t, q, f)
        return
    first = rand_dir(rnd)
    dirs = (first, CLOCKWISE[first])
    by = logs[0][1]
    for lp in logs:
        if not 1 <= lp[1] - by <= 4:
            continue
        for f in dirs:
            if rnd.next_float() > 0.25:
                continue
            q = (lp[0] + STEP[f][0], lp[1], lp[2] + STEP[f][2])
            if not _shelf_ok(t, q) or P.block[t.lv.get(q[0], q[1] - 1, q[2])] == SHELF:
                continue
            _shelf_place(t, q, f)
            break


# ── roots (mangrove) ─────────────────────────────────────────────────────────
def _can_root(t, p):
    return t.valid_pos(p) or P.block[t.lv.get(*p)] in t.c.m_through


def _root_state(t, p, s):
    if P.has_prop(s, "waterlogged"):
        return P.with_prop(s, "waterlogged", "true" if P.fluid[t.lv.get(*p)] == 1 else "false")
    return s


def place_roots(t, o, to):
    c, rnd = t.c, t.rnd
    p = o
    while p[1] < to[1]:
        if not _can_root(t, p):
            return False
        p = (p[0], p[1] + 1, p[2])
    rp = [(to[0], to[1] - 1, to[2])]
    for d in HORIZONTAL:
        q = add(to, d)
        lst = []
        if not _sim_roots(t, q, d, to, lst, 0):
            return False
        rp += lst
        rp.append(add(to, d))
    for q in rp:
        if P.block[t.lv.get(*q)] in c.m_muddy_in and c.m_muddy is not None:
            t.set_root(q, _root_state(t, q, c.m_muddy.get(t.lv, rnd, *q)))
        else:
            if not _can_root(t, q):
                continue
            t.set_root(q, _root_state(t, q, c.r_prov.get(t.lv, rnd, *q)))
            if c.r_above is not None:
                prov, ch = c.r_above
                ab = (q[0], q[1] + 1, q[2])
                if rnd.next_float() < ch and t.lv.is_air(*ab):
                    t.set_root(ab, _root_state(t, ab, prov.get(t.lv, rnd, *ab)))
    return True


def _sim_roots(t, p, d, o, lst, layer):
    c, rnd = t.c, t.rnd
    if layer == c.m_len or len(lst) > c.m_len:
        return False
    below = (p[0], p[1] - 1, p[2])
    nxt = add(p, d)
    w = abs(p[0] - o[0]) + abs(p[1] - o[1]) + abs(p[2] - o[2])
    if c.m_width - 3 < w <= c.m_width:
        cand = [below, (nxt[0], nxt[1] - 1, nxt[2])] if rnd.next_float() < c.m_skew else [below]
    elif w > c.m_width:
        cand = [below]
    elif rnd.next_float() < c.m_skew:
        cand = [below]
    else:
        cand = [nxt] if rnd.next_bool() else [below]
    for q in cand:
        if not _can_root(t, q):
            continue
        lst.append(q)
        if not _sim_roots(t, q, d, o, lst, layer + 1):
            return False
    return True


# ── decorators ───────────────────────────────────────────────────────────────
VINE = "minecraft:vine"


def _vine(t, p, side):
    t.set_deco(p, P.state(VINE, {side: "true"}))


def run_decorators(t, logs, leaves, roots):
    ctx, lv, rnd = t.ctx, t.lv, t.rnd
    for d in t.c.decorators:
        k = tname(d)
        if k == "minecraft:trunk_vine":
            for p in logs:
                for dd, side in ((WEST, "east"), (EAST, "west"), (NORTH, "south"), (SOUTH, "north")):
                    q = add(p, dd)
                    if rnd.next_int(3) > 0 and lv.is_air(*q):
                        _vine(t, q, side)
        elif k == "minecraft:leave_vine":
            # (27/11) 1.18.2: no probability, LeaveVineDecorator draws nextInt(4) == 0 (nextFloat() < p since 1.19)
            pr = f32(d["probability"]) if "probability" in d else None
            for p in leaves:
                for dd, side in ((WEST, "east"), (EAST, "west"), (NORTH, "south"), (SOUTH, "north")):
                    q = add(p, dd)
                    if (rnd.next_float() < pr if pr is not None else rnd.next_int(4) == 0) and lv.is_air(*q):
                        _vine(t, q, side)
                        q = (q[0], q[1] - 1, q[2])
                        n = 4
                        while lv.is_air(*q) and n > 0:
                            _vine(t, q, side)
                            q = (q[0], q[1] - 1, q[2])
                            n -= 1
        elif k == "minecraft:cocoa":
            if rnd.next_float() >= f32(d["probability"]) or not logs:
                continue
            ty = logs[0][1]
            for p in logs:
                if p[1] - ty > 2:
                    continue
                for dd in HORIZONTAL:
                    if not rnd.next_float() <= 0.25:
                        continue
                    q = add(p, OPP[dd])
                    if lv.is_air(*q):
                        age = rnd.next_int(3)
                        t.set_deco(q, P.state("minecraft:cocoa", {"age": age, "facing": ("north", "east", "south", "west")[HORIZONTAL.index(dd)]}))
        elif k == "minecraft:beehive":
            if not logs:
                continue
            if rnd.next_float() >= f32(d["probability"]):
                continue
            if leaves:
                hy = max(leaves[0][1] - 1, logs[0][1] + 1)
            else:
                hy = min(logs[0][1] + 1 + rnd.next_int(3), logs[-1][1])
            spawn = (NORTH, EAST, WEST)           # horizontal minus south's opposite (north)… see game: != NORTH
            spawn = tuple(x for x in HORIZONTAL if x != NORTH)
            cand = [add(p, s) for p in logs if p[1] == hy for s in spawn]
            if not cand:
                continue
            cand = shuffled(cand, rnd)
            for q in cand:
                if lv.is_air(*q) and lv.is_air(*add(q, SOUTH)):
                    t.set_deco(q, P.state("minecraft:bee_nest", {"facing": "south"}))
                    nb = 2 + rnd.next_int(2)
                    for _ in range(nb):
                        rnd.next_int(599)
                    break
        elif k == "minecraft:alter_ground":
            prov = _c(ctx, d, "ag", lambda: StateProvider(d["provider"], ctx))
            base = _lowest(logs, roots)
            if not base:
                continue
            my = base[0][1]
            for p in [q for q in base if q[1] == my]:
                for c in ((-1, -1), (2, -1), (-1, 2), (2, 2)):
                    _circle(t, prov, (p[0] + c[0], p[1], p[2] + c[1]))
                for _ in range(5):
                    pl = rnd.next_int(64)
                    xx, zz = pl % 8, pl // 8
                    if xx in (0, 7) or zz in (0, 7):
                        _circle(t, prov, (p[0] - 3 + xx, p[1], p[2] - 3 + zz))
        elif k == "minecraft:attached_to_leaves":
            pr = f32(d["probability"])
            exz, ey = int(d["exclusion_radius_xz"]), int(d["exclusion_radius_y"])
            prov = _c(ctx, d, "atl", lambda: StateProvider(d["block_provider"], ctx))
            need = int(d["required_empty_blocks"])
            dirs = [("down", "up", "north", "south", "west", "east").index(x) for x in d["directions"]]
            black = set()
            for p in shuffled(leaves, rnd):
                dd = pick(dirs, rnd)
                q = add(p, dd)
                if q in black or not rnd.next_float() < pr:
                    continue
                if not all(lv.is_air(*add(p, dd, i)) for i in range(1, need + 1)):
                    continue
                for xx in range(q[0] - exz, q[0] + exz + 1):
                    for yy in range(q[1] - ey, q[1] + ey + 1):
                        for zz in range(q[2] - exz, q[2] + exz + 1):
                            black.add((xx, yy, zz))
                t.set_deco(q, prov.get(lv, rnd, *q))
        elif k == "minecraft:attached_to_logs":
            pr = f32(d["probability"])
            prov = _c(ctx, d, "atlg", lambda: StateProvider(d["block_provider"], ctx))
            dirs = [("down", "up", "north", "south", "west", "east").index(x) for x in d["directions"]]
            for p in shuffled(logs, rnd):
                dd = pick(dirs, rnd)
                q = add(p, dd)
                if rnd.next_float() <= pr and lv.is_air(*q):
                    t.set_deco(q, prov.get(lv, rnd, *q))
        elif k == "minecraft:place_on_ground":
            base = _lowest(logs, roots)
            if not base:
                continue
            o = base[0]
            my = o[1]
            xs = [q[0] for q in base if q[1] == my] + [o[0]]
            zs = [q[2] for q in base if q[1] == my] + [o[2]]
            r, hh = int(d.get("radius", 2)), int(d.get("height", 1))
            prov = _c(ctx, d, "pog", lambda: StateProvider(d["block_state_provider"], ctx))
            for _ in range(int(d.get("tries", 128))):
                px = rnd.next_int_between(min(xs) - r, max(xs) + r)
                py = rnd.next_int_between(my - hh, my + hh)
                pz = rnd.next_int_between(min(zs) - r, max(zs) + r)
                ab = (px, py + 1, pz)
                sa = lv.get(*ab)
                # (28/11) the heightmap test: not in 1.21.5 (bytecode), in 1.21.11 (1.21.6 assumed)
                if (P.flags[sa] & F_AIR or P.block[sa] == VINE) and P.flags[lv.get(px, py, pz)] & F_SOLID_RENDER \
                        and (ctx.w.mc < 30 or lv.height(HM_MBNL, px, pz) <= ab[1]):
                    t.set_deco(ab, prov.get(lv, rnd, *ab))
        elif k == "minecraft:pale_moss":
            lp, tp_, gp = f32(d["leaves_probability"]), f32(d["trunk_probability"]), f32(d["ground_probability"])
            sl = shuffled(logs, rnd)
            if not sl:
                continue
            o = min(sl, key=lambda q: q[1])
            if rnd.next_float() < gp:
                ctx.place_configured(lv, rnd, "minecraft:pale_moss_patch", (o[0], o[1] + 1, o[2]))
            for p in logs:
                if rnd.next_float() < tp_ and lv.is_air(p[0], p[1] - 1, p[2]):
                    _moss(t, (p[0], p[1] - 1, p[2]))
            for p in leaves:
                if rnd.next_float() < lp and lv.is_air(p[0], p[1] - 1, p[2]):
                    _moss(t, (p[0], p[1] - 1, p[2]))
        elif k == "minecraft:creaking_heart":
            if not logs or rnd.next_float() >= f32(d["probability"]):
                continue
            for p in shuffled(logs, rnd):
                if all(P.block[lv.get(*add(p, dd))] in t.c.logs for dd in range(6)):
                    t.set_deco(p, P.state("minecraft:creaking_heart", {"creaking_heart_state": "dormant", "natural": "true"}))
                    break
        elif k == "minecraft:shelf_mushroom":                    # (03/12) 26.3
            _shelf_mushrooms(t, d, logs)
        else:
            ctx.missing.add("decorator:" + k)


def _moss(t, p):
    while t.lv.is_air(p[0], p[1] - 1, p[2]) and not t.rnd.next_float() < 0.5:
        t.set_deco(p, P.state("minecraft:pale_hanging_moss", {"tip": "false"}))
        p = (p[0], p[1] - 1, p[2])
    t.set_deco(p, P.state("minecraft:pale_hanging_moss", {"tip": "true"}))


def _lowest(logs, roots):
    if not roots:
        return list(logs)
    if logs and roots[0][1] == logs[0][1]:
        return list(logs) + list(roots)
    return list(roots)


def _circle(t, prov, p):
    old = t.ctx.w.mc <= 32        # (28/11) ≤ 1.21.11: Feature.isGrassOrDirt, then provider.getState(the point q)
    if old:
        dirt = t.ctx.cache.get("ag_dirt")
        if dirt is None:
            dirt = t.ctx.cache["ag_dirt"] = set(t.ctx.tags.get("minecraft:dirt", ())) | {"minecraft:dirt"}
    for xx in range(-2, 3):
        for zz in range(-2, 3):
            if abs(xx) == 2 and abs(zz) == 2:
                continue
            q = (p[0] + xx, p[1], p[2] + zz)
            for dy in range(2, -4, -1):
                c = (q[0], q[1] + dy, q[2])
                if old:
                    s = prov.get(t.lv, t.rnd, *q) if P.block[t.lv.get(*c)] in dirt else None
                else:
                    s = prov.optional(t.lv, t.rnd, *c)
                if s is not None:
                    t.set_deco(c, s)
                    break
                if not t.lv.is_air(*c) and dy < 0:
                    break


def _optional_alter(prov):
    return prov


# ── updateLeaves + StructureTemplate.updateShapeAtEdge (27/11) ───────────────
_DIR6 = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))   # down up north south west east
_HFACE = ((2, "north", (0, 0, -1)), (3, "south", (0, 0, 1)), (4, "west", (-1, 0, 0)), (5, "east", (1, 0, 0)))
_DOUBLE = frozenset(("minecraft:tall_grass", "minecraft:large_fern", "minecraft:sunflower", "minecraft:lilac",
                     "minecraft:rose_bush", "minecraft:peony", "minecraft:pitcher_plant", "minecraft:tall_seagrass",
                     "minecraft:small_dripleaf", "minecraft:tall_dry_grass"))
_TICKED = frozenset(("minecraft:kelp", "minecraft:kelp_plant", "minecraft:sugar_cane", "minecraft:cactus",
                     "minecraft:bamboo", "minecraft:bamboo_sapling", "minecraft:pumpkin", "minecraft:melon"))
_KIND = {}


def _kind(ctx, s):
    """The shape-update behaviour of a state: 'vine', 'double' (DoublePlantBlock), 'veg' (breaks when it can't
    survive: VegetationBlock, snow, seagrass, lily pad, carpets…), or None (no block change)."""
    k = _KIND.get(s)
    if k is None:
        n = P.block[s]
        if n == VINE:
            k = "vine"
        elif n in _DOUBLE and P.has_prop(s, "half"):
            k = "double"
        elif n in _TICKED or P.flags[s] & F_AIR:
            k = ""
        else:
            k = "veg" if _is_plant(ctx, n) else ""
        _KIND[s] = k
    return k or None


_PLANT = {}


def _is_plant(ctx, n):
    """Has a survival rule in deco.Decorator (else: no plant, it never breaks)."""
    v = _PLANT.get(n)
    if v is None:
        miss = set(ctx.missing)
        ctx._survival_rule(n)
        v = _PLANT[n] = not (ctx.missing - miss)
        ctx.missing.intersection_update(miss | {m for m in ctx.missing if not m.startswith("survive:")})
    return v


def _attach_ok(s, face):
    """MultifaceBlock.canAttachTo (the neighbour's support or collision face toward the vine is full); the same
    test as the C VM (world3d_native.c ed_attach)."""
    from blocks3d import F_FULL
    from deco_core import sturdy
    return sturdy(s, face) or bool(P.flags[s] & F_FULL)


def _vine_update(lv, s, p, d):
    """VineBlock.updateShape (from direction d): its faces re-checked; no face left → air."""
    if d == 0:                                        # DOWN
        return s
    x, y, z = p
    above = lv.get(x, y + 1, z)
    props = dict(P.props[s])
    if props.get("up") == "true":
        props["up"] = "true" if _attach_ok(above, 0) else "false"
    for face, nm, o in _HFACE:
        if props.get(nm) != "true":
            continue
        ok = _attach_ok(lv.get(x + o[0], y, z + o[2]), face ^ 1)
        if not ok:
            ok = P.block[above] == VINE and P.props[above].get(nm) == "true"
        props[nm] = "true" if ok else "false"
    if not any(props.get(k) == "true" for k in ("up", "north", "south", "west", "east")):
        return P.state("minecraft:air")
    return P.state(VINE, props)


def _shape_update(ctx, lv, s, p, d, nb):
    """state.updateShape(direction to the neighbour d, the neighbour's state nb) → the new state."""
    k = _kind(ctx, s)
    if k is None:
        return s
    if k == "vine":
        return _vine_update(lv, s, p, d)
    x, y, z = p
    if k == "double":
        half = P.props[s].get("half")
        if d not in (0, 1) or (half == "lower") != (d == 1) or (P.block[nb] == P.block[s]
                                                             and P.props[nb].get("half") != half):
            if not ctx.survives(lv, s, x, y, z):
                return P.state("minecraft:air")
            return s
        return P.state("minecraft:air")
    return s if ctx.survives(lv, s, x, y, z) else P.state("minecraft:air")


def _leaf_distance(s):
    """A leaves state's distance (None: no leaves)."""
    v = P.props[s].get("distance")
    return int(v) if v is not None and P.has_prop(s, "persistent") else None


def _distance_at(s, logs):
    if P.block[s] in logs:
        return 0
    return _leaf_distance(s)


def faces_in_order(shape, b):
    """DiscreteVoxelShape.forAllFaces: [(direction, voxel)] — the Z faces (x, y rows; north entering, south
    leaving), then the Y faces (z, x rows), then the X faces (y, z rows)."""
    x0, y0, z0, x1, y1, z1 = b
    out = []
    for x in range(x0, x1 + 1):                     # AxisCycle.NONE: scan z
        for y in range(y0, y1 + 1):
            prev = False
            for z in range(z0, z1 + 2):
                cur = z <= z1 and (x, y, z) in shape
                if not prev and cur:
                    out.append((2, (x, y, z)))
                if prev and not cur:
                    out.append((3, (x, y, z - 1)))
                prev = cur
    for z in range(z0, z1 + 1):                     # FORWARD: scan y
        for x in range(x0, x1 + 1):
            prev = False
            for y in range(y0, y1 + 2):
                cur = y <= y1 and (x, y, z) in shape
                if not prev and cur:
                    out.append((0, (x, y, z)))
                if prev and not cur:
                    out.append((1, (x, y - 1, z)))
                prev = cur
    for y in range(y0, y1 + 1):                     # BACKWARD: scan x
        for z in range(z0, z1 + 1):
            prev = False
            for x in range(x0, x1 + 2):
                cur = x <= x1 and (x, y, z) in shape
                if not prev and cur:
                    out.append((4, (x, y, z)))
                if prev and not cur:
                    out.append((5, (x - 1, y, z)))
                prev = cur
    return out


def update_leaves_and_edges(t):
    """TreeFeature.place's end: updateLeaves (the tree's logs → leaves within distance 7, inside its box, their
    distances) then updateShapeAtEdge(level, 3, shape): every block on the shape's surface and its outside
    neighbour get updateShape (vines without support vanish, a double plant missing a half breaks…)."""
    lv, ctx = t.lv, t.ctx
    allp = list(t.roots) + list(t.trunks) + list(t.foliage) + list(t.decos)
    if not allp:
        return False
    x0 = min(p[0] for p in allp); y0 = min(p[1] for p in allp); z0 = min(p[2] for p in allp)
    x1 = max(p[0] for p in allp); y1 = max(p[1] for p in allp); z1 = max(p[2] for p in allp)

    def inb(q):
        return x0 <= q[0] <= x1 and y0 <= q[1] <= y1 and z0 <= q[2] <= z1
    shape = set(q for q in list(t.decos) + list(t.roots) if inb(q))
    logs = t.c.logs
    if ctx.w.mc >= 36:
        # (22/12) 26.4: from the tree's own logs only, through leaves that were farther (or as far); then all its
        # leaves belong to the shape, whatever their distance
        shape |= set(t.trunks)
        level = list(t.trunks)
        for nd in range(1, 7):
            nxt = []
            for q in level:
                for o in _DIR6:
                    nq = (q[0] + o[0], q[1] + o[1], q[2] + o[2])
                    if not inb(nq) or nq in shape:
                        continue
                    s = lv.get(*nq)
                    if _distance_at(s, logs) is None or _distance_at(s, logs) < nd:
                        continue
                    ns = P.with_prop(s, "distance", str(nd))
                    if ns != s:
                        lv.set(*nq, ns)
                    shape.add(nq)
                    nxt.append(nq)
            level = nxt
        shape |= set(t.foliage)
        return _shape_edges(ctx, lv, shape, (x0, y0, z0, x1, y1, z1))
    check = [[] for _ in range(7)]
    seen = [set() for _ in range(7)]
    for q in java_hashset_order(list(t.trunks)):
        check[0].append(q)
        seen[0].add(q)
    sd = 0
    while True:
        while sd < 7 and not check[sd]:
            sd += 1
        if sd >= 7:
            break
        q = check[sd].pop(0)
        seen[sd].discard(q)
        if not inb(q):
            continue
        if sd != 0:
            s = lv.get(*q)
            if _leaf_distance(s) is not None:
                ns = P.with_prop(s, "distance", str(sd))
                if ns != s:
                    lv.set(*q, ns)
        shape.add(q)
        for o in _DIR6:
            nq = (q[0] + o[0], q[1] + o[1], q[2] + o[2])
            if not inb(nq) or nq in shape:
                continue
            od = _distance_at(lv.get(*nq), logs)
            if od is None:
                continue
            nd = min(od, sd + 1)
            if nd < 7:
                if nq not in seen[nd]:
                    check[nd].append(nq)
                    seen[nd].add(nq)
                sd = min(sd, nd)
    return _shape_edges(ctx, lv, shape, (x0, y0, z0, x1, y1, z1))


def _shape_edges(ctx, lv, shape, box):
    for d, q in faces_in_order(shape, box):
        o = _DIR6[d]
        nq = (q[0] + o[0], q[1] + o[1], q[2] + o[2])
        s = lv.get(*q)
        nb = lv.get(*nq)
        ns = _shape_update(ctx, lv, s, q, d, nb)
        if ns != s:
            lv.set(*q, ns)
        nn = _shape_update(ctx, lv, nb, nq, d ^ 1, ns)
        if nn != nb:
            lv.set(*nq, nn)
    return True


# ── the feature ──────────────────────────────────────────────────────────────
@feature("tree")
def tree(ctx, lv, rnd, pos, cfg):
    t = Tree(ctx, lv, rnd, cfg)
    c = t.c
    h = c.base + rnd.next_int(c.ra + 1) + rnd.next_int(c.rb + 1)
    fh = foliage_height(t, h)
    trunk_h = h - fh
    lr = foliage_radius(t, trunk_h)
    to = pos
    if c.root is not None:
        to = (pos[0], pos[1] + c.r_offy(rnd), pos[2])
    mn = min(pos[1], to[1])
    mx = max(pos[1], to[1]) + h + 1
    if mn < MIN_Y + 1 or mx > MAX_Y:
        return False
    clipped = h
    for y in range(h + 2):
        r = c.size_at(h, y)
        stop = False
        for xx in range(-r, r + 1):
            for zz in range(-r, r + 1):
                p = (to[0] + xx, to[1] + y, to[2] + zz)
                if t.is_free(p) and (c.ignore_vines or P.block[lv.get(*p)] != VINE):
                    continue
                clipped = y - 2
                stop = True
                break
            if stop:
                break
        if stop:
            break
    if clipped < h and (c.min_clipped is None or clipped < c.min_clipped):
        return False
    if c.root is not None and not place_roots(t, pos, to):
        return False
    atts = place_trunk(t, clipped, to)
    for a in atts:
        create_foliage(t, clipped, a, fh, lr)
    if not t.trunks and not t.foliage:
        return False
    if c.decorators:
        def order(d):
            lst = java_hashset_order(list(d))
            return sorted(lst, key=lambda q: q[1])          # stable: HashSet order kept within a y
        run_decorators(t, order(t.trunks), order(t.foliage), order(t.roots))
    return update_leaves_and_edges(t)
