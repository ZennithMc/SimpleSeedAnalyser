"""struct3d_scattered.py — (27/11) the scattered features built by their own code (ScatteredFeaturePiece, 26.2):
the desert pyramid (+ its suspicious sand, DesertPyramidStructure.afterPlace), the jungle temple and the swamp hut.
The piece methods are transcribed from the game's code (tools: a Java → Python pass over the decompiled pieces, then
checked by hand): same calls, same order, same randoms (the decoration random of the chunk; the world gen region's
random for the pyramid's cellar; the positional randoms of the world seed).
"""
from __future__ import annotations

from blocks3d import PALETTE as P, F_AIR, transform as btransform
from deco_core import f32 as F, HM_MBNL
from struct3d_legacy import Piece, N, S, W, E
import mcnoise
import struct3d as S3

D_NORTH, D_SOUTH, D_WEST, D_EAST, D_UP, D_DOWN = "north", "south", "west", "east", "up", "down"


class St(int):
    """A block state id with the game's BlockState calls used by the pieces."""
    def setValue(self, k, v):                   # noqa: N802
        return St(P.with_prop(int(self), k, v))

    def rotate(self, r):
        return St(btransform(int(self), r, 0))


_B = {}


def B(n):
    v = _B.get(n)
    if v is None:
        v = _B[n] = St(P.state(n))
    return v


def jrange(a, b, k):
    return range(a, b, k)


class Dir:
    def __init__(self, name, d2, sx, sz, facing):
        self.name, self.d2, self.sx, self.sz, self.facing = name, d2, sx, sz, facing

    def get2DDataValue(self):                   # noqa: N802
        return self.d2

    def getStepX(self):                         # noqa: N802
        return self.sx

    def getStepZ(self):                         # noqa: N802
        return self.sz


HORIZONTAL_DIRS = (Dir("north", 2, 0, -1, N), Dir("east", 3, 1, 0, E), Dir("south", 0, 0, 1, S),
                   Dir("west", 1, -1, 0, W))


def _air(s):
    return bool(P.flags[s] & F_AIR)


def _replaceable(s):
    n = P.block[s]
    return _air(s) or n in ("minecraft:water", "minecraft:lava", "minecraft:glow_lichen", "minecraft:seagrass",
                            "minecraft:tall_seagrass")


def region_random(seed, cx, cz):
    """WorldGenRegion.getRandom(): the factory "minecraft:worldgen_region_random" at the chunk's origin."""
    f = mcnoise.Xoro.from_seed(seed).fork_positional().factory("minecraft:worldgen_region_random")
    return mcnoise.Xoro(S3.mth_seed(cx * 16, 0, cz * 16) ^ f.lo, f.hi)


def world_positional(seed, x, y, z):
    """RandomSource.createThreadLocalInstance(seed).forkPositional().at(x, y, z) (LegacyRandomSource)."""
    from deco_core import LRand
    return LRand(S3.mth_seed(x, y, z) ^ LRand(seed).next_long())


class ScatteredPiece(Piece):
    """ScatteredFeaturePiece + the StructurePiece helpers the pieces call (under the game's names)."""

    def __init__(self, rnd, west, floor, north, width, height, depth):
        d = HORIZONTAL_DIRS[rnd.next_int(4)]
        if d.name in ("north", "south"):
            box = (west, floor, north, west + width - 1, floor + height - 1, north + depth - 1)
        else:
            box = (west, floor, north, west + depth - 1, floor + height - 1, north + width - 1)
        super().__init__(box, d.facing)
        self.width, self.height, self.depth = width, height, depth
        self.heightPosition = -1

    def post(self, ctx, lv, cb, rnd, ref):
        self.postProcess(lv, None, None, rnd, cb, None, ref)

    # StructurePiece
    def getWorldPos(self, x, y, z):             # noqa: N802
        return self.wpos(x, y, z)

    def getWorldX(self, x, z):                  # noqa: N802
        return self.wpos(x, 0, z)[0]

    def getWorldY(self, y):                     # noqa: N802
        return self.wpos(0, y, 0)[1]

    def getWorldZ(self, x, z):                  # noqa: N802
        return self.wpos(x, 0, z)[2]

    def placeBlock(self, lv, s, x, y, z, cb):   # noqa: N802
        self.place(lv, int(s), x, y, z, cb)

    def getBlock(self, lv, x, y, z, cb):        # noqa: N802
        return self.get(lv, x, y, z, cb)

    def generateBox(self, lv, cb, x0, y0, z0, x1, y1, z1, a, b, c):     # noqa: N802
        if isinstance(a, bool):                 # (skipAir, random, selector)
            skip, rnd, sel = a, b, c
            for y in range(y0, y1 + 1):
                for x in range(x0, x1 + 1):
                    for z in range(z0, z1 + 1):
                        if skip and _air(self.get(lv, x, y, z, cb)):
                            continue
                        s = sel(rnd, x, y, z, y in (y0, y1) or x in (x0, x1) or z in (z0, z1))
                        self.place(lv, int(s), x, y, z, cb)
            return
        self.box(lv, cb, x0, y0, z0, x1, y1, z1, int(a), int(b), c)

    def generateAirBox(self, lv, cb, x0, y0, z0, x1, y1, z1):           # noqa: N802
        air = B("minecraft:air")
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                for z in range(z0, z1 + 1):
                    self.place(lv, air, x, y, z, cb)

    def fillColumnDown(self, lv, s, x, y, z, cb):                       # noqa: N802
        p = self.wpos(x, y, z)
        if not self.inside(cb, p):
            return
        px, py, pz = p
        while _replaceable(lv.get(px, py, pz)) and py > -64 + 1:
            lv.set(px, py, pz, int(s))
            py -= 1

    def createChest(self, lv, cb, rnd, x, y, z, table):                 # noqa: N802
        p = self.wpos(x, y, z)
        if not self.inside(cb, p) or P.block[lv.get(*p)] == "minecraft:chest":
            return False
        from deco_cave import reorient_chest
        lv.set(*p, reorient_chest(lv, p, P.state("minecraft:chest")))
        rnd.next_long()
        return True

    def createDispenser(self, lv, cb, rnd, x, y, z, facing, table):     # noqa: N802
        p = self.wpos(x, y, z)
        if self.inside(cb, p) and P.block[lv.get(*p)] != "minecraft:dispenser":
            self.placeBlock(lv, B("minecraft:dispenser").setValue("facing", facing), x, y, z, cb)
            if P.block[lv.get(*p)] == "minecraft:dispenser":
                rnd.next_long()
            return True
        return False

    # ScatteredFeaturePiece
    def updateAverageGroundHeight(self, lv, cb, offset):                # noqa: N802
        if self.heightPosition >= 0:
            return True
        total = count = 0
        b = self.bb
        for z in range(b[2], b[5] + 1):
            for x in range(b[0], b[3] + 1):
                if not self.inside(cb, (x, 64, z)):
                    continue
                total += lv.height(HM_MBNL, x, z)
                count += 1
        if count == 0:
            return False
        self.heightPosition = int(total / count)
        dy = self.heightPosition - b[1] + offset
        b[1] += dy
        b[4] += dy
        return True

    def updateHeightPositionToLowestGroundHeight(self, lv, offset):     # noqa: N802
        if self.heightPosition >= 0:
            return True
        low = 320 + 1
        b = self.bb
        found = False
        for z in range(b[2], b[5] + 1):
            for x in range(b[0], b[3] + 1):
                low = min(low, lv.height(HM_MBNL, x, z))
                found = True
        if not found:
            return False
        self.heightPosition = low
        dy = self.heightPosition - b[1] + offset
        b[1] += dy
        b[4] += dy
        return True


class SwampHutPiece(ScatteredPiece):
    def __init__(self, rnd, west, north):
        super().__init__(rnd, west, 64, north, 7, 7, 9)

    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):
        if not self.updateAverageGroundHeight(lv, cb, 0):
            return
        self.generateBox(lv, cb, 1, 1, 1, 5, 1, 7, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 1, 4, 2, 5, 4, 7, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 2, 1, 0, 4, 1, 0, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 2, 2, 2, 3, 3, 2, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 1, 2, 3, 1, 3, 6, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 5, 2, 3, 5, 3, 6, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 2, 2, 7, 4, 3, 7, B("minecraft:spruce_planks"), B("minecraft:spruce_planks"), False)
        self.generateBox(lv, cb, 1, 0, 2, 1, 3, 2, B("minecraft:oak_log"), B("minecraft:oak_log"), False)
        self.generateBox(lv, cb, 5, 0, 2, 5, 3, 2, B("minecraft:oak_log"), B("minecraft:oak_log"), False)
        self.generateBox(lv, cb, 1, 0, 7, 1, 3, 7, B("minecraft:oak_log"), B("minecraft:oak_log"), False)
        self.generateBox(lv, cb, 5, 0, 7, 5, 3, 7, B("minecraft:oak_log"), B("minecraft:oak_log"), False)
        self.placeBlock(lv, B("minecraft:oak_fence"), 2, 3, 2, cb)
        self.placeBlock(lv, B("minecraft:oak_fence"), 3, 3, 7, cb)
        self.placeBlock(lv, B("minecraft:air"), 1, 3, 4, cb)
        self.placeBlock(lv, B("minecraft:air"), 5, 3, 4, cb)
        self.placeBlock(lv, B("minecraft:air"), 5, 3, 5, cb)
        self.placeBlock(lv, B("minecraft:potted_red_mushroom"), 1, 3, 5, cb)
        self.placeBlock(lv, B("minecraft:crafting_table"), 3, 2, 6, cb)
        self.placeBlock(lv, B("minecraft:cauldron"), 4, 2, 6, cb)
        self.placeBlock(lv, B("minecraft:oak_fence"), 1, 2, 1, cb)
        self.placeBlock(lv, B("minecraft:oak_fence"), 5, 2, 1, cb)
        northStairs = B("minecraft:spruce_stairs").setValue("facing", D_NORTH)
        eastStairs = B("minecraft:spruce_stairs").setValue("facing", D_EAST)
        westStairs = B("minecraft:spruce_stairs").setValue("facing", D_WEST)
        southStairs = B("minecraft:spruce_stairs").setValue("facing", D_SOUTH)
        self.generateBox(lv, cb, 0, 4, 1, 6, 4, 1, northStairs, northStairs, False)
        self.generateBox(lv, cb, 0, 4, 2, 0, 4, 7, eastStairs, eastStairs, False)
        self.generateBox(lv, cb, 6, 4, 2, 6, 4, 7, westStairs, westStairs, False)
        self.generateBox(lv, cb, 0, 4, 8, 6, 4, 8, southStairs, southStairs, False)
        self.placeBlock(lv, northStairs.setValue("shape", "outer_right"), 0, 4, 1, cb)
        self.placeBlock(lv, northStairs.setValue("shape", "outer_left"), 6, 4, 1, cb)
        self.placeBlock(lv, southStairs.setValue("shape", "outer_left"), 0, 4, 8, cb)
        self.placeBlock(lv, southStairs.setValue("shape", "outer_right"), 6, 4, 8, cb)
        for z in jrange(2, 7 + 1, 5):
            for x in jrange(1, 5 + 1, 4):
                self.fillColumnDown(lv, B("minecraft:oak_log"), x, -1, z, cb)

def _moss_stone(rnd, x, y, z, edge):
    """JungleTemplePiece.MossStoneSelector."""
    return B("minecraft:cobblestone") if rnd.next_float() < F(0.4) else B("minecraft:mossy_cobblestone")


STONE_SELECTOR = _moss_stone


class JungleTemplePiece(ScatteredPiece):
    def __init__(self, rnd, west, north):
        super().__init__(rnd, west, 64, north, 12, 10, 15)
        self.placedMainChest = self.placedHiddenChest = self.placedTrap1 = self.placedTrap2 = False

    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):
        if not self.updateAverageGroundHeight(lv, cb, 0):
            return
        self.generateBox(lv, cb, 0, -4, 0, self.width - 1, 0, self.depth - 1, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 1, 2, 9, 2, 2, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 1, 12, 9, 2, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 1, 3, 2, 2, 11, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 9, 1, 3, 9, 2, 11, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 1, 3, 1, 10, 6, 1, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 1, 3, 13, 10, 6, 13, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 1, 3, 2, 1, 6, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 10, 3, 2, 10, 6, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 3, 2, 9, 3, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 6, 2, 9, 6, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 3, 7, 3, 8, 7, 11, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 4, 8, 4, 7, 8, 10, False, rnd, STONE_SELECTOR)
        self.generateAirBox(lv, cb, 3, 1, 3, 8, 2, 11)
        self.generateAirBox(lv, cb, 4, 3, 6, 7, 3, 9)
        self.generateAirBox(lv, cb, 2, 4, 2, 9, 5, 12)
        self.generateAirBox(lv, cb, 4, 6, 5, 7, 6, 9)
        self.generateAirBox(lv, cb, 5, 7, 6, 6, 7, 8)
        self.generateAirBox(lv, cb, 5, 1, 2, 6, 2, 2)
        self.generateAirBox(lv, cb, 5, 2, 12, 6, 2, 12)
        self.generateAirBox(lv, cb, 5, 5, 1, 6, 5, 1)
        self.generateAirBox(lv, cb, 5, 5, 13, 6, 5, 13)
        self.placeBlock(lv, B("minecraft:air"), 1, 5, 5, cb)
        self.placeBlock(lv, B("minecraft:air"), 10, 5, 5, cb)
        self.placeBlock(lv, B("minecraft:air"), 1, 5, 9, cb)
        self.placeBlock(lv, B("minecraft:air"), 10, 5, 9, cb)
        for z2 in jrange(0, 14 + 1, 14):
            self.generateBox(lv, cb, 2, 4, z2, 2, 5, z2, False, rnd, STONE_SELECTOR)
            self.generateBox(lv, cb, 4, 4, z2, 4, 5, z2, False, rnd, STONE_SELECTOR)
            self.generateBox(lv, cb, 7, 4, z2, 7, 5, z2, False, rnd, STONE_SELECTOR)
            self.generateBox(lv, cb, 9, 4, z2, 9, 5, z2, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 5, 6, 0, 6, 6, 0, False, rnd, STONE_SELECTOR)
        for x in jrange(0, 11 + 1, 11):
            for z3 in jrange(2, 12 + 1, 2):
                self.generateBox(lv, cb, x, 4, z3, x, 5, z3, False, rnd, STONE_SELECTOR)
            self.generateBox(lv, cb, x, 6, 5, x, 6, 5, False, rnd, STONE_SELECTOR)
            self.generateBox(lv, cb, x, 6, 9, x, 6, 9, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 7, 2, 2, 9, 2, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 9, 7, 2, 9, 9, 2, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, 7, 12, 2, 9, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 9, 7, 12, 9, 9, 12, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 4, 9, 4, 4, 9, 4, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 7, 9, 4, 7, 9, 4, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 4, 9, 10, 4, 9, 10, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 7, 9, 10, 7, 9, 10, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 5, 9, 7, 6, 9, 7, False, rnd, STONE_SELECTOR)
        eastStairs = B("minecraft:cobblestone_stairs").setValue("facing", D_EAST)
        westStairs = B("minecraft:cobblestone_stairs").setValue("facing", D_WEST)
        southStairs = B("minecraft:cobblestone_stairs").setValue("facing", D_SOUTH)
        northStairs = B("minecraft:cobblestone_stairs").setValue("facing", D_NORTH)
        self.placeBlock(lv, northStairs, 5, 9, 6, cb)
        self.placeBlock(lv, northStairs, 6, 9, 6, cb)
        self.placeBlock(lv, southStairs, 5, 9, 8, cb)
        self.placeBlock(lv, southStairs, 6, 9, 8, cb)
        self.placeBlock(lv, northStairs, 4, 0, 0, cb)
        self.placeBlock(lv, northStairs, 5, 0, 0, cb)
        self.placeBlock(lv, northStairs, 6, 0, 0, cb)
        self.placeBlock(lv, northStairs, 7, 0, 0, cb)
        self.placeBlock(lv, northStairs, 4, 1, 8, cb)
        self.placeBlock(lv, northStairs, 4, 2, 9, cb)
        self.placeBlock(lv, northStairs, 4, 3, 10, cb)
        self.placeBlock(lv, northStairs, 7, 1, 8, cb)
        self.placeBlock(lv, northStairs, 7, 2, 9, cb)
        self.placeBlock(lv, northStairs, 7, 3, 10, cb)
        self.generateBox(lv, cb, 4, 1, 9, 4, 1, 9, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 7, 1, 9, 7, 1, 9, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 4, 1, 10, 7, 2, 10, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 5, 4, 5, 6, 4, 5, False, rnd, STONE_SELECTOR)
        self.placeBlock(lv, eastStairs, 4, 4, 5, cb)
        self.placeBlock(lv, westStairs, 7, 4, 5, cb)
        for i in jrange(0, 4, 1):
            self.placeBlock(lv, southStairs, 5, 0 - i, 6 + i, cb)
            self.placeBlock(lv, southStairs, 6, 0 - i, 6 + i, cb)
            self.generateAirBox(lv, cb, 5, 0 - i, 7 + i, 6, 0 - i, 9 + i)
        self.generateAirBox(lv, cb, 1, -3, 12, 10, -1, 13)
        self.generateAirBox(lv, cb, 1, -3, 1, 3, -1, 13)
        self.generateAirBox(lv, cb, 1, -3, 1, 9, -1, 5)
        for z in jrange(1, 13 + 1, 2):
            self.generateBox(lv, cb, 1, -3, z, 1, -2, z, False, rnd, STONE_SELECTOR)
        for z in jrange(2, 12 + 1, 2):
            self.generateBox(lv, cb, 1, -1, z, 3, -1, z, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 2, -2, 1, 5, -2, 1, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 7, -2, 1, 9, -2, 1, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 6, -3, 1, 6, -3, 1, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 6, -1, 1, 6, -1, 1, False, rnd, STONE_SELECTOR)
        self.placeBlock(lv, (B("minecraft:tripwire_hook").setValue("facing", D_EAST)).setValue("attached", "True"), 1, -3, 8, cb)
        self.placeBlock(lv, (B("minecraft:tripwire_hook").setValue("facing", D_WEST)).setValue("attached", "True"), 4, -3, 8, cb)
        self.placeBlock(lv, ((B("minecraft:tripwire").setValue("east", "True")).setValue("west", "True")).setValue("attached", "True"), 2, -3, 8, cb)
        self.placeBlock(lv, ((B("minecraft:tripwire").setValue("east", "True")).setValue("west", "True")).setValue("attached", "True"), 3, -3, 8, cb)
        redstoneWireNS = (B("minecraft:redstone_wire").setValue("north", "side")).setValue("south", "side")
        self.placeBlock(lv, redstoneWireNS, 5, -3, 7, cb)
        self.placeBlock(lv, redstoneWireNS, 5, -3, 6, cb)
        self.placeBlock(lv, redstoneWireNS, 5, -3, 5, cb)
        self.placeBlock(lv, redstoneWireNS, 5, -3, 4, cb)
        self.placeBlock(lv, redstoneWireNS, 5, -3, 3, cb)
        self.placeBlock(lv, redstoneWireNS, 5, -3, 2, cb)
        self.placeBlock(lv, (B("minecraft:redstone_wire").setValue("north", "side")).setValue("west", "side"), 5, -3, 1, cb)
        self.placeBlock(lv, (B("minecraft:redstone_wire").setValue("east", "side")).setValue("west", "side"), 4, -3, 1, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 3, -3, 1, cb)
        if not self.placedTrap1:
            self.placedTrap1 = self.createDispenser(lv, cb, rnd, 3, -2, 1, D_NORTH, None)
        self.placeBlock(lv, B("minecraft:vine").setValue("south", "True"), 3, -2, 2, cb)
        self.placeBlock(lv, (B("minecraft:tripwire_hook").setValue("facing", D_NORTH)).setValue("attached", "True"), 7, -3, 1, cb)
        self.placeBlock(lv, (B("minecraft:tripwire_hook").setValue("facing", D_SOUTH)).setValue("attached", "True"), 7, -3, 5, cb)
        self.placeBlock(lv, ((B("minecraft:tripwire").setValue("north", "True")).setValue("south", "True")).setValue("attached", "True"), 7, -3, 2, cb)
        self.placeBlock(lv, ((B("minecraft:tripwire").setValue("north", "True")).setValue("south", "True")).setValue("attached", "True"), 7, -3, 3, cb)
        self.placeBlock(lv, ((B("minecraft:tripwire").setValue("north", "True")).setValue("south", "True")).setValue("attached", "True"), 7, -3, 4, cb)
        self.placeBlock(lv, (B("minecraft:redstone_wire").setValue("east", "side")).setValue("west", "side"), 8, -3, 6, cb)
        self.placeBlock(lv, (B("minecraft:redstone_wire").setValue("west", "side")).setValue("south", "side"), 9, -3, 6, cb)
        self.placeBlock(lv, (B("minecraft:redstone_wire").setValue("north", "side")).setValue("south", "up"), 9, -3, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 9, -3, 4, cb)
        self.placeBlock(lv, redstoneWireNS, 9, -2, 4, cb)
        if not self.placedTrap2:
            self.placedTrap2 = self.createDispenser(lv, cb, rnd, 9, -2, 3, D_WEST, None)
        self.placeBlock(lv, B("minecraft:vine").setValue("east", "True"), 8, -1, 3, cb)
        self.placeBlock(lv, B("minecraft:vine").setValue("east", "True"), 8, -2, 3, cb)
        if not self.placedMainChest:
            self.placedMainChest = self.createChest(lv, cb, rnd, 8, -3, 3, None)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 9, -3, 2, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 8, -3, 1, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 4, -3, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 5, -2, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 5, -1, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 6, -3, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 7, -2, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 7, -1, 5, cb)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 8, -3, 5, cb)
        self.generateBox(lv, cb, 9, -1, 1, 9, -1, 5, False, rnd, STONE_SELECTOR)
        self.generateAirBox(lv, cb, 8, -3, 8, 10, -1, 10)
        self.placeBlock(lv, B("minecraft:chiseled_stone_bricks"), 8, -2, 11, cb)
        self.placeBlock(lv, B("minecraft:chiseled_stone_bricks"), 9, -2, 11, cb)
        self.placeBlock(lv, B("minecraft:chiseled_stone_bricks"), 10, -2, 11, cb)
        lever = (B("minecraft:lever").setValue("facing", D_NORTH)).setValue("face", "wall")
        self.placeBlock(lv, lever, 8, -2, 12, cb)
        self.placeBlock(lv, lever, 9, -2, 12, cb)
        self.placeBlock(lv, lever, 10, -2, 12, cb)
        self.generateBox(lv, cb, 8, -3, 8, 8, -3, 10, False, rnd, STONE_SELECTOR)
        self.generateBox(lv, cb, 10, -3, 8, 10, -3, 10, False, rnd, STONE_SELECTOR)
        self.placeBlock(lv, B("minecraft:mossy_cobblestone"), 10, -2, 9, cb)
        self.placeBlock(lv, redstoneWireNS, 8, -2, 9, cb)
        self.placeBlock(lv, redstoneWireNS, 8, -2, 10, cb)
        self.placeBlock(lv, (((B("minecraft:redstone_wire").setValue("north", "side")).setValue("south", "side")).setValue("east", "side")).setValue("west", "side"), 10, -1, 9, cb)
        self.placeBlock(lv, B("minecraft:sticky_piston").setValue("facing", D_UP), 9, -2, 8, cb)
        self.placeBlock(lv, B("minecraft:sticky_piston").setValue("facing", D_WEST), 10, -2, 8, cb)
        self.placeBlock(lv, B("minecraft:sticky_piston").setValue("facing", D_WEST), 10, -1, 8, cb)
        self.placeBlock(lv, B("minecraft:repeater").setValue("facing", D_NORTH), 10, -2, 10, cb)
        if not self.placedHiddenChest:
            self.placedHiddenChest = self.createChest(lv, cb, rnd, 9, -3, 10, None)


class DesertPyramidPiece(ScatteredPiece):
    def __init__(self, rnd, west, north):
        super().__init__(rnd, west, 64, north, 21, 15, 21)
        self.hasPlacedChest = [False] * 4
        self.potentialSuspiciousSandWorldPositions = []
        self.randomCollapsedRoofPos = (0, 0, 0)

    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):
        if not self.updateHeightPositionToLowestGroundHeight(lv, -rnd.next_int(3)):
            return
        self.generateBox(lv, cb, 0, -4, 0, self.width - 1, 0, self.depth - 1, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        for pos in jrange(1, 9 + 1, 1):
            self.generateBox(lv, cb, pos, pos, pos, self.width - 1 - pos, pos, self.depth - 1 - pos, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
            self.generateBox(lv, cb, pos + 1, pos, pos + 1, self.width - 2 - pos, pos, self.depth - 2 - pos, B("minecraft:air"), B("minecraft:air"), False)
        for x2 in jrange(0, self.width, 1):
            for z in jrange(0, self.depth, 1):
                self.fillColumnDown(lv, B("minecraft:sandstone"), x2, -5, z, cb)
        northStairs = B("minecraft:sandstone_stairs").setValue("facing", D_NORTH)
        southStairs = B("minecraft:sandstone_stairs").setValue("facing", D_SOUTH)
        eastStairs = B("minecraft:sandstone_stairs").setValue("facing", D_EAST)
        westStairs = B("minecraft:sandstone_stairs").setValue("facing", D_WEST)
        self.generateBox(lv, cb, 0, 0, 0, 4, 9, 4, B("minecraft:sandstone"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 1, 10, 1, 3, 10, 3, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.placeBlock(lv, northStairs, 2, 10, 0, cb)
        self.placeBlock(lv, southStairs, 2, 10, 4, cb)
        self.placeBlock(lv, eastStairs, 0, 10, 2, cb)
        self.placeBlock(lv, westStairs, 4, 10, 2, cb)
        self.generateBox(lv, cb, self.width - 5, 0, 0, self.width - 1, 9, 4, B("minecraft:sandstone"), B("minecraft:air"), False)
        self.generateBox(lv, cb, self.width - 4, 10, 1, self.width - 2, 10, 3, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.placeBlock(lv, northStairs, self.width - 3, 10, 0, cb)
        self.placeBlock(lv, southStairs, self.width - 3, 10, 4, cb)
        self.placeBlock(lv, eastStairs, self.width - 5, 10, 2, cb)
        self.placeBlock(lv, westStairs, self.width - 1, 10, 2, cb)
        self.generateBox(lv, cb, 8, 0, 0, 12, 4, 4, B("minecraft:sandstone"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 9, 1, 0, 11, 3, 4, B("minecraft:air"), B("minecraft:air"), False)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 9, 1, 1, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 9, 2, 1, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 9, 3, 1, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 10, 3, 1, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 11, 3, 1, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 11, 2, 1, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 11, 1, 1, cb)
        self.generateBox(lv, cb, 4, 1, 1, 8, 3, 3, B("minecraft:sandstone"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 4, 1, 2, 8, 2, 2, B("minecraft:air"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 12, 1, 1, 16, 3, 3, B("minecraft:sandstone"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 12, 1, 2, 16, 2, 2, B("minecraft:air"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 5, 4, 5, self.width - 6, 4, self.depth - 6, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, 9, 4, 9, 11, 4, 11, B("minecraft:air"), B("minecraft:air"), False)
        self.generateBox(lv, cb, 8, 1, 8, 8, 3, 8, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, 12, 1, 8, 12, 3, 8, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, 8, 1, 12, 8, 3, 12, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, 12, 1, 12, 12, 3, 12, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, 1, 1, 5, 4, 4, 11, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, self.width - 5, 1, 5, self.width - 2, 4, 11, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, 6, 7, 9, 6, 7, 11, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, self.width - 7, 7, 9, self.width - 7, 7, 11, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, 5, 5, 9, 5, 7, 11, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, self.width - 6, 5, 9, self.width - 6, 7, 11, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.placeBlock(lv, B("minecraft:air"), 5, 5, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), 5, 6, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), 6, 6, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), self.width - 6, 5, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), self.width - 6, 6, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), self.width - 7, 6, 10, cb)
        self.generateBox(lv, cb, 2, 4, 4, 2, 6, 4, B("minecraft:air"), B("minecraft:air"), False)
        self.generateBox(lv, cb, self.width - 3, 4, 4, self.width - 3, 6, 4, B("minecraft:air"), B("minecraft:air"), False)
        self.placeBlock(lv, northStairs, 2, 4, 5, cb)
        self.placeBlock(lv, northStairs, 2, 3, 4, cb)
        self.placeBlock(lv, northStairs, self.width - 3, 4, 5, cb)
        self.placeBlock(lv, northStairs, self.width - 3, 3, 4, cb)
        self.generateBox(lv, cb, 1, 1, 3, 2, 2, 3, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, self.width - 3, 1, 3, self.width - 2, 2, 3, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.placeBlock(lv, B("minecraft:sandstone"), 1, 1, 2, cb)
        self.placeBlock(lv, B("minecraft:sandstone"), self.width - 2, 1, 2, cb)
        self.placeBlock(lv, B("minecraft:sandstone_slab"), 1, 2, 2, cb)
        self.placeBlock(lv, B("minecraft:sandstone_slab"), self.width - 2, 2, 2, cb)
        self.placeBlock(lv, westStairs, 2, 1, 2, cb)
        self.placeBlock(lv, eastStairs, self.width - 3, 1, 2, cb)
        self.generateBox(lv, cb, 4, 3, 5, 4, 3, 17, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, self.width - 5, 3, 5, self.width - 5, 3, 17, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, 3, 1, 5, 4, 2, 16, B("minecraft:air"), B("minecraft:air"), False)
        self.generateBox(lv, cb, self.width - 6, 1, 5, self.width - 5, 2, 16, B("minecraft:air"), B("minecraft:air"), False)
        for z in jrange(5, 17 + 1, 2):
            self.placeBlock(lv, B("minecraft:cut_sandstone"), 4, 1, z, cb)
            self.placeBlock(lv, B("minecraft:chiseled_sandstone"), 4, 2, z, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), self.width - 5, 1, z, cb)
            self.placeBlock(lv, B("minecraft:chiseled_sandstone"), self.width - 5, 2, z, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 10, 0, 7, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 10, 0, 8, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 9, 0, 9, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 11, 0, 9, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 8, 0, 10, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 12, 0, 10, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 7, 0, 10, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 13, 0, 10, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 9, 0, 11, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 11, 0, 11, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 10, 0, 12, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 10, 0, 13, cb)
        self.placeBlock(lv, B("minecraft:blue_terracotta"), 10, 0, 10, cb)
        for x in jrange(0, self.width - 1 + 1, self.width - 1):
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 2, 1, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 2, 2, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 2, 3, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 3, 1, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 3, 2, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 3, 3, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 4, 1, cb)
            self.placeBlock(lv, B("minecraft:chiseled_sandstone"), x, 4, 2, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 4, 3, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 5, 1, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 5, 2, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 5, 3, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 6, 1, cb)
            self.placeBlock(lv, B("minecraft:chiseled_sandstone"), x, 6, 2, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 6, 3, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 7, 1, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 7, 2, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 7, 3, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 8, 1, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 8, 2, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 8, 3, cb)
        for x in jrange(2, self.width - 3 + 1, self.width - 3 - 2):
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x - 1, 2, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 2, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x + 1, 2, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x - 1, 3, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 3, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x + 1, 3, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x - 1, 4, 0, cb)
            self.placeBlock(lv, B("minecraft:chiseled_sandstone"), x, 4, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x + 1, 4, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x - 1, 5, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 5, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x + 1, 5, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x - 1, 6, 0, cb)
            self.placeBlock(lv, B("minecraft:chiseled_sandstone"), x, 6, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x + 1, 6, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x - 1, 7, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x, 7, 0, cb)
            self.placeBlock(lv, B("minecraft:orange_terracotta"), x + 1, 7, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x - 1, 8, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x, 8, 0, cb)
            self.placeBlock(lv, B("minecraft:cut_sandstone"), x + 1, 8, 0, cb)
        self.generateBox(lv, cb, 8, 4, 0, 12, 6, 0, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.placeBlock(lv, B("minecraft:air"), 8, 6, 0, cb)
        self.placeBlock(lv, B("minecraft:air"), 12, 6, 0, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 9, 5, 0, cb)
        self.placeBlock(lv, B("minecraft:chiseled_sandstone"), 10, 5, 0, cb)
        self.placeBlock(lv, B("minecraft:orange_terracotta"), 11, 5, 0, cb)
        self.generateBox(lv, cb, 8, -14, 8, 12, -11, 12, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, 8, -10, 8, 12, -10, 12, B("minecraft:chiseled_sandstone"), B("minecraft:chiseled_sandstone"), False)
        self.generateBox(lv, cb, 8, -9, 8, 12, -9, 12, B("minecraft:cut_sandstone"), B("minecraft:cut_sandstone"), False)
        self.generateBox(lv, cb, 8, -8, 8, 12, -1, 12, B("minecraft:sandstone"), B("minecraft:sandstone"), False)
        self.generateBox(lv, cb, 9, -11, 9, 11, -1, 11, B("minecraft:air"), B("minecraft:air"), False)
        self.placeBlock(lv, B("minecraft:stone_pressure_plate"), 10, -11, 10, cb)
        self.generateBox(lv, cb, 9, -13, 9, 11, -13, 11, B("minecraft:tnt"), B("minecraft:air"), False)
        self.placeBlock(lv, B("minecraft:air"), 8, -11, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), 8, -10, 10, cb)
        self.placeBlock(lv, B("minecraft:chiseled_sandstone"), 7, -10, 10, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 7, -11, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), 12, -11, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), 12, -10, 10, cb)
        self.placeBlock(lv, B("minecraft:chiseled_sandstone"), 13, -10, 10, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 13, -11, 10, cb)
        self.placeBlock(lv, B("minecraft:air"), 10, -11, 8, cb)
        self.placeBlock(lv, B("minecraft:air"), 10, -10, 8, cb)
        self.placeBlock(lv, B("minecraft:chiseled_sandstone"), 10, -10, 7, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 10, -11, 7, cb)
        self.placeBlock(lv, B("minecraft:air"), 10, -11, 12, cb)
        self.placeBlock(lv, B("minecraft:air"), 10, -10, 12, cb)
        self.placeBlock(lv, B("minecraft:chiseled_sandstone"), 10, -10, 13, cb)
        self.placeBlock(lv, B("minecraft:cut_sandstone"), 10, -11, 13, cb)
        for direction in HORIZONTAL_DIRS:
            if self.hasPlacedChest[direction.get2DDataValue()]: continue
            xo = direction.getStepX() * 2
            zo = direction.getStepZ() * 2
            self.hasPlacedChest[direction.get2DDataValue()] = self.createChest(lv, cb, rnd, 10 + xo, -11, 10 + zo, None)
        if getattr(lv, "struct_mc", 99) >= 25:            # (28/11) 1.20+: the cellar (archaeology)
            self.addCellar(lv, cb)

    def addCellar(self, lv, cb):
        roomCenter = (16, -4, 13)
        self.addCellarStairs(roomCenter, lv, cb)
        self.addCellarRoom(roomCenter, lv, cb)

    def addCellarStairs(self, roomCenter, lv, cb):
        x = roomCenter[0]
        y = roomCenter[1]
        z = roomCenter[2]
        sandStoneStairs = B("minecraft:sandstone_stairs")
        self.placeBlock(lv, sandStoneStairs.rotate(3), 13, -1, 17, cb)
        self.placeBlock(lv, sandStoneStairs.rotate(3), 14, -2, 17, cb)
        self.placeBlock(lv, sandStoneStairs.rotate(3), 15, -3, 17, cb)
        sand = B("minecraft:sand")
        sandStone = B("minecraft:sandstone")
        variant = lv.region_random.next_bool()
        self.placeBlock(lv, sand, x - 4, y + 4, z + 4, cb)
        self.placeBlock(lv, sand, x - 3, y + 4, z + 4, cb)
        self.placeBlock(lv, sand, x - 2, y + 4, z + 4, cb)
        self.placeBlock(lv, sand, x - 1, y + 4, z + 4, cb)
        self.placeBlock(lv, sand, x, y + 4, z + 4, cb)
        self.placeBlock(lv, sand, x - 2, y + 3, z + 4, cb)
        self.placeBlock(lv, (sand if variant else sandStone), x - 1, y + 3, z + 4, cb)
        self.placeBlock(lv, (sand if not variant else sandStone), x, y + 3, z + 4, cb)
        self.placeBlock(lv, sand, x - 1, y + 2, z + 4, cb)
        self.placeBlock(lv, sandStone, x, y + 2, z + 4, cb)
        self.placeBlock(lv, sand, x, y + 1, z + 4, cb)

    def addCellarRoom(self, roomCenter, lv, cb):
        x = roomCenter[0]
        y = roomCenter[1]
        z = roomCenter[2]
        cutSandStone = B("minecraft:cut_sandstone")
        hieroglyphsSandStone = B("minecraft:chiseled_sandstone")
        self.generateBox(lv, cb, x - 3, y + 1, z - 3, x - 3, y + 1, z + 2, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x + 3, y + 1, z - 3, x + 3, y + 1, z + 2, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x - 3, y + 1, z - 3, x + 3, y + 1, z - 2, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x - 3, y + 1, z + 3, x + 3, y + 1, z + 3, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x - 3, y + 2, z - 3, x - 3, y + 2, z + 2, hieroglyphsSandStone, hieroglyphsSandStone, True)
        self.generateBox(lv, cb, x + 3, y + 2, z - 3, x + 3, y + 2, z + 2, hieroglyphsSandStone, hieroglyphsSandStone, True)
        self.generateBox(lv, cb, x - 3, y + 2, z - 3, x + 3, y + 2, z - 2, hieroglyphsSandStone, hieroglyphsSandStone, True)
        self.generateBox(lv, cb, x - 3, y + 2, z + 3, x + 3, y + 2, z + 3, hieroglyphsSandStone, hieroglyphsSandStone, True)
        self.generateBox(lv, cb, x - 3, -1, z - 3, x - 3, -1, z + 2, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x + 3, -1, z - 3, x + 3, -1, z + 2, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x - 3, -1, z - 3, x + 3, -1, z - 2, cutSandStone, cutSandStone, True)
        self.generateBox(lv, cb, x - 3, -1, z + 3, x + 3, -1, z + 3, cutSandStone, cutSandStone, True)
        self.placeSandBox(x - 2, y + 1, z - 2, x + 2, y + 3, z + 2)
        self.placeCollapsedRoof(lv, cb, x - 2, y + 4, z - 2, x + 2, z + 2)
        orangeTeracotta = B("minecraft:orange_terracotta")
        blueTeracotta = B("minecraft:blue_terracotta")
        self.placeBlock(lv, blueTeracotta, x, y, z, cb)
        self.placeBlock(lv, orangeTeracotta, x + 1, y, z - 1, cb)
        self.placeBlock(lv, orangeTeracotta, x + 1, y, z + 1, cb)
        self.placeBlock(lv, orangeTeracotta, x - 1, y, z - 1, cb)
        self.placeBlock(lv, orangeTeracotta, x - 1, y, z + 1, cb)
        self.placeBlock(lv, orangeTeracotta, x + 2, y, z, cb)
        self.placeBlock(lv, orangeTeracotta, x - 2, y, z, cb)
        self.placeBlock(lv, orangeTeracotta, x, y, z + 2, cb)
        self.placeBlock(lv, orangeTeracotta, x, y, z - 2, cb)
        self.placeBlock(lv, orangeTeracotta, x + 3, y, z, cb)
        self.placeSand(x + 3, y + 1, z)
        self.placeSand(x + 3, y + 2, z)
        self.placeBlock(lv, cutSandStone, x + 4, y + 1, z, cb)
        self.placeBlock(lv, hieroglyphsSandStone, x + 4, y + 2, z, cb)
        self.placeBlock(lv, orangeTeracotta, x - 3, y, z, cb)
        self.placeSand(x - 3, y + 1, z)
        self.placeSand(x - 3, y + 2, z)
        self.placeBlock(lv, cutSandStone, x - 4, y + 1, z, cb)
        self.placeBlock(lv, hieroglyphsSandStone, x - 4, y + 2, z, cb)
        self.placeBlock(lv, orangeTeracotta, x, y, z + 3, cb)
        self.placeSand(x, y + 1, z + 3)
        self.placeSand(x, y + 2, z + 3)
        self.placeBlock(lv, orangeTeracotta, x, y, z - 3, cb)
        self.placeSand(x, y + 1, z - 3)
        self.placeSand(x, y + 2, z - 3)
        self.placeBlock(lv, cutSandStone, x, y + 1, z - 4, cb)
        self.placeBlock(lv, hieroglyphsSandStone, x, -2, z - 4, cb)

    def placeSand(self, x, y, z):
        worldPos = self.getWorldPos(x, y, z)
        self.potentialSuspiciousSandWorldPositions.append(worldPos)

    def placeSandBox(self, x0, y0, z0, x1, y1, z1):
        for y in jrange(y0, y1 + 1, 1):
            for x in jrange(x0, x1 + 1, 1):
                for z in jrange(z0, z1 + 1, 1):
                    self.placeSand(x, y, z)

    def placeCollapsedRoofPiece(self, lv, x, y, z, cb):
        if lv.region_random.next_float() < F(0.33):
            blockState = B("minecraft:sandstone")
            self.placeBlock(lv, blockState, x, y, z, cb)
        else:
            blockState = B("minecraft:sand")
            self.placeBlock(lv, blockState, x, y, z, cb)

    def placeCollapsedRoof(self, lv, cb, x0, y0, z0, x1, z1):
        for x in jrange(x0, x1 + 1, 1):
            for z in jrange(z0, z1 + 1, 1):
                self.placeCollapsedRoofPiece(lv, x, y0, z, cb)
        rnd = world_positional(lv.world_seed, *self.getWorldPos(x0, y0, z0))
        roofPosX = rnd.next_int_between(x0, x1)
        roofPosZ = rnd.next_int_between(z0, z1)
        self.randomCollapsedRoofPos = (self.getWorldX(roofPosX, roofPosZ), self.getWorldY(y0), self.getWorldZ(roofPosX, roofPosZ))

    def getPotentialSuspiciousSandWorldPositions(self):     # noqa: N802
        return self.potentialSuspiciousSandWorldPositions

    def getRandomCollapsedRoofPos(self):
        return self.randomCollapsedRoofPos



def _sus_sand(cb, lv, p):
    if Piece.inside(cb, p):
        lv.set(*p, P.state("minecraft:suspicious_sand"))


def pyramid_after_place(lv, cb, pieces):
    """DesertPyramidStructure.afterPlace."""
    uniq = set()
    for pc in pieces:
        if not isinstance(pc, DesertPyramidPiece):
            continue
        uniq.update(pc.getPotentialSuspiciousSandWorldPositions())
        _sus_sand(cb, lv, pc.getRandomCollapsedRoofPos())
    lst = sorted(uniq, key=lambda p: (p[1], p[2], p[0]))           # SortedArraySet (Vec3i.compareTo)
    b = [min(p.bb[i] for p in pieces) for i in range(3)] + [max(p.bb[i] for p in pieces) for i in range(3, 6)]
    c = (S3._center(b[0], b[3]), S3._center(b[1], b[4]), S3._center(b[2], b[5]))
    r = world_positional(lv.world_seed, *c)
    for i in range(len(lst), 1, -1):
        j = r.next_int(i)
        lst[i - 1], lst[j] = lst[j], lst[i - 1]
    n = min(len(uniq), 5 + r.next_int(3))
    for p in lst:
        if n > 0:
            n -= 1
            _sus_sand(cb, lv, p)
            continue
        if Piece.inside(cb, p):
            lv.set(*p, P.state("minecraft:sand"))
