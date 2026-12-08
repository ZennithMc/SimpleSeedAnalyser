"""struct3d_legacy.py — (27/11) the structures built block by block by their own code (StructurePiece subclasses),
transcribed from the game (26.2): the StructurePiece helpers (orientation, generateBox…) and the mineshafts
(MineshaftPieces: room, corridors, crossings, stairs). The layouts come from mineshaft118.py.
"""
from __future__ import annotations

import struct as _st

from blocks3d import PALETTE as P, F_AIR, F_SOLID_RENDER, sturdy_mask, transform as btransform, \
    ROT_NONE, ROT_CW90, MIRROR_NONE, MIRROR_LEFT_RIGHT
from deco_core import HM_OF_WG

N, S, W, E, NONE = 0, 1, 2, 3, 4                 # mineshaft118's facings
_DIRV = {N: (0, 0, -1), S: (0, 0, 1), W: (-1, 0, 0), E: (1, 0, 0)}


def f32(v):
    return _st.unpack("f", _st.pack("f", v))[0]


def jdiv(a, b):
    """Java int division (toward zero)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def _air(s):
    return bool(P.flags[s] & F_AIR)


def _liquid(s):
    return P.block[s] in ("minecraft:water", "minecraft:lava")


class Piece:
    """StructurePiece: box (minX, minY, minZ, maxX, maxY, maxZ), orientation → mirror / rotation."""

    def __init__(self, box, facing):
        self.bb = list(box)
        self.facing = facing
        if facing == S:
            self.mirror, self.rot = MIRROR_LEFT_RIGHT, ROT_NONE
        elif facing == W:
            self.mirror, self.rot = MIRROR_LEFT_RIGHT, ROT_CW90
        elif facing == E:
            self.mirror, self.rot = MIRROR_NONE, ROT_CW90
        else:
            self.mirror, self.rot = MIRROR_NONE, ROT_NONE

    # coordinates
    def wpos(self, x, y, z):
        b, f = self.bb, self.facing
        if f == N:
            X, Z = b[0] + x, b[5] - z
        elif f == S:
            X, Z = b[0] + x, b[2] + z
        elif f == W:
            X, Z = b[3] - z, b[2] + x
        elif f == E:
            X, Z = b[0] + z, b[2] + x
        else:
            X, Z = x, z
        return X, (y if f == NONE else y + b[1]), Z

    @staticmethod
    def inside(cb, p):
        return cb[0] <= p[0] <= cb[3] and cb[1] <= p[1] <= cb[4] and cb[2] <= p[2] <= cb[5]

    def can_replace(self, lv, x, y, z, cb):
        return True

    def place(self, lv, s, x, y, z, cb):
        p = self.wpos(x, y, z)
        if not self.inside(cb, p):
            return
        if not self.can_replace(lv, x, y, z, cb):
            return
        lv.set(*p, btransform(s, self.rot, self.mirror))

    def get(self, lv, x, y, z, cb):
        p = self.wpos(x, y, z)
        if not self.inside(cb, p):
            return AIR_ID[0]
        return lv.get(*p)

    def interior(self, lv, x, y, z, cb):
        p = self.wpos(x, y + 1, z)
        if not self.inside(cb, p):
            return False
        return p[1] < lv.height(HM_OF_WG, p[0], p[2])

    def box(self, lv, cb, x0, y0, z0, x1, y1, z1, edge, fill, skip_air=False):
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                for z in range(z0, z1 + 1):
                    if skip_air and _air(self.get(lv, x, y, z, cb)):
                        continue
                    if y in (y0, y1) or x in (x0, x1) or z in (z0, z1):
                        self.place(lv, edge, x, y, z, cb)
                    else:
                        self.place(lv, fill, x, y, z, cb)

    def maybe_box(self, lv, cb, r, prob, x0, y0, z0, x1, y1, z1, edge, fill, skip_air, inside_only):
        prob = f32(prob)
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                for z in range(z0, z1 + 1):
                    if r.next_float() > prob:
                        continue
                    if skip_air and _air(self.get(lv, x, y, z, cb)):
                        continue
                    if inside_only and not self.interior(lv, x, y, z, cb):
                        continue
                    if y in (y0, y1) or x in (x0, x1) or z in (z0, z1):
                        self.place(lv, edge, x, y, z, cb)
                    else:
                        self.place(lv, fill, x, y, z, cb)

    def maybe_block(self, lv, cb, r, prob, x, y, z, s):
        if r.next_float() < f32(prob):
            self.place(lv, s, x, y, z, cb)

    def upper_half_sphere(self, lv, cb, x0, y0, z0, x1, y1, z1, fill, skip_air=False):
        dx, dy, dz = f32(float(x1 - x0 + 1)), f32(float(y1 - y0 + 1)), f32(float(z1 - z0 + 1))
        cx = f32(f32(float(x0)) + f32(dx / f32(2.0)))
        cz = f32(f32(float(z0)) + f32(dz / f32(2.0)))
        for y in range(y0, y1 + 1):
            ny = f32(f32(float(y - y0)) / dy)
            for x in range(x0, x1 + 1):
                nx = f32(f32(f32(float(x)) - cx) / f32(dx * f32(0.5)))
                for z in range(z0, z1 + 1):
                    nz = f32(f32(f32(float(z)) - cz) / f32(dz * f32(0.5)))
                    if skip_air and _air(self.get(lv, x, y, z, cb)):
                        continue
                    d = f32(f32(f32(nx * nx) + f32(ny * ny)) + f32(nz * nz))
                    if not (d <= f32(1.05)):
                        continue
                    self.place(lv, fill, x, y, z, cb)


AIR_ID = [0]
_IDS = {}


def sid(s):
    v = _IDS.get(s)
    if v is None:
        v = _IDS[s] = P.id(s)
    return v


def _replaceable_by_structures(s):
    n = P.block[s]
    return _air(s) or n in ("minecraft:water", "minecraft:lava", "minecraft:glow_lichen", "minecraft:seagrass",
                            "minecraft:tall_seagrass")


# ── mineshafts ───────────────────────────────────────────────────────────────
ROOM, CORRIDOR, CROSSING, STAIRS = 0, 1, 2, 3


class MineshaftType:
    def __init__(self, mesa):
        w = "dark_oak" if mesa else "oak"
        self.planks = sid(f"minecraft:{w}_planks")
        self.wood = sid(f"minecraft:{w}_log")
        self.fence = sid(f"minecraft:{w}_fence")
        self.blocks = {P.block[self.planks], P.block[self.wood], P.block[self.fence], "minecraft:iron_chain"}


class MinePiece(Piece):
    def __init__(self, src, typ, ents=()):
        super().__init__(src.bb, src.facing if src.type in (CORRIDOR, STAIRS) else NONE)
        self.src = src
        self.kind = src.type
        self.t = typ
        self.ents = [list(e) for e in ents]
        self.spider_done = False

    def can_replace(self, lv, x, y, z, cb):
        return P.block[self.get(lv, x, y, z, cb)] not in self.t.blocks

    def invalid(self, lv, cb):
        b = self.bb
        x0, y0, z0 = max(b[0] - 1, cb[0]), max(b[1] - 1, cb[1]), max(b[2] - 1, cb[2])
        x1, y1, z1 = min(b[3] + 1, cb[3]), min(b[4] + 1, cb[4]), min(b[5] + 1, cb[5])
        c = (jdiv(x0 + x1, 2), jdiv(y0 + y1, 2), jdiv(z0 + z1, 2))
        if lv.biome(*c) == "minecraft:deep_dark":             # #mineshaft_blocking
            return True
        g = lv.get
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                if _liquid(g(x, y0, z)) or _liquid(g(x, y1, z)):
                    return True
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                if _liquid(g(x, y, z0)) or _liquid(g(x, y, z1)):
                    return True
        for z in range(z0, z1 + 1):
            for y in range(y0, y1 + 1):
                if _liquid(g(x0, y, z)) or _liquid(g(x1, y, z)):
                    return True
        return False

    def set_planks(self, lv, cb, x, y, z):
        if not self.interior(lv, x, y, z, cb):
            return
        p = self.wpos(x, y, z)
        if not (sturdy_mask(lv.get(*p)) >> 1 & 1):                # isFaceSturdy(UP)
            lv.set(*p, self.t.planks)

    def post_process(self, lv, r, cb):
        if self.invalid(lv, cb):
            return
        k = self.kind
        if k == ROOM:
            self._room(lv, cb)
        elif k == CROSSING:
            self._crossing(lv, cb)
        elif k == STAIRS:
            self._stairs(lv, cb)
        else:
            self._corridor(lv, r, cb)

    def _room(self, lv, cb):
        b, A = self.bb, sid("minecraft:cave_air")
        self.box(lv, cb, b[0], b[1] + 1, b[2], b[3], min(b[1] + 3, b[4]), b[5], A, A)
        for e in self.ents:
            self.box(lv, cb, e[0], e[4] - 2, e[2], e[3], e[4], e[5], A, A)
        self.upper_half_sphere(lv, cb, b[0], b[1] + 4, b[2], b[3], b[4], b[5], A)

    def _stairs(self, lv, cb):
        A = sid("minecraft:cave_air")
        self.box(lv, cb, 0, 5, 0, 2, 7, 1, A, A)
        self.box(lv, cb, 0, 0, 7, 2, 2, 8, A, A)
        for i in range(5):
            self.box(lv, cb, 0, 5 - i - (1 if i < 4 else 0), 2 + i, 2, 7 - i, 2 + i, A, A)

    def _crossing(self, lv, cb):
        b, A, pl = self.bb, sid("minecraft:cave_air"), self.t.planks
        if self.src.two:
            self.box(lv, cb, b[0] + 1, b[1], b[2], b[3] - 1, b[1] + 3 - 1, b[5], A, A)
            self.box(lv, cb, b[0], b[1], b[2] + 1, b[3], b[1] + 3 - 1, b[5] - 1, A, A)
            self.box(lv, cb, b[0] + 1, b[4] - 2, b[2], b[3] - 1, b[4], b[5], A, A)
            self.box(lv, cb, b[0], b[4] - 2, b[2] + 1, b[3], b[4], b[5] - 1, A, A)
            self.box(lv, cb, b[0] + 1, b[1] + 3, b[2] + 1, b[3] - 1, b[1] + 3, b[5] - 1, A, A)
        else:
            self.box(lv, cb, b[0] + 1, b[1], b[2], b[3] - 1, b[4], b[5], A, A)
            self.box(lv, cb, b[0], b[1], b[2] + 1, b[3], b[4], b[5] - 1, A, A)
        for (x, z) in ((b[0] + 1, b[2] + 1), (b[0] + 1, b[5] - 1), (b[3] - 1, b[2] + 1), (b[3] - 1, b[5] - 1)):
            if not _air(self.get(lv, x, b[4] + 1, z, cb)):
                self.box(lv, cb, x, b[1], z, x, b[4], z, pl, A)
        y = b[1] - 1
        for x in range(b[0], b[3] + 1):
            for z in range(b[2], b[5] + 1):
                self.set_planks(lv, cb, x, y, z)

    # corridor
    def _corridor(self, lv, r, cb):
        A = sid("minecraft:cave_air")
        n = self.src.length
        m = n * 5 - 1
        self.box(lv, cb, 0, 0, 0, 2, 1, m, A, A)
        self.maybe_box(lv, cb, r, 0.8, 0, 2, 0, 2, 2, m, A, A, False, False)
        if self.src.webs:
            self.maybe_box(lv, cb, r, 0.6, 0, 0, 0, 2, 1, m, sid("minecraft:cobweb"), A, False, True)
        for i in range(n):
            z = 2 + i * 5
            self._support(lv, cb, 0, 0, z, 2, 2, r)
            for prob, x, dz in ((0.1, 0, -1), (0.1, 2, -1), (0.1, 0, 1), (0.1, 2, 1),
                                (0.05, 0, -2), (0.05, 2, -2), (0.05, 0, 2), (0.05, 2, 2)):
                self._cobweb(lv, cb, r, prob, x, 2, z + dz)
            if r.next_int(100) == 0:
                self._chest(lv, cb, r, 2, 0, z - 1)
            if r.next_int(100) == 0:
                self._chest(lv, cb, r, 0, 0, z + 1)
            if not self.src.webs or self.spider_done:
                continue
            nz = z - 1 + r.next_int(3)
            p = self.wpos(1, 0, nz)
            if not self.inside(cb, p) or not self.interior(lv, 1, 0, nz, cb):
                continue
            self.spider_done = True
            lv.set(*p, sid("minecraft:spawner"))
        for x in range(3):
            for z in range(m + 1):
                self.set_planks(lv, cb, x, -1, z)
        self._double_support(lv, cb, 0, -1, 2)
        if n > 1:
            self._double_support(lv, cb, 0, -1, m - 2)
        if self.src.rails:
            rail = sid("minecraft:rail[shape=north_south]")
            for z in range(m + 1):
                fl = self.get(lv, 1, -1, z, cb)
                if _air(fl) or not (P.flags[fl] & F_SOLID_RENDER):
                    continue
                prob = 0.7 if self.interior(lv, 1, 0, z, cb) else 0.9
                self.maybe_block(lv, cb, r, prob, 1, 0, z, rail)

    def _chest(self, lv, cb, r, x, y, z):
        p = self.wpos(x, y, z)
        if self.inside(cb, p) and _air(lv.get(*p)) and not _air(lv.get(p[0], p[1] - 1, p[2])):
            shape = "north_south" if r.next_bool() else "east_west"
            self.place(lv, sid(f"minecraft:rail[shape={shape}]"), x, y, z, cb)
            r.next_long()                                         # the chest minecart's loot seed
            return True
        return False

    def _support(self, lv, cb, x0, y0, z, y1, x1, r):
        for x in range(x0, x1 + 1):                               # isSupportingBox
            if _air(self.get(lv, x, y1 + 1, z, cb)):
                return
        A, pl, fe = sid("minecraft:cave_air"), self.t.planks, self.t.fence
        self.box(lv, cb, x0, y0, z, x0, y1 - 1, z, P.with_prop(fe, "west", "true"), A)
        self.box(lv, cb, x1, y0, z, x1, y1 - 1, z, P.with_prop(fe, "east", "true"), A)
        if r.next_int(4) == 0:
            self.box(lv, cb, x0, y1, z, x0, y1, z, pl, A)
            self.box(lv, cb, x1, y1, z, x1, y1, z, pl, A)
        else:
            self.box(lv, cb, x0, y1, z, x1, y1, z, pl, A)
            self.maybe_block(lv, cb, r, 0.05, x0 + 1, y1, z - 1, sid("minecraft:wall_torch[facing=south]"))
            self.maybe_block(lv, cb, r, 0.05, x0 + 1, y1, z + 1, sid("minecraft:wall_torch[facing=north]"))

    def _cobweb(self, lv, cb, r, prob, x, y, z):
        if self.interior(lv, x, y, z, cb) and r.next_float() < f32(prob) and self._sturdy_nb(lv, cb, x, y, z, 2):
            self.place(lv, sid("minecraft:cobweb"), x, y, z, cb)

    def _sturdy_nb(self, lv, cb, x, y, z, need):
        X, Y, Z = self.wpos(x, y, z)
        n = 0
        for d, (dx, dy, dz) in enumerate(((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))):
            q = (X + dx, Y + dy, Z + dz)
            if self.inside(cb, q) and (sturdy_mask(lv.get(*q)) >> (d ^ 1) & 1):
                n += 1
                if n >= need:
                    return True
        return False

    def _double_support(self, lv, cb, x, y, z):
        pb = P.block[self.t.planks]
        if P.block[self.get(lv, x, y, z, cb)] == pb:
            self._pillar_or_chain(lv, cb, x, y, z)
        if P.block[self.get(lv, x + 2, y, z, cb)] == pb:
            self._pillar_or_chain(lv, cb, x + 2, y, z)

    def _pillar_or_chain(self, lv, cb, x, y, z):
        X, Y, Z = self.wpos(x, y, z)
        if not self.inside(cb, (X, Y, Z)):
            return
        i = 1
        down = up = True
        while down or up:
            if down:
                s = lv.get(X, Y - i, Z)
                empty = _replaceable_by_structures(s) and P.block[s] != "minecraft:lava"
                if not empty and (sturdy_mask(s) >> 1 & 1):
                    for yy in range(Y - i + 1, Y):
                        lv.set(X, yy, Z, self.t.wood)
                    return
                down = i <= 20 and empty and (Y - i) > -64 + 1
            if up:
                s = lv.get(X, Y + i, Z)
                empty = _replaceable_by_structures(s)
                if not empty and _can_support_center_down(s) and P.block[s] not in _FALLING:
                    lv.set(X, Y + 1, Z, self.t.fence)
                    ch = sid("minecraft:iron_chain")
                    for yy in range(Y + 2, Y + i):
                        lv.set(X, yy, Z, ch)
                    return
                up = i <= 50 and empty and (Y + i) < 320
            i += 1


_FALLING = {"minecraft:sand", "minecraft:red_sand", "minecraft:gravel", "minecraft:suspicious_sand",
            "minecraft:suspicious_gravel", "minecraft:anvil", "minecraft:dragon_egg", "minecraft:pointed_dripstone",
            "minecraft:scaffolding", "minecraft:powder_snow"} | {f"minecraft:{c}_concrete_powder" for c in (
                "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan",
                "purple", "blue", "brown", "green", "red", "black")}


def _can_support_center_down(s):
    """Block.canSupportCenter(DOWN): the down face covers the centre (sturdy CENTER); full faces do."""
    return bool(sturdy_mask(s) & 1) or P.block[s].endswith(("_fence", "_wall", "iron_bars", "_pane", "iron_chain"))


class Mineshaft:
    """A mineshaft start (mineshaft118 layout) placed chunk by chunk (its corridors keep their spider state)."""

    def __init__(self, pieces, ents, mesa):
        t = MineshaftType(mesa)
        self.pieces = []
        for i, p in enumerate(pieces):
            self.pieces.append(MinePiece(p, t, ents if (i == 0 and p.type == ROOM) else ()))

    def place(self, lv, cx, cz, r, cb):
        for p in self.pieces:
            b = p.bb
            if not (b[0] <= cb[3] and b[3] >= cb[0] and b[2] <= cb[5] and b[5] >= cb[2]
                    and b[1] <= cb[4] and b[4] >= cb[1]):
                continue
            p.post_process(lv, r, cb)
