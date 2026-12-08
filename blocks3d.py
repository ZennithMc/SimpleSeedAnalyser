"""blocks3d.py — (21/11) block states for the 3D view: the game's block-state table (loot_tables/blocks3d.json.gz,
dumped from the game by tools/view3d/BlockDump.java) and the palette of the states in use.

A state is written like the game writes it: "minecraft:oak_log[axis=y]" (properties in the game's order).
Palette ids are small ints (uint16 in the chunk arrays); per id the palette keeps the name, the properties and
the flags of the game (air, blocks motion, solid, replaceable, fluid…).
"""
import gzip
import json
import os
import threading

F_AIR, F_MOTION, F_SOLID, F_REPLACEABLE, F_FLUID, F_OCCLUDE = 1, 2, 4, 8, 16, 32
F_STURDY_UP, F_FULL, F_SOLID_RENDER, F_STURDY_DOWN, F_STURDY_SIDE = 64, 128, 256, 1024, 2048

# renamed blocks (old name → current name)
ALIASES = {"minecraft:grass": "minecraft:short_grass", "minecraft:chain": "minecraft:iron_chain"}

_DB = None
_DB_LOCK = threading.Lock()


def _db():
    global _DB
    if _DB is None:
        with _DB_LOCK:
            if _DB is None:
                p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "loot_tables", "blocks3d.json.gz")
                with gzip.open(p, "rt", encoding="utf-8") as f:
                    _DB = json.load(f)["blocks"]
    return _DB


def block_info(name):
    db = _db()
    name = ALIASES.get(name, name) if name not in db else name
    return name, db.get(name)


def parse_state(s):
    """'minecraft:x[a=b,c=d]' → (name, {a: b, c: d})."""
    name, _, rest = s.partition("[")
    props = {}
    if rest:
        for kv in rest.rstrip("]").split(","):
            if kv:
                k, _, v = kv.partition("=")
                props[k] = v
    if ":" not in name:
        name = "minecraft:" + name
    return name, props


class Palette:
    """State string ↔ id, with the game's flags per id."""

    def __init__(self, first=()):
        self.names = []        # canonical state strings
        self.block = []        # block name per id
        self.props = []        # dict per id
        self.flags = []        # int per id
        self.fluid = []        # 0 none, 1 water, 2 lava
        self.fluid_src = []    # True when a source (amount 8)
        self.light = []
        self.color = []        # map colour (0xRRGGBB)
        self.ids = {}
        self.lock = threading.Lock()
        self._with = {}
        for s in first:
            self.id(s)

    def canonical(self, name, props=None):
        """The game's string of a state: missing properties take the default state's values."""
        name, info = block_info(name)
        if info is None:
            return name, {}, None
        dflt = {}
        if info.get("default"):
            dflt = dict(kv.split("=", 1) for kv in info["default"].split(","))
        out = {}
        for k, vals in info["props"]:
            v = (props or {}).get(k, dflt.get(k, vals[0]))
            v = str(v).lower() if isinstance(v, bool) else str(v)
            out[k] = v if v in vals else dflt.get(k, vals[0])
        key = ",".join(f"{k}={out[k]}" for k, _ in info["props"])
        return name, out, info["states"].get(key)

    def id(self, s: str) -> int:
        i = self.ids.get(s)
        if i is not None:
            return i
        name, props = parse_state(s)
        return self.state(name, props, alias=s)

    def state(self, name, props=None, alias=None) -> int:
        name, out, st = self.canonical(name, props)
        key = name + ("[" + ",".join(f"{k}={v}" for k, v in out.items()) + "]" if out else "")
        i = self.ids.get(key)
        if i is None:
            with self.lock:
                i = self.ids.get(key)
                if i is None:
                    i = len(self.names)
                    self.names.append(key)
                    self.block.append(name)
                    self.props.append(out)
                    if st is None:      # unknown block: a plain solid block
                        st = [F_MOTION | F_SOLID | F_OCCLUDE | F_STURDY_UP | F_FULL | F_SOLID_RENDER
                              | F_STURDY_DOWN | F_STURDY_SIDE, "-", 0, 0x808080, 15]
                    self.flags.append(int(st[0]))
                    fl = st[1]
                    self.fluid.append(1 if "water" in fl else 2 if "lava" in fl else 0)
                    self.fluid_src.append(fl.endswith(":8") and not fl.startswith("flowing"))
                    self.light.append(int(st[2]))
                    self.color.append(int(st[3]))
                    self.ids[key] = i
        if alias is not None and alias != key:
            self.ids[alias] = i
        return i

    def with_prop(self, i, k, v):
        """The same block with one property changed (unchanged when the block hasn't it)."""
        ck = (i, k, v)
        r = self._with.get(ck)
        if r is None:
            p = self.props[i]
            if k not in p:
                r = i
            else:
                q = dict(p)
                q[k] = str(v).lower() if isinstance(v, bool) else str(v)
                r = self.state(self.block[i], q)
            self._with[ck] = r
        return r

    def name(self, i):
        return self.block[i]

    def has_prop(self, i, k):
        return k in self.props[i]

    def get_prop(self, i, k, default=None):
        return self.props[i].get(k, default)


PALETTE = Palette(("minecraft:air", "minecraft:stone", "minecraft:water", "minecraft:lava",
                   "minecraft:bedrock", "minecraft:deepslate", "minecraft:packed_ice",
                   "minecraft:snow_block", "minecraft:ice", "minecraft:snow", "minecraft:grass_block",
                   "minecraft:dirt"))


# ── (27/11) rotations / mirrors and sturdy faces of every state (loot_tables/blockrot.json.gz, RotDump.java) ──
_ROT = None
_ROT_LOCK = threading.Lock()


def _rotdb():
    global _ROT
    if _ROT is None:
        with _ROT_LOCK:
            if _ROT is None:
                p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "loot_tables", "blockrot.json.gz")
                try:
                    with gzip.open(p, "rt", encoding="utf-8") as f:
                        _ROT = json.load(f)
                except OSError:
                    _ROT = {"rot": {}, "sturdy": {}}
    return _ROT


ROT_NONE, ROT_CW90, ROT_180, ROT_CCW90 = 0, 1, 2, 3
MIRROR_NONE, MIRROR_LEFT_RIGHT, MIRROR_FRONT_BACK = 0, 1, 2
_SM_CACHE = {}
_TR_CACHE = {}


def sturdy_mask(i):
    """Faces the state is sturdy on (isFaceSturdy, FULL support): bit 1 << direction (down, up, north, south, west,
    east)."""
    m = _SM_CACHE.get(i)
    if m is None:
        m = _SM_CACHE[i] = int(_rotdb()["sturdy"].get(PALETTE.names[i], 0))
    return m


def transform(i, rot=ROT_NONE, mirror=MIRROR_NONE):
    """state.mirror(mirror).rotate(rot), as the game's blocks do it."""
    if rot == ROT_NONE and mirror == MIRROR_NONE:
        return i
    k = (i, rot, mirror)
    r = _TR_CACHE.get(k)
    if r is None:
        db = _rotdb()["rot"]
        s = PALETTE.names[i]
        if mirror != MIRROR_NONE:
            t = db.get(s)
            s = t[2 + mirror] if t else s
        if rot != ROT_NONE:
            t = db.get(s)
            s = t[rot - 1] if t else s
        r = _TR_CACHE[k] = PALETTE.id(s)
    return r
