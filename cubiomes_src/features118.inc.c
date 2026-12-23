/* features118.inc.c — (22/12) the dungeons and lava lakes of 1.18+ (included by session_engine.c).
 *
 * The features of one chunk that really generate, each chunk decorated alone (as the map does):
 *   step 1  lake_lava_underground (index 0: 1 in 9, y uniform 0..319, down to the first block that is not
 *           air within 32, at least 5 under the ocean floor), lake_lava_surface (index 1: 1 in 200, on the
 *           WORLD_SURFACE_WG height), then the biome filter (deep_dark has none) and LakeFeature: the
 *           same rules in every world3d_<version>.json.gz (1.18.2 -> 26.4). The box starts at the spot
 *           (≤ 1.21.11) or 8 blocks before it on x and z (26.1+).
 *   step 2  the chunk's amethyst geode (1 in 24)
 *   step 3  its mineshafts, then monster_room (index 2, 10 tries, y 0..319) and monster_room_deep
 *           (index 3, 4 tries, y -58..-1).
 * Same results as prefeatures118.py / dungeon_loot.area for the dungeons, and as deco.py (checked block by
 * block against servers) for the lakes. The terrain comes from the terrain library, by layers of 8 blocks:
 * only those an attempt reads. The geode and the mineshafts are only built when an attempt touches them.
 *
 * Not modelled: what the neighbours decorated before (a lake or a dungeon that reaches into the chunk), a
 * village's own ground, icebergs, the cavern an ancient city opens around it (1.19+): the features under
 * y 0 within 8 chunks of one get flag 32 (uncertain). */

/* ── the terrain library's functions ── */
typedef int (*f8_dungeon_fn)(uint8_t **, int, int, uint32_t, uint32_t, uint64_t *, int, int, int, int64_t *);
typedef int (*f8_geode_fn)(const int32_t *, const double *, int, int, int, int, const int *, int, const int *,
                           int, int, double, int32_t *, double *, double *, int);
typedef int (*f8_piece_fn)(uint8_t *, const uint8_t *, int16_t *, int, int, int, const int *, int, int, int,
                           const int *, int, uint64_t *, int64_t *, int *, int *, int *, int);
static f8_dungeon_fn F8_DUNGEON = NULL;
static f8_geode_fn F8_GEODE = NULL;
static f8_piece_fn F8_PIECE = NULL;
EXPORT void ssa_set_terrain_feats(void *dungeon, void *geode, void *piece)
{
    F8_DUNGEON = (f8_dungeon_fn)dungeon; F8_GEODE = (f8_geode_fn)geode; F8_PIECE = (f8_piece_fn)piece;
}

/* 1: the box is rock everywhere (the terrain alone, no block computed); 0: unknown */
typedef int (*f8_solid_fn)(void *, int, int, int, int, int, int);
typedef int (*f8_box_fn)(void *, int, int, int, int, int, int, uint8_t *);
typedef int (*f8_air_fn)(void *, int, int, int);
static f8_solid_fn F8_BOXSOLID = NULL;
static f8_box_fn F8_BOX = NULL;                  /* the blocks of a small box */
static f8_air_fn F8_HIGHAIR = NULL;              /* 1: this block is air for sure */
EXPORT void ssa_set_terrain_solid(void *solid, void *box, void *air)
{
    F8_BOXSOLID = (f8_solid_fn)solid; F8_BOX = (f8_box_fn)box; F8_HIGHAIR = (f8_air_fn)air;
}

enum { F8_AIR = 1, F8_WATER = 2, F8_LAVA = 3 };
#define F8_SIZE (384 * 256)
#define F8_SOLID ((1u<<0)|(1u<<4)|(1u<<5)|(1u<<6)|(1u<<11)|(1u<<12)|(1u<<13)|(1u<<14)|(0xFu<<15))  /* prefeatures118 */
#define F8_CANNOT ((1u<<11)|(1u<<14))
#define F8_NC 40

typedef struct { int mc, cx, cz, large; uint64_t seed, have; uint32_t used; uint8_t *b; } F8Chunk;
typedef struct {
    int ok, mc, large, g_ok, gn_ok;
    uint64_t seed, da, db;                       /* setDecorationSeed's two factors */
    void *ctx;
    Generator g;
    int32_t perm[512]; double off[6];            /* the geodes' noise */
} F8Ctx;
static __thread F8Ctx F8;
static __thread F8Chunk F8C[F8_NC];
static __thread uint32_t F8_TICK;

static inline int f8_next(Xoroshiro *r, int bits) { return (int)(int64_t)(xNextLong(r) >> (64 - bits)); }
static int f8_int(Xoroshiro *r, int n)
{
    int m = n - 1;
    if ((n & m) == 0) return (int)(((int64_t)n * f8_next(r, 31)) >> 31);
    for (;;) {
        int u = f8_next(r, 31), v = u % n;
        if ((int64_t)u - v + m < ((int64_t)1 << 31)) return v;
    }
}
static inline float f8_float(Xoroshiro *r) { return (float)f8_next(r, 24) * 5.9604645E-8f; }
static inline double f8_double(Xoroshiro *r)
{
    int64_t a = f8_next(r, 26);
    int64_t b = f8_next(r, 27);
    return (double)((a << 27) + b) * 1.1102230246251565E-16;
}
static int64_t f8_long(Xoroshiro *r)
{
    int32_t a = (int32_t)(uint32_t)(xNextLong(r) >> 32), b = (int32_t)(uint32_t)(xNextLong(r) >> 32);
    return (int64_t)((uint64_t)(int64_t)a << 32) + (int64_t)b;
}

static void f8_seed(int mc, uint64_t seed)           /* its random only */
{
    int lg = tf_large();
    if (F8.ok && F8.mc == mc && F8.seed == seed && F8.large == lg) return;
    Xoroshiro r;
    xSetSeed(&r, seed);
    F8.da = (uint64_t)f8_long(&r) | 1; F8.db = (uint64_t)f8_long(&r) | 1;
    F8.ok = 1; F8.mc = mc; F8.seed = seed; F8.large = lg; F8.g_ok = F8.gn_ok = 0;
}
static int f8_begin(int mc, uint64_t seed)           /* … and its terrain */
{
    if (!(F8.ctx = tf_ctx(mc, seed))) return 0;
    f8_seed(mc, seed);
    return 1;
}
static void f8_rng(Xoroshiro *r, int cx, int cz, int index, int step)
{
    uint64_t d = (((uint64_t)(int64_t)(cx << 4) * F8.da) + ((uint64_t)(int64_t)(cz << 4) * F8.db)) ^ F8.seed;
    xSetSeed(r, d + (uint64_t)index + 10000u * (uint64_t)step);
}
static int f8_biome(int scale, int x, int y, int z)
{
    if (!F8.g_ok) {
        setupGenerator(&F8.g, F8.mc, F8.large ? LARGE_BIOMES : 0);
        applySeed(&F8.g, DIM_OVERWORLD, F8.seed);
        F8.g_ok = 1;
    }
    return getBiomeAt(&F8.g, scale, x, y, z);
}

/* chunk (cx, cz) before any decoration, with at least the 8-block layers `mask` (NULL: no terrain) */
static const uint8_t *f8_layers(int cx, int cz, uint64_t mask, uint64_t *have)
{
    F8Chunk *e = NULL, *old = &F8C[0];
    for (int i = 0; i < F8_NC; i++) {
        F8Chunk *c = &F8C[i];
        if (c->b && c->have && c->cx == cx && c->cz == cz && c->seed == F8.seed && c->mc == F8.mc && c->large == F8.large) {
            e = c; break;
        }
        if (c->used < old->used) old = c;
    }
    if (!e) {
        e = old;
        if (!e->b && !(e->b = (uint8_t *)malloc(F8_SIZE))) return NULL;
        e->have = 0; e->cx = cx; e->cz = cz; e->seed = F8.seed; e->mc = F8.mc; e->large = F8.large;
    }
    e->used = ++F8_TICK;
    uint64_t miss = mask & ~e->have;
    if (miss) {
        int dummy = 0;
        if (TF_BANDS) { if (TF_BANDS(F8.ctx, cx, cz, &dummy, 0, e->b, 0, miss) < 0) { e->have = 0; return NULL; } }
        else { if (TF_CHUNK(F8.ctx, cx, cz, &dummy, 0, e->b, 0) < 0) { e->have = 0; return NULL; } miss = (1ULL << 48) - 1; }
        e->have |= miss;
    }
    if (have) *have = e->have;
    return e->b;
}
/* ── lava lakes ── */
typedef struct { int n, ox[2], oy[2], oz[2]; uint8_t s[2][2048]; } F8Lakes;
static inline int f8_lake_edge(const uint8_t *s, int a, int b, int c)
{
#define G_(A, B, C) s[((A) * 16 + (B)) * 8 + (C)]
    return !G_(a, b, c) && ((a < 15 && G_(a + 1, b, c)) || (a > 0 && G_(a - 1, b, c)) || (b < 15 && G_(a, b + 1, c)) ||
                            (b > 0 && G_(a, b - 1, c)) || (c < 7 && G_(a, b, c + 1)) || (c > 0 && G_(a, b, c - 1)));
#undef G_
}
/* the few surface rules that matter to a lake on the ground: the swamps' water at y 62 (mangrove: 60-62), the
   powder snow of the snowy slopes and groves (not solid), the pillars of the eroded badlands */
enum { SN_SWAMP, SN_POWDER, SN_BSURF, SN_PILLAR, SN_ROOF, SN_N };
static __thread struct { int ok; uint64_t seed; DoublePerlinNoise d[SN_N]; PerlinNoise oct[SN_N][8]; } F8N;
static double f8_noise(int i, double x, double z)
{
    static const uint64_t MD[SN_N][2] = {{0xc7afe50ddb0bafd7ULL, 0x13a4f289e298db6aULL}, {0x7520c0b89fe4562fULL, 0x62ed8c50c818845dULL},
        {0xfcf6fc6970f25434ULL, 0x734c6bec840906c7ULL}, {0xbb4375a497aa6bbcULL, 0x2f58a6a3242fc1ddULL}, {0x6c2ff8dd7d6714afULL, 0x3f5f14fd315e519dULL}};
    static const int FIRST[SN_N] = {-2, -6, -6, -2, -8}, LEN[SN_N] = {1, 4, 3, 4, 1};
    static const double AMP[4] = {1.0, 1.0, 1.0, 1.0};
    if (F8N.seed != F8.seed) { F8N.seed = F8.seed; F8N.ok = 0; }
    if (!((F8N.ok >> i) & 1)) {
        Xoroshiro r, q;
        xSetSeed(&r, F8.seed);
        uint64_t lo = xNextLong(&r), hi = xNextLong(&r);
        q.lo = lo ^ MD[i][0]; q.hi = hi ^ MD[i][1];
        xDoublePerlinInit(&F8N.d[i], &q, F8N.oct[i], AMP, FIRST[i], LEN[i], -1);
        F8N.ok |= 1 << i;
    }
    return sampleDoublePerlin(&F8N.d[i], x, 0, z);
}
/* the top y of the badlands pillar on column (x, z), -1000: none */
static int f8_pillar(int x, int z)
{
    double a = fabs(f8_noise(SN_BSURF, x, z) * 8.25), b = f8_noise(SN_PILLAR, x * 0.2, z * 0.2) * 15.0;
    double p = a < b ? a : b;
    if (p <= 0.0) return -1000;
    double r = ceil(fabs(f8_noise(SN_ROOF, x * 0.75, z * 0.75) * 1.5) * 50.0) + 24.0, q = p * p * 2.5;
    return (int)floor(64.0 + (q < r ? q : r));
}
/* the box x0.., y0.., z0.. of the ground (n × ny × n blocks, codes of cv_box) as the surface rules leave it */
static void f8_surface(uint8_t *b, int x0, int y0, int z0, int n, int ny)
{
#define B_(X, Y, Z) b[((Y) * n + (Z)) * n + (X)]
    for (int c = 0; c < n; c++) for (int a = 0; a < n; a++) {
        int x = x0 + a, z = z0 + c, bio = -1;
        for (int k = ny - 2; k >= 0; k--) {
            if (B_(a, k, c) != 0 || B_(a, k + 1, c) != F8_AIR) continue;      /* a floor under air */
            int y = y0 + k;
            if (bio < 0) bio = f8_biome(1, x, y, z);
            if (y <= 62 && y >= (bio == swamp ? 62 : bio == mangrove_swamp ? 60 : 99) && f8_noise(SN_SWAMP, x, z) >= 0.0)
                B_(a, k, c) = F8_WATER;
            else if (bio == snowy_slopes || bio == grove) {
                double v = f8_noise(SN_POWDER, x, z);
                if (v >= 0.35 && v <= 0.6) B_(a, k, c) = 4;                     /* powder snow: neither solid nor fluid */
            }
        }
        if (y0 + ny > 64 && f8_biome(1, x, y0 + ny - 1, z) == eroded_badlands) {
            int t = f8_pillar(x, z);
            for (int k = 0; k < ny; k++) if (B_(a, k, c) == F8_AIR && y0 + k <= t) B_(a, k, c) = 0;
        }
    }
#undef B_
}
/* the WORLD_SURFACE_WG height of a column after the carvers: its highest block that is not air + 1 */
static int f8_top(int x, int z)
{
    uint8_t b[16];
    for (int y = TF_SURF(F8.ctx, x, z); y >= -64; y -= 16) {
        int lo = y - 15 < -64 ? -64 : y - 15;
        if (!F8_BOX(F8.ctx, x, lo, z, x, y, z, b)) return -64;
        for (int k = y - lo; k >= 0; k--) if (b[k] != F8_AIR) return lo + k + 1;
    }
    return -64;
}
/* is there a solid block at y or above in the column (OCEAN_FLOOR_WG > y)? */
static int f8_under(int x, int y, int z)
{
    uint8_t b[24];
    for (; y <= 319; y += 24) {
        int hi = y + 23 > 319 ? 319 : y + 23;
        if (F8_HIGHAIR(F8.ctx, x, y, z) && y > TF_SOLID(F8.ctx, x, z)) return 0;
        if (!F8_BOX(F8.ctx, x, y, z, x, hi, z, b)) return 0;
        for (int k = 0; k <= hi - y; k++) if (b[k] == 0) return 1;
    }
    return 0;
}

__attribute__((optimize("fp-contract=off")))
static int f8_lake_place(F8Lakes *lk, Xoroshiro *r, int x, int y, int z, int ground)
{
    if (y <= -64 + 4) return 0;
    int h = F8.mc >= MC_26_1 ? 8 : 0;
    x -= h; z -= h; y -= 4;
    uint8_t *s = lk->s[lk->n];
    memset(s, 0, 2048);
    int n = f8_int(r, 4) + 4;
    for (int i = 0; i < n; i++) {
        double xr = f8_double(r) * 6.0 + 3.0, yr = f8_double(r) * 4.0 + 2.0, zr = f8_double(r) * 6.0 + 3.0;
        double xp = f8_double(r) * (16.0 - xr - 2.0) + 1.0 + xr / 2.0;
        double yp = f8_double(r) * (8.0 - yr - 4.0) + 2.0 + yr / 2.0;
        double zp = f8_double(r) * (16.0 - zr - 2.0) + 1.0 + zr / 2.0;
        for (int a = 1; a < 15; a++) for (int b = 1; b < 15; b++) for (int c = 1; c < 7; c++) {
            double u = (a - xp) / (xr / 2.0), v = (c - yp) / (yr / 2.0), w = (b - zp) / (zr / 2.0);
            double q = u * u + v * v;
            q = q + w * w;
            if (q < 1.0) s[(a * 16 + b) * 8 + c] = 1;
        }
    }
    uint8_t t[16 * 16 * 9];
    if (y < -64 || y + 8 > 319 || !F8_BOX(F8.ctx, x, y, z, x + 15, y + 8, z + 15, t)) return 0;
    if (ground) f8_surface(t, x, y, z, 16, 9);
    for (int a = 0; a < 16; a++) for (int b = 0; b < 16; b++) for (int c = 0; c < 8; c++) {
        if (!f8_lake_edge(s, a, b, c)) continue;
        int v = t[(c * 16 + b) * 16 + a];
        if (lk->n) {                                             /* the chunk's first lake is there */
            int i = x + a - lk->ox[0], k = z + b - lk->oz[0], j = y + c - lk->oy[0];
            if (i >= 0 && i < 16 && k >= 0 && k < 16 && j >= 0 && j < 8 && lk->s[0][(i * 16 + k) * 8 + j])
                v = j >= 4 ? F8_AIR : F8_LAVA;
        }
        if (c >= 4 ? (v == F8_WATER || v == F8_LAVA) : (v != 0 && v != F8_LAVA)) return 0;
    }
    lk->ox[lk->n] = x; lk->oy[lk->n] = y; lk->oz[lk->n] = z;
    lk->n++;
    return 1;
}

/* the lava lakes chunk (cx, cz) places; lk (may be NULL): their shapes */
static int f8_lakes(int cx, int cz, SsaFeat *out, int cap, F8Lakes *lk)
{
    static __thread F8Lakes L;
    if (!lk) lk = &L;
    lk->n = 0;
    int n = 0;
    for (int k = 0; k < 2; k++) {
        Xoroshiro r;
        f8_rng(&r, cx, cz, k, 1);
        if (!(f8_float(&r) < (k ? 1.0f / 200.0f : 1.0f / 9.0f))) continue;
        int x = f8_int(&r, 16) + (cx << 4), z = f8_int(&r, 16) + (cz << 4), y;
        if (k == 0) {
            y = f8_int(&r, 320);
            /* from above the ground, the first block found is the ground itself: never 5 under it */
            if (F8_HIGHAIR(F8.ctx, x, y, z)) continue;
            uint8_t b[33];
            if (!F8_BOX(F8.ctx, x, y - 32, z, x, y, z, b)) continue;
            int i = 32;
            while (i >= 0 && b[i] == F8_AIR) i--;
            y += i - 32;
            if (i < 0 || !f8_under(x, y + 4, z)) continue;
        } else {
            y = f8_top(x, z);
            if (y > 60 && f8_biome(1, x, y, z) == eroded_badlands) { int t = f8_pillar(x, z); if (t + 1 > y) y = t + 1; }
            if (y <= -64) continue;
        }
        if (F8.mc >= MC_1_19_2 && y < 64 && f8_biome(1, x, y, z) == deep_dark) continue;
        if (!f8_lake_place(lk, &r, x, y, z, k || y > 55)) continue;
        if (n < cap) {
            SsaFeat *f = &out[n++];
            int j = lk->n - 1;
            f->kind = 1; f->ox = lk->ox[j]; f->oy = lk->oy[j]; f->oz = lk->oz[j];
            f->x = f->ox + 8; f->z = f->oz + 8; f->y = f->oy + 3;
            f->sx = f->sz = 16; f->flags = (k ? 1 : 0) | 16;
        }
    }
    return n;
}

/* ── the 3 × 3 chunks being decorated ── */
typedef struct { int cx, cz; uint64_t have[9]; uint8_t *b[9]; } F8W;
static __thread uint8_t *F8_BUF;

static int f8w_begin(F8W *w, int cx, int cz)
{
    if (!F8_BUF && !(F8_BUF = (uint8_t *)malloc(10 * F8_SIZE))) return 0;
    w->cx = cx; w->cz = cz;
    for (int i = 0; i < 9; i++) { w->have[i] = 0; w->b[i] = F8_BUF + i * F8_SIZE; }
    return 1;
}
static int f8w_need(F8W *w, int i, uint64_t mask)
{
    uint64_t miss = mask & ~w->have[i];
    if (!miss) return 1;
    const uint8_t *s = f8_layers(w->cx + i % 3 - 1, w->cz + i / 3 - 1, mask, NULL);
    if (!s) return 0;
    for (int b = 0; b < 48; b++) if ((miss >> b) & 1) memcpy(w->b[i] + b * 2048, s + b * 2048, 2048);
    w->have[i] |= miss;
    return 1;
}
static int f8w_box(F8W *w, int x0, int y0, int z0, int x1, int y1, int z1)
{
    if (y0 < -64) y0 = -64;
    if (y1 > 319) y1 = 319;
    if (y0 > y1) return 1;
    uint64_t m = 0;
    for (int b = (y0 + 64) >> 3; b <= (y1 + 64) >> 3; b++) m |= 1ULL << b;
    for (int X = x0 >> 4; X <= x1 >> 4; X++) for (int Z = z0 >> 4; Z <= z1 >> 4; Z++) {
        int i = X - w->cx + 1, k = Z - w->cz + 1;
        if (i >= 0 && i < 3 && k >= 0 && k < 3 && !f8w_need(w, k * 3 + i, m)) return 0;
    }
    return 1;
}
static uint8_t *f8w_at(F8W *w, int x, int y, int z)
{
    int i = (x >> 4) - w->cx + 1, k = (z >> 4) - w->cz + 1;
    if (y < -64 || y > 319 || i < 0 || i > 2 || k < 0 || k > 2) return NULL;
    if (!f8w_need(w, k * 3 + i, 1ULL << ((y + 64) >> 3))) return NULL;
    return w->b[k * 3 + i] + ((((y + 64) << 4) | (z & 15)) << 4 | (x & 15));
}
static inline int f8w_get(F8W *w, int x, int y, int z) { uint8_t *p = f8w_at(w, x, y, z); return p ? *p : F8_AIR; }
static inline void f8w_set(F8W *w, int x, int y, int z, int v)
{ uint8_t *p = f8w_at(w, x, y, z); if (p && *p != 11 && *p != 14) *p = (uint8_t)v; }

/* ── the amethyst geode (prefeatures118._geode) ── */
static void f8_improved(uint64_t seed, int32_t *p, double *off)
{
    uint64_t r;
    setSeed(&r, seed);
    for (int i = 0; i < 3; i++) off[i] = nextDouble(&r) * 256.0;
    for (int i = 0; i < 256; i++) p[i] = i;
    for (int i = 0; i < 256; i++) { int j = nextInt(&r, 256 - i); int32_t t = p[i]; p[i] = p[i + j]; p[i + j] = t; }
}
static int f8_geode_at(int cx, int cz, Xoroshiro *r, int *x, int *y, int *z)
{
    f8_rng(r, cx, cz, 2, 2);
    if (!(f8_float(r) < 1.0f / 24.0f)) return 0;
    *x = f8_int(r, 16) + (cx << 4); *z = f8_int(r, 16) + (cz << 4); *y = f8_int(r, 89) - 58;
    return 1;
}
__attribute__((optimize("fp-contract=off")))
static void f8_geode(F8W *w, Xoroshiro *r, int ox, int oy, int oz)
{
    if (!F8.gn_ok) {
        uint64_t s;
        setSeed(&s, F8.seed);
        int32_t h = 0;
        for (const char *c = "octave_-4"; *c; c++) h = (int32_t)(31u * (uint32_t)h + (uint32_t)*c);
        uint64_t f1 = nextLong(&s), f2;
        f8_improved((uint64_t)(int64_t)h ^ f1, F8.perm, F8.off);
        f2 = nextLong(&s);
        f8_improved((uint64_t)(int64_t)h ^ f2, F8.perm + 256, F8.off + 3);
        F8.gn_ok = 1;
    }
    int npts = f8_int(r, 2) + 3;
    double d13 = npts / 6.0, d18 = 1.0 / sqrt(1.7), d20 = 1.0 / sqrt(2.2 + d13), d22 = 1.0 / sqrt(3.2 + d13);
    double d24 = 1.0 / sqrt(4.2 + d13), d26 = 1.0 / sqrt(2.0 + f8_double(r) / 2.0 + (npts > 3 ? d13 : 0.0));
    int crack = f8_float(r) < 0.95f, bad = 0, pts[16], cps[9], ncp = 0;
    for (int i = 0; i < npts; i++) {
        int a = f8_int(r, 3) + 4, b = f8_int(r, 3) + 4, c = f8_int(r, 3) + 4;
        pts[4 * i] = ox + a; pts[4 * i + 1] = oy + b; pts[4 * i + 2] = oz + c;
        int st = f8w_get(w, ox + a, oy + b, oz + c);
        if ((st == F8_AIR || st == F8_WATER || st == F8_LAVA) && ++bad > 1) return;
        pts[4 * i + 3] = f8_int(r, 2) + 1;
    }
    if (crack) {
        int k = f8_int(r, 4), m = npts * 2 + 1, X = ox + ((k == 0 || k == 2) ? m : 0), Z = oz + ((k == 1 || k == 2) ? m : 0);
        static const int DY[3] = {7, 5, 1};
        for (int i = 0; i < 3; i++) { cps[3 * i] = X; cps[3 * i + 1] = oy + DY[i]; cps[3 * i + 2] = Z; }
        ncp = 3;
    }
    enum { CAP = 33 * 33 * 33 };
    static __thread int32_t *hit = NULL;
    static __thread double *sv, *cv;
    if (!hit) {
        hit = (int32_t *)malloc(CAP * sizeof(int32_t)); sv = (double *)malloc(2 * CAP * sizeof(double)); cv = sv + CAP;
    }
    int n = F8_GEODE(F8.perm, F8.off, ox, oy, oz, npts, pts, ncp, cps, F8.mc <= MC_1_19_2, 0, d24, hit, sv, cv, CAP);
    int (*bud)[3] = (int (*)[3])malloc((size_t)(n + 1) * sizeof(int[3]));
    int nb = 0;
    for (int i = 0; i < n; i++) {
        int X = ox - 16 + hit[i] % 33, Y = oy - 16 + hit[i] / 33 % 33, Z = oz - 16 + hit[i] / 1089, v;
        double s = sv[i];
        if ((crack && cv[i] >= d26 && s < d18) || s >= d18) v = F8_AIR;
        else if (s >= d20) {
            int alt = f8_float(r) < 0.083f;
            v = alt ? 16 : 15;
            if (alt && f8_float(r) < 0.35f && bud) { bud[nb][0] = X; bud[nb][1] = Y; bud[nb][2] = Z; nb++; }
        } else v = s >= d22 ? 17 : 18;
        f8w_set(w, X, Y, Z, v);
    }
    static const int D[6][3] = {{0,-1,0},{0,1,0},{0,0,-1},{0,0,1},{-1,0,0},{1,0,0}};
    for (int i = 0; i < nb; i++) {
        f8_int(r, 4);
        for (int d = 0; d < 6; d++) {
            int X = bud[i][0] + D[d][0], Y = bud[i][1] + D[d][1], Z = bud[i][2] + D[d][2], v = f8w_get(w, X, Y, Z);
            if (v == F8_AIR || v == F8_WATER) { f8w_set(w, X, Y, Z, 19); break; }
        }
    }
    free(bud);
}

/* ── mineshafts (mineshaft118.py) ── */
enum { F8_MS = 64 };
static __thread struct { int ok, cx, cz, dbl, mc, large; uint64_t seed; int type; Ms116Start s; } F8M[F8_MS];
static int f8_surf_h(void *ctx, int x, int z) { return TF_SURF(ctx, x, z) + 1; }
static int f8_is_mesa(int b) { return b == badlands || b == wooded_badlands_plateau || b == eroded_badlands; }

/* the start of chunk (cx, cz) — a frequency hit — or NULL; *type 1 normal, 2 mesa */
static const Ms116Start *f8_ms_start(int cx, int cz, int *type)
{
    int k = (int)(((uint32_t)cx * 31u + (uint32_t)cz * 17u) % F8_MS), dbl = F8.mc >= MC_1_19_2;
    if (!(F8M[k].ok && F8M[k].cx == cx && F8M[k].cz == cz && F8M[k].seed == F8.seed && F8M[k].mc == F8.mc &&
          F8M[k].large == F8.large)) {
        if (F8M[k].ok && F8M[k].type) ms116_start_free(&F8M[k].s);
        F8M[k].ok = 0; F8M[k].type = 0;
        Ms116Start *s = &F8M[k].s;
        if (!ms118_start_normal(F8.seed, cx, cz, dbl, s)) return NULL;
        int t = 1, b = f8_biome(4, ((cx << 4) + 8) >> 2, floordiv32(s->p[0].bb.y0, 4), (cz << 4) >> 2);
        if (f8_is_mesa(b)) {
            ms116_start_free(s);
            if (!ms118_start_mesa(F8.seed, cx, cz, dbl, f8_surf_h, F8.ctx, s)) return NULL;
            b = f8_biome(4, ((cx << 4) + 8) >> 2, floordiv32(s->p[0].bb.y0, 4), (cz << 4) >> 2);
            t = f8_is_mesa(b) ? 2 : 0;
        } else if (b == deep_dark && F8.mc >= MC_1_19_2) t = 0;
        if (!t) ms116_start_free(s);
        F8M[k].ok = 1; F8M[k].cx = cx; F8M[k].cz = cz; F8M[k].seed = F8.seed; F8M[k].mc = F8.mc;
        F8M[k].large = F8.large; F8M[k].type = t;
    }
    *type = F8M[k].type;
    return *type ? &F8M[k].s : NULL;
}

typedef struct { int n, cx[24], cz[24], type[24]; } F8Reach;
/* the starts whose box reaches chunk (cx, cz), scanned x then z; returns 1 when a piece does */
static int f8_ms_reach(int cx, int cz, F8Reach *q)
{
    q->n = 0;
    int any = 0;
    int32_t hit[2 * 64];
    int m = ssa_mineshaft_candidates(F8.seed, cx - 8, cz - 8, cx + 8, cz + 8, hit, 64);
    int x0 = cx << 4, z0 = cz << 4;
    for (int i = 0; i < m && q->n < 24; i++) {
        int t;
        const Ms116Start *s = f8_ms_start(hit[2 * i], hit[2 * i + 1], &t);
        if (!s || !(s->bb.x1 >= x0 && s->bb.x0 <= x0 + 15 && s->bb.z1 >= z0 && s->bb.z0 <= z0 + 15)) continue;
        q->cx[q->n] = hit[2 * i]; q->cz[q->n] = hit[2 * i + 1]; q->type[q->n] = t; q->n++;
        for (int p = 0; p < s->n && !any; p++) {
            const Ms116Box *b = &s->p[p].bb;
            any = b->x1 >= x0 && b->x0 <= x0 + 15 && b->z1 >= z0 && b->z0 <= z0 + 15;
        }
    }
    return any;
}
/* does an attempt's box touch what those mineshafts may change in the chunk? (their pieces, the logs under
   them and the chains over them) */
static int f8_ms_touch(const F8Reach *q, int x0, int y0, int z0, int x1, int y1, int z1)
{
    for (int i = 0; i < q->n; i++) {
        int t;
        const Ms116Start *s = f8_ms_start(q->cx[i], q->cz[i], &t);
        if (!s) continue;
        for (int p = 0; p < s->n; p++) {
            const Ms116Box *b = &s->p[p].bb;
            if (b->x1 >= x0 && b->x0 <= x1 && b->z1 >= z0 && b->z0 <= z1 && y1 >= b->y0 - 24 &&
                y0 <= (b->y1 > b->y0 + 54 ? b->y1 : b->y0 + 54)) return 1;
        }
    }
    return 0;
}
/* fastutil's LongOpenHashSet order (32 slots: up to 23 references) */
static int f8_ref_order(const int *cx, const int *cz, int n, int *ord)
{
    int tab[32], m = 0;
    for (int i = 0; i < 32; i++) tab[i] = -1;
    int null = -1;
    for (int i = 0; i < n; i++) {
        uint64_t k = (uint64_t)(uint32_t)cx[i] | ((uint64_t)(uint32_t)cz[i] << 32);
        if (!k) { null = i; continue; }
        uint64_t h = k * 0x9E3779B97F4A7C15ULL;
        h ^= h >> 32;
        uint32_t p = (uint32_t)(h ^ (h >> 16)) & 31;
        while (tab[p] >= 0) p = (p + 1) & 31;
        tab[p] = i;
    }
    if (null >= 0) ord[m++] = null;
    for (int p = 31; p >= 0; p--) if (tab[p] >= 0) ord[m++] = tab[p];
    return m;
}
static int f8_mid(int a, int b) { return floordiv32(a + b, 2); }
static int f8_mineshafts(F8W *w, const F8Reach *q)
{
    int cx = w->cx, cz = w->cz, x0 = cx << 4, z0 = cz << 4;
    if (!f8w_need(w, 4, (1ULL << 48) - 1)) return 0;
    uint8_t *orig = F8_BUF + 9 * F8_SIZE;
    memcpy(orig, w->b[4], F8_SIZE);
    int16_t top[256];
    for (int i = 0; i < 256; i++) top[i] = -32768;
    for (int t = 1; t <= 2; t++) {
        int kx[24], kz[24], n = 0, ord[24];
        for (int i = 0; i < q->n; i++) if (q->type[i] == t) { kx[n] = q->cx[i]; kz[n++] = q->cz[i]; }
        if (!n) continue;
        Xoroshiro r;
        f8_rng(&r, cx, cz, F8.mc <= MC_1_19_2 ? t - 1 : t, 3);
        n = f8_ref_order(kx, kz, n, ord);
        for (int o = 0; o < n; o++) {
            int ty;
            const Ms116Start *s = f8_ms_start(kx[ord[o]], kz[ord[o]], &ty);
            if (!s) continue;
            for (int p = 0; p < s->n; p++) {
                const Ms116Piece *pc = &s->p[p];
                const Ms116Box *b = &pc->bb;
                if (!(b->x1 >= x0 && b->x0 <= x0 + 15 && b->z1 >= z0 && b->z0 <= z0 + 15)) continue;
                if (F8.mc >= MC_1_19_2) {
                    int i = b->x0 - 1 > x0 ? b->x0 - 1 : x0, j = b->y0 - 1 > -64 ? b->y0 - 1 : -64;
                    int k = b->z0 - 1 > z0 ? b->z0 - 1 : z0, l = b->x1 + 1 < x0 + 15 ? b->x1 + 1 : x0 + 15;
                    int m = b->y1 + 1 < 319 ? b->y1 + 1 : 319, nn = b->z1 + 1 < z0 + 15 ? b->z1 + 1 : z0 + 15;
                    if (f8_biome(1, f8_mid(i, l), f8_mid(j, m), f8_mid(k, nn)) == deep_dark) continue;
                }
                int bb[6] = {b->x0, b->y0, b->z0, b->x1, b->y1, b->z1}, ents[64 * 6], ne = 0;
                if (pc->type == MS116_ROOM)
                    for (; ne < s->nent && ne < 64; ne++) {
                        const Ms116Box *e = &s->ent[ne];
                        int v[6] = {e->x0, e->y0, e->z0, e->x1, e->y1, e->z1};
                        memcpy(ents + 6 * ne, v, sizeof v);
                    }
                int fl = (pc->webs ? 1 : 0) | (pc->rails ? 2 : 0) | (pc->twofloors ? 4 : 0);
                uint64_t rng[2] = {r.lo, r.hi};
                int64_t ch[4]; int nch = 0, tr[3], ntr = 0;
                F8_PIECE(w->b[4], orig, top, cx, cz, pc->type, bb, pc->facing, pc->length, fl, ents, ne, rng,
                         ch, &nch, tr, &ntr, 1);
                r.lo = rng[0]; r.hi = rng[1];
            }
        }
    }
    return 1;
}

/* ── dungeons ── */
/* 1: no dungeon at this attempt on the terrain alone: its floor and ceiling must be solid, 1 to 5 of its
   walls' columns open (j, o: the half sizes, walls included) */
static int f8_no_room(int x, int y, int z, int j, int o)
{
    if (y - 1 < -64 || y + 4 > 319) return 1;                        /* (outside the world: air) */
    if (F8_HIGHAIR(F8.ctx, x, y - 1, z)) return 1;
    if (F8_BOXSOLID(F8.ctx, x - j, y, z - o, x + j, y + 1, z + o)) return 1;
    uint8_t b[3][81];
    if (!F8_BOX(F8.ctx, x - j, y - 1, z - o, x + j, y + 1, z + o, b[0])) return 0;
    int nx = 2 * j + 1, nz = 2 * o + 1, m = 0;
    const uint8_t *q = b[0];
    for (int i = 0; i < nx * nz; i++) if (q[i]) return 1;            /* the floor (code 0: solid) */
    for (int c = 0; c < nz; c++) for (int a = 0; a < nx; a++)
        if ((a == 0 || a == nx - 1 || c == 0 || c == nz - 1) && q[(nz + c) * nx + a] == F8_AIR &&
            q[(2 * nz + c) * nx + a] == F8_AIR) m++;
    if (m < 1 || m > 5) return 1;
    if (!F8_BOX(F8.ctx, x - j, y + 4, z - o, x + j, y + 4, z + o, b[0])) return 0;
    for (int i = 0; i < nx * nz; i++) if (q[i]) return 1;            /* the ceiling */
    return 0;
}
/* the dungeons chunk (cx, cz) places, 15 int64 each (cv_dungeon_place's record); -1: no terrain */
static int f8_dungeons(int cx, int cz, int64_t *out, int cap)
{
    static const int IDX[2] = {2, 3}, CNT[2] = {10, 4}, LO[2] = {0, -58}, N[2] = {320, 58};
    if (!F8_DUNGEON || !F8_GEODE || !F8_PIECE) return -1;
    F8W w;
    if (!f8w_begin(&w, cx, cz)) return -1;
    Xoroshiro gr;
    int gx = 0, gy = 0, gz = 0, geo = f8_geode_at(cx, cz, &gr, &gx, &gy, &gz);
    F8Reach q;
    int ms = f8_ms_reach(cx, cz, &q), full = !geo && !ms, n = 0;
again:
    n = 0;
    for (int f = 0; f < 2; f++) {
        Xoroshiro r;
        f8_rng(&r, cx, cz, IDX[f], 3);
        for (int t = 0; t < CNT[f]; t++) {
            int x = f8_int(&r, 16) + (cx << 4), z = f8_int(&r, 16) + (cz << 4), y = f8_int(&r, N[f]) + LO[f];
            Xoroshiro p = r;
            int j = f8_int(&p, 2) + 3, o = f8_int(&p, 2) + 3;             /* half sizes + the wall */
            int close_by = (geo && x + j >= gx - 17 && x - j <= gx + 17 && z + o >= gz - 17 && z - o <= gz + 17 &&
                        y + 4 >= gy - 17 && y - 2 <= gy + 17) ||
                       (ms && f8_ms_touch(&q, x - j, y - 2, z - o, x + j, y + 4, z + o));
            if (close_by && !full) {
                if (n) f8w_begin(&w, cx, cz);                            /* a dungeon was already placed: from the start */
                if (geo) f8_geode(&w, &gr, gx, gy, gz);
                if (ms && !f8_mineshafts(&w, &q)) return -1;
                full = 1;
                goto again;
            }
            /* the terrain alone tells most of them: in the air, or in rock with no cave (no opening) */
            if (!close_by && !n && F8_BOX && f8_no_room(x, y, z, j, o)) { r = p; continue; }
            if (!f8w_box(&w, x - j, y - 2, z - o, x + j, y + 4, z + o)) return -1;
            uint64_t rng[2] = {r.lo, r.hi};
            int64_t rec[15];
            int ok = F8_DUNGEON(w.b, cx, cz, F8_SOLID, F8_CANNOT, rng, x, y, z, rec);
            r.lo = rng[0]; r.hi = rng[1];
            if (!ok) continue;
            if (n < cap) memcpy(out + 15 * n, rec, sizeof rec);
            n++;
        }
    }
    return n < cap ? n : cap;
}

static int f118_ready(int mc)
{
    return mc >= MC_1_18_2 && TF_ALLOC && TF_CHUNK && TF_SURF && TF_SOLID && F8_DUNGEON && F8_GEODE && F8_PIECE && F8_BOX;
}
/* an ancient city within 8 chunks of chunk (cx, cz)? */
static int f118_near_city(int cx, int cz)
{
    static __thread struct { int ok, mc, rx, rz, hit, large; uint64_t seed; Pos p; } V[16];
    StructureConfig sc;
    if (F8.mc < MC_1_19_2 || !getStructureConfig(Ancient_City, F8.mc, &sc)) return 0;
    int rs = sc.regionSize;
    for (int rz = floordiv32(cz - 8, rs); rz <= floordiv32(cz + 8, rs); rz++)
        for (int rx = floordiv32(cx - 8, rs); rx <= floordiv32(cx + 8, rs); rx++) {
            int k = (rx * 7 + rz * 13) & 15;
            if (!(V[k].ok && V[k].mc == F8.mc && V[k].rx == rx && V[k].rz == rz && V[k].seed == F8.seed && V[k].large == F8.large)) {
                f8_biome(4, 0, 0, 0);                                    /* the generator is ready */
                V[k].hit = getStructurePos(Ancient_City, F8.mc, F8.seed, rx, rz, &V[k].p) &&
                           isViableStructurePos(Ancient_City, &F8.g, V[k].p.x, V[k].p.z, 0);
                V[k].ok = 1; V[k].mc = F8.mc; V[k].rx = rx; V[k].rz = rz; V[k].seed = F8.seed; V[k].large = F8.large;
            }
            if (V[k].hit && abs((V[k].p.x >> 4) - cx) <= 8 && abs((V[k].p.z >> 4) - cz) <= 8) return 1;
        }
    return 0;
}

/* a search: the attempts of chunk (cx, cz) at a lava lake, their random only (no terrain): centre and kind */
static int f118_lake_tries(int mc, uint64_t seed, int cx, int cz, SsaFeat *out)
{
    int n = 0;
    if (!f118_ready(mc)) return 0;
    f8_seed(mc, seed);
    for (int k = 0; k < 2; k++) {
        Xoroshiro r;
        f8_rng(&r, cx, cz, k, 1);
        if (!(f8_float(&r) < (k ? 1.0f / 200.0f : 1.0f / 9.0f))) continue;
        SsaFeat *f = &out[n++];
        memset(f, 0, sizeof *f);
        int h = mc >= MC_26_1 ? 0 : 8;
        f->kind = 1; f->x = f8_int(&r, 16) + (cx << 4) + h; f->z = f8_int(&r, 16) + (cz << 4) + h;
        f->flags = k;
    }
    return n;
}

/* the real features of chunk (cx, cz) of a 1.18+ world, as f116x_chunk */
static int f118x_chunk(int mc, uint64_t seed, int kind, int32_t cx, int32_t cz, SsaFeat *out, int cap)
{
    int n = 0;
    if (!f118_ready(mc) || !f8_begin(mc, seed)) return 0;
    if (kind == 1 || kind == 2) n = f8_lakes(cx, cz, out, cap, NULL);
    if (kind == 0 || kind == 2) {
        int64_t d[15 * 14];
        int m = f8_dungeons(cx, cz, d, 14);
        for (int i = 0; i < m && n < cap; i++) {
            const int64_t *e = d + 15 * i;
            SsaFeat *f = &out[n++];
            f->kind = 0; f->x = f->ox = (int32_t)e[0]; f->y = f->oy = (int32_t)e[1]; f->z = f->oz = (int32_t)e[2];
            f->sx = (int32_t)e[3]; f->sz = (int32_t)e[4]; f->flags = 16;
        }
    }
    int city = -1;
    for (int i = 0; i < n; i++)
        if (out[i].y < 0) {
            if (city < 0) city = f118_near_city(cx, cz) ? 32 : 0;
            out[i].flags |= city;
        }
    return n;
}

/* (tests, the 3D view's check) the shape of the lava lakes of a chunk: 2 × (ox, oy, oz) and 2 × 2048 cells */
EXPORT int ssa_lakes118(int mc, uint64_t seed, int cx, int cz, int32_t *pos, uint8_t *cells)
{
    SsaFeat f[2];
    static __thread F8Lakes L;
    if (!f118_ready(mc) || !f8_begin(mc, seed)) return -1;
    int n = f8_lakes(cx, cz, f, 2, &L);
    for (int i = 0; i < n; i++) {
        pos[3 * i] = L.ox[i]; pos[3 * i + 1] = L.oy[i]; pos[3 * i + 2] = L.oz[i];
        if (cells) memcpy(cells + 2048 * i, L.s[i], 2048);
    }
    return n;
}
/* (tests) the dungeons of a chunk with their chests: 15 int64 each */
EXPORT int ssa_dungeons118(int mc, uint64_t seed, int cx, int cz, int64_t *out, int cap)
{
    return !f118_ready(mc) || !f8_begin(mc, seed) ? -1 : f8_dungeons(cx, cz, out, cap);
}
