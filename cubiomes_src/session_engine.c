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
#include <limits.h>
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
#define CTYPE_RING                26   /* (q520) N points of a circle: its conditions at each, K must pass */
#define CTYPE_DISTANCE            27   /* (q522) how far apart its conditions were found */
#define CTYPE_DIFFERENCE          28   /* (q532) height / climate here minus the same at the reference */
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

#define MAX_CONDS       256   /* (q523; 128 before) ssa_max_conds */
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
    int32_t  cn_inv;                  /* (19/12) « outside »: bit i = reach / in of climate i,
                                       * bit 8 + i = stay within (→ stay out of) */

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
    float    crunch_weights[18];      /* (18/12) 9 octave pairs (continentalness 0A … 8B); was 12 */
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
     * (reference + n × step), 0 = the world grid (n × step, cubiomes-viewer)
     * (q519) bit 1, any condition: « From 0, 0 » — measured from the world's origin, not
     * from its parent (set by Python where it cannot be made a root: under an OR / a NOT) */
    int32_t  spiral_rel;
} SsaCond;
#define FROM_ORIGIN(c) (((c)->spiral_rel & 2) != 0)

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
    /* (bio) biome sample: what bp prunes — 1 the included biomes, 2 the biomes
     * the climate tree can give that are NOT included (a cell where none of them
     * can be is an included one), 3 every biome is included (no sampling), 0 none */
    int              ms_mode;
    const struct CbPlan *plan;      /* (23/12) the plan of bp's biomes (climbatch.inc.c), NULL: none */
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
/* (q532) CTYPE_DIFFERENCE: the value at the reference, seen last */
typedef struct { uint64_t seed; double v; int32_t x, z, ok; } DiffRef;

struct ChildOrderCache_s;   /* defined below; one per search (see build_child_order) */

#define SPOT_MAX 8
typedef struct { int32_t node, ax, az, x, z; uint32_t sig; } SsaSpot;      /* (q515) */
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
    /* (q515) where the spirals passed for this seed: (node, its anchor, the position), the last
     * success of each node. Noted at a match (hit_note) so that a result is located at once;
     * hint: the same, given back to ssa_explain_seed_at. */
    int            n_spot;
    SsaSpot        spot[SPOT_MAX];
    int            n_hint;
    const SsaSpot *hint;
    Pos      ring_c[MAX_CONDS + 1];    /* (q532) the centre of the ring being tested */
    DiffRef  diff_ref[MAX_CONDS + 1];
} SsaEnv;

/* (q515) the spots of the last matches, by seed (a ring: the interface reads them as the
 * results come). Shared by every search path: they all end in ssa_test_seed_sorted. */
#define HIT_CAP 32768
typedef struct { int64_t seed; int32_t n; SsaSpot s[SPOT_MAX]; } HitRec;
static HitRec *g_hits;
static int32_t *g_hit_slot;                 /* hash of the seed -> its record + 1 */
static int64_t g_hit_n;
static volatile int g_hit_lock;
static inline void hit_lock(void)   { while (__atomic_exchange_n(&g_hit_lock, 1, __ATOMIC_ACQUIRE)) { } }
static inline void hit_unlock(void) { __atomic_store_n(&g_hit_lock, 0, __ATOMIC_RELEASE); }
static inline uint32_t hit_hash(int64_t seed)
{
    return (uint32_t)(((uint64_t)seed * 0x9E3779B97F4A7C15ULL) >> 47);       /* 17 bits */
}
/* what a spot depends on: the spiral, its number, how many conditions there are (a pass of the
 * search on a part of the session numbers them otherwise) */
static uint32_t spot_sig(const SsaCond *conds, int n_conds, int node)
{
    uint32_t h = 2166136261u ^ (uint32_t)n_conds;
    if (node < 1 || node > n_conds) return 1;
    const SsaCond *c = &conds[node - 1];
    int32_t v[] = {node, c->ctype, c->parent_idx, c->step, c->rmax, c->x1, c->z1, c->x2, c->z2, c->spiral_rel};
    for (size_t i = 0; i < sizeof(v) / sizeof(v[0]); i++) { h ^= (uint32_t)v[i]; h *= 16777619u; }
    if (c->ctype == CTYPE_SPIRAL && c->min_count > 1) {          /* (q522; else: as in saved sessions) */
        h ^= (uint32_t)c->min_count; h *= 16777619u; h ^= (uint32_t)c->rav_len; h *= 16777619u;
    }
    return h ? h : 1;
}
static inline void spot_note(SsaEnv *e, int node, int32_t ax, int32_t az, int32_t x, int32_t z)
{
    int k = 0;
    while (k < e->n_spot && e->spot[k].node != node) k++;
    if (k >= SPOT_MAX) return;
    if (k == e->n_spot) e->n_spot++;
    e->spot[k].node = node; e->spot[k].ax = ax; e->spot[k].az = az;
    e->spot[k].x = x; e->spot[k].z = z;
}
static void hit_note(SsaEnv *e, const SsaCond *conds, int n_conds)
{
    if (e->n_spot <= 0) return;
    for (int k = 0; k < e->n_spot; k++) e->spot[k].sig = spot_sig(conds, n_conds, e->spot[k].node);
    hit_lock();
    if (!g_hits) {
        g_hits = (HitRec *)calloc(HIT_CAP, sizeof(HitRec));
        g_hit_slot = (int32_t *)calloc(1 << 17, sizeof(int32_t));
    }
    if (g_hits && g_hit_slot) {
        int32_t r = (int32_t)(g_hit_n++ % HIT_CAP);
        g_hits[r].seed = (int64_t)e->seed; g_hits[r].n = e->n_spot;
        memcpy(g_hits[r].s, e->spot, sizeof(SsaSpot) * (size_t)e->n_spot);
        g_hit_slot[hit_hash((int64_t)e->seed)] = r + 1;
    }
    hit_unlock();
}
/* The spots noted for a seed (the last match), 0 when none (overwritten, no spiral). */
EXPORT int ssa_hit_spots(int64_t seed, SsaSpot *out, int cap)
{
    int n = 0;
    hit_lock();
    if (g_hits && g_hit_slot) {
        int32_t r = g_hit_slot[hit_hash(seed)] - 1;
        if (r >= 0 && g_hits[r].seed == seed) {
            n = g_hits[r].n < cap ? g_hits[r].n : cap;
            memcpy(out, g_hits[r].s, sizeof(SsaSpot) * (size_t)n);
        }
    }
    hit_unlock();
    return n;
}
EXPORT int ssa_sizeof_spot(void) { return (int)sizeof(SsaSpot); }

/* (bio) the 1.18+ overworld biome noise of the current seed, each climate built
 * on demand (lbn_need): a biome condition that rejects after T and H no longer
 * pays the full applySeed (~19 µs, mostly C, E, W). One per thread (not in
 * SsaEnv, which often lives on the stack), for the env 'owner' and lbn_seed. */
typedef struct {
    const void    *owner;
    BiomeNoise     lbn;
    PerlinNoise    lbn_oct[NP_MAX][18];
    uint64_t       lbn_seed;
    int            lbn_mc, lbn_large, lbn_have, lbn_ready;
} LazyBN;
static __thread LazyBN g_lbn;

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
/* (clim) is sampleDoublePerlinScattered(clim_dp(env, para, nmax), x, 0, z) × 10000
 * in [vmin, vmax]? Same answer, decided octave pair by octave pair (largest
 * first): as soon as the partial sum ± what the other octaves can add (their
 * amplitudes × CLIM_PMAX, |Perlin| ≤ 1.0363) is surely in or surely out, the
 * remaining octaves are neither sampled nor even built (env->clazy builds them
 * on demand). Else the full sum, in sampleDoublePerlin's order (bit-identical).
 * -1: not applicable (the caller samples as before). */
#define CLIM_PMAX 1.08
#ifndef CLIM_DECIDE_MIN
#define CLIM_DECIDE_MIN 3                   /* octave pairs (measured) */
#endif
static int clim_point_decide(SsaEnv *env, int para, int nmax, double x, double z,
                             double vmin, double vmax, int inv)
{
    if (para == NP_DEPTH || para < 0 || para >= NP_MAX) return -1;
    ClimLazy *cl = &env->clazy[para];
    DoublePerlinNoise v;
    if (!(cl->valid && cl->seed == env->seed && cl->large == env->large && cl->nptype == para && cl->haveA > 0))
        if (!climLazyGet(cl, &v, env->seed, env->large, para, nmax == 1 ? 1 : 2)) return -1;  /* A0 (+ B0: a pair) */
    int tot = cl->tot, na = tot, nb = tot;
    if (nmax > 0) {
        na = (nmax + 1) >> 1; nb = nmax - na;
        if (na > tot) na = tot;
        if (nb > tot) nb = tot;
    }
    int n = na > nb ? na : nb;
    if (n > 9 || n < CLIM_DECIDE_MIN) return -1;   /* few octaves: sampling them all is as cheap */
    /* the octave amplitudes, from the definition (octaves not built yet):
     * the same for every seed, computed once per climate */
    static double amt[NP_MAX][9];
    static int amt_ok[NP_MAX];
    if (!__atomic_load_n(&amt_ok[para], __ATOMIC_ACQUIRE)) {
        double persist = ldexp(1.0, cl->len - 1) / (ldexp(1.0, cl->len) - 1.0);
        for (int i = 0; i < tot && i < 9; i++)
            amt[para][i] = cl->amp[cl->idx[i]] * ldexp(persist, -cl->idx[i]);
        __atomic_store_n(&amt_ok[para], 1, __ATOMIC_RELEASE);
    }
    const double *am = amt[para];
    double rem = 0;
    for (int i = 0; i < n; i++)
        rem += (i < na ? am[i] : 0) + (i < nb ? am[i] : 0);
    rem *= 1 + 1e-12;
    const double f = 337.0 / 331.0, A = cl->amplitude * 10000.0;
    const double xb = x * f, zb = z * f;
    double pa[9], pb[9], s = 0;
    for (int i = 0; i < n; i++) {
        if (cl->haveA < (i + 1 < na ? i + 1 : na) || cl->haveB < (i + 1 < nb ? i + 1 : nb))
            climLazyGet(cl, &v, env->seed, env->large, para, 2 * (i + 1));
        if (i < na) {
            const PerlinNoise *p = cl->octA + i;
            double lf = p->lacunarity;
            pa[i] = samplePerlinScattered(p, maintainPrecision(x * lf), maintainPrecision(0 * lf),
                                          maintainPrecision(z * lf));
            s += p->amplitude * pa[i]; rem -= am[i];
            if (i < nb || i + 1 < n) {          /* decided before octave B_i? */
                double r = (rem > 0 ? rem : 0) * CLIM_PMAX;
                double lo = (s - r) * A, hi = (s + r) * A;
                if (hi < vmin - 1e-3 || lo > vmax + 1e-3) return inv;
                if (lo > vmin + 1e-3 && hi < vmax - 1e-3) return !inv;
            }
        }
        if (i < nb) {
            const PerlinNoise *p = cl->octB + i;
            double lf = p->lacunarity;
            pb[i] = samplePerlinScattered(p, maintainPrecision(xb * lf), maintainPrecision(0 * f * lf),
                                          maintainPrecision(zb * lf));
            s += p->amplitude * pb[i]; rem -= am[i];
        }
        if (i + 1 < n) {
            double r = (rem > 0 ? rem : 0) * CLIM_PMAX;
            double lo = (s - r) * A, hi = (s + r) * A;
            if (hi < vmin - 1e-3 || lo > vmax + 1e-3) return inv;
            if (lo > vmin + 1e-3 && hi < vmax - 1e-3) return !inv;
        }
    }
    double va = 0, vb = 0;
    for (int i = 0; i < na; i++) va += cl->octA[i].amplitude * pa[i];
    for (int i = 0; i < nb; i++) vb += cl->octB[i].amplitude * pb[i];
    double w = 0;
    w += va;
    w += vb;
    double pv = (w * cl->amplitude) * 10000.0;
    return inv ? !(pv > vmin && pv < vmax) : (pv >= vmin && pv <= vmax);
}

#define SHIFT_MAX 9.7                       /* the local shift of a 1:4 cell, at most: 4 × 1.25 × 2 × 14/15 × 1.0363 */
#include "climbatch.inc.c"

static inline const DoublePerlinNoise *clim_dp_c(SsaEnv *env, const SsaCond *c, int para)
{
    return c->climate_omask ? clim_dp_mask(env, para, c->climate_omask)
                            : clim_dp(env, para, c->climate_nmax);
}

/* (18/12, ShowMe7) « Locate climate center » / « Climate noise samples » with several
 * climates: the extra climates' ranges are the condition's cn_ok_lo / cn_ok_hi (the
 * « Climate parameters » arrays, unset = INT_MIN / INT_MAX). A point counts only if every
 * extra climate is in its range too (inclusive), sampled like the condition's own (same
 * point, same octave limit; picked octaves: all the extra noise's octaves). */
typedef struct {
    int n;
    const DoublePerlinNoise *dp[6];
    double lo[6], hi[6];
    int inv[6];                 /* (19/12) « not in » the range */
    int para[6], nmax;          /* (23/12) which climates, how many octaves */
} ClimExtras;

static void clim_extras_init(SsaEnv *env, const SsaCond *c, ClimExtras *xe)
{
    static const int paras[5] = {0, 1, 2, 3, 5};
    xe->n = 0;
    xe->nmax = c->climate_omask ? -1 : c->climate_nmax;
    for (int k = 0; k < 5; k++) {
        int i = paras[k];
        int lo = c->cn_ok_lo[i], hi = c->cn_ok_hi[i];
        if (lo == INT32_MIN && hi == INT32_MAX) continue;
        xe->dp[xe->n] = clim_dp(env, i, c->climate_omask ? -1 : c->climate_nmax);
        xe->lo[xe->n] = lo == INT32_MIN ? -INFINITY : (double)lo;
        xe->hi[xe->n] = hi == INT32_MAX ? +INFINITY : (double)hi;
        xe->inv[xe->n] = (c->cn_inv >> i) & 1;
        xe->para[xe->n] = i;
        xe->n++;
    }
}

#ifdef CB_ON
/* (23/12) « Locate climate extreme » on the area [rx, rx + rw) × [rz, rz + rh) (1:4 cells): 0 when it surely fails,
 * without its exact minimum / maximum —
 *   - it must be in [slo, shi] somewhere: no square of the area (8 × 8 of them) can hold such a value;
 *   - it must be in [elo, ehi] everywhere: one of 8 × 8 cells spread over it surely is not (the cells tested are
 *     those of the disk when rmax_sq != 0). */
static inline int cell_in_disk(int64_t X, int64_t Z, int scale, int32_t at_x, int32_t at_z, int64_t rmax_sq);
static int clim_area_possible(SsaEnv *env, int para, int nmax, uint32_t omask, int rx, int rz, int rw, int rh,
                              double slo, double shi, double elo, double ehi,
                              int64_t rmax_sq, int32_t at_x, int32_t at_z)
{
    double X[8], Z[8];
    int64_t work = 0;
    uint64_t in;
    if (para == NP_DEPTH) return 1;
    if (elo > -INFINITY || ehi < INFINITY) {
        if (!omask) {                               /* the middle alone first: most fail there */
            const int mx = rx + rw / 2, mz = rz + rh / 2;
            if ((!rmax_sq || cell_in_disk(mx, mz, 4, at_x, at_z, rmax_sq))
                && clim_point_decide(env, para, nmax, mx, mz, elo, ehi, 0) == 0) return 0;
        }
        const CbSpec s = { para, nmax, omask, elo, ehi, NULL, 0, {0}, {0} };
        uint64_t act = 0;
        int cx[8], cz[8];
        for (int q = 0; q < 8; q++) {
            cx[q] = rx + (int)((int64_t)(rw - 1) * q / 7); cz[q] = rz + (int)((int64_t)(rh - 1) * q / 7);
            X[q] = cx[q]; Z[q] = cz[q];
        }
        for (int q = 0; q < 64; q++)
            if (!rmax_sq || cell_in_disk(cx[q & 7], cz[q >> 3], 4, at_x, at_z, rmax_sq)) act |= 1ULL << q;
        const uint64_t und = cb_range(env, &s, X, Z, 0, act, &in, &work, NULL, NULL);
        if (act & ~(in | und)) return 0;
    }
    if (slo > -INFINITY || shi < INFINITY) {
        const CbSpec s = { para, nmax, omask, slo, shi, NULL, 0, {0}, {0} };
        if (rw <= 8 && rh <= 8) {                   /* a few cells: each of them */
            uint64_t act = 0;
            for (int q = 0; q < 8; q++) { X[q] = rx + (q < rw ? q : 0); Z[q] = rz + (q < rh ? q : 0); }
            for (int j = 0; j < rh; j++) for (int i = 0; i < rw; i++) act |= 1ULL << (8 * j + i);
            const uint64_t und = cb_range(env, &s, X, Z, 0, act, &in, &work, NULL, NULL);
            return (in | und) != 0;
        }
        const double w = (rw > rh ? rw : rh) / 8.0;     /* the side of a square */
        /* T, H, W on large areas: the search for the extreme below is as fast (measured) */
        const double fine = (para == NP_TEMPERATURE ? 1. / 256 : para == NP_HUMIDITY ? 1. / 128 : 1. / 32) * (env->large ? 0.25 : 1);
        if (para != NP_CONTINENTALNESS && para != NP_EROSION ? w * 0.5 * fine > 0.12 : w * (env->large ? 0.25 : 1) > 50) return 1;
        uint64_t act = 0;
        for (int q = 0; q < 8; q++) { X[q] = rx - 0.5 + w * (q + 0.5); Z[q] = rz - 0.5 + w * (q + 0.5); }
        for (int j = 0; j < 8 && w * j < rh; j++) for (int i = 0; i < 8 && w * i < rw; i++) act |= 1ULL << (8 * j + i);
        float a_[64], b_[64];
        return cb_squares(env, &s, X, Z, w * 0.5 + 0.01, act, &work, a_, b_) != 0;
    }
    return 1;
}
#endif

static inline int clim_extras_ok(const ClimExtras *xe, double x, double z)
{
    for (int k = 0; k < xe->n; k++) {
        double v = sampleDoublePerlinScattered(xe->dp[k], x, 0, z) * 10000.0;
        int in = !(v < xe->lo[k] || v > xe->hi[k]);
        if (in == xe->inv[k]) return 0;
    }
    return 1;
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
/* (q520) CTYPE_RING: step = points (1..64), min_count = how many must pass; the points' offsets
 * (x: biomes_incl, z: biomes_excl) come from custom_search.ring_points, opposite points first */
static inline int ring_n(const SsaCond *c) { return c->step < 1 ? 1 : c->step > MAX_BIOMES_LIST ? MAX_BIOMES_LIST : c->step; }
static inline int ring_need(const SsaCond *c) { int n = ring_n(c); return c->min_count < 1 ? 1 : c->min_count > n ? n : c->min_count; }
/* (q532) a ring of any size: rav_len > 0 = its largest radius, rav_depth the smallest, rav_width the
 * step (the largest is always tried); biomes_incl / biomes_excl are then the points' directions
 * × 2^30 (custom_search.ring_dirs). The first size that passes, the smallest first, is the ring. */
#define RING_SIZES_MAX 256
static inline int ring_sizes(const SsaCond *c)
{
    if (c->rav_len <= 0 || c->rav_len <= c->rav_depth) return 1;
    int64_t st = c->rav_width > 0 ? c->rav_width : 1, n = ((int64_t)c->rav_len - c->rav_depth + st - 1) / st + 1;
    return n > RING_SIZES_MAX ? RING_SIZES_MAX : (int)n;
}
static inline int64_t ring_radius(const SsaCond *c, int s)
{
    int64_t r = (int64_t)c->rav_depth + (int64_t)s * (c->rav_width > 0 ? c->rav_width : 1);
    return r > c->rav_len || s == RING_SIZES_MAX - 1 ? c->rav_len : r;
}
static inline void ring_at(const SsaCond *c, int k, int64_t r, int32_t *dx, int32_t *dz)
{
    if (c->rav_len <= 0) { *dx = c->biomes_incl[k]; *dz = c->biomes_excl[k]; return; }
    *dx = (int32_t)(((int64_t)c->biomes_incl[k] * r + (1 << 29)) >> 30);
    *dz = (int32_t)(((int64_t)c->biomes_excl[k] * r + (1 << 29)) >> 30);
}
/* (q522) a spiral that counts: min_count places at least (1: the first one, as before), each
 * rav_len blocks or more from those counted already (nearest first, in the spiral's order) */
#define COUNT_MAX 64
static inline int spiral_need(const SsaCond *c) { return c->min_count < 1 ? 1 : c->min_count > COUNT_MAX ? COUNT_MAX : c->min_count; }
static inline int spiral_apart(const SsaCond *c, const Pos *at, int n, int32_t x, int32_t z)
{
    int64_t d = c->rav_len > 0 ? c->rav_len : 0;
    for (int k = 0; k < n; k++) {
        int64_t dx = (int64_t)x - at[k].x, dz = (int64_t)z - at[k].z;
        if (dx * dx + dz * dz < d * d) return 0;
    }
    return 1;
}
/* the points of the last explained seed: node, point, x, z, passed */
typedef struct { int32_t node, k, x, z, ok; } RingRec;
#define RING_REC_MAX 8192
static __thread RingRec *g_ring;
static __thread int g_ring_n;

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
    } else if (me->ctype == CTYPE_RING) {               /* rejected once too many points failed */
        cost = self + (int64_t)(ring_n(me) - ring_need(me) + 2) * ring_sizes(me) * minchild;
    } else if (me->ctype == CTYPE_SCALE_TO_NETHER || me->ctype == CTYPE_SCALE_TO_OVERWORLD || me->ctype == CTYPE_DISTANCE) {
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
    uint32_t id;                /* (23/12) one per order built (spb_get) */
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
/* (17/12) « parents first »: when two or more top-level conditions have children,
 * every top-level STRUCTURE parent is first tested alone (is there a valid instance
 * in its area?) before any subtree is evaluated — Ed's two mansions: mansion C,
 * almost free once the seed's biomes are set up, rejects the seed before mansion
 * A's expensive children. A necessary test only: the results are the same. */
static volatile int g_parents_first = 1;
EXPORT void ssa_set_parents_first(int on) { g_parents_first = on != 0; }
EXPORT int ssa_get_parents_first(void) { return g_parents_first; }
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
    static uint32_t ids;
    coc->id = __atomic_add_fetch(&ids, 1, __ATOMIC_RELAXED);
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
        if (surf) return 1;        /* Y unknown: kept, the exact terrain tells (22/12: it was dropped with a Y range) */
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

/* (SSA spawn) a spawn chunk computed in part: only the column tops are read, so
 * only some of its 8-block layers are made (cv_chunk_bands: the same blocks as
 * cv_chunk there, carvers included — a carver only turns a block of its own layer
 * to air / fluid, never air to anything). The first column of the scan: its
 * highest block before the carvers (cv_surface, the noise's exact top) — above it
 * the column is air, carved or not — then the layers from there down until a
 * non-air block. The next columns (rare: the first was not a spawn): every layer
 * from the top down to the block found. A full chunk already cached (tf_chunk) is
 * read as it is. */
enum { SP_FIRST = 15, SP_STEP = 4 };
static __thread struct { int ok, mc, cx, cz, large; uint64_t seed, have; uint8_t *b; } SP_C;

static int sp_make(void *ctx, int cx, int cz, uint64_t bands)
{
    bands &= ~SP_C.have;
    if (!bands) return 1;
    int dummy = 0;
    if (TF_BANDS(ctx, cx, cz, &dummy, 0, SP_C.b, 0, bands) < 0) { SP_C.ok = 0; return 0; }
    SP_C.have |= bands;
    return 1;
}

/* highest non-air block of column (lx, lz) of chunk (cx, cz): its index y + 64 (-1:
   none; -2: no terrain), *v its code */
static int sp_top(void *ctx, int mc, uint64_t seed, int cx, int cz, int lx, int lz, int *v)
{
    const uint8_t *c = NULL;
    int lg = tf_large();
    for (int i = 0; i < 6 && !c; i++)
        if (TF_C[i].ok && TF_C[i].mc == mc && TF_C[i].seed == seed && TF_C[i].large == lg &&
            TF_C[i].cx == cx && TF_C[i].cz == cz) c = TF_C[i].b;
    if (!c && !TF_BANDS && !(c = tf_chunk(ctx, mc, seed, cx, cz))) return -2;
    if (c) {
        for (int y = 383; y >= 0; y--)
            if (c[((y << 4) | lz) << 4 | lx] != 1) { *v = c[((y << 4) | lz) << 4 | lx]; return y; }
        return -1;
    }
    if (!SP_C.b && !(SP_C.b = (uint8_t *)malloc(384 * 256))) return -2;
    int first = 0;
    if (!(SP_C.ok && SP_C.mc == mc && SP_C.seed == seed && SP_C.large == lg && SP_C.cx == cx && SP_C.cz == cz)) {
        SP_C.ok = 1; SP_C.mc = mc; SP_C.seed = seed; SP_C.large = lg; SP_C.cx = cx; SP_C.cz = cz;
        SP_C.have = 0;
        first = 1;
    }
    const uint8_t *b = SP_C.b;
    int y = 383;
    if (first) {
        int t = TF_SURF(ctx, (cx << 4) + lx, (cz << 4) + lz);
        if (t < -64) return -1;                    /* no block at all (-65) */
        y = t + 64;
        for (int cy = y >> 3; ; cy--) {           /* the top's layer, then down */
            if (!sp_make(ctx, cx, cz, 1ULL << cy)) return -2;
            for (; y >= cy * 8; y--)
                if (b[((y << 4) | lz) << 4 | lx] != 1) { *v = b[((y << 4) | lz) << 4 | lx]; return y; }
            if (cy == 0) return -1;
        }
    }
    int lo = 48;                                   /* every layer from lo up is made */
    while (lo > 0 && ((SP_C.have >> (lo - 1)) & 1)) lo--;
    for (;;) {
        for (; y >= lo * 8; y--)
            if (b[((y << 4) | lz) << 4 | lx] != 1) { *v = b[((y << 4) | lz) << 4 | lx]; return y; }
        if (lo == 0) return -1;
        int nlo = lo == 48 ? SP_FIRST : lo - SP_STEP;
        if (nlo < 0) nlo = 0;
        if (nlo >= lo) nlo = lo - 1;
        if (!sp_make(ctx, cx, cz, ((1ULL << lo) - 1) & ~((1ULL << nlo) - 1))) return -2;
        lo = nlo;
        while (lo > 0 && ((SP_C.have >> (lo - 1)) & 1)) lo--;
    }
}

/* (SSA spawn) getBiomeAt(g, 1, x, y, z): 1.18+ overworld, the biome of its Voronoi
 * cell (genBiomeNoiseScaled: sampleBiomeNoise at voronoiAccess3D's cell, nothing
 * else) — the cells already met in the scan are not sampled again */
typedef struct { int n, x4[16], y4[16], z4[16], id[16]; } SpBio;
static int sp_biome(Generator *g, SpBio *m, int x, int y, int z)
{
    if (g->dim != DIM_OVERWORLD || g->mc < MC_1_18) return getBiomeAt(g, 1, x, y, z);
    int x4, y4, z4;
    voronoiAccess3D(g->sha, x, y, z, &x4, &y4, &z4);
    int k = m->n < 16 ? m->n : 16;
    for (int i = 0; i < k; i++)
        if (m->x4[i] == x4 && m->y4[i] == y4 && m->z4[i] == z4) return m->id[i];
    int id = getBiomeAt(g, 1, x, y, z), j = m->n++ & 15;
    m->x4[j] = x4; m->y4[j] = y4; m->z4[j] = z4; m->id[j] = id;
    return id;
}

/* s: estimateSpawn's point (the search's chunk) */
static int spawn_exact_at(Generator *g, int mc, uint64_t seed, Pos s, int32_t *out)
{
    SpBio bm; bm.n = 0;
    void *ctx = tf_ctx(mc, seed);
    if (!ctx) return 0;
    int cx0 = s.x >> 4, cz0 = s.z >> 4;
    int j = 0, k = 0, dj = 0, dk = -1;
    for (int i = 0; i < 121; i++) {
        if (j >= -5 && j <= 5 && k >= -5 && k <= 5) {
            int cx = cx0 + j, cz = cz0 + k;
            for (int lx = 0; lx < 16; lx++)
                for (int lz = 0; lz < 16; lz++) {
                    int v;
                    int y = sp_top(ctx, mc, seed, cx, cz, lx, lz, &v);
                    if (y == -2) return 0;
                    if (y < 0) continue;
                    int x = cx * 16 + lx, z = cz * 16 + lz, wy = y - 64;
                    if (v == 0 && wy == 62) {
                        int b = sp_biome(g, &bm, x, 62, z);
                        if ((b == swamp || b == mangrove_swamp) && swamp_water(seed, x, z)) v = 2;
                    }
                    if (v == 0 || (v == 2 && spawn_cold(sp_biome(g, &bm, x, wy + 1, z)))) {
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

#include "features118.inc.c"

/* the real features of chunk (cx, cz) of one kind, as SsaFeat (dungeon: the
 * spawner; lava lake: y = its real top lava layer, flags as f116_lake_at) */
static int f116x_chunk(int mc, uint64_t seed, int kind, int32_t cx, int32_t cz, SsaFeat *out, int cap)
{
    if (mc >= MC_1_18_2) return f118x_chunk(mc, seed, kind, cx, cz, out, cap);      /* (22/12) */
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

/* (22/12) the versions whose dungeons and lava lakes can be searched: 1.16, 1.17.1 (the 1.16 terrain with its
 * carvers; the same draws, read in its jar), 1.18+ (features118.inc.c, with the terrain library) */
static inline int feat_version_ok(int mc) { return f116_version_ok(mc) || mc == MC_1_17_1 || f118_ready(mc); }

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
    if (xmc >= MC_1_18_2 && kind == 1 && stop_at > 0) {      /* (22/12) enough attempts in the area? (no terrain) */
        int t = 0;
        for (int32_t cz = cz1; cz <= cz2 && t < stop_at; cz++) for (int32_t cx = cx1; cx <= cx2 && t < stop_at; cx++) {
            int m = f118_lake_tries(xmc, ws, cx, cz, buf);
            for (int i = 0; i < m; i++) {
                const SsaFeat *f = &buf[i];
                int64_t dx = f->x - at_x, dz = f->z - at_z;
                if (rmax_sq ? dx*dx + dz*dz >= rmax_sq : f->x < x1 || f->x > x2 || f->z < z1 || f->z > z2) continue;
                if (c->variant_filter != ((f->flags & 1) ? VARIANT_UNDERGROUND : VARIANT_SURFACE)) t++;
            }
        }
        if (t < stop_at) return 0;
    }
    for (int32_t cz = cz1; cz <= cz2; cz++)
        for (int32_t cx = cx1; cx <= cx2; cx++) {
            int m = xmc >= MC_1_18_2 ? (kind ? f118_lake_tries(xmc, ws, cx, cz, buf) : 0)
                                     : f116_chunk(ws, kind, cx, cz, g, buf);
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
                    if (kind == 1 && c->variant_filter == ((f->flags & 1) ? VARIANT_UNDERGROUND : VARIANT_SURFACE))
                        continue;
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
    if (!feat_version_ok(mc)) return 0;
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
EXPORT int ssa_feat_versions(int mc) { return feat_version_ok(mc); }      /* (22/12) */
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
#ifdef CB_ON
/* (23/12) getParaRange / getParaRangeDisk where they read every cell (small areas): every cell read at once to
 * CB_TOL (cb_range), then only those next to the lowest and the highest exactly: the same extremes, the same
 * cells. 0: not such an area (nothing done). */
static int clim_small_range(const DoublePerlinNoise *dp, int rx, int rz, int rw, int rh,
                            int64_t rmax_sq, int32_t at_x, int32_t at_z, TrackMM *info)
{
    double lmax = 0;
    for (int i = 0; i < dp->octA.octcnt; i++) if (dp->octA.octaves[i].lacunarity > lmax) lmax = dp->octA.octaves[i].lacunarity;
    if (!(rw * rh < 1e3 * sqrt(lmax)) || rw * rh > 1024 || rw * rh < 6) return 0;
    float v[1024], lo = INFINITY, hi = -INFINITY;
    const CbSpec s = { NP_TEMPERATURE, -1, 0, -INFINITY, INFINITY, dp, 0, {0}, {0} };    /* (dp says which climate) */
    for (int tj = 0; tj < rh; tj += 8)
        for (int ti = 0; ti < rw; ti += 8) {
            double X[8], Z[8]; float val[CB_N + 1];
            uint64_t act = ~0ULL, in; int64_t work = 0;
            if (rw - ti < 8) act &= 0x0101010101010101ULL * ((1u << (rw - ti)) - 1);
            if (rh - tj < 8) act &= (1ULL << (8 * (rh - tj))) - 1;
            for (int q = 0; q < 8; q++) { X[q] = rx + ti + q; Z[q] = rz + tj + q; }
            cb_range(NULL, &s, X, Z, 0, act, &in, &work, val, NULL);
            if (val[CB_N] == 0) return 0;
            for (uint64_t b = act; b; b &= b - 1) {
                const int q = __builtin_ctzll(b), i = ti + (q & 7), j = tj + (q >> 3);
                float *o = &v[j * rw + i];
                *o = NAN;
                if (rmax_sq && !cell_in_disk(rx + i, rz + j, 4, at_x, at_z, rmax_sq)) continue;
                *o = val[q];
                if (*o < lo) lo = *o;
                if (*o > hi) hi = *o;
            }
        }
    lo += (float)(0.5 * CB_TOL); hi -= (float)(0.5 * CB_TOL);
    for (int j = 0, k = 0; j < rh; j++)
        for (int i = 0; i < rw; i++, k++)
            if (v[k] <= lo || v[k] >= hi)
                f_track_mm(info, rx + i, rz + j, 10000 * sampleDoublePerlinScattered(dp, rx + i, 0, rz + j));
    return 1;
}
#else
#define clim_small_range(...) 0
#endif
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
/* (19/12) « reach » alone: stops at the first value that settles it (in [lo, hi], or out of it
 * when inverted) — the exact min / max are not needed then */
typedef struct { double lo, hi; int inv; } Hit;
static int f_hit(void *d, int x, int z, double p) {
    (void)x;(void)z;
    Hit *h=(Hit*)d; int in = (p>=h->lo&&p<=h->hi); return in != h->inv;
}
/* (19/12) « stay out of »: stops as soon as a value enters [lo, hi] */
static int f_avoid(void *d, int x, int z, double p) {
    (void)x;(void)z;
    Confine *c=(Confine*)d; return (p>=c->lo&&p<=c->hi)?1:0;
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
/* (bio) the overworld biome noise of the current seed for the 1.18+ fast paths:
 * g->bn when the generator already holds this seed (nothing to build), else
 * g_lbn (per thread) whose climates are built on demand — *need / *ctx are then set for
 * sampleBiomeNoisePrunedLz (NULL: everything is ready). */
/* code = k: climate k whole; k | (n << 4): climate k with (at least) its first
 * n octave pairs. T, H, C, E, W are views of env->clazy (the octaves the climate
 * conditions build, shared — the same as setBiomeSeed's), built pair by pair;
 * the shift is built whole on its own. */
static void lbn_need(void *ctx, int code)
{
    SsaEnv *e = (SsaEnv *)ctx;
    LazyBN *L = &g_lbn;
    int k = code & 15, n = code >> 4;
    if (k == NP_SHIFT) {
        if (!((L->lbn_have >> k) & 1)) {
            setBiomeSeedPara(&L->lbn.climate[k], L->lbn_oct[k], L->lbn_seed, L->lbn_large, k);
            L->lbn_have |= 1 << k;
        }
        return;
    }
    ClimLazy *cl = &e->clazy[k];
    DoublePerlinNoise tmp;
    if (!((L->lbn_have >> k) & 1) || !cl->valid || cl->seed != L->lbn_seed || cl->large != L->lbn_large) {
        climLazyGet(cl, &tmp, L->lbn_seed, L->lbn_large, k, n > 0 ? 2 * n : -1);
        DoublePerlinNoise *v = &L->lbn.climate[k];
        v->amplitude = cl->amplitude;
        v->octA.octaves = cl->octA; v->octA.octcnt = cl->tot;
        v->octB.octaves = cl->octB; v->octB.octcnt = cl->tot;
        L->lbn_have |= 1 << k;
        return;
    }
    if (n <= 0) n = cl->tot;
    if (n > cl->tot) n = cl->tot;
    if (cl->haveA < n || cl->haveB < n)
        climLazyGet(cl, &tmp, L->lbn_seed, L->lbn_large, k, 2 * n);
}
static void lbn_need_all(SsaEnv *e)
{
    for (int k = 0; k < NP_MAX; k++) lbn_need(e, k);
}
static const BiomeNoise *env_bn(SsaEnv *e, void (**need)(void *, int), void **ctx)
{
    Generator *g = &e->g;
    if (g->dim == DIM_OVERWORLD && g->seed == e->seed && g->bn.nptype == -1) {
        *need = NULL; *ctx = NULL;
        return &g->bn;
    }
    int large = (g->flags & LARGE_BIOMES) != 0;
    LazyBN *L = &g_lbn;
    if (!L->lbn_ready || L->lbn_mc != e->mc) {
        initBiomeNoise(&L->lbn, e->mc);
        L->lbn.nptype = -1;
        L->lbn_mc = e->mc; L->lbn_ready = 1; L->lbn_have = 0; L->lbn_seed = ~e->seed;
    }
    if (L->owner != (const void *)e || L->lbn_seed != e->seed || L->lbn_large != large) {
        L->owner = e; L->lbn_seed = e->seed; L->lbn_large = large; L->lbn_have = 0;
    }
    *need = lbn_need; *ctx = e;
    return &L->lbn;
}

/* (23/12) a generator of the current seed for isViableStructurePos (1.18+ overworld), its biome noise built
 * on demand (env_bn); only for the types whose test is the biome of one cell. NULL: g itself is ready. */
void ssaLazyViable(const Generator *g, const BiomeNoise *bn, void (*need)(void *, int), void *ctx);
static Generator *env_lazy_gen(SsaEnv *e)
{
    void (*need)(void *, int); void *ctx;
    const BiomeNoise *bn = env_bn(e, &need, &ctx);
    if (!need) return NULL;
    static __thread Generator *lz;
    if (!lz && !(lz = (Generator *)calloc(1, sizeof(Generator)))) return NULL;
    lz->mc = e->mc; lz->dim = DIM_OVERWORLD; lz->flags = e->g.flags; lz->seed = e->seed;
    lz->bn.nptype = -1; lz->bn.mc = e->mc;
    ssaLazyViable(lz, bn, need, ctx);
    return lz;
}

/* (clim) mapApproxHeight(&y, NULL, g, sn, x, z, 1, 1) for 1.18+ (a fully seeded
 * g->bn): the same arithmetic — the shifted point, C, E, W, the depth spline —
 * without the temperature, the humidity and the climate tree (only np[DEPTH]
 * is read). Scattered Perlin: the same values. */
float getSpline(const Spline *sp, const float *vals);
static float approx_height_at(const BiomeNoise *bn, void (*need)(void *, int), void *ctx, int x, int z)
{
    if (need) {
        need(ctx, NP_SHIFT); need(ctx, NP_CONTINENTALNESS); need(ctx, NP_EROSION); need(ctx, NP_WEIRDNESS);
    }
    float c, e, w, d;
    double px = x, pz = z;
    px += sampleDoublePerlinScattered(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
    pz += sampleDoublePerlinScattered(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
    c = sampleDoublePerlinScattered(&bn->climate[NP_CONTINENTALNESS], px, 0, pz);
    e = sampleDoublePerlinScattered(&bn->climate[NP_EROSION], px, 0, pz);
    w = sampleDoublePerlinScattered(&bn->climate[NP_WEIRDNESS], px, 0, pz);
    float np_param[] = {
        c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
    };
    double off = getSpline(bn->sp, np_param) + 0.015F;
    d = 1.0 - (0 * 4) / 128.0 - 83.0/160.0 + off;
    int64_t npd = (int64_t)(10000.0F*d);
    return npd / 76.0;
}

#ifdef CB_ON
/* (23/12) approx_height_at at n ≤ CB_N cells together: y[i] to HEIGHT_ERR blocks (the climates to 0.05 on the ×10000
 * scale, the spline moves by 20 times that at most, 90 on its steep part — as ssaBiomeOfClimates —, / 76). 0: cannot. */
#define HEIGHT_ERR 0.2f
static int approx_heights(SsaEnv *env, const BiomeNoise *bn, void (*need)(void *, int), void *ctx,
                          const double *x, const double *z, int n, float *y)
{
    double PX[CB_N], PZ[CB_N];
    float val[3][CB_N + 1];
    static const int K[3] = {NP_CONTINENTALNESS, NP_EROSION, NP_WEIRDNESS};
    const uint64_t act = n >= 64 ? ~0ULL : (1ULL << n) - 1;
    uint64_t in; int64_t work = 0;
    if (need) need(ctx, NP_SHIFT);
    cb_shift(&bn->climate[NP_SHIFT], x, z, n, PX, PZ);
    for (int k = 0; k < 3; k++) {
        const CbSpec s = { K[k], -1, 0, -INFINITY, INFINITY, need ? NULL : &bn->climate[K[k]], 0, {0}, {0} };
        cb_range(env, &s, PX, PZ, n, act, &in, &work, val[k], NULL);
        if (val[k][CB_N] == 0) return 0;
    }
    for (int i = 0; i < n; i++) {
        const float c = val[0][i] / 10000.0F, e = val[1][i] / 10000.0F, w = val[2][i] / 10000.0F;
        float np_param[] = {
            c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
        };
        const double off = getSpline(bn->sp, np_param) + 0.015F;
        y[i] = (float)(10000.0 * (1.0 - 83.0/160.0 + off) / 76.0);
    }
    return 1;
}
#endif

/* (q504) « Surface » biome conditions (biome_match_any bit 2): each sample is taken at
 * the approximate terrain height of its own cell (approx_height_at, the Approx Y of the
 * Height condition) instead of the condition's Y. The y to pass with a cell (x, z) of
 * this scale: a block y at scale 1, a quart y otherwise. */
#define BIOME_SURFACE 4
static inline int surf_cell_y(const BiomeNoise *bn, void (*need)(void *, int), void *ctx,
                              int scale, int x, int z)
{
    int xq, zq;
    if (scale == 1) { xq = x >> 2; zq = z >> 2; }
    else if (scale == 4) { xq = x; zq = z; }
    else { int s = scale / 4; xq = x * s + s / 2; zq = z * s + s / 2; }
    int yb = (int) floorf(approx_height_at(bn, need, ctx, xq, zq));
    if (yb < -64) yb = -64;
    if (yb > 319) yb = 319;
    return scale == 1 ? yb : (yb >> 2);
}

EXPORT int ssa_biome_surface(void) { return 1; }   /* (q504) the library knows « Surface » */

/* (q504) The map's « Biomes at: Surface »: the biomes of a w x h grid of cells of this scale
 * (cell coordinates, as genBiomes), each read at the terrain height of its cell: ys[i] (block
 * y, e.g. the exact surface) when given, else the approximate height (as the conditions).
 * g: an Overworld 1.18+ generator seeded with applySeed. Returns 0 when it cannot (older
 * versions / other dimensions: one biome per column, nothing to show). */
EXPORT int ssa_map_surface_biomes(const Generator *g, int scale, int x0, int z0, int w, int h,
                                  const int *ys, int *out)
{
    if (!g || !out || g->mc < MC_1_18 || g->dim != DIM_OVERWORLD || w <= 0 || h <= 0)
        return 0;
    if (scale != 1 && scale != 4 && scale != 16 && scale != 64 && scale != 256)
        return 0;
    const BiomeNoise *bn = &g->bn;
    uint64_t sha = g->sha;
    uint64_t dat = 0;           /* shared along the rows, as genBiomes (genBiomeNoise3D, above 1:4) */
    for (int j = 0; j < h; j++) {
        for (int i = 0; i < w; i++) {
            int x = x0 + i, z = z0 + j, y, id;
            if (ys) {
                y = ys[(int64_t)j * w + i];
                if (y < -64) y = -64;
                if (y > 319) y = 319;
                if (scale != 1) y >>= 2;
            } else {
                y = surf_cell_y(bn, NULL, NULL, scale, x, z);
            }
            if (scale == 1) {                       /* the voronoi cell of this block */
                int x4, y4, z4;
                voronoiAccess3D(sha, x, y, z, &x4, &y4, &z4);
                y4 = ssaClampQuartY118(y4);
                id = sampleBiomeNoise(bn, NULL, x4, y4, z4, NULL, 0);
            } else {
                int s = scale > 4 ? scale / 4 : 1;
                id = sampleBiomeNoise(bn, NULL, x * s + s / 2, y, z * s + s / 2,
                                      scale > 4 ? &dat : NULL, scale > 4 ? SAMPLE_NO_SHIFT : 0);
            }
            out[(int64_t)j * w + i] = id;
        }
    }
    return 1;
}

/* (bio) ssa_biome_at on an explicit biome noise (env_bn), sha = Voronoi hash */
static inline int ssa_biome_at_bn(const BiomeNoise *bn, uint64_t sha, const BiomePrune *bp,
                                  uint32_t alive, int scale, int x, int y, int z, uint32_t xf,
                                  void (*need)(void *, int), void *ctx)
{
    if (scale == 1) {
        int x4, y4, z4;
        voronoiAccess3D(sha, x, y, z, &x4, &y4, &z4);
        x = x4; y = ssaClampQuartY118(y4); z = z4; scale = 4;   /* (26.4) as genBiomeNoiseScaled */
    }
    if (!bp && need) {                      /* the full sampler reads every climate */
        for (int k = 0; k < NP_MAX; k++) need(ctx, k);
    }
    if (scale == 4)
        return bp ? sampleBiomeNoisePrunedLz(bn, x, y, z, NULL, xf, bp, alive, need, ctx)
                  : sampleBiomeNoise(bn, NULL, x, y, z, NULL, 0);
    int s = scale / 4, mid = s / 2;
    uint64_t dat = 0;
    x = x * s + mid; z = z * s + mid;
    return bp ? sampleBiomeNoisePrunedLz(bn, x, y, z, &dat, SAMPLE_NO_SHIFT | xf, bp, alive, need, ctx)
              : sampleBiomeNoise(bn, NULL, x, y, z, &dat, SAMPLE_NO_SHIFT);
}

static inline int ssa_biome_at(const Generator *g, const BiomePrune *bp,
                               uint32_t alive, int scale, int x, int y, int z,
                               uint32_t xf)
{
    if (scale == 1) {
        int x4, y4, z4;
        voronoiAccess3D(g->sha, x, y, z, &x4, &y4, &z4);
        x = x4; y = ssaClampQuartY118(y4); z = z4; scale = 4;   /* (26.4) as genBiomeNoiseScaled */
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
#ifdef CB_ON
    cache->plan = cache->bp_state > 0 ? cbp_get(&cache->bp, mc) : NULL;
    if (cache->plan) memcpy(cache->bp.order, cache->plan->order, sizeof(cache->bp.order));
#endif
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
#ifdef FCB_DEBUG
static long g_dbg_blk, g_dbg_imp, g_dbg_cell;
#define FCB_DBG(x) x
__attribute__((destructor)) static void fcb_dbg_out(void) {
    fprintf(stderr, "[fcb] blocks %ld impossible %ld cells sampled %ld\n", g_dbg_blk, g_dbg_imp, g_dbg_cell); }
#else
#define FCB_DBG(x)
#endif
#ifndef FCB_BLOCK4
#define FCB_BLOCK4  16
#endif
#ifndef FCB_BLOCK16
#define FCB_BLOCK16 4
#endif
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

/* (bio) can a candidate of bp (alive) be somewhere in the cells [x0,x1]×[z0,z1]
 * of a scan at 'scale' (4: 1:4 cells, the local shift applied; 16+: no shift,
 * sampled at x*s+mid)? Exact bounds of every climate over the area the samples
 * can fall in (ssaDoublePerlinBound), cheapest climate first: 0 = none can,
 * so the whole block is skipped. */
static int block_possible(const BiomeNoise *bn, void (*need)(void *, int), void *nctx,
                          const BiomePrune *bp, uint32_t alive, int scale,
                          int64_t x0, int64_t x1, int64_t z0, int64_t z1)
{
    double px0, px1, pz0, pz1;
    if (scale == 4) {
        double sl, sh, tl, th;
        if (need) need(nctx, NP_SHIFT);
        ssaDoublePerlinBound(&bn->climate[NP_SHIFT], (double)x0, (double)x1, 0, 0,
                             (double)z0, (double)z1, &sl, &sh);
        ssaDoublePerlinBound(&bn->climate[NP_SHIFT], (double)z0, (double)z1,
                             (double)x0, (double)x1, 0, 0, &tl, &th);
        px0 = x0 + sl * 4.0 - 1e-6; px1 = x1 + sh * 4.0 + 1e-6;
        pz0 = z0 + tl * 4.0 - 1e-6; pz1 = z1 + th * 4.0 + 1e-6;
    } else {
        int64_t s = scale / 4, mid = s / 2;
        px0 = (double)(x0 * s + mid); px1 = (double)(x1 * s + mid);
        pz0 = (double)(z0 * s + mid); pz1 = (double)(z1 * s + mid);
    }
    double lo[6] = {0}, hi[6] = {0};
    int known = 0;
    for (int q = 0; q < 5; q++) {
        int k = bp->order[q];
        if (need) need(nctx, k);
        double l, h;
        ssaDoublePerlinBound(&bn->climate[k], px0, px1, 0, 0, pz0, pz1, &l, &h);
        lo[k] = l * 10000.0 - 3; hi[k] = h * 10000.0 + 3;
        known |= 1 << k;
        if (!(alive = ssaPruneBox(bp, alive, lo, hi, known)))
            return 0;
    }
    return 1;
}

/* (bio) two-level block states over the cells of a scan (0 unknown, 1 possible,
 * 2 no candidate can be there) */
#ifndef FCB_B1
#define FCB_B1 16                           /* cells (1:4 or 1:16 scans; measured) */
#endif
#ifndef FCB_B2
#define FCB_B2 4
#endif
typedef struct {
    const BiomeNoise *bn; void (*need)(void *, int); void *nctx; const BiomePrune *bp;
    int scale; int64_t ox, oz; int sx, sz;
    int B[2], nx[2], nz[2]; uint8_t *st[2];
} BlockGrid;

static BlockGrid *bg_init(BlockGrid *g, const BiomeNoise *bn, void (*need)(void *, int), void *nctx,
                          const BiomePrune *bp, int scale, const Range *r)
{
    if (scale != 4 && scale != 16) return NULL;   /* 1:64+: cells too far apart to pay (measured) */
    memset(g, 0, sizeof(*g));
    g->bn = bn; g->need = need; g->nctx = nctx; g->bp = bp; g->scale = scale;
    g->ox = r->x; g->oz = r->z; g->sx = r->sx; g->sz = r->sz;
    int any = 0;
    for (int l = 0; l < 2; l++) {
        int b = l ? FCB_B2 : FCB_B1;
        if (b < 2 || (b >= r->sx && b >= r->sz && l)) { g->B[l] = 0; continue; }
        g->B[l] = b;
        g->nx[l] = (r->sx + b - 1) / b; g->nz[l] = (r->sz + b - 1) / b;
        g->st[l] = (uint8_t *)calloc((size_t)g->nx[l] * g->nz[l], 1);
        if (!g->st[l]) g->B[l] = 0; else any = 1;
    }
    return any ? g : NULL;
}

static void bg_free(BlockGrid *g)
{
    free(g->st[0]); free(g->st[1]);
}

/* is local cell (ci, cj) in a block where no alive candidate can be? A block is
 * bounded when the pass of step 'step' visits at least ~16 (level 0) / 4
 * (level 1) of its cells; before that its cells are sampled one by one. */
static inline int bg_skip(BlockGrid *g, int ci, int cj, int step, uint32_t alive)
{
    for (int l = 0; l < 2; l++) {
        int b = g->B[l];
        if (!b) continue;
        int bi = ci / b, bj = cj / b, k = bj * g->nx[l] + bi;
        uint8_t s = g->st[l][k];
        if (!s) {
            if (step * (l ? 2 : 4) > b) return 0;
            int64_t x0 = g->ox + (int64_t)bi * b, z0 = g->oz + (int64_t)bj * b;
            int64_t x1 = x0 + b - 1, z1 = z0 + b - 1;
            if (x1 > g->ox + g->sx - 1) x1 = g->ox + g->sx - 1;
            if (z1 > g->oz + g->sz - 1) z1 = g->oz + g->sz - 1;
            s = g->st[l][k] = block_possible(g->bn, g->need, g->nctx, g->bp, alive, g->scale,
                                              x0, x1, z0, z1) ? 1 : 2;
            FCB_DBG(g_dbg_blk++; if (s == 2) g_dbg_imp++;)
        }
        if (s == 2) return 1;
    }
    FCB_DBG(g_dbg_cell++;)
    return 0;
}

#ifdef CB_ON
/* (23/12) of the 8 × 8 cells (cx[i & 7], cz[i >> 3]) of a scan at `scale` (4: the local shift applied;
 * 16+: no shift), those of `act` where an alive candidate of bp can be (cb_biome) */
static uint64_t fcb_tile(SsaEnv *env, const BiomeNoise *bn, void (*need)(void *, int), void *nctx,
                         const BiomePrune *bp, const CbPlan *plan, uint32_t alive, int scale, const double *cx, const double *cz, uint64_t act,
                         int y, int16_t *ids)     /* (ids: their biomes, as cb_biome) */
{
    int64_t work = 0;
    if (!act) return 0;
    if (scale == 4) {
        double PX[CB_N], PZ[CB_N];
        if (need) need(nctx, NP_SHIFT);
        const DoublePerlinNoise *sh = &bn->climate[NP_SHIFT];
        const int na = __builtin_popcountll(act);
        if (na <= 24) {                         /* a few: one by one */
            double X[CB_N], Z[CB_N]; uint8_t id[CB_N]; int m = 0;
            for (uint64_t b = act; b; b &= b - 1, m++) {
                int k = __builtin_ctzll(b);
                X[m] = cx[k & 7]; Z[m] = cz[k >> 3]; id[m] = (uint8_t)k;
            }
            cb_shift(sh, X, Z, m, PX, PZ);
            int16_t bi[CB_N];
            uint64_t k = cb_biome(env, need ? NULL : bn, bp, plan, alive, PX, PZ, m, (1ULL << m) - 1, &work, bn, y, 0, ids ? bi : NULL), out = 0;
            for (; k; k &= k - 1) {
                const int e = __builtin_ctzll(k);
                out |= 1ULL << id[e];
                if (ids) ids[id[e]] = bi[e];
            }
            return out;
        }
        cb_shift(sh, cx, cz, 0, PX, PZ);
        return cb_biome(env, need ? NULL : bn, bp, plan, alive, PX, PZ, 64, act, &work, bn, y, 0, ids);
    }
    double X[8], Z[8];
    const int s = scale / 4, mid = s / 2;
    for (int i = 0; i < 8; i++) { X[i] = cx[i] * s + mid; Z[i] = cz[i] * s + mid; }
    return cb_biome(env, need ? NULL : bn, bp, plan, alive, X, Z, 0, act, &work, bn, y, 1, ids);
}

/* (23/12) An area of a scan (1:4 or 1:16 cells) by squares of 8 × 8 cells: can an alive candidate be somewhere
 * in it (cb_squares, 64 squares at a time)? The local shift moves the place read by 9.7 units at most. */
typedef struct { uint64_t *keep; uint8_t *done; int nx, x0, z0, scale; uint32_t alive; size_t nt; } FcbSquares;
static int fcb_sq_init(FcbSquares *Q, int scale, int x0, int z0, int sx, int sz)
{
    memset(Q, 0, sizeof(*Q));
    if (scale != 4 && scale != 16) return 0;
    Q->x0 = x0; Q->z0 = z0; Q->scale = scale; Q->nx = (sx + 63) >> 6;
    const size_t n = Q->nt = (size_t)Q->nx * ((sz + 63) >> 6);
    Q->keep = (uint64_t *)malloc(n * sizeof(uint64_t)); Q->done = (uint8_t *)calloc(n, 1);
    if (Q->keep && Q->done) return 1;
    free(Q->keep); free(Q->done); Q->keep = NULL; Q->done = NULL;
    return 0;
}
/* the square of the local cell (i, j): 1 = no alive candidate there */
static inline int fcb_sq_skip(FcbSquares *Q, SsaEnv *env, const BiomeNoise *bn, const BiomePrune *bp, const CbPlan *plan, uint32_t alive, int i, int j)
{
    const int k = (j >> 6) * Q->nx + (i >> 6);
    if (Q->alive != alive) {                    /* (fewer biomes to look for: again, for those left) */
        memset(Q->done, 0, Q->nt); Q->alive = alive;
    }
    if (!Q->done[k]) {
        double cx[8], cz[8];
        const int s = Q->scale / 4, mid = s / 2;
        const double rad = 3.5 * s + (s == 1 ? SHIFT_MAX : 0) + 1e-3;
        for (int q = 0; q < 8; q++) {
            cx[q] = ((double)Q->x0 + (i & ~63) + 8 * q + 3.5) * s + mid;
            cz[q] = ((double)Q->z0 + (j & ~63) + 8 * q + 3.5) * s + mid;
        }
        uint64_t keep = ~0ULL; int64_t work = 0;
        if (plan) keep = cbp_squares(env, bn, plan, alive, cx, cz, rad, keep, &work);
        else for (int q = 0; q < 5 && keep; q++) {
            CbSpec c; float lo[64], hi[64];
            if (cb_span(bp, alive, bp->order[q], bn, &c)) keep = cb_squares(env, &c, cx, cz, rad, keep, &work, lo, hi);
        }
        Q->keep[k] = keep; Q->done[k] = 1;
    }
    return !((Q->keep[k] >> (((j >> 3) & 7) * 8 + ((i >> 3) & 7))) & 1);
}

/* the same, kept for a whole area of 1:4 cells (a 1:1 scan): each tile the first time it is asked */
typedef struct { uint64_t *keep; uint8_t *done; int nx, x0, z0, sx, sz; FcbSquares sq; } FcbMap;
static inline int fcb_map_skip(FcbMap *M, SsaEnv *env, const BiomeNoise *bn, void (*need)(void *, int), void *nctx,
                               const BiomePrune *bp, const CbPlan *plan, uint32_t alive, int i, int j)     /* (local cells) */
{
    const int k = (j >> 3) * M->nx + (i >> 3);
    if (!M->done[k]) {
        double cx[8], cz[8];
        const int bi = i & ~7, bj = j & ~7;
        for (int q = 0; q < 8; q++) { cx[q] = M->x0 + bi + q; cz[q] = M->z0 + bj + q; }
        uint64_t all = ~0ULL;
        if (M->sx - bi < 8) all &= 0x0101010101010101ULL * ((1u << (M->sx - bi)) - 1);
        if (M->sz - bj < 8) all &= (1ULL << (8 * (M->sz - bj))) - 1;
        if (M->sq.done && fcb_sq_skip(&M->sq, env, need ? NULL : bn, bp, plan, alive, i, j)) all = 0;
        M->keep[k] = fcb_tile(env, bn, need, nctx, bp, plan, alive, 4, cx, cz, all, 0, NULL);
        M->done[k] = 1;
    }
    return !((M->keep[k] >> ((j & 7) * 8 + (i & 7))) & 1);
}
#endif

static int fast_check_biomes(SsaEnv *env, CondCache *cache, Range r, int dim,
                             int64_t rmax_sq, int32_t at_x, int32_t at_z)
{
    Generator *g = &env->g;
    const BiomeFilter *bf = &cache->bf;
    if (env->mc < MC_1_18 || dim != DIM_OVERWORLD || (bf->flags & BF_APPROX))
        return -1;
    if (r.scale != 1 && r.scale != 4 && r.scale != 16 && r.scale != 64 && r.scale != 256)
        return -1;
    /* (bio) no applySeed: the noises are built on demand (env_bn) */
    void (*need)(void *, int); void *nctx;
    const BiomeNoise *bn = env_bn(env, &need, &nctx);
    uint64_t sha = (bn == &g->bn) ? g->sha : (r.scale == 1 ? getVoronoiSHA(env->seed) : 0);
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
    /* (bio) blocks of cells skipped at once when no candidate can be in them
     * (block_possible): two levels, FCB_B1 / FCB_B2 noise units (1:4 cells)
     * wide; a block is bounded once the scan visits enough of its cells */
    const Range *br = memo ? &s : &r;
    BlockGrid bgd;
#ifdef CB_ON
    BlockGrid *bg = bp && bn->nptype != -1 ? bg_init(&bgd, bn, need, nctx, bp, memo ? 4 : r.scale, br) : NULL;
#else
    BlockGrid *bg = bp ? bg_init(&bgd, bn, need, nctx, bp, memo ? 4 : r.scale, br) : NULL;
#endif
    int ret = -2, polls = 0;
#ifdef CB_ON
    const CbPlan *plan = cache->plan;
    FcbMap map = {0};
    if (bp && !memo && bn->nptype == -1) {
        /* (23/12) by tiles of 8 × 8 cells of each step: the cells where no candidate can be are
         * found together, the others sampled as before. The answer only depends on the set of
         * biomes seen, not on the order. */
        FcbSquares sq;
        const int sqs = fcb_sq_init(&sq, r.scale, r.x, r.z, r.sx, r.sz);
        for (int st = top; st >= 1 && ret == -2; st >>= 1) {
            const int ts = 8 * st, sk = st >= 8 ? 1 : 8 / st;      /* (sk: cells of the tile in a square) */
            for (int tj = 0; tj < r.sz && ret == -2; tj += ts) {
                if (stop && *stop) { ret = 0; break; }
                for (int ti = 0; ti < r.sx && ret == -2; ti += ts) {
                    double cx[8], cz[8];
                    uint64_t act = 0;
                    for (int q = 0; q < 8; q++) { cx[q] = (double)r.x + ti + q * st; cz[q] = (double)r.z + tj + q * st; }
                    for (int q = 0; q < 8 && tj + q * st < r.sz; q++)
                        for (int p = 0; p < 8 && ti + p * st < r.sx; p++) {
                            if (st < top && !(p & 1) && !(q & 1)) continue;     /* seen at a coarser step */
                            if (rmax_sq && !cell_in_disk((int64_t)r.x + ti + p * st, (int64_t)r.z + tj + q * st,
                                                         r.scale, at_x, at_z, rmax_sq)) continue;
                            act |= 1ULL << (8 * q + p);
                        }
                    if (sqs)
                        for (int q = 0; q < 8; q += sk)
                            for (int p = 0; p < 8; p += sk) {
                                const uint64_t row = ((1ULL << sk) - 1) << p;
                                uint64_t mk = 0;
                                for (int e = 0; e < sk; e++) mk |= row << (8 * (q + e));
                                if ((act & mk) && fcb_sq_skip(&sq, env, need ? NULL : bn, bp, plan, alive, ti + p * st, tj + q * st))
                                    act &= ~mk;
                            }
                    if (!act) continue;
                    int16_t ids[64];
                    act = fcb_tile(env, bn, need, nctx, bp, plan, alive, r.scale, cx, cz, act, r.y, ids);
                    for (; act && ret == -2; act &= act - 1) {
                        const int k = __builtin_ctzll(act), i = ti + (k & 7) * st, j = tj + (k >> 3) * st;
                        int id = ids[k];
                        if (id == -3) id = ssa_biome_at_bn(bn, sha, bp, alive, r.scale, r.x + i, r.y, r.z + j, FCB_XF, need, nctx);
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
        }
        if (sqs) { free(sq.keep); free(sq.done); }
        top = 0;                                       /* (done) */
    } else if (bp && memo && bn->nptype == -1) {
        map.x0 = s.x; map.z0 = s.z; map.sx = s.sx; map.sz = s.sz; map.nx = (s.sx + 7) >> 3;
        const size_t nt = (size_t)map.nx * ((s.sz + 7) >> 3);
        map.keep = (uint64_t *)malloc(nt * sizeof(uint64_t)); map.done = (uint8_t *)calloc(nt, 1);
        if (!map.keep || !map.done) { free(map.keep); free(map.done); map.keep = NULL; map.done = NULL; }
        else fcb_sq_init(&map.sq, 4, s.x, s.z, s.sx, s.sz);
    }
#define FCB_MSKIP(i_, j_) (map.done ? fcb_map_skip(&map, env, bn, need, nctx, bp, plan, alive, i_, j_) \
                                    : bg && bg_skip(bg, i_, j_, st4, alive))
#else
#define FCB_MSKIP(i_, j_) (bg && bg_skip(bg, i_, j_, st4, alive))
#endif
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
                    /* (bio) the Voronoi source is one of 2×2×2 1:4 cells: when
                     * they are all in blocks where no candidate can be, or all
                     * already sampled with the same answer, no need to know which */
                    int pX = (r.x + i - 2) >> 2, pY = (r.y - 2) >> 2, pZ = (r.z + j - 2) >> 2;
                    int st4 = st >= 4 ? st / 4 : 1;
                    if (FCB_MSKIP(pX - s.x, pZ - s.z) && FCB_MSKIP(pX + 1 - s.x, pZ - s.z)
                           && FCB_MSKIP(pX - s.x, pZ + 1 - s.z) && FCB_MSKIP(pX + 1 - s.x, pZ + 1 - s.z))
                        continue;
                    int k0 = ((pY - s.y) * s.sz + (pZ - s.z)) * s.sx + (pX - s.x);
                    int ky = s.sz * s.sx, v0 = memo[k0];
                    if (v0 != -1 && memo[k0 + 1] == v0 && memo[k0 + s.sx] == v0 && memo[k0 + s.sx + 1] == v0 &&
                        memo[k0 + ky] == v0 && memo[k0 + ky + 1] == v0 && memo[k0 + ky + s.sx] == v0 &&
                        memo[k0 + ky + s.sx + 1] == v0) {
                        id = v0;
                        goto have_id;
                    }
                    int x4, y4, z4;
                    voronoiAccess3D(sha, r.x + i, r.y, r.z + j, &x4, &y4, &z4);
                    y4 = ssaClampQuartY118(y4);             /* (26.4) as genBiomeNoiseScaled */
                    int k = ((y4 - s.y) * s.sz + (z4 - s.z)) * s.sx + (x4 - s.x);
                    if (FCB_MSKIP(x4 - s.x, z4 - s.z))
                        continue;
                    id = memo[k];
                    if (id == -1)
                        id = memo[k] = ssa_biome_at_bn(bn, sha, bp, alive, 4, x4, y4, z4, FCB_XF, need, nctx);
                } else {
                    if (bg && bg_skip(bg, i, j, st, alive))
                        continue;
                    FCB_DBG(g_dbg_cell++;)
                    id = ssa_biome_at_bn(bn, sha, bp, alive, r.scale, r.x + i, r.y, r.z + j, FCB_XF, need, nctx);
                }
            have_id:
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
#ifdef CB_ON
    free(map.keep); free(map.done); free(map.sq.keep); free(map.sq.done);
#endif
    if (bg) bg_free(bg);
    if (ret == -2)
        ret = (!FCB_DONE_NEG() && FCB_REQ_OK() && FCB_ANY_OK()) ? 1 : 0;
    if (stop && *stop) ret = 0;
#undef FCB_DONE_NEG
#undef FCB_REQ_OK
#undef FCB_ANY_OK
#undef FCB_ALIVE
    return ret;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * (bio) getBiomeCenters() for the 1.18+ overworld, same answer, faster:
 *  - candidates: the same getBiomeParaLimits test per cell, each climate summed
 *    octave pair by octave pair and decided as soon as the partial sum ± what
 *    the remaining octaves can add is surely in or surely out (sdp_decide);
 *  - the noises built on demand (env_bn), no applySeed;
 *  - the flood fill (same LIFO order, same tolerance walk) tests "is it the
 *    biome?" with the pruned sampler (an impossible cell is not the biome).
 * disk != NULL: the cells whose centre is not strictly within the disk
 * (getBiomeCentersDisk) are neither candidates nor crossed.
 * ═══════════════════════════════════════════════════════════════════════════ */
#define BC_PMAX 1.08                        /* as PERLIN_ABS_MAX (biomenoise.c) */
/* the sum of the octave amplitudes of climate k (A + B), from its definition
 * (the octaves are built on demand: their own amplitude may not be set yet) */
static double bc_amp_sum(int k)
{
    static const double a_t[] = {1.5, 0, 1, 0, 0, 0}, a_h[] = {1, 1, 0, 0, 0, 0};
    static const double a_c[] = {1, 1, 2, 2, 2, 1, 1, 1, 1}, a_e[] = {1, 1, 0, 1, 1};
    static const double a_w[] = {1, 2, 1, 0, 0, 0};
    static const double persist_ini[] = { 0, 1, 2./3, 4./7, 8./15, 16./31, 32./63, 64./127, 128./255, 256./511 };
    const double *a; int len;
    switch (k) {
    case NP_TEMPERATURE: a = a_t; len = 6; break;
    case NP_HUMIDITY: a = a_h; len = 6; break;
    case NP_CONTINENTALNESS: a = a_c; len = 9; break;
    case NP_EROSION: a = a_e; len = 5; break;
    default: a = a_w; len = 6; break;
    }
    double persist = persist_ini[len], s = 0;
    for (int i = 0; i < len; i++, persist *= 0.5)
        s += a[i] * persist;
    return 2 * s * (1 + 1e-12);
}
#ifndef BC_FLOOD_XF
#define BC_FLOOD_XF SAMPLE_SSA_SCATTERED    /* measured faster than the switch gradient here */
#endif
#ifndef BC_BLOCK
#define BC_BLOCK 16                         /* 1:4 cells */
#endif
#ifndef BC_MINPTS
#define BC_MINPTS 4                         /* grid cells for a block bound to pay */
#endif
static int sdp_decide(const DoublePerlinNoise *dp, double x, double z, int lo, int hi,
                      int k, void (*need)(void *, int), void *nctx)
{
    const double f = 337.0 / 331.0;
    if (need) need(nctx, k | (1 << 4));
    const OctaveNoise *oa = &dp->octA, *ob = &dp->octB;
    int na = oa->octcnt, nb = ob->octcnt, n = na > nb ? na : nb;
    double pa[16], pb[16], rem = 0, s = 0, A = dp->amplitude * 10000.0;
    rem = bc_amp_sum(k);
    const double xb = x * f, zb = z * f;
    for (int i = 0; i < n; i++) {
        if (need && i) need(nctx, k | ((i + 1) << 4));
        if (i < na) {
            const PerlinNoise *p = oa->octaves + i;
            double lf = p->lacunarity;
            pa[i] = samplePerlinScattered(p, maintainPrecision(x * lf), 0, maintainPrecision(z * lf));
            s += p->amplitude * pa[i]; rem -= p->amplitude;
        }
        if (i < nb) {
            const PerlinNoise *p = ob->octaves + i;
            double lf = p->lacunarity;
            pb[i] = samplePerlinScattered(p, maintainPrecision(xb * lf), 0, maintainPrecision(zb * lf));
            s += p->amplitude * pb[i]; rem -= p->amplitude;
        }
        if (i + 1 < n) {
            double r = (rem > 0 ? rem : 0) * BC_PMAX;
            double vl = (s - r) * A, vh = (s + r) * A;
            if (vh < (double)lo - 2 || vl > (double)hi + 2) return 0;
            if (vl > (double)lo + 2 && vh < (double)hi - 2) return 1;
        }
    }
    double va = 0, vb = 0;
    for (int i = 0; i < na; i++) va += oa->octaves[i].amplitude * pa[i];
    for (int i = 0; i < nb; i++) vb += ob->octaves[i].amplitude * pb[i];
    double v = 0;
    v += va;
    v += vb;
    int p = 10000 * (v * dp->amplitude);
    return p >= lo && p <= hi;
}

typedef struct { int i, j, d; } BcEntry;

#ifdef CB_ON
/* (23/12) which cells of an area are the biome, by tiles of 8 × 8 cells read whole the first time (fcb_tile) */
typedef struct { uint64_t *is, *unsure; uint8_t *done; int nx; SsaEnv *env; const CbPlan *plan; } BcMap;
static inline int bc_map_is(BcMap *M, const BiomeNoise *bn, void (*need)(void *, int), void *nctx, const BiomePrune *bp,
                            const Range *r, int match, int i, int j)       /* 1 / 0, -1: the exact sampler says */
{
    const int k = (j >> 3) * M->nx + (i >> 3);
    if (!M->done[k]) {
        double cx[8], cz[8];
        const int bi = i & ~7, bj = j & ~7;
        for (int q = 0; q < 8; q++) { cx[q] = (double)r->x + bi + q; cz[q] = (double)r->z + bj + q; }
        uint64_t all = ~0ULL, is = 0, un = 0;
        if (r->sx - bi < 8) all &= 0x0101010101010101ULL * ((1u << (r->sx - bi)) - 1);
        if (r->sz - bj < 8) all &= (1ULL << (8 * (r->sz - bj))) - 1;
        int16_t ids[64];
        all = fcb_tile(M->env, bn, need, nctx, bp, M->plan, 1u, 4, cx, cz, all, r->y, ids);
        for (; all; all &= all - 1) {
            const int q = __builtin_ctzll(all);
            if (ids[q] == match) is |= 1ULL << q;
            else if (ids[q] < 0) un |= 1ULL << q;
        }
        M->is[k] = is; M->unsure[k] = un; M->done[k] = 1;
    }
    const int q = (j & 7) * 8 + (i & 7);
    return (M->unsure[k] >> q) & 1 ? -1 : (int)((M->is[k] >> q) & 1);
}
#else
typedef struct { int nx; } BcMap;
#endif

static int bc_flood(const BiomeNoise *bn, uint64_t sha, const BiomePrune *bp,
                    void (*need)(void *, int), void *nctx, int *ids, BcEntry **pq, size_t *pcap,
                    Range r, int match, int tol, int i, int j, Pos *p, int surface, BcMap *map)
{
    BcEntry *queue = *pq;
    int qn = 1;
    queue->i = i; queue->j = j; queue->d = 0;
    int64_t sumx = 0, sumz = 0;
    int n = 0;
    while (--qn >= 0) {
        int d = queue[qn].d;
        i = queue[qn].i;
        j = queue[qn].j;
        int k = j * r.sx + i;
        int id = ids[k];
        if (id == INT_MAX)
            continue;
        ids[k] = INT_MAX;
        int x = r.x + i, z = r.z + j;
#ifdef CB_ON
        const int known = map ? bc_map_is(map, bn, need, nctx, bp, &r, match, i, j) : -1;
        if (known >= 0) id = known ? match : -2;
        else
#endif
        id = ssa_biome_at_bn(bn, sha, bp, 1u, 4, x,
                             surface ? surf_cell_y(bn, need, nctx, 4, x, z) : r.y, z, BC_FLOOD_XF, need, nctx);
        if (id == match) {
            sumx += x; sumz += z;
            n++;
            d = 0;
        } else {
            if (++d >= tol)
                continue;
        }
        BcEntry next[] = { {i,j-1,d}, {i,j+1,d}, {i-1,j,d}, {i+1,j,d} };
        for (k = 0; k < 4; k++) {
            i = next[k].i; j = next[k].j;
            if (i < 0 || i >= r.sx || j < 0 || j >= r.sz)
                continue;
            if (ids[j * r.sx + i] == INT_MAX)
                continue;
            if ((size_t)qn >= *pcap) {          /* (cubiomes' stack of sx*sz can overflow) */
                size_t nc = *pcap * 2;
                BcEntry *q2 = (BcEntry *)realloc(queue, nc * sizeof(BcEntry));
                if (!q2) { *pq = queue; return 0; }
                queue = q2; *pq = q2; *pcap = nc;
            }
            queue[qn++] = next[k];
        }
    }
    *pq = queue;
    if (n) {
        p->x = (int) round((sumx / (double)n + 0.5) * r.scale);
        p->z = (int) round((sumz / (double)n + 0.5) * r.scale);
    }
    return n;
}

/* -1: not applicable (the caller uses cubiomes' getBiomeCenters) */
static int ssa_biome_centers(SsaEnv *env, CondCache *cache, Pos *pos, int nmax, Range r,
                             int match, int minsiz, int tol, const int64_t *disk, int surface)
{
    if (env->mc < MC_1_18 || r.scale != 4)
        return -1;
    void (*need)(void *, int); void *nctx;
    const BiomeNoise *bn = env_bn(env, &need, &nctx);
    if (bn->nptype != -1)
        return -1;
    if (!cache->bp_state) {
        uint64_t bb = 0, mm = 0;
        if (match >= 0 && match < 64) bb = 1ULL << match;
        else if (match >= 128 && match < 192) mm = 1ULL << (match - 128);
        if (bb | mm) cache_setup_prune(cache, env->mc, bb, mm);
        else cache->bp_state = -1;
    }
    const BiomePrune *bp = cache->bp_state > 0 ? &cache->bp : NULL;
    if (minsiz <= 0) minsiz = 1;
    if (tol <= 0) tol = 1;
    int step = tol;
    size_t ncell = (size_t)r.sx * r.sz;
    int *ids = (int *)malloc(ncell * sizeof(int));
    size_t qcap = ncell + 16;
    BcEntry *queue = (BcEntry *)malloc(qcap * sizeof(BcEntry));
    if (!ids || !queue) { free(ids); free(queue); return -1; }
    memset(ids, -1, ncell * sizeof(int));
    const int *lim = getBiomeParaLimits(env->mc, match);
    if (!lim) {                             /* a biome this version doesn't have (cubiomes crashed) */
        free(ids); free(queue);
        return 0;
    }
    static const int para[] = { NP_TEMPERATURE, NP_HUMIDITY, NP_EROSION, NP_CONTINENTALNESS, NP_WEIRDNESS };
    if (tol == 1)
        step = 1 + floor(sqrt(minsiz) * 0.5);
    volatile int *stop = env->stop_flag;
    /* blocks of BC_BLOCK × BC_BLOCK cells: the exact bounds of each limited
     * climate over the block decide all its grid cells at once when they are
     * surely out (-2) or surely in for every climate (-1 stays) */
    int BB = BC_BLOCK;
    BcMap *mp = NULL;
#ifdef CB_ON
    BcMap map = {0};
    if (bp && !surface) {                       /* (23/12) */
        map.nx = (r.sx + 7) >> 3; map.env = env; map.plan = cache->plan;
        const size_t nt = (size_t)map.nx * ((r.sz + 7) >> 3);
        map.is = (uint64_t *)malloc(nt * sizeof(uint64_t)); map.unsure = (uint64_t *)malloc(nt * sizeof(uint64_t));
        map.done = (uint8_t *)calloc(nt, 1);
        if (map.is && map.unsure && map.done) mp = &map;
    }
    /* (23/12) the candidates by tiles of 8 × 8 grid cells: each climate of the 64 at once (cb_range), the ones too
     * close to a limit one by one (sdp_decide); before, by squares of 8 × 8 tiles' cells (cb_squares) */
    const int ts = 8 * step, sq = 64 * step;
    for (int bj = 0; bj < r.sz; bj += sq) {
        if (stop && *stop) break;
        for (int bi = 0; bi < r.sx; bi += sq) {
            int64_t work = 0;
            uint64_t sqk = ~0ULL;
            double X[8], Z[8];
            if (r.sx - bi > 2 * ts || r.sz - bj > 2 * ts) {
                float a_[64], b_[64];
                for (int q = 0; q < 8; q++) { X[q] = (double)r.x + bi + q * ts + 3.5 * step; Z[q] = (double)r.z + bj + q * ts + 3.5 * step; }
                for (int k = 0; k < 5 && sqk; k++) {
                    const int *plim = lim + 2 * para[k];
                    if (plim[0] == INT_MIN && plim[1] == INT_MAX) continue;
                    CbSpec s = { para[k], -1, 0, plim[0] == INT_MIN ? -INFINITY : plim[0] - 1.0, plim[1] == INT_MAX ? INFINITY : plim[1] + 1.0,
                                 need ? NULL : &bn->climate[para[k]], 0, {0}, {0} };
                    sqk = cb_squares(env, &s, X, Z, 3.5 * step + 1e-3, sqk, &work, a_, b_);
                }
            }
            for (int tj = bj; tj < bj + sq && tj < r.sz; tj += ts)
                for (int ti = bi; ti < bi + sq && ti < r.sx; ti += ts) {
                    uint64_t all = ~0ULL;
                    const int nx = (r.sx - ti + step - 1) / step, nz = (r.sz - tj + step - 1) / step;
                    if (nx < 8) all &= 0x0101010101010101ULL * ((1u << nx) - 1);
                    if (nz < 8) all &= (1ULL << (8 * nz)) - 1;
                    uint64_t keep = (sqk >> (((tj - bj) / ts) * 8 + (ti - bi) / ts)) & 1 ? all : 0;
                    for (int q = 0; q < 8; q++) { X[q] = (double)r.x + ti + q * step; Z[q] = (double)r.z + tj + q * step; }
                    for (int k = 0; k < 5 && keep; k++) {
                        const int *plim = lim + 2 * para[k];
                        if (plim[0] == INT_MIN && plim[1] == INT_MAX) continue;
                        CbSpec s = { para[k], -1, 0, plim[0] == INT_MIN ? -INFINITY : plim[0], plim[1] == INT_MAX ? INFINITY : plim[1],
                                     need ? NULL : &bn->climate[para[k]], 0, {0}, {0} };
                        uint64_t in, und = cb_range(env, &s, X, Z, 0, keep, &in, &work, NULL, NULL);
                        for (uint64_t b = und; b; b &= b - 1) {
                            const int q = __builtin_ctzll(b);
                            if (need) need(nctx, para[k]);
                            if (sdp_decide(&bn->climate[para[k]], X[q & 7], Z[q >> 3], plim[0], plim[1], para[k], need, nctx)) in |= 1ULL << q;
                        }
                        keep = in;
                    }
                    for (uint64_t b = all & ~keep; b; b &= b - 1) {
                        const int q = __builtin_ctzll(b);
                        ids[(size_t)(tj + (q >> 3) * step) * r.sx + ti + (q & 7) * step] = -2;
                    }
                }
        }
    }
    BB = r.sz + r.sx;                           /* (done) */
#endif
    for (int bj = 0; bj < r.sz && BB == BC_BLOCK; bj += BB) {
        if (stop && *stop) break;
        for (int bi = 0; bi < r.sx; bi += BB) {
            int i0 = (bi + step - 1) / step * step, j0 = (bj + step - 1) / step * step;
            int i1 = bi + BB - 1 < r.sx - 1 ? bi + BB - 1 : r.sx - 1;
            int j1 = bj + BB - 1 < r.sz - 1 ? bj + BB - 1 : r.sz - 1;
            if (i0 > i1 || j0 > j1) continue;           /* no grid cell in this block */
            int npts = ((i1 - i0) / step + 1) * ((j1 - j0) / step + 1);
            int out = 0, allin = 1;
            uint8_t chk = 0;                            /* climates to test cell by cell */
            if (npts >= BC_MINPTS) {
                for (int k = 0; k < 5 && !out; k++) {
                    const int *plim = lim + 2 * para[k];
                    if (plim[0] == INT_MIN && plim[1] == INT_MAX)
                        continue;
                    if (need) need(nctx, para[k]);
                    double l, h;
                    ssaDoublePerlinBound(&bn->climate[para[k]], (r.x + i0) * r.scale / 4.0,
                                         (r.x + i1) * r.scale / 4.0, 0, 0, (r.z + j0) * r.scale / 4.0,
                                         (r.z + j1) * r.scale / 4.0, &l, &h);
                    l *= 10000.0; h *= 10000.0;
                    if (h < (double)plim[0] - 2 || l > (double)plim[1] + 2) out = 1;
                    else if (!(l > (double)plim[0] + 2 && h < (double)plim[1] - 2)) { allin = 0; chk |= 1 << k; }
                }
            } else {
                allin = 0; chk = 0x1f;
            }
            if (out) {
                for (int j = j0; j <= j1; j += step)
                    for (int i = i0; i <= i1; i += step)
                        ids[j * r.sx + i] = -2;
                continue;
            }
            if (allin) continue;
            for (int j = j0; j <= j1; j += step) {
                for (int i = i0; i <= i1; i += step) {
                    for (int k = 0; k < 5; k++) {
                        if (!((chk >> k) & 1)) continue;
                        const int *plim = lim + 2 * para[k];
                        if (plim[0] == INT_MIN && plim[1] == INT_MAX)
                            continue;
                        double px = (r.x + i) * r.scale / 4.0;
                        double pz = (r.z + j) * r.scale / 4.0;
                        if (!sdp_decide(&bn->climate[para[k]], px, pz, plim[0], plim[1], para[k], need, nctx)) {
                            ids[j * r.sx + i] = -2;
                            break;
                        }
                    }
                }
            }
        }
    }
    if (disk) {
        for (int j = 0; j < r.sz; j++) {
            int64_t dz = (int64_t)(r.z + j) * r.scale + r.scale / 2 - disk[1];
            for (int i = 0; i < r.sx; i++) {
                int64_t dx = (int64_t)(r.x + i) * r.scale + r.scale / 2 - disk[0];
                if (dx*dx + dz*dz >= disk[2])
                    ids[j * r.sx + i] = INT_MAX;
            }
        }
    }
    uint64_t sha = 0;                       /* scale 4: no Voronoi */
    int n = 0;
    for (int j = 0; j < r.sz && n < nmax; j += step) {
        for (int i = 0; i < r.sx; i += step) {
            if (ids[j * r.sx + i] != -1)
                continue;
            Pos center;
            int area = bc_flood(bn, sha, bp, need, nctx, ids, &queue, &qcap, r, match, tol, i, j, &center, surface, mp);
            if (area >= minsiz) {
                pos[n] = center;
                if (++n >= nmax)
                    break;
            }
        }
    }
    free(ids); free(queue);
#ifdef CB_ON
    free(map.is); free(map.unsure); free(map.done);
#endif
    return n;
}

/* (bio) the 1.17- overworld layers: a reusable work buffer for checkForBiomes /
 * genBiomes, per thread. cubiomes allocates it with calloc at every call: a
 * memset of megabytes per seed (74 % of a 1.16 « mushroom ±1000 » filter). The
 * layers write every cell before reading it — checked: 6 000 random filters
 * (1.7 – 1.17, every scale, exclusions) give the same answer whatever the
 * buffer holds. NULL (cubiomes allocates) for the other generators. */
static __thread int *g_lcache;
static __thread size_t g_lcache_n;
static int *layer_cache(const Generator *g, Range r, int dim)
{
    if (!(g->mc <= MC_1_17 && g->mc > MC_B1_7 && dim == DIM_OVERWORLD))
        return NULL;
    size_t n = getMinCacheSize(g, r.scale, r.sx, r.sy > 0 ? r.sy : 1, r.sz);
    const Layer *en = getLayerForScale(g, r.scale);
    size_t n2 = en ? getMinLayerCacheSize(en, r.sx, r.sz) : 0;
    if (n2 > n) n = n2;
    if (n == 0) return NULL;
    n += 64;
    if (n > g_lcache_n) {
        int *p = (int *)realloc(g_lcache, n * sizeof(int));
        if (!p) return NULL;
        g_lcache = p; g_lcache_n = n;
    }
    return g_lcache;
}

/* (q504) the biome filter with « Surface »: every cell at its approximate terrain height
 * (1.18+ overworld), coarse grid first, stop as soon as the answer is known (as
 * disk_check_biomes; the disk too when rmax_sq). */
static int surface_check_biomes(SsaEnv *env, Range r, const BiomeFilter *bf, int64_t rmax_sq,
                                int32_t at_x, int32_t at_z)
{
    volatile int *stop = env->stop_flag;
    void (*need)(void *, int); void *nctx;
    const BiomeNoise *bn = env_bn(env, &need, &nctx);
    uint64_t sha = (bn == &env->g.bn) ? env->g.sha : (r.scale == 1 ? getVoronoiSHA(env->seed) : 0);
    const uint64_t breq = bf->biomeToFind, mreq = bf->biomeToFindM;
    const uint64_t bexc = bf->biomeToExcl, mexc = bf->biomeToExclM;
    const uint64_t bany = bf->biomeToPick, many = bf->biomeToPickM;
    const int has_exc = (bexc | mexc) != 0;
    uint64_t b = 0, m = 0;
#define SCB_NEG()  (((b & bexc) | (m & mexc)) != 0)
#define SCB_OK()   ((b & breq) == breq && (m & mreq) == mreq && \
                    ((bany | many) == 0 || (b & bany) || (m & many)))
    if (!has_exc && SCB_OK())
        return 1;
    int top = 1;
    while (top < 16 && top * 2 <= (r.sx > r.sz ? r.sx : r.sz)) top *= 2;
    int polls = 0;
    for (int st = top; st >= 1; st >>= 1) {
        for (int j = 0; j < r.sz; j += st) {
            if (stop && (++polls & 63) == 0 && *stop) return 0;
            for (int i = 0; i < r.sx; i += st) {
                if (st < top && (i % (2*st)) == 0 && (j % (2*st)) == 0)
                    continue;                       /* seen at a coarser step */
                if (rmax_sq && !cell_in_disk((int64_t)r.x + i, (int64_t)r.z + j, r.scale,
                                             at_x, at_z, rmax_sq))
                    continue;
                int x = r.x + i, z = r.z + j;
                int y = surf_cell_y(bn, need, nctx, r.scale, x, z);
                int id = ssa_biome_at_bn(bn, sha, NULL, 0, r.scale, x, y, z, 0, need, nctx);
                if (id < 0) continue;
                if (id < 128) b |= 1ULL << id; else m |= 1ULL << (id - 128);
                if (SCB_NEG()) return 0;
                if (!has_exc && SCB_OK()) return 1;
            }
        }
    }
    return SCB_OK() ? 1 : 0;
#undef SCB_NEG
#undef SCB_OK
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
        if (!has_exc && checkForBiomes(g, layer_cache(g, r, dim), r, dim, seed, bf, (volatile char*)stop) <= 0)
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
                if (inside && checkForBiomes(g, layer_cache(g, q, dim), q, dim, seed, bf, (volatile char*)stop) > 0)
                    return 1;
            }
        }
        int *lc = layer_cache(g, r, dim);
        int *ids = lc ? lc : allocCache(g, r);
        if (!ids) return 0;
        if (genBiomes(g, ids, r)) { if (!lc) free(ids); return 0; }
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
        if (!lc) free(ids);
        if (stop && *stop) return 0;
        if (ret != -2) return ret;
        return DCB_OK() ? 1 : 0;
    }
#ifdef CB_ON
    const int end_ = dim == DIM_END && g->mc >= MC_1_9 && (r.scale == 4 || r.scale == 16);
    if ((end_ || (dim == DIM_NETHER && g->mc >= MC_1_16_1 && r.scale >= 4)) && r.sx * r.sz >= 8) {     /* (23/12) by tiles, spread over the area */
        for (int e = 0; e < 5; e++) {                /* a few cells first: they often settle it */
            static const double fx[5] = {0.5, 0.2, 0.8, 0.2, 0.8}, fz[5] = {0.5, 0.2, 0.8, 0.8, 0.2};
            const int X = r.x + (int)(fx[e] * r.sx), Z = r.z + (int)(fz[e] * r.sz);
            if (!cell_in_disk(X, Z, r.scale, at_x, at_z, rmax_sq)) continue;
            if (end_ && e == 2) break;              /* (an End cell costs a third of a tile) */
            const int id = end_ ? getBiomeAt(g, r.scale, X, r.y, Z)
                                : getNetherBiome(&g->nn, X * (r.scale / 4), 0, Z * (r.scale / 4), NULL);
            if (id < 0) continue;
            if (id < 128) b |= 1ULL << id; else m |= 1ULL << (id - 128);
            if (DCB_NEG()) return 0;
            if (!has_exc && DCB_OK()) return 1;
        }
        const int tx = (r.sx + 7) / 8, tz = (r.sz + 7) / 8;
        const int64_t nt = (int64_t)tx * tz;
        int64_t step = (int64_t)(nt * 0.618034) | 1, ga = nt, gb = step, at = 0;
        while (gb) { int64_t c = ga % gb; ga = gb; gb = c; }
        if (ga != 1) step = 1;
        for (int64_t t = 0; t < nt; t++, at = (at + step) % nt) {
            if (stop && *stop) return 0;
            int part[256]; uint64_t pb = 0, pm = 0;  /* (genBiomes: 64 and its own room) */
            const int ox = 8 * (int)(at % tx), oz = 8 * (int)(at / tx);
            Range q = r;
            q.x = r.x + ox; q.z = r.z + oz; q.sy = 1;
            q.sx = r.sx - ox < 8 ? r.sx - ox : 8; q.sz = r.sz - oz < 8 ? r.sz - oz : 8;
            uint64_t in = 0;
            for (int i = 0; i < q.sx * q.sz; i++)
                if (cell_in_disk((int64_t)q.x + i % q.sx, (int64_t)q.z + i / q.sx, r.scale, at_x, at_z, rmax_sq))
                    in |= 1ULL << i;
            if (!in) continue;
            if (end_) { if (genBiomes(g, part, q)) continue; }
            else cb_nether_grid(&g->nn, part, q);
            for (uint64_t w = in; w; w &= w - 1) {
                const int id = part[__builtin_ctzll(w)];
                if (id < 128) pb |= 1ULL << id; else pm |= 1ULL << (id - 128);
            }
            b |= pb; m |= pm;
            if (DCB_NEG()) return 0;
            if (!has_exc && DCB_OK()) return 1;
        }
        return (!DCB_NEG() && DCB_OK()) ? 1 : 0;
    }
#endif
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
    const BiomePrune *bp; uint32_t alive; const struct CbPlan *plan;
    const BiomeNoise *bn; uint64_t sha;            /* (bio) fast: the noise (env_bn) */
    void (*need)(void *, int); void *nctx;
    int mode;                                      /* (bio) CondCache.ms_mode */
    int surface;                                   /* (q504) at the cell's approximate surface */
    SsaEnv *env;                                   /* (23/12) monte_pre (NULL: sample by sample) */
    int known;                                     /* (23/12) this sample's answer, already known (else -1) */
} MonteData;

/* a sample of an included biome: counted (and its position kept) */
static inline int monte_count(MonteData *d, int scale, int x, int z) {
    d->xsum += (int64_t)x * scale;
    d->zsum += (int64_t)z * scale;
    if (d->out && *d->nout < d->cap) {
        d->out[*d->nout].x = x * scale; d->out[*d->nout].z = z * scale; (*d->nout)++;
    }
    d->n++;
    return 1;
}

/* does this biome count (included, not excluded)? */
static inline int monte_wanted(const MonteData *d, int id) {
    for (int i = 0; i < d->n_excl; i++) if (d->excl[i] == id) return 0;
    for (int i = 0; i < d->n_incl; i++) if (d->incl[i] == id) return 1;
    return 0;
}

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
    if (d->known >= 0)
        return d->known ? monte_count(d, scale, x, z) : 0;
    if (d->fast && d->mode == 3)
        return monte_count(d, scale, x, z);   /* (bio) every biome there can be is included */
    if (d->fast) {
        if (d->surface)
            y = surf_cell_y(d->bn, d->need, d->nctx, scale, x, z);
        id = ssa_biome_at_bn(d->bn, d->sha, d->bp, d->alive, scale, x, y, z, SAMPLE_SSA_SCATTERED,
                             d->need, d->nctx);
        if (id == -2)                         /* (bio) mode 2: none of the others, an included one */
            return d->mode == 2 ? monte_count(d, scale, x, z) : 0;
    } else {
        id = ssaBiomeAtOld(g, scale, x, y, z);   /* (vil) getBiomeAt, ≤ 1.17 faster */
    }
    return monte_wanted(d, id) ? monte_count(d, scale, x, z) : 0;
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
    const ClimExtras *xe;           /* (18/12) extra climates (nullable) */
    SsaEnv *env; int nmax; uint32_t omask;      /* (23/12) monte_noise_pre (NULL: sample by sample) */
    int known;                      /* (23/12) this sample's answer, already known (else -1) */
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
    int ok;
    if (d->known >= 0) ok = d->known;
    else {
    double v = sampleDoublePerlinScattered(d->dp, x, 0, z) * 10000.0;
    ok = (v > d->vmin && v < d->vmax);
    if (d->invert) ok = !ok;
    }
    if (d->known < 0 && ok && d->xe && d->xe->n && !clim_extras_ok(d->xe, x, z))
        ok = 0;                         /* (18/12) an extra climate out of its range */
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
/* (23/12) monteCarloBiomes with its samples taken by groups: the same draws in the same order, the same
 * decisions after each one. pre(data, scale, x, y, z, n, known) answers together the samples it can
 * (known[i] = 0 / 1; -1: eval does it, only if the test gets that far). */
double inverf(double x);
void wilson(double n, double p, double z, double *lo, double *hi);
/* The decision after m samples, x of them good: the same comparisons as monteCarloBiomes, kept by (coverage,
 * confidence, number of cells): for each m, 0 … rej[m] good ones say no and acc[m] … m say yes (every x was
 * tried when the row was made; a row that is not made that way is marked: compared as before). */
#define MD_ROWS 512
typedef struct {
    double cov, conf; size_t n; int used, rows;
    double z, wlo, whi;
    int16_t rej[MD_ROWS + 1], acc[MD_ROWS + 1];
    int first;                                  /* samples before the first possible « no » (all bad), ≤ 64 */
} MonteDec;
static inline int md_code(const MonteDec *D, double m, double x)        /* 0 / 1: decided; -1: go on */
{
    double per_m = 1.0 / m, lo, hi;
    wilson(m, x * per_m, D->z, &lo, &hi);
    if (lo - per_m > D->cov) return 1;
    if (hi + per_m < D->cov) return 0;
    if (hi - lo < D->whi - D->wlo) return x * per_m > D->cov;
    return -1;
}
static void md_row(MonteDec *D)
{
    const int m = ++D->rows;
    int a = -1, b = m + 1, ok = 1;
    for (int x = 0; x <= m; x++) {
        const int c = md_code(D, m, x);
        if (c == 0) { if (a != x - 1 || b <= m) ok = 0; a = x; }
        else if (c == 1) { if (b > m) b = x; }
        else if (b <= m) ok = 0;
    }
    D->rej[m] = ok ? (int16_t)a : -2; D->acc[m] = (int16_t)b;
}
static MonteDec *md_get(double cov, double conf, size_t n)
{
    static __thread MonteDec *T; static __thread int next;
    if (!T && !(T = (MonteDec *)calloc(8, sizeof(MonteDec)))) return NULL;
    for (int i = 0; i < 8; i++)
        if (T[i].used && T[i].cov == cov && T[i].conf == conf && T[i].n == n) return &T[i];
    MonteDec *D = &T[next];
    next = (next + 1) & 7;
    D->cov = cov; D->conf = conf; D->n = n; D->used = 1; D->rows = 0;
    D->z = sqrt(2.0) * inverf(conf);
    wilson(D->z * sqrt(n), cov, D->z, &D->wlo, &D->whi);
    for (D->first = 1; D->first < 64 && md_code(D, D->first, 0) < 0; D->first++) {}
    return D;
}
static int ssa_monte(Generator *g, Range r, uint64_t *rng, double coverage, double confidence,
                     int (*eval)(Generator *g, int scale, int x, int y, int z, void *), void *data, int *known,
                     void (*pre)(void *data, int scale, const int *x, int y, const int *z, int n, int8_t *known))
{
    if (r.sy == 0) r.sy = 1;
    if (!pre || r.sy != 1)
        return monteCarloBiomes(g, r, rng, coverage, confidence, eval, data);
    struct cell { int x, z; } *buf = NULL;
    const size_t n = (size_t)r.sx * r.sz;
    MonteDec *D = md_get(coverage, confidence, n);
    if (!D) return monteCarloBiomes(g, r, rng, coverage, confidence, eval, data);
    const double wn = D->z * sqrt(n);
    if (n < 4 * wn && n < INT_MAX) {
        buf = (struct cell *)malloc(n * sizeof(*buf));
        if (!buf) return monteCarloBiomes(g, r, rng, coverage, confidence, eval, data);
        size_t k = 0;
        for (int j = 0; j < r.sz; j++) for (int i = 0; i < r.sx; i++, k++) { buf[k].x = i; buf[k].z = j; }
    }
    int X[64], Z[64]; int8_t kn[64];
    int have = 0, at = 0, group = (D->first + 7) & ~7;
    size_t i = 0, drawn = 0;
    int m = 0, x = 0;
    int ret = 1;
    for (i = 0; i < n; i++) {
        if (at == have) {
            for (have = 0; have < group && drawn < n; have++, drawn++) {
                struct cell t;
                if (buf) {
                    int j = (int)(n - drawn), k = nextInt(rng, j);
                    t = buf[k];
                    if (k != j - 1) { buf[k] = buf[j - 1]; buf[j - 1] = t; }
                } else {
                    t.x = nextInt(rng, r.sx); (void)nextInt(rng, r.sy); t.z = nextInt(rng, r.sz);
                }
                X[have] = r.x + t.x; Z[have] = r.z + t.z;
            }
            pre(data, r.scale, X, r.y, Z, have, kn);
            at = 0; group = drawn < 16 ? 8 : drawn < 48 ? 16 : 32;
        }
        *known = kn[at];
        int status = eval(g, r.scale, X[at], r.y, Z[at], data);
        at++;
        if (status == -1) continue;
        if (status == 1) x++;
        else if (status != 0) { ret = 0; break; }
        m++;
        if (m <= MD_ROWS) {
            while (D->rows < m) md_row(D);
            if (D->rej[m] != -2) {
                if (x <= D->rej[m]) { ret = 0; break; }
                if (x >= D->acc[m]) { ret = 1; break; }
                continue;
            }
        }
        const int c = md_code(D, m, x);
        if (c >= 0) { ret = c; break; }
    }
    if (i == n && ret == 1) ret = m > 0 && (double)x / m >= coverage - 1e-9;     /* (23/12) no cell in the circle: no */
    free(buf);
    *known = -1;
    return ret;
}

/* the biome of the samples: where none of the biomes that count can be (cb_biome), known at once */
static void monte_pre(void *data, int scale, const int *x, int y, const int *z, int n, int8_t *known)
{
    memset(known, -1, n);
#ifdef CB_ON
    MonteData *d = (MonteData *)data;
    if (!d->env || !d->fast || !d->bp || d->mode == 3 || scale == 1 || d->bn->nptype != -1) return;
    double X[CB_N], Z[CB_N], PX[CB_N], PZ[CB_N];
    uint64_t keep = 0;
    for (int i = 0; i < n; i++) {
        X[i] = x[i]; Z[i] = z[i];
        if (d->rmax_sq) {
            int64_t dx = (int64_t)(x[i] * scale - d->at_x), dz = (int64_t)(z[i] * scale - d->at_z);
            if (dx*dx + dz*dz >= d->rmax_sq) continue;
        }
        keep |= 1ULL << i;
    }
    const uint64_t in = keep;
    if (!keep) return;
    if (scale == 4) {
        if (d->need) d->need(d->nctx, NP_SHIFT);
        cb_shift(&d->bn->climate[NP_SHIFT], X, Z, n, PX, PZ);
    } else {
        const int s = scale / 4, mid = s / 2;
        for (int i = 0; i < n; i++) { PX[i] = x[i] * s + mid; PZ[i] = z[i] * s + mid; }
    }
    int64_t work = 0;
    int16_t ids[CB_N];
    keep = cb_biome(d->env, d->need ? NULL : d->bn, d->bp, d->plan, d->alive, PX, PZ, n, keep, &work, d->bn, y, scale > 4, ids);
    for (uint64_t b = in & ~keep; b; b &= b - 1) known[__builtin_ctzll(b)] = d->mode == 2;
    for (uint64_t b = keep; b; b &= b - 1) {
        const int i = __builtin_ctzll(b);
        if (ids[i] >= 0) known[i] = (int8_t)monte_wanted(d, ids[i]);
    }
#endif
}

/* the climate of the samples (cb_range) */
static void monte_noise_pre(void *data, int scale, const int *x, int y, const int *z, int n, int8_t *known)
{
    (void)y;
    memset(known, -1, n);
#ifdef CB_ON
    MonteNoiseData *d = (MonteNoiseData *)data;
    if (!d->env) return;
    double X[CB_N], Z[CB_N];
    uint64_t act = 0, in, und; int64_t work = 0;
    for (int i = 0; i < n; i++) {
        X[i] = x[i]; Z[i] = z[i];
        if (d->rmax_sq) {
            int64_t dx = (int64_t)(x[i] * scale - d->at_x), dz = (int64_t)(z[i] * scale - d->at_z);
            if (dx*dx + dz*dz >= d->rmax_sq) continue;
        }
        act |= 1ULL << i;
    }
    CbSpec s = { d->para, d->nmax, d->omask, d->vmin, d->vmax, NULL, 0, {0}, {0} };
    und = cb_range(d->env, &s, X, Z, n, act, &in, &work, NULL, NULL);
    uint64_t ok = d->invert ? act & ~(in | und) : in, no = d->invert ? in : act & ~(in | und);
    for (int k = 0; d->xe && k < d->xe->n && ok; k++) {
        CbSpec e = { d->xe->para[k], d->xe->nmax, 0, d->xe->lo[k], d->xe->hi[k], NULL, 0, {0}, {0} };
        und = cb_range(d->env, &e, X, Z, n, ok, &in, &work, NULL, NULL);
        const uint64_t out = ok & ~(in | und);
        no |= d->xe->inv[k] ? in : out;
        ok = d->xe->inv[k] ? out : in;
    }
    for (uint64_t b = ok; b; b &= b - 1) known[__builtin_ctzll(b)] = 1;
    for (uint64_t b = no; b; b &= b - 1) known[__builtin_ctzll(b)] = 0;
#endif
}
typedef struct {
    int rx,rz,rx1,rz1,rx2,rz2,dx,dz,i,dl;
    int step;
    int32_t ax,az,ax2,az2;
    int64_t rmax_sq;
    int32_t at_x,at_z;
    int32_t ox,oz;          /* (q446) grid origin: 0,0 (world grid) or the reference */
    int lrx,lrz;            /* (23/12) the grid cell of the position last returned */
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
        s->lrx=s->rx; s->lrz=s->rz;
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
        int n = ssaEndCityPieces(pieces, env->g.mc, env->seed, bx >> 4, bz >> 4);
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
/* (17/12) 1.18+ overworld structures: their biome is checked at one point (finders.c,
 * isViableStructurePos / viableBiomeAt). A NECESSARY test first, with only the climate
 * noises it needs, built lazily for the seed (shift, then the parameters in the order of
 * the structure's BiomePrune, most selective first): the same arithmetic as
 * sampleBiomeNoisePruned, without the depth. When no accepted biome can be at that point
 * the instance cannot be viable and the seed's full biome setup (applySeed, ~20 µs) is not
 * needed for it. Same results (checked on random points, every version, large biomes). */
static volatile int g_struct_clim = 1;
EXPORT void ssa_set_struct_clim(int on) { g_struct_clim = on != 0; }
typedef struct {
    uint64_t seed; int large, ok, have;     /* have: bit k = noise k built (4 = shift) */
    ClimLazy cl[6]; DoublePerlinNoise dp[6];
    PerlinNoise shift_oct[8];
} StructPre;
static __thread StructPre t_spre;             /* per thread (zeroed) */

static const DoublePerlinNoise *spre_noise(const SsaEnv *env, StructPre *m, int k)
{
    if (!((m->have >> k) & 1)) {
        if (k == NP_SHIFT) {     /* as init_climate_seed (biomenoise.c): ClimLazy has no shift */
            Xoroshiro pxr; static const double amp[] = {1, 1, 1, 0};
            xSetSeed(&pxr, env->seed);
            uint64_t xlo = xNextLong(&pxr), xhi = xNextLong(&pxr);
            pxr.lo = xlo ^ 0x080518cf6af25384ULL; pxr.hi = xhi ^ 0x3f3dfb40a54febd5ULL;
            xDoublePerlinInit(&m->dp[k], &pxr, m->shift_oct, amp, -3, 4, -1);
        } else {
            climLazyGet(&m->cl[k], &m->dp[k], env->seed, env->large, k, -1);
        }
        m->have |= 1 << k;
    }
    return &m->dp[k];
}

static inline StructPre *spre_state(const SsaEnv *env)
{
    StructPre *m = &t_spre;
    if (!m->ok || m->seed != env->seed || m->large != env->large) {
        m->seed = env->seed; m->large = env->large; m->ok = 1; m->have = 0;
    }
    return m;
}

/* (23/12) Perlin(x, 0, z) and how much it can change within `rad` lattice units along each axis (its slopes, + the
 * curvature: |Pxx| + 2|Pxz| + |Pzz| ≤ 28.125 whatever the gradients) */
static double perlin_slope(const PerlinNoise *p, double x, double z, double rad, double *w)
{
    static const double gx[16] = {1,-1,1,-1,1,-1,1,-1,0,0,0,0,1,0,-1,0};
    static const double gy[16] = {1,1,-1,-1,0,0,0,0,1,-1,1,-1,1,-1,1,-1};
    static const double gz[16] = {0,0,0,0,1,1,-1,-1,1,1,-1,-1,0,1,0,-1};
    x += p->a; z += p->c;
    const double ix = floor(x), iz = floor(z), y = p->d2, t2 = p->t2;
    x -= ix; z -= iz;
    const uint8_t *d = p->d, h1 = (uint8_t)(int)ix, h2 = p->h2, h3 = (uint8_t)(int)iz;
    const double tx = x*x*x * (x * (x*6-15) + 10), tz = z*z*z * (z * (z*6-15) + 10);
    const double dx = 30*x*x * (1-x)*(1-x), dz = 30*z*z * (1-z)*(1-z);
    double v[2], u[2], e[2];
    for (int k = 0; k < 2; k++) {
        double l[2], a[2], b[2];
        for (int i = 0; i < 2; i++) {
            const uint8_t q = d[(uint8_t)(h1 + i)] + h2;
            const int g0 = d[(uint8_t)(d[q] + h3 + k)] & 15, g1 = d[(uint8_t)(d[(uint8_t)(q + 1)] + h3 + k)] & 15;
            a[i] = gx[g0] + t2 * (gx[g1] - gx[g0]);
            b[i] = gz[g0] + t2 * (gz[g1] - gz[g0]);
            l[i] = a[i] * (x - i) + b[i] * (z - k) + (1 - t2) * gy[g0] * y + t2 * gy[g1] * (y - 1);
        }
        v[k] = l[0] + tx * (l[1] - l[0]);
        u[k] = dx * (l[1] - l[0]) + a[0] + tx * (a[1] - a[0]);
        e[k] = b[0] + tx * (b[1] - b[0]);
    }
    *w = rad * (fabs(u[0] + tz * (u[1] - u[0])) + fabs(dz * (v[1] - v[0]) + e[0] + tz * (e[1] - e[0]))) + 14.3 * rad * rad;
    return v[0] + tz * (v[1] - v[0]);
}

/* (23/12) can one of bp's biomes be at the 1:4 cell (x, z), whatever its local shift (9.7 units at most)? Only
 * asked to the temperature or the humidity, when one of them comes first for these biomes: 4 octaves instead of
 * the 6 of the shift and those 4 (which stay built for what follows). */
static int spre_near(SsaEnv *env, const BiomePrune *bp, int x, int z)
{
    const int k = bp->order[0];
    if (k != NP_TEMPERATURE && k != NP_HUMIDITY) return 1;
    DoublePerlinNoise v;
    if (!climLazyGet(&env->clazy[k], &v, env->seed, env->large, k, -1)) return 1;
    const double f = 337.0 / 331.0;
    double s = 0, w = 0;
    for (int q = 0; q < 2; q++) {
        const OctaveNoise *o = q ? &v.octB : &v.octA;
        for (int i = 0; i < o->octcnt; i++) {
            const PerlinNoise *p = o->octaves + i;
            const double lf = q ? p->lacunarity * f : p->lacunarity;
            double e;
            s += p->amplitude * perlin_slope(p, x * lf, z * lf, SHIFT_MAX * lf, &e);
            w += p->amplitude * e;
        }
    }
    s *= v.amplitude * 10000; w = w * v.amplitude * 10000 + 2;
    for (int i = 0; i < bp->n; i++) {
        const int *h = bp->b[i]->hull;
        if (s + w >= h[2*k] && s - w <= h[2*k+1]) return 1;
    }
    return 0;
}

/* can one of bp's biomes be at the 1:4 cell (x, z)? (sampleBiomeNoisePruned, no depth) */
static int spre_point(SsaEnv *env, StructPre *m, const BiomePrune *bp, int x, int z)
{
    if (!m) return spre_near(env, bp, x, z);
    const DoublePerlinNoise *sh = spre_noise(env, m, NP_SHIFT);
    double px = x, pz = z;
    px += sampleDoublePerlin(sh, x, 0, z) * 4.0;
    pz += sampleDoublePerlin(sh, z, x, 0) * 4.0;
    uint32_t alive = bp->n >= 32 ? 0xffffffffu : ((1u << bp->n) - 1);
    int64_t v[6] = {0};
    int th = 0;
    for (int q = 0; q < 5; q++) {
        int k = bp->order[q];
        if (k == NP_CONTINENTALNESS || k == NP_EROSION)
            continue;          /* 9 / 4 octaves: as dear as the full setup — the full check decides */
        float f = sampleDoublePerlin(spre_noise(env, m, k), px, 0, pz);
        v[k] = (int64_t)(10000.0F*f);
        for (uint32_t a = alive; a; a &= a - 1) {
            int i = __builtin_ctz(a);
            const int *h = bp->b[i]->hull;
            if (v[k] < h[2*k] || v[k] > h[2*k+1]) alive &= ~(1u << i);
        }
        if (!alive) return 0;
        th |= (k == 0) + 2*(k == 1);
        if (th == 3) {                       /* T and H known: a T×H rectangle must hold them */
            th = 4;
            for (uint32_t a = alive; a; a &= a - 1) {
                int i = __builtin_ctz(a), j;
                const BiomeLeafInfo *bi = bp->b[i];
                for (j = 0; j < bi->nth; j++) {
                    const int *r = bi->th[j];
                    if (v[0] >= r[0] && v[0] <= r[1] && v[1] >= r[2] && v[1] <= r[3]) break;
                }
                if (j == bi->nth) alive &= ~(1u << i);
            }
            if (!alive) return 0;
        }
    }
    return 1;
}

/* Share of the points where the pre-test lets a structure through (measured on random
 * points, 1.18 / 1.21 / 26.3, large biomes too); >= 0.9: not worth it. */
static double spre_rate(int stype)
{
    /* with the cheap noises only (T, H, W): swamp hut 0.6-0.9, village 0.83, monument 0.93,
     * treasure 0.72, outpost / ocean ruin / shipwreck 1 → measured slower, left out */
    switch (stype) {
    case Mansion: return 0.04;   case Desert_Pyramid: return 0.07;   case Jungle_Pyramid: return 0.08;
    case Trail_Ruins: return 0.28;   case Igloo: return 0.32;
    default: return 1.0;
    }
}

/* Worth it for n instances in the area? The seed's full biome setup (A) is avoided when
 * none passes, at the price of the pre-test's noises (I) and one pre-test per instance (c)
 * — the full check's own per-instance cost is about the same. Units ~ µs (measured). */
static int spre_worth_p(double p, int n)
{
    const double A = 20.0, I = 5.0, c = 1.5;
    if (p >= 0.9 || n <= 0) return 0;
    return A * pow(1.0 - p, n) - I - c * n > 1.0;
}
static int spre_worth(int stype, int n) { return spre_worth_p(spre_rate(stype), n); }
#define SPRE_RATE_ABANDONED 0.22       /* abandoned villages, after the 48-bit draw (measured) */

/* (17/12) 1.18+ abandoned village at block (bx, bz): the 48-bit draw (getVariant) says
 * which village types would be abandoned; the village is of a type only where the biome
 * at that type's own check point is that type (finders.c) — so one of those biomes must be
 * possible there. 0: it cannot be an abandoned village. */
static int village_abandoned_climate_ok(SsaEnv *env, int bx, int bz)
{
    static const int vv[] = { plains, desert, savanna, taiga, snowy_tundra };
    int mc = env->mc;
    if (mc < MC_1_18) return 1;
    StructPre *m = spre_state(env);
    int64_t cx = bx >> 4, cz = bz >> 4;
    for (int i = 0; i < 5; i++) {
        StructureVariant sv;
        getVariant(&sv, Village, mc, env->seed, bx, bz, vv[i]);
        if (!sv.abandoned) continue;
        const BiomePrune *bp = getViableBiomePrune(mc, Village, i + 1);
        if (!bp) return 1;
        int x = (int)((cx * 32 + 2 * sv.x + sv.sx - 1) / 2 >> 2);
        int z = (int)((cz * 32 + 2 * sv.z + sv.sz - 1) / 2 >> 2);
        if (spre_point(env, m, bp, x, z)) return 1;
    }
    return 0;
}

/* 0: the structure at block (bx, bz) cannot be viable (its biome is impossible); 1: maybe */
static int struct_climate_ok(SsaEnv *env, int stype, int bx, int bz, int near_only)
{
    int mc = env->mc;
    if (mc < MC_1_18) return 1;
    StructPre *m = near_only ? NULL : spre_state(env);      /* (23/12) spre_near */
    int64_t cx = bx >> 4, cz = bz >> 4;
    const BiomePrune *bp;
    switch (stype) {
    case Mansion:
        if (!(bp = getViableBiomePrune(mc, Mansion, 0))) return 1;
        return spre_point(env, m, bp, (int)((cx * 16 + 7) >> 2), (int)((cz * 16 + 7) >> 2));
    case Desert_Pyramid: case Jungle_Pyramid: case Swamp_Hut: case Igloo:
    case Ocean_Ruin: case Shipwreck: case Treasure: case Trail_Ruins:
        if (!(bp = getViableBiomePrune(mc, stype, 0))) return 1;
        return spre_point(env, m, bp, (int)(cx * 4 + 2), (int)(cz * 4 + 2));
    case Monument:                           /* the deep-ocean centre (first of its checks) */
        if (!(bp = getViableBiomePrune(mc, Monument, 6))) return 1;
        return spre_point(env, m, bp, (int)((cx * 16 + 8) >> 2), (int)((cz * 16 + 8) >> 2));
    case Outpost: {
        if (!(bp = getViableBiomePrune(mc, Outpost, 0))) return 1;
        uint64_t rng = chunkGenerateRnd(env->seed, (int)cx, (int)cz);
        int sx, sz;
        switch (nextInt(&rng, 4)) {
            case 0: sx = +15; sz = +15; break;
            case 1: sx = -15; sz = +15; break;
            case 2: sx = -15; sz = -15; break;
            default: sx = +15; sz = -15; break;
        }
        return spre_point(env, m, bp, (int)((cx * 32 + sx) / 2 >> 2), (int)((cz * 32 + sz) / 2 >> 2));
    }
    case Village: {                          /* one of the 5 village types must be possible */
        static const int vv[] = { plains, desert, savanna, taiga, snowy_tundra };
        for (int i = 0; i < 5; i++) {
            if (!(bp = getViableBiomePrune(mc, Village, i + 1))) return 1;
            StructureVariant sv;
            getVariant(&sv, Village, mc, env->seed, bx, bz, vv[i]);
            int x = (int)((cx * 32 + 2 * sv.x + sv.sx - 1) / 2 >> 2);
            int z = (int)((cz * 32 + 2 * sv.z + sv.sz - 1) / 2 >> 2);
            if (spre_point(env, m, bp, x, z)) return 1;
        }
        return 0;
    }
    default:
        return 1;
    }
}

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
    Generator *g = NULL;                 /* (17/12) the seed's biomes: set up only when needed */
    int hits = 0;
    /* (23/12) 1.18+: the types whose place only depends on the biome of one cell are tested with the
     * noises built on demand — most are refused by the first climates — instead of the whole
     * biome noise of the seed (46 octaves) */
    Generator *lz = NULL;
    int nearby = g_struct_clim != 0;
    if (dim == DIM_OVERWORLD && env->mc >= MC_1_18 && env->current_dim != DIM_OVERWORLD
        && (stype == Village || stype == Outpost || stype == Shipwreck || stype == Ocean_Ruin || stype == Treasure
            || stype == Igloo || stype == Swamp_Hut || stype == Trail_Ruins || stype == Abandoned_Camp
            || stype == Desert_Pyramid || stype == Jungle_Pyramid || stype == Mansion))
        lz = env_lazy_gen(env);
    /* (17/12) the climate pre-test, when it pays: the seed's biomes not set up yet and few
     * instances in the area (with many, one of them nearly always passes it) */
    int pre = 0;
    if (!lz && g_struct_clim && dim == DIM_OVERWORLD && env->mc >= MC_1_18
        && env->current_dim != DIM_OVERWORLD && spre_rate(stype) < 0.9
        && (int64_t)(rx2 - rx1 + 1) * (rz2 - rz1 + 1) <= 64) {     /* else: many instances */
        int nmax = 0;                        /* the most instances it still pays for */
        while (nmax < 24 && spre_worth(stype, nmax + 1)) nmax++;
        int n = 0;
        for (int32_t rz = rz1; rz <= rz2 && n <= nmax; rz++)
            for (int32_t rx = rx1; rx <= rx2 && n <= nmax; rx++) {
                Pos p;
                if (!getStructurePos(stype, env->mc, env->seed, rx, rz, &p)) continue;
                if (rmax_sq) {
                    int64_t dx = p.x - at_x, dz = p.z - at_z;
                    if (dx*dx + dz*dz >= rmax_sq) continue;
                } else if (!(p.x >= x1 && p.x <= x2 && p.z >= z1 && p.z <= z2)) continue;
                n++;
            }
        pre = n > 0 && n <= nmax;
    }
    /* (17/12) abandoned villages: the same, counting the instances whose draw may be one */
    int pre_ab = 0;
    if (stype == Village && c->variant_filter == VARIANT_ABANDONED && g_struct_clim
        && dim == DIM_OVERWORLD && env->mc >= MC_1_18 && env->current_dim != DIM_OVERWORLD
        && (int64_t)(rx2 - rx1 + 1) * (rz2 - rz1 + 1) <= 64) {
        int nmax = 0;
        while (nmax < 24 && spre_worth_p(SPRE_RATE_ABANDONED, nmax + 1)) nmax++;
        int n = 0;
        for (int32_t rz = rz1; rz <= rz2 && n <= nmax; rz++)
            for (int32_t rx = rx1; rx <= rx2 && n <= nmax; rx++) {
                Pos p;
                if (!getStructurePos(stype, env->mc, env->seed, rx, rz, &p)) continue;
                if (rmax_sq) {
                    int64_t dx = p.x - at_x, dz = p.z - at_z;
                    if (dx*dx + dz*dz >= rmax_sq) continue;
                } else if (!(p.x >= x1 && p.x <= x2 && p.z >= z1 && p.z <= z2)) continue;
                if (village_maybe_abandoned(env->mc, env->seed, p.x, p.z)) n++;
            }
        pre_ab = n > 0 && n <= nmax;
    }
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
            if (stype == Village && c->variant_filter == VARIANT_ABANDONED) {
                if (!village_maybe_abandoned(env->mc, env->seed, p.x, p.z))
                    continue;                      /* cheap, before the biome */
                if (pre_ab && !g && !village_abandoned_climate_ok(env, p.x, p.z))
                    continue;                      /* (17/12) none of its abandoned types can be there */
            }
            if (pre && !g && !struct_climate_ok(env, stype, p.x, p.z, 0))
                continue;                          /* (17/12) its biome is impossible there */
            int biome_id = 0;
            if (lz && !g) {
                if (nearby && !struct_climate_ok(env, stype, p.x, p.z, 1)) continue;
                nearby = 0;                                /* (the shift is built now) */
                biome_id = isViableStructurePos(stype, lz, p.x, p.z, 0);
                if (!biome_id) continue;
                if (stype == Desert_Pyramid || stype == Jungle_Pyramid || stype == Mansion
                    || c->variant_filter == VARIANT_START)
                    g = env_dim_gen(env, dim);             /* (their ground, their variant: the whole noise) */
            }
            if (!g && !lz) g = env_dim_gen(env, dim);
            if (stype == Desert_Well) {            /* (30/10) where the game tests */
                if (!well_exists(env->mc, env->seed, g, p.x, p.z, NULL)) continue;
                if (hits < maxn) out[hits] = p;
                if (xs) { *xs += p.x; *zs += p.z; }
                hits++;
                if (stop_at > 0 && hits >= stop_at) goto done;
                continue;
            }
            if (!biome_id) biome_id = isViableStructurePos(stype, g, p.x, p.z, 0);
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
            if (g && env->mc >= MC_1_18 && dim == DIM_OVERWORLD &&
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
 *           cut by the area border (its real size would be unknown) — unless
 *           « Count only inside the area » (climate_mode & 16, 18/12): then the
 *           part inside the area is the region
 *   push  : the centroid of the region (centre block of the mean cell) — the
 *           children are tested there. Without children (c->min_count == 0)
 *           and without a maximum, the fill stops as soon as `need` cells are
 *           reached and the start cell is pushed (same pass/fail, much faster).
 * Memory: a bitmap and a queue allocated for this call only (thread-safe, no
 * shared state); Stop is checked every 4 096 cells.
 * ═══════════════════════════════════════════════════════════════════════════ */
#define CA_DEFAULT_HALF 128              /* cells each side when the area is 0 */
#define CA_MAX_CELLS    (1 << 24)        /* exploration window cap (4096 × 4096; 18/12: was 1024 × 1024 —
                                          * regions up to 10 M cells, ShowMe7) */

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
    ClimExtras xe; clim_extras_init(env, c, &xe);       /* (18/12) the extra climates */
#define CA_SAMPLE_OK(i, j) ({ double _x = (double)(((i) * s + s / 2) >> 2), \
        _z = (double)(((j) * s + s / 2) >> 2); \
        double _v = sampleDoublePerlinScattered(dp, _x, 0, _z) * 10000.0; \
        int _in = (_v >= vmin && _v <= vmax); _in = inv ? !(_v > vmin && _v < vmax) : _in; \
        (_in && (xe.n == 0 || clim_extras_ok(&xe, _x, _z))); })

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
        /* (18/12, ShowMe7) climate_mode & 16 « Count only inside the area »: a region
         * cut by the border passes, measured inside the area */
        ok = count >= need && (!maxc || (count <= maxc && (!border || (c->climate_mode & 16))));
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

/* ── (q532) Difference: a value here minus the same value at the reference ──────────────────
 * climate_para -1: the approximate surface height (Approx Y), else a climate (× 10000, every octave);
 * climate_mode 0: the mean of the area, 1 its lowest, 2 its highest value. The area is sampled on
 * n × n even places (n odd, one per 16 blocks, at most 9): the same area around both places. */
static int diff_grid(const SsaCond *c)
{
    int64_t w = c->rmax > 0 ? 2 * (int64_t)(c->rmax - 1) : (int64_t)c->x2 - c->x1;
    int64_t h = c->rmax > 0 ? w : (int64_t)c->z2 - c->z1;
    if (w < 0) w = -w;
    if (h < 0) h = -h;
    if (h > w) w = h;
    if (w < 8) return 1;
    w = (w / 16 + 2) | 1;
    return w > 9 ? 9 : (int)w;
}
static double diff_value(SsaEnv *env, const SsaCond *c, int32_t x, int32_t z)
{
    int n = diff_grid(c), got = 0;
    int64_t w = c->rmax > 0 ? 2 * (int64_t)(c->rmax - 1) : (int64_t)c->x2 - c->x1;
    int64_t h = c->rmax > 0 ? w : (int64_t)c->z2 - c->z1, r = c->rmax > 0 ? c->rmax - 1 : 0;
    if (w < 0) w = -w;
    if (h < 0) h = -h;
    void (*need)(void *, int) = NULL; void *ctx = NULL;
    const BiomeNoise *bn = c->climate_para < 0 ? env_bn(env, &need, &ctx) : NULL;
    const DoublePerlinNoise *dp = c->climate_para < 0 ? NULL : clim_dp(env, c->climate_para, -1);
    double sum = 0, lo = INFINITY, hi = -INFINITY;
    for (int j = 0; j < n; j++) {
        int64_t dz = n == 1 ? 0 : h * j / (n - 1) - h / 2;
        for (int i = 0; i < n; i++) {
            int64_t dx = n == 1 ? 0 : w * i / (n - 1) - w / 2;
            if (r > 0 && dx * dx + dz * dz > r * r) continue;
            int qx = (int)((x + dx) >> 2), qz = (int)((z + dz) >> 2);
            double v = dp ? sampleDoublePerlinScattered(dp, qx, 0, qz) * 10000.0
                          : (double)approx_height_at(bn, need, ctx, qx, qz);
            sum += v; got++;
            if (v < lo) lo = v;
            if (v > hi) hi = v;
        }
    }
    return c->climate_mode == 1 ? lo : c->climate_mode == 2 ? hi : sum / got;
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
        int32_t rx = (at_x + c->x1) >> 2, rz = (at_z + c->z1) >> 2;
        double vmin = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
        double vmax = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
        int dec = c->climate_omask ? -1 : clim_point_decide(env, para, c->climate_nmax, rx, rz, vmin, vmax, 0);
        if (dec < 0) {
            const DoublePerlinNoise *dpn = clim_dp_c(env, c, para);
            double p = sampleDoublePerlinScattered(dpn, rx, 0, rz) * 10000.0;
            dec = p >= vmin && p <= vmax;
        }
        if (!dec) return 0;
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

    case CTYPE_DIFFERENCE: {                       /* (q532) */
        if (env->mc < MC_1_18) return 0;
        int32_t rx = at_x, rz = at_z;              /* the reference: the parent's place; under a ring, its centre */
        for (int p = c->parent_idx, hop = 0; p >= 1 && p <= n_conds && hop < MAX_CONDS; hop++) {
            const SsaCond *q = &all_conds[p - 1];
            if (q->cond_idx != p) break;
            if (q->ctype == CTYPE_RING) { rx = env->ring_c[p].x; rz = env->ring_c[p].z; break; }
            if (q->ctype != CTYPE_LOGIC_OR && q->ctype != CTYPE_LOGIC_NOT && q->ctype != CTYPE_DISTANCE) break;
            if (FROM_ORIGIN(q)) break;
            p = q->parent_idx;
        }
        DiffRef *m = cond_idx >= 1 && cond_idx <= MAX_CONDS ? &env->diff_ref[cond_idx] : NULL;
        double ref;
        if (m && m->ok && m->seed == env->seed && m->x == rx && m->z == rz) ref = m->v;
        else {
            ref = diff_value(env, c, rx, rz);      /* the same for all the points of a ring */
            if (m) { m->ok = 1; m->seed = env->seed; m->x = rx; m->z = rz; m->v = ref; }
        }
        double d = diff_value(env, c, cx_def, cz_def) - ref;       /* (its area, around its own centre) */
        if (!(d >= c->climate_vmin && d <= c->climate_vmax)) return 0;
        env_push(env, cond_idx, cx_def, cz_def);
        return 1; }

    case CTYPE_DISTANCE:                           /* (eval_node_impl) */
    case CTYPE_RING:                               /* (its points: eval_node_impl) */
        env_push(env, cond_idx, at_x, at_z);
        return 1;

    case CTYPE_LOGIC_OR: {
        /* (19/10) « at least N of its conditions » : min_count (1 = OR)
         * (q532) rav_depth > 0: at most rav_depth - 1 of them (and at least min_count, 0 allowed) */
        int most = c->rav_depth > 0 ? c->rav_depth - 1 : MAX_CONDS;
        int has_child = 0, need = c->min_count > 1 ? c->min_count : c->rav_depth > 0 ? (c->min_count > 0) : 1, got = 0, left = 0;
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
                if (++got > most) return 0;
            }
            if (got >= need && got + left <= most) {        /* whatever the others say */
                env_push(env, cond_idx, at_x, at_z);
                return 1;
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
                if (ch->exclude || ch->min_count < 1 || FROM_ORIGIN(ch)) continue;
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
        if (!feat_version_ok(env->mc)) {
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
        int ok = -1;
        if (dim == DIM_OVERWORLD && env->mc >= MC_1_18 && (c->biome_match_any & BIOME_SURFACE))
            ok = surface_check_biomes(env, r, &cache->bf, rmax_sq, at_x, at_z);   /* (q504) */
        else if (dim == DIM_OVERWORLD)
            ok = fast_check_biomes(env, cache, r, dim, rmax_sq, at_x, at_z);
        if (ok < 0 && rmax_sq)              /* q440: radius = the disk, not its square */
            ok = disk_check_biomes(bg, r, dim, env->seed, &cache->bf,
                                   rmax_sq, at_x, at_z, env->stop_flag);
        else if (ok < 0)
            ok = checkForBiomes(bg, layer_cache(bg, r, dim), r, dim, env->seed,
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
        if (env->mc < MC_1_18)              /* (bio) 1.18+: the noises on demand */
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
        d.fast = 0; d.bp = NULL; d.plan = NULL; d.alive = 0; d.bn = NULL; d.sha = 0; d.need = NULL; d.nctx = NULL; d.mode = 0;
        d.surface = env->mc >= MC_1_18 && (c->biome_match_any & BIOME_SURFACE);
        if (env->mc >= MC_1_18) {
            Generator *g = &env->g;
            d.bn = env_bn(env, &d.need, &d.nctx);
            d.sha = (d.bn == &g->bn) ? g->sha : (scale == 1 ? getVoronoiSHA(env->seed) : 0);
            {
                CondCache *cache = &caches[cond_idx - 1];
                if (!cache->bp_state) {
                    /* (bio) a sample counts when its biome is included and not
                     * excluded (monte_eval): only that set I matters. Pruned on I,
                     * or on the tree's other biomes when they are fewer, or not
                     * sampled at all when I holds every biome the tree gives. */
                    uint64_t ib = 0, im = 0, eb = 0, em = 0; int bad = 0;
                    for (int i = 0; i < c->n_incl + c->n_excl; i++) {
                        int id = i < c->n_incl ? c->biomes_incl[i] : c->biomes_excl[i - c->n_incl];
                        if (id < 0 || id >= 192 || (id >= 64 && id < 128)) { bad = 1; break; }
                        uint64_t *pb = i < c->n_incl ? (id < 128 ? &ib : &im) : (id < 128 ? &eb : &em);
                        *pb |= 1ULL << (id & 63);
                    }
                    ib &= ~eb; im &= ~em;
                    uint64_t ub = 0, um = 0;
                    int tree = !bad && ssaTreeBiomes(env->mc, &ub, &um);
                    cache->ms_mode = 0;
                    if (bad) {
                        cache->bp_state = -1;
                    } else if (tree && !(ub & ~ib) && !(um & ~im)) {
                        cache->bp_state = -1; cache->ms_mode = 3;
                    } else {
                        uint64_t cb = ub & ~ib, cm = um & ~im;
                        int nc = __builtin_popcountll(cb) + __builtin_popcountll(cm);
                        int ni = __builtin_popcountll(ib) + __builtin_popcountll(im);
                        if (tree && nc > 0 && nc <= BPRUNE_MAX && nc < ni) {
                            cache_setup_prune(cache, env->mc, cb, cm);
                            if (cache->bp_state > 0) cache->ms_mode = 2;
                        }
                        if (cache->ms_mode != 2) {
                            cache->bp_state = 0;
                            if (ni > 0) cache_setup_prune(cache, env->mc, ib, im);
                            else cache->bp_state = -1;
                            if (cache->bp_state > 0) cache->ms_mode = 1;
                        }
                    }
                }
                d.fast = 1;
                d.mode = cache->ms_mode;
                if (cache->bp_state > 0) {
                    d.bp = &cache->bp; d.plan = cache->plan; d.alive = (1u << cache->bp.n) - 1;
                }
            }
        }
        uint64_t rng; setSeed(&rng, env->seed);
        d.known = -1; d.env = d.surface ? NULL : env;
        int ok = ssa_monte(&env->g, r, &rng, c->coverage, c->confidence, monte_eval, &d, &d.known,
                           d.fast && d.bp && !d.surface && scale != 1 ? monte_pre : NULL) == 1;
        if (!ok) return 0;
        int32_t ox = cx_def, oz = cz_def;
        /* cubiomes-viewer: mean of the sampled 1:4 cells, +2 = cell centre */
        if (d.n > 0) { ox = (int32_t)(d.xsum/d.n) + 2; oz = (int32_t)(d.zsum/d.n) + 2; }
        env_push(env, cond_idx, ox, oz);
        return 1; }

    case CTYPE_BIOME_CENTER: {
        int min_count = c->min_count <= 0 ? 1 : c->min_count;
        int exclude = c->exclude;
        if (env->mc < MC_1_18)                  /* (bio) 1.18+: ssa_biome_centers, noises on demand */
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
        /* (18/12, ShowMe7) with a radius, the regions are measured inside the
         * circle only (before: in the whole square around it, corners included) */
        int64_t bdisk[3] = { at_x, at_z, rmax_sq };
        int n = ssa_biome_centers(env, &caches[cond_idx - 1], centers, request, r, c->biome_id,
                                  c->biome_min_size, c->biome_tolerance, rmax_sq ? bdisk : NULL,
                                  (c->biome_match_any & BIOME_SURFACE) != 0);
        if (n < 0) {
        env_set_dim(env, DIM_OVERWORLD);
        n = rmax_sq
              ? getBiomeCentersDisk(centers, NULL, request, &env->g, r,
                                    c->biome_id, c->biome_min_size,
                                    c->biome_tolerance, NULL, at_x, at_z, rmax_sq)
              : getBiomeCenters(centers, NULL, request,
                                  &env->g, r,
                                  c->biome_id, c->biome_min_size,
                                  c->biome_tolerance, NULL);
        }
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
        ClimExtras nxe; clim_extras_init(env, c, &nxe);     /* (18/12) */
        d.xe = &nxe;
        env->sample_out = NULL;           /* one call only (not the children) */
        uint64_t rng; setSeed(&rng, env->seed);
        d.known = -1; d.env = env; d.nmax = c->climate_nmax; d.omask = c->climate_omask;
        int ok = ssa_monte(&env->g, r, &rng, c->coverage, c->confidence, monte_noise_eval, &d, &d.known,
                           para != NP_DEPTH ? monte_noise_pre : NULL) == 1;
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
        int rx = x1 >> 2, rz = z1 >> 2;
        int rw = (x2 >> 2) - rx + 1; if (rw < 1) rw = 1;   /* viewer extent */
        int rh = (z2 >> 2) - rz + 1; if (rh < 1) rh = 1;
        double vmin = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
        double vmax = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
        if (rw == 1 && rh == 1 && !c->climate_omask) {     /* (clim) a point, inverted or not */
            int dec = clim_point_decide(env, para, nmax, rx, rz, vmin, vmax, c->climate_invert != 0);
            if (dec >= 0) {
                if (!dec) return 0;
                env_push(env, cond_idx, rx << 2, rz << 2);
                return 1;
            }
        }
        const DoublePerlinNoise *cdp = clim_dp_c(env, c, para);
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
#ifdef CB_ON
        if (!c->climate_invert && (c->climate_mode & 12)) {     /* (23/12) */
            const double I = INFINITY;
            const int mm = loc_min && loc_max, none = !loc_min && !loc_max;
            if (!clim_area_possible(env, para, nmax, c->climate_omask, rx, rz, rw, rh,
                                    mm || loc_min || none ? -I : vmin, mm || loc_max || none ? I : vmax,
                                    none || loc_max && !mm ? -I : vmin, none || loc_min && !mm ? I : vmax,
                                    rmax_sq, at_x, at_z))
                return 0;
        }
#endif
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
        if (c->parent_idx > 0 && c->parent_idx <= n_conds
            && all_conds[c->parent_idx - 1].ctype == CTYPE_DISTANCE)
            has_children = 1;                      /* (q522) its place is measured from */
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
            if (clim_small_range(dp, rx, rz, rw, rh, rmax_sq, at_x, at_z, &info2)) {}
            else if (rmax_sq)                      /* q440: radius = the disk */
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
        if (clim_small_range(cdp, rx, rz, rw, rh, rmax_sq, at_x, at_z, &info)) {}
        else if (rmax_sq)                          /* q440: radius = the disk */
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
        static const int order[] = {0, 1, 5, 3, 2};        /* cheapest noise first */
        int rx = x1 >> 2, rz = z1 >> 2;
        int rw = (x2 >> 2) - rx + 1; if (rw < 1) rw = 1;   /* viewer extent */
        int rh = (z2 >> 2) - rz + 1; if (rh < 1) rh = 1;
        const int INT_MIN_V = -2147483647 - 1;
        const int INT_MAX_V = 2147483647;
        /* cheapest noise first (« within » first was measured slower: a 9-octave continentalness
         * before a 2-octave temperature that rejects most seeds) */
        for (int j = 0; j < 5; j++) {
            int i = order[j];
            int has_ex = !(c->cn_ex_lo[i] == INT_MIN_V && c->cn_ex_hi[i] == INT_MAX_V);
            int has_ok = !(c->cn_ok_lo[i] == INT_MIN_V && c->cn_ok_hi[i] == INT_MAX_V);
            if (!has_ex && !has_ok)
                continue;
            if (!has_ex) {      /* (19/12) reach alone: stops at the first value that settles it */                      /* reach only: the first value that settles it */
                const DoublePerlinNoise *hdp = clim_dp(env, i, -1);
                double hmin, hmax;
                Hit ht = { (double)c->cn_ok_lo[i], (double)c->cn_ok_hi[i], (c->cn_inv >> i) & 1 };
                int hit = rmax_sq
                    ? getParaRangeDisk(hdp, &hmin, &hmax, rx, rz, rw, rh, at_x, at_z, rmax_sq, &ht, f_hit)
                    : getParaRange(hdp, &hmin, &hmax, rx, rz, rw, rh, &ht, f_hit);
                if (hit)
                    continue;                   /* found: this climate passes */
                /* none found: the exact min / max decide, as before (a range jumped over) */
                if (ht.inv) {
                    if (!(hmin < ht.lo || hmax > ht.hi)) return 0;
                } else if (hmin > ht.hi || hmax < ht.lo) return 0;
                continue;
            }
            const DoublePerlinNoise *ndp = clim_dp(env, i, -1);
            double pmin, pmax;
            int ex_set = !(c->cn_ex_lo[i] == INT_MIN_V && c->cn_ex_hi[i] == INT_MAX_V);
            int ok_set = !(c->cn_ok_lo[i] == INT_MIN_V && c->cn_ok_hi[i] == INT_MAX_V);
            int ex_inv = ex_set && ((c->cn_inv >> (8 + i)) & 1);   /* (19/12) stay out of */
            int ok_inv = ok_set && ((c->cn_inv >> i) & 1);         /* (19/12) reach outside */
            Confine cf = { (double)c->cn_ex_lo[i], (double)c->cn_ex_hi[i] };
            int (*cb)(void *, int, int, double) = ex_inv ? f_avoid : f_confine;
            int out = rmax_sq                   /* q440: radius = the disk */
                ? getParaRangeDisk(ndp, &pmin, &pmax, rx, rz, rw, rh, at_x, at_z,
                                   rmax_sq, &cf, cb)
                : getParaRange(ndp, &pmin, &pmax, rx, rz, rw, rh, &cf, cb);
            if (out)
                return 0;                       /* left the bounds (entered them: stay out of) */
            if (ok_inv) {                       /* somewhere outside [lo, hi] */
                if (!(pmin < (double)c->cn_ok_lo[i] || pmax > (double)c->cn_ok_hi[i])) return 0;
            } else if (pmin > (double)c->cn_ok_hi[i] || pmax < (double)c->cn_ok_lo[i]) return 0;
            if (ex_inv) {                       /* the whole area on one side of [lo, hi] */
                if (!(pmax < (double)c->cn_ex_lo[i] || pmin > (double)c->cn_ex_hi[i])) return 0;
            } else if (pmin < (double)c->cn_ex_lo[i] || pmax > (double)c->cn_ex_hi[i]) return 0;
        }
        env_push(env, cond_idx, cx_def, cz_def);
        return 1; }

    case CTYPE_HEIGHT: {
        if (env->mc < MC_1_18) return 0;    /* q449: mapApproxHeight is 1.18+ only */
        /* (clim) mapApproxHeight's 1.18+ value (approx_height_at): the shift, C, E
         * and W only, built on demand — no T / H, no biome tree search, no
         * SurfaceNoise (only the 1.17- formula reads it) */
        void (*hneed)(void *, int); void *hctx;
        const BiomeNoise *hbn = env_bn(env, &hneed, &hctx);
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
#ifdef CB_ON
        if (hr > 0) {                       /* (23/12) by groups: the exact height only where it can meet the test */
            double X[CB_N], Z[CB_N]; int32_t bx[CB_N], bz[CB_N]; float ya[CB_N];
            int n = 0, group = 8, ok = 1;
            int64_t sz = hcz - hr, sx = hcx - hr;
            while (ok && !hit) {
                for (; n < group && sz <= hcz + hr; sz += hstep, sx = hcx - hr)
                    for (; n < group && sx <= hcx + hr; sx += hstep) {
                        if ((sx - hcx) * (sx - hcx) + (sz - hcz) * (sz - hcz) > hr * hr) continue;
                        bx[n] = (int32_t)sx; bz[n] = (int32_t)sz; X[n] = (int)(sx >> 2); Z[n] = (int)(sz >> 2); n++;
                        if (n == group) { sx += hstep; goto full; }
                    }
                if (!n) break;
            full:
                if (!approx_heights(env, hbn, hneed, hctx, X, Z, n, ya)) { ok = 0; break; }
                for (int i = 0; i < n && !hit; i++) {
                    const int out = ya[i] < c->height_ymin - HEIGHT_ERR || ya[i] > c->height_ymax + HEIGHT_ERR;
                    const int in = ya[i] > c->height_ymin + HEIGHT_ERR && ya[i] < c->height_ymax - HEIGHT_ERR;
                    if (c->height_invert ? in : out) continue;
                    if (!(c->height_invert ? out : in)) {
                        float y = approx_height_at(hbn, hneed, hctx, (int)X[i], (int)Z[i]);
                        int in2 = (y >= c->height_ymin && y <= c->height_ymax);
                        if (c->height_invert ? in2 : !in2) continue;
                    }
                    hit = 1; hx = bx[i]; hz = bz[i];
                }
                n = 0; group = CB_N;
            }
            if (ok) {
                if (!hit) return 0;
                env_push(env, cond_idx, hx, hz);
                return 1;
            }
            hit = 0;
        }
#endif
        for (int64_t sz = hcz - hr; sz <= hcz + hr && !hit; sz += hstep) {
            for (int64_t sx = hcx - hr; sx <= hcx + hr; sx += hstep) {
                if (hr > 0 && (sx - hcx) * (sx - hcx) + (sz - hcz) * (sz - hcz) > hr * hr)
                    continue;
                float y = approx_height_at(hbn, hneed, hctx, (int)(sx >> 2), (int)(sz >> 2));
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
static int distance_node(SsaEnv *env, const SsaCond *conds, int n_conds, CondCache *caches,
                         const SsaCond *c, int me, int32_t at_x, int32_t at_z);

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
    if (cond_1idx >= 1 && cond_1idx <= n_conds && FROM_ORIGIN(&conds[cond_1idx - 1]))
        at_x = at_z = 0;                                        /* (q519) */
    if (env->explain) {
        explain_clear_subtree(env, cond_1idx, 0);
        int r0 = eval_node_impl0(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
        if (!r0) explain_clear_subtree(env, cond_1idx, 0);
        return r0;
    }
    return eval_node_impl0(env, conds, n_conds, caches, cond_1idx, at_x, at_z);
}

/* (23/12) A spiral's positions, tested in groups: what its places must satisfy (the children of the spiral,
 * their children … all ANDed) is first asked in a necessary form to many of them at once; those that surely fail
 * are thrown away, the others are evaluated as usual, in the same order. Two kinds of tests:
 *   - a climate at one cell: a climate point (cb_range), or the middle of an area where a climate must be in
 *     its range everywhere;
 *   - an area: a biome (required by a filter, any of those of a filter / a sample / the biome of a centre) or a
 *     climate that must be somewhere in it (cb_squares: the bounds of the climates over the area).
 * They are tried in the order that rejects the most for the work done, measured while searching. */
#ifdef CB_ON
#define SPB_MAX 32
typedef struct {
    CbSpec q;
    const CbPlan *plan;                     /* not NULL: an area where a biome of the plan must be possible */
    double rad;                             /* > 0: an area, its half-side (climate units) */
    float mx, mz;                           /* its middle, from the position of `par` (climate units) */
    int inv, node, par;                     /* par: index of the point it is placed from, -1: the spiral */
    int32_t ox, oz;
    int same;                               /* the cell of its parent (no offset) */
    int place;                              /* its own children are placed from its cell */
    double work, in, out;                   /* measured: samples, positions tested, positions kept */
} SpbPoint;
typedef struct {
    uint32_t id; int node, n;
    SpbPoint p[SPB_MAX];
    int ord[SPB_MAX], ticks;
} SpbState;
#define SPB_SLOTS 8
static __thread SpbState *g_spb;
static __thread int g_spb_next;

/* an area test: the box of condition c, from the position of `par` */
static SpbPoint *spb_area(SpbState *S, const SsaCond *c, int k, int par, double more)
{
    if (S->n >= SPB_MAX) return NULL;
    int32_t x1 = c->x1, z1 = c->z1, x2 = c->x2, z2 = c->z2;
    if (c->rmax > 0) { x1 = z1 = -(c->rmax - 1); x2 = z2 = c->rmax - 1; }
    if (x2 < x1 || z2 < z1) return NULL;
    const double hx = ((double)x2 - x1) / 8, hz = ((double)z2 - z1) / 8;
    SpbPoint *p = &S->p[S->n];
    memset(p, 0, sizeof(*p));
    p->rad = (hx > hz ? hx : hz) + 1.01 + more;
    /* past this size, no octave of any climate says anything (cb_squares) */
    if (p->rad > 0.3 * 4096) return NULL;
    p->mx = (float)(((double)x1 + x2) / 8); p->mz = (float)(((double)z1 + z2) / 8);
    p->node = k; p->par = par;
    S->n++;
    return p;
}

/* biomes: one of ids[0 .. n - 1] must be somewhere in the area of c */
static void spb_biomes(SpbState *S, int mc, const SsaCond *c, int k, int par, const int32_t *ids, int n, double more)
{
    BiomePrune bp;
    int id[BPRUNE_MAX];
    if (n < 1 || n > BPRUNE_MAX) return;
    for (int i = 0; i < n; i++) id[i] = ids[i];
    if (!setupBiomePrune(&bp, mc, id, n)) return;
    const CbPlan *P = cbp_get(&bp, mc);
    if (!P) return;
    SpbPoint *p = spb_area(S, c, k, par, more);
    if (p) p->plan = P;
}

static void spb_collect(SsaEnv *env, const SsaCond *conds, int n_conds, int node, int par, SpbState *S)
{
    if (!env->co || !env->co->ready || node < 0 || node >= KIDS_MAXN) return;
    int nk = env->co->n_kids[node];
    for (int i = 0; i < nk && S->n < SPB_MAX; i++) {
        int k = env->co->kids[node][i];
        if (k < 1 || k > n_conds || conds[k - 1].cond_idx != k) continue;
        const SsaCond *c = &conds[k - 1];
        if (FROM_ORIGIN(c)) continue;
        if (c->ctype == CTYPE_BIOME_FILTER && !c->exclude && c->biome_dim == DIM_OVERWORLD) {
            const int sc = c->biome_scale > 0 ? c->biome_scale : 4;
            const double more = sc == 4 ? SHIFT_MAX : sc == 1 ? SHIFT_MAX + 2 : sc / 4;
            if (c->biome_match_any & 1) spb_biomes(S, env->mc, c, k, par, c->biomes_incl, c->n_incl, more);
            else for (int e = 0; e < c->n_incl; e++) spb_biomes(S, env->mc, c, k, par, &c->biomes_incl[e], 1, more);
            continue;
        }
        if (c->ctype == CTYPE_BIOME_SAMPLE && c->coverage > 0 && c->coverage <= 1 && c->confidence > 0 && c->confidence < 1) {
            const int sc = c->biome_scale > 0 ? c->biome_scale : 4;
            spb_biomes(S, env->mc, c, k, par, c->biomes_incl, c->n_incl, sc == 4 ? SHIFT_MAX : sc == 1 ? SHIFT_MAX + 2 : sc / 4);
            continue;
        }
        if (c->ctype == CTYPE_BIOME_CENTER && !c->exclude) {
            spb_biomes(S, env->mc, c, k, par, &c->biome_id, 1, SHIFT_MAX);
            continue;
        }
        if (c->climate_para < 0 || c->climate_para >= NP_MAX || c->climate_para == NP_DEPTH) continue;
        const double lo = (c->climate_mode & 4) ? c->climate_vmin : -INFINITY;
        const double hi = (c->climate_mode & 8) ? c->climate_vmax : +INFINITY;
        CbSpec q = { c->climate_para, c->climate_nmax, c->climate_omask, lo, hi, NULL, 0, {0}, {0} };
        if (c->ctype == CTYPE_NOISE_SAMPLE) {
            if (c->climate_invert || !(c->coverage > 0 && c->coverage <= 1 && c->confidence > 0 && c->confidence < 1)) continue;
            SpbPoint *p = spb_area(S, c, k, par, 0);
            if (p) p->q = q;
            continue;
        }
        if (c->ctype != CTYPE_CLIMATE_MINMAX) continue;
        const int one = c->rmax == 0 && c->x1 == c->x2 && c->z1 == c->z2;
        if (!one) {
            if (c->climate_invert) continue;
            const int lmin = c->climate_mode & 1, lmax = c->climate_mode & 2;
            /* somewhere: the lowest value ≤ the maximum, the highest value ≥ the minimum */
            CbSpec a = q, m = q;
            if (lmin || !lmax) a.lo = -INFINITY; else a.hi = INFINITY;
            if (!lmin && !lmax) { a.lo = lo; a.hi = hi; m.lo = -INFINITY; m.hi = INFINITY; }
            else if (lmin && lmax) { a.lo = -INFINITY; a.hi = INFINITY; }
            /* everywhere: so in the middle too */
            else if (lmin) m.hi = INFINITY;
            else m.lo = -INFINITY;
            if (!lmin && !lmax) { a.lo = -INFINITY; a.hi = INFINITY; }
            if (a.lo > -INFINITY || a.hi < INFINITY) {
                SpbPoint *p = spb_area(S, c, k, par, 0);
                if (p) p->q = a;
            }
            if ((m.lo > -INFINITY || m.hi < INFINITY) && S->n < SPB_MAX) {
                SpbPoint *p = &S->p[S->n++];
                memset(p, 0, sizeof(*p));
                p->q = m; p->node = k; p->par = par;
                if (c->rmax == 0) { p->ox = c->x1 + (c->x2 - c->x1) / 2; p->oz = c->z1 + (c->z2 - c->z1) / 2; }
                p->same = p->ox == 0 && p->oz == 0 && (par < 0 || S->p[par].same);
            }
            continue;                           /* (its children: placed where the extreme is) */
        }
        SpbPoint *p = &S->p[S->n];
        memset(p, 0, sizeof(*p));
        p->q = q;
        p->inv = c->climate_invert != 0;
        p->node = k; p->par = par;
        p->ox = c->x1; p->oz = c->z1;
        p->same = p->ox == 0 && p->oz == 0 && (par < 0 || S->p[par].same);
        int me = S->n++;
        spb_collect(env, conds, n_conds, k, me, S);
    }
}

static SpbState *spb_get(SsaEnv *env, const SsaCond *conds, int n_conds, int node)
{
    if (!g_spb && !(g_spb = (SpbState *)calloc(SPB_SLOTS, sizeof(SpbState)))) return NULL;
    if (!env->co || !env->co->ready) return NULL;
    for (int s = 0; s < SPB_SLOTS; s++)
        if (g_spb[s].id == env->co->id && g_spb[s].node == node) return g_spb[s].n ? &g_spb[s] : NULL;
    static __thread SpbState n;
    memset(&n, 0, sizeof(n));
    n.id = env->co->id; n.node = node;
    spb_collect(env, conds, n_conds, node, -1, &n);
    for (int s = 0; s < SPB_SLOTS && n.n; s++) {        /* the same tests before (the previous batch): what was measured */
        SpbState *S = &g_spb[s];
        if (S->node != node || S->n != n.n) continue;
        int ok = 1;
        for (int i = 0; i < n.n && ok; i++) {
            const SpbPoint *a = &S->p[i], *b = &n.p[i];
            ok = a->q.para == b->q.para && a->q.nmax == b->q.nmax && a->q.omask == b->q.omask && a->inv == b->inv
                 && a->node == b->node && a->par == b->par && a->plan == b->plan && a->rad == b->rad && a->mx == b->mx
                 && a->mz == b->mz && a->q.lo == b->q.lo && a->q.hi == b->q.hi && a->ox == b->ox && a->oz == b->oz;
        }
        if (ok) { S->id = n.id; return S; }
    }
    SpbState *S = &g_spb[g_spb_next];
    g_spb_next = (g_spb_next + 1) % SPB_SLOTS;
    *S = n;
    for (int i = 0; i < n.n; i++) S->ord[i] = i;
    return S->n ? S : NULL;
}

static void spb_sort(SpbState *S)
{
    double w[SPB_MAX];
    for (int i = 0; i < S->n; i++) {
        SpbPoint *p = &S->p[i];
        w[i] = p->in > 0 ? (p->work / p->in) / ((p->in - p->out) / p->in + 1e-4) : 0;   /* (not tried yet: first) */
        if (p->in > 1e7) { p->in *= .5; p->out *= .5; p->work *= .5; }
    }
    for (int i = 1; i < S->n; i++)
        for (int j = i; j > 0 && w[S->ord[j]] < w[S->ord[j - 1]]; j--) {
            int o = S->ord[j]; S->ord[j] = S->ord[j - 1]; S->ord[j - 1] = o;
        }
}

/* The positions (x, z) of a spiral → the cells point o reads: its parents' offsets, one by one */
static inline int32_t spb_cell(const SpbState *S, const int *path, int np, int32_t v, int dz)
{
    for (int q = np - 1; q >= 0; q--)
        v = ((v + (dz ? S->p[path[q]].oz : S->p[path[q]].ox)) >> 2) << 2;
    return v >> 2;
}

/* Of the positions of `keep` ((gx[i], gz[i]), i < n; n = 0: the grid gx[i & 7], gz[i >> 3]), those no
 * point surely rejects. */
static uint64_t spb_filter(SsaEnv *env, SpbState *S, const int32_t *gx, const int32_t *gz, int n, uint64_t keep)
{
    double X[CB_N], Z[CB_N];
    const int nx = n ? n : 8;
    SsaProf *pf = env->prof;
    int have = 0;
    for (int o = 0; o < S->n && keep; o++) {
        SpbPoint *p = &S->p[S->ord[o]];
        if (p->rad > 0 && (n || (p->in > 4096 && p->out > p->in * 0.99)))
            continue;                           /* (an area: on a grid only; and not when it rejects nothing) */
        if (p->rad > 0) {
            int path[SPB_MAX], np = 0;
            for (int q = p->par; q >= 0; q = S->p[q].par) path[np++] = q;
            for (int i = 0; i < 8; i++) {
                int32_t x = gx[i], z = gz[i];
                for (int q = np - 1; q >= 0; q--) {
                    x = ((x + S->p[path[q]].ox) >> 2) << 2; z = ((z + S->p[path[q]].oz) >> 2) << 2;
                }
                X[i] = x / 4.0 + p->mx; Z[i] = z / 4.0 + p->mz;
            }
            have = 0;
        } else if (!p->same || !have) {
            int path[SPB_MAX], np = 0;
            for (int q = S->ord[o]; q >= 0; q = S->p[q].par) path[np++] = q;
            if (p->same) np = 0;
            for (int i = 0; i < nx; i++) { X[i] = spb_cell(S, path, np, gx[i], 0); Z[i] = spb_cell(S, path, np, gz[i], 1); }
            have = p->same;
        }
        uint64_t in, und; int64_t work = 0;
        uint64_t t0 = pf && pf->timing ? SSA_TICKS() : 0;
        if (p->plan) {
            in = 0; und = cbp_squares(env, NULL, p->plan, (1u << p->plan->nb) - 1, X, Z, p->rad, keep, &work);
        } else if (p->rad > 0) {
            float a_[64], b_[64];
            in = 0; und = cb_squares(env, &p->q, X, Z, p->rad, keep, &work, a_, b_);
        } else und = cb_range(env, &p->q, X, Z, n, keep, &in, &work, NULL, NULL);
        const uint64_t left = p->inv ? keep & ~in : (in | und);
        const int a = __builtin_popcountll(keep), b = __builtin_popcountll(left);
        p->work += work; p->in += a; p->out += b;
        if (pf) {                               /* the profiler: the rejected ones (the others are counted when evaluated) */
            int q = p->node - 1;
            if (q >= 0 && q < MAX_CONDS) {
                if (pf->reach_stamp[q] != pf->stamp) { pf->reach_stamp[q] = pf->stamp; pf->reached[q]++; }
                pf->checks[q] += a - b;
                if (pf->timing) { uint64_t el = SSA_TICKS() - t0; pf->ticks[q] += el; pf->child_ticks += el; }
            }
        }
        keep = left;
    }
    if ((++S->ticks & 15) == 1 || S->ticks < 4) spb_sort(S);
    return keep;
}

/* A spiral's grid in tiles of 8 × 8 positions, each one tested whole the first time the spiral enters it
 * (cb_tile: the lattice cells are read once for all of it). One store per level of nested spirals. */
#define SPT_LEVELS 3
#define SPT_MAX    (1 << 20)                /* tiles: 67 M positions; larger spirals go by groups */
typedef struct { uint64_t *keep; uint32_t *stamp; size_t cap; uint32_t gen; } SpbTiles;
static __thread SpbTiles g_spt[SPT_LEVELS];
static __thread int g_spt_level;

static SpbTiles *spt_get(int64_t nx, int64_t nz)    /* (grid positions) */
{
    if (g_spt_level >= SPT_LEVELS) return NULL;
    if (nx <= 0 || nz <= 0 || nx > (int64_t)8 * SPT_MAX || nz > (int64_t)8 * SPT_MAX) return NULL;
    int64_t n = ((nx + 7) >> 3) * ((nz + 7) >> 3);
    if (n > SPT_MAX) return NULL;
    SpbTiles *T = &g_spt[g_spt_level];
    if ((size_t)n > T->cap) {
        size_t cap = (size_t)n + (size_t)n / 2 + 64;
        uint64_t *k = (uint64_t *)realloc(T->keep, cap * sizeof(uint64_t));
        if (k) T->keep = k;
        uint32_t *s = (uint32_t *)realloc(T->stamp, cap * sizeof(uint32_t));
        if (s) T->stamp = s;
        if (!k || !s) return NULL;
        memset(T->stamp + T->cap, 0, (cap - T->cap) * sizeof(uint32_t));
        T->cap = cap;
    }
    if (++T->gen == 0) { memset(T->stamp, 0, T->cap * sizeof(uint32_t)); T->gen = 1; }
    return T;
}

static inline int spt_keep(SsaEnv *env, SpbState *S, SpbTiles *T, const SpiralIter *it, int64_t w)
{
    const uint32_t u = (uint32_t)(it->lrx - it->rx1), v = (uint32_t)(it->lrz - it->rz1);
    const size_t k = (size_t)(v >> 3) * w + (u >> 3);
    if (T->stamp[k] != T->gen) {
        int32_t gx[8], gz[8];
        for (int i = 0; i < 8; i++) {
            gx[i] = (int32_t)(((int64_t)it->rx1 + (u & ~7u) + i) * it->step + it->ox);
            gz[i] = (int32_t)(((int64_t)it->rz1 + (v & ~7u) + i) * it->step + it->oz);
        }
        uint64_t all = ~0ULL;                   /* (not past the edge of the grid) */
        int ex = it->rx2 - it->rx1 - (int)(u & ~7u), ez = it->rz2 - it->rz1 - (int)(v & ~7u);
        if (ex < 7) all &= 0x0101010101010101ULL * ((1u << (ex + 1)) - 1);
        if (ez < 7) all &= (1ULL << (8 * (ez + 1))) - 1;
        T->keep[k] = spb_filter(env, S, gx, gz, 0, all);
        T->stamp[k] = T->gen;
    }
    return (T->keep[k] >> ((v & 7) * 8 + (u & 7))) & 1;
}
#endif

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

/* The places condition k can be found at, from (at_x, at_z): every instance of a structure whose
 * own conditions pass, the place found for anything else. -1: it passes without a place (« none in
 * the area »). *out is allocated (free it). */
static int places_of(SsaEnv *env, const SsaCond *conds, int n_conds, CondCache *caches, int k,
                     int32_t at_x, int32_t at_z, Pos **out)
{
    const SsaCond *c = &conds[k - 1];
    if (FROM_ORIGIN(c)) at_x = at_z = 0;
    int structure = (c->ctype == CTYPE_STRUCTURE_OW || c->ctype == CTYPE_STRUCTURE_NETHER
                     || c->ctype == CTYPE_STRUCTURE_END) && !c->exclude;
    *out = (Pos *)malloc(sizeof(Pos) * (structure ? STRUCT_SPLIT_MAX : 1));
    if (!*out) return 0;
    if (!structure) {
        if (!eval_node(env, conds, n_conds, caches, k, at_x, at_z)) return 0;
        if (c->exclude || k > MAX_CONDS || !env->positions[k].valid) return -1;
        (*out)[0].x = env->positions[k].x; (*out)[0].z = env->positions[k].z;
        return 1;
    }
    SsaProf *pf = env->prof;
    if (pf && k <= MAX_CONDS && pf->reach_stamp[k - 1] != pf->stamp) {
        pf->reach_stamp[k - 1] = pf->stamp; pf->reached[k - 1]++;
    }
    int n;
    if (c->min_count > 1) {                      /* « at least 2 villages »: one place, their centre */
        int64_t xs = 0, zs = 0;
        n = struct_collect(env, c, k, caches, at_x, at_z, *out, 1, 0, &xs, &zs);
        n = n >= c->min_count ? ((*out)[0].x = (int)(xs / n), (*out)[0].z = (int)(zs / n), 1) : 0;
    } else {
        n = struct_collect(env, c, k, caches, at_x, at_z, *out, STRUCT_SPLIT_MAX, STRUCT_SPLIT_MAX, NULL, NULL);
        if (n > STRUCT_SPLIT_MAX) n = STRUCT_SPLIT_MAX;
    }
    prof_check(env, k, n > 0);
    int kept = 0;
    for (int i = 0; i < n; i++) {
        Pos p = (*out)[i];
        int ok = 1;
        env_push(env, k, p.x, p.z);
        for (int j = 0; j < n_conds && ok; j++)
            if (conds[j].cond_idx && conds[j].parent_idx == k && conds[j].cond_idx != k)
                ok = eval_node(env, conds, n_conds, caches, conds[j].cond_idx, p.x, p.z);
        if (ok) (*out)[kept++] = p;
    }
    if (kept && pf && k <= MAX_CONDS && pf->pass_stamp[k - 1] != pf->stamp) {
        pf->pass_stamp[k - 1] = pf->stamp; pf->passed[k - 1]++;
    }
    if (env->explain) explain_clear_subtree(env, k, 0);
    return kept;
}

#define DIST_MAX 8                      /* conditions a distance gate compares */
static int dist_pick(const SsaCond *c, Pos *const *pl, const int *n, int m, int i, int *pick)
{
    if (i == m) return 1;
    int64_t lo = c->rav_depth > 0 ? c->rav_depth : 0, hi = c->rav_len;
    for (pick[i] = 0; pick[i] < (n[i] < 0 ? 1 : n[i]); pick[i]++) {
        int ok = 1;
        for (int j = 0; j < i && ok && n[i] > 0; j++) {
            if (n[j] < 0) continue;
            int64_t dx = (int64_t)pl[i][pick[i]].x - pl[j][pick[j]].x, dz = (int64_t)pl[i][pick[i]].z - pl[j][pick[j]].z;
            int64_t d2 = dx * dx + dz * dz;
            ok = d2 >= lo * lo && (hi <= 0 || d2 <= hi * hi);
        }
        if (ok && dist_pick(c, pl, n, m, i + 1, pick)) return 1;
    }
    return 0;
}
static int distance_node(SsaEnv *env, const SsaCond *conds, int n_conds, CondCache *caches,
                         const SsaCond *c, int me, int32_t at_x, int32_t at_z)
{
    int kids[MAX_CONDS], m = 0;
    if (env->co && env->co->ready && me >= 0 && me < KIDS_MAXN) {
        m = env->co->n_kids[me];
        for (int i = 0; i < m; i++) kids[i] = env->co->kids[me][i];
    } else {
        for (int i = 0; i < n_conds; i++)
            if (conds[i].cond_idx && conds[i].parent_idx == me && conds[i].cond_idx != me) kids[m++] = conds[i].cond_idx;
    }
    int pi = c->parent_idx;
    SsaPos sv = env->positions[pi <= MAX_CONDS ? pi : 0];
    if (pi <= MAX_CONDS) env_push(env, pi, at_x, at_z);
    env_push(env, me, at_x, at_z);
    Pos *pl[DIST_MAX]; int n[DIST_MAX], pick[DIST_MAX], got = 0, r = 1;
    /* (23/12) « Middle » (rav_width): the first two of the list are the ends, the others are tested halfway */
    const int mid = c->rav_width == 1 && m > 1;
    if (mid)
        for (int e = 0; e < 2; e++)
            for (int i = e + 1; i < m; i++)
                if (kids[i] < kids[e]) {         /* (the rest keeps its order, the cheapest first) */
                    const int k = kids[i];
                    for (int j = i; j > e; j--) kids[j] = kids[j - 1];
                    kids[e] = k;
                }
    for (int i = 0; i < (mid ? 2 : m) && r; i++) {
        if (i >= DIST_MAX) { r = eval_node(env, conds, n_conds, caches, kids[i], at_x, at_z); continue; }
        n[got] = places_of(env, conds, n_conds, caches, kids[i], at_x, at_z, &pl[got]);
        if (n[got] == 0) r = 0;
        got++;
    }
    int32_t mx = at_x, mz = at_z;
    if (mid && r) {                              /* the others, in the middle of the first two places that allow it */
        const int64_t lo = c->rav_depth > 0 ? c->rav_depth : 0, hi = c->rav_len;
        r = 0;
        for (int a = 0; a < n[0] && !r; a++)
            for (int b = 0; b < n[1] && !r; b++) {
                if (env->stop_flag && *env->stop_flag) { a = n[0]; break; }
                const int64_t dx = (int64_t)pl[1][b].x - pl[0][a].x, dz = (int64_t)pl[1][b].z - pl[0][a].z;
                const int64_t d2 = dx * dx + dz * dz;
                if (d2 < lo * lo || (hi > 0 && d2 > hi * hi)) continue;
                mx = (int32_t)(((int64_t)pl[0][a].x + pl[1][b].x) >> 1);
                mz = (int32_t)(((int64_t)pl[0][a].z + pl[1][b].z) >> 1);
                env_push(env, me, mx, mz);
                r = 1;
                for (int i = 2; i < m && r; i++) r = eval_node(env, conds, n_conds, caches, kids[i], mx, mz);
                pick[0] = a; pick[1] = b;
            }
    } else if (r) r = dist_pick(c, pl, n, got, 0, pick);
    prof_check(env, me, r);
    if (r && env->explain)                       /* where: the places chosen, with what is under them */
        for (int i = 0; i < got; i++) {
            if (n[i] < 0) continue;
            Pos p = pl[i][pick[i]];
            env_push(env, kids[i], p.x, p.z);
            const SsaCond *k = &conds[kids[i] - 1];
            if (k->ctype != CTYPE_STRUCTURE_OW && k->ctype != CTYPE_STRUCTURE_NETHER && k->ctype != CTYPE_STRUCTURE_END)
                continue;
            for (int j = 0; j < n_conds; j++)
                if (conds[j].cond_idx && conds[j].parent_idx == kids[i] && conds[j].cond_idx != kids[i])
                    eval_node(env, conds, n_conds, caches, conds[j].cond_idx, p.x, p.z);
        }
    for (int i = 0; i < got; i++) free(pl[i]);
    if (r) env_push(env, me, mx, mz);
    if (pi <= MAX_CONDS) env->positions[pi] = sv;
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

    /* (q522) distance gate: every condition under it passes, and any two of the places they were
     * found at are rav_depth .. rav_len blocks apart (rav_len 0: no limit) */
    if (c->ctype == CTYPE_DISTANCE)
        return distance_node(env, conds, n_conds, caches, c, cond_1idx, at_x, at_z);

    /* (q520) ring iterator: the conditions under it are tested at each point of the circle (all
     * of them at one point: the point passes); enough points: it passes, at its own place */
    if (c->ctype == CTYPE_RING) {
        int kids[MAX_CONDS], nk = 0;
        if (env->co && env->co->ready && cond_1idx >= 0 && cond_1idx < KIDS_MAXN) {
            nk = env->co->n_kids[cond_1idx];
            for (int i = 0; i < nk; i++) kids[i] = env->co->kids[cond_1idx][i];
        } else {
            for (int i = 0; i < n_conds; i++)
                if (conds[i].cond_idx && conds[i].parent_idx == cond_1idx && conds[i].cond_idx != cond_1idx)
                    kids[nk++] = conds[i].cond_idx;
        }
        SsaPos sv = (parent_idx <= MAX_CONDS) ? env->positions[parent_idx] : env->positions[0];
        if (parent_idx <= MAX_CONDS) env_push(env, parent_idx, at_x, at_z);
        int n = ring_n(c), need = ring_need(c), got = 0;
        int rec = env->explain && g_ring;
        if (rec) {                                 /* an earlier place of the same ring is forgotten */
            int w = 0;
            for (int k = 0; k < g_ring_n; k++)
                if (g_ring[k].node != cond_1idx) g_ring[w++] = g_ring[k];
            g_ring_n = w;
        }
        if (cond_1idx <= MAX_CONDS) { env->ring_c[cond_1idx].x = at_x; env->ring_c[cond_1idx].z = at_z; }
        if (!nk) got = n;                          /* empty: ignored, as an empty OR */
        else for (int s = 0, ns = ring_sizes(c), best = -1, w0 = g_ring_n; s < ns; s++) {   /* (q532) each size */
            int64_t rad = ring_radius(c, s);
            int w1 = g_ring_n;
            got = 0;
            for (int k = 0; k < n; k++) {
                int32_t px, pz;
                ring_at(c, k, rad, &px, &pz);
                px += at_x; pz += at_z;
                env_push(env, cond_1idx, px, pz);
                int ok = 1;
                for (int i = 0; i < nk && ok; i++)
                    if (!eval_node(env, conds, n_conds, caches, kids[i], px, pz)) ok = 0;
                got += ok;
                if (rec && g_ring_n < RING_REC_MAX) {
                    RingRec r = { cond_1idx, k, px, pz, ok };
                    g_ring[g_ring_n++] = r;
                }
                if (!env->explain && (got >= need || got + (n - k - 1) < need)) break;
            }
            if (rec) {                             /* kept: the size that passes, else the nearest to it */
                if (got > best) {
                    int m = g_ring_n - w1;
                    memmove(g_ring + w0, g_ring + w1, sizeof(RingRec) * (size_t)m);
                    g_ring_n = w0 + m; best = got;
                } else g_ring_n = w1;
            }
            if (got >= need) break;
        }
        int r = got >= need;
        prof_check(env, cond_1idx, r);
        if (env->explain) {
            for (int i = 0; i < nk; i++) explain_clear_subtree(env, kids[i], 0);  /* (many places: none) */
            if (!r && parent_idx != 0) {           /* not the place that will match */
                int w = 0;
                for (int k = 0; k < g_ring_n; k++)
                    if (g_ring[k].node != cond_1idx) g_ring[w++] = g_ring[k];
                g_ring_n = w;
            }
        }
        if (r) env_push(env, cond_1idx, at_x, at_z);
        if (parent_idx <= MAX_CONDS) env->positions[parent_idx] = sv;
        return r;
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
                    (c->spiral_rel & 1) ? at_x : 0, (c->spiral_rel & 1) ? at_z : 0);
        int32_t gx, gz;
        int spiral_guard = 0;
        /* (clim) the first child is a climate point (« Locate climate extreme » on one
         * cell): tested here, without the node machinery; eval_node runs only where it
         * passes (the same test again, then its own children) — same answer */
        const SsaCond *pc = NULL;
        DoublePerlinNoise pdp;
        double pvmin = 0, pvmax = 0;
        if (n_children > 0 && !env->explain && !env->single_eval && env->mc >= MC_1_18) {
            int k0 = children[0] - 1;
            const SsaCond *fc = (k0 >= 0 && k0 < n_conds && conds[k0].cond_idx == children[0]) ? &conds[k0] : NULL;
            if (fc && fc->ctype == CTYPE_CLIMATE_MINMAX && fc->rmax == 0 && fc->x1 == fc->x2 && fc->z1 == fc->z2
                && !fc->climate_omask && fc->climate_para >= 0 && fc->climate_para < NP_MAX
                && fc->climate_para != NP_DEPTH && !FROM_ORIGIN(fc)) {
                pc = fc;
                pdp = *clim_dp(env, fc->climate_para, fc->climate_nmax);    /* (a copy: the slot may be reused) */
                pvmin = (fc->climate_mode & 4) ? fc->climate_vmin : -INFINITY;
                pvmax = (fc->climate_mode & 8) ? fc->climate_vmax : +INFINITY;
            }
        }
        SsaProf *ppf = env->prof;
        /* (19/10) the positions kept by the GPU only (already in spiral order) */
        const int use_cand = (env->cand_xz && env->cand_node == cond_1idx);
        int cand_k = 0;
#ifdef CB_ON
        SpbState *spb = (n_children > 0 && !env->explain && !env->single_eval && env->mc >= MC_1_18)
                        ? spb_get(env, conds, n_conds, cond_1idx) : NULL;
        int32_t bx[CB_N], bz[CB_N];
        int bn = 0, bk = 0, bsize = 16, bend = 0;
        SpbTiles *spt = NULL; int64_t spt_w = 0;
        if (spb) {
            const int64_t nx = (int64_t)it.rx2 - it.rx1 + 1, nz = (int64_t)it.rz2 - it.rz1 + 1;
            if (!use_cand && nx * nz < 4) spb = NULL;
            else {
                pc = NULL;
                if (!use_cand && nx > 1 && nz > 1 && nx * nz >= 24 && (spt = spt_get(nx, nz)) != NULL) {
                    spt_w = (nx + 7) >> 3;
                    g_spt_level++;
                }
            }
        }
#endif
        const int places = spiral_need(c);               /* (q522) how many, 1 = the first */
        Pos acc[COUNT_MAX]; int n_acc = 0;
        /* (q515) located: the search already found where this spiral passes from this anchor
         * (its first position that does): tried alone, the whole spiral only if it fails */
        for (int k = 0; k < env->n_hint && !result; k++) {
            const SsaSpot *h = &env->hint[k];
            if (h->node != cond_1idx || h->ax != at_x || h->az != at_z) continue;
            if (h->sig && h->sig != spot_sig(conds, n_conds, cond_1idx)) continue;
            if (places > 1 && !spiral_apart(c, acc, n_acc, h->x, h->z)) continue;
            env_push(env, cond_1idx, h->x, h->z);
            int all_ok = 1;
            for (int i = 0; i < n_children && all_ok; i++)
                if (!eval_node(env, conds, n_conds, caches, children[i], h->x, h->z))
                    all_ok = 0;
            if (all_ok) { acc[n_acc].x = h->x; acc[n_acc].z = h->z; result = ++n_acc >= places; }
        }
        if (!result) n_acc = 0;
        if (!result)
        while (1) {
#ifdef CB_ON
            if (spt) {                      /* (23/12) by tiles */
                int more;
                while ((more = spiral_next(&it, &gx, &gz)) && !spt_keep(env, spb, spt, &it, spt_w))
                    if (env->stop_flag && ((++spiral_guard & 4095) == 0) && *env->stop_flag) { more = 0; break; }
                if (!more) break;
            } else if (spb) {               /* (23/12) by groups: what the climate points leave of them */
                while (bk >= bn && !bend) {
                    for (bn = 0; bn < bsize; bn++)
                        if (!(use_cand ? (cand_k < env->cand_n
                                          ? (bx[bn] = env->cand_xz[2*cand_k], bz[bn] = env->cand_xz[2*cand_k+1],
                                             cand_k++, 1) : 0)
                                       : spiral_next(&it, &bx[bn], &bz[bn]))) { bend = 1; break; }
                    bk = 0; bsize = CB_N;
                    if (bn) {
                        uint64_t left = spb_filter(env, spb, bx, bz, bn, bn >= 64 ? ~0ULL : (1ULL << bn) - 1);
                        for (bn = 0; left; left &= left - 1, bn++) {
                            int i = __builtin_ctzll(left);
                            bx[bn] = bx[i]; bz[bn] = bz[i];
                        }
                    }
                    if (env->stop_flag && *env->stop_flag) { bend = 1; bn = 0; }
                }
                if (bk >= bn) break;
                gx = bx[bk]; gz = bz[bk]; bk++;
            } else
#endif
            if (!(use_cand ? (cand_k < env->cand_n
                           ? (gx = env->cand_xz[2*cand_k], gz = env->cand_xz[2*cand_k+1],
                              cand_k++, 1) : 0)
                        : spiral_next(&it, &gx, &gz))) break;
            /* Arrêt réactif : une spirale fine sur une grande zone peut itérer
             * des dizaines de milliers de points ; on vérifie le drapeau Stop
             * périodiquement pour ne pas bloquer l'arrêt sur une seule seed. */
            if (env->stop_flag && ((++spiral_guard & 63) == 0) && *env->stop_flag)
                break;
            if (n_acc && !spiral_apart(c, acc, n_acc, gx, gz)) continue;     /* (one place: counted once) */
            if (pc) {
                int32_t rx = (gx + pc->x1) >> 2, rz = (gz + pc->z1) >> 2;
                int ok = clim_point_decide(env, pc->climate_para, pc->climate_nmax, rx, rz,
                                           pvmin, pvmax, pc->climate_invert != 0);
                if (ok < 0) {
                    double p = sampleDoublePerlinScattered(&pdp, rx, 0, rz) * 10000.0;
                    ok = pc->climate_invert ? !(p > pvmin && p < pvmax) : (p >= pvmin && p <= pvmax);
                }
                if (!ok) {
                    if (ppf) {                  /* the profiler still sees it reached */
                        int q = pc->cond_idx - 1;
                        if (q >= 0 && q < MAX_CONDS && ppf->reach_stamp[q] != ppf->stamp) {
                            ppf->reach_stamp[q] = ppf->stamp; ppf->reached[q]++;
                        }
                    }
                    continue;
                }
            }
            env_push(env, cond_1idx, gx, gz);
            int all_ok = 1;
            for (int i = 0; i < n_children && all_ok; i++)
                if (!eval_node(env, conds, n_conds, caches, children[i], gx, gz))
                    all_ok = 0;
            if (all_ok && places == 1) { result = 1; spot_note(env, cond_1idx, at_x, at_z, gx, gz); break; }
            if (all_ok) {
                acc[n_acc].x = gx; acc[n_acc].z = gz;
                if (++n_acc >= places) { result = 1; break; }
            }
        }
#ifdef CB_ON
        if (spt) g_spt_level--;
#endif
        if (result && places > 1) {                      /* (q522) the first place stands for them all */
            int w = 0;
            for (int k = 0; k < env->n_spot; k++) if (env->spot[k].node != cond_1idx) env->spot[w++] = env->spot[k];
            env->n_spot = w;
            if (w + n_acc <= SPOT_MAX)
                for (int k = 0; k < n_acc; k++) {
                    SsaSpot *q = &env->spot[env->n_spot++];
                    q->node = cond_1idx; q->ax = at_x; q->az = at_z; q->x = acc[k].x; q->z = acc[k].z;
                }
            if (env->explain) {
                for (int k = w = 0; k < g_ring_n; k++) if (g_ring[k].node != cond_1idx) g_ring[w++] = g_ring[k];
                g_ring_n = w;
                for (int k = 0; k < n_acc && g_ring && g_ring_n < RING_REC_MAX; k++) {
                    RingRec q = { cond_1idx, k, acc[k].x, acc[k].z, 1 };
                    g_ring[g_ring_n++] = q;
                }
                env_push(env, cond_1idx, acc[0].x, acc[0].z);
                for (int i = 0; i < n_children; i++)
                    eval_node(env, conds, n_conds, caches, children[i], acc[0].x, acc[0].z);
            }
            env_push(env, cond_1idx, acc[0].x, acc[0].z);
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
        if (feat_version_ok(env->mc)) {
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
        if (env->mc < MC_1_18)                  /* (bio) 1.18+: ssa_biome_centers */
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
        int64_t bdisk[3] = { at_x, at_z, rmax_sq };
        int m = ssa_biome_centers(env, &caches[cond_1idx - 1], inst, want, r, c->biome_id,     /* (bio) */
                                  c->biome_min_size, c->biome_tolerance, rmax_sq ? bdisk : NULL,
                                  (c->biome_match_any & BIOME_SURFACE) != 0);
        if (m < 0)
        m = rmax_sq                             /* (18/12) inside the circle only */
              ? getBiomeCentersDisk(inst, NULL, want, &env->g, r, c->biome_id,
                                    c->biome_min_size, c->biome_tolerance, NULL, at_x, at_z, rmax_sq)
              : getBiomeCenters(inst, NULL, want, &env->g, r, c->biome_id,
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

#define CRUNCH_MAX_PAIRS 9               /* (18/12) continentalness: 9 non-zero octaves */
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
        if (active_idx >= CRUNCH_MAX_PAIRS) break;  /* (18/12) 9 pairs (was 6: continentalness has 9) */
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
        if (active_idx >= CRUNCH_MAX_PAIRS || n >= max_pairs) break;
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
    if (n > CRUNCH_MAX_PAIRS) n = CRUNCH_MAX_PAIRS;
    return n;
}

/* (18/12) the octave pairs a crunchiness condition can use (Python checks it) */
EXPORT int ssa_crunch_max_pairs(void) { return CRUNCH_MAX_PAIRS; }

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
        else if (ctype == CTYPE_FEATURE116 && !conds[i].exclude && conds[i].struct_type == 1 && env->mc < MC_1_18_2) {
            /* (10/10) 48 bits only: lakes of both indices (a superset). Not the
             * dungeons: one that generates shifts the later attempts of its
             * chunk, so the 48-bit attempts are no superset of them. */
            const SsaCond *c = &conds[i];
            if (!feat_version_ok(env->mc)) return 0;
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
    if (c->ctype == CTYPE_FEATURE116 && CLASSIFY_MC >= MC_1_18) return 0;      /* (22/12) the same */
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
        } else if (ct == CTYPE_LOGIC_OR || ct == CTYPE_LOGIC_NOT || ct == CTYPE_RING || ct == CTYPE_DISTANCE) {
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
                    else if (conds[j].ctype != CTYPE_LOGIC_OR && conds[j].ctype != CTYPE_RING && conds[j].ctype != CTYPE_DISTANCE &&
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
        case CTYPE_FEATURE116:      /* (22/12) 1.18+ lava lakes: ~0.1 ms a chunk */
            v = 50 + (c->struct_type == 1 && CLASSIFY_MC >= MC_1_18 ? 100 : 1500) * area_cells(c, 16); break;
        case CTYPE_RAVINE:          v = 2 + area_cells(c, 16) * (c->rav_mode ? 600.0 : 1.5); break;   /* (08/12) */    /* exact terrain: ~1.5 ms a chunk (10/10 bis) */
        case CTYPE_LOGIC_OR:        v = 0.2; break;
        case CTYPE_LOGIC_NOT:       v = 0.2; break;
        case CTYPE_DISTANCE:        v = 0.2; break;
        case CTYPE_RING:            v = 0.2; break;      /* + sizes × points × child (subtree) */
        case CTYPE_DIFFERENCE: {    /* (q532) two places, n × n samples each */
            double n = diff_grid(c);
            v = 2 * n * n * (c->climate_para < 0 ? 12 : 8);
            break;
        }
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
            v = 5 + 1.0 * n;
            break;
        }
        case CTYPE_FIRST_STRONGHOLD: v = 5; break;
        case CTYPE_HEIGHT:          v = c->rmax > 1 || c->x2 > c->x1 ? 80 : 15; break;       /* (23/12) */
        case CTYPE_SPIRAL:          v = 0.5; break;  /* + positions × child (subtree) */
        case CTYPE_BIOME_FILTER:
            /* (23/12) measured again: tiles of 64 cells */
            v = 12 + (c->biome_scale == 16 ? 0.006 : 0.025) * area_cells(c, c->biome_scale > 4 ? c->biome_scale : 4);
            break;
        case CTYPE_STRUCTURE_OW:    v = CLASSIFY_MC >= MC_1_18 ? 25 : 60; break;
        case CTYPE_STRUCTURE_NETHER:v = 60; break;
        case CTYPE_STRUCTURE_END:   v = 60; break;
        case CTYPE_BIOME_CENTER:
            v = 40 + 0.01 * area_cells(c, c->biome_scale > 0 ? c->biome_scale : 4);
            break;
        case CTYPE_BIOME_SAMPLE:    /* (23/12) about 4 / coverage samples say no, tens of µs for the first ones */
            v = 40 + 0.25 * (c->coverage > 0.008 ? 4 / c->coverage : 500);
            break;
        case CTYPE_SPAWN:           v = 3000; break;  /* getSpawn is very expensive */
        case CTYPE_STRONGHOLD:      v = CLASSIFY_MC >= MC_1_18 ? 1200 : 4000; break;  /* nextStronghold iterates rings */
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

static inline int cond_n_kids(const SsaEnv *env, const SsaCond *c) {
    int k = c->cond_idx;
    return (env->co && env->co->ready && k > 0 && k < KIDS_MAXN) ? env->co->n_kids[k] : 0;
}

/* a top-level structure WITH children (not excluded): testable alone */
static inline int struct_parent(const SsaEnv *env, const SsaCond *c) {
    return (c->ctype == CTYPE_STRUCTURE_OW || c->ctype == CTYPE_STRUCTURE_NETHER
            || c->ctype == CTYPE_STRUCTURE_END) && !c->exclude && cond_n_kids(env, c) > 0;
}

/* (17/12) the parent alone: at least the instances its children need (1, or its
 * instance count) — the same struct_collect as eval_node_impl, without the children */
static int parent_alone(SsaEnv *env, const SsaCond *conds, int n_conds, CondCache *caches, int i)
{
    const SsaCond *c = &conds[i];
    SsaProf *pf = env->prof;
    int pi = c->cond_idx - 1;
    if (pf && pi >= 0 && pi < MAX_CONDS && pf->reach_stamp[pi] != pf->stamp) {
        pf->reach_stamp[pi] = pf->stamp; pf->reached[pi]++;
    }
    uint64_t t0 = (pf && pf->timing) ? SSA_TICKS() : 0;
    int need = c->min_count <= 0 ? 1 : c->min_count;
    SsaPos sv = env->positions[0];
    env_push(env, 0, 0, 0);
    Pos first;
    int n = struct_collect(env, c, c->cond_idx, caches, 0, 0, &first, 1, need, NULL, NULL);
    env->positions[0] = sv;
    if (pf && pf->timing && pi >= 0 && pi < MAX_CONDS) pf->ticks[pi] += SSA_TICKS() - t0;
    return n < 0 || n >= need;          /* unknown structure: left to the full test */
}

static int test_seed_sorted_0(SsaEnv *env, const SsaCond *conds, int n_conds,
                                  CondCache *caches,
                                  const int *order, int n_order);
static int ssa_test_seed_sorted(SsaEnv *env, const SsaCond *conds, int n_conds,
                                  CondCache *caches,
                                  const int *order, int n_order)
{
    env->n_spot = 0;
    int ok = test_seed_sorted_0(env, conds, n_conds, caches, order, n_order);
    if (ok) hit_note(env, conds, n_conds);          /* (q515) */
    return ok;
}
static int test_seed_sorted_0(SsaEnv *env, const SsaCond *conds, int n_conds,
                                  CondCache *caches,
                                  const int *order, int n_order)
{
    /* (17/12) parents first: with 2+ top-level conditions that have children, the
     * structure parents are tested alone in pass 1, their subtrees in pass 1b */
    int pfirst = 0;
    if (g_parents_first && n_order >= 2) {
        int with_kids = 0, sp = 0;
        for (int oi = 0; oi < n_order; oi++) {
            const SsaCond *c = &conds[order[oi]];
            if (cond_n_kids(env, c) > 0) with_kids++;
            if (struct_parent(env, c)) sp++;
        }
        pfirst = with_kids >= 2 && sp > 0;
    }
    /* PASSE 1 (rapide) : toutes les conditions top-level SAUF les coûteuses
     * différables. Rejette la grande majorité des graines à faible coût.
     * (Façon cubiomes-viewer : PASS_FAST_48 saute les filtres biome lourds.) */
    for (int oi = 0; oi < n_order; oi++) {
        int i = order[oi];
        if (cond_deferrable(conds, n_conds, i)) continue;  /* → passe 2 */
        env_reset_positions_n(env, n_conds);
        if (pfirst && struct_parent(env, &conds[i])) {
            if (!parent_alone(env, conds, n_conds, caches, i))
                return 0;
            continue;                                       /* → passe 1b */
        }
        if (!eval_node(env, conds, n_conds, caches,
                         conds[i].cond_idx, 0, 0))
            return 0;
    }
    /* PASSE 1b : the structure parents with their children (same order) */
    if (pfirst) {
        for (int oi = 0; oi < n_order; oi++) {
            int i = order[oi];
            if (!struct_parent(env, &conds[i])) continue;
            env_reset_positions_n(env, n_conds);
            if (!eval_node(env, conds, n_conds, caches, conds[i].cond_idx, 0, 0))
                return 0;
        }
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

    static __thread CondCache caches[MAX_CONDS];     /* (q523) off the stack: 1 MB only on Windows */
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
EXPORT int ssa_has_from_origin(void) { return 1; }              /* (q519) */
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
EXPORT int ssa_ctype_distance(void)           { return CTYPE_DISTANCE; }
EXPORT int ssa_has_middle(void)               { return 1; }             /* (23/12) the distance gate's middle */
EXPORT int ssa_max_conds(void)                { return MAX_CONDS; }     /* (q523) */
EXPORT int ssa_has_spiral_count(void)         { return 1; }             /* (q522) */
EXPORT int ssa_ctype_ring(void)               { return CTYPE_RING; }
EXPORT int ssa_ctype_difference(void)         { return CTYPE_DIFFERENCE; }
EXPORT int ssa_has_gate_modes(void)           { return 1; }             /* (q532) OR: at most; rings: sizes */
/* (q532) the two values of a Difference condition (the UI): at (x, z) and at (rx, rz) */
EXPORT int ssa_difference(const SsaCond *c, int mc, int large, int64_t seed, int32_t x, int32_t z,
                          int32_t rx, int32_t rz, double *out)
{
    if (mc < MC_1_18) return 0;
    SsaEnv *env = (SsaEnv *)calloc(1, sizeof(SsaEnv));
    if (!env) return 0;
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
    out[0] = diff_value(env, c, x, z);
    out[1] = diff_value(env, c, rx, rz);
    free(env);
    return 1;
}
/* (q520) the rings' points of the seed explained last by this thread: (node, point, x, z, passed)
 * each; returns how many there are */
EXPORT int ssa_ring_points(int32_t *out, int cap)
{
    for (int k = 0; k < g_ring_n && k < cap; k++) memcpy(out + 5 * k, &g_ring[k], sizeof(RingRec));
    return g_ring_n;
}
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

    static __thread CondCache caches[MAX_CONDS];     /* (q523) off the stack: 1 MB only on Windows */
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
    static __thread CondCache caches[MAX_CONDS];     /* (q523) off the stack: 1 MB only on Windows */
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
                        uint8_t *out_reached, uint8_t *out_passed,
                        const SsaSpot *hint, int n_hint);

EXPORT int ssa_explain_seed(
        const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
        int32_t *out_xz, uint8_t *out_valid) {
    return explain_impl(conds, n_conds, mc, large, seed, out_xz, out_valid, NULL, NULL, NULL, 0);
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
EXPORT int ssa_end_city_has_ship_mc(int mc, uint64_t seed, int32_t x, int32_t z);
EXPORT int ssa_end_city_has_ship(uint64_t seed, int32_t x, int32_t z)
{
    return ssa_end_city_has_ship_mc(MC_NEWEST, seed, x, z);
}
EXPORT int ssa_end_city_has_ship_mc(int mc, uint64_t seed, int32_t x, int32_t z)      /* (q524) */
{
    Piece pieces[END_CITY_PIECES_MAX];
    int n = ssaEndCityPieces(pieces, mc, seed, x >> 4, z >> 4);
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
    if (g->mc <= MC_1_12) return ssaEndCityGroundOld(g, sn, blockX >> 4, blockZ >> 4, 32);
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
        n = ssaEndCityPieces(pc, mc, seed, x >> 4, z >> 4);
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
    return explain_impl(conds, n_conds, mc, large, seed, out_xz, out_valid, out_reached, out_passed, NULL, 0);
}

/* (q515) The same, starting from where the search saw the spirals pass (ssa_hit_spots): the
 * same positions, without going through the world again. Each spot is tested, never trusted;
 * a spiral without one, or whose spot fails, is gone through as usual. */
EXPORT int ssa_explain_seed_at(
        const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
        int32_t *out_xz, uint8_t *out_valid, uint8_t *out_reached, uint8_t *out_passed,
        const SsaSpot *spots, int n_spots) {
    return explain_impl(conds, n_conds, mc, large, seed, out_xz, out_valid, out_reached, out_passed,
                        spots, n_spots);
}

static int explain_impl(const SsaCond *conds, int n_conds, int mc, int large, int64_t seed,
                        int32_t *out_xz, uint8_t *out_valid,
                        uint8_t *out_reached, uint8_t *out_passed,
                        const SsaSpot *hint, int n_hint) {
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
    g_ring_n = 0;
    for (int k = 0; k < n_conds && !g_ring; k++)
        if (conds[k].ctype == CTYPE_RING || (conds[k].ctype == CTYPE_SPIRAL && conds[k].min_count > 1)) g_ring = (RingRec *)malloc(sizeof(RingRec) * RING_REC_MAX);
    env->hint = hint; env->n_hint = hint ? n_hint : 0;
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

        static __thread CondCache caches[MAX_CONDS];     /* (q523) off the stack: 1 MB only on Windows */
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
            env.current_dim = -2;          /* (17/12) applySeed on demand, as INC (the mansion's
                                              * climate pre-test may make it needless) */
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

/* (17/12) the order the engine tests the conditions in (the list shows it): for each
 * condition of the array, its rank among its siblings (top level: among the top-level
 * conditions), 0-based; -1 for a condition outside the tree. Cheapest first or the
 * list order, as ssa_set_cost_order. Returns 1, 0 on error. */
EXPORT int ssa_eval_order(const SsaCond *conds, int n_conds, int *rank_out)
{
    if (!conds || !rank_out || n_conds <= 0 || n_conds > MAX_CONDS) return 0;
    for (int i = 0; i < n_conds; i++) rank_out[i] = -1;
    ChildOrderCache *co = child_order_new(conds, n_conds);
    if (!co) return 0;
    int idxs[MAX_CONDS]; int64_t costs[MAX_CONDS]; int n_top = 0;
    for (int i = 0; i < n_conds; i++)
        if (conds[i].parent_idx == 0 && conds[i].cond_idx > 0) {
            idxs[n_top] = i; costs[n_top] = order_cost(conds, n_conds, conds[i].cond_idx); n_top++;
        }
    for (int a = 1; a < n_top; a++) {           /* the same stable sort as the search */
        int ia = idxs[a]; int64_t ca = costs[a]; int b = a - 1;
        while (b >= 0 && costs[b] > ca) { idxs[b+1] = idxs[b]; costs[b+1] = costs[b]; b--; }
        idxs[b+1] = ia; costs[b+1] = ca;
    }
    for (int r = 0; r < n_top; r++) rank_out[idxs[r]] = r;
    for (int p = 1; p < KIDS_MAXN; p++)
        for (int k = 0; k < co->n_kids[p]; k++) {
            int ci = co->kids[p][k];
            for (int i = 0; i < n_conds; i++)
                if (conds[i].cond_idx == ci) { rank_out[i] = k; break; }
        }
    free(co);
    return 1;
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
