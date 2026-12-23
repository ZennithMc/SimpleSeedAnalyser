"""struct3d.py — (27/11) the structures of the 3D view, block by block as the game places them (26.2 code):
StructureTemplate.placeInWorld (processors, rotation / mirror of the states, waterlogging, the loot-seed draws of the
containers), the jigsaw structures' pieces (villages, pillager outposts…: SinglePoolElement / Legacy / Feature / List),
the Beardifier inputs of the terrain, and the per-step placement of the starts in a chunk (ChunkGenerator.
applyBiomeDecoration: the structures of a step first, each with setFeatureSeed(decoration seed, index, step)).

Templates are read from the Minecraft jar (data/minecraft/structure/*.nbt), the processor lists from the jar too.
"""
from __future__ import annotations

import json
import os
import threading

from blocks3d import PALETTE as P, F_FULL, transform as btransform
import nbt_read

# GenerationStep.Decoration
RAW_GENERATION, LAKES, LOCAL_MODIFICATIONS, UNDERGROUND_STRUCTURES, SURFACE_STRUCTURES, STRONGHOLDS, \
    UNDERGROUND_ORES, UNDERGROUND_DECORATION, FLUID_SPRINGS, VEGETAL_DECORATION, TOP_LAYER_MODIFICATION = range(11)
_STEP = {"raw_generation": 0, "lakes": 1, "local_modifications": 2, "underground_structures": 3,
         "surface_structures": 4, "strongholds": 5, "underground_ores": 6, "underground_decoration": 7,
         "fluid_springs": 8, "vegetal_decoration": 9, "top_layer_modification": 10}

CONTAINERS = {"minecraft:chest", "minecraft:trapped_chest", "minecraft:barrel", "minecraft:dispenser",
              "minecraft:dropper", "minecraft:hopper", "minecraft:decorated_pot", "minecraft:crafter"}


def _mc(n):
    return n if ":" in n else "minecraft:" + n


# ── the jar ──────────────────────────────────────────────────────────────────
_S3D = None


def version_data(mc):
    """(28/11) {"steps", "structure", "biome_tags"} of version `mc` (loot_tables/structures3d.json.gz, built by
    tools/view3d/build_struct3d_data.py), or None."""
    global _S3D
    if _S3D is None:
        import gzip
        try:
            with gzip.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "loot_tables",
                                        "structures3d.json.gz"), "rt") as f:
                _S3D = json.load(f)
        except Exception:          # noqa: BLE001
            _S3D = {}
    from world3d import data_version
    return _S3D.get(data_version(mc) or "")


class Jar:
    """Reads the version's data from the Minecraft jar (templates, processor lists, structures)."""

    def __init__(self, path, mc=None):
        self.path = path
        self.mc = mc
        self.ver = version_data(mc) if mc is not None else None     # (28/11) the shown version's structures
        import mc_assets
        self.z = mc_assets.JarZip.open(path)         # (23/12) shared with the textures
        self.names = set(self.z.namelist())
        self.sdir = "data/minecraft/structure/" if any(n.startswith("data/minecraft/structure/")
                                                       for n in self.names) else "data/minecraft/structures/"
        self._tpl = {}
        self._json = {}
        self.lock = threading.Lock()

    def read(self, name):
        with self.lock:
            return self.z.read(name)

    def json(self, kind, name):
        """data/minecraft/worldgen/<kind>/<name>.json (None if absent)."""
        name = name.split(":", 1)[1] if ":" in name else name
        if kind in ("structure", "processor_list") and self.ver is not None:     # (28/11) the version's own
            return self.ver[kind].get(name)                                       # (None: not in it)
        k = (kind, name)
        if k not in self._json:
            p = f"data/minecraft/worldgen/{kind}/{name}.json"
            self._json[k] = json.loads(self.read(p)) if p in self.names else None
        return self._json[k]

    def template(self, loc):
        loc = loc.split(":", 1)[1] if ":" in loc else loc
        t = self._tpl.get(loc)
        if t is None:
            p = self.sdir + loc + ".nbt"
            t = Template(nbt_read.load(self.read(p))) if p in self.names else Template(None)
            self._tpl[loc] = t
        return t

    def structures_by_step(self):
        """{step: [[structure names], …]}: the groups of the version's structures in the order they get their
        feature seed index (one per group; 1.18.2: one per StructureFeature), (28/11) from the version's data
        (loot_tables/structures3d.json.gz), else the jar's structures in registry (alphabetical) order."""
        k = ("_steps",)
        if k not in self._json:
            out = {}
            if self.ver is not None:
                for st, groups in self.ver["steps"].items():
                    out[_STEP.get(st, 4)] = [list(g) for g in groups]
            else:
                pre = "data/minecraft/worldgen/structure/"
                for n in sorted(x for x in self.names if x.startswith(pre) and x.endswith(".json")):
                    nm = n[len(pre):-5]
                    if "/" in nm:
                        continue
                    d = json.loads(self.read(n))
                    out.setdefault(_STEP.get(d.get("step", "surface_structures"), 4), []).append([nm])
            self._json[k] = out
        return self._json[k]

    def biome_tag(self, tag):
        """(28/11) the values of biome tag `tag` ("minecraft:…"): the version's, else the jar's (None if absent)."""
        if self.ver is not None:
            return self.ver["biome_tags"].get(tag)
        p = "data/minecraft/tags/worldgen/biome/" + tag.split(":", 1)[1] + ".json"
        return json.loads(self.read(p)).get("values", []) if p in self.names else None


def _state_str(st):
    st = nbt_read.block_state(st)
    n = _mc(st["Name"])
    p = st.get("Properties")
    return P.state(n, p or {})


class Template:
    """A structure template: size and palettes of (x, y, z, state id, nbt) in the game's order
    (full blocks, then the others, then the block entities, each sorted by y, x, z)."""

    def __init__(self, d):
        self.size = (0, 0, 0)
        self.palettes = []
        if d is None:
            return
        self.size = tuple(d.get("size", (0, 0, 0)))
        pals = d.get("palettes") or ([d["palette"]] if "palette" in d else [])
        for pal in pals:
            ids = [_state_str(s) for s in pal]
            full, ents, other = [], [], []
            for b in d.get("blocks", []):
                x, y, z = b["pos"]
                s = ids[b["state"]]
                nbt = b.get("nbt")
                e = (x, y, z, s, nbt)
                if nbt is not None:
                    ents.append(e)
                elif (P.flags[s] & F_FULL) and P.block[s] not in _DYNAMIC_SHAPE:
                    full.append(e)
                else:
                    other.append(e)
            key = lambda e: (e[1], e[0], e[2])        # noqa: E731
            self.palettes.append(sorted(full, key=key) + sorted(other, key=key) + sorted(ents, key=key))


_DYNAMIC_SHAPE = {"minecraft:moving_piston", "minecraft:scaffolding", "minecraft:shulker_box"}


# ── randoms ──────────────────────────────────────────────────────────────────
def mth_seed(x, y, z):
    """Mth.getSeed(x, y, z)."""
    def s32(v):
        v &= 0xFFFFFFFF
        return v - (1 << 32) if v >= (1 << 31) else v
    s = s32(x * 3129871) ^ (z * 116129781) ^ y
    s = (s * s * 42317861 + s * 11) & 0xFFFFFFFFFFFFFFFF
    s = s - (1 << 64) if s >= (1 << 63) else s
    return s >> 16


def pos_random(x, y, z):
    """RandomSource.create(Mth.getSeed(pos)) (a LegacyRandomSource)."""
    from deco_core import LRand
    return LRand(mth_seed(x, y, z))


# ── processors ───────────────────────────────────────────────────────────────
def _tagset(ctx, v):
    if isinstance(v, str) and v.startswith("#"):
        return frozenset(ctx.tags.get(v[1:], ()))
    if isinstance(v, str):
        return frozenset([_mc(v)])
    return frozenset(_mc(x) for x in v)


def _rule_test(o, ctx):
    """RuleTest JSON → f(state id, random) → bool."""
    from deco_core import f32
    t = _mc(o.get("predicate_type", "minecraft:always_true"))
    if t == "minecraft:always_true":
        return lambda s, r: True
    if t == "minecraft:block_match":
        b = _mc(o["block"])
        return lambda s, r: P.block[s] == b
    if t == "minecraft:blockstate_match":
        want = _state_str(o["block_state"])
        return lambda s, r: s == want
    if t == "minecraft:tag_match":
        tg = _tagset(ctx, "#" + _mc(o["tag"]).lstrip("#"))
        return lambda s, r: P.block[s] in tg
    if t == "minecraft:random_block_match":
        b, pr = _mc(o["block"]), f32(o["probability"])
        return lambda s, r: P.block[s] == b and r.next_float() < pr
    if t == "minecraft:random_blockstate_match":
        want, pr = _state_str(o["block_state"]), f32(o["probability"])
        return lambda s, r: s == want and r.next_float() < pr
    raise NotImplementedError(t)


def _pos_test(o):
    """PosRuleTest JSON → f(template pos, world pos, reference, random) → bool."""
    from deco_core import f32
    if o is None:
        return lambda lp, wp, rp, r: True
    t = _mc(o.get("predicate_type", "minecraft:always_true"))
    if t == "minecraft:always_true":
        return lambda lp, wp, rp, r: True
    mn, mx = f32(o.get("min_chance", 0.0)), f32(o.get("max_chance", 0.0))
    d0, d1 = int(o.get("min_dist", 0)), int(o.get("max_dist", 0))

    def lerp(dist):
        tt = f32(f32(f32(dist) - f32(d0)) / f32(f32(d1) - f32(d0)))
        return mn if tt < 0 else mx if tt > 1 else f32(mn + f32(tt * f32(mx - mn)))
    if t == "minecraft:linear_pos":
        def f(lp, wp, rp, r):
            dist = abs(wp[0] - rp[0]) + abs(wp[1] - rp[1]) + abs(wp[2] - rp[2])
            v = r.next_float()
            return v <= lerp(dist)
        return f
    if t == "minecraft:axis_aligned_linear_pos":
        ax = {"x": 0, "y": 1, "z": 2}[o.get("axis", "y")]

        def f(lp, wp, rp, r):
            dist = int(f32(abs(wp[ax] - rp[ax])))
            v = r.next_float()
            return v <= lerp(dist)
        return f
    raise NotImplementedError(t)


class Info:
    __slots__ = ("pos", "state", "nbt")

    def __init__(self, pos, state, nbt):
        self.pos, self.state, self.nbt = pos, state, nbt


def processor(o, ctx):
    """A StructureProcessor JSON → f(lv, position, reference, template pos, info, settings) → Info or None."""
    from deco_core import f32, HM_WS_WG, HM_OF_WG
    t = _mc(o.get("processor_type", ""))
    if t == "minecraft:block_ignore":
        ign = frozenset(_mc(nbt_read.block_state(b)["Name"]) for b in o.get("blocks", []))
        return lambda lv, pos, ref, lp, inf, st: None if P.block[inf.state] in ign else inf
    if t == "minecraft:rule":
        rules = []
        for ru in o.get("rules", []):
            rules.append((_rule_test(ru["input_predicate"], ctx),
                          _rule_test(ru.get("location_predicate", {"predicate_type": "minecraft:always_true"}), ctx),
                          _pos_test(ru.get("position_predicate")), _state_str(ru["output_state"])))

        def rule(lv, pos, ref, lp, inf, st):
            r = pos_random(*inf.pos)
            loc = lv.get(*inf.pos)
            for it, lt, pt, out in rules:
                if it(inf.state, r) and lt(loc, r) and pt(lp, inf.pos, ref, r):
                    return Info(inf.pos, out, inf.nbt)
            return inf
        return rule
    if t == "minecraft:block_rot":
        integ = f32(o["integrity"])
        rot_tag = _tagset(ctx, o["rottable_blocks"]) if "rottable_blocks" in o else None

        def brot(lv, pos, ref, lp, inf, st):
            r = st.random(inf.pos)
            if (rot_tag is not None and P.block[inf.state] not in rot_tag) or r.next_float() <= integ:
                return inf
            return None
        return brot
    if t == "minecraft:gravity":
        hm = {"WORLD_SURFACE_WG": HM_WS_WG, "OCEAN_FLOOR_WG": HM_OF_WG}.get(o.get("heightmap", "WORLD_SURFACE_WG"))
        if hm is None:
            from deco_core import HM_NAMES
            hm = HM_NAMES[o.get("heightmap")]
        off = int(o.get("offset", 0))

        def grav(lv, pos, ref, lp, inf, st):
            h = lv.height(hm, inf.pos[0], inf.pos[2]) + off
            return Info((inf.pos[0], h + lp[1], inf.pos[2]), inf.state, inf.nbt)
        return grav
    if t == "minecraft:jigsaw_replacement":
        def jig(lv, pos, ref, lp, inf, st):
            if P.block[inf.state] != "minecraft:jigsaw":
                return inf
            if inf.nbt is None:
                return inf
            fs = inf.nbt.get("final_state", "minecraft:air")
            s = P.id(fs if ":" in fs.split("[")[0] else "minecraft:" + fs)
            if P.block[s] == "minecraft:structure_void":
                return None
            return Info(inf.pos, s, None)
        return jig
    if t == "minecraft:protected_blocks":
        cant = _tagset(ctx, o["value"])
        return lambda lv, pos, ref, lp, inf, st: None if P.block[lv.get(*inf.pos)] in cant else inf
    if t == "minecraft:lava_submerged_block":
        def lava(lv, pos, ref, lp, inf, st):
            if P.block[lv.get(*inf.pos)] == "minecraft:lava" and not (P.flags[inf.state] & F_FULL):
                return Info(inf.pos, P.state("minecraft:lava"), inf.nbt)
            return inf
        return lava
    if t == "minecraft:nop":
        return lambda lv, pos, ref, lp, inf, st: inf
    if t == "minecraft:block_age":
        return _block_age(o, ctx)
    if t == "minecraft:capped":                    # (03/12) the trail ruins' archaeology (suspicious gravel)
        import struct3d_tpl as stpl
        from deco_core import int_provider
        return stpl.capped(processor(o["delegate"], ctx), int_provider(o["limit"]))
    raise NotImplementedError(t)


def _block_age(o, ctx):
    """BlockAgeProcessor (ruined portals…)."""
    from deco_core import f32
    moss = f32(o.get("mossiness", 0.0))
    stairs, slabs, walls = (_tagset(ctx, "#minecraft:" + k) for k in ("stairs", "slabs", "walls"))
    H = ("north", "east", "south", "west")

    def rnd_stairs(r, block):
        f = H[r.next_int(4)]
        h = ("top", "bottom")[r.next_int(2)]
        return P.state(block, {"facing": f, "half": h})

    def with_props_of(block, s):
        return P.state(block, dict(P.props[s]))

    def pick(r, non, mossy):
        if r.next_float() < moss:
            return mossy[r.next_int(len(mossy))]
        return non[r.next_int(len(non))]
    non_mossy = None

    def age(lv, pos, ref, lp, inf, st):
        nonlocal non_mossy
        if non_mossy is None:
            non_mossy = [P.state("minecraft:stone_slab"), P.state("minecraft:stone_brick_slab")]
        r = st.random(inf.pos)
        s = inf.state
        n = P.block[s]
        new = None
        if n in ("minecraft:stone_bricks", "minecraft:stone", "minecraft:chiseled_stone_bricks"):
            if not (r.next_float() >= f32(0.5)):
                a = [P.state("minecraft:cracked_stone_bricks"), rnd_stairs(r, "minecraft:stone_brick_stairs")]
                b = [P.state("minecraft:mossy_stone_bricks"), rnd_stairs(r, "minecraft:mossy_stone_brick_stairs")]
                new = pick(r, a, b)
        elif n in stairs:
            if not (r.next_float() >= f32(0.5)):
                b = [with_props_of("minecraft:mossy_stone_brick_stairs", s), P.state("minecraft:mossy_stone_brick_slab")]
                new = pick(r, non_mossy, b)
        elif n in slabs:
            if r.next_float() < moss:
                new = with_props_of("minecraft:mossy_stone_brick_slab", s)
        elif n in walls:
            if r.next_float() < moss:
                new = with_props_of("minecraft:mossy_stone_brick_wall", s)
        elif n == "minecraft:obsidian":
            if r.next_float() < f32(0.15):
                new = P.state("minecraft:crying_obsidian")
        return Info(inf.pos, new, inf.nbt) if new is not None else inf
    return age


def processor_list(o, ctx, jar):
    """A processor list (a name in the jar, or inline {processors: [...]} / a list) → [processor]."""
    if isinstance(o, str):
        d = jar.json("processor_list", o)
        o = d if d is not None else {"processors": []}
    if isinstance(o, dict):
        o = o.get("processors", [])
    return [processor(p, ctx) for p in o]


# ── placement settings ───────────────────────────────────────────────────────
class Settings:
    """StructurePlaceSettings (the parts used here)."""

    def __init__(self, rot=0, mirror=0, pivot=(0, 0, 0), box=None, procs=(), random=None, waterlog=True,
                 known_shape=True):
        self.rot, self.mirror, self.pivot, self.box = rot, mirror, pivot, box
        self.procs = list(procs)
        self._random = random
        self.waterlog = waterlog
        self.known_shape = known_shape

    def random(self, pos):
        if self._random is not None:
            return self._random
        return pos_random(*pos)


def transform_pos(p, mirror, rot, pivot):
    x, y, z = p
    mirrored = True
    if mirror == 1:          # LEFT_RIGHT
        z = -z
    elif mirror == 2:        # FRONT_BACK
        x = -x
    else:
        mirrored = False
    px, pz = pivot[0], pivot[2]
    if rot == 2:
        return (px + px - x, y, pz + pz - z)
    if rot == 3:
        return (px - pz + z, y, px + pz - x)
    if rot == 1:
        return (px + pz - z, y, pz - px + x)
    return (x, y, z) if mirrored else tuple(p)


def _in_box(b, p):
    return b is None or (b[0] <= p[0] <= b[3] and b[1] <= p[1] <= b[4] and b[2] <= p[2] <= b[5])


def process_infos(lv, tpl_blocks, position, reference, st):
    """StructureTemplate.processBlockInfos: each block through the processors (only the box's blocks unless a
    processor evaluates the entire piece, e.g. CappedProcessor), then each processor's finalizeProcessing."""
    entire = any(getattr(pr, "entire", False) for pr in st.procs)
    out, orig = [], []
    for (x, y, z, s, nbt) in tpl_blocks:
        wp = transform_pos((x, y, z), st.mirror, st.rot, st.pivot)
        wp = (wp[0] + position[0], wp[1] + position[1], wp[2] + position[2])
        if not entire and not _in_box(st.box, wp):
            continue
        inf = Info(wp, s, nbt)
        for pr in st.procs:
            inf = pr(lv, position, reference, (x, y, z), inf, st)
            if inf is None:
                break
        if inf is not None:
            out.append(inf)
            orig.append((x, y, z))
    for pr in st.procs:
        fin = getattr(pr, "finalize", None)
        if fin is not None:
            out = fin(lv, position, reference, orig, out, st)
    return out


def place_in_world(lv, tpl, position, reference, st, rnd):
    """StructureTemplate.placeInWorld → True if placed (False: empty template)."""
    if not tpl.palettes:
        return False
    # getRandomPalette: nextInt(size) — a draw even for one palette (it counts when the settings carry a random:
    # fossils)
    blocks = tpl.palettes[st.random(position).next_int(len(tpl.palettes))]
    sx, sy, sz = tpl.size
    if not blocks or sx < 1 or sy < 1 or sz < 1:
        return False
    infos = process_infos(lv, blocks, position, reference, st)
    to_fill, locked = [], set()
    for inf in infos:
        p = inf.pos
        if not _in_box(st.box, p):
            continue
        prev = lv.get(*p) if st.waterlog else None
        s = btransform(inf.state, st.rot, st.mirror)
        if not lv.set(*p, s):
            continue
        if inf.nbt is not None and P.block[s] in CONTAINERS:
            rnd.next_long()                      # LootTableSeed
        if prev is None:
            continue
        if P.fluid[s] != 0 and P.fluid_src[s]:
            locked.add(p)
            continue
        if not P.has_prop(s, "waterlogged"):
            continue
        if P.props[s].get("waterlogged") == "false" and P.fluid[prev] == 1 and P.fluid_src[prev]:
            lv.set(*p, P.with_prop(s, "waterlogged", "true"))
        if not (P.fluid[prev] != 0 and P.fluid_src[prev]):
            to_fill.append(p)
    filled = True
    dirs = ((0, 1, 0), (0, 0, -1), (1, 0, 0), (0, 0, 1), (-1, 0, 0))
    while filled and to_fill:
        filled = False
        keep = []
        for p in to_fill:
            cur = lv.get(*p)
            src = P.fluid[cur] != 0 and P.fluid_src[cur]
            fl = P.fluid[cur] if src else 0
            for d in dirs:
                if src:
                    break
                q = (p[0] + d[0], p[1] + d[1], p[2] + d[2])
                n = lv.get(*q)
                if P.fluid[n] != 0 and P.fluid_src[n] and q not in locked:
                    src, fl = True, P.fluid[n]
            if not src or not P.has_prop(cur, "waterlogged"):
                keep.append(p)
                continue
            if fl == 1 and P.props[cur].get("waterlogged") == "false":
                lv.set(*p, P.with_prop(cur, "waterlogged", "true"))
            filled = True
        to_fill = keep
    return True


def chunk_box(cx, cz):
    """ChunkGenerator.getWritableArea: the chunk, y min + 1 … max."""
    return (cx * 16, -64 + 1, cz * 16, cx * 16 + 15, 320, cz * 16 + 15)


# ── jigsaw pieces ────────────────────────────────────────────────────────────
class JigsawPlacer:
    """Places the pieces of a jigsaw start (jigsaw.layout) in a chunk, as PoolElementStructurePiece.postProcess."""

    def __init__(self, ctx, jar, g, waterlog=True):
        self.ctx, self.jar, self.g = ctx, jar, g
        self._procs = {}
        self.waterlog = waterlog            # (27/11) liquid_settings: ignore_waterlogging (trial chambers)

    def _element_procs(self, el):
        k = id(el)
        p = self._procs.get(k)
        if p is None:
            pr = el.procs
            if isinstance(pr, str):
                d = self.g.d.get("processors", {}).get(pr.split(":", 1)[-1])
                pr = d if d is not None else pr
            if pr is None:
                pr = {"processors": []}
            p = self._procs[k] = processor_list(pr, self.ctx, self.jar)
        return p

    def settings(self, el, rot, box, legacy):
        from deco_core import HM_WS_WG  # noqa: F401
        procs = []
        if not legacy:
            procs.append(processor({"processor_type": "minecraft:block_ignore",
                                    "blocks": [{"Name": "minecraft:structure_block"}]}, self.ctx))
        procs.append(processor({"processor_type": "minecraft:jigsaw_replacement"}, self.ctx))
        procs += self._element_procs(el)
        if el.proj == "terrain_matching":
            procs.append(processor({"processor_type": "minecraft:gravity", "heightmap": "WORLD_SURFACE_WG",
                                    "offset": -1}, self.ctx))
        if legacy:
            procs.append(processor({"processor_type": "minecraft:block_ignore",
                                    "blocks": [{"Name": "minecraft:structure_block"}, {"Name": "minecraft:air"}]},
                                   self.ctx))
        return Settings(rot=rot, box=box, procs=procs, waterlog=self.waterlog)

    def place_element(self, lv, el, pos, rot, ref, box, rnd):
        k = el.kind
        if k == "empty":
            return True
        if k == "list":
            for e in el.elems:
                if not self.place_element(lv, e, pos, rot, ref, box, rnd):
                    return False
            return True
        if k == "feature":
            return self.ctx.place_placed(lv, rnd, "minecraft:" + el.feature, pos)
        tpl = self.jar.template(el.loc)
        st = self.settings(el, rot, box, k == "legacy")
        return place_in_world(lv, tpl, pos, ref, st, rnd)

    def place_start(self, lv, pieces, cx, cz, rnd):
        """StructureStart.placeInChunk for chunk (cx, cz)."""
        if not pieces:
            return
        b0 = pieces[0].box
        ref = (_center(b0[0], b0[3]), b0[1], _center(b0[2], b0[5]))
        box = chunk_box(cx, cz)
        for p in pieces:
            b = p.box
            if not (b[0] <= box[3] and b[3] >= box[0] and b[2] <= box[5] and b[5] >= box[2]
                    and b[1] <= box[4] and b[4] >= box[1]):
                continue
            self.place_element(lv, p.el, p.pos, p.rot, ref, box, rnd)


def _center(a, b):
    """BoundingBox.getCenter: min + (max - min + 1) / 2 (Java int division)."""
    n = b - a + 1
    return a + (n // 2 if n >= 0 else -((-n) // 2))


# ── the structures of a world, for the 3D view ───────────────────────────────
JIGSAW_KINDS = {"village": "beard_thin", "pillager_outpost": "beard_thin"}     # done so far (surface first)
# (27/11) the jigsaw structures with their own data (layouts as for the loot): cubiomes type, layout module
JIGSAW_EXTRA = {"ancient_city": ("Ancient_City", "ancient_city_loot"),
                "trial_chambers": ("Trial_Chambers", "jigsaw_extra"),
                "trail_ruins": ("Trail_Ruins", "jigsaw_extra")}


def _extra_gen(kind):
    import importlib
    m = importlib.import_module(JIGSAW_EXTRA[kind][1])
    return m.gen() if kind == "ancient_city" else m.gen(kind)


def _extra_layout(seed, mc, kind, cx, cz):
    import importlib
    m = importlib.import_module(JIGSAW_EXTRA[kind][1])
    return m.layout(seed, mc, cx, cz) if kind == "ancient_city" else m.layout(seed, mc, kind, cx, cz)


class StructWorld:
    """The structure starts of a (seed, version) near chunks, their layouts, the Beardifier inputs of the terrain
    and their placement in a chunk being decorated."""

    def __init__(self, seed, mc, jar_path, large=False):
        self.seed, self.mc, self.large = int(seed), int(mc), bool(large)
        self.jar = Jar(jar_path, mc)
        self._lib = None
        self._lock = threading.Lock()
        self._layouts = {}          # (kind, region x, z) → [(structure name, pieces)]
        self._placer = None

    def lib(self):
        if self._lib is None:
            import cubiomes_wrap as cw
            lib = cw.CubiomesLib()
            lib.setup_and_seed(self.mc, self.seed, self.large)
            self._lib = lib
        return self._lib

    def _region_starts(self, kind, rx, rz):
        """The starts of one placement region (cubiomes' attempt there, biome checked; the jigsaw layout)."""
        k = (kind, rx, rz)
        v = self._layouts.get(k)
        if v is not None:
            return v
        import jigsaw
        st = self._cw_type(kind)
        lib = self.lib()
        rb = lib.region_blocks(st)
        out = []
        try:
            pos = lib.find_structures_in_box(st, rx * rb, rz * rb, rx * rb + rb - 1, rz * rb + rb - 1,
                                             verify_biome=True, max_count=4)
        except Exception:      # noqa: BLE001
            pos = []
        for (x, z) in pos:
            if not (rx * rb <= x < rx * rb + rb and rz * rb <= z < rz * rb + rb):
                continue
            if kind in JIGSAW_EXTRA:
                got = _extra_layout(self.seed, self.mc, kind, x >> 4, z >> 4)
                lay = (kind, got[0], got[1]) if got else None
            else:
                lay = jigsaw.layout(self.seed, self.mc, kind, x >> 4, z >> 4, self.large)
            if lay is not None and lay[1]:
                out.append((lay[0], lay[1], lay))
        self._layouts[k] = out
        return out

    @staticmethod
    def _cw_type(kind):
        import cubiomes_wrap as cw
        if kind in JIGSAW_EXTRA:
            return getattr(cw, JIGSAW_EXTRA[kind][0])
        return {"village": cw.Village, "pillager_outpost": cw.Outpost, "abandoned_camp": cw.Abandoned_Camp}[kind]

    def jigsaw_kinds(self):
        """{kind: terrain adaptation}: the villages / outposts, (27/11) + ancient cities, trial chambers, trail
        ruins (26.2 / 26.3: their data are the 26.x pools)."""
        v = self.__dict__.get("_jkinds")
        if v is None:
            v = dict(JIGSAW_KINDS)
            from world3d import data_version
            if data_version(self.mc) in ("26.3", "26.4") and self.jar.json("structure", "abandoned_camp_forest") is not None:
                v["abandoned_camp"] = "beard_thin"          # (03/12) 26.3: the abandoned camps (jigsaw, 18 biomes)
            if not os.environ.get("SSA_W3_NOEXTRA"):     # (28/11) the version's structures (ancient city 1.19+)
                for k in JIGSAW_EXTRA:
                    d = self.jar.json("structure", k)
                    if d is None:              # not in this version
                        continue
                    v[k] = d.get("terrain_adaptation", "none")
            self._jkinds = v
        return v

    def liquid_settings(self, kind):
        """(27/11) the structure's liquid_settings ("apply_waterlogging" unless said)."""
        c = self.__dict__.setdefault("_liq", {})
        if kind not in c:
            d = self.jar.json("structure", kind) or {}
            c[kind] = d.get("liquid_settings", "apply_waterlogging")
        return c[kind]

    def starts_near(self, cx, cz, margin=1):
        """[(structure name, pieces, layout, adaptation)] whose pieces' box (+ margin chunks) meets chunk (cx, cz)."""
        res = []
        x0, z0 = cx * 16 - margin * 16, cz * 16 - margin * 16
        x1, z1 = x0 + 16 + 2 * margin * 16 - 1, z0 + 16 + 2 * margin * 16 - 1
        with self._lock:
            lib = self.lib()
            for kind, adapt in self.jigsaw_kinds().items():
                st = self._cw_type(kind)
                rb = lib.region_blocks(st)
                reach = 160                           # a jigsaw start's pieces stay within ±128 blocks
                for rx in range((x0 - reach) // rb, (x1 + reach) // rb + 1):
                    for rz in range((z0 - reach) // rb, (z1 + reach) // rb + 1):
                        for name, pieces, lay in self._region_starts(kind, rx, rz):
                            if any(p.box[0] <= x1 and p.box[3] >= x0 and p.box[2] <= z1 and p.box[5] >= z0
                                   for p in pieces):
                                res.append((name, pieces, lay, adapt))
        return res

    def beard(self, cx, cz):
        """(rigids, junctions) of the Beardifier of chunk (cx, cz) (Beardifier.forStructuresInChunk)."""
        import village_world as vw
        rig, jun = [], []
        for name, pieces, lay, adapt in self.starts_near(cx, cz, margin=1):
            r, j = vw.beard_inputs(lay, cx, cz, adapt)
            rig += r
            jun += j
        if self.jar.json("structure", "stronghold") is not None:      # (28/11) the strongholds bury the terrain
            with self._lock:
                rig += self.strongholds().rigids(cx, cz)
        return rig, jun

    def strongholds(self):
        """(28/11) struct3d_stronghold.Strongholds of this world."""
        v = self.__dict__.get("_sh")
        if v is None:
            import struct3d_stronghold as ssh
            v = self._sh = ssh.Strongholds(self)
        return v

    # (27/11) mineshafts: a start can be in any chunk (no regions); pieces within ±80 blocks of it
    def mineshafts_near(self, cx, cz):
        """[(name, struct3d_legacy.Mineshaft)] whose pieces meet chunk (cx, cz)."""
        import mineshaft_loot as ml
        import mineshaft118 as ms
        import struct3d_legacy as sl
        R = 6                                   # 96 blocks: the layout's reach (radius 80 + piece sizes)
        out = []
        x0, z0, x1, z1 = cx * 16, cz * 16, cx * 16 + 15, cz * 16 + 15
        for gx in range((cx - R) >> 3, ((cx + R) >> 3) + 1):            # 8 × 8-chunk cells, cached
            for gz in range((cz - R) >> 3, ((cz + R) >> 3) + 1):
                k = ("ms", gx, gz)
                v = self._layouts.get(k)
                if v is None:
                    v = []
                    try:
                        cand = ml.starts(self.seed, self.mc, gx * 8, gz * 8, gx * 8 + 7, gz * 8 + 7)
                    except Exception:          # noqa: BLE001
                        cand = []
                    for (sx, sz, mesa) in cand:
                        h = ms._height_fn(self.seed, self.mc) if mesa else None
                        pieces, ents = ms.layout_ex(self.seed, sx, sz, mesa, mc=self.mc, height=h)
                        if ents is None or not pieces:
                            continue
                        v.append(("mineshaft_mesa" if mesa else "mineshaft", sl.Mineshaft(pieces, ents, mesa)))
                    self._layouts[k] = v
                for name, m in v:
                    if any(p.bb[0] <= x1 and p.bb[3] >= x0 and p.bb[2] <= z1 and p.bb[5] >= z0 for p in m.pieces):
                        out.append((name, m))
        return out

    def tpl_starts(self):
        """(27/11) the template structures (struct3d_tpl: shipwrecks, ocean ruins, igloos, ruined portals,
        buried treasures)."""
        t = self.__dict__.get("_tpl")
        if t is None:
            import struct3d_tpl as stpl
            t = self._tpl = stpl.TplStarts(self)
        return t

    def place(self, ctx, lv, cx, cz, step, rnd, dseed):
        """The structures of `step` in chunk (cx, cz) (before the step's features)."""
        names = self.jar.structures_by_step().get(step, [])
        if not names:
            return
        lv.world_seed = self.seed
        lv.struct_mc = self.mc                                  # (28/11) the version's piece code
        if getattr(lv, "_rr_chunk", None) != (cx, cz):          # WorldGenRegion.getRandom() of this chunk
            import struct3d_scattered as ssc
            lv.region_random = ssc.region_random(self.seed, cx, cz)
            lv._rr_chunk = (cx, cz)
        cb = chunk_box(cx, cz)
        mss = self.mineshafts_near(cx, cz) if step == UNDERGROUND_STRUCTURES else []
        starts = [s for s in self.starts_near(cx, cz, margin=0)]
        with self._lock:
            tps = self.tpl_starts().near(cx, cz)
            # (28/11) the strongholds: their own step in 1.18.2, surface structures from 1.19
            shs = self.strongholds().near(cx, cz) if any("stronghold" in g for g in names) else []
        if not (mss or starts or tps or shs):
            return
        if starts and (self._placer is None or self._placer.ctx is not ctx):
            import jigsaw
            self._placer = JigsawPlacer(ctx, self.jar, jigsaw._gen(self.mc))
            self._xplacers = {}
        if any(s[0] in JIGSAW_EXTRA for s in starts):
            for k in {s[0] for s in starts if s[0] in JIGSAW_EXTRA}:
                if k not in self._xplacers:
                    self._xplacers[k] = JigsawPlacer(ctx, self.jar, _extra_gen(k),
                                                     waterlog=self.liquid_settings(k) != "ignore_waterlogging")
        import struct3d_tpl as stpl
        for idx, grp in enumerate(names):           # (28/11) groups: 1.18.2 gives one index per StructureFeature
            mine = [m for n, m in mss if n in grp]
            jig = [s for s in starts if s[0] in grp]
            tpl = [t for t in tps if t[0] in grp]
            sh = shs if "stronghold" in grp else []
            if not (mine or jig or tpl or sh):
                continue
            rnd.set_feature_seed(dseed, idx, step)
            for ps in sh:
                for p in ps:
                    b = p.bb
                    if b[0] <= cb[3] and b[3] >= cb[0] and b[2] <= cb[5] and b[5] >= cb[2]:
                        p.post(ctx, lv, cb, rnd, None)
            for m in mine:
                m.place(lv, cx, cz, rnd, cb)
            for _name, pieces, _lay, _ad in jig:
                (self._xplacers[_name] if _name in JIGSAW_EXTRA else self._placer).place_start(lv, pieces, cx, cz, rnd)
            if tpl:
                stpl.place_starts(ctx, lv, sorted(tpl, key=lambda t: t[2]), cx, cz, rnd)
