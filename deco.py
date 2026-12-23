"""deco.py — (21/11) chunk decoration for the 3D view: ChunkGenerator.applyBiomeDecoration on World3D's terrain.

    d = Decorator(world)                       # world3d.World3D
    lv = d.level()                             # deco_core.Level
    for each chunk: lv.add(cx, cz, world.chunk(cx, cz, freeze=False).blocks)
    d.decorate(lv, cx, cz)                     # for each chunk whose 3x3 neighbours are loaded

Structures are not placed (their pieces are drawn by the 3D view itself); every feature has its own seed
(decoration seed + global index + 10000 × step), so the features drawn don't depend on the ones left out.
"""
import os

import numpy as np

import deco_core as dc
from blocks3d import PALETTE as P, F_AIR, F_FULL, F_STURDY_UP, F_SOLID
from deco_core import MIN_Y, MAX_Y, JRand, Level, feature_order, placement, tname, unwrap


_M64 = (1 << 64) - 1
_LM, _LA = 6364136223846793005, 1442695040888963407


def _s64(v):
    v &= _M64
    return v - (1 << 64) if v >> 63 else v


def _lcg(r, c):
    return _s64(r * _s64(r * _LM + _LA) + c)


def _fid(r):
    return (((r >> 24) % 1024) / 1024.0 - 0.5) * 0.9


def fuzzy_cell(zseed, x, y, z):
    """BiomeManager.getBiome's quart cell (scalar, pure Python)."""
    x, y, z = x - 2, y - 2, z - 2
    px, py, pz = x >> 2, y >> 2, z >> 2
    fx, fy, fz = (x & 3) / 4.0, (y & 3) / 4.0, (z & 3) / 4.0
    best, bi = float("inf"), 0
    for i in range(8):
        ax, ay, az = (i >> 2) & 1, (i >> 1) & 1, i & 1
        cx, cy, cz = px + ax, py + ay, pz + az
        r = _lcg(zseed, cx)
        r = _lcg(r, cy)
        r = _lcg(r, cz)
        r = _lcg(r, cx)
        r = _lcg(r, cy)
        r = _lcg(r, cz)
        a = _fid(r)
        r = _lcg(r, zseed)
        b = _fid(r)
        r = _lcg(r, zseed)
        c = _fid(r)
        d = (fz - az + c) ** 2 + (fy - ay + b) ** 2 + (fx - ax + a) ** 2
        if best > d:
            best, bi = d, i
    return px + ((bi >> 2) & 1), py + ((bi >> 1) & 1), pz + (bi & 1)


class Decorator:
    def __init__(self, world):
        self.w = world
        d = world.data
        self.data = d
        self.sea = world.sea
        self.tags = {k: v for k, v in d.get("block_tags", {}).items()}
        self.leaves = set(self.tags.get("minecraft:leaves", ()))
        self.cache = {}
        self.placed_defs = d.get("placed_features", {})
        self.conf_defs = d.get("configured_features", {})
        self.bsp_defs = d.get("block_state_providers", {})     # (03/12) 26.3: the named block state providers
        self.order = feature_order(d["biomes"], d.get("biome_order") or list(d["biomes"]))
        self.index = [{f: i for i, f in enumerate(st)} for st in self.order]
        self.biome_feats = {}                   # biome name → set of its placed features
        self.biome_steps = {}                   # biome name → [step → [features]]
        for bn, b in d["biomes"].items():
            steps = dc._steps_of(b)
            self.biome_steps[bn] = steps
            self.biome_feats[bn] = {f for st in steps for f in st}
        self.name_of = world.biome_names        # cubiomes id → name
        self._quarts = {}
        self._nf = None
        self._zs = _s64(int(world.zseed))
        self._fuzzy = {}
        self.missing = set()
        self.structures = None                  # (27/11) struct3d.StructWorld: the structures placed in decorate()

    def level(self, cx0, cz0, nx, nz):
        """A window of nx × nz chunks from (cx0, cz0)."""
        return Level(self, cx0, cz0, nx, nz)

    # ── biomes ──────────────────────────────────────────────────────────────
    def _tile(self, tx, tz):
        """Noise biomes (quart res, all heights) of a 4x4-chunk tile (16x16 quarts) — the world's cache."""
        return self.w.quart_tile(tx, tz)

    def quart_biome(self, qx, qy, qz):
        b = self._tile(qx >> 4, qz >> 4)
        qy = min(max(qy, MIN_Y >> 2), (MAX_Y - 1) >> 2)
        return int(b[qy - (MIN_Y >> 2), qz & 15, qx & 15])

    def biome_at(self, x, y, z):
        """BiomeManager.getBiome (the fuzzy zoom) → biome name."""
        k = (x, y, z)
        n = self._fuzzy.get(k)
        if n is None:
            if self._nf is None:
                import deco_core
                self._nf = deco_core.native_lib() or False
                import numpy as _np
                self._nbuf = [_np.zeros(1, _np.int32) for _ in range(6)]
            if self._nf:
                b = self._nbuf
                b[0][0], b[1][0], b[2][0] = x, y, z
                self._nf.w3_fuzzy_cells(self._zs, 1, b[0].ctypes.data, b[1].ctypes.data, b[2].ctypes.data,
                                        b[3].ctypes.data, b[4].ctypes.data, b[5].ctypes.data)
                qx, qy, qz = int(b[3][0]), int(b[4][0]), int(b[5][0])
            else:
                qx, qy, qz = fuzzy_cell(self._zs, x, y, z)
            n = self.name_of.get(self.quart_biome(qx, qy, qz), "minecraft:plains")
            if len(self._fuzzy) > 200000:
                self._fuzzy.clear()
            self._fuzzy[k] = n
        return n

    def biome_has(self, biome, top):
        return top in self.biome_feats.get(biome, ())

    def chunk_biomes(self, cx, cz):
        """The biomes of the sections of the 3x3 chunks around (cx, cz)."""
        ids = set()
        for tx in {(cx - 1) >> 2, (cx + 1) >> 2}:
            for tz in {(cz - 1) >> 2, (cz + 1) >> 2}:
                b = self._tile(tx, tz)
                x0, z0 = max((cx - 1) * 4 - tx * 16, 0), max((cz - 1) * 4 - tz * 16, 0)
                x1, z1 = min((cx + 2) * 4 - tx * 16, 16), min((cz + 2) * 4 - tz * 16, 16)
                if x1 > x0 and z1 > z0:
                    ids |= set(np.unique(b[:, z0:z1, x0:x1]).tolist())
        return {self.name_of.get(int(i)) for i in ids} - {None}

    # temperature
    def _cold(self, xs, ys, zs, biomes_at):
        w = self.w
        ids = np.array([w._name_ids.get(b, 1) for b in biomes_at], np.int64) if biomes_at else np.zeros(0, np.int64)
        return w.cold_enough_to_snow(ids, np.asarray(xs), np.asarray(ys), np.asarray(zs))

    def cold_pairs(self, cols, tops, lv=None):
        """freeze_top_layer: (cold at the block below the top, cold at the top) per column, biome of the top."""
        xs = np.array([c[0] for c in cols])
        zs = np.array([c[1] for c in cols])
        ys = np.array(tops)
        f = lv.biome if lv is not None else self.biome_at
        bs = [f(int(x), int(y), int(z)) for x, y, z in zip(xs, ys, zs)]
        return self._cold(xs, ys - 1, zs, bs), self._cold(xs, ys, zs, bs)

    def should_freeze(self, lv, x, y, z):
        b = lv.biome(x, y, z)
        if not bool(self._cold([x], [y], [z], [b])[0]):
            return False
        s = lv.get(x, y, z)
        return P.block[s] == "minecraft:water" and P.fluid_src[s]

    # ── survival (canSurvive) ───────────────────────────────────────────────
    def _tag(self, *names):
        for n in names:
            if n in self.tags:
                return set(self.tags[n])
        return set()

    def survives(self, lv, s, x, y, z):
        n = P.block[s]
        below = lv.get(x, y - 1, z)
        bn = P.block[below]
        k = ("surv", n)
        rule = self.cache.get(k)
        if rule is None:
            rule = self._survival_rule(n)
            self.cache[k] = rule
        return rule(lv, s, x, y, z, below, bn)

    def _survival_rule(self, n):
        T = self._tag
        veg = T("minecraft:supports_vegetation") or (T("minecraft:dirt") | {"minecraft:farmland"})
        half = lambda s: P.get_prop(s, "half")

        def bush(on):
            def f(lv, s, x, y, z, below, bn):
                if half(s) == "upper":
                    return P.block[below] == n and P.get_prop(below, "half") == "lower"
                return bn in on
            return f
        if n in ("minecraft:snow",):
            cannot = T("minecraft:cannot_support_snow_layer") or {"minecraft:ice", "minecraft:packed_ice", "minecraft:barrier"}
            over = T("minecraft:support_override_snow_layer") or {"minecraft:honey_block", "minecraft:soul_sand"}

            def snow(lv, s, x, y, z, below, bn):
                if bn in cannot:
                    return False
                if bn in over:
                    return True
                return bool(P.flags[below] & F_FULL) or (bn == "minecraft:snow" and P.get_prop(below, "layers") == "8")
            return snow
        if n in ("minecraft:seagrass", "minecraft:tall_seagrass"):
            bad = T("minecraft:cannot_support_seagrass") or {"minecraft:magma_block"}

            def sg(lv, s, x, y, z, below, bn):
                if half(s) == "upper":
                    return bn == n
                return bool(P.flags[below] & F_STURDY_UP) and bn not in bad
            return sg
        if n in ("minecraft:kelp", "minecraft:kelp_plant"):
            bad = T("minecraft:cannot_support_kelp") or {"minecraft:magma_block"}

            def kelp(lv, s, x, y, z, below, bn):
                if bn in bad:
                    return False
                return bn in ("minecraft:kelp", "minecraft:kelp_plant") or bool(P.flags[below] & F_STURDY_UP)
            return kelp
        if n == "minecraft:sea_pickle":
            return lambda lv, s, x, y, z, below, bn: bool(P.flags[below] & (F_STURDY_UP | F_FULL))
        if n == "minecraft:sugar_cane":
            on = T("minecraft:supports_sugar_cane") or (T("minecraft:dirt") | T("minecraft:sand"))
            adj = T("minecraft:supports_sugar_cane_adjacently") or {"minecraft:frosted_ice"}

            def cane(lv, s, x, y, z, below, bn):
                if bn == "minecraft:sugar_cane":
                    return True
                if bn not in on:
                    return False
                for dx, dz in ((0, -1), (1, 0), (0, 1), (-1, 0)):
                    t = lv.get(x + dx, y - 1, z + dz)
                    if P.fluid[t] == 1 or P.block[t] in adj:
                        return True
                return False
            return cane
        if n == "minecraft:cactus":
            on = T("minecraft:supports_cactus") or (T("minecraft:sand") | {"minecraft:cactus"})

            def cactus(lv, s, x, y, z, below, bn):
                for dx, dz in ((0, -1), (1, 0), (0, 1), (-1, 0)):
                    t = lv.get(x + dx, y, z + dz)
                    if P.flags[t] & F_SOLID or P.fluid[t] == 2:
                        return False
                return (bn in on or bn == "minecraft:cactus") and not P.fluid[lv.get(x, y + 1, z)]
            return cactus
        if n == "minecraft:lily_pad":
            def lily(lv, s, x, y, z, below, bn):
                return (P.fluid[below] == 1 or bn == "minecraft:ice") and not P.fluid[lv.get(x, y, z)]
            return lily
        if n in ("minecraft:brown_mushroom", "minecraft:red_mushroom") and self.w.mc >= 36:
            # (22/12) 26.4: anything that carries its centre (the light rule moved to the placement: below_heightmap)
            return lambda lv, s, x, y, z, below, bn: bool(P.flags[below] & F_STURDY_UP)
        if n in ("minecraft:brown_mushroom", "minecraft:red_mushroom"):
            grow = T("minecraft:overrides_mushroom_light_requirement", "minecraft:mushroom_grow_block")
            # the light isn't computed yet when features are placed: the game reads full brightness, so
            # outside their grow blocks (podzol, mycelium…) mushrooms never survive at generation
            return lambda lv, s, x, y, z, below, bn: bn in grow
        if n == "minecraft:mangrove_propagule":
            on = T("minecraft:supports_mangrove_propagule") or (veg | {"minecraft:clay"})

            def prop(lv, s, x, y, z, below, bn):
                if P.get_prop(s, "hanging") == "true":
                    return P.block[lv.get(x, y + 1, z)] == "minecraft:mangrove_leaves"
                return bn in on
            return prop
        if n in ("minecraft:azalea", "minecraft:flowering_azalea"):
            return bush(T("minecraft:supports_azalea", "minecraft:azalea_grows_on") or veg)
        if n in ("minecraft:bamboo", "minecraft:bamboo_sapling"):
            on = T("minecraft:supports_bamboo", "minecraft:bamboo_plantable_on")
            return lambda lv, s, x, y, z, below, bn: bn in on
        if n in ("minecraft:dead_bush", "minecraft:short_dry_grass", "minecraft:tall_dry_grass"):
            return bush(T("minecraft:supports_dry_vegetation", "minecraft:dry_vegetation_may_place_on",
                          "minecraft:dead_bush_may_place_on") or (T("minecraft:sand") | T("minecraft:terracotta") | veg))
        if n in ("minecraft:leaf_litter", "minecraft:ice_crystal"):      # (22/12) + 26.4
            return lambda lv, s, x, y, z, below, bn: bool(P.flags[below] & F_STURDY_UP)
        if n in ("minecraft:moss_carpet", "minecraft:pale_moss_carpet") or n.endswith("_carpet"):
            return lambda lv, s, x, y, z, below, bn: not (P.flags[below] & F_AIR)
        if n == "minecraft:cactus_flower":
            return lambda lv, s, x, y, z, below, bn: bn in ("minecraft:cactus", "minecraft:farmland") or bool(P.flags[below] & F_STURDY_UP)
        if n in ("minecraft:pumpkin", "minecraft:melon"):
            return lambda *a: True
        if n == "minecraft:small_dripleaf":          # (27/11) SmallDripleafBlock.mayPlaceOn
            sup = T("minecraft:supports_small_dripleaf") or {"minecraft:clay", "minecraft:moss_block"}

            def sdl(lv, s, x, y, z, below, bn):
                if half(s) == "upper":
                    return bn == n and P.get_prop(below, "half") == "lower"
                if bn in sup:
                    return True
                cur = lv.get(x, y, z)
                return P.fluid[cur] == 1 and bool(P.fluid_src[cur]) and bn in veg
            return sdl
        if n == "minecraft:spore_blossom":           # (27/11) its ceiling holds it, never in water
            from deco_core import sturdy, DOWN

            def spb(lv, s, x, y, z, below, bn):
                return sturdy(lv.get(x, y + 1, z), DOWN) and P.fluid[lv.get(x, y, z)] != 1
            return spb
        if n == "minecraft:firefly_bush":
            return bush(veg | T("minecraft:sand") | {"minecraft:farmland"})
        if n.endswith("_sapling") or n.endswith("_bush") or n.endswith("_tulip") or n in (
                "minecraft:short_grass", "minecraft:fern", "minecraft:tall_grass", "minecraft:large_fern",
                "minecraft:dandelion", "minecraft:poppy", "minecraft:blue_orchid", "minecraft:allium",
                "minecraft:azure_bluet", "minecraft:oxeye_daisy", "minecraft:cornflower", "minecraft:lily_of_the_valley",
                "minecraft:sunflower", "minecraft:lilac", "minecraft:rose_bush", "minecraft:peony",
                "minecraft:pink_petals", "minecraft:wildflowers", "minecraft:torchflower", "minecraft:open_eyeblossom",
                "minecraft:closed_eyeblossom", "minecraft:bush", "minecraft:red_shrub", "minecraft:sweet_berry_bush", "minecraft:pitcher_plant",
                "minecraft:wither_rose"):
            return bush(veg)
        if n in ("minecraft:potent_sulfur",):       # (27/11) 26.2 sulfur pools: a full block (no canSurvive)
            return lambda *a: True
        self.missing.add("survive:" + n)
        return lambda *a: True

    # ── features ────────────────────────────────────────────────────────────
    def configured(self, ref):
        if isinstance(ref, str):
            d = self.conf_defs.get(ref if ":" in ref else "minecraft:" + ref)
            if d is None:
                self.missing.add("configured:" + ref)
                return None
            return d
        return ref

    def placed(self, ref):
        if isinstance(ref, str):
            d = self.placed_defs.get(ref if ":" in ref else "minecraft:" + ref)
            if d is None:
                self.missing.add("placed:" + ref)
            return d
        if isinstance(ref, dict) and "feature" not in ref and "type" in ref:      # a bare configured feature
            return {"feature": ref, "placement": []}
        return ref

    def _mods(self, pd):
        k = ("mods", id(pd))
        m = self.cache.get(k)
        if m is None:
            m = []
            for o in pd.get("placement", []):
                try:
                    m.append(placement(o, self))
                except NotImplementedError as e:
                    self.missing.add("placement:" + str(e))
                    m.append(lambda lv, r, p, top: [])
            self.cache[k] = m
        return m

    def place_configured(self, lv, rnd, ref, pos):
        cf = self.configured(ref)
        if cf is None:
            return False
        cf = unwrap(cf)
        x, y, z = pos
        if not lv.can_write(x, y, z):
            return False
        from deco_features import FEATURES
        f = FEATURES.get(tname(cf))
        if f is None:
            self.missing.add("feature:" + tname(cf))
            return False
        return f(self, lv, rnd, pos, cf.get("config", {}))

    def place_placed(self, lv, rnd, ref, pos, top=None):
        pd = self.placed(ref)
        if pd is None:
            return False
        mods = self._mods(pd)
        feat = pd["feature"]
        placed = [False]

        def run(i, p):
            if i == len(mods):
                if self.place_configured(lv, rnd, feat, p):
                    placed[0] = True
                return
            for q in mods[i](lv, rnd, p, top):
                run(i + 1, q)
        run(0, pos)
        return placed[0]

    def vm(self):
        """The C decoration VM (deco_vm.py), None in pure Python (SSA_W3_PY=1 or no native lib)."""
        v = getattr(self, "_vm", 0)
        if v == 0:
            v = None
            L = dc.native_lib()
            if L is not None and hasattr(L, "w3_vm_place") and not os.environ.get("SSA_W3_NOVM"):
                import deco_vm
                v = deco_vm.DecoVM(self, L)
                if v.disabled:
                    v = None
            self._vm = v
        return v

    # ── a chunk ─────────────────────────────────────────────────────────────
    def decorate(self, lv, cx, cz, skip=()):
        import deco_trees  # noqa: F401  (registers the tree features)
        lv.center = (cx, cz)
        x0, z0 = cx * 16, cz * 16
        rnd = JRand()
        seed = dc.s64(self.w.seed)
        dseed = rnd.set_decoration_seed(seed, x0, z0)
        biomes = self.chunk_biomes(cx, cz)
        vm = self.vm()
        sw = self.structures                     # (27/11) the structures (struct3d.StructWorld) or None
        if vm is not None:                       # (22/11) the whole chunk in the VM (batches in C)
            items = []
            ok = True
            for step, feats in enumerate(self.order):
                if sw is not None and step in (3, 4, 5, 7):        # structures first: run the features so far
                    if items and not vm.decorate(lv, items, (x0, MIN_Y, z0), rnd):
                        ok = False
                        break
                    items = []
                    sw.place(self, lv, cx, cz, step, rnd, dseed)
                idx = self.index[step]
                present = set()
                for b in biomes:
                    st = self.biome_steps.get(b)
                    if st and step < len(st):
                        for f in st[step]:
                            present.add(idx[f])
                for gi in sorted(present):
                    if feats[gi] not in skip:
                        items.append((feats[gi], dc.s64(dseed + gi + 10000 * step)))
            if ok and (not items or vm.decorate(lv, items, (x0, MIN_Y, z0), rnd)):
                return
            if not ok:
                raise RuntimeError("decoration VM failed between structure steps")
        for step, feats in enumerate(self.order):
            if sw is not None and step in (3, 4, 5, 7):
                sw.place(self, lv, cx, cz, step, rnd, dseed)
            idx = self.index[step]
            present = set()
            for b in biomes:
                st = self.biome_steps.get(b)
                if st and step < len(st):
                    for f in st[step]:
                        present.add(idx[f])
            for gi in sorted(present):
                name = feats[gi]
                if name in skip:
                    continue
                rnd.set_feature_seed(dseed, gi, step)
                if vm is None or vm.place(lv, rnd, name, (x0, MIN_Y, z0)) is None:
                    self.place_placed(lv, rnd, name, (x0, MIN_Y, z0), top=name)
