"""struct3d_stronghold.py — (28/11) the strongholds of the 3D view, block by block (StrongholdPieces.postProcess,
26.2 code, the same since 1.18): the pieces are stronghold_eyes' (its generator, validated for the eyes, the chests
and the portal room: _generate_full_bfs, then moveBelowSeaLevel), their blocks transcribed from the decompiled
game (tools/view3d/java2py_pieces.py, then by hand): same calls, same order, same randoms (the chunk's decoration
random at the STRONGHOLDS step). The terrain buries them (terrain adaptation "bury": rigid boxes).
"""
from __future__ import annotations

import stronghold_eyes as se
from struct3d_legacy import N, S, W, E, Piece
from struct3d_scattered import B, D_NORTH, D_SOUTH, D_WEST, D_EAST, ScatteredPiece
from deco_core import f32 as F

_FACING = {se.NORTH: N, se.SOUTH: S, se.WEST: W, se.EAST: E}
OPENING, WOOD_DOOR, GRATES, IRON_DOOR = range(4)          # SmallDoorType ordinals


def _door_type(code):
    """randomSmallDoor: nextInt(5) 0 / 1 → OPENING, 2 → WOOD_DOOR, 3 → GRATES, 4 → IRON_DOOR."""
    return OPENING if code <= 1 else code - 1


def _cave_air():
    return B("minecraft:cave_air")


def smooth_stone(rnd, x, y, z, edge):
    """StrongholdPieces.SmoothStoneSelector."""
    if not edge:
        return _cave_air()
    f = rnd.next_float()
    if f < F(0.2):
        return B("minecraft:cracked_stone_bricks")
    if f < F(0.5):
        return B("minecraft:mossy_stone_bricks")
    if f < F(0.55):
        return B("minecraft:infested_stone_bricks")
    return B("minecraft:stone_bricks")


def _bars(*sides):
    s = B("minecraft:iron_bars")
    for d in sides:
        s = s.setValue(d, "true")
    return s


def _fence(*sides):
    s = B("minecraft:oak_fence")
    for d in sides:
        s = s.setValue(d, "true")
    return s


class SPiece(ScatteredPiece):
    """A stronghold piece: stronghold_eyes.Piece + StructurePiece / StrongholdPiece helpers."""

    def __init__(self, p, dy):
        b = p.bbox
        box = (b.minX, b.minY + dy, b.minZ, b.maxX, b.maxY + dy, b.maxZ)
        Piece.__init__(self, box, _FACING[p.orientation])
        self.type, self.ad = p.type, p.additionalData
        self.entryDoor = _door_type(getattr(p, "door", 0))
        self.hasPlacedChest = self.hasPlacedSpawner = False
        o = p.orientation
        self.steps = (b.maxZ - b.minZ + 1) if o in (se.NORTH, se.SOUTH) else (b.maxX - b.minX + 1)

    def post(self, ctx, lv, cb, rnd, ref):
        _POST[self.type](self, lv, rnd, cb)

    def generateMaybeBox(self, lv, cb, rnd, prob, x0, y0, z0, x1, y1, z1, edge, fill, skip, inside):  # noqa: N802
        self.maybe_box(lv, cb, rnd, prob, x0, y0, z0, x1, y1, z1, int(edge), int(fill), skip, inside)

    def maybeGenerateBlock(self, lv, cb, rnd, prob, x, y, z, s):           # noqa: N802
        if rnd.next_float() < prob:
            self.placeBlock(lv, s, x, y, z, cb)

    def air_box(self, lv, cb, x0, y0, z0, x1, y1, z1):
        a = _cave_air()
        self.generateBox(lv, cb, x0, y0, z0, x1, y1, z1, a, a, False)

    def generateSmallDoor(self, lv, rnd, cb, door, x, y, z):                 # noqa: N802
        pb = self.placeBlock
        sb = B("minecraft:stone_bricks")
        if door == OPENING:
            self.air_box(lv, cb, x, y, z, x + 2, y + 2, z)
        elif door == WOOD_DOOR:
            for a, b in ((0, 0), (0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0)):
                pb(lv, sb, x + a, y + b, z, cb)
            pb(lv, B("minecraft:oak_door"), x + 1, y, z, cb)
            pb(lv, B("minecraft:oak_door").setValue("half", "upper"), x + 1, y + 1, z, cb)
        elif door == GRATES:
            pb(lv, _cave_air(), x + 1, y, z, cb)
            pb(lv, _cave_air(), x + 1, y + 1, z, cb)
            pb(lv, _bars("west"), x, y, z, cb)
            pb(lv, _bars("west"), x, y + 1, z, cb)
            pb(lv, _bars("east", "west"), x, y + 2, z, cb)
            pb(lv, _bars("east", "west"), x + 1, y + 2, z, cb)
            pb(lv, _bars("east", "west"), x + 2, y + 2, z, cb)
            pb(lv, _bars("east"), x + 2, y + 1, z, cb)
            pb(lv, _bars("east"), x + 2, y, z, cb)
        else:
            for a, b in ((0, 0), (0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0)):
                pb(lv, sb, x + a, y + b, z, cb)
            pb(lv, B("minecraft:iron_door"), x + 1, y, z, cb)
            pb(lv, B("minecraft:iron_door").setValue("half", "upper"), x + 1, y + 1, z, cb)
            pb(lv, B("minecraft:stone_button").setValue("facing", D_NORTH), x + 2, y + 1, z + 1, cb)
            pb(lv, B("minecraft:stone_button").setValue("facing", D_SOUTH), x + 2, y + 1, z - 1, cb)

    def stone(self, lv, cb, rnd, x0, y0, z0, x1, y1, z1, skip):
        self.generateBox(lv, cb, x0, y0, z0, x1, y1, z1, skip, rnd, smooth_stone)

    def fill(self, lv, cb, x0, y0, z0, x1, y1, z1, s):
        self.generateBox(lv, cb, x0, y0, z0, x1, y1, z1, s, s, False)


# ── the pieces' postProcess ──────────────────────────────────────────────────
def _straight(p, lv, rnd, cb):
    p.stone(lv, cb, rnd, 0, 0, 0, 4, 4, 6, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 1, 1, 0)
    p.generateSmallDoor(lv, rnd, cb, OPENING, 1, 1, 6)
    et = B("minecraft:wall_torch").setValue("facing", D_EAST)
    wt = B("minecraft:wall_torch").setValue("facing", D_WEST)
    p.maybeGenerateBlock(lv, cb, rnd, F(0.1), 1, 2, 1, et)
    p.maybeGenerateBlock(lv, cb, rnd, F(0.1), 3, 2, 1, wt)
    p.maybeGenerateBlock(lv, cb, rnd, F(0.1), 1, 2, 5, et)
    p.maybeGenerateBlock(lv, cb, rnd, F(0.1), 3, 2, 5, wt)
    if p.ad & 1:                                   # leftChild
        p.air_box(lv, cb, 0, 1, 2, 0, 3, 4)
    if p.ad & 2:                                   # rightChild
        p.air_box(lv, cb, 4, 1, 2, 4, 3, 4)


def _prison(p, lv, rnd, cb):
    pb = p.placeBlock
    p.stone(lv, cb, rnd, 0, 0, 0, 8, 4, 10, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 1, 1, 0)
    p.air_box(lv, cb, 1, 1, 10, 3, 3, 10)
    p.stone(lv, cb, rnd, 4, 1, 1, 4, 3, 1, False)
    p.stone(lv, cb, rnd, 4, 1, 3, 4, 3, 3, False)
    p.stone(lv, cb, rnd, 4, 1, 7, 4, 3, 7, False)
    p.stone(lv, cb, rnd, 4, 1, 9, 4, 3, 9, False)
    for y in range(1, 4):
        pb(lv, _bars("north", "south"), 4, y, 4, cb)
        pb(lv, _bars("north", "south", "east"), 4, y, 5, cb)
        pb(lv, _bars("north", "south"), 4, y, 6, cb)
        pb(lv, _bars("west", "east"), 5, y, 5, cb)
        pb(lv, _bars("west", "east"), 6, y, 5, cb)
        pb(lv, _bars("west", "east"), 7, y, 5, cb)
    pb(lv, _bars("north", "south"), 4, 3, 2, cb)
    pb(lv, _bars("north", "south"), 4, 3, 8, cb)
    lo = B("minecraft:iron_door").setValue("facing", D_WEST)
    hi = lo.setValue("half", "upper")
    pb(lv, lo, 4, 1, 2, cb)
    pb(lv, hi, 4, 2, 2, cb)
    pb(lv, lo, 4, 1, 8, cb)
    pb(lv, hi, 4, 2, 8, cb)


def _turn(left):
    def f(p, lv, rnd, cb):
        p.stone(lv, cb, rnd, 0, 0, 0, 4, 4, 4, True)
        p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 1, 1, 0)
        ne = p.facing in (N, E)
        if ne == left:
            p.air_box(lv, cb, 0, 1, 1, 0, 3, 3)
        else:
            p.air_box(lv, cb, 4, 1, 1, 4, 3, 3)
    return f


def _crossing(p, lv, rnd, cb):
    pb = p.placeBlock
    p.stone(lv, cb, rnd, 0, 0, 0, 10, 6, 10, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 4, 1, 0)
    p.air_box(lv, cb, 4, 1, 10, 6, 3, 10)
    p.air_box(lv, cb, 0, 1, 4, 0, 3, 6)
    p.air_box(lv, cb, 10, 1, 4, 10, 3, 6)
    sb, sl = B("minecraft:stone_bricks"), B("minecraft:smooth_stone_slab")
    t = p.ad
    if t == 0:
        pb(lv, sb, 5, 1, 5, cb)
        pb(lv, sb, 5, 2, 5, cb)
        pb(lv, sb, 5, 3, 5, cb)
        pb(lv, B("minecraft:wall_torch").setValue("facing", D_WEST), 4, 3, 5, cb)
        pb(lv, B("minecraft:wall_torch").setValue("facing", D_EAST), 6, 3, 5, cb)
        pb(lv, B("minecraft:wall_torch").setValue("facing", D_SOUTH), 5, 3, 4, cb)
        pb(lv, B("minecraft:wall_torch").setValue("facing", D_NORTH), 5, 3, 6, cb)
        for x, z in ((4, 4), (4, 5), (4, 6), (6, 4), (6, 5), (6, 6), (5, 4), (5, 6)):
            pb(lv, sl, x, 1, z, cb)
    elif t == 1:
        for i in range(5):
            pb(lv, sb, 3, 1, 3 + i, cb)
            pb(lv, sb, 7, 1, 3 + i, cb)
            pb(lv, sb, 3 + i, 1, 3, cb)
            pb(lv, sb, 3 + i, 1, 7, cb)
        pb(lv, sb, 5, 1, 5, cb)
        pb(lv, sb, 5, 2, 5, cb)
        pb(lv, sb, 5, 3, 5, cb)
        pb(lv, B("minecraft:water"), 5, 4, 5, cb)
    elif t == 2:
        cs, pl = B("minecraft:cobblestone"), B("minecraft:oak_planks")
        for z in range(1, 10):
            pb(lv, cs, 1, 3, z, cb)
            pb(lv, cs, 9, 3, z, cb)
        for x in range(1, 10):
            pb(lv, cs, x, 3, 1, cb)
            pb(lv, cs, x, 3, 9, cb)
        for x, y, z in ((5, 1, 4), (5, 1, 6), (5, 3, 4), (5, 3, 6), (4, 1, 5), (6, 1, 5), (4, 3, 5), (6, 3, 5)):
            pb(lv, cs, x, y, z, cb)
        for y in range(1, 4):
            pb(lv, cs, 4, y, 4, cb)
            pb(lv, cs, 6, y, 4, cb)
            pb(lv, cs, 4, y, 6, cb)
            pb(lv, cs, 6, y, 6, cb)
        pb(lv, B("minecraft:wall_torch"), 5, 3, 5, cb)
        for z in range(2, 9):
            pb(lv, pl, 2, 3, z, cb)
            pb(lv, pl, 3, 3, z, cb)
            if z <= 3 or z >= 7:
                pb(lv, pl, 4, 3, z, cb)
                pb(lv, pl, 5, 3, z, cb)
                pb(lv, pl, 6, 3, z, cb)
            pb(lv, pl, 7, 3, z, cb)
            pb(lv, pl, 8, 3, z, cb)
        ld = B("minecraft:ladder").setValue("facing", D_WEST)
        pb(lv, ld, 9, 1, 3, cb)
        pb(lv, ld, 9, 2, 3, cb)
        pb(lv, ld, 9, 3, 3, cb)
        p.createChest(lv, cb, rnd, 3, 4, 8, None)


def _straight_stairs(p, lv, rnd, cb):
    p.stone(lv, cb, rnd, 0, 0, 0, 4, 10, 7, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 1, 7, 0)
    p.generateSmallDoor(lv, rnd, cb, OPENING, 1, 1, 7)
    st = B("minecraft:cobblestone_stairs").setValue("facing", D_SOUTH)
    sb = B("minecraft:stone_bricks")
    for i in range(6):
        for x in (1, 2, 3):
            p.placeBlock(lv, st, x, 6 - i, 1 + i, cb)
        if i >= 5:
            continue
        for x in (1, 2, 3):
            p.placeBlock(lv, sb, x, 5 - i, 1 + i, cb)


def _stairs(p, lv, rnd, cb):
    p.stone(lv, cb, rnd, 0, 0, 0, 4, 10, 4, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 1, 7, 0)
    p.generateSmallDoor(lv, rnd, cb, OPENING, 1, 1, 4)
    sb, sl = B("minecraft:stone_bricks"), B("minecraft:smooth_stone_slab")
    for s, x, y, z in ((sb, 2, 6, 1), (sb, 1, 5, 1), (sl, 1, 6, 1), (sb, 1, 5, 2), (sb, 1, 4, 3), (sl, 1, 5, 3),
                       (sb, 2, 4, 3), (sb, 3, 3, 3), (sl, 3, 4, 3), (sb, 3, 3, 2), (sb, 3, 2, 1), (sl, 3, 3, 1),
                       (sb, 2, 2, 1), (sb, 1, 1, 1), (sl, 1, 2, 1), (sb, 1, 1, 2), (sl, 1, 1, 3)):
        p.placeBlock(lv, s, x, y, z, cb)


def _five(p, lv, rnd, cb):
    p.stone(lv, cb, rnd, 0, 0, 0, 9, 8, 10, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 4, 3, 0)
    ll, lh, rl, rh = p.ad & 1, p.ad & 2, p.ad & 4, p.ad & 8
    if ll:
        p.air_box(lv, cb, 0, 3, 1, 0, 5, 3)
    if rl:
        p.air_box(lv, cb, 9, 3, 1, 9, 5, 3)
    if lh:
        p.air_box(lv, cb, 0, 5, 7, 0, 7, 9)
    if rh:
        p.air_box(lv, cb, 9, 5, 7, 9, 7, 9)
    p.air_box(lv, cb, 5, 1, 10, 7, 3, 10)
    p.stone(lv, cb, rnd, 1, 2, 1, 8, 2, 6, False)
    p.stone(lv, cb, rnd, 4, 1, 5, 4, 4, 9, False)
    p.stone(lv, cb, rnd, 8, 1, 5, 8, 4, 9, False)
    p.stone(lv, cb, rnd, 1, 4, 7, 3, 4, 9, False)
    p.stone(lv, cb, rnd, 1, 3, 5, 3, 3, 6, False)
    sl = B("minecraft:smooth_stone_slab")
    p.fill(lv, cb, 1, 3, 4, 3, 3, 4, sl)
    p.fill(lv, cb, 1, 4, 6, 3, 4, 6, sl)
    p.stone(lv, cb, rnd, 5, 1, 7, 7, 1, 8, False)
    p.fill(lv, cb, 5, 1, 9, 7, 1, 9, sl)
    p.fill(lv, cb, 5, 2, 7, 7, 2, 7, sl)
    p.fill(lv, cb, 4, 5, 7, 4, 5, 9, sl)
    p.fill(lv, cb, 8, 5, 7, 8, 5, 9, sl)
    p.fill(lv, cb, 5, 5, 7, 7, 5, 9, sl.setValue("type", "double"))
    p.placeBlock(lv, B("minecraft:wall_torch").setValue("facing", D_SOUTH), 6, 5, 6, cb)


def _chest_corridor(p, lv, rnd, cb):
    p.stone(lv, cb, rnd, 0, 0, 0, 4, 4, 6, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 1, 1, 0)
    p.generateSmallDoor(lv, rnd, cb, OPENING, 1, 1, 6)
    p.fill(lv, cb, 3, 1, 2, 3, 1, 4, B("minecraft:stone_bricks"))
    sl = B("minecraft:stone_brick_slab")
    p.placeBlock(lv, sl, 3, 1, 1, cb)
    p.placeBlock(lv, sl, 3, 1, 5, cb)
    p.placeBlock(lv, sl, 3, 2, 2, cb)
    p.placeBlock(lv, sl, 3, 2, 4, cb)
    for z in range(2, 5):
        p.placeBlock(lv, sl, 2, 1, z, cb)
    if not p.hasPlacedChest and p.inside(cb, p.getWorldPos(3, 2, 3)):
        p.hasPlacedChest = True
        p.createChest(lv, cb, rnd, 3, 2, 3, None)


def _library(p, lv, rnd, cb):
    pb = p.placeBlock
    tall = (p.bb[4] - p.bb[1] + 1) > 6
    h = 11 if tall else 6
    p.stone(lv, cb, rnd, 0, 0, 0, 13, h - 1, 14, True)
    p.generateSmallDoor(lv, rnd, cb, p.entryDoor, 4, 1, 0)
    web = B("minecraft:cobweb")
    p.generateMaybeBox(lv, cb, rnd, F(0.07), 2, 1, 1, 11, 4, 13, web, web, False, False)
    pl, bs = B("minecraft:oak_planks"), B("minecraft:bookshelf")
    for d in range(1, 14):
        if (d - 1) % 4 == 0:
            p.fill(lv, cb, 1, 1, d, 1, 4, d, pl)
            p.fill(lv, cb, 12, 1, d, 12, 4, d, pl)
            pb(lv, B("minecraft:wall_torch").setValue("facing", D_EAST), 2, 3, d, cb)
            pb(lv, B("minecraft:wall_torch").setValue("facing", D_WEST), 11, 3, d, cb)
            if not tall:
                continue
            p.fill(lv, cb, 1, 6, d, 1, 9, d, pl)
            p.fill(lv, cb, 12, 6, d, 12, 9, d, pl)
            continue
        p.fill(lv, cb, 1, 1, d, 1, 4, d, bs)
        p.fill(lv, cb, 12, 1, d, 12, 4, d, bs)
        if not tall:
            continue
        p.fill(lv, cb, 1, 6, d, 1, 9, d, bs)
        p.fill(lv, cb, 12, 6, d, 12, 9, d, bs)
    for d in range(3, 12, 2):
        p.fill(lv, cb, 3, 1, d, 4, 3, d, bs)
        p.fill(lv, cb, 6, 1, d, 7, 3, d, bs)
        p.fill(lv, cb, 9, 1, d, 10, 3, d, bs)
    if tall:
        p.fill(lv, cb, 1, 5, 1, 3, 5, 13, pl)
        p.fill(lv, cb, 10, 5, 1, 12, 5, 13, pl)
        p.fill(lv, cb, 4, 5, 1, 9, 5, 2, pl)
        p.fill(lv, cb, 4, 5, 12, 9, 5, 13, pl)
        pb(lv, pl, 9, 5, 11, cb)
        pb(lv, pl, 8, 5, 11, cb)
        pb(lv, pl, 9, 5, 10, cb)
        we, ns = _fence("west", "east"), _fence("north", "south")
        p.fill(lv, cb, 3, 6, 3, 3, 6, 11, ns)
        p.fill(lv, cb, 10, 6, 3, 10, 6, 9, ns)
        p.fill(lv, cb, 4, 6, 2, 9, 6, 2, we)
        p.fill(lv, cb, 4, 6, 12, 7, 6, 12, we)
        pb(lv, _fence("north", "east"), 3, 6, 2, cb)
        pb(lv, _fence("south", "east"), 3, 6, 12, cb)
        pb(lv, _fence("north", "west"), 10, 6, 2, cb)
        for i in range(3):
            pb(lv, _fence("south", "west"), 8 + i, 6, 12 - i, cb)
            if i == 2:
                continue
            pb(lv, _fence("north", "east"), 8 + i, 6, 11 - i, cb)
        ld = B("minecraft:ladder").setValue("facing", D_SOUTH)
        for y in range(1, 8):
            pb(lv, ld, 10, y, 13, cb)
        ef, wf = _fence("east"), _fence("west")
        pb(lv, ef, 6, 9, 7, cb)
        pb(lv, wf, 7, 9, 7, cb)
        pb(lv, ef, 6, 8, 7, cb)
        pb(lv, wf, 7, 8, 7, cb)
        nswe = ns.setValue("west", "true").setValue("east", "true")
        pb(lv, nswe, 6, 7, 7, cb)
        pb(lv, nswe, 7, 7, 7, cb)
        pb(lv, ef, 5, 7, 7, cb)
        pb(lv, wf, 8, 7, 7, cb)
        pb(lv, ef.setValue("north", "true"), 6, 7, 6, cb)
        pb(lv, ef.setValue("south", "true"), 6, 7, 8, cb)
        pb(lv, wf.setValue("north", "true"), 7, 7, 6, cb)
        pb(lv, wf.setValue("south", "true"), 7, 7, 8, cb)
        t = B("minecraft:torch")
        for x, z in ((5, 7), (8, 7), (6, 6), (6, 8), (7, 6), (7, 8)):
            pb(lv, t, x, 8, z, cb)
    p.createChest(lv, cb, rnd, 3, 3, 5, None)
    if tall:
        pb(lv, _cave_air(), 12, 9, 1, cb)
        p.createChest(lv, cb, rnd, 12, 8, 1, None)


def _portal(p, lv, rnd, cb):
    pb = p.placeBlock
    p.stone(lv, cb, rnd, 0, 0, 0, 10, 7, 15, False)
    p.generateSmallDoor(lv, rnd, cb, GRATES, 4, 1, 0)
    p.stone(lv, cb, rnd, 1, 6, 1, 1, 6, 14, False)
    p.stone(lv, cb, rnd, 9, 6, 1, 9, 6, 14, False)
    p.stone(lv, cb, rnd, 2, 6, 1, 8, 6, 2, False)
    p.stone(lv, cb, rnd, 2, 6, 14, 8, 6, 14, False)
    p.stone(lv, cb, rnd, 1, 1, 1, 2, 1, 4, False)
    p.stone(lv, cb, rnd, 8, 1, 1, 9, 1, 4, False)
    lava = B("minecraft:lava")
    p.fill(lv, cb, 1, 1, 1, 1, 1, 3, lava)
    p.fill(lv, cb, 9, 1, 1, 9, 1, 3, lava)
    p.stone(lv, cb, rnd, 3, 1, 8, 7, 1, 12, False)
    p.fill(lv, cb, 4, 1, 9, 6, 1, 11, lava)
    ns, we = _bars("north", "south"), _bars("west", "east")
    for z in range(3, 14, 2):
        p.fill(lv, cb, 0, 3, z, 0, 4, z, ns)
        p.fill(lv, cb, 10, 3, z, 10, 4, z, ns)
    for x in range(2, 9, 2):
        p.fill(lv, cb, x, 3, 15, x, 4, 15, we)
    st = B("minecraft:stone_brick_stairs").setValue("facing", D_NORTH)
    p.stone(lv, cb, rnd, 4, 1, 5, 6, 1, 7, False)
    p.stone(lv, cb, rnd, 4, 2, 6, 6, 2, 7, False)
    p.stone(lv, cb, rnd, 4, 3, 7, 6, 3, 7, False)
    for x in range(4, 7):
        pb(lv, st, x, 1, 4, cb)
        pb(lv, st, x, 2, 5, cb)
        pb(lv, st, x, 3, 6, cb)
    fr = B("minecraft:end_portal_frame")
    nf, sf, ef, wf = (fr.setValue("facing", d) for d in (D_NORTH, D_SOUTH, D_EAST, D_WEST))
    eyes = [rnd.next_float() > F(0.9) for _ in range(12)]
    spots = ((nf, 4, 8), (nf, 5, 8), (nf, 6, 8), (sf, 4, 12), (sf, 5, 12), (sf, 6, 12),
             (ef, 3, 9), (ef, 3, 10), (ef, 3, 11), (wf, 7, 9), (wf, 7, 10), (wf, 7, 11))
    for e, (s, x, z) in zip(eyes, spots):
        pb(lv, s.setValue("eye", "true" if e else "false"), x, 3, z, cb)
    if all(eyes):
        po = B("minecraft:end_portal")
        for z in (9, 10, 11):
            for x in (4, 5, 6):
                pb(lv, po, x, 3, z, cb)
    q = p.getWorldPos(5, 3, 6)
    if not p.hasPlacedSpawner and p.inside(cb, q):
        p.hasPlacedSpawner = True
        lv.set(*q, B("minecraft:spawner"))      # setEntityId(SILVERFISH, random): no draw


def _filler(p, lv, rnd, cb):
    sb, a = B("minecraft:stone_bricks"), _cave_air()
    for i in range(p.steps):
        for x in range(5):
            p.placeBlock(lv, sb, x, 0, i, cb)
        for y in range(1, 4):
            p.placeBlock(lv, sb, 0, y, i, cb)
            p.placeBlock(lv, a, 1, y, i, cb)
            p.placeBlock(lv, a, 2, y, i, cb)
            p.placeBlock(lv, a, 3, y, i, cb)
            p.placeBlock(lv, sb, 4, y, i, cb)
        for x in range(5):
            p.placeBlock(lv, sb, x, 4, i, cb)


_POST = {se.STRAIGHT: _straight, se.PRISON_HALL: _prison, se.LEFT_TURN: _turn(True), se.RIGHT_TURN: _turn(False),
         se.ROOM_CROSSING: _crossing, se.STRAIGHT_STAIRS_DOWN: _straight_stairs, se.STAIRS_DOWN: _stairs,
         se.FIVE_CROSSING: _five, se.CHEST_CORRIDOR: _chest_corridor, se.LIBRARY: _library,
         se.PORTAL_ROOM: _portal, se.FILLER_CORRIDOR: _filler}


# ── the starts ───────────────────────────────────────────────────────────────
class Strongholds:
    """The strongholds of a world (cubiomes' positions, the rings as far as needed), their pieces (cached)."""
    REACH = 128                     # the pieces stay within 112 blocks of the start (+ their size)

    def __init__(self, sw):
        self.sw = sw
        self._pos = None
        self._n = 0
        self._lay = {}

    def positions(self, x, z):
        d = (x * x + z * z) ** 0.5 + 3 * self.REACH
        need = 128
        for i, lim in enumerate((2816, 5888, 8960, 12032, 15104, 18176, 21248)):
            if d < lim:
                need = (3, 9, 19, 34, 52, 73, 97)[i]
                break
        if self._pos is None or self._n < need:
            try:
                self._pos = list(self.sw.lib().find_strongholds(max_count=need))
            except Exception:          # noqa: BLE001
                self._pos = []
            self._n = need
        return self._pos

    def pieces(self, bx, bz):
        k = (bx >> 4, bz >> 4)
        v = self._lay.get(k)
        if v is None:
            mc = self.sw.mc
            gen, rng = se._generate_full_bfs(self.sw.seed, k[0], k[1], pre118=se._use_old_filler(mc))
            sea, miny = se._sea_min_for_mc(mc)
            dy = se._move_below_sea_level(gen, rng, sea, miny, 10, se._inflate_for_mc(mc))
            v = self._lay[k] = [SPiece(p, dy) for p in gen.pieces]
        return v

    def near(self, cx, cz, margin=0):
        """[pieces] of the strongholds with a piece within `margin` blocks of chunk (cx, cz)."""
        x0, z0 = cx * 16 - margin, cz * 16 - margin
        x1, z1 = cx * 16 + 15 + margin, cz * 16 + 15 + margin
        out = []
        for bx, bz in self.positions(cx * 16, cz * 16):
            if abs(bx - cx * 16) > self.REACH + margin + 16 or abs(bz - cz * 16) > self.REACH + margin + 16:
                continue
            ps = self.pieces(bx, bz)
            if any(p.bb[0] <= x1 and p.bb[3] >= x0 and p.bb[2] <= z1 and p.bb[5] >= z0 for p in ps):
                out.append(ps)
        return out

    def rigids(self, cx, cz):
        """Beardifier rigids (terrain adaptation bury, ground level delta 0) of the pieces close to the chunk."""
        out = []
        for ps in self.near(cx, cz, 12):
            x0, z0 = cx * 16 - 12, cz * 16 - 12
            for p in ps:
                b = p.bb
                if b[0] <= x0 + 39 and b[3] >= x0 and b[2] <= z0 + 39 and b[5] >= z0:
                    out.append((b[0], b[1], b[2], b[3], b[4], b[5], 0, 0))
        return out

    def place(self, lv, cx, cz, rnd, cb):
        """StructureStart.placeInChunk of each stronghold meeting the chunk."""
        for ps in self.near(cx, cz):
            for p in ps:
                b = p.bb
                if b[0] <= cb[3] and b[3] >= cb[0] and b[2] <= cb[5] and b[5] >= cb[2] \
                        and b[1] <= cb[4] and b[4] >= cb[1]:
                    p.post(None, lv, cb, rnd, None)
