"""struct3d_monument.py — (28/11) the ocean monuments of the 3D view, block by block (OceanMonumentPieces, 26.2 code,
the same since 1.18): the room graph and the room fitters with the structure random (setLargeFeatureSeed of the start
chunk), every room's postProcess with the chunk's decoration random (generated from the decompiled game:
tools/view3d/java2py_pieces.py, the control flow fixed by hand). Elder guardians: entities, not placed.
"""
from __future__ import annotations

from struct3d_legacy import N, S, W, E, Piece
from struct3d_scattered import B, ScatteredPiece, jrange
from deco_core import f32 as F  # noqa: F401
from blocks3d import PALETTE as P

DOWN, UP, NORTH, SOUTH, WEST, EAST = range(6)          # Direction.get3DDataValue
_OPP = (UP, DOWN, SOUTH, NORTH, EAST, WEST)
_STEP = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))
_FACING = {NORTH: N, SOUTH: S, WEST: W, EAST: E}

BASE_GRAY = B("minecraft:prismarine")
BASE_LIGHT = B("minecraft:prismarine_bricks")
BASE_BLACK = B("minecraft:dark_prismarine")
DOT_DECO_DATA = BASE_LIGHT
LAMP_BLOCK = B("minecraft:sea_lantern")
FILL_BLOCK = B("minecraft:water")
_FILL_KEEP = {"minecraft:ice", "minecraft:packed_ice", "minecraft:blue_ice", "minecraft:water"}
SEA_LEVEL = 63


def getRoomIndex(x, y, z):                          # noqa: N802
    return y * 25 + z * 5 + x


GRIDROOM_SOURCE_INDEX = getRoomIndex(2, 0, 0)
GRIDROOM_TOP_CONNECT_INDEX = getRoomIndex(2, 2, 0)
GRIDROOM_LEFTWING_CONNECT_INDEX = getRoomIndex(0, 1, 0)
GRIDROOM_RIGHTWING_CONNECT_INDEX = getRoomIndex(4, 1, 0)


def _meets(b, cb):
    return b[0] <= cb[3] and b[3] >= cb[0] and b[1] <= cb[4] and b[4] >= cb[1] and b[2] <= cb[5] and b[5] >= cb[2]


def _box(x, y, z, d, w, h, dep):
    """StructurePiece.makeBoundingBox(x, y, z, direction, width, height, depth)."""
    if d in (NORTH, SOUTH):
        return [x, y, z, x + w - 1, y + h - 1, z + dep - 1]
    return [x, y, z, x + dep - 1, y + h - 1, z + w - 1]


def _corners(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), min(a[2], b[2]), max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2])]


class RoomDefinition:
    def __init__(self, index):
        self.index = index
        self.connections = [None] * 6
        self.hasOpening = [False] * 6
        self.claimed = self.isSource = False
        self.scanIndex = 0

    def setConnection(self, d, other):              # noqa: N802
        self.connections[d] = other
        other.connections[_OPP[d]] = self

    def updateOpenings(self):                       # noqa: N802
        for i in range(6):
            self.hasOpening[i] = self.connections[i] is not None

    def findSource(self, scan):                     # noqa: N802
        if self.isSource:
            return True
        self.scanIndex = scan
        for i in range(6):
            c = self.connections[i]
            if c is None or not self.hasOpening[i] or c.scanIndex == scan or not c.findSource(scan):
                continue
            return True
        return False

    def isSpecial(self):                            # noqa: N802
        return self.index >= 75

    def countOpenings(self):                        # noqa: N802
        return sum(1 for i in range(6) if self.hasOpening[i])


class OceanMonumentPiece(ScatteredPiece):
    """OceanMonumentPiece + the StructurePiece helpers (struct3d_scattered.ScatteredPiece)."""

    def __init__(self, orientation, box, definition=None):
        Piece.__init__(self, box, _FACING[orientation])
        self.orientation = orientation
        self.roomDefinition = definition

    @classmethod
    def room(cls, orientation, definition, w, h, d):
        i = definition.index
        rx, rz, ry = i % 5, i // 5 % 5, i // 25
        b = _box(0, 0, 0, orientation, w * 8, h * 4, d * 8)
        if orientation == NORTH:
            mv = (rx * 8, ry * 4, -(rz + d) * 8 + 1)
        elif orientation == SOUTH:
            mv = (rx * 8, ry * 4, rz * 8)
        elif orientation == WEST:
            mv = (-(rz + d) * 8 + 1, ry * 4, rx * 8)
        else:
            mv = (rz * 8, ry * 4, rx * 8)
        b = [b[0] + mv[0], b[1] + mv[1], b[2] + mv[2], b[3] + mv[0], b[4] + mv[1], b[5] + mv[2]]
        return b

    def move(self, dx, dy, dz):
        b = self.bb
        self.bb = [b[0] + dx, b[1] + dy, b[2] + dz, b[3] + dx, b[4] + dy, b[5] + dz]

    def post(self, ctx, lv, cb, rnd, ref):
        self.postProcess(lv, None, None, rnd, cb, None, ref)

    def generateWaterBox(self, lv, cb, x0, y0, z0, x1, y1, z1):      # noqa: N802
        air = B("minecraft:air")
        for y in range(y0, y1 + 1):
            wy = self.getWorldY(y)
            for x in range(x0, x1 + 1):
                for z in range(z0, z1 + 1):
                    s = self.getBlock(lv, x, y, z, cb)
                    if P.block[s] in _FILL_KEEP:
                        continue
                    if wy >= SEA_LEVEL and s != FILL_BLOCK:
                        self.placeBlock(lv, air, x, y, z, cb)
                        continue
                    self.placeBlock(lv, FILL_BLOCK, x, y, z, cb)

    def generateDefaultFloor(self, lv, cb, xo, zo, down):            # noqa: N802
        g = self.generateBox
        if down:
            g(lv, cb, xo + 0, 0, zo + 0, xo + 2, 0, zo + 7, BASE_GRAY, BASE_GRAY, False)
            g(lv, cb, xo + 5, 0, zo + 0, xo + 7, 0, zo + 7, BASE_GRAY, BASE_GRAY, False)
            g(lv, cb, xo + 3, 0, zo + 0, xo + 4, 0, zo + 2, BASE_GRAY, BASE_GRAY, False)
            g(lv, cb, xo + 3, 0, zo + 5, xo + 4, 0, zo + 7, BASE_GRAY, BASE_GRAY, False)
            g(lv, cb, xo + 3, 0, zo + 2, xo + 4, 0, zo + 2, BASE_LIGHT, BASE_LIGHT, False)
            g(lv, cb, xo + 3, 0, zo + 5, xo + 4, 0, zo + 5, BASE_LIGHT, BASE_LIGHT, False)
            g(lv, cb, xo + 2, 0, zo + 3, xo + 2, 0, zo + 4, BASE_LIGHT, BASE_LIGHT, False)
            g(lv, cb, xo + 5, 0, zo + 3, xo + 5, 0, zo + 4, BASE_LIGHT, BASE_LIGHT, False)
        else:
            g(lv, cb, xo + 0, 0, zo + 0, xo + 7, 0, zo + 7, BASE_GRAY, BASE_GRAY, False)

    def generateBoxOnFillOnly(self, lv, cb, x0, y0, z0, x1, y1, z1, target):   # noqa: N802
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                for z in range(z0, z1 + 1):
                    if self.getBlock(lv, x, y, z, cb) != FILL_BLOCK:
                        continue
                    self.placeBlock(lv, target, x, y, z, cb)

    def chunkIntersects(self, cb, x0, z0, x1, z1):                    # noqa: N802
        a, b = self.getWorldPos(x0, 0, z0), self.getWorldPos(x1, 0, z1)
        return min(a[0], b[0]) <= cb[3] and max(a[0], b[0]) >= cb[0] and min(a[2], b[2]) <= cb[5] \
            and max(a[2], b[2]) >= cb[2]

    def spawnElder(self, lv, cb, x, y, z):                             # noqa: N802
        pass                                          # an entity



class FitDoubleYZRoom:
    def fits(self, definition):   # boolean
        if definition.hasOpening[2]  and  not definition.connections[2].claimed  and  definition.hasOpening[1]  and  not definition.connections[1].claimed:
            north = definition.connections[2]
            return north.hasOpening[1]  and  not north.connections[1].claimed
        return False
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        definition.claimed = True
        definition.connections[2].claimed = True
        definition.connections[1].claimed = True
        definition.connections[2].connections[1].claimed = True
        return OceanMonumentDoubleYZRoom(orientation, definition)



class FitDoubleXYRoom:
    def fits(self, definition):   # boolean
        if definition.hasOpening[5]  and  not definition.connections[5].claimed  and  definition.hasOpening[1]  and  not definition.connections[1].claimed:
            east = definition.connections[5]
            return east.hasOpening[1]  and  not east.connections[1].claimed
        return False
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        definition.claimed = True
        definition.connections[5].claimed = True
        definition.connections[1].claimed = True
        definition.connections[5].connections[1].claimed = True
        return OceanMonumentDoubleXYRoom(orientation, definition)



class FitDoubleZRoom:
    def fits(self, definition):   # boolean
        return definition.hasOpening[2]  and  not definition.connections[2].claimed
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        source = definition
        if not definition.hasOpening[2]  or  definition.connections[2].claimed:
            source = definition.connections[3]
        source.claimed = True
        source.connections[2].claimed = True
        return OceanMonumentDoubleZRoom(orientation, source)



class FitDoubleXRoom:
    def fits(self, definition):   # boolean
        return definition.hasOpening[5]  and  not definition.connections[5].claimed
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        definition.claimed = True
        definition.connections[5].claimed = True
        return OceanMonumentDoubleXRoom(orientation, definition)



class FitDoubleYRoom:
    def fits(self, definition):   # boolean
        return definition.hasOpening[1]  and  not definition.connections[1].claimed
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        definition.claimed = True
        definition.connections[1].claimed = True
        return OceanMonumentDoubleYRoom(orientation, definition)



class FitSimpleTopRoom:
    def fits(self, definition):   # boolean
        return not definition.hasOpening[4]  and  not definition.hasOpening[5]  and  not definition.hasOpening[2]  and  not definition.hasOpening[3]  and  not definition.hasOpening[1]
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        definition.claimed = True
        return OceanMonumentSimpleTopRoom(orientation, definition)



class FitSimpleRoom:
    def fits(self, definition):   # boolean
        return True
    def create(self, orientation, definition, rnd):   # OceanMonumentPiece
        definition.claimed = True
        return OceanMonumentSimpleRoom(orientation, definition, rnd)



class OceanMonumentPenthouse(OceanMonumentPiece):
    def __init__(self, orientation, box):
        super().__init__(orientation, box)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        self.generateBox(lv, cb, 2, -1, 2, 11, -1, 11, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, -1, 0, 1, -1, 11, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 12, -1, 0, 13, -1, 11, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 2, -1, 0, 11, -1, 1, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 2, -1, 12, 11, -1, 13, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 0, 0, 0, 0, 0, 13, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 13, 0, 0, 13, 0, 13, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 0, 0, 12, 0, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 0, 13, 12, 0, 13, BASE_LIGHT, BASE_LIGHT, False)
        for i in jrange(2, 11 + 1, 3):
            self.placeBlock(lv, LAMP_BLOCK, 0, 0, i, cb)
            self.placeBlock(lv, LAMP_BLOCK, 13, 0, i, cb)
            self.placeBlock(lv, LAMP_BLOCK, i, 0, 0, cb)
        self.generateBox(lv, cb, 2, 0, 3, 4, 0, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 9, 0, 3, 11, 0, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 4, 0, 9, 9, 0, 11, BASE_LIGHT, BASE_LIGHT, False)
        self.placeBlock(lv, BASE_LIGHT, 5, 0, 8, cb)
        self.placeBlock(lv, BASE_LIGHT, 8, 0, 8, cb)
        self.placeBlock(lv, BASE_LIGHT, 10, 0, 10, cb)
        self.placeBlock(lv, BASE_LIGHT, 3, 0, 10, cb)
        self.generateBox(lv, cb, 3, 0, 3, 3, 0, 7, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 10, 0, 3, 10, 0, 7, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 6, 0, 10, 7, 0, 10, BASE_BLACK, BASE_BLACK, False)
        x = 3
        for i in jrange(0, 2, 1):
            for z in jrange(2, 8 + 1, 3):
                self.generateBox(lv, cb, x, 0, z, x, 2, z, BASE_LIGHT, BASE_LIGHT, False)
            x = 10
        self.generateBox(lv, cb, 5, 0, 10, 5, 2, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 8, 0, 10, 8, 2, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, -1, 7, 7, -1, 8, BASE_BLACK, BASE_BLACK, False)
        self.generateWaterBox(lv, cb, 6, -1, 3, 7, -1, 4)
        self.spawnElder(lv, cb, 6, 1, 6)



class OceanMonumentWingRoom(OceanMonumentPiece):
    def __init__(self, orientation, box, value):
        super().__init__(orientation, box)
        self.mainDesign = value & 1
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        if self.mainDesign == 0:
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 10 - i, 3 - i, 20 - i, 12 + i, 3 - i, 20, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 0, 6, 15, 0, 16, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 0, 6, 6, 3, 20, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 16, 0, 6, 16, 3, 20, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 1, 7, 7, 1, 20, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 15, 1, 7, 15, 1, 20, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 1, 6, 9, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 13, 1, 6, 15, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 8, 1, 7, 9, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 13, 1, 7, 14, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 9, 0, 5, 13, 0, 5, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 10, 0, 7, 12, 0, 7, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 8, 0, 10, 8, 0, 12, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 14, 0, 10, 14, 0, 12, BASE_BLACK, BASE_BLACK, False)
            for z in range(18, 7 - 1, -3):
                self.placeBlock(lv, LAMP_BLOCK, 6, 3, z, cb)
                self.placeBlock(lv, LAMP_BLOCK, 16, 3, z, cb)
            self.placeBlock(lv, LAMP_BLOCK, 10, 0, 10, cb)
            self.placeBlock(lv, LAMP_BLOCK, 12, 0, 10, cb)
            self.placeBlock(lv, LAMP_BLOCK, 10, 0, 12, cb)
            self.placeBlock(lv, LAMP_BLOCK, 12, 0, 12, cb)
            self.placeBlock(lv, LAMP_BLOCK, 8, 3, 6, cb)
            self.placeBlock(lv, LAMP_BLOCK, 14, 3, 6, cb)
            self.placeBlock(lv, BASE_LIGHT, 4, 2, 4, cb)
            self.placeBlock(lv, LAMP_BLOCK, 4, 1, 4, cb)
            self.placeBlock(lv, BASE_LIGHT, 4, 0, 4, cb)
            self.placeBlock(lv, BASE_LIGHT, 18, 2, 4, cb)
            self.placeBlock(lv, LAMP_BLOCK, 18, 1, 4, cb)
            self.placeBlock(lv, BASE_LIGHT, 18, 0, 4, cb)
            self.placeBlock(lv, BASE_LIGHT, 4, 2, 18, cb)
            self.placeBlock(lv, LAMP_BLOCK, 4, 1, 18, cb)
            self.placeBlock(lv, BASE_LIGHT, 4, 0, 18, cb)
            self.placeBlock(lv, BASE_LIGHT, 18, 2, 18, cb)
            self.placeBlock(lv, LAMP_BLOCK, 18, 1, 18, cb)
            self.placeBlock(lv, BASE_LIGHT, 18, 0, 18, cb)
            self.placeBlock(lv, BASE_LIGHT, 9, 7, 20, cb)
            self.placeBlock(lv, BASE_LIGHT, 13, 7, 20, cb)
            self.generateBox(lv, cb, 6, 0, 21, 7, 4, 21, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 15, 0, 21, 16, 4, 21, BASE_LIGHT, BASE_LIGHT, False)
            self.spawnElder(lv, cb, 11, 2, 16)
        elif self.mainDesign == 1:
            self.generateBox(lv, cb, 9, 3, 18, 13, 3, 20, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 9, 0, 18, 9, 2, 18, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 13, 0, 18, 13, 2, 18, BASE_LIGHT, BASE_LIGHT, False)
            x = 9
            z = 20
            for i in jrange(0, 2, 1):
                self.placeBlock(lv, BASE_LIGHT, x, 6, 20, cb)
                self.placeBlock(lv, LAMP_BLOCK, x, 5, 20, cb)
                self.placeBlock(lv, BASE_LIGHT, x, 4, 20, cb)
                x = 13
            self.generateBox(lv, cb, 7, 3, 7, 15, 3, 14, BASE_LIGHT, BASE_LIGHT, False)
            x = 10
            for i in jrange(0, 2, 1):
                self.generateBox(lv, cb, x, 0, 10, x, 6, 10, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, 0, 12, x, 6, 12, BASE_LIGHT, BASE_LIGHT, False)
                self.placeBlock(lv, LAMP_BLOCK, x, 0, 10, cb)
                self.placeBlock(lv, LAMP_BLOCK, x, 0, 12, cb)
                self.placeBlock(lv, LAMP_BLOCK, x, 4, 10, cb)
                self.placeBlock(lv, LAMP_BLOCK, x, 4, 12, cb)
                x = 12
            x = 8
            for i in jrange(0, 2, 1):
                self.generateBox(lv, cb, x, 0, 7, x, 2, 7, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, 0, 14, x, 2, 14, BASE_LIGHT, BASE_LIGHT, False)
                x = 14
            self.generateBox(lv, cb, 8, 3, 8, 8, 3, 13, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 14, 3, 8, 14, 3, 13, BASE_BLACK, BASE_BLACK, False)
            self.spawnElder(lv, cb, 11, 5, 13)



class OceanMonumentCoreRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 2, 2, 2), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        self.generateBoxOnFillOnly(lv, cb, 1, 8, 0, 14, 8, 14, BASE_GRAY)
        y = 7
        block = BASE_LIGHT
        self.generateBox(lv, cb, 0, 7, 0, 0, 7, 15, block, block, False)
        self.generateBox(lv, cb, 15, 7, 0, 15, 7, 15, block, block, False)
        self.generateBox(lv, cb, 1, 7, 0, 15, 7, 0, block, block, False)
        self.generateBox(lv, cb, 1, 7, 15, 14, 7, 15, block, block, False)
        for y in jrange(1, 6 + 1, 1):
            block = BASE_LIGHT
            if y == 2  or  y == 6:
                block = BASE_GRAY
            for x in jrange(0, 15 + 1, 15):
                self.generateBox(lv, cb, x, y, 0, x, y, 1, block, block, False)
                self.generateBox(lv, cb, x, y, 6, x, y, 9, block, block, False)
                self.generateBox(lv, cb, x, y, 14, x, y, 15, block, block, False)
            self.generateBox(lv, cb, 1, y, 0, 1, y, 0, block, block, False)
            self.generateBox(lv, cb, 6, y, 0, 9, y, 0, block, block, False)
            self.generateBox(lv, cb, 14, y, 0, 14, y, 0, block, block, False)
            self.generateBox(lv, cb, 1, y, 15, 14, y, 15, block, block, False)
        self.generateBox(lv, cb, 6, 3, 6, 9, 6, 9, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 7, 4, 7, 8, 5, 8, B("minecraft:gold_block"), B("minecraft:gold_block"), False)
        for y in jrange(3, 6 + 1, 3):
            for x in jrange(6, 9 + 1, 3):
                self.placeBlock(lv, LAMP_BLOCK, x, y, 6, cb)
                self.placeBlock(lv, LAMP_BLOCK, x, y, 9, cb)
        self.generateBox(lv, cb, 5, 1, 6, 5, 2, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 1, 9, 5, 2, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 1, 6, 10, 2, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 1, 9, 10, 2, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 1, 5, 6, 2, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 9, 1, 5, 9, 2, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 1, 10, 6, 2, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 9, 1, 10, 9, 2, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 2, 5, 5, 6, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 2, 10, 5, 6, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 2, 5, 10, 6, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 2, 10, 10, 6, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 7, 1, 5, 7, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 7, 1, 10, 7, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 7, 9, 5, 7, 14, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 7, 9, 10, 7, 14, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 7, 5, 6, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 7, 10, 6, 7, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 9, 7, 5, 14, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 9, 7, 10, 14, 7, 10, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 1, 2, 2, 1, 3, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 3, 1, 2, 3, 1, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 13, 1, 2, 13, 1, 3, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 12, 1, 2, 12, 1, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 1, 12, 2, 1, 13, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 3, 1, 13, 3, 1, 13, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 13, 1, 12, 13, 1, 13, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 12, 1, 13, 12, 1, 13, BASE_LIGHT, BASE_LIGHT, False)



class OceanMonumentDoubleYZRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 1, 2, 2), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        north = self.roomDefinition.connections[2]
        south = self.roomDefinition
        northUp = north.connections[1]
        southUp = south.connections[1]
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 0, 8, north.hasOpening[0])
            self.generateDefaultFloor(lv, cb, 0, 0, south.hasOpening[0])
        if southUp.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 8, 1, 6, 8, 7, BASE_GRAY)
        if northUp.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 8, 8, 6, 8, 14, BASE_GRAY)
        for y in jrange(1, 7 + 1, 1):
            block = BASE_LIGHT
            if y == 2  or  y == 6:
                block = BASE_GRAY
            self.generateBox(lv, cb, 0, y, 0, 0, y, 15, block, block, False)
            self.generateBox(lv, cb, 7, y, 0, 7, y, 15, block, block, False)
            self.generateBox(lv, cb, 1, y, 0, 6, y, 0, block, block, False)
            self.generateBox(lv, cb, 1, y, 15, 6, y, 15, block, block, False)
        for y in jrange(1, 7 + 1, 1):
            block = BASE_BLACK
            if y == 2  or  y == 6:
                block = LAMP_BLOCK
            self.generateBox(lv, cb, 3, y, 7, 4, y, 8, block, block, False)
        if south.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 1, 0, 4, 2, 0)
        if south.hasOpening[5]:
            self.generateWaterBox(lv, cb, 7, 1, 3, 7, 2, 4)
        if south.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 3, 0, 2, 4)
        if north.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 1, 15, 4, 2, 15)
        if north.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 11, 0, 2, 12)
        if north.hasOpening[5]:
            self.generateWaterBox(lv, cb, 7, 1, 11, 7, 2, 12)
        if southUp.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 5, 0, 4, 6, 0)
        if southUp.hasOpening[5]:
            self.generateWaterBox(lv, cb, 7, 5, 3, 7, 6, 4)
            self.generateBox(lv, cb, 5, 4, 2, 6, 4, 5, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 1, 2, 6, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 1, 5, 6, 3, 5, BASE_LIGHT, BASE_LIGHT, False)
        if southUp.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 5, 3, 0, 6, 4)
            self.generateBox(lv, cb, 1, 4, 2, 2, 4, 5, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 1, 2, 1, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 1, 5, 1, 3, 5, BASE_LIGHT, BASE_LIGHT, False)
        if northUp.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 5, 15, 4, 6, 15)
        if northUp.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 5, 11, 0, 6, 12)
            self.generateBox(lv, cb, 1, 4, 10, 2, 4, 13, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 1, 10, 1, 3, 10, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 1, 13, 1, 3, 13, BASE_LIGHT, BASE_LIGHT, False)
        if northUp.hasOpening[5]:
            self.generateWaterBox(lv, cb, 7, 5, 11, 7, 6, 12)
            self.generateBox(lv, cb, 5, 4, 10, 6, 4, 13, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 1, 10, 6, 3, 10, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 1, 13, 6, 3, 13, BASE_LIGHT, BASE_LIGHT, False)



class OceanMonumentDoubleXYRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 2, 2, 1), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        east = self.roomDefinition.connections[5]
        west = self.roomDefinition
        westUp = west.connections[1]
        eastUp = east.connections[1]
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 8, 0, east.hasOpening[0])
            self.generateDefaultFloor(lv, cb, 0, 0, west.hasOpening[0])
        if westUp.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 8, 1, 7, 8, 6, BASE_GRAY)
        if eastUp.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 8, 8, 1, 14, 8, 6, BASE_GRAY)
        for y in jrange(1, 7 + 1, 1):
            block = BASE_LIGHT
            if y == 2  or  y == 6:
                block = BASE_GRAY
            self.generateBox(lv, cb, 0, y, 0, 0, y, 7, block, block, False)
            self.generateBox(lv, cb, 15, y, 0, 15, y, 7, block, block, False)
            self.generateBox(lv, cb, 1, y, 0, 15, y, 0, block, block, False)
            self.generateBox(lv, cb, 1, y, 7, 14, y, 7, block, block, False)
        self.generateBox(lv, cb, 2, 1, 3, 2, 7, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 3, 1, 2, 4, 7, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 3, 1, 5, 4, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 13, 1, 3, 13, 7, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 11, 1, 2, 12, 7, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 11, 1, 5, 12, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 1, 3, 5, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 1, 3, 10, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 7, 2, 10, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 5, 2, 5, 7, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 5, 2, 10, 7, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 5, 5, 5, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 10, 5, 5, 10, 7, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.placeBlock(lv, BASE_LIGHT, 6, 6, 2, cb)
        self.placeBlock(lv, BASE_LIGHT, 9, 6, 2, cb)
        self.placeBlock(lv, BASE_LIGHT, 6, 6, 5, cb)
        self.placeBlock(lv, BASE_LIGHT, 9, 6, 5, cb)
        self.generateBox(lv, cb, 5, 4, 3, 6, 4, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 9, 4, 3, 10, 4, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.placeBlock(lv, LAMP_BLOCK, 5, 4, 2, cb)
        self.placeBlock(lv, LAMP_BLOCK, 5, 4, 5, cb)
        self.placeBlock(lv, LAMP_BLOCK, 10, 4, 2, cb)
        self.placeBlock(lv, LAMP_BLOCK, 10, 4, 5, cb)
        if west.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 1, 0, 4, 2, 0)
        if west.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 1, 7, 4, 2, 7)
        if west.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 3, 0, 2, 4)
        if east.hasOpening[3]:
            self.generateWaterBox(lv, cb, 11, 1, 0, 12, 2, 0)
        if east.hasOpening[2]:
            self.generateWaterBox(lv, cb, 11, 1, 7, 12, 2, 7)
        if east.hasOpening[5]:
            self.generateWaterBox(lv, cb, 15, 1, 3, 15, 2, 4)
        if westUp.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 5, 0, 4, 6, 0)
        if westUp.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 5, 7, 4, 6, 7)
        if westUp.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 5, 3, 0, 6, 4)
        if eastUp.hasOpening[3]:
            self.generateWaterBox(lv, cb, 11, 5, 0, 12, 6, 0)
        if eastUp.hasOpening[2]:
            self.generateWaterBox(lv, cb, 11, 5, 7, 12, 6, 7)
        if eastUp.hasOpening[5]:
            self.generateWaterBox(lv, cb, 15, 5, 3, 15, 6, 4)



class OceanMonumentDoubleZRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 1, 1, 2), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        north = self.roomDefinition.connections[2]
        south = self.roomDefinition
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 0, 8, north.hasOpening[0])
            self.generateDefaultFloor(lv, cb, 0, 0, south.hasOpening[0])
        if south.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 4, 1, 6, 4, 7, BASE_GRAY)
        if north.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 4, 8, 6, 4, 14, BASE_GRAY)
        self.generateBox(lv, cb, 0, 3, 0, 0, 3, 15, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 7, 3, 0, 7, 3, 15, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 0, 7, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 15, 6, 3, 15, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 2, 0, 0, 2, 15, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 7, 2, 0, 7, 2, 15, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 1, 2, 0, 7, 2, 0, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 1, 2, 15, 6, 2, 15, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 0, 1, 0, 0, 1, 15, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 7, 1, 0, 7, 1, 15, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 0, 7, 1, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 15, 6, 1, 15, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 1, 1, 1, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 1, 1, 6, 1, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 1, 1, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 3, 1, 6, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 13, 1, 1, 14, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 1, 13, 6, 1, 14, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 13, 1, 3, 14, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 3, 13, 6, 3, 14, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 1, 6, 2, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 1, 6, 5, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 1, 9, 2, 3, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 1, 9, 5, 3, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 3, 2, 6, 4, 2, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 3, 2, 9, 4, 2, 9, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 2, 7, 2, 2, 8, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 2, 7, 5, 2, 8, BASE_LIGHT, BASE_LIGHT, False)
        self.placeBlock(lv, LAMP_BLOCK, 2, 2, 5, cb)
        self.placeBlock(lv, LAMP_BLOCK, 5, 2, 5, cb)
        self.placeBlock(lv, LAMP_BLOCK, 2, 2, 10, cb)
        self.placeBlock(lv, LAMP_BLOCK, 5, 2, 10, cb)
        self.placeBlock(lv, BASE_LIGHT, 2, 3, 5, cb)
        self.placeBlock(lv, BASE_LIGHT, 5, 3, 5, cb)
        self.placeBlock(lv, BASE_LIGHT, 2, 3, 10, cb)
        self.placeBlock(lv, BASE_LIGHT, 5, 3, 10, cb)
        if south.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 1, 0, 4, 2, 0)
        if south.hasOpening[5]:
            self.generateWaterBox(lv, cb, 7, 1, 3, 7, 2, 4)
        if south.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 3, 0, 2, 4)
        if north.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 1, 15, 4, 2, 15)
        if north.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 11, 0, 2, 12)
        if north.hasOpening[5]:
            self.generateWaterBox(lv, cb, 7, 1, 11, 7, 2, 12)



class OceanMonumentDoubleXRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 2, 1, 1), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        east = self.roomDefinition.connections[5]
        west = self.roomDefinition
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 8, 0, east.hasOpening[0])
            self.generateDefaultFloor(lv, cb, 0, 0, west.hasOpening[0])
        if west.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 4, 1, 7, 4, 6, BASE_GRAY)
        if east.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 8, 4, 1, 14, 4, 6, BASE_GRAY)
        self.generateBox(lv, cb, 0, 3, 0, 0, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 15, 3, 0, 15, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 0, 15, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 7, 14, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 2, 0, 0, 2, 7, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 15, 2, 0, 15, 2, 7, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 1, 2, 0, 15, 2, 0, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 1, 2, 7, 14, 2, 7, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 0, 1, 0, 0, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 15, 1, 0, 15, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 0, 15, 1, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 7, 14, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 1, 0, 10, 1, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 2, 0, 9, 2, 3, BASE_GRAY, BASE_GRAY, False)
        self.generateBox(lv, cb, 5, 3, 0, 10, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
        self.placeBlock(lv, LAMP_BLOCK, 6, 2, 3, cb)
        self.placeBlock(lv, LAMP_BLOCK, 9, 2, 3, cb)
        if west.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 1, 0, 4, 2, 0)
        if west.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 1, 7, 4, 2, 7)
        if west.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 3, 0, 2, 4)
        if east.hasOpening[3]:
            self.generateWaterBox(lv, cb, 11, 1, 0, 12, 2, 0)
        if east.hasOpening[2]:
            self.generateWaterBox(lv, cb, 11, 1, 7, 12, 2, 7)
        if east.hasOpening[5]:
            self.generateWaterBox(lv, cb, 15, 1, 3, 15, 2, 4)



class OceanMonumentDoubleYRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 1, 2, 1), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 0, 0, self.roomDefinition.hasOpening[0])
        above = self.roomDefinition.connections[1]
        if above.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 8, 1, 6, 8, 6, BASE_GRAY)
        self.generateBox(lv, cb, 0, 4, 0, 0, 4, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 7, 4, 0, 7, 4, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 4, 0, 6, 4, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 4, 7, 6, 4, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 4, 1, 2, 4, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 4, 2, 1, 4, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 4, 1, 5, 4, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 4, 2, 6, 4, 2, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 2, 4, 5, 2, 4, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 4, 5, 1, 4, 5, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 4, 5, 5, 4, 6, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 4, 5, 6, 4, 5, BASE_LIGHT, BASE_LIGHT, False)
        definition = self.roomDefinition
        for y in jrange(1, 5 + 1, 4):
            z = 0
            if definition.hasOpening[3]:
                self.generateBox(lv, cb, 2, y, z, 2, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 5, y, z, 5, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 3, y + 2, z, 4, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, 0, y, z, 7, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 0, y + 1, z, 7, y + 1, z, BASE_GRAY, BASE_GRAY, False)
            z = 7
            if definition.hasOpening[2]:
                self.generateBox(lv, cb, 2, y, z, 2, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 5, y, z, 5, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 3, y + 2, z, 4, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, 0, y, z, 7, y + 2, z, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 0, y + 1, z, 7, y + 1, z, BASE_GRAY, BASE_GRAY, False)
            x = 0
            if definition.hasOpening[4]:
                self.generateBox(lv, cb, x, y, 2, x, y + 2, 2, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, y, 5, x, y + 2, 5, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, y + 2, 3, x, y + 2, 4, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, x, y, 0, x, y + 2, 7, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, y + 1, 0, x, y + 1, 7, BASE_GRAY, BASE_GRAY, False)
            x = 7
            if definition.hasOpening[5]:
                self.generateBox(lv, cb, x, y, 2, x, y + 2, 2, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, y, 5, x, y + 2, 5, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, y + 2, 3, x, y + 2, 4, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, x, y, 0, x, y + 2, 7, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, x, y + 1, 0, x, y + 1, 7, BASE_GRAY, BASE_GRAY, False)
            definition = above



class OceanMonumentSimpleTopRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 1, 1, 1), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 0, 0, self.roomDefinition.hasOpening[0])
        if self.roomDefinition.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 4, 1, 6, 4, 6, BASE_GRAY)
        for x in jrange(1, 6 + 1, 1):
            for z in jrange(1, 6 + 1, 1):
                if rnd.next_int(3) == 0: continue
                y0 = 2 + (0 if rnd.next_int(4) == 0 else 1)
                wetSponge = B("minecraft:wet_sponge")
                self.generateBox(lv, cb, x, y0, z, x, 3, z, wetSponge, wetSponge, False)
        self.generateBox(lv, cb, 0, 1, 0, 0, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 7, 1, 0, 7, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 0, 6, 1, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 7, 6, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 2, 0, 0, 2, 7, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 7, 2, 0, 7, 2, 7, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 1, 2, 0, 6, 2, 0, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 1, 2, 7, 6, 2, 7, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 0, 3, 0, 0, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 7, 3, 0, 7, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 0, 6, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 3, 7, 6, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 1, 3, 0, 2, 4, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 7, 1, 3, 7, 2, 4, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 3, 1, 0, 4, 2, 0, BASE_BLACK, BASE_BLACK, False)
        self.generateBox(lv, cb, 3, 1, 7, 4, 2, 7, BASE_BLACK, BASE_BLACK, False)
        if self.roomDefinition.hasOpening[3]:
            self.generateWaterBox(lv, cb, 3, 1, 0, 4, 2, 0)



class OceanMonumentSimpleRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition, rnd):
        super().__init__(orientation, self.room(orientation, definition, 1, 1, 1), definition)
        self.mainDesign = rnd.next_int(3)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        if self.roomDefinition.index // 25 > 0:
            self.generateDefaultFloor(lv, cb, 0, 0, self.roomDefinition.hasOpening[0])
        if self.roomDefinition.connections[1] == None:
            self.generateBoxOnFillOnly(lv, cb, 1, 4, 1, 6, 4, 6, BASE_GRAY)
        centerPillar = self.mainDesign != 0  and  rnd.next_bool()  and  not self.roomDefinition.hasOpening[0]  and  not self.roomDefinition.hasOpening[1]  and  self.roomDefinition.countOpenings() > 1
        if self.mainDesign == 0:
            self.generateBox(lv, cb, 0, 1, 0, 2, 1, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 3, 0, 2, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 2, 0, 0, 2, 2, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 1, 2, 0, 2, 2, 0, BASE_GRAY, BASE_GRAY, False)
            self.placeBlock(lv, LAMP_BLOCK, 1, 2, 1, cb)
            self.generateBox(lv, cb, 5, 1, 0, 7, 1, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 5, 3, 0, 7, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 2, 0, 7, 2, 2, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 5, 2, 0, 6, 2, 0, BASE_GRAY, BASE_GRAY, False)
            self.placeBlock(lv, LAMP_BLOCK, 6, 2, 1, cb)
            self.generateBox(lv, cb, 0, 1, 5, 2, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 3, 5, 2, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 2, 5, 0, 2, 7, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 1, 2, 7, 2, 2, 7, BASE_GRAY, BASE_GRAY, False)
            self.placeBlock(lv, LAMP_BLOCK, 1, 2, 6, cb)
            self.generateBox(lv, cb, 5, 1, 5, 7, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 5, 3, 5, 7, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 2, 5, 7, 2, 7, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 5, 2, 7, 6, 2, 7, BASE_GRAY, BASE_GRAY, False)
            self.placeBlock(lv, LAMP_BLOCK, 6, 2, 6, cb)
            if self.roomDefinition.hasOpening[3]:
                self.generateBox(lv, cb, 3, 3, 0, 4, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, 3, 3, 0, 4, 3, 1, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 3, 2, 0, 4, 2, 0, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 3, 1, 0, 4, 1, 1, BASE_LIGHT, BASE_LIGHT, False)
            if self.roomDefinition.hasOpening[2]:
                self.generateBox(lv, cb, 3, 3, 7, 4, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, 3, 3, 6, 4, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 3, 2, 7, 4, 2, 7, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 3, 1, 6, 4, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            if self.roomDefinition.hasOpening[4]:
                self.generateBox(lv, cb, 0, 3, 3, 0, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, 0, 3, 3, 1, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 0, 2, 3, 0, 2, 4, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 0, 1, 3, 1, 1, 4, BASE_LIGHT, BASE_LIGHT, False)
            if self.roomDefinition.hasOpening[5]:
                self.generateBox(lv, cb, 7, 3, 3, 7, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
            else:
                self.generateBox(lv, cb, 6, 3, 3, 7, 3, 4, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 7, 2, 3, 7, 2, 4, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 6, 1, 3, 7, 1, 4, BASE_LIGHT, BASE_LIGHT, False)
        elif self.mainDesign == 1:
            self.generateBox(lv, cb, 2, 1, 2, 2, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 2, 1, 5, 2, 3, 5, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 5, 1, 5, 5, 3, 5, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 5, 1, 2, 5, 3, 2, BASE_LIGHT, BASE_LIGHT, False)
            self.placeBlock(lv, LAMP_BLOCK, 2, 2, 2, cb)
            self.placeBlock(lv, LAMP_BLOCK, 2, 2, 5, cb)
            self.placeBlock(lv, LAMP_BLOCK, 5, 2, 5, cb)
            self.placeBlock(lv, LAMP_BLOCK, 5, 2, 2, cb)
            self.generateBox(lv, cb, 0, 1, 0, 1, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 1, 1, 0, 3, 1, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 1, 7, 1, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 1, 6, 0, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 1, 7, 7, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 1, 6, 7, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 6, 1, 0, 7, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 1, 1, 7, 3, 1, BASE_LIGHT, BASE_LIGHT, False)
            self.placeBlock(lv, BASE_GRAY, 1, 2, 0, cb)
            self.placeBlock(lv, BASE_GRAY, 0, 2, 1, cb)
            self.placeBlock(lv, BASE_GRAY, 1, 2, 7, cb)
            self.placeBlock(lv, BASE_GRAY, 0, 2, 6, cb)
            self.placeBlock(lv, BASE_GRAY, 6, 2, 7, cb)
            self.placeBlock(lv, BASE_GRAY, 7, 2, 6, cb)
            self.placeBlock(lv, BASE_GRAY, 6, 2, 0, cb)
            self.placeBlock(lv, BASE_GRAY, 7, 2, 1, cb)
            if not self.roomDefinition.hasOpening[3]:
                self.generateBox(lv, cb, 1, 3, 0, 6, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 1, 2, 0, 6, 2, 0, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 1, 1, 0, 6, 1, 0, BASE_LIGHT, BASE_LIGHT, False)
            if not self.roomDefinition.hasOpening[2]:
                self.generateBox(lv, cb, 1, 3, 7, 6, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 1, 2, 7, 6, 2, 7, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 1, 1, 7, 6, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            if not self.roomDefinition.hasOpening[4]:
                self.generateBox(lv, cb, 0, 3, 1, 0, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 0, 2, 1, 0, 2, 6, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 0, 1, 1, 0, 1, 6, BASE_LIGHT, BASE_LIGHT, False)
            if not self.roomDefinition.hasOpening[5]:
                self.generateBox(lv, cb, 7, 3, 1, 7, 3, 6, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 7, 2, 1, 7, 2, 6, BASE_GRAY, BASE_GRAY, False)
                self.generateBox(lv, cb, 7, 1, 1, 7, 1, 6, BASE_LIGHT, BASE_LIGHT, False)
        elif self.mainDesign == 2:
            self.generateBox(lv, cb, 0, 1, 0, 0, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 1, 0, 7, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 1, 0, 6, 1, 0, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 1, 7, 6, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 2, 0, 0, 2, 7, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 7, 2, 0, 7, 2, 7, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 1, 2, 0, 6, 2, 0, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 1, 2, 7, 6, 2, 7, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 0, 3, 0, 0, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 7, 3, 0, 7, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 3, 0, 6, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 1, 3, 7, 6, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 0, 1, 3, 0, 2, 4, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 7, 1, 3, 7, 2, 4, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 3, 1, 0, 4, 2, 0, BASE_BLACK, BASE_BLACK, False)
            self.generateBox(lv, cb, 3, 1, 7, 4, 2, 7, BASE_BLACK, BASE_BLACK, False)
            if self.roomDefinition.hasOpening[3]:
                self.generateWaterBox(lv, cb, 3, 1, 0, 4, 2, 0)
            if self.roomDefinition.hasOpening[2]:
                self.generateWaterBox(lv, cb, 3, 1, 7, 4, 2, 7)
            if self.roomDefinition.hasOpening[4]:
                self.generateWaterBox(lv, cb, 0, 1, 3, 0, 2, 4)
            if self.roomDefinition.hasOpening[5]:
                self.generateWaterBox(lv, cb, 7, 1, 3, 7, 2, 4)
        if centerPillar:
            self.generateBox(lv, cb, 3, 1, 3, 4, 1, 4, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 3, 2, 3, 4, 2, 4, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 3, 3, 3, 4, 3, 4, BASE_LIGHT, BASE_LIGHT, False)



class OceanMonumentEntryRoom(OceanMonumentPiece):
    def __init__(self, orientation, definition):
        super().__init__(orientation, self.room(orientation, definition, 1, 1, 1), definition)
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        self.generateBox(lv, cb, 0, 3, 0, 2, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 3, 0, 7, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 2, 0, 1, 2, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 6, 2, 0, 7, 2, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 1, 0, 0, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 7, 1, 0, 7, 1, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 0, 1, 7, 7, 3, 7, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 1, 1, 0, 2, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
        self.generateBox(lv, cb, 5, 1, 0, 6, 3, 0, BASE_LIGHT, BASE_LIGHT, False)
        if self.roomDefinition.hasOpening[2]:
            self.generateWaterBox(lv, cb, 3, 1, 7, 4, 2, 7)
        if self.roomDefinition.hasOpening[4]:
            self.generateWaterBox(lv, cb, 0, 1, 3, 1, 2, 4)
        if self.roomDefinition.hasOpening[5]:
            self.generateWaterBox(lv, cb, 6, 1, 3, 7, 2, 4)



class MonumentBuilding(OceanMonumentPiece):
    def __init__(self, rnd, west, north, orientation):
        super().__init__(orientation, _box(west, 39, north, orientation, 58, 23, 58))
        self.childPieces = []
        defs = self.generateRoomGraph(rnd)
        self.sourceRoom.claimed = True
        self.childPieces.append(OceanMonumentEntryRoom(orientation, self.sourceRoom))
        self.childPieces.append(OceanMonumentCoreRoom(orientation, self.coreRoom))
        fitters = (FitDoubleXYRoom(), FitDoubleYZRoom(), FitDoubleZRoom(), FitDoubleXRoom(), FitDoubleYRoom(),
                   FitSimpleTopRoom(), FitSimpleRoom())
        for d in defs:
            if d.claimed or d.isSpecial():
                continue
            for f in fitters:
                if f.fits(d):
                    self.childPieces.append(f.create(orientation, d, rnd))
                    break
        off = self.getWorldPos(9, 0, 22)
        for c in self.childPieces:
            c.move(*off)
        w1 = _corners(self.getWorldPos(1, 1, 1), self.getWorldPos(23, 8, 21))
        w2 = _corners(self.getWorldPos(34, 1, 1), self.getWorldPos(56, 8, 21))
        ph = _corners(self.getWorldPos(22, 13, 22), self.getWorldPos(35, 17, 35))
        wr = rnd.next_int_signed()
        self.childPieces.append(OceanMonumentWingRoom(orientation, w1, wr))
        self.childPieces.append(OceanMonumentWingRoom(orientation, w2, wr + 1))
        self.childPieces.append(OceanMonumentPenthouse(orientation, ph))

    def generateRoomGraph(self, rnd):               # noqa: N802
        grid = [None] * 75
        for x in range(5):
            for z in range(4):
                grid[getRoomIndex(x, 0, z)] = RoomDefinition(getRoomIndex(x, 0, z))
        for x in range(5):
            for z in range(4):
                grid[getRoomIndex(x, 1, z)] = RoomDefinition(getRoomIndex(x, 1, z))
        for x in range(1, 4):
            for z in range(2):
                grid[getRoomIndex(x, 2, z)] = RoomDefinition(getRoomIndex(x, 2, z))
        self.sourceRoom = grid[GRIDROOM_SOURCE_INDEX]
        for x in range(5):
            for z in range(5):
                for y in range(3):
                    pos = getRoomIndex(x, y, z)
                    if grid[pos] is None:
                        continue
                    for d in range(6):                   # Direction.values(): down up north south west east
                        nx, ny, nz = x + _STEP[d][0], y + _STEP[d][1], z + _STEP[d][2]
                        if nx < 0 or nx >= 5 or nz < 0 or nz >= 5 or ny < 0 or ny >= 3:
                            continue
                        npos = getRoomIndex(nx, ny, nz)
                        if grid[npos] is None:
                            continue
                        if nz == z:
                            grid[pos].setConnection(d, grid[npos])
                        else:
                            grid[pos].setConnection(_OPP[d], grid[npos])
        roof, lw, rw = RoomDefinition(1003), RoomDefinition(1001), RoomDefinition(1002)
        grid[GRIDROOM_TOP_CONNECT_INDEX].setConnection(UP, roof)
        grid[GRIDROOM_LEFTWING_CONNECT_INDEX].setConnection(SOUTH, lw)
        grid[GRIDROOM_RIGHTWING_CONNECT_INDEX].setConnection(SOUTH, rw)
        roof.claimed = lw.claimed = rw.claimed = True
        self.sourceRoom.isSource = True
        c = self.coreRoom = grid[getRoomIndex(rnd.next_int(4), 0, 2)]
        c.claimed = True
        c.connections[EAST].claimed = True
        c.connections[NORTH].claimed = True
        c.connections[EAST].connections[NORTH].claimed = True
        c.connections[UP].claimed = True
        c.connections[EAST].connections[UP].claimed = True
        c.connections[NORTH].connections[UP].claimed = True
        c.connections[EAST].connections[NORTH].connections[UP].claimed = True
        defs = []
        for d in grid:
            if d is None:
                continue
            d.updateOpenings()
            defs.append(d)
        roof.updateOpenings()
        for i in range(len(defs), 1, -1):                  # Util.shuffle
            j = rnd.next_int(i)
            defs[i - 1], defs[j] = defs[j], defs[i - 1]
        it = 1
        for d in defs:
            n = 0
            att = 0
            while n < 2 and att < 5:
                f = rnd.next_int(6)
                if d.hasOpening[f]:
                    of = _OPP[f]
                    d.hasOpening[f] = False
                    d.connections[f].hasOpening[of] = False
                    ok = d.findSource(it)
                    it += 1
                    if ok:
                        ok = d.connections[f].findSource(it)
                        it += 1
                    if ok:
                        n += 1
                    else:
                        d.hasOpening[f] = True
                        d.connections[f].hasOpening[of] = True
                att += 1
        defs += [roof, lw, rw]
        return defs
    def postProcess(self, lv, structureManager, generator, rnd, cb, chunkPos, referencePos):   # void
        waterHeight = max(63, 64) - self.bb[1]
        self.generateWaterBox(lv, cb, 0, 0, 0, 58, waterHeight, 58)
        self.generateWing(False, 0, lv, rnd, cb)
        self.generateWing(True, 33, lv, rnd, cb)
        self.generateEntranceArchs(lv, rnd, cb)
        self.generateEntranceWall(lv, rnd, cb)
        self.generateRoofPiece(lv, rnd, cb)
        self.generateLowerWall(lv, rnd, cb)
        self.generateMiddleWall(lv, rnd, cb)
        self.generateUpperWall(lv, rnd, cb)
        for pillarX in jrange(0, 7, 1):
            pillarZ = 0
            while pillarZ < 7:
                if pillarZ == 0  and  pillarX == 3:
                    pillarZ = 6
                bx = pillarX * 9
                bz = pillarZ * 9
                for w in jrange(0, 4, 1):
                    for d in jrange(0, 4, 1):
                        self.placeBlock(lv, BASE_LIGHT, bx + w, 0, bz + d, cb)
                        self.fillColumnDown(lv, BASE_LIGHT, bx + w, -1, bz + d, cb)
                if pillarX == 0  or  pillarX == 6:
                    pillarZ += 1
                    continue
                pillarZ += 6
        for i in jrange(0, 5, 1):
            self.generateWaterBox(lv, cb, -1 - i, 0 + i * 2, -1 - i, -1 - i, 23, 58 + i)
            self.generateWaterBox(lv, cb, 58 + i, 0 + i * 2, -1 - i, 58 + i, 23, 58 + i)
            self.generateWaterBox(lv, cb, 0 - i, 0 + i * 2, -1 - i, 57 + i, 23, -1 - i)
            self.generateWaterBox(lv, cb, 0 - i, 0 + i * 2, 58 + i, 57 + i, 23, 58 + i)
        for child in self.childPieces:
            if not _meets(child.bb, cb): continue
            child.postProcess(lv, structureManager, generator, rnd, cb, chunkPos, referencePos)
    def generateWing(self, isFlipped, xoff, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, xoff, 0, xoff + 23, 20):
            self.generateBox(lv, cb, xoff + 0, 0, 0, xoff + 24, 0, 20, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, xoff + 0, 1, 0, xoff + 24, 10, 20)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, xoff + i, i + 1, i, xoff + i, i + 1, 20, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, xoff + i + 7, i + 5, i + 7, xoff + i + 7, i + 5, 20, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, xoff + 17 - i, i + 5, i + 7, xoff + 17 - i, i + 5, 20, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, xoff + 24 - i, i + 1, i, xoff + 24 - i, i + 1, 20, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, xoff + i + 1, i + 1, i, xoff + 23 - i, i + 1, i, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, xoff + i + 8, i + 5, i + 7, xoff + 16 - i, i + 5, i + 7, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, xoff + 4, 4, 4, xoff + 6, 4, 20, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, xoff + 7, 4, 4, xoff + 17, 4, 6, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, xoff + 18, 4, 4, xoff + 20, 4, 20, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, xoff + 11, 8, 11, xoff + 13, 8, 20, BASE_GRAY, BASE_GRAY, False)
            self.placeBlock(lv, DOT_DECO_DATA, xoff + 12, 9, 12, cb)
            self.placeBlock(lv, DOT_DECO_DATA, xoff + 12, 9, 15, cb)
            self.placeBlock(lv, DOT_DECO_DATA, xoff + 12, 9, 18, cb)
            leftPos = xoff + (19 if isFlipped else 5)
            rightPos = xoff + (5 if isFlipped else 19)
            for z in range(20, 5 - 1, -3):
                self.placeBlock(lv, DOT_DECO_DATA, leftPos, 5, z, cb)
            for z in range(19, 7 - 1, -3):
                self.placeBlock(lv, DOT_DECO_DATA, rightPos, 5, z, cb)
            for i in jrange(0, 4, 1):
                pos = (xoff + 24 - (17 - i * 3)) if isFlipped else (xoff + 17 - i * 3)
                self.placeBlock(lv, DOT_DECO_DATA, pos, 5, 5, cb)
            self.placeBlock(lv, DOT_DECO_DATA, rightPos, 5, 5, cb)
            self.generateBox(lv, cb, xoff + 11, 1, 12, xoff + 13, 7, 12, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, xoff + 12, 1, 11, xoff + 12, 7, 13, BASE_GRAY, BASE_GRAY, False)
    def generateEntranceArchs(self, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, 22, 5, 35, 17):
            self.generateWaterBox(lv, cb, 25, 0, 0, 32, 8, 20)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 24, 2, 5 + i * 4, 24, 4, 5 + i * 4, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 22, 4, 5 + i * 4, 23, 4, 5 + i * 4, BASE_LIGHT, BASE_LIGHT, False)
                self.placeBlock(lv, BASE_LIGHT, 25, 5, 5 + i * 4, cb)
                self.placeBlock(lv, BASE_LIGHT, 26, 6, 5 + i * 4, cb)
                self.placeBlock(lv, LAMP_BLOCK, 26, 5, 5 + i * 4, cb)
                self.generateBox(lv, cb, 33, 2, 5 + i * 4, 33, 4, 5 + i * 4, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 34, 4, 5 + i * 4, 35, 4, 5 + i * 4, BASE_LIGHT, BASE_LIGHT, False)
                self.placeBlock(lv, BASE_LIGHT, 32, 5, 5 + i * 4, cb)
                self.placeBlock(lv, BASE_LIGHT, 31, 6, 5 + i * 4, cb)
                self.placeBlock(lv, LAMP_BLOCK, 31, 5, 5 + i * 4, cb)
                self.generateBox(lv, cb, 27, 6, 5 + i * 4, 30, 6, 5 + i * 4, BASE_GRAY, BASE_GRAY, False)
    def generateEntranceWall(self, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, 15, 20, 42, 21):
            self.generateBox(lv, cb, 15, 0, 21, 42, 0, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 26, 1, 21, 31, 3, 21)
            self.generateBox(lv, cb, 21, 12, 21, 36, 12, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 17, 11, 21, 40, 11, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 16, 10, 21, 41, 10, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 15, 7, 21, 42, 9, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 16, 6, 21, 41, 6, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 17, 5, 21, 40, 5, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 21, 4, 21, 36, 4, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 22, 3, 21, 26, 3, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 31, 3, 21, 35, 3, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 23, 2, 21, 25, 2, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 32, 2, 21, 34, 2, 21, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 28, 4, 20, 29, 4, 21, BASE_LIGHT, BASE_LIGHT, False)
            self.placeBlock(lv, BASE_LIGHT, 27, 3, 21, cb)
            self.placeBlock(lv, BASE_LIGHT, 30, 3, 21, cb)
            self.placeBlock(lv, BASE_LIGHT, 26, 2, 21, cb)
            self.placeBlock(lv, BASE_LIGHT, 31, 2, 21, cb)
            self.placeBlock(lv, BASE_LIGHT, 25, 1, 21, cb)
            self.placeBlock(lv, BASE_LIGHT, 32, 1, 21, cb)
            for i in jrange(0, 7, 1):
                self.placeBlock(lv, BASE_BLACK, 28 - i, 6 + i, 21, cb)
                self.placeBlock(lv, BASE_BLACK, 29 + i, 6 + i, 21, cb)
            for i in jrange(0, 4, 1):
                self.placeBlock(lv, BASE_BLACK, 28 - i, 9 + i, 21, cb)
                self.placeBlock(lv, BASE_BLACK, 29 + i, 9 + i, 21, cb)
            self.placeBlock(lv, BASE_BLACK, 28, 12, 21, cb)
            self.placeBlock(lv, BASE_BLACK, 29, 12, 21, cb)
            for i in jrange(0, 3, 1):
                self.placeBlock(lv, BASE_BLACK, 22 - i * 2, 8, 21, cb)
                self.placeBlock(lv, BASE_BLACK, 22 - i * 2, 9, 21, cb)
                self.placeBlock(lv, BASE_BLACK, 35 + i * 2, 8, 21, cb)
                self.placeBlock(lv, BASE_BLACK, 35 + i * 2, 9, 21, cb)
            self.generateWaterBox(lv, cb, 15, 13, 21, 42, 15, 21)
            self.generateWaterBox(lv, cb, 15, 1, 21, 15, 6, 21)
            self.generateWaterBox(lv, cb, 16, 1, 21, 16, 5, 21)
            self.generateWaterBox(lv, cb, 17, 1, 21, 20, 4, 21)
            self.generateWaterBox(lv, cb, 21, 1, 21, 21, 3, 21)
            self.generateWaterBox(lv, cb, 22, 1, 21, 22, 2, 21)
            self.generateWaterBox(lv, cb, 23, 1, 21, 24, 1, 21)
            self.generateWaterBox(lv, cb, 42, 1, 21, 42, 6, 21)
            self.generateWaterBox(lv, cb, 41, 1, 21, 41, 5, 21)
            self.generateWaterBox(lv, cb, 37, 1, 21, 40, 4, 21)
            self.generateWaterBox(lv, cb, 36, 1, 21, 36, 3, 21)
            self.generateWaterBox(lv, cb, 33, 1, 21, 34, 1, 21)
            self.generateWaterBox(lv, cb, 35, 1, 21, 35, 2, 21)
    def generateRoofPiece(self, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, 21, 21, 36, 36):
            self.generateBox(lv, cb, 21, 0, 22, 36, 0, 36, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 21, 1, 22, 36, 23, 36)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 21 + i, 13 + i, 21 + i, 36 - i, 13 + i, 21 + i, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 21 + i, 13 + i, 36 - i, 36 - i, 13 + i, 36 - i, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 21 + i, 13 + i, 22 + i, 21 + i, 13 + i, 35 - i, BASE_LIGHT, BASE_LIGHT, False)
                self.generateBox(lv, cb, 36 - i, 13 + i, 22 + i, 36 - i, 13 + i, 35 - i, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 25, 16, 25, 32, 16, 32, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 25, 17, 25, 25, 19, 25, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 32, 17, 25, 32, 19, 25, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 25, 17, 32, 25, 19, 32, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 32, 17, 32, 32, 19, 32, BASE_LIGHT, BASE_LIGHT, False)
            self.placeBlock(lv, BASE_LIGHT, 26, 20, 26, cb)
            self.placeBlock(lv, BASE_LIGHT, 27, 21, 27, cb)
            self.placeBlock(lv, LAMP_BLOCK, 27, 20, 27, cb)
            self.placeBlock(lv, BASE_LIGHT, 26, 20, 31, cb)
            self.placeBlock(lv, BASE_LIGHT, 27, 21, 30, cb)
            self.placeBlock(lv, LAMP_BLOCK, 27, 20, 30, cb)
            self.placeBlock(lv, BASE_LIGHT, 31, 20, 31, cb)
            self.placeBlock(lv, BASE_LIGHT, 30, 21, 30, cb)
            self.placeBlock(lv, LAMP_BLOCK, 30, 20, 30, cb)
            self.placeBlock(lv, BASE_LIGHT, 31, 20, 26, cb)
            self.placeBlock(lv, BASE_LIGHT, 30, 21, 27, cb)
            self.placeBlock(lv, LAMP_BLOCK, 30, 20, 27, cb)
            self.generateBox(lv, cb, 28, 21, 27, 29, 21, 27, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 27, 21, 28, 27, 21, 29, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 28, 21, 30, 29, 21, 30, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 30, 21, 28, 30, 21, 29, BASE_GRAY, BASE_GRAY, False)
    def generateLowerWall(self, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, 0, 21, 6, 58):
            self.generateBox(lv, cb, 0, 0, 21, 6, 0, 57, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 0, 1, 21, 6, 7, 57)
            self.generateBox(lv, cb, 4, 4, 21, 6, 4, 53, BASE_GRAY, BASE_GRAY, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, i, i + 1, 21, i, i + 1, 57 - i, BASE_LIGHT, BASE_LIGHT, False)
            for z in jrange(23, 53, 3):
                self.placeBlock(lv, DOT_DECO_DATA, 5, 5, z, cb)
            self.placeBlock(lv, DOT_DECO_DATA, 5, 5, 52, cb)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, i, i + 1, 21, i, i + 1, 57 - i, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 4, 1, 52, 6, 3, 52, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 5, 1, 51, 5, 3, 53, BASE_GRAY, BASE_GRAY, False)
        if self.chunkIntersects(cb, 51, 21, 58, 58):
            self.generateBox(lv, cb, 51, 0, 21, 57, 0, 57, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 51, 1, 21, 57, 7, 57)
            self.generateBox(lv, cb, 51, 4, 21, 53, 4, 53, BASE_GRAY, BASE_GRAY, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 57 - i, i + 1, 21, 57 - i, i + 1, 57 - i, BASE_LIGHT, BASE_LIGHT, False)
            for z in jrange(23, 53, 3):
                self.placeBlock(lv, DOT_DECO_DATA, 52, 5, z, cb)
            self.placeBlock(lv, DOT_DECO_DATA, 52, 5, 52, cb)
            self.generateBox(lv, cb, 51, 1, 52, 53, 3, 52, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 52, 1, 51, 52, 3, 53, BASE_GRAY, BASE_GRAY, False)
        if self.chunkIntersects(cb, 0, 51, 57, 57):
            self.generateBox(lv, cb, 7, 0, 51, 50, 0, 57, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 7, 1, 51, 50, 10, 57)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, i + 1, i + 1, 57 - i, 56 - i, i + 1, 57 - i, BASE_LIGHT, BASE_LIGHT, False)
    def generateMiddleWall(self, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, 7, 21, 13, 50):
            self.generateBox(lv, cb, 7, 0, 21, 13, 0, 50, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 7, 1, 21, 13, 10, 50)
            self.generateBox(lv, cb, 11, 8, 21, 13, 8, 53, BASE_GRAY, BASE_GRAY, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, i + 7, i + 5, 21, i + 7, i + 5, 54, BASE_LIGHT, BASE_LIGHT, False)
            for z in jrange(21, 45 + 1, 3):
                self.placeBlock(lv, DOT_DECO_DATA, 12, 9, z, cb)
        if self.chunkIntersects(cb, 44, 21, 50, 54):
            self.generateBox(lv, cb, 44, 0, 21, 50, 0, 50, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 44, 1, 21, 50, 10, 50)
            self.generateBox(lv, cb, 44, 8, 21, 46, 8, 53, BASE_GRAY, BASE_GRAY, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 50 - i, i + 5, 21, 50 - i, i + 5, 54, BASE_LIGHT, BASE_LIGHT, False)
            for z in jrange(21, 45 + 1, 3):
                self.placeBlock(lv, DOT_DECO_DATA, 45, 9, z, cb)
        if self.chunkIntersects(cb, 8, 44, 49, 54):
            self.generateBox(lv, cb, 14, 0, 44, 43, 0, 50, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 14, 1, 44, 43, 10, 50)
            for x in jrange(12, 45 + 1, 3):
                self.placeBlock(lv, DOT_DECO_DATA, x, 9, 45, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 9, 52, cb)
                if x != 12  and  x != 18  and  x != 24  and  x != 33  and  x != 39  and  x != 45: continue
                self.placeBlock(lv, DOT_DECO_DATA, x, 9, 47, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 9, 50, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 10, 45, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 10, 46, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 10, 51, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 10, 52, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 11, 47, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 11, 50, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 12, 48, cb)
                self.placeBlock(lv, DOT_DECO_DATA, x, 12, 49, cb)
            for i in jrange(0, 3, 1):
                self.generateBox(lv, cb, 8 + i, 5 + i, 54, 49 - i, 5 + i, 54, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 11, 8, 54, 46, 8, 54, BASE_LIGHT, BASE_LIGHT, False)
            self.generateBox(lv, cb, 14, 8, 44, 43, 8, 53, BASE_GRAY, BASE_GRAY, False)
    def generateUpperWall(self, lv, rnd, cb):   # void
        if self.chunkIntersects(cb, 14, 21, 20, 43):
            self.generateBox(lv, cb, 14, 0, 21, 20, 0, 43, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 14, 1, 22, 20, 14, 43)
            self.generateBox(lv, cb, 18, 12, 22, 20, 12, 39, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 18, 12, 21, 20, 12, 21, BASE_LIGHT, BASE_LIGHT, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, i + 14, i + 9, 21, i + 14, i + 9, 43 - i, BASE_LIGHT, BASE_LIGHT, False)
            for z in jrange(23, 39 + 1, 3):
                self.placeBlock(lv, DOT_DECO_DATA, 19, 13, z, cb)
        if self.chunkIntersects(cb, 37, 21, 43, 43):
            self.generateBox(lv, cb, 37, 0, 21, 43, 0, 43, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 37, 1, 22, 43, 14, 43)
            self.generateBox(lv, cb, 37, 12, 22, 39, 12, 39, BASE_GRAY, BASE_GRAY, False)
            self.generateBox(lv, cb, 37, 12, 21, 39, 12, 21, BASE_LIGHT, BASE_LIGHT, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 43 - i, i + 9, 21, 43 - i, i + 9, 43 - i, BASE_LIGHT, BASE_LIGHT, False)
            for z in jrange(23, 39 + 1, 3):
                self.placeBlock(lv, DOT_DECO_DATA, 38, 13, z, cb)
        if self.chunkIntersects(cb, 15, 37, 42, 43):
            self.generateBox(lv, cb, 21, 0, 37, 36, 0, 43, BASE_GRAY, BASE_GRAY, False)
            self.generateWaterBox(lv, cb, 21, 1, 37, 36, 14, 43)
            self.generateBox(lv, cb, 21, 12, 37, 36, 12, 39, BASE_GRAY, BASE_GRAY, False)
            for i in jrange(0, 4, 1):
                self.generateBox(lv, cb, 15 + i, i + 9, 43 - i, 42 - i, i + 9, 43 - i, BASE_LIGHT, BASE_LIGHT, False)
            for x in jrange(21, 36 + 1, 3):
                self.placeBlock(lv, DOT_DECO_DATA, x, 13, 38, cb)


# ── the start ────────────────────────────────────────────────────────────────
class _Rand:
    """The structure random: WorldgenRandom(LegacyRandomSource).setLargeFeatureSeed(seed, chunk x, chunk z)."""

    def __init__(self, seed, cx, cz):
        import stronghold_eyes as se
        self.r = se.JavaRandom(0)
        self.r.setLargeFeatureSeed(se._to_int64(int(seed)), cx, cz)

    def next_int(self, n):
        return self.r.nextInt_bound(n)

    def next_int_signed(self):
        v = self.r.next(32)
        return v - (1 << 32) if v >= (1 << 31) else v

    def next_bool(self):
        return self.r.nextBoolean()

    def next_float(self):
        return self.r.nextFloat()


_HORIZONTAL = (NORTH, EAST, SOUTH, WEST)            # Direction.Plane.HORIZONTAL


def building(seed, cx, cz):
    """OceanMonumentStructure.generatePieces: the MonumentBuilding started in chunk (cx, cz)."""
    r = _Rand(seed, cx, cz)
    d = _HORIZONTAL[r.next_int(4)]
    return MonumentBuilding(r, cx * 16 - 29, cz * 16 - 29, d)
