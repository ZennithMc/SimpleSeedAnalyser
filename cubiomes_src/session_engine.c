/*
 * session_engine.c — Native C multithreaded seed evaluator for SSA Custom Sessions.
 *
 * Faithful port of Cubiomes Viewer's searchthread.cpp + search.cpp condition
 * evaluator logic, stripped of Qt/Lua dependencies. Compiles into libcubiomes.dll.
 *
 * Threading model (mirrors searchthread.cpp's SearchMaster/SearchWorker):
 *   - Python passes a flat SsaCond[] and a seed range.
 *   - Engine spawns N OS threads; each holds its own Generator + SurfaceNoise.
 *   - Work is doled out in adaptive chunks (item_size grows/shrinks based on
 *     wall-clock per chunk, identical idea to searchthread.cpp requestItem()).
 *   - Match callback is delivered under result_mutex so Python (with GIL)
 *     can safely append to its queue.
 *
 * V4 fixes vs V3:
 *   - Use getStructureConfig().regionSize per structure (was hardcoded 512).
 *   - Stronghold: full ring prefilter from search.cpp (~10x speedup on miss).
 *   - Per-condition cached BiomeFilter (one alloc per session, not per seed).
 *   - End City: isViableEndCityTerrain() check.
 *   - 1.18+: isViableStructureTerrain() check.
 *   - Village abandoned variant filter via getVariant().
 *   - Igloo basement variant filter via getVariant().
 *   - Time-based adaptive item sizing (matches searchthread.cpp formula).
 *   - Dimension switching cached (avoid redundant applySeed).
 *   - Per-thread CondCache to avoid recomputing setupBiomeFilter / getStructureConfig.
 */

#ifdef _WIN32
#  define WIN32_LEAN_AND_MEAN
#  include <windows.h>
#  include <process.h>
#  define THREAD_T   HANDLE
#  define MUTEX_T    CRITICAL_SECTION
#  define MUTEX_INIT(m)    InitializeCriticalSection(&(m))
#  define MUTEX_LOCK(m)    EnterCriticalSection(&(m))
#  define MUTEX_UNLOCK(m)  LeaveCriticalSection(&(m))
#  define MUTEX_DESTROY(m) DeleteCriticalSection(&(m))
#  define EXPORT __declspec(dllexport)
#else
#  include <pthread.h>
#  include <time.h>
#  define THREAD_T   pthread_t
#  define MUTEX_T    pthread_mutex_t
#  define MUTEX_INIT(m)    pthread_mutex_init(&(m), NULL)
#  define MUTEX_LOCK(m)    pthread_mutex_lock(&(m))
#  define MUTEX_UNLOCK(m)  pthread_mutex_unlock(&(m))
#  define MUTEX_DESTROY(m) pthread_mutex_destroy(&(m))
#  define EXPORT __attribute__((visibility("default")))
#endif

#include "finders.h"
#include "generator.h"
#include "biomenoise.h"
#include "noise.h"
#include "terrain116.h"
#include "mineshaft116.h"
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <float.h>
#if defined(__x86_64__) || defined(_M_X64) || defined(__i386__) || defined(_M_IX86)
#  ifdef _MSC_VER
#    include <intrin.h>
#  else
#    include <x86intrin.h>
#  endif
#  define SSA_TICKS() ((uint64_t)__rdtsc())
#else
#  define SSA_TICKS() ((uint64_t)0)
#endif
#ifdef _OPENMP
#include <omp.h>
#endif

/* ═══════════════════════════════════════════════════════════════════════════
 * Constants — must match Python custom_search.py
 * ═══════════════════════════════════════════════════════════════════════════ */
#define CTYPE_SPIRAL              0
#define CTYPE_SCALE_TO_NETHER     1
#define CTYPE_SCALE_TO_OVERWORLD  2
#define CTYPE_FIRST_STRONGHOLD    3
#define CTYPE_STRONGHOLD          4
#define CTYPE_STRUCTURE_OW        5
#define CTYPE_STRUCTURE_NETHER    6
#define CTYPE_STRUCTURE_END       7
#define CTYPE_MINESHAFT           8
#define CTYPE_SLIME               9
#define CTYPE_SPAWN               10
#define CTYPE_BIOME_FILTER        11
#define CTYPE_BIOME_SAMPLE        12
#define CTYPE_BIOME_CENTER        13
#define CTYPE_CLIMATE_MINMAX      14
#define CTYPE_CLIMATE_NOISE       15
#define CTYPE_HEIGHT              16
#define CTYPE_LOGIC_OR            17
#define CTYPE_LOGIC_NOT           18
#define CTYPE_CRUNCHINESS         19
#define CTYPE_NOISE_SAMPLE        20
#define CTYPE_CLIMATE_AREA        21   /* Locate climate center: coarse flood fill (01/10) */
#define CTYPE_SPAWN_FEATURE       22   /* (09/10) 1.16 fallback spawn: dungeon / lava lake */
#define CTYPE_FEATURE116          23   /* (10/10) 1.16 dungeons / lava lakes in an area */
#define CTYPE_ELYTRA_SPAWN        24   /* (24/10) an End ship elytra teleported to the End spawn */
#define CTYPE_RAVINE              25   /* (08/12) ravines (canyon carver), ravine.inc.c */

#define VARIANT_NONE          0
#define VARIANT_ABANDONED     1
#define VARIANT_NOT_ABANDONED 2
#define VARIANT_BASEMENT      3
#define VARIANT_NO_BASEMENT   4
#define VARIANT_UNDERGROUND   5     /* (10/10) lava lake below sea level */
#define VARIANT_SURFACE       6     /* (10/10) lava lake at sea level or above */
/* (18/10) Nether / End variants, as cubiomes-viewer isVariantOk() */
#define VARIANT_END_SHIP      7     /* end city with a ship (VAR_ENDSHIP) */
#define VARIANT_NO_END_SHIP   8     /* end city without ship (VAR_ENDSHIP|VAR_NOT) */
#define VARIANT_DENSE         9     /* fortress: 2x2 start/crossings (VAR_DENSE_BB) */
#define VARIANT_START        10     /* start piece in var_start (VAR_WITH_START) */

#define SSA_MODE_INC    0
#define SSA_MODE_FAM48  1
#define SSA_MODE_BLOCKS 2

#define MAX_CONDS       128
#define MAX_BIOMES_LIST 64
#define NP_MAX_LOCAL    6
#define MAX_THREADS     128

/* (p92) MC_1_9 / MC_1_18 were re-#defined here as 9 / 21: those names are
 * enum members of biomes.h, so #ifndef was always true and « MC_1_18 » meant
 * 1.17 in this file. The cubiomes enum values are used now. */

/* ═══════════════════════════════════════════════════════════════════════════
 * SsaCond — must match the Python ctypes.Structure layout exactly
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    int32_t  ctype;
    int32_t  cond_idx;
    int32_t  parent_idx;

    int32_t  x1, z1, x2, z2;
    int32_t  rmax;

    int32_t  min_count;
    int32_t  exclude;

    int32_t  struct_type;
    int32_t  variant_filter;
    int32_t  step;

    int32_t  biomes_incl[MAX_BIOMES_LIST];
    int32_t  n_incl;
    int32_t  biomes_excl[MAX_BIOMES_LIST];
    int32_t  n_excl;
    int32_t  biome_scale;
    int32_t  biome_dim;
    int32_t  biome_y;
    int32_t  biome_match_any;   /* 1 = at least one incl biome must be present
                                  * (cubiomes BF_MATCH_ANY semantics) */

    double   coverage;
    double   confidence;

    int32_t  biome_id;
    int32_t  biome_min_size;
    int32_t  biome_tolerance;

    int32_t  climate_para;
    int32_t  climate_mode;
    double   climate_vmin;
    double   climate_vmax;
    int32_t  climate_nmax;
    int32_t  climate_invert;

    int32_t  cn_ok_lo[NP_MAX_LOCAL];
    int32_t  cn_ok_hi[NP_MAX_LOCAL];
    int32_t  cn_ex_lo[NP_MAX_LOCAL];
    int32_t  cn_ex_hi[NP_MAX_LOCAL];

    float    height_ymin;
    float    height_ymax;
    int32_t  height_invert;

    /* Crunchiness fields (only used when ctype == CTYPE_CRUNCHINESS).
     * Octave mask: bit i of low 16 = include octave_a[i], bit i of high 16
     * = include octave_b[i]. Up to 6 octave pairs supported. Weights are
     * applied in pair order: weights[0]=octA[0], weights[1]=octB[0],
     * weights[2]=octA[1], ..., weights[10]=octA[5], weights[11]=octB[5]. */
    int32_t  crunch_climate;       /* 0=Temp, 1=Hum, 2=Cont, 3=Eros, 5=Weird */
    uint32_t crunch_octave_mask;
    float    crunch_weights[12];
    int32_t  crunch_mode;          /* 0=crunchy (score<=threshold), 1=bland */
    float    crunch_threshold;

    /* cubiomes-viewer "Ignore reference" (skipref): an instance located exactly
     * at the reference position (the parent structure itself) is not counted. */
    int32_t  skip_ref;

    /* biome / noise sample: cubiomes-viewer « Yield individual samples »
     * (count == 1) — dependent conditions are tested around EACH sampled
     * position (OR) instead of the centre of the samples. */
    int32_t  yield_samples;

    /* (10/10 ter) height link to the parent: when the parent has a Y (a 1.16
     * dungeon / lava lake, …), only the instances with |Y - parent Y| <=
     * dy_max - 1 are kept (0 = no height link) */
    int32_t  dy_max;

    /* (18/10) VARIANT_START: the accepted start pieces, bits of the
     * cubiomes-viewer start-piece table (g_start_pieces, Condition::varstart) */
    uint32_t var_start_lo;
    uint32_t var_start_hi;

    /* (08/12) CTYPE_RAVINE: 0 any ravine, 1 open to the sky; minimum length / depth / width (blocks) */
    int32_t  rav_mode;
    int32_t  rav_len;
    int32_t  rav_depth;
    int32_t  rav_width;

    /* (q446) picked octaves of a climate condition (0 = none: climate_nmax
     * decides): bit k of the low 16 = the k-th non-zero octave of stream A,
     * bit 16+k = of stream B */
    uint32_t climate_omask;
    /* (q446) spiral iterator: 1 = its grid starts on the reference position
     * (reference + n × step), 0 = the world grid (n × step, cubiomes-viewer) */
    int32_t  spiral_rel;
} SsaCond;

/* ═══════════════════════════════════════════════════════════════════════════
 * Per-condition runtime cache (thread-local — one set per worker)
 * Avoids recomputing setupBiomeFilter() and getStructureConfig() per seed.
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    BiomeFilter      bf;
    int              bf_ready;
    StructureConfig  sconf;
    int              sconf_ready;
    /* p92: exact climate pruning of the biome conditions (1.18+ overworld)
     * bp_state 0 = not set up, 1 = bp usable, -1 = no pruning (bp unused) */
    int              bp_state;
    BiomePrune       bp;
    int              bp_id[BPRUNE_MAX];
} CondCache;

/* ═══════════════════════════════════════════════════════════════════════════
 * Per-thread state
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    int     valid;
    int32_t x, z;
    int     has_y;              /* (10/10 ter) the position has a Y (dungeon spawner, lava…) */
    int32_t y;
} SsaPos;

struct ChildOrderCache_s;   /* defined below; one per search (see build_child_order) */

typedef struct {
    Generator    g;
    SurfaceNoise sn_ow;
    SurfaceNoise sn_end;
    int          sn_ow_ready;
    int          sn_end_ready;
    /* (18/10) Nether / End generators of the current seed, kept apart from the
     * overworld one (g): a Nether or End condition no longer re-seeds the
     * overworld biome noise twice per seed. [0] = Nether, [1] = End. Both
     * dimensions only depend on the 48 low bits (Java LCG), except the 1:1
     * voronoi hash (sha) — re-seeded like cubiomes-viewer init4Dim(). */
    Generator    gdim[2];
    int          gdim_setup[2];
    int          gdim_seeded[2];
    int          current_dim;
    int          mc;
    int          large;
    uint64_t     seed;
    SsaPos       positions[MAX_CONDS + 1];   /* condition indices are 1..MAX_CONDS */
    /* Per-climate noise cache, keyed by (para, nmax). Une session mélange
     * souvent plusieurs nmax sur le MÊME paramètre (ex: continentalness en
     * nmax=1, nmax=2 et full sur la même seed). Un cache à une seule entrée par
     * para se faisait invalider à chaque changement de nmax → recalcul permanent
     * de setClimateParaSeed (jusqu'à 18µs pour le full). On garde donc un slot
     * par nmax distinct : index 0 = nmax 1, 1 = nmax 2, 2 = full (-1), 3 = autre. */
    #define CLIM_NSLOT 4
    BiomeNoise   climate_cache[NP_MAX][CLIM_NSLOT];
    int          climate_cache_nmax[NP_MAX][CLIM_NSLOT]; /* -2 = invalide */
    uint64_t     climate_cache_seed[NP_MAX][CLIM_NSLOT];
    /* p93: climate octaves shared by all octave counts, built on demand
     * (before: one full re-seeding per (para, nmax) slot; nmax 4/6/8 shared
     * slot 3 and re-seeded each other at every switch) */
    ClimLazy          clazy[NP_MAX];
    DoublePerlinNoise cview[NP_MAX][CLIM_NSLOT];
    /* Cache pour le bruit climat chargé dans g.bn (utilisé par noise_sample
     * Monte-Carlo, qui lit g->bn.climate[para] via monteCarloBiomes). */
    uint64_t     gbn_seed;
    int          gbn_nmax;
    /* Pointeur vers le drapeau d'arrêt global (peut être NULL). Vérifié dans
     * les boucles d'évaluation longues (spiral) pour que Stop réponde même
     * pendant l'évaluation d'une seule seed coûteuse. */
    volatile int *stop_flag;
    /* q440: ssa_eval_single (Python evaluator, detail view): the condition's
     * children are unknown here, so the position it hands down must always be
     * the exact one (no early exit on the first decisive point) */
    int          single_eval;
    /* evaluation order of the children of each condition, computed once for
     * THIS search and owned by it (before: one global cache keyed by the array
     * pointer — a new search whose array landed at the same address with the
     * same number of conditions reused the OLD tree → wrong results) */
    const struct ChildOrderCache_s *co;
    /* biome / noise sample « yield »: where the next sample evaluation writes
     * each accepted position (set by eval_node for ONE call, then cleared) */
    Pos         *sample_out;
    int          sample_cap;
    int          sample_n;
    /* per-condition profiler of the search (NULL outside the engine) */
    struct SsaProf_s *prof;
    /* ssa_explain_seed: positions only from the evaluation that succeeded */
    int          explain;
    /* (19/10) GPU-scanned spiral: this spiral node visits only these positions
     * (the GPU kept them, in the spiral's own order) — ssa_test_seeds_cand */
    int            cand_node;
    const int32_t *cand_xz;
    int            cand_n;
} SsaEnv;

/* ── Profiler (27/09) ─────────────────────────────────────────────────────
 * For every condition: how many seeds reached it, how many passed it (its
 * subtree, at least once for that seed) and the CPU time of its OWN work
 * (children excluded), sampled on 1 seed in 32 with the TSC. Counters are
 * per thread and merged into the engine state at the end of each chunk. */
typedef struct SsaProf_s {
    uint64_t stamp;                 /* seed counter of this thread */
    int      timing;                /* this seed is timed */
    uint64_t child_ticks;           /* accumulator for the running node */
    uint64_t reach_stamp[MAX_CONDS];
    uint64_t pass_stamp[MAX_CONDS];
    int64_t  reached[MAX_CONDS];
    int64_t  passed[MAX_CONDS];
    /* the condition's OWN test, per check (29/09): a relative condition is
     * checked once per parent position, and passed[] above counts the whole
     * branch — with no result every branch showed 0 %, the stats said
     * nothing about which condition blocks */
    int64_t  checks[MAX_CONDS];
    int64_t  checks_ok[MAX_CONDS];
    uint64_t ticks[MAX_CONDS];
    uint64_t total_ticks;           /* whole seed tests (timed seeds) */
} SsaProf;

static inline void prof_check(SsaEnv *env, int cond_1idx, int ok)
{
    SsaProf *pf = env->prof;
    int i = cond_1idx - 1;
    if (!pf || i < 0 || i >= MAX_CONDS) return;
    pf->checks[i]++;
    if (ok) pf->checks_ok[i]++;
}

static inline void prof_seed_begin(SsaProf *pf)
{
    if (!pf) return;
    pf->stamp++;
    pf->timing = (pf->stamp & 31) == 0;
    pf->child_ticks = 0;
}

/* Mappe un nmax vers un slot de cache stable. */
static inline int clim_slot_for_nmax(int nmax) {
    if (nmax == 1) return 0;
    if (nmax == 2) return 1;
    if (nmax <= 0) return 2;   /* full (-1) */
    return 3;                   /* autre valeur */
}

/* p93: the climate noise (para, nmax) of the current seed. Octaves come from
 * the shared on-demand cache (same noise, same values as setClimateParaSeed,
 * see climLazyGet); para NP_DEPTH keeps the old per-slot generator. The
 * pointer is valid until the next call for the same (para, slot). */
static const DoublePerlinNoise *clim_dp(SsaEnv *env, int para, int nmax)
{
    int slot = clim_slot_for_nmax(nmax);
    if (para != NP_DEPTH &&
        climLazyGet(&env->clazy[para], &env->cview[para][slot], env->seed,
                    env->large, para, nmax))
        return &env->cview[para][slot];
    BiomeNoise *bn = &env->climate_cache[para][slot];
    if (!(env->climate_cache_seed[para][slot] == env->seed &&
          env->climate_cache_nmax[para][slot] == nmax)) {
        setClimateParaSeed(bn, env->seed, env->large, para, nmax);
        env->climate_cache_seed[para][slot] = env->seed;
        env->climate_cache_nmax[para][slot] = nmax;
    }
    return &bn->climate[para];
}

/* (q446) a climate noise with PICKED octaves: a copy of the full noise
 * (clim_dp, all octaves) keeping only the octaves of the mask, with their
 * usual weights and the same overall amplitude — the sum of the picked
 * octaves, as « up to octave » is the sum of the first ones. Per thread, a few
 * (seed, large, para, mask) slots. */
#define CMASK_SLOTS 8
#define CMASK_OCT   16
typedef struct {
    uint64_t seed; int large, para, used; uint32_t mask;
    DoublePerlinNoise dp;
    PerlinNoise oa[CMASK_OCT], ob[CMASK_OCT];
} ClimMaskSlot;
static __thread ClimMaskSlot *cmask_slots;
static __thread int cmask_next;

static const DoublePerlinNoise *clim_dp_mask(SsaEnv *env, int para, uint32_t mask)
{
    if (!cmask_slots) {
        cmask_slots = (ClimMaskSlot *)calloc(CMASK_SLOTS, sizeof(ClimMaskSlot));
        if (!cmask_slots) return clim_dp(env, para, -1);
    }
    for (int k = 0; k < CMASK_SLOTS; k++) {
        ClimMaskSlot *sl = &cmask_slots[k];
        if (sl->used && sl->seed == env->seed && sl->large == env->large &&
            sl->para == para && sl->mask == mask)
            return &sl->dp;
    }
    const DoublePerlinNoise *full = clim_dp(env, para, -1);
    ClimMaskSlot *sl = &cmask_slots[cmask_next];
    cmask_next = (cmask_next + 1) % CMASK_SLOTS;
    int na = 0, nb = 0;
    for (int k = 0; k < full->octA.octcnt && k < CMASK_OCT; k++)
        if (mask & (1u << k)) sl->oa[na++] = full->octA.octaves[k];
    for (int k = 0; k < full->octB.octcnt && k < CMASK_OCT; k++)
        if (mask & (1u << (16 + k))) sl->ob[nb++] = full->octB.octaves[k];
    sl->dp.amplitude = full->amplitude;
    sl->dp.octA.octcnt = na; sl->dp.octA.octaves = sl->oa;
    sl->dp.octB.octcnt = nb; sl->dp.octB.octaves = sl->ob;
    sl->seed = env->seed; sl->large = env->large; sl->para = para; sl->mask = mask;
    sl->used = 1;
    return &sl->dp;
}

/* the noise a climate condition reads: its picked octaves, or « up to » nmax */
static inline const DoublePerlinNoise *clim_dp_c(SsaEnv *env, const SsaCond *c, int para)
{
    return c->climate_omask ? clim_dp_mask(env, para, c->climate_omask)
                            : clim_dp(env, para, c->climate_nmax);
}

/* Forward declarations */
static int cond_cost_heuristic(const SsaCond *c);
static int64_t spiral_positions(const SsaCond *c);
#define COST_CAP ((int64_t)1 << 40)
/* Coût d'un sous-arbre = max(coût du nœud, coûts des descendants). Permet au
 * tri des enfants de tenir compte d'une condition très chère (ex. spawn 3ms)
 * cachée en profondeur sous des spirales bon marché : la branche qui mène au
 * spawn hérite ainsi du coût du spawn et passe APRÈS les conditions sélectives
 * (noise_sample, climat). C'est la clé pour ne presque jamais atteindre le spawn. */
/* Costs are estimated MICROSECONDS per evaluation (see cond_cost_heuristic).
 * A spiral / iterator runs its children at EVERY position until one passes —
 * on a failing seed, at all of them, the cheapest child rejecting each one:
 * its cost is positions × the cheapest child. Before, a spiral counted as 6
 * whatever its size: a step-16 spiral over 3 500 blocks (48 000 positions,
 * ~0.3 s per seed) was ordered BEFORE a 20 µs noise sample that rejects 90 %
 * of the seeds — 250× slower than cubiomes-viewer on such sessions. */
static int64_t cond_subtree_cost(const SsaCond *conds, int n_conds, int cond_1idx) {
    /* Expected cost to REJECT a seed through this node (not the max of the
     * subtree): the children of a condition only run once it has passed, so
     * a 1 µs, very selective climate point with expensive children must still
     * go first (before: max(subtree) sent it last — 3x slower than
     * cubiomes-viewer on « fortest 1 », where that point rejects 97 %).
     *   leaf / condition : self + 1/4 of its cheapest child (it may pass)
     *   spiral           : positions × cheapest child (all positions on a fail)
     *   OR / NOT         : all children must be tried → their sum
     *   scale ×8 / ÷8    : pass-through → cheapest child */
    const SsaCond *me = NULL;
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].cond_idx == cond_1idx) { me = &conds[i]; break; }
    }
    if (!me) return 0;
    int64_t self = cond_cost_heuristic(me);
    int64_t minchild = -1, sumchild = 0;
    int nkids = 0;
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx
            && conds[i].cond_idx != cond_1idx) {  /* anti-cycle */
            int64_t childc = cond_subtree_cost(conds, n_conds, conds[i].cond_idx);
            if (minchild < 0 || childc < minchild) minchild = childc;
            sumchild += childc;
            if (sumchild > COST_CAP) sumchild = COST_CAP;
            nkids++;
        }
    }
    int64_t cost;
    if (!nkids) {
        cost = self;
    } else if (me->ctype == CTYPE_SPIRAL) {
        cost = self + spiral_positions(me) * minchild;
    } else if (me->ctype == CTYPE_LOGIC_OR || me->ctype == CTYPE_LOGIC_NOT) {
        cost = self + sumchild;
    } else if (me->ctype == CTYPE_SCALE_TO_NETHER || me->ctype == CTYPE_SCALE_TO_OVERWORLD) {
        cost = self + minchild;
    } else {
        cost = self + minchild / 4;
    }
    if (cost > COST_CAP || cost < 0) cost = COST_CAP;
    return cost;
}

/* Cache précalculé de la liste triée des enfants de chaque condition.
 * L'arbre de conditions est constant pendant toute une recherche, donc l'ordre
 * d'évaluation (cheap-first) est identique pour toutes les graines : on le
 * calcule UNE fois par configuration au lieu de refaire un tri O(n²) récursif
 * à chaque eval_node de chaque graine. Indexé par cond_idx (1..n). */
#define KIDS_MAXN (MAX_CONDS + 1)
typedef struct ChildOrderCache_s {
    int    ready;
    int    sig_n;
    const SsaCond *sig_ptr;
    int    n_kids[KIDS_MAXN];
    int    kids[KIDS_MAXN][MAX_CONDS];
} ChildOrderCache;

/* (12/12) Ed: the cheapest-first order can be turned off (Settings › Searches): then every
 * condition is tested in the list's order — parents first, siblings as listed, like
 * cubiomes-viewer. The sorts are stable, so a cost of 0 for all keeps the list order. */
static volatile int g_cost_order = 1;
EXPORT void ssa_set_cost_order(int on) { g_cost_order = on != 0; }
EXPORT int ssa_get_cost_order(void) { return g_cost_order; }
static inline int64_t order_cost(const SsaCond *conds, int n_conds, int cond_1idx) {
    return g_cost_order ? cond_subtree_cost(conds, n_conds, cond_1idx) : 0;
}

static void build_child_order(ChildOrderCache *coc, const SsaCond *conds, int n_conds) {
    /* Idempotent: if already built for these exact conds, this is a no-op (read-only).
     * Lets multiple threads call ssa_test_seeds_batch concurrently after one warm-up
     * call (they only READ the order then) -> parallel survivor validation. */
    if (coc->ready && coc->sig_ptr == conds && coc->sig_n == n_conds) return;
    for (int p = 0; p < KIDS_MAXN; p++) coc->n_kids[p] = 0;
    /* collecte des enfants par parent (parent_idx peut valoir 0..n) */
    for (int i = 0; i < n_conds; i++) {
        if (!conds[i].cond_idx) continue;
        int par = conds[i].parent_idx;
        if (par < 0 || par >= KIDS_MAXN) continue;
        if (par == conds[i].cond_idx) continue;  /* anti-cycle : auto-parent */
        int *nk = &coc->n_kids[par];
        if (*nk < MAX_CONDS) coc->kids[par][(*nk)++] = conds[i].cond_idx;
    }
    /* tri cheap-first par coût de sous-arbre pour chaque parent */
    for (int p = 0; p < KIDS_MAXN; p++) {
        int nk = coc->n_kids[p];
        int *arr = coc->kids[p];
        for (int a = 1; a < nk; a++) {
            int key = arr[a];
            int64_t kc = order_cost(conds, n_conds, key);
            int b = a - 1;
            while (b >= 0 && order_cost(conds, n_conds, arr[b]) > kc) {
                arr[b+1] = arr[b]; b--;
            }
            arr[b+1] = key;
        }
    }
    coc->sig_n = n_conds;
    coc->sig_ptr = conds;
    coc->ready = 1;
}

/* Cache global (rempli une fois par recherche ; les threads partagent la même
 * config de conditions en lecture seule). */
static ChildOrderCache *child_order_new(const SsaCond *conds, int n_conds) {
    ChildOrderCache *co = (ChildOrderCache *)calloc(1, sizeof(ChildOrderCache));
    if (co) build_child_order(co, conds, n_conds);
    return co;
}
static int test_crunchiness(SsaEnv *env, const SsaCond *c);

static inline void env_reset_positions(SsaEnv *e) {
    memset(e->positions, 0, sizeof(e->positions));
    e->positions[0].valid = 1;
}
/* Reset limité aux n premières positions (cond_idx 0..n) : évite de memset les
 * 128 slots quand la session n'a que ~19 conditions. */
static inline void env_reset_positions_n(SsaEnv *e, int n) {
    if (n < 1) n = 1;
    if (n > MAX_CONDS) n = MAX_CONDS;
    memset(e->positions, 0, (size_t)(n + 1) * sizeof(SsaPos));
    e->positions[0].valid = 1;
}

static inline void env_set_dim(SsaEnv *e, int dim) {
    if (e->current_dim != dim) {
        applySeed(&e->g, dim, e->seed);
        e->current_dim = dim;
    }
}

/* The generator of `dim` for the current seed (overworld: env->g). */
static Generator *env_dim_gen(SsaEnv *e, int dim) {
    if (dim != DIM_NETHER && dim != DIM_END) {
        env_set_dim(e, DIM_OVERWORLD);
        return &e->g;
    }
    int k = (dim == DIM_NETHER) ? 0 : 1;
    Generator *g = &e->gdim[k];
    if (!e->gdim_setup[k]) {
        setupGenerator(g, e->mc, e->g.flags);
        e->gdim_setup[k] = 1;
        e->gdim_seeded[k] = 0;
    }
    if (!e->gdim_seeded[k] || g->dim != dim || ((g->seed ^ e->seed) & MASK48)) {
        applySeed(g, dim, e->seed);
        e->gdim_seeded[k] = 1;
    } else if (g->seed != e->seed) {           /* same 48 bits: only the hash */
        g->seed = e->seed;
        if (g->mc >= MC_1_15)
            g->sha = getVoronoiSHA(e->seed);
    }
    return g;
}

static inline void env_push(SsaEnv *e, int idx, int32_t x, int32_t z) {
    if (idx >= 0 && idx <= MAX_CONDS) {
        SsaPos *p = &e->positions[idx];
        /* the same place again (a parent re-pushed at its own position)
           keeps its Y; another place has none */
        if (!(p->valid && p->x == x && p->z == z)) p->has_y = 0;
        p->valid = 1;
        p->x = x;
        p->z = z;
    }
}

static inline void env_push_y(SsaEnv *e, int idx, int32_t x, int32_t y, int32_t z) {
    if (idx >= 0 && idx <= MAX_CONDS) {
        SsaPos *p = &e->positions[idx];
        p->valid = 1; p->x = x; p->z = z; p->has_y = 1; p->y = y;
    }
}

/* the height link of condition c: 1 = feature f's Y is allowed (no link,
 * no parent Y, or |Y - parent Y| <= dy_max) */
static inline int dy_ok(const SsaEnv *e, const SsaCond *c, int32_t y)
{
    if (c->dy_max <= 0) return 1;                 /* dy_max = the limit + 1 (0: no link) */
    int pi = c->parent_idx;
    if (pi < 0 || pi > MAX_CONDS) return 1;
    const SsaPos *p = &e->positions[pi];
    if (!p->valid || !p->has_y) return 1;
    int32_t d = y - p->y;
    return (d < 0 ? -d : d) <= c->dy_max - 1;
}

/* (10/10) "Ignore the reference": is this 1.16 feature the parent's own
 * instance? With a parent Y (dungeon spawner, top lava layer) the Y must match
 * too — another dungeon in the same column (stacked) is not the parent. */
static inline int f116_is_ref(const SsaEnv *e, const SsaCond *c, int32_t x, int32_t y,
                              int32_t z, int32_t at_x, int32_t at_z)
{
    if (x != at_x || z != at_z) return 0;
    int pi = c->parent_idx;
    if (!e || pi < 0 || pi > MAX_CONDS) return 1;
    const SsaPos *p = &e->positions[pi];
    if (!p->valid || !p->has_y) return 1;
    return y == p->y;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * isSlimeChunk — pure arithmetic (matches finders.h isSlimeChunk inline)
 * ═══════════════════════════════════════════════════════════════════════════ */
/* ── (09/10) 1.16.1 features at the fallback spawn point ────────────────────
 * When no spawn is found, the joining player stays at (8.5, 65, 8.5): feet in
 * block (8, 65, 8), head in (8, 66, 8). These predict, from the 48 low bits
 * only (population seeds), whether a dungeon or a lava lake of 1.16.1 covers
 * that point — the real Minecraft check (tools/checker/SpawnWorker.java)
 * decides afterwards (terrain, caves, validity).
 *   dungeon:   chunk (0, 0), UNDERGROUND_STRUCTURES (3), feature index 3:
 *              8 attempts x = nextInt(16), z = nextInt(16), y = nextInt(256),
 *              then MonsterRoomFeature draws its half sizes (2 × nextInt(2))
 *              and stops when the place is not valid (earlier attempts are
 *              assumed invalid). Room interior y..y+3, |dx|,|dz| <= 2 always.
 *              Checked in Minecraft 1.16.1 (seed 139: 5th attempt, (11,22,10)).
 *   lava lake: chunks (-1..0, -1..0), LAKES (1), feature index 1:
 *              LavaLakeDecorator (nextInt(8) == 0, x, z, y = nextInt(nextInt
 *              (248) + 8), y >= 63 → nextInt(10) == 0) then LakeFeature's
 *              shape (4-7 ellipsoids in 16×8×16 from y - 4, lava below its
 *              layer 4). Checked in Minecraft 1.16.1 (seeds 9 and 20: 101/101
 *              and 91/91 predicted lava blocks are lava).
 * The lake doubles must match Java bit for bit: no FMA contraction here. */
static uint64_t sf_pop_seed(uint64_t ws, int32_t bx, int32_t bz)
{
    uint64_t r;
    setSeed(&r, ws);
    uint64_t a = nextLong(&r) | 1, b = nextLong(&r) | 1;
    return ((uint64_t)(int64_t)bx * a + (uint64_t)(int64_t)bz * b) ^ ws;
}

__attribute__((unused)) static int sf_dungeon_hit(uint64_t ws)
{
    uint64_t r;
    setSeed(&r, sf_pop_seed(ws, 0, 0) + 3 + 10000 * 3);
    for (int i = 0; i < 8; i++) {
        int x = nextInt(&r, 16), z = nextInt(&r, 16), y = nextInt(&r, 256);
        nextInt(&r, 2); nextInt(&r, 2);
        if (abs(x - 8) <= 2 && abs(z - 8) <= 2 && y >= 62 && y <= 66) return 1;
    }
    return 0;
}

__attribute__((optimize("fp-contract=off")))
__attribute__((unused)) static int sf_lava_lake_hit(uint64_t ws)
{
    for (int cz = -1; cz <= 0; cz++)
    for (int cx = -1; cx <= 0; cx++) {
        uint64_t r;
        setSeed(&r, sf_pop_seed(ws, cx * 16, cz * 16) + 1 + 10000 * 1);
        if (nextInt(&r, 8) != 0) continue;
        int x = nextInt(&r, 16) + cx * 16, z = nextInt(&r, 16) + cz * 16;
        int y = nextInt(&r, nextInt(&r, 248) + 8);
        if (!(y < 63 || nextInt(&r, 10) == 0)) continue;
        /* lava layers y-3..y-1 must reach 65 or 66, (8, 8) inside the box */
        int lx = 8 - x, lz = 8 - z;
        if (lx < 1 || lx > 14 || lz < 1 || lz > 14 || y < 66 || y > 69) continue;
        int n = nextInt(&r, 4) + 4, hit = 0;
        for (int i = 0; i < n; i++) {
            double d = nextDouble(&r) * 6.0 + 3.0, e = nextDouble(&r) * 4.0 + 2.0;
            double f = nextDouble(&r) * 6.0 + 3.0;
            double g = nextDouble(&r) * (16.0 - d - 2.0) + 1.0 + d / 2.0;
            double h = nextDouble(&r) * (8.0 - e - 4.0) + 2.0 + e / 2.0;
            double k = nextDouble(&r) * (16.0 - f - 2.0) + 1.0 + f / 2.0;
            for (int py = 65; py <= 66 && !hit; py++) {
                int c = py - (y - 4);              /* the shape's layer */
                if (c < 1 || c > 3) continue;      /* lava below layer 4 */
                double u = (lx - g) / (d / 2.0), v = (c - h) / (e / 2.0), w = (lz - k) / (f / 2.0);
                double q = u * u + v * v;
                q = q + w * w;
                if (q < 1.0) hit = 1;
            }
        }
        if (hit) return 1;
    }
    return 0;
}

/* ── (10/10) 1.16 dungeons and lava lakes, anywhere ────────────────────────
 * Same RNG as above (checked in Minecraft 1.16.1), per chunk:
 *   dungeon:   the 8 attempts of the chunk (x, y, z = the spawner, half sizes
 *              2..3 drawn before the validity test). Each attempt only becomes
 *              a dungeon next to a cave (1..5 openings, solid floor / ceiling):
 *              these are the places the game TRIES; a valid earlier attempt
 *              would shift the later ones (it draws much more).
 *   lava lake: at most one per chunk. Feature index 0 in deserts (no water
 *              lake there), 1 elsewhere — checked in Minecraft on desert,
 *              ocean, badlands and plains chunks. 48 bits alone: both indices
 *              (a superset); with the biome of the chunk (the 1:4 cell
 *              (cx*4+2, cz*4+2), as ChunkGenerator.generateFeatures): exact.
 *              Box x..x+15, z..z+15, y-4..y+3; lava in layers 1..3 → y-3..y-1.
 *              Decorator y >= 63 (1 in 10): a SURFACE lake, it drops to the
 *              ground first (terrain): its Y is unknown here.
 * SsaFeat.y = spawner / top lava layer; lake x, z = centre of its box. */
typedef struct {
    int32_t x, y, z;
    int32_t kind;          /* 0 dungeon, 1 lava lake */
    int32_t sx, sz;        /* dungeon half sizes (interior) / lake box 16 */
    int32_t flags;         /* dungeon: attempt index; lake: 1 surface, 2 desert index */
    int32_t ox, oy, oz;    /* lake: box origin (decorator x, y - 4, z) */
} SsaFeat;

static int f116_is_desert(int b) { return b == desert || b == desert_hills || b == desert_lakes; }

/* lake of chunk (cx, cz) with feature index idx: 1 + fills f (and leaves r
 * positioned for the shape), 0 if none */
static int f116_lake_at(uint64_t ws, int32_t cx, int32_t cz, int idx, SsaFeat *f, uint64_t *rng)
{
    uint64_t r;
    setSeed(&r, sf_pop_seed(ws, cx * 16, cz * 16) + idx + 10000 * 1);
    if (nextInt(&r, 8) != 0) return 0;
    int x = nextInt(&r, 16) + cx * 16, z = nextInt(&r, 16) + cz * 16;
    int y = nextInt(&r, nextInt(&r, 248) + 8);
    if (!(y < 63 || nextInt(&r, 10) == 0)) return 0;
    if (y <= 4) return 0;
    f->kind = 1; f->x = x + 8; f->z = z + 8; f->y = y - 1;
    f->sx = f->sz = 16; f->flags = (y >= 63 ? 1 : 0) | (idx == 0 ? 2 : 0);
    f->ox = x; f->oy = y - 4; f->oz = z;
    if (rng) *rng = r;
    return 1;
}

/* the 16×16×8 shape of a lake (LakeFeature 1.16.1), from the positioned rng */
__attribute__((optimize("fp-contract=off")))
static void f116_lake_shape(uint64_t r, uint8_t *s /* [2048] */)
{
    memset(s, 0, 2048);
    int n = nextInt(&r, 4) + 4;
    for (int i = 0; i < n; i++) {
        double d = nextDouble(&r) * 6.0 + 3.0, e = nextDouble(&r) * 4.0 + 2.0;
        double f = nextDouble(&r) * 6.0 + 3.0;
        double g = nextDouble(&r) * (16.0 - d - 2.0) + 1.0 + d / 2.0;
        double h = nextDouble(&r) * (8.0 - e - 4.0) + 2.0 + e / 2.0;
        double k = nextDouble(&r) * (16.0 - f - 2.0) + 1.0 + f / 2.0;
        for (int a = 1; a < 15; a++) for (int b = 1; b < 15; b++) for (int c = 1; c < 7; c++) {
            double u = (a - g) / (d / 2.0), v = (c - h) / (e / 2.0), w = (b - k) / (f / 2.0);
            double q = u * u + v * v;
            q = q + w * w;
            if (q < 1.0) s[(a * 16 + b) * 8 + c] = 1;
        }
    }
}

/* features of chunk (cx, cz): g = NULL → 48 bits only (lakes: both indices,
 * a superset), else the chunk's biome picks the lake index (exact) */
static int f116_chunk(uint64_t ws, int kind, int32_t cx, int32_t cz, const Generator *g, SsaFeat *out)
{
    int n = 0;
    if (kind == 0) {
        /* (10/10) feature index of monster_room in UNDERGROUND_STRUCTURES, read
         * in the 1.16.1 biome registry: 2 structures (mineshaft, buried
         * treasure) + the fossil before it in desert (2) and swamp (6) only */
        int i0 = 2, i1 = 3;
        if (g) {
            int b = t116_biome4(g, cx * 4 + 2, cz * 4 + 2);
            i0 = i1 = (b == desert || b == swamp) ? 3 : 2;
        }
        for (int idx = i0; idx <= i1; idx++) {
            uint64_t r;
            setSeed(&r, sf_pop_seed(ws, cx * 16, cz * 16) + idx + 10000 * 3);
            for (int i = 0; i < 8; i++) {
                int x = nextInt(&r, 16), z = nextInt(&r, 16), y = nextInt(&r, 256);
                int j = nextInt(&r, 2) + 2, k = nextInt(&r, 2) + 2;
                SsaFeat *f = &out[n++];
                f->kind = 0; f->x = cx * 16 + x; f->y = y; f->z = cz * 16 + z;
                f->sx = j; f->sz = k; f->flags = i | (idx == 3 ? 8 : 0);
                f->ox = f->x; f->oy = y; f->oz = f->z;
            }
        }
        return n;
    }
    if (g) {
        int b = t116_biome4(g, cx * 4 + 2, cz * 4 + 2);
        if (f116_lake_at(ws, cx, cz, f116_is_desert(b) ? 0 : 1, &out[n], NULL)) n++;
        return n;
    }
    for (int idx = 0; idx < 2; idx++)
        if (f116_lake_at(ws, cx, cz, idx, &out[n], NULL)) n++;
    return n;
}

static inline int f116_version_ok(int mc) { return mc == MC_1_16_1 || mc == MC_1_16_5; }

/* (10/10) approximate terrain height (cubiomes mapApproxHeight, 1:4 cell):
 * on 1.16 within a few blocks of the real ground (ocean: its floor). A
 * dungeon needs a solid floor and ceiling: an attempt more than F116_ABOVE
 * blocks above that ground is in the air / water — dropped when the
 * condition asks for "below the ground" (variant_filter 5 on a dungeon). */
#define F116_ABOVE 10
typedef struct { const Generator *g; const SurfaceNoise *sn; } F116Ground;

static int f116_below_ground(const F116Ground *gr, const SsaFeat *f)
{
    if (!gr || !gr->g || !gr->sn) return 1;              /* unknown: kept (superset) */
    float y;
    if (mapApproxHeight(&y, NULL, gr->g, gr->sn, f->x >> 2, f->z >> 2, 1, 1)) return 1;
    return f->y <= (int)y + F116_ABOVE;
}

/* does a feature pass the Y range / lake kind of condition c? */
static int f116_keep(const SsaCond *c, const SsaFeat *f)
{
    if (f->kind == 1) {
        int surf = f->flags & 1;
        if (c->variant_filter == VARIANT_UNDERGROUND && surf) return 0;
        if (c->variant_filter == VARIANT_SURFACE && !surf) return 0;
        if (surf) return c->height_ymin <= -1e8f && c->height_ymax >= 1e8f;   /* Y unknown */
    } else if (f->y < 1 || f->y > 251) {
        return 0;                  /* floor (y - 1) or ceiling (y + 4) outside the world */
    }
    return f->y >= c->height_ymin && f->y <= c->height_ymax;
}

/* ── (10/10 bis) the EXACT 1.16 features: terrain116.c rebuilds the terrain
 * (noise, surface, carvers — checked block for block against Minecraft 1.16.1)
 * and populates the chunk up to its dungeons: water lake, lava lake,
 * mineshafts (mineshaft116.c), then the 8 dungeon attempts in order. Only what
 * really generates comes out: dungeons that exist, lava lakes with their real
 * (dropped) Y. Per thread: one T116 + a cache of built chunks. */
static __thread T116 *F116X_T = NULL;
static __thread T116Cache *F116X_C = NULL;

static const T116 *f116x_ctx(int mc, uint64_t seed, T116Cache **cache)
{
    if (!F116X_T) {
        F116X_T = (T116 *)malloc(sizeof(T116));
        F116X_C = t116_cache_new(160);
        if (!F116X_T || !F116X_C) return NULL;
        F116X_T->seed = ~seed; F116X_T->mc = -1;
    }
    if (F116X_T->seed != seed || F116X_T->mc != mc) t116_init(F116X_T, mc, seed);
    *cache = F116X_C;
    return F116X_T;
}

/* (26/10) The blocks of chunk (cx, cz) of a 1.16 world as the STRONGHOLDS step
 * finds them: terrain, surface, carvers, then the chunk's lakes, mineshafts and
 * dungeons (t116_populate_ex). out[65536]: T116_* codes, [(y*16 + z)*16 + x].
 * The stronghold pieces' walls skip the air there (generateBox(..., true, ...)):
 * each skipped wall block is one random draw less before the chests.
 * Returns 1, or 0 (not 1.16 / failure). */
EXPORT int ssa_t116_blocks(int mc, uint64_t seed, int32_t cx, int32_t cz, uint8_t *out)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return 0;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return 0;
    T116Chunk *res = (T116Chunk *)malloc(sizeof(T116Chunk));
    if (!res) return 0;
    T116Feat fe[16];
    int n = t116_populate_ex(t, cache, cx, cz, fe, 16, res, 3);
    if (n >= 0) memcpy(out, res->b, 65536);
    free(res);
    return n >= 0;
}

/* ═══ (30/10) desert wells: does the attempt at (x, z) really place a well? ═══
 * DesertWellFeature: down to the first non-air block, which must be sand, and no
 * hole 2 deep under the 5 × 5 base (desert_well.py, checked on the servers).
 *   1.16 / 1.17: the chunk's biome getNoiseBiome(cx*4+2, cz*4+2) (desert, desert
 *     hills, desert lakes), the exact 1.16 terrain of the chunk populated up to its
 *     dungeons (ssa_t116_blocks, the neighbours alone for the 5 × 5 base);
 *   1.18+: the terrain library's carved chunks (cv_chunk, registered by
 *     ssa_set_terrain_fns): water on top = no well, the biome at the spot at that
 *     height (scale 1) = desert, the 5 × 5 base checked block by block.
 *     Without the terrain library: desert at 1:4, y 64 (an estimate). */
typedef void *(*cv_alloc_fn)(void);
typedef int (*cv_init_fn)(void *, int, uint64_t);
typedef int (*cv_top_fn)(void *, int, int);
typedef int (*cv_chunk_fn)(void *, int, int, const int *, int, uint8_t *, int);
static cv_alloc_fn TF_ALLOC = NULL;
static cv_init_fn  TF_INIT = NULL;
/* (09/12) Large Biomes: the climate's _large noises shape the terrain. The world type of a terrain call: the
   thread's (set where an SsaEnv starts, or by the Python callers; -1: none) else SSA's setting (process) */
typedef int (*cv_init_large_fn)(void *, int, uint64_t, int);
static cv_init_large_fn TF_INIT_L = NULL;
static int TF_LARGE_G = 0;
static __thread int TF_LARGE_T = -1;
EXPORT void ssa_set_terrain_init_large(void *f) { TF_INIT_L = (cv_init_large_fn)f; }
EXPORT void ssa_tf_set_large(int on) { TF_LARGE_G = on != 0; }
EXPORT void ssa_tf_set_large_thread(int on) { TF_LARGE_T = on < 0 ? -1 : on != 0; }
static inline int tf_large(void) { return TF_LARGE_T >= 0 ? TF_LARGE_T : TF_LARGE_G; }
static cv_top_fn   TF_SURF = NULL, TF_SOLID = NULL;
static cv_chunk_fn TF_CHUNK = NULL;
typedef int (*cv_both_fn)(void *, int, int, uint8_t *, uint8_t *);
static cv_both_fn TF_BOTH = NULL;               /* (08/12) a chunk before and after the carvers (ravines) */
EXPORT void ssa_set_terrain_both(void *both) { TF_BOTH = (cv_both_fn)both; }
typedef int (*cv_bands_fn)(void *, int, int, const int *, int, uint8_t *, int, uint64_t);
static cv_bands_fn TF_BANDS = NULL;             /* (09/12) the 8-block layers asked only (ravines) */
EXPORT void ssa_set_terrain_bands(void *bands) { TF_BANDS = (cv_bands_fn)bands; }

EXPORT void ssa_set_terrain_fns(void *alloc, void *init, void *surf, void *solid, void *chunk)
{
    TF_ALLOC = (cv_alloc_fn)alloc; TF_INIT = (cv_init_fn)init;
    TF_SURF = (cv_top_fn)surf; TF_SOLID = (cv_top_fn)solid;
    TF_CHUNK = (cv_chunk_fn)chunk;
}

/* 1.18+ chunks of the terrain library (codes 0 solid, 1 air, 2 water, 3 lava;
   [((y + 64) * 16 + z) * 16 + x]), a few per thread */
static __thread struct { int ok, mc, cx, cz, large; uint64_t seed; uint8_t *b; } TF_C[6];
static __thread int TF_NEXT;

static const uint8_t *tf_chunk(void *ctx, int mc, uint64_t seed, int cx, int cz)
{
    for (int i = 0; i < 6; i++)
        if (TF_C[i].ok && TF_C[i].mc == mc && TF_C[i].seed == seed && TF_C[i].large == tf_large() &&
            TF_C[i].cx == cx && TF_C[i].cz == cz) return TF_C[i].b;
    int k = TF_NEXT++ % 6;
    if (!TF_C[k].b && !(TF_C[k].b = (uint8_t *)malloc(384 * 256))) return NULL;
    TF_C[k].ok = 0;
    int dummy = 0;
    if (TF_CHUNK(ctx, cx, cz, &dummy, 0, TF_C[k].b, 0) < 0) return NULL;
    TF_C[k].ok = 1; TF_C[k].mc = mc; TF_C[k].seed = seed; TF_C[k].cx = cx; TF_C[k].cz = cz;
    TF_C[k].large = tf_large();
    return TF_C[k].b;
}

/* 0 air, 1 solid (a desert floor: sand), 2 fluid, -1 unknown */
static int tf_get(void *ctx, int mc, uint64_t seed, int x, int y, int z)
{
    if (y < -64 || y > 319) return 0;
    const uint8_t *c = tf_chunk(ctx, mc, seed, x >> 4, z >> 4);
    if (!c) return -1;
    int b = c[(((y + 64) << 4) | (z & 15)) << 4 | (x & 15)];
    return b == 1 ? 0 : b == 0 ? 1 : 2;
}

static __thread void *TF_CTX = NULL;
static __thread uint64_t TF_SEED;
static __thread int TF_MC = -1, TF_LG = 0;

static void *tf_ctx(int mc, uint64_t seed)
{
    if (!TF_ALLOC || !TF_INIT || !TF_SURF || !TF_SOLID || !TF_CHUNK) return NULL;
    if (!TF_CTX) { TF_CTX = TF_ALLOC(); if (!TF_CTX) return NULL; TF_MC = -1; }
    int lg = tf_large();
    if (lg && !TF_INIT_L) return NULL;          /* an older terrain library: no Large Biomes terrain */
    if (TF_MC != mc || TF_SEED != seed || TF_LG != lg) {
        if (!(TF_INIT_L ? TF_INIT_L(TF_CTX, mc, seed, lg) : TF_INIT(TF_CTX, mc, seed))) { TF_MC = -1; return NULL; }
        TF_MC = mc; TF_SEED = seed; TF_LG = lg;
    }
    return TF_CTX;
}

/* (12/11) The world spawn of 1.18+ as MinecraftServer.setInitialSpawn sets it
 * (checked on real 1.21.11 servers; spawn_exact.py is the same in Python): the chunk
 * of Climate.SpawnFinder's point (estimateSpawn, float search), then a spiral of
 * 11 × 11 chunks, in each the columns x by x, z by z; the first column whose top block
 * is solid — or water that freeze_top_layer turns to ice (a cold biome above it) —
 * wins, the spawn is just above it. Not modelled: trees / rocks on the column (same
 * X, Z, higher Y); a frozen ocean's warm patches (taken as frozen). Returns 0 when
 * the terrain library is missing (the caller keeps getSpawn). */
static int spawn_cold(int id)
{
    return id == snowy_tundra || id == ice_spikes || id == snowy_taiga || id == snowy_beach ||
           id == frozen_river || id == grove || id == snowy_slopes || id == jagged_peaks ||
           id == frozen_peaks || id == frozen_ocean;
}

static int spawn_exact_at(Generator *g, int mc, uint64_t seed, Pos s, int32_t *out);

/* SurfaceRuleData: a swamp / mangrove swamp floor at y 62 is water where the noise
   minecraft:surface_swamp (first octave -2, amplitude 1) is >= 0 */
static __thread struct { int ok; uint64_t seed; DoublePerlinNoise dpn; PerlinNoise oct[2]; } SWAMP_N;

static int swamp_water(uint64_t seed, int x, int z)
{
    if (!SWAMP_N.ok || SWAMP_N.seed != seed) {
        Xoroshiro xr, pxr;
        xSetSeed(&xr, seed);
        uint64_t lo = xNextLong(&xr), hi = xNextLong(&xr);
        static const double amp[] = {1.0};
        pxr.lo = lo ^ 0xc7afe50ddb0bafd7ULL;          /* md5 "minecraft:surface_swamp" */
        pxr.hi = hi ^ 0x13a4f289e298db6aULL;
        xDoublePerlinInit(&SWAMP_N.dpn, &pxr, SWAMP_N.oct, amp, -2, 1, -1);
        SWAMP_N.ok = 1; SWAMP_N.seed = seed;
    }
    return sampleDoublePerlin(&SWAMP_N.dpn, x, 0, z) >= 0.0;
}

EXPORT int ssa_spawn_exact(Generator *g, int mc, uint64_t seed, int32_t *out)
{
    if (mc < MC_1_18) return 0;
    return spawn_exact_at(g, mc, seed, estimateSpawn(g, NULL), out);
}

/* s: estimateSpawn's point (the search's chunk) */
static int spawn_exact_at(Generator *g, int mc, uint64_t seed, Pos s, int32_t *out)
{
    void *ctx = tf_ctx(mc, seed);
    if (!ctx) return 0;
    int cx0 = s.x >> 4, cz0 = s.z >> 4;
    int j = 0, k = 0, dj = 0, dk = -1;
    for (int i = 0; i < 121; i++) {
        if (j >= -5 && j <= 5 && k >= -5 && k <= 5) {
            int cx = cx0 + j, cz = cz0 + k;
            const uint8_t *c = tf_chunk(ctx, mc, seed, cx, cz);
            if (!c) return 0;
            for (int lx = 0; lx < 16; lx++)
                for (int lz = 0; lz < 16; lz++) {
                    int y;
                    for (y = 383; y >= 0; y--)
                        if (c[((y << 4) | lz) << 4 | lx] != 1) break;
                    if (y < 0) continue;
                    int v = c[((y << 4) | lz) << 4 | lx];
                    int x = cx * 16 + lx, z = cz * 16 + lz, wy = y - 64;
                    if (v == 0 && wy == 62) {
                        int b = getBiomeAt(g, 1, x, 62, z);
                        if ((b == swamp || b == mangrove_swamp) && swamp_water(seed, x, z)) v = 2;
                    }
                    if (v == 0 || (v == 2 && spawn_cold(getBiomeAt(g, 1, x, wy + 1, z)))) {
                        out[0] = x; out[1] = wy + 1; out[2] = z;
                        return 1;
                    }
                }
        }
        if (j == k || (j < 0 && j == -k) || (j > 0 && j == 1 - k)) {
            int t = dj; dj = -dk; dk = t;
        }
        j += dj; k += dk;
    }
    out[0] = cx0 * 16 + 8; out[1] = 64; out[2] = cz0 * 16 + 8;   /* getSpawnHeight */
    return 1;
}

/* (31/10) getFirstOccupiedHeight(WORLD_SURFACE_WG) of 1.18+ for jigsaw_engine.c:
 * the terrain library's cv_surface (INT32_MIN without it) */
EXPORT int ssa_tf_surface(int mc, uint64_t seed, int x, int z)
{
    void *ctx = tf_ctx(mc, seed);
    if (!ctx) return INT32_MIN;
    return TF_SURF(ctx, x, z);
}

EXPORT int ssa_tf_ready(void) { return TF_ALLOC && TF_INIT && TF_SURF && TF_SOLID && TF_CHUNK; }

#include "ravine.inc.c"

/* populated 1.16 / 1.17 chunks, a few per thread */
#define WELL_NC 6
static __thread struct { int ok, mc, cx, cz; uint64_t seed; uint8_t *b; } WELL_C[WELL_NC];
static __thread int WELL_NEXT;

static const uint8_t *well116_chunk(int mc, uint64_t seed, int cx, int cz)
{
    for (int i = 0; i < WELL_NC; i++)
        if (WELL_C[i].ok && WELL_C[i].mc == mc && WELL_C[i].seed == seed &&
            WELL_C[i].cx == cx && WELL_C[i].cz == cz) return WELL_C[i].b;
    int k = WELL_NEXT++ % WELL_NC;
    if (!WELL_C[k].b && !(WELL_C[k].b = (uint8_t *)malloc(65536))) return NULL;
    WELL_C[k].ok = 0;
    if (!ssa_t116_blocks(mc, seed, cx, cz, WELL_C[k].b)) return NULL;
    WELL_C[k].ok = 1; WELL_C[k].mc = mc; WELL_C[k].seed = seed; WELL_C[k].cx = cx; WELL_C[k].cz = cz;
    return WELL_C[k].b;
}

/* 0 air, 1 sand, 2 fluid, 3 other solid, -1 unknown */
static int well116_get(int mc, uint64_t seed, int x, int y, int z)
{
    if (y < 0 || y > 255) return 0;
    const uint8_t *c = well116_chunk(mc, seed, x >> 4, z >> 4);
    if (!c) return -1;
    int b = c[((y << 4) | (z & 15)) << 4 | (x & 15)];
    if (b == T116_AIR || b == T116_CAVE_AIR) return 0;
    if (b == T116_SAND) return 1;
    if (b == T116_WATER || b == T116_LAVA) return 2;
    return 3;
}

/* 1 a well (its sand Y in *py), 0 none */
static int well_exists(int mc, uint64_t seed, const Generator *g, int x, int z, int *py)
{
    if (mc <= MC_1_17) {
        int cx = x >> 4, cz = z >> 4;
        if (!f116_is_desert(getBiomeAt(g, 4, cx * 4 + 2, 0, cz * 4 + 2))) return 0;
        int y = 255, v = 0;
        while (y > 2) {
            v = well116_get(mc, seed, x, y, z);
            if (v < 0) return 1;                    /* cannot tell: kept */
            if (v != 0) break;
            y--;
        }
        if (v != 1) return 0;
        for (int i = -2; i <= 2; i++)
            for (int j = -2; j <= 2; j++)
                if (well116_get(mc, seed, x + i, y - 1, z + j) == 0 &&
                    well116_get(mc, seed, x + i, y - 2, z + j) == 0) return 0;
        if (py) *py = y;
        return 1;
    }
    /* 1.18+: no desert around (1:4, y 64) → nothing to look at */
    int any = 0;
    for (int a = -8; a <= 8 && !any; a += 8)
        for (int b = -8; b <= 8 && !any; b += 8)
            if (getBiomeAt(g, 4, (x + a) >> 2, 16, (z + b) >> 2) == desert) any = 1;
    if (!any) return 0;
    void *ctx = tf_ctx(mc, seed);
    if (!ctx) { if (py) *py = 64; return 1; }       /* no terrain library: the estimate */
    int y = 319, v = 0;                             /* the carved terrain (caves too) */
    while (y > -62) {
        v = tf_get(ctx, mc, seed, x, y, z);
        if (v < 0) return 1;
        if (v != 0) break;
        y--;
    }
    if (v != 1) return 0;                           /* water (or lava) on top */
    if (mc >= MC_26_3) {
        /* 26.3: a data-driven placed feature — the top block (heightmap - 1) is sand,
         * no air at all in the 5 × 2 × 5 under it (volume_match), biome there */
        if (getBiomeAt(g, 1, x, y, z) != desert) return 0;
        for (int i = -2; i <= 2; i++)
            for (int j = -2; j <= 2; j++)
                if (tf_get(ctx, mc, seed, x + i, y - 1, z + j) == 0 ||
                    tf_get(ctx, mc, seed, x + i, y - 2, z + j) == 0) return 0;
        if (py) *py = y;
        return 1;
    }
    if (getBiomeAt(g, 1, x, y + 1, z) != desert) return 0;
    for (int i = -2; i <= 2; i++)
        for (int j = -2; j <= 2; j++)
            if (tf_get(ctx, mc, seed, x + i, y - 1, z + j) == 0 &&
                tf_get(ctx, mc, seed, x + i, y - 2, z + j) == 0) return 0;
    if (py) *py = y;
    return 1;
}

EXPORT int ssa_desert_well_exists(int mc, uint64_t seed, int x, int z, int *py)
{
    Generator g;
    setupGenerator(&g, mc, 0);
    applySeed(&g, DIM_OVERWORLD, seed);
    return well_exists(mc, seed, &g, x, z, py);
}

/* (24/10) the same once the neighbours of `mask` (bit k = (dz+1)*3 + (dx+1))
 * were decorated first (their lakes / dungeons reach into the chunk) */
EXPORT void ssa_t116_spider_mode(int all) { ms116_spider_reset(all); }

EXPORT int ssa_t116_blocks_nb(int mc, uint64_t seed, int32_t cx, int32_t cz, int mask, uint8_t *out)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return 0;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return 0;
    T116Chunk *res = (T116Chunk *)malloc(sizeof(T116Chunk));
    if (!res) return 0;
    int n = t116_populate_nb(t, cache, cx, cz, mask, res);
    if (n >= 0) memcpy(out, res->b, 65536);
    free(res);
    return n >= 0;
}

/* (29/10) 1.18+: the chunks of [cx0, cx1] × [cz0, cz1] that pass the mineshaft
 * frequency test (setLargeFeatureSeed, nextDouble < (double)0.004f); the biome /
 * deep dark / mesa checks follow in mineshaft118.has_start. (cx, cz) each. */
EXPORT int ssa_mineshaft_candidates(uint64_t seed, int32_t cx0, int32_t cz0, int32_t cx1, int32_t cz1,
                                    int32_t *out, int max)
{
    uint64_t r;
    setSeed(&r, seed);
    uint64_t a = nextLong(&r), b = nextLong(&r);
    int n = 0;
    for (int32_t x = cx0; x <= cx1; x++)
        for (int32_t z = cz0; z <= cz1 && n < max; z++) {
            setSeed(&r, ((uint64_t)(int64_t)x * a) ^ ((uint64_t)(int64_t)z * b) ^ seed);
            if (nextDouble(&r) < 0.004000000189989805) { out[2 * n] = x; out[2 * n + 1] = z; n++; }
        }
    return n;
}

/* (29/10) 1.18+ normal mineshaft of chunk (cx, cz), no biome check: its pieces
 * (x0, y0, z0, x1, y1, z1, type) — mineshaft118.layout in C */
EXPORT int ssa_mineshaft118_pieces(int mc, uint64_t seed, int32_t cx, int32_t cz, int32_t *out, int max)
{
    Ms116Start s;
    if (!ms118_start_normal(seed, cx, cz, mc >= MC_1_19_2, &s)) return -1;
    int n = 0;
    for (int i = 0; i < s.n && n < max; i++, n++) {
        const Ms116Box *b = &s.p[i].bb;
        int32_t *o = out + 7 * n;
        o[0] = b->x0; o[1] = b->y0; o[2] = b->z0; o[3] = b->x1; o[4] = b->y1; o[5] = b->z1;
        o[6] = s.p[i].type;
    }
    ms116_start_free(&s);
    return n;
}

/* (29/10) mineshafts 1.16 / 1.17 for the map and the loot ─────────────────── */
/* the starts in chunks [cx0, cx1] × [cz0, cz1]: (cx, cz, type 1 normal / 2 mesa) */
EXPORT int ssa_t116_mineshaft_starts(int mc, uint64_t seed, int32_t cx0, int32_t cz0,
                                     int32_t cx1, int32_t cz1, int32_t *out, int max)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return -1;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return -1;
    int n = 0;
    for (int32_t x = cx0; x <= cx1; x++)
        for (int32_t z = cz0; z <= cz1 && n < max; z++) {
            int ty = ms116_has_start(t, x, z);
            if (ty) { out[3 * n] = x; out[3 * n + 1] = z; out[3 * n + 2] = ty; n++; }
        }
    return n;
}

/* the pieces of the start of chunk (cx, cz): (x0, y0, z0, x1, y1, z1, type) each */
EXPORT int ssa_t116_mineshaft_pieces(int mc, uint64_t seed, int32_t cx, int32_t cz,
                                     int32_t *out, int max)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return -1;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return -1;
    Ms116Start s;
    if (!ms116_start(t, cx, cz, &s)) return 0;
    int n = 0;
    for (int i = 0; i < s.n && n < max; i++, n++) {
        const Ms116Box *b = &s.p[i].bb;
        int32_t *o = out + 7 * n;
        o[0] = b->x0; o[1] = b->y0; o[2] = b->z0; o[3] = b->x1; o[4] = b->y1; o[5] = b->z1;
        o[6] = s.p[i].type;
    }
    ms116_start_free(&s);
    return n;
}

/* the chest minecarts chunk (cx, cz) places (its neighbours of `mask` decorated
 * first): (x, y, z, loot seed, start cx, start cz) each */
EXPORT int ssa_t116_mineshaft_chests(int mc, uint64_t seed, int32_t cx, int32_t cz, int mask,
                                     int64_t *out, int max)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return -1;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return -1;
    T116Chunk *res = (T116Chunk *)malloc(sizeof(T116Chunk));
    if (!res) return -1;
    ms116_capture(cx, cz, out, max);
    ms116_removed_mode((mask >> 16) & 1);       /* bit 16: the removed pieces skipped */
    int n = t116_populate_nb(t, cache, cx, cz, mask & 0xFFFF, res);
    ms116_removed_mode(0);
    int k = ms116_capture_end();
    free(res);
    return n >= 0 ? k : -1;
}

/* (30/10) the dungeons chunk (cx, cz) places (its neighbours of `mask` decorated
 * first, 1.16 / 1.17 exact terrain; 1.17: no geodes): 16 int64 each — spawner
 * X Y Z, half sizes, mob (0 skeleton, 1-2 zombie, 3 spider), chest count, then per
 * chest x y z and its LootTableSeed. */
EXPORT int ssa_t116_dungeons(int mc, uint64_t seed, int32_t cx, int32_t cz, int mask,
                             int64_t *out, int max)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return -1;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return -1;
    T116Chunk *res = (T116Chunk *)malloc(sizeof(T116Chunk));
    if (!res) return -1;
    t116_dungeon_capture(cx, cz, out, max);
    int n = t116_populate_nb(t, cache, cx, cz, mask & 0xFFFF, res);
    int k = t116_dungeon_capture_end();
    free(res);
    return n >= 0 ? k : -1;
}

/* (24/10) debug: the chunk after its carvers only */
EXPORT int ssa_t116_carved(int mc, uint64_t seed, int32_t cx, int32_t cz, uint8_t *out)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return 0;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return 0;
    T116Chunk *res = (T116Chunk *)malloc(sizeof(T116Chunk));
    if (!res) return 0;
    int n = t116_carved(t, cache, cx, cz, res);
    if (n >= 0) memcpy(out, res->b, 65536);
    free(res);
    return n >= 0;
}

/* (30/10) the NOISE-status chunk of 1.16 / 1.17 (stone, sea water, air: no surface,
 * no carvers) = ChunkGenerator.getBaseColumn / getBaseHeight, for the ruined
 * portals' findSuitableY. out[65536]: T116 codes, [(y*16 + z)*16 + x]. */
EXPORT int ssa_t116_noise_chunk(int mc, uint64_t seed, int32_t cx, int32_t cz, uint8_t *out)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1) || !out) return 0;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return 0;
    const T116Chunk *c = t116_cache_chunk(t, cache, cx, cz, 4);
    if (!c) return 0;
    memcpy(out, c->b, 65536);
    return 1;
}

/* (25/10) getFirstFreeHeight(x, z, WORLD_SURFACE_WG) of 1.16 / 1.17: the first
 * free block above the noise terrain (stone or sea water), as the jigsaw
 * structures read it. -1 on failure. */
EXPORT int ssa_t116_base_height(int mc, uint64_t seed, int32_t x, int32_t z)
{
    if (!(f116_version_ok(mc) || mc == MC_1_17_1)) return -1;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return -1;
    const T116Chunk *c = t116_cache_chunk(t, cache, x >> 4, z >> 4, 4);
    if (!c) return -1;
    for (int y = 255; y >= 0; --y) {
        int b = T116_AT(c, x & 15, y, z & 15);
        if (b != T116_AIR && b != T116_CAVE_AIR) return y + 1;
    }
    return 0;
}

/* a village / pillager outpost start within 6 chunks: its pieces may block a
 * lake (LakeFeature's village test) and its "beard" reshapes the terrain —
 * neither is modelled: the features there get flag 32 (uncertain). The
 * viability of the starts of the last regions is kept per thread. */
static __thread struct { uint64_t seed; int mc, st, rx, rz, ok; Pos p; } F116V[16];
static inline int floordiv32(int a, int b) { return a >= 0 ? a / b : -((-a + b - 1) / b); }

static int f116x_near_village(const T116 *t, int32_t cx, int32_t cz)
{
    static const int ST[2] = {Village, Outpost};
    for (int k = 0; k < 2; k++) {
        StructureConfig sc;
        if (!getStructureConfig(ST[k], t->mc, &sc)) continue;
        int rs = sc.regionSize;
        int rx0 = floordiv32(cx - 6, rs), rx1 = floordiv32(cx + 6, rs);
        int rz0 = floordiv32(cz - 6, rs), rz1 = floordiv32(cz + 6, rs);
        for (int rz = rz0; rz <= rz1; rz++)
            for (int rx = rx0; rx <= rx1; rx++) {
                int slot = ((rx * 7 + rz * 13 + k * 5) & 15), ok;
                Pos p;
                if (F116V[slot].seed == t->seed && F116V[slot].mc == t->mc && F116V[slot].st == ST[k] &&
                    F116V[slot].rx == rx && F116V[slot].rz == rz) {
                    ok = F116V[slot].ok; p = F116V[slot].p;
                } else {
                    ok = getStructurePos(ST[k], t->mc, t->seed, rx, rz, &p) &&
                         isViableStructurePos(ST[k], (Generator *)&t->g, p.x, p.z, 0);
                    F116V[slot].seed = t->seed; F116V[slot].mc = t->mc; F116V[slot].st = ST[k];
                    F116V[slot].rx = rx; F116V[slot].rz = rz; F116V[slot].ok = ok; F116V[slot].p = p;
                }
                if (ok && abs((p.x >> 4) - cx) <= 6 && abs((p.z >> 4) - cz) <= 6) return 1;
            }
    }
    return 0;
}

/* the real features of chunk (cx, cz) of one kind, as SsaFeat (dungeon: the
 * spawner; lava lake: y = its real top lava layer, flags as f116_lake_at) */
static int f116x_chunk(int mc, uint64_t seed, int kind, int32_t cx, int32_t cz, SsaFeat *out, int cap)
{
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, seed, &cache);
    if (!t) return 0;
    T116Feat fe[16];
    /* lava lakes only: the lakes step alone (no mineshafts / dungeons); the
       dungeons only where the pre-filter (exact superset, no terrain) says
       there can be one */
    int want = kind == 1 ? 1 : 3;
    if (kind != 1 && !t116_dungeons_maybe(t, cx, cz)) {
        if (kind == 0) return 0;
        SsaFeat lk[2];
        if (f116_chunk(seed, 1, cx, cz, &t->g, lk) == 0) return 0;   /* no lava lake either */
        want = 1;
    }
    int m = t116_populate_ex(t, cache, cx, cz, fe, 16, NULL, want);
    int n = 0, unc = -1;
    for (int i = 0; i < m && i < 16 && n < cap; i++) {
        const T116Feat *e = &fe[i];
        if (!e->ok) continue;
        if (unc < 0) unc = f116x_near_village(t, cx, cz) ? 32 : 0;
        SsaFeat *f = &out[n];
        if ((kind == 0 || kind == 2) && e->kind == 0) {
            f->kind = 0; f->x = e->x; f->y = e->y; f->z = e->z;
            f->sx = e->sx; f->sz = e->sz; f->flags = e->attempt | 16 | unc;      /* 16: exact, 32: uncertain */
            f->ox = e->x; f->oy = e->y; f->oz = e->z;
            n++;
        } else if ((kind == 1 || kind == 2) && e->kind == 1) {
            f->kind = 1; f->x = e->x + 8; f->z = e->z + 8; f->y = e->oy + 3;
            f->sx = f->sz = 16;
            f->flags = (e->y >= 63 ? 1 : 0) | (f116_is_desert(t116_biome4(&t->g, cx * 4 + 2, cz * 4 + 2)) ? 2 : 0) | 16 | unc;
            f->ox = e->ox; f->oy = e->oy; f->oz = e->oz;
            n++;
        }
    }
    return n;
}

/* f116_keep for exact features: lakes have their real Y (surface ones too) */
static int f116_keep_x(const SsaCond *c, const SsaFeat *f)
{
    if (f->kind == 1) {
        int surf = f->flags & 1;
        if (c->variant_filter == VARIANT_UNDERGROUND && surf) return 0;
        if (c->variant_filter == VARIANT_SURFACE && !surf) return 0;
    }
    return f->y >= c->height_ymin && f->y <= c->height_ymax;
}

/* all the kept features of condition c in the box / radius (x1..z2, rmax_sq
 * around at); g as f116_chunk; returns their number (all counted, at most
 * cap stored) */
/* xmc != 0 (a full seed, g given): only the features that really generate
 * (f116x_chunk), for the chunks where a 48-bit candidate passes the area */
static int f116_collect_x(uint64_t ws, const SsaCond *c, const Generator *g,
                        int32_t x1, int32_t z1, int32_t x2, int32_t z2,
                        int64_t rmax_sq, int32_t at_x, int32_t at_z,
                        SsaFeat *out, int cap, int stop_at, const F116Ground *gr, int xmc,
                        const SsaEnv *env)
{
    int kind = c->struct_type == 1 ? 1 : 0, n = 0;
    /* a lake's centre is 8..23 blocks from its chunk corner */
    int32_t cx1 = (kind ? x1 - 23 : x1) >> 4, cz1 = (kind ? z1 - 23 : z1) >> 4;
    int32_t cx2 = x2 >> 4, cz2 = z2 >> 4;
    SsaFeat buf[16];
    for (int32_t cz = cz1; cz <= cz2; cz++)
        for (int32_t cx = cx1; cx <= cx2; cx++) {
            int m = f116_chunk(ws, kind, cx, cz, g, buf);
            if (xmc && g && kind == 0) {
                /* (10/10) a dungeon that generates shifts the chunk's later
                 * attempts (it draws much more): only the FIRST dungeon of a
                 * chunk is at a 48-bit candidate, the next ones can be anywhere
                 * in it → the chunk is skipped only when it misses the area */
                int32_t bx = cx * 16, bz = cz * 16, hit;
                if (rmax_sq) {
                    int32_t nx = at_x < bx ? bx : at_x > bx + 15 ? bx + 15 : at_x;
                    int32_t nz = at_z < bz ? bz : at_z > bz + 15 ? bz + 15 : at_z;
                    int64_t dx = nx - at_x, dz = nz - at_z;
                    hit = dx*dx + dz*dz < rmax_sq;
                } else hit = !(bx + 15 < x1 || bx > x2 || bz + 15 < z1 || bz > z2);
                m = hit ? f116x_chunk(xmc, ws, kind, cx, cz, buf, 16) : 0;
            } else if (xmc && g && m > 0) {
                int any = 0;                    /* a candidate in the area? */
                for (int i = 0; i < m && !any; i++) {
                    const SsaFeat *f = &buf[i];
                    if (rmax_sq) {
                        int64_t dx = f->x - at_x, dz = f->z - at_z;
                        if (dx*dx + dz*dz >= rmax_sq) continue;
                    } else if (f->x < x1 || f->x > x2 || f->z < z1 || f->z > z2) continue;
                    if (kind == 0 && !f116_keep(c, f)) continue;    /* a dungeon keeps its Y */
                    any = 1;
                }
                m = any ? f116x_chunk(xmc, ws, kind, cx, cz, buf, 16) : 0;
            }
            for (int i = 0; i < m; i++) {
                const SsaFeat *f = &buf[i];
                if (rmax_sq) {
                    int64_t dx = f->x - at_x, dz = f->z - at_z;
                    if (dx*dx + dz*dz >= rmax_sq) continue;
                } else if (f->x < x1 || f->x > x2 || f->z < z1 || f->z > z2) continue;
                if (c->skip_ref && f116_is_ref(env, c, f->x, f->y, f->z, at_x, at_z)) continue;
                if (xmc && g) {
                    if (!f116_keep_x(c, f)) continue;
                    if (env && !dy_ok(env, c, f->y)) continue;     /* height link (10/10 ter) */
                } else {
                    if (!f116_keep(c, f)) continue;
                    if (kind == 0 && c->variant_filter == VARIANT_UNDERGROUND && !f116_below_ground(gr, f))
                        continue;
                }
                if (n < cap) out[n] = *f;
                n++;
                if (stop_at && n >= stop_at) return n;
            }
        }
    return n;
}

static int f116_collect(uint64_t ws, const SsaCond *c, const Generator *g,
                        int32_t x1, int32_t z1, int32_t x2, int32_t z2,
                        int64_t rmax_sq, int32_t at_x, int32_t at_z,
                        SsaFeat *out, int cap, int stop_at, const F116Ground *gr)
{
    return f116_collect_x(ws, c, g, x1, z1, x2, z2, rmax_sq, at_x, at_z, out, cap, stop_at, gr, 0, NULL);
}

/* map / explain: the features of a box (no filter but the version) */
EXPORT int ssa_features116(int mc, int64_t seed, int kind, int x1, int z1, int x2, int z2,
                           int exact_biome, SsaFeat *out, int cap)
{
    if (!f116_version_ok(mc)) return 0;
    Generator g;
    if (exact_biome) { setupGenerator(&g, mc, 0); applySeed(&g, DIM_OVERWORLD, (uint64_t)seed); }
    SsaCond c;
    memset(&c, 0, sizeof c);
    c.struct_type = kind; c.height_ymin = -1e9f; c.height_ymax = 1e9f;
    return f116_collect((uint64_t)seed, &c, exact_biome ? &g : NULL,
                        x1, z1, x2, z2, 0, 0, 0, out, cap, 0, NULL);
}

/* map / explain (10/10 bis): the features that REALLY generate in a box —
 * exact terrain + population (dungeons that exist, lava lakes with their real
 * Y). Chunks are processed in parallel (each thread its own terrain cache). */
EXPORT int ssa_features116x(int mc, int64_t seed, int kind, int x1, int z1, int x2, int z2,
                            SsaFeat *out, int cap, int nthreads)
{
    /* kind 0 dungeons, 1 lava lakes, 2 both; nthreads 1: on the calling thread
       only (the map runs one block per worker), 0: every core.
       (30/10) 1.17.1 too (the map's dungeons: 1.16 terrain + 1.17 carvers, no geodes) */
    if (!(f116_version_ok(mc) || mc == MC_1_17_1)) return 0;
    int32_t cx1 = (kind ? x1 - 23 : x1) >> 4, cz1 = (kind ? z1 - 23 : z1) >> 4;
    int32_t cx2 = x2 >> 4, cz2 = z2 >> 4;
    int64_t w = (int64_t)cx2 - cx1 + 1, h = (int64_t)cz2 - cz1 + 1;
    if (w <= 0 || h <= 0 || w * h > 1000000) return 0;
    int total = 0;
    /* 8×8-chunk tiles, one per task: a tile's 10×10 terrain chunks stay in
       the thread's cache (neighbours shared) */
    const int T = 8;
    int64_t tw = (w + T - 1) / T, th = (h + T - 1) / T;
    #pragma omp parallel for schedule(dynamic, 1) if(nthreads != 1)
    for (int64_t k = 0; k < tw * th; k++) {
        int32_t tx = (int32_t)(k % tw) * T, tz = (int32_t)(k / tw) * T;
        for (int32_t dz = 0; dz < T && tz + dz < h; dz++)
        for (int32_t dx = 0; dx < T && tx + dx < w; dx++) {
            int32_t cx = cx1 + tx + dx, cz = cz1 + tz + dz;
            SsaFeat buf[16];
            int m = f116x_chunk(mc, (uint64_t)seed, kind, cx, cz, buf, 16);
            for (int i = 0; i < m; i++) {
                const SsaFeat *f = &buf[i];
                if (f->x < x1 || f->x > x2 || f->z < z1 || f->z > z2) continue;   /* lakes: by their centre */
                int slot;
                #pragma omp atomic capture
                slot = total++;
                if (slot < cap) out[slot] = *f;
            }
        }
    }
    return total;
}

/* the blocks of a chunk after its population up to its dungeons (map /
 * debug): out[65536] T116_* codes, (y*16+z)*16+x */
EXPORT int ssa_chunk116(int mc, int64_t seed, int cx, int cz, uint8_t *out)
{
    if (!f116_version_ok(mc)) return 0;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, (uint64_t)seed, &cache);
    if (!t) return 0;
    static __thread T116Chunk *r = NULL;
    if (!r) r = (T116Chunk *)malloc(sizeof(T116Chunk));
    if (!r) return 0;
    T116Feat fe[16];
    if (t116_populate(t, cache, cx, cz, fe, 16, r) < 0) return 0;
    memcpy(out, r->b, 65536);
    return 1;
}

/* map: approximate ground Y (1:4 cells) at n points, 1.16 */
EXPORT int ssa_ground116(int mc, int64_t seed, const int32_t *xs, const int32_t *zs, int n, int32_t *out)
{
    if (!f116_version_ok(mc)) return 0;
    Generator g; SurfaceNoise sn;
    setupGenerator(&g, mc, 0); applySeed(&g, DIM_OVERWORLD, (uint64_t)seed);
    initSurfaceNoise(&sn, DIM_OVERWORLD, (uint64_t)seed);
    for (int i = 0; i < n; i++) {
        float y = 0;
        mapApproxHeight(&y, NULL, &g, &sn, xs[i] >> 2, zs[i] >> 2, 1, 1);
        out[i] = (int32_t)y;
    }
    return n;
}

/* map: the lava columns (16×16, bit = any lava layer) and the lava cells of
 * the lake whose box origin is (ox, oz) — idx from SsaFeat.flags & 2 */
EXPORT int ssa_lake116_shape(int64_t seed, int ox, int oz, int desert_idx, uint8_t *cells /* [2048] or NULL */,
                             uint8_t *cols /* [256] or NULL */)
{
    int32_t cx = ox >> 4, cz = oz >> 4;
    SsaFeat f; uint64_t r;
    if (!f116_lake_at((uint64_t)seed, cx, cz, desert_idx ? 0 : 1, &f, &r)) return 0;
    if (f.ox != ox || f.oz != oz) return 0;
    uint8_t s[2048];
    f116_lake_shape(r, s);
    int n = 0;
    if (cols) memset(cols, 0, 256);
    for (int a = 0; a < 16; a++) for (int b = 0; b < 16; b++) for (int c2 = 1; c2 < 4; c2++)
        if (s[(a * 16 + b) * 8 + c2]) { n++; if (cols) cols[a * 16 + b] = 1; }
    if (cells) memcpy(cells, s, 2048);
    return n;
}

EXPORT int ssa_sizeof_feat116(void) { return (int)sizeof(SsaFeat); }

/* the fallback point (8, 65..66, 8) in the lava of a lake — g as f116_chunk
 * (NULL: both indices, 48 bits; before 10/10 index 1 only, wrong in deserts) */
static int sf_lava_lake_hit2(uint64_t ws, const Generator *g)
{
    for (int cz = -1; cz <= 0; cz++)
    for (int cx = -1; cx <= 0; cx++)
    for (int idx = 0; idx < 2; idx++) {
        if (g) {
            int b = t116_biome4(g, cx * 4 + 2, cz * 4 + 2);
            if (idx != (f116_is_desert(b) ? 0 : 1)) continue;
        }
        SsaFeat f; uint64_t r;
        if (!f116_lake_at(ws, cx, cz, idx, &f, &r)) continue;
        int lx = 8 - f.ox, lz = 8 - f.oz;
        if (lx < 1 || lx > 14 || lz < 1 || lz > 14) continue;
        int c65 = 65 - f.oy, c66 = 66 - f.oy;
        if (!((c65 >= 1 && c65 <= 3) || (c66 >= 1 && c66 <= 3))) continue;
        uint8_t sh[2048];
        f116_lake_shape(r, sh);
        if ((c65 >= 1 && c65 <= 3 && sh[(lx * 16 + lz) * 8 + c65]) ||
            (c66 >= 1 && c66 <= 3 && sh[(lx * 16 + lz) * 8 + c66])) return 1;
    }
    return 0;
}
#define sf_lava_lake_hit48(ws) sf_lava_lake_hit2((ws), NULL)

/* the fallback point in a dungeon attempt of chunk (0, 0) — g as f116_chunk
 * (before 10/10: index 3 only, which is right in desert / swamp chunks only;
 * the badlands of the fallback seeds use index 2) */
static int sf_dungeon_hit2(uint64_t ws, const Generator *g)
{
    SsaFeat fb[16];
    int n = f116_chunk(ws, 0, 0, 0, g, fb);
    for (int i = 0; i < n; i++)
        if (abs(fb[i].x - 8) <= 2 && abs(fb[i].z - 8) <= 2 && fb[i].y >= 62 && fb[i].y <= 66) return 1;
    return 0;
}

/* (10/10 bis) the same with the exact terrain: a dungeon that really generates
 * (its spawner as sf_dungeon_hit2 asks), a lava lake that really generates and
 * has lava at (8, 65 or 66, 8) after its drop. */
static int sf_dungeon_hitx(int mc, uint64_t ws)
{
    SsaFeat fb[16];
    int n = f116x_chunk(mc, ws, 0, 0, 0, fb, 16);
    for (int i = 0; i < n; i++)
        if (abs(fb[i].x - 8) <= 2 && abs(fb[i].z - 8) <= 2 && fb[i].y >= 62 && fb[i].y <= 66) return 1;
    return 0;
}

static int sf_lava_lake_hitx(int mc, uint64_t ws)
{
    for (int cz = -1; cz <= 0; cz++)
        for (int cx = -1; cx <= 0; cx++) {
            SsaFeat fb[4];
            int n = f116x_chunk(mc, ws, 1, cx, cz, fb, 4);
            for (int i = 0; i < n; i++) {
                const SsaFeat *f = &fb[i];
                int lx = 8 - f->ox, lz = 8 - f->oz;
                if (lx < 1 || lx > 14 || lz < 1 || lz > 14) continue;
                uint8_t sh[2048];
                if (ssa_lake116_shape((int64_t)ws, f->ox, f->oz, (f->flags & 2) ? 1 : 0, sh, NULL) <= 0) continue;
                for (int py = 65; py <= 66; py++) {
                    int c2 = py - f->oy;
                    if (c2 >= 1 && c2 <= 3 && sh[(lx * 16 + lz) * 8 + c2]) return 1;
                }
            }
        }
    return 0;
}

/* (10/10 bis) Exact Y map, 1.16: the highest solid block (water / lava are
 * not solid: the sea floor) of each sample, caves = with the carvers (status
 * 7) or without (status 5). out[j*w + i] at (x0 + i*step, z0 + j*step). */
EXPORT int ssa_surface116(int mc, int64_t seed, int x0, int z0, int w, int h, int step, int caves, int32_t *out)
{
    if (!f116_version_ok(mc) || w <= 0 || h <= 0) return 0;
    T116Cache *cache;
    const T116 *t = f116x_ctx(mc, (uint64_t)seed, &cache);
    if (!t) return 0;
    int st = caves ? 7 : 5;
    for (int j = 0; j < h; j++)
        for (int i = 0; i < w; i++) {
            int x = x0 + i * step, z = z0 + j * step;
            const T116Chunk *c = t116_cache_chunk(t, cache, x >> 4, z >> 4, st);
            out[j * w + i] = c ? t116_top_solid(c, x, z) : 0;
        }
    return w * h;
}

static inline int is_slime_chunk(uint64_t seed, int32_t cx, int32_t cz) {
    /* cubiomes' own isSlimeChunk. The local copy computed
     * (int32)(cz*cz) * 0x4307a7 in 32 bits (int32 × uint32) instead of 64:
     * every slime chunk beyond |z| ≈ 31 chunks (~500 blocks) was wrong. */
    return isSlimeChunk(seed, cx, cz);
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Callbacks for getParaRange (climate)
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct { double vmin,vmax; int xmin,zmin,xmax,zmax; } TrackMM;
static int f_track_mm(void *d, int x, int z, double p) {
    TrackMM *t = (TrackMM*)d;
    if (p < t->vmin) { t->vmin=p; t->xmin=x; t->zmin=z; }
    if (p > t->vmax) { t->vmax=p; t->xmax=x; t->zmax=z; }
    return 0;
}
/* Variante avec early-exit : connaît les bornes de la condition et s'arrête
 * dès qu'une violation rend l'échec CERTAIN. Pour une condition "max <= hi",
 * un point > hi condamne la zone → stop immédiat (au lieu de balayer 1M de
 * points). C'est exact : on n'a pas besoin du min/max précis pour rejeter.
 * fail_lo / fail_hi sont les seuils dont le franchissement garantit l'échec
 * (mis à ±INFINITY quand le mode ne teste pas ce côté). */
typedef struct {
    double vmin, vmax; int xmin, zmin, xmax, zmax;
    double fail_below, fail_above;  /* p < fail_below OU p > fail_above ⇒ échec certain */
    int failed;
} TrackMMEarly;
static int f_track_mm_early(void *d, int x, int z, double p) {
    TrackMMEarly *t = (TrackMMEarly*)d;
    if (p < t->vmin) { t->vmin=p; t->xmin=x; t->zmin=z; }
    if (p > t->vmax) { t->vmax=p; t->xmax=x; t->zmax=z; }
    if (p < t->fail_below || p > t->fail_above) { t->failed = 1; return 1; }
    return 0;
}
typedef struct { double lo,hi; } Confine;
static int f_confine(void *d, int x, int z, double p) {
    (void)x;(void)z;
    Confine *c=(Confine*)d; return (p<c->lo||p>c->hi)?1:0;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * p92 — fast exact biome sampling for the 1.18+ overworld
 *
 * ssa_biome_at() = getBiomeAt(g, scale, x, y, z) (same coordinates and
 * sampling flags as genBiomeNoiseScaled for a 1×1 range) without its
 * malloc/free, and, given candidates, sampleBiomeNoisePruned(): the climate
 * parameters are computed cheapest first and the cell is dropped (-2) as soon
 * as they prove none of the candidate biomes can be there — exact bounds taken
 * from the climate tree itself (see getBiomeLeafLimits), not the approximate
 * getBiomeParaLimits table. Result identical to getBiomeAt, validated on
 * millions of cells for every version (tests/biome_prune_check.c).
 * Requires g->bn to be the full biome noise (nptype == -1).
 * ═══════════════════════════════════════════════════════════════════════════ */
static inline int ssa_biome_at(const Generator *g, const BiomePrune *bp,
                               uint32_t alive, int scale, int x, int y, int z,
                               uint32_t xf)
{
    if (scale == 1) {
        int x4, y4, z4;
        voronoiAccess3D(g->sha, x, y, z, &x4, &y4, &z4);
        x = x4; y = y4; z = z4; scale = 4;
    }
    if (scale == 4)
        return bp ? sampleBiomeNoisePruned(&g->bn, x, y, z, NULL, xf, bp, alive)
                  : sampleBiomeNoise(&g->bn, NULL, x, y, z, NULL, 0);
    int s = scale / 4, mid = s / 2;
    uint64_t dat = 0;
    x = x * s + mid; z = z * s + mid;
    return bp ? sampleBiomeNoisePruned(&g->bn, x, y, z, &dat, SAMPLE_NO_SHIFT | xf, bp, alive)
              : sampleBiomeNoise(&g->bn, NULL, x, y, z, &dat, SAMPLE_NO_SHIFT);
}

/* the candidate biomes of a condition: every biome whose presence can change
 * the answer (bits of the 64-bit id masks, as in checkForBiomes) */
static void cache_setup_prune(CondCache *cache, int mc, uint64_t b, uint64_t m)
{
    int n = 0, ok = 1;
    for (int id = 0; id < 256 && ok; id++) {
        int bit = id < 128 ? (int)((b >> (id & 63)) & 1) * (id < 64)
                           : (int)((m >> ((id - 128) & 63)) & 1) * (id < 192);
        if (!bit) continue;
        if (n >= BPRUNE_MAX) { ok = 0; break; }
        cache->bp_id[n++] = id;
    }
    if (ok && n > 0 && mc >= MC_1_18 && setupBiomePrune(&cache->bp, mc, cache->bp_id, n))
        cache->bp_state = 1;
    else
        cache->bp_state = -1;
}

/* checkForBiomes() for the 1.18+ overworld, exact same decision: in
 * cubiomes the answer depends only on the set of biomes of the area (it scans
 * everything unless a required biome set is complete with no exclusion, or an
 * excluded biome is seen). Here: coarse-to-fine scan (positives stop early),
 * cells that cannot hold a still-useful biome are skipped after T/H/…, 1:1
 * cells share their 1:4 Voronoi source cell. Returns -1 when not applicable
 * (caller falls back to checkForBiomes). */
/* p93: the coarse-to-fine scan visits cells far apart → scattered Perlin
 * (same values, ~2× faster here than the switch gradient) */
#define FCB_XF SAMPLE_SSA_SCATTERED
/* q440: rmax_sq != 0 → only the cells of the disk of the radial area count:
 * corner (x*scale, z*scale) strictly within the radius of (at_x, at_z), plus
 * the cell holding the centre (rmax_sq == 0: the whole box, as before). */
static inline int cell_in_disk(int64_t X, int64_t Z, int scale,
                               int32_t at_x, int32_t at_z, int64_t rmax_sq)
{
    int64_t cx = at_x / scale, cz = at_z / scale;      /* floor division */
    if (cx * scale > at_x) cx--;
    if (cz * scale > at_z) cz--;
    if (X == cx && Z == cz) return 1;
    int64_t dx = X * scale - at_x, dz = Z * scale - at_z;
    return dx*dx + dz*dz < rmax_sq;
}

static int fast_check_biomes(SsaEnv *env, CondCache *cache, Range r, int dim,
                             int64_t rmax_sq, int32_t at_x, int32_t at_z)
{
    Generator *g = &env->g;
    const BiomeFilter *bf = &cache->bf;
    if (env->mc < MC_1_18 || dim != DIM_OVERWORLD || (bf->flags & BF_APPROX))
        return -1;
    if (r.scale != 1 && r.scale != 4 && r.scale != 16 && r.scale != 64 && r.scale != 256)
        return -1;
    if (g->dim != dim || g->seed != env->seed)
        applySeed(g, dim, env->seed);
    if (g->bn.nptype != -1)
        return -1;
    volatile int *stop = env->stop_flag;
    if (stop && *stop) return 0;

    const uint64_t breq = bf->biomeToFind, mreq = bf->biomeToFindM;
    const uint64_t bexc = bf->biomeToExcl, mexc = bf->biomeToExclM;
    const uint64_t bany = bf->biomeToPick, many = bf->biomeToPickM;
    if (!cache->bp_state)
        cache_setup_prune(cache, env->mc, breq | bexc | bany, mreq | mexc | many);
    const BiomePrune *bp = cache->bp_state > 0 ? &cache->bp : NULL;
    const int has_exc = (bexc | mexc) != 0;
    uint64_t b = 0, m = 0;
    uint32_t alive = 0;

#define FCB_DONE_NEG()  (((b & bexc) | (m & mexc)) != 0)
#define FCB_REQ_OK()    ((b & breq) == breq && (m & mreq) == mreq)
#define FCB_ANY_OK()    ((bany | many) == 0 || (b & bany) || (m & many))
#define FCB_ALIVE() do { alive = 0; if (bp) for (int q = 0; q < bp->n; q++) { \
        int id_ = cache->bp_id[q]; \
        uint64_t bb_ = id_ < 128 ? b : m, mk_ = 1ULL << (id_ & 63); \
        uint64_t ex_ = id_ < 128 ? bexc : mexc, rq_ = id_ < 128 ? breq : mreq, an_ = id_ < 128 ? bany : many; \
        if ((ex_ & mk_) || ((rq_ & mk_) && !(bb_ & mk_)) || ((an_ & mk_) && !FCB_ANY_OK())) \
            alive |= 1u << q; } } while (0)

    if (!has_exc && FCB_REQ_OK() && FCB_ANY_OK())
        return 1;                          /* nothing to look for */
    FCB_ALIVE();

    int *memo = NULL;
    Range s = r;
    if (r.scale == 1) {
        s = getVoronoiSrcRange(r);
        size_t ns = (size_t)s.sx * s.sz * (s.sy > 0 ? s.sy : 1);
        memo = (int*) malloc(ns * sizeof(int));
        if (!memo) return -1;
        memset(memo, 0xff, ns * sizeof(int));          /* -1 = not sampled */
    }
    int top = 1;
    while (top < 16 && top * 2 <= (r.sx > r.sz ? r.sx : r.sz)) top *= 2;
    int ret = -2, polls = 0;
    for (int st = top; st >= 1 && ret == -2; st >>= 1) {
        for (int j = 0; j < r.sz && ret == -2; j += st) {
            if (stop && (++polls & 63) == 0 && *stop) { ret = 0; break; }
            for (int i = 0; i < r.sx; i += st) {
                if (st < top && (i % (2*st)) == 0 && (j % (2*st)) == 0)
                    continue;                          /* seen at a coarser step */
                if (rmax_sq && !cell_in_disk((int64_t)r.x + i, (int64_t)r.z + j,
                                             r.scale, at_x, at_z, rmax_sq))
                    continue;                          /* q440: outside the disk */
                int id;
                if (memo) {
                    int x4, y4, z4;
                    voronoiAccess3D(g->sha, r.x + i, r.y, r.z + j, &x4, &y4, &z4);
                    int k = ((y4 - s.y) * s.sz + (z4 - s.z)) * s.sx + (x4 - s.x);
                    id = memo[k];
                    if (id == -1)
                        id = memo[k] = bp ? sampleBiomeNoisePruned(&g->bn, x4, y4, z4, NULL, FCB_XF, bp, alive)
                                          : sampleBiomeNoise(&g->bn, NULL, x4, y4, z4, NULL, 0);
                } else {
                    id = ssa_biome_at(g, bp, alive, r.scale, r.x + i, r.y, r.z + j, FCB_XF);
                }
                if (id < 0) continue;
                uint64_t ob = b, om = m;
                if (id < 128) b |= 1ULL << id; else m |= 1ULL << (id - 128);
                if (b == ob && m == om) continue;
                if (FCB_DONE_NEG()) { ret = 0; break; }
                if (!has_exc && FCB_REQ_OK() && FCB_ANY_OK()) { ret = 1; break; }
                FCB_ALIVE();
            }
        }
    }
    free(memo);
    if (ret == -2)
        ret = (!FCB_DONE_NEG() && FCB_REQ_OK() && FCB_ANY_OK()) ? 1 : 0;
    if (stop && *stop) ret = 0;
#undef FCB_DONE_NEG
#undef FCB_REQ_OK
#undef FCB_ANY_OK
#undef FCB_ALIVE
    return ret;
}

/* q440: checkForBiomes restricted to the disk of a radial area (any version /
 * dimension): the filter (required / excluded / match-any) on the disk cells only.
 * (q447) Early exit like checkForBiomes (before: every cell of the box was
 * generated — Nether / End disks were 100× slower than their square):
 *  - noise dimensions (1.18+, Nether, End): cell by cell, coarse grid first
 *    (one cell in 16, 8 … as fast_check_biomes), stop as soon as the answer
 *    is known (a required set found without exclusions, an excluded biome);
 *  - layered overworld (≤ 1.17), nothing excluded: the box fails ⇒ the disk
 *    fails, the square inscribed in the disk passes ⇒ the disk passes (both
 *    checkForBiomes, with its layer pruning); else the box generated at once
 *    (layers make whole areas). */
static int disk_check_biomes(Generator *g, Range r, int dim, uint64_t seed,
                             const BiomeFilter *bf, int64_t rmax_sq,
                             int32_t at_x, int32_t at_z, volatile int *stop)
{
    if (stop && *stop) return 0;
    if (g->dim != dim || g->seed != seed)
        applySeed(g, dim, seed);
    const uint64_t breq = bf->biomeToFind, mreq = bf->biomeToFindM;
    const uint64_t bexc = bf->biomeToExcl, mexc = bf->biomeToExclM;
    const uint64_t bany = bf->biomeToPick, many = bf->biomeToPickM;
    const int has_exc = (bexc | mexc) != 0;
    uint64_t b = 0, m = 0;
#define DCB_NEG()  (((b & bexc) | (m & mexc)) != 0)
#define DCB_OK()   ((b & breq) == breq && (m & mreq) == mreq && \
                    ((bany | many) == 0 || (b & bany) || (m & many)))
    if (!has_exc && DCB_OK())
        return 1;                                   /* nothing to look for */
    int layered = (g->mc <= MC_1_17 && dim == DIM_OVERWORLD) || g->mc <= MC_B1_7;
    if (layered) {
        /* nothing excluded: the disk is inside its box, so the box failing
         * (checkForBiomes and its layer pruning, the old cost) fails it too */
        if (!has_exc && checkForBiomes(g, NULL, r, dim, seed, bf, (volatile char*)stop) <= 0)
            return 0;
        if (!has_exc) {                             /* the inscribed square */
            int64_t s = r.scale;
            double R = sqrt((double)(rmax_sq - 1));
            int64_t k = (int64_t)floor(R / sqrt(2.0) / s) - 1;
            if (k >= 1) {
                int64_t cx = (int64_t)floor((double)at_x / s), cz = (int64_t)floor((double)at_z / s);
                Range q = r;
                q.x = (int)(cx - k); q.z = (int)(cz - k); q.sx = q.sz = (int)(2 * k + 1);
                int inside = 1;                     /* every corner strictly in */
                for (int e = 0; e < 4 && inside; e++) {
                    int64_t X = (e & 1) ? q.x + q.sx : q.x, Z = (e & 2) ? q.z + q.sz : q.z;
                    int64_t dx = X * s - at_x, dz = Z * s - at_z;
                    inside = dx*dx + dz*dz < rmax_sq;
                }
                if (inside && checkForBiomes(g, NULL, q, dim, seed, bf, (volatile char*)stop) > 0)
                    return 1;
            }
        }
        int *ids = allocCache(g, r);
        if (!ids) return 0;
        if (genBiomes(g, ids, r)) { free(ids); return 0; }
        int ret = -2;
        for (int j = 0; j < r.sz && ret == -2; j++)
            for (int i = 0; i < r.sx; i++) {
                if (!cell_in_disk((int64_t)r.x + i, (int64_t)r.z + j, r.scale,
                                  at_x, at_z, rmax_sq))
                    continue;
                int id = ids[j * r.sx + i];
                if (id < 0) continue;
                if (id < 128) b |= 1ULL << id; else m |= 1ULL << (id - 128);
                if (DCB_NEG()) { ret = 0; break; }
                if (!has_exc && DCB_OK()) { ret = 1; break; }
            }
        free(ids);
        if (stop && *stop) return 0;
        if (ret != -2) return ret;
        return DCB_OK() ? 1 : 0;
    }
    Range one = r;
    one.sx = one.sz = 1; one.sy = 1;
    int *cache = allocCache(g, one);
    if (!cache) return 0;
    int top = 1;
    while (top < 16 && top * 2 <= (r.sx > r.sz ? r.sx : r.sz)) top *= 2;
    int ret = -2, polls = 0;
    for (int st = top; st >= 1 && ret == -2; st >>= 1) {
        for (int j = 0; j < r.sz && ret == -2; j += st) {
            if (stop && (++polls & 63) == 0 && *stop) { ret = 0; break; }
            for (int i = 0; i < r.sx; i += st) {
                if (st < top && (i % (2*st)) == 0 && (j % (2*st)) == 0)
                    continue;                       /* seen at a coarser step */
                if (!cell_in_disk((int64_t)r.x + i, (int64_t)r.z + j, r.scale,
                                  at_x, at_z, rmax_sq))
                    continue;
                one.x = r.x + i; one.z = r.z + j;
                if (genBiomes(g, cache, one)) continue;
                int id = cache[0];
                if (id < 0) continue;
                uint64_t ob = b, om = m;
                if (id < 128) b |= 1ULL << id; else m |= 1ULL << (id - 128);
                if (b == ob && m == om) continue;
                if (DCB_NEG()) { ret = 0; break; }
                if (!has_exc && DCB_OK()) { ret = 1; break; }
            }
        }
    }
    free(cache);
    if (stop && *stop) return 0;
    if (ret != -2) return ret;
    return (!DCB_NEG() && DCB_OK()) ? 1 : 0;
#undef DCB_NEG
#undef DCB_OK
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Monte Carlo biome sampler callback
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    const int32_t *incl; int n_incl;
    const int32_t *excl; int n_excl;
    int64_t xsum, zsum, n;
    int32_t at_x, at_z;
    int64_t rmax_sq;
    Pos *out; int *nout; int cap;   /* yield: accepted positions (nullable) */
    int fast;                       /* p92: ssa_biome_at (1.18+ overworld) */
    const BiomePrune *bp; uint32_t alive;
} MonteData;

static int monte_eval(Generator *g, int scale, int x, int y, int z, void *data) {
    MonteData *d = (MonteData*)data;
    /* IMPORTANT: when a sample falls outside the rmax disk, we MUST return -1
     * so that monteCarloBiomes() drops the sample from the statistics (matches
     * cubiomes-viewer's f_biome_sampler behavior). Returning 0 would count it
     * as a 'negative' sample and skew the coverage estimate, especially with
     * very low coverage thresholds (e.g. Cherry grove = 0.0001).
     */
    if (d->rmax_sq) {
        int64_t dx = (int64_t)(x*scale - d->at_x);
        int64_t dz = (int64_t)(z*scale - d->at_z);
        if (dx*dx + dz*dz >= d->rmax_sq) return -1;
    }
    /* Use y from the range as cubiomes-viewer does (was hardcoded 320 before
     * which is above the world ceiling and gave garbage biome IDs). */
    int id;
    if (d->fast) {
        id = ssa_biome_at(g, d->bp, d->alive, scale, x, y, z, SAMPLE_SSA_SCATTERED);
        if (id == -2) return 0;            /* neither included nor excluded */
    } else {
        id = getBiomeAt(g, scale, x, y, z);
    }
    for (int i = 0; i < d->n_excl; i++) if (d->excl[i] == id) return 0;
    for (int i = 0; i < d->n_incl; i++) {
        if (d->incl[i] == id) {
            d->xsum += (int64_t)x * scale;
            d->zsum += (int64_t)z * scale;
            if (d->out && *d->nout < d->cap) {
                d->out[*d->nout].x = x * scale; d->out[*d->nout].z = z * scale; (*d->nout)++;
            }
            d->n++;
            return 1;
        }
    }
    return 0;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Monte Carlo NOISE sampler — réplique exacte de f_noise_sampler de
 * cubiomes-viewer (search.cpp). Échantillonne un paramètre climatique (Perlin)
 * et teste vmin < v*10000 < vmax, avec inversion optionnelle. monteCarloBiomes
 * exige ensuite qu'une fraction `coverage` des points satisfasse (confiance
 * `confidence`). C'est la VRAIE sémantique de F_NOISE_SAMPLE — bien plus
 * sélective que le simple "∃ un point" que SSA utilisait avant.
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    const DoublePerlinNoise *dp;   /* climate noise for (seed, para, nmax) */
    int      para;          /* NP_* climat */
    double   vmin, vmax;    /* bornes en unités x10000 */
    int      invert;
    int64_t  xsum, zsum; int n;
    int32_t  at_x, at_z;
    int64_t  rmax_sq;
    Pos *out; int *nout; int cap;   /* yield: accepted positions (nullable) */
} MonteNoiseData;

static int monte_noise_eval(Generator *g, int scale, int x, int y, int z, void *data) {
    (void)y;
    MonteNoiseData *d = (MonteNoiseData*)data;
    if (d->rmax_sq) {
        int64_t dx = (int64_t)(x*scale - d->at_x);
        int64_t dz = (int64_t)(z*scale - d->at_z);
        if (dx*dx + dz*dz >= d->rmax_sq) return -1;  /* hors disque → ignoré */
    }
    (void)g;
    /* p93: scattered samples → table-gradient Perlin (same value, ~4× faster) */
    double v = sampleDoublePerlinScattered(d->dp, x, 0, z) * 10000.0;
    int ok = (v > d->vmin && v < d->vmax);
    if (d->invert) ok = !ok;
    if (ok) {
        d->xsum += (int64_t)x * scale;
        d->zsum += (int64_t)z * scale;
        if (d->out && *d->nout < d->cap) {
            d->out[*d->nout].x = x * scale; d->out[*d->nout].z = z * scale; (*d->nout)++;
        }
        d->n++;
        return 1;
    }
    return 0;
}
typedef struct {
    int rx,rz,rx1,rz1,rx2,rz2,dx,dz,i,dl;
    int step;
    int32_t ax,az,ax2,az2;
    int64_t rmax_sq;
    int32_t at_x,at_z;
    int32_t ox,oz;          /* (q446) grid origin: 0,0 (world grid) or the reference */
    int done;
} SpiralIter;

static void spiral_init(SpiralIter *s,
    int32_t x1,int32_t z1,int32_t x2,int32_t z2,
    int step, int64_t rmax_sq, int32_t at_x, int32_t at_z, int32_t ox, int32_t oz)
{
    s->ax=x1; s->az=z1; s->ax2=x2; s->az2=z2;
    s->rmax_sq=rmax_sq; s->at_x=at_x; s->at_z=at_z;
    s->step=step;
    s->ox=ox; s->oz=oz;
    /* exactly cubiomes-viewer (_testTreeAt F_SPIRAL): floordiv and >> 1.
     * C '/' truncates toward zero → for negative coordinates the grid range,
     * the spiral centre and therefore its order / extent differed.
     * (q446) positions = origin + cell × step: the cells are counted from the
     * grid origin (0, 0 = cubiomes-viewer's world grid) */
    #define SSA_FLOORDIV(a, b) (((a) / (b)) - (((a) % (b) != 0) && (((a) < 0) != ((b) < 0))))
    int64_t lx1 = (int64_t)x1 - ox, lz1 = (int64_t)z1 - oz;
    int64_t lx2 = (int64_t)x2 - ox, lz2 = (int64_t)z2 - oz;
    s->rx1=(int)SSA_FLOORDIV(lx1, (int64_t)step); s->rz1=(int)SSA_FLOORDIV(lz1, (int64_t)step);
    s->rx2=(int)SSA_FLOORDIV(lx2, (int64_t)step); s->rz2=(int)SSA_FLOORDIV(lz2, (int64_t)step);
    s->rx=(s->rx1+s->rx2)>>1; s->rz=(s->rz1+s->rz2)>>1;
    s->dx=1; s->dz=0; s->i=0; s->dl=1; s->done=0;
}

static int spiral_next(SpiralIter *s, int32_t *px, int32_t *pz) {
    while (!s->done) {
        int inx=(s->rx>=s->rx1&&s->rx<=s->rx2);
        int inz=(s->rz>=s->rz1&&s->rz<=s->rz2);
        if (!inx&&!inz) { s->done=1; return 0; }
        int inside=0;
        /* 64-bit (08/10): steps up to 2^30 (noise tiling) — rx*step of a cell
         * just outside the range overflowed 32 bits */
        int64_t bx=(int64_t)s->rx*s->step + s->ox, bz=(int64_t)s->rz*s->step + s->oz;
        if (inx&&inz) {
            if (s->rmax_sq) {
                int64_t ddx=bx-s->at_x, ddz=bz-s->at_z;
                inside=(ddx*ddx+ddz*ddz<s->rmax_sq);
            } else {
                inside=(bx>=s->ax&&bx<=s->ax2&&bz>=s->az&&bz<=s->az2);
            }
        }
        s->rx+=s->dx; s->rz+=s->dz; s->i++;
        if (s->i==s->dl) {
            s->i=0;
            int tmp=s->dx; s->dx=-s->dz; s->dz=tmp;
            if (s->dz==0) s->dl++;
        }
        if (inside) { *px=(int32_t)bx; *pz=(int32_t)bz; return 1; }
    }
    return 0;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Abandoned village: can it be one? (08/10)
 * getVariant draws, from chunkGenerateRnd (48 bits of the seed only), the
 * rotation then the start piece out of the biome's pool; the last entries of
 * each pool are the abandoned ones. Without the biome (64-bit), the village can
 * be abandoned only if the draw lands in the abandoned entries of at least one
 * pool → a lossless 48-bit pre-filter (~2-6 % of the villages pass), checked
 * before the biome. Same RNG calls as getVariant (cubiomes finders.c).
 * ═══════════════════════════════════════════════════════════════════════════ */
static int village_maybe_abandoned(int mc, uint64_t seed, int x, int z)
{
    uint64_t rng = chunkGenerateRnd(seed, x >> 4, z >> 4);
    if (mc <= MC_1_9) return 0;
    if (mc <= MC_1_13) {
        skipNextN(&rng, mc == MC_1_13 ? 10 : 11);
        return nextInt(&rng, 50) == 0;
    }
    (void) nextInt(&rng, 4);                       /* rotation */
    /* plains (meadow), desert, savanna, taiga, snowy: pool size, first abandoned */
    static const int pool[5] = { 204, 250, 459, 100, 306 };
    static const int aban[5] = { 200, 245, 450,  98, 300 };
    for (int k = 0; k < 5; k++) {
        uint64_t r = rng;
        if (nextInt(&r, pool[k]) >= aban[k]) return 1;
    }
    return 0;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Variant filter check
 * ═══════════════════════════════════════════════════════════════════════════ */
/* cubiomes-viewer start-piece table (search.cpp g_start_pieces): the bit index
 * of an entry is how a condition encodes it (Condition::varstart) — keep the
 * order. {structure, biome (-1 any), start piece, giant (-1 any)} */
typedef struct { int stype, biome, start, giant; } SsaStartPiece;
static const SsaStartPiece g_ssa_start_pieces[] = {
    {Village, plains, 0, -1}, /* 0 plains_fountain_01 */
    {Village, plains, 1, -1}, /* 1 plains_meeting_point_1 */
    {Village, plains, 2, -1}, /* 2 plains_meeting_point_2 */
    {Village, plains, 3, -1}, /* 3 plains_meeting_point_3 */
    {Village, desert, 1, -1}, /* 4 desert_meeting_point_1 */
    {Village, desert, 2, -1}, /* 5 desert_meeting_point_2 */
    {Village, desert, 3, -1}, /* 6 desert_meeting_point_3 */
    {Village, savanna, 1, -1}, /* 7 savanna_meeting_point_1 */
    {Village, savanna, 2, -1}, /* 8 savanna_meeting_point_2 */
    {Village, savanna, 3, -1}, /* 9 savanna_meeting_point_3 */
    {Village, savanna, 4, -1}, /* 10 savanna_meeting_point_4 */
    {Village, taiga, 1, -1}, /* 11 taiga_meeting_point_1 */
    {Village, taiga, 2, -1}, /* 12 taiga_meeting_point_2 */
    {Village, snowy_tundra, 1, -1}, /* 13 snowy_meeting_point_1 */
    {Village, snowy_tundra, 2, -1}, /* 14 snowy_meeting_point_2 */
    {Village, snowy_tundra, 3, -1}, /* 15 snowy_meeting_point_3 */
    {Bastion, -1, 0, -1}, /* 16 units */
    {Bastion, -1, 1, -1}, /* 17 hoglin_stable */
    {Bastion, -1, 2, -1}, /* 18 treasure */
    {Bastion, -1, 3, -1}, /* 19 bridge */
    {Ruined_Portal, -1, 1, 1}, /* 20 giant_ruined_portal_1 */
    {Ruined_Portal, -1, 2, 1}, /* 21 giant_ruined_portal_2 */
    {Ruined_Portal, -1, 3, 1}, /* 22 giant_ruined_portal_3 */
    {Ruined_Portal, -1, 1, 0}, /* 23 ruined_portal_1 */
    {Ruined_Portal, -1, 2, 0}, /* 24 ruined_portal_2 */
    {Ruined_Portal, -1, 3, 0}, /* 25 ruined_portal_3 */
    {Ruined_Portal, -1, 4, 0}, /* 26 ruined_portal_4 */
    {Ruined_Portal, -1, 5, 0}, /* 27 ruined_portal_5 */
    {Ruined_Portal, -1, 6, 0}, /* 28 ruined_portal_6 */
    {Ruined_Portal, -1, 7, 0}, /* 29 ruined_portal_7 */
    {Ruined_Portal, -1, 8, 0}, /* 30 ruined_portal_8 */
    {Ruined_Portal, -1, 9, 0}, /* 31 ruined_portal_9 */
    {Ruined_Portal, -1, 10, 0}, /* 32 ruined_portal_10 */
};
#define SSA_N_START_PIECES ((int)(sizeof(g_ssa_start_pieces) / sizeof(g_ssa_start_pieces[0])))
EXPORT int ssa_n_start_pieces(void) { return SSA_N_START_PIECES; }

/* The variant filter of a structure instance (cubiomes-viewer isVariantOk, same
 * order and rules). `g` is the generator of the structure's dimension. A dense
 * fortress MOVES the instance to the corner of its 2x2 crossing block (CV). */
static int variant_pass(SsaEnv *env, const SsaCond *c, int struct_id,
                          int biome_id, Generator *g, Pos *pos)
{
    if (c->variant_filter == VARIANT_NONE) return 1;
    int bx = pos->x, bz = pos->z;
    StructureVariant sv;
    memset(&sv, 0, sizeof(sv));
    switch (c->variant_filter) {
    case VARIANT_ABANDONED: case VARIANT_NOT_ABANDONED:
    case VARIANT_BASEMENT:  case VARIANT_NO_BASEMENT:
        getVariant(&sv, struct_id, env->mc, env->seed, bx, bz, biome_id);
        switch (c->variant_filter) {
            case VARIANT_ABANDONED:     return sv.abandoned ? 1 : 0;
            case VARIANT_NOT_ABANDONED: return sv.abandoned ? 0 : 1;
            case VARIANT_BASEMENT:      return sv.basement ? 1 : 0;
            default:                    return sv.basement ? 0 : 1;
        }
    case VARIANT_END_SHIP: case VARIANT_NO_END_SHIP: {
        if (struct_id != End_City) return 1;
        Piece pieces[END_CITY_PIECES_MAX];
        int n = getEndCityPieces(pieces, env->seed, bx >> 4, bz >> 4);
        int ship = 0;
        for (int i = 0; i < n; i++)
            if (pieces[i].type == END_SHIP) { ship = 1; break; }
        return (c->variant_filter == VARIANT_END_SHIP) ? ship : !ship;
    }
    case VARIANT_DENSE: {
        if (struct_id != Fortress) return 1;
        enum { FP_MAX = 400 };
        Piece p[FP_MAX];
        int i, n, b;
        n = getFortressPieces(p, FP_MAX, env->mc, env->seed, bx >> 4, bz >> 4);
        for (b = i = 0; i < n; i++)
            if (p[i].type == FORTRESS_START || p[i].type == BRIDGE_CROSSING)
                p[b++] = p[i];
        if (b < 4) return 0;
        for (i = 0; i < b; i++) {
            int j, adj = 0;
            for (j = 0; j < b; j++) {
                if (p[i].bb0.y != p[j].bb0.y) continue;
                if (p[i].bb1.x != p[j].bb1.x && p[i].bb1.x+1 != p[j].bb0.x) continue;
                if (p[i].bb1.z != p[j].bb1.z && p[i].bb1.z+1 != p[j].bb0.z) continue;
                adj++;
            }
            if (adj >= 4) {
                pos->x = p[i].bb1.x;
                pos->z = p[i].bb1.z;
                return 1;
            }
        }
        return 0;
    }
    case VARIANT_START: {
        if (struct_id == Village) {
            if (env->mc < MC_1_10) return 1;
            getVariant(&sv, Village, env->mc, env->seed, bx, bz, biome_id);
            if (env->mc < MC_1_14) return 1;
        } else if (struct_id == Bastion) {
            if (env->mc <= MC_1_15) return 1;
            getVariant(&sv, Bastion, env->mc, env->seed, bx, bz, -1);
        } else if (struct_id == Ruined_Portal || struct_id == Ruined_Portal_N) {
            if (env->mc <= MC_1_15) return 1;
            int vb = getBiomeAt(g, 4, (bx >> 2) + 2, 0, (bz >> 2) + 2);
            getVariant(&sv, struct_id, env->mc, env->seed, bx, bz, vb);
        } else {
            return 1;
        }
        uint64_t bits = ((uint64_t)c->var_start_hi << 32) | c->var_start_lo;
        while (bits) {
            int idx = __builtin_ctzll(bits);
            bits &= bits - 1;
            if (idx >= SSA_N_START_PIECES) continue;
            const SsaStartPiece *sp = &g_ssa_start_pieces[idx];
            if (sp->stype != struct_id || sp->start != sv.start) continue;
            if (sp->biome != -1 && sp->biome != sv.biome) continue;
            if (sp->giant != -1 && sp->giant != sv.giant) continue;
            return 1;
        }
        return 0;
    }
    }
    return 1;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Stronghold ring prefilter (extracted from search.cpp F_STRONGHOLD)
 * Returns 1 if the area might contain a stronghold, 0 if definitely not.
 * Sets *out_max_ring to limit nextStronghold iteration.
 * ═══════════════════════════════════════════════════════════════════════════ */
static int stronghold_ring_check(int mc, int32_t at_x, int32_t at_z,
                                   const SsaCond *c, int *out_max_ring)
{
    int32_t x1, z1, x2, z2;
    if (c->rmax > 0) {
        x1 = at_x - c->rmax - 8;
        z1 = at_z - c->rmax - 8;
        x2 = at_x + c->rmax - 8;
        z2 = at_z + c->rmax - 8;
    } else {
        x1 = c->x1 + at_x - 8;
        z1 = c->z1 + at_z - 8;
        x2 = c->x2 + at_x - 8;
        z2 = c->z2 + at_z - 8;
    }
    int32_t rx1 = abs(x1), rx2 = abs(x2);
    int32_t rz1 = abs(z1), rz2 = abs(z2);

    double rmin_sq, rmax_sq;
    if (x1 <= 120 && x2 >= -120 && z1 <= 120 && z2 >= -120) {
        rmin_sq = 0;
    } else {
        int32_t xt = (rx1 < rx2 ? rx1 : rx2) - 120;
        int32_t zt = (rz1 < rz2 ? rz1 : rz2) - 120;
        rmin_sq = (double)xt*xt + (double)zt*zt;
    }
    int32_t xt = (rx1 > rx2 ? rx1 : rx2) + 120;
    int32_t zt = (rz1 > rz2 ? rz1 : rz2) + 120;
    rmax_sq = (double)xt*xt + (double)zt*zt;

    *out_max_ring = 0;
    if (mc < MC_1_9) {
        if (rmax_sq < 640.0*640.0 || rmin_sq > 1152.0*1152.0) return 0;
        return 1;
    } else {
        if (rmax_sq < 1408.0*1408.0) return 0;
        double rmin = sqrt(rmin_sq);
        double rmax = sqrt(rmax_sq);
        int r = (int)((rmax - 1408) / 3072);
        if (rmax - rmin < 3072 - 1280) {
            if (rmin > 1408 + 1280 + 3072.0*r) return 0;
        }
        *out_max_ring = r;
        return 1;
    }
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Forward declaration
 * ═══════════════════════════════════════════════════════════════════════════ */
static int eval_node(SsaEnv *env, const SsaCond *conds, int n_conds,
                      CondCache *caches,
                      int cond_1idx, int32_t at_x, int32_t at_z);
static int clust_node(SsaEnv *env, const SsaCond *conds, int n_conds, CondCache *caches,
                      const SsaCond *c, int cond_1idx, int32_t at_x, int32_t at_z,
                      const int *kids, int nk);

/* ═══════════════════════════════════════════════════════════════════════════
 * struct_collect — scan the condition area for valid instances of a structure
 * (same order and checks as cubiomes-viewer testCondAt). Stores up to `maxn`
 * positions in `out`, stops once `stop_at` instances are found (stop_at <= 0:
 * scan everything), accumulates the coordinate sums when xs/zs are given.
 * Returns the number of instances found, or -1 if the structure is unknown.
 * ═══════════════════════════════════════════════════════════════════════════ */
static int struct_collect(SsaEnv *env, const SsaCond *c, int cond_idx,
                          CondCache *caches, int32_t at_x, int32_t at_z,
                          Pos *out, int maxn, int stop_at,
                          int64_t *xs, int64_t *zs)
{
    int32_t x1, z1, x2, z2; int64_t rmax_sq;
    if (c->rmax > 0) {
        int32_t rb = c->rmax - 1;
        x1 = at_x - rb; z1 = at_z - rb; x2 = at_x + rb; z2 = at_z + rb;
        rmax_sq = (int64_t)rb*rb + 1;
    } else {
        x1 = at_x + c->x1; z1 = at_z + c->z1; x2 = at_x + c->x2; z2 = at_z + c->z2;
        rmax_sq = 0;
    }
    int stype = c->struct_type;
    int dim = (c->ctype == CTYPE_STRUCTURE_NETHER) ? DIM_NETHER :
              (c->ctype == CTYPE_STRUCTURE_END)    ? DIM_END    : DIM_OVERWORLD;
    CondCache *cache = &caches[cond_idx - 1];
    if (!cache->sconf_ready) {
        if (!getStructureConfig(stype, env->mc, &cache->sconf)) return -1;
        cache->sconf_ready = 1;
    }
    int region_size = cache->sconf.regionSize;
    if (region_size <= 0) return -1;
    int32_t rx1, rz1, rx2, rz2;
    if (region_size == 32) {
        rx1 = x1 >> 9; rz1 = z1 >> 9; rx2 = x2 >> 9; rz2 = z2 >> 9;
    } else if (region_size == 1) {
        rx1 = x1 >> 4; rz1 = z1 >> 4; rx2 = x2 >> 4; rz2 = z2 >> 4;
    } else {
        int csz = region_size << 4;
        rx1 = (x1 >= 0) ? (x1 / csz) : -((-x1 + csz - 1) / csz);
        rz1 = (z1 >= 0) ? (z1 / csz) : -((-z1 + csz - 1) / csz);
        rx2 = (x2 >= 0) ? (x2 / csz) : -((-x2 + csz - 1) / csz);
        rz2 = (z2 >= 0) ? (z2 / csz) : -((-z2 + csz - 1) / csz);
    }
    Generator *g = env_dim_gen(env, dim);
    int hits = 0;
    for (int32_t rz = rz1; rz <= rz2; rz++) {
        for (int32_t rx = rx1; rx <= rx2; rx++) {
            Pos p;
            if (!getStructurePos(stype, env->mc, env->seed, rx, rz, &p))
                continue;
            if (c->skip_ref && p.x == at_x && p.z == at_z)
                continue;
            int inside;
            if (rmax_sq) {
                int64_t dx = p.x - at_x, dz = p.z - at_z;
                inside = (dx*dx + dz*dz < rmax_sq);
            } else {
                inside = (p.x >= x1 && p.x <= x2 && p.z >= z1 && p.z <= z2);
            }
            if (!inside) continue;
            if (stype == Village && c->variant_filter == VARIANT_ABANDONED &&
                !village_maybe_abandoned(env->mc, env->seed, p.x, p.z))
                continue;                          /* cheap, before the biome */
            if (stype == Desert_Well) {            /* (30/10) where the game tests */
                if (!well_exists(env->mc, env->seed, g, p.x, p.z, NULL)) continue;
                if (hits < maxn) out[hits] = p;
                if (xs) { *xs += p.x; *zs += p.z; }
                hits++;
                if (stop_at > 0 && hits >= stop_at) goto done;
                continue;
            }
            int biome_id = isViableStructurePos(stype, g, p.x, p.z, 0);
            if (!biome_id) continue;
            if (stype == End_City) {
                if (!env->sn_end_ready) {
                    initSurfaceNoise(&env->sn_end, DIM_END, env->seed);
                    env->sn_end_ready = 1;
                }
                if (!isViableEndCityTerrain(g, &env->sn_end, p.x, p.z))
                    continue;
            }
            if (c->variant_filter != VARIANT_NONE &&
                !variant_pass(env, c, stype, biome_id, g, &p))
                continue;
            if (env->mc >= MC_1_18 && dim == DIM_OVERWORLD &&
                !isViableStructureTerrain(stype, g, p.x, p.z))
                continue;
            if (hits < maxn) out[hits] = p;
            if (xs) { *xs += p.x; *zs += p.z; }
            hits++;
            if (stop_at > 0 && hits >= stop_at) goto done;
        }
    }
done:
    return hits;
}

#define STRUCT_SPLIT_MAX 4096

/* ═══════════════════════════════════════════════════════════════════════════
 * eval_condition — evaluate one node, return 1 on pass, 0 on fail
 * ═══════════════════════════════════════════════════════════════════════════ */

/* ═══════════════════════════════════════════════════════════════════════════
 * Locate climate center — coarse flood fill of ONE climate parameter (01/10)
 *
 * The world is cut into cells of `s` blocks (c->biome_scale, 4…1024). Starting
 * from the cell holding the reference position, the 4-connected cells whose
 * value is in the range (outside it with « invert ») form the region; it is
 * explored only inside the condition's area (default ±128 cells). Each cell is
 * sampled once, at its centre block, at the climate's 1:4 resolution, with the
 * condition's octave limit — the same sampling as « Locate climate extreme ».
 *   pass  : region ≥ need cells (c->biome_min_size)
 *           and, with a maximum (c->biome_tolerance > 0), ≤ max cells and not
 *           cut by the area border (its real size would be unknown)
 *   push  : the centroid of the region (centre block of the mean cell) — the
 *           children are tested there. Without children (c->min_count == 0)
 *           and without a maximum, the fill stops as soon as `need` cells are
 *           reached and the start cell is pushed (same pass/fail, much faster).
 * Memory: a bitmap and a queue allocated for this call only (thread-safe, no
 * shared state); Stop is checked every 4 096 cells.
 * ═══════════════════════════════════════════════════════════════════════════ */
#define CA_DEFAULT_HALF 128              /* cells each side when the area is 0 */
#define CA_MAX_CELLS    (1 << 20)        /* exploration window cap (1024 × 1024) */

static inline int64_t ca_floordiv(int64_t a, int64_t b) {
    int64_t q = a / b;
    return (a % b != 0 && ((a < 0) != (b < 0))) ? q - 1 : q;
}

static int eval_climate_area(SsaEnv *env, const SsaCond *c, int cond_idx,
                             int32_t at_x, int32_t at_z)
{
    int para = c->climate_para;
    if (para < 0 || para >= NP_MAX) return 0;
    int64_t s = c->biome_scale;
    if (s < 4) s = 4;
    if (s > 1024) s = 1024;
    const DoublePerlinNoise *dp = clim_dp_c(env, c, para);
    double vmin = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
    double vmax = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
    int inv = c->climate_invert;

    /* exploration window, in cells */
    int64_t ci0 = ca_floordiv(at_x, s), cj0 = ca_floordiv(at_z, s);
    int64_t gx1, gz1, gx2, gz2, rmax_sq = 0;
    if (c->rmax > 0) {
        int64_t rb = c->rmax - 1;
        gx1 = ca_floordiv(at_x - rb, s); gx2 = ca_floordiv(at_x + rb, s);
        gz1 = ca_floordiv(at_z - rb, s); gz2 = ca_floordiv(at_z + rb, s);
        rmax_sq = rb * rb + 1;
    } else if (c->x1 == c->x2 && c->z1 == c->z2) {
        gx1 = ci0 - CA_DEFAULT_HALF; gx2 = ci0 + CA_DEFAULT_HALF;
        gz1 = cj0 - CA_DEFAULT_HALF; gz2 = cj0 + CA_DEFAULT_HALF;
    } else {
        int64_t a = (int64_t)at_x + c->x1, b = (int64_t)at_x + c->x2;
        int64_t d = (int64_t)at_z + c->z1, e = (int64_t)at_z + c->z2;
        gx1 = ca_floordiv(a < b ? a : b, s); gx2 = ca_floordiv(a < b ? b : a, s);
        gz1 = ca_floordiv(d < e ? d : e, s); gz2 = ca_floordiv(d < e ? e : d, s);
    }
    /* the start cell is always inside; the window is capped around it */
    if (ci0 < gx1) gx1 = ci0;
    if (ci0 > gx2) gx2 = ci0;
    if (cj0 < gz1) gz1 = cj0;
    if (cj0 > gz2) gz2 = cj0;
    while ((gx2 - gx1 + 1) * (gz2 - gz1 + 1) > CA_MAX_CELLS) {
        if (gx2 - gx1 >= gz2 - gz1) {
            if (ci0 - gx1 > gx2 - ci0) gx1++; else gx2--;
        } else {
            if (cj0 - gz1 > gz2 - cj0) gz1++; else gz2--;
        }
    }
    int64_t W = gx2 - gx1 + 1, H = gz2 - gz1 + 1;

#define CA_IN_WINDOW(i, j) ((i) >= gx1 && (i) <= gx2 && (j) >= gz1 && (j) <= gz2 && \
        (!rmax_sq || ({ int64_t _dx = (i) * s + s / 2 - at_x, _dz = (j) * s + s / 2 - at_z; \
                        _dx * _dx + _dz * _dz < rmax_sq; })))
#define CA_SAMPLE_OK(i, j) ({ double _v = sampleDoublePerlinScattered(dp, \
        (double)(((i) * s + s / 2) >> 2), 0, (double)(((j) * s + s / 2) >> 2)) * 10000.0; \
        int _in = (_v >= vmin && _v <= vmax); inv ? !(_v > vmin && _v < vmax) : _in; })

    /* the start cell first: rejects most seeds for the price of one sample */
    if (!CA_SAMPLE_OK(ci0, cj0)) return 0;

    int64_t need = c->biome_min_size > 0 ? c->biome_min_size : 1;
    int64_t maxc = c->biome_tolerance > 0 ? c->biome_tolerance : 0;
    int want_center = c->min_count > 0 || maxc > 0;
    if (need <= 1 && !want_center) { env_push(env, cond_idx, (int32_t)(ci0 * s + s / 2),
                                              (int32_t)(cj0 * s + s / 2)); return 1; }

    int64_t ncell = W * H;
    uint8_t *seen = (uint8_t *)calloc((size_t)((ncell + 7) >> 3), 1);
    int32_t *q = NULL; int64_t qcap = 4096;
    q = (int32_t *)malloc((size_t)qcap * sizeof(int32_t));
    if (!seen || !q) { free(seen); free(q); return 0; }
#define CA_MARK(k)  (seen[(k) >> 3] |= (uint8_t)(1u << ((k) & 7)))
#define CA_SEEN(k)  (seen[(k) >> 3] & (1u << ((k) & 7)))

    int64_t k0 = (cj0 - gz1) * W + (ci0 - gx1);
    CA_MARK(k0);
    int64_t qh = 0, qt = 0;
    q[qt++] = (int32_t)k0;
    int64_t count = 0, sx = 0, sz = 0;
    int border = 0, ok = 0, aborted = 0;
    volatile int *stop = env->stop_flag;
    static const int DI[4] = {1, -1, 0, 0}, DJ[4] = {0, 0, 1, -1};
    while (qh < qt) {
        int64_t k = q[qh++];
        int64_t i = gx1 + k % W, j = gz1 + k / W;
        count++; sx += i; sz += j;
        if (!want_center && count >= need) { ok = 1; break; }
        if (maxc && count > maxc) break;                  /* too big */
        if (stop && (count & 4095) == 0 && *stop) { aborted = 1; break; }
        for (int d = 0; d < 4; d++) {
            int64_t ni = i + DI[d], nj = j + DJ[d];
            if (!CA_IN_WINDOW(ni, nj)) { border = 1; continue; }
            int64_t nk = (nj - gz1) * W + (ni - gx1);
            if (CA_SEEN(nk)) continue;
            CA_MARK(nk);
            if (!CA_SAMPLE_OK(ni, nj)) continue;
            if (qt >= qcap) {
                int64_t nc = qcap * 2;
                int32_t *t = (int32_t *)realloc(q, (size_t)nc * sizeof(int32_t));
                if (!t) { aborted = 1; break; }
                q = t; qcap = nc;
            }
            q[qt++] = (int32_t)nk;
        }
        if (aborted) break;
    }
    if (!ok && !aborted && qh >= qt) {                    /* whole region seen */
        ok = count >= need && (!maxc || (count <= maxc && !border));
    }
    free(seen); free(q);
#undef CA_MARK
#undef CA_SEEN
#undef CA_IN_WINDOW
#undef CA_SAMPLE_OK
    if (!ok || aborted) return 0;
    if (want_center) {
        /* centre block of the mean cell (floor division keeps negatives right) */
        int64_t mi = ca_floordiv(sx, count), mj = ca_floordiv(sz, count);
        env_push(env, cond_idx, (int32_t)(mi * s + s / 2), (int32_t)(mj * s + s / 2));
    } else {
        env_push(env, cond_idx, (int32_t)(ci0 * s + s / 2), (int32_t)(cj0 * s + s / 2));
    }
    return 1;
}

/* (24/10) elytra_spawn.inc.c, included at the end of this file */
static int ely_eval(SsaEnv *env, const SsaCond *c, int cond_idx);
static int ely_pass48(SsaEnv *env, const SsaCond *c);

static int eval_condition(SsaEnv *env, const SsaCond *c, int cond_idx,
                           int32_t at_x, int32_t at_z,
                           const SsaCond *all_conds, int n_conds,
                           CondCache *caches)
{
    /* Fast-path ultra-prioritaire : climate_minmax sur un point unique
     * (rmax==0, x1==x2, z1==z2), non-inversé. C'est la condition la plus
     * fréquente (≈2/graine dans une session climat). On évite tout le calcul
     * commun de zone (x1/z1/x2/z2/rmax_sq + 2 divisions) et le dispatch du gros
     * switch : juste cache climat + 1 sample + test de borne. */
    if (c->ctype == CTYPE_CLIMATE_MINMAX && c->rmax == 0
        && c->x1 == c->x2 && c->z1 == c->z2 && !c->climate_invert
        && env->mc >= MC_1_18) {            /* q448: before 1.18 → eval_condition (fails) */
        int para = c->climate_para;
        if (para < 0 || para >= NP_MAX) return 0;
        const DoublePerlinNoise *dpn = clim_dp_c(env, c, para);
        int32_t rx = (at_x + c->x1) >> 2, rz = (at_z + c->z1) >> 2;
        double p = sampleDoublePerlinScattered(dpn, rx, 0, rz) * 10000.0;
        double vmin = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
        double vmax = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
        if (!(p >= vmin && p <= vmax)) return 0;
        env_push(env, cond_idx, rx << 2, rz << 2);
        return 1;
    }

    int32_t x1,z1,x2,z2; int64_t rmax_sq;
    if (c->rmax > 0) {
        int32_t rb = c->rmax - 1;
        x1 = at_x - rb; z1 = at_z - rb;
        x2 = at_x + rb; z2 = at_z + rb;
        rmax_sq = (int64_t)rb*rb + 1;
    } else {
        x1 = at_x + c->x1; z1 = at_z + c->z1;
        x2 = at_x + c->x2; z2 = at_z + c->z2;
        rmax_sq = 0;
    }
    /* area centre as cubiomes-viewer: (x1 + x2) >> 1 (floor, not truncation) */
    int32_t cx_def = (int32_t)(((int64_t)x1 + x2) >> 1), cz_def = (int32_t)(((int64_t)z1 + z2) >> 1);

    switch (c->ctype) {

    case CTYPE_CLIMATE_AREA:
        if (env->mc < MC_1_18) return 0;    /* q448: no climate noise before 1.18 */
        return eval_climate_area(env, c, cond_idx, at_x, at_z);

    case CTYPE_SCALE_TO_NETHER:
        env_push(env, cond_idx, at_x/8, at_z/8);
        return 1;
    case CTYPE_SCALE_TO_OVERWORLD:
        env_push(env, cond_idx, at_x*8, at_z*8);
        return 1;
    case CTYPE_SPIRAL:
        env_push(env, cond_idx, cx_def, cz_def);
        return 1;

    case CTYPE_LOGIC_OR: {
        /* (19/10) « at least N of its conditions » : min_count (1 = OR) */
        int has_child = 0, need = c->min_count > 1 ? c->min_count : 1, got = 0, left = 0;
        for (int i = 0; i < n_conds; i++)
            if (all_conds[i].cond_idx && all_conds[i].parent_idx == cond_idx) left++;
        for (int i = 0; i < n_conds; i++) {
            const SsaCond *ch = &all_conds[i];
            if (!ch->cond_idx || ch->parent_idx != cond_idx) continue;
            has_child = 1;
            left--;
            /* on appelle eval_node (et non eval_condition) pour que chaque
             * alternative du OR évalue AUSSI ses enfants AND (ex. un height
             * sous un Locate W). Sinon les enfants ne sont jamais testés. */
            if (eval_node(env, all_conds, n_conds, caches,
                           ch->cond_idx, at_x, at_z)) {
                if (++got >= need) {
                    env_push(env, cond_idx, at_x, at_z);
                    return 1;
                }
            }
            if (got + left < need) break;
        }
        /* cubiomes-viewer: « empty ORs are ignored » — an OR without any
         * (enabled) alternative passes (before: rejected every seed) */
        if (!has_child) { env_push(env, cond_idx, at_x, at_z); return 1; }
        return 0; }
    case CTYPE_LOGIC_NOT: {
        int has_child = 0;
        for (int i = 0; i < n_conds; i++) {
            const SsaCond *ch = &all_conds[i];
            if (!ch->cond_idx || ch->parent_idx != cond_idx) continue;
            has_child = 1;
            if (eval_node(env, all_conds, n_conds, caches,
                           ch->cond_idx, at_x, at_z))
                return 0;
        }
        if (!has_child) return 0;
        env_push(env, cond_idx, at_x, at_z);
        return 1; }

    case CTYPE_SPAWN: {
        env_set_dim(env, DIM_OVERWORLD);
        Pos p, e = {0, 0};
        int32_t sxyz[3];
        if (env->mc >= MC_1_18) {
            /* (12/11) the spawn lies in the 11 × 11 chunks around the search's point:
               when none of them can pass, no terrain is needed */
            e = estimateSpawn(&env->g, NULL);
            int64_t bx0 = ((int64_t)(e.x >> 4) - 5) * 16, bx1 = ((int64_t)(e.x >> 4) + 5) * 16 + 15;
            int64_t bz0 = ((int64_t)(e.z >> 4) - 5) * 16, bz1 = ((int64_t)(e.z >> 4) + 5) * 16 + 15;
            if (rmax_sq) {
                int64_t dx = at_x < bx0 ? bx0 - at_x : at_x > bx1 ? at_x - bx1 : 0;
                int64_t dz = at_z < bz0 ? bz0 - at_z : at_z > bz1 ? at_z - bz1 : 0;
                if (dx*dx + dz*dz >= rmax_sq) return 0;
            } else if (bx1 < x1 || bx0 > x2 || bz1 < z1 || bz0 > z2) {
                return 0;
            }
        }
        if (env->mc >= MC_1_18 && spawn_exact_at(&env->g, env->mc, env->seed, e, sxyz)) {
            p.x = sxyz[0]; p.z = sxyz[2];                  /* (12/11) as in the game */
        } else {
            p = getSpawn(&env->g);
        }
        if (rmax_sq) {
            int64_t dx = p.x - at_x, dz = p.z - at_z;
            if (dx*dx + dz*dz >= rmax_sq) return 0;
        } else if (p.x < x1 || p.x > x2 || p.z < z1 || p.z > z2) {
            return 0;
        }
        if (c->skip_ref && p.x == at_x && p.z == at_z) return 0;   /* CV skipref */
        env_push(env, cond_idx, p.x, p.z);
        return 1; }

    case CTYPE_FIRST_STRONGHOLD: {
        /* (20/11) the REAL first stronghold (biome-snapped by nextStronghold, the one
         * the map, /locate and the eye filters use). initFirstStronghold alone is
         * cubiomes-viewer's « first stronghold (inaccurate) » estimate: up to ~120
         * blocks away, so the area, the result's position and the children were
         * judged at the wrong place. The estimate stays a quick filter: the real
         * stronghold is within SH_SNAP blocks of it on each axis (locateBiome
         * radius 112 at 1:4, then the chunk's (4, 4)). */
        enum { SH_SNAP = 136 };
        StrongholdIter it;
        Pos p = initFirstStronghold(&it, env->mc, env->seed);
        int64_t rmax_v = c->rmax > 0 ? (int64_t)(c->rmax-1)*(c->rmax-1) + 1 : 0;
        int sure_in = 0;
        if (c->rmax > 0) {
            int64_t ax = llabs((int64_t)p.x - at_x), az = llabs((int64_t)p.z - at_z);
            int64_t nx = ax > SH_SNAP ? ax - SH_SNAP : 0, nz = az > SH_SNAP ? az - SH_SNAP : 0;
            if (nx*nx + nz*nz > rmax_v) return 0;               /* even the nearest spot is out */
            sure_in = (ax + SH_SNAP)*(ax + SH_SNAP) + (az + SH_SNAP)*(az + SH_SNAP) <= rmax_v;
        } else {
            if (p.x + SH_SNAP < x1 || p.x - SH_SNAP > x2 || p.z + SH_SNAP < z1 || p.z - SH_SNAP > z2)
                return 0;
            sure_in = p.x - SH_SNAP >= x1 && p.x + SH_SNAP <= x2 && p.z - SH_SNAP >= z1 && p.z + SH_SNAP <= z2;
        }
        int need_pos = env->explain || c->skip_ref;            /* where it is matters */
        for (int k = 0; k < n_conds && !need_pos; k++)
            if (all_conds[k].parent_idx == c->cond_idx && all_conds[k].cond_idx != c->cond_idx)
                need_pos = 1;
        if (need_pos && !env->explain) {
            /* (20/11) the exact position costs a biome search (1.18+: ~3 ms). First a
             * necessary test of its structure children at the ESTIMATE, their area
             * widened by SH_SNAP: a structure near the real stronghold is near the
             * estimate too. Only « at least N » structures (no exclusion): widening
             * the area can only make them pass more. */
            for (int k = 0; k < n_conds; k++) {
                const SsaCond *ch = &all_conds[k];
                if (ch->parent_idx != c->cond_idx || ch->cond_idx == c->cond_idx) continue;
                if (ch->ctype != CTYPE_STRUCTURE_OW && ch->ctype != CTYPE_MINESHAFT) continue;
                if (ch->exclude || ch->min_count < 1) continue;
                SsaCond wide = *ch;
                if (wide.rmax > 0) {
                    wide.rmax += SH_SNAP * 1415 / 1000 + 2;
                } else {
                    wide.x1 -= SH_SNAP; wide.z1 -= SH_SNAP;
                    wide.x2 += SH_SNAP; wide.z2 += SH_SNAP;
                }
                wide.skip_ref = 0;
                if (!eval_condition(env, &wide, wide.cond_idx, p.x, p.z, all_conds, n_conds, caches))
                    return 0;
            }
        }
        if (!sure_in || need_pos) {
            env_set_dim(env, DIM_OVERWORLD);
            if (nextStronghold(&it, &env->g) >= 0 && (it.pos.x || it.pos.z))
                p = it.pos;
            if (c->rmax > 0) {
                int64_t dx = p.x - at_x, dz = p.z - at_z;
                if (dx*dx + dz*dz > rmax_v) return 0;
            } else if (p.x < x1 || p.x > x2 || p.z < z1 || p.z > z2) {
                return 0;
            }
        }
        if (c->skip_ref && p.x == at_x && p.z == at_z) return 0;   /* CV skipref */
        env_push(env, cond_idx, p.x, p.z);
        return 1; }

    case CTYPE_STRONGHOLD: {
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        int max_ring = 0;
        if (!stronghold_ring_check(env->mc, at_x, at_z, c, &max_ring)) {
            if (exclude) { env_push(env, cond_idx, cx_def, cz_def); return 1; }
            return 0;
        }
        env_set_dim(env, DIM_OVERWORLD);
        StrongholdIter it;
        initFirstStronghold(&it, env->mc, env->seed);
        int hits = 0;
        Pos first = {cx_def, cz_def};
        int64_t xsum = 0, zsum = 0;
        while (nextStronghold(&it, &env->g) > 0) {
            int32_t spx = it.pos.x, spz = it.pos.z;
            int inside;
            if (rmax_sq) {
                int64_t dx = spx - at_x, dz = spz - at_z;
                inside = (dx*dx + dz*dz < rmax_sq);
            } else {
                inside = (spx >= x1 && spx <= x2 && spz >= z1 && spz <= z2);
            }
            if (c->skip_ref && spx == at_x && spz == at_z) inside = 0;  /* CV skipref */
            if (inside) {
                if (!hits) first = it.pos;
                xsum += spx; zsum += spz; hits++;
                if (exclude) return 0;
                if (hits >= min_count) {
                    env_push(env, cond_idx, first.x, first.z);
                    return 1;
                }
            }
            if (it.ringnum > max_ring) break;
        }
        if (exclude) { env_push(env, cond_idx, cx_def, cz_def); return 1; }
        if (hits < min_count) return 0;
        env_push(env, cond_idx, (int32_t)(xsum/hits), (int32_t)(zsum/hits));
        return 1; }

    case CTYPE_ELYTRA_SPAWN:                     /* (24/10) step = radius, struct_type = ortho */
        return ely_eval(env, c, cond_idx);

    case CTYPE_SPAWN_FEATURE: {                  /* (09/10) struct_type = kind */
        int ok;
        if (c->struct_type == 1) { env_set_dim(env, DIM_OVERWORLD); ok = sf_lava_lake_hit2(env->seed, &env->g); }
        else { env_set_dim(env, DIM_OVERWORLD); ok = sf_dungeon_hit2(env->seed, &env->g); }
        /* (10/10 bis) and it really generates (exact terrain) */
        if (ok && f116_version_ok(env->mc))
            ok = c->struct_type == 1 ? sf_lava_lake_hitx(env->mc, env->seed) : sf_dungeon_hitx(env->mc, env->seed);
        if (c->exclude) ok = !ok;
        if (!ok) return 0;
        env_push(env, cond_idx, 8, 8);
        return 1; }

    case CTYPE_FEATURE116: {                     /* (10/10) dungeons / lava lakes */
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        if (!f116_version_ok(env->mc)) {
            if (exclude) { env_push(env, cond_idx, cx_def, cz_def); return 1; }
            return 0;
        }
        F116Ground gr = {NULL, NULL};
        env_set_dim(env, DIM_OVERWORLD);           /* the chunk's biome picks the index */
        const Generator *g = &env->g;
        if (c->struct_type == 0 && c->variant_filter == VARIANT_UNDERGROUND) {
            if (!env->sn_ow_ready) { initSurfaceNoise(&env->sn_ow, DIM_OVERWORLD, env->seed); env->sn_ow_ready = 1; }
            gr.g = &env->g; gr.sn = &env->sn_ow;
        }
        SsaFeat fb[64];
        int n = f116_collect_x(env->seed, c, g, x1, z1, x2, z2, rmax_sq, at_x, at_z,
                               fb, 64, exclude ? 1 : min_count, &gr, env->mc, env);   /* exact (10/10 bis) */
        if (exclude) {
            if (n > 0) return 0;
            env_push(env, cond_idx, cx_def, cz_def);
            return 1;
        }
        if (n < min_count) return 0;
        int m = n < 64 ? n : 64;
        int64_t xs = 0, zs = 0, ys = 0;
        for (int i = 0; i < m; i++) { xs += fb[i].x; zs += fb[i].z; ys += fb[i].y; }
        /* (10/10 ter) its Y goes with its position (the children's height link) */
        if (min_count == 1) env_push_y(env, cond_idx, fb[0].x, fb[0].y, fb[0].z);
        else env_push_y(env, cond_idx, (int32_t)(xs / m), (int32_t)(ys / m), (int32_t)(zs / m));
        return 1; }

    case CTYPE_RAVINE: {                         /* (08/12) ravines, ravine.inc.c */
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        SsaRavine rb[64];
        int n = rv_collect(env->mc, env->seed, c->rav_mode, c->rav_len, c->rav_depth, c->rav_width,
                           x1, z1, x2, z2, rmax_sq, at_x, at_z, rb, 64, exclude ? 1 : min_count);
        if (exclude) {
            if (n > 0) return 0;
            env_push(env, cond_idx, cx_def, cz_def);
            return 1;
        }
        if (n < min_count) return 0;
        int64_t xs = 0, zs = 0;
        for (int i = 0; i < n; i++) {
            xs += c->rav_mode ? rb[i].ox : rb[i].cx;
            zs += c->rav_mode ? rb[i].oz : rb[i].cz;
        }
        env_push(env, cond_idx, (int32_t)(xs / n), (int32_t)(zs / n));
        return 1; }

    case CTYPE_SLIME: {
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        int32_t cx1 = x1 >> 4, cz1 = z1 >> 4;
        int32_t cx2 = x2 >> 4, cz2 = z2 >> 4;
        int hits = 0;
        int64_t xsum = 0, zsum = 0;
        for (int32_t rcz = cz1; rcz <= cz2; rcz++) {
            for (int32_t rcx = cx1; rcx <= cx2; rcx++) {
                if (!is_slime_chunk(env->seed, rcx, rcz)) continue;
                int32_t bx = (rcx << 4) + 8, bz = (rcz << 4) + 8;
                if (rmax_sq) {
                    int64_t dx = bx - at_x, dz = bz - at_z;
                    if (dx*dx + dz*dz >= rmax_sq) continue;
                }
                hits++;
                xsum += bx; zsum += bz;
                if (exclude) return 0;
                if (hits >= min_count) goto slime_done;
            }
        }
    slime_done:
        if (exclude) { env_push(env, cond_idx, cx_def, cz_def); return 1; }
        if (hits < min_count) return 0;
        env_push(env, cond_idx, (int32_t)(xsum/hits), (int32_t)(zsum/hits));
        return 1; }

    case CTYPE_MINESHAFT: {
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        int32_t cx1 = x1 >> 4, cz1 = z1 >> 4;
        int32_t cx2 = x2 >> 4, cz2 = z2 >> 4;
        int cw = cx2 - cx1 + 1;
        int ch_ = cz2 - cz1 + 1;
        if (cw < 1) cw = 1; if (ch_ < 1) ch_ = 1;
        Pos buf[128];
        (void)cw; (void)ch_;
        /* getMineshafts(mc, seed, cx0, cz0, cx1, cz1, …) takes the LAST chunk
         * (inclusive), not a width: the width was passed → wrong chunk range
         * (e.g. chunks −3…6 instead of −3…2), mineshafts missed / invented. */
        int n = getMineshafts(env->mc, env->seed, cx1, cz1, cx2, cz2,
                                buf, (int)(sizeof(buf)/sizeof(buf[0])));
        if (n > (int)(sizeof(buf)/sizeof(buf[0]))) n = (int)(sizeof(buf)/sizeof(buf[0]));
        int hits = 0;
        int64_t xsum = 0, zsum = 0;
        for (int i = 0; i < n; i++) {
            if (rmax_sq) {
                int64_t dx = buf[i].x - at_x, dz = buf[i].z - at_z;
                if (dx*dx + dz*dz >= rmax_sq) continue;
            }
            hits++;
            xsum += buf[i].x; zsum += buf[i].z;
        }
        if (exclude) {
            if (hits > 0) return 0;
            env_push(env, cond_idx, cx_def, cz_def);
            return 1;
        }
        if (hits < min_count) return 0;
        env_push(env, cond_idx, (int32_t)(xsum/hits), (int32_t)(zsum/hits));
        return 1; }

    case CTYPE_STRUCTURE_OW:
    case CTYPE_STRUCTURE_NETHER:
    case CTYPE_STRUCTURE_END: {
        /* Leaf use (or no dependent conditions): cubiomes-viewer keeps the
         * first instance as the position. Branching over instances / centroid
         * for nodes WITH children is handled in eval_node (eval_struct_node). */
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        Pos first;
        int hits = struct_collect(env, c, cond_idx, caches, at_x, at_z,
                                  &first, 1, c->exclude ? 1 : min_count, NULL, NULL);
        if (hits < 0) return 0;
        if (c->exclude) {
            if (hits) return 0;
            env_push(env, cond_idx, cx_def, cz_def);
            return 1;
        }
        if (hits < min_count) return 0;
        env_push(env, cond_idx, first.x, first.z);
        return 1; }

    case CTYPE_BIOME_FILTER: {
        int scale = c->biome_scale > 0 ? c->biome_scale : 4;
        int s_shift;
        switch (scale) {
            case 1:   s_shift = 0; break;
            case 4:   s_shift = 2; break;
            case 16:  s_shift = 4; break;
            case 64:  s_shift = 6; break;
            case 256: s_shift = 8; break;
            default:  return 0;
        }
        int dim = c->biome_dim;
        Generator *bg = env_dim_gen(env, dim);

        CondCache *cache = &caches[cond_idx - 1];
        if (!cache->bf_ready) {
            memset(&cache->bf, 0, sizeof(BiomeFilter));
            /* biome_match_any: bit 0 = match any, bit 1 = cubiomes-viewer
             * « approximate » (FLG_APPROX). Deliberately NOT applied: cubiomes'
             * BF_APPROX tests a RANDOM subset of the cells (rand()), so it
             * misses biomes at random — SSA keeps the exact test (it finds a
             * superset of what cubiomes-viewer finds with the option). */
            uint32_t bff = BF_FORCED_OCEAN;
            if (c->biome_match_any & 1) {
                /* Match-any: any of the "included" biomes is enough.
                 * Cubiomes-viewer convention: pass them as matchany, no
                 * required list. Exclusions still apply. */
                setupBiomeFilter(&cache->bf, env->mc, bff,
                                  NULL, 0,
                                  c->biomes_excl, c->n_excl,
                                  c->biomes_incl, c->n_incl);
            } else {
                /* Match-all: every "included" biome must be present. */
                setupBiomeFilter(&cache->bf, env->mc, bff,
                                  c->biomes_incl, c->n_incl,
                                  c->biomes_excl, c->n_excl,
                                  NULL, 0);
            }
            cache->bf_ready = 1;
        }
        Range r;
        r.scale = scale;
        r.x = x1 >> s_shift; r.z = z1 >> s_shift;
        /* cubiomes-viewer extent (x2>>s)-(x1>>s)+1 — was ((x2-x1)>>s)+1,
         * one cell off whenever x1 is not on the grid */
        r.sx = (x2 >> s_shift) - r.x + 1; if (r.sx < 1) r.sx = 1;
        r.sz = (z2 >> s_shift) - r.z + 1; if (r.sz < 1) r.sz = 1;
        r.y = (s_shift > 0) ? (c->biome_y >> 2) : c->biome_y;
        r.sy = 1;
        int ok = (dim == DIM_OVERWORLD) ? fast_check_biomes(env, cache, r, dim,
                                                            rmax_sq, at_x, at_z) : -1;
        if (ok < 0 && rmax_sq)              /* q440: radius = the disk, not its square */
            ok = disk_check_biomes(bg, r, dim, env->seed, &cache->bf,
                                   rmax_sq, at_x, at_z, env->stop_flag);
        else if (ok < 0)
            ok = checkForBiomes(bg, NULL, r, dim, env->seed,
                                  &cache->bf, (volatile char*)env->stop_flag) > 0;
        if (c->exclude) {
            if (ok) return 0;
            env_push(env, cond_idx, cx_def, cz_def); return 1;
        }
        if (!ok) return 0;
        env_push(env, cond_idx, cx_def, cz_def);
        return 1; }

    case CTYPE_BIOME_SAMPLE: {
        if (c->confidence <= 0 || c->confidence >= 1) return 0;
        if (c->coverage <= 0 || c->coverage > 1) return 0;
        int scale = c->biome_scale > 0 ? c->biome_scale : 4;
        int s_shift = 2;
        switch (scale) {
            case 1: s_shift=0; break; case 4: s_shift=2; break;
            case 16:s_shift=4; break; case 64:s_shift=6; break;
            case 256:s_shift=8; break;
        }
        env_set_dim(env, DIM_OVERWORLD);
        Range r;
        r.scale = scale;
        r.x = x1 >> s_shift; r.z = z1 >> s_shift;
        /* cubiomes-viewer extent (x2>>s)-(x1>>s)+1 — was ((x2-x1)>>s)+1,
         * one cell off whenever x1 is not on the grid */
        r.sx = (x2 >> s_shift) - r.x + 1; if (r.sx < 1) r.sx = 1;
        r.sz = (z2 >> s_shift) - r.z + 1; if (r.sz < 1) r.sz = 1;
        r.y = (s_shift > 0) ? (c->biome_y >> 2) : c->biome_y;
        r.sy = 1;
        MonteData d;
        d.incl = c->biomes_incl; d.n_incl = c->n_incl;
        d.excl = c->biomes_excl; d.n_excl = c->n_excl;
        d.xsum = d.zsum = d.n = 0;
        d.at_x = at_x; d.at_z = at_z; d.rmax_sq = rmax_sq;
        d.out = env->sample_out; d.nout = &env->sample_n; d.cap = env->sample_cap;
        env->sample_out = NULL;           /* one call only (not the children) */
        d.fast = 0; d.bp = NULL; d.alive = 0;
        if (env->mc >= MC_1_18) {
            Generator *g = &env->g;
            if (g->dim != DIM_OVERWORLD || g->seed != env->seed)
                applySeed(g, DIM_OVERWORLD, env->seed);
            if (g->bn.nptype == -1) {
                CondCache *cache = &caches[cond_idx - 1];
                if (!cache->bp_state) {
                    uint64_t bb = 0, mm = 0; int bad = 0;
                    for (int i = 0; i < c->n_incl + c->n_excl; i++) {
                        int id = i < c->n_incl ? c->biomes_incl[i] : c->biomes_excl[i - c->n_incl];
                        if (id < 0 || id >= 192 || (id >= 64 && id < 128)) { bad = 1; break; }
                        if (id < 128) bb |= 1ULL << id; else mm |= 1ULL << (id - 128);
                    }
                    if (bad) cache->bp_state = -1;
                    else cache_setup_prune(cache, env->mc, bb, mm);
                }
                d.fast = 1;
                if (cache->bp_state > 0) {
                    d.bp = &cache->bp; d.alive = (1u << cache->bp.n) - 1;
                }
            }
        }
        uint64_t rng; setSeed(&rng, env->seed);
        int ok = monteCarloBiomes(&env->g, r, &rng, c->coverage, c->confidence,
                                    monte_eval, &d) == 1;
        if (!ok) return 0;
        int32_t ox = cx_def, oz = cz_def;
        /* cubiomes-viewer: mean of the sampled 1:4 cells, +2 = cell centre */
        if (d.n > 0) { ox = (int32_t)(d.xsum/d.n) + 2; oz = (int32_t)(d.zsum/d.n) + 2; }
        env_push(env, cond_idx, ox, oz);
        return 1; }

    case CTYPE_BIOME_CENTER: {
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        env_set_dim(env, DIM_OVERWORLD);
        Range r;
        r.scale = 4;
        r.x = x1 >> 2; r.z = z1 >> 2;
        r.sx = (x2 >> 2) - r.x + 1; if (r.sx < 1) r.sx = 1;   /* viewer extent */
        r.sz = (z2 >> 2) - r.z + 1; if (r.sz < 1) r.sz = 1;
        r.y = c->biome_y >> 2; r.sy = 1;
        Pos centers[64];
        /* (17/10) with a radius (SSA option) or « ignore the reference », the
         * first centres found may be outside / the parent itself: ask for all
         * of them (before: a centre at the box corner made the seed fail) */
        int request = (rmax_sq || c->skip_ref) ? 64
                    : exclude ? 1 : (min_count < 64 ? min_count : 64);
        int n = getBiomeCenters(centers, NULL, request,
                                  &env->g, r,
                                  c->biome_id, c->biome_min_size,
                                  c->biome_tolerance, NULL);
        if (n > request) n = request;
        if (c->skip_ref && !exclude) {          /* CV: the origin instance is removed */
            for (int i = 0; i < n; i++)
                if (centers[i].x == at_x && centers[i].z == at_z) { centers[i] = centers[n-1]; n--; break; }
        }
        int hits = 0;
        Pos first = {cx_def, cz_def};
        if (rmax_sq) {
            for (int i = 0; i < n; i++) {
                int64_t dx = centers[i].x - at_x;
                int64_t dz = centers[i].z - at_z;
                if (dx*dx + dz*dz < rmax_sq) {
                    if (!hits) first = centers[i];
                    hits++;
                }
            }
        } else {
            hits = n;
            if (n > 0) first = centers[0];
        }
        if (exclude) {
            if (hits > 0) return 0;
            env_push(env, cond_idx, cx_def, cz_def);
            return 1;
        }
        if (hits < min_count) return 0;
        env_push(env, cond_idx, first.x, first.z);
        return 1; }

    case CTYPE_NOISE_SAMPLE: {
        if (env->mc < MC_1_18) return 0;    /* q448: no climate noise before 1.18 */
        /* F_NOISE_SAMPLE exact : Monte-Carlo sur un paramètre climatique avec
         * coverage/confidence (réplique search.cpp). Bien plus sélectif que
         * l'ancien mapping "∃ un point" — c'est ce qui permet de rejeter la
         * quasi-totalité des graines AVANT le spawn coûteux. */
        if (c->confidence <= 0 || c->confidence >= 1) return 0;
        if (c->coverage  <= 0 || c->coverage  >  1) return 0;
        int para = c->climate_para;
        if (para < 0 || para >= NP_MAX) return 0;
        int nmax = c->climate_nmax;
        /* Climate noise from the per-(para, nmax) cache, like the climate
         * conditions — NOT re-seeded into env->g.bn: that turned the biome
         * generator into a single-parameter noise (nptype = para), and every
         * biome condition evaluated later for the same seed (a biome sample
         * under a spiral, at the next positions) read wrong biomes. Seen on
         * « large cherry islands »: 0 results, 3 of cubiomes-viewer's seeds
         * rejected (their cherry grove was found only at the ~50 000th spiral
         * position, after many noise samples). */
        (void)nmax;
        const DoublePerlinNoise *ndp = clim_dp_c(env, c, para);
        int s_shift = 2;  /* scale 4, comme CV (s=2) */
        Range r;
        r.scale = 1 << s_shift;
        r.x = x1 >> s_shift; r.z = z1 >> s_shift;
        /* cubiomes-viewer extent (x2>>s)-(x1>>s)+1 — was ((x2-x1)>>s)+1,
         * one cell off whenever x1 is not on the grid */
        r.sx = (x2 >> s_shift) - r.x + 1; if (r.sx < 1) r.sx = 1;
        r.sz = (z2 >> s_shift) - r.z + 1; if (r.sz < 1) r.sz = 1;
        r.y = c->biome_y >> 2; r.sy = 1;
        MonteNoiseData d;
        d.dp = ndp;
        d.para = para;
        d.vmin = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
        d.vmax = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
        d.invert = c->climate_invert;
        d.xsum = d.zsum = d.n = 0;
        d.at_x = at_x; d.at_z = at_z; d.rmax_sq = rmax_sq;
        d.out = env->sample_out; d.nout = &env->sample_n; d.cap = env->sample_cap;
        env->sample_out = NULL;           /* one call only (not the children) */
        uint64_t rng; setSeed(&rng, env->seed);
        int ok = monteCarloBiomes(&env->g, r, &rng, c->coverage, c->confidence,
                                    monte_noise_eval, &d) == 1;
        if (!ok) return 0;
        int32_t ox = cx_def, oz = cz_def;
        /* cubiomes-viewer: mean of the sampled 1:4 cells, +2 = cell centre */
        if (d.n > 0) { ox = (int32_t)(d.xsum/d.n) + 2; oz = (int32_t)(d.zsum/d.n) + 2; }
        env_push(env, cond_idx, ox, oz);
        return 1; }

    case CTYPE_CLIMATE_MINMAX: {
        if (env->mc < MC_1_18) return 0;    /* q448: no climate noise before 1.18 */
        int para = c->climate_para;
        if (para < 0 || para >= NP_MAX) return 0;
        int nmax = c->climate_nmax;
        /* Cache lookup multi-nmax : on garde un slot par nmax distinct, donc
         * alterner nmax=1/2/full sur le même para ne casse plus le cache. */
        const DoublePerlinNoise *cdp = clim_dp_c(env, c, para);
        (void)nmax;
        int rx = x1 >> 2, rz = z1 >> 2;
        int rw = (x2 >> 2) - rx + 1; if (rw < 1) rw = 1;   /* viewer extent */
        int rh = (z2 >> 2) - rz + 1; if (rh < 1) rh = 1;
        double vmin = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
        double vmax = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
        int loc_min = (c->climate_mode & 1);
        int loc_max = (c->climate_mode & 2);

        /* ── Fast-path point unique (rw==rh==1) ──────────────────────────────
         * Cas ultra-fréquent (la plupart des conditions climat de session sont
         * des points), notamment la condition racine évaluée sur 100% des
         * graines. On évite tout l'appareillage getParaRange/min-max : un seul
         * sampleDoublePerlin suffit. evalmin == evalmax == p pour un point. */
        if (rw == 1 && rh == 1) {
            /* getParaRange applique un facteur ×10000 sur l'échantillon avant
             * de le comparer aux bornes ; on reproduit exactement la même
             * convention ici pour rester bit-identique au chemin général. */
            double p = sampleDoublePerlinScattered(cdp, rx, 0, rz) * 10000.0;
            int pass1;
            if (c->climate_invert) pass1 = !(p > vmin && p < vmax);
            else                   pass1 =  (p >= vmin && p <= vmax);
            if (!pass1) return 0;
            env_push(env, cond_idx, rx << 2, rz << 2);
            return 1;
        }

        /* ── Early-exit sur grande zone ──────────────────────────────────────
         * Balayer 1M+ de points pour le min/max EXACT est ruineux (260µs+).
         * Pour les cas simples non-invertis sur une seule borne, on n'a pas
         * besoin du min/max exact — juste de savoir si la condition tient :
         *   - locate MIN + test UPPER (mode 9) : passe ssi ∃ point ≤ vmax
         *     (le min de la zone ≤ vmax). Dès qu'un point ≤ vmax est vu → OK.
         *   - locate MIN + test LOWER : passe ssi TOUT point ≥ vmin (min ≥ vmin).
         *     Dès qu'un point < vmin est vu → échec.
         *   - locate MAX + test LOWER (mode 6) : passe ssi ∃ point ≥ vmin.
         *   - locate MAX + test UPPER : passe ssi TOUT point ≤ vmax.
         * Ces tests exacts s'arrêtent au premier point décisif. On garde la
         * position de ce point comme résultat (suffisant pour les conditions
         * de localisation imbriquées). Le balayage complet n'est conservé que
         * pour les cas ambigus (deux bornes, inversion, petite zone). */
        int single_min_upper = (!c->climate_invert && loc_min && !loc_max
                                 && (c->climate_mode & 8) && !(c->climate_mode & 4));
        int single_min_lower = (!c->climate_invert && loc_min && !loc_max
                                 && (c->climate_mode & 4) && !(c->climate_mode & 8));
        int single_max_lower = (!c->climate_invert && loc_max && !loc_min
                                 && (c->climate_mode & 4) && !(c->climate_mode & 8));
        int single_max_upper = (!c->climate_invert && loc_max && !loc_min
                                 && (c->climate_mode & 8) && !(c->climate_mode & 4));
        int big = (rw * rh) > 256;
        /* Si la condition a des enfants qui héritent de sa position (ex. height
         * sous un Locate W), l'early-exit pousserait le 1er point trouvé au lieu
         * du min/max EXACT (≠ cubiomes). On ne prend le raccourci que sans enfant. */
        int has_children = 0;
        if (env->co && env->co->ready && cond_idx >= 0 && cond_idx < KIDS_MAXN)
            has_children = (env->co->n_kids[cond_idx] > 0);
        if (env->single_eval)
            has_children = 1;
        if (big && !has_children &&
                   (single_min_upper || single_min_lower ||
                    single_max_lower || single_max_upper)) {
            /* Sous-échantillonnage adaptatif avec GARANTIE D'EXACTITUDE.
             * Le sous-échantillonnage seul pourrait rater un extremum entre deux
             * points (faux négatif/positif). Pour ne JAMAIS perdre d'efficacité :
             *  - mode "∃" (min_upper / max_lower) : on cherche un point décisif
             *    par sous-échantillonnage (rapide quand il existe, cas fréquent).
             *    Si AUCUN point sous-échantillonné ne décide, on retombe sur le
             *    balayage exact pour trancher → résultat identique au brute-force.
             *  - mode "∀" (min_lower / max_upper) : un sous-échantillon qui voit
             *    une violation rejette vite ; sinon balayage exact pour confirmer.
             * Ainsi la sortie est toujours exacte, et on gagne sur le cas commun. */
            int step_x = (rw > 64) ? (rw / 64) : 1;
            int step_z = (rh > 64) ? (rh / 64) : 1;
            const DoublePerlinNoise *dp = cdp;
            int found_x = rx, found_z = rz;
            int decided = 0, satisfied = 0;
            int exists_mode = (single_min_upper || single_max_lower);
            for (int dz = 0; dz < rh && !decided; dz += step_z) {
                for (int dx = 0; dx < rw; dx += step_x) {
                    if (rmax_sq && !cell_in_disk(rx+dx, rz+dz, 4, at_x, at_z, rmax_sq))
                        continue;                  /* q440: outside the disk */
                    double p = sampleDoublePerlinScattered(dp, rx+dx, 0, rz+dz) * 10000.0;
                    int point_ok;
                    if (single_min_upper)      point_ok = (p <= vmax);
                    else if (single_min_lower) point_ok = (p >= vmin);
                    else if (single_max_lower) point_ok = (p >= vmin);
                    else                       point_ok = (p <= vmax);
                    if (exists_mode) {
                        if (point_ok) { satisfied=1; decided=1; found_x=rx+dx; found_z=rz+dz; break; }
                    } else {
                        if (!point_ok) { satisfied=0; decided=1; found_x=rx+dx; found_z=rz+dz; break; }
                    }
                }
            }
            if (decided) {
                if (!satisfied) return 0;
                env_push(env, cond_idx, found_x << 2, found_z << 2);
                return 1;
            }
            /* Indécis par sous-échantillonnage → balayage EXACT pour trancher.
             * (Cas minoritaire : ~quelques % des seeds, donc coût amorti.) */
            TrackMM info2;
            info2.vmin = +INFINITY; info2.vmax = -INFINITY;
            info2.xmin = rx; info2.zmin = rz; info2.xmax = rx; info2.zmax = rz;
            double pl = +INFINITY, ph = -INFINITY;
            double *pmn = loc_min ? &pl : NULL;
            double *pmx = loc_max ? &ph : NULL;
            if (rmax_sq)                           /* q440: radius = the disk */
                getParaRangeDisk(dp, pmn, pmx, rx, rz, rw, rh, at_x, at_z, rmax_sq,
                                 &info2, f_track_mm);
            else
                getParaRange(dp, pmn, pmx, rx, rz, rw, rh, &info2, f_track_mm);
            double em = loc_min ? info2.vmin : info2.vmax;
            double eM = loc_max ? info2.vmax : info2.vmin;
            if (!(em >= vmin && eM <= vmax)) return 0;
            int32_t ox2 = loc_min ? (info2.xmin << 2) : (info2.xmax << 2);
            int32_t oz2 = loc_min ? (info2.zmin << 2) : (info2.zmax << 2);
            env_push(env, cond_idx, ox2, oz2);
            return 1;
        }
        /* ── Cas général : balayage exact (petite zone ou test bilatéral) ── */
        TrackMM info;
        info.vmin = +INFINITY; info.vmax = -INFINITY;
        info.xmin = rx; info.zmin = rz; info.xmax = rx; info.zmax = rz;
        double p_lo = +INFINITY, p_hi = -INFINITY;
        double *p_min = loc_min ? &p_lo : NULL;
        double *p_max = loc_max ? &p_hi : NULL;
        if (rmax_sq)                               /* q440: radius = the disk */
            getParaRangeDisk(cdp, p_min, p_max, rx, rz, rw, rh, at_x, at_z, rmax_sq,
                             &info, f_track_mm);
        else
            getParaRange(cdp, p_min, p_max,
                          rx, rz, rw, rh, &info, f_track_mm);
        double evalmin = loc_min ? info.vmin : info.vmax;
        double evalmax = loc_max ? info.vmax : info.vmin;
        int pass;
        if (c->climate_invert) pass = !(evalmin > vmin && evalmax < vmax);
        else                   pass =  (evalmin >= vmin && evalmax <= vmax);
        if (!pass) return 0;
        int32_t ox, oz;
        if (c->climate_mode & 1) {
            ox = info.xmin << 2; oz = info.zmin << 2;
        } else {
            ox = info.xmax << 2; oz = info.zmax << 2;
        }
        env_push(env, cond_idx, ox, oz);
        return 1; }

    case CTYPE_CLIMATE_NOISE: {
        if (env->mc < MC_1_18) return 0;    /* q448: no climate noise before 1.18 */
        /* exactly cubiomes-viewer F_CLIMATE_NOISE: EXACT min / max of each
         * constrained parameter over the area (getParaRange; aborts as soon as
         * a value leaves the exclusion bounds), full octaves (CV reads the
         * fully seeded generator, whatever the octave setting). Before: a
         * sub-sampled grid (1 cell in N) → extremes missed → CV results lost. */
        static const int order[] = {0, 1, 5, 3, 2};
        int rx = x1 >> 2, rz = z1 >> 2;
        int rw = (x2 >> 2) - rx + 1; if (rw < 1) rw = 1;   /* viewer extent */
        int rh = (z2 >> 2) - rz + 1; if (rh < 1) rh = 1;
        const int INT_MIN_V = -2147483647 - 1;
        const int INT_MAX_V = 2147483647;
        for (int j = 0; j < 5; j++) {
            int i = order[j];
            if (c->cn_ok_lo[i] == INT_MIN_V && c->cn_ok_hi[i] == INT_MAX_V &&
                c->cn_ex_lo[i] == INT_MIN_V && c->cn_ex_hi[i] == INT_MAX_V)
                continue;
            const DoublePerlinNoise *ndp = clim_dp(env, i, -1);
            double pmin, pmax;
            Confine cf = { (double)c->cn_ex_lo[i], (double)c->cn_ex_hi[i] };
            int out = rmax_sq                   /* q440: radius = the disk */
                ? getParaRangeDisk(ndp, &pmin, &pmax, rx, rz, rw, rh, at_x, at_z,
                                   rmax_sq, &cf, f_confine)
                : getParaRange(ndp, &pmin, &pmax, rx, rz, rw, rh, &cf, f_confine);
            if (out)
                return 0;                       /* left the exclusion bounds */
            if (pmin > (double)c->cn_ok_hi[i] || pmax < (double)c->cn_ok_lo[i]) return 0;
            if (pmin < (double)c->cn_ex_lo[i] || pmax > (double)c->cn_ex_hi[i]) return 0;
        }
        env_push(env, cond_idx, cx_def, cz_def);
        return 1; }

    case CTYPE_HEIGHT: {
        if (env->mc < MC_1_18) return 0;    /* q449: mapApproxHeight is 1.18+ only */
        if (!env->sn_ow_ready) {
            initSurfaceNoise(&env->sn_ow, DIM_OVERWORLD, env->seed);
            env->sn_ow_ready = 1;
        }
        env_set_dim(env, DIM_OVERWORLD);
        /* mapApproxHeight (MC 1.18+) exige un générateur de bruit COMPLÈTEMENT
         * initialisé (g.bn.nptype == -1). Une condition climat/noise antérieure
         * peut l'avoir laissé sur un para précis → mapApproxHeight retourne 1
         * sans calculer et y reste 0. On force applySeed si nécessaire. */
        if (env->g.bn.nptype != -1) {
            applySeed(&env->g, DIM_OVERWORLD, env->seed);
            env->current_dim = DIM_OVERWORLD;
            env->gbn_seed = ~0ULL;
            env->gbn_nmax = -999;
        }
        /* (q449) SSA's Approx Y (as the Python evaluator / the condition's
         * description): a grid over the disk of radius r around « at » (the
         * parent's position + the condition's at offset, the centre of its box);
         * passes when ANY sampled block's approximate Y meets the test, its
         * position is the first such block. Before: one point only, at the
         * parent's position (cubiomes-viewer F_HEIGHT) — « at » and the radius
         * were ignored by the search while the detail view used them. */
        int64_t hcx = (int64_t)at_x + (((int64_t)c->x1 + c->x2) >> 1);
        int64_t hcz = (int64_t)at_z + (((int64_t)c->z1 + c->z2) >> 1);
        int64_t hr = c->rmax > 0 ? c->rmax - 1 : (((int64_t)c->x2 - c->x1) >> 1);
        if (hr < 0) hr = 0;
        int64_t hstep = hr <= 0 ? 1 : (2 * hr) / 24 + 1;
        int hit = 0; int32_t hx = (int32_t)hcx, hz = (int32_t)hcz;
        for (int64_t sz = hcz - hr; sz <= hcz + hr && !hit; sz += hstep) {
            for (int64_t sx = hcx - hr; sx <= hcx + hr; sx += hstep) {
                if (hr > 0 && (sx - hcx) * (sx - hcx) + (sz - hcz) * (sz - hcz) > hr * hr)
                    continue;
                float y = 0.f;
                mapApproxHeight(&y, NULL, &env->g, &env->sn_ow,
                                (int)(sx >> 2), (int)(sz >> 2), 1, 1);
                int in = (y >= c->height_ymin && y <= c->height_ymax);
                if (c->height_invert ? !in : in) {
                    hit = 1; hx = (int32_t)sx; hz = (int32_t)sz;
                    break;
                }
            }
        }
        if (!hit) return 0;
        env_push(env, cond_idx, hx, hz);
        return 1; }

    case CTYPE_CRUNCHINESS: {
        if (!test_crunchiness(env, c)) return 0;
        env_push(env, cond_idx, cx_def, cz_def);
        return 1; }

    default:
        return 0;
    }
}

/* ═══════════════════════════════════════════════════════════════════════════
 * eval_node — evaluate condition + recurse into AND-children
 * ═══════════════════════════════════════════════════════════════════════════ */
static int eval_node_impl(SsaEnv *env, const SsaCond *conds, int n_conds,
                           CondCache *caches, int cond_1idx, int32_t at_x, int32_t at_z);
static int eval_node_impl0(SsaEnv *env, const SsaCond *conds, int n_conds,
                           CondCache *caches, int cond_1idx, int32_t at_x, int32_t at_z);

/* explain (08/10): a node evaluated again (next spiral cell, next structure
 * instance...) or failing must not leave the positions of an EARLIER attempt
 * in its subtree: the UI centred the map on such a stale position (results
 * "teleporting" to the wrong place). The search never reads them. */
static void explain_clear_subtree(SsaEnv *env, int idx, int depth)
{
    if (idx <= 0 || idx > MAX_CONDS || depth > MAX_CONDS) return;
    env->positions[idx].valid = 0;
    if (!env->co || idx >= KIDS_MAXN) return;
    int nk = env->co->n_kids[idx];
    for (int k = 0; k < nk && k < MAX_CONDS; k++)
        explain_clear_subtree(env, env->co->kids[idx][k], depth + 1);
}

static int eval_node(SsaEnv *env, const SsaCond *conds, int n_conds,
                      CondCache *caches,
                      int cond_1idx, int32_t at_x, int32_t at_z)
{
    if (env->explain) {
        explain_clear_subtree(env, cond_1idx, 0);
        int r0 = eval_node_impl0(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
        if (!r0) explain_clear_subtree(env, cond_1idx, 0);
        return r0;
    }
    return eval_node_impl0(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
}

static int eval_node_impl0(SsaEnv *env, const SsaCond *conds, int n_conds,
                           CondCache *caches,
                           int cond_1idx, int32_t at_x, int32_t at_z)
{
    SsaProf *pf = env->prof;
    int i = cond_1idx - 1;
    if (!pf || i < 0 || i >= MAX_CONDS)
        return eval_node_impl(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
    if (pf->reach_stamp[i] != pf->stamp) { pf->reach_stamp[i] = pf->stamp; pf->reached[i]++; }
    int r;
    if (pf->timing) {
        uint64_t saved = pf->child_ticks;
        pf->child_ticks = 0;
        uint64_t t0 = SSA_TICKS();
        r = eval_node_impl(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
        uint64_t el = SSA_TICKS() - t0;
        pf->ticks[i] += el > pf->child_ticks ? el - pf->child_ticks : 0;
        pf->child_ticks = saved + el;
    } else {
        r = eval_node_impl(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
    }
    if (r && pf->pass_stamp[i] != pf->stamp) { pf->pass_stamp[i] = pf->stamp; pf->passed[i]++; }
    return r;
}

static int eval_node_impl(SsaEnv *env, const SsaCond *conds, int n_conds,
                           CondCache *caches,
                           int cond_1idx, int32_t at_x, int32_t at_z)
{
    /* The Python build_ssacond_array() ensures cond_idx values are
     * contiguous 1..n, so cond_1idx-1 is a direct array index. */
    int idx0 = cond_1idx - 1;
    if (idx0 < 0 || idx0 >= n_conds) return 1;
    const SsaCond *c = &conds[idx0];
    /* Defensive: if the array isn't actually sequential (e.g. native SSA
     * conditions without explicit saves), fall back to linear search. */
    if (c->cond_idx != cond_1idx) {
        idx0 = -1;
        for (int i = 0; i < n_conds; i++) {
            if (conds[i].cond_idx == cond_1idx) { idx0 = i; break; }
        }
        if (idx0 < 0) return 1;
        c = &conds[idx0];
    }

    int parent_idx = c->parent_idx;

    /* Structure WITH dependent conditions — cubiomes-viewer semantics (BR_CLUST):
     *   instances == 1 : every instance is tried, the children must all pass
     *                    around ONE of them (OR over instances);
     *   instances  > 1 : the children are tested around the centroid of all the
     *                    instances found in the area.
     * (Before: only the first instance found was tried → missed seeds.) */
    if ((c->ctype == CTYPE_STRUCTURE_OW || c->ctype == CTYPE_STRUCTURE_NETHER
         || c->ctype == CTYPE_STRUCTURE_END) && !c->exclude) {
        const int *kids; int nk;
        int kids_fb[MAX_CONDS];
        if (env->co && env->co->ready
            && cond_1idx >= 0 && cond_1idx < KIDS_MAXN) {
            nk = env->co->n_kids[cond_1idx];
            kids = env->co->kids[cond_1idx];
        } else {
            int fn = 0;
            for (int i = 0; i < n_conds; i++)
                if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx
                    && conds[i].cond_idx != cond_1idx)
                    kids_fb[fn++] = conds[i].cond_idx;
            kids = kids_fb; nk = fn;
        }
        if (nk > 0) {
            SsaPos sv = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx]
                                                  : env->positions[0];
            if (parent_idx <= MAX_CONDS) env_push(env, parent_idx, at_x, at_z);
            int min_count = c->min_count <= 0 ? 1 : c->min_count;
            int res = 0;
            if (min_count == 1) {
                /* up to 4096 instances, as cubiomes-viewer (MAX_INSTANCES);
                 * before: 64 → on a large area only the first 64 villages were
                 * tried as anchors for the dependent conditions */
                Pos *inst = (Pos *)malloc(sizeof(Pos) * STRUCT_SPLIT_MAX);
                if (!inst) { if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv; return 0; }
                int n = struct_collect(env, c, cond_1idx, caches, at_x, at_z,
                                       inst, STRUCT_SPLIT_MAX, STRUCT_SPLIT_MAX, NULL, NULL);
                prof_check(env, cond_1idx, n > 0);
                if (n > STRUCT_SPLIT_MAX) n = STRUCT_SPLIT_MAX;
                for (int k = 0; k < n && !res; k++) {
                    env_push(env, cond_1idx, inst[k].x, inst[k].z);
                    int ok = 1;
                    for (int i = 0; i < nk && ok; i++)
                        if (!eval_node(env, conds, n_conds, caches, kids[i],
                                       inst[k].x, inst[k].z))
                            ok = 0;
                    if (ok) res = 1;
                }
                free(inst);
            } else {
                Pos first; int64_t xs = 0, zs = 0;
                int n = struct_collect(env, c, cond_1idx, caches, at_x, at_z,
                                       &first, 1, 0, &xs, &zs);
                prof_check(env, cond_1idx, n >= min_count);
                if (n >= min_count) {
                    int32_t cx = (int32_t)(xs / n), cz = (int32_t)(zs / n);
                    env_push(env, cond_1idx, cx, cz);
                    res = 1;
                    for (int i = 0; i < nk && res; i++)
                        if (!eval_node(env, conds, n_conds, caches, kids[i], cx, cz))
                            res = 0;
                }
            }
            if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
            return res;
        }
    }

    /* slime / mineshaft / biome centre / stronghold with dependent
     * conditions: cubiomes-viewer BR_CLUST semantics (see clust_node) */
    if (c->ctype == CTYPE_SLIME || c->ctype == CTYPE_MINESHAFT || c->ctype == CTYPE_FEATURE116
        || c->ctype == CTYPE_BIOME_CENTER || c->ctype == CTYPE_STRONGHOLD) {
        const int *kids; int nk;
        int kids_fb[MAX_CONDS];
        if (env->co && env->co->ready
            && cond_1idx >= 0 && cond_1idx < KIDS_MAXN) {
            nk = env->co->n_kids[cond_1idx];
            kids = env->co->kids[cond_1idx];
        } else {
            int fn = 0;
            for (int i = 0; i < n_conds; i++)
                if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx
                    && conds[i].cond_idx != cond_1idx)
                    kids_fb[fn++] = conds[i].cond_idx;
            kids = kids_fb; nk = fn;
        }
        if (nk > 0) {
            SsaPos sv = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx]
                                                  : env->positions[0];
            if (parent_idx <= MAX_CONDS) env_push(env, parent_idx, at_x, at_z);
            int r = clust_node(env, conds, n_conds, caches, c, cond_1idx, at_x, at_z, kids, nk);
            if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
            return r;
        }
    }

    /* Biome / noise sample with « Yield individual samples » and dependent
     * conditions — cubiomes-viewer BR_SPLIT with count == 1: each accepted
     * sample position is an instance; the children must all pass around ONE
     * of them (OR over the samples, in sampling order, up to 4096). Without
     * the option, the children are tested at the centre of the samples
     * (general path below, like cubiomes-viewer count != 1). */
    if ((c->ctype == CTYPE_BIOME_SAMPLE || c->ctype == CTYPE_NOISE_SAMPLE)
        && c->yield_samples) {
        const int *kids; int nk;
        int kids_fb[MAX_CONDS];
        if (env->co && env->co->ready
            && cond_1idx >= 0 && cond_1idx < KIDS_MAXN) {
            nk = env->co->n_kids[cond_1idx];
            kids = env->co->kids[cond_1idx];
        } else {
            int fn = 0;
            for (int i = 0; i < n_conds; i++)
                if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx
                    && conds[i].cond_idx != cond_1idx)
                    kids_fb[fn++] = conds[i].cond_idx;
            kids = kids_fb; nk = fn;
        }
        if (nk > 0) {
            enum { YIELD_MAX = 4096 };      /* cubiomes-viewer MAX_INSTANCES */
            Pos *inst = (Pos *)malloc(sizeof(Pos) * YIELD_MAX);
            if (!inst) return 0;
            SsaPos sv = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx]
                                                  : env->positions[0];
            if (parent_idx <= MAX_CONDS) env_push(env, parent_idx, at_x, at_z);
            env->sample_out = inst; env->sample_cap = YIELD_MAX; env->sample_n = 0;
            int r = eval_condition(env, c, cond_1idx, at_x, at_z, conds, n_conds, caches);
            prof_check(env, cond_1idx, r);
            env->sample_out = NULL;
            int n = env->sample_n;
            int res = 0;
            if (r) {
                for (int k = 0; k < n && !res; k++) {
                    env_push(env, cond_1idx, inst[k].x, inst[k].z);
                    int ok = 1;
                    for (int i = 0; i < nk && ok; i++)
                        if (!eval_node(env, conds, n_conds, caches, kids[i],
                                       inst[k].x, inst[k].z))
                            ok = 0;
                    if (ok) res = 1;
                }
            }
            free(inst);
            if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
            return res;
        }
    }

    /* Court-circuit early : pour un nœud non-spiral et non-logique, on évalue
     * d'abord SA propre condition. Si elle échoue (cas fréquent — ex. la racine
     * climat rejette ~75% des graines), on retourne immédiatement sans collecter
     * ni trier les enfants. Les logiques (OR/NOT) gèrent leurs enfants
     * elles-mêmes dans eval_condition, donc on les laisse au chemin général. */
    /* CTYPE_STRONGHOLD est exclu du court-circuit : quand il a des enfants, on
     * itère l'anneau des strongholds et on évalue les enfants PAR stronghold
     * (linking joint — le village doit être près du MÊME stronghold), comme le
     * spiral. Il tombe donc dans le bloc général plus bas. */
    if (c->ctype != CTYPE_SPIRAL && c->ctype != CTYPE_LOGIC_OR
        && c->ctype != CTYPE_LOGIC_NOT && c->ctype != CTYPE_STRONGHOLD) {
        SsaPos sv = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx]
                                              : env->positions[0];
        if (parent_idx <= MAX_CONDS) env_push(env, parent_idx, at_x, at_z);
        int r = eval_condition(env, c, cond_1idx, at_x, at_z,
                                conds, n_conds, caches);
        prof_check(env, cond_1idx, r);
        if (!r) {
            if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
            return 0;
        }
        /* La condition passe : évaluer les enfants (AND). On itère directement
         * sur le tableau d'ordre précalculé (pas de copie locale). */
        const int *kids; int nk;
        int kids_fallback[MAX_CONDS];
        if (env->co && env->co->ready
            && cond_1idx >= 0 && cond_1idx < KIDS_MAXN) {
            nk = env->co->n_kids[cond_1idx];
            kids = env->co->kids[cond_1idx];
        } else {
            int fn = 0;
            for (int i = 0; i < n_conds; i++)
                if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx
                    && conds[i].cond_idx != cond_1idx)
                    kids_fallback[fn++] = conds[i].cond_idx;
            kids = kids_fallback; nk = fn;
        }
        int res = 1;
        if (nk > 0) {
            int32_t child_x = at_x, child_z = at_z;
            if (cond_1idx < MAX_CONDS && env->positions[cond_1idx].valid) {
                child_x = env->positions[cond_1idx].x;
                child_z = env->positions[cond_1idx].z;
            }
            for (int i = 0; i < nk && res; i++)
                if (!eval_node(env, conds, n_conds, caches, kids[i],
                                child_x, child_z))
                    res = 0;
        }
        if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
        return res;
    }

    int children[MAX_CONDS], n_children = 0;
    /* Ordre des enfants : utilise le cache précalculé si disponible (évite le
     * tri O(n²) récursif par graine), sinon collecte simple en fallback. */
    if (env->co && env->co->ready
        && cond_1idx >= 0 && cond_1idx < KIDS_MAXN) {
        n_children = env->co->n_kids[cond_1idx];
        for (int i = 0; i < n_children; i++)
            children[i] = env->co->kids[cond_1idx][i];
    } else {
        for (int i = 0; i < n_conds; i++) {
            if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx
                && conds[i].cond_idx != cond_1idx)  /* anti-cycle */
                children[n_children++] = conds[i].cond_idx;
        }
        for (int a = 1; a < n_children; a++) {
            int key = children[a];
            int64_t kc = order_cost(conds, n_conds, key);
            int b = a - 1;
            while (b >= 0 && order_cost(conds, n_conds, children[b]) > kc) {
                children[b+1] = children[b]; b--;
            }
            children[b+1] = key;
        }
    }

    /* Fast-path : feuille non-spiral sans enfant (cas le plus fréquent — un
     * climat terminal). On évite la machinerie de récursion ; eval_condition
     * gère lui-même son env_push de position. */
    if (n_children == 0 && c->ctype != CTYPE_SPIRAL) {
        SsaPos sv = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx]
                                              : env->positions[0];
        if (parent_idx <= MAX_CONDS) env_push(env, parent_idx, at_x, at_z);
        int r = eval_condition(env, c, cond_1idx, at_x, at_z,
                                conds, n_conds, caches);
        prof_check(env, cond_1idx, r);
        if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
        return r;
    }

    SsaPos saved = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx]
                                              : env->positions[0];
    env_push(env, parent_idx, at_x, at_z);
    int result = 0;

    if (c->ctype == CTYPE_SPIRAL) {
        int step = c->step > 0 ? c->step : 512;
        int32_t bx1, bz1, bx2, bz2; int64_t rmax_sq = 0;
        if (c->rmax > 0) {
            int32_t rb = c->rmax - 1;
            bx1 = at_x - rb; bz1 = at_z - rb;
            bx2 = at_x + rb; bz2 = at_z + rb;
            rmax_sq = (int64_t)rb*rb + 1;
        } else {
            bx1 = at_x + c->x1; bz1 = at_z + c->z1;
            bx2 = at_x + c->x2; bz2 = at_z + c->z2;
        }
        SpiralIter it;
        /* (q446) « Grid: on the reference »: reference + n × step */
        spiral_init(&it, bx1, bz1, bx2, bz2, step, rmax_sq, at_x, at_z,
                    c->spiral_rel ? at_x : 0, c->spiral_rel ? at_z : 0);
        int32_t gx, gz;
        int spiral_guard = 0;
        /* (19/10) the positions kept by the GPU only (already in spiral order) */
        const int use_cand = (env->cand_xz && env->cand_node == cond_1idx);
        int cand_k = 0;
        while (use_cand ? (cand_k < env->cand_n
                           ? (gx = env->cand_xz[2*cand_k], gz = env->cand_xz[2*cand_k+1],
                              cand_k++, 1) : 0)
                        : spiral_next(&it, &gx, &gz)) {
            /* Arrêt réactif : une spirale fine sur une grande zone peut itérer
             * des dizaines de milliers de points ; on vérifie le drapeau Stop
             * périodiquement pour ne pas bloquer l'arrêt sur une seule seed. */
            if (env->stop_flag && ((++spiral_guard & 63) == 0) && *env->stop_flag)
                break;
            env_push(env, cond_1idx, gx, gz);
            int all_ok = 1;
            for (int i = 0; i < n_children && all_ok; i++)
                if (!eval_node(env, conds, n_conds, caches, children[i], gx, gz))
                    all_ok = 0;
            if (all_ok) { result = 1; break; }
        }
    } else if (c->ctype == CTYPE_STRONGHOLD) {
        /* Anneau de strongholds comme ANCRE : on évalue les enfants PAR
         * stronghold de la zone, comme le spiral. Pass si UN stronghold a TOUS
         * ses enfants satisfaits (ex. « un village à côté de CE stronghold »).
         * On pousse la position de ce stronghold → les enfants s'y relient, et
         * le post-filtre Python (yeux) sait quel stronghold vérifier. */
        int max_ring = 0;
        if (stronghold_ring_check(env->mc, at_x, at_z, c, &max_ring)) {
            int32_t sx1, sz1, sx2, sz2; int64_t srmax = 0;
            if (c->rmax > 0) {
                int32_t rb = c->rmax - 1;
                sx1 = at_x - rb; sz1 = at_z - rb;
                sx2 = at_x + rb; sz2 = at_z + rb;
                srmax = (int64_t)rb*rb + 1;
            } else {
                sx1 = at_x + c->x1; sz1 = at_z + c->z1;
                sx2 = at_x + c->x2; sz2 = at_z + c->z2;
            }
            env_set_dim(env, DIM_OVERWORLD);
            StrongholdIter it;
            initFirstStronghold(&it, env->mc, env->seed);
            int sh_guard = 0;
            while (nextStronghold(&it, &env->g) > 0) {
                if (env->stop_flag && ((++sh_guard & 63) == 0) && *env->stop_flag)
                    break;
                int32_t spx = it.pos.x, spz = it.pos.z;
                int inside;
                if (srmax) {
                    int64_t dx = spx - at_x, dz = spz - at_z;
                    inside = (dx*dx + dz*dz < srmax);
                } else {
                    inside = (spx >= sx1 && spx <= sx2 && spz >= sz1 && spz <= sz2);
                }
                if (inside) {
                    env_push(env, cond_1idx, spx, spz);
                    int all_ok = 1;
                    for (int i = 0; i < n_children && all_ok; i++)
                        if (!eval_node(env, conds, n_conds, caches,
                                        children[i], spx, spz))
                            all_ok = 0;
                    if (all_ok) { result = 1; break; }
                }
                if (it.ringnum > max_ring) break;
            }
        }
    } else {
        result = eval_condition(env, c, cond_1idx, at_x, at_z,
                                 conds, n_conds, caches);
        if (result && c->ctype != CTYPE_LOGIC_OR && c->ctype != CTYPE_LOGIC_NOT) {
            int32_t child_x = at_x, child_z = at_z;
            if (cond_1idx < MAX_CONDS && env->positions[cond_1idx].valid) {
                child_x = env->positions[cond_1idx].x;
                child_z = env->positions[cond_1idx].z;
            }
            for (int i = 0; i < n_children && result; i++)
                if (!eval_node(env, conds, n_conds, caches, children[i],
                                child_x, child_z))
                    result = 0;
        }
    }

    if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = saved;
    return result;
}


/* ═══════════════════════════════════════════════════════════════════════════
 * BR_CLUST conditions WITH dependent conditions (slime, mineshaft, biome
 * center, stronghold) — exactly cubiomes-viewer _testTreeAt / testCondAt:
 *   count == 1 : every instance of the area is an anchor, in CV's order and at
 *                CV's position (slime: chunk corner; mineshaft: chunk corner,
 *                x-major; biome center: the first centre only; stronghold:
 *                each stronghold) → the children must all pass around ONE (OR)
 *   count != 1 : the children are tested ONCE, around CV's average position
 *                (all instances of the area; exclusion (0): the area centre)
 * Before: the first instance (or the mean of the first `count`) was used and
 * the stronghold ignored count / exclusion → dependent conditions tested at
 * the wrong place. Returns -1 when the node type is not handled here.
 * ═══════════════════════════════════════════════════════════════════════════ */
static int clust_node(SsaEnv *env, const SsaCond *conds, int n_conds, CondCache *caches,
                      const SsaCond *c, int cond_1idx, int32_t at_x, int32_t at_z,
                      const int *kids, int nk)
{
    if (!(c->ctype == CTYPE_SLIME || c->ctype == CTYPE_MINESHAFT || c->ctype == CTYPE_FEATURE116
          || c->ctype == CTYPE_BIOME_CENTER || c->ctype == CTYPE_STRONGHOLD))
        return -1;
    int32_t x1, z1, x2, z2; int64_t rmax_sq = 0;
    if (c->rmax > 0) {
        int32_t rb = c->rmax - 1;
        x1 = at_x - rb; z1 = at_z - rb; x2 = at_x + rb; z2 = at_z + rb;
        rmax_sq = (int64_t)rb*rb + 1;
    } else {
        x1 = at_x + c->x1; z1 = at_z + c->z1; x2 = at_x + c->x2; z2 = at_z + c->z2;
    }
    int count = c->exclude ? 0 : (c->min_count <= 0 ? 1 : c->min_count);
    enum { CLUST_MAX = 4096 };
    Pos *inst = (Pos *)malloc(sizeof(Pos) * CLUST_MAX);
    if (!inst) return 0;
    int n = 0;                          /* instances (branch mode: anchors) */
    int64_t xt = 0, zt = 0;             /* sums for the average mode */
    int avg_ok = 0; int32_t ax = 0, az = 0;
    int branch = (count == 1);
    int32_t *inst_y = NULL;             /* (10/10 ter) instances with a Y (1.16 features) */
    int64_t yt = 0;

    if (c->ctype == CTYPE_SLIME) {
        int32_t cx1 = x1 >> 4, cz1 = z1 >> 4, cx2 = x2 >> 4, cz2 = z2 >> 4;
        for (int32_t rz = cz1; rz <= cz2; rz++)
            for (int32_t rx = cx1; rx <= cx2; rx++) {
                if (!is_slime_chunk(env->seed, rx, rz)) continue;
                if (c->skip_ref && rx == (at_x >> 4) && rz == (at_z >> 4)) continue;
                if (rmax_sq) {                  /* SSA radius option (CV: box only) */
                    int64_t dx = (rx << 4) + 8 - at_x, dz = (rz << 4) + 8 - at_z;
                    if (dx*dx + dz*dz >= rmax_sq) continue;
                }
                if (n < CLUST_MAX) { inst[n].x = rx << 4; inst[n].z = rz << 4; }
                xt += rx; zt += rz; n++;
            }
        if (count == 0) { avg_ok = (n == 0); ax = (x1 + x2) >> 1; az = (z1 + z2) >> 1; }
        else if (n >= count && n > 0) { avg_ok = 1; ax = (int32_t)((xt << 4) / n) + 8; az = (int32_t)((zt << 4) / n) + 8; }
    } else if (c->ctype == CTYPE_FEATURE116) {   /* (10/10) */
        if (f116_version_ok(env->mc)) {
            F116Ground gr = {NULL, NULL};
            env_set_dim(env, DIM_OVERWORLD);
            const Generator *g = &env->g;
            if (c->struct_type == 0 && c->variant_filter == VARIANT_UNDERGROUND) {
                if (!env->sn_ow_ready) { initSurfaceNoise(&env->sn_ow, DIM_OVERWORLD, env->seed); env->sn_ow_ready = 1; }
                gr.g = &env->g; gr.sn = &env->sn_ow;
            }
            SsaFeat *fb = (SsaFeat *)malloc(sizeof(SsaFeat) * CLUST_MAX);
            if (fb) {
                int m = f116_collect_x(env->seed, c, g, x1, z1, x2, z2, rmax_sq, at_x, at_z,
                                       fb, CLUST_MAX, 0, &gr, env->mc, env);
                if (m > CLUST_MAX) m = CLUST_MAX;
                inst_y = (int32_t *)malloc(sizeof(int32_t) * CLUST_MAX);
                for (int i = 0; i < m; i++) {
                    if (inst_y) inst_y[n] = fb[i].y;
                    yt += fb[i].y;
                    inst[n].x = fb[i].x; inst[n].z = fb[i].z; n++;
                    xt += fb[i].x; zt += fb[i].z;
                }
                free(fb);
            }
        }
        if (count == 0) { avg_ok = (n == 0); ax = (x1 + x2) >> 1; az = (z1 + z2) >> 1; }
        else if (n >= count && n > 0) { avg_ok = 1; ax = (int32_t)(xt / n); az = (int32_t)(zt / n); }
    } else if (c->ctype == CTYPE_MINESHAFT) {
        int m = getMineshafts(env->mc, env->seed, x1 >> 4, z1 >> 4, x2 >> 4, z2 >> 4, inst, CLUST_MAX);
        if (m > CLUST_MAX) m = CLUST_MAX;
        for (int i = 0; i < m; i++) {
            if (rmax_sq) {
                int64_t dx = inst[i].x - at_x, dz = inst[i].z - at_z;
                if (dx*dx + dz*dz >= rmax_sq) continue;
            }
            if (c->skip_ref && inst[i].x == at_x && inst[i].z == at_z) continue;
            inst[n++] = inst[i]; xt += inst[i].x; zt += inst[i].z;
        }
        if (count == 0) { avg_ok = (n == 0); ax = (x1 + x2) >> 1; az = (z1 + z2) >> 1; }
        else if (n >= count && n > 0) { avg_ok = 1; ax = (int32_t)(xt / n); az = (int32_t)(zt / n); }
    } else if (c->ctype == CTYPE_BIOME_CENTER) {
        env_set_dim(env, DIM_OVERWORLD);
        Range r;
        r.scale = 4; r.x = x1 >> 2; r.z = z1 >> 2;
        r.sx = (x2 >> 2) - r.x + 1; if (r.sx < 1) r.sx = 1;
        r.sz = (z2 >> 2) - r.z + 1; if (r.sz < 1) r.sz = 1;
        r.y = c->biome_y >> 2; r.sy = 1;
        /* CV: branch mode asks for `count` (= 1) centres; the average mode
         * for all of them; exclusion for 1 */
        /* (17/10) with a radius / « ignore the reference » the first centres
         * may be dropped below: ask for all, then (branch) keep the first
         * one that is kept — the parent position eval_condition gives too */
        int want = (rmax_sq || c->skip_ref) ? CLUST_MAX : branch ? 1 : (count == 0 ? 1 : CLUST_MAX);
        int m = getBiomeCenters(inst, NULL, want, &env->g, r, c->biome_id,
                                c->biome_min_size, c->biome_tolerance, NULL);
        if (m > want) m = want;
        if (count == 0) {
            avg_ok = (m == 0); ax = (x1 + x2) >> 1; az = (z1 + z2) >> 1; n = 0;
        } else {
            for (int i = 0; i < m; i++) {
                if (c->skip_ref && inst[i].x == at_x && inst[i].z == at_z) continue;
                if (rmax_sq) {                  /* SSA radius option */
                    int64_t dx = inst[i].x - at_x, dz = inst[i].z - at_z;
                    if (dx*dx + dz*dz >= rmax_sq) continue;
                }
                inst[n++] = inst[i]; xt += inst[i].x; zt += inst[i].z;
                if (branch) break;              /* CV: one centre in branch mode */
            }
            if (n >= count && n > 0) { avg_ok = 1; ax = (int32_t)(xt / n) + 2; az = (int32_t)(zt / n) + 2; }
        }
    } else {                                    /* CTYPE_STRONGHOLD */
        int max_ring = 0;
        ax = (x1 + x2) >> 1; az = (z1 + z2) >> 1;
        if (!stronghold_ring_check(env->mc, at_x, at_z, c, &max_ring)) {
            avg_ok = (count == 0); n = 0;
        } else {
            env_set_dim(env, DIM_OVERWORLD);
            StrongholdIter it;
            initFirstStronghold(&it, env->mc, env->seed);
            int excluded = 0;
            while (nextStronghold(&it, &env->g) > 0) {
                if (env->stop_flag && *env->stop_flag) break;
                int inside;
                if (rmax_sq) {
                    int64_t dx = it.pos.x - at_x, dz = it.pos.z - at_z;
                    inside = (dx*dx + dz*dz < rmax_sq);
                } else {
                    inside = (it.pos.x >= x1 && it.pos.x <= x2 && it.pos.z >= z1 && it.pos.z <= z2);
                }
                if (c->skip_ref && it.pos.x == at_x && it.pos.z == at_z) inside = 0;
                if (inside) {
                    if (count == 0) { excluded = 1; break; }
                    if (n < CLUST_MAX) inst[n] = it.pos;
                    xt += it.pos.x; zt += it.pos.z; n++;
                }
                if (it.ringnum > max_ring) break;
            }
            if (count == 0) avg_ok = !excluded;
            else if (n >= count && n > 0) { avg_ok = 1; ax = (int32_t)(xt / n); az = (int32_t)(zt / n); }
        }
    }

    prof_check(env, cond_1idx, branch ? n > 0 : avg_ok);
    int res = 0;
    if (branch) {
        if (n > CLUST_MAX) n = CLUST_MAX;
        for (int k = 0; k < n && !res; k++) {
            if (inst_y) env_push_y(env, cond_1idx, inst[k].x, inst_y[k], inst[k].z);
            else env_push(env, cond_1idx, inst[k].x, inst[k].z);
            int ok = 1;
            for (int i = 0; i < nk && ok; i++)
                if (!eval_node(env, conds, n_conds, caches, kids[i], inst[k].x, inst[k].z))
                    ok = 0;
            if (ok) res = 1;
        }
    } else if (avg_ok) {
        if (inst_y && n > 0) env_push_y(env, cond_1idx, ax, (int32_t)(yt / n), az);
        else env_push(env, cond_1idx, ax, az);
        res = 1;
        for (int i = 0; i < nk && res; i++)
            if (!eval_node(env, conds, n_conds, caches, kids[i], ax, az))
                res = 0;
    }
    free(inst_y);
    free(inst);
    return res;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Fast 48-bit-only position check for structure conditions.
 * Returns 1 if at least one valid structure position exists in the zone.
 * Skips biome/terrain validation (those are deferred to the full pass).
 * ═══════════════════════════════════════════════════════════════════════════ */

/* ═══════════════════════════════════════════════════════════════════════════
 * CRUNCHINESS — fast-path y_frac extraction
 *
 * This matches cubiomes' setClimateParaSeed + xPerlinInit bit-for-bit, but
 * skips the 256-entry permutation shuffle and the c (z-offset) read since
 * we only need y_frac = frac(b * 256) where b = xNextDouble().
 *
 * Saves ~95% of the time per seed vs the slow path (cubiomes initBiomeNoise
 * + setClimateParaSeed).
 * ═══════════════════════════════════════════════════════════════════════════ */

/* MD5 hashes for the 5 climate parameters.
 * md5_climate[climate][variant][0..1] where variant=0 is normal, variant=1
 * is large biomes. Weirdness has no "_large" variant, so both slots are the
 * same hash. */
static const uint64_t md5_climate[6][2][2] = {
    /* NP_TEMPERATURE */
    {{0x5c7e6b29735f0d7fULL, 0xf7d86f1bbc734988ULL},
     {0x944b0073edf549dbULL, 0x4ff44347e9d22b96ULL}},
    /* NP_HUMIDITY (vegetation) */
    {{0x81bb4d22e8dc168eULL, 0xf1c8b4bea16303cdULL},
     {0x71b8ab943dbd5301ULL, 0xbb63ddcf39ff7a2bULL}},
    /* NP_CONTINENTALNESS */
    {{0x83886c9d0ae3a662ULL, 0xafa638a61b42e8adULL},
     {0x9a3f51a113fce8dcULL, 0xee2dbd157e5dcdadULL}},
    /* NP_EROSION */
    {{0xd02491e6058f6fd8ULL, 0x4792512c94c17a80ULL},
     {0x8c984b1f8702a951ULL, 0xead7b1f92bae535fULL}},
    /* NP_SHIFT (unused) */
    {{0,0},{0,0}},
    /* NP_WEIRDNESS (ridge) — no _large variant in MC; same hash */
    {{0xefc8ef4d36102b34ULL, 0x1beeeb324a0f24eaULL},
     {0xefc8ef4d36102b34ULL, 0x1beeeb324a0f24eaULL}},
};

/* Per-octave MD5 hashes for octave_-12 .. octave_0 (13 entries).
 * Index = first_octave + 12 + i. */
static const uint64_t md5_octave_n[13][2] = {
    {0xb198de63a8012672ULL, 0x7b84cad43ef7b5a8ULL}, /* -12 */
    {0x0fd787bfbc403ec3ULL, 0x74a4a31ca21b48b8ULL}, /* -11 */
    {0x36d326eed40efeb2ULL, 0x5be9ce18223c636aULL}, /* -10 */
    {0x082fe255f8be6631ULL, 0x4e96119e22dedc81ULL}, /*  -9 */
    {0x0ef68ec68504005eULL, 0x48b6bf93a2789640ULL}, /*  -8 */
    {0xf11268128982754fULL, 0x257a1d670430b0aaULL}, /*  -7 */
    {0xe51c98ce7d1de664ULL, 0x5f9478a733040c45ULL}, /*  -6 */
    {0x6d7b49e7e429850aULL, 0x2e3063c622a24777ULL}, /*  -5 */
    {0xbd90d5377ba1b762ULL, 0xc07317d419a7548dULL}, /*  -4 */
    {0x53d39c6752dac858ULL, 0xbcd1c5a80ab65b3eULL}, /*  -3 */
    {0xb4a24d7a84e7677bULL, 0x023ff9668e89b5c4ULL}, /*  -2 */
    {0xdffa22b534c5f608ULL, 0xb9b67517d3665ca9ULL}, /*  -1 */
    {0xd50708086cef4d7cULL, 0x6e1651ecc7f43309ULL}, /*   0 */
};

/* Climate noise parameters. Amplitudes are the same in normal and large
 * biomes; only the first_octave and the hash change. */
typedef struct {
    int first_octave_normal;
    int first_octave_large;
    int n_amps;
    double amplitudes[10];
} CrunchClimateInfo;

static const CrunchClimateInfo crunch_climate_info[6] = {
    /* NP_TEMPERATURE */
    {-10, -12, 6, {1.5, 0, 1, 0, 0, 0, 0, 0, 0, 0}},
    /* NP_HUMIDITY (vegetation) */
    {-8,  -10, 6, {1, 1, 0, 0, 0, 0, 0, 0, 0, 0}},
    /* NP_CONTINENTALNESS */
    {-9,  -11, 9, {1, 1, 2, 2, 2, 1, 1, 1, 1, 0}},
    /* NP_EROSION */
    {-9,  -11, 5, {1, 1, 0, 1, 1, 0, 0, 0, 0, 0}},
    /* NP_SHIFT (unused) */
    {0,   0,   0, {0}},
    /* NP_WEIRDNESS (ridge) — same first_octave in both modes */
    {-7,  -7,  6, {1, 2, 1, 0, 0, 0, 0, 0, 0, 0}},
};

/* Compute y_frac for one octave starting from the per-stream root (xlo, xhi)
 * that has already been advanced past the per-stream "header" (the 2
 * xNextLong at the top of xOctaveInit).
 *
 * Following cubiomes xPerlinInit (only the parts we need):
 *   1. XOR root with md5_octave_n[hidx] → fresh Xoroshiro
 *   2. consume xNextDouble (= xNextLong) for `a`  (we discard)
 *   3. consume xNextLong for `b`, then b = (b >> 11) * 2^-53 * 256
 *      then y_frac = b - floor(b)
 *
 * The other RNG consumption inside xPerlinInit (c=xNextDouble + 256
 * xNextInt for the shuffle) does NOT affect this octave's y_frac and is
 * not used by subsequent octaves (each octave uses its own xor of the
 * xlo/xhi from xOctaveInit), so we can skip it.
 */
static inline float crunch_yfrac_for_octave(uint64_t root_lo, uint64_t root_hi,
                                              int hidx)
{
    Xoroshiro xr;
    xr.lo = root_lo ^ md5_octave_n[hidx][0];
    xr.hi = root_hi ^ md5_octave_n[hidx][1];
    /* skip "a" */
    xNextLong(&xr);
    /* read "b" */
    uint64_t b_raw = xNextLong(&xr);
    /* b = nextDouble * 256 = (b_raw >> 11) * 2^-53 * 256 = (b_raw >> 11) * 2^-45
     * y_frac = b - floor(b) = ((b_raw >> 11) & ((1<<45)-1)) * 2^-45
     */
    uint64_t bits45 = (b_raw >> 11) & ((1ULL << 45) - 1);
    return (float)((double)bits45 * (1.0 / (double)(1ULL << 45)));
}

/* Compute the per-octave root (xlo, xhi) for either A or B stream of a
 * given climate, after the xNextLong x2 consumption at the start of each
 * xOctaveInit call. */
static inline void crunch_stream_roots(uint64_t seed, int climate, int large,
                                        uint64_t *a_lo, uint64_t *a_hi,
                                        uint64_t *b_lo, uint64_t *b_hi)
{
    Xoroshiro pxr;
    xSetSeed(&pxr, seed);
    uint64_t xlo = xNextLong(&pxr);
    uint64_t xhi = xNextLong(&pxr);
    int v = large ? 1 : 0;
    /* noise_random = (xlo ^ climate_lo, xhi ^ climate_hi) */
    pxr.lo = xlo ^ md5_climate[climate][v][0];
    pxr.hi = xhi ^ md5_climate[climate][v][1];
    /* xOctaveInit for A: consume 2 xNextLong as its xlo/xhi */
    *a_lo = xNextLong(&pxr);
    *a_hi = xNextLong(&pxr);
    /* xOctaveInit for B: consume 2 more */
    *b_lo = xNextLong(&pxr);
    *b_hi = xNextLong(&pxr);
}

/* Compute crunchiness score for one seed. Score = sum over selected
 * octaves of weight[k] * |y_frac_k - 0.5|. */
static float compute_crunchiness_score(uint64_t seed, int climate, int large,
                                         uint32_t octave_mask,
                                         const float *weights)
{
    if (climate < 0 || climate >= 6 || climate == 4) return 0.0f;
    const CrunchClimateInfo *info = &crunch_climate_info[climate];
    if (info->n_amps <= 0) return 0.0f;

    uint64_t a_lo, a_hi, b_lo, b_hi;
    crunch_stream_roots(seed, climate, large, &a_lo, &a_hi, &b_lo, &b_hi);

    float score = 0.0f;
    int first_octave = large ? info->first_octave_large : info->first_octave_normal;
    int hash_base = first_octave + 12;
    /* Iterate amplitude slots. An octave with amp==0 is skipped (no slot
     * in the resulting octave array). We need to remap "active octave i"
     * (0..n_active-1) to amplitude slot index (0..n_amps-1). */
    int active_idx = 0;
    for (int amp_i = 0; amp_i < info->n_amps; amp_i++) {
        if (info->amplitudes[amp_i] == 0.0) continue;
        int hidx = hash_base + amp_i;
        if (hidx < 0 || hidx >= 13) { active_idx++; continue; }
        if (active_idx >= 6) break;  /* user can only select up to 6 octave pairs */
        /* A stream */
        if (octave_mask & (1u << active_idx)) {
            float y = crunch_yfrac_for_octave(a_lo, a_hi, hidx);
            float dev = y - 0.5f; if (dev < 0) dev = -dev;
            score += weights[2*active_idx] * dev;
        }
        /* B stream */
        if (octave_mask & (1u << (16 + active_idx))) {
            float y = crunch_yfrac_for_octave(b_lo, b_hi, hidx);
            float dev = y - 0.5f; if (dev < 0) dev = -dev;
            score += weights[2*active_idx + 1] * dev;
        }
        active_idx++;
    }
    return score;
}

/* Evaluate a crunchiness condition: returns 1 if it passes, 0 if it fails. */
static int test_crunchiness(SsaEnv *env, const SsaCond *c)
{
    float score = compute_crunchiness_score(
        env->seed, c->crunch_climate, env->large,
        c->crunch_octave_mask, c->crunch_weights);
    if (c->crunch_mode == 0) {
        return score <= c->crunch_threshold ? 1 : 0;
    } else {
        return score >= c->crunch_threshold ? 1 : 0;
    }
}

/* Public: compute y_frac of a single octave (active_idx among non-zero
 * amplitudes). Returns -1.0 on bad args. Used by gui.py for the heatmap. */
EXPORT float ssa_crunch_yfrac(int64_t seed, int climate, int octave_pair,
                                int is_b_stream, int large)
{
    if (climate < 0 || climate >= 6 || climate == 4) return -1.0f;
    const CrunchClimateInfo *info = &crunch_climate_info[climate];
    if (octave_pair < 0) return -1.0f;
    int active_idx = 0, amp_slot = -1;
    for (int i = 0; i < info->n_amps; i++) {
        if (info->amplitudes[i] == 0.0) continue;
        if (active_idx == octave_pair) { amp_slot = i; break; }
        active_idx++;
    }
    if (amp_slot < 0) return -1.0f;
    int first_octave = large ? info->first_octave_large : info->first_octave_normal;
    int hidx = first_octave + 12 + amp_slot;
    if (hidx < 0 || hidx >= 13) return -1.0f;

    uint64_t a_lo, a_hi, b_lo, b_hi;
    crunch_stream_roots((uint64_t)seed, climate, large, &a_lo, &a_hi, &b_lo, &b_hi);
    if (is_b_stream)
        return crunch_yfrac_for_octave(b_lo, b_hi, hidx);
    else
        return crunch_yfrac_for_octave(a_lo, a_hi, hidx);
}

/* p96: everything the GPU crunchiness pre-filter needs to compute EXACTLY the
 * score of compute_crunchiness_score(): the climate hash (normal / large) and,
 * for each active octave pair i in order, its octave hash and the A / B
 * weights (0 when the pair / stream is not selected in the mask). Before, the
 * kernel used fixed Commission weights on octaves first..first+2 (ignoring
 * zero amplitudes, Large Biomes and the user's weights): not a superset of the
 * CPU test -> GPU searches missed most results. Returns the number of pairs. */
EXPORT int ssa_crunch_gpu_params(int climate, int large, uint32_t octave_mask,
                                 const float *weights, uint64_t *clim_hash,
                                 uint64_t *oct_lo, uint64_t *oct_hi,
                                 float *w_a, float *w_b, int max_pairs)
{
    if (climate < 0 || climate >= 6 || climate == 4 || max_pairs <= 0) return 0;
    const CrunchClimateInfo *info = &crunch_climate_info[climate];
    int v = large ? 1 : 0;
    clim_hash[0] = md5_climate[climate][v][0];
    clim_hash[1] = md5_climate[climate][v][1];
    int first_octave = large ? info->first_octave_large : info->first_octave_normal;
    int hash_base = first_octave + 12;
    int n = 0, active_idx = 0;
    for (int amp_i = 0; amp_i < info->n_amps; amp_i++) {
        if (info->amplitudes[amp_i] == 0.0) continue;
        int hidx = hash_base + amp_i;
        if (hidx < 0 || hidx >= 13) { active_idx++; continue; }
        if (active_idx >= 6 || n >= max_pairs) break;
        oct_lo[n] = md5_octave_n[hidx][0];
        oct_hi[n] = md5_octave_n[hidx][1];
        w_a[n] = (octave_mask & (1u << active_idx)) ? weights[2*active_idx] : 0.0f;
        w_b[n] = (octave_mask & (1u << (16 + active_idx))) ? weights[2*active_idx + 1] : 0.0f;
        n++;
        active_idx++;
    }
    return n;
}

/* Returns the number of active (non-zero-amplitude) octave pairs for the
 * given climate, for the heatmap UI. */
EXPORT int ssa_crunch_n_octaves(int climate)
{
    if (climate < 0 || climate >= 6 || climate == 4) return 0;
    const CrunchClimateInfo *info = &crunch_climate_info[climate];
    int n = 0;
    for (int i = 0; i < info->n_amps; i++)
        if (info->amplitudes[i] != 0.0) n++;
    if (n > 6) n = 6;  /* UI cap */
    return n;
}

/* Debug: compute the same y_frac using cubiomes' slow path (setClimateParaSeed
 * + read .d2 from the resulting PerlinNoise). Used in tests to validate our
 * fast path. Returns -1.0 on failure. */
EXPORT double ssa_crunch_yfrac_slow(int64_t seed, int climate,
                                      int octave_pair, int is_b_stream, int large)
{
    if (climate < 0 || climate >= 6 || climate == 4) return -1.0;
    BiomeNoise bn;
    memset(&bn, 0, sizeof(bn));
    initBiomeNoise(&bn, MC_NEWEST);
    setClimateParaSeed(&bn, (uint64_t)seed, large ? 1 : 0, climate, -1);
    const DoublePerlinNoise *dpn = &bn.climate[climate];
    const OctaveNoise *on = is_b_stream ? &dpn->octB : &dpn->octA;
    if (octave_pair < 0 || octave_pair >= on->octcnt) return -1.0;
    return on->octaves[octave_pair].d2;
}


static int test_structure_pos_only(SsaEnv *env, const SsaCond *c,
                                     CondCache *cache,
                                     int32_t at_x, int32_t at_z)
{
    int32_t x1, z1, x2, z2; int64_t rmax_sq;
    if (c->rmax > 0) {
        int32_t rb = c->rmax - 1;
        x1 = at_x - rb; z1 = at_z - rb;
        x2 = at_x + rb; z2 = at_z + rb;
        rmax_sq = (int64_t)rb*rb + 1;
    } else {
        x1 = at_x + c->x1; z1 = at_z + c->z1;
        x2 = at_x + c->x2; z2 = at_z + c->z2;
        rmax_sq = 0;
    }
    int stype = c->struct_type;
    if (!cache->sconf_ready) {
        if (!getStructureConfig(stype, env->mc, &cache->sconf)) return 0;
        cache->sconf_ready = 1;
    }
    int region_size = cache->sconf.regionSize;
    if (region_size <= 0) return 0;

    int32_t rx1, rz1, rx2, rz2;
    if (region_size == 32) {
        rx1 = x1 >> 9; rz1 = z1 >> 9;
        rx2 = x2 >> 9; rz2 = z2 >> 9;
    } else if (region_size == 1) {
        rx1 = x1 >> 4; rz1 = z1 >> 4;
        rx2 = x2 >> 4; rz2 = z2 >> 4;
    } else {
        int csz = region_size << 4;
        rx1 = (x1 >= 0) ? (x1 / csz) : -((-x1 + csz - 1) / csz);
        rz1 = (z1 >= 0) ? (z1 / csz) : -((-z1 + csz - 1) / csz);
        rx2 = (x2 >= 0) ? (x2 / csz) : -((-x2 + csz - 1) / csz);
        rz2 = (z2 >= 0) ? (z2 / csz) : -((-z2 + csz - 1) / csz);
    }

    int min_count = c->min_count <= 0 ? 1 : c->min_count;
    int exclude = c->exclude;
    /* An EXCLUSION cannot be decided from positions alone: a candidate
     * position in the area only excludes the seed if the structure really
     * generates there (biome / terrain — 64-bit). Before: any candidate
     * rejected the whole 48-bit family (Blocks) or the seed (Incremental
     * pre-pass) → results lost for « no village here » sessions. */
    if (exclude) return 1;
    /* (30/10) 1.18+ desert wells: placed by the population random of the WHOLE
     * seed (Xoroshiro): nothing to tell from 48 bits */
    if (stype == Desert_Well && env->mc >= MC_1_18) return 1;
    int hits = 0;
    for (int32_t rz = rz1; rz <= rz2; rz++) {
        for (int32_t rx = rx1; rx <= rx2; rx++) {
            Pos p;
            if (!getStructurePos(stype, env->mc, env->seed, rx, rz, &p))
                continue;
            int inside;
            if (rmax_sq) {
                int64_t dx = p.x - at_x, dz = p.z - at_z;
                inside = (dx*dx + dz*dz < rmax_sq);
            } else {
                inside = (p.x >= x1 && p.x <= x2 && p.z >= z1 && p.z <= z2);
            }
            if (!inside) continue;
            if (stype == Village && c->variant_filter == VARIANT_ABANDONED &&
                !village_maybe_abandoned(env->mc, env->seed, p.x, p.z))
                continue;                          /* 48-bit: never abandoned */
            hits++;
            if (hits >= min_count) return exclude ? 0 : 1;
        }
    }
    return exclude ? 1 : 0;
}

/* (18/10) A Nether structure position known from the 48 bits alone to really
 * generate: ruined portals always; fortresses up to 1.17, and in 1.18+ where
 * the region holds no bastion candidate (isViableStructurePos's own rules).
 * 0 = unknown (the biome decides), never « certainly not ». */
static int nether_pos_certain(int stype, int mc, uint64_t seed, int x, int z,
                              const StructureConfig *sc)
{
    if (stype == Ruined_Portal_N) return mc >= MC_1_16;
    if (stype != Fortress) return 0;
    if (mc <= MC_1_17) return 1;
    Pos rp;
    return !getStructurePos(Bastion, mc, seed, floordiv(x, sc->regionSize << 4),
                            floordiv(z, sc->regionSize << 4), &rp);
}

/* (18/10) Does this leaf structure condition CERTAINLY pass at (0, 0), from the
 * 48 bits alone? (same area / count / skipref rules as struct_collect) Only
 * Nether ruined portals and fortresses without variant; anything else → 0. */
static int struct_certain_pass48(SsaEnv *env, const SsaCond *c, CondCache *cache)
{
    if (c->ctype != CTYPE_STRUCTURE_NETHER || c->variant_filter != VARIANT_NONE) return 0;
    int stype = c->struct_type;
    if (stype != Fortress && stype != Ruined_Portal_N) return 0;
    if (!cache->sconf_ready) {
        if (!getStructureConfig(stype, env->mc, &cache->sconf)) return 0;
        cache->sconf_ready = 1;
    }
    int rs = cache->sconf.regionSize;
    if (rs <= 0) return 0;
    int32_t x1, z1, x2, z2; int64_t rmax_sq = 0;
    if (c->rmax > 0) {
        int32_t rb = c->rmax - 1;
        x1 = -rb; z1 = -rb; x2 = rb; z2 = rb; rmax_sq = (int64_t)rb*rb + 1;
    } else { x1 = c->x1; z1 = c->z1; x2 = c->x2; z2 = c->z2; }
    int csz = rs << 4;
    int32_t rx1 = floordiv(x1, csz), rz1 = floordiv(z1, csz);
    int32_t rx2 = floordiv(x2, csz), rz2 = floordiv(z2, csz);
    int need = c->min_count <= 0 ? 1 : c->min_count;
    int sure = 0, any = 0;
    for (int32_t rz = rz1; rz <= rz2; rz++) {
        for (int32_t rx = rx1; rx <= rx2; rx++) {
            Pos p;
            if (!getStructurePos(stype, env->mc, env->seed, rx, rz, &p)) continue;
            if (c->skip_ref && p.x == 0 && p.z == 0) continue;
            int inside = rmax_sq ? ((int64_t)p.x*p.x + (int64_t)p.z*p.z < rmax_sq)
                                 : (p.x >= x1 && p.x <= x2 && p.z >= z1 && p.z <= z2);
            if (!inside) continue;
            any++;
            if (!c->exclude && nether_pos_certain(stype, env->mc, env->seed, p.x, p.z,
                                                  &cache->sconf)) {
                if (++sure >= need) return 1;
            }
            if (c->exclude) return 0;           /* a candidate: maybe excluded */
        }
    }
    return c->exclude ? (any == 0) : 0;         /* no candidate: exclusion passes */
}

/* (18/10) A top-level NOT fails for the whole 48-bit family when one of its
 * children is a leaf Nether structure that certainly passes (see above). */
static int not_fails48(SsaEnv *env, const SsaCond *conds, int n_conds,
                       CondCache *caches, int not_idx)
{
    for (int j = 0; j < n_conds; j++) {
        const SsaCond *ch = &conds[j];
        if (!ch->cond_idx || ch->parent_idx != not_idx) continue;
        int leaf = 1;
        for (int k = 0; k < n_conds; k++)
            if (conds[k].cond_idx && conds[k].parent_idx == ch->cond_idx) { leaf = 0; break; }
        if (leaf && struct_certain_pass48(env, ch, &caches[ch->cond_idx - 1]))
            return 1;
    }
    return 0;
}

/* Returns 1 if all top-level structure-position checks pass without doing
 * the full biome/terrain validation. Used in the 2-pass fast-skip mode.
 * Conditions that are NOT structure positions are conservatively considered
 * "maybe ok" (return 1) — they'll be re-checked in the full pass.
 */
static int ssa_test_seed_pos_only(SsaEnv *env, const SsaCond *conds,
                                    int n_conds, CondCache *caches)
{
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].parent_idx != 0 || conds[i].cond_idx <= 0) continue;
        int ctype = conds[i].ctype;
        if (ctype == CTYPE_STRUCTURE_OW ||
            ctype == CTYPE_STRUCTURE_NETHER ||
            ctype == CTYPE_STRUCTURE_END) {
            /* For nether/end structures we'd need to switch dim — but
             * getStructurePos doesn't care about dim, it's pure RNG arithmetic.
             * The biome check is what needs the dim, so we can skip it here. */
            if (!test_structure_pos_only(env, &conds[i],
                                          &caches[conds[i].cond_idx - 1],
                                          0, 0))
                return 0;
        }
        else if (ctype == CTYPE_FEATURE116 && !conds[i].exclude && conds[i].struct_type == 1) {
            /* (10/10) 48 bits only: lakes of both indices (a superset). Not the
             * dungeons: one that generates shifts the later attempts of its
             * chunk, so the 48-bit attempts are no superset of them. */
            const SsaCond *c = &conds[i];
            if (!f116_version_ok(env->mc)) return 0;
            int32_t x1, z1, x2, z2; int64_t rmax_sq = 0;
            if (c->rmax > 0) {
                int32_t rb = c->rmax - 1;
                x1 = -rb; z1 = -rb; x2 = rb; z2 = rb; rmax_sq = (int64_t)rb*rb + 1;
            } else { x1 = c->x1; z1 = c->z1; x2 = c->x2; z2 = c->z2; }
            SsaFeat fb[64];
            int need = c->min_count <= 0 ? 1 : c->min_count;
            if (f116_collect(env->seed, c, NULL, x1, z1, x2, z2, rmax_sq, 0, 0, fb, 64, need, NULL) < need)
                return 0;
        }
        else if (ctype == CTYPE_ELYTRA_SPAWN) {
            /* (24/10) cities, ships, the slots, the End terrain: 48 bits */
            if (!ely_pass48(env, &conds[i]))
                return 0;
        }
        else if (ctype == CTYPE_SPAWN_FEATURE && !conds[i].exclude) {
            /* (10/10) the fallback-point feature only depends on the 48 bits
             * (before: never tested here → every family expanded) */
            if (!(conds[i].struct_type == 1 ? sf_lava_lake_hit48(env->seed) : sf_dungeon_hit2(env->seed, NULL)))
                return 0;
        }
        else if (ctype == CTYPE_LOGIC_NOT &&
                 not_fails48(env, conds, n_conds, caches, conds[i].cond_idx)) {
            return 0;
        }
        /* Other condition types: conservatively "maybe ok" → no skip */
    }
    return 1;
}

/* Returns 1 if all top-level conditions are "structure-position" conditions
 * (i.e. eligible for the 48-bit fast-skip optimisation). */
static int conditions_eligible_for_2pass(const SsaCond *conds, int n_conds)
{
    int n_structure = 0;
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].parent_idx != 0 || conds[i].cond_idx <= 0) continue;
        int ctype = conds[i].ctype;
        if (ctype == CTYPE_STRUCTURE_OW ||
            ctype == CTYPE_STRUCTURE_NETHER ||
            ctype == CTYPE_STRUCTURE_END) {
            n_structure++;
        } else {
            return 0;  /* non-structure top-level → can't 2-pass */
        }
    }
    return n_structure > 0;
}

/* ── Classification pour l'auto-adaptation du mode 48-bit (façon cubiomes) ──
 * Une condition est « dep48 » si sa POSITION/existence ne dépend que des 48
 * bits bas de la seed (positions de structures, slime) → testable dans la
 * passe 48-bit. Elle est « dep64 » si elle dépend des 64 bits (biomes,
 * climats, hauteur, spawn, stronghold…) → ne peut être validée qu'avec la
 * seed complète.
 *
 * cubiomes filtre d'abord sur les conditions dep48 (48 bits), puis n'étend les
 * 65536 bits hauts QUE pour vérifier les conditions dep64 sur les survivantes.
 * On reproduit ça : si la session contient ≥1 structure dep48 ET ≥1 condition
 * dep64, le mode 48-bit s'exécute en stratégie BLOCKS (préfiltre + expand).
 * Si elle ne contient QUE des structures dep48 → FAM48 pur (1 rep/famille).
 * Si elle ne contient AUCUNE structure dep48 → INC (balayage incrémental). */
static int ctype_is_dep48(int ctype) {
    /* Conditions dont le filtre ne dépend que des 48 bits bas. */
    return (ctype == CTYPE_STRUCTURE_OW ||
            ctype == CTYPE_STRUCTURE_NETHER ||
            ctype == CTYPE_STRUCTURE_END ||
            ctype == CTYPE_SLIME ||
            ctype == CTYPE_SPAWN_FEATURE ||
            ctype == CTYPE_FEATURE116 ||
            ctype == CTYPE_ELYTRA_SPAWN);
}

/* Compte les conditions top-level dep48 (structures/slime) et dep64 (le reste).
 * Les nœuds logiques (OR/NOT) et scale_to_* sont neutres : on regarde leur
 * sous-arbre pour savoir s'ils contiennent du dep48 « pur ». Par prudence,
 * un OR/NOT en top-level est considéré comme potentiellement dep64 (on ne
 * peut pas garantir que toutes ses branches sont dep48), ce qui forcera la
 * stratégie BLOCKS — correcte dans tous les cas. */
/* (30/10) a condition on 1.18+ desert wells depends on the whole seed */
static int CLASSIFY_MC = 0;
static int cond_is_dep48(const SsaCond *c) {
    if (c->ctype == CTYPE_STRUCTURE_OW && c->struct_type == Desert_Well && CLASSIFY_MC >= MC_1_18)
        return 0;
    return ctype_is_dep48(c->ctype);
}

static void classify_session(const SsaCond *conds, int n_conds,
                              int *out_n_dep48, int *out_n_dep64) {
    int n48 = 0, n64 = 0;
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].parent_idx != 0 || conds[i].cond_idx <= 0) continue;
        int ct = conds[i].ctype;
        if (cond_is_dep48(&conds[i])) {
            n48++;
        } else if (ct == CTYPE_LOGIC_OR || ct == CTYPE_LOGIC_NOT) {
            /* Un logique top-level : on inspecte ses descendants. S'il ne
             * contient QUE du dep48, il reste dep48 ; sinon dep64. */
            int sub64 = 0, sub48 = 0;
            for (int j = 0; j < n_conds; j++) {
                if (conds[j].cond_idx <= 0) continue;
                /* descendant direct ou indirect ? approximation : on teste
                 * tous les nœuds dont la chaîne de parents mène à i+1. */
                int p = conds[j].parent_idx, guard = 0;
                int is_desc = 0;
                while (p > 0 && guard++ < MAX_CONDS) {
                    if (p == conds[i].cond_idx) { is_desc = 1; break; }
                    /* remonter */
                    int pj = -1;
                    for (int k = 0; k < n_conds; k++)
                        if (conds[k].cond_idx == p) { pj = k; break; }
                    if (pj < 0) break;
                    p = conds[pj].parent_idx;
                }
                if (is_desc) {
                    if (cond_is_dep48(&conds[j])) sub48++;
                    else if (conds[j].ctype != CTYPE_LOGIC_OR &&
                             conds[j].ctype != CTYPE_LOGIC_NOT) sub64++;
                }
            }
            if (sub64 > 0 || sub48 == 0) n64++; else n48++;
        } else {
            n64++;
        }
    }
    *out_n_dep48 = n48;
    *out_n_dep64 = n64;
}

/* Heuristic cost per condition type. Used to evaluate cheap conditions first
 * so that expensive ones (Monte Carlo, spawn, stronghold) only run on seeds
 * that have already passed the cheap filters. Numbers are relative — only
 * the ordering matters. They were calibrated from per-cond benchmarks. */
static int64_t spiral_positions(const SsaCond *c) {
    int64_t step = c->step > 0 ? c->step : 512;
    int64_t w, h;
    if (c->rmax > 0) { w = h = 2 * (int64_t)(c->rmax - 1); }
    else { w = (int64_t)c->x2 - c->x1; h = (int64_t)c->z2 - c->z1; }
    if (w < 0) w = -w;
    if (h < 0) h = -h;
    return (w / step + 1) * (h / step + 1);
}

/* number of cells an area condition scans at `scale` blocks per cell */
static double area_cells(const SsaCond *c, int scale) {
    double w, h;
    if (c->rmax > 0) { w = h = 2.0 * (c->rmax - 1); }
    else { w = fabs((double)c->x2 - c->x1); h = fabs((double)c->z2 - c->z1); }
    if (scale < 1) scale = 1;
    return (w / scale + 1) * (h / scale + 1);
}

/* Estimated cost of ONE evaluation, in MICROSECONDS (measured on the
 * condition types: point climate 1-18 µs by octaves, a 256-block climate
 * box ~400 µs, a noise sample 10-30 µs, getSpawn ~ms…). Used to evaluate
 * cheap conditions first so that expensive ones only run on seeds that
 * passed the cheap filters; only the ORDER matters, but it must hold
 * across types — hence real units, and the area / octaves taken into
 * account instead of one number per type. */
static int cond_cost_heuristic(const SsaCond *c) {
    double v;
    switch (c->ctype) {
        case CTYPE_SLIME:           v = 1; break;
        case CTYPE_SPAWN_FEATURE:   v = 300; break;
        case CTYPE_ELYTRA_SPAWN:    v = 1; break;     /* 48 bits cached, then 1-4 gateways (24/10) */   /* 48 bits first, then the exact terrain (10/10 bis) */
        case CTYPE_FEATURE116:      v = 50 + 1500 * area_cells(c, 16); break;
        case CTYPE_RAVINE:          v = 2 + area_cells(c, 16) * (c->rav_mode ? 600.0 : 1.5); break;   /* (08/12) */    /* exact terrain: ~1.5 ms a chunk (10/10 bis) */
        case CTYPE_LOGIC_OR:        v = 0.2; break;
        case CTYPE_LOGIC_NOT:       v = 0.2; break;
        case CTYPE_SCALE_TO_NETHER: v = 0.2; break;
        case CTYPE_SCALE_TO_OVERWORLD: v = 0.2; break;
        case CTYPE_CRUNCHINESS:     v = 3; break;
        case CTYPE_CLIMATE_MINMAX: {
            /* ~1 µs per octave pair; full octaves (nmax <= 0) ~18 µs; an area
             * costs about sqrt(cells) points (range bounds prune the rest) */
            int n = c->climate_omask ? __builtin_popcount(c->climate_omask) : c->climate_nmax;
            double pt = (n == 1) ? 1 : (n == 2) ? 2 : (n > 0 && n <= 4) ? 4
                      : (n > 0 && n <= 8) ? 8 : 18;
            double cells = area_cells(c, 4);
            v = pt * (1.0 + (cells > 1 ? sqrt(cells) / 3.0 : 0));
            break;
        }
        case CTYPE_CLIMATE_NOISE:   v = 6; break;
        case CTYPE_CLIMATE_AREA: {  /* the start cell rejects most seeds; a pass
                                       samples ~need cells (all with children) */
            int n = c->climate_omask ? __builtin_popcount(c->climate_omask) : c->climate_nmax;
            double pt = (n == 1) ? 1 : (n == 2) ? 2 : (n > 0 && n <= 4) ? 4
                      : (n > 0 && n <= 8) ? 8 : 18;
            double need = c->biome_min_size > 0 ? c->biome_min_size : 1;
            v = pt * (1.0 + 0.3 * need);
            break;
        }
        case CTYPE_NOISE_SAMPLE: {  /* Monte-Carlo: a few dozen points */
            int n = c->climate_omask ? __builtin_popcount(c->climate_omask)
                  : c->climate_nmax > 0 ? c->climate_nmax : 12;
            v = 8 + 2.0 * n;
            break;
        }
        case CTYPE_FIRST_STRONGHOLD: v = 5; break;
        case CTYPE_HEIGHT:          v = 40; break;   /* needs applySeed */
        case CTYPE_SPIRAL:          v = 0.5; break;  /* + positions × child (subtree) */
        case CTYPE_BIOME_FILTER:
            v = 20 + 0.05 * area_cells(c, c->biome_scale > 0 ? c->biome_scale : 4);
            break;
        case CTYPE_STRUCTURE_OW:    v = 60; break;
        case CTYPE_STRUCTURE_NETHER:v = 60; break;
        case CTYPE_STRUCTURE_END:   v = 60; break;
        case CTYPE_BIOME_CENTER:
            v = 80 + 0.05 * area_cells(c, c->biome_scale > 0 ? c->biome_scale : 4);
            break;
        case CTYPE_BIOME_SAMPLE:    v = 300; break;   /* monteCarloBiomes */
        case CTYPE_SPAWN:           v = 3000; break;  /* getSpawn is very expensive */
        case CTYPE_STRONGHOLD:      v = 4000; break;  /* nextStronghold iterates rings */
        default:                    v = 1000; break;
    }
    /* integer units of 0.1 µs, bounded */
    double u = v * 10.0;
    if (u < 1) u = 1;
    if (u > 1e9) u = 1e9;
    return (int)u;
}

static int ssa_test_seed(SsaEnv *env, const SsaCond *conds, int n_conds,
                          CondCache *caches)
{
    env_reset_positions(env);
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].parent_idx == 0 && conds[i].cond_idx > 0) {
            /* Reset positions before each top-level eval to ensure no
             * cross-contamination from previous subtree positions. */
            env_reset_positions(env);
            if (!eval_node(env, conds, n_conds, caches,
                             conds[i].cond_idx, 0, 0))
                return 0;
        }
    }
    return 1;
}

/* Sorted version using pre-computed eval order. Same logic but iterates
 * cheap-first to fail fast on expensive conds. */
/* Une condition top-level est « coûteuse » si son évaluation complète est
 * très chère par graine et qu'on a donc intérêt à la DIFFÉRER après les
 * conditions bon marché (façon cubiomes-viewer : passe rapide PASS_FAST_48
 * qui saute ces filtres, puis passe complète sur les rares survivantes).
 * Le cas critique : biome_filter à l'échelle 1 sur grande zone (checkForBiomes
 * scanne des millions de colonnes). On y inclut aussi les filtres biome lourds
 * et le spawn/stronghold. */
static int cond_is_expensive(const SsaCond *c) {
    switch (c->ctype) {
        case CTYPE_BIOME_FILTER:
            /* scale 1 (biome_scale==1) = extrêmement cher ; scale 4+ raisonnable.
             * On diffère systématiquement le biome_filter (il dépend des 64 bits
             * et coûte cher), surtout à scale fin. */
            return 1;
        case CTYPE_BIOME_SAMPLE:
        case CTYPE_BIOME_CENTER:
        case CTYPE_SPAWN:
        case CTYPE_STRONGHOLD:
            return 1;
        default:
            return 0;
    }
}

/* Vrai si la condition coûteuse 'c' peut être différée sans risque, i.e.
 * elle n'a pas d'enfants et aucune autre condition ne pointe vers elle via
 * 'relative' (sinon différer changerait la position vue par une dépendance). */
static int cond_deferrable(const SsaCond *conds, int n_conds, int idx) {
    if (!cond_is_expensive(&conds[idx])) return 0;
    int my1 = conds[idx].cond_idx;       /* identifiant 1-based */
    for (int j = 0; j < n_conds; j++) {
        if (j == idx) continue;
        if (conds[j].parent_idx == my1) return 0;  /* a un enfant */
        /* parent_idx encode la relation 'relative'/'parent' : si une autre
         * condition dépend de celle-ci, on ne diffère pas. */
    }
    return 1;
}

static int ssa_test_seed_sorted(SsaEnv *env, const SsaCond *conds, int n_conds,
                                  CondCache *caches,
                                  const int *order, int n_order)
{
    /* PASSE 1 (rapide) : toutes les conditions top-level SAUF les coûteuses
     * différables. Rejette la grande majorité des graines à faible coût.
     * (Façon cubiomes-viewer : PASS_FAST_48 saute les filtres biome lourds.) */
    for (int oi = 0; oi < n_order; oi++) {
        int i = order[oi];
        if (cond_deferrable(conds, n_conds, i)) continue;  /* → passe 2 */
        env_reset_positions_n(env, n_conds);
        if (!eval_node(env, conds, n_conds, caches,
                         conds[i].cond_idx, 0, 0))
            return 0;
    }
    /* PASSE 2 (lente) : uniquement les conditions coûteuses différables, et
     * seulement maintenant que tout le reste est satisfait. */
    for (int oi = 0; oi < n_order; oi++) {
        int i = order[oi];
        if (!cond_deferrable(conds, n_conds, i)) continue;
        env_reset_positions_n(env, n_conds);
        if (!eval_node(env, conds, n_conds, caches,
                         conds[i].cond_idx, 0, 0))
            return 0;
    }
    return 1;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Engine state + threading
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef void (*MatchCallback)(int64_t seed, void *user_data);

typedef struct {
    const SsaCond   *conds;
    int              n_conds;
    int              mc;
    int              large;

    int64_t          seed_start;
    int64_t          seed_end;
    /* Bounded ranges are tracked as a count of issued items (unsigned), not by
     * comparing with seed_end: a range of NEGATIVE seeds has seed_end < 0,
     * which the old "hard_end > 0" test took for "no end" → the search never
     * stopped. has_end = 0 means unlimited. */
    int              has_end;
    uint64_t         span;
    uint64_t         issued;

    int64_t          item_size;
    int              search_mode;
    /* 0 = SSA_MODE_INC    : seed++, full check with lazy applySeed,
     *                       emit individual seeds in order.
     * 1 = SSA_MODE_FAM48  : 0..MASK48, emit one rep seed per viable 48-bit family.
     * 2 = SSA_MODE_BLOCKS : 48-bit prefilter + expand to all 65536 highs.
     *
     * INC and FAM48 require the conditions to be position-only eligible
     * (i.e. only structure conditions). Otherwise we fall back to INC with
     * no lazy optim (correctness over speed).
     */
    int              pos_only_eligible;
    int              one_per_family;    /* 08/10: Hide sister seeds (BLOCKS) */

    /* Pre-sorted top-level eval order (cheapest first). Index into `conds`. */
    int              toplevel_order[MAX_CONDS];
    int              n_toplevel;

    MUTEX_T          work_mutex;
    int64_t          next_seed;
    int64_t          seeds_done;
    int              is_done;
    volatile int    *stop_flag;
    volatile int     active_workers;

    MUTEX_T          result_mutex;
    MatchCallback    callback;
    void            *user_data;

    volatile int64_t progress;
    volatile int64_t found_count;
    /* p96: stop by itself once this many matches were found (0 = no limit).
     * The result limit / safety cap used to be applied by Python after the
     * drain: on a session where every seed matches, the engine was a whole
     * ring (1 M matches) ahead → 1.5 M results shown for a 100 k limit. */
    volatile int64_t max_found;

    /* Lock-free match ring buffer — avoids Python GIL per-match. */
#define RING_CAP (1 << 20)
    volatile int64_t *ring_buf;   /* volatile: slot written before head moves */
    volatile int64_t ring_head;
    volatile int64_t ring_tail;
    ChildOrderCache *co;          /* evaluation order owned by this search */

    /* Resume point (pause / resume): start of the chunk each worker is on,
     * INT64_MAX when idle. Every seed before min(next_seed, cur_chunk[]) has
     * been fully tested → restarting from there never skips a seed. */
    volatile int64_t cur_chunk[MAX_THREADS];
    volatile int     cur_busy[MAX_THREADS];
    int              n_slots;
    int64_t          iter_origin;  /* first seed/low of the scan (resume math) */
    /* merged profiler (under work_mutex) */
    int64_t          prof_reached[MAX_CONDS];
    int64_t          prof_checks[MAX_CONDS];
    int64_t          prof_checks_ok[MAX_CONDS];
    int64_t          prof_passed[MAX_CONDS];
    uint64_t         prof_ticks[MAX_CONDS];
    uint64_t         prof_total;
    int              joined;
} EngineState;

static void prof_merge(EngineState *st, SsaProf *pf, int n)
{   /* caller holds work_mutex */
    if (!pf) return;
    if (n > MAX_CONDS) n = MAX_CONDS;
    for (int i = 0; i < n; i++) {
        st->prof_reached[i] += pf->reached[i]; pf->reached[i] = 0;
        st->prof_passed[i]  += pf->passed[i];  pf->passed[i] = 0;
        st->prof_checks[i]  += pf->checks[i];  pf->checks[i] = 0;
        st->prof_checks_ok[i] += pf->checks_ok[i]; pf->checks_ok[i] = 0;
        st->prof_ticks[i]   += pf->ticks[i];   pf->ticks[i] = 0;
    }
    st->prof_total += pf->total_ticks; pf->total_ticks = 0;
}

/* Push a match into the ring. Called with result_mutex held. If the reader
 * (Python drain) is behind by a whole ring, wait instead of overwriting
 * unread results (before: silent loss past 1M pending matches). */
static void ring_push(EngineState *st, int64_t v) {
    while (st->ring_head - st->ring_tail >= RING_CAP && !*st->stop_flag) {
        MUTEX_UNLOCK(st->result_mutex);
#ifdef _WIN32
        Sleep(1);
#else
        { struct timespec ts = {0, 1000000}; nanosleep(&ts, NULL); }
#endif
        MUTEX_LOCK(st->result_mutex);
    }
    int64_t h = st->ring_head;
    st->ring_buf[h & (RING_CAP-1)] = v;
    st->ring_head = h + 1;
}

static int64_t now_ns(void) {
#ifdef _WIN32
    LARGE_INTEGER f, t;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return (int64_t)(t.QuadPart * 1000000000LL / f.QuadPart);
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
#endif
}

/* Stop arrived DURING this seed's test: the evaluation was cut short (a spiral,
 * a stronghold scan, a biome check return « fail » when interrupted), so its
 * answer is meaningless — under a NOT it even turned into a PASS: every seed in
 * flight at Stop was published as a result (CoffeeAddicted 30/09, consecutive
 * false seeds, one run per thread). Its chunk is left unfinished, so a resume
 * tests it again. */
#define STOP_DURING_TEST() do { if (*st->stop_flag) goto done; } while (0)

static void worker_run(EngineState *st) {
    SsaEnv env;
    memset(&env, 0, sizeof(env));
    env.co = st->co;
    env.mc = st->mc;
    env.large = st->large;
    TF_LARGE_T = env.large ? 1 : 0;                 /* (09/12) this thread's terrain: the search's world type */
    env.current_dim = -2;
    env.gbn_seed = ~0ULL;
    env.gbn_nmax = -999;
    env.stop_flag = st->stop_flag;  /* arrêt réactif dans les boucles spiral */
    SsaProf *prof = (SsaProf *)calloc(1, sizeof(SsaProf));
    env.prof = prof;
    /* Invalidate climate cache slots (tous les nmax) */
    for (int i = 0; i < NP_MAX; i++) {
        for (int s = 0; s < CLIM_NSLOT; s++) {
            env.climate_cache_nmax[i][s] = -2;
            env.climate_cache_seed[i][s] = 0xdeadbeefcafebabeULL; env.clazy[i].valid = 0;
        }
    }
    uint32_t flags = st->large ? LARGE_BIOMES : 0;
    setupGenerator(&env.g, st->mc, flags);

    CondCache caches[MAX_CONDS];
    memset(caches, 0, sizeof(caches));

    /* Each thread tracks its own adaptive chunk size to avoid false sharing
     * and contention when multiple slow-condition threads all shrink item_size
     * simultaneously. Start at a moderate size for good throughput; the
     * "Test seed" button covers the case where the user wants to validate a
     * specific starting seed instantly. */
    /* Small first chunks, then ×2 per fast chunk (target ~100 ms): the resume
     * point only moves when an item is finished, and 1024 slow seeds (a biome
     * filter at ~0.2 s/seed) meant minutes before the first Pause could keep
     * anything, and seconds before Stop was seen (audit 28/09). BLOCKS: one
     * low can expand to 65 536 full checks → 1. */
    int64_t local_item_size = (st->search_mode == SSA_MODE_BLOCKS) ? 1 : 16;
    MUTEX_LOCK(st->work_mutex);
    int slot = st->n_slots++;
    if (slot < MAX_THREADS) { st->cur_chunk[slot] = INT64_MAX; st->cur_busy[slot] = 0; }
    MUTEX_UNLOCK(st->work_mutex);
    while (1) {
        if (*st->stop_flag) break;

        MUTEX_LOCK(st->work_mutex);
        if (st->is_done) { MUTEX_UNLOCK(st->work_mutex); break; }
        int64_t chunk_start = st->next_seed;
        int64_t chunk_size  = local_item_size;
        int64_t local_done = 0;  /* graines déjà publiées intra-chunk (INC) */
        /* In FAM48 / BLOCKS modes, the iteration space is the 48-bit lows
         * (0..MASK48). In INC mode, it's seed_start..seed_end (or 2^64 if 0). */
        if (st->has_end) {
            uint64_t remaining = st->span - st->issued;
            if (remaining == 0) {
                st->is_done = 1;
                MUTEX_UNLOCK(st->work_mutex);
                break;
            }
            if ((uint64_t)chunk_size > remaining) chunk_size = (int64_t)remaining;
        }
        st->next_seed = (int64_t)((uint64_t)st->next_seed + (uint64_t)chunk_size);
        st->issued += (uint64_t)chunk_size;
        if (st->has_end && st->issued >= st->span) st->is_done = 1;
        if (slot < MAX_THREADS) { st->cur_chunk[slot] = chunk_start; st->cur_busy[slot] = 1; }
        MUTEX_UNLOCK(st->work_mutex);

        int64_t t0 = now_ns();

        if (st->search_mode == SSA_MODE_BLOCKS) {
            /* BLOCKS: chunk_start..chunk_start+chunk_size are 48-bit lows.
             * Pos-only check on the low; if pass, expand 65536 highs with full check.
             * Progress is published inside the chunk (every expanded low and
             * every 4096 highs): one expansion can take seconds, and a chunk
             * of 64 lows with several expansions left the counter at 0 for a
             * long time (flat progress, unmeasurable speed). local_done counts
             * the SEEDS already published; the chunk end adds the rest. */
            for (int64_t i = 0; i < chunk_size; i++) {
                if (*st->stop_flag) goto done;
                uint64_t low = (uint64_t)(chunk_start + i) & 0xFFFFFFFFFFFFULL;
                env.seed = low;
                env.sn_ow_ready = 0;
                env.sn_end_ready = 0;
                env.current_dim = -2;
                /* Pos-only check: no applySeed needed yet for getStructurePos */
                int pok = ssa_test_seed_pos_only(&env, st->conds, st->n_conds, caches);
                STOP_DURING_TEST();
                if (!pok)
                    continue;  /* skip all 65536 highs */

                /* Now expand: test each high with full check */
                {   /* publish the lows skipped before this one */
                    int64_t upto = i * 0x10000LL;
                    MUTEX_LOCK(st->work_mutex);
                    st->seeds_done += upto - local_done;
                    st->progress = st->seeds_done;
                    if (slot < MAX_THREADS) st->cur_chunk[slot] = chunk_start + i;   /* resume here */
                    MUTEX_UNLOCK(st->work_mutex);
                    local_done = upto;
                }
                for (int64_t h = 0; h < 0x10000LL; h++) {
                    if (*st->stop_flag) goto done;
                    if ((h & 4095) == 4095) {
                        int64_t upto = i * 0x10000LL + h + 1;
                        MUTEX_LOCK(st->work_mutex);
                        st->seeds_done += upto - local_done;
                        st->progress = st->seeds_done;
                        MUTEX_UNLOCK(st->work_mutex);
                        local_done = upto;
                    }
                    uint64_t full = (h << 48) | low;
                    env.seed = full;
                    env.sn_ow_ready = 0;
                    env.sn_end_ready = 0;
                    env.current_dim = -2;
                    prof_seed_begin(prof);
                    uint64_t pt0 = (prof && prof->timing) ? SSA_TICKS() : 0;
                    /* (18/10) lazy, as in Incremental: the conditions that need
                     * the overworld generator call env_set_dim themselves.
                     * Before: an overworld applySeed for every expanded seed,
                     * even in a Nether / End session (≈ 4× slower than Inc) */
                    env.current_dim = -2;
                    int bok = ssa_test_seed_sorted(&env, st->conds, st->n_conds, caches, st->toplevel_order, st->n_toplevel);
                    if (prof && prof->timing) prof->total_ticks += SSA_TICKS() - pt0;
                    STOP_DURING_TEST();
                    if (bok) {
                        MUTEX_LOCK(st->result_mutex);
                        if (st->callback) st->callback((int64_t)full, st->user_data);
                        ring_push(st, (int64_t)full);
                        st->found_count++;
                        if (st->max_found > 0 && st->found_count >= st->max_found) *st->stop_flag = 1;
                        MUTEX_UNLOCK(st->result_mutex);
                        if (st->one_per_family) break;     /* the rest of the family is skipped */
                    }
                }
            }
        } else if (st->search_mode == SSA_MODE_FAM48) {
            /* FAM48: emit one representative seed per viable 48-bit family. */
            for (int64_t i = 0; i < chunk_size; i++) {
                if (*st->stop_flag) goto done;
                if (local_item_size <= 64 || (i & 63) == 0) {   /* exact resume point */
                    MUTEX_LOCK(st->work_mutex);
                    if (slot < MAX_THREADS) st->cur_chunk[slot] = chunk_start + i;
                    MUTEX_UNLOCK(st->work_mutex);
                }
                uint64_t low = (uint64_t)(chunk_start + i) & 0xFFFFFFFFFFFFULL;
                env.seed = low;
                env.sn_ow_ready = 0;
                env.sn_end_ready = 0;
                env.current_dim = -2;
                /* No applySeed needed: getStructurePos is pure RNG arithmetic */
                int fok = ssa_test_seed_pos_only(&env, st->conds, st->n_conds, caches);
                STOP_DURING_TEST();
                if (fok) {
                    MUTEX_LOCK(st->result_mutex);
                    if (st->callback) st->callback((int64_t)low, st->user_data);
                    ring_push(st, (int64_t)low);
                    st->found_count++;
                    if (st->max_found > 0 && st->found_count >= st->max_found) *st->stop_flag = 1;
                    MUTEX_UNLOCK(st->result_mutex);
                }
            }
        } else {
            /* INC: seed++, lazy applySeed pattern.
             * If conditions are pos-only eligible (structures only), first do
             * a pos-only check (no applySeed needed). Only if pass, then
             * applySeed + full check. */
            int pos_only = st->pos_only_eligible;
            int stop_check_counter = 0;
            for (int64_t i = 0; i < chunk_size; i++) {
                /* Stop + publication best-effort. La fréquence s'adapte : quand
                 * le chunk est petit (item_size faible = graines lentes, ex.
                 * biome_filter scale 1), on publie/teste souvent pour que le
                 * débit affiché ne reste pas figé à 0 et que l'arrêt réponde
                 * vite. Quand le chunk est gros (graines rapides), on teste
                 * rarement pour éviter la contention cache qui réduit le débit. */
                int check_mask = (local_item_size <= 64) ? 0 : 63;
                if ((++stop_check_counter & check_mask) == 0) {
                    if (*st->stop_flag) goto done;
                    MUTEX_LOCK(st->work_mutex);
                    st->seeds_done += (i - local_done);
                    st->progress = st->seeds_done;
                    local_done = i;
                    /* seeds before chunk_start+i are fully tested: the resume
                     * point may move up to here (exact to the seed) */
                    if (slot < MAX_THREADS) st->cur_chunk[slot] = chunk_start + i;
                    MUTEX_UNLOCK(st->work_mutex);
                }

                int64_t seed = chunk_start + i;
                uint64_t useed = (uint64_t)seed;
                env.seed = useed;
                env.sn_ow_ready = 0;
                env.sn_end_ready = 0;
                prof_seed_begin(prof);
                uint64_t pt0 = (prof && prof->timing) ? SSA_TICKS() : 0;

                if (pos_only) {
                    /* Fast pre-check: no applySeed yet */
                    env.current_dim = -2;
                    int qok = ssa_test_seed_pos_only(&env, st->conds, st->n_conds, caches);
                    STOP_DURING_TEST();
                    if (!qok) {
                        if (prof && prof->timing) prof->total_ticks += SSA_TICKS() - pt0;
                        continue;
                    }
                }

                /* Full check. We DON'T call applySeed eagerly here anymore
                 * — many conditions (climate_minmax, slime, logic_*, spiral,
                 * scale_to_*) don't need an initialized Generator. They use
                 * env->climate_cache or pure arithmetic instead.
                 *
                 * For conditions that DO need it (biome_sample, biome_filter,
                 * height, structures, spawn, stronghold), the eval code calls
                 * env_set_dim(DIM_OVERWORLD) which triggers applySeed on the
                 * first such access per seed (current_dim was reset to -2).
                 * This saves the ~30µs applySeed cost on seeds that fail
                 * early on a cheap climate or logic condition. */
                env.current_dim = -2;
                int iok = ssa_test_seed_sorted(&env, st->conds, st->n_conds, caches, st->toplevel_order, st->n_toplevel);
                if (prof && prof->timing) prof->total_ticks += SSA_TICKS() - pt0;
                STOP_DURING_TEST();
                if (iok) {
                    MUTEX_LOCK(st->result_mutex);
                    if (st->callback) st->callback(seed, st->user_data);
                    ring_push(st, seed);
                    st->found_count++;
                    if (st->max_found > 0 && st->found_count >= st->max_found) *st->stop_flag = 1;
                    MUTEX_UNLOCK(st->result_mutex);
                }
            }
            /* En mode INC, seeds_done est maintenant bumpé sous le work_mutex
             * en fin de chunk (cf. plus bas). Aucune opération atomique dans
             * la boucle de graines. */
        }

        int64_t t1 = now_ns();
        int64_t dt_ms = (t1 - t0) / 1000000;

        MUTEX_LOCK(st->work_mutex);
        if (st->search_mode == SSA_MODE_BLOCKS) {
            /* Each 'low' processed represents 65536 actual seeds (minus what
             * was already published inside the chunk) */
            st->seeds_done += chunk_size * 0x10000LL - local_done;
        } else if (st->search_mode == SSA_MODE_INC) {
            /* La publication intra-chunk n'était qu'un store best-effort de
             * progress ; le compteur réel seeds_done est avancé ici en fin de
             * chunk (local_done reste 0). */
            st->seeds_done += (chunk_size - local_done);
        } else {
            st->seeds_done += chunk_size;
        }
        st->progress    = st->seeds_done;
        /* Adaptatif : viser ~100ms/chunk. On démarre à 1 (la graine de départ
         * est émise immédiatement, comme cubiomes-viewer) puis ×2 par chunk
         * rapide jusqu'au plafond 2^16. */
        if (dt_ms < 50  && local_item_size < (1<<16)) local_item_size *= 2;
        else if (dt_ms > 200 && local_item_size > 1)  local_item_size /= 2;
        /* Expose the current local size to EngineState (best-effort, under mutex) */
        st->item_size = local_item_size;
        if (slot < MAX_THREADS) { st->cur_chunk[slot] = INT64_MAX; st->cur_busy[slot] = 0; }   /* chunk complete */
        prof_merge(st, prof, st->n_conds);
        MUTEX_UNLOCK(st->work_mutex);
    }
done:;
    MUTEX_LOCK(st->work_mutex);
    prof_merge(st, prof, st->n_conds);
    st->active_workers--;
    MUTEX_UNLOCK(st->work_mutex);
    free(prof);
}

#ifdef _WIN32
static unsigned __stdcall worker_thread(void *arg) {
    worker_run((EngineState*)arg);
    return 0;
}
#else
static void *worker_thread(void *arg) {
    worker_run((EngineState*)arg);
    return NULL;
}
#endif

/* ═══════════════════════════════════════════════════════════════════════════
 * Public API
 * ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    EngineState  state;
    THREAD_T     threads[MAX_THREADS];
    int          n_threads;
    int          stop_flag;
} SsaEngine;

EXPORT SsaEngine *ssa_engine_create(
    const SsaCond *conds, int n_conds,
    int mc, int large,
    int64_t seed_start, int64_t seed_count,
    int n_threads,
    MatchCallback callback, void *user_data)
{
    if (n_threads < 1) n_threads = 1;
    if (n_threads > MAX_THREADS) n_threads = MAX_THREADS;
    if (n_conds <= 0 || n_conds > MAX_CONDS) return NULL;

    SsaEngine *eng = (SsaEngine*)calloc(1, sizeof(SsaEngine));
    if (!eng) return NULL;

    EngineState *st = &eng->state;
    st->conds = conds; st->n_conds = n_conds;
    /* Pré-calcule l'ordre d'évaluation trié (cheap-first) une seule fois pour
     * toute la recherche, au lieu de le recalculer par graine dans eval_node. */
    st->co = child_order_new(conds, n_conds);
    if (!st->co) { free(eng); return NULL; }
    st->mc = mc; st->large = large;
    st->seed_start = seed_start;
    /* next_seed / seed_end sont fixés plus bas, APRÈS la détermination du
     * search_mode effectif (l'origine diffère en FAM48/BLOCKS vs INC). */
    st->next_seed = seed_start;
    st->seed_end  = (seed_count > 0) ? (seed_start + seed_count) : 0;
    st->seeds_done = 0;
    st->is_done = 0;
    st->stop_flag = &eng->stop_flag;
    st->callback = callback;
    st->user_data = user_data;
    st->progress = 0;
    st->found_count = 0;
    st->ring_buf  = (volatile int64_t*)calloc(RING_CAP, sizeof(int64_t));
    st->ring_head = 0;
    st->ring_tail = 0;
    st->item_size = 16;
    /* Decode `large` into actual large flag + mode code:
     *   bit 0    = large biomes
     *   bits 8-15 = search mode code
     */
    int large_biomes = large & 1;
    int requested_mode = (large >> 8) & 0xFF;
    /* bits 16-23 (08/10): 1 = one seed per 48-bit family (Hide sister seeds),
     * 2 = structure seed only (48-bit structure positions, no biome) */
    int eng_flags = (large >> 16) & 0xFF;
    st->one_per_family = (eng_flags & 1) ? 1 : 0;
    /* Update env's large flag */
    st->large = large_biomes;
    st->pos_only_eligible = conditions_eligible_for_2pass(conds, n_conds);

    /* Build a sorted eval order for top-level conditions: cheapest first.
     * This lets us reject seeds on a fast condition before paying the cost
     * of an expensive one (Monte Carlo, getSpawn, etc.). */
    {
        int idxs[MAX_CONDS]; int64_t costs[MAX_CONDS]; int n_top = 0;
        for (int i = 0; i < n_conds && n_top < MAX_CONDS; i++) {
            if (conds[i].parent_idx == 0 && conds[i].cond_idx > 0) {
                idxs[n_top]  = i;
                costs[n_top] = order_cost(conds, n_conds, conds[i].cond_idx);
                n_top++;
            }
        }
        /* Stable insertion sort by cost — preserves original order on ties
         * so root climate subtrees still run first when they are the cheapest
         * (which they are). */
        for (int a = 1; a < n_top; a++) {
            int idx_a = idxs[a]; int64_t cost_a = costs[a];
            int b = a - 1;
            while (b >= 0 && costs[b] > cost_a) {
                idxs[b+1] = idxs[b]; costs[b+1] = costs[b];
                b--;
            }
            idxs[b+1] = idx_a; costs[b+1] = cost_a;
        }
        for (int i = 0; i < n_top; i++) st->toplevel_order[i] = idxs[i];
        st->n_toplevel = n_top;
    }
    /* ── Auto-adaptation du mode (option 2, façon cubiomes) ────────────────
     * Le mode demandé par l'utilisateur est interprété intelligemment :
     *
     *  - "48-bit family" (FAM48) devient ADAPTATIF :
     *      • structures dep48 seules        → FAM48 pur (1 représentant/famille)
     *      • structures dep48 + dep64        → BLOCKS (préfiltre 48-bit sur les
     *        (biomes/climats/height/…)         structures, puis expand les 65536
     *                                          bits hauts en testant TOUT — exact)
     *      • aucune structure dep48          → INC (balayage incrémental normal,
     *                                          comme cubiomes quand slist est vide)
     *
     *  - "Blocks" force la stratégie BLOCKS (préfiltre + expand) dès qu'il y a
     *    au moins une structure ; sinon INC.
     *
     *  - "Incremental" reste INC.
     *
     * Dans tous les cas le RÉSULTAT est exact : BLOCKS et INC testent l'arbre
     * complet sur chaque seed 64 bits ; FAM48 pur n'est utilisé que lorsque la
     * session ne contient que des conditions dep48 (donc indépendantes des bits
     * hauts), où émettre un représentant par famille est correct et suffisant. */
    int n_dep48 = 0, n_dep64 = 0;
    CLASSIFY_MC = mc;
    classify_session(conds, n_conds, &n_dep48, &n_dep64);

    if (requested_mode == SSA_MODE_FAM48 && (eng_flags & 2) && n_dep48 > 0) {
        /* "Structure seed only": a 48-bit value whose top-level structure
         * POSITIONS pass is a result, whatever the biomes (one per family) */
        st->search_mode = SSA_MODE_FAM48;
    } else if (requested_mode == SSA_MODE_FAM48) {
        if (n_dep48 > 0 && n_dep64 == 0) {
            /* Structures seules. La POSITION ne dépend que des 48 bits, mais la
             * VIABILITÉ (biome) dépend des 64 bits : émettre un simple low
             * (FAM48 pur) donnerait des faux positifs (position candidate sans
             * biome valide). On utilise donc BLOCKS : pré-filtre 48-bit sur la
             * position, puis expansion des 65536 bits hauts avec validation
             * complète du biome. Résultats exacts, comme cubiomes. */
            st->search_mode = SSA_MODE_BLOCKS;
        } else if (n_dep48 > 0 && n_dep64 > 0) {
            st->search_mode = SSA_MODE_BLOCKS;  /* mixte → préfiltre + expand */
        } else {
            st->search_mode = SSA_MODE_INC;     /* pas de structure → incrémental */
        }
    } else if (requested_mode == SSA_MODE_BLOCKS) {
        st->search_mode = (n_dep48 > 0) ? SSA_MODE_BLOCKS : SSA_MODE_INC;
    } else {
        st->search_mode = SSA_MODE_INC;
    }

    /* ── Origine du balayage selon le mode EFFECTIF ────────────────────────
     * En FAM48/BLOCKS, l'espace d'itération est celui des LOWS 48 bits
     * (0..2^48). Un seed_start arbitraire (seed aléatoire de l'UI, souvent
     * proche de 2^62) ne doit donc PAS servir d'origine : sinon chunk_start
     * dépasse 2^48 et la recherche se termine instantanément (remaining<0).
     * On démarre à seed_start masqué sur 48 bits (respecte une reprise), la
     * borne de fin restant 2^48 (gérée via hard_end dans la boucle). */
    st->issued = 0;
    if (st->search_mode == SSA_MODE_FAM48 || st->search_mode == SSA_MODE_BLOCKS) {
        /* iteration space = the 2^48 lows */
        st->next_seed = seed_start & 0xFFFFFFFFFFFFLL;
        uint64_t left = 0x1000000000000ULL - (uint64_t)st->next_seed;
        st->has_end = 1;
        st->span = (seed_count > 0 && (uint64_t)seed_count < left) ? (uint64_t)seed_count : left;
        st->seed_end = st->next_seed + (int64_t)st->span;
    } else {
        st->has_end = seed_count > 0;
        st->span = seed_count > 0 ? (uint64_t)seed_count : 0;
        /* "48-bit family" / "Blocks" requested but the session has no
         * structure → Incremental. The caller's count is in 48-bit units
         * (families of 65 536 seeds): scale it, otherwise a 1 M-seed limit
         * searched 16 seeds and reported 1 M searched. */
        if (requested_mode != SSA_MODE_INC && seed_count > 0)
            st->span = ((uint64_t)seed_count > (UINT64_MAX >> 16)) ? UINT64_MAX
                                                                   : (uint64_t)seed_count << 16;
    }
    st->iter_origin = st->next_seed;
    if (st->search_mode == SSA_MODE_BLOCKS) {
        st->item_size = 64;  /* expand factor 65536 */
    } else if (st->search_mode == SSA_MODE_FAM48) {
        st->item_size = 4096;  /* lots of fast checks per low */
    }
    st->active_workers = n_threads;

    MUTEX_INIT(st->work_mutex);
    MUTEX_INIT(st->result_mutex);

    eng->n_threads = n_threads;
    for (int i = 0; i < n_threads; i++) {
#ifdef _WIN32
        eng->threads[i] = (HANDLE)_beginthreadex(NULL, 0, worker_thread, st, 0, NULL);
#else
        pthread_create(&eng->threads[i], NULL, worker_thread, st);
#endif
    }
    return eng;
}

/* p96: the engine stops by itself after n matches (0 = no limit). Set it
 * right after ssa_engine_create. */
EXPORT void ssa_engine_set_max_found(SsaEngine *eng, int64_t n) {
    if (eng) eng->state.max_found = n > 0 ? n : 0;
    if (eng && n > 0 && eng->state.found_count >= n) eng->stop_flag = 1;
}

EXPORT void ssa_engine_stop(SsaEngine *eng) {
    if (eng) eng->stop_flag = 1;
}

/* Wait for the workers WITHOUT freeing the engine: afterwards the results,
 * the resume point and the profile are final (read them, then _wait). */
EXPORT void ssa_engine_join(SsaEngine *eng) {
    if (!eng || eng->state.joined) return;
    for (int i = 0; i < eng->n_threads; i++) {
#ifdef _WIN32
        WaitForSingleObject(eng->threads[i], INFINITE);
        CloseHandle(eng->threads[i]);
#else
        pthread_join(eng->threads[i], NULL);
#endif
    }
    eng->state.joined = 1;
}

/* Profile: out[3*i..3*i+2] = seeds that reached condition i, seeds that
 * passed it, its own CPU ticks (sampled); out[3*n] = ticks of whole seed
 * tests (same sampling). Returns n (conditions) or 0. */
EXPORT int ssa_engine_profile(SsaEngine *eng, int64_t *out, int max_conds) {
    if (!eng || !out) return 0;
    EngineState *st = &eng->state;
    int n = st->n_conds < max_conds ? st->n_conds : max_conds;
    if (n > MAX_CONDS) n = MAX_CONDS;
    MUTEX_LOCK(st->work_mutex);
    for (int i = 0; i < n; i++) {
        out[3 * i] = st->prof_reached[i];
        out[3 * i + 1] = st->prof_passed[i];
        out[3 * i + 2] = (int64_t)st->prof_ticks[i];
    }
    out[3 * n] = (int64_t)st->prof_total;
    MUTEX_UNLOCK(st->work_mutex);
    return n;
}

/* Same as ssa_engine_profile with 5 values per condition: seeds reached,
 * seeds whose branch passed, own CPU ticks, own checks, own checks passed;
 * then the total ticks. */
EXPORT int ssa_engine_profile2(SsaEngine *eng, int64_t *out, int max_conds) {
    if (!eng || !out) return 0;
    EngineState *st = &eng->state;
    int n = st->n_conds < max_conds ? st->n_conds : max_conds;
    if (n > MAX_CONDS) n = MAX_CONDS;
    MUTEX_LOCK(st->work_mutex);
    for (int i = 0; i < n; i++) {
        out[5 * i] = st->prof_reached[i];
        out[5 * i + 1] = st->prof_passed[i];
        out[5 * i + 2] = (int64_t)st->prof_ticks[i];
        out[5 * i + 3] = st->prof_checks[i];
        out[5 * i + 4] = st->prof_checks_ok[i];
    }
    out[5 * n] = (int64_t)st->prof_total;
    MUTEX_UNLOCK(st->work_mutex);
    return n;
}

EXPORT void ssa_engine_wait(SsaEngine *eng) {
    if (!eng) return;
    ssa_engine_join(eng);
    MUTEX_DESTROY(eng->state.work_mutex);
    MUTEX_DESTROY(eng->state.result_mutex);
    if (eng->state.ring_buf) free((void *)eng->state.ring_buf);
    free(eng->state.co);
    free(eng);
}

EXPORT int ssa_engine_effective_mode(SsaEngine *eng) {
    /* Renvoie le mode RÉELLEMENT utilisé après auto-adaptation :
     * 0=INC, 1=FAM48, 2=BLOCKS. Permet à l'UI d'afficher ce que le moteur a
     * choisi (ex. "48-bit family" → BLOCKS car la session est mixte). */
    return eng ? eng->state.search_mode : -1;
}

EXPORT int ssa_engine_progress(SsaEngine *eng,
                                 int64_t *out_done, int64_t *out_found) {
    if (!eng) { if(out_done)*out_done=0; if(out_found)*out_found=0; return 0; }
    if (out_done)  *out_done  = eng->state.progress;
    if (out_found) *out_found = eng->state.found_count;
    return (eng->state.active_workers > 0) ? 1 : 0;
}

/* Drain up to max_out matches from the ring buffer.
 * Returns number written. Python calls this instead of using a callback
 * to avoid acquiring the GIL on every single match. */
/* First seed (iteration-space units: seed in INC, 48-bit low in FAM48 /
 * BLOCKS) not yet fully tested. Restarting a search there, in the same mode,
 * re-tests at most one chunk per thread and never skips a seed. */
EXPORT int64_t ssa_engine_resume_point(SsaEngine *eng) {
    if (!eng) return 0;
    EngineState *st = &eng->state;
    MUTEX_LOCK(st->work_mutex);
    /* compared as unsigned offsets from the scan origin: an Incremental scan
     * that crosses INT64_MAX continues at INT64_MIN, and a plain signed min()
     * then picked the wrapped next_seed and skipped the chunks in progress */
    uint64_t o = (uint64_t)st->iter_origin;
    uint64_t best = (uint64_t)st->next_seed - o;
    int n = st->n_slots < MAX_THREADS ? st->n_slots : MAX_THREADS;
    for (int i = 0; i < n; i++)
        if (st->cur_busy[i] && (uint64_t)st->cur_chunk[i] - o < best)
            best = (uint64_t)st->cur_chunk[i] - o;
    MUTEX_UNLOCK(st->work_mutex);
    return (int64_t)(o + best);
}

EXPORT int ssa_engine_drain_matches(SsaEngine *eng,
                                     int64_t *out_seeds, int max_out) {
    if (!eng || !out_seeds || max_out <= 0) return 0;
    EngineState *st = &eng->state;
    int n = 0;
    while (n < max_out) {
        int64_t tail = st->ring_tail;
        if (tail >= st->ring_head) break;
        out_seeds[n++] = st->ring_buf[tail & (RING_CAP-1)];
        st->ring_tail = tail + 1;
    }
    return n;
}

EXPORT size_t ssa_sizeof_ssacond(void) { return sizeof(SsaCond); }
/* the statistics' clock (08/10): Python measures checks done outside the engine
 * (Exact Y post-filter) in the same unit */
EXPORT uint64_t ssa_ticks_now(void) { return SSA_TICKS(); }

EXPORT int ssa_ctype_spiral(void)             { return CTYPE_SPIRAL; }
EXPORT int ssa_ctype_scale_to_nether(void)    { return CTYPE_SCALE_TO_NETHER; }
EXPORT int ssa_ctype_scale_to_overworld(void) { return CTYPE_SCALE_TO_OVERWORLD; }
EXPORT int ssa_ctype_first_stronghold(void)   { return CTYPE_FIRST_STRONGHOLD; }
EXPORT int ssa_ctype_stronghold(void)         { return CTYPE_STRONGHOLD; }
EXPORT int ssa_ctype_structure_ow(void)       { return CTYPE_STRUCTURE_OW; }

/* Récupère salt/regionSize/chunkRange d'une structure pour préparer les jobs
 * GPU (sans réimplémenter getStructureConfig sur GPU). 1=ok, 0=structure sans config. */
EXPORT int ssa_get_struct_config(int struct_type, int mc,
        int32_t *out_salt, int32_t *out_region_size, int32_t *out_chunk_range) {
    StructureConfig sc;
    if (!getStructureConfig(struct_type, mc, &sc)) return 0;
    if (out_salt)        *out_salt        = sc.salt;
    if (out_region_size) *out_region_size = sc.regionSize;
    if (out_chunk_range) *out_chunk_range = sc.chunkRange;
    return 1;
}

/* Algorithme de position GPU d'une structure :
 *   0=FEATURE, 1=LARGE, 2=OUTPOST, 3=END_CITY, -1=non supporté (CPU gère). */
EXPORT int ssa_struct_gpu_algo(int struct_type) {
    switch (struct_type) {
        case Feature: case Desert_Pyramid: case Jungle_Pyramid:
        case Swamp_Hut: case Igloo: case Village: case Ocean_Ruin:
        case Shipwreck: case Ruined_Portal: case Ruined_Portal_N:
        case Ancient_City: case Trail_Ruins: case Trial_Chambers:
        case Abandoned_Camp:
            return 0;
        case Monument: case Mansion:
            return 1;
        case Outpost:
            return 2;
        case End_City:
            return 3;
        default:
            return -1;
    }
}
EXPORT int ssa_ctype_structure_nether(void)   { return CTYPE_STRUCTURE_NETHER; }
EXPORT int ssa_ctype_structure_end(void)      { return CTYPE_STRUCTURE_END; }
EXPORT int ssa_ctype_mineshaft(void)          { return CTYPE_MINESHAFT; }
EXPORT int ssa_ctype_slime(void)              { return CTYPE_SLIME; }
EXPORT int ssa_ctype_spawn_feature(void)      { return CTYPE_SPAWN_FEATURE; }
EXPORT int ssa_ctype_elytra_spawn(void)       { return CTYPE_ELYTRA_SPAWN; }
EXPORT int ssa_ctype_ravine(void)             { return CTYPE_RAVINE; }
EXPORT int ssa_ctype_feature116(void)         { return CTYPE_FEATURE116; }
EXPORT int ssa_ctype_spawn(void)              { return CTYPE_SPAWN; }
EXPORT int ssa_ctype_biome_filter(void)       { return CTYPE_BIOME_FILTER; }
EXPORT int ssa_ctype_biome_sample(void)       { return CTYPE_BIOME_SAMPLE; }
EXPORT int ssa_ctype_biome_center(void)       { return CTYPE_BIOME_CENTER; }
EXPORT int ssa_ctype_climate_minmax(void)     { return CTYPE_CLIMATE_MINMAX; }
EXPORT int ssa_ctype_climate_area(void)       { return CTYPE_CLIMATE_AREA; }
EXPORT int ssa_ctype_crunchiness(void)        { return CTYPE_CRUNCHINESS; }
EXPORT int ssa_ctype_climate_noise(void)      { return CTYPE_CLIMATE_NOISE; }
EXPORT int ssa_ctype_noise_sample(void)       { return CTYPE_NOISE_SAMPLE; }
EXPORT int ssa_ctype_height(void)             { return CTYPE_HEIGHT; }
EXPORT int ssa_ctype_logic_or(void)           { return CTYPE_LOGIC_OR; }
EXPORT int ssa_ctype_logic_not(void)          { return CTYPE_LOGIC_NOT; }

EXPORT int ssa_variant_abandoned(void)        { return VARIANT_ABANDONED; }
EXPORT int ssa_variant_not_abandoned(void)    { return VARIANT_NOT_ABANDONED; }
EXPORT int ssa_variant_basement(void)         { return VARIANT_BASEMENT; }
EXPORT int ssa_variant_no_basement(void)      { return VARIANT_NO_BASEMENT; }

/* Teste si le village a la position (x,z) est abandonne (zombie) pour cette
 * seed. Fait le biome check (pour obtenir le bon biome_id) puis getVariant.
 * Retourne 1 si abandonne, 0 sinon. Utilise par l'affichage carte. */
EXPORT int ssa_village_abandoned(int mc, int large, uint64_t seed, int x, int z)
{
    Generator g;
    setupGenerator(&g, mc, large ? LARGE_BIOMES : 0);
    applySeed(&g, DIM_OVERWORLD, seed);
    int biome_id = isViableStructurePos(Village, &g, x, z, 0);
    if (!biome_id) return 0;
    StructureVariant sv;
    memset(&sv, 0, sizeof(sv));
    getVariant(&sv, Village, mc, seed, x, z, biome_id);
    return sv.abandoned ? 1 : 0;
}

/* ───────────────────────────────────────────────────────────────────────────
 * ssa_test_seeds_batch — test CPU complet d'un LOT de seeds (mode GPU).
 *
 * Utilisé par le pipeline GPU : le GPU pré-filtre les seeds sur les positions
 * de structures (48 bits), puis ce point d'entrée teste les survivantes avec
 * l'arbre COMPLET (biomes, climats, height, spawn…), exactement comme le worker
 * de recherche. Les seeds qui passent TOUT sont écrites dans out_seeds.
 *
 * Mono-thread (le parallélisme massif est déjà fait par le GPU en amont ; ici on
 * ne traite qu'une fraction des seeds). Renvoie le nombre de seeds retenues.
 * ─────────────────────────────────────────────────────────────────────────── */
static int64_t test_seeds_batch_impl(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        int64_t *out_seeds, int64_t out_cap, SsaProf *prof, volatile int *stop,
        const int64_t *cand_off, const int32_t *cand_xz, int cand_node);

EXPORT int64_t ssa_test_seeds_batch(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        int64_t *out_seeds, int64_t out_cap) {
    return test_seeds_batch_impl(conds, n_conds, mc, large, in_seeds, n_in,
                                 out_seeds, out_cap, NULL, NULL, NULL, NULL, 0);
}

/* Same, with the per-condition statistics of the search engine (01/10): the
 * GPU pipelines validate their survivors here, and their sessions had no stats.
 * prof_out = 5 * n_conds + 1 int64 counters, ADDED to (atomically: several
 * validator threads share one buffer) — per condition: seeds reached, branch
 * passed, own ticks (sampled 1 seed in 32), checks, checks passed; then the
 * ticks of the whole seed tests. Same counting as ssa_engine_profile2. */
/* (18/10) Same as ssa_test_seeds_batch_prof, stoppable: *stop != 0 ends the
 * batch at once, also INSIDE a seed (spiral loops, biome filters — as the
 * search worker): a session costing seconds per seed (a spiral over a whole
 * map) kept Stop / Pause waiting for whole validation pieces, all buttons
 * greyed. After a stop the return value is meaningless for the seeds not
 * finished (the caller does not count that piece). prof_out may be NULL. */
EXPORT int64_t ssa_test_seeds_batch_stop(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        int64_t *out_seeds, int64_t out_cap, int64_t *prof_out, volatile int *stop);

EXPORT int64_t ssa_test_seeds_batch_prof(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        int64_t *out_seeds, int64_t out_cap, int64_t *prof_out) {
    return ssa_test_seeds_batch_stop(conds, n_conds, mc, large, in_seeds, n_in,
                                     out_seeds, out_cap, prof_out, NULL);
}

EXPORT int64_t ssa_test_seeds_batch_stop(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        int64_t *out_seeds, int64_t out_cap, int64_t *prof_out, volatile int *stop) {
    if (!prof_out)
        return test_seeds_batch_impl(conds, n_conds, mc, large, in_seeds, n_in,
                                     out_seeds, out_cap, NULL, stop, NULL, NULL, 0);
    SsaProf *pf = (SsaProf *)calloc(1, sizeof(SsaProf));
    int64_t kept = test_seeds_batch_impl(conds, n_conds, mc, large, in_seeds, n_in,
                                         out_seeds, out_cap, pf, stop, NULL, NULL, 0);
    if (pf) {
        int n = n_conds < MAX_CONDS ? n_conds : MAX_CONDS;
        for (int i = 0; i < n; i++) {
            __atomic_fetch_add(&prof_out[5 * i],     pf->reached[i],   __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * i + 1], pf->passed[i],    __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * i + 2], (int64_t)pf->ticks[i], __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * i + 3], pf->checks[i],    __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * i + 4], pf->checks_ok[i], __ATOMIC_RELAXED);
        }
        __atomic_fetch_add(&prof_out[5 * n], (int64_t)pf->total_ticks, __ATOMIC_RELAXED);
        free(pf);
    }
    return kept;
}

static int64_t test_seeds_batch_impl(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        int64_t *out_seeds, int64_t out_cap, SsaProf *prof, volatile int *stop,
        const int64_t *cand_off, const int32_t *cand_xz, int cand_node) {
    if (n_conds <= 0 || n_conds > MAX_CONDS || n_in <= 0) return 0;

    /* Ordre d'évaluation des enfants, propre à CET appel (thread-safe) */
    ChildOrderCache *co = child_order_new(conds, n_conds);
    if (!co) return 0;

    /* toplevel_order trié cheap-first (copie de la logique de create) */
    int toplevel_order[MAX_CONDS]; int n_toplevel = 0;
    {
        int idxs[MAX_CONDS]; int64_t costs[MAX_CONDS]; int n_top = 0;
        for (int i = 0; i < n_conds && n_top < MAX_CONDS; i++) {
            if (conds[i].parent_idx == 0 && conds[i].cond_idx > 0) {
                idxs[n_top]  = i;
                costs[n_top] = order_cost(conds, n_conds, conds[i].cond_idx);
                n_top++;
            }
        }
        for (int a = 1; a < n_top; a++) {
            int idx_a = idxs[a]; int64_t cost_a = costs[a]; int b = a - 1;
            while (b >= 0 && costs[b] > cost_a) {
                idxs[b+1] = idxs[b]; costs[b+1] = costs[b]; b--;
            }
            idxs[b+1] = idx_a; costs[b+1] = cost_a;
        }
        for (int i = 0; i < n_top; i++) toplevel_order[i] = idxs[i];
        n_toplevel = n_top;
    }

    /* Env identique au worker */
    SsaEnv env;
    memset(&env, 0, sizeof(env));
    env.co = co;
    env.prof = prof;                    /* per-condition stats (NULL = off) */
    env.stop_flag = stop;               /* (18/10) NULL = not stoppable */
    env.mc = mc; env.large = large; TF_LARGE_T = large ? 1 : 0;
    env.current_dim = -2;
    env.gbn_seed = ~0ULL; env.gbn_nmax = -999;
    for (int i = 0; i < NP_MAX; i++)
        for (int s = 0; s < CLIM_NSLOT; s++) {
            env.climate_cache_nmax[i][s] = -2;
            env.climate_cache_seed[i][s] = 0xdeadbeefcafebabeULL; env.clazy[i].valid = 0;
        }
    uint32_t flags = large ? LARGE_BIOMES : 0;
    setupGenerator(&env.g, mc, flags);

    CondCache caches[MAX_CONDS];
    memset(caches, 0, sizeof(caches));

    int64_t kept = 0;
    for (int64_t i = 0; i < n_in; i++) {
        if (stop && *stop) break;
        env.seed = (uint64_t)in_seeds[i];
        env.sn_ow_ready = 0;
        env.sn_end_ready = 0;
        /* BUG fixed 26/09: the generator must be re-seeded for EVERY seed.
         * Without this reset env_set_dim() saw "same dimension" and kept the
         * biomes of the FIRST seed of the batch → every biome / viability test
         * of the GPU-survivor validation used the wrong world. */
        env.current_dim = -2;
        if (cand_xz && cand_off) {           /* (19/10) GPU-kept spiral positions */
            env.cand_node = cand_node;
            env.cand_xz = cand_xz + 2 * cand_off[i];
            env.cand_n = (int)(cand_off[i + 1] - cand_off[i]);
        }
        prof_seed_begin(prof);
        /* every seed is timed here (02/10): the counter restarts at each call and
         * the GPU validators call with a few survivors at a time, so the engine's
         * « 1 seed in 32 » sampling never fired → no time at all (« — » in the
         * stats). The survivors are few and costly: timing them all is free. */
        if (prof) prof->timing = 1;
        uint64_t pt0 = (prof && prof->timing) ? SSA_TICKS() : 0;
        int ok = ssa_test_seed_sorted(&env, conds, n_conds, caches,
                                      toplevel_order, n_toplevel);
        if (prof && prof->timing) prof->total_ticks += SSA_TICKS() - pt0;
        /* (18/10) a Stop during the test may have cut a branch short (a NOT
         * over it would pass): that seed is not kept (its piece is re-tested) */
        if (stop && *stop) break;
        if (ok) {
            if (kept < out_cap) out_seeds[kept] = in_seeds[i];
            kept++;
        }
    }
    free(co);
    return kept;
}

/* (19/10) index of grid offset (u, v) from the spiral's centre in the order
 * of spiral_next: +x 1, +z 1, -x 2, -z 2, +x 3 … (0 = the centre) */
static int64_t spiral_order_index(int64_t u, int64_t v)
{
    if (!u && !v) return 0;
    int64_t idx = 0, x = 0, z = 0;
    for (int64_t s = 0; ; s++) {
        int64_t L = s / 2 + 1; int d = (int)(s & 3);
        int64_t dx = (d == 0) - (d == 2), dz = (d == 1) - (d == 3);
        if (dx) { if (v == z) { int64_t t = (u - x) * dx; if (t >= 1 && t <= L) return idx + t; } }
        else    { if (u == x) { int64_t t = (v - z) * dz; if (t >= 1 && t <= L) return idx + t; } }
        x += dx * L; z += dz * L; idx += L;
        if (s > 8 * (llabs(u) + llabs(v)) + 16) return INT64_MAX;     /* not on the grid */
    }
}
typedef struct { int64_t key; int32_t x, z; } CandKey;
static int cand_cmp(const void *a, const void *b)
{
    int64_t ka = ((const CandKey *)a)->key, kb = ((const CandKey *)b)->key;
    return (ka > kb) - (ka < kb);
}

/* (19/10) ssa_test_seeds_batch where ONE top-level spiral (cand_node, 1-based)
 * visits only the positions a GPU scan kept: seed i's are cand_xz[2*cand_off[i]
 * .. 2*cand_off[i+1]) (any order: sorted here into the spiral's own order, so
 * the first match is the CPU's). Everything else is the normal full test, so
 * the result is the CPU's as long as the GPU kept every position that passes.
 * cand_xz is reordered in place. */
EXPORT int64_t ssa_test_seeds_cand(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_seeds, int64_t n_in,
        const int64_t *cand_off, int32_t *cand_xz, int cand_node,
        int64_t *out_seeds, int64_t out_cap, int64_t *prof_out, volatile int *stop)
{
    if (cand_node < 1 || cand_node > n_conds || !cand_off || !cand_xz) return 0;
    const SsaCond *sp = &conds[cand_node - 1];
    if (sp->ctype != CTYPE_SPIRAL || sp->parent_idx != 0) return 0;
    int step = sp->step > 0 ? sp->step : 512;
    int32_t bx1, bz1, bx2, bz2;
    if (sp->rmax > 0) { int32_t rb = sp->rmax - 1; bx1 = -rb; bz1 = -rb; bx2 = rb; bz2 = rb; }
    else { bx1 = sp->x1; bz1 = sp->z1; bx2 = sp->x2; bz2 = sp->z2; }
    SpiralIter it;
    spiral_init(&it, bx1, bz1, bx2, bz2, step, 0, 0, 0, 0, 0);   /* top level: origin 0, 0 */
    for (int64_t i = 0; i < n_in; i++) {
        int64_t a = cand_off[i], b = cand_off[i + 1];
        if (b - a < 2) continue;
        CandKey *k = (CandKey *)malloc(sizeof(CandKey) * (size_t)(b - a));
        if (!k) continue;
        for (int64_t j = a; j < b; j++) {
            int32_t x = cand_xz[2*j], z = cand_xz[2*j+1];
            k[j-a].x = x; k[j-a].z = z;
            k[j-a].key = spiral_order_index((int64_t)SSA_FLOORDIV(x, step) - it.rx,
                                            (int64_t)SSA_FLOORDIV(z, step) - it.rz);
        }
        qsort(k, (size_t)(b - a), sizeof(CandKey), cand_cmp);
        for (int64_t j = a; j < b; j++) { cand_xz[2*j] = k[j-a].x; cand_xz[2*j+1] = k[j-a].z; }
        free(k);
    }
    if (!prof_out)
        return test_seeds_batch_impl(conds, n_conds, mc, large, in_seeds, n_in, out_seeds,
                                     out_cap, NULL, stop, cand_off, cand_xz, cand_node);
    SsaProf *pf = (SsaProf *)calloc(1, sizeof(SsaProf));
    int64_t kept = test_seeds_batch_impl(conds, n_conds, mc, large, in_seeds, n_in, out_seeds,
                                         out_cap, pf, stop, cand_off, cand_xz, cand_node);
    if (pf) {
        int n = n_conds < MAX_CONDS ? n_conds : MAX_CONDS;
        for (int q = 0; q < n; q++) {
            __atomic_fetch_add(&prof_out[5 * q],     pf->reached[q],   __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * q + 1], pf->passed[q],    __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * q + 2], (int64_t)pf->ticks[q], __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * q + 3], pf->checks[q],    __ATOMIC_RELAXED);
            __atomic_fetch_add(&prof_out[5 * q + 4], pf->checks_ok[q], __ATOMIC_RELAXED);
        }
        __atomic_fetch_add(&prof_out[5 * n], (int64_t)pf->total_ticks, __ATOMIC_RELAXED);
        free(pf);
    }
    return kept;
}

/* (q446) values ×10 000 of a climate noise at n quart positions (xz pairs), with
 * « up to » nmax octaves or the PICKED ones (omask != 0) — the noise the
 * climate conditions read (tests, the value shown at a located spot) */
EXPORT int ssa_climate_values(int mc, int large, int64_t seed, int para, int nmax,
                              uint32_t omask, const int32_t *xz, int n, double *out)
{
    if (para < 0 || para >= NP_MAX || n < 0) return 1;
    SsaEnv *env = (SsaEnv *)calloc(1, sizeof(SsaEnv));
    if (!env) return 1;
    env->mc = mc; env->large = large; env->seed = (uint64_t)seed;
    env->current_dim = -2;
    env->gbn_seed = ~0ULL; env->gbn_nmax = -999;
    for (int i = 0; i < NP_MAX; i++)
        for (int k = 0; k < CLIM_NSLOT; k++) {
            env->climate_cache_nmax[i][k] = -2;
            env->climate_cache_seed[i][k] = 0xdeadbeefcafebabeULL; env->clazy[i].valid = 0;
        }
    SsaCond c;
    memset(&c, 0, sizeof(c));
    c.climate_nmax = nmax; c.climate_omask = omask;
    const DoublePerlinNoise *dp = clim_dp_c(env, &c, para);
    for (int i = 0; i < n; i++)
        out[i] = sampleDoublePerlin(dp, xz[2*i], 0, xz[2*i+1]) * 10000.0;
    free(env);
    return 0;
}

/* (19/10) the spiral's order index of each (x, z) grid position (tests) */
EXPORT void ssa_spiral_order(int32_t x1, int32_t z1, int32_t x2, int32_t z2, int step,
                             const int32_t *xz, int n, int64_t *out)
{
    SpiralIter it;
    spiral_init(&it, x1, z1, x2, z2, step > 0 ? step : 512, 0, 0, 0, 0, 0);
    for (int i = 0; i < n; i++)
        out[i] = spiral_order_index((int64_t)SSA_FLOORDIV(xz[2*i], step) - it.rx,
                                    (int64_t)SSA_FLOORDIV(xz[2*i+1], step) - it.rz);
}

/* ───────────────────────────────────────────────────────────────────────────
 * ssa_test_lows48 — the 48-bit structure-position pre-filter of the BLOCKS
 * worker, for a LIST of 48-bit values (08/10: "48-bit family" on a seed list
 * expands every listed seed to its 65 536 sister seeds; the lows whose
 * structure positions already fail skip their 65 536 full tests). Writes the
 * lows that may match into out_lows; returns their count. Conservative: a
 * low is kept unless a top-level structure POSITION fails (as the worker).
 * ─────────────────────────────────────────────────────────────────────────── */
EXPORT int64_t ssa_test_lows48(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_lows, int64_t n_in,
        int64_t *out_lows, int64_t out_cap) {
    if (n_conds <= 0 || n_conds > MAX_CONDS || n_in <= 0) return 0;
    ChildOrderCache *co = child_order_new(conds, n_conds);
    if (!co) return 0;
    SsaEnv env;
    memset(&env, 0, sizeof(env));
    env.co = co;
    env.mc = mc; env.large = large; TF_LARGE_T = large ? 1 : 0;
    env.current_dim = -2;
    env.gbn_seed = ~0ULL; env.gbn_nmax = -999;
    for (int i = 0; i < NP_MAX; i++)
        for (int s = 0; s < CLIM_NSLOT; s++) {
            env.climate_cache_nmax[i][s] = -2;
            env.climate_cache_seed[i][s] = 0xdeadbeefcafebabeULL; env.clazy[i].valid = 0;
        }
    setupGenerator(&env.g, mc, large ? LARGE_BIOMES : 0);
    CondCache caches[MAX_CONDS];
    memset(caches, 0, sizeof(caches));
    int64_t kept = 0;
    for (int64_t i = 0; i < n_in; i++) {
        uint64_t low = (uint64_t)in_lows[i] & 0xFFFFFFFFFFFFULL;
        env.seed = low;
        env.sn_ow_ready = 0;
        env.sn_end_ready = 0;
        env.current_dim = -2;
        if (ssa_test_seed_pos_only(&env, conds, n_conds, caches)) {
            if (kept < out_cap) out_lows[kept] = (int64_t)low;
            kept++;
        }
    }
    free(co);
    return kept;
}

/* ───────────────────────────────────────────────────────────────────────────
 * ssa_explain_seed — WHERE does one seed match? (27/09)
 *
 * Evaluates the tree exactly like the search (same engine, so the same answer
 * and the same positions as the result: Monte-Carlo noise samples, spirals,
 * scale-to-dimension…) and returns, for every condition (cond_idx k → slot
 * k-1), the position where it was satisfied on the successful path.
 * out_valid[k-1] = 1 when a position is known. Returns 1 if the seed matches.
 * (Before, the UI re-evaluated with the Python evaluator, which differs on
 * Monte-Carlo noise samples: far results showed no location at all.)
 * ─────────────────────────────────────────────────────────────────────────── */
static int explain_impl(const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
                        int32_t *out_xz, uint8_t *out_valid,
                        uint8_t *out_reached, uint8_t *out_passed);

EXPORT int ssa_explain_seed(
        const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
        int32_t *out_xz, uint8_t *out_valid) {
    return explain_impl(conds, n_conds, mc, large, seed, out_xz, out_valid, NULL, NULL);
}

/* ssa_eval_single — ONE condition (conds[0], cond_idx 1, no children) of a
 * seed, evaluated at a given parent position with exactly the search's code.
 * The Python evaluator calls it for the conditions it cannot reproduce
 * bit for bit (Monte-Carlo noise samples: the C draws the same random
 * sample order as cubiomes-viewer). Returns 1 if the condition passes and
 * writes the position it hands to its children in out_xz[0..1]. */
static int eval_single_impl(const SsaCond *conds, int mc, int large, int64_t seed,
                            int32_t at_x, int32_t at_z, int has_y, int32_t at_y, int32_t *out_xz,
                            int32_t *samples_xz, int samples_cap, int *n_samples, int32_t *out_y);

/* (18/10) The instances of ONE structure condition around (at_x, at_z), as the
 * search sees them (any dimension, variants, End city terrain): up to `maxn`
 * positions in out_xz, stop after `stop_at` (<= 0: all), coordinate sums in
 * sums[0..1]. Returns the number found (-1: structure unknown in mc). Used by
 * the Python evaluator so both evaluators share the dimension rules. */
EXPORT int ssa_struct_collect_one(const SsaCond *cond, int mc, int large, int64_t seed,
                                  int32_t at_x, int32_t at_z, int32_t *out_xz, int maxn,
                                  int stop_at, int64_t *sums)
{
    if (!cond) return -1;
    SsaEnv *env = (SsaEnv *)calloc(1, sizeof(SsaEnv));
    if (!env) return -1;
    env->mc = mc; env->large = large; TF_LARGE_T = large ? 1 : 0;
    env->current_dim = -2;
    setupGenerator(&env->g, mc, large ? LARGE_BIOMES : 0);
    env->seed = (uint64_t)seed;
    CondCache cache;
    memset(&cache, 0, sizeof(cache));
    int cap = maxn > 0 ? maxn : 1;
    Pos *pts = (Pos *)malloc(sizeof(Pos) * (size_t)cap);
    int64_t xs = 0, zs = 0;
    int n = -1;
    if (pts) {
        n = struct_collect(env, cond, 1, &cache, at_x, at_z, pts, cap, stop_at, &xs, &zs);
        int k = n < cap ? n : cap;
        for (int i = 0; out_xz && i < k; i++) { out_xz[2*i] = pts[i].x; out_xz[2*i+1] = pts[i].z; }
        free(pts);
    }
    if (sums) { sums[0] = xs; sums[1] = zs; }
    free(env);
    return n;
}

/* (18/10) Map helpers for the End. g: an End generator of the seed.
 * ssa_end_city_filter keeps, in place, the (x, z) pairs whose End city has
 * a high enough island (isViableEndCityTerrain) and returns how many stay. */
/* (29/10) cubiomes_wrap.find_structures_in_box in one call (the map: a 4096-block
 * block holds 65 536 buried-treasure regions — the Python loop held the GIL and
 * the map stuttered). Same order: regions sorted by |r - centre| (ties: lower r
 * first), rx outer, rz inner; stops at max_count. Returns the count. */
static int sfb_cmp_c;
static int sfb_cmp(const void *a, const void *b)
{
    int ra = *(const int *)a, rb = *(const int *)b;
    int da = abs(ra - sfb_cmp_c), db = abs(rb - sfb_cmp_c);
    if (da != db) return da < db ? -1 : 1;
    return ra < rb ? -1 : (ra > rb);
}
static void sfb_order(int *r, int lo, int hi, int c)
{
    /* stable sort by |r - c| of an ascending range: hand-merged, no qsort state */
    int n = hi - lo + 1, k = 0;
    r[k++] = c;
    for (int d = 1; k < n; d++) {
        if (c - d >= lo) r[k++] = c - d;
        if (c + d <= hi && k < n) r[k++] = c + d;
    }
    (void)sfb_cmp;
}
static inline int sfb_floordiv(int a, int b) { return a >= 0 ? a / b : -((-a + b - 1) / b); }

EXPORT int ssa_find_structures_box(Generator *g, int stype, int mc, uint64_t seed,
                                   int region_blocks, int x1, int z1, int x2, int z2,
                                   int verify, int flags, int32_t *out, int max_count)
{
    int rx0 = sfb_floordiv(x1, region_blocks) - 1, rx1 = sfb_floordiv(x2, region_blocks) + 1;
    int rz0 = sfb_floordiv(z1, region_blocks) - 1, rz1 = sfb_floordiv(z2, region_blocks) + 1;
    int cx = sfb_floordiv(sfb_floordiv(x1 + x2, 2), region_blocks);
    int cz = sfb_floordiv(sfb_floordiv(z1 + z2, 2), region_blocks);
    int nx = rx1 - rx0 + 1, nz = rz1 - rz0 + 1;
    if (nx <= 0 || nz <= 0) return 0;
    int *ox = (int *)malloc(sizeof(int) * (size_t)(nx + nz));
    if (!ox) return -1;
    int *oz = ox + nx;
    /* centre clamped into the range keeps the |r - c| order */
    if (cx < rx0 || cx > rx1 || cz < rz0 || cz > rz1) {
        /* generic: insertion by distance (rare: the centre is always inside) */
        for (int i = 0; i < nx; i++) ox[i] = rx0 + i;
        for (int i = 0; i < nz; i++) oz[i] = rz0 + i;
        sfb_cmp_c = cx; qsort(ox, nx, sizeof(int), sfb_cmp);
        sfb_cmp_c = cz; qsort(oz, nz, sizeof(int), sfb_cmp);
    } else {
        sfb_order(ox, rx0, rx1, cx);
        sfb_order(oz, rz0, rz1, cz);
    }
    int n = 0;
    for (int i = 0; i < nx && n < max_count; i++) {
        for (int j = 0; j < nz && n < max_count; j++) {
            Pos p;
            if (!getStructurePos(stype, mc, seed, ox[i], oz[j], &p)) continue;
            if (!(x1 <= p.x && p.x <= x2 && z1 <= p.z && p.z <= z2)) continue;
            if (verify && !isViableStructurePos(stype, g, p.x, p.z, flags)) continue;
            out[2 * n] = p.x; out[2 * n + 1] = p.z; n++;
        }
    }
    free(ox);
    return n;
}

EXPORT int ssa_end_city_filter(Generator *g, int32_t *xz, int n)
{
    if (!g || !xz || n <= 0) return 0;
    SurfaceNoise sn;
    initSurfaceNoise(&sn, DIM_END, g->seed);
    int k = 0;
    for (int i = 0; i < n; i++) {
        if (isViableEndCityTerrain(g, &sn, xz[2*i], xz[2*i+1])) {
            xz[2*k] = xz[2*i]; xz[2*k+1] = xz[2*i+1]; k++;
        }
    }
    return k;
}

/* 1 when the End city at block (x, z) has a ship (its pieces include END_SHIP). */
EXPORT int ssa_end_city_has_ship(uint64_t seed, int32_t x, int32_t z)
{
    Piece pieces[END_CITY_PIECES_MAX];
    int n = getEndCityPieces(pieces, seed, x >> 4, z >> 4);
    for (int i = 0; i < n; i++)
        if (pieces[i].type == END_SHIP) return 1;
    return 0;
}

void sampleNoiseColumnEnd(double column[], const SurfaceNoise *sn, const EndNoise *en,
                          int x, int z, int colymin, int colymax);
/* (biomenoise.c, not in its header) — declared here: newer GCC (w64devkit)
 * makes an implicit declaration an error */
int getSurfaceHeight(const double ncol00[], const double ncol01[],
        const double ncol10[], const double ncol11[],
        int colymin, int colymax, int blockspercell, double dx, double dz);
#define ssa_snce sampleNoiseColumnEnd
/* (18/10) isViableEndCityTerrain's corner heights over the FULL height range:
 * cubiomes stops at y 71 (cells 15-18: enough for its ≥ 60 test), the game
 * takes the real ground, up to y 127 (islands above 71 put the city higher) */
static int ssa_end_city_ground_full(const Generator *g, const SurfaceNoise *sn,
        int blockX, int blockZ)
{
    const EndNoise *en = &g->en;
    int chunkX = blockX >> 4;
    int chunkZ = blockZ >> 4;
    blockX = chunkX * 16 + 7;
    blockZ = chunkZ * 16 + 7;
    int cellx = (blockX >> 3);
    int cellz = (blockZ >> 3);

    enum { y0 = 15, y1 = 32, yn = y1-y0+1 };
    double ncol[3][3][yn];

    ssa_snce(ncol[0][0], sn, en, cellx, cellz, y0, y1);
    ssa_snce(ncol[0][1], sn, en, cellx, cellz+1, y0, y1);
    ssa_snce(ncol[1][0], sn, en, cellx+1, cellz, y0, y1);
    ssa_snce(ncol[1][1], sn, en, cellx+1, cellz+1, y0, y1);

    int h00, h01, h10, h11;
    h00 = getSurfaceHeight(ncol[0][0], ncol[0][1], ncol[1][0], ncol[1][1],
            y0, y1, 4, (blockX & 7) / 8.0, (blockZ & 7) / 8.0);

    uint64_t cs;
    if (en->mc <= MC_1_18)
        setSeed(&cs, chunkX + chunkZ * 10387313ULL);
    else
        cs = chunkGenerateRnd(g->seed, chunkX, chunkZ);

    switch (nextInt(&cs, 4))
    {
    case 0: // (++) 0
        ssa_snce(ncol[0][2], sn, en, cellx+0, cellz+2, y0, y1);
        ssa_snce(ncol[1][2], sn, en, cellx+1, cellz+2, y0, y1);
        ssa_snce(ncol[2][0], sn, en, cellx+2, cellz+0, y0, y1);
        ssa_snce(ncol[2][1], sn, en, cellx+2, cellz+1, y0, y1);
        ssa_snce(ncol[2][2], sn, en, cellx+2, cellz+2, y0, y1);
        h01 = getSurfaceHeight(ncol[0][1], ncol[0][2], ncol[1][1], ncol[1][2],
                y0, y1, 4, ((blockX    ) & 7) / 8.0, ((blockZ + 5) & 7) / 8.0);
        h10 = getSurfaceHeight(ncol[1][0], ncol[1][1], ncol[2][0], ncol[2][1],
                y0, y1, 4, ((blockX + 5) & 7) / 8.0, ((blockZ    ) & 7) / 8.0);
        h11 = getSurfaceHeight(ncol[1][1], ncol[1][2], ncol[2][1], ncol[2][2],
                y0, y1, 4, ((blockX + 5) & 7) / 8.0, ((blockZ + 5) & 7) / 8.0);
        break;

    case 1: // (-+) 90
        ssa_snce(ncol[0][2], sn, en, cellx+0, cellz+2, y0, y1);
        ssa_snce(ncol[1][2], sn, en, cellx+1, cellz+2, y0, y1);
        h01 = getSurfaceHeight(ncol[0][1], ncol[0][2], ncol[1][1], ncol[1][2],
                y0, y1, 4, ((blockX    ) & 7) / 8.0, ((blockZ + 5) & 7) / 8.0);
        h10 = getSurfaceHeight(ncol[0][0], ncol[0][1], ncol[1][0], ncol[1][1],
                y0, y1, 4, ((blockX - 5) & 7) / 8.0, ((blockZ    ) & 7) / 8.0);
        h11 = getSurfaceHeight(ncol[0][1], ncol[0][2], ncol[1][1], ncol[1][2],
                y0, y1, 4, ((blockX - 5) & 7) / 8.0, ((blockZ + 5) & 7) / 8.0);
        break;

    case 2: // (--) 180
        h01 = getSurfaceHeight(ncol[0][0], ncol[0][1], ncol[1][0], ncol[1][1],
                y0, y1, 4, ((blockX    ) & 7) / 8.0, ((blockZ - 5) & 7) / 8.0);
        h10 = getSurfaceHeight(ncol[0][0], ncol[0][1], ncol[1][0], ncol[1][1],
                y0, y1, 4, ((blockX - 5) & 7) / 8.0, ((blockZ    ) & 7) / 8.0);
        h11 = getSurfaceHeight(ncol[0][0], ncol[0][1], ncol[1][0], ncol[1][1],
                y0, y1, 4, ((blockX - 5) & 7) / 8.0, ((blockZ - 5) & 7) / 8.0);
        break;

    case 3: // (+-) 270
        ssa_snce(ncol[2][0], sn, en, cellx+2, cellz+0, y0, y1);
        ssa_snce(ncol[2][1], sn, en, cellx+2, cellz+1, y0, y1);
        h01 = getSurfaceHeight(ncol[0][0], ncol[0][1], ncol[1][0], ncol[1][1],
                y0, y1, 4, ((blockX    ) & 7) / 8.0, ((blockZ - 5) & 7) / 8.0);
        h10 = getSurfaceHeight(ncol[1][0], ncol[1][1], ncol[2][0], ncol[2][1],
                y0, y1, 4, ((blockX + 5) & 7) / 8.0, ((blockZ    ) & 7) / 8.0);
        h11 = getSurfaceHeight(ncol[1][0], ncol[1][1], ncol[2][0], ncol[2][1],
                y0, y1, 4, ((blockX + 5) & 7) / 8.0, ((blockZ - 5) & 7) / 8.0);
        break;

    default:
        return 0; // error
    }
    //printf("%d %d %d %d\n", h00, h01, h10, h11);
    if (h01 < h00) h00 = h01;
    if (h10 < h00) h00 = h10;
    if (h11 < h00) h00 = h11;
    return h00;
}
#undef ssa_snce

EXPORT int ssa_end_city_ground(int mc, uint64_t seed, int32_t x, int32_t z, int full)
{
    Generator g; setupGenerator(&g, mc, 0); applySeed(&g, DIM_END, seed);
    SurfaceNoise sn; initSurfaceNoise(&sn, DIM_END, seed);
    return full ? ssa_end_city_ground_full(&g, &sn, x, z) : isViableEndCityTerrain(&g, &sn, x, z);
}

/* (19/10) the 6 climate parameters (×10000: T, H, C, E, D, W) and the biome at
 * block (x, y, z) of a 1.18+ overworld generator (sampleBiomeNoise at 1:4) */
EXPORT int ssa_climate_at(const Generator *g, int32_t x, int32_t y, int32_t z, int64_t *np)
{
    if (!g || g->mc < MC_1_18 || g->dim != DIM_OVERWORLD) return -1;
    return sampleBiomeNoise(&g->bn, np, x >> 2, y >> 2, z >> 2, NULL, 0);
}

/* (19/10) the game's parameter points of a biome (see getBiomeLeafBoxes) */
EXPORT int ssa_biome_boxes(int mc, int biome, int32_t *out12, int max)
{
    return getBiomeLeafBoxes(mc, biome, (int (*)[12])out12, max);
}

/* (18/10) The pieces of an End city / a Nether fortress at block (x, z), as
 * cubiomes-viewer draws them (getEndCityPieces / getFortressPieces). out: 8
 * int32 per piece — bb0.x, bb0.z, bb1.x, bb1.z, type, rot, bb0.y, bb1.y (End city:
 * absolute Y, the ground height added).
 * Returns the number of pieces written (0: other structure / none). */
EXPORT int ssa_struct_pieces(int stype, int mc, uint64_t seed, int32_t x, int32_t z,
                             int32_t *out, int maxn)
{
    static const int CAP = 1024;
    Piece *pc = (Piece *)malloc(sizeof(Piece) * CAP);
    if (!pc) return 0;
    int n = 0, yoff = 0, xzoff = 0;
    if (stype == End_City) {
        n = getEndCityPieces(pc, seed, x >> 4, z >> 4);
        /* the pieces' Y are relative to the city's ground (cubiomes-viewer:
         * « relative to surface »): the island height isViableEndCityTerrain
         * finds there makes them absolute */
        Generator g;
        setupGenerator(&g, mc, 0);
        applySeed(&g, DIM_END, seed);
        SurfaceNoise sn;
        initSurfaceNoise(&sn, DIM_END, seed);
        yoff = isViableEndCityTerrain(&g, &sn, x, z);
        /* (18/10) the game starts the city at block 7 of its chunk from 1.18
         * (EndCityStructure: chunkPos.getBlockX(7) / getBlockZ(7), read in the
         * 26.3 jar; 1.18.2 and before: + 8). cubiomes' getEndCityPieces keeps
         * the old + 8: every piece one block too far east and south */
        if (mc >= MC_1_19_2) xzoff = -1;     /* (30/10) 1.18.2 still + 8 (its End server) */
    }
    else if (stype == Fortress)
        n = getFortressPieces(pc, CAP, mc, seed, x >> 4, z >> 4);
    if (n > CAP) n = CAP;
    if (n > maxn) n = maxn;
    for (int i = 0; i < n; i++) {
        int32_t *o = out + 8 * i;
        o[0] = pc[i].bb0.x + xzoff; o[1] = pc[i].bb0.z + xzoff;
        o[2] = pc[i].bb1.x + xzoff; o[3] = pc[i].bb1.z + xzoff;
        o[4] = pc[i].type;  o[5] = pc[i].rot;   o[6] = pc[i].bb0.y + yoff; o[7] = pc[i].bb1.y + yoff;
    }
    free(pc);
    return n;
}

/* (18/10) The variant bounding box cubiomes-viewer draws (getVariant: x, z
 * offsets from the structure position, sx, sz size); out[4]. 0 = none. */
EXPORT int ssa_variant_bb(int stype, int mc, uint64_t seed, int32_t x, int32_t z,
                          int biome, int32_t *out)
{
    StructureVariant sv;
    memset(&sv, 0, sizeof(sv));
    if (!getVariant(&sv, stype, mc, seed, x, z, biome)) return 0;
    out[0] = sv.x; out[1] = sv.z; out[2] = sv.sx; out[3] = sv.sz;
    return sv.sx && sv.sz;
}

/* ── (18/10) fast End surface: the same numbers as mapEndSurfaceHeight ──────
 * mapEndSurfaceHeight samples one noise column per 8-block cell, and each
 * column's getEndHeightNoise tests the 25 × 25 island cells around it with a
 * simplex noise each (625 per column, the main cost far from the centre).
 * Neighbouring columns test almost the same island cells: they are computed
 * once per call in a grid (EhGrid) and looked up — bit-identical results
 * (same float / int arithmetic, same order of the minimum). */
int getSurfaceHeight(const double ncol00[], const double ncol01[],
        const double ncol10[], const double ncol11[],
        int colymin, int colymax, int blockspercell, double dx, double dz);

typedef struct { int64_t x0, z0; int w, h; int8_t *v; } EhGrid;   /* -1 = not yet */

static int eh_island(EhGrid *gr, const EndNoise *en, int64_t rx, int64_t rz)
{
    uint64_t rsq = rx*rx + rz*rz;
    if (!(rsq > 4096)) return 0;
    int8_t *slot = NULL;
    if (gr && gr->v) {
        int64_t i = rx - gr->x0, j = rz - gr->z0;
        if (i >= 0 && j >= 0 && i < gr->w && j < gr->h) {
            slot = &gr->v[j * (int64_t)gr->w + i];
            if (*slot >= 0) return *slot;
        }
    }
    int v = 0;
    if (sampleSimplex2D(&en->perlin, rx, rz) < -0.9f)
        v = (unsigned int)(fabsf((float)rx) * 3439.0f + fabsf((float)rz) * 147.0f) % 13 + 9;
    if (slot) *slot = (int8_t)v;
    return v;
}

static float eh_height_noise(EhGrid *gr, const EndNoise *en, int x, int z)
{   /* = getEndHeightNoise(en, x, z, 0) */
    int hx = x / 2, hz = z / 2, oddx = x % 2, oddz = z % 2;
    int64_t h = 64 * (x*(int64_t)x + z*(int64_t)z);
    for (int j = -12; j <= 12; j++)
        for (int i = -12; i <= 12; i++) {
            int64_t rx = hx + i, rz = hz + j;
            int v = eh_island(gr, en, rx, rz);
            if (v) {
                int64_t ax = (oddx - i * 2), az = (oddz - j * 2);
                int64_t noise = (ax*ax + az*az) * v*v;
                if (noise < h) h = noise;
            }
        }
    float ret = 100 - sqrtf((float) h);
    if (ret < -100) ret = -100;
    if (ret > 80) ret = 80;
    return ret;
}

/* A noise column of the End, computed lazily (18/10): every y first with
 * sampleSurfaceNoiseBetween's early exit set just under the solid threshold
 * (noise + depth > 0): far from any island (the void, most of a map) that
 * stops after the first octave instead of 24. A y cut short this way is
 * certainly ≤ 0 (not solid); its exact value is computed only if a
 * neighbouring corner can be solid (the surface interpolation needs it).
 * The surface found is then the very one of getSurfaceHeight. */
static const double EH_UPPER[] = {
       1.0,    1.0,    1.0,    1.0,    1.0,    1.0,    1.0,    1.0,
       1.0,    1.0,    1.0,    1.0,    1.0,    1.0,    1.0, 63./64,
    62./64, 61./64, 60./64, 59./64, 58./64, 57./64, 56./64, 55./64,
    54./64, 53./64, 52./64, 51./64, 50./64, 49./64, 48./64, 47./64,
    46./64 };
static const double EH_LOWER[] = {
      0.0,  0.0, 1./7, 2./7, 3./7, 4./7, 5./7, 6./7,
      1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,
      1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,
      1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,
      1.0 };
#define EH_Y0 2
#define EH_Y1 18
#define EH_YN (EH_Y1 - EH_Y0 + 1)
typedef struct { int x, z; double depth; double v[EH_YN]; uint8_t ex[EH_YN]; } EhCol;

static inline double eh_value(double noise, double depth, int y)
{
    double clamped = noise + depth;
    clamped = lerp(EH_UPPER[y], -3000, clamped);
    clamped = lerp(EH_LOWER[y], -30, clamped);
    return clamped;
}

/* ex[k]: 0 = not sampled yet, 1 = certainly ≤ 0 (cut short), 2 = exact */
static void eh_col_init(EhCol *c, const SurfaceNoise *sn, const EndNoise *en, EhGrid *gr,
                        int x, int z)
{
    (void)sn;
    c->x = x; c->z = z;
    if (en->mc > MC_1_13) {
        uint64_t rsq = (uint64_t) x * x + (uint64_t) z * z;
        if ((int)rsq < 0) {
            for (int k = 0; k < EH_YN; k++) { c->v[k] = nan(""); c->ex[k] = 2; }
            return;
        }
    }
    c->depth = eh_height_noise(gr, en, x, z) - 8.0f;
    memset(c->ex, 0, sizeof(c->ex));
}

/* the noise level above which this y is solid: value > 0 ⇔
 * l·(u·(n + depth) − 3000·(1 − u)) − 30·(1 − l) > 0 */
static inline double eh_solid_noise(const EhCol *c, int y)
{
    double u = EH_UPPER[y], l = EH_LOWER[y];
    return (30.0 * (1.0 - l) / l + 3000.0 * (1.0 - u)) / u - c->depth;
}

static inline void eh_sample(EhCol *c, const SurfaceNoise *sn, int k)
{
    int y = k + EH_Y0;
    if (EH_LOWER[y] == 0.0) { c->v[k] = -30; c->ex[k] = 2; return; }
    double lim = eh_solid_noise(c, y) - 4.0;   /* margin: perlin may exceed 1 a little */
    if (lim < -128) lim = -128;
    double noise = sampleSurfaceNoiseBetween(sn, c->x, y, c->z, lim, +128);
    if (noise > lim) { c->v[k] = eh_value(noise, c->depth, y); c->ex[k] = 2; }
    else             { c->v[k] = -1.0; c->ex[k] = 1; }            /* certainly ≤ 0 */
}

static inline double eh_get(EhCol *c, const SurfaceNoise *sn, int k)
{
    if (c->ex[k] == 0) eh_sample(c, sn, k);
    if (c->ex[k] == 1) {
        int y = k + EH_Y0;
        c->v[k] = eh_value(sampleSurfaceNoiseBetween(sn, c->x, y, c->z, -128, +128), c->depth, y);
        c->ex[k] = 2;
    }
    return c->v[k];
}

static inline int eh_maybe(EhCol *c, const SurfaceNoise *sn, int k)
{   /* can be > 0 (NaN counts: the original loop decides then) */
    if (c->ex[k] == 0) eh_sample(c, sn, k);
    return c->ex[k] == 2 && !(c->v[k] <= 0);
}

/* = getSurfaceHeight(c00, c01, c10, c11, 2, 18, 4, dx, dz) */
static int eh_surface(EhCol *c00, EhCol *c01, EhCol *c10, EhCol *c11,
                      const SurfaceNoise *sn, double dx, double dz)
{
    for (int celly = EH_Y1 - 1; celly >= EH_Y0; celly--) {
        int k = celly - EH_Y0;
        if (!(eh_maybe(c00, sn, k) || eh_maybe(c01, sn, k) || eh_maybe(c10, sn, k) ||
              eh_maybe(c11, sn, k) || eh_maybe(c00, sn, k + 1) || eh_maybe(c01, sn, k + 1) ||
              eh_maybe(c10, sn, k + 1) || eh_maybe(c11, sn, k + 1)))
            continue;                              /* 8 corners ≤ 0: nothing solid here */
        double v000 = eh_get(c00, sn, k),     v001 = eh_get(c01, sn, k);
        double v100 = eh_get(c10, sn, k),     v101 = eh_get(c11, sn, k);
        double v010 = eh_get(c00, sn, k + 1), v011 = eh_get(c01, sn, k + 1);
        double v110 = eh_get(c10, sn, k + 1), v111 = eh_get(c11, sn, k + 1);
        for (int y = 3; y >= 0; y--) {
            double dy = y / (double) 4;
            double noise = lerp3(dy, dx, dz, v000, v010, v100, v110, v001, v011, v101, v111);
            if (noise > 0)
                return celly * 4 + y;
        }
    }
    return 0;
}

/* = mapEndSurfaceHeight(y, en, sn, x, z, w, h, scale, 0), faster */
static int eh_map_surface(float *y, const EndNoise *en, const SurfaceNoise *sn,
                          int x, int z, int w, int h, int scale)
{
    if (scale != 1 && scale != 2 && scale != 4 && scale != 8) return 1;
    double cellmid = scale > 1 ? scale / 16.0 : 0;
    int cellsiz = 8 / scale;
    int cx = floordiv(x, cellsiz), cz = floordiv(z, cellsiz);
    int cw = floordiv(x + w - 1, cellsiz) - cx + 2;
    int ch = floordiv(z + h - 1, cellsiz) - cz + 2;
    EhGrid gr;
    gr.x0 = (int64_t)(cx / 2) - 14; gr.z0 = (int64_t)(cz / 2) - 14;
    gr.w = cw / 2 + 30; gr.h = ch / 2 + 30;
    gr.v = (int8_t *)malloc((size_t)gr.w * gr.h);
    if (gr.v) memset(gr.v, -1, (size_t)gr.w * gr.h);
    EhCol *buf = (EhCol *)malloc(sizeof(EhCol) * cw * 2);
    if (!buf) { free(gr.v); return 1; }
    EhCol *row[2] = { buf, buf + cw };
    for (int i = 0; i < cw; i++)
        eh_col_init(&row[1][i], sn, en, &gr, cx + i, cz + 0);
    for (int j = 0; j < h; j++) {
        int cj = floordiv(z + j, cellsiz);
        int dj = z + j - cj * cellsiz;
        if (j == 0 || dj == 0) {
            EhCol *tmp = row[0]; row[0] = row[1]; row[1] = tmp;
            for (int i = 0; i < cw; i++)
                eh_col_init(&row[1][i], sn, en, &gr, cx + i, cj + 1);
        }
        for (int i = 0; i < w; i++) {
            int ci = floordiv(x + i, cellsiz);
            int di = x + i - ci * cellsiz;
            double dx = di / (double) cellsiz + cellmid;
            double dz = dj / (double) cellsiz + cellmid;
            int q = ci - cx;
            y[j * w + i] = eh_surface(&row[0][q], &row[1][q], &row[0][q + 1], &row[1][q + 1],
                                      sn, dx, dz);
        }
    }
    free(buf); free(gr.v);
    return 0;
}

/* 1:8 surface at single cells (the coarse map tiles), one EhGrid for all */
static void eh_points8(float *out, const EndNoise *en, const SurfaceNoise *sn,
                       int x, int z, int w, int h, int r)
{
    EhGrid gr = {0};
    int64_t bx0 = (int64_t)x * r, bz0 = (int64_t)z * r;
    int64_t span_w = (int64_t)w * r / 2 + 32, span_h = (int64_t)h * r / 2 + 32;
    if (span_w * span_h <= (8 << 20)) {           /* ≤ 8 MB */
        gr.x0 = bx0 / 2 - 16; gr.z0 = bz0 / 2 - 16; gr.w = (int)span_w + 2; gr.h = (int)span_h + 2;
        gr.v = (int8_t *)malloc((size_t)gr.w * gr.h);
        if (gr.v) memset(gr.v, -1, (size_t)gr.w * gr.h);
    }
    EhCol c[4];
    for (int j = 0; j < h; j++)
        for (int i = 0; i < w; i++) {
            int px = (x + i) * r, pz = (z + j) * r;   /* 1:8 cell = noise cell */
            /* mapEndSurfaceHeight at scale 8, w = h = 1: cellsiz 1, dx = dz = 0.5 */
            eh_col_init(&c[0], sn, en, &gr, px,     pz);
            eh_col_init(&c[1], sn, en, &gr, px,     pz + 1);
            eh_col_init(&c[2], sn, en, &gr, px + 1, pz);
            eh_col_init(&c[3], sn, en, &gr, px + 1, pz + 1);
            out[j * w + i] = eh_surface(&c[0], &c[1], &c[2], &c[3], sn, 0.5, 0.5);
        }
    free(gr.v);
}

/* reference (tests): cubiomes' own mapEndSurfaceHeight + mapEndIslandHeight */
EXPORT int ssa_end_height_ref(int mc, uint64_t seed, int32_t x, int32_t z,
                              int32_t w, int32_t h, int32_t scale, float *out)
{
    EndNoise en; setEndSeed(&en, mc, seed);
    SurfaceNoise sn; initSurfaceNoise(&sn, DIM_END, seed);
    memset(out, 0, sizeof(float) * (size_t)w * h);
    if (scale <= 8) {
        if (mapEndSurfaceHeight(out, &en, &sn, x, z, w, h, scale, 0)) return 1;
        mapEndIslandHeight(out, &en, seed, x, z, w, h, scale);
        return 0;
    }
    int r = scale / 8;
    for (int j = 0; j < h; j++)
        for (int i = 0; i < w; i++) {
            float y = 0; int px = (x + i) * r, pz = (z + j) * r;
            mapEndSurfaceHeight(&y, &en, &sn, px, pz, 1, 1, 8, 0);
            mapEndIslandHeight(&y, &en, seed, px, pz, 1, 1, 8);
            out[j * w + i] = y;
        }
    return 0;
}

/* (18/10) The End surface height, as cubiomes-viewer's height view in the End
 * (mapEndSurfaceHeight + mapEndIslandHeight; 0 = void). out[j*w+i] = the
 * height at block ((x+i)*scale, (z+j)*scale). Scales 1, 2, 4, 8 in one go;
 * coarser ones are sampled cell by cell at 1:8. */
EXPORT int ssa_end_height_grid(int mc, uint64_t seed, int32_t x, int32_t z,
                               int32_t w, int32_t h, int32_t scale, float *out)
{
    if (w <= 0 || h <= 0 || scale <= 0) return 1;
    EndNoise en;
    setEndSeed(&en, mc, seed);
    SurfaceNoise sn;
    initSurfaceNoise(&sn, DIM_END, seed);
    memset(out, 0, sizeof(float) * (size_t)w * h);
    if (scale == 1 || scale == 2 || scale == 4 || scale == 8) {
        if (eh_map_surface(out, &en, &sn, x, z, w, h, scale))
            mapEndSurfaceHeight(out, &en, &sn, x, z, w, h, scale, 0);
        mapEndIslandHeight(out, &en, seed, x, z, w, h, scale);
        return 0;
    }
    int r = scale / 8;
    eh_points8(out, &en, &sn, x, z, w, h, r);
    for (int j = 0; j < h; j++)
        for (int i = 0; i < w; i++) {
            int px = (x + i) * r, pz = (z + j) * r;          /* in 1:8 cells */
            mapEndIslandHeight(&out[j * w + i], &en, seed, px, pz, 1, 1, 8);
        }
    return 0;
}

/* Bastion type at block (x, z): the start piece index (0 housing units,
 * 1 hoglin stables, 2 treasure, 3 bridge), -1 before 1.16. */
EXPORT int ssa_bastion_type(int mc, uint64_t seed, int32_t x, int32_t z)
{
    if (mc <= MC_1_15) return -1;
    StructureVariant sv;
    memset(&sv, 0, sizeof(sv));
    getVariant(&sv, Bastion, mc, seed, x, z, -1);
    return sv.start;
}

EXPORT int ssa_eval_single(const SsaCond *conds, int mc, int large, int64_t seed,
                           int32_t at_x, int32_t at_z, int32_t *out_xz,
                           int32_t *samples_xz, int samples_cap, int *n_samples)
{
    return eval_single_impl(conds, mc, large, seed, at_x, at_z, 0, 0, out_xz, samples_xz,
                            samples_cap, n_samples, NULL);
}

/* (10/10 ter) the same with the parent's Y (height link) and the condition's
 * own Y back: out_y[0] = has a Y, out_y[1] = its Y */
EXPORT int ssa_eval_single_y(const SsaCond *conds, int mc, int large, int64_t seed,
                             int32_t at_x, int32_t at_z, int has_y, int32_t at_y,
                             int32_t *out_xz, int32_t *out_y)
{
    return eval_single_impl(conds, mc, large, seed, at_x, at_z, has_y, at_y, out_xz,
                            NULL, 0, NULL, out_y);
}

static int eval_single_impl(const SsaCond *conds, int mc, int large, int64_t seed,
                            int32_t at_x, int32_t at_z, int has_y, int32_t at_y, int32_t *out_xz,
                            int32_t *samples_xz, int samples_cap, int *n_samples, int32_t *out_y)
{
    if (!conds) return 0;
    ChildOrderCache *co = child_order_new(conds, 1);
    if (!co) return 0;
    SsaEnv env;
    memset(&env, 0, sizeof(env));
    env.co = co;
    env.single_eval = 1;
    env.mc = mc; env.large = large; TF_LARGE_T = large ? 1 : 0;
    env.current_dim = -2;
    env.gbn_seed = ~0ULL; env.gbn_nmax = -999;
    for (int i = 0; i < NP_MAX; i++)
        for (int k = 0; k < CLIM_NSLOT; k++) {
            env.climate_cache_nmax[i][k] = -2;
            env.climate_cache_seed[i][k] = 0xdeadbeefcafebabeULL; env.clazy[i].valid = 0;
        }
    setupGenerator(&env.g, mc, large ? LARGE_BIOMES : 0);
    env.seed = (uint64_t)seed;
    env_reset_positions_n(&env, 1);
    if (has_y) env_push_y(&env, 0, at_x, at_y, at_z);
    else env_push(&env, 0, at_x, at_z);
    CondCache caches[1];
    memset(caches, 0, sizeof(caches));
    /* « yield individual samples »: the accepted sample positions, in the
     * search's order (its children are tried around each of them) */
    Pos *inst = NULL;
    if (n_samples) *n_samples = 0;
    if (samples_xz && samples_cap > 0) {
        inst = (Pos *)malloc(sizeof(Pos) * (size_t)samples_cap);
        if (inst) { env.sample_out = inst; env.sample_cap = samples_cap; env.sample_n = 0; }
    }
    int ok = eval_condition(&env, &conds[0], 1, at_x, at_z, conds, 1, caches);
    env.sample_out = NULL;
    if (inst) {
        int n = env.sample_n < samples_cap ? env.sample_n : samples_cap;
        for (int k = 0; k < n; k++) { samples_xz[2*k] = inst[k].x; samples_xz[2*k+1] = inst[k].z; }
        if (n_samples) *n_samples = n;
        free(inst);
    }
    if (ok && out_xz) {
        if (env.positions[1].valid) { out_xz[0] = env.positions[1].x; out_xz[1] = env.positions[1].z; }
        else { out_xz[0] = at_x; out_xz[1] = at_z; }
    }
    if (out_y) {
        out_y[0] = ok && env.positions[1].valid && env.positions[1].has_y;
        out_y[1] = out_y[0] ? env.positions[1].y : 0;
    }
    free(co);
    return ok ? 1 : 0;
}

/* Same, plus for every condition whether it was reached and whether its
 * branch passed (at least once) for this seed: shows WHERE a seed fails. */
EXPORT int ssa_explain_seed2(
        const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
        int32_t *out_xz, uint8_t *out_valid, uint8_t *out_reached, uint8_t *out_passed) {
    return explain_impl(conds, n_conds, mc, large, seed, out_xz, out_valid, out_reached, out_passed);
}

static int explain_impl(const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
                        int32_t *out_xz, uint8_t *out_valid,
                        uint8_t *out_reached, uint8_t *out_passed) {
    if (n_conds <= 0 || n_conds > MAX_CONDS) return 0;
    ChildOrderCache *co = child_order_new(conds, n_conds);
    if (!co) return 0;
    SsaEnv *env = (SsaEnv *)calloc(1, sizeof(SsaEnv));      /* big: not on the stack */
    CondCache *caches = (CondCache *)calloc(MAX_CONDS, sizeof(CondCache));
    if (!env || !caches) { free(co); free(env); free(caches); return 0; }
    env->co = co;
    env->mc = mc; env->large = large; TF_LARGE_T = large ? 1 : 0;
    env->current_dim = -2;
    env->gbn_seed = ~0ULL; env->gbn_nmax = -999;
    for (int i = 0; i < NP_MAX; i++)
        for (int s = 0; s < CLIM_NSLOT; s++) {
            env->climate_cache_nmax[i][s] = -2;
            env->climate_cache_seed[i][s] = 0xdeadbeefcafebabeULL; env->clazy[i].valid = 0;
        }
    setupGenerator(&env->g, mc, large ? LARGE_BIOMES : 0);
    env->seed = (uint64_t)seed;
    env->sn_ow_ready = 0; env->sn_end_ready = 0;
    env->explain = 1;
    for (int k = 0; k < n_conds; k++) { out_valid[k] = 0; out_xz[2*k] = out_xz[2*k+1] = 0; }
    SsaProf *pf = NULL;
    if (out_reached && out_passed) {
        pf = (SsaProf *)calloc(1, sizeof(SsaProf));
        env->prof = pf;
        prof_seed_begin(pf);
        if (pf) pf->timing = 0;
    }
    int ok = 1;
    for (int i = 0; i < n_conds; i++) {
        if (conds[i].parent_idx != 0 || conds[i].cond_idx <= 0) continue;
        env_reset_positions_n(env, n_conds);
        int r = eval_node(env, conds, n_conds, caches, conds[i].cond_idx, 0, 0);
        if (!r) { ok = 0; continue; }
        for (int k = 1; k <= n_conds && k < MAX_CONDS; k++) {
            if (env->positions[k].valid) {
                out_valid[k-1] = 1;
                out_xz[2*(k-1)]   = env->positions[k].x;
                out_xz[2*(k-1)+1] = env->positions[k].z;
            }
        }
    }
    if (pf) {
        for (int k = 0; k < n_conds; k++) {
            out_reached[k] = pf->reached[k] > 0;
            out_passed[k] = pf->passed[k] > 0;
        }
        free(pf);
    }
    free(caches); free(env); free(co);
    return ok;
}

/* ───────────────────────────────────────────────────────────────────────────
 * ssa_expand_lows — expansion BLOCKS d'une liste de lows 48-bit (mode GPU).
 *
 * Pour chaque low fourni (déjà pré-filtré sur les structures par le GPU), teste
 * les 65536 valeurs de bits hauts avec l'arbre COMPLET (biomes + tout), et écrit
 * les seeds 64-bit qui passent. C'est EXACTEMENT la 2e moitié du mode BLOCKS du
 * worker, isolée pour le pipeline GPU : GPU pré-filtre les lows → ce point
 * d'entrée fait l'expansion + validation complète sur les survivants.
 *
 * Renvoie le nombre de seeds 64-bit retenues (peut dépasser out_cap).
 * ─────────────────────────────────────────────────────────────────────────── */
static int64_t expand_lows_impl(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_lows, int64_t n_lows,
        int64_t *out_seeds, int64_t out_cap, int n_threads,
        volatile int *stop_flag, int64_t *prof_out);

EXPORT int64_t ssa_expand_lows(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_lows, int64_t n_lows,
        int64_t *out_seeds, int64_t out_cap, int n_threads,
        volatile int *stop_flag) {
    return expand_lows_impl(conds, n_conds, mc, large, in_lows, n_lows,
                            out_seeds, out_cap, n_threads, stop_flag, NULL);
}

/* (10/10) same, counted into prof_out (layout of ssa_test_seeds_batch_prof):
 * the GPU structure pipeline (Blocks mode) had no statistics at all. */
EXPORT int64_t ssa_expand_lows_prof(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_lows, int64_t n_lows,
        int64_t *out_seeds, int64_t out_cap, int n_threads,
        volatile int *stop_flag, int64_t *prof_out) {
    return expand_lows_impl(conds, n_conds, mc, large, in_lows, n_lows,
                            out_seeds, out_cap, n_threads, stop_flag, prof_out);
}

static int64_t expand_lows_impl(
        const SsaCond *conds, int n_conds, int mc, int large,
        const int64_t *in_lows, int64_t n_lows,
        int64_t *out_seeds, int64_t out_cap, int n_threads,
        volatile int *stop_flag, int64_t *prof_out) {
    if (n_conds <= 0 || n_conds > MAX_CONDS || n_lows <= 0) return 0;
    /* bit 16 of `large` (08/10): one seed per 48-bit family ("Hide sister
     * seeds"): a family stops at its first match */
    int one_per_family = (large >> 16) & 1;
    large &= 1;
#ifdef _OPENMP
    if (n_threads > 0) omp_set_num_threads(n_threads);
#endif
    volatile uint8_t *fam_done = one_per_family ? (volatile uint8_t *)calloc((size_t)n_lows, 1) : NULL;

    ChildOrderCache *co = child_order_new(conds, n_conds);
    if (!co) return 0;

    int toplevel_order[MAX_CONDS]; int n_toplevel = 0;
    {
        int idxs[MAX_CONDS]; int64_t costs[MAX_CONDS]; int n_top = 0;
        for (int i = 0; i < n_conds && n_top < MAX_CONDS; i++)
            if (conds[i].parent_idx == 0 && conds[i].cond_idx > 0) {
                idxs[n_top] = i; costs[n_top] = order_cost(conds, n_conds, conds[i].cond_idx); n_top++;
            }
        for (int a = 1; a < n_top; a++) {
            int ia = idxs[a]; int64_t ca = costs[a]; int b = a - 1;
            while (b >= 0 && costs[b] > ca) { idxs[b+1]=idxs[b]; costs[b+1]=costs[b]; b--; }
            idxs[b+1] = ia; costs[b+1] = ca;
        }
        for (int i = 0; i < n_top; i++) toplevel_order[i] = idxs[i];
        n_toplevel = n_top;
    }

    uint32_t flags = large ? LARGE_BIOMES : 0;

    int64_t kept = 0;
    /* Parallélisation OpenMP sur les lows : chaque low (et ses 65536 sister-
     * seeds) est indépendant. Le mode GPU appelait cette fonction en mono-thread
     * → CPU à ~10% (1 cœur sur 12). Chaque thread a son PROPRE env + caches +
     * generator (état mutable, ne peut pas être partagé).
     *
     * IMPORTANT : on parallélise sur l'espace COMBINÉ (li × 65536 + h), pas
     * seulement sur li. Sinon, quand le filtre GPU est très sélectif et ne laisse
     * qu'1 ou 2 lows survivants par batch, seuls 1-2 threads travaillaient (les
     * 65536 variantes d'un low étaient faites par UN seul thread) → CPU bloqué à
     * ~8%. En répartissant les (lows × 65536) graines sur tous les threads, les
     * 12 cœurs sont saturés même avec un seul low survivant.
     *
     * Les résultats sont collectés par thread puis fusionnés (pas de section
     * critique par graine, qui sérialisait et coûtait cher). */
    int64_t total_work = n_lows * 0x10000LL;

    #pragma omp parallel
    {
        SsaEnv env;
        memset(&env, 0, sizeof(env));
        env.co = co;
        env.mc = mc; env.large = large; env.current_dim = -2; TF_LARGE_T = large ? 1 : 0;
        env.gbn_seed = ~0ULL; env.gbn_nmax = -999;
        for (int i = 0; i < NP_MAX; i++)
            for (int s = 0; s < CLIM_NSLOT; s++) {
                env.climate_cache_nmax[i][s] = -2;
                env.climate_cache_seed[i][s] = 0xdeadbeefcafebabeULL; env.clazy[i].valid = 0;
            }
        setupGenerator(&env.g, mc, flags);
        SsaProf *pf = prof_out ? (SsaProf *)calloc(1, sizeof(SsaProf)) : NULL;
        env.prof = pf;

        CondCache caches[MAX_CONDS];
        memset(caches, 0, sizeof(caches));

        /* Buffer local au thread : evite une section critique par graine. */
        int64_t local_cap = 4096;
        int64_t *local_hits = (int64_t*)malloc(local_cap * sizeof(int64_t));
        int64_t local_n = 0;

        #pragma omp for schedule(dynamic, 4096)
        for (int64_t w = 0; w < total_work; w++) {
            /* Interruption rapide : si le flag est leve, on saute le travail.
             * Teste a CHAQUE iteration (lecture d'un int volatile, negligeable). */
            if (stop_flag && *stop_flag) continue;
            int64_t li = w >> 16;            /* indice du low */
            int64_t h  = w & 0xFFFFLL;        /* variante de bits hauts */
            if (fam_done && fam_done[li]) continue;
            uint64_t low = (uint64_t)in_lows[li] & 0xFFFFFFFFFFFFULL;
            uint64_t full = ((uint64_t)h << 48) | low;
            env.seed = full;
            env.sn_ow_ready = 0; env.sn_end_ready = 0;
            env.current_dim = -2;
            applySeed(&env.g, DIM_OVERWORLD, full);
            env.current_dim = DIM_OVERWORLD;
            prof_seed_begin(pf);
            uint64_t pt0 = (pf && pf->timing) ? SSA_TICKS() : 0;
            int ok_seed = ssa_test_seed_sorted(&env, conds, n_conds, caches,
                                               toplevel_order, n_toplevel);
            if (pf && pf->timing) pf->total_ticks += SSA_TICKS() - pt0;
            if (ok_seed) {
                if (fam_done) fam_done[li] = 1;
                if (local_hits && local_n < local_cap) {
                    local_hits[local_n++] = (int64_t)full;
                } else if (local_hits) {
                    int64_t ncap = local_cap * 2;
                    int64_t *tmp = (int64_t*)realloc(local_hits, ncap * sizeof(int64_t));
                    if (tmp) { local_hits = tmp; local_cap = ncap; local_hits[local_n++] = (int64_t)full; }
                }
            }
        }

        /* Fusion des resultats locaux (1 seule section critique par thread). */
        if (local_n > 0) {
            #pragma omp critical
            {
                for (int64_t k = 0; k < local_n; k++) {
                    if (kept < out_cap) out_seeds[kept] = local_hits[k];
                    kept++;
                }
            }
        }
        if (local_hits) free(local_hits);
        if (pf) {
            int n = n_conds < MAX_CONDS ? n_conds : MAX_CONDS;
            for (int i = 0; i < n; i++) {
                __atomic_fetch_add(&prof_out[5 * i],     pf->reached[i],   __ATOMIC_RELAXED);
                __atomic_fetch_add(&prof_out[5 * i + 1], pf->passed[i],    __ATOMIC_RELAXED);
                __atomic_fetch_add(&prof_out[5 * i + 2], (int64_t)pf->ticks[i], __ATOMIC_RELAXED);
                __atomic_fetch_add(&prof_out[5 * i + 3], pf->checks[i],    __ATOMIC_RELAXED);
                __atomic_fetch_add(&prof_out[5 * i + 4], pf->checks_ok[i], __ATOMIC_RELAXED);
            }
            __atomic_fetch_add(&prof_out[5 * n], (int64_t)pf->total_ticks, __ATOMIC_RELAXED);
            free(pf);
        }
    }

    if (fam_done) free((void *)fam_done);
    free(co);
    return kept;
}

/* (24/10) Elytra on End spawn */
#include "elytra_spawn.inc.c"

/* (07/11) Loot finder: the tries of a structure inside a disc, and their
 * viability.
 *
 * ssa_struct_candidates: getStructurePos for every region of the square around
 * the disc (same loop order as loot_finder.positions), keeping only those
 * inside the disc. Returns the count; at most `max` pairs go to xz.
 *
 * ssa_struct_viable: isViableStructurePos(st, g, x, z, 0), except for End
 * cities, which take a pruned path. Their biome is midlands or highlands iff
 * some island cell gives u = ds * v^2 <= 10000 (getEndBiome). v (9..21)
 * depends only on the cell, so the simplex sample (the costly part) is only
 * taken for cells that could reach the threshold. The result is identical. */
EXPORT int ssa_struct_candidates(int st, int mc, uint64_t seed, int reg,
        int cx, int cz, int R, int *xz, int max)
{
    int n = 0;
    int64_t r2 = (int64_t)R * R;
    int rx0 = (int) floor((double)(cx - R) / reg) - 1, rx1 = (int) floor((double)(cx + R) / reg) + 1;
    int rz0 = (int) floor((double)(cz - R) / reg) - 1, rz1 = (int) floor((double)(cz + R) / reg) + 1;
    for (int rx = rx0; rx < rx1; rx++)
        for (int rz = rz0; rz < rz1; rz++)
        {
            Pos p;
            if (!getStructurePos(st, mc, seed, rx, rz, &p))
                continue;
            int64_t dx = p.x - cx, dz = p.z - cz;
            if (dx*dx + dz*dz > r2)
                continue;
            if (n < max) { xz[2*n] = p.x; xz[2*n+1] = p.z; }
            n++;
        }
    return n;
}

static int ssa_end_city_biome_ok(const EndNoise *en, int cx, int cz)
{
    static const uint16_t ds[26] = {
          625, 529, 441, 361, 289, 225, 169, 121,  81,  49,  25,   9,   1,
            1,   9,  25,  49,  81, 121, 169, 225, 289, 361, 441, 529, 625,
    };
    int64_t c2 = (int64_t)cx * cx + (int64_t)cz * cz;
    if (c2 <= 4096)
        return 0;                                   /* the_end */
    int64_t hx = 2 * (int64_t)cx + 1, hz = 2 * (int64_t)cz + 1;
    if (en->mc > MC_1_13)
    {
        int64_t rsq = hx * hx + hz * hz;
        if ((int)rsq < 0)
            return 0;                               /* end_barrens */
    }
    int64_t ox = hx / 2 - cx, oz = hz / 2 - cz;
    const uint16_t *pi = ds + (hx < 0), *pj = ds + (hz < 0);
    for (int j = 0; j < 25; j++)
    {
        int64_t rz = cz + oz + j - 12;
        for (int i = 0; i < 25; i++)
        {
            uint32_t d = (uint32_t) pi[i] + pj[j];
            if (d * 81 > 10000)
                continue;                           /* even v = 9 is too far */
            int64_t rx = cx + ox + i - 12;
            uint64_t rsq = rx * rx + rz * rz;
            if (rsq <= 4096)
                continue;
            uint16_t v = (unsigned int)(
                    fabsf((float)rx) * 3439.0f + fabsf((float)rz) * 147.0f
                ) % 13 + 9;
            v *= v;
            if (d * v > 10000)
                continue;
            if (sampleSimplex2D(&en->perlin, rx, rz) < -0.9f)
                return 1;
        }
    }
    return 0;
}

EXPORT int ssa_struct_viable(int st, Generator *g, int x, int z)
{
    if (st == End_City && g->dim == DIM_END)
    {
        if (g->mc <= MC_1_8)
            return 0;
        return ssa_end_city_biome_ok(&g->en, x >> 4, z >> 4);
    }
    return isViableStructurePos(st, g, x, z, 0) != 0;
}
