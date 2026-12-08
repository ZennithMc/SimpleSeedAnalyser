"""struct3d_tpl.py — (27/11) the structures made of a few templates, as the game places them (26.2 code):
shipwrecks (ShipwreckPieces), ocean ruins (OceanRuinPieces, their clusters), igloos (IglooPieces), ruined portals
(RuinedPortalPiece: netherrack spread, drip columns, vines, leaves) and buried treasures (BuriedTreasurePieces).

Their starts: the placement chunks of cubiomes (no biome check), then the structure set as ChunkGenerator.
createStructures does it — one structure, or the set's weighted random order (setLargeFeatureSeed) where the first
whose biome tag holds the biome at its generation point wins (Structure.isValidBiome). The layouts use the start's
random (setLargeFeatureSeed) and the noise terrain (getFirstOccupiedHeight); the pieces' postProcess reads and writes
the level being decorated (their heights: the WG heightmaps, frozen after the carvers, as in the game).
"""
from __future__ import annotations

from blocks3d import PALETTE as P, F_AIR, MIRROR_NONE, MIRROR_FRONT_BACK
from deco_core import LRand, s64, HM_WS_WG, HM_OF_WG
import struct3d as S

M64 = (1 << 64) - 1


def jdiv(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def large_feature_random(seed, cx, cz):
    """WorldgenRandom(LegacyRandomSource).setLargeFeatureSeed(seed, cx, cz)."""
    r = LRand(seed)
    a, b = r.next_long(), r.next_long()
    return LRand(s64(cx * a) ^ s64(cz * b) ^ s64(seed))


def _air(s):
    return bool(P.flags[s] & F_AIR)


def tpl_box(tpl, pos, rot, mirror, pivot):
    """StructureTemplate.getBoundingBox(position, rotation, pivot, mirror)."""
    sx, sy, sz = tpl.size
    a = S.transform_pos((0, 0, 0), mirror, rot, pivot)
    b = S.transform_pos((sx - 1, sy - 1, sz - 1), mirror, rot, pivot)
    return (min(a[0], b[0]) + pos[0], min(a[1], b[1]) + pos[1], min(a[2], b[2]) + pos[2],
            max(a[0], b[0]) + pos[0], max(a[1], b[1]) + pos[1], max(a[2], b[2]) + pos[2])


def box_center(b):
    return (S._center(b[0], b[3]), S._center(b[1], b[4]), S._center(b[2], b[5]))


def _inside(b, p):
    return b[0] <= p[0] <= b[3] and b[1] <= p[1] <= b[4] and b[2] <= p[2] <= b[5]


def _ignore(ctx, air):
    bl = [{"Name": "minecraft:structure_block"}] + ([{"Name": "minecraft:air"}] if air else [])
    return S.processor({"processor_type": "minecraft:block_ignore", "blocks": bl}, ctx)


# ── TemplateStructurePiece ───────────────────────────────────────────────────
class TPiece:
    """A TemplateStructurePiece: template, its position (mutable, as in the game), rotation / mirror / pivot."""

    def __init__(self, jar, loc, pos, rot=0, mirror=MIRROR_NONE, pivot=(0, 0, 0), waterlog=True):
        self.loc = loc
        self.tpl = jar.template(loc)
        self.pos = list(pos)
        self.rot, self.mirror, self.pivot, self.waterlog = rot, mirror, pivot, waterlog
        self.bb = tpl_box(self.tpl, self.pos, rot, mirror, pivot)

    def procs(self, ctx):
        return []

    def settings(self, ctx, box):
        k = id(ctx)
        c = self.__dict__.get("_pc")
        if c is None or c[0] != k:
            c = self._pc = (k, self.procs(ctx))
        return S.Settings(rot=self.rot, mirror=self.mirror, pivot=self.pivot, box=box, procs=c[1],
                          waterlog=self.waterlog)

    def _palette(self, st):
        pals = self.tpl.palettes
        if not pals:
            return []
        return pals[0] if len(pals) == 1 else pals[st.random(tuple(self.pos)).next_int(len(pals))]

    def filter_blocks(self, st, block):
        """StructureTemplate.filterBlocks(position, settings, block): [(world pos, nbt)] inside the box."""
        out = []
        for (x, y, z, s, nbt) in self._palette(st):
            if P.block[s] != block:
                continue
            wp = S.transform_pos((x, y, z), st.mirror, st.rot, st.pivot)
            wp = (wp[0] + self.pos[0], wp[1] + self.pos[1], wp[2] + self.pos[2])
            if st.box is not None and not _inside(st.box, wp):
                continue
            out.append((wp, nbt))
        return out

    def post(self, ctx, lv, cb, rnd, ref):
        """TemplateStructurePiece.postProcess."""
        st = self.settings(ctx, cb)
        self.bb = tpl_box(self.tpl, self.pos, self.rot, self.mirror, self.pivot)
        if not S.place_in_world(lv, self.tpl, tuple(self.pos), ref, st, rnd):
            return
        for wp, nbt in self.filter_blocks(st, "minecraft:structure_block"):
            if nbt is None or str(nbt.get("mode", "")).upper() != "DATA":
                continue
            self.marker(ctx, str(nbt.get("metadata", "")), wp, lv, rnd, cb)
        for wp, nbt in self.filter_blocks(st, "minecraft:jigsaw"):
            if nbt is None:
                continue
            fs = str(nbt.get("final_state", "minecraft:air"))
            try:
                s = P.id(fs if ":" in fs.split("[")[0] else "minecraft:" + fs)
            except Exception:          # noqa: BLE001
                s = P.state("minecraft:air")
            lv.set(*wp, s)

    def marker(self, ctx, meta, p, lv, rnd, cb):
        pass


def _is_container(s):
    return P.block[s] in S.CONTAINERS


# ── shipwrecks ───────────────────────────────────────────────────────────────
SHIP_BEACHED = ("with_mast", "sideways_full", "sideways_fronthalf", "sideways_backhalf", "rightsideup_full",
                "rightsideup_fronthalf", "rightsideup_backhalf", "with_mast_degraded", "rightsideup_full_degraded",
                "rightsideup_fronthalf_degraded", "rightsideup_backhalf_degraded")
SHIP_OCEAN = ("with_mast", "upsidedown_full", "upsidedown_fronthalf", "upsidedown_backhalf", "sideways_full",
              "sideways_fronthalf", "sideways_backhalf", "rightsideup_full", "rightsideup_fronthalf",
              "rightsideup_backhalf", "with_mast_degraded", "upsidedown_full_degraded",
              "upsidedown_fronthalf_degraded", "upsidedown_backhalf_degraded", "sideways_full_degraded",
              "sideways_fronthalf_degraded", "sideways_backhalf_degraded", "rightsideup_full_degraded",
              "rightsideup_fronthalf_degraded", "rightsideup_backhalf_degraded")
SHIP_LOOT = ("map_chest", "treasure_chest", "supply_chest")


class ShipPiece(TPiece):
    def __init__(self, jar, loc, pos, rot, beached):
        super().__init__(jar, loc, pos, rot=rot, pivot=(4, 0, 15))
        self.beached = beached
        self.adjusted = False

    def procs(self, ctx):
        return [_ignore(ctx, True)]

    def too_big(self):
        sx, sy, _sz = self.tpl.size
        return sx > 32 or sy > 32

    def beached_y(self, min_y, rnd):
        return min_y - self.tpl.size[1] // 2 - rnd.next_int(3)

    def post(self, ctx, lv, cb, rnd, ref):
        if not (self.adjusted or self.too_big()):
            hm = HM_WS_WG if self.beached else HM_OF_WG
            sx, _sy, sz = self.tpl.size
            min_y, mean = 320 + 1, 0
            if sx * sz == 0:
                mean = lv.height(hm, self.pos[0], self.pos[2])
            else:
                for x in range(self.pos[0], self.pos[0] + sx):
                    for z in range(self.pos[2], self.pos[2] + sz):
                        h = lv.height(hm, x, z)
                        mean += h
                        min_y = min(min_y, h)
                mean = jdiv(mean, sx * sz)
            self.pos[1] = self.beached_y(min_y, rnd) if self.beached else mean
            self.adjusted = True
        super().post(ctx, lv, cb, rnd, ref)

    def marker(self, ctx, meta, p, lv, rnd, cb):
        if meta in SHIP_LOOT and _is_container(lv.get(p[0], p[1] - 1, p[2])):
            rnd.next_long()


# ── ocean ruins ──────────────────────────────────────────────────────────────
WARM = tuple(f"underwater_ruin/warm_{i}" for i in range(1, 9))
BIG_WARM = tuple(f"underwater_ruin/big_warm_{i}" for i in (4, 5, 6, 7))
_SMALL_IDS, _BIG_IDS = tuple(range(1, 9)), (1, 2, 3, 8)


class RuinPiece(TPiece):
    def __init__(self, jar, loc, pos, rot, integrity, warm, large):
        super().__init__(jar, loc, pos, rot=rot)
        self.integrity, self.warm, self.large = integrity, warm, large
        self.sus = (getattr(jar, "mc", None) or 99) >= 25          # (28/11) suspicious sand / gravel: 1.20+

    def procs(self, ctx):
        from deco_core import f32
        sand, sus = ("minecraft:sand", "minecraft:suspicious_sand") if self.warm else \
            ("minecraft:gravel", "minecraft:suspicious_gravel")
        rule = S.processor({"processor_type": "minecraft:rule", "rules": [
            {"input_predicate": {"predicate_type": "minecraft:block_match", "block": sand},
             "location_predicate": {"predicate_type": "minecraft:always_true"},
             "output_state": {"Name": sus}}]}, ctx)
        out = [S.processor({"processor_type": "minecraft:block_rot", "integrity": f32(self.integrity)}, ctx),
               _ignore(ctx, True)]
        return out + [capped(rule, 5)] if self.sus else out

    def post(self, ctx, lv, cb, rnd, ref):
        x, z = self.pos[0], self.pos[2]
        self.pos[1] = lv.height(HM_OF_WG, x, z)
        sx, _sy, sz = self.tpl.size
        c = S.transform_pos((sx - 1, 0, sz - 1), MIRROR_NONE, self.rot, (0, 0, 0))
        corner = (c[0] + x, self.pos[1], c[2] + z)
        self.pos[1] = self._height(lv, corner)
        super().post(ctx, lv, cb, rnd, ref)

    def _height(self, lv, corner):
        """OceanRuinPiece.getHeight."""
        pos = self.pos
        new_y = pos[1]
        min_y, top_y, area = 512, new_y - 1, 0
        ice = ctx_ice()
        for x in range(min(pos[0], corner[0]), max(pos[0], corner[0]) + 1):
            for z in range(min(pos[2], corner[2]), max(pos[2], corner[2]) + 1):
                fy = pos[1] - 1
                s = lv.get(x, fy, z)
                while (_air(s) or P.fluid[s] == 1 or P.block[s] in ice) and fy > -64 + 1:
                    fy -= 1
                    s = lv.get(x, fy, z)
                min_y = min(min_y, fy)
                if fy >= top_y - 2:
                    continue
                area += 1
        width = abs(pos[0] - corner[0])
        if top_y - min_y > 2 and area > width - 2:
            new_y = min_y + 1
        return new_y

    def marker(self, ctx, meta, p, lv, rnd, cb):
        if meta == "chest":
            wl = "true" if P.fluid[lv.get(*p)] == 1 else "false"
            lv.set(*p, P.state("minecraft:chest", {"waterlogged": wl}))
            rnd.next_long()
        elif meta == "drowned":
            lv.set(*p, P.state("minecraft:air") if p[1] > 63 else P.state("minecraft:water"))


_ICE = None


def ctx_ice():
    global _ICE
    if _ICE is None:
        _ICE = frozenset(("minecraft:ice", "minecraft:packed_ice", "minecraft:blue_ice", "minecraft:frosted_ice"))
    return _ICE


def capped(delegate, limit):
    """CappedProcessor(delegate, limit: an int, or (03/12) an IntProvider function sampled first with the same
    random): evaluates the whole piece; at most `limit` blocks changed, tried in a shuffled order
    (RandomSource.createThreadLocalInstance(world seed).forkPositional().at(position))."""
    def per_block(lv, pos, ref, lp, inf, st):
        return inf

    def fin(lv, position, ref, originals, processed, st):
        if (limit == 0 if not callable(limit) else getattr(limit, "max", 1) == 0) or not processed:
            return processed
        r0 = LRand(lv.world_seed)
        r = LRand(S.mth_seed(*position) ^ r0.next_long())
        n = min(limit(r) if callable(limit) else limit, len(processed))
        if n < 1:
            return processed
        idx = list(range(len(processed)))
        for i in range(len(idx), 1, -1):
            j = r.next_int(i)
            idx[i - 1], idx[j] = idx[j], idx[i - 1]
        done = 0
        for i in idx:
            if done >= n:
                break
            lp = originals[i]
            pi = processed[i]
            alt = delegate(lv, position, ref, lp, pi, st)
            if alt is None or (alt.pos == pi.pos and alt.state == pi.state and alt.nbt == pi.nbt):
                continue
            done += 1
            processed[i] = alt
        return processed
    per_block.finalize = fin
    per_block.entire = True
    return per_block


def ruin_pieces(jar, seed, cx, cz, warm, large_p, cluster_p):
    """OceanRuinStructure.generatePieces → [RuinPiece]."""
    from deco_core import f32
    r = large_feature_random(seed, cx, cz)
    pos = (cx * 16, 90, cz * 16)
    rot = r.next_int(4)
    out = []

    def add(p, rt, large, integ):
        if warm:
            arr = BIG_WARM if large else WARM
            out.append(RuinPiece(jar, arr[r.next_int(len(arr))], p, rt, integ, True, large))
        else:
            ids = _BIG_IDS if large else _SMALL_IDS
            i = ids[r.next_int(len(ids))]
            pre = "big_" if large else ""
            for kind, ig in (("brick", integ), ("cracked", 0.7), ("mossy", 0.5)):
                out.append(RuinPiece(jar, f"underwater_ruin/{pre}{kind}_{i}", p, rt, ig, False, large))

    large = r.next_float() <= f32(large_p)
    add(pos, rot, large, 0.9 if large else 0.8)
    if large and r.next_float() <= f32(cluster_p):
        pc = S.transform_pos((15, 0, 15), MIRROR_NONE, rot, (0, 0, 0))
        pc = (pc[0] + pos[0], 90, pc[2] + pos[2])
        pbb = (min(pos[0], pc[0]), 90, min(pos[2], pc[2]), max(pos[0], pc[0]), 90, max(pos[2], pc[2]))
        bx, bz = pbb[0], pbb[2]

        def m(a, b):
            return a if a >= b else r.next_int(b - a + 1) + a
        allp = [(bx - 16 + m(1, 8), bz + 16 + m(1, 7)), (bx - 16 + m(1, 8), bz + m(1, 7)),
                (bx - 16 + m(1, 8), bz - 16 + m(4, 8)), (bx + m(1, 7), bz + 16 + m(1, 7)),
                (bx + m(1, 7), bz - 16 + m(4, 6)), (bx + 16 + m(1, 7), bz + 16 + m(3, 8)),
                (bx + 16 + m(1, 7), bz + m(1, 7)), (bx + 16 + m(1, 7), bz - 16 + m(4, 8))]
        for _ in range(m(4, 8)):
            if not allp:
                continue
            px, pz = allp.pop(r.next_int(len(allp)))
            nrot = r.next_int(4)
            nc = S.transform_pos((5, 0, 6), MIRROR_NONE, nrot, (0, 0, 0))
            nb = (min(px, px + nc[0]), min(pz, pz + nc[2]), max(px, px + nc[0]), max(pz, pz + nc[2]))
            if nb[0] <= pbb[3] and nb[2] >= pbb[0] and nb[1] <= pbb[5] and nb[3] >= pbb[2]:
                continue
            add((px, 90, pz), nrot, False, 0.8)
    return out


# ── igloos ───────────────────────────────────────────────────────────────────
IGLOO_TOP, IGLOO_MID, IGLOO_BOT = "igloo/top", "igloo/middle", "igloo/bottom"
_IGLOO_PIVOT = {IGLOO_TOP: (3, 5, 5), IGLOO_MID: (1, 3, 1), IGLOO_BOT: (3, 6, 7)}
_IGLOO_OFF = {IGLOO_TOP: (0, 0, 0), IGLOO_MID: (2, -3, 4), IGLOO_BOT: (0, -3, -2)}


class IglooPiece(TPiece):
    def __init__(self, jar, loc, pos, rot, depth):
        o = _IGLOO_OFF[loc]
        super().__init__(jar, loc, (pos[0] + o[0], pos[1] + o[1] - depth, pos[2] + o[2]), rot=rot,
                         pivot=_IGLOO_PIVOT[loc], waterlog=False)

    def procs(self, ctx):
        return [_ignore(ctx, False)]

    def post(self, ctx, lv, cb, rnd, ref):
        o = _IGLOO_OFF[self.loc]
        e = S.transform_pos((3 - o[0], 0, -o[2]), MIRROR_NONE, self.rot, self.pivot)
        h = lv.height(HM_WS_WG, self.pos[0] + e[0], self.pos[2] + e[2])
        old = list(self.pos)
        self.pos[1] += h - 90 - 1
        super().post(ctx, lv, cb, rnd, ref)
        if self.loc == IGLOO_TOP:
            t = S.transform_pos((3, 0, 5), MIRROR_NONE, self.rot, self.pivot)
            tp = (self.pos[0] + t[0], self.pos[1] + t[1], self.pos[2] + t[2])
            below = lv.get(tp[0], tp[1] - 1, tp[2])
            if not _air(below) and P.block[below] != "minecraft:ladder":
                lv.set(*tp, P.state("minecraft:snow_block"))
        self.pos = old

    def marker(self, ctx, meta, p, lv, rnd, cb):
        if meta != "chest":
            return
        lv.set(*p, P.state("minecraft:air"))
        if P.block[lv.get(p[0], p[1] - 1, p[2])] == "minecraft:chest":
            rnd.next_long()


def igloo_pieces(jar, seed, cx, cz):
    r = large_feature_random(seed, cx, cz)
    pos = (cx * 16, 90, cz * 16)
    rot = r.next_int(4)
    out = []
    if r.next_double() < 0.5:
        depth = r.next_int(8) + 4
        out.append(IglooPiece(jar, IGLOO_BOT, pos, rot, depth * 3))
        for i in range(depth - 1):
            out.append(IglooPiece(jar, IGLOO_MID, pos, rot, i * 3))
    out.append(IglooPiece(jar, IGLOO_TOP, pos, rot, 0))
    return out


# ── buried treasure ──────────────────────────────────────────────────────────
_TREASURE_FLOOR = frozenset(("minecraft:sandstone", "minecraft:stone", "minecraft:andesite", "minecraft:granite",
                             "minecraft:diorite"))
_DIRS6 = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))


class TreasurePiece:
    def __init__(self, x, z):
        self.bb = (x, 90, z, x, 90, z)

    def post(self, ctx, lv, cb, rnd, ref):
        x, z = self.bb[0], self.bb[2]
        y = lv.height(HM_OF_WG, x, z)
        liquid = ("minecraft:water", "minecraft:lava")
        while y > -64:
            cur = lv.get(x, y, z)
            below = lv.get(x, y - 1, z)
            if P.block[below] in _TREASURE_FLOOR:
                soft = P.state("minecraft:sand") if (_air(cur) or P.block[cur] in liquid) else cur
                for d, (dx, dy, dz) in enumerate(_DIRS6):
                    q = (x + dx, y + dy, z + dz)
                    qs = lv.get(*q)
                    if not (_air(qs) or P.block[qs] in liquid):
                        continue
                    bs = lv.get(q[0], q[1] - 1, q[2])
                    if (_air(bs) or P.block[bs] in liquid) and d != 1:
                        lv.set(*q, below)
                        continue
                    lv.set(*q, soft)
                self.bb = (x, y, z, x, y, z)
                p = (x, y, z)
                if _inside(cb, p) and P.block[lv.get(*p)] != "minecraft:chest":
                    from deco_cave import reorient_chest
                    lv.set(*p, reorient_chest(lv, p, P.state("minecraft:chest")))
                    rnd.next_long()
                return
            y -= 1


# ── ruined portals ───────────────────────────────────────────────────────────
_NETHERRACK_P = (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 0.9, 0.9, 0.8, 0.7, 0.6, 0.4, 0.2)
_HORIZ = ((0, 0, -1, 2), (1, 0, 0, 5), (0, 0, 1, 3), (-1, 0, 0, 4))     # north, east, south, west (+ face index)
_FACE_NAME = {2: "north", 3: "south", 4: "west", 5: "east"}
_OPP_FACE = {2: 3, 3: 2, 4: 5, 5: 4}


class PortalPiece(TPiece):
    def __init__(self, jar, g, props):
        loc = "ruined_portal/" + g["template"]
        tpl = jar.template(loc)
        pivot = (tpl.size[0] // 2, 0, tpl.size[2] // 2)
        super().__init__(jar, loc, g["origin"], rot=g["rot"],
                         mirror=MIRROR_FRONT_BACK if g["mirror"] else MIRROR_NONE, pivot=pivot)
        self.vp = g["placement"]
        self.cold, self.moss, self.air_pocket, self.overgrown, self.vines, self.blackstone = props

    def procs(self, ctx):
        rules = [{"input_predicate": {"predicate_type": "minecraft:random_block_match", "block": "minecraft:gold_block",
                                      "probability": 0.3}, "output_state": {"Name": "minecraft:air"}}]
        if self.vp == "on_ocean_floor":
            rules.append({"input_predicate": {"predicate_type": "minecraft:block_match", "block": "minecraft:lava"},
                          "output_state": {"Name": "minecraft:magma_block"}})
        elif self.cold:
            rules.append({"input_predicate": {"predicate_type": "minecraft:block_match", "block": "minecraft:lava"},
                          "output_state": {"Name": "minecraft:netherrack"}})
        else:
            rules.append({"input_predicate": {"predicate_type": "minecraft:random_block_match", "block": "minecraft:lava",
                                              "probability": 0.2}, "output_state": {"Name": "minecraft:magma_block"}})
        if not self.cold:
            rules.append({"input_predicate": {"predicate_type": "minecraft:random_block_match",
                                              "block": "minecraft:netherrack", "probability": 0.07},
                          "output_state": {"Name": "minecraft:magma_block"}})
        for ru in rules:
            ru["location_predicate"] = {"predicate_type": "minecraft:always_true"}
        out = [_ignore(ctx, not self.air_pocket),
               S.processor({"processor_type": "minecraft:rule", "rules": rules}, ctx),
               S.processor({"processor_type": "minecraft:block_age", "mossiness": self.moss}, ctx),
               S.processor({"processor_type": "minecraft:protected_blocks",
                            "value": "#minecraft:features_cannot_replace"}, ctx),
               S.processor({"processor_type": "minecraft:lava_submerged_block"}, ctx)]
        return out

    def post(self, ctx, lv, cb, rnd, ref):
        bb = tpl_box(self.tpl, self.pos, self.rot, self.mirror, self.pivot)
        if not _inside(cb, box_center(bb)):
            return
        cb = (min(cb[0], bb[0]), min(cb[1], bb[1]), min(cb[2], bb[2]),
              max(cb[3], bb[3]), max(cb[4], bb[4]), max(cb[5], bb[5]))
        super().post(ctx, lv, cb, rnd, ref)
        self._cannot = frozenset(ctx.tags.get("minecraft:features_cannot_replace", ()))
        self._spread(lv, rnd)
        self._drips(lv, rnd)
        if self.vines or self.overgrown:
            b = self.bb
            for z in range(b[2], b[5] + 1):
                for y in range(b[1], b[4] + 1):
                    for x in range(b[0], b[3] + 1):
                        if self.vines:
                            self._vine(lv, rnd, x, y, z)
                        if self.overgrown:
                            self._leaves(lv, rnd, x, y, z)

    def _nr(self, lv, rnd, x, y, z):
        from deco_core import f32
        if not self.cold and rnd.next_float() < f32(0.07):
            lv.set(x, y, z, P.state("minecraft:magma_block"))
        else:
            lv.set(x, y, z, P.state("minecraft:netherrack"))

    def _vine(self, lv, rnd, x, y, z):
        s = lv.get(x, y, z)
        if _air(s) or P.block[s] == "minecraft:vine":
            return
        dx, _dy, dz, face = _HORIZ[rnd.next_int(4)]
        n = (x + dx, y, z + dz)
        if not _air(lv.get(*n)):
            return
        from deco_cave import sturdy
        if not sturdy(s, face):
            return
        lv.set(*n, P.state("minecraft:vine", {_FACE_NAME[_OPP_FACE[face]]: "true"}))

    def _leaves(self, lv, rnd, x, y, z):
        from deco_core import f32
        if rnd.next_float() < f32(0.5) and P.block[lv.get(x, y, z)] == "minecraft:netherrack" \
                and _air(lv.get(x, y + 1, z)):
            lv.set(x, y + 1, z, P.state("minecraft:jungle_leaves", {"persistent": "true"}))

    def _drip_column(self, lv, rnd, x, y, z):
        from deco_core import f32
        self._nr(lv, rnd, x, y, z)
        cap = 8
        while cap > 0 and rnd.next_float() < f32(0.5):
            y -= 1
            self._nr(lv, rnd, x, y, z)
            cap -= 1

    def _drips(self, lv, rnd):
        b = self.bb
        for x in range(b[0] + 1, b[3]):
            for z in range(b[2] + 1, b[5]):
                if P.block[lv.get(x, b[1], z)] != "minecraft:netherrack":
                    continue
                self._drip_column(lv, rnd, x, b[1] - 1, z)

    def _spread(self, lv, rnd):
        follow = self.vp in ("on_land_surface", "on_ocean_floor")
        b = self.bb
        c = box_center(b)
        n = len(_NETHERRACK_P)
        avg = jdiv((b[3] - b[0] + 1) + (b[5] - b[2] + 1), 2)
        adj = rnd.next_int(max(1, 8 - jdiv(avg, 2)))
        hm = HM_OF_WG if self.vp == "on_ocean_floor" else HM_WS_WG
        from deco_core import f32
        for x in range(c[0] - n, c[0] + n + 1):
            for z in range(c[2] - n, c[2] + n + 1):
                d = max(0, abs(x - c[0]) + abs(z - c[2]) + adj)
                if d >= n:
                    continue
                if not (rnd.next_double() < f32(_NETHERRACK_P[d])):
                    continue
                sy = lv.height(hm, x, z) - 1
                y = sy if follow else min(b[1], sy)
                if abs(y - b[1]) > 3 or not self._replaceable(lv.get(x, y, z)):
                    continue
                self._nr(lv, rnd, x, y, z)
                if self.overgrown:
                    self._leaves(lv, rnd, x, y, z)
                self._drip_column(lv, rnd, x, y - 1, z)

    def _replaceable(self, s):
        n = P.block[s]
        return (n != "minecraft:air" and n != "minecraft:obsidian" and n not in self._cannot
                and (self.vp == "in_nether" or n != "minecraft:lava"))


# ── woodland mansions (28/11) ────────────────────────────────────────────────
_HDIRS = ("north", "east", "south", "west")


class MansionPiece(TPiece):
    """WoodlandMansionPieces.WoodlandMansionPiece: woodland_mansion/<name>, structure blocks ignored, the "Chest…"
    data markers → chests (facing turned with the rotation, not the mirror)."""

    def __init__(self, jar, name, pos, rot, mirror):
        super().__init__(jar, "woodland_mansion/" + name, pos, rot=rot, mirror=mirror)

    def procs(self, ctx):
        return [_ignore(ctx, False)]

    def marker(self, ctx, meta, p, lv, rnd, cb):
        if not meta.startswith("Chest"):
            return                                   # Mage, Warrior, Group of Allays: mobs
        st = P.state("minecraft:chest")
        f = {"ChestWest": "west", "ChestEast": "east", "ChestSouth": "south", "ChestNorth": "north"}.get(meta)
        if f is not None:
            st = P.with_prop(st, "facing", _HDIRS[(_HDIRS.index(f) + self.rot) % 4])
        if _inside(cb, p) and P.block[lv.get(*p)] != "minecraft:chest":   # StructurePiece.createChest
            lv.set(*p, st)
            rnd.next_long()


def mansion_after_place(lv, cb, pieces):
    """WoodlandMansionStructure.afterPlace: cobblestone under the pieces down to the ground."""
    bb = [min(p.bb[i] for p in pieces) for i in range(3)] + [max(p.bb[i] for p in pieces) for i in range(3, 6)]
    j = bb[1]
    cobble = P.state("minecraft:cobblestone")
    for x in range(cb[0], cb[3] + 1):
        for z in range(cb[2], cb[5] + 1):
            if P.flags[lv.get(x, j, z)] & F_AIR or not _inside(bb, (x, j, z)):
                continue
            if not any(_inside(p.bb, (x, j, z)) for p in pieces):
                continue
            for y in range(j - 1, -64, -1):
                s = lv.get(x, y, z)
                if not (P.flags[s] & F_AIR) and P.block[s] not in ("minecraft:water", "minecraft:lava"):
                    break                            # !isEmptyBlock && !liquid()
                lv.set(x, y, z, cobble)


# ── the starts ───────────────────────────────────────────────────────────────
class Family:
    """A structure set made of template structures: its cubiomes type, the reach of its pieces (blocks)."""

    def __init__(self, name, ctype, reach, members):
        self.name, self.ctype, self.reach, self.members = name, ctype, reach, members


def families():
    import cubiomes_wrap as cw
    return (Family("shipwrecks", cw.Shipwreck, 48, ("shipwreck", "shipwreck_beached")),
            Family("ocean_ruins", cw.Ocean_Ruin, 64, ("ocean_ruin_cold", "ocean_ruin_warm")),
            Family("igloos", cw.Igloo, 32, ("igloo",)),
            Family("ruined_portals", cw.Ruined_Portal, 48, ("ruined_portal",)),
            Family("buried_treasures", cw.Treasure, 16, ("buried_treasure",)),
            Family("desert_pyramids", cw.Desert_Pyramid, 32, ("desert_pyramid",)),
            Family("jungle_temples", cw.Jungle_Temple, 32, ("jungle_pyramid",)),
            Family("swamp_huts", cw.Swamp_Hut, 32, ("swamp_hut",)),
            Family("mansions", cw.Mansion, 112, ("mansion",)),                  # (28/11)
            Family("monuments", cw.Monument, 48, ("monument",)))


class TplStarts:
    """The template structures' starts of a world, per placement region (cached)."""

    def __init__(self, sw):
        self.sw = sw
        self._cache = {}
        self._cols = None
        self._btags = {}

    # terrain / biomes at a generation point
    def cols(self):
        if self._cols is None:
            import ruined_portal_loot as rpl
            self._cols = rpl._Cols(self.sw.seed, self.sw.mc)
        return self._cols

    def biome_name(self, x, y, z):
        import ruined_portal_loot as rpl
        return rpl._bname(self.sw.mc, int(self.sw.lib().get_biome_at(x, z, scale=4, y=y)))

    def biome_tag(self, struct):
        v = self._btags.get(struct)
        if v is None:
            d = self.sw.jar.json("structure", struct) or {}
            v = self._btags[struct] = _biome_set(self.sw.jar, d.get("biomes", []))
        return v

    def stub_ok(self, struct, x, y, z):
        return "minecraft:" + self.biome_name(x, y, z) in self.biome_tag(struct)

    def _build(self, fam, cx, cz):
        """[(structure name, pieces)] started in chunk (cx, cz) for this family (0 or 1)."""
        sw, jar, seed = self.sw, self.sw.jar, self.sw.seed
        cols = self.cols()
        x0, z0 = cx * 16, cz * 16
        if fam.name == "monuments":                   # (28/11) struct3d_monument (OceanMonumentPieces)
            try:
                ok = sw.lib().find_structures_in_box(fam.ctype, x0, z0, x0 + 15, z0 + 15, verify_biome=True,
                                                     max_count=1)
            except Exception:          # noqa: BLE001
                ok = []
            if not ok:
                return []
            import struct3d_monument as smo
            return [("monument", [smo.building(seed, cx, cz)])]
        if fam.name == "mansions":                    # (28/11) mansion_loot's layout (MansionGrid, placer)
            import mansion_loot as ml
            lay = ml.layout(seed, sw.mc, cx, cz)
            if lay is None:
                return []
            y = lay[0][1] - (1 if sw.mc <= 22 else 0)
            if not self.stub_ok("mansion", x0 + 7, y, z0 + 7):
                return []
            return [("mansion", [MansionPiece(jar, n, pos, rot, mir) for (n, pos, rot, mir) in lay[2]])]
        if fam.name == "ruined_portals":
            import ruined_portal_loot as rpl
            g = rpl.layout(seed, sw.mc, cx, cz, cols=cols)
            if g is None:
                return []
            name = rpl._STRUCT[g["kind"]]
            d = jar.json("structure", name) or {}
            setup = next((s for s in d.get("setups", []) if s.get("placement") == g["placement"]),
                         (d.get("setups") or [{}])[0])
            cold, _over, _vines = rpl.properties(seed, sw.mc, g)
            props = (cold, float(setup.get("mossiness", 0.0)), bool(g["air"]), bool(setup.get("overgrown")),
                     bool(setup.get("vines")), bool(setup.get("replace_with_blackstone")))
            return [(name, [PortalPiece(jar, g, props)])]
        order = list(fam.members)
        if len(order) > 1:                            # the set's weighted random order (weights 1)
            r = large_feature_random(seed, cx, cz)
            tried = []
            left = list(order)
            while left:
                tried.append(left.pop(r.next_int(len(left))))
            order = tried
        for name in order:
            d = jar.json("structure", name) or {}
            if name.startswith("shipwreck"):
                beached = bool(d.get("is_beached"))
                y = cols.base_height(x0 + 8, z0 + 8, not beached) - 1
                if not self.stub_ok(name, x0 + 8, y, z0 + 8):
                    continue
                r = large_feature_random(seed, cx, cz)
                rot = r.next_int(4)
                arr = SHIP_BEACHED if beached else SHIP_OCEAN
                loc = "shipwreck/" + arr[r.next_int(len(arr))]
                p = ShipPiece(jar, loc, (x0, 90, z0), rot, beached)
                if p.too_big():                       # (no template is: x, y ≤ 32) ShipwreckStructure.generatePieces
                    b = p.bb
                    xs, zs = b[3] - b[0] + 1, b[5] - b[2] + 1
                    if beached:      # Structure.getLowestY(context, minX, xSpan, minZ, zSpan) (sic: the game's order)
                        h = min(_first_occupied(sw, a, c) for a, c in ((b[0], xs), (b[0], xs + zs), (b[0] + b[2], xs),
                                                                  (b[0] + b[2], xs + zs)))
                        p.pos[1] = p.beached_y(h, r)
                    else:
                        hs = [_first_occupied(sw, a, c) for a, c in ((b[0], b[2]), (b[0], b[2] + zs), (b[0] + xs, b[2]),
                                                                (b[0] + xs, b[2] + zs))]
                        p.pos[1] = jdiv(sum(hs), 4)
                    p.adjusted = True
                    p.bb = tpl_box(p.tpl, p.pos, p.rot, p.mirror, p.pivot)
                return [(name, [p])]
            if name.startswith("ocean_ruin"):
                y = cols.base_height(x0 + 8, z0 + 8, True) - 1
                if not self.stub_ok(name, x0 + 8, y, z0 + 8):
                    continue
                warm = d.get("biome_temp") == "warm"
                return [(name, ruin_pieces(jar, seed, cx, cz, warm, d.get("large_probability", 0.3),
                                           d.get("cluster_probability", 0.9)))]
            if name == "igloo":
                y = cols.base_height(x0 + 8, z0 + 8, False) - 1
                if not self.stub_ok(name, x0 + 8, y, z0 + 8):
                    continue
                return [(name, igloo_pieces(jar, seed, cx, cz))]
            if name in _SCATTERED:
                import struct3d_scattered as ssc
                cls, w, dpt = _SCATTERED[name]
                if w and min(_first_occupied(sw, x0 + a, z0 + c) for a, c in ((0, 0), (0, dpt), (w, 0), (w, dpt))) < 63:
                    continue                          # SinglePieceStructure: getLowestY < sea level
                y = _first_occupied(sw, x0 + 8, z0 + 8)
                if not self.stub_ok(name, x0 + 8, y, z0 + 8):
                    continue
                return [(name, [getattr(ssc, cls)(large_feature_random(seed, cx, cz), x0, z0)])]
            if name == "buried_treasure":
                y = cols.base_height(x0 + 8, z0 + 8, True) - 1
                if not self.stub_ok(name, x0 + 8, y, z0 + 8):
                    continue
                return [(name, [TreasurePiece(x0 + 9, z0 + 9)])]
        return []

    def _region(self, fam, rx, rz, rb):
        k = (fam.name, rx, rz)
        v = self._cache.get(k)
        if v is not None:
            return v
        out = []
        try:
            pos = self.sw.lib().find_structures_in_box(fam.ctype, rx * rb, rz * rb, rx * rb + rb - 1,
                                                       rz * rb + rb - 1, verify_biome=False, max_count=4)
        except Exception:          # noqa: BLE001
            pos = []
        for (x, z) in pos:
            if not (rx * rb <= x < rx * rb + rb and rz * rb <= z < rz * rb + rb):
                continue
            try:
                for name, pieces in self._build(fam, x >> 4, z >> 4):
                    if pieces:
                        out.append((name, pieces, (x >> 4, z >> 4)))
            except Exception:      # noqa: BLE001
                import traceback
                traceback.print_exc()
        self._cache[k] = out
        return out

    def near(self, cx, cz):
        """[(structure name, pieces, start chunk)] whose start box meets chunk (cx, cz)."""
        res = []
        x0, z0, x1, z1 = cx * 16, cz * 16, cx * 16 + 15, cz * 16 + 15
        lib = self.sw.lib()
        for fam in families():
            rb = lib.region_blocks(fam.ctype)
            for rx in range((x0 - fam.reach) // rb, (x1 + fam.reach) // rb + 1):
                for rz in range((z0 - fam.reach) // rb, (z1 + fam.reach) // rb + 1):
                    for name, pieces, sc in self._region(fam, rx, rz, rb):
                        if any(p.bb[0] <= x1 and p.bb[3] >= x0 and p.bb[2] <= z1 and p.bb[5] >= z0 for p in pieces):
                            res.append((name, pieces, sc))
        return res


_SCATTERED = {"desert_pyramid": ("DesertPyramidPiece", 21, 21), "jungle_pyramid": ("JungleTemplePiece", 12, 15),
              "swamp_hut": ("SwampHutPiece", 0, 0)}


def _first_occupied(sw, x, z):
    """ChunkGenerator.getFirstOccupiedHeight(WORLD_SURFACE_WG): the top block's y (getBaseHeight - 1)."""
    import terrain
    v = terrain.first_occupied(sw.seed, sw.mc, x, z, large=getattr(sw, "large", None))
    return -65 if v is None else v


def _biome_set(jar, v, seen=None):
    """A biome holder set (a tag "#…", a name or a list) → {names}."""
    seen = seen or set()
    out = set()
    if isinstance(v, str):
        v = [v]
    for e in v:
        if isinstance(e, dict):
            e = e.get("id", "")
        if e.startswith("#"):
            t = S._mc(e[1:])
            if t in seen:
                continue
            seen.add(t)
            vals = jar.biome_tag(t)               # (28/11) the version's tags
            if vals is not None:
                out |= _biome_set(jar, vals, seen)
        else:
            out.add(S._mc(e))
    return out


def place_starts(ctx, lv, starts, cx, cz, rnd):
    """StructureStart.placeInChunk for each start (pieces in their order)."""
    cb = S.chunk_box(cx, cz)
    for _name, pieces, _sc in starts:
        b0 = pieces[0].bb
        ref = (S._center(b0[0], b0[3]), b0[1], S._center(b0[2], b0[5]))
        for p in pieces:
            b = p.bb
            if b[0] <= cb[3] and b[3] >= cb[0] and b[2] <= cb[5] and b[5] >= cb[2]:
                p.post(ctx, lv, cb, rnd, ref)
        if _name == "mansion":
            mansion_after_place(lv, cb, pieces)
        if _name == "desert_pyramid" and getattr(lv, "struct_mc", 99) >= 25:      # (28/11) 1.20+
            import struct3d_scattered as ssc
            ssc.pyramid_after_place(lv, cb, pieces)
