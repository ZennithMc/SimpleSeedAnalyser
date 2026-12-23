"""deco_vm.py — (22/11) the decoration in C: placed / configured features compiled into an int program for the
VM of cubiomes_terrain/world3d_native.c (w3_vm_place). What the VM hasn't got (trees, icebergs, lakes…, noise
block providers) calls back into the Python features with the same random and the same arrays, so the result
is the same block for block (tools/view3d/check_deco.py; SSA_W3_PY=1 = all Python).
"""
import ctypes as ct
import json
import struct

import numpy as np

import deco_core as dc
from blocks3d import PALETTE as P, F_REPLACEABLE, F_SOLID, sturdy_mask
from deco_core import (unwrap, tname, state_of, blocks_of, anchor, DIRS, DIR_NAMES, HM_NAMES, f32)

CAP = 16384
NBM = 768

(IP_CONST, IP_UNIFORM, IP_BIASED, IP_CLAMPED, IP_TRAP, IP_WEIGHTED, IP_CLAMPED_NORMAL) = range(1, 8)
(HP_CONST, HP_UNIFORM, HP_TRAP, HP_BIASED, HP_VBIASED, HP_WEIGHTED) = range(20, 26)
(PR_TRUE, PR_NOT, PR_ALL, PR_ANY, PR_BITMAP, PR_FLAG, PR_INSIDE, PR_SURVIVE, PR_STURDY, PR_BELOW_HM) = range(40, 50)
(SP_SIMPLE, SP_WEIGHTED, SP_ROTATED, SP_RANDINT, SP_RULE, SP_PY, SP_NOISE) = range(60, 67)
(PM_COUNT, PM_IN_SQUARE, PM_HEIGHT_RANGE, PM_HEIGHTMAP, PM_BIOME, PM_RARITY, PM_SWD, PM_SRT, PM_BPF,
 PM_ENV_SCAN, PM_RANDOM_OFFSET, PM_NOISE_COUNT, PM_NOISE_THRESHOLD, PM_FIXED, PM_OFFSET, PM_EVERY_LAYER,
 PM_NONE) = range(80, 97)
PF = 120
(CF_PY, CF_ORE, CF_SCATTERED_ORE, CF_SIMPLE_BLOCK, CF_RANDOM_PATCH, CF_BLOCK_COLUMN, CF_RANDOM_SELECTOR,
 CF_SIMPLE_RANDOM, CF_RANDOM_BOOL, CF_WEIGHTED, CF_SEQUENCE, CF_SEAGRASS, CF_KELP, CF_SEA_PICKLE, CF_SPRING,
 CF_DISK, CF_VINES, CF_BAMBOO, CF_NONE, CF_TREE, CF_VEG_PATCH, CF_MULTIFACE, CF_SCULK,
 CF_POINTED, CF_CLUSTER, CF_CREVASSE) = range(130, 156)
(FP_CONST, FP_UNIFORM, FP_CLAMPED_NORMAL, FP_TRAP) = range(180, 184)
(SV_TRUE, SV_BUSH, SV_SNOW, SV_SEAGRASS, SV_KELP, SV_PICKLE, SV_CANE, SV_CACTUS, SV_LILY, SV_MUSHROOM,
 SV_PROPAGULE, SV_STURDY_BELOW, SV_NOT_AIR_BELOW, SV_CACTUS_FLOWER, SV_BAMBOO, SV_DRIPLEAF, SV_SPORE) = range(17)

SKIPPED = {"void_start_platform", "bonus_chest", "end_gateway", "end_spike",
           "end_island", "end_platform", "end_podium", "chorus_plant", "basalt_columns", "basalt_pillar",
           "delta_feature", "glowstone_blob", "netherrack_replace_blobs", "nether_forest_vegetation",
           "huge_fungus", "twisting_vines", "weeping_vines", "replace_single_block", "fill_layer", "no_op"}


_P263 = frozenset("minecraft:" + t for t in ("simple", "weighted", "randomized_int", "rule_based", "rotated",
                                               "random_block", "copy_properties", "noise", "noise_threshold",
                                               "dual_noise"))


class Unsupported(Exception):
    pass


def fbits(v):
    return struct.unpack("<i", struct.pack("<f", float(v)))[0]


def dbits(v):
    return list(struct.unpack("<ii", struct.pack("<d", float(v))))


class _NLev(ct.Structure):
    _fields_ = [("present", ct.c_int32), ("pad", ct.c_int32), ("xo", ct.c_double), ("yo", ct.c_double),
                ("zo", ct.c_double), ("amp", ct.c_double), ("p", ct.c_int32 * 256)]


class _NPerlin(ct.Structure):
    _fields_ = [("n", ct.c_int32), ("pad", ct.c_int32), ("f_in", ct.c_double), ("f_val", ct.c_double),
                ("lv", _NLev * 16)]


class _NNormal(ct.Structure):
    _fields_ = [("a", _NPerlin), ("b", _NPerlin), ("k", ct.c_double)]


class _NSimplex(ct.Structure):
    _fields_ = [("n", ct.c_int32), ("pad", ct.c_int32), ("f_in", ct.c_double), ("f_val", ct.c_double),
                ("lv", _NLev * 4)]


def _fill_lev(dst, src, amp=1.0):
    dst.present = 1
    dst.xo, dst.yo, dst.zo, dst.amp = float(src.xo), float(src.yo), float(src.zo), float(amp)
    dst.p[:] = [int(v) for v in src.p]


def _fill_perlin(dst, src):
    if len(src.levels) > 16:
        raise Unsupported("noise octaves")
    dst.n, dst.f_in, dst.f_val = len(src.levels), float(src.f_in), float(src.f_val)
    for k, (a, lv) in enumerate(zip(src.amps, src.levels)):
        if lv is None:
            dst.lv[k].present = 0
        else:
            _fill_lev(dst.lv[k], lv, a)


def _fill_normal(dst, src):
    _fill_perlin(dst.a, src.a)
    _fill_perlin(dst.b, src.b)
    dst.k = float(src.k)


class _VMStruct(ct.Structure):
    _fields_ = [("prog", ct.c_void_p), ("bm", ct.c_void_p), ("cap", ct.c_int),
                ("block", ct.c_void_p), ("half", ct.c_void_p), ("lower", ct.c_void_p), ("upper", ct.c_void_p),
                ("wl_t", ct.c_void_p), ("wl_f", ct.c_void_p), ("fluid", ct.c_void_p), ("surv", ct.c_void_p),
                ("surv2", ct.c_void_p), ("leaf", ct.c_void_p),
                ("water", ct.c_int), ("water_flow", ct.c_int), ("kelp", ct.c_int), ("kelp_plant", ct.c_int),
                ("seagrass", ct.c_int), ("tall_seagrass_l", ct.c_int), ("tall_seagrass_u", ct.c_int),
                ("sea_pickle1", ct.c_int), ("bamboo_trunk", ct.c_int), ("bamboo_top_l", ct.c_int),
                ("bamboo_final_l", ct.c_int), ("bamboo_top_s", ct.c_int), ("podzol", ct.c_int),
                ("vine", ct.c_int * 6), ("kelp_age", ct.c_void_p), ("biome_ok", ct.c_void_p),
                ("pyf", ct.c_void_p), ("pyp", ct.c_void_p), ("pyn", ct.c_void_p), ("L", ct.c_void_p),
                ("axis", ct.c_void_p), ("noises", ct.c_void_p), ("bin", ct.c_void_p),
                ("eflag", ct.c_void_p), ("edist", ct.c_void_p), ("edset", ct.c_void_p), ("vmask", ct.c_void_p),
                ("vstate", ct.c_void_p), ("air", ct.c_int), ("sturdy6", ct.c_void_p),
                ("mface", ct.c_void_p), ("gauss", ct.c_void_p)]


PYF = ct.CFUNCTYPE(ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.POINTER(ct.c_uint64))
PYP = ct.CFUNCTYPE(ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.POINTER(ct.c_uint64))
PYN = ct.CFUNCTYPE(ct.c_int, ct.c_int, ct.c_double, ct.c_double, ct.POINTER(ct.c_double))


class DecoVM:
    def __init__(self, ctx, lib):
        self.ctx = ctx
        self.L = lib
        self.prog = []
        self.memo = {}
        self.py_cf = []           # configured feature dicts called back
        self.py_sp = []           # Python state providers called back
        self.bm_tests = []
        self.bm_key = {}
        self.bm = np.zeros((NBM, CAP), np.uint8)       # fixed: the C side keeps the pointer during callbacks
        self.block_ids = {}
        self.t_block = np.full(CAP, -1, np.int32)
        self.t_half = np.zeros(CAP, np.int8)
        self.t_lower = np.full(CAP, -1, np.int32)
        self.t_upper = np.full(CAP, -1, np.int32)
        self.t_wlt = np.full(CAP, -1, np.int32)
        self.t_wlf = np.full(CAP, -1, np.int32)
        self.t_fluid = np.zeros(CAP, np.uint8)
        self.t_eflag = np.zeros(CAP, np.uint8)            # (27/11) the trees' shape updates (deco_trees)
        self.t_edist = np.full(CAP, -1, np.int8)
        self.t_edset = np.full(CAP * 8, -1, np.int32)
        self.t_vmask = np.zeros(CAP, np.uint8)
        self.t_vstate = np.array([P.state("minecraft:vine", {k: ("true" if m >> i & 1 else "false") for i, k in
                                                             enumerate(("up", "north", "south", "west", "east"))})
                                  for m in range(32)], np.int32)
        self.t_surv = np.zeros(CAP, np.int32)
        self.t_surv2 = np.zeros(CAP, np.int32)
        self.t_leaf = np.zeros(CAP, np.uint8)
        self.t_sturdy6 = np.zeros(CAP, np.uint8)         # (04/12) the faces a state is sturdy on (multiface)
        self.t_mface = np.full(CAP, -1, np.int16)         # (04/12) a multiface state's faces | waterlogged << 6
        self.t_gauss = np.zeros(2, np.float64)            # (04/12) the cached gaussian [has, value], C and Python
        self.t_axis = np.full((CAP, 3), -1, np.int32)
        self.done = 0
        self.top_nodes = {}
        self.biome_ok = {}
        self._surv_spec = {}
        self.s = _VMStruct()
        self._cb_f = PYF(self._py_feature)
        self._cb_p = PYP(self._py_provider)
        self._cb_n = PYN(self._py_noise)
        self._cur_lv = None
        self.disabled = False
        self._prog_arr = None
        self._pending_dp = []
        self.inert = set()
        self.ok_index = {}
        self._oks = []
        self._oks_arr = None
        lib.w3_vm_decorate.argtypes = [ct.c_void_p] * 4 + [ct.c_int] + [ct.c_void_p] * 3 + [ct.c_int] * 3
        lib.w3_vm_decorate.restype = None
        self.noises = (_NNormal * 64)()           # fixed: the C side keeps the pointer
        self.n_noises = 0
        self.noise_ids = {}
        self._noise_keep = []
        self.bin = None
        try:                                       # BIOME_INFO_NOISE in C
            dc.biome_info_noise(0.0, 0.0)
            src = dc._BIOME_INFO_NOISE
            b = _NSimplex()
            b.n, b.f_in, b.f_val = len(src.lv), float(src.f_in), float(src.f_val)
            if b.n <= 4:
                for k, lv in enumerate(src.lv):
                    if lv is None:
                        b.lv[k].present = 0
                    else:
                        _fill_lev(b.lv[k], lv)
                self.bin = b
        except Exception:
            self.bin = None
        lib.w3_vm_place.argtypes = [ct.c_void_p] * 5 + [ct.c_int] * 4
        lib.w3_vm_place.restype = ct.c_int
        lib.w3_vm_size.restype = ct.c_int
        if lib.w3_vm_size() != ct.sizeof(_VMStruct):
            self.disabled = True

    # ── bitmaps over states ─────────────────────────────────────────────────
    def bitmap(self, key, test):
        i = self.bm_key.get(key)
        if i is None:
            i = len(self.bm_tests)
            if i >= NBM:
                self.disabled = True
                return 0
            self.bm_tests.append(test)
            self.bm_key[key] = i
            n = min(len(P.block), CAP)
            self.bm[i, :n] = [1 if test(s) else 0 for s in range(n)]
        return i

    def names_bitmap(self, names):
        names = frozenset(names)
        return self.bitmap(("names", names), lambda s, n=names: P.block[s] in n)

    def state_bitmap(self, sid):
        return self.bitmap(("state", sid), lambda s, i=sid: s == i)

    # per-state tables for the states added since the last call
    def refresh(self):
        n = len(P.block)
        if n > CAP:
            self.disabled = True
            return False
        if n == self.done:
            return True
        leaves = self.ctx.leaves
        # (22/11) the axis / waterlogged variants of every state (trees), made first: the palette grows
        k = self.done
        while k < len(P.block):
            if P.has_prop(k, "axis"):
                for i, a in enumerate("xyz"):
                    self.t_axis[k, i] = P.with_prop(k, "axis", a) if len(P.block) < CAP else -1
            if P.has_prop(k, "waterlogged") and len(P.block) < CAP:
                self.t_wlt[k] = P.with_prop(k, "waterlogged", "true")
                self.t_wlf[k] = P.with_prop(k, "waterlogged", "false")
            if P.has_prop(k, "distance") and P.has_prop(k, "persistent") and len(P.block) < CAP - 8:
                for dd in range(1, 8):                      # (27/11) the leaves' distances (tree shape updates)
                    self.t_edset[k * 8 + dd] = P.with_prop(k, "distance", str(dd))
            k += 1
        n = len(P.block)
        if n > CAP:
            self.disabled = True
            return False
        for s in range(self.done, n):
            name = P.block[s]
            b = self.block_ids.get(name)
            if b is None:
                b = self.block_ids[name] = len(self.block_ids)
            self.t_block[s] = b
            h = P.get_prop(s, "half")
            self.t_half[s] = 1 if h == "lower" else 2 if h == "upper" else (3 if P.get_prop(s, "hanging") == "true" else 0)
            self.t_fluid[s] = P.fluid[s] | (4 if P.fluid_src[s] else 0)
            self.t_leaf[s] = 1 if name in leaves else 0
            self.t_sturdy6[s] = sturdy_mask(s)
            pr = P.props[s]
            if len(pr) == 7 and "waterlogged" in pr and all(dn in pr for dn in DIR_NAMES):
                self.t_mface[s] = (sum(1 << d for d, dn in enumerate(DIR_NAMES) if pr[dn] == "true")
                                   | (64 if pr["waterlogged"] == "true" else 0))
            kind, b1, b2, b3 = self._survival(name)
            self.t_surv[s] = kind | (b1 << 8) | (b3 << 20)
            self.t_surv2[s] = b2
            import deco_trees as dt
            k = dt._kind(self.ctx, s)
            self.t_eflag[s] = ({"vine": 1, "double": 2, "veg": 4}.get(k, 0)
                               | (8 if name in self.ctx.tags.get("minecraft:logs", ()) else 0))
            d = dt._leaf_distance(s)
            if d is not None:
                self.t_edist[s] = d
            if name == "minecraft:vine":
                pr = P.props[s]
                self.t_vmask[s] = sum(1 << i for i, k in enumerate(("up", "north", "south", "west", "east"))
                                      if pr.get(k) == "true")
        for i, test in enumerate(self.bm_tests):
            self.bm[i, self.done:n] = [1 if test(s) else 0 for s in range(self.done, n)]
        self.done = n
        return True

    def _survival(self, name):
        r = self._surv_spec.get(name)
        if r is not None:
            return r
        T = self.ctx._tag
        veg = T("minecraft:supports_vegetation") or (T("minecraft:dirt") | {"minecraft:farmland"})
        nb = self.names_bitmap
        if name == "minecraft:snow":
            cannot = T("minecraft:cannot_support_snow_layer") or {"minecraft:ice", "minecraft:packed_ice", "minecraft:barrier"}
            over = T("minecraft:support_override_snow_layer") or {"minecraft:honey_block", "minecraft:soul_sand"}
            r = (SV_SNOW, nb(cannot), nb(over),
                 self.bitmap(("snow8",), lambda s: P.block[s] == "minecraft:snow" and P.get_prop(s, "layers") == "8"))
        elif name in ("minecraft:seagrass", "minecraft:tall_seagrass"):
            r = (SV_SEAGRASS, nb(T("minecraft:cannot_support_seagrass") or {"minecraft:magma_block"}), 0, 0)
        elif name in ("minecraft:kelp", "minecraft:kelp_plant"):
            r = (SV_KELP, nb(T("minecraft:cannot_support_kelp") or {"minecraft:magma_block"}),
                 nb({"minecraft:kelp", "minecraft:kelp_plant"}), 0)
        elif name == "minecraft:sea_pickle":
            r = (SV_PICKLE, 0, 0, 0)
        elif name == "minecraft:sugar_cane":
            r = (SV_CANE, nb(T("minecraft:supports_sugar_cane") or (T("minecraft:dirt") | T("minecraft:sand"))),
                 nb(T("minecraft:supports_sugar_cane_adjacently") or {"minecraft:frosted_ice"}), 0)
        elif name == "minecraft:cactus":
            r = (SV_CACTUS, nb((T("minecraft:supports_cactus") or (T("minecraft:sand") | {"minecraft:cactus"})) | {"minecraft:cactus"}), 0, 0)
        elif name == "minecraft:lily_pad":
            r = (SV_LILY, nb({"minecraft:ice"}), 0, 0)
        elif name in ("minecraft:brown_mushroom", "minecraft:red_mushroom") and self.ctx.w.mc >= 36:
            r = (SV_STURDY_BELOW, 0, 0, 0)                     # (22/12) 26.4
        elif name in ("minecraft:brown_mushroom", "minecraft:red_mushroom"):
            r = (SV_MUSHROOM, nb(T("minecraft:overrides_mushroom_light_requirement", "minecraft:mushroom_grow_block")), 0, 0)
        elif name == "minecraft:mangrove_propagule":
            r = (SV_PROPAGULE, nb(T("minecraft:supports_mangrove_propagule") or (veg | {"minecraft:clay"})),
                 nb({"minecraft:mangrove_leaves"}), 0)
        elif name in ("minecraft:azalea", "minecraft:flowering_azalea"):
            r = (SV_BUSH, nb(T("minecraft:supports_azalea", "minecraft:azalea_grows_on") or veg), 0, 0)
        elif name in ("minecraft:bamboo", "minecraft:bamboo_sapling"):
            r = (SV_BAMBOO, nb(T("minecraft:supports_bamboo", "minecraft:bamboo_plantable_on")), 0, 0)
        elif name in ("minecraft:dead_bush", "minecraft:short_dry_grass", "minecraft:tall_dry_grass"):
            r = (SV_BUSH, nb(T("minecraft:supports_dry_vegetation", "minecraft:dry_vegetation_may_place_on",
                               "minecraft:dead_bush_may_place_on") or (T("minecraft:sand") | T("minecraft:terracotta") | veg)), 0, 0)
        elif name in ("minecraft:leaf_litter", "minecraft:ice_crystal"):      # (22/12) + 26.4's crystals (facing up)
            r = (SV_STURDY_BELOW, 0, 0, 0)
        elif name.endswith("_carpet"):
            r = (SV_NOT_AIR_BELOW, 0, 0, 0)
        elif name == "minecraft:cactus_flower":
            r = (SV_CACTUS_FLOWER, nb({"minecraft:cactus", "minecraft:farmland"}), 0, 0)
        elif name in ("minecraft:pumpkin", "minecraft:melon"):
            r = (SV_TRUE, 0, 0, 0)
        elif name == "minecraft:small_dripleaf":                    # (27/11)
            r = (SV_DRIPLEAF, nb(T("minecraft:supports_small_dripleaf") or {"minecraft:clay", "minecraft:moss_block"}),
                 nb(veg), 0)
        elif name == "minecraft:spore_blossom":
            r = (SV_SPORE, 0, 0, 0)
        elif name == "minecraft:firefly_bush":
            r = (SV_BUSH, nb(veg | T("minecraft:sand") | {"minecraft:farmland"}), 0, 0)
        elif name.endswith("_sapling") or name.endswith("_bush") or name.endswith("_tulip") or name in (
                "minecraft:short_grass", "minecraft:fern", "minecraft:tall_grass", "minecraft:large_fern",
                "minecraft:dandelion", "minecraft:poppy", "minecraft:blue_orchid", "minecraft:allium",
                "minecraft:azure_bluet", "minecraft:oxeye_daisy", "minecraft:cornflower", "minecraft:lily_of_the_valley",
                "minecraft:sunflower", "minecraft:lilac", "minecraft:rose_bush", "minecraft:peony",
                "minecraft:pink_petals", "minecraft:wildflowers", "minecraft:torchflower", "minecraft:open_eyeblossom",
                "minecraft:closed_eyeblossom", "minecraft:bush", "minecraft:sweet_berry_bush", "minecraft:pitcher_plant",
                "minecraft:wither_rose", "minecraft:red_shrub"):
            r = (SV_BUSH, nb(veg), 0, 0)
        else:
            r = (SV_TRUE, 0, 0, 0)
        self._surv_spec[name] = r
        return r

    # ── emit ─────────────────────────────────────────────────────────────────
    def emit(self, *vals):
        n = len(self.prog)
        self.prog.extend(int(v) for v in vals)
        return n

    def reserve(self, k):
        n = len(self.prog)
        self.prog.extend([0] * k)
        return n

    # ── providers ───────────────────────────────────────────────────────────
    def int_p(self, o):
        if isinstance(o, (int, float)):
            return self.emit(IP_CONST, int(o))
        o = unwrap(o)
        t = tname(o)
        if t == "minecraft:constant":
            return self.emit(IP_CONST, int(o["value"]))
        if t == "minecraft:uniform":
            return self.emit(IP_UNIFORM, int(o.get("min_inclusive", 0)), int(o.get("max_inclusive", 0)))
        if t == "minecraft:biased_to_bottom":
            return self.emit(IP_BIASED, int(o["min_inclusive"]), int(o["max_inclusive"]))
        if t == "minecraft:clamped":
            c = self.int_p(o["source"])
            return self.emit(IP_CLAMPED, c, int(o["min_inclusive"]), int(o["max_inclusive"]))
        if t == "minecraft:trapezoid":
            a = int(o["min"] if "min" in o else o["min_inclusive"])
            b = int(o["max"] if "max" in o else o["max_inclusive"])
            return self.emit(IP_TRAP, a, b, int(o.get("plateau", 0)))
        if t == "minecraft:clamped_normal":                # (04/12) the gaussian in C (shared: t_gauss)
            return self.emit(IP_CLAMPED_NORMAL, fbits(f32(o["mean"])), fbits(f32(o["deviation"])),
                             fbits(f32(o["min_inclusive"])), fbits(f32(o["max_inclusive"])))
        if t == "minecraft:weighted_list":
            items = [(int(e.get("weight", 1)), self.int_p(e.get("data"))) for e in o["distribution"]]
            return self.emit(IP_WEIGHTED, len(items), sum(w for w, _ in items), *[v for it in items for v in it])
        raise Unsupported(t)

    def height_p(self, o):
        if isinstance(o, dict) and ("absolute" in o or "above_bottom" in o or "below_top" in o):
            return self.emit(HP_CONST, anchor(o))
        o = unwrap(o)
        t = tname(o)
        if t == "minecraft:constant":
            return self.emit(HP_CONST, anchor(o["value"]))
        if t == "minecraft:uniform":
            return self.emit(HP_UNIFORM, anchor(o["min_inclusive"]), anchor(o["max_inclusive"]))
        if t == "minecraft:trapezoid":
            return self.emit(HP_TRAP, anchor(o["min_inclusive"]), anchor(o["max_inclusive"]), int(o.get("plateau", 0)))
        if t == "minecraft:biased_to_bottom":
            return self.emit(HP_BIASED, anchor(o["min_inclusive"]), anchor(o["max_inclusive"]), int(o.get("inner", 1)))
        if t == "minecraft:very_biased_to_bottom":
            return self.emit(HP_VBIASED, anchor(o["min_inclusive"]), anchor(o["max_inclusive"]), int(o.get("inner", 1)))
        if t == "minecraft:weighted_list":
            items = [(int(e.get("weight", 1)), self.height_p(e.get("data"))) for e in o["distribution"]]
            return self.emit(HP_WEIGHTED, len(items), sum(w for w, _ in items), *[v for it in items for v in it])
        raise Unsupported(t)

    def pred(self, o):
        o = unwrap(o)
        t = tname(o)
        ctx = self.ctx
        if t == "minecraft:true" or t == "minecraft:unobstructed":
            return self.emit(PR_TRUE)
        if t == "minecraft:not":
            c = self.pred(o["predicate"])
            return self.emit(PR_NOT, c)
        if t in ("minecraft:all_of", "minecraft:any_of"):
            cs = [self.pred(e) for e in o["predicates"]]
            return self.emit(PR_ALL if t == "minecraft:all_of" else PR_ANY, len(cs), *cs)
        dx, dy, dz = dc._off(o)
        if t == "minecraft:matching_blocks":
            return self.emit(PR_BITMAP, dx, dy, dz, self.names_bitmap(blocks_of(o["blocks"], ctx)))
        if t == "minecraft:matching_block_tag":
            return self.emit(PR_BITMAP, dx, dy, dz, self.names_bitmap(ctx.tags.get(o["tag"].lstrip("#"), ())))
        if t == "minecraft:matching_fluids":
            want = set()
            for f in blocks_of(o["fluids"], ctx):
                if f == "minecraft:empty":             # (27/11) Fluids.EMPTY: no fluid at all
                    want.add((0, True))
                    continue
                k = 1 if "water" in f else 2
                if self.ctx.w.mc >= 36:                # (22/12) 26.4: as deco_core.predicate
                    src = (o.get("state") or {}).get("source")
                    want |= {(k, b) for b in (True, False) if src is None or b == (str(src).lower() == "true")}
                else:
                    want.add((k, "flowing" not in f))
            want = frozenset(want)
            b = self.bitmap(("fluids", want), lambda s, w=want: ((0, True) in w) if P.fluid[s] == 0
                            else (P.fluid[s], bool(P.fluid_src[s])) in w)
            return self.emit(PR_BITMAP, dx, dy, dz, b)
        if t == "minecraft:replaceable":
            return self.emit(PR_FLAG, dx, dy, dz, F_REPLACEABLE)
        if t == "minecraft:solid":
            return self.emit(PR_FLAG, dx, dy, dz, F_SOLID)
        if t == "minecraft:inside_world_bounds":
            return self.emit(PR_INSIDE, dy)
        if t == "minecraft:would_survive":
            s = state_of(o["state"])
            return self.emit(PR_SURVIVE, dx, dy, dz, s)
        if t == "minecraft:has_sturdy_face":
            return self.emit(PR_STURDY, dx, dy, dz, DIR_NAMES.index(o["direction"]))
        if t == "minecraft:below_heightmap":         # (19/12) 26.4: y < the heightmap's height there
            return self.emit(PR_BELOW_HM, dc.HM_NAMES[o["heightmap"]])
        raise Unsupported(t)

    def _place_variants(self, s):
        """The double-plant halves and waterlogged variants a placed state needs (made now: the C side can't)."""
        if s < 0:
            return
        if P.block[s] in _double_plants() and P.has_prop(s, "half"):
            lo, hi = P.with_prop(s, "half", "lower"), P.with_prop(s, "half", "upper")
            for v in (lo, hi):
                if P.has_prop(v, "waterlogged"):
                    P.with_prop(v, "waterlogged", "true")
                    P.with_prop(v, "waterlogged", "false")
            self._pending_dp.append((s, lo, hi))

    def _p263(self, o):
        """(03/12) a 26.3 provider in the older form the VM knows, when its semantics are the same: a name (the
        named providers), a block state, simple / weighted / randomized_int, a rule-based one whose providers
        always give a state; None for the others (rotated: 6 directions; random_block, copy_properties, the
        float noise providers: Python)."""
        ctx = self.ctx
        if isinstance(o, str):
            n = o if ":" in o else "minecraft:" + o
            named = getattr(ctx, "bsp_defs", {}).get(n)
            return self._p263(named) if named is not None else {"type": "minecraft:simple_state_provider", "state": n}
        if isinstance(o, dict) and "Name" in o and "type" not in o:
            return {"type": "minecraft:simple_state_provider", "state": o}
        t = tname(o) if isinstance(o, dict) else ""
        if t == "minecraft:simple":
            return {"type": "minecraft:simple_state_provider", "state": o["state"]}
        if t == "minecraft:weighted":
            return {"type": "minecraft:weighted_state_provider", "entries": o["entries"]}
        if t == "minecraft:randomized_int":
            src = self._p263(o["source"])
            if src is None:
                return None
            return {"type": "minecraft:randomized_int_state_provider", "source": src, "property": o["property"],
                    "values": o["values"]}
        if t == "minecraft:rule_based":
            fb = self._p263(o["fallback"]) if o.get("fallback") is not None else None
            if o.get("fallback") is not None and (fb is None or tname(fb) == "minecraft:rule_based_state_provider"):
                return None
            rules = []
            for r in o.get("rules", []):
                th = self._p263(r["then"])
                if th is None or tname(th) == "minecraft:rule_based_state_provider":
                    return None            # an optional state there: the 26.3 fall-through (Python)
                rules.append({"if_true": r["if_true"], "then": th})
            out = {"type": "minecraft:rule_based_state_provider", "rules": rules}
            if fb is not None:
                out["fallback"] = fb
            return out
        if t in ("minecraft:rotated", "minecraft:random_block", "minecraft:copy_properties", "minecraft:noise",
                 "minecraft:noise_threshold", "minecraft:dual_noise"):
            return None
        return o

    def state_p(self, o, place=False):
        if isinstance(o, str) or (isinstance(o, dict) and ("Name" in o or tname(o) in _P263)):
            n = self._p263(o)
            if n is None:                  # (03/12) 26.3: in Python (deco_core.StateProvider)
                from deco_core import StateProvider
                try:
                    self.py_sp.append(StateProvider(o, self.ctx))
                except NotImplementedError as e:
                    raise Unsupported(str(e))
                return self.emit(SP_PY, len(self.py_sp) - 1)
            o = n
        o = dc.state_provider_json(o)
        t = tname(o)
        if t == "minecraft:simple_state_provider":
            s = state_of(o["state"])
            if place:
                self._place_variants(s)
            return self.emit(SP_SIMPLE, s)
        if t == "minecraft:weighted_state_provider":
            es = [(int(e.get("weight", 1)), state_of(e["data"])) for e in o["entries"]]
            if place:
                for _, s in es:
                    self._place_variants(s)
            return self.emit(SP_WEIGHTED, len(es), sum(w for w, _ in es), *[v for e in es for v in e])
        if t == "minecraft:rotated_block_provider":
            s = state_of(o["state"])
            vs = [P.with_prop(s, "axis", a) for a in "xyz"]
            return self.emit(SP_ROTATED, *vs)
        if t == "minecraft:randomized_int_state_provider":
            src_o = unwrap(o["source"])
            srcs = []
            st = tname(src_o)
            if st == "minecraft:simple_state_provider":
                srcs = [state_of(src_o["state"])]
            elif st == "minecraft:weighted_state_provider":
                srcs = [state_of(e["data"]) for e in src_o["entries"]]
            else:
                raise Unsupported("randomized source " + st)
            src = self.state_p(src_o, place)
            vals = unwrap(o["values"])
            ip = self.int_p(vals)
            prop = o["property"]
            table = []
            lo, hi = _ip_range(vals)
            for s in srcs:
                if not P.has_prop(s, prop):
                    continue
                ids = [P.with_prop(s, prop, v) for v in range(lo, hi + 1)]
                if place:
                    for i in ids:
                        self._place_variants(i)
                table += [s, lo, hi] + ids
            ns = sum(1 for s in srcs if P.has_prop(s, prop))
            return self.emit(SP_RANDINT, src, ip, ns, *table) if table else src
        if t == "minecraft:rule_based_state_provider":
            fb = self.state_p(o["fallback"], place) if o.get("fallback") else -1
            rules = [(self.pred(r["if_true"]), self.state_p(r["then"], place)) for r in o.get("rules", [])]
            return self.emit(SP_RULE, fb, len(rules), *[v for r in rules for v in r])
        if t in ("minecraft:noise_provider", "minecraft:noise_threshold_provider", "minecraft:dual_noise_provider") \
                and self.n_noises < len(self.noises) - 1:
            from deco_noise import NoiseStateProvider
            npv = NoiseStateProvider(t, o, self.ctx)
            ni = self._noise(npv.noise)
            sc = dbits(npv.scale)
            if t == "minecraft:noise_provider":
                return self.emit(SP_NOISE, 0, ni, *sc, len(npv.states), *npv.states)
            if t == "minecraft:noise_threshold_provider":
                return self.emit(SP_NOISE, 1, ni, *sc, *dbits(npv.threshold), fbits(npv.high_chance), npv.default,
                                 len(npv.low), *npv.low, len(npv.high), *npv.high)
            if len(npv.states) and npv.vmax < 255:
                si = self._noise(npv.slow)
                return self.emit(SP_NOISE, 2, ni, *sc, si, fbits(npv.slow_scale), npv.vmin, npv.vmax,
                                 len(npv.states), *npv.states)
        # other noise providers: back to Python
        from deco_core import StateProvider
        try:
            self.py_sp.append(StateProvider(o, self.ctx))
        except NotImplementedError as e:
            raise Unsupported(str(e))
        return self.emit(SP_PY, len(self.py_sp) - 1)

    def _noise(self, nrm):
        k = self.noise_ids.get(id(nrm))
        if k is None:
            k = self.noise_ids[id(nrm)] = self.n_noises
            self._noise_keep.append(nrm)
            _fill_normal(self.noises[k], nrm)
            self.n_noises += 1
        return k

    # ── placed / configured ─────────────────────────────────────────────────
    def placed(self, ref):
        pd = self.ctx.placed(ref)
        if pd is None:
            return self.emit(PF, self.emit(CF_NONE), 0)
        k = ("pf", id(ref) if isinstance(ref, dict) and "feature" not in ref else id(pd))
        n = self.memo.get(k)
        if n is not None:
            return n
        mods = [self.modifier(m) for m in pd.get("placement", [])]
        f = self.configured(pd["feature"])
        n = self.emit(PF, f, len(mods), *mods)
        self.memo[k] = n
        return n

    def modifier(self, o):
        o = unwrap(o)
        t = tname(o)
        if t == "minecraft:count":
            return self.emit(PM_COUNT, self.int_p(o["count"]))
        if t == "minecraft:in_square":
            return self.emit(PM_IN_SQUARE)
        if t == "minecraft:height_range":
            return self.emit(PM_HEIGHT_RANGE, self.height_p(o["height"]))
        if t == "minecraft:heightmap":
            return self.emit(PM_HEIGHTMAP, HM_NAMES[o["heightmap"]])
        if t == "minecraft:biome":
            return self.emit(PM_BIOME, 1 if self.ctx.w.mc >= 36 else 0)
        if t == "minecraft:rarity_filter":
            return self.emit(PM_RARITY, fbits(f32(1.0 / f32(int(o["chance"])))))
        if t == "minecraft:surface_water_depth_filter":
            return self.emit(PM_SWD, int(o["max_water_depth"]))
        if t == "minecraft:surface_relative_threshold_filter":
            return self.emit(PM_SRT, HM_NAMES[o["heightmap"]], int(o.get("min_inclusive", -(1 << 31))),
                             int(o.get("max_inclusive", (1 << 31) - 1)))
        if t == "minecraft:block_predicate_filter":
            return self.emit(PM_BPF, self.pred(o["predicate"]))
        if t == "minecraft:environment_scan":
            d = DIRS[DIR_NAMES.index(o["direction_of_search"])]
            tg = self.pred(o["target_condition"])
            al = self.pred(o["allowed_search_condition"]) if "allowed_search_condition" in o else -1
            return self.emit(PM_ENV_SCAN, d[0], d[1], d[2], tg, al, int(o["max_steps"]))
        if t == "minecraft:random_offset":
            a = self.int_p(o["xz_spread"])
            b = self.int_p(o["y_spread"])
            return self.emit(PM_RANDOM_OFFSET, a, b)
        if t == "minecraft:offset":
            if "x" in o:                    # (03/12) 26.3: three IntProviders, sampled x, y, z
                if all(isinstance(o[k], (int, float)) for k in "xyz"):
                    return self.emit(PM_OFFSET, int(o["x"]), int(o["y"]), int(o["z"]))
                if json.dumps(o["x"], sort_keys=True) == json.dumps(o["z"], sort_keys=True):
                    return self.emit(PM_RANDOM_OFFSET, self.int_p(o["x"]), self.int_p(o["y"]))
                raise Unsupported("offset")
            ox, oy, oz = dc._off({"offset": o.get("offset", (0, 0, 0))})
            return self.emit(PM_OFFSET, ox, oy, oz)
        if t == "minecraft:random_chance":     # (03/12) 26.3: nextFloat() < chance, as the rarity filter's test
            return self.emit(PM_RARITY, fbits(f32(o["chance"])))
        if t == "minecraft:noise_based_count":
            return self.emit(PM_NOISE_COUNT, int(o["noise_to_count_ratio"]), 0, 0,
                             *dbits(float(o["noise_factor"])), *dbits(float(o.get("noise_offset", 0.0))))
        if t == "minecraft:noise_threshold_count":
            return self.emit(PM_NOISE_THRESHOLD, *dbits(float(o["noise_level"])), int(o["below_noise"]),
                             int(o["above_noise"]))
        if t == "minecraft:fixed_placement":
            pts = [tuple(int(v) for v in q) for q in o.get("positions", [])]
            return self.emit(PM_FIXED, len(pts), *[v for q in pts for v in q])
        if t == "minecraft:count_on_every_layer":
            lava = self.block_index("minecraft:lava")
            bed = self.block_index("minecraft:bedrock")
            return self.emit(PM_EVERY_LAYER, self.int_p(o["count"]), lava, bed)
        if t == "minecraft:carving_mask":
            return self.emit(PM_NONE)
        raise Unsupported(t)

    def block_index(self, name):
        b = self.block_ids.get(name)
        if b is None:
            P.id(name)
            self.refresh()
            b = self.block_ids.get(name, -1)
        return b

    def configured(self, ref):
        cf = self.ctx.configured(ref)
        if cf is None:
            return self.emit(CF_NONE)
        cf = unwrap(cf)
        k = ("cf", id(cf))
        n = self.memo.get(k)
        if n is not None:
            return n
        t = tname(cf).replace("minecraft:", "")
        cfg = cf.get("config", {})
        try:
            n = self._configured(t, cfg)
        except Unsupported:
            pass                     # (the nodes made stay: memo entries may point into them)
            n = None
        if n is None:
            from deco_features import FEATURES
            if FEATURES.get(tname(cf)) is None:          # not made by the game here / not written: nothing
                n = self.emit(CF_NONE)
            else:
                self.py_cf.append(cf)
                n = self.emit(CF_PY, len(self.py_cf) - 1)
        self.memo[k] = n
        if self._is_inert(n):
            self.inert.add(n)
        return n

    def _multiface(self, cfg):
        """(04/12) multiface_growth (glow lichen; 1.18.2 glow_lichen) in C, as deco_cave.multiface_growth. The sculk
        vein (its own spreader rules) stays in Python."""
        from deco_core import UP, DOWN
        from deco_cave import HORIZONTAL
        if "block" not in cfg:
            cfg = dict(cfg, block="minecraft:glow_lichen")
        name = cfg["block"] if ":" in cfg["block"] else "minecraft:" + cfg["block"]
        dflt = P.id(name)
        if set(P.props[dflt]) != set(DIR_NAMES) | {"waterlogged"}:
            raise Unsupported("multiface " + name)
        on = cfg.get("can_be_placed_on", [])
        if isinstance(on, str):
            on = self.ctx.tags.get(on.lstrip("#"), ()) if on.startswith("#") else [on]
        on = frozenset(n if ":" in n else "minecraft:" + n for n in on)
        valid = []
        if cfg.get("can_place_on_ceiling", False):
            valid.append(UP)
        if cfg.get("can_place_on_floor", False):
            valid.append(DOWN)
        if cfg.get("can_place_on_wall", False):
            valid += list(HORIZONTAL)
        st = self._mf_states(name)
        return self.emit(CF_MULTIFACE, self.names_bitmap(on), len(valid), *(valid + [0] * (6 - len(valid))),
                         int(cfg.get("search_range", 10)), fbits(f32(cfg.get("chance_of_spreading", 0.5))),
                         self.block_index(name), 1 if name == "minecraft:sculk_vein" else 0,
                         self.names_bitmap({"minecraft:sculk", "minecraft:sculk_catalyst", "minecraft:moving_piston"}),
                         self.names_bitmap({"minecraft:fire", "minecraft:soul_fire"}), *st)

    def _mf_states(self, name):
        """The 128 states of a multiface block: [waterlogged * 64 + faces]."""
        st = [P.state(name, {**{dn: ("true" if k >> d & 1 else "false") for d, dn in enumerate(DIR_NAMES)},
                             "waterlogged": "true" if k >> 6 else "false"}) for k in range(128)]
        self.refresh()
        return st

    def _pointed(self, cfg):
        """(04/12) pointed dripstone (26.2: speleothem) in C, as deco_cave.speleothem."""
        import deco_cave as dcv
        cfg = dcv._speleo_cfg(cfg)
        base, pointed = dcv._block_of(cfg["base_block"]), dcv._block_of(cfg["pointed_block"])
        repl = dcv._tagset(self.ctx, cfg["replaceable_blocks"])
        st = [P.state(pointed, {"vertical_direction": DIR_NAMES[tip], "thickness": th, "waterlogged": wl})
              for tip in (0, 1) for th in ("tip_merge", "tip", "frustum", "middle", "base") for wl in ("false", "true")]
        bs = P.state(base)
        self.refresh()
        return self.emit(CF_POINTED, self.block_index(base), self.names_bitmap(repl),
                         fbits(f32(cfg.get("chance_of_taller_generation", 0.2))),
                         fbits(f32(cfg.get("chance_of_directional_spread", 0.7))),
                         fbits(f32(cfg.get("chance_of_spread_radius2", 0.5))),
                         fbits(f32(cfg.get("chance_of_spread_radius3", 0.5))), bs,
                         self.block_index("minecraft:water"), *st)

    def float_p(self, o):
        """(04/12) FloatProvider JSON → node (deco_core.float_provider)."""
        if isinstance(o, (int, float)):
            return self.emit(FP_CONST, fbits(f32(o)))
        o = unwrap(o)
        t = tname(o)
        if t == "minecraft:constant":
            return self.emit(FP_CONST, fbits(f32(o["value"])))
        if t == "minecraft:uniform":
            return self.emit(FP_UNIFORM, fbits(f32(o.get("min_inclusive", 0.0))), fbits(f32(o.get("max_exclusive", 1.0))))
        if t == "minecraft:clamped_normal":
            return self.emit(FP_CLAMPED_NORMAL, fbits(f32(o["mean"])), fbits(f32(o["deviation"])),
                             fbits(f32(o["min"])), fbits(f32(o["max"])))
        if t == "minecraft:trapezoid":
            return self.emit(FP_TRAP, fbits(f32(o["min"])), fbits(f32(o["max"])), fbits(f32(o.get("plateau", 0.0))))
        raise Unsupported(t)

    def _cluster(self, cfg):
        """(04/12) speleothem / dripstone cluster in C, as deco_cave.speleothem_cluster."""
        import deco_cave as dcv
        c2 = dcv._speleo_cfg(cfg)
        pn = self._pointed(cfg)
        pointed = dcv._block_of(c2["pointed_block"])
        mode, water, att = dcv.cluster_options(cfg, self.ctx.w.mc)            # (22/12) 26.4
        ats = []
        if att and P.has_prop(P.id(pointed), "attached"):
            ats = [P.state(pointed, {"vertical_direction": DIR_NAMES[tip], "thickness": th, "waterlogged": wl,
                                     "attached": "true"})
                   for tip in (0, 1) for th in ("tip_merge", "tip", "frustum", "middle", "base") for wl in ("false", "true")]
            self.refresh()
        return self.emit(CF_CLUSTER, pn, self.int_p(c2["height"]), self.float_p(c2["wetness"]),
                         self.float_p(c2["density"]), self.int_p(c2["radius"]),
                         self.int_p(c2["speleothem_block_layer_thickness"]), int(c2["floor_to_ceiling_search_range"]),
                         int(c2["max_stalagmite_stalactite_height_diff"]), int(c2["height_deviation"]),
                         fbits(f32(c2["chance_of_speleothem_at_max_distance_from_center"])),
                         int(c2["max_distance_from_edge_affecting_chance_of_speleothem"]),
                         int(c2["max_distance_from_center_affecting_height_bias"]),
                         self.names_bitmap(self.ctx.tags.get("minecraft:base_stone_overworld", ())),
                         self.block_index("minecraft:lava"), P.state("minecraft:water"), self.block_index(pointed),
                         mode, water, 1 if ats else 0, *ats)

    def _crevasse(self, cfg):
        """(22/12) 26.4: the ice crevasse in C, as deco_cave.crevasse."""
        def bm(o):
            if tname(o) != "minecraft:matching_block_tag" or o.get("offset"):
                raise Unsupported("crevasse blocks")
            return self.names_bitmap(self.ctx.tags.get(o["tag"].lstrip("#"), ()))
        if int(cfg["max_length"]) // 2 + int(cfg["max_width"]) > 23:           # CRV_R
            raise Unsupported("crevasse size")
        fb = lambda k: fbits(f32(cfg[k]))
        return self.emit(CF_CREVASSE, self.int_p(cfg["carve_depth"]), self.int_p(cfg["fill_depth"]),
                         int(cfg["max_length"]), int(cfg["max_width"]), int(cfg["min_footprint"]),
                         int(cfg["cursor_surface_search_range"]), int(cfg["column_surface_search_range"]),
                         fb("tapering"), fb("turn_factor"), fb("twistiness"), bm(cfg["carvable_blocks"]),
                         bm(cfg["acceptable_barrier"]), self.state_p(cfg["fill_block"]), self.state_p(cfg["surface_block"]))

    def _sculk(self, cfg):
        """(04/12) sculk_patch (SculkSpreader at world generation) in C, as deco_cave.sculk_patch."""
        tags = self.ctx.tags
        nb = self.names_bitmap
        vein = self._mf_states("minecraft:sculk_vein")
        sts = [P.state("minecraft:sculk"), P.state("minecraft:sculk_sensor"),
               P.state("minecraft:sculk_shrieker", {"can_summon": "true"}), P.state("minecraft:sculk_catalyst"),
               P.state("minecraft:water"), P.state("minecraft:air")]
        self.refresh()
        return self.emit(CF_SCULK, int(cfg.get("charge_count", 0)), int(cfg.get("amount_per_charge", 0)),
                         int(cfg.get("spread_attempts", 0)), int(cfg.get("growth_rounds", 0)),
                         int(cfg.get("spread_rounds", 0)), self.int_p(cfg.get("extra_rare_growths", 0)),
                         fbits(f32(cfg.get("catalyst_chance", 0.0))), 1 if "catalyst_chance" in cfg else 0,
                         1 if self.ctx.w.mc >= 35 else 0,
                         nb(tags.get("minecraft:sculk_replaceable_world_gen", ())),
                         nb(tags.get("minecraft:sculk_replaceable", ())),
                         nb({"minecraft:sculk", "minecraft:sculk_catalyst", "minecraft:moving_piston"}),
                         nb({"minecraft:fire", "minecraft:soul_fire"}),
                         self.block_index("minecraft:sculk_vein"), self.block_index("minecraft:sculk"),
                         self.block_index("minecraft:sculk_sensor"), self.block_index("minecraft:sculk_shrieker"),
                         *sts, *vein)

    def _is_inert(self, n):
        """(22/11) a feature that can't place anything (skipped kinds, selectors of them): its placement is
        not even run at top level (its random is its own)."""
        p = self.prog
        op = p[n]
        if op == CF_NONE:
            return True
        if op == CF_RANDOM_SELECTOR:
            pfs = [p[n + 1]] + [p[n + 4 + 2 * i] for i in range(p[n + 2])]
        elif op in (CF_SIMPLE_RANDOM, CF_SEQUENCE):
            pfs = [p[n + 2 + i] for i in range(p[n + 1])]
        elif op == CF_RANDOM_BOOL:
            pfs = [p[n + 1], p[n + 2]]
        elif op == CF_WEIGHTED:
            pfs = [p[n + 4 + 2 * i] for i in range(p[n + 1])]
        elif op == CF_RANDOM_PATCH:
            pfs = [p[n + 4]]
        else:
            return False
        return all(p[q] == PF and p[q + 1] in self.inert for q in pfs)

    def _configured(self, t, cfg):
        if t in SKIPPED:
            return self.emit(CF_NONE)
        if t in ("ore", "scattered_ore"):
            tg = []
            for e in cfg["targets"]:
                # (03/12) 26.3: a target with a height_match is two (kinds 2 / 3, see ore_target_specs)
                for j, (test, kind, prob) in enumerate(dc.ore_target_specs(e["target"], self.ctx)):
                    key = ("rule", id(e["target"]), j)
                    b = self.bitmap(key, test)
                    tg += [b, kind, prob if kind >= 2 else fbits(prob), state_of(e["state"])]
            if len(tg) // 4 > 16:
                raise Unsupported("ore targets")
            new = 0x10000 if t == "ore" and self.ctx.w.mc >= 36 else 0        # (22/12) ORE_264
            return self.emit(CF_ORE if t == "ore" else CF_SCATTERED_ORE, int(cfg["size"]) | new,
                             fbits(f32(cfg.get("discard_chance_on_air_exposure", 0.0))), len(tg) // 4, *tg)
        if t == "simple_block":
            sp = self.state_p(cfg["to_place"], place=True)
            return self.emit(CF_SIMPLE_BLOCK, sp, 1 if self.ctx.w.mc >= 35 else 0)
        if t in ("random_patch", "flower", "no_bonemeal_flower"):
            pf = self.placed(cfg["feature"])
            return self.emit(CF_RANDOM_PATCH, int(cfg.get("tries", 128)), int(cfg.get("xz_spread", 7)),
                             int(cfg.get("y_spread", 3)), pf)
        if t == "block_column":
            d = DIRS[DIR_NAMES.index(cfg["direction"])]
            al = self.pred(cfg["allowed_placement"])
            ls = [(self.int_p(l["height"]), self.state_p(l["provider"] if "provider" in l else l["state"]))
                  for l in cfg["layers"]]
            if len(ls) > 16:
                raise Unsupported("layers")
            return self.emit(CF_BLOCK_COLUMN, d[0], d[1], d[2], al, 1 if cfg.get("prioritize_tip") else 0, len(ls),
                             *[v for l in ls for v in l])
        if t == "random_selector":
            dflt = self.placed(cfg["default"])
            fs = [(fbits(f32(e["chance"])), self.placed(e["feature"])) for e in cfg["features"]]
            return self.emit(CF_RANDOM_SELECTOR, dflt, len(fs), *[v for f in fs for v in f])
        if t == "simple_random_selector":
            fs = cfg["features"]
            if isinstance(fs, str):
                fs = [fs]
            ps = [self.placed(f) for f in fs]
            return self.emit(CF_SIMPLE_RANDOM, len(ps), *ps)
        if t == "random_boolean_selector":
            a = self.placed(cfg["feature_true"])
            b = self.placed(cfg["feature_false"])
            return self.emit(CF_RANDOM_BOOL, a, b)
        if t == "weighted_random_selector":
            fs = [(int(f.get("weight", 1)), self.placed(f["data"])) for f in cfg["features"]]
            return self.emit(CF_WEIGHTED, len(fs), sum(w for w, _ in fs), *[v for f in fs for v in f])
        if t == "sequence":
            ps = [self.placed(f) for f in cfg["features"]]
            return self.emit(CF_SEQUENCE, len(ps), *ps)
        if t == "seagrass":
            sg = P.id("minecraft:seagrass")
            tl = P.state("minecraft:tall_seagrass", {"half": "lower"})
            tu = P.state("minecraft:tall_seagrass", {"half": "upper"})
            return self.emit(CF_SEAGRASS, fbits(f32(cfg.get("probability", 0.0))), sg, tl, tu)
        if t == "kelp":
            top = P.id("minecraft:kelp")
            body = P.id("minecraft:kelp_plant")
            ages = [P.with_prop(top, "age", a) for a in range(20, 24)]
            return self.emit(CF_KELP, top, body, *ages)
        if t == "sea_pickle":
            sp = P.id("minecraft:sea_pickle")
            ps = [P.with_prop(sp, "pickles", k) for k in range(1, 5)]
            return self.emit(CF_SEA_PICKLE, self.int_p(cfg["count"]), *ps)
        if t == "spring_feature":
            valid = self.names_bitmap(blocks_of(cfg.get("valid_blocks"), self.ctx))
            st = P.id(cfg["state"]["Name"].replace("flowing_", ""))
            return self.emit(CF_SPRING, valid, 1 if cfg.get("requires_block_below", True) else 0,
                             int(cfg.get("rock_count", 4)), int(cfg.get("hole_count", 1)), st)
        if t == "disk" and "state_provider" in cfg:
            sp = self.state_p(cfg["state_provider"])
            tg = self.pred(cfg["target"])
            return self.emit(CF_DISK, sp, tg, int(cfg.get("half_height", 1)), self.int_p(cfg["radius"]))
        if t == "vines":
            vs = [P.state("minecraft:vine", {d: "true"}) for d in ("up", "north", "south", "west", "east")]
            return self.emit(CF_VINES, *vs)
        if t == "bamboo":
            rep = self.ctx.tags.get("minecraft:beneath_bamboo_podzol_replaceable") or self.ctx.tags.get("minecraft:dirt", ())
            trunk = P.state("minecraft:bamboo", {"age": 1, "leaves": "none", "stage": 0})
            tl = P.with_prop(trunk, "leaves", "large")
            fl = P.with_prop(tl, "stage", 1)
            ts = P.with_prop(trunk, "leaves", "small")
            return self.emit(CF_BAMBOO, fbits(f32(cfg.get("probability", 0.0))), self.names_bitmap(rep),
                             P.id("minecraft:bamboo"), trunk, tl, fl, ts, P.id("minecraft:podzol"))
        if t in ("multiface_growth", "glow_lichen"):
            return self._multiface(cfg)
        if t == "sculk_patch":
            return self._sculk(cfg)
        if t in ("speleothem", "pointed_dripstone"):
            return self._pointed(cfg)
        if t in ("speleothem_cluster", "dripstone_cluster"):
            return self._cluster(cfg)
        if t == "crevasse":                                    # (22/12) 26.4
            return self._crevasse(cfg)
        if t == "tree":
            return self._tree(cfg)
        if t in ("vegetation_patch", "waterlogged_vegetation_patch"):
            surf = 1 if cfg.get("surface", "floor") != "floor" else 0
            return self.emit(CF_VEG_PATCH, self.names_bitmap(blocks_of(cfg["replaceable"], self.ctx)),
                             self.state_p(cfg["ground_state"]), surf, int(cfg.get("vertical_range", 1)),
                             self.int_p(cfg["depth"]), fbits(f32(cfg.get("extra_bottom_block_chance", 0.0))),
                             fbits(f32(cfg.get("extra_edge_column_chance", 0.0))),
                             fbits(f32(cfg.get("vegetation_chance", 0.0))), self.int_p(cfg["xz_radius"]),
                             self.placed(cfg["vegetation_feature"]), 1 if t.startswith("waterlogged") else 0)
        return None

    # ── trees (world3d_native.c tree_place) ─────────────────────────────────
    TT = {"straight_trunk_placer": 1, "forking_trunk_placer": 2, "giant_trunk_placer": 3,
          "mega_jungle_trunk_placer": 4, "dark_oak_trunk_placer": 5, "fancy_trunk_placer": 6,
          "bending_trunk_placer": 7, "upwards_branching_trunk_placer": 8, "cherry_trunk_placer": 9,
          "poplar_trunk_placer": 11}                     # (04/12) 26.3 (10: dark oak ≤ 1.21.3, set below)
    FT = {"blob_foliage_placer": 1, "bush_foliage_placer": 2, "fancy_foliage_placer": 3, "acacia_foliage_placer": 4,
          "dark_oak_foliage_placer": 5, "spruce_foliage_placer": 6, "pine_foliage_placer": 7,
          "jungle_foliage_placer": 8, "mega_pine_foliage_placer": 9, "random_spread_foliage_placer": 10,
          "cherry_foliage_placer": 11, "poplar_foliage_placer": 12}

    def _tree(self, cfg):
        T = self.ctx.tags
        nb = self.names_bitmap
        tp, fp = unwrap(cfg["trunk_placer"]), unwrap(cfg["foliage_placer"])
        tt = self.TT.get(tname(tp).replace("minecraft:", ""))
        if tt == 5 and self.ctx.w.mc <= 27:     # (28/11) ≤ 1.21.3: the branches' foliage around the leaning top
            tt = 10
        ft = self.FT.get(tname(fp).replace("minecraft:", ""))
        if tt is None or ft is None:
            raise Unsupported("tree placer")
        trunk = self.state_p(cfg["trunk_provider"])
        leaf = self.state_p(cfg["foliage_provider"])
        below = self.state_p(cfg["below_trunk_provider"]) if "below_trunk_provider" in cfg else -1
        dirt = self.state_p(cfg.get("dirt_provider", {"type": "minecraft:simple_state_provider",
                                                      "state": {"Name": "minecraft:dirt"}}))
        rep = T.get("minecraft:replaceable_by_trees")
        if rep is None:
            rep = set(T.get("minecraft:leaves", ())) | set(T.get("minecraft:replaceable_plants", ())) | {"minecraft:water"}
        persist = self.bitmap(("persistent",), lambda s: P.get_prop(s, "persistent") == "true")
        # trunk params
        tpn = -1
        if tt == 7:
            tpn = self.emit(int(tp.get("min_height_for_leaves", 1)), self.int_p(tp["bend_length"]))
        elif tt == 8:
            tpn = self.emit(nb(blocks_of(tp.get("can_grow_through"), self.ctx)), self.int_p(tp["extra_branch_steps"]),
                            fbits(f32(tp["place_branch_per_log_probability"])), self.int_p(tp["extra_branch_length"]))
        elif tt == 9:
            bso = unwrap(tp["branch_start_offset_from_top"])
            tpn = self.emit(int(bso["min_inclusive"]), int(bso["max_inclusive"]), self.int_p(tp["branch_count"]),
                            self.int_p(tp["branch_horizontal_length"]), self.int_p(tp["branch_end_offset_from_top"]))
        elif tt == 11:
            tpn = self.emit(self.int_p(tp["trunk_height_above_branches"]), self.int_p(tp["branch_amount"]))
        # foliage params
        if ft in (1, 2, 3, 8):
            fpn = self.emit(int(fp.get("height", 3)))
        elif ft == 6:
            fpn = self.emit(self.int_p(fp["trunk_height"]))
        elif ft in (7, 11):
            ip = self.int_p(fp["height"])
            if ft == 11:
                fpn = self.emit(ip, fbits(f32(fp["wide_bottom_layer_hole_chance"])), fbits(f32(fp["corner_hole_chance"])),
                                fbits(f32(fp["hanging_leaves_chance"])), fbits(f32(fp["hanging_leaves_extension_chance"])))
            else:
                fpn = self.emit(ip)
        elif ft == 9:
            fpn = self.emit(self.int_p(fp["crown_height"]))
        elif ft == 10:
            fpn = self.emit(self.int_p(fp["foliage_height"]), int(fp.get("leaf_placement_attempts", 128)))
        elif ft == 12:
            fpn = self.emit(self.int_p(fp["height"]), fbits(f32(fp["side_hole_chance"])))
        else:
            fpn = self.emit(0)
        sz = unwrap(cfg.get("minimum_size", {"type": "two_layers_feature_size", "limit": 1, "lower_size": 0,
                                              "upper_size": 1}))
        three = tname(sz) == "minecraft:three_layers_feature_size"
        mch = sz.get("min_clipped_height")
        # roots
        root = -1
        if cfg.get("root_placer"):
            r = unwrap(cfg["root_placer"])
            if tname(r) != "minecraft:mangrove_root_placer":
                raise Unsupported("root placer")
            ab = r.get("above_root_placement")
            mp = r.get("mangrove_root_placement", {})
            root = self.emit(self.int_p(r.get("trunk_offset_y", 0)), self.state_p(r["root_provider"]),
                             self.state_p(ab["above_root_provider"]) if ab else -1,
                             fbits(f32(ab["above_root_placement_chance"])) if ab else 0,
                             nb(blocks_of(mp.get("can_grow_through"), self.ctx)),
                             nb(blocks_of(mp.get("muddy_roots_in"), self.ctx)),
                             self.state_p(mp["muddy_roots_provider"]) if "muddy_roots_provider" in mp else -1,
                             int(mp.get("max_root_width", 8)), int(mp.get("max_root_length", 15)),
                             fbits(f32(mp.get("random_skew_chance", 0.2))))
        decos = [self._tree_deco(unwrap(d)) for d in cfg.get("decorators", [])]
        return self.emit(CF_TREE, trunk, leaf, below, dirt, 1 if cfg.get("force_dirt") else 0,
                         nb(T.get("minecraft:dirt", ())), nb({"minecraft:grass_block", "minecraft:mycelium"}),
                         nb(T.get("minecraft:logs", ())), nb(T.get("minecraft:leaves", ())), nb(rep),
                         nb({"minecraft:vine"}), 1 if cfg.get("ignore_vines") else 0, persist,
                         tt, int(tp.get("base_height", 0)), int(tp.get("height_rand_a", 0)),
                         int(tp.get("height_rand_b", 0)), tpn,
                         ft, self.int_p(fp.get("radius", 0)), self.int_p(fp.get("offset", 0)), fpn,
                         1 if three else 0, int(sz.get("limit", 1)), int(sz.get("lower_size", 0)),
                         int(sz.get("upper_size", 1)), int(sz.get("middle_size", 1)), int(sz.get("upper_limit", 1)),
                         int(mch) if mch is not None else 0, 1 if mch is not None else 0,
                         root, 1 if self.ctx.w.mc >= 36 else 0, len(decos), *decos)

    def _tree_deco(self, d):
        k = tname(d).replace("minecraft:", "")
        vines = [P.state("minecraft:vine", {side: "true"}) for side in ("east", "west", "south", "north")]
        if k == "trunk_vine":
            return self.emit(1, *vines)
        if k == "leave_vine":
            if "probability" not in d:          # (27/11) 1.18.2: nextInt(4) == 0 — the tree in Python
                raise Unsupported("leave_vine without probability")
            return self.emit(2, fbits(f32(d["probability"])), *vines)
        if k == "cocoa":
            st = [P.state("minecraft:cocoa", {"age": age, "facing": f}) for age in range(3)
                  for f in ("north", "east", "south", "west")]
            return self.emit(3, fbits(f32(d["probability"])), *st)
        if k == "beehive":
            return self.emit(4, fbits(f32(d["probability"])), P.state("minecraft:bee_nest", {"facing": "south"}))
        if k == "alter_ground":
            # (28/11) ≤ 1.21.11: the first #dirt block from 2 above to 3 below gets provider.getState(the circle's
            # point) (26.1+: the rule-based provider's optional state at each one)
            old = 1 if self.ctx.w.mc <= 32 else 0
            dirt = set(self.ctx.tags.get("minecraft:dirt", ())) | {"minecraft:dirt"}
            return self.emit(5, self.state_p(d["provider"]), old, self.names_bitmap(dirt))
        if k == "attached_to_leaves":
            dirs = [DIR_NAMES.index(x) for x in d["directions"]]
            return self.emit(6, fbits(f32(d["probability"])), int(d["exclusion_radius_xz"]), int(d["exclusion_radius_y"]),
                             self.state_p(d["block_provider"]), int(d["required_empty_blocks"]), len(dirs), *dirs)
        if k == "attached_to_logs":
            dirs = [DIR_NAMES.index(x) for x in d["directions"]]
            return self.emit(7, fbits(f32(d["probability"])), self.state_p(d["block_provider"]), len(dirs), *dirs)
        if k == "place_on_ground":
            return self.emit(8, int(d.get("tries", 128)), int(d.get("radius", 2)), int(d.get("height", 1)),
                             self.state_p(d["block_state_provider"]), 1 if self.ctx.w.mc >= 30 else 0)
        if k == "pale_moss":
            patch = self.configured("minecraft:pale_moss_patch")
            return self.emit(9, fbits(f32(d["leaves_probability"])), fbits(f32(d["trunk_probability"])),
                             fbits(f32(d["ground_probability"])), patch,
                             P.state("minecraft:pale_hanging_moss", {"tip": "false"}),
                             P.state("minecraft:pale_hanging_moss", {"tip": "true"}))
        if k == "shelf_mushroom":              # (04/12) 26.3
            sh = "minecraft:shelf_mushroom"
            st = [P.state(sh, {"age": age, "facing": DIR_NAMES[f]}) if f >= 2 else -1
                  for age in range(2) for f in range(6)]
            return self.emit(11, fbits(f32(d["probability"])), self.block_index(sh), *st)
        if k == "creaking_heart":
            return self.emit(10, fbits(f32(d["probability"])),
                             P.state("minecraft:creaking_heart", {"creaking_heart_state": "dormant", "natural": "true"}))
        raise Unsupported("decorator " + k)

    # ── top-level ───────────────────────────────────────────────────────────
    def top(self, name):
        n = self.top_nodes.get(name, -1)
        if n == -1:
            self._pending_dp = []
            try:
                n = self.placed(name)
                if self.prog[n + 1] in self.inert:
                    n = -2
            except Unsupported:
                n = None
                pd = self.ctx.placed(name)
                try:
                    if pd is not None and self.configured(pd["feature"]) in self.inert:
                        n = -2                   # nothing to place: skipped (its placement isn't compiled)
                except Unsupported:
                    pass
            self.top_nodes[name] = n
            ok = np.zeros(256, np.uint8)
            for i in range(256):
                bn = self.ctx.name_of.get(i, "minecraft:plains")
                if name in self.ctx.biome_feats.get(bn, ()):
                    ok[i] = 1
            self.biome_ok[name] = ok
            self.ok_index[name] = len(self._oks)
            self._oks.append(ok)
            self._prog_arr = None
            self.refresh()
            for s, lo, hi in self._pending_dp:
                self.t_lower[s], self.t_upper[s] = lo, hi
            self.refresh()
        return n

    def _struct(self):
        if self._prog_arr is None:
            self._prog_arr = np.asarray(self.prog, np.int32)
            s = self.s
            s.prog = self._prog_arr.ctypes.data
            s.cap = CAP
            s.axis = self.t_axis.ctypes.data
            s.noises = ct.addressof(self.noises)
            s.bin = ct.addressof(self.bin) if self.bin is not None else None
            for f, a in (("block", self.t_block), ("half", self.t_half), ("lower", self.t_lower),
                         ("upper", self.t_upper), ("wl_t", self.t_wlt), ("wl_f", self.t_wlf),
                         ("fluid", self.t_fluid), ("surv", self.t_surv), ("surv2", self.t_surv2),
                         ("leaf", self.t_leaf), ("eflag", self.t_eflag), ("edist", self.t_edist),
                         ("edset", self.t_edset), ("vmask", self.t_vmask), ("vstate", self.t_vstate),
                         ("sturdy6", self.t_sturdy6), ("mface", self.t_mface), ("gauss", self.t_gauss)):
                setattr(s, f, a.ctypes.data)
            s.air = P.state("minecraft:air")
            s.water = P.id("minecraft:water")
            s.pyf = ct.cast(self._cb_f, ct.c_void_p).value
            s.pyp = ct.cast(self._cb_p, ct.c_void_p).value
            s.pyn = ct.cast(self._cb_n, ct.c_void_p).value
        self.s.bm = self.bm.ctypes.data
        return self.s

    def decorate(self, lv, items, pos, rnd=None):
        """(22/11) the chunk's features in order: items = [(name, feature seed)]; runs the VM ones in batches
        in C, the others in Python (Decorator.place_placed). False when the VM is off.
        (27/11) rnd: the chunk's WorldgenRandom. Its setSeed never resets the gaussian (LegacyRandomSource's
        nextNextGaussian), so the cached gaussian goes from feature to feature through the chunk: the Python
        features (and the callbacks) share it."""
        if self.disabled:
            return False
        if rnd is None:
            rnd = dc.JRand()
        self._grnd = rnd
        batch = []
        for name, seed in items:
            n = self.top(name)
            if n == -2:
                continue
            if n is None:
                self._run_batch(lv, batch, pos)
                batch = []
                rnd.set_seed(seed)
                self.ctx.place_placed(lv, rnd, name, pos, top=name)
                continue
            batch.append((n, self.ok_index[name], seed))
        self._run_batch(lv, batch, pos)
        return True

    def _g_put(self, rnd):
        """(04/12) a Python random's cached gaussian → the shared array the C side uses."""
        g = getattr(rnd, "_gauss", None) if rnd is not None else None
        self.t_gauss[0], self.t_gauss[1] = (1.0, g) if g is not None else (0.0, 0.0)

    def _g_get(self, rnd):
        """the shared array → a Python random's cached gaussian."""
        if rnd is not None:
            rnd._gauss = float(self.t_gauss[1]) if self.t_gauss[0] != 0.0 else None

    def _run_batch(self, lv, batch, pos):
        if not batch or not self.refresh():
            return
        s = self._struct()
        nl = lv.native()
        lv.biome(pos[0], 0, pos[2])
        nodes = np.array([b[0] for b in batch], np.int32)
        oks = np.array([b[1] for b in batch], np.int32)
        seeds = np.array([dc.s64(b[2]) for b in batch], np.int64)
        self._cur_lv = lv
        if self._oks_arr is None or len(self._oks_arr) != len(self._oks):
            self._oks_arr = np.ascontiguousarray(np.array(self._oks, np.uint8).reshape(-1, 256))
        g = getattr(self, "_grnd", None)
        self._g_put(g)
        self.L.w3_vm_decorate(ct.addressof(s), ct.addressof(nl), lv._nbio_ref, self._oks_arr.ctypes.data,
                              len(batch), nodes.ctypes.data, oks.ctypes.data, seeds.ctypes.data, pos[0], pos[1], pos[2])
        self._g_get(g)
        self.refresh()

    def place(self, lv, rnd, name, pos):
        """True / False, or None when this feature runs in Python."""
        if self.disabled:
            return None
        n = self.top(name)
        if n == -2:
            return False
        if n is None or not self.refresh():
            return None
        s = self._struct()
        nl = lv.native()
        lv.biome(pos[0], 0, pos[2])                 # makes the level's quart window
        if not lv._nbio:
            return None
        r = np.array([rnd.lo, rnd.hi], np.uint64)
        self._cur_lv = lv
        self._grnd = rnd
        self._g_put(rnd)
        res = self.L.w3_vm_place(ct.addressof(s), ct.addressof(nl), lv._nbio_ref, self.biome_ok[name].ctypes.data,
                                 r.ctypes.data, n, pos[0], pos[1], pos[2])
        self._g_get(rnd)
        rnd.lo, rnd.hi = int(r[0]), int(r[1])
        self.refresh()
        return bool(res)

    # ── callbacks ───────────────────────────────────────────────────────────
    def _py_feature(self, idx, x, y, z, rng):
        try:
            cf = self.py_cf[idx]
            lv = self._cur_lv
            rnd = dc.JRand()
            rnd.lo, rnd.hi = int(rng[0]), int(rng[1])
            g = getattr(self, "_grnd", None)
            self._g_get(rnd)                  # (04/12) the gaussian as the C side left it
            from deco_features import FEATURES
            f = FEATURES.get(tname(cf))
            res = False
            if f is not None:
                res = f(self.ctx, lv, rnd, (x, y, z), cf.get("config", {}))
            rng[0], rng[1] = rnd.lo, rnd.hi
            if g is not None:
                g._gauss = rnd._gauss
            self._g_put(rnd)
            self.refresh()
            lv.native()
            return 1 if res else 0
        except Exception:
            import traceback
            traceback.print_exc()
            return 0

    def _py_provider(self, idx, x, y, z, rng):
        try:
            rnd = dc.JRand()
            rnd.lo, rnd.hi = int(rng[0]), int(rng[1])
            g = getattr(self, "_grnd", None)
            self._g_get(rnd)
            s = self.py_sp[idx].get(self._cur_lv, rnd, x, y, z)
            rng[0], rng[1] = rnd.lo, rnd.hi
            if g is not None:
                g._gauss = rnd._gauss
            self._g_put(rnd)
            self.refresh()
            return int(s)
        except Exception:
            import traceback
            traceback.print_exc()
            return 0

    def _py_noise(self, which, x, z, out):
        out[0] = dc.biome_info_noise(x, z)
        return 0


def _ip_range(o):
    o = unwrap(o) if isinstance(o, dict) else o
    if isinstance(o, (int, float)):
        return int(o), int(o)
    t = tname(o)
    if t == "minecraft:constant":
        return int(o["value"]), int(o["value"])
    if t in ("minecraft:uniform", "minecraft:biased_to_bottom"):
        return int(o["min_inclusive"]), int(o["max_inclusive"])
    if t == "minecraft:clamped":
        return int(o["min_inclusive"]), int(o["max_inclusive"])
    if t == "minecraft:trapezoid":
        return int(o.get("min", o.get("min_inclusive", 0))), int(o.get("max", o.get("max_inclusive", 0)))
    raise Unsupported("int range " + t)


def _double_plants():
    from deco_features import DOUBLE_PLANTS
    return DOUBLE_PLANTS
