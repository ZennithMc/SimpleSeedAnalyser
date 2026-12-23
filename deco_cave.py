"""deco_cave.py — (27/11) the underground features of the overworld, transcribed from the game's code (26.2):
sculk patches (SculkSpreader, sculk veins), multiface growth (glow lichen), and the others added below.
Registered in deco_features.FEATURES (imported at its end).
"""
import math

import numpy as np

from blocks3d import PALETTE as P, F_AIR, F_FULL, F_REPLACEABLE, F_SOLID, F_SOLID_RENDER
from deco_core import MIN_Y as MIN_Y_
from deco_core import DIRS, DOWN, UP, NORTH, SOUTH, WEST, EAST, DIR_NAMES, f32, shuffled, int_provider
from deco_features import feature, _c

AXIS = (1, 1, 2, 2, 0, 0)                      # y, y, z, z, x, x
HORIZONTAL = (NORTH, EAST, SOUTH, WEST)         # Direction.Plane.HORIZONTAL
ALL = (DOWN, UP, NORTH, SOUTH, WEST, EAST)      # Direction.values()


def opp(d):
    return d ^ 1


def rel(p, d):
    o = DIRS[d]
    return (p[0] + o[0], p[1] + o[1], p[2] + o[2])


def bname(s):
    return P.block[s]


def is_air(s):
    return bool(P.flags[s] & F_AIR)


def is_water_src(s):
    return P.fluid[s] == 1 and P.fluid_src[s]


def sturdy(s, face):
    """isFaceSturdy(face) (the game's FULL support), from the dumped masks (blocks3d.sturdy_mask)."""
    from blocks3d import sturdy_mask
    return bool(sturdy_mask(s) >> face & 1)


def full_block(s):
    """isCollisionShapeFullBlock."""
    return bool(P.flags[s] & F_FULL)


def has_face(s, d):
    return _info(s)[6] >> d & 1 == 1


_INFO = {}


def _info(s):
    """(27/11) a state's facts for the multiface spreaders: (block, kind 1 sculk / catalyst / moving piston, 2 fire,
    fluid, air, replaceable, sturdy faces mask, faces mask, fluid source, water source block)."""
    v = _INFO.get(s)
    if v is None:
        from blocks3d import sturdy_mask
        n = P.block[s]
        kind = 1 if n in ("minecraft:sculk", "minecraft:sculk_catalyst", "minecraft:moving_piston") else \
            2 if n in ("minecraft:fire", "minecraft:soul_fire") else 0
        pr = P.props[s]
        faces = 0
        for d, nm in enumerate(DIR_NAMES):
            if pr.get(nm) == "true":
                faces |= 1 << d
        v = _INFO[s] = (n, kind, P.fluid[s], bool(P.flags[s] & F_AIR), bool(P.flags[s] & F_REPLACEABLE),
                        sturdy_mask(s), faces, bool(P.fluid_src[s]), n == "minecraft:water" and bool(P.fluid_src[s]))
    return v


def tag(ctx, name):
    return _c(ctx, name, ("tag", name), lambda: frozenset(ctx.tags.get(name, ())))


# ── MultifaceBlock / MultifaceSpreader ───────────────────────────────────────
class Multiface:
    """A multiface block (glow lichen, sculk vein) and its spreader config."""

    def __init__(self, name, sculk=False, types=(0, 1, 2)):
        self.name = name
        self.sculk = sculk                     # SculkVeinSpreaderConfig
        self.types = types                     # SAME_POSITION 0, SAME_PLANE 1, WRAP_AROUND 2
        self.default = P.state(name, {k: "false" for k in DIR_NAMES} | {"waterlogged": "false"})

    def can_attach(self, lv, p, d):
        o = DIRS[d]
        return _info(lv.get(p[0] + o[0], p[1] + o[1], p[2] + o[2]))[5] >> (d ^ 1) & 1 == 1

    def valid_for_placement(self, lv, old, p, d):
        i = _info(old)
        if i[0] == self.name and i[6] >> d & 1:
            return False
        return self.can_attach(lv, p, d)

    def state_for_placement(self, old, lv, p, d):
        if not self.valid_for_placement(lv, old, p, d):
            return None
        if bname(old) == self.name:
            new = old
        elif is_water_src(old):
            new = P.with_prop(self.default, "waterlogged", "true")
        else:
            new = self.default
        return P.with_prop(new, DIR_NAMES[d], "true")

    # SpreadConfig  ((27/11) per-state facts cached: _info)
    def state_can_be_replaced(self, lv, src, p, d, old):
        io = _info(old)
        if self.sculk:
            o = DIRS[d]
            if _info(lv.get(p[0] + o[0], p[1] + o[1], p[2] + o[2]))[1] == 1:
                return False
            if abs(src[0] - p[0]) + abs(src[1] - p[1]) + abs(src[2] - p[2]) == 2:
                o = DIRS[d ^ 1]
                if _info(lv.get(src[0] + o[0], src[1] + o[1], src[2] + o[2]))[5] >> d & 1:
                    return False
            fl = io[2]
            if fl != 0 and fl != 1:
                return False
            if io[1] == 2:
                return False
            if io[4]:
                return True
        return io[3] or io[0] == self.name or io[8]

    def can_spread_into(self, lv, src, sp):
        p, face = sp
        old = lv.get(*p)
        return self.state_can_be_replaced(lv, src, p, face, old) and self.valid_for_placement(lv, old, p, face)

    def other_valid_as_source(self, s):
        return self.sculk and bname(s) != "minecraft:sculk_vein"

    def can_spread_from(self, s, face):
        return self.other_valid_as_source(s) or has_face(s, face)

    def place(self, lv, sp, old):
        p, face = sp
        st = self.state_for_placement(old, lv, p, face)
        if st is None:
            return False
        return lv.set(*p, st)

    # MultifaceSpreader
    def _spread_pos(self, t, p, sdir, fface):
        if t == 0:
            return (p, sdir)
        if t == 1:
            return (rel(p, sdir), fface)
        return (rel(rel(p, sdir), fface), opp(sdir))

    def get_spread(self, s, lv, p, start, sdir):
        if AXIS[sdir] == AXIS[start]:
            return None
        if not (self.other_valid_as_source(s) or (has_face(s, start) and not has_face(s, sdir))):
            return None
        for t in self.types:
            sp = self._spread_pos(t, p, sdir, start)
            if self.can_spread_into(lv, p, sp):
                return sp
        return None

    def spread_face_dir(self, s, lv, p, start, sdir):
        sp = self.get_spread(s, lv, p, start, sdir)
        if sp is None:
            return None
        return sp if self.place(lv, sp, lv.get(*sp[0])) else None

    def spread_all(self, s, lv, p):
        n = 0
        for face in ALL:
            if not self.can_spread_from(s, face):
                continue
            for sdir in ALL:
                if self.spread_face_dir(s, lv, p, face, sdir) is not None:
                    n += 1
        return n

    def spread_face_random(self, s, lv, p, start, rnd):
        for sdir in shuffled(ALL, rnd):
            if self.spread_face_dir(s, lv, p, start, sdir) is not None:
                return True
        return False


_MF = {}


def multiface(name):
    m = _MF.get(name)
    if m is None:
        m = _MF[name] = Multiface(name, sculk=name == "minecraft:sculk_vein")
    return m


_SAME_SPACE = None


def sculk_same_space():
    global _SAME_SPACE
    if _SAME_SPACE is None:
        _SAME_SPACE = Multiface("minecraft:sculk_vein", sculk=True, types=(0,))
    return _SAME_SPACE


# ── multiface_growth (glow lichen, sculk vein) ───────────────────────────────
_GLOW_DONE = {}


def _glow_cfg(cfg):
    v = _GLOW_DONE.get(id(cfg))
    if v is None or v[0] is not cfg:
        v = _GLOW_DONE[id(cfg)] = (cfg, dict(cfg, block="minecraft:glow_lichen"))
    return v[1]


@feature("multiface_growth", "glow_lichen")
def multiface_growth(ctx, lv, rnd, pos, cfg):
    if "block" not in cfg:                       # (27/11) 1.18.2 GlowLichenFeature: the same, glow lichen built in
        cfg = _glow_cfg(cfg)

    def make():
        name = cfg["block"] if ":" in cfg["block"] else "minecraft:" + cfg["block"]
        on = cfg.get("can_be_placed_on", [])
        if isinstance(on, str):
            on = ctx.tags.get(on.lstrip("#"), ()) if on.startswith("#") else [on]
        valid = []
        if cfg.get("can_place_on_ceiling", False):
            valid.append(UP)
        if cfg.get("can_place_on_floor", False):
            valid.append(DOWN)
        if cfg.get("can_place_on_wall", False):
            valid += list(HORIZONTAL)
        return (multiface(name), frozenset(n if ":" in n else "minecraft:" + n for n in on), valid,
                int(cfg.get("search_range", 10)), f32(cfg.get("chance_of_spreading", 0.5)))
    mf, on, valid, rng, chance = _c(ctx, cfg, "mfg", make)

    def air_or_water(s):
        return is_air(s) or bname(s) == "minecraft:water"

    def place_if(p, old, dirs):
        for d in dirs:
            if bname(lv.get(*rel(p, d))) not in on:
                continue
            new = mf.state_for_placement(old, lv, p, d)
            if new is None:
                return False
            lv.set(*p, new)
            if rnd.next_float() < chance:
                mf.spread_face_random(new, lv, p, d, rnd)
            return True
        return False

    old = lv.get(*pos)
    if not air_or_water(old):
        return False
    search = shuffled(valid, rnd)
    if place_if(pos, old, search):
        return True
    for sd in search:
        dirs = shuffled([d for d in valid if d != opp(sd)], rnd)
        for _ in range(rng):
            p = rel(pos, sd)                      # (the game: setWithOffset(origin, dir) — the same block each time)
            s = lv.get(*p)
            if not air_or_water(s) and bname(s) != mf.name:
                break
            if place_if(p, s, dirs):
                return True
    return False


# ── sculk_patch (SculkSpreader, world generation) ────────────────────────────
_NON_CORNER = [(x, y, z) for z in (-1, 0, 1) for y in (-1, 0, 1) for x in (-1, 0, 1)
               if (x == 0 or y == 0 or z == 0) and (x, y, z) != (0, 0, 0)]
SCULK_BEHAVIOUR = ("minecraft:sculk", "minecraft:sculk_vein")


class _Cursor:
    __slots__ = ("pos", "charge", "update_delay", "decay_delay", "facings")

    def __init__(self, pos, charge):
        self.pos, self.charge, self.update_delay, self.decay_delay, self.facings = pos, charge, 0, 1, None


class _Spreader:
    GROWTH_COST, NO_GROWTH_RADIUS, DECAY_RATE, ADDITIONAL_DECAY = 50, 1, 5, 10

    def __init__(self, ctx, lv, origin, rnd):
        self.ctx, self.lv, self.origin, self.rnd = ctx, lv, origin, rnd
        self.v263 = ctx.w.mc >= 35          # (03/12) 26.3: cursors kept within 12 blocks (x, z) of the origin
        self.repl = tag(ctx, "minecraft:sculk_replaceable_world_gen")
        self.repl_any = tag(ctx, "minecraft:sculk_replaceable")
        self.vein = multiface("minecraft:sculk_vein")
        self.cursors = []
        self.sculk = P.state("minecraft:sculk")
        self.sensor = P.state("minecraft:sculk_sensor")
        self.shrieker = P.state("minecraft:sculk_shrieker", {"can_summon": "true"})

    def add_cursors(self, pos, charge):
        while charge > 0:
            c = min(charge, 1000)
            if len(self.cursors) < 32:
                self.cursors.append(_Cursor(pos, c))
            charge -= c

    def update_cursors(self, spread_veins):
        if not self.cursors:
            return
        keep = []
        o = self.origin
        for c in self.cursors:
            if max(abs(c.pos[0] - o[0]), abs(c.pos[1] - o[1]), abs(c.pos[2] - o[2])) > 1024:
                continue
            self._update(c, spread_veins)
            if c.charge <= 0:
                continue
            keep.append(c)
        self.cursors = keep

    # behaviours: "sculk", "vein" or None (DEFAULT)
    @staticmethod
    def _beh(s):
        n = bname(s)
        return "sculk" if n == "minecraft:sculk" else "vein" if n == "minecraft:sculk_vein" else None

    def _update(self, c, spread_veins):
        lv = self.lv
        if c.charge <= 0:
            return
        if c.update_delay > 0:
            c.update_delay -= 1
            return
        st = lv.get(*c.pos)
        b = self._beh(st)
        if spread_veins and self._spread_vein(b, c.pos, st, c.facings):
            if b != "sculk":                                   # canChangeBlockStateOnSpread
                st = lv.get(*c.pos)
                b = self._beh(st)
        c.charge = self._use_charge(b, c, spread_veins)
        if c.charge <= 0:
            self._discharged(b, st, c.pos)
            return
        t = self._movement_pos(c.pos)
        if t is not None:
            self._discharged(b, st, c.pos)
            c.pos = t
            if not self.v263:
                dx, dz = t[0] - self.origin[0], t[2] - self.origin[2]
                if not (dx * dx + dz * dz < 225.0):
                    c.charge = 0
                    return
            st = lv.get(*t)
        elif self.v263:                     # (03/12) 26.3: nowhere to go at generation: the cursor ends here
            self._discharged(b, st, c.pos)
            c.charge = 0
            return
        if bname(st) in SCULK_BEHAVIOUR:
            c.facings = frozenset(d for d in ALL if has_face(st, d))
        c.decay_delay = max(c.decay_delay - 1, 0) if b is None else 1
        c.update_delay = 1

    def _spread_vein(self, b, p, st, facings):
        lv = self.lv
        if b is None:
            if facings is None:
                return sculk_same_space().spread_all(lv.get(*p), lv, p) > 0
            if facings:
                if is_air(st) or P.fluid[st] == 1:
                    return self._regrow(p, st, facings)
                return False
        return self.vein.spread_all(st, lv, p) > 0

    def _regrow(self, p, existing, faces):
        lv = self.lv
        new = self.vein.default
        any_ = False
        for d in ALL:
            if d not in faces:
                continue
            if not self.vein.can_attach(lv, p, d):
                continue
            new = P.with_prop(new, DIR_NAMES[d], "true")
            any_ = True
        if not any_:
            return False
        if P.fluid[existing] != 0:
            new = P.with_prop(new, "waterlogged", "true")
        lv.set(*p, new)
        return True

    def _use_charge(self, b, c, spread_veins):
        rnd = self.rnd
        if b is None:
            return c.charge if c.decay_delay > 0 else 0
        if b == "vein":
            if spread_veins and self._place_sculk(c.pos):
                return c.charge - 1
            return math.floor(f32(f32(c.charge) * f32(0.5))) if rnd.next_int(self.DECAY_RATE) == 0 else c.charge
        # sculk block
        charge = c.charge
        if charge == 0 or rnd.next_int(self.DECAY_RATE) != 0:
            return charge
        p, o = c.pos, self.origin
        d2 = (p[0] - o[0]) ** 2 + (p[1] - o[1]) ** 2 + (p[2] - o[2]) ** 2
        close = d2 < float(self.NO_GROWTH_RADIUS) ** 2
        if close or not self._can_place_growth(p):
            if rnd.next_int(self.ADDITIONAL_DECAY) != 0:
                return charge
            return charge - (1 if close else self._decay_penalty(d2, charge))
        if rnd.next_int(self.GROWTH_COST) < charge:
            gp = (p[0], p[1] + 1, p[2])
            g = P.with_prop(self.shrieker, "can_summon", "true") if rnd.next_int(11) == 0 else self.sensor
            if P.has_prop(g, "waterlogged") and P.fluid[self.lv.get(*gp)] != 0:
                g = P.with_prop(g, "waterlogged", "true")
            self.lv.set(*gp, g)
        return max(0, charge - self.GROWTH_COST)

    def _decay_penalty(self, d2, charge):
        r = self.NO_GROWTH_RADIUS
        outer = f32(f32(f32(math.sqrt(d2)) - f32(r)) * f32(f32(math.sqrt(d2)) - f32(r)))
        max_reach = (24 - r) * (24 - r)
        fac = min(f32(1.0), f32(outer / f32(max_reach)))
        return max(1, int(f32(f32(f32(charge) * fac) * f32(0.5))))

    def _can_place_growth(self, p):
        lv = self.lv
        above = lv.get(p[0], p[1] + 1, p[2])
        if not (is_air(above) or (bname(above) == "minecraft:water" and P.fluid[above] == 1)):
            return False
        n = 0
        # BlockPos.betweenClosed: x fastest, then y, then z; stops once more than 2 growths seen
        for z in range(p[2] - 4, p[2] + 5):
            for y in range(p[1], p[1] + 3):
                for x in range(p[0] - 4, p[0] + 5):
                    if bname(lv.get(x, y, z)) in ("minecraft:sculk_sensor", "minecraft:sculk_shrieker"):
                        n += 1
                        if n > 2:
                            return False
        return True

    def _discharged(self, b, st, p):
        if b != "vein":
            return
        lv = self.lv
        for d in ALL:
            if has_face(st, d) and bname(lv.get(*rel(p, d))) == "minecraft:sculk":
                st = P.with_prop(st, DIR_NAMES[d], "false")
        if not any(has_face(st, d) for d in ALL):
            st = P.state("minecraft:water") if P.fluid[lv.get(*p)] != 0 else P.state("minecraft:air")
        lv.set(*p, st)

    def _place_sculk(self, p):
        lv = self.lv
        st = lv.get(*p)
        for sup in shuffled(ALL, self.rnd):
            if not has_face(st, sup):
                continue
            sp = rel(p, sup)
            if bname(lv.get(*sp)) not in self.repl:
                continue
            lv.set(*sp, self.sculk)
            self.vein.spread_all(self.sculk, lv, sp)
            skip = opp(sup)
            for d in ALL:
                if d == skip:
                    continue
                vp = rel(sp, d)
                pv = lv.get(*vp)
                if bname(pv) == "minecraft:sculk_vein":
                    self._discharged("vein", pv, vp)
            return True
        return False

    def _has_substrate(self, s, p):
        if bname(s) != "minecraft:sculk_vein":
            return False
        for d in ALL:
            if has_face(s, d) and bname(self.lv.get(*rel(p, d))) in self.repl_any:
                return True
        return False

    def _movement_pos(self, p):
        lv = self.lv
        res = p
        o = self.origin
        for off in shuffled(_NON_CORNER, self.rnd):
            nb = (p[0] + off[0], p[1] + off[1], p[2] + off[2])
            if self.v263 and (o[0] - nb[0]) ** 2 + (o[2] - nb[2]) ** 2 > 144:
                continue
            t = lv.get(*nb)
            if bname(t) not in SCULK_BEHAVIOUR or not self._unobstructed(p, nb):
                continue
            res = nb
            if not self._has_substrate(t, nb):
                continue
            break
        return None if res == p else res

    def _unobstructed(self, a, b):
        dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        if abs(dx) + abs(dy) + abs(dz) == 1:
            return True
        lv = self.lv

        def free(d):
            q = rel(a, d)
            return not sturdy(lv.get(*q), opp(d))
        ddx = WEST if dx < 0 else EAST
        ddy = DOWN if dy < 0 else UP
        ddz = NORTH if dz < 0 else SOUTH
        if dx == 0:
            return free(ddy) or free(ddz)
        if dy == 0:
            return free(ddx) or free(ddz)
        return free(ddx) or free(ddy)


@feature("sculk_patch")
def sculk_patch(ctx, lv, rnd, pos, cfg):
    def make():
        return (int(cfg.get("charge_count", 0)), int(cfg.get("amount_per_charge", 0)),
                int(cfg.get("spread_attempts", 0)), int(cfg.get("growth_rounds", 0)),
                int(cfg.get("spread_rounds", 0)), int_provider(cfg.get("extra_rare_growths", 0)),
                f32(cfg.get("catalyst_chance", 0.0)))
    charges, amount, attempts, growth, spread, extra, catalyst = _c(ctx, cfg, "sculk", make)
    st = lv.get(*pos)
    if bname(st) in SCULK_BEHAVIOUR:
        ok = True
    elif is_air(st) or (bname(st) == "minecraft:water" and P.fluid_src[st]):
        ok = any(full_block(lv.get(*rel(pos, d))) for d in ALL)
    else:
        ok = False
    if not ok:
        return False
    sp = _Spreader(ctx, lv, pos, rnd)
    for rnd_i in range(spread + growth):
        for _ in range(charges):
            sp.add_cursors(pos, amount)
        veins = rnd_i < spread
        for _ in range(attempts):
            sp.update_cursors(veins)
        sp.cursors = []
    below = (pos[0], pos[1] - 1, pos[2])
    if "catalyst_chance" not in cfg:            # (03/12) 26.3: the catalyst is the next feature of a sequence
        return True
    if rnd.next_float() <= catalyst and full_block(lv.get(*below)):
        lv.set(*pos, P.state("minecraft:sculk_catalyst"))
    n = extra(rnd)
    for _ in range(n):
        cxo = rnd.next_int(5) - 2
        czo = rnd.next_int(5) - 2
        c = (pos[0] + cxo, pos[1], pos[2] + czo)
        if not is_air(lv.get(*c)) or not sturdy(lv.get(c[0], c[1] - 1, c[2]), UP):
            continue
        lv.set(*c, P.state("minecraft:sculk_shrieker", {"can_summon": "true"}))
    return True


# ── monster_room (dungeons) ──────────────────────────────────────────────────
def _solid(s):
    return bool(P.flags[s] & F_SOLID)


def _solid_render(s):
    return bool(P.flags[s] & F_SOLID_RENDER)


_FLAGS = [0, None]


def _flags_np():
    """(28/11) the palette's flags as a numpy array (made again when the palette grew)."""
    n = len(P.flags)
    if _FLAGS[0] != n:
        _FLAGS[0], _FLAGS[1] = n, np.asarray(P.flags, np.int64)
    return _FLAGS[1]


def _room_ok(lv, ox, oy, oz, x0, x1, z0, z1):
    """MonsterRoomFeature's test (floor and ceiling solid, 1 – 5 openings at the walls' foot) on the level's
    array at once — the same answer as the block-by-block loop (no random draw in it); None when the box leaves
    the window (the loop then)."""
    i0, i1 = ox + x0 - lv.bx0, ox + x1 - lv.bx0
    k0, k1 = oz + z0 - lv.bz0, oz + z1 - lv.bz0
    y0 = oy - 1 - MIN_Y_
    if i0 < 0 or k0 < 0 or i1 >= lv.W or k1 >= lv.D or y0 < 0 or oy + 4 - MIN_Y_ >= lv.b.shape[0]:
        return None
    box = lv.b[y0:y0 + 6, k0:k1 + 1, i0:i1 + 1]
    fl = _flags_np()
    f = fl[box]
    if not (f[0] & F_SOLID).all() or not (f[5] & F_SOLID).all():
        return False
    air = (f[1] & F_AIR) != 0
    air &= (f[2] & F_AIR) != 0
    edge = np.zeros(air.shape, bool)
    edge[0, :] = edge[-1, :] = True
    edge[:, 0] = edge[:, -1] = True
    holes = int((air & edge).sum())
    return 1 <= holes <= 5


_CW = {NORTH: EAST, EAST: SOUTH, SOUTH: WEST, WEST: NORTH}


def reorient_chest(lv, p, s):
    """StructurePiece.reorient (a chest's facing from its solid neighbours)."""
    solid = None
    for d in HORIZONTAL:
        n = lv.get(*rel(p, d))
        if bname(n) == "minecraft:chest":
            return s
        if not _solid_render(n):
            continue
        if solid is None:
            solid = d
            continue
        solid = None
        break
    if solid is not None:
        return P.with_prop(s, "facing", DIR_NAMES[opp(solid)])
    lock = DIR_NAMES.index(P.props[s].get("facing", "north"))
    q = rel(p, lock)
    if _solid_render(lv.get(*q)):
        lock = opp(lock)
        q = rel(p, lock)
    if _solid_render(lv.get(*q)):
        lock = _CW[lock]
        q = rel(p, lock)
    if _solid_render(lv.get(*q)):
        lock = opp(lock)
    return P.with_prop(s, "facing", DIR_NAMES[lock])


@feature("monster_room")
def monster_room(ctx, lv, rnd, pos, cfg):
    cannot = tag(ctx, "minecraft:features_cannot_replace")

    def safe(p, s):
        if bname(lv.get(*p)) not in cannot:
            lv.set(*p, s)
    ox, oy, oz = pos
    xr = rnd.next_int(2) + 2
    x0, x1 = -xr - 1, xr + 1
    zr = rnd.next_int(2) + 2
    z0, z1 = -zr - 1, zr + 1
    ok = _room_ok(lv, ox, oy, oz, x0, x1, z0, z1)
    if ok is False:
        return False
    holes = 1 if ok else 0
    for dx in (range(x0, x1 + 1) if ok is None else ()):
        for dy in range(-1, 5):
            for dz in range(z0, z1 + 1):
                s = lv.get(ox + dx, oy + dy, oz + dz)
                solid = _solid(s)
                if dy == -1 and not solid:
                    return False
                if dy == 4 and not solid:
                    return False
                if (dx == x0 or dx == x1 or dz == z0 or dz == z1) and dy == 0 and is_air(s) \
                        and is_air(lv.get(ox + dx, oy + 1, oz + dz)):
                    holes += 1
    if holes < 1 or holes > 5:
        return False
    cave_air = P.state("minecraft:cave_air")
    mossy, cobble = P.state("minecraft:mossy_cobblestone"), P.state("minecraft:cobblestone")
    for dx in range(x0, x1 + 1):
        for dy in range(3, -2, -1):
            for dz in range(z0, z1 + 1):
                p = (ox + dx, oy + dy, oz + dz)
                ws = lv.get(*p)
                if dx in (x0, x1) or dy == -1 or dz in (z0, z1) or dy == 4:
                    if p[1] >= -64 and not _solid(lv.get(p[0], p[1] - 1, p[2])):
                        lv.set(*p, cave_air)
                        continue
                    if not _solid(ws) or bname(ws) == "minecraft:chest":
                        continue
                    if dy == -1 and rnd.next_int(4) != 0:
                        safe(p, mossy)
                        continue
                    safe(p, cobble)
                    continue
                if bname(ws) in ("minecraft:chest", "minecraft:spawner"):
                    continue
                safe(p, cave_air)
    chest = P.state("minecraft:chest")
    for _cc in range(2):
        for _i in range(3):
            xc = ox + rnd.next_int(xr * 2 + 1) - xr
            zc = oz + rnd.next_int(zr * 2 + 1) - zr
            p = (xc, oy, zc)
            if not is_air(lv.get(*p)):
                continue
            walls = sum(1 for d in HORIZONTAL if _solid(lv.get(*rel(p, d))))
            if walls != 1:
                continue
            safe(p, reorient_chest(lv, p, chest))
            if bname(lv.get(*p)) == "minecraft:chest":
                rnd.next_long()                       # RandomizableContainer.setBlockEntityLootTable
            break
    safe(pos, P.state("minecraft:spawner"))
    if bname(lv.get(*pos)) == "minecraft:spawner":   # (27/11) spawner.setEntityId(MOBS[random.nextInt(4)], random)
        rnd.next_int(4)
    return True


# ── geode ────────────────────────────────────────────────────────────────────
def java_hash(s):
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return h - (1 << 32) if h >= (1 << 31) else h


class _LegacyNormal:
    """NormalNoise.create(WorldgenRandom(LegacyRandomSource(seed)), first, amps…) (new initialisation over the
    legacy random: positional factories from nextLong, octaves from "octave_N".hashCode())."""

    def __init__(self, seed, first, amps):
        import mcnoise as mn
        from deco_core import LRand
        r = LRand(seed)
        self.perl = []
        for _ in range(2):
            base = r.next_long()
            levels = []
            for k, a in enumerate(amps):
                levels.append(mn.Improved(LRand(java_hash(f"octave_{first + k}") ^ base)) if a != 0.0 else None)
            self.perl.append(levels)
        self.amps = list(amps)
        self.first = first
        nz = [i for i, v in enumerate(amps) if v != 0]
        self.k = 0.16666666666666666 / (0.1 * (1.0 + 1.0 / (nz[-1] - nz[0] + 1)))

    def _perlin(self, levels, x, y, z):
        import mcnoise as mn
        d = 0.0
        e = 2.0 ** self.first
        n = len(self.amps)
        f = 2.0 ** (n - 1) / (2.0 ** n - 1.0)
        for a, lv in zip(self.amps, levels):
            if lv is not None:
                d = d + a * lv.noise(mn._wrap(np.float64(x * e)), mn._wrap(np.float64(y * e)),
                                     mn._wrap(np.float64(z * e))) * f
            e *= 2.0
            f /= 2.0
        return d

    def value(self, x, y, z):
        q = 1.0181268882175227
        return (self._perlin(self.perl[0], x, y, z) + self._perlin(self.perl[1], x * q, y * q, z * q)) * self.k


def _int_max(o):
    """IntProvider.maxInclusive()."""
    from deco_core import unwrap, tname
    if isinstance(o, (int, float)):
        return int(o)
    o = unwrap(o)
    t = tname(o)
    if t == "minecraft:constant":
        return int(o["value"])
    if t in ("minecraft:uniform", "minecraft:biased_to_bottom", "minecraft:clamped"):
        return int(o["max_inclusive"])
    raise NotImplementedError(t)


def _fast_inv_sqrt(x):
    """(28/11) Mth.fastInvSqrt(double) of 1.18 – 1.19.2 (1.19.3+: 1.0 / Math.sqrt)."""
    x = np.asarray(x, np.float64)
    d = 0.5 * x
    i = np.int64(6910469410427058090) - (x.view(np.int64) >> 1)
    y = i.view(np.float64)
    return y * (1.5 - d * y * y)


@feature("geode")
def geode(ctx, lv, rnd, pos, cfg):
    from deco_core import StateProvider, state_of

    def make():
        b, ly, cr = cfg["blocks"], cfg.get("layers", {}), cfg.get("crack", {})
        owd = cfg.get("outer_wall_distance", {"type": "minecraft:uniform", "min_inclusive": 4, "max_inclusive": 5})
        dp = cfg.get("distribution_points", {"type": "minecraft:uniform", "min_inclusive": 3, "max_inclusive": 4})
        po = cfg.get("point_offset", {"type": "minecraft:uniform", "min_inclusive": 1, "max_inclusive": 2})

        def tagset(v):
            if isinstance(v, str) and v.startswith("#"):
                return frozenset(ctx.tags.get(v[1:], ()))
            if isinstance(v, str):
                return frozenset([v])
            return frozenset(v)
        return dict(
            fill=StateProvider(b["filling_provider"], ctx), inner=StateProvider(b["inner_layer_provider"], ctx),
            alt=StateProvider(b["alternate_inner_layer_provider"], ctx),
            middle=StateProvider(b["middle_layer_provider"], ctx), outer=StateProvider(b["outer_layer_provider"], ctx),
            placements=[state_of(s) for s in b["inner_placements"]],
            cannot=tagset(b["cannot_replace"]), invalid=tagset(b["invalid_blocks"]),
            filling=float(ly.get("filling", 1.7)), inner_l=float(ly.get("inner_layer", 2.2)),
            middle_l=float(ly.get("middle_layer", 3.2)), outer_l=float(ly.get("outer_layer", 4.2)),
            crack_chance=float(cr.get("generate_crack_chance", 1.0)), crack_size=float(cr.get("base_crack_size", 2.0)),
            crack_off=int(cr.get("crack_point_offset", 2)),
            pot=float(cfg.get("use_potential_placements_chance", 0.35)),
            alt_chance=float(cfg.get("use_alternate_layer0_chance", 0.0)),
            req_alt=bool(cfg.get("placements_require_layer0_alternate", True)),
            owd=int_provider(owd), owd_max=_int_max(owd), dp=int_provider(dp), po=int_provider(po),
            gmin=int(cfg.get("min_gen_offset", -16)), gmax=int(cfg.get("max_gen_offset", 16)),
            mult=float(cfg.get("noise_multiplier", 0.05)), thr=int(cfg["invalid_blocks_threshold"]))
    c = _c(ctx, cfg, "geode", make)
    noise = ctx.cache.get("geode_noise")
    if noise is None:
        noise = ctx.cache["geode_noise"] = _LegacyNormal(ctx.w.seed, -4, [1.0])
    ox, oy, oz = pos
    n_pts = c["dp"](rnd)
    adj = n_pts / c["owd_max"]
    inner_air = 1.0 / math.sqrt(c["filling"])
    innermost = 1.0 / math.sqrt(c["inner_l"] + adj)
    inner_crust = 1.0 / math.sqrt(c["middle_l"] + adj)
    outer_crust = 1.0 / math.sqrt(c["outer_l"] + adj)
    crack_size = 1.0 / math.sqrt(c["crack_size"] + rnd.next_double() / 2.0 + (adj if n_pts > 3 else 0.0))
    crack = rnd.next_float() < c["crack_chance"]
    bad = 0
    pts = []
    for _ in range(n_pts):
        x = c["owd"](rnd)
        y = c["owd"](rnd)
        z = c["owd"](rnd)
        p = (ox + x, oy + y, oz + z)
        s = lv.get(*p)
        if is_air(s) or bname(s) in c["invalid"]:
            bad += 1
            if bad > c["thr"]:
                return False
        pts.append((p, c["po"](rnd)))
    cpts = []
    if crack:
        k = rnd.next_int(4)
        co = n_pts * 2 + 1
        dx, dz = ((co, 0), (0, co), (co, co), (0, 0))[k]
        cpts = [(ox + dx, oy + 7, oz + dz), (ox + dx, oy + 5, oz + dz), (ox + dx, oy + 1, oz + dz)]
    cannot = c["cannot"]

    def safe(p, s):
        if bname(lv.get(*p)) not in cannot:
            lv.set(*p, s)
    # the noise over the whole box at once (BlockPos.betweenClosed: x fastest, then y, then z)
    g0, g1 = c["gmin"], c["gmax"]
    rng = np.arange(g0, g1 + 1)
    Z, Y, X = np.meshgrid(oz + rng, oy + rng, ox + rng, indexing="ij")
    nv = noise.value(X.astype(np.float64), Y.astype(np.float64), Z.astype(np.float64)) * c["mult"]
    inv = _fast_inv_sqrt if ctx.w.mc <= 23 else (lambda a: 1.0 / np.sqrt(a))     # (28/11) Mth.fastInvSqrt ≤ 1.19.2
    shell = np.zeros(X.shape)
    for (p, off) in pts:
        d2 = (X - p[0]) ** 2 + (Y - p[1]) ** 2 + (Z - p[2]) ** 2
        shell = shell + (inv(d2.astype(np.float64) + float(off)) + nv)
    crk = np.zeros(X.shape)
    for p in cpts:
        d2 = (X - p[0]) ** 2 + (Y - p[1]) ** 2 + (Z - p[2]) ** 2
        crk = crk + (inv(d2.astype(np.float64) + float(c["crack_off"])) + nv)
    air = P.state("minecraft:air")
    potential = []
    n = len(rng)
    idx = np.nonzero(shell.ravel() >= outer_crust)[0]
    for i in idx:
        iz, rem = divmod(int(i), n * n)
        iy, ix = divmod(rem, n)
        p = (ox + g0 + ix, oy + g0 + iy, oz + g0 + iz)
        ds = shell[iz, iy, ix]
        if crack and crk[iz, iy, ix] >= crack_size and ds < inner_air:
            safe(p, air)
            continue
        if ds >= inner_air:
            safe(p, c["fill"].get(lv, rnd, *p))
            continue
        if ds >= innermost:
            alt = rnd.next_float() < c["alt_chance"]
            if alt:
                safe(p, c["alt"].get(lv, rnd, *p))
            else:
                safe(p, c["inner"].get(lv, rnd, *p))
            if (c["req_alt"] and not alt) or not (rnd.next_float() < c["pot"]):
                continue
            potential.append(p)
            continue
        if ds >= inner_crust:
            safe(p, c["middle"].get(lv, rnd, *p))
            continue
        safe(p, c["outer"].get(lv, rnd, *p))
    pl = c["placements"]
    for cp in potential:
        s = pl[rnd.next_int(len(pl))]
        for d in ALL:
            if P.has_prop(s, "facing"):
                s = P.with_prop(s, "facing", DIR_NAMES[d])
            q = rel(cp, d)
            qs = lv.get(*q)
            if P.has_prop(s, "waterlogged"):
                s = P.with_prop(s, "waterlogged", "true" if (P.fluid[qs] != 0 and P.fluid_src[qs]) else "false")
            if not (is_air(qs) or (bname(qs) == "minecraft:water" and P.fluid_src[qs])):
                continue
            safe(q, s)
            break
    return True


# ── speleothems (dripstone: clusters, single pointed, large) ─────────────────
_OLD_SPELEO = {"chance_of_dripstone_column_at_max_distance_from_center": "chance_of_speleothem_at_max_distance_from_center",
               "max_distance_from_edge_affecting_chance_of_dripstone_column":
                   "max_distance_from_edge_affecting_chance_of_speleothem",
               "dripstone_block_layer_thickness": "speleothem_block_layer_thickness",
               "chance_of_taller_dripstone": "chance_of_taller_generation"}


def _speleo_cfg(cfg):
    """(27/11) 1.17 – 26.1 (DripstoneCluster / PointedDripstone / LargeDripstone features): the same code as 26.2's
    speleothems with dripstone_block, pointed_dripstone and #dripstone_replaceable_blocks built in and other key
    names (checked on the 26.1 / 26.2 bytecode) → the 26.2 config."""
    if "base_block" in cfg and "replaceable_blocks" in cfg:
        return cfg
    v = _SPELEO_DONE.get(id(cfg))
    if v is not None and v[0] is cfg:
        return v[1]                    # the same object each time: the configs' caches are keyed by id
    c = {_OLD_SPELEO.get(k, k): v for k, v in cfg.items()}
    c.setdefault("base_block", {"Name": "minecraft:dripstone_block"})
    c.setdefault("pointed_block", {"Name": "minecraft:pointed_dripstone"})
    c.setdefault("replaceable_blocks", "#minecraft:dripstone_replaceable_blocks")
    _SPELEO_DONE[id(cfg)] = (cfg, c)
    return c


_SPELEO_DONE = {}

def _block_of(o):
    from deco_core import state_of
    return bname(state_of(o))


def _tagset(ctx, v):
    if isinstance(v, str) and v.startswith("#"):
        return tag(ctx, v[1:])
    if isinstance(v, str):
        return frozenset([v if ":" in v else "minecraft:" + v])
    return frozenset(x if ":" in x else "minecraft:" + x for x in v)


def _empty_or_water(s):
    return is_air(s) or bname(s) == "minecraft:water"


def _empty_water_lava(s):
    return is_air(s) or bname(s) in ("minecraft:water", "minecraft:lava")


def _is_base(s, base, repl):
    n = bname(s)
    return n == base or n in repl


def _place_base(lv, p, base, repl):
    if bname(lv.get(*p)) in repl:
        lv.set(*p, P.state(base))
        return True
    return False


def _pointed(pointed, d, thick):
    return P.state(pointed, {"vertical_direction": DIR_NAMES[d], "thickness": thick, "waterlogged": "false"})


def _grow_speleothem(lv, start, tip, height, merged, base, pointed, repl, attached=False):
    if not _is_base(lv.get(*rel(start, opp(tip))), base, repl):
        return
    col = []
    if height >= 3:
        col.append("base")
        col += ["middle"] * (height - 3)
    if height >= 2:
        col.append("frustum")
    if height >= 1:
        col.append("tip_merge" if merged else "tip")
    p = start
    for th in col:
        s = _pointed(pointed, tip, th)
        if attached and p is start and P.has_prop(s, "attached"):         # (22/12) 26.4: base_block_transformer
            s = P.with_prop(s, "attached", "true")
        s = P.with_prop(s, "waterlogged", "true" if P.fluid[lv.get(*p)] == 1 else "false")
        lv.set(*p, s)
        p = rel(p, tip)


def _column_scan(lv, p, rng, inside, edge):
    """Column.scan → (floor or None, ceiling or None), or False when the start isn't inside."""
    if not inside(lv.get(*p)):
        return False

    def scan(d):
        y = p[1]
        i = 1
        while i < rng and inside(lv.get(p[0], y, p[2])):
            y += d
            i += 1
        return y if edge(lv.get(p[0], y, p[2])) else None
    ceil = scan(1)
    floor = scan(-1)
    return (floor, ceil)


def cluster_options(cfg, mc):
    """(22/12) 26.4's placement_options → (mode: 0 floor and ceiling, 1 floor only, 2 ceiling only; water allowed;
    attached); mode -1: up to 26.3."""
    if mc < 36:
        return -1, 1, 0
    o = cfg.get("placement_options") or {}
    return ({"floor_only": 1, "ceiling_only": 2}.get(o.get("placement_mode"), 0),
            1 if o.get("allow_water_placement", True) else 0, 1 if o.get("base_block_transformer") == "set_attached" else 0)


@feature("speleothem_cluster", "dripstone_cluster")
def speleothem_cluster(ctx, lv, rnd, pos, cfg):
    cfg = _speleo_cfg(cfg)
    from deco_core import float_provider

    def make():
        return dict(base=_block_of(cfg["base_block"]), pointed=_block_of(cfg["pointed_block"]),
                    repl=_tagset(ctx, cfg["replaceable_blocks"]), rng=int(cfg["floor_to_ceiling_search_range"]),
                    height=int_provider(cfg["height"]), radius=int_provider(cfg["radius"]),
                    hdiff=int(cfg["max_stalagmite_stalactite_height_diff"]), hdev=int(cfg["height_deviation"]),
                    thick=int_provider(cfg["speleothem_block_layer_thickness"]),
                    density=float_provider(cfg["density"]), wetness=float_provider(cfg["wetness"]),
                    chance_max=f32(cfg["chance_of_speleothem_at_max_distance_from_center"]),
                    edge=int(cfg["max_distance_from_edge_affecting_chance_of_speleothem"]),
                    center=int(cfg["max_distance_from_center_affecting_height_bias"]))
    c = _c(ctx, cfg, "spc", make)
    if not _empty_or_water(lv.get(*pos)):
        return False
    height = c["height"](rnd)
    wet = c["wetness"](rnd)
    dens = c["density"](rnd)
    xr = c["radius"](rnd)
    zr = c["radius"](rnd)
    base, pointed, repl = c["base"], c["pointed"], c["repl"]
    base_stone = tag(ctx, "minecraft:base_stone_overworld")
    mode, water, att = cluster_options(cfg, ctx.w.mc)
    fits = _empty_or_water if water else is_air

    def room(p, d, want):
        n = 0
        while n < want and fits(lv.get(*p)):
            n += 1
            p = rel(p, d)
        return n

    def sp_height(dx, dz, maxh):
        if rnd.next_float() > dens:
            return 0
        dist = abs(dx) + abs(dz)
        t = dist / float(c["center"])
        mean = f32(maxh / 2.0 if t < 0.0 else 0.0 if t > 1.0 else (maxh / 2.0) + t * (0.0 - maxh / 2.0))
        v = f32(mean + f32(f32(rnd.next_gaussian()) * f32(c["hdev"])))
        v = min(max(v, f32(0.0)), f32(maxh))
        return int(v)

    def adj_water(s):
        return bname(s) in base_stone or P.fluid[s] == 1

    def can_pool(p):
        s = lv.get(*p)
        if bname(s) in ("minecraft:water", base, pointed):
            return False
        if P.fluid[lv.get(p[0], p[1] + 1, p[2])] == 1:
            return False
        for d in HORIZONTAL:
            if not adj_water(lv.get(*rel(p, d))):
                return False
        return adj_water(lv.get(p[0], p[1] - 1, p[2]))

    def replace_base(p, n, d):
        for _ in range(n):
            if not _place_base(lv, p, base, repl):
                return
            p = rel(p, d)
    for dx in range(-xr, xr + 1):
        for dz in range(-zr, zr + 1):
            de = min(xr - abs(dx), zr - abs(dz))
            t = f32(f32(de) / f32(c["edge"]))
            chance = c["chance_max"] if t < 0 else f32(1.0) if t > 1 else \
                f32(c["chance_max"] + f32(t * f32(f32(1.0) - c["chance_max"])))
            chance = float(chance)
            p = (pos[0] + dx, pos[1], pos[2] + dz)
            col = _column_scan(lv, p, c["rng"], fits, lambda s: not _empty_or_water(s))
            if col is False:
                continue
            floor, ceil = col
            most = min(height, ceil - floor - 1) if mode > 0 and floor is not None and ceil is not None else height
            if mode == 1:
                ceil = None
            elif mode == 2:
                floor = None
            if ceil is None and floor is None:
                continue
            want_pool = rnd.next_float() < wet
            cfloor = floor
            if want_pool and floor is not None and can_pool((p[0], floor, p[2])):
                cfloor = floor - 1
                lv.set(p[0], floor, p[2], P.state("minecraft:water"))
            # (the column with the new floor: a Range when both ends exist)
            want_ct = rnd.next_double() < chance
            if ceil is not None and want_ct and bname(lv.get(p[0], ceil, p[2])) != "minecraft:lava":
                replace_base((p[0], ceil, p[2]), c["thick"](rnd), UP)
                mh = min(height, ceil - cfloor) if cfloor is not None else most
                ct_h = sp_height(dx, dz, mh)
            else:
                ct_h = 0
            want_gm = rnd.next_double() < chance
            if cfloor is not None and want_gm and bname(lv.get(p[0], cfloor, p[2])) != "minecraft:lava":
                replace_base((p[0], cfloor, p[2]), c["thick"](rnd), DOWN)
                if ceil is not None:
                    gm_h = max(0, ct_h + (rnd.next_int(2 * c["hdiff"] + 1) - c["hdiff"]))
                else:
                    gm_h = sp_height(dx, dz, most)
            else:
                gm_h = 0
            if ceil is not None and cfloor is not None and ceil - ct_h <= cfloor + gm_h:
                lo = max(ceil - ct_h, cfloor + 1)
                hi = min(cfloor + gm_h, ceil - 1)
                bottom = rnd.next_int((hi + 1) - lo + 1) + lo
                a_ct = ceil - bottom
                a_gm = bottom - 1 - cfloor
            else:
                a_ct, a_gm = ct_h, gm_h
            if mode >= 0:
                if ceil is not None:
                    a_ct = room((p[0], ceil - 1, p[2]), DOWN, a_ct)
                if cfloor is not None:
                    a_gm = room((p[0], cfloor + 1, p[2]), UP, a_gm)
            col_h = (ceil - cfloor - 1) if (ceil is not None and cfloor is not None) else None
            merge = rnd.next_bool() and a_ct > 0 and a_gm > 0 and col_h is not None and a_ct + a_gm == col_h
            if ceil is not None:
                _grow_speleothem(lv, (p[0], ceil - 1, p[2]), DOWN, a_ct, merge, base, pointed, repl, att)
            if cfloor is not None:
                _grow_speleothem(lv, (p[0], cfloor + 1, p[2]), UP, a_gm, merge, base, pointed, repl, att)
    return True


@feature("crevasse")
def crevasse(ctx, lv, rnd, pos, cfg):
    """(22/12) 26.4: CrevasseFeature (the ice crevasse of the Ice Caves; the C one: world3d_native.c)."""
    from deco_core import StateProvider, predicate, f32

    def make():
        return (int_provider(cfg["carve_depth"]), int_provider(cfg["fill_depth"]), predicate(cfg["carvable_blocks"], ctx),
                predicate(cfg["acceptable_barrier"], ctx), StateProvider(cfg["fill_block"], ctx),
                StateProvider(cfg["surface_block"], ctx))
    depth_p, fill_p, carvable, barrier, fill_b, surf_b = _c(ctx, cfg, "crv", make)
    x0, y0, z0 = pos
    carve = depth_p(rnd)
    if y0 <= MIN_Y_ + carve:
        return False
    n = int(cfg["max_length"]) // 2
    yaw0 = f32(rnd.next_float() * f32(f32(math.pi) * 2))
    fill = fill_p(rnd)
    taper, turn, twist = f32(cfg["tapering"]), f32(cfg["turn_factor"]), f32(cfg["twistiness"])
    air = P.id("minecraft:air")

    def surface(x, y, z, rng):
        y += rng // 2
        above = is_air(lv.get(x, y + 1, z))
        for yy in range(y, max(MIN_Y_, y - rng) - 1, -1):
            s = lv.get(x, yy, z)
            if above and carvable(lv, x, yy, z):
                return yy, s
            above = is_air(s)
        return None
    cols = {}                                             # (x, z) → (surface y, its block, bottom y)
    for k in range(2):
        yaw, acc, cx, cz, py = f32(yaw0 + f32(k * f32(math.pi))), f32(0.0), float(x0), float(z0), y0
        for i in range(n):
            cx += math.cos(yaw)                               # (the step first, then the turn: bytecode)
            cz += math.sin(yaw)
            td, tm = f32(rnd.next_gaussian()), rnd.next_float()
            acc = f32(f32(acc * f32(0.5)) + f32(f32(td * f32(tm)) * twist))
            yaw = f32(yaw + f32(acc * turn))
            bx, bz = math.floor(cx), math.floor(cz)
            s = surface(bx, py, bz, int(cfg["cursor_surface_search_range"]))
            if s is None:
                continue
            t = f32(f32(1.0) - f32(f32(f32(i) / f32(n)) * taper))
            r = max(f32(f32(f32(int(cfg["max_width"])) * f32(0.5)) * t), f32(0.5))
            md, e = max(int(f32(f32(carve) * t)), 1), math.ceil(r)
            for x in range(bx - e, bx + e + 1):
                for z in range(bz - e, bz + e + 1):
                    if (x - bx) ** 2 + (z - bz) ** 2 > f32(r * r) or (x, z) in cols:
                        continue
                    c = surface(x, s[0], z, int(cfg["column_surface_search_range"]))
                    if c is None:
                        continue
                    d = 1
                    while d < md and carvable(lv, x, c[0] - d, z):
                        d += 1
                    cols[x, z] = (c[0], c[1], c[0] - (d - 1))
            py = s[0]
    near = lambda c: [(c[0] + DIRS[d][0], c[1] + DIRS[d][2]) for d in HORIZONTAL]
    steep = lambda c: any(q in cols and abs(cols[c][0] - cols[q][0]) > 1 for q in near(c))
    if (x0, z0) not in cols or steep((x0, z0)):
        return False
    keep, todo = {(x0, z0)}, [(x0, z0)]
    for c in todo:
        for q in near(c):
            if q in cols and q not in keep and not steep(q):
                keep.add(q)
                todo.append(q)
    if len(keep) < int(cfg["min_footprint"]):
        return False
    cols = {c: cols[c] for c in sorted(keep)}
    level = min(y0 - fill, min(c[0] for c in cols.values()) - 1)
    for (x, z), (top, orig, bottom) in cols.items():
        done = False
        for y in range(top, bottom - 1, -1):
            f = fill_b.get(lv, rnd, x, y, z)
            wet = f is not None and f >= 0 and y <= level
            if not wet and any(P.fluid[lv.get(qx, y, qz)] for qx, qz in near((x, z))):
                break
            put = f if wet else air
            for q in near((x, z)):
                if barrier(lv, q[0], y, q[1]) or (q in cols and cols[q][2] <= y <= cols[q][0]) \
                        or bname(lv.get(q[0], y, q[1])) == bname(put):
                    continue
                lv.set(q[0], y, q[1], orig)
            lv.set(x, y, z, put)
            if wet and y == bottom and not barrier(lv, x, y - 1, z) and bname(lv.get(x, y - 1, z)) != bname(put):
                lv.set(x, y - 1, z, orig)
            done = True
        if done:
            f = surf_b.get(lv, rnd, x, top, z)
            if f is not None and f >= 0:
                lv.set(x, top, z, f)
    return True


@feature("speleothem", "pointed_dripstone")
def speleothem(ctx, lv, rnd, pos, cfg):
    cfg = _speleo_cfg(cfg)
    def make():
        return dict(base=_block_of(cfg["base_block"]), pointed=_block_of(cfg["pointed_block"]),
                    repl=_tagset(ctx, cfg["replaceable_blocks"]),
                    taller=f32(cfg.get("chance_of_taller_generation", 0.2)),
                    dirc=f32(cfg.get("chance_of_directional_spread", 0.7)),
                    r2=f32(cfg.get("chance_of_spread_radius2", 0.5)), r3=f32(cfg.get("chance_of_spread_radius3", 0.5)))
    c = _c(ctx, cfg, "spl", make)
    base, pointed, repl = c["base"], c["pointed"], c["repl"]
    above = _is_base(lv.get(pos[0], pos[1] + 1, pos[2]), base, repl)
    below = _is_base(lv.get(pos[0], pos[1] - 1, pos[2]), base, repl)
    if above and below:
        tip = DOWN if rnd.next_bool() else UP
    elif above:
        tip = DOWN
    elif below:
        tip = UP
    else:
        return False
    root = rel(pos, opp(tip))
    _place_base(lv, root, base, repl)
    for d in HORIZONTAL:
        if rnd.next_float() > c["dirc"]:
            continue
        p1 = rel(root, d)
        _place_base(lv, p1, base, repl)
        if rnd.next_float() > c["r2"]:
            continue
        p2 = rel(p1, ALL[rnd.next_int(6)])
        _place_base(lv, p2, base, repl)
        if rnd.next_float() > c["r3"]:
            continue
        p3 = rel(p2, ALL[rnd.next_int(6)])
        _place_base(lv, p3, base, repl)
    h = 2 if (rnd.next_float() < c["taller"] and _empty_or_water(lv.get(*rel(pos, tip)))) else 1
    _grow_speleothem(lv, pos, tip, h, False, base, pointed, repl)
    return True


def _sp_height(xz, radius, scale, blunt):
    if xz < blunt:
        xz = blunt
    r = xz / radius * 0.384
    p1 = 0.75 * math.pow(r, 1.3333333333333333)
    p2 = math.pow(r, 0.6666666666666666)
    p3 = 0.3333333333333333 * math.log(r) if r > 0 else -math.inf
    h = scale * (p1 - p2 - p3)
    h = max(h, 0.0)
    return h / 0.384 * radius


@feature("large_dripstone", "large_speleothem")
def large_dripstone(ctx, lv, rnd, pos, cfg):
    """(19/12) 26.4: LargeSpeleothemFeature = LargeDripstoneFeature with its block a parameter (base_block:
    dripstone_block, packed_ice for the large icicles of the ice caves), checked on the bytecode."""
    from deco_core import float_provider, unwrap, HM_WS_WG
    cfg = _speleo_cfg(cfg)

    def make():
        cr = unwrap(cfg["column_radius"])
        return dict(repl=_tagset(ctx, cfg["replaceable_blocks"]), rng=int(cfg.get("floor_to_ceiling_search_range", 30)),
                    cr=int_provider(cr), cr_min=int(cr.get("min_inclusive", 0)), cr_max=int(cr.get("max_inclusive", 0)),
                    hs=float_provider(cfg["height_scale"]), ratio=f32(cfg["max_column_radius_to_cave_height_ratio"]),
                    ct_b=float_provider(cfg["stalactite_bluntness"]), gm_b=float_provider(cfg["stalagmite_bluntness"]),
                    wind=float_provider(cfg["wind_speed"]), wmin_r=int(cfg["min_radius_for_wind"]),
                    wmin_b=f32(cfg["min_bluntness_for_wind"]), base=_block_of(cfg["base_block"]))
    c = _c(ctx, cfg, "ldr", make)
    repl = c["repl"]
    if not _empty_or_water(lv.get(*pos)):
        return False
    col = _column_scan(lv, pos, c["rng"], _empty_or_water,
                       lambda s: _is_base(s, c["base"], repl) or bname(s) == "minecraft:lava")
    if col is False or col[0] is None or col[1] is None:
        return False
    floor, ceil = col
    h = ceil - floor - 1
    if h < 4:
        return False
    mr = int(f32(f32(h) * c["ratio"]))
    mr = min(max(mr, c["cr_min"]), c["cr_max"])
    radius = rnd.next_int(mr - c["cr_min"] + 1) + c["cr_min"]

    class Drip:
        def __init__(s, root, up, r, blunt, scale):
            s.root, s.up, s.r, s.blunt, s.scale = root, up, r, float(blunt), float(scale)

        def h_at(s, cr):
            return int(_sp_height(float(cr), s.r, s.scale, s.blunt))

        def suitable(s):
            return s.r >= c["wmin_r"] and s.blunt >= float(c["wmin_b"])
    ct = Drip((pos[0], ceil - 1, pos[2]), False, radius, c["ct_b"](rnd), c["hs"](rnd))
    gm = Drip((pos[0], floor + 1, pos[2]), True, radius, c["gm_b"](rnd), c["hs"](rnd))
    wind = None
    if ct.suitable() and gm.suitable():
        speed = c["wind"](rnd)
        dirn = f32(f32(rnd.next_float() * f32(f32(math.pi) - f32(0.0))) + f32(0.0))
        from deco_core import mth_cos, mth_sin
        wind = (float(f32(f32(mth_cos(float(dirn))) * speed)), float(f32(f32(mth_sin(float(dirn))) * speed)),
                pos[1], 16 - radius)

    def woff(p):
        if wind is None:
            return p
        wx, wz, oy, mo = wind
        dy = oy - p[1]
        dx = min(max(math.floor(wx * dy), -mo), mo)
        dz = min(max(math.floor(wz * dy), -mo), mo)
        return (p[0] + dx, p[1], p[2] + dz)

    def embedded(center, r):
        if _empty_water_lava(lv.get(*center)):
            return False
        from deco_core import mth_cos, mth_sin
        inc = f32(f32(6.0) / f32(r))
        a = f32(0.0)
        while a < f32(math.pi * 2):
            dx = int(f32(f32(mth_cos(float(a))) * f32(r)))
            dz = int(f32(f32(mth_sin(float(a))) * f32(r)))
            if _empty_water_lava(lv.get(center[0] + dx, center[1], center[2] + dz)):
                return False
            a = f32(a + inc)
        return True

    def move_back(d):
        while d.r > 1:
            nr = d.root
            tries = min(10, d.h_at(0.0))
            for _ in range(tries):
                if bname(lv.get(*nr)) == "minecraft:lava":
                    return False
                if embedded(woff(nr), d.r):
                    d.root = nr
                    return True
                nr = (nr[0], nr[1] - 1 if d.up else nr[1] + 1, nr[2])
            d.r //= 2
        return False

    def place(d):
        dblock = P.state(c["base"])
        base_stone = tag(ctx, "minecraft:base_stone_overworld")
        for dx in range(-d.r, d.r + 1):
            for dz in range(-d.r, d.r + 1):
                cr = f32(math.sqrt(f32(dx * dx + dz * dz)))
                if cr > f32(d.r):
                    continue
                hh = d.h_at(cr)
                if hh <= 0:
                    continue
                if float(rnd.next_float()) < 0.2:
                    hh = int(f32(f32(hh) * f32(f32(rnd.next_float() * f32(f32(1.0) - f32(0.8))) + f32(0.8))))
                p = (d.root[0] + dx, d.root[1], d.root[2] + dz)
                out = False
                maxy = lv.height(HM_WS_WG, p[0], p[2]) if d.up else 1 << 30
                i = 0
                while i < hh and p[1] < maxy:
                    wp = woff(p)
                    if _empty_water_lava(lv.get(*wp)):
                        out = True
                        lv.set(*wp, dblock)
                    elif out and bname(lv.get(*wp)) in base_stone:
                        break
                    p = (p[0], p[1] + 1 if d.up else p[1] - 1, p[2])
                    i += 1
    ct_ok = move_back(ct)
    gm_ok = move_back(gm)
    if ct_ok:
        place(ct)
    if gm_ok:
        place(gm)
    return True


# ── root_system (rooted azalea trees, …) ─────────────────────────────────────
_FROM2D = (SOUTH, WEST, NORTH, EAST)


@feature("root_system")
def root_system(ctx, lv, rnd, pos, cfg):
    from deco_core import StateProvider, predicate, HM_WS

    def make():
        return dict(tree=cfg["feature"], space=int(cfg["required_vertical_space_for_tree"]),
                    # (27/11) 26.2+: the level test around the tree (absent before: no test)
                    ltd=int(cfg.get("level_test_distance", 0)), mld=int(cfg.get("max_level_deviation", 0)),
                    rr=int(cfg["root_radius"]), repl=_tagset(ctx, cfg["root_replaceable"]),
                    rsp=StateProvider(cfg["root_state_provider"], ctx), rpa=int(cfg["root_placement_attempts"]),
                    rcmh=int(cfg["root_column_max_height"]), hrr=int(cfg["hanging_root_radius"]),
                    hrvs=int(cfg["hanging_roots_vertical_span"]),
                    hrsp=StateProvider(cfg["hanging_root_state_provider"], ctx),
                    hrpa=int(cfg["hanging_root_placement_attempts"]),
                    water=int(cfg["allowed_vertical_water_for_tree"]),
                    allowed=predicate(cfg["allowed_tree_position"], ctx))
    c = _c(ctx, cfg, "roots", make)
    if not is_air(lv.get(*pos)):
        return False

    def tree_space(p):
        for i in range(1, c["space"] + 1):
            s = lv.get(p[0], p[1] + i, p[2])
            if is_air(s):
                continue
            if not (i + 1 <= c["water"] and P.fluid[s] == 1):
                return False
        if c["ltd"] > 0:
            for i in range(4):
                o = DIRS[_FROM2D[i]]
                cp = (p[0] + o[0] * c["ltd"], p[1], p[2] + o[2] * c["ltd"])
                if is_air(lv.get(cp[0], cp[1] - c["mld"], cp[2])) or not is_air(lv.get(cp[0], cp[1] + c["mld"], cp[2])):
                    return False
        return True
    wp = list(pos)
    placed = False
    hm = ctx.w.mc >= 34                # (28/11) the WORLD_SURFACE test: 26.2+ (bytecode; not in 1.18 – 26.1)
    for y in range(c["rcmh"]):
        wp[1] += 1
        if hm and lv.height(HM_WS, wp[0], wp[2]) < wp[1]:
            break
        p = tuple(wp)
        if not c["allowed"](lv, *p) or not tree_space(p):
            continue
        b = lv.get(p[0], p[1] - 1, p[2])
        if P.fluid[b] == 2 or not _solid(b):
            break
        if not ctx.place_placed(lv, rnd, c["tree"], p):
            continue
        # placeDirt: rooted dirt from the origin up to the tree
        for yy in range(pos[1], pos[1] + y):
            for _ in range(c["rpa"]):
                q = (pos[0] + rnd.next_int(c["rr"]) - rnd.next_int(c["rr"]), yy,
                     pos[2] + rnd.next_int(c["rr"]) - rnd.next_int(c["rr"]))
                if bname(lv.get(*q)) in c["repl"]:
                    lv.set(*q, c["rsp"].get(lv, rnd, *q))
        placed = True
        break
    if placed:
        for _ in range(c["hrpa"]):
            q = (pos[0] + rnd.next_int(c["hrr"]) - rnd.next_int(c["hrr"]),
                 pos[1] + rnd.next_int(c["hrvs"]) - rnd.next_int(c["hrvs"]),
                 pos[2] + rnd.next_int(c["hrr"]) - rnd.next_int(c["hrr"]))
            if not is_air(lv.get(*q)):
                continue
            st = c["hrsp"].get(lv, rnd, *q)
            above = lv.get(q[0], q[1] + 1, q[2])
            if not sturdy(above, DOWN):                       # canSurvive (hanging roots), then the same test
                continue
            lv.set(*q, st)
    return True


# ── underwater_magma ─────────────────────────────────────────────────────────
@feature("underwater_magma")
def underwater_magma(ctx, lv, rnd, pos, cfg):
    from blocks3d import F_SOLID_RENDER
    rng = int(cfg["floor_search_range"])
    r = int(cfg["placement_radius_around_floor"])
    prob = f32(cfg["placement_probability_per_valid_position"])
    col = _column_scan(lv, pos, rng, lambda s: bname(s) == "minecraft:water", lambda s: bname(s) != "minecraft:water")
    if col is False or col[0] is None:
        return False
    fy = col[0]

    def visible(p):
        return not (P.flags[lv.get(*p)] & F_SOLID_RENDER)
    magma = P.state("minecraft:magma_block")
    n = 0
    for z in range(pos[2] - r, pos[2] + r + 1):
        for y in range(fy - r, fy + r + 1):
            for x in range(pos[0] - r, pos[0] + r + 1):
                if not (rnd.next_float() < prob):
                    continue
                s = lv.get(x, y, z)
                if bname(s) == "minecraft:water" or is_air(s) or visible((x, y - 1, z)):
                    continue
                if any(visible(rel((x, y, z), d)) for d in HORIZONTAL):
                    continue
                lv.set(x, y, z, magma)
                n += 1
    return n > 0


# ── desert_well ──────────────────────────────────────────────────────────────
@feature("desert_well")
def desert_well(ctx, lv, rnd, pos, cfg):
    o = [pos[0], pos[1] + 1, pos[2]]
    while is_air(lv.get(*o)) and o[1] > -64 + 2:
        o[1] -= 1
    o = tuple(o)
    if bname(lv.get(*o)) != "minecraft:sand":
        return False

    def at(dx, dy, dz):
        return (o[0] + dx, o[1] + dy, o[2] + dz)
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            if is_air(lv.get(*at(dx, -1, dz))) and is_air(lv.get(*at(dx, -2, dz))):
                return False
    sand, slab = P.state("minecraft:sand"), P.state("minecraft:sandstone_slab")
    sst, water = P.state("minecraft:sandstone"), P.state("minecraft:water")
    for dy in range(-2, 1):
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                lv.set(*at(dx, dy, dz), sst)
    lv.set(*o, water)
    for d in HORIZONTAL:
        lv.set(*rel(o, d), water)
    sc = at(0, -1, 0)
    lv.set(*sc, sand)
    for d in HORIZONTAL:
        lv.set(*rel(sc, d), sand)
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            if dx in (-2, 2) or dz in (-2, 2):
                lv.set(*at(dx, 1, dz), sst)
    for p in ((2, 1, 0), (-2, 1, 0), (0, 1, 2), (0, 1, -2)):
        lv.set(*at(*p), slab)
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            lv.set(*at(dx, 4, dz), sst if (dx == 0 and dz == 0) else slab)
    for dy in range(1, 4):
        for p in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
            lv.set(*at(p[0], dy, p[1]), sst)
    wps = [o, rel(o, EAST), rel(o, SOUTH), rel(o, WEST), rel(o, NORTH)]
    sus = P.state("minecraft:suspicious_sand")
    for k in (1, 2):
        w = wps[rnd.next_int(5)]
        lv.set(w[0], w[1] - k, w[2], sus)
    return True


# ── corals ───────────────────────────────────────────────────────────────────
CORAL_BLOCKS = ["minecraft:tube_coral_block", "minecraft:brain_coral_block", "minecraft:bubble_coral_block",
                "minecraft:fire_coral_block", "minecraft:horn_coral_block"]
CORALS = ["minecraft:tube_coral", "minecraft:brain_coral", "minecraft:bubble_coral", "minecraft:fire_coral",
          "minecraft:horn_coral", "minecraft:tube_coral_fan", "minecraft:brain_coral_fan",
          "minecraft:bubble_coral_fan", "minecraft:fire_coral_fan", "minecraft:horn_coral_fan"]
WALL_CORALS = ["minecraft:tube_coral_wall_fan", "minecraft:brain_coral_wall_fan", "minecraft:bubble_coral_wall_fan",
               "minecraft:fire_coral_wall_fan", "minecraft:horn_coral_wall_fan"]
_CCW = {NORTH: WEST, WEST: SOUTH, SOUTH: EAST, EAST: NORTH}


def _place_coral_block(lv, rnd, p, state):
    above = (p[0], p[1] + 1, p[2])
    t = lv.get(*p)
    if (bname(t) != "minecraft:water" and bname(t) not in CORALS) or bname(lv.get(*above)) != "minecraft:water":
        return False
    lv.set(*p, state)
    if rnd.next_float() < f32(0.25):
        lv.set(*above, P.state(CORALS[rnd.next_int(len(CORALS))]))
    elif rnd.next_float() < f32(0.05):
        lv.set(*above, P.state("minecraft:sea_pickle", {"pickles": str(rnd.next_int(4) + 1)}))
    for d in HORIZONTAL:
        if not (rnd.next_float() < f32(0.2)):
            continue
        q = rel(p, d)
        if bname(lv.get(*q)) != "minecraft:water":
            continue
        fan = P.state(WALL_CORALS[rnd.next_int(len(WALL_CORALS))])
        fan = P.with_prop(fan, "facing", DIR_NAMES[d])
        lv.set(*q, fan)
    return True


def _coral_state(rnd):
    return P.state(CORAL_BLOCKS[rnd.next_int(len(CORAL_BLOCKS))])


@feature("coral_tree")
def coral_tree(ctx, lv, rnd, pos, cfg):
    st = _coral_state(rnd)
    p = pos
    for _ in range(rnd.next_int(3) + 1):
        if not _place_coral_block(lv, rnd, p, st):
            return True
        p = (p[0], p[1] + 1, p[2])
    top = p
    nb = rnd.next_int(3) + 2
    dirs = shuffled(HORIZONTAL, rnd)[:nb]
    for bd in dirs:
        p = rel(top, bd)
        bh = rnd.next_int(5) + 2
        seg = 0
        for j in range(bh):
            if not _place_coral_block(lv, rnd, p, st):
                break
            p = (p[0], p[1] + 1, p[2])
            if j != 0:
                seg += 1
                if seg < 2 or not (rnd.next_float() < f32(0.25)):
                    continue
            p = rel(p, bd)
            seg = 0
    return True


@feature("coral_claw")
def coral_claw(ctx, lv, rnd, pos, cfg):
    st = _coral_state(rnd)
    if not _place_coral_block(lv, rnd, pos, st):
        return False
    claw = HORIZONTAL[rnd.next_int(4)]
    nb = rnd.next_int(2) + 2
    dirs = shuffled([claw, _CW[claw], _CCW[claw]], rnd)[:nb]
    for bd in dirs:
        p = pos
        side = rnd.next_int(2) + 1
        p = rel(p, bd)
        if bd == claw:
            seg = claw
            inway = rnd.next_int(3) + 2
        else:
            p = rel(p, UP)
            seg = (bd, UP)[rnd.next_int(2)]
            inway = rnd.next_int(3) + 3
        i = 0
        while i < side and _place_coral_block(lv, rnd, p, st):
            p = rel(p, seg)
            i += 1
        p = rel(p, opp(seg))
        p = rel(p, UP)
        for _ in range(inway):
            p = rel(p, claw)
            if not _place_coral_block(lv, rnd, p, st):
                break
            if not (rnd.next_float() < f32(0.25)):
                continue
            p = rel(p, UP)
    return True


@feature("coral_mushroom")
def coral_mushroom(ctx, lv, rnd, pos, cfg):
    st = _coral_state(rnd)
    h = rnd.next_int(3) + 3
    w = rnd.next_int(3) + 3
    ln = rnd.next_int(3) + 3
    sink = rnd.next_int(3) + 1
    for x in range(w + 1):
        for y in range(h + 1):
            for z in range(ln + 1):
                p = (pos[0] + x, pos[1] + y - sink, pos[2] + z)
                if (((x != 0 and x != w) or (y != 0 and y != h)) and ((z != 0 and z != ln) or (y != 0 and y != h))
                        and ((x != 0 and x != w) or (z != 0 and z != ln))
                        and (x == 0 or x == w or y == 0 or y == h or z == 0 or z == ln)):
                    if not (rnd.next_float() < f32(0.1)):
                        _place_coral_block(lv, rnd, p, st)
    return True


# ── block_pile (villages: hay, melons, pumpkins, snow, ice) ──────────────────
@feature("block_pile")
def block_pile(ctx, lv, rnd, pos, cfg):
    from deco_core import StateProvider
    prov = _c(ctx, cfg, "pile", lambda: StateProvider(cfg["state_provider"], ctx))
    if pos[1] < -64 + 5:
        return False
    xr = 2 + rnd.next_int(2)
    zr = 2 + rnd.next_int(2)

    def try_place(p):
        if not is_air(lv.get(*p)):
            return
        below = lv.get(p[0], p[1] - 1, p[2])
        if bname(below) == "minecraft:dirt_path":
            ok = rnd.next_bool()
        else:
            ok = sturdy(below, UP)
        if ok:
            lv.set(*p, prov.get(lv, rnd, *p))
    for z in range(pos[2] - zr, pos[2] + zr + 1):
        for y in range(pos[1], pos[1] + 2):
            for x in range(pos[0] - xr, pos[0] + xr + 1):
                xd, zd = pos[0] - x, pos[2] - z
                a = rnd.next_float()
                b = rnd.next_float()
                if f32(xd * xd + zd * zd) <= f32(f32(a * f32(10.0)) - f32(b * f32(6.0))):
                    try_place((x, y, z))
                    continue
                if not (float(rnd.next_float()) < 0.031):
                    continue
                try_place((x, y, z))
    return True
