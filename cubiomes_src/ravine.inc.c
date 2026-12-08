/* ravine.inc.c — (08/12) ravines (the game's canyon carver), included by session_engine.c.
 *
 * Where a ravine starts and the path it carves only depend on the seed (as the game: a Java Random per
 * chunk, WorldgenRandom.setLargeFeatureSeed(seed + carver index, chunkX, chunkZ), then the carver's draws):
 *   1.16 / 1.17: carver index 1 (air canyon), probability 0.02, terrain116.c carve_ravine_src's draws
 *                (1.17: the configuration's float providers);
 *   1.18+:       carver index 2 (canyon), probability 0.01, cave118.c canyonCarve's draws.
 * « Open to the sky »: the exact chunks of the terrain (1.16 / 1.17: terrain116.c, surface then air
 * carvers; 1.18+: the terrain library's cv_chunk, without then with the carvers): a column the ravine
 * crosses is open when the top block of the terrain before the carvers is solid and the carvers made it
 * air. Its depth: from that top down to the first block that is not air.
 */

typedef struct {
    int32_t sx, sz;           /* start chunk */
    int32_t cx, cy, cz;       /* the middle of its path */
    int32_t len;              /* steps of its path (≈ blocks) */
    float   width, height;    /* its widest / tallest cut (blocks) */
    int32_t open;             /* 1: open to the sky somewhere (open mode only) */
    int32_t open_len;         /* steps of the path where it is open */
    int32_t depth;            /* deepest open column (from the surface) */
    int32_t owidth;           /* widest open cut, across the path */
    int32_t ox, oz;           /* the middle of its open part */
} SsaRavine;

#define RV_MAX 120
typedef struct { float x, y, z, hr, vr; int carve; } RvStep;

static float RV_SIN[65536];
static int RV_SIN_OK = 0;
static inline int rv_f2i(float f)
{
    if (f != f) return 0;
    if (f >= 2147483647.0f) return 2147483647;
    if (f <= -2147483648.0f) return (int)0x80000000;
    return (int)f;
}
static inline float rv_sin(float f) { return RV_SIN[rv_f2i(f * 10430.378f) & 0xFFFF]; }
static inline float rv_cos(float f) { return RV_SIN[rv_f2i(f * 10430.378f + 16384.0f) & 0xFFFF]; }
static void rv_sin_init(void)
{
    if (RV_SIN_OK) return;
    for (int i = 0; i < 65536; ++i) RV_SIN[i] = (float)sin((double)i * 3.141592653589793 * 2.0 / 65536.0);
    RV_SIN_OK = 1;
}

/* the path of the ravine starting in chunk (scx, scz), or 0 if none starts there.
   wf: the width factor per layer (its index: y - ymin), *ymin: the world's lowest y */
static int rv_path(int mc, uint64_t seed, int scx, int scz, RvStep *st, int *nst, float *wf, int *ymin)
{
    int v118 = mc >= MC_1_18, v117 = mc == MC_1_17_1;
    uint64_t ws = seed + (v118 ? 2 : 1), r;
    setSeed(&r, ws);
    uint64_t a = nextLong(&r), b = nextLong(&r);
    setSeed(&r, (uint64_t)((int64_t)scx * (int64_t)a) ^ (uint64_t)((int64_t)scz * (int64_t)b) ^ ws);
    if (!(nextFloat(&r) <= (v118 ? 0.01f : 0.02f))) return 0;
    rv_sin_init();
    double x, y, z;
    float yaw, pitch, th;
    int dist, nlay;
    uint64_t s2;
    if (v118) {
        x = (scx << 4) + nextInt(&r, 16);
        y = nextInt(&r, 67 - 10 + 1) + 10;
        z = (scz << 4) + nextInt(&r, 16);
        yaw = nextFloat(&r) * 6.2831855f;
        pitch = nextFloat(&r) * (0.125f - -0.125f) + -0.125f;
        float t1 = (6.0f - 2.0f) / 2.0f, t2 = 6.0f - t1;
        { float a1 = nextFloat(&r), a2 = nextFloat(&r); th = 0.0f + a1 * t2 + a2 * t1; }
        dist = (int)((float)112 * (nextFloat(&r) * (1.0f - 0.75f) + 0.75f));
        s2 = nextLong(&r);
        nlay = 384; *ymin = -64;
    } else {
        x = scx * 16 + nextInt(&r, 16);
        y = nextInt(&r, nextInt(&r, 40) + 8) + 20;
        z = scz * 16 + nextInt(&r, 16);
        yaw = nextFloat(&r) * ((float)3.141592653589793 * 2.0f);
        if (v117) {
            pitch = nextFloat(&r) * 0.25f + -0.125f;
            th = 0.0f + nextFloat(&r) * 4.0f;
            th = th + nextFloat(&r) * 2.0f;
            dist = (int)((float)112 * (nextFloat(&r) * 0.25f + 0.75f));
        } else {
            pitch = (nextFloat(&r) - 0.5f) * 2.0f / 8.0f;
            th = nextFloat(&r) * 2.0f;
            th += nextFloat(&r);
            th *= 2.0f;
            dist = 112 - nextInt(&r, 112 / 4);
        }
        s2 = nextLong(&r);
        nlay = 256; *ymin = 0;
    }
    if (dist > RV_MAX) dist = RV_MAX;
    uint64_t q;
    setSeed(&q, s2);
    float f = 1.0f;
    for (int j = 0; j < nlay; j++) {
        if (j == 0 || nextInt(&q, 3) == 0) { float a1 = nextFloat(&q), a2 = nextFloat(&q); f = 1.0f + a1 * a2; }
        wf[j] = f * f;
    }
    float yr = 0.0f, xr = 0.0f;
    for (int s = 0; s < dist; s++) {
        double hr, vr;
        if (v118) {
            hr = 1.5 + (double)(rv_sin((float)s * 3.1415927f / (float)dist) * th);
            vr = hr * 3.0;
            hr *= (double)(nextFloat(&q) * (1.0f - 0.75f) + 0.75f);
            vr = 1.0 * vr * (double)(nextFloat(&q) * (1.0f - 0.75f) + 0.75f);
        } else {
            hr = 1.5 + (double)(rv_sin((float)s * (float)3.141592653589793 / (float)dist) * th);
            vr = hr * 3.0;
            if (v117) {
                hr *= (double)(nextFloat(&q) * 0.25f + 0.75f);
                vr = 1.0 * vr * (double)(nextFloat(&q) * 0.25f + 0.75f);
            } else {
                hr *= (double)nextFloat(&q) * 0.25 + 0.75;
                vr *= (double)nextFloat(&q) * 0.25 + 0.75;
            }
        }
        float pc = rv_cos(pitch), ps = rv_sin(pitch);
        x += (double)(rv_cos(yaw) * pc);
        y += (double)ps;
        z += (double)(rv_sin(yaw) * pc);
        pitch *= 0.7f;
        pitch += xr * 0.05f;
        yaw += yr * 0.05f;
        xr *= 0.8f;
        yr *= 0.5f;
        { float a1 = nextFloat(&q), a2 = nextFloat(&q), a3 = nextFloat(&q); xr += (a1 - a2) * a3 * 2.0f; }
        { float a1 = nextFloat(&q), a2 = nextFloat(&q), a3 = nextFloat(&q); yr += (a1 - a2) * a3 * 4.0f; }
        int carve = nextInt(&q, 4) != 0;
        st[s] = (RvStep){ (float)x, (float)y, (float)z, (float)hr, (float)vr, carve };
    }
    *nst = dist;
    return 1;
}

/* the shape: its middle, length, widest and tallest cut (the width at the path's height) */
static void rv_shape(const RvStep *st, int n, const float *wf, int ymin, int nlay, SsaRavine *rv)
{
    float w = 0.0f, h = 0.0f;
    for (int s = 0; s < n; s++) {
        if (!st[s].carve) continue;
        int iy = (int)floorf(st[s].y) - ymin - 1;
        if (iy < 0) iy = 0;
        if (iy >= nlay) iy = nlay - 1;
        float ww = 2.0f * st[s].hr / sqrtf(wf[iy]), hh = 2.0f * st[s].vr;
        if (ww > w) w = ww;
        if (hh > h) h = hh;
    }
    const RvStep *m = &st[n / 2];
    rv->cx = (int32_t)floorf(m->x); rv->cy = (int32_t)floorf(m->y); rv->cz = (int32_t)floorf(m->z);
    rv->len = n; rv->width = w; rv->height = h;
}

/* ── open to the sky: the exact terrain ─────────────────────────────────────── */
/* the columns of a chunk: the top of the terrain before the carvers (y, -1000: none / fluid on top), and
   how deep the carvers opened it (0: not opened) */
typedef struct { int ok, mc, cx, cz, large; uint64_t seed; int lvl; int16_t top[256], open[256]; } RvCol;
/* lvl 1: top known; 2: open known too. (09/12) 1.18+ with the terrain library's bands: the layers near the
   surface only — the tops first, the carvers only for a chunk where an opening is asked (same blocks as
   the whole chunk there: cv_chunk_bands). */
static __thread RvCol RV_COL[24];
static __thread int RV_COL_NEXT;
static __thread uint8_t *RV_RAW = NULL, *RV_OUT = NULL;

static int rv_full(void)                           /* SSA_RAVINE_FULL: whole chunks, no bounds (tests) */
{
    static int v = -1;
    if (v < 0) v = getenv("SSA_RAVINE_FULL") != NULL;
    return v;
}

static uint64_t rv_rows(int lo, int hi)            /* the 8-block layers lo..hi (0..47) */
{
    if (lo < 0) lo = 0;
    if (hi > 47) hi = 47;
    if (lo > hi) return 0;
    return ((1ULL << (hi - lo + 1)) - 1) << lo;
}

/* 1.18+, bands: the tops before the carvers, from the highest layers down until every column has one */
static int rv_tops118(void *ctx, RvCol *o)
{
    int lo = 15, hi = 47;                         /* y >= 56 first: the sea's top is in layer 15 */
    for (int i = 0; i < 256; i++) o->top[i] = -2000;
    for (;;) {
        if (TF_BANDS(ctx, o->cx, o->cz, NULL, 0, RV_RAW, 2, rv_rows(lo, hi)) < 0) return 0;
        int left = 0;
        for (int i = 0; i < 256; i++) {
            if (o->top[i] != -2000) continue;
            int y;
            for (y = hi * 8 + 7; y >= lo * 8; y--) if (RV_RAW[(y << 8) | i] != 1) break;
            if (y >= lo * 8) o->top[i] = RV_RAW[(y << 8) | i] != 0 ? -1000 : (int16_t)(y - 64);
            else left++;
        }
        if (!left) break;
        if (lo == 0) {
            for (int i = 0; i < 256; i++) if (o->top[i] == -2000) o->top[i] = -1000;
            break;
        }
        hi = lo - 1; lo -= 4;
        if (lo < 0) lo = 0;
    }
    return 1;
}

/* 1.18+, bands: how deep the carvers opened each top — the layers from the tops down, more when an
   opening goes below them */
static int rv_open118(void *ctx, RvCol *o)
{
    int ymax = -1, ymin = 1 << 20;
    uint8_t pend[256];
    for (int i = 0; i < 256; i++) {
        o->open[i] = 0; pend[i] = 0;
        if (o->top[i] <= -1000) continue;
        int yi = o->top[i] + 64;
        pend[i] = 1;
        if (yi > ymax) ymax = yi;
        if (yi < ymin) ymin = yi;
    }
    if (ymax < 0) return 1;
    if (!RV_OUT && !(RV_OUT = (uint8_t *)malloc(384 * 256))) return 0;
    int hi = ymax >> 3, lo = (ymin >> 3) - 3;
    if (lo < 0) lo = 0;
    if (TF_BANDS(ctx, o->cx, o->cz, NULL, 0, RV_OUT, 0, rv_rows(lo, hi)) < 0) return 0;
    for (;;) {
        int lowest = lo * 8, more = 0;
        for (int i = 0; i < 256; i++) {
            if (!pend[i]) continue;
            int y = o->top[i] + 64, d = y;
            while (d >= lowest && RV_OUT[(d << 8) | i] == 1) d--;
            if (d < lowest && lowest > 0) { more = 1; continue; }
            o->open[i] = (int16_t)(y - d);
            pend[i] = 0;
        }
        if (!more) break;
        hi = lo - 1; lo -= 4;
        if (lo < 0) lo = 0;
        if (TF_BANDS(ctx, o->cx, o->cz, NULL, 0, RV_OUT, 0, rv_rows(lo, hi)) < 0) return 0;
    }
    return 1;
}

static const RvCol *rv_columns(int mc, uint64_t seed, int cx, int cz, int need)
{
    RvCol *o = NULL;
    for (int i = 0; i < 24; i++)
        if (RV_COL[i].ok && RV_COL[i].mc == mc && RV_COL[i].seed == seed && RV_COL[i].cx == cx && RV_COL[i].cz == cz
            && RV_COL[i].large == (mc >= MC_1_18 ? tf_large() : 0)) {
            o = &RV_COL[i];
            break;
        }
    if (o && o->lvl >= need) return o;
    if (o && mc >= MC_1_18 && TF_BANDS && !rv_full()) {     /* the top is there: the openings */
        void *ctx = tf_ctx(mc, seed);
        if (!ctx || !rv_open118(ctx, o)) { o->ok = 0; return NULL; }
        o->lvl = 2;
        return o;
    }
    o = &RV_COL[RV_COL_NEXT++ % 24];
    o->ok = 0;
    o->cx = cx; o->cz = cz;
    if (mc >= MC_1_18) {
        void *ctx = tf_ctx(mc, seed);
        if (!ctx) return NULL;
        if (!RV_RAW && !(RV_RAW = (uint8_t *)malloc(384 * 256))) return NULL;
        if (TF_BANDS && !rv_full()) {
            if (!rv_tops118(ctx, o)) return NULL;
            o->lvl = 1;
            if (need >= 2) {
                if (!rv_open118(ctx, o)) return NULL;
                o->lvl = 2;
            }
            o->ok = 1; o->mc = mc; o->seed = seed; o->large = mc >= MC_1_18 ? tf_large() : 0;
            return o;
        }
        const uint8_t *cv;
        if (TF_BOTH) {                            /* before and after the carvers in one pass */
            if (!RV_OUT && !(RV_OUT = (uint8_t *)malloc(384 * 256))) return NULL;
            if (TF_BOTH(ctx, cx, cz, RV_RAW, RV_OUT) < 0) return NULL;
            cv = RV_OUT;
        } else {
            int dummy = 0;
            if (TF_CHUNK(ctx, cx, cz, &dummy, 0, RV_RAW, 2) < 0) return NULL;     /* bit 1: no carvers */
            cv = tf_chunk(ctx, mc, seed, cx, cz);
            if (!cv) return NULL;
        }
        for (int i = 0; i < 256; i++) {
            int y;
            for (y = 383; y >= 0; y--) if (RV_RAW[(y << 8) | i] != 1) break;
            o->open[i] = 0;
            if (y < 0 || RV_RAW[(y << 8) | i] != 0) { o->top[i] = -1000; continue; }   /* none, or a fluid */
            o->top[i] = (int16_t)(y - 64);
            int d = y;
            while (d >= 0 && cv[(d << 8) | i] == 1) d--;
            o->open[i] = (int16_t)(y - d);
        }
    } else {
        T116Cache *cache;
        const T116 *t = f116x_ctx(mc, seed, &cache);
        if (!t) return NULL;
        const T116Chunk *raw = t116_cache_chunk(t, cache, cx, cz, 5);
        if (!raw) return NULL;
        for (int i = 0; i < 256; i++) {
            int lx = i & 15, lz = i >> 4, y;
            for (y = 255; y >= 0; y--) if (!T116_IS_AIR(T116_AT(raw, lx, y, lz))) break;
            o->open[i] = 0;
            o->top[i] = (y < 0 || T116_IS_LIQUID(T116_AT(raw, lx, y, lz))) ? -1000 : (int16_t)y;
        }
        const T116Chunk *cv = t116_cache_chunk(t, cache, cx, cz, 6);
        if (!cv) return NULL;
        for (int i = 0; i < 256; i++) {
            if (o->top[i] == -1000) continue;
            int lx = i & 15, lz = i >> 4, y = o->top[i], d = y;
            while (d >= 0 && T116_IS_AIR(T116_AT(cv, lx, d, lz))) d--;
            o->open[i] = (int16_t)(y - d);
        }
    }
    o->ok = 1; o->mc = mc; o->seed = seed; o->large = mc >= MC_1_18 ? tf_large() : 0; o->cx = cx; o->cz = cz; o->lvl = 2;
    return o;
}

/* depth of the opening at a column (0: not open; -1: the terrain can't be had) */
static int rv_open_at(int mc, uint64_t seed, int x, int z, int *top)
{
    const RvCol *c = rv_columns(mc, seed, x >> 4, z >> 4, 2);
    if (!c) return -1;
    int i = ((z & 15) << 4) | (x & 15);
    *top = c->top[i];
    return c->open[i];
}

/* the top before the carvers only (0; -1: the terrain can't be had) */
static int rv_top_at(int mc, uint64_t seed, int x, int z, int *top)
{
    const RvCol *c = rv_columns(mc, seed, x >> 4, z >> 4, 1);
    if (!c) return -1;
    *top = c->top[((z & 15) << 4) | (x & 15)];
    return 0;
}

/* the open part of a ravine: 1 open, 0 not, -1 unknown (no terrain). Only the steps whose cut reaches
   the surface's height are looked at (a ravine deep under the ground costs no terrain). */
static int rv_open(int mc, uint64_t seed, const RvStep *st, int n, SsaRavine *rv)
{
    int any = 0, nopen = 0, depth = 0, wmax = 0;
    double sx = 0, sz = 0;
    for (int s = 0; s < n; s++) {
        if (!st[s].carve) continue;
        double hr = st[s].hr, top_cut = st[s].y + st[s].vr;
        if (top_cut < (mc >= MC_1_18 ? 40.0 : 50.0)) continue;      /* far below any land surface */
        const RvStep *nx = &st[s + 1 < n ? s + 1 : s], *pv = &st[s > 0 ? s - 1 : s];
        double dx = nx->x - pv->x, dz = nx->z - pv->z, L = sqrt(dx * dx + dz * dz);
        if (L < 1e-6) { dx = 1; dz = 0; L = 1; }
        double ux = -dz / L, uz = dx / L;
        int R = (int)ceil(hr) + 1;
        int px = (int)floor(st[s].x), pz = (int)floor(st[s].z), t0;
        if (rv_top_at(mc, seed, px, pz, &t0) < 0) return -1;
        if (t0 == -1000 || top_cut < t0 - 1) {
            /* the middle isn't open; its sides may be — only if the cut reaches the surface there */
            if (t0 != -1000 && top_cut < t0 - 4) continue;
        }
        /* across the path (perpendicular to the next step): the open columns, contiguous through the middle */
        int run = 0, best = 0, deep = 0;
        for (int k = -R; k <= R; k++) {
            int qx = (int)floor(st[s].x + ux * k), qz = (int)floor(st[s].z + uz * k), tq;
            if (rv_top_at(mc, seed, qx, qz, &tq) < 0) return -1;
            int d = tq == -1000 ? 0 : rv_open_at(mc, seed, qx, qz, &tq);   /* a fluid on top: never open */
            if (d < 0) return -1;
            if (d > 0) {
                run++;
                if (run > best) best = run;
                if (d > deep) deep = d;
            } else run = 0;
        }
        if (best > 0) {
            any = 1; nopen++;
            sx += st[s].x; sz += st[s].z;
            if (best > wmax) wmax = best;
            if (deep > depth) depth = deep;
        }
    }
    rv->open = any;
    rv->open_len = nopen;
    rv->depth = depth;
    rv->owidth = wmax;
    if (any) { rv->ox = (int32_t)floor(sx / nopen); rv->oz = (int32_t)floor(sz / nopen); }
    return any;
}

/* the ravines whose middle (open mode: the middle of their open part) is in the area and that pass the
   minimums; min_len / min_depth / min_width: the path / its height / its width (any), or the open length /
   the depth from the surface / the open width (open). Returns how many were found (≤ cap; stops at need). */
static int rv_collect(int mc, uint64_t seed, int open_mode, int min_len, int min_depth, int min_width,
                      int32_t x1, int32_t z1, int32_t x2, int32_t z2, int64_t rmax_sq, int32_t at_x, int32_t at_z,
                      SsaRavine *out, int cap, int need)
{
    if (mc < MC_1_16_1) return 0;
    RvStep st[RV_MAX];
    float wf[384];
    int n = 0;
    const int M = 4;                          /* a path's middle is ≤ 56 blocks from its start */
    for (int scz = (z1 >> 4) - M; scz <= (z2 >> 4) + M; scz++)
        for (int scx = (x1 >> 4) - M; scx <= (x2 >> 4) + M; scx++) {
            int ns, ymin;
            if (!rv_path(mc, seed, scx, scz, st, &ns, wf, &ymin)) continue;
            SsaRavine rv;
            memset(&rv, 0, sizeof rv);
            rv.sx = scx; rv.sz = scz;
            rv_shape(st, ns, wf, ymin, mc >= MC_1_18 ? 384 : 256, &rv);
            int px = rv.cx, pz = rv.cz;
            if (!open_mode) {
                if (rv.len < min_len || rv.height < min_depth || rv.width < min_width) continue;
            } else {
                /* the open part is inside the path: a quick test on the middle first */
                if (rmax_sq) {
                    double ddx = rv.cx - at_x, ddz = rv.cz - at_z;
                    if (sqrt(ddx * ddx + ddz * ddz) > sqrt((double)rmax_sq) + 64.0) continue;
                } else if (rv.cx < x1 - 64 || rv.cx > x2 + 64 || rv.cz < z1 - 64 || rv.cz > z2 + 64) continue;
                if (rv.len < min_len) continue;           /* the open part is no longer than the path */
                if ((min_len > 0 || min_width > 0) && !rv_full()) {
                    /* (09/12) free bounds: only the carved steps that reach y 40 (50) can be open, and an
                       opening is at most 2 ceil(hr) + 3 columns wide (rv_open's scan) */
                    int elig = 0, wb = 0;
                    for (int s = 0; s < ns; s++) {
                        if (!st[s].carve || st[s].y + st[s].vr < (mc >= MC_1_18 ? 40.0 : 50.0)) continue;
                        elig++;
                        int w = 2 * ((int)ceil(st[s].hr) + 1) + 1;
                        if (w > wb) wb = w;
                    }
                    if (elig < min_len || wb < min_width) continue;
                }
                int o = rv_open(mc, seed, st, ns, &rv);
                if (o <= 0) continue;
                if (rv.open_len < min_len || rv.depth < min_depth || rv.owidth < min_width) continue;
                px = rv.ox; pz = rv.oz;
            }
            if (rmax_sq) {
                int64_t dx = px - at_x, dz = pz - at_z;
                if (dx * dx + dz * dz >= rmax_sq) continue;
            } else if (px < x1 || px > x2 || pz < z1 || pz > z2) continue;
            if (n < cap) out[n] = rv;
            n++;
            if (need > 0 && n >= need) return n < cap ? n : cap;
        }
    return n < cap ? n : cap;
}

/* (08/12) for Python (tests, the condition outside the C search): the ravines of an area.
   mode 0 any, 1 open to the sky (needs the terrain library registered for 1.18+). */
EXPORT int ssa_ravines(int mc, uint64_t seed, int32_t x1, int32_t z1, int32_t x2, int32_t z2, int mode,
                       int min_len, int min_depth, int min_width, SsaRavine *out, int cap)
{
    return rv_collect(mc, seed, mode, min_len, min_depth, min_width, x1, z1, x2, z2, 0, 0, 0, out, cap, 0);
}

EXPORT int ssa_sizeof_ravine(void) { return (int)sizeof(SsaRavine); }
