// world3d_native.c — (22/11) the 3D view's hot paths in C (built into the terrain lib):
// the decoration random (WorldgenRandom over Xoroshiro), the fuzzy biome zoom, and the heavy features
// (ores), working on the Python decoration's dense region arrays (deco_core.Level).
#include <stdint.h>
#include <string.h>
#include <math.h>
#include <stdlib.h>
#if defined(__GNUC__) && defined(__x86_64__) && !defined(SP_NOAVX)
#define W3_AVX2 1
#include <immintrin.h>
#if defined(_WIN64) && !defined(__clang__)
/* (23/12) see noise.c (GCC bug 54412) */
__asm__(".macro vmovapd args:vararg\n\tvmovupd \\args\n.endm\n"
        ".macro vmovaps args:vararg\n\tvmovups \\args\n.endm\n"
        ".macro vmovdqa args:vararg\n\tvmovdqu \\args\n.endm\n");
#endif
#elif defined(__SSE2__) || defined(_M_X64)
#include <emmintrin.h>
#endif

#ifdef _WIN32
  #define W3_EXPORT __declspec(dllexport)
#else
  #define W3_EXPORT __attribute__((visibility("default")))
#endif

#ifdef _MSC_VER
  #define W3_TLS __declspec(thread)
#else
  #define W3_TLS __thread
#endif

#define MIN_Y (-64)
#define HEIGHT 384

// ── the level window (deco_core.Level) ──────────────────────────────────────
typedef struct {
    uint16_t *b;          // blocks [HEIGHT][D][W]
    int32_t *hm;          // heightmaps [6][D][W]
    int bx0, bz0, W, D;   // block origin, size
    int ccx, ccz;         // the chunk being decorated (write zone: ±1 chunk)
    const uint16_t *flags;// per state id: the game's flags (blocks3d F_*)
    int nstates;
    const uint8_t *loaded;// per chunk of the window (D/16 rows of W/16)
} W3Level;

#define F_AIR 1

static inline int lv_in(const W3Level *L, int x, int y, int z) {
    int i = x - L->bx0, k = z - L->bz0;
    return i >= 0 && i < L->W && k >= 0 && k < L->D && y >= MIN_Y && y < MIN_Y + HEIGHT;
}
static inline int lv_get(const W3Level *L, int x, int y, int z) {
    if (!lv_in(L, x, y, z)) return 0;
    return L->b[((size_t)(y - MIN_Y) * L->D + (z - L->bz0)) * L->W + (x - L->bx0)];
}
static inline int lv_can_write(const W3Level *L, int x, int y, int z) {
    int cx = x >> 4, cz = z >> 4;
    if (cx < L->ccx - 1 || cx > L->ccx + 1 || cz < L->ccz - 1 || cz > L->ccz + 1) return 0;
    int i = x - L->bx0, k = z - L->bz0;
    if (i < 0 || i >= L->W || k < 0 || k >= L->D) return 0;
    return L->loaded[(k >> 4) * (L->W >> 4) + (i >> 4)] != 0;
}
static inline void lv_raw_set(W3Level *L, int x, int y, int z, int s) {   // no heightmap update (section set)
    L->b[((size_t)(y - MIN_Y) * L->D + (z - L->bz0)) * L->W + (x - L->bx0)] = (uint16_t)s;
}
static inline int st_flags(const W3Level *L, int s) { return s < L->nstates ? L->flags[s] : 0; }

// ── WorldgenRandom (Xoroshiro) ──────────────────────────────────────────────
typedef struct { uint64_t lo, hi; } Xr;
static inline uint64_t rotl(uint64_t x, int k) { return (x << k) | (x >> (64 - k)); }
static inline uint64_t xr_long(Xr *r) {
    uint64_t lo = r->lo, hi = r->hi;
    uint64_t v = rotl(lo + hi, 17) + lo;
    hi ^= lo;
    r->lo = rotl(lo, 49) ^ hi ^ (hi << 21);
    r->hi = rotl(hi, 28);
    return v;
}
static inline int32_t xr_next(Xr *r, int bits) { return (int32_t)(xr_long(r) >> (64 - bits)); }
static inline int xr_int(Xr *r, int bound) {
    if ((bound & (bound - 1)) == 0) return (int)(((int64_t)bound * (int64_t)(uint32_t)xr_next(r, 31)) >> 31);
    for (;;) {
        int s = xr_next(r, 31), m = s % bound;
        if ((int64_t)s - m + (bound - 1) < 0x80000000LL) return m;
    }
}
static inline float xr_float(Xr *r) { return (float)xr_next(r, 24) * 5.9604645E-8f; }
static inline double xr_double(Xr *r) {
    int64_t a = (uint32_t)xr_next(r, 26), b = (uint32_t)xr_next(r, 27);
    return (double)((a << 27) + b) * (double)1.110223E-16f;
}

// Mth.sin (the 65536 table, double argument)
static float SIN_T[65536];
static int sin_ok = 0;
static float mth_sin(double v) {
    if (!sin_ok) { for (int i = 0; i < 65536; i++) SIN_T[i] = (float)sin((double)i / 10430.378350470453); sin_ok = 1; }
    return SIN_T[(int)((int64_t)(v * 10430.378350470453) & 0xFFFF)];
}

// ── ore rule tests ──────────────────────────────────────────────────────────
// target t: bitmap tb[t * nstates + s] (state matches), kind 1 = and random < prob
typedef struct {
    int n, nstates;
    const uint8_t *bitmap;
    const int32_t *kind;
    const float *prob;
    const int32_t *state;
    float discard;
} OreTargets;

static int adjacent_air(const W3Level *L, int x, int y, int z) {
    static const int d[6][3] = {{0,-1,0},{0,1,0},{0,0,-1},{0,0,1},{-1,0,0},{1,0,0}};
    for (int i = 0; i < 6; i++)
        if (st_flags(L, lv_get(L, x + d[i][0], y + d[i][1], z + d[i][2])) & F_AIR) return 1;
    return 0;
}

/* (03/12) 26.3 ore targets with a height_match: kind 2 = only for y in [lo, hi], 3 = only outside (the bounds as
   two int16 in the prob field's bits) — a target with a height test is split in two that never both pass */
static int ore_y_ok(int kind, float prob, int y) {
    if (kind < 2) return 1;
    int32_t b; memcpy(&b, &prob, 4);
    int lo = (int16_t)(b & 0xffff), hi = (int16_t)((b >> 16) & 0xffff);
    int in = lo <= y && y <= hi;
    return kind == 2 ? in : !in;
}

static int can_place_ore(const W3Level *L, Xr *r, const OreTargets *T, int t, int s, int x, int y, int z) {
    if (s >= T->nstates || !T->bitmap[(size_t)t * T->nstates + s]) return 0;
    if (!ore_y_ok(T->kind[t], T->prob[t], y)) return 0;
    if (T->kind[t] == 1 && !(xr_float(r) < T->prob[t])) return 0;
    float dc = T->discard;
    if (dc <= 0.0f) return 1;
    if (dc < 1.0f && xr_float(r) >= dc) return 1;
    return !adjacent_air(L, x, y, z);
}

static int ceil_f(float v) { return (int)ceilf(v); }

/* (22/12) 26.4: OreFeature.doPlace works by columns (each column's lowest and highest cell inside a sphere, then
   x, z, y in order), a sphere is only compared with the ones near it, and an ore refused for the air around it no
   longer tries the next target. The random is drawn in another order than up to 26.3. `rows[t]`: target t's states. */
#define ORE_264 0x10000
static int ore_264(W3Level *L, Xr *r, int ox, int oy, int oz, int size, int nt, const uint8_t **rows,
                   const int32_t *kind, const float *prob, const int32_t *state, float discard, int nstates) {
    float dir = xr_float(r) * (float)3.14159265358979323846;
    float spread = (float)size / 8.0f;
    int maxr = ceil_f(((float)size / 16.0f * 2.0f + 1.0f) / 2.0f);
    double sd = sin((double)dir), cd = cos((double)dir);
    double x0 = ox + sd * spread, x1 = ox - sd * spread, z0 = oz + cd * spread, z1 = oz - cd * spread;
    double y0 = oy + xr_int(r, 3) - 2;
    double y1 = oy + xr_int(r, 3) - 2;
    int cs = ceil_f(spread);
    int xs = ox - cs - maxr, ys = oy - 2 - maxr, zs = oz - cs - maxr, sxz = 2 * (cs + maxr), ok = 0;
    for (int xp = xs; xp < xs + sxz && !ok; xp++)
        for (int zp = zs; zp < zs + sxz; zp++) {
            int i = xp - L->bx0, k = zp - L->bz0, h = MIN_Y;
            if (i >= 0 && i < L->W && k >= 0 && k < L->D) h = L->hm[(5 * (size_t)L->D + k) * L->W + i];
            if (ys <= h) { ok = 1; break; }
        }
    if (!ok) return 0;
    double data[256][4], big = 0.0;
    if (size > 256) size = 256;
    for (int i = 0; i < size; i++) {
        float st = (float)i / (float)size;
        double ss = xr_double(r) * (double)size / 16.0;
        data[i][0] = x0 + (double)st * (x1 - x0); data[i][1] = y0 + (double)st * (y1 - y0); data[i][2] = z0 + (double)st * (z1 - z0);
        data[i][3] = ((double)(mth_sin((double)((float)3.14159265358979323846 * st)) + 1.0f) * ss + 1.0) / 2.0;
        if (data[i][3] > big) big = data[i][3];
    }
    double step = sqrt((x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0) + (z1 - z0) * (z1 - z0)) / (double)size;
    for (int i = 0; i < size - 1; i++) {
        double rad = data[i][3];
        if (rad <= 0.0) continue;
        for (int j = i + 1; j < size; j++) {
            double o = data[j][3];
            if (o <= 0.0) continue;
            double dr = rad - o, dist = (double)(j - i) * step;
            if (dr * dr > dist * dist) {
                if (dr > 0.0) data[j][3] = -1.0;
                else { data[i][3] = -1.0; break; }
            }
            if (dist > big) break;
        }
    }
    int buf[2 * 48 * 48], *lo = buf, *mem = NULL;
    if (sxz > 48) { mem = lo = (int *)malloc(sizeof(int) * 2 * (size_t)sxz * sxz); if (!mem) return 0; }
    int *hi = lo + (size_t)sxz * sxz;
    for (int i = 0; i < sxz * sxz; i++) { lo[i] = INT32_MAX; hi[i] = INT32_MIN; }
    for (int i = 0; i < size; i++) {
        double rr = data[i][3];
        if (rr < 0.0) continue;
        double rq = rr * rr, xx = data[i][0], yy = data[i][1], zz = data[i][2];
        int xa = (int)floor(xx - rr), za = (int)floor(zz - rr), xb = (int)floor(xx + rr), zb = (int)floor(zz + rr);
        if (xa < xs) xa = xs;
        if (za < zs) za = zs;
        if (xb < xa) xb = xa;
        if (xb > xs + sxz - 1) xb = xs + sxz - 1;
        if (zb < za) zb = za;
        if (zb > zs + sxz - 1) zb = zs + sxz - 1;
        for (int x = xa; x <= xb; x++) {
            double dx = (double)x + 0.5 - xx, a = rq - dx * dx;
            if (a <= 0.0) continue;
            for (int z = za; z <= zb; z++) {
                double dz = (double)z + 0.5 - zz, b = a - dz * dz;
                if (b <= 0.0) continue;
                double half = sqrt(b);
                int yl = (int)floor(yy - 0.5 - half) + 1, yh = (int)ceil(yy - 0.5 + half) - 1;
                if (yl < MIN_Y) yl = MIN_Y;
                if (yh > MIN_Y + HEIGHT - 1) yh = MIN_Y + HEIGHT - 1;
                if (yl > yh) continue;
                int q = (x - xs) * sxz + z - zs;
                if (yl < lo[q]) lo[q] = yl;
                if (yh > hi[q]) hi[q] = yh;
            }
        }
    }
    int placed = 0;
    for (int i = 0; i < sxz; i++)
        for (int k = 0; k < sxz; k++) {
            int q = i * sxz + k, x = xs + i, z = zs + k;
            if (lo[q] == INT32_MAX) continue;
            for (int y = lo[q]; y <= hi[q]; y++) {
                if (!lv_can_write(L, x, y, z)) continue;
                int s = lv_get(L, x, y, z);
                for (int t = 0; t < nt; t++) {
                    if (s >= nstates || !rows[t][s] || !ore_y_ok(kind[t], prob[t], y)) continue;
                    if (kind[t] == 1 && !(xr_float(r) < prob[t])) continue;
                    if (discard <= 0.0f || (discard < 1.0f && xr_float(r) >= discard) || !adjacent_air(L, x, y, z)) {
                        lv_raw_set(L, x, y, z, state[t]);
                        placed++;
                    }
                    break;
                }
            }
        }
    free(mem);
    return placed > 0;
}

// OreFeature.place; rng in/out; returns placed > 0
W3_EXPORT int w3_ore(W3Level *L, uint64_t *rng, int ox, int oy, int oz, int size,
                     int nt, int nstates, const uint8_t *bitmap, const int32_t *kind, const float *prob,
                     const int32_t *state, float discard, uint8_t *tested_buf, int tested_len) {
    Xr r = { rng[0], rng[1] };
    OreTargets T = { nt, nstates, bitmap, kind, prob, state, discard };
    if (size & ORE_264) {                                    /* (22/12) */
        const uint8_t *rows[16];
        if (nt > 16) nt = 16;
        for (int t = 0; t < nt; t++) rows[t] = bitmap + (size_t)t * nstates;
        int res = ore_264(L, &r, ox, oy, oz, size & 0xffff, nt, rows, kind, prob, state, discard, nstates);
        rng[0] = r.lo; rng[1] = r.hi;
        return res;
    }
    float dir = xr_float(&r) * (float)3.14159265358979323846;
    float spread = (float)size / 8.0f;
    int maxr = ceil_f(((float)size / 16.0f * 2.0f + 1.0f) / 2.0f);
    double sd = sin((double)dir), cd = cos((double)dir);
    double x0 = ox + sd * spread, x1 = ox - sd * spread;
    double z0 = oz + cd * spread, z1 = oz - cd * spread;
    double y0 = oy + xr_int(&r, 3) - 2;
    double y1 = oy + xr_int(&r, 3) - 2;
    int cs = ceil_f(spread);
    int xs = ox - cs - maxr, ys = oy - 2 - maxr, zs = oz - cs - maxr;
    int sxz = 2 * (cs + maxr), sy = 2 * (2 + maxr);
    int ok = 0;
    for (int xp = xs; xp <= xs + sxz && !ok; xp++)
        for (int zp = zs; zp <= zs + sxz; zp++) {
            int i = xp - L->bx0, k = zp - L->bz0, h = MIN_Y;
            if (i >= 0 && i < L->W && k >= 0 && k < L->D) h = L->hm[(5 * (size_t)L->D + k) * L->W + i];
            if (ys <= h) { ok = 1; break; }
        }
    if (!ok) { rng[0] = r.lo; rng[1] = r.hi; return 0; }
    double data[256][4];
    if (size > 256) size = 256;
    for (int i = 0; i < size; i++) {
        float st = (float)i / (float)size;
        double xx = x0 + (double)st * (x1 - x0);
        double yy = y0 + (double)st * (y1 - y0);
        double zz = z0 + (double)st * (z1 - z0);
        double ss = xr_double(&r) * (double)size / 16.0;
        double rr = ((double)(mth_sin((double)((float)3.14159265358979323846 * st)) + 1.0f) * ss + 1.0) / 2.0;
        data[i][0] = xx; data[i][1] = yy; data[i][2] = zz; data[i][3] = rr;
    }
    for (int i1 = 0; i1 < size - 1; i1++) {
        if (data[i1][3] <= 0.0) continue;
        for (int i2 = i1 + 1; i2 < size; i2++) {
            if (data[i2][3] <= 0.0) continue;
            double dr = data[i1][3] - data[i2][3];
            double dx = data[i1][0] - data[i2][0], dy = data[i1][1] - data[i2][1], dz = data[i1][2] - data[i2][2];
            if (dr * dr > dx * dx + dy * dy + dz * dz) {
                if (dr > 0.0) data[i2][3] = -1.0; else data[i1][3] = -1.0;
            }
        }
    }
    int need = (sxz + 1) * (sy + 1) * (sxz + 1);
    uint8_t *tested = tested_buf;
    if (need > tested_len) need = tested_len;
    memset(tested, 0, (size_t)need);
    int placed = 0;
    for (int i = 0; i < size; i++) {
        double rr = data[i][3];
        if (rr < 0.0) continue;
        double xx = data[i][0], yy = data[i][1], zz = data[i][2];
        int xmn = (int)floor(xx - rr); if (xmn < xs) xmn = xs;
        int ymn = (int)floor(yy - rr); if (ymn < ys) ymn = ys;
        int zmn = (int)floor(zz - rr); if (zmn < zs) zmn = zs;
        int xmx = (int)floor(xx + rr); if (xmx < xmn) xmx = xmn;
        int ymx = (int)floor(yy + rr); if (ymx < ymn) ymx = ymn;
        int zmx = (int)floor(zz + rr); if (zmx < zmn) zmx = zmn;
        for (int x = xmn; x <= xmx; x++) {
            double xd = ((double)x + 0.5 - xx) / rr;
            if (!(xd * xd < 1.0)) continue;
            for (int y = ymn; y <= ymx; y++) {
                double yd = ((double)y + 0.5 - yy) / rr;
                if (!(xd * xd + yd * yd < 1.0)) continue;
                for (int z = zmn; z <= zmx; z++) {
                    double zd = ((double)z + 0.5 - zz) / rr;
                    if (!(xd * xd + yd * yd + zd * zd < 1.0) || y < MIN_Y || y >= MIN_Y + HEIGHT) continue;
                    int bi = (x - xs) + (y - ys) * sxz + (z - zs) * sxz * sy;
                    if (bi >= 0 && bi < need) {
                        if (tested[bi]) continue;
                        tested[bi] = 1;
                    }
                    if (!lv_can_write(L, x, y, z)) continue;
                    int s = lv_get(L, x, y, z);
                    for (int t = 0; t < nt; t++) {
                        if (can_place_ore(L, &r, &T, t, s, x, y, z)) {
                            lv_raw_set(L, x, y, z, state[t]);
                            placed++;
                            break;
                        }
                    }
                }
            }
        }
    }
    rng[0] = r.lo; rng[1] = r.hi;
    return placed > 0;
}

// ScatteredOreFeature.place (writes with heightmap updates left to the caller: returns the changed cells)
W3_EXPORT int w3_scattered_ore(W3Level *L, uint64_t *rng, int ox, int oy, int oz, int size,
                               int nt, int nstates, const uint8_t *bitmap, const int32_t *kind, const float *prob,
                               const int32_t *state, float discard, int32_t *out, int out_cap) {
    Xr r = { rng[0], rng[1] };
    OreTargets T = { nt, nstates, bitmap, kind, prob, state, discard };
    int n = xr_int(&r, size + 1), k = 0;
    for (int i = 0; i < n; i++) {
        int m = i < 7 ? i : 7, d[3];
        for (int a = 0; a < 3; a++) {
            float f1 = xr_float(&r), f2 = xr_float(&r);
            d[a] = (int)floorf((f1 - f2) * (float)m + 0.5f);
        }
        int x = ox + d[0], y = oy + d[1], z = oz + d[2];
        int s = lv_get(L, x, y, z);
        for (int t = 0; t < nt; t++) {
            if (can_place_ore(L, &r, &T, t, s, x, y, z)) {
                if (k < out_cap) { out[4 * k] = x; out[4 * k + 1] = y; out[4 * k + 2] = z; out[4 * k + 3] = state[t]; k++; }
                break;
            }
        }
    }
    rng[0] = r.lo; rng[1] = r.hi;
    return k;
}

// ── the fuzzy biome zoom (BiomeManager.getBiome) on many blocks ─────────────
static inline int64_t lcg(int64_t r, int64_t c) {
    return (int64_t)((uint64_t)r * ((uint64_t)r * 6364136223846793005ULL + 1442695040888963407ULL) + (uint64_t)c);
}
static inline double fid(int64_t r) {
    int64_t v = r >> 24;
    int64_t m = v % 1024; if (m < 0) m += 1024;
    return ((double)m / 1024.0 - 0.5) * 0.9;
}
W3_EXPORT void w3_fuzzy_cells(int64_t zseed, int n, const int32_t *xs, const int32_t *ys, const int32_t *zs,
                              int32_t *qx, int32_t *qy, int32_t *qz) {
    for (int k = 0; k < n; k++) {
        int x = xs[k] - 2, y = ys[k] - 2, z = zs[k] - 2;
        int px = x >> 2, py = y >> 2, pz = z >> 2;
        double fx = (x & 3) / 4.0, fy = (y & 3) / 4.0, fz = (z & 3) / 4.0;
        double best = 1e300; int bi = 0;
        for (int i = 0; i < 8; i++) {
            int ax = (i >> 2) & 1, ay = (i >> 1) & 1, az = i & 1;
            int64_t cx = px + ax, cy = py + ay, cz = pz + az;
            int64_t r = lcg(zseed, cx); r = lcg(r, cy); r = lcg(r, cz);
            r = lcg(r, cx); r = lcg(r, cy); r = lcg(r, cz);
            double a = fid(r); r = lcg(r, zseed);
            double b = fid(r); r = lcg(r, zseed);
            double c = fid(r);
            double d = (fz - az + c) * (fz - az + c) + (fy - ay + b) * (fy - ay + b) + (fx - ax + a) * (fx - ax + a);
            if (best > d) { best = d; bi = i; }
        }
        qx[k] = px + ((bi >> 2) & 1); qy[k] = py + ((bi >> 1) & 1); qz[k] = pz + (bi & 1);
    }
}

// ── the fuzzy biome of one block from the level's quart biomes ──────────────
typedef struct {
    const int32_t *q;     // quart biomes [96][QD][QW]
    int qx0, qz0, QW, QD;
    int64_t zseed;
} W3Biomes;

W3_EXPORT int w3_biome(const W3Biomes *B, int x, int y, int z) {
    int32_t xs = x, ys = y, zs = z, qx, qy, qz;
    w3_fuzzy_cells(B->zseed, 1, &xs, &ys, &zs, &qx, &qy, &qz);
    if (qy < -16) qy = -16;
    if (qy > 79) qy = 79;
    int i = qx - B->qx0, k = qz - B->qz0;
    if (i < 0 || i >= B->QW || k < 0 || k >= B->QD) return -1;
    return B->q[((size_t)(qy + 16) * B->QD + k) * B->QW + i];
}

// many blocks at once (the terrain's surface rules)
// the corners' fiddles cached over the quart window (many blocks share them)
typedef struct { double *fc; uint8_t *ok; int16_t *uni; int CW, CD, CY, X0, Z0, Y0; } BCache;   // uni (23/12): below

static int bc_init(BCache *c, const W3Biomes *B) {
    c->CW = B->QW + 2; c->CD = B->QD + 2; c->CY = 100; c->X0 = B->qx0 - 1; c->Z0 = B->qz0 - 1; c->Y0 = -19;
    size_t nc = (size_t)c->CW * c->CD * c->CY;
    c->fc = (double *)malloc(nc * 3 * sizeof(double));
    c->ok = (uint8_t *)calloc(nc, 1);
    c->uni = (int16_t *)calloc(nc, sizeof(int16_t));
    if (!c->fc || !c->ok || !c->uni) { free(c->fc); free(c->ok); free(c->uni); c->fc = NULL; c->ok = NULL; c->uni = NULL; return 0; }
    return 1;
}
static void bc_free(BCache *c) { free(c->fc); free(c->ok); free(c->uni); c->fc = NULL; c->ok = NULL; c->uni = NULL; }

static inline int bc_quart(const W3Biomes *B, int qx, int qy, int qz) {
    if (qy < -16) qy = -16;
    if (qy > 79) qy = 79;
    int i = qx - B->qx0, k = qz - B->qz0;
    return (i < 0 || i >= B->QW || k < 0 || k >= B->QD) ? -1 : B->q[((size_t)(qy + 16) * B->QD + k) * B->QW + i];
}

static int bc_biome(BCache *C, const W3Biomes *B, int bx, int by, int bz) {
    if (!C->fc) return w3_biome(B, bx, by, bz);
    int64_t zseed = B->zseed;
    int x = bx - 2, y = by - 2, z = bz - 2;
    int px = x >> 2, py = y >> 2, pz = z >> 2;
    // (23/12) the 8 quarts around are one biome (most of the time): whichever is the nearest, it is the answer
    // (uni: 0 unknown, 1 several, else the biome + 3)
    const int ux = px - C->X0, uy = py - C->Y0, uz = pz - C->Z0;
    if (ux >= 0 && ux < C->CW && uy >= 0 && uy < C->CY && uz >= 0 && uz < C->CD) {
        int16_t *u = &C->uni[((size_t)uy * C->CD + uz) * C->CW + ux];
        if (!*u) {
            const int b0 = bc_quart(B, px, py, pz);
            int same = b0 >= -1 && b0 < 32000;
            for (int i = 1; i < 8 && same; i++) same = bc_quart(B, px + (i >> 2), py + ((i >> 1) & 1), pz + (i & 1)) == b0;
            *u = same ? (int16_t)(b0 + 3) : 1;
        }
        if (*u != 1) return *u - 3;
    }
    double fx = (x & 3) / 4.0, fy = (y & 3) / 4.0, fz = (z & 3) / 4.0;
    double best = 1e300; int bi = 0;
    for (int i = 0; i < 8; i++) {
        int ax = (i >> 2) & 1, ay = (i >> 1) & 1, az = i & 1;
        int64_t cx = px + ax, cy = py + ay, cz = pz + az;
        int ix = (int)cx - C->X0, iy = (int)cy - C->Y0, iz = (int)cz - C->Z0;
        double a, b, c;
        size_t ci = 0;
        int in = ix >= 0 && ix < C->CW && iy >= 0 && iy < C->CY && iz >= 0 && iz < C->CD;
        if (in) ci = ((size_t)iy * C->CD + iz) * C->CW + ix;
        if (in && C->ok[ci]) { a = C->fc[3 * ci]; b = C->fc[3 * ci + 1]; c = C->fc[3 * ci + 2]; }
        else {
            int64_t r = lcg(zseed, cx); r = lcg(r, cy); r = lcg(r, cz);
            r = lcg(r, cx); r = lcg(r, cy); r = lcg(r, cz);
            a = fid(r); r = lcg(r, zseed);
            b = fid(r); r = lcg(r, zseed);
            c = fid(r);
            if (in) { C->fc[3 * ci] = a; C->fc[3 * ci + 1] = b; C->fc[3 * ci + 2] = c; C->ok[ci] = 1; }
        }
        double d = (fz - az + c) * (fz - az + c) + (fy - ay + b) * (fy - ay + b) + (fx - ax + a) * (fx - ax + a);
        if (best > d) { best = d; bi = i; }
    }
    return bc_quart(B, px + ((bi >> 2) & 1), py + ((bi >> 1) & 1), pz + (bi & 1));
}

W3_EXPORT void w3_biomes_at(const W3Biomes *B, int n, const int64_t *xs, const int64_t *ys, const int64_t *zs,
                            int32_t *out) {
    BCache C;
    bc_init(&C, B);
    for (int k = 0; k < n; k++) out[k] = bc_biome(&C, B, (int)xs[k], (int)ys[k], (int)zs[k]);
    bc_free(&C);
}

// stoneDepthAbove / stoneDepthBelow / waterHeight of every cell of a chunk (world3d.World3D._depths)
// flat [H][ncol]: 0 stone, 1 air, 2 water, 3 lava. wh = INT64_MIN when no fluid since the last air above.
W3_EXPORT void w3_depths(const uint8_t *flat, int H, int ncol, int64_t *sa, int64_t *sb, int64_t *wh) {
    for (int c = 0; c < ncol; c++) {
        int64_t cnt = 0, ffy = INT64_MIN;
        for (int y = H - 1; y >= 0; y--) {
            uint8_t v = flat[(size_t)y * ncol + c];
            if (v == 1) { cnt = 0; ffy = INT64_MIN; }
            else if (v == 0) cnt++;
            else if (ffy == INT64_MIN) ffy = (int64_t)y + MIN_Y + 1;
            sa[(size_t)y * ncol + c] = cnt;
            wh[(size_t)y * ncol + c] = ffy;
        }
        int64_t last = -1;
        for (int y = 0; y < H; y++) {
            if (flat[(size_t)y * ncol + c] != 0) last = y;
            sb[(size_t)y * ncol + c] = y - last;
        }
    }
}

// ── noise biomes by columns (the climate once per column, the depth per height) ──
#include <stdlib.h>
#include "biomenoise.h"

W3_EXPORT void *w3_bn_new(int mc, uint64_t seed, int large) {
    BiomeNoise *bn = (BiomeNoise *)calloc(1, sizeof(BiomeNoise));
    if (!bn) return NULL;
    initBiomeNoise(bn, mc);
    setBiomeSeed(bn, seed, large);
    return bn;
}

W3_EXPORT void w3_bn_free(void *p) { free(p); }

// out [sy][sz][sx]: the noise biomes at quart (qx0 + i, qy0 + k, qz0 + j) — as sampleBiomeNoise
// single quarts (the far LOD's surface biomes): the same computation as w3_quart_box
W3_EXPORT void w3_quart_points(void *p, int mc, int n, const int32_t *qx, const int32_t *qy, const int32_t *qz,
                               int32_t *out) {
    const BiomeNoise *bn = (const BiomeNoise *)p;
    for (int k = 0; k < n; k++) {
        int x = qx[k], z = qz[k], y = qy[k];
        double px = x, pz = z;
        px += sampleDoublePerlin(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
        pz += sampleDoublePerlin(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
        float c = sampleDoublePerlin(&bn->climate[NP_CONTINENTALNESS], px, 0, pz);
        float e = sampleDoublePerlin(&bn->climate[NP_EROSION], px, 0, pz);
        float w = sampleDoublePerlin(&bn->climate[NP_WEIRDNESS], px, 0, pz);
        float pv = -(fabsf(fabsf(w) - 0.6666667F) - 0.33333334F) * 3.0F;
        float np_param[] = { c, e, pv, w };
        double off = getSpline(bn->sp, np_param) + 0.015F;
        float t = sampleDoublePerlin(&bn->climate[NP_TEMPERATURE], px, 0, pz);
        float h = sampleDoublePerlin(&bn->climate[NP_HUMIDITY], px, 0, pz);
        int64_t np[6];
        np[0] = (int64_t)(10000.0F * t);
        np[1] = (int64_t)(10000.0F * h);
        np[2] = (int64_t)(10000.0F * c);
        np[3] = (int64_t)(10000.0F * e);
        np[5] = (int64_t)(10000.0F * w);
        float d = 1.0 - (y * 4) / 128.0 - 83.0 / 160.0 + off;
        np[4] = (int64_t)(10000.0F * d);
        out[k] = climateToBiome(mc, (const uint64_t *)np, NULL);
    }
}

// (22/11) the same in the game's order (ChunkAccess.fillBiomesFromNoise: per chunk, sections bottom-up, x, y, z),
// each search starting from the previous result like Climate.RTree's lastResult (3x faster; exact ties then
// resolve as in the game, except the first quart of a chunk, whose hint the game takes from its previous chunk).
// qx0, qz0, sx, sz: multiples of 4; qy0, sy: multiples of 4.
W3_EXPORT void w3_quart_box_game(void *p, int mc, int qx0, int qz0, int sx, int sz, int qy0, int sy, int32_t *out) {
    const BiomeNoise *bn = (const BiomeNoise *)p;
    int64_t np[16][6];
    double off[16];
    for (int cz = 0; cz < sz; cz += 4)
        for (int cx = 0; cx < sx; cx += 4) {
            for (int a = 0; a < 4; a++)
                for (int b = 0; b < 4; b++) {
                    int x = qx0 + cx + a, z = qz0 + cz + b;
                    double px = x, pz = z;
                    px += sampleDoublePerlin(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
                    pz += sampleDoublePerlin(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
                    float c = sampleDoublePerlin(&bn->climate[NP_CONTINENTALNESS], px, 0, pz);
                    float e = sampleDoublePerlin(&bn->climate[NP_EROSION], px, 0, pz);
                    float w = sampleDoublePerlin(&bn->climate[NP_WEIRDNESS], px, 0, pz);
                    float pv = -(fabsf(fabsf(w) - 0.6666667F) - 0.33333334F) * 3.0F;
                    float np_param[] = { c, e, pv, w };
                    off[a * 4 + b] = getSpline(bn->sp, np_param) + 0.015F;
                    float t = sampleDoublePerlin(&bn->climate[NP_TEMPERATURE], px, 0, pz);
                    float h = sampleDoublePerlin(&bn->climate[NP_HUMIDITY], px, 0, pz);
                    int64_t *q = np[a * 4 + b];
                    q[0] = (int64_t)(10000.0F * t);
                    q[1] = (int64_t)(10000.0F * h);
                    q[2] = (int64_t)(10000.0F * c);
                    q[3] = (int64_t)(10000.0F * e);
                    q[5] = (int64_t)(10000.0F * w);
                }
            // the game's hint here is the last quart of the previous chunk it generated (the top of a section
            // column): this chunk's own last quart is the closest guess
            uint64_t dat = 0;
            {
                int64_t *q = np[15];
                float d = 1.0 - ((qy0 + sy - 1) * 4) / 128.0 - 83.0 / 160.0 + off[15];
                q[4] = (int64_t)(10000.0F * d);
                climateToBiome(mc, (const uint64_t *)q, &dat);
            }
            for (int sec = 0; sec < sy; sec += 4)
                for (int a = 0; a < 4; a++)
                    for (int k = sec; k < sec + 4; k++)
                        for (int b = 0; b < 4; b++) {
                            int y = qy0 + k;
                            int64_t *q = np[a * 4 + b];
                            float d = 1.0 - (y * 4) / 128.0 - 83.0 / 160.0 + off[a * 4 + b];
                            q[4] = (int64_t)(10000.0F * d);
                            out[((size_t)k * sz + cz + b) * sx + cx + a] = climateToBiome(mc, (const uint64_t *)q, &dat);
                        }
        }
}

W3_EXPORT void w3_quart_box(void *p, int mc, int qx0, int qz0, int sx, int sz, int qy0, int sy, int32_t *out) {
    const BiomeNoise *bn = (const BiomeNoise *)p;
    for (int j = 0; j < sz; j++)
        for (int i = 0; i < sx; i++) {
            int x = qx0 + i, z = qz0 + j;
            double px = x, pz = z;
            px += sampleDoublePerlin(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
            pz += sampleDoublePerlin(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
            float c = sampleDoublePerlin(&bn->climate[NP_CONTINENTALNESS], px, 0, pz);
            float e = sampleDoublePerlin(&bn->climate[NP_EROSION], px, 0, pz);
            float w = sampleDoublePerlin(&bn->climate[NP_WEIRDNESS], px, 0, pz);
            float pv = -(fabsf(fabsf(w) - 0.6666667F) - 0.33333334F) * 3.0F;
            float np_param[] = { c, e, pv, w };
            double off = getSpline(bn->sp, np_param) + 0.015F;
            float t = sampleDoublePerlin(&bn->climate[NP_TEMPERATURE], px, 0, pz);
            float h = sampleDoublePerlin(&bn->climate[NP_HUMIDITY], px, 0, pz);
            int64_t np[6];
            np[0] = (int64_t)(10000.0F * t);
            np[1] = (int64_t)(10000.0F * h);
            np[2] = (int64_t)(10000.0F * c);
            np[3] = (int64_t)(10000.0F * e);
            np[5] = (int64_t)(10000.0F * w);
            for (int k = 0; k < sy; k++) {
                int y = qy0 + k;
                float d = 1.0 - (y * 4) / 128.0 - 83.0 / 160.0 + off;
                np[4] = (int64_t)(10000.0F * d);
                out[((size_t)k * sz + j) * sx + i] = climateToBiome(mc, (const uint64_t *)np, NULL);
            }
        }
}

/* ═══════════════════════════════════════════════════════════════════════════
   (22/11) the decoration VM: placed / configured features compiled by deco_vm.py into an int program,
   run here; what isn't ported calls back into Python (same random, same arrays).
   ═══════════════════════════════════════════════════════════════════════════ */
enum {
    IP_CONST = 1, IP_UNIFORM, IP_BIASED, IP_CLAMPED, IP_TRAP, IP_WEIGHTED, IP_CLAMPED_NORMAL,
    HP_CONST = 20, HP_UNIFORM, HP_TRAP, HP_BIASED, HP_VBIASED, HP_WEIGHTED,
    PR_TRUE = 40, PR_NOT, PR_ALL, PR_ANY, PR_BITMAP, PR_FLAG, PR_INSIDE, PR_SURVIVE, PR_STURDY, PR_BELOW_HM,
    SP_SIMPLE = 60, SP_WEIGHTED, SP_ROTATED, SP_RANDINT, SP_RULE, SP_PY, SP_NOISE,
    PM_COUNT = 80, PM_IN_SQUARE, PM_HEIGHT_RANGE, PM_HEIGHTMAP, PM_BIOME, PM_RARITY, PM_SWD, PM_SRT, PM_BPF,
    PM_ENV_SCAN, PM_RANDOM_OFFSET, PM_NOISE_COUNT, PM_NOISE_THRESHOLD, PM_FIXED, PM_OFFSET, PM_EVERY_LAYER, PM_NONE,
    PF = 120,
    CF_PY = 130, CF_ORE, CF_SCATTERED_ORE, CF_SIMPLE_BLOCK, CF_RANDOM_PATCH, CF_BLOCK_COLUMN, CF_RANDOM_SELECTOR,
    CF_SIMPLE_RANDOM, CF_RANDOM_BOOL, CF_WEIGHTED, CF_SEQUENCE, CF_SEAGRASS, CF_KELP, CF_SEA_PICKLE, CF_SPRING,
    CF_DISK, CF_VINES, CF_BAMBOO, CF_NONE, CF_TREE, CF_VEG_PATCH, CF_MULTIFACE, CF_SCULK, CF_POINTED, CF_CLUSTER,
    CF_CREVASSE,
    FP_CONST = 180, FP_UNIFORM, FP_CLAMPED_NORMAL, FP_TRAP
};
#define F_MOTION 2
#define F_SOLID 4
#define F_REPLACEABLE 8
#define F_FULL 128
#define F_STURDY_UP 64
#define F_STURDY_DOWN 1024
#define F_STURDY_SIDE 2048

// (22/11) the noises of mcnoise.py (Normal = two PerlinNoise of ImprovedNoise octaves; PerlinSimplex), same arithmetic
typedef struct { int32_t present, pad; double xo, yo, zo, amp; int32_t p[256]; } NLev;
typedef struct { int32_t n, pad; double f_in, f_val; NLev lv[16]; } NPerlin;
typedef struct { NPerlin a, b; double k; } NNormal;
typedef struct { int32_t n, pad; double f_in, f_val; NLev lv[4]; } NSimplex;

static const double NGRAD[16][3] = {{1,1,0},{-1,1,0},{1,-1,0},{-1,-1,0},{1,0,1},{-1,0,1},{1,0,-1},{-1,0,-1},
    {0,1,1},{0,-1,1},{0,1,-1},{0,-1,-1},{1,1,0},{0,-1,1},{-1,1,0},{0,-1,-1}};
static inline double n_gd(int h, double x, double y, double z) { const double *g = NGRAD[h & 15]; return g[0] * x + g[1] * y + g[2] * z; }
static inline double n_sm(double t) { return t * t * t * (t * (t * 6.0 - 15.0) + 10.0); }
static inline double n_lerp(double a, double p0, double p1) { return p0 + a * (p1 - p0); }
#ifdef W3_AVX2
static const double NGX[16] = {1,-1,1,-1,1,-1,1,-1,0,0,0,0,1,0,-1,0}, NGY[16] = {1,1,-1,-1,0,0,0,0,1,-1,1,-1,1,-1,1,-1},
                    NGZ[16] = {0,0,0,0,1,1,-1,-1,1,1,-1,-1,0,1,0,-1};
// (23/12) the 8 corners by 4: the same operations in the same order (the same bits)
__attribute__((target("avx2")))
static double n_improved(const NLev *L, double x, double y, double z) {
    x = x + L->xo; y = y + L->yo; z = z + L->zo;
    double xf = floor(x), yf = floor(y), zf = floor(z);
    double xr = x - xf, yr = y - yf, zr = z - zf;
    int64_t xi = (int64_t)xf, yi = (int64_t)yf, zi = (int64_t)zf;
    const int32_t *P = L->p;
    int64_t x0 = P[xi & 255], x1 = P[(xi + 1) & 255];
    int64_t y00 = P[(x0 + yi) & 255], y01 = P[(x0 + yi + 1) & 255], y10 = P[(x1 + yi) & 255], y11 = P[(x1 + yi + 1) & 255];
    const int g0 = P[(y00 + zi) & 255] & 15, g1 = P[(y01 + zi) & 255] & 15, g2 = P[(y00 + zi + 1) & 255] & 15, g3 = P[(y01 + zi + 1) & 255] & 15;
    const int h0 = P[(y10 + zi) & 255] & 15, h1 = P[(y11 + zi) & 255] & 15, h2 = P[(y10 + zi + 1) & 255] & 15, h3 = P[(y11 + zi + 1) & 255] & 15;
#define G4(t, a, b, c, d) _mm256_insertf128_pd(_mm256_castpd128_pd256(_mm_loadh_pd(_mm_load_sd(t + a), t + b)), _mm_loadh_pd(_mm_load_sd(t + c), t + d), 1)
    const __m256d Y = _mm256_sub_pd(_mm256_set1_pd(yr), _mm256_setr_pd(0, 1, 0, 1)), Z = _mm256_sub_pd(_mm256_set1_pd(zr), _mm256_setr_pd(0, 0, 1, 1));
    const __m256d d0 = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(G4(NGX, g0, g1, g2, g3), _mm256_set1_pd(xr)), _mm256_mul_pd(G4(NGY, g0, g1, g2, g3), Y)), _mm256_mul_pd(G4(NGZ, g0, g1, g2, g3), Z));
    const __m256d d1 = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(G4(NGX, h0, h1, h2, h3), _mm256_set1_pd(xr - 1.0)), _mm256_mul_pd(G4(NGY, h0, h1, h2, h3), Y)), _mm256_mul_pd(G4(NGZ, h0, h1, h2, h3), Z));
#undef G4
    const double a = n_sm(xr), b = n_sm(yr), c = n_sm(zr);
    const __m256d q = _mm256_add_pd(d0, _mm256_mul_pd(_mm256_set1_pd(a), _mm256_sub_pd(d1, d0)));      // y0z0 y1z0 y0z1 y1z1
    const __m128d lo = _mm256_castpd256_pd128(q), hi = _mm256_extractf128_pd(q, 1);
    const __m128d p0 = _mm_unpacklo_pd(lo, hi), p1 = _mm_unpackhi_pd(lo, hi);
    const __m128d r = _mm_add_pd(p0, _mm_mul_pd(_mm_set1_pd(b), _mm_sub_pd(p1, p0)));
    return n_lerp(c, _mm_cvtsd_f64(r), _mm_cvtsd_f64(_mm_unpackhi_pd(r, r)));
}
#else
static double n_improved(const NLev *L, double x, double y, double z) {
    x = x + L->xo; y = y + L->yo; z = z + L->zo;
    double xf = floor(x), yf = floor(y), zf = floor(z);
    double xr = x - xf, yr = y - yf, zr = z - zf;
    int64_t xi = (int64_t)xf, yi = (int64_t)yf, zi = (int64_t)zf;
    const int32_t *P = L->p;
    int64_t x0 = P[xi & 255], x1 = P[(xi + 1) & 255];
    int64_t y00 = P[(x0 + yi) & 255], y01 = P[(x0 + yi + 1) & 255], y10 = P[(x1 + yi) & 255], y11 = P[(x1 + yi + 1) & 255];
    double d000 = n_gd(P[(y00 + zi) & 255], xr, yr, zr), d100 = n_gd(P[(y10 + zi) & 255], xr - 1.0, yr, zr);
    double d010 = n_gd(P[(y01 + zi) & 255], xr, yr - 1.0, zr), d110 = n_gd(P[(y11 + zi) & 255], xr - 1.0, yr - 1.0, zr);
    double d001 = n_gd(P[(y00 + zi + 1) & 255], xr, yr, zr - 1.0), d101 = n_gd(P[(y10 + zi + 1) & 255], xr - 1.0, yr, zr - 1.0);
    double d011 = n_gd(P[(y01 + zi + 1) & 255], xr, yr - 1.0, zr - 1.0), d111 = n_gd(P[(y11 + zi + 1) & 255], xr - 1.0, yr - 1.0, zr - 1.0);
    double a = n_sm(xr), b = n_sm(yr), c = n_sm(zr);
    return n_lerp(c, n_lerp(b, n_lerp(a, d000, d100), n_lerp(a, d010, d110)), n_lerp(b, n_lerp(a, d001, d101), n_lerp(a, d011, d111)));
}
#endif
static inline double n_wrap(double d) { return d - floor(d / 3.3554432E7 + 0.5) * 3.3554432E7; }
static double n_perlin(const NPerlin *P, double x, double y, double z) {
    double d = 0.0, e = P->f_in, f = P->f_val;
    for (int k = 0; k < P->n; k++) {
        if (P->lv[k].present) d = d + P->lv[k].amp * n_improved(&P->lv[k], n_wrap(x * e), n_wrap(y * e), n_wrap(z * e)) * f;
        e *= 2.0; f /= 2.0;
    }
    return d;
}
static double n_normal(const NNormal *N, double x, double y, double z) {
    double q = 1.0181268882175227;
    return (n_perlin(&N->a, x, y, z) + n_perlin(&N->b, x * q, y * q, z * q)) * N->k;
}
static double n_simplex1(const NLev *L, double x, double y) {
    static const double F2 = 0.36602540378443865, G2 = 0.21132486540518713;   // set at runtime below
    (void)F2; (void)G2;
    double f2 = 0.5 * (sqrt(3.0) - 1.0), g2 = (3.0 - sqrt(3.0)) / 6.0;
    const int32_t *P = L->p;
    double d = (x + y) * f2;
    double i = floor(x + d), j = floor(y + d);
    double e = (i + j) * g2;
    double h = x - (i - e), k = y - (j - e);
    int l = h > k ? 1 : 0, m = h > k ? 0 : 1;
    double n = h - l + g2, o = k - m + g2;
    double q = h - 1.0 + 2.0 * g2, r = k - 1.0 + 2.0 * g2;
    int64_t s = (int64_t)i & 255, t = (int64_t)j & 255;
    int u = P[(s + P[t]) & 255] % 12, v = P[(s + l + P[(t + m) & 255]) & 255] % 12, w = P[(s + 1 + P[(t + 1) & 255]) & 255] % 12;
    double c[3]; double xs[3] = {h, n, q}, ys[3] = {k, o, r}; int gi[3] = {u, v, w};
    for (int a = 0; a < 3; a++) {
        double dd0 = 0.5 - xs[a] * xs[a] - ys[a] * ys[a];
        double dd = dd0 * dd0;
        c[a] = dd0 < 0.0 ? 0.0 : dd * dd * (NGRAD[gi[a]][0] * xs[a] + NGRAD[gi[a]][1] * ys[a]);
    }
    return 70.0 * (c[0] + c[1] + c[2]);
}
static double n_psimplex(const NSimplex *S, double x, double y) {
    double d = 0.0, e = S->f_in, f = S->f_val;
    for (int k = 0; k < S->n; k++) {
        if (S->lv[k].present) d = d + n_simplex1(&S->lv[k], x * e, y * e) * f;
        e /= 2.0; f *= 2.0;
    }
    return d;
}
W3_EXPORT double w3_noise_normal(const NNormal *N, double x, double y, double z) { return n_normal(N, x, y, z); }
// (23/12) many points at once (mcnoise.Normal.value)
W3_EXPORT void w3_noise_normal_n(const NNormal *N, int n, const double *x, const double *y, const double *z, double *out) {
    for (int k = 0; k < n; k++) out[k] = n_normal(N, x[k], y[k], z[k]);
}

/* (23/12) world3d.World3D._ore_veins in C, the same arithmetic: the copper / iron veins of a chunk. flat [384][256]
 * (0: stone); out [384][256], zero before; ids: raw copper, copper ore, granite, raw iron, iron ore, tuff. The noises
 * of the ridges are worked out only for the cells with a candidate. Returns how many blocks. */
#define V_Y0 (-60)
#define V_Y1 51
static inline double v_tri(const double *c, int ix, int iy, int iz, double fx, double fy, double fz) {
#define VC(dx, dy, dz) c[((ix + dx) * 16 + iy + dy) * 5 + iz + dz]
#define VL(dx, dz) (VC(dx, 0, dz) + fy * (VC(dx, 1, dz) - VC(dx, 0, dz)))
    const double x00 = VL(0, 0), x10 = VL(1, 0), x01 = VL(0, 1), x11 = VL(1, 1);
    const double z0 = x00 + fx * (x10 - x00), z1 = x01 + fx * (x11 - x01);
    return z0 + fz * (z1 - z0);
#undef VL
#undef VC
}
W3_EXPORT int w3_ore_veins(const uint8_t *flat, const NNormal *nt, const NNormal *na, const NNormal *nb, const NNormal *ng,
                           uint64_t flo, uint64_t fhi, int x0, int z0, int v263, const int32_t *ids, uint16_t *out) {
    double T[5 * 16 * 5], A[5 * 16 * 5], B[5 * 16 * 5];
    uint8_t okA[5 * 16 * 5];
    memset(okA, 0, sizeof okA);
    int cnt = 0;
    const double off = v263 ? 1.0 : 0.0;
#define V_IN(y) (v263 ? (y) >= -64 && (y) < 57 : (y) >= V_Y0 && (y) < V_Y1 + 1)
    for (int i = 0; i < 5; i++)
        for (int j = 0; j < 16; j++)
            for (int k = 0; k < 5; k++) {
                const int y = MIN_Y + 8 * j;
                T[(i * 16 + j) * 5 + k] = V_IN(y) ? n_normal(nt, (double)(x0 + 4 * i) * 1.5, (double)y * 1.5, (double)(z0 + 4 * k) * 1.5) : 0.0;
            }
    for (int y = V_Y0; y <= V_Y1; y++) {
        const int iy = (y - MIN_Y) / 8;
        const double fy = ((y - MIN_Y) % 8) / 8.0;
        const uint8_t *fl = flat + (size_t)(y - MIN_Y) * 256;
        for (int z = 0; z < 16; z++)
            for (int x = 0; x < 16; x++) {
                if (fl[z * 16 + x]) continue;
                const int ix = x / 4, iz = z / 4;
                const double fx = (x % 4) / 4.0, fz = (z % 4) / 4.0;
                const double tog = v_tri(T, ix, iy, iz, fx, fy, fz);
                const int cop = tog > 0.0;
                const double e = fabs(tog);
                const int j = (cop ? 50 : -8) - y, k = y - (cop ? 0 : -60);
                if (k < 0 || (v263 ? j <= 0 : j < 0)) continue;
                double t = (double)(j < k ? j : k) / 20.0;
                t = t < 0.0 ? 0.0 : t > 1.0 ? 1.0 : t;
                if (e + (-0.2 + t * (0.0 - -0.2)) < (double)0.4f) continue;
                const int wx = x0 + x, wz = z0 + z;
                int32_t g32 = (int32_t)(uint32_t)((uint64_t)(int64_t)wx * 3129871ULL);
                int64_t s = (int64_t)g32 ^ (int64_t)((uint64_t)(int64_t)wz * 116129781ULL) ^ (int64_t)y;
                s = (int64_t)((uint64_t)s * (uint64_t)s * 42317861ULL + (uint64_t)s * 11ULL);
                Xr r = { (uint64_t)(s >> 16) ^ flo, fhi };
                if (r.lo == 0 && r.hi == 0) { r.lo = 0x9E3779B97F4A7C15ULL; r.hi = 0x6A09E667F3BCC909ULL; }
                const float r1 = (float)(xr_long(&r) >> 40) * 5.9604645E-8f;
                if (r1 > 0.7f) continue;
                for (int q = 0; q < 8; q++) {                    // the ridges at the cell's corners
                    const int a = ix + (q >> 2), b = iy + ((q >> 1) & 1), c = iz + (q & 1), m = (a * 16 + b) * 5 + c;
                    if (okA[m]) continue;
                    okA[m] = 1;
                    const int yy = MIN_Y + 8 * b;
                    if (V_IN(yy)) {
                        const double X = (double)(x0 + 4 * a) * 4.0, Y = (double)yy * 4.0, Z = (double)(z0 + 4 * c) * 4.0;
                        A[m] = n_normal(na, X, Y, Z); B[m] = n_normal(nb, X, Y, Z);
                    } else A[m] = B[m] = off;
                }
                const double va = fabs(v_tri(A, ix, iy, iz, fx, fy, fz)), vb = fabs(v_tri(B, ix, iy, iz, fx, fy, fz));
                if (-0.08 + (va > vb ? va : vb) >= 0.0) continue;
                double tg = (e - (double)0.4f) / ((double)0.6f - (double)0.4f);
                tg = tg < 0.0 ? 0.0 : tg > 1.0 ? 1.0 : tg;
                const double g = (double)0.1f + tg * ((double)0.3f - (double)0.1f);
                const float r2 = (float)(xr_long(&r) >> 40) * 5.9604645E-8f;
                const float r3 = (float)(xr_long(&r) >> 40) * 5.9604645E-8f;
                const int ore = (double)r2 < g && n_normal(ng, wx, y, wz) > (double)-0.3f;
                out[(size_t)(y - MIN_Y) * 256 + z * 16 + x] = (uint16_t)ids[(cop ? 0 : 3) + (ore ? (r3 < 0.02f ? 0 : 1) : 2)];
                cnt++;
            }
    }
    return cnt;
}
W3_EXPORT double w3_noise_psimplex(const NSimplex *S, double x, double y) { return n_psimplex(S, x, y); }

typedef int (*PyFeature)(int cf, int x, int y, int z, uint64_t *rng);   // returns placed
typedef int (*PyProvider)(int sp, int x, int y, int z, uint64_t *rng);  // returns a state (-1: none)
typedef int (*PyNoise)(int which, double x, double z, double *out);

typedef struct {
    const int32_t *prog;          // the program
    const uint8_t *bm;            // bitmaps [nbm][cap] over states
    int cap;
    // per state tables (cap)
    const int32_t *block;         // block index (same block = same index)
    const int8_t *half;           // 0 none, 1 lower, 2 upper (double plants, tall seagrass)
    const int32_t *lower, *upper; // the lower / upper half of a double plant state (-1)
    const int32_t *wl_t, *wl_f;   // waterlogged = true / false variant (-1: no property)
    const uint8_t *fluid;         // 0 none, 1 water, 2 lava; | 4 source
    const int32_t *surv;          // survival rule per state: kind | (bitmap << 8) (see deco_vm)
    const int32_t *surv2;         // a second bitmap (adjacent / override / bad)
    const uint8_t *leaf;          // leaves (heightmap MOTION_BLOCKING_NO_LEAVES)
    int water, water_flow, kelp, kelp_plant, seagrass, tall_seagrass_l, tall_seagrass_u, sea_pickle1;
    int bamboo_trunk, bamboo_top_l, bamboo_final_l, bamboo_top_s, podzol, vine[6];
    const int32_t *kelp_age;      // kelp states by age (0..25)
    const uint8_t *biome_ok;      // [256] the top feature's biomes (set per call)
    PyFeature pyf;
    PyProvider pyp;
    PyNoise pyn;
    W3Level *L;
    const int32_t *axis;          // per state: the axis = x / y / z variant (-1: none) [cap][3]
    const NNormal *noises;        // the noise providers' noises
    const NSimplex *bin;          // BIOME_INFO_NOISE (NULL: Python)
    // (27/11) TreeFeature's updateLeaves + updateShapeAtEdge (deco_trees.update_leaves_and_edges)
    const uint8_t *eflag;         // per state: 1 vine, 2 double plant, 4 breaks when it can't survive, 8 #logs
    const int8_t *edist;          // per state: the leaves' distance (-1: none)
    const int32_t *edset;         // [cap][8]: the state with distance d (-1)
    const uint8_t *vmask;         // per vine state: up 1, north 2, south 4, west 8, east 16
    const int32_t *vstate;        // [32]: the vine state of a mask
    int air;
    const uint8_t *sturdy6;       // (04/12) per state: the faces it is sturdy on (blocks3d.sturdy_mask)
    const int16_t *mface;         // (04/12) per multiface state (glow lichen, sculk vein): faces | waterlogged << 6; -1
    double *gauss;                // (04/12) the chunk random's cached gaussian, shared with Python: [has, value]
} VM;

static int ip_eval(const VM *vm, int n, Xr *r);
static W3_TLS const W3Biomes *g_bio = NULL;   // set per w3_vm_place call (per thread)

static inline int bm_has(const VM *vm, int b, int s) { return s >= 0 && s < vm->cap && vm->bm[(size_t)b * vm->cap + s]; }

/* (04/12) nextGaussian of the chunk's random (deco_core._Bits.next_gaussian): its cached second value lives in
   vm->gauss, which the Python features read and write too (deco_vm) */
static double xr_gaussian(const VM *vm, Xr *r) {
    double *g = vm->gauss;
    if (g && g[0] != 0.0) { g[0] = 0.0; return g[1]; }
    double v1, v2, s;
    for (;;) {
        v1 = 2.0 * xr_double(r) - 1.0;
        v2 = 2.0 * xr_double(r) - 1.0;
        s = v1 * v1 + v2 * v2;
        if (s < 1.0 && s != 0.0) break;
    }
    double m = sqrt(-2.0 * log(s) / s);
    if (g) { g[0] = 1.0; g[1] = v2 * m; }
    return v1 * m;
}

static int ip_eval(const VM *vm, int n, Xr *r) {
    const int32_t *p = vm->prog + n;
    switch (p[0]) {
    case IP_CLAMPED_NORMAL: {    // [op, mean_f, dev_f, min_f, max_f] (deco_core.int_provider)
        float mean, dev, a, b;
        memcpy(&mean, &p[1], 4); memcpy(&dev, &p[2], 4); memcpy(&a, &p[3], 4); memcpy(&b, &p[4], 4);
        float g = (float)xr_gaussian(vm, r);
        float t = g * dev;
        float v = mean + t;
        if (v < a) v = a;
        if (v > b) v = b;
        return (int)v;
    }
    case IP_CONST: return p[1];
    case IP_UNIFORM: return xr_int(r, p[2] - p[1] + 1) + p[1];
    case IP_BIASED: return p[1] + xr_int(r, xr_int(r, p[2] - p[1] + 1) + 1);
    case IP_CLAMPED: { int v = ip_eval(vm, p[1], r); return v < p[2] ? p[2] : v > p[3] ? p[3] : v; }
    case IP_TRAP: {
        int a = p[1], b = p[2], pl = p[3];
        if (pl == 0 && b == -a) return xr_int(r, b + 1) - xr_int(r, b + 1);
        int rng = b - a;
        if (pl == rng) return xr_int(r, b - a + 1) + a;
        int ps = (rng - pl) / 2, pe = rng - ps;
        int u = xr_int(r, pe + 1);
        return a + u + xr_int(r, ps + 1);
    }
    case IP_WEIGHTED: {
        int k = p[1], tot = p[2], v = xr_int(r, tot);
        for (int i = 0; i < k; i++) { v -= p[3 + 2 * i]; if (v < 0) return ip_eval(vm, p[4 + 2 * i], r); }
        return ip_eval(vm, p[4 + 2 * (k - 1)], r);
    }
    }
    return 0;
}

static int hp_eval(const VM *vm, int n, Xr *r) {
    const int32_t *p = vm->prog + n;
    switch (p[0]) {
    case HP_CONST: return p[1];
    case HP_UNIFORM: return p[1] > p[2] ? p[1] : xr_int(r, p[2] - p[1] + 1) + p[1];
    case HP_TRAP: {
        int a = p[1], b = p[2], pl = p[3];
        if (a > b) return a;
        int rng = b - a;
        if (pl >= rng) return xr_int(r, b - a + 1) + a;
        int ps = (rng - pl) / 2, pe = rng - ps;
        int u = xr_int(r, pe + 1);
        return a + u + xr_int(r, ps + 1);
    }
    case HP_BIASED: {
        int a = p[1], b = p[2], in = p[3];
        if (b - a - in + 1 <= 0) return a;
        int lim = xr_int(r, b - a - in + 1);
        return xr_int(r, lim + in) + a;
    }
    case HP_VBIASED: {
        int a = p[1], b = p[2], in = p[3];
        if (b - a - in + 1 <= 0) return a;
        #define MN(lo, hi) ((lo) >= (hi) ? (lo) : xr_int(r, (hi) - (lo) + 1) + (lo))
        int up = MN(a + in, b);
        int bu = MN(a, up - 1);
        return MN(a, bu - 1 + in);
        #undef MN
    }
    case HP_WEIGHTED: {
        int k = p[1], tot = p[2], v = xr_int(r, tot);
        for (int i = 0; i < k; i++) { v -= p[3 + 2 * i]; if (v < 0) return hp_eval(vm, p[4 + 2 * i], r); }
        return hp_eval(vm, p[4 + 2 * (k - 1)], r);
    }
    }
    return 0;
}

static int survives(const VM *vm, int s, int x, int y, int z);

static int sturdy_dir(const W3Level *L, int s, int d) {
    int f = st_flags(L, s);
    return d == 1 ? (f & F_STURDY_UP) != 0 : d == 0 ? (f & F_STURDY_DOWN) != 0 : (f & F_STURDY_SIDE) != 0;
}

static inline int lv_h(const W3Level *L, int t, int x, int z);

static int pr_eval(const VM *vm, int n, int x, int y, int z) {
    const int32_t *p = vm->prog + n;
    const W3Level *L = vm->L;
    switch (p[0]) {
    case PR_TRUE: return 1;
    case PR_NOT: return !pr_eval(vm, p[1], x, y, z);
    case PR_ALL: for (int i = 0; i < p[1]; i++) if (!pr_eval(vm, p[2 + i], x, y, z)) return 0; return 1;
    case PR_ANY: for (int i = 0; i < p[1]; i++) if (pr_eval(vm, p[2 + i], x, y, z)) return 1; return 0;
    case PR_BITMAP: return bm_has(vm, p[4], lv_get(L, x + p[1], y + p[2], z + p[3]));
    case PR_FLAG: return (st_flags(L, lv_get(L, x + p[1], y + p[2], z + p[3])) & p[4]) != 0;
    case PR_INSIDE: return y + p[1] >= MIN_Y && y + p[1] < MIN_Y + HEIGHT;
    case PR_SURVIVE: return survives(vm, p[4], x + p[1], y + p[2], z + p[3]);
    case PR_STURDY: return sturdy_dir(L, lv_get(L, x + p[1], y + p[2], z + p[3]), p[4]);
    case PR_BELOW_HM: return y < lv_h(L, p[1], x, z);          /* (19/12) 26.4 below_heightmap (no offset) */
    }
    return 0;
}

// ── heightmaps (deco_core.Level._hm_update) ─────────────────────────────────
static int hm_pred(const VM *vm, int t, int s) {
    int f = st_flags(vm->L, s);
    if (t == 0) return !(f & F_AIR);
    if (t == 1) return (f & F_MOTION) != 0;
    int fl = s < vm->cap ? (vm->fluid[s] & 3) : 0;
    int mb = (f & F_MOTION) || fl;
    if (t == 2) return mb;
    return mb && !(s < vm->cap && vm->leaf[s]);
}

static int lv_set(const VM *vm, int x, int y, int z, int s) {
    W3Level *L = vm->L;
    if (!lv_can_write(L, x, y, z) || y < MIN_Y || y >= MIN_Y + HEIGHT) return 0;
    lv_raw_set(L, x, y, z, s);
    int i = x - L->bx0, k = z - L->bz0;
    for (int t = 0; t < 4; t++) {
        int32_t *h = &L->hm[((size_t)t * L->D + k) * L->W + i];
        int fa = *h;
        if (y <= fa - 2) continue;
        if (hm_pred(vm, t, s)) { if (y >= fa) *h = y + 1; }
        else if (fa - 1 == y) {
            int yy = y - 1;
            while (yy >= MIN_Y && !hm_pred(vm, t, L->b[((size_t)(yy - MIN_Y) * L->D + k) * L->W + i])) yy--;
            *h = yy >= MIN_Y ? yy + 1 : MIN_Y;
        }
    }
    return 1;
}

static inline int lv_h(const W3Level *L, int t, int x, int z) {
    int i = x - L->bx0, k = z - L->bz0;
    if (i < 0 || i >= L->W || k < 0 || k >= L->D) return MIN_Y;
    return L->hm[((size_t)t * L->D + k) * L->W + i];
}

// ── survival (deco.Decorator._survival_rule) ────────────────────────────────
enum { SV_TRUE = 0, SV_BUSH, SV_SNOW, SV_SEAGRASS, SV_KELP, SV_PICKLE, SV_CANE, SV_CACTUS, SV_LILY, SV_MUSHROOM,
       SV_PROPAGULE, SV_STURDY_BELOW, SV_NOT_AIR_BELOW, SV_CACTUS_FLOWER, SV_BAMBOO, SV_DRIPLEAF, SV_SPORE };

static int survives(const VM *vm, int s, int x, int y, int z) {
    const W3Level *L = vm->L;
    if (s < 0 || s >= vm->cap) return 1;
    int rule = vm->surv[s], kind = rule & 255, b1 = (rule >> 8) & 0xFFF, b2 = vm->surv2[s];
    int below = lv_get(L, x, y - 1, z);
    int bf = st_flags(L, below);
    switch (kind) {
    case SV_TRUE: return 1;
    case SV_BUSH:
        if (vm->half[s] == 2) return below < vm->cap && vm->block[below] == vm->block[s] && vm->half[below] == 1;
        return bm_has(vm, b1, below);
    case SV_SNOW:
        if (bm_has(vm, b1, below)) return 0;
        if (bm_has(vm, b2, below)) return 1;
        return (bf & F_FULL) != 0 || bm_has(vm, (rule >> 20) & 0xFFF, below);   // snow[layers=8]
    case SV_SEAGRASS:
        if (vm->half[s] == 2) return below < vm->cap && vm->block[below] == vm->block[s];
        return (bf & F_STURDY_UP) && !bm_has(vm, b1, below);
    case SV_KELP:
        if (bm_has(vm, b1, below)) return 0;
        return bm_has(vm, b2, below) || (bf & F_STURDY_UP);
    case SV_PICKLE: return (bf & (F_STURDY_UP | F_FULL)) != 0;
    case SV_CANE: {
        if (below < vm->cap && vm->block[below] == vm->block[s]) return 1;
        if (!bm_has(vm, b1, below)) return 0;
        static const int dd[4][2] = {{0,-1},{1,0},{0,1},{-1,0}};
        for (int i = 0; i < 4; i++) {
            int t = lv_get(L, x + dd[i][0], y - 1, z + dd[i][1]);
            if ((t < vm->cap && (vm->fluid[t] & 3) == 1) || bm_has(vm, b2, t)) return 1;
        }
        return 0;
    }
    case SV_CACTUS: {
        static const int dd[4][2] = {{0,-1},{1,0},{0,1},{-1,0}};
        for (int i = 0; i < 4; i++) {
            int t = lv_get(L, x + dd[i][0], y, z + dd[i][1]);
            if ((st_flags(L, t) & F_SOLID) || (t < vm->cap && (vm->fluid[t] & 3) == 2)) return 0;
        }
        int a = lv_get(L, x, y + 1, z);
        return (bm_has(vm, b1, below) || (below < vm->cap && vm->block[below] == vm->block[s]))
               && !(a < vm->cap && (vm->fluid[a] & 3));
    }
    case SV_LILY: { int a = lv_get(L, x, y, z);
        return ((below < vm->cap && (vm->fluid[below] & 3) == 1) || bm_has(vm, b1, below)) && !(a < vm->cap && (vm->fluid[a] & 3)); }
    case SV_MUSHROOM: return bm_has(vm, b1, below);
    case SV_PROPAGULE:
        if (vm->half[s] == 3) return bm_has(vm, b2, lv_get(L, x, y + 1, z));   // hanging
        return bm_has(vm, b1, below);
    case SV_STURDY_BELOW: return (bf & F_STURDY_UP) != 0;
    case SV_NOT_AIR_BELOW: return !(bf & F_AIR);
    case SV_CACTUS_FLOWER: return bm_has(vm, b1, below) || (bf & F_STURDY_UP);
    case SV_BAMBOO: return bm_has(vm, b1, below);
    case SV_DRIPLEAF: {                     // (27/11) SmallDripleafBlock.mayPlaceOn
        if (vm->half[s] == 2) return below < vm->cap && vm->block[below] == vm->block[s] && vm->half[below] == 1;
        if (bm_has(vm, b1, below)) return 1;
        int a = lv_get(L, x, y, z);
        return a < vm->cap && (vm->fluid[a] & 7) == 5 && bm_has(vm, b2, below);   // a water source here
    }
    case SV_SPORE: {                        // its ceiling holds it, never in water
        int a = lv_get(L, x, y, z);
        return sturdy_dir(L, lv_get(L, x, y + 1, z), 0) && !(a < vm->cap && (vm->fluid[a] & 3) == 1);
    }
    }
    return 1;
}

// ── state providers ─────────────────────────────────────────────────────────
static int sp_eval(const VM *vm, int n, Xr *r, int x, int y, int z, int optional) {
    const int32_t *p = vm->prog + n;
    switch (p[0]) {
    case SP_SIMPLE: return p[1];
    case SP_WEIGHTED: {
        int k = p[1], tot = p[2], v = xr_int(r, tot);
        for (int i = 0; i < k; i++) { v -= p[3 + 2 * i]; if (v < 0) return p[4 + 2 * i]; }
        return p[4 + 2 * (k - 1)];
    }
    case SP_ROTATED: return p[1 + xr_int(r, 3)];
    case SP_RANDINT: {
        int s = sp_eval(vm, p[1], r, x, y, z, 0);
        int ns = p[3];
        const int32_t *e = p + 4;
        for (int i = 0; i < ns; i++) {
            int src = e[0], vmin = e[1], vmax = e[2];
            if (src == s) {
                int v = ip_eval(vm, p[2], r);
                return (v >= vmin && v <= vmax) ? e[3 + v - vmin] : s;
            }
            e += 3 + (vmax - vmin + 1);
        }
        return s;
    }
    case SP_RULE: {
        int k = p[2];
        for (int i = 0; i < k; i++)
            if (pr_eval(vm, p[3 + 2 * i], x, y, z)) return sp_eval(vm, p[4 + 2 * i], r, x, y, z, 0);
        if (p[1] >= 0) return sp_eval(vm, p[1], r, x, y, z, 0);
        return optional ? -1 : lv_get(vm->L, x, y, z);
    }
    case SP_NOISE: {
        const NNormal *N = vm->noises + p[2];
        double sc; memcpy(&sc, p + 3, 8);
        #define PICK(arr, n, v) (arr)[(int)(((1.0 + (v)) / 2.0 < 0.0 ? 0.0 : (1.0 + (v)) / 2.0 > 0.9999 ? 0.9999 : (1.0 + (v)) / 2.0) * (n))]
        if (p[1] == 0) {          // noise_provider [.., n, states]
            double v = n_normal(N, x * sc, y * sc, z * sc);
            return PICK(p + 6, p[5], v);
        }
        if (p[1] == 1) {          // threshold [.., thr(2), high_f, default, nlow, low…, nhigh, high…]
            double thr; memcpy(&thr, p + 5, 8);
            float hc; memcpy(&hc, p + 7, 4);
            const int32_t *low = p + 10, *nh = p + 10 + p[9];
            double v = n_normal(N, x * sc, y * sc, z * sc);
            if (v < thr) return low[xr_int(r, p[9])];
            if (xr_float(r) < hc) return nh[1 + xr_int(r, nh[0])];
            return p[8];
        }
        {                         // dual [.., slow_n, slow_scale_f, vmin, vmax, n, states]
            const NNormal *S = vm->noises + p[5];
            float ss; memcpy(&ss, p + 6, 4);
            int n = p[9];
            const int32_t *st = p + 10;
            double sv = n_normal(S, (double)(float)((double)x * (double)ss), (double)(float)((double)y * (double)ss), (double)(float)((double)z * (double)ss));
            double t = (sv + 1.0) / 2.0, lo = (double)p[7], hi = (double)(p[8] + 1);
            int var = (int)(t < 0 ? lo : t > 1 ? hi : lo + t * (hi - lo));
            int poss[256];
            if (var > 256) var = 256;
            for (int i = 0; i < var; i++) {
                int px = x + i * 54545, pz = z + i * 34234;
                double v = n_normal(S, (double)(float)((double)px * (double)ss), (double)(float)((double)y * (double)ss), (double)(float)((double)pz * (double)ss));
                poss[i] = PICK(st, n, v);
            }
            double v = n_normal(N, x * sc, y * sc, z * sc);
            return var > 0 ? PICK(poss, var, v) : -1;
        }
        #undef PICK
    }
    case SP_PY: {
        uint64_t st[2] = { r->lo, r->hi };
        int s = vm->pyp(p[1], x, y, z, st);
        r->lo = st[0]; r->hi = st[1];
        return s;
    }
    }
    return 0;
}

static int place_cf(VM *vm, int n, Xr *r, int x, int y, int z);

// ── placed features (Java streams: depth first) ─────────────────────────────
typedef struct { int x, y, z; } P3;

static double vm_noise(VM *vm, int which, double x, double z) {
    if (vm->bin && which == 0) return n_psimplex(vm->bin, x, z);
    double out = 0.0;
    vm->pyn(which, x, z, &out);
    return out;
}

static void pf_run(VM *vm, const int32_t *mods, int nm, int i, int fnode, Xr *r, int x, int y, int z, int *placed);

static void pf_emit(VM *vm, const int32_t *mods, int nm, int i, int fnode, Xr *r, P3 *ps, int k, int *placed) {
    for (int j = 0; j < k; j++) pf_run(vm, mods, nm, i + 1, fnode, r, ps[j].x, ps[j].y, ps[j].z, placed);
}

static void pf_run(VM *vm, const int32_t *mods, int nm, int i, int fnode, Xr *r, int x, int y, int z, int *placed) {
    W3Level *L = vm->L;
    if (i == nm) {
        if (place_cf(vm, fnode, r, x, y, z)) *placed = 1;
        return;
    }
    const int32_t *p = vm->prog + mods[i];
    P3 one;
    switch (p[0]) {
    case PM_COUNT: {
        int c = ip_eval(vm, p[1], r);
        for (int j = 0; j < c; j++) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed);
        return;
    }
    case PM_IN_SQUARE: { int a = xr_int(r, 16) + x; int b = xr_int(r, 16) + z; pf_run(vm, mods, nm, i + 1, fnode, r, a, y, b, placed); return; }
    case PM_HEIGHT_RANGE: { int h = hp_eval(vm, p[1], r); pf_run(vm, mods, nm, i + 1, fnode, r, x, h, z, placed); return; }
    case PM_HEIGHTMAP: { int h = lv_h(L, p[1], x, z); if (h > MIN_Y) pf_run(vm, mods, nm, i + 1, fnode, r, x, h, z, placed); return; }
    case PM_BIOME: {
        int by = y;
        if (p[1]) by = y < MIN_Y ? MIN_Y : y > MIN_Y + HEIGHT - 1 ? MIN_Y + HEIGHT - 1 : y;    /* (22/12) 26.4: the chunk's own biomes */
        int b = g_bio ? w3_biome(g_bio, x, by, z) : -1;
        if (b >= 0 && b < 256 && vm->biome_ok && vm->biome_ok[b]) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed);
        return;
    }
    case PM_RARITY: {
        float ch; memcpy(&ch, &p[1], 4);
        if (xr_float(r) < ch) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed);
        return;
    }
    case PM_SWD: if (lv_h(L, 0, x, z) - lv_h(L, 1, x, z) <= p[1]) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed); return;
    case PM_SRT: { int h = lv_h(L, p[1], x, z); if ((int64_t)h + p[2] <= y && y <= (int64_t)h + p[3]) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed); return; }
    case PM_BPF: if (pr_eval(vm, p[1], x, y, z)) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed); return;
    case PM_ENV_SCAN: {
        int dx = p[1], dy = p[2], dz = p[3], tgt = p[4], allow = p[5], steps = p[6];
        int cx = x, cy = y, cz = z;
        if (allow >= 0 && !pr_eval(vm, allow, cx, cy, cz)) return;
        for (int s = 0; s < steps; s++) {
            if (pr_eval(vm, tgt, cx, cy, cz)) { pf_run(vm, mods, nm, i + 1, fnode, r, cx, cy, cz, placed); return; }
            cx += dx; cy += dy; cz += dz;
            if (cy < MIN_Y || cy >= MIN_Y + HEIGHT) return;
            if (allow >= 0 && !pr_eval(vm, allow, cx, cy, cz)) break;
        }
        if (pr_eval(vm, tgt, cx, cy, cz)) pf_run(vm, mods, nm, i + 1, fnode, r, cx, cy, cz, placed);
        return;
    }
    case PM_RANDOM_OFFSET: {
        int a = x + ip_eval(vm, p[1], r);
        int b = y + ip_eval(vm, p[2], r);
        int c = z + ip_eval(vm, p[1], r);
        pf_run(vm, mods, nm, i + 1, fnode, r, a, b, c, placed);
        return;
    }
    case PM_OFFSET: pf_run(vm, mods, nm, i + 1, fnode, r, x + p[1], y + p[2], z + p[3], placed); return;
    case PM_NOISE_COUNT: {
        double fac, off; float ff, fo; memcpy(&ff, &p[2], 4); memcpy(&fo, &p[3], 4);
        int32_t lo2[2] = { p[4], p[5] }, lo3[2] = { p[6], p[7] };
        memcpy(&fac, lo2, 8); memcpy(&off, lo3, 8);
        double v = vm_noise(vm, 0, x / fac, z / fac);
        int c = (int)ceil((v + off) * p[1]);
        for (int j = 0; j < c; j++) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed);
        return;
    }
    case PM_NOISE_THRESHOLD: {
        double lvl; int32_t lo2[2] = { p[1], p[2] }; memcpy(&lvl, lo2, 8);
        double v = vm_noise(vm, 0, x / 200.0, z / 200.0);
        int c = v < lvl ? p[3] : p[4];
        for (int j = 0; j < c; j++) pf_run(vm, mods, nm, i + 1, fnode, r, x, y, z, placed);
        return;
    }
    case PM_FIXED: {
        int k = p[1], cx = x >> 4, cz = z >> 4;
        for (int j = 0; j < k; j++) {
            int a = p[2 + 3 * j], b = p[3 + 3 * j], c = p[4 + 3 * j];
            if ((a >> 4) == cx && (c >> 4) == cz) pf_run(vm, mods, nm, i + 1, fnode, r, a, b, c, placed);
        }
        return;
    }
    case PM_EVERY_LAYER: {
        // eager like the game: all positions of the layer loop first
        P3 buf[1024]; int nb = 0, layer = 0;
        for (;;) {
            int found = 0;
            for (int j = 0; j < ip_eval(vm, p[1], r); j++) {
                int a = xr_int(r, 16) + x, c = xr_int(r, 16) + z;
                int y0 = lv_h(L, 2, a, c);
                int cur = lv_get(L, a, y0, c), k = 0, res = -99999;
                for (int yy = y0; yy >= MIN_Y + 1; yy--) {
                    int below = lv_get(L, a, yy - 1, c);
                    #define EMPTY(s) ((st_flags(L, s) & F_AIR) || (s < vm->cap && vm->block[s] == vm->block[vm->water]) || (s < vm->cap && vm->block[s] == p[2]))
                    if (!EMPTY(below) && EMPTY(cur) && !(below < vm->cap && vm->block[below] == p[3])) {
                        if (k == layer) { res = yy; break; }
                        k++;
                    }
                    #undef EMPTY
                    cur = below;
                }
                if (res == -99999) continue;
                if (nb < 1024) { buf[nb].x = a; buf[nb].y = res; buf[nb].z = c; nb++; }
                found = 1;
            }
            layer++;
            if (!found) break;
        }
        pf_emit(vm, mods, nm, i, fnode, r, buf, nb, placed);
        return;
    }
    case PM_NONE: return;
    }
    (void)one;
}


static int pf_place(VM *vm, int n, Xr *r, int x, int y, int z) {
    const int32_t *p = vm->prog + n;           // PF fnode nm mods…
    int placed = 0;
    pf_run(vm, p + 3, p[2], 0, p[1], r, x, y, z, &placed);
    return placed;
}

// ── features ────────────────────────────────────────────────────────────────

static int ore_core(const W3Level *Lc, Xr *r, int ox, int oy, int oz, int size, int nt, const uint8_t **rows,
                    const int32_t *kind, const float *prob, const int32_t *state, float discard, int nstates,
                    int scattered, const VM *vm) {
    W3Level *L = (W3Level *)Lc;
    #define CAN(t, s, x, y, z) ( (s) < nstates && rows[t][s] && ore_y_ok(kind[t], prob[t], y) \
        && (kind[t] != 1 || xr_float(r) < prob[t]) \
        && (discard <= 0.0f || (discard < 1.0f && xr_float(r) >= discard) || !adjacent_air(L, x, y, z)) )
    if (scattered) {
        int n = xr_int(r, size + 1);
        for (int i = 0; i < n; i++) {
            int m = i < 7 ? i : 7, d[3];
            for (int a = 0; a < 3; a++) { float f1 = xr_float(r), f2 = xr_float(r); d[a] = (int)floorf((f1 - f2) * (float)m + 0.5f); }
            int x = ox + d[0], y = oy + d[1], z = oz + d[2];
            int s = lv_get(L, x, y, z);
            for (int t = 0; t < nt; t++) if (CAN(t, s, x, y, z)) { lv_set(vm, x, y, z, state[t]); break; }
        }
        return 1;
    }
    if (size & ORE_264) return ore_264(L, r, ox, oy, oz, size & 0xffff, nt, rows, kind, prob, state, discard, nstates);
    float dir = xr_float(r) * (float)3.14159265358979323846;
    float spread = (float)size / 8.0f;
    int maxr = ceil_f(((float)size / 16.0f * 2.0f + 1.0f) / 2.0f);
    double sd = sin((double)dir), cd = cos((double)dir);
    double x0 = ox + sd * spread, x1 = ox - sd * spread, z0 = oz + cd * spread, z1 = oz - cd * spread;
    double y0 = oy + xr_int(r, 3) - 2;
    double y1 = oy + xr_int(r, 3) - 2;
    int cs = ceil_f(spread);
    int xs = ox - cs - maxr, ys = oy - 2 - maxr, zs = oz - cs - maxr;
    int sxz = 2 * (cs + maxr), sy = 2 * (2 + maxr);
    int ok = 0;
    for (int xp = xs; xp <= xs + sxz && !ok; xp++)
        for (int zp = zs; zp <= zs + sxz; zp++) if (ys <= lv_h(L, 5, xp, zp)) { ok = 1; break; }
    if (!ok) return 0;
    double data[256][4];
    if (size > 256) size = 256;
    for (int i = 0; i < size; i++) {
        float st = (float)i / (float)size;
        double ss = xr_double(r) * (double)size / 16.0;
        data[i][0] = x0 + (double)st * (x1 - x0); data[i][1] = y0 + (double)st * (y1 - y0); data[i][2] = z0 + (double)st * (z1 - z0);
        data[i][3] = ((double)(mth_sin((double)((float)3.14159265358979323846 * st)) + 1.0f) * ss + 1.0) / 2.0;
    }
    for (int i1 = 0; i1 < size - 1; i1++) {
        if (data[i1][3] <= 0.0) continue;
        for (int i2 = i1 + 1; i2 < size; i2++) {
            if (data[i2][3] <= 0.0) continue;
            double dr = data[i1][3] - data[i2][3], dx = data[i1][0] - data[i2][0], dy = data[i1][1] - data[i2][1], dz = data[i1][2] - data[i2][2];
            if (dr * dr > dx * dx + dy * dy + dz * dz) { if (dr > 0.0) data[i2][3] = -1.0; else data[i1][3] = -1.0; }
        }
    }
    int need = (sxz + 1) * (sy + 1) * (sxz + 1);
    if (need > (1 << 22)) need = 1 << 22;
    uint8_t *g_tested = (uint8_t *)calloc((size_t)need, 1);
    if (!g_tested) return 0;
    int placed = 0;
    for (int i = 0; i < size; i++) {
        double rr = data[i][3];
        if (rr < 0.0) continue;
        double xx = data[i][0], yy = data[i][1], zz = data[i][2];
        int xmn = (int)floor(xx - rr); if (xmn < xs) xmn = xs;
        int ymn = (int)floor(yy - rr); if (ymn < ys) ymn = ys;
        int zmn = (int)floor(zz - rr); if (zmn < zs) zmn = zs;
        int xmx = (int)floor(xx + rr); if (xmx < xmn) xmx = xmn;
        int ymx = (int)floor(yy + rr); if (ymx < ymn) ymx = ymn;
        int zmx = (int)floor(zz + rr); if (zmx < zmn) zmx = zmn;
        for (int x = xmn; x <= xmx; x++) {
            double xd = ((double)x + 0.5 - xx) / rr;
            if (!(xd * xd < 1.0)) continue;
            for (int y = ymn; y <= ymx; y++) {
                double yd = ((double)y + 0.5 - yy) / rr;
                if (!(xd * xd + yd * yd < 1.0)) continue;
                for (int z = zmn; z <= zmx; z++) {
                    double zd = ((double)z + 0.5 - zz) / rr;
                    if (!(xd * xd + yd * yd + zd * zd < 1.0) || y < MIN_Y || y >= MIN_Y + HEIGHT) continue;
                    int bi = (x - xs) + (y - ys) * sxz + (z - zs) * sxz * sy;
                    if (bi >= 0 && bi < need) { if (g_tested[bi]) continue; g_tested[bi] = 1; }
                    if (!lv_can_write(L, x, y, z)) continue;
                    int s = lv_get(L, x, y, z);
                    for (int t = 0; t < nt; t++) if (CAN(t, s, x, y, z)) { lv_raw_set(L, x, y, z, state[t]); placed++; break; }
                }
            }
        }
    }
    #undef CAN
    free(g_tested);
    return placed > 0;
}

static inline int blk(const VM *vm, int s) { return s >= 0 && s < vm->cap ? vm->block[s] : -1; }
static inline int is_water_block(const VM *vm, int s) { return blk(vm, s) == blk(vm, vm->water); }
static inline int water_src(const VM *vm, int s) { return s >= 0 && s < vm->cap && vm->fluid[s] == (1 | 4); }
static inline int waterlog(const VM *vm, int s, int x, int y, int z) {
    if (s < 0 || s >= vm->cap || vm->wl_t[s] < 0) return s;
    return water_src(vm, lv_get(vm->L, x, y, z)) ? vm->wl_t[s] : vm->wl_f[s];
}

// ── trees (deco_trees.py: TreeFeature, trunk / foliage / root placers, decorators) ──────────────────
// layout of a CF_TREE node: see deco_vm.DecoVM._tree
enum { T_TRUNK = 1, T_LEAF, T_BELOW, T_DIRT, T_FORCE_DIRT, T_BM_DIRT, T_BM_GRASSMYC, T_BM_LOGS, T_BM_LEAVES,
       T_BM_REPL, T_BM_VINE, T_IGNORE_VINES, T_BM_PERSIST, T_TTYPE, T_BASE, T_RA, T_RB, T_TP, T_FTYPE, T_RADIUS,
       T_OFFSET, T_FP, T_SIZE3, T_LIMIT, T_LOWER, T_UPPER, T_MIDDLE, T_UPPER_LIMIT, T_MINCLIP, T_HAS_MINCLIP,
       T_ROOT, T_LEAVES264, T_NDECO, T_DECOS };
enum { TT_STRAIGHT = 1, TT_FORKING, TT_GIANT, TT_MEGA_JUNGLE, TT_DARK_OAK, TT_FANCY, TT_BENDING, TT_UPWARDS, TT_CHERRY,
       TT_DARK_OAK_OLD,     /* (28/11) ≤ 1.21.3: the branches' foliage around the leaning top */
       TT_POPLAR };         /* (04/12) 26.3 */
enum { FT_BLOB = 1, FT_BUSH, FT_FANCY, FT_ACACIA, FT_DARK_OAK, FT_SPRUCE, FT_PINE, FT_JUNGLE, FT_MEGA_PINE,
       FT_RANDOM_SPREAD, FT_CHERRY, FT_POPLAR };
enum { DK_TRUNK_VINE = 1, DK_LEAVE_VINE, DK_COCOA, DK_BEEHIVE, DK_ALTER_GROUND, DK_ATT_LEAVES, DK_ATT_LOGS,
       DK_PLACE_ON_GROUND, DK_PALE_MOSS, DK_CREAKING, DK_SHELF };
#define F_SOLID_RENDER 256
// directions (deco_core DIRS): 0 down 1 up 2 north 3 south 4 west 5 east; HORIZONTAL = N E S W
static const int TD[6][3] = {{0,-1,0},{0,1,0},{0,0,-1},{0,0,1},{-1,0,0},{1,0,0}};
static const int THOR[4] = {2, 5, 3, 4};
static int t_cw(int d) { return d == 2 ? 5 : d == 5 ? 3 : d == 3 ? 4 : 2; }
static int t_opp(int d) { return d ^ 1; }
static int t_axis_of(int d) { return d <= 1 ? 1 : (d == 2 || d == 3) ? 2 : 0; }   // 0 x 1 y 2 z

typedef struct { int32_t *p; int n, cap; int32_t *ht; int hcap; } PSet;
static void ps_init(PSet *s) { s->p = NULL; s->n = s->cap = 0; s->hcap = 64; s->ht = (int32_t *)calloc(64, sizeof(int32_t)); }
static void ps_free(PSet *s) { free(s->p); free(s->ht); s->p = NULL; s->ht = NULL; }
static inline uint32_t ps_h(int x, int y, int z) {
    uint32_t h = (uint32_t)x * 73856093u ^ (uint32_t)y * 19349663u ^ (uint32_t)z * 83492791u;
    return h ^ (h >> 15);
}
static int ps_find(const PSet *s, int x, int y, int z) {
    uint32_t i = ps_h(x, y, z) & (uint32_t)(s->hcap - 1);
    for (;;) {
        int v = s->ht[i];
        if (!v) return -1;
        const int32_t *q = s->p + 3 * (v - 1);
        if (q[0] == x && q[1] == y && q[2] == z) return v - 1;
        i = (i + 1) & (uint32_t)(s->hcap - 1);
    }
}
static int ps_has(const PSet *s, int x, int y, int z) { return ps_find(s, x, y, z) >= 0; }
static void ps_add(PSet *s, int x, int y, int z) {
    if (ps_find(s, x, y, z) >= 0) return;
    if (s->n == s->cap) { s->cap = s->cap ? s->cap * 2 : 64; s->p = (int32_t *)realloc(s->p, (size_t)s->cap * 3 * sizeof(int32_t)); }
    s->p[3 * s->n] = x; s->p[3 * s->n + 1] = y; s->p[3 * s->n + 2] = z; s->n++;
    if (s->n * 2 > s->hcap) {
        free(s->ht); s->hcap *= 2; s->ht = (int32_t *)calloc((size_t)s->hcap, sizeof(int32_t));
        for (int k = 0; k < s->n; k++) {
            uint32_t i = ps_h(s->p[3 * k], s->p[3 * k + 1], s->p[3 * k + 2]) & (uint32_t)(s->hcap - 1);
            while (s->ht[i]) i = (i + 1) & (uint32_t)(s->hcap - 1);
            s->ht[i] = k + 1;
        }
    } else {
        uint32_t i = ps_h(x, y, z) & (uint32_t)(s->hcap - 1);
        while (s->ht[i]) i = (i + 1) & (uint32_t)(s->hcap - 1);
        s->ht[i] = s->n;
    }
}

typedef struct { int x, y, z, ro, dbl; } Att;
typedef struct { Att *a; int n, cap; } Atts;
static void at_add(Atts *A, int x, int y, int z, int ro, int dbl) {
    if (A->n == A->cap) { A->cap = A->cap ? A->cap * 2 : 16; A->a = (Att *)realloc(A->a, (size_t)A->cap * sizeof(Att)); }
    Att t = { x, y, z, ro, dbl }; A->a[A->n++] = t;
}

typedef struct {
    VM *vm; W3Level *L; Xr *r; const int32_t *c;
    PSet roots, trunks, fol, decos;
} TR;

static inline int tr_get(TR *t, int x, int y, int z) { return lv_get(t->L, x, y, z); }
static inline int tr_air(TR *t, int x, int y, int z) { return (st_flags(t->L, lv_get(t->L, x, y, z)) & F_AIR) != 0; }
static inline int tr_bm(TR *t, int k, int s) { return bm_has(t->vm, t->c[k], s); }
static inline float tr_f(const int32_t *p) { float f; memcpy(&f, p, 4); return f; }
static void tr_set(TR *t, PSet *ps, int x, int y, int z, int s) { ps_add(ps, x, y, z); lv_set(t->vm, x, y, z, s); }
static int tr_valid(TR *t, int x, int y, int z) {
    int s = tr_get(t, x, y, z);
    return (st_flags(t->L, s) & F_AIR) || tr_bm(t, T_BM_REPL, s);
}
static int tr_free(TR *t, int x, int y, int z) {      // TrunkPlacer.isFree: its validTreePos (+ logs)
    int s = tr_get(t, x, y, z);
    if (tr_valid(t, x, y, z) || tr_bm(t, T_BM_LOGS, s)) return 1;
    // (27/11) UpwardsBranchingTrunkPlacer.validTreePos: + can_grow_through (mangroves grow through roots, moss…)
    return t->c[T_TTYPE] == TT_UPWARDS && bm_has(t->vm, t->vm->prog[t->c[T_TP]], s);
}
static int tr_air_or_leaves(TR *t, int x, int y, int z) {
    int s = tr_get(t, x, y, z);
    return (st_flags(t->L, s) & F_AIR) || tr_bm(t, T_BM_LEAVES, s);
}
static int tr_sp(TR *t, int node, int x, int y, int z) { return sp_eval(t->vm, node, t->r, x, y, z, 0); }
static int tr_axis(TR *t, int s, int ax) {
    if (s < 0 || s >= t->vm->cap || !t->vm->axis) return s;
    int v = t->vm->axis[(size_t)s * 3 + ax];
    return v >= 0 ? v : s;
}
static void tr_below(TR *t, int x, int y, int z) {
    const int32_t *c = t->c;
    if (c[T_BELOW] >= 0) {
        int s = sp_eval(t->vm, c[T_BELOW], t->r, x, y, z, 1);
        if (s >= 0) tr_set(t, &t->trunks, x, y, z, s);
        return;
    }
    int s = tr_get(t, x, y, z);
    int is_dirt = tr_bm(t, T_BM_DIRT, s) && !tr_bm(t, T_BM_GRASSMYC, s);
    if (c[T_FORCE_DIRT] || !is_dirt) tr_set(t, &t->trunks, x, y, z, tr_sp(t, c[T_DIRT], x, y, z));
}
static int tr_log(TR *t, int x, int y, int z, int ax) {   // ax -1: as given
    if (!tr_valid(t, x, y, z)) return 0;
    int s = tr_sp(t, t->c[T_TRUNK], x, y, z);
    if (ax >= 0) s = tr_axis(t, s, ax);
    tr_set(t, &t->trunks, x, y, z, s);
    return 1;
}
static void tr_log_if_free(TR *t, int x, int y, int z) { if (tr_free(t, x, y, z)) tr_log(t, x, y, z, -1); }

// foliage
static int tr_leaf(TR *t, int x, int y, int z) {
    int s = tr_get(t, x, y, z);
    if (tr_bm(t, T_BM_PERSIST, s) || !tr_valid(t, x, y, z)) return 0;
    int st = tr_sp(t, t->c[T_LEAF], x, y, z);
    if (st >= 0 && st < t->vm->cap && t->vm->wl_t[st] >= 0)
        st = water_src(t->vm, lv_get(t->L, x, y, z)) ? t->vm->wl_t[st] : t->vm->wl_f[st];
    tr_set(t, &t->fol, x, y, z, st);
    return 1;
}
static int tr_skip(TR *t, int dx, int y, int dz, int r, int dbl) {
    const int32_t *fp = t->vm->prog + t->c[T_FP];
    switch (t->c[T_FTYPE]) {
    case FT_BLOB: return dx == r && dz == r && (xr_int(t->r, 2) == 0 || y == 0);
    case FT_BUSH: return dx == r && dz == r && xr_int(t->r, 2) == 0;
    case FT_FANCY: {
        float a = (float)((dx + 0.5) * (dx + 0.5)), b = (float)((dz + 0.5) * (dz + 0.5));
        return (float)(a + b) > (float)(r * r);
    }
    case FT_SPRUCE: case FT_PINE: return dx == r && dz == r && r > 0;
    case FT_ACACIA:
        if (y == 0) return (dx > 1 || dz > 1) && dx != 0 && dz != 0;
        return dx == r && dz == r && r > 0;
    case FT_DARK_OAK:
        if (y == -1 && !dbl) return dx == r && dz == r;
        if (y == 1) return dx + dz > r * 2 - 2;
        return 0;
    case FT_JUNGLE: case FT_MEGA_PINE:
        if (dx + dz >= 7) return 1;
        return dx * dx + dz * dz > r * r;
    case FT_CHERRY: {
        if (y == -1 && (dx == r || dz == r) && xr_float(t->r) < tr_f(fp + 1)) return 1;
        int corner = dx == r && dz == r;
        if (r > 2) return corner || (dx + dz > r * 2 - 2 && xr_float(t->r) < tr_f(fp + 2));
        return corner && xr_float(t->r) < tr_f(fp + 2);
    }
    }
    return 0;
}
static int tr_skip_signed(TR *t, int dx, int y, int dz, int r, int dbl) {
    if (t->c[T_FTYPE] == FT_DARK_OAK && y == 0 && dbl && (dx == -r || dx >= r) && (dz == -r || dz >= r)) return 1;
    int mx, mz;
    if (dbl) { int a = abs(dx), b = abs(dx - 1); mx = a < b ? a : b; a = abs(dz); b = abs(dz - 1); mz = a < b ? a : b; }
    else { mx = abs(dx); mz = abs(dz); }
    return tr_skip(t, mx, y, mz, r, dbl);
}
static void tr_row(TR *t, int ox, int oy, int oz, int r, int y, int dbl) {
    int off = dbl ? 1 : 0;
    for (int dx = -r; dx <= r + off; dx++)
        for (int dz = -r; dz <= r + off; dz++) {
            if (tr_skip_signed(t, dx, y, dz, r, dbl)) continue;
            tr_leaf(t, ox + dx, oy + y, oz + dz);
        }
}
static int tr_ext(TR *t, float ch, int lx, int ly, int lz, int x, int y, int z) {
    if (abs(x - lx) + abs(y - ly) + abs(z - lz) >= 7) return 0;
    if (xr_float(t->r) > ch) return 0;
    return tr_leaf(t, x, y, z);
}
static void tr_row_hanging(TR *t, int ox, int oy, int oz, int r, int y, int dbl, float ch, float ext) {
    tr_row(t, ox, oy, oz, r, y, dbl);
    int off = dbl ? 1 : 0, lx = ox, ly = oy - 1, lz = oz;
    for (int a = 0; a < 4; a++) {
        int along = THOR[a], to = t_cw(along);
        int ote = (to == 3 || to == 5) ? r + off : r;
        int px = ox + TD[to][0] * ote - TD[along][0] * r, py = oy + y - 1, pz = oz + TD[to][2] * ote - TD[along][2] * r;
        for (int k = -r; k < r + off; k++) {
            if (ps_has(&t->fol, px, py + 1, pz) && tr_ext(t, ch, lx, ly, lz, px, py, pz))
                tr_ext(t, ext, lx, ly, lz, px, py - 1, pz);
            px += TD[along][0]; pz += TD[along][2];
        }
    }
}
static int tr_fheight(TR *t, int h) {
    const int32_t *fp = t->vm->prog + t->c[T_FP];
    switch (t->c[T_FTYPE]) {
    case FT_BLOB: case FT_BUSH: case FT_FANCY: case FT_JUNGLE: return fp[0];
    case FT_ACACIA: return 0;
    case FT_DARK_OAK: return 4;
    case FT_SPRUCE: { int v = h - ip_eval(t->vm, fp[0], t->r); return v > 4 ? v : 4; }
    case FT_PINE: case FT_MEGA_PINE: case FT_RANDOM_SPREAD: case FT_CHERRY: case FT_POPLAR: return ip_eval(t->vm, fp[0], t->r);
    }
    return 0;
}
/* (04/12) 26.3 PoplarFoliagePlacer (deco_trees._poplar_foliage / _poplar_row / _poplar_corner) */
static int pop_corner(int dx, int dz, int r, int partial, int flip) {
    int small = flip ? ((dx > 0 && dz > 0) || (dz < 0 && dx < 0)) : ((dx > 0 && dz < 0) || (dz > 0 && dx < 0));
    return small ? r - 1 : (partial ? r + 1 : r);
}
static void pop_row(TR *t, int ox, int oy, int oz, int r, int y, int dbl, int fh, int flip, float side_hole) {
    int off = dbl ? 1 : 0;
    for (int dx = -r; dx <= r + off; dx++)
        for (int dz = -r; dz <= r + off; dz++) {
            int partial = fh - 1 == y || fh - 2 == y;
            int corner = pop_corner(dx, dz, r, partial, flip);
            int ax = abs(dx), az = abs(dz);
            if (partial && (ax == r || az == r)) continue;
            int extra = xr_float(t->r) <= side_hole ? 1 : 0;
            if (!(ax + az <= r * 2 - (corner + extra))) continue;
            tr_leaf(t, ox + dx, oy + y, oz + dz);
        }
}
static void pop_foliage(TR *t, int px, int py, int pz, int ro, int dbl, int fh, int lr, int off, const int32_t *fp) {
    float sh = tr_f(fp + 1);
    int fx = px, fy = py + off, fz = pz, r = lr + ro - 1;
    int flip = xr_next(t->r, 1) != 0;
    pop_row(t, fx, fy, fz, r - 2, fh - 1, dbl, fh, flip, sh);
    pop_row(t, fx, fy, fz, r - 1, fh - 2, dbl, fh, flip, sh);
    pop_row(t, fx, fy, fz, r - 1, fh - 3, dbl, fh, flip, sh);
    for (int y = fh - 4; y > 0; y--) pop_row(t, fx, fy, fz, r, y, dbl, fh, flip, sh);
    {   // replaceLeavesWithLog
        int y = fh - 4, o2 = dbl ? 1 : 0;
        for (int dx = -r; dx <= r + o2; dx++)
            for (int dz = -r; dz <= r + o2; dz++) {
                int ax = abs(dx), az = abs(dz);
                int corner = pop_corner(dx, dz, r, fh - 1 == y || fh - 2 == y, flip);
                if (!(ax + az <= r * 2 - (corner + 2)) || ((az != 0 || r - ax < 4) && (ax != 0 || r - az < 4))) continue;
                int qx = fx + dx, qy = fy + y, qz = fz + dz;
                int cur = lv_get(t->L, qx, qy, qz);
                if (cur == tr_sp(t, t->c[T_LEAF], qx, qy, qz))
                    tr_set(t, &t->fol, qx, qy, qz, tr_axis(t, tr_sp(t, t->c[T_TRUNK], qx, qy, qz), az == 0 ? 0 : 2));
            }
    }
    pop_row(t, fx, fy, fz, r - 1, 0, dbl, fh, flip, sh);
    int r2 = r - 2; if (r2 < 1) r2 = 1; if (r2 > 2) r2 = 2;
    pop_row(t, fx, fy, fz, r2, -1, dbl, fh, flip, sh);
}

static void tr_foliage(TR *t, int h, const Att *a, int fh, int lr) {
    (void)h;
    int off = ip_eval(t->vm, t->c[T_OFFSET], t->r);
    int px = a->x, py = a->y, pz = a->z, ro = a->ro, dbl = a->dbl;
    const int32_t *fp = t->vm->prog + t->c[T_FP];
    switch (t->c[T_FTYPE]) {
    case FT_BLOB:
        for (int yo = off; yo >= off - fh; yo--) { int r = lr + ro - 1 - (int)((double)yo / 2.0); tr_row(t, px, py, pz, r > 0 ? r : 0, yo, dbl); }
        break;
    case FT_BUSH:
        for (int yo = off; yo >= off - fh; yo--) tr_row(t, px, py, pz, lr + ro - 1 - yo, yo, dbl);
        break;
    case FT_FANCY:
        for (int yo = off; yo >= off - fh; yo--) tr_row(t, px, py, pz, lr + ((yo == off || yo == off - fh) ? 0 : 1), yo, dbl);
        break;
    case FT_ACACIA:
        tr_row(t, px, py + off, pz, lr + ro, -1 - fh, dbl);
        tr_row(t, px, py + off, pz, lr - 1, -fh, dbl);
        tr_row(t, px, py + off, pz, lr + ro - 1, 0, dbl);
        break;
    case FT_DARK_OAK:
        if (dbl) {
            tr_row(t, px, py + off, pz, lr + 2, -1, dbl);
            tr_row(t, px, py + off, pz, lr + 3, 0, dbl);
            tr_row(t, px, py + off, pz, lr + 2, 1, dbl);
            if (xr_next(t->r, 1) != 0) tr_row(t, px, py + off, pz, lr, 2, dbl);
        } else {
            tr_row(t, px, py + off, pz, lr + 2, -1, dbl);
            tr_row(t, px, py + off, pz, lr + 1, 0, dbl);
        }
        break;
    case FT_SPRUCE: {
        int cur = xr_int(t->r, 2), mx = 1, mn = 0;
        for (int yo = off; yo >= -fh; yo--) {
            tr_row(t, px, py, pz, cur, yo, dbl);
            if (cur >= mx) { cur = mn; mn = 1; mx = mx + 1 < lr + ro ? mx + 1 : lr + ro; }
            else cur++;
        }
        break;
    }
    case FT_PINE: {
        int cur = 0;
        for (int yo = off; yo >= off - fh; yo--) {
            tr_row(t, px, py, pz, cur, yo, dbl);
            if (cur >= 1 && yo == off - fh + 1) cur--;
            else if (cur < lr + ro) cur++;
        }
        break;
    }
    case FT_JUNGLE: {
        int lh = dbl ? fh : 1 + xr_int(t->r, 2);
        for (int yo = off; yo >= off - lh; yo--) tr_row(t, px, py, pz, lr + ro + 1 - yo, yo, dbl);
        break;
    }
    case FT_MEGA_PINE: {
        int prev = 0;
        for (int yy = py - fh + off; yy <= py + off; yy++) {
            int yo = py - yy;
            float q = (float)((double)yo / (double)(float)fh);
            int smooth = lr + ro + (int)floor((double)(float)(q * 3.5f));
            int jag = (yo > 0 && smooth == prev && (yy & 1) == 0) ? smooth + 1 : smooth;
            tr_row(t, px, yy, pz, jag, 0, dbl);
            prev = smooth;
        }
        break;
    }
    case FT_RANDOM_SPREAD: {
        int n = fp[1];
        for (int i = 0; i < n; i++) {
            int dx = xr_int(t->r, lr); dx -= xr_int(t->r, lr);
            int dy = xr_int(t->r, fh); dy -= xr_int(t->r, fh);
            int dz = xr_int(t->r, lr); dz -= xr_int(t->r, lr);
            tr_leaf(t, px + dx, py + dy, pz + dz);
        }
        break;
    }
    case FT_CHERRY: {
        int fy = py + off, cr = lr + ro - 1;
        tr_row(t, px, fy, pz, cr - 2, fh - 3, dbl);
        tr_row(t, px, fy, pz, cr - 1, fh - 4, dbl);
        for (int y = fh - 5; y >= 0; y--) tr_row(t, px, fy, pz, cr, y, dbl);
        float hc = tr_f(fp + 3), he = tr_f(fp + 4);
        tr_row_hanging(t, px, fy, pz, cr, -1, dbl, hc, he);
        tr_row_hanging(t, px, fy, pz, cr - 1, -2, dbl, hc, he);
        break;
    }
    case FT_POPLAR: pop_foliage(t, px, py, pz, ro, dbl, fh, lr, off, fp); break;
    }
}

// trunks
static int tr_limb(TR *t, int ax_, int ay, int az, int bx, int by, int bz, int place) {
    if (!place && ax_ == bx && ay == by && az == bz) return 1;
    int dx = bx - ax_, dy = by - ay, dz = bz - az;
    int steps = abs(dx); if (abs(dy) > steps) steps = abs(dy); if (abs(dz) > steps) steps = abs(dz);
    float fx = 0, fy = 0, fz = 0;
    int nan = steps == 0;
    if (!nan) { fx = (float)((double)dx / (double)(float)steps); fy = (float)((double)dy / (double)(float)steps); fz = (float)((double)dz / (double)(float)steps); }
    for (int i = 0; i <= steps; i++) {
        int px = ax_, py = ay, pz = az;
        if (!nan) {
            px += (int)floor((double)(float)(0.5f + (float)((double)i * (double)fx)));
            py += (int)floor((double)(float)(0.5f + (float)((double)i * (double)fy)));
            pz += (int)floor((double)(float)(0.5f + (float)((double)i * (double)fz)));
        }
        if (place) {
            int xd = abs(px - ax_), zd = abs(pz - az), m = xd > zd ? xd : zd;
            int ax = m == 0 ? 1 : (xd == m ? 0 : 2);
            if (tr_valid(t, px, py, pz)) tr_set(t, &t->trunks, px, py, pz, tr_axis(t, tr_sp(t, t->c[T_TRUNK], px, py, pz), ax));
            continue;
        }
        if (!tr_free(t, px, py, pz)) return 0;
    }
    return 1;
}
static float tr_fancy_shape(int height, int y) {
    if ((float)y < (float)((float)height * 0.3f)) return -1.0f;
    float rad = (float)((double)height / 2.0);
    float adj = (float)(rad - (float)y);
    float dist = (float)sqrt((double)(float)((float)(rad * rad) - (float)(adj * adj)));
    if (adj == 0.0f) dist = rad;
    else if (fabsf(adj) >= rad) return 0.0f;
    return (float)(dist * 0.5f);
}
static void tr_fancy(TR *t, int th, int ox, int oy, int oz, Atts *A) {
    int height = th + 2;
    int trunk_h = (int)floor(height * 0.618);
    tr_below(t, ox, oy - 1, oz);
    int clusters = (int)floor(1.382 + pow(1.0 * height / 13.0, 2.0)); if (clusters > 1) clusters = 1;
    int trunk_top = oy + trunk_h, ry = height - 5;
    int n = 0, cap = 64;
    int *cs = (int *)malloc((size_t)cap * 4 * sizeof(int));
    cs[0] = ox; cs[1] = oy + ry; cs[2] = oz; cs[3] = trunk_top; n = 1;
    while (ry >= 0) {
        float sh = tr_fancy_shape(height, ry);
        if (sh >= 0.0f) {
            for (int k = 0; k < clusters; k++) {
                double rad = 1.0 * sh * ((double)xr_float(t->r) + 0.328);
                double ang = (double)(float)(xr_float(t->r) * 2.0f) * 3.141592653589793;
                double xx = rad * sin(ang) + 0.5, zz = rad * cos(ang) + 0.5;
                int cx = ox + (int)floor(xx), cy = oy + ry - 1, cz = oz + (int)floor(zz);
                if (!tr_limb(t, cx, cy, cz, cx, cy + 5, cz, 0)) continue;
                int dx = ox - cx, dz = oz - cz;
                double bh = cy - sqrt((double)(dx * dx + dz * dz)) * 0.381;
                int bt = bh > trunk_top ? trunk_top : (int)bh;
                if (!tr_limb(t, ox, bt, oz, cx, cy, cz, 0)) continue;
                if (n == cap) { cap *= 2; cs = (int *)realloc(cs, (size_t)cap * 4 * sizeof(int)); }
                cs[4 * n] = cx; cs[4 * n + 1] = cy; cs[4 * n + 2] = cz; cs[4 * n + 3] = bt; n++;
            }
        }
        ry--;
    }
    tr_limb(t, ox, oy, oz, ox, oy + trunk_h, oz, 1);
    for (int i = 0; i < n; i++) {
        int bb = cs[4 * i + 3];
        if ((ox == cs[4 * i] && bb == cs[4 * i + 1] && oz == cs[4 * i + 2]) || !((double)(bb - oy) >= height * 0.2)) continue;
        tr_limb(t, ox, bb, oz, cs[4 * i], cs[4 * i + 1], cs[4 * i + 2], 1);
    }
    for (int i = 0; i < n; i++)
        if ((double)(cs[4 * i + 3] - oy) >= height * 0.2) at_add(A, cs[4 * i], cs[4 * i + 1], cs[4 * i + 2], 0, 0);
    free(cs);
}
static int tr_ub_place(TR *t, int x, int y, int z, int through_bm) {
    int s = tr_get(t, x, y, z);
    if (tr_valid(t, x, y, z) || bm_has(t->vm, through_bm, s)) { tr_set(t, &t->trunks, x, y, z, tr_sp(t, t->c[T_TRUNK], x, y, z)); return 1; }
    return 0;
}
static void tr_upwards(TR *t, int h, int ox, int oy, int oz, Atts *A) {
    const int32_t *tp = t->vm->prog + t->c[T_TP];   // [through_bm, steps_ip, prob_f, blen_ip]
    float prob = tr_f(tp + 2);
    for (int hp = 0; hp < h; hp++) {
        int cy = oy + hp;
        if (tr_ub_place(t, ox, cy, oz, tp[0]) && hp < h - 1 && xr_float(t->r) < prob) {
            int bd = THOR[xr_int(t->r, 4)];
            int bl = ip_eval(t->vm, tp[3], t->r);
            int bpos = bl - ip_eval(t->vm, tp[3], t->r) - 1; if (bpos < 0) bpos = 0;
            int bs = ip_eval(t->vm, tp[1], t->r);
            int hab = cy + bpos, lx = ox, lz = oz, i = bpos;
            while (i < h && bs > 0) {
                if (i >= 1) {
                    int ph = cy + i;
                    hab = ph;
                    lx += TD[bd][0]; lz += TD[bd][2];
                    if (tr_ub_place(t, lx, ph, lz, tp[0])) hab++;
                    at_add(A, lx, ph, lz, 0, 0);
                }
                i++; bs--;
            }
            if (hab - cy > 1) { at_add(A, lx, hab, lz, 0, 0); at_add(A, lx, hab - 2, lz, 0, 0); }
        }
        if (hp == h - 1) at_add(A, ox, cy + 1, oz, 0, 0);
    }
}
static void tr_cherry_branch(TR *t, int h, int ox, int oy, int oz, int bd, int off, int cont, const int32_t *tp, Atts *A) {
    int lx = ox, ly = oy + off, lz = oz;
    int endo = h - 1 + ip_eval(t->vm, tp[4], t->r);
    int away = cont || endo < off;
    int dist = ip_eval(t->vm, tp[3], t->r) + (away ? 1 : 0);
    int ex = ox + TD[bd][0] * dist, ey = oy + endo, ez = oz + TD[bd][2] * dist;
    for (int k = 0; k < (away ? 2 : 1); k++) { lx += TD[bd][0]; lz += TD[bd][2]; tr_log(t, lx, ly, lz, t_axis_of(bd)); }
    int vd = ey > ly ? 1 : 0;
    for (;;) {
        int d = abs(ex - lx) + abs(ey - ly) + abs(ez - lz);
        if (d == 0) break;
        float ch = (float)((double)abs(ey - ly) / (double)(float)d);
        int gv = xr_float(t->r) < ch;
        int dd = gv ? vd : bd;
        lx += TD[dd][0]; ly += TD[dd][1]; lz += TD[dd][2];
        tr_log(t, lx, ly, lz, gv ? -1 : t_axis_of(bd));
    }
    at_add(A, ex, ey + 1, ez, 0, 0);
}
static void tr_cherry(TR *t, int h, int ox, int oy, int oz, Atts *A) {
    const int32_t *tp = t->vm->prog + t->c[T_TP];   // [a, b, bc_ip, hl_ip, eo_ip]
    tr_below(t, ox, oy - 1, oz);
    int a = tp[0], b = tp[1];
    int first = h - 1 + xr_int(t->r, b - a + 1) + a; if (first < 0) first = 0;
    int second = h - 1 + xr_int(t->r, b - 1 - a + 1) + a; if (second < 0) second = 0;
    if (second >= first) second++;
    int bc = ip_eval(t->vm, tp[2], t->r);
    int mid = bc == 3, both = bc >= 2;
    int th = mid ? h : (both ? (first > second ? first : second) + 1 : first + 1);
    for (int y = 0; y < th; y++) tr_log(t, ox, oy + y, oz, -1);
    if (mid) at_add(A, ox, oy + th, oz, 0, 0);
    int d = THOR[xr_int(t->r, 4)];
    tr_cherry_branch(t, h, ox, oy, oz, d, first, first < th - 1, tp, A);
    if (both) tr_cherry_branch(t, h, ox, oy, oz, t_opp(d), second, second < th - 1, tp, A);
}
static void tr_trunk(TR *t, int h, int x, int y, int z, Atts *A) {
    const int32_t *c = t->c;
    switch (c[T_TTYPE]) {
    case TT_STRAIGHT:
        tr_below(t, x, y - 1, z);
        for (int i = 0; i < h; i++) tr_log(t, x, y + i, z, -1);
        at_add(A, x, y + h, z, 0, 0);
        return;
    case TT_FORKING: {
        tr_below(t, x, y - 1, z);
        int lean = THOR[xr_int(t->r, 4)];
        int lh = h - xr_int(t->r, 4) - 1;
        int ls = 3 - xr_int(t->r, 3);
        int tx = x, tz = z, ey = 0, has = 0;
        for (int yo = 0; yo < h; yo++) {
            int yy = y + yo;
            if (yo >= lh && ls > 0) { tx += TD[lean][0]; tz += TD[lean][2]; ls--; }
            if (tr_log(t, tx, yy, tz, -1)) { ey = yy + 1; has = 1; }
        }
        if (has) at_add(A, tx, ey, tz, 1, 0);
        tx = x; tz = z;
        int bd = THOR[xr_int(t->r, 4)];
        if (bd != lean) {
            int bp = lh - xr_int(t->r, 2) - 1;
            int bs = 1 + xr_int(t->r, 3);
            has = 0;
            for (int yo = bp; yo < h && bs > 0; yo++, bs--) {
                if (yo >= 1) {
                    int yy = y + yo;
                    tx += TD[bd][0]; tz += TD[bd][2];
                    if (tr_log(t, tx, yy, tz, -1)) { ey = yy + 1; has = 1; }
                }
            }
            if (has) at_add(A, tx, ey, tz, 0, 0);
        }
        return;
    }
    case TT_GIANT: case TT_MEGA_JUNGLE: {
        tr_below(t, x, y - 1, z); tr_below(t, x + 1, y - 1, z); tr_below(t, x, y - 1, z + 1); tr_below(t, x + 1, y - 1, z + 1);
        for (int hh = 0; hh < h; hh++) {
            tr_log_if_free(t, x, y + hh, z);
            if (hh >= h - 1) continue;
            tr_log_if_free(t, x + 1, y + hh, z);
            tr_log_if_free(t, x + 1, y + hh, z + 1);
            tr_log_if_free(t, x, y + hh, z + 1);
        }
        at_add(A, x, y + h, z, 0, 1);
        if (c[T_TTYPE] == TT_MEGA_JUNGLE) {
            int bh = h - 2 - xr_int(t->r, 4);
            while (bh > h / 2) {
                float ang = (float)((double)xr_float(t->r) * (double)(float)(3.141592653589793 * 2));
                int bx = 0, bz = 0;
                for (int b = 0; b < 5; b++) {
                    float sn = mth_sin((double)ang);      // (fills the table first)
                    float cs_ = SIN_T[(int)((int64_t)((double)ang * 10430.378350470453 + 16384.0) & 0xFFFF)];
                    bx = (int)(float)(1.5f + (float)(cs_ * (float)b));
                    bz = (int)(float)(1.5f + (float)(sn * (float)b));
                    tr_log(t, x + bx, y + bh - 3 + b / 2, z + bz, -1);
                }
                at_add(A, x + bx, y + bh, z + bz, -2, 0);
                bh -= 2 + xr_int(t->r, 4);
            }
        }
        return;
    }
    case TT_DARK_OAK: case TT_DARK_OAK_OLD: {
        static const int dd[4][2] = {{0,0},{1,0},{0,1},{1,1}};
        for (int k = 0; k < 4; k++) tr_below(t, x + dd[k][0], y - 1, z + dd[k][1]);
        int lean = THOR[xr_int(t->r, 4)];
        int lh = h - xr_int(t->r, 4);
        int ls = 2 - xr_int(t->r, 3);
        int tx = x, tz = z, ey = y + h - 1;
        for (int dy = 0; dy < h; dy++) {
            if (dy >= lh && ls > 0) { tx += TD[lean][0]; tz += TD[lean][2]; ls--; }
            int yy = y + dy;
            if (tr_air_or_leaves(t, tx, yy, tz)) {
                tr_log(t, tx, yy, tz, -1); tr_log(t, tx + 1, yy, tz, -1);
                tr_log(t, tx, yy, tz + 1, -1); tr_log(t, tx + 1, yy, tz + 1, -1);
            }
        }
        at_add(A, tx, ey, tz, 0, 1);
        for (int ox = -1; ox < 3; ox++)
            for (int oz = -1; oz < 3; oz++) {
                if ((ox >= 0 && ox <= 1 && oz >= 0 && oz <= 1) || xr_int(t->r, 3) > 0) continue;
                int ln = xr_int(t->r, 3) + 2;
                for (int by = 0; by < ln; by++) tr_log(t, x + ox, ey - by - 1, z + oz, -1);
                if (c[T_TTYPE] == TT_DARK_OAK_OLD) at_add(A, tx + ox, ey, tz + oz, 0, 0);
                else at_add(A, x + ox, ey, z + oz, 0, 0);
            }
        return;
    }
    case TT_FANCY: tr_fancy(t, h, x, y, z, A); return;
    case TT_BENDING: {
        const int32_t *tp = t->vm->prog + c[T_TP];   // [min_h, bend_ip]
        int d = THOR[xr_int(t->r, 4)];
        int lh = h - 1, px = x, py = y, pz = z;
        tr_below(t, x, y - 1, z);
        for (int i = 0; i <= lh; i++) {
            if (i + 1 >= lh + xr_int(t->r, 2)) { px += TD[d][0]; pz += TD[d][2]; }
            if (tr_valid(t, px, py, pz)) tr_log(t, px, py, pz, -1);
            if (i >= tp[0]) at_add(A, px, py, pz, 0, 0);
            py++;
        }
        int dl = ip_eval(t->vm, tp[1], t->r);
        for (int i = 0; i <= dl; i++) {
            if (tr_valid(t, px, py, pz)) tr_log(t, px, py, pz, -1);
            at_add(A, px, py, pz, 0, 0);
            px += TD[d][0]; pz += TD[d][2];
        }
        return;
    }
    case TT_UPWARDS: tr_upwards(t, h, x, y, z, A); return;
    case TT_CHERRY: tr_cherry(t, h, x, y, z, A); return;
    case TT_POPLAR: {   // (04/12) 26.3 PoplarTrunkPlacer (deco_trees._poplar_trunk); tp: [above_ip, branches_ip]
        const int32_t *tp = t->vm->prog + c[T_TP];
        tr_below(t, x, y - 1, z);
        int up_to = h - ip_eval(t->vm, tp[0], t->r);
        for (int yy = 0; yy < h; yy++) {
            tr_log(t, x, y + yy, z, -1);
            int all[6] = {0, 1, 2, 3, 4, 5}, dirs[4], nd = 0;
            for (int i = 6; i > 1; i--) { int j = xr_int(t->r, i); int tmp = all[i - 1]; all[i - 1] = all[j]; all[j] = tmp; }
            for (int k = 0; k < 6; k++) if (all[k] >= 2) dirs[nd++] = all[k];
            if (up_to - 1 != yy) continue;
            int nb = ip_eval(t->vm, tp[1], t->r);
            for (int i = 0; i < nb && i < 4; i++)
                tr_log(t, x + TD[dirs[i]][0], y + yy, z + TD[dirs[i]][2], t_axis_of(dirs[i]));
        }
        at_add(A, x, y + up_to, z, 0, 0);
        return;
    }
    }
}

// roots (mangrove)
static int tr_can_root(TR *t, const int32_t *rp, int x, int y, int z) {
    return tr_valid(t, x, y, z) || bm_has(t->vm, rp[4], tr_get(t, x, y, z));
}
static int tr_root_state(TR *t, int x, int y, int z, int s) {
    if (s >= 0 && s < t->vm->cap && t->vm->wl_t[s] >= 0) {
        int b = lv_get(t->L, x, y, z);
        return (b < t->vm->cap && (t->vm->fluid[b] & 3) == 1) ? t->vm->wl_t[s] : t->vm->wl_f[s];
    }
    return s;
}
// rp: [offy_ip, root_sp, above_sp, above_f, through_bm, muddy_in_bm, muddy_sp, width, len, skew_f]
static int tr_sim_roots(TR *t, const int32_t *rp, int x, int y, int z, int d, int ox, int oy, int oz, PSet *lst, int *order, int layer) {
    (void)order;
    if (layer == rp[8] || lst->n > rp[8]) return 0;
    int bx = x, by = y - 1, bz = z, nx = x + TD[d][0], ny = y, nz = z + TD[d][2];
    int w = abs(x - ox) + abs(y - oy) + abs(z - oz);
    float skew = tr_f(rp + 9);
    int cand[2][3], nc = 0;
    if (rp[7] - 3 < w && w <= rp[7]) {
        cand[nc][0] = bx; cand[nc][1] = by; cand[nc][2] = bz; nc++;
        if (xr_float(t->r) < skew) { cand[nc][0] = nx; cand[nc][1] = ny - 1; cand[nc][2] = nz; nc++; }
    } else if (w > rp[7]) { cand[nc][0] = bx; cand[nc][1] = by; cand[nc][2] = bz; nc++; }
    else if (xr_float(t->r) < skew) { cand[nc][0] = bx; cand[nc][1] = by; cand[nc][2] = bz; nc++; }
    else if (xr_next(t->r, 1) != 0) { cand[nc][0] = nx; cand[nc][1] = ny; cand[nc][2] = nz; nc++; }
    else { cand[nc][0] = bx; cand[nc][1] = by; cand[nc][2] = bz; nc++; }
    for (int k = 0; k < nc; k++) {
        if (!tr_can_root(t, rp, cand[k][0], cand[k][1], cand[k][2])) continue;
        // a list (duplicates kept): stored without the set's dedup
        if (lst->n == lst->cap) { lst->cap = lst->cap ? lst->cap * 2 : 64; lst->p = (int32_t *)realloc(lst->p, (size_t)lst->cap * 3 * sizeof(int32_t)); }
        lst->p[3 * lst->n] = cand[k][0]; lst->p[3 * lst->n + 1] = cand[k][1]; lst->p[3 * lst->n + 2] = cand[k][2]; lst->n++;
        if (!tr_sim_roots(t, rp, cand[k][0], cand[k][1], cand[k][2], d, ox, oy, oz, lst, order, layer + 1)) return 0;
    }
    return 1;
}
static int tr_roots(TR *t, int ox, int oy, int oz, int tx, int ty, int tz) {
    const int32_t *rp = t->vm->prog + t->c[T_ROOT];
    for (int y = oy; y < ty; y++) if (!tr_can_root(t, rp, ox, y, oz)) return 0;
    PSet all; all.p = NULL; all.n = all.cap = 0; all.ht = NULL; all.hcap = 0;   // a plain list
    #define LADD(X, Y, Z) do { if (all.n == all.cap) { all.cap = all.cap ? all.cap * 2 : 64; all.p = (int32_t *)realloc(all.p, (size_t)all.cap * 12); } \
        all.p[3 * all.n] = (X); all.p[3 * all.n + 1] = (Y); all.p[3 * all.n + 2] = (Z); all.n++; } while (0)
    LADD(tx, ty - 1, tz);
    for (int k = 0; k < 4; k++) {
        int d = THOR[k];
        PSet lst; lst.p = NULL; lst.n = lst.cap = 0; lst.ht = NULL; lst.hcap = 0;
        if (!tr_sim_roots(t, rp, tx + TD[d][0], ty, tz + TD[d][2], d, tx, ty, tz, &lst, NULL, 0)) { free(lst.p); free(all.p); return 0; }
        for (int i = 0; i < lst.n; i++) LADD(lst.p[3 * i], lst.p[3 * i + 1], lst.p[3 * i + 2]);
        free(lst.p);
        LADD(tx + TD[d][0], ty, tz + TD[d][2]);
    }
    #undef LADD
    for (int i = 0; i < all.n; i++) {
        int x = all.p[3 * i], y = all.p[3 * i + 1], z = all.p[3 * i + 2];
        if (bm_has(t->vm, rp[5], tr_get(t, x, y, z)) && rp[6] >= 0)
            tr_set(t, &t->roots, x, y, z, tr_root_state(t, x, y, z, tr_sp(t, rp[6], x, y, z)));
        else {
            if (!tr_can_root(t, rp, x, y, z)) continue;
            tr_set(t, &t->roots, x, y, z, tr_root_state(t, x, y, z, tr_sp(t, rp[1], x, y, z)));
            if (rp[2] >= 0) {
                if (xr_float(t->r) < tr_f(rp + 3) && tr_air(t, x, y + 1, z))
                    tr_set(t, &t->roots, x, y + 1, z, tr_root_state(t, x, y + 1, z, tr_sp(t, rp[2], x, y + 1, z)));
            }
        }
    }
    free(all.p);
    return 1;
}

// ── (27/11) java.util.HashSet<BlockPos> iteration order: a faithful HashMap (resizes, tree bins past 8 entries:
//    red-black trees, moveRootToFront, putTreeVal's links, split / untreeify) — deco_core.JHashSet in C ─────────
typedef struct { int x, y, z; uint32_t h; int next, parent, left, right, prev; uint8_t red, tree; } JNode;
typedef struct { JNode *nd; int nn, ncap; int *tab; int cap, size, thr; } JHS;
static int jn_new(JHS *m, uint32_t h, int x, int y, int z, int tree) {
    if (m->nn == m->ncap) { m->ncap = m->ncap ? m->ncap * 2 : 64; m->nd = (JNode *)realloc(m->nd, (size_t)m->ncap * sizeof(JNode)); }
    JNode e = { x, y, z, h, -1, -1, -1, -1, -1, 0, (uint8_t)tree };
    m->nd[m->nn] = e; return m->nn++;
}
#define JN(i) (m->nd[i])
static int jh_rotl(JHS *m, int root, int p) {
    int r = JN(p).right;
    if (r >= 0) {
        int rl = JN(p).right = JN(r).left;
        if (rl >= 0) JN(rl).parent = p;
        int pp = JN(r).parent = JN(p).parent;
        if (pp < 0) { root = r; JN(r).red = 0; }
        else if (JN(pp).left == p) JN(pp).left = r;
        else JN(pp).right = r;
        JN(r).left = p; JN(p).parent = r;
    }
    return root;
}
static int jh_rotr(JHS *m, int root, int p) {
    int l = JN(p).left;
    if (l >= 0) {
        int lr = JN(p).left = JN(l).right;
        if (lr >= 0) JN(lr).parent = p;
        int pp = JN(l).parent = JN(p).parent;
        if (pp < 0) { root = l; JN(l).red = 0; }
        else if (JN(pp).right == p) JN(pp).right = l;
        else JN(pp).left = l;
        JN(l).right = p; JN(p).parent = l;
    }
    return root;
}
static int jh_balance(JHS *m, int root, int x) {
    JN(x).red = 1;
    for (;;) {
        int xp = JN(x).parent;
        if (xp < 0) { JN(x).red = 0; return x; }
        if (!JN(xp).red) return root;
        int xpp = JN(xp).parent;
        if (xpp < 0) return root;
        int xppl = JN(xpp).left;
        if (xp == xppl) {
            int xppr = JN(xpp).right;
            if (xppr >= 0 && JN(xppr).red) { JN(xppr).red = 0; JN(xp).red = 0; JN(xpp).red = 1; x = xpp; }
            else {
                if (x == JN(xp).right) { x = xp; root = jh_rotl(m, root, x); xp = JN(x).parent; xpp = xp < 0 ? -1 : JN(xp).parent; }
                if (xp >= 0) { JN(xp).red = 0; if (xpp >= 0) { JN(xpp).red = 1; root = jh_rotr(m, root, xpp); } }
            }
        } else {
            if (xppl >= 0 && JN(xppl).red) { JN(xppl).red = 0; JN(xp).red = 0; JN(xpp).red = 1; x = xpp; }
            else {
                if (x == JN(xp).left) { x = xp; root = jh_rotr(m, root, x); xp = JN(x).parent; xpp = xp < 0 ? -1 : JN(xp).parent; }
                if (xp >= 0) { JN(xp).red = 0; if (xpp >= 0) { JN(xpp).red = 1; root = jh_rotl(m, root, xpp); } }
            }
        }
    }
}
static void jh_root_front(JHS *m, int root) {
    int i = (int)(JN(root).h & (uint32_t)(m->cap - 1)), first = m->tab[i];
    if (root != first) {
        int rn = JN(root).next, rp = JN(root).prev;
        if (rn >= 0) JN(rn).prev = rp;
        if (rp >= 0) JN(rp).next = rn;
        if (first >= 0) JN(first).prev = root;
        JN(root).next = first; JN(root).prev = -1;
        m->tab[i] = root;
    }
}
static void jh_treeify(JHS *m, int hd) {
    int root = -1;
    for (int x = hd; x >= 0;) {
        int nx = JN(x).next;
        JN(x).left = JN(x).right = -1;
        if (root < 0) { JN(x).parent = -1; JN(x).red = 0; root = x; }
        else {
            for (int p = root;;) {
                int d = JN(p).h > JN(x).h ? -1 : 1, xp = p;
                p = d <= 0 ? JN(p).left : JN(p).right;
                if (p < 0) {
                    JN(x).parent = xp;
                    if (d <= 0) JN(xp).left = x; else JN(xp).right = x;
                    root = jh_balance(m, root, x);
                    break;
                }
            }
        }
        x = nx;
    }
    jh_root_front(m, root);
}
static int jh_untreeify(JHS *m, int hd) {
    int h = -1, t = -1;
    for (int q = hd; q >= 0; q = JN(q).next) {
        int n = jn_new(m, JN(q).h, JN(q).x, JN(q).y, JN(q).z, 0);
        if (t < 0) h = n; else JN(t).next = n;
        t = n;
    }
    return h;
}
static void jh_split(JHS *m, int b, int index, int bit) {
    int loH = -1, loT = -1, hiH = -1, hiT = -1, lc = 0, hc = 0;
    for (int e = b; e >= 0;) {
        int nx = JN(e).next; JN(e).next = -1;
        if ((JN(e).h & (uint32_t)bit) == 0) { JN(e).prev = loT; if (loT < 0) loH = e; else JN(loT).next = e; loT = e; lc++; }
        else { JN(e).prev = hiT; if (hiT < 0) hiH = e; else JN(hiT).next = e; hiT = e; hc++; }
        e = nx;
    }
    if (loH >= 0) {
        if (lc <= 6) m->tab[index] = jh_untreeify(m, loH);
        else { m->tab[index] = loH; if (hiH >= 0) jh_treeify(m, loH); }
    }
    if (hiH >= 0) {
        if (hc <= 6) m->tab[index + bit] = jh_untreeify(m, hiH);
        else { m->tab[index + bit] = hiH; if (loH >= 0) jh_treeify(m, hiH); }
    }
}
static void jh_resize(JHS *m) {
    int oc = m->cap, *old = m->tab, nc;
    if (oc == 0) { nc = 16; m->thr = 12; } else { nc = oc * 2; m->thr *= 2; }
    m->tab = (int *)malloc((size_t)nc * sizeof(int));
    for (int i = 0; i < nc; i++) m->tab[i] = -1;
    m->cap = nc;
    if (!old) return;
    for (int j = 0; j < oc; j++) {
        int e = old[j];
        if (e < 0) continue;
        if (JN(e).next < 0) m->tab[JN(e).h & (uint32_t)(nc - 1)] = e;
        else if (JN(e).tree) jh_split(m, e, j, oc);
        else {
            int loH = -1, loT = -1, hiH = -1, hiT = -1;
            while (e >= 0) {
                int nx = JN(e).next;
                if ((JN(e).h & (uint32_t)oc) == 0) { if (loT < 0) loH = e; else JN(loT).next = e; loT = e; }
                else { if (hiT < 0) hiH = e; else JN(hiT).next = e; hiT = e; }
                e = nx;
            }
            if (loT >= 0) { JN(loT).next = -1; m->tab[j] = loH; }
            if (hiT >= 0) { JN(hiT).next = -1; m->tab[j + oc] = hiH; }
        }
    }
    free(old);
}
static void jh_treeify_bin(JHS *m, uint32_t h) {
    if (m->cap < 64) { jh_resize(m); return; }
    int i = (int)((uint32_t)(m->cap - 1) & h), hd = -1, tl = -1;
    for (int e = m->tab[i]; e >= 0; e = JN(e).next) {
        int p = jn_new(m, JN(e).h, JN(e).x, JN(e).y, JN(e).z, 1);
        if (tl < 0) hd = p; else { JN(p).prev = tl; JN(tl).next = p; }
        tl = p;
    }
    m->tab[i] = hd;
    if (hd >= 0) jh_treeify(m, hd);
}
static int jh_put_tree(JHS *m, int first, uint32_t h, int x, int y, int z) {
    int root = first;
    while (JN(root).parent >= 0) root = JN(root).parent;
    for (int p = root;;) {
        int d;
        if (JN(p).h > h) d = -1;
        else if (JN(p).h < h) d = 1;
        else if (JN(p).x == x && JN(p).y == y && JN(p).z == z) return 0;
        else d = 1;
        int xp = p;
        p = d <= 0 ? JN(p).left : JN(p).right;
        if (p < 0) {
            int xpn = JN(xp).next, n = jn_new(m, h, x, y, z, 1);
            JN(n).next = xpn;
            if (d <= 0) JN(xp).left = n; else JN(xp).right = n;
            JN(xp).next = n; JN(n).parent = JN(n).prev = xp;
            if (xpn >= 0) JN(xpn).prev = n;
            jh_root_front(m, jh_balance(m, root, n));
            return 1;
        }
    }
}
static void jh_add(JHS *m, int x, int y, int z) {
    uint32_t h = (uint32_t)(((uint32_t)y + (uint32_t)z * 31u) * 31u + (uint32_t)x);
    h ^= h >> 16;
    if (!m->tab) jh_resize(m);
    int i = (int)((uint32_t)(m->cap - 1) & h), p = m->tab[i];
    if (p < 0) m->tab[i] = jn_new(m, h, x, y, z, 0);
    else if (JN(p).h == h && JN(p).x == x && JN(p).y == y && JN(p).z == z) return;
    else if (JN(p).tree) { if (!jh_put_tree(m, p, h, x, y, z)) return; }
    else {
        for (int bc = 0;; bc++) {
            int e = JN(p).next;
            if (e < 0) {
                int n = jn_new(m, h, x, y, z, 0);
                JN(p).next = n;
                if (bc >= 7) jh_treeify_bin(m, h);
                break;
            }
            if (JN(e).h == h && JN(e).x == x && JN(e).y == y && JN(e).z == z) return;
            p = e;
        }
    }
    if (++m->size > m->thr) jh_resize(m);
}
#undef JN
// pts [n][3] → out [m][3] in HashSet iteration order (duplicates dropped); returns m (out may alias pts)
static int jhs_order(const int32_t *pts, int n, int32_t *out) {
    JHS m = { NULL, 0, 0, NULL, 0, 0, 0 };
    for (int k = 0; k < n; k++) jh_add(&m, pts[3 * k], pts[3 * k + 1], pts[3 * k + 2]);
    int32_t *tmp = (int32_t *)malloc((size_t)(m.size > 0 ? m.size : 1) * 12);
    int c = 0;
    for (int b = 0; b < m.cap; b++)
        for (int e = m.tab[b]; e >= 0; e = m.nd[e].next) { tmp[3 * c] = m.nd[e].x; tmp[3 * c + 1] = m.nd[e].y; tmp[3 * c + 2] = m.nd[e].z; c++; }
    memcpy(out, tmp, (size_t)c * 12);
    free(tmp); free(m.nd); free(m.tab);
    return c;
}
W3_EXPORT int w3_hashset_order(const int32_t *pts, int n, int32_t *out) { return jhs_order(pts, n, out); }

// decorators: positions in the game's order (java.util.HashSet<BlockPos>, then stable by y)
typedef struct { int x, y, z, b, i; } OP;
static int op_cmp(const void *a, const void *b) {
    const OP *p = (const OP *)a, *q = (const OP *)b;
    if (p->y != q->y) return p->y < q->y ? -1 : 1;
    if (p->b != q->b) return p->b < q->b ? -1 : 1;
    return p->i < q->i ? -1 : p->i > q->i;
}
static int32_t *tr_order(const PSet *s) {     // → [n][3]  ((27/11) the exact HashSet order, then stable by y)
    int n = s->n;
    int32_t *hs = (int32_t *)malloc((size_t)(n > 0 ? n : 1) * 12);
    int m = jhs_order(s->p, n, hs);
    OP *o = (OP *)malloc((size_t)(m > 0 ? m : 1) * sizeof(OP));
    for (int k = 0; k < m; k++) { OP e = { hs[3 * k], hs[3 * k + 1], hs[3 * k + 2], 0, k }; o[k] = e; }
    qsort(o, (size_t)m, sizeof(OP), op_cmp);
    int32_t *out = (int32_t *)malloc((size_t)(n > 0 ? n : 1) * 3 * sizeof(int32_t));
    for (int k = 0; k < m; k++) { out[3 * k] = o[k].x; out[3 * k + 1] = o[k].y; out[3 * k + 2] = o[k].z; }
    free(o); free(hs);
    return out;
}
static void tr_shuffle(Xr *r, int32_t *a, int n) {
    for (int i = n; i > 1; i--) {
        int j = xr_int(r, i);
        for (int c = 0; c < 3; c++) { int32_t v = a[3 * (i - 1) + c]; a[3 * (i - 1) + c] = a[3 * j + c]; a[3 * j + c] = v; }
    }
}
static void tr_circle(TR *t, int sp, int old, int dirt_bm, int px, int py, int pz) {
    for (int xx = -2; xx <= 2; xx++)
        for (int zz = -2; zz <= 2; zz++) {
            if (abs(xx) == 2 && abs(zz) == 2) continue;
            for (int dy = 2; dy >= -3; dy--) {
                int cx = px + xx, cy = py + dy, cz = pz + zz;
                /* (28/11) ≤ 1.21.11: isGrassOrDirt there, then provider.getState(the circle's point) */
                int s = old ? (bm_has(t->vm, dirt_bm, tr_get(t, cx, cy, cz)) ? sp_eval(t->vm, sp, t->r, px + xx, py, pz + zz, 0) : -1)
                            : sp_eval(t->vm, sp, t->r, cx, cy, cz, 1);
                if (s >= 0) { tr_set(t, &t->decos, cx, cy, cz, s); break; }
                if (!tr_air(t, cx, cy, cz) && dy < 0) break;
            }
        }
}
static void tr_moss(TR *t, int x, int y, int z, int mf, int mt) {
    while (tr_air(t, x, y - 1, z) && !(xr_float(t->r) < 0.5f)) { tr_set(t, &t->decos, x, y, z, mf); y--; }
    tr_set(t, &t->decos, x, y, z, mt);
}
// _lowest(logs, roots) → a new array (caller frees)
static int32_t *tr_lowest(const int32_t *logs, int nl, const int32_t *roots, int nr, int *n) {
    int32_t *o;
    if (nr == 0) { *n = nl; o = (int32_t *)malloc((size_t)(nl ? nl : 1) * 12); memcpy(o, logs, (size_t)nl * 12); return o; }
    if (nl && roots[1] == logs[1]) {
        *n = nl + nr; o = (int32_t *)malloc((size_t)(nl + nr) * 12);
        memcpy(o, logs, (size_t)nl * 12); memcpy(o + 3 * nl, roots, (size_t)nr * 12); return o;
    }
    *n = nr; o = (int32_t *)malloc((size_t)nr * 12); memcpy(o, roots, (size_t)nr * 12); return o;
}
/* (04/12) the shelf mushroom decorator's tests (deco_trees._shelf_ok / _shelf_near) */
static int sh_blk(TR *t, int x, int y, int z) {
    int s = lv_get(t->L, x, y, z);
    return (s >= 0 && s < t->vm->cap) ? t->vm->block[s] : -1;
}
static int sh_ok(TR *t, int wb, int x, int y, int z) {
    if (!(st_flags(t->L, lv_get(t->L, x, y, z)) & F_REPLACEABLE)) return 0;
    return sh_blk(t, x, y, z) != wb && sh_blk(t, x + 1, y, z) != wb && sh_blk(t, x - 1, y, z) != wb
        && sh_blk(t, x, y, z - 1) != wb && sh_blk(t, x, y, z + 1) != wb;
}
static int sh_near(TR *t, int sb, int x, int y, int z) {
    return sh_blk(t, x, y, z - 1) == sb || sh_blk(t, x + 1, y, z) == sb || sh_blk(t, x, y, z + 1) == sb
        || sh_blk(t, x - 1, y, z) == sb;
}
static void tr_decorators(TR *t, const int32_t *logs, int nl, const int32_t *leaves, int nf, const int32_t *roots, int nr) {
    VM *vm = t->vm; Xr *r = t->r;
    static const int VS[4] = {4, 5, 2, 3};   // (WEST, east), (EAST, west), (NORTH, south), (SOUTH, north)
    for (int di = 0; di < t->c[T_NDECO]; di++) {
        const int32_t *d = vm->prog + t->c[T_DECOS + di];
        switch (d[0]) {
        case DK_TRUNK_VINE:            // [k, vine for WEST, EAST, NORTH, SOUTH]
            for (int i = 0; i < nl; i++)
                for (int k = 0; k < 4; k++) {
                    int qx = logs[3 * i] + TD[VS[k]][0], qy = logs[3 * i + 1], qz = logs[3 * i + 2] + TD[VS[k]][2];
                    if (xr_int(r, 3) > 0 && tr_air(t, qx, qy, qz)) tr_set(t, &t->decos, qx, qy, qz, d[1 + k]);
                }
            break;
        case DK_LEAVE_VINE: {          // [k, prob_f, 4 vines]
            float pr = tr_f(d + 1);
            for (int i = 0; i < nf; i++)
                for (int k = 0; k < 4; k++) {
                    int qx = leaves[3 * i] + TD[VS[k]][0], qy = leaves[3 * i + 1], qz = leaves[3 * i + 2] + TD[VS[k]][2];
                    if (xr_float(r) < pr && tr_air(t, qx, qy, qz)) {
                        tr_set(t, &t->decos, qx, qy, qz, d[2 + k]);
                        qy--;
                        int n = 4;
                        while (tr_air(t, qx, qy, qz) && n > 0) { tr_set(t, &t->decos, qx, qy, qz, d[2 + k]); qy--; n--; }
                    }
                }
            break;
        }
        case DK_COCOA: {               // [k, prob_f, states [age 0..2][N E S W]]
            if (xr_float(r) >= tr_f(d + 1) || nl == 0) break;
            int ty = logs[1];
            for (int i = 0; i < nl; i++) {
                if (logs[3 * i + 1] - ty > 2) continue;
                for (int k = 0; k < 4; k++) {
                    if (!(xr_float(r) <= 0.25f)) continue;
                    int od = t_opp(THOR[k]);
                    int qx = logs[3 * i] + TD[od][0], qy = logs[3 * i + 1], qz = logs[3 * i + 2] + TD[od][2];
                    if (tr_air(t, qx, qy, qz)) { int age = xr_int(r, 3); tr_set(t, &t->decos, qx, qy, qz, d[2 + age * 4 + k]); }
                }
            }
            break;
        }
        case DK_BEEHIVE: {             // [k, prob_f, nest]
            if (nl == 0) break;
            if (xr_float(r) >= tr_f(d + 1)) break;
            int hy;
            if (nf) { hy = leaves[1] - 1; if (logs[1] + 1 > hy) hy = logs[1] + 1; }
            else { hy = logs[1] + 1 + xr_int(r, 3); if (logs[3 * (nl - 1) + 1] < hy) hy = logs[3 * (nl - 1) + 1]; }
            static const int SPAWN[3] = {5, 3, 4};      // HORIZONTAL without NORTH: E S W
            int nc = 0;
            int32_t *cand = (int32_t *)malloc((size_t)(3 * nl + 1) * 12);
            for (int i = 0; i < nl; i++) {
                if (logs[3 * i + 1] != hy) continue;
                for (int k = 0; k < 3; k++) {
                    cand[3 * nc] = logs[3 * i] + TD[SPAWN[k]][0]; cand[3 * nc + 1] = hy; cand[3 * nc + 2] = logs[3 * i + 2] + TD[SPAWN[k]][2]; nc++;
                }
            }
            if (nc) {
                tr_shuffle(r, cand, nc);
                for (int i = 0; i < nc; i++) {
                    int qx = cand[3 * i], qy = cand[3 * i + 1], qz = cand[3 * i + 2];
                    if (tr_air(t, qx, qy, qz) && tr_air(t, qx, qy, qz + 1)) {
                        tr_set(t, &t->decos, qx, qy, qz, d[2]);
                        int nb = 2 + xr_int(r, 2);
                        for (int k = 0; k < nb; k++) xr_int(r, 599);
                        break;
                    }
                }
            }
            free(cand);
            break;
        }
        case DK_ALTER_GROUND: {        // [k, sp, old, dirt_bm]
            int nb; int32_t *base = tr_lowest(logs, nl, roots, nr, &nb);
            if (nb) {
                int my = base[1];
                for (int i = 0; i < nb; i++) {
                    if (base[3 * i + 1] != my) continue;
                    int px = base[3 * i], py = base[3 * i + 1], pz = base[3 * i + 2];
                    static const int CO[4][2] = {{-1,-1},{2,-1},{-1,2},{2,2}};
                    for (int k = 0; k < 4; k++) tr_circle(t, d[1], d[2], d[3], px + CO[k][0], py, pz + CO[k][1]);
                    for (int k = 0; k < 5; k++) {
                        int pl = xr_int(r, 64), xx = pl % 8, zz = pl / 8;
                        if (xx == 0 || xx == 7 || zz == 0 || zz == 7) tr_circle(t, d[1], d[2], d[3], px - 3 + xx, py, pz - 3 + zz);
                    }
                }
            }
            free(base);
            break;
        }
        case DK_ATT_LEAVES: {          // [k, prob_f, exz, ey, sp, need, ndirs, dirs…]
            float pr = tr_f(d + 1);
            int exz = d[2], ey = d[3], need = d[5], nd = d[6];
            int32_t *sl = (int32_t *)malloc((size_t)(nf ? nf : 1) * 12);
            memcpy(sl, leaves, (size_t)nf * 12);
            tr_shuffle(r, sl, nf);
            PSet black; ps_init(&black);
            for (int i = 0; i < nf; i++) {
                int dd = d[7 + xr_int(r, nd)];
                int px = sl[3 * i], py = sl[3 * i + 1], pz = sl[3 * i + 2];
                int qx = px + TD[dd][0], qy = py + TD[dd][1], qz = pz + TD[dd][2];
                if (ps_has(&black, qx, qy, qz) || !(xr_float(r) < pr)) continue;
                int ok = 1;
                for (int k = 1; k <= need && ok; k++) ok = tr_air(t, px + TD[dd][0] * k, py + TD[dd][1] * k, pz + TD[dd][2] * k);
                if (!ok) continue;
                for (int xx = qx - exz; xx <= qx + exz; xx++)
                    for (int yy = qy - ey; yy <= qy + ey; yy++)
                        for (int zz = qz - exz; zz <= qz + exz; zz++) ps_add(&black, xx, yy, zz);
                tr_set(t, &t->decos, qx, qy, qz, tr_sp(t, d[4], qx, qy, qz));
            }
            ps_free(&black); free(sl);
            break;
        }
        case DK_ATT_LOGS: {            // [k, prob_f, sp, ndirs, dirs…]
            float pr = tr_f(d + 1);
            int32_t *sl = (int32_t *)malloc((size_t)(nl ? nl : 1) * 12);
            memcpy(sl, logs, (size_t)nl * 12);
            tr_shuffle(r, sl, nl);
            for (int i = 0; i < nl; i++) {
                int dd = d[4 + xr_int(r, d[3])];
                int qx = sl[3 * i] + TD[dd][0], qy = sl[3 * i + 1] + TD[dd][1], qz = sl[3 * i + 2] + TD[dd][2];
                if (xr_float(r) <= pr && tr_air(t, qx, qy, qz)) tr_set(t, &t->decos, qx, qy, qz, tr_sp(t, d[2], qx, qy, qz));
            }
            free(sl);
            break;
        }
        case DK_PLACE_ON_GROUND: {     // [k, tries, radius, height, sp, hm (28/11: 0 in 1.21.5)]
            int nb; int32_t *base = tr_lowest(logs, nl, roots, nr, &nb);
            if (nb) {
                int ox = base[0], my = base[1], oz = base[2];
                int x0 = ox, x1 = ox, z0 = oz, z1 = oz;
                for (int i = 0; i < nb; i++) {
                    if (base[3 * i + 1] != my) continue;
                    if (base[3 * i] < x0) x0 = base[3 * i];
                    if (base[3 * i] > x1) x1 = base[3 * i];
                    if (base[3 * i + 2] < z0) z0 = base[3 * i + 2];
                    if (base[3 * i + 2] > z1) z1 = base[3 * i + 2];
                }
                int rr = d[2], hh = d[3];
                for (int k = 0; k < d[1]; k++) {
                    int px = xr_int(r, (x1 + rr) - (x0 - rr) + 1) + x0 - rr;
                    int py = xr_int(r, (my + hh) - (my - hh) + 1) + my - hh;
                    int pz = xr_int(r, (z1 + rr) - (z0 - rr) + 1) + z0 - rr;
                    int sa = tr_get(t, px, py + 1, pz);
                    if (((st_flags(t->L, sa) & F_AIR) || tr_bm(t, T_BM_VINE, sa))
                        && (st_flags(t->L, tr_get(t, px, py, pz)) & F_SOLID_RENDER) && (!d[5] || lv_h(t->L, 3, px, pz) <= py + 1))
                        tr_set(t, &t->decos, px, py + 1, pz, tr_sp(t, d[4], px, py + 1, pz));
                }
            }
            free(base);
            break;
        }
        case DK_PALE_MOSS: {           // [k, leaf_f, trunk_f, ground_f, patch_cf, moss_false, moss_true]
            int32_t *sl = (int32_t *)malloc((size_t)(nl ? nl : 1) * 12);
            memcpy(sl, logs, (size_t)nl * 12);
            tr_shuffle(r, sl, nl);
            if (nl) {
                int bi = 0;
                for (int i = 1; i < nl; i++) if (sl[3 * i + 1] < sl[3 * bi + 1]) bi = i;
                if (xr_float(r) < tr_f(d + 3) && d[4] >= 0) place_cf(vm, d[4], r, sl[3 * bi], sl[3 * bi + 1] + 1, sl[3 * bi + 2]);
                for (int i = 0; i < nl; i++)
                    if (xr_float(r) < tr_f(d + 2) && tr_air(t, logs[3 * i], logs[3 * i + 1] - 1, logs[3 * i + 2]))
                        tr_moss(t, logs[3 * i], logs[3 * i + 1] - 1, logs[3 * i + 2], d[5], d[6]);
                for (int i = 0; i < nf; i++)
                    if (xr_float(r) < tr_f(d + 1) && tr_air(t, leaves[3 * i], leaves[3 * i + 1] - 1, leaves[3 * i + 2]))
                        tr_moss(t, leaves[3 * i], leaves[3 * i + 1] - 1, leaves[3 * i + 2], d[5], d[6]);
            }
            free(sl);
            break;
        }
        case DK_SHELF: {               // (04/12) 26.3 ShelfMushroomDecorator: [k, prob_f, shelf block, st[age][6 facings]]
            if (xr_float(r) >= tr_f(d + 1) || nl == 0) break;
            int sb = d[2], wb = vm->block[vm->water];
            if (logs[1] == logs[3 * (nl - 1) + 1]) {            // a fallen log
                int fd[2];
                if (logs[0] != logs[3 * (nl - 1)]) { fd[0] = 2; fd[1] = 3; } else { fd[0] = 5; fd[1] = 4; }
                for (int i = 0; i < nl; i++) {
                    int lx = logs[3 * i], ly = logs[3 * i + 1], lz = logs[3 * i + 2];
                    for (int k = 0; k < 2; k++) {
                        int f = fd[k];
                        if (xr_float(r) > 0.25f) continue;
                        int qx = lx + TD[f][0], qz = lz + TD[f][2];
                        if (!sh_ok(t, wb, qx, ly, qz) || sh_near(t, sb, qx, ly, qz) || sh_near(t, sb, lx, ly, lz)) continue;
                        int age = xr_int(r, 2);
                        tr_set(t, &t->decos, qx, ly, qz, d[3 + age * 6 + f]);
                    }
                }
                break;
            }
            int first = THOR[xr_int(r, 4)], fd[2] = {first, t_cw(first)}, by = logs[1];
            for (int i = 0; i < nl; i++) {
                int lx = logs[3 * i], ly = logs[3 * i + 1], lz = logs[3 * i + 2];
                if (!(ly - by >= 1 && ly - by <= 4)) continue;
                for (int k = 0; k < 2; k++) {
                    int f = fd[k];
                    if (xr_float(r) > 0.25f) continue;
                    int qx = lx + TD[f][0], qz = lz + TD[f][2];
                    if (!sh_ok(t, wb, qx, ly, qz) || sh_blk(t, qx, ly - 1, qz) == sb) continue;
                    int age = xr_int(r, 2);
                    tr_set(t, &t->decos, qx, ly, qz, d[3 + age * 6 + f]);
                    break;
                }
            }
            break;
        }
        case DK_CREAKING: {            // [k, prob_f, heart]
            if (nl == 0 || xr_float(r) >= tr_f(d + 1)) break;
            int32_t *sl = (int32_t *)malloc((size_t)nl * 12);
            memcpy(sl, logs, (size_t)nl * 12);
            tr_shuffle(r, sl, nl);
            for (int i = 0; i < nl; i++) {
                int ok = 1;
                for (int k = 0; k < 6 && ok; k++) ok = tr_bm(t, T_BM_LOGS, tr_get(t, sl[3 * i] + TD[k][0], sl[3 * i + 1] + TD[k][1], sl[3 * i + 2] + TD[k][2]));
                if (ok) { tr_set(t, &t->decos, sl[3 * i], sl[3 * i + 1], sl[3 * i + 2], d[2]); break; }
            }
            free(sl);
            break;
        }
        }
    }
}

// ── (27/11) TreeFeature.place's end: updateLeaves (distances, the shape) + StructureTemplate.updateShapeAtEdge ──
static int ed_attach(const W3Level *L, int s, int face) { return sturdy_dir(L, s, face) || (st_flags(L, s) & F_FULL); }
static int ed_vine(VM *vm, int s, int x, int y, int z, int d) {
    if (d == 0) return s;                                   // from below: unchanged
    W3Level *L = vm->L;
    int m = vm->vmask[s], above = lv_get(L, x, y + 1, z);
    if ((m & 1) && !ed_attach(L, above, 0)) m &= ~1;
    static const int HF[4][4] = {{2, 2, 0, -1}, {3, 4, 0, 1}, {4, 8, -1, 0}, {5, 16, 1, 0}};   // face, bit, dx, dz
    int av = above >= 0 && above < vm->cap && (vm->eflag[above] & 1);
    for (int k = 0; k < 4; k++) {
        if (!(m & HF[k][1])) continue;
        int ok = ed_attach(L, lv_get(L, x + HF[k][2], y, z + HF[k][3]), HF[k][0] ^ 1);
        if (!ok) ok = av && (vm->vmask[above] & HF[k][1]);
        if (!ok) m &= ~HF[k][1];
    }
    if (!m) return vm->air;
    return vm->vstate[m];
}
static int ed_update(VM *vm, int s, int x, int y, int z, int d, int nb) {
    if (s < 0 || s >= vm->cap) return s;
    int f = vm->eflag[s];
    if (f & 1) return ed_vine(vm, s, x, y, z, d);
    if (f & 2) {
        int half = vm->half[s];
        int same = nb >= 0 && nb < vm->cap && vm->block[nb] == vm->block[s] && vm->half[nb] != half;
        if ((d != 0 && d != 1) || ((half == 1) != (d == 1)) || same) return survives(vm, s, x, y, z) ? s : vm->air;
        return vm->air;
    }
    if (f & 4) return survives(vm, s, x, y, z) ? s : vm->air;
    return s;
}
static void tr_edges(TR *t) {
    VM *vm = t->vm; W3Level *L = t->L;
    if (!vm->eflag) return;
    PSet *sets[4] = { &t->roots, &t->trunks, &t->fol, &t->decos };
    int x0 = INT32_MAX, y0 = INT32_MAX, z0 = INT32_MAX, x1 = INT32_MIN, y1 = INT32_MIN, z1 = INT32_MIN, any = 0;
    for (int k = 0; k < 4; k++)
        for (int i = 0; i < sets[k]->n; i++) {
            int px = sets[k]->p[3 * i], py = sets[k]->p[3 * i + 1], pz = sets[k]->p[3 * i + 2];
            if (px < x0) x0 = px; if (py < y0) y0 = py; if (pz < z0) z0 = pz;
            if (px > x1) x1 = px; if (py > y1) y1 = py; if (pz > z1) z1 = pz;
            any = 1;
        }
    if (!any) return;
    int W = x1 - x0 + 1, H = y1 - y0 + 1, D = z1 - z0 + 1;
    size_t nv = (size_t)W * H * D;
    uint8_t *shape = (uint8_t *)calloc(nv, 1), *seen = (uint8_t *)calloc(nv, 1);
#define VI(px, py, pz) ((((size_t)((py) - y0) * D) + (size_t)((pz) - z0)) * W + (size_t)((px) - x0))
#define INB(px, py, pz) ((px) >= x0 && (px) <= x1 && (py) >= y0 && (py) <= y1 && (pz) >= z0 && (pz) <= z1)
    for (int k = 0; k < 4; k += 3)                                    // decorations, roots
        for (int i = 0; i < sets[k]->n; i++) shape[VI(sets[k]->p[3 * i], sets[k]->p[3 * i + 1], sets[k]->p[3 * i + 2])] = 1;
    int32_t *q[7]; int qn[7], qh[7], qc[7];
    for (int k = 0; k < 7; k++) { qc[k] = 64; qn[k] = qh[k] = 0; q[k] = (int32_t *)malloc((size_t)qc[k] * 12); }
    {
        int n = t->trunks.n;
        int32_t *o = (int32_t *)malloc((size_t)(n > 0 ? n : 1) * 12);
        n = jhs_order(t->trunks.p, n, o);
        for (int i = 0; i < n; i++) {
            if (qn[0] == qc[0]) { qc[0] *= 2; q[0] = (int32_t *)realloc(q[0], (size_t)qc[0] * 12); }
            memcpy(q[0] + 3 * qn[0], o + 3 * i, 12); qn[0]++;
            if (INB(o[3 * i], o[3 * i + 1], o[3 * i + 2])) seen[VI(o[3 * i], o[3 * i + 1], o[3 * i + 2])] |= 1;
        }
        free(o);
    }
    static const int D6[6][3] = {{0, -1, 0}, {0, 1, 0}, {0, 0, -1}, {0, 0, 1}, {-1, 0, 0}, {1, 0, 0}};
    int sd = 0;
    if (t->c[T_LEAVES264]) {
        /* (22/12) 26.4: from the tree's own logs only, through leaves that were farther (or as far) — then all its
           leaves belong to the shape, whatever their distance */
        for (int i = 0; i < t->trunks.n; i++) {
            const int32_t *o = t->trunks.p + 3 * i;
            shape[VI(o[0], o[1], o[2])] = 1;
        }
        for (; sd < 6; sd++)
            for (; qh[sd] < qn[sd]; qh[sd]++) {
                int px = q[sd][3 * qh[sd]], py = q[sd][3 * qh[sd] + 1], pz = q[sd][3 * qh[sd] + 2], nd = sd + 1;
                for (int k = 0; k < 6; k++) {
                    int nx = px + D6[k][0], ny = py + D6[k][1], nz = pz + D6[k][2];
                    if (!INB(nx, ny, nz) || shape[VI(nx, ny, nz)]) continue;
                    int st = lv_get(L, nx, ny, nz);
                    if (st < 0 || st >= vm->cap || (vm->eflag[st] & 8) || vm->edist[st] < nd) continue;
                    int ns = vm->edset[(size_t)st * 8 + nd];
                    if (ns >= 0 && ns != st) lv_set(vm, nx, ny, nz, ns);
                    shape[VI(nx, ny, nz)] = 1;
                    if (nd + 1 >= 7) continue;
                    if (qn[nd] == qc[nd]) { qc[nd] *= 2; q[nd] = (int32_t *)realloc(q[nd], (size_t)qc[nd] * 12); }
                    q[nd][3 * qn[nd]] = nx; q[nd][3 * qn[nd] + 1] = ny; q[nd][3 * qn[nd] + 2] = nz; qn[nd]++;
                }
            }
        for (int i = 0; i < t->fol.n; i++) {
            const int32_t *o = t->fol.p + 3 * i;
            shape[VI(o[0], o[1], o[2])] = 1;
        }
        sd = 7;
    }
    for (;;) {
        while (sd < 7 && qh[sd] == qn[sd]) sd++;
        if (sd >= 7) break;
        int px = q[sd][3 * qh[sd]], py = q[sd][3 * qh[sd] + 1], pz = q[sd][3 * qh[sd] + 2];
        qh[sd]++;
        if (!INB(px, py, pz)) continue;
        seen[VI(px, py, pz)] &= (uint8_t)~(1u << sd);
        if (sd != 0) {
            int st = lv_get(L, px, py, pz);
            if (st >= 0 && st < vm->cap && vm->edist[st] >= 0) {
                int ns = vm->edset[(size_t)st * 8 + sd];
                if (ns >= 0 && ns != st) lv_set(vm, px, py, pz, ns);
            }
        }
        shape[VI(px, py, pz)] = 1;
        for (int k = 0; k < 6; k++) {
            int nx = px + D6[k][0], ny = py + D6[k][1], nz = pz + D6[k][2];
            if (!INB(nx, ny, nz) || shape[VI(nx, ny, nz)]) continue;
            int ns = lv_get(L, nx, ny, nz), od;
            if (ns < 0 || ns >= vm->cap) continue;
            if (vm->eflag[ns] & 8) od = 0;
            else if (vm->edist[ns] >= 0) od = vm->edist[ns];
            else continue;
            int nd = od < sd + 1 ? od : sd + 1;
            if (nd < 7) {
                size_t vi = VI(nx, ny, nz);
                if (!(seen[vi] & (1u << nd))) {
                    if (qn[nd] == qc[nd]) { qc[nd] *= 2; q[nd] = (int32_t *)realloc(q[nd], (size_t)qc[nd] * 12); }
                    q[nd][3 * qn[nd]] = nx; q[nd][3 * qn[nd] + 1] = ny; q[nd][3 * qn[nd] + 2] = nz; qn[nd]++;
                    seen[vi] |= (uint8_t)(1u << nd);
                }
                if (nd < sd) sd = nd;
            }
        }
    }
    for (int k = 0; k < 7; k++) free(q[k]);
    // DiscreteVoxelShape.forAllFaces: Z faces (x, y rows), Y faces (z, x rows), X faces (y, z rows)
#define FACE(d, px, py, pz) do { \
        int nx_ = (px) + D6[d][0], ny_ = (py) + D6[d][1], nz_ = (pz) + D6[d][2]; \
        int s_ = lv_get(L, (px), (py), (pz)), nb_ = lv_get(L, nx_, ny_, nz_); \
        int ns_ = ed_update(vm, s_, (px), (py), (pz), (d), nb_); \
        if (ns_ != s_) lv_set(vm, (px), (py), (pz), ns_); \
        int nn_ = ed_update(vm, nb_, nx_, ny_, nz_, (d) ^ 1, ns_); \
        if (nn_ != nb_) lv_set(vm, nx_, ny_, nz_, nn_); } while (0)
    for (int x = x0; x <= x1; x++)
        for (int y = y0; y <= y1; y++) {
            int prev = 0;
            for (int z = z0; z <= z1 + 1; z++) {
                int cur = z <= z1 && shape[VI(x, y, z)];
                if (!prev && cur) FACE(2, x, y, z);
                if (prev && !cur) FACE(3, x, y, z - 1);
                prev = cur;
            }
        }
    for (int z = z0; z <= z1; z++)
        for (int x = x0; x <= x1; x++) {
            int prev = 0;
            for (int y = y0; y <= y1 + 1; y++) {
                int cur = y <= y1 && shape[VI(x, y, z)];
                if (!prev && cur) FACE(0, x, y, z);
                if (prev && !cur) FACE(1, x, y - 1, z);
                prev = cur;
            }
        }
    for (int y = y0; y <= y1; y++)
        for (int z = z0; z <= z1; z++) {
            int prev = 0;
            for (int x = x0; x <= x1 + 1; x++) {
                int cur = x <= x1 && shape[VI(x, y, z)];
                if (!prev && cur) FACE(4, x, y, z);
                if (prev && !cur) FACE(5, x - 1, y, z);
                prev = cur;
            }
        }
#undef FACE
#undef VI
#undef INB
    free(shape); free(seen);
}

static int tree_place(VM *vm, const int32_t *c, Xr *r, int x, int y, int z) {
    TR T; TR *t = &T;
    t->vm = vm; t->L = vm->L; t->r = r; t->c = c;
    int h = c[T_BASE] + xr_int(r, c[T_RA] + 1) + xr_int(r, c[T_RB] + 1);
    int fh = tr_fheight(t, h);
    int trunk_h = h - fh;
    int lr = ip_eval(vm, c[T_RADIUS], r);
    if (c[T_FTYPE] == FT_PINE) lr += xr_int(r, trunk_h + 1 > 1 ? trunk_h + 1 : 1);
    int tx = x, ty = y, tz = z;
    const int32_t *rp = c[T_ROOT] >= 0 ? vm->prog + c[T_ROOT] : NULL;
    if (rp) ty = y + ip_eval(vm, rp[0], r);
    int mn = y < ty ? y : ty, mx = (y > ty ? y : ty) + h + 1;
    if (mn < MIN_Y + 1 || mx > MIN_Y + HEIGHT) return 0;
    ps_init(&t->roots); ps_init(&t->trunks); ps_init(&t->fol); ps_init(&t->decos);
    int clipped = h, stop = 0;
    for (int yy = 0; yy < h + 2 && !stop; yy++) {
        int rr;
        if (c[T_SIZE3]) rr = yy < c[T_LIMIT] ? c[T_LOWER] : (yy >= h - c[T_UPPER_LIMIT] ? c[T_UPPER] : c[T_MIDDLE]);
        else rr = yy < c[T_LIMIT] ? c[T_LOWER] : c[T_UPPER];
        for (int xx = -rr; xx <= rr && !stop; xx++)
            for (int zz = -rr; zz <= rr; zz++) {
                int px = tx + xx, py = ty + yy, pz = tz + zz;
                if (tr_free(t, px, py, pz) && (c[T_IGNORE_VINES] || !tr_bm(t, T_BM_VINE, tr_get(t, px, py, pz)))) continue;
                clipped = yy - 2; stop = 1; break;
            }
    }
    int res = 0;
    Atts A = { NULL, 0, 0 };
    if (clipped < h && (!c[T_HAS_MINCLIP] || clipped < c[T_MINCLIP])) goto done;
    if (rp && !tr_roots(t, x, y, z, tx, ty, tz)) goto done;
    tr_trunk(t, clipped, tx, ty, tz, &A);
    for (int i = 0; i < A.n; i++) tr_foliage(t, clipped, &A.a[i], fh, lr);
    if (t->trunks.n == 0 && t->fol.n == 0) goto done;
    if (c[T_NDECO] > 0) {
        int32_t *lo = tr_order(&t->trunks), *le = tr_order(&t->fol), *ro = tr_order(&t->roots);
        tr_decorators(t, lo, t->trunks.n, le, t->fol.n, ro, t->roots.n);
        free(lo); free(le); free(ro);
    }
    tr_edges(t);
    res = 1;
done:
    free(A.a);
    ps_free(&t->roots); ps_free(&t->trunks); ps_free(&t->fol); ps_free(&t->decos);
    return res;
}

// ── vegetation patches (deco_features._ground_patch, vegetation_patch, waterlogged_vegetation_patch) ──────
// java.util.HashSet<BlockPos> iteration order of a list (dedup), without the y sort
static int hs_order(int32_t *pts, int n) {      // in place, returns the new count ((27/11) the exact HashMap)
    return jhs_order(pts, n, pts);
}
static inline float vf(const int32_t *p) { float f; memcpy(&f, p, 4); return f; }

// p: [CF_VEG_PATCH, rep_bm, ground_sp, inw (0 down, 1 up), vr, depth_ip, ebc_f, eec_f, vc_f, xzr_ip, veg_pf, water]
static int veg_patch(VM *vm, const int32_t *p, Xr *r, int x, int y, int z) {
    W3Level *L = vm->L;
    int inw = p[3], out = inw == 1 ? 0 : 1, vr = p[4];
    int di = inw == 1 ? 1 : -1, dout = -di;             // y steps
    float ebc = vf(p + 6), eec = vf(p + 7), vc = vf(p + 8);
    int xr = ip_eval(vm, p[9], r) + 1;
    int zr = ip_eval(vm, p[9], r) + 1;
    int cap = (2 * xr + 1) * (2 * zr + 1), ns = 0;
    int32_t *surf = (int32_t *)malloc((size_t)cap * 12);
    for (int dx = -xr; dx <= xr; dx++) {
        int xe = dx == -xr || dx == xr;
        for (int dz = -zr; dz <= zr; dz++) {
            int ze = dz == -zr || dz == zr;
            int edge = xe || ze, corner = xe && ze;
            if (corner || (edge && (eec == 0.0f || xr_float(r) > eec))) continue;
            int px = x + dx, py = y, pz = z + dz, k = 0;
            while ((st_flags(L, lv_get(L, px, py, pz)) & F_AIR) && k < vr) { py += di; k++; }
            k = 0;
            while (!(st_flags(L, lv_get(L, px, py, pz)) & F_AIR) && k < vr) { py += dout; k++; }
            int by = py + di;
            if (!(st_flags(L, lv_get(L, px, py, pz)) & F_AIR) || !sturdy_dir(L, lv_get(L, px, by, pz), out)) continue;
            int dpt = ip_eval(vm, p[5], r) + ((ebc > 0.0f && xr_float(r) < ebc) ? 1 : 0);
            int qy = by, ok = 1;
            for (int i = 0; i < dpt; i++) {
                int st = sp_eval(vm, p[2], r, px, qy, pz, 0);
                int cur = lv_get(L, px, qy, pz);
                if (blk(vm, st) == blk(vm, cur)) continue;
                if (!bm_has(vm, p[1], cur)) { ok = i != 0; break; }
                lv_set(vm, px, qy, pz, st);
                qy += di;
            }
            if (ok) { surf[3 * ns] = px; surf[3 * ns + 1] = by; surf[3 * ns + 2] = pz; ns++; }
        }
    }
    ns = hs_order(surf, ns);
    if (p[11]) {           // waterlogged: the surface blocks not exposed on N E S W and below become water
        static const int WD[5][4] = {{0,0,-1,3},{1,0,0,4},{0,0,1,2},{-1,0,0,5},{0,-1,0,1}};   // dx dy dz, opposite dir
        int nw = 0;
        for (int i = 0; i < ns; i++) {
            int exposed = 0;
            for (int k = 0; k < 5 && !exposed; k++)
                if (!sturdy_dir(L, lv_get(L, surf[3 * i] + WD[k][0], surf[3 * i + 1] + WD[k][1], surf[3 * i + 2] + WD[k][2]), WD[k][3])) exposed = 1;
            if (!exposed) { surf[3 * nw] = surf[3 * i]; surf[3 * nw + 1] = surf[3 * i + 1]; surf[3 * nw + 2] = surf[3 * i + 2]; nw++; }
        }
        ns = hs_order(surf, nw);
        for (int i = 0; i < ns; i++) lv_set(vm, surf[3 * i], surf[3 * i + 1], surf[3 * i + 2], vm->water);
    }
    for (int i = 0; i < ns; i++) {
        if (!(vc > 0.0f && xr_float(r) < vc)) continue;
        int qx = surf[3 * i], qy = surf[3 * i + 1] + dout, qz = surf[3 * i + 2];
        if (p[11]) {
            if (pf_place(vm, p[10], r, qx, qy - 1, qz)) {
                int s = lv_get(L, qx, qy - 1, qz);
                if (s < vm->cap && vm->wl_t[s] >= 0 && vm->wl_f[s] == s) lv_set(vm, qx, qy - 1, qz, vm->wl_t[s]);
            }
        } else pf_place(vm, p[10], r, qx, qy, qz);
    }
    free(surf);
    return ns > 0;
}

/* ── (04/12) MultifaceBlock / MultifaceSpreader (deco_cave.Multiface), line for line: glow lichen (default spread
   config) and the sculk vein (SculkVeinBlock's config: sculk rules, same-space spreader for the sculk patches).
   vm->mface[s]: a multiface state's faces (bit d: down, up, north, south, west, east) | waterlogged << 6, -1 for
   any other state; st[wl * 64 + faces]: the block's states. ── */
static const int MF_D[6][3] = {{0,-1,0},{0,1,0},{0,0,-1},{0,0,1},{-1,0,0},{1,0,0}};
static const int MF_AXIS[6] = {1, 1, 2, 2, 0, 0};
typedef struct {
    VM *vm; const int32_t *st;       // st[128]
    int block, sculk, ntypes, water_block;
    const uint8_t *k1, *fire;        // (sculk) sculk / catalyst / moving piston, fire
} MF;

static inline int mf_ok(const MF *m, int s) { return s >= 0 && s < m->vm->cap; }
static inline int mf_faces(const MF *m, int s) {     // -1: not this block
    if (!mf_ok(m, s) || m->vm->block[s] != m->block) return -1;
    return m->vm->mface[s];
}
static inline int mf_has_face(const MF *m, int s, int d) { int f = mf_faces(m, s); return f >= 0 && (f >> d & 1); }
static inline int mf_is_air(const MF *m, int s) { return (st_flags(m->vm->L, s) & F_AIR) != 0; }
static inline int mf_water_block(const MF *m, int s) { return mf_ok(m, s) && m->vm->block[s] == m->water_block; }
static inline int mf_water_src(const MF *m, int s) { return mf_ok(m, s) && (m->vm->fluid[s] & 7) == 5; }
static inline int mf_sturdy(const MF *m, int s, int face) { return mf_ok(m, s) && (m->vm->sturdy6[s] >> face & 1); }
static inline int mf_at(const MF *m, int x, int y, int z, int d) {
    return lv_get(m->vm->L, x + MF_D[d][0], y + MF_D[d][1], z + MF_D[d][2]);
}
static int mf_can_attach(const MF *m, int x, int y, int z, int d) { return mf_sturdy(m, mf_at(m, x, y, z, d), d ^ 1); }
static int mf_valid(const MF *m, int old, int x, int y, int z, int d) {
    if (mf_has_face(m, old, d)) return 0;
    return mf_can_attach(m, x, y, z, d);
}
static int mf_state_for(const MF *m, int old, int x, int y, int z, int d) {   // -1: none
    if (!mf_valid(m, old, x, y, z, d)) return -1;
    int f = mf_faces(m, old), k;
    if (f >= 0) k = f;
    else if (mf_water_src(m, old)) k = 64;
    else k = 0;
    return m->st[k | (1 << d)];
}
static int mf_can_replace(const MF *m, int sx, int sy, int sz, int x, int y, int z, int d, int old) {
    if (m->sculk) {
        int nb = mf_at(m, x, y, z, d);
        if (mf_ok(m, nb) && m->k1[nb]) return 0;
        if (abs(sx - x) + abs(sy - y) + abs(sz - z) == 2 && mf_sturdy(m, mf_at(m, sx, sy, sz, d ^ 1), d)) return 0;
        int fl = mf_ok(m, old) ? (m->vm->fluid[old] & 3) : 0;
        if (fl != 0 && fl != 1) return 0;
        if (mf_ok(m, old) && m->fire[old]) return 0;
        if (st_flags(m->vm->L, old) & F_REPLACEABLE) return 1;
    }
    return mf_is_air(m, old) || mf_faces(m, old) >= 0 || (mf_water_block(m, old) && mf_ok(m, old) && (m->vm->fluid[old] & 4));
}
static int mf_spread_face_dir(MF *m, int s, int x, int y, int z, int start, int sdir) {
    if (MF_AXIS[sdir] == MF_AXIS[start]) return 0;
    int other = m->sculk && !(mf_ok(m, s) && m->vm->block[s] == m->block);
    if (!(other || (mf_has_face(m, s, start) && !mf_has_face(m, s, sdir)))) return 0;
    for (int t = 0; t < m->ntypes; t++) {
        int px = x, py = y, pz = z, face;
        if (t == 0) face = sdir;
        else if (t == 1) { px += MF_D[sdir][0]; py += MF_D[sdir][1]; pz += MF_D[sdir][2]; face = start; }
        else {
            px += MF_D[sdir][0] + MF_D[start][0]; py += MF_D[sdir][1] + MF_D[start][1]; pz += MF_D[sdir][2] + MF_D[start][2];
            face = sdir ^ 1;
        }
        int old = lv_get(m->vm->L, px, py, pz);
        if (!(mf_can_replace(m, x, y, z, px, py, pz, face, old) && mf_valid(m, old, px, py, pz, face))) continue;
        int st = mf_state_for(m, lv_get(m->vm->L, px, py, pz), px, py, pz, face);
        if (st < 0) return 0;
        return lv_set(m->vm, px, py, pz, st);
    }
    return 0;
}
static int mf_spread_all(MF *m, int s, int x, int y, int z) {
    int n = 0;
    int other = m->sculk && !(mf_ok(m, s) && m->vm->block[s] == m->block);
    for (int face = 0; face < 6; face++) {
        if (!(other || mf_has_face(m, s, face))) continue;
        for (int sdir = 0; sdir < 6; sdir++)
            if (mf_spread_face_dir(m, s, x, y, z, face, sdir)) n++;
    }
    return n;
}
static void mf_shuffle(int *a, int n, Xr *r) {
    for (int i = n; i > 1; i--) { int j = xr_int(r, i); int t = a[i - 1]; a[i - 1] = a[j]; a[j] = t; }
}
static int mf_place_if(MF *m, const uint8_t *on, Xr *r, int x, int y, int z, int old, const int *dirs, int nd, float chance) {
    for (int i = 0; i < nd; i++) {
        int d = dirs[i];
        int nb = mf_at(m, x, y, z, d);
        if (!(mf_ok(m, nb) && on[nb])) continue;
        int st = mf_state_for(m, old, x, y, z, d);
        if (st < 0) return 0;
        lv_set(m->vm, x, y, z, st);
        if (xr_float(r) < chance) {
            int all[6] = {0, 1, 2, 3, 4, 5};
            mf_shuffle(all, 6, r);
            for (int k = 0; k < 6; k++)
                if (mf_spread_face_dir(m, st, x, y, z, d, all[k])) break;
        }
        return 1;
    }
    return 0;
}
/* multiface_growth: [CF_MULTIFACE, on_bm, nvalid, v0..v5, search_range, chance_f, block, sculk, k1_bm, fire_bm,
   st[128]] */
static int multiface_growth(VM *vm, const int32_t *p, Xr *r, int x, int y, int z) {
    MF m = {vm, p + 15, p[11], p[12], 3, vm->block[vm->water],
            vm->bm + (size_t)p[13] * vm->cap, vm->bm + (size_t)p[14] * vm->cap};
    const uint8_t *on = vm->bm + (size_t)p[1] * vm->cap;
    int nv = p[2], range = p[9];
    float chance; memcpy(&chance, &p[10], 4);
    int old = lv_get(vm->L, x, y, z);
    if (!(mf_is_air(&m, old) || mf_water_block(&m, old))) return 0;
    int search[6];
    for (int i = 0; i < nv; i++) search[i] = p[3 + i];
    mf_shuffle(search, nv, r);
    if (mf_place_if(&m, on, r, x, y, z, old, search, nv, chance)) return 1;
    for (int i = 0; i < nv; i++) {
        int sd = search[i], dirs[6], nd = 0;
        for (int k = 0; k < nv; k++) if (p[3 + k] != (sd ^ 1)) dirs[nd++] = p[3 + k];
        mf_shuffle(dirs, nd, r);
        int px = x + MF_D[sd][0], py = y + MF_D[sd][1], pz = z + MF_D[sd][2];
        for (int k = 0; k < range; k++) {
            int s = lv_get(vm->L, px, py, pz);
            if (!(mf_is_air(&m, s) || mf_water_block(&m, s)) && mf_faces(&m, s) < 0) break;
            if (mf_place_if(&m, on, r, px, py, pz, s, dirs, nd, chance)) return 1;
        }
    }
    return 0;
}

/* ── (04/12) sculk_patch: SculkSpreader at world generation (deco_cave._Spreader / sculk_patch), line for line.
   [CF_SCULK, charges, amount, attempts, growth_rounds, spread_rounds, extra_ip, catalyst_f, has_catalyst, v263,
    repl_wg_bm, repl_any_bm, k1_bm, fire_bm, vein_block, sculk_block, sensor_block, shrieker_block, sculk, sensor,
    shrieker (can_summon), catalyst, water, air, vein st[128]] ── */
typedef struct { int x, y, z, charge, update_delay, decay_delay, facings; } SCur;    // facings -1: none yet
typedef struct {
    VM *vm; Xr *r; const int32_t *p; MF vein, same;
    int ox, oy, oz, v263;
    SCur c[32]; int nc;
    const uint8_t *repl, *repl_any;
} SK;
static const int SK_NC[18][3] = {
    {0,-1,-1},{-1,0,-1},{0,0,-1},{1,0,-1},{0,1,-1},
    {-1,-1,0},{0,-1,0},{1,-1,0},{-1,0,0},{1,0,0},{-1,1,0},{0,1,0},{1,1,0},
    {0,-1,1},{-1,0,1},{0,0,1},{1,0,1},{0,1,1}};
enum { SB_NONE = 0, SB_SCULK, SB_VEIN };
static inline int sk_blk(const SK *k, int s) { return (s >= 0 && s < k->vm->cap) ? k->vm->block[s] : -1; }
static inline int sk_beh(const SK *k, int s) {
    int b = sk_blk(k, s);
    return b == k->p[15] ? SB_SCULK : b == k->p[14] ? SB_VEIN : SB_NONE;
}
static inline int sk_fluid(const SK *k, int s) { return (s >= 0 && s < k->vm->cap) ? (k->vm->fluid[s] & 3) : 0; }
static void sk_discharged(SK *k, int b, int st, int x, int y, int z) {
    if (b != SB_VEIN) return;
    W3Level *L = k->vm->L;
    int f = mf_faces(&k->vein, st);
    if (f < 0) f = 0;
    int fl = f & 63, wl = f & 64;
    for (int d = 0; d < 6; d++)
        if ((fl >> d & 1) && sk_blk(k, mf_at(&k->vein, x, y, z, d)) == k->p[15]) fl &= ~(1 << d);
    int ns;
    if (!fl) ns = sk_fluid(k, lv_get(L, x, y, z)) != 0 ? k->p[22] : k->p[23];
    else ns = k->vein.st[wl | fl];
    lv_set(k->vm, x, y, z, ns);
}
static int sk_regrow(SK *k, int x, int y, int z, int existing, int faces) {
    int fl = 0, any = 0;
    for (int d = 0; d < 6; d++) {
        if (!(faces >> d & 1)) continue;
        if (!mf_can_attach(&k->vein, x, y, z, d)) continue;
        fl |= 1 << d; any = 1;
    }
    if (!any) return 0;
    int wl = sk_fluid(k, existing) != 0 ? 64 : 0;
    lv_set(k->vm, x, y, z, k->vein.st[wl | fl]);
    return 1;
}
static int sk_spread_vein(SK *k, int b, int x, int y, int z, int st, int facings) {
    W3Level *L = k->vm->L;
    if (b == SB_NONE) {
        if (facings < 0) return mf_spread_all(&k->same, lv_get(L, x, y, z), x, y, z) > 0;
        if (facings) {
            if ((st_flags(L, st) & F_AIR) || sk_fluid(k, st) == 1) return sk_regrow(k, x, y, z, st, facings);
            return 0;
        }
    }
    return mf_spread_all(&k->vein, st, x, y, z) > 0;
}
static int sk_place_sculk(SK *k, int x, int y, int z) {
    W3Level *L = k->vm->L;
    int st = lv_get(L, x, y, z);
    int all[6] = {0, 1, 2, 3, 4, 5};
    mf_shuffle(all, 6, k->r);
    for (int i = 0; i < 6; i++) {
        int sup = all[i];
        if (!mf_has_face(&k->vein, st, sup)) continue;
        int sx = x + MF_D[sup][0], sy = y + MF_D[sup][1], sz = z + MF_D[sup][2];
        int t = lv_get(L, sx, sy, sz);
        if (!(t >= 0 && t < k->vm->cap && k->repl[t])) continue;
        lv_set(k->vm, sx, sy, sz, k->p[18]);
        mf_spread_all(&k->vein, k->p[18], sx, sy, sz);
        int skip = sup ^ 1;
        for (int d = 0; d < 6; d++) {
            if (d == skip) continue;
            int vx = sx + MF_D[d][0], vy = sy + MF_D[d][1], vz = sz + MF_D[d][2];
            int pv = lv_get(L, vx, vy, vz);
            if (sk_blk(k, pv) == k->p[14]) sk_discharged(k, SB_VEIN, pv, vx, vy, vz);
        }
        return 1;
    }
    return 0;
}
static int sk_can_place_growth(SK *k, int x, int y, int z) {
    W3Level *L = k->vm->L;
    int above = lv_get(L, x, y + 1, z);
    if (!((st_flags(L, above) & F_AIR) || sk_blk(k, above) == k->vein.water_block)) return 0;
    int n = 0;
    for (int zz = z - 4; zz <= z + 4; zz++)
        for (int yy = y; yy <= y + 2; yy++)
            for (int xx = x - 4; xx <= x + 4; xx++) {
                int b = sk_blk(k, lv_get(L, xx, yy, zz));
                if (b == k->p[16] || b == k->p[17]) { if (++n > 2) return 0; }
            }
    return 1;
}
static int sk_decay_penalty(int d2, int charge) {
    const int r = 1;
    float sd = (float)sqrt((double)d2);
    float a = sd - (float)r;
    float outer = a * a;
    int max_reach = (24 - r) * (24 - r);
    float fac = outer / (float)max_reach;
    if (fac > 1.0f) fac = 1.0f;
    int v = (int)(((float)charge * fac) * 0.5f);
    return v > 1 ? v : 1;
}
static int sk_use_charge(SK *k, int b, SCur *c, int veins) {
    Xr *r = k->r;
    if (b == SB_NONE) return c->decay_delay > 0 ? c->charge : 0;
    if (b == SB_VEIN) {
        if (veins && sk_place_sculk(k, c->x, c->y, c->z)) return c->charge - 1;
        return xr_int(r, 5) == 0 ? (int)floorf((float)c->charge * 0.5f) : c->charge;
    }
    int charge = c->charge;
    if (charge == 0 || xr_int(r, 5) != 0) return charge;
    int dx = c->x - k->ox, dy = c->y - k->oy, dz = c->z - k->oz, d2 = dx * dx + dy * dy + dz * dz;
    int close = d2 < 1;
    if (close || !sk_can_place_growth(k, c->x, c->y, c->z)) {
        if (xr_int(r, 10) != 0) return charge;
        return charge - (close ? 1 : sk_decay_penalty(d2, charge));
    }
    if (xr_int(r, 50) < charge) {
        int g = xr_int(r, 11) == 0 ? k->p[20] : k->p[19];
        int gs = lv_get(k->vm->L, c->x, c->y + 1, c->z);
        if (g >= 0 && g < k->vm->cap && k->vm->wl_t[g] >= 0 && sk_fluid(k, gs) != 0) g = k->vm->wl_t[g];
        lv_set(k->vm, c->x, c->y + 1, c->z, g);
    }
    return charge - 50 > 0 ? charge - 50 : 0;
}
static int sk_has_substrate(SK *k, int s, int x, int y, int z) {
    if (sk_blk(k, s) != k->p[14]) return 0;
    for (int d = 0; d < 6; d++) {
        if (!mf_has_face(&k->vein, s, d)) continue;
        int t = mf_at(&k->vein, x, y, z, d);
        if (t >= 0 && t < k->vm->cap && k->repl_any[t]) return 1;
    }
    return 0;
}
static int sk_unobstructed(SK *k, int ax, int ay, int az, int bx, int by, int bz) {
    int dx = bx - ax, dy = by - ay, dz = bz - az;
    if (abs(dx) + abs(dy) + abs(dz) == 1) return 1;
    int ddx = dx < 0 ? 4 : 5, ddy = dy < 0 ? 0 : 1, ddz = dz < 0 ? 2 : 3;
    #define SK_FREE(d) (!mf_sturdy(&k->vein, mf_at(&k->vein, ax, ay, az, d), (d) ^ 1))
    int res;
    if (dx == 0) res = SK_FREE(ddy) || SK_FREE(ddz);
    else if (dy == 0) res = SK_FREE(ddx) || SK_FREE(ddz);
    else res = SK_FREE(ddx) || SK_FREE(ddy);
    #undef SK_FREE
    return res;
}
static int sk_movement(SK *k, int x, int y, int z, int *ox, int *oy, int *oz) {
    W3Level *L = k->vm->L;
    int ord[18];
    for (int i = 0; i < 18; i++) ord[i] = i;
    mf_shuffle(ord, 18, k->r);
    int rx = x, ry = y, rz = z;
    for (int i = 0; i < 18; i++) {
        const int *o = SK_NC[ord[i]];
        int nx = x + o[0], ny = y + o[1], nz = z + o[2];
        if (k->v263 && (k->ox - nx) * (k->ox - nx) + (k->oz - nz) * (k->oz - nz) > 144) continue;
        int t = lv_get(L, nx, ny, nz);
        if (sk_beh(k, t) == SB_NONE || !sk_unobstructed(k, x, y, z, nx, ny, nz)) continue;
        rx = nx; ry = ny; rz = nz;
        if (!sk_has_substrate(k, t, nx, ny, nz)) continue;
        break;
    }
    if (rx == x && ry == y && rz == z) return 0;
    *ox = rx; *oy = ry; *oz = rz;
    return 1;
}
static void sk_update(SK *k, SCur *c, int veins) {
    W3Level *L = k->vm->L;
    if (c->charge <= 0) return;
    if (c->update_delay > 0) { c->update_delay--; return; }
    int st = lv_get(L, c->x, c->y, c->z), b = sk_beh(k, st);
    if (veins && sk_spread_vein(k, b, c->x, c->y, c->z, st, c->facings)) {
        if (b != SB_SCULK) { st = lv_get(L, c->x, c->y, c->z); b = sk_beh(k, st); }
    }
    c->charge = sk_use_charge(k, b, c, veins);
    if (c->charge <= 0) { sk_discharged(k, b, st, c->x, c->y, c->z); return; }
    int tx, ty, tz;
    if (sk_movement(k, c->x, c->y, c->z, &tx, &ty, &tz)) {
        sk_discharged(k, b, st, c->x, c->y, c->z);
        c->x = tx; c->y = ty; c->z = tz;
        if (!k->v263) {
            int dx = tx - k->ox, dz = tz - k->oz;
            if (!((double)(dx * dx + dz * dz) < 225.0)) { c->charge = 0; return; }
        }
        st = lv_get(L, tx, ty, tz);
    } else if (k->v263) {
        sk_discharged(k, b, st, c->x, c->y, c->z);
        c->charge = 0;
        return;
    }
    int bb = sk_beh(k, st);
    if (bb != SB_NONE) { int f = mf_faces(&k->vein, st); c->facings = f >= 0 ? (f & 63) : 0; }
    c->decay_delay = b == SB_NONE ? (c->decay_delay - 1 > 0 ? c->decay_delay - 1 : 0) : 1;
    c->update_delay = 1;
}
static int sculk_patch(VM *vm, const int32_t *p, Xr *r, int x, int y, int z) {
    W3Level *L = vm->L;
    SK k;
    memset(&k, 0, sizeof k);
    k.vm = vm; k.r = r; k.p = p; k.ox = x; k.oy = y; k.oz = z; k.v263 = p[9];
    k.repl = vm->bm + (size_t)p[10] * vm->cap; k.repl_any = vm->bm + (size_t)p[11] * vm->cap;
    MF v = {vm, p + 24, p[14], 1, 3, vm->block[vm->water], vm->bm + (size_t)p[12] * vm->cap, vm->bm + (size_t)p[13] * vm->cap};
    k.vein = v; k.same = v; k.same.ntypes = 1;
    int st = lv_get(L, x, y, z), ok;
    if (sk_beh(&k, st) != SB_NONE) ok = 1;
    else if ((st_flags(L, st) & F_AIR) || (sk_blk(&k, st) == k.vein.water_block && (vm->fluid[st] & 4))) {
        ok = 0;
        for (int d = 0; d < 6 && !ok; d++) if (st_flags(L, mf_at(&k.vein, x, y, z, d)) & F_FULL) ok = 1;
    } else ok = 0;
    if (!ok) return 0;
    int charges = p[1], amount = p[2], attempts = p[3], rounds = p[4] + p[5];
    for (int ri = 0; ri < rounds; ri++) {
        for (int i = 0; i < charges; i++) {
            int ch = amount;
            while (ch > 0) {
                int c = ch < 1000 ? ch : 1000;
                if (k.nc < 32) { SCur cu = {x, y, z, c, 0, 1, -1}; k.c[k.nc++] = cu; }
                ch -= c;
            }
        }
        int veins = ri < p[5];
        for (int a = 0; a < attempts; a++) {
            if (!k.nc) continue;
            int keep = 0;
            for (int i = 0; i < k.nc; i++) {
                SCur *c = &k.c[i];
                int dx = abs(c->x - x), dy = abs(c->y - y), dz = abs(c->z - z);
                int m = dx > dy ? dx : dy; if (dz > m) m = dz;
                if (m > 1024) continue;
                sk_update(&k, c, veins);
                if (c->charge <= 0) continue;
                k.c[keep++] = *c;
            }
            k.nc = keep;
        }
        k.nc = 0;
    }
    if (!p[8]) return 1;
    float cat; memcpy(&cat, &p[7], 4);
    if (xr_float(r) <= cat && (st_flags(L, lv_get(L, x, y - 1, z)) & F_FULL)) lv_set(vm, x, y, z, p[21]);
    int n = ip_eval(vm, p[6], r);
    for (int i = 0; i < n; i++) {
        int cx = x + xr_int(r, 5) - 2;
        int cz = z + xr_int(r, 5) - 2;
        if (!(st_flags(L, lv_get(L, cx, y, cz)) & F_AIR) || !mf_sturdy(&k.vein, lv_get(L, cx, y - 1, cz), 1)) continue;
        lv_set(vm, cx, y, cz, p[20]);
    }
    return 1;
}

/* ── (04/12) pointed dripstone (deco_cave.speleothem / _grow_speleothem / _place_base), line for line.
   [CF_POINTED, base_block, repl_bm, taller_f, dirc_f, r2_f, r3_f, base_state, water_block,
    st[tip (0 down, 1 up) * 10 + thickness (tip_merge, tip, frustum, middle, base) * 2 + waterlogged]] ── */
static inline int pd_blk(const VM *vm, int s) { return (s >= 0 && s < vm->cap) ? vm->block[s] : -1; }
static inline int pd_is_base(const VM *vm, const int32_t *p, int s) {
    return pd_blk(vm, s) == p[1] || (s >= 0 && s < vm->cap && vm->bm[(size_t)p[2] * vm->cap + s]);
}
static void pd_place_base(VM *vm, const int32_t *p, int x, int y, int z) {
    int s = lv_get(vm->L, x, y, z);
    if (s >= 0 && s < vm->cap && vm->bm[(size_t)p[2] * vm->cap + s]) lv_set(vm, x, y, z, p[7]);
}
static void pd_grow_at(VM *vm, const int32_t *p, int x, int y, int z, int tip, int height, int merged, const int32_t *att) {
    int td = tip == 1 ? 1 : -1;
    if (!pd_is_base(vm, p, lv_get(vm->L, x, y - td, z))) return;
    int col[400], n = 0;
    if (height >= 3) { col[n++] = 4; for (int i = 0; i < height - 3 && n < 398; i++) col[n++] = 3; }
    if (height >= 2) col[n++] = 2;
    if (height >= 1) col[n++] = merged ? 0 : 1;
    for (int i = 0; i < n; i++) {
        int cur = lv_get(vm->L, x, y, z);
        int wl = (cur >= 0 && cur < vm->cap && (vm->fluid[cur] & 3) == 1) ? 1 : 0;
        lv_set(vm, x, y, z, (i == 0 && att ? att : p + 9)[tip * 10 + col[i] * 2 + wl]);
        y += td;
    }
}
static void pd_grow(VM *vm, const int32_t *p, int x, int y, int z, int tip, int height, int merged) {
    pd_grow_at(vm, p, x, y, z, tip, height, merged, NULL);
}
static int pointed_dripstone(VM *vm, const int32_t *p, Xr *r, int x, int y, int z) {
    W3Level *L = vm->L;
    float taller, dirc, r2, r3;
    memcpy(&taller, &p[3], 4); memcpy(&dirc, &p[4], 4); memcpy(&r2, &p[5], 4); memcpy(&r3, &p[6], 4);
    int above = pd_is_base(vm, p, lv_get(L, x, y + 1, z)), below = pd_is_base(vm, p, lv_get(L, x, y - 1, z)), tip;
    if (above && below) tip = xr_next(r, 1) != 0 ? 0 : 1;
    else if (above) tip = 0;
    else if (below) tip = 1;
    else return 0;
    int td = tip == 1 ? 1 : -1;
    int rx = x, ry = y - td, rz = z;
    pd_place_base(vm, p, rx, ry, rz);
    static const int HZ[4] = {2, 5, 3, 4};            // north, east, south, west
    for (int i = 0; i < 4; i++) {
        if (xr_float(r) > dirc) continue;
        int d = HZ[i];
        int x1 = rx + MF_D[d][0], y1 = ry, z1 = rz + MF_D[d][2];
        pd_place_base(vm, p, x1, y1, z1);
        if (xr_float(r) > r2) continue;
        int d2 = xr_int(r, 6);
        int x2 = x1 + MF_D[d2][0], y2 = y1 + MF_D[d2][1], z2 = z1 + MF_D[d2][2];
        pd_place_base(vm, p, x2, y2, z2);
        if (xr_float(r) > r3) continue;
        int d3 = xr_int(r, 6);
        pd_place_base(vm, p, x2 + MF_D[d3][0], y2 + MF_D[d3][1], z2 + MF_D[d3][2]);
    }
    int h = 1;
    if (xr_float(r) < taller) {
        int s = lv_get(L, x, y + td, z);
        if ((st_flags(L, s) & F_AIR) || pd_blk(vm, s) == p[8]) h = 2;
    }
    pd_grow(vm, p, x, y, z, tip, h, 0);
    return 1;
}

/* (04/12) float providers (deco_core.float_provider) */
static float fp_eval(const VM *vm, int n, Xr *r) {
    const int32_t *p = vm->prog + n;
    float a, b, c, d;
    switch (p[0]) {
    case FP_CONST: memcpy(&a, &p[1], 4); return a;
    case FP_UNIFORM: memcpy(&a, &p[1], 4); memcpy(&b, &p[2], 4); { float k = b - a; float u = xr_float(r) * k; return u + a; }
    case FP_CLAMPED_NORMAL: {
        memcpy(&a, &p[1], 4); memcpy(&b, &p[2], 4); memcpy(&c, &p[3], 4); memcpy(&d, &p[4], 4);
        float g = (float)xr_gaussian(vm, r);
        float t = g * b;
        float v = a + t;
        if (v < c) v = c;
        if (v > d) v = d;
        return v;
    }
    case FP_TRAP: {
        memcpy(&a, &p[1], 4); memcpy(&b, &p[2], 4); memcpy(&c, &p[3], 4);
        float rng = b - a, ps = (rng - c) / 2.0f, pe = rng - ps;
        float u = xr_float(r) * pe;
        float v = a + u;
        float w = xr_float(r) * ps;
        return v + w;
    }
    }
    return 0.0f;
}

/* ── (04/12) speleothem / dripstone cluster (deco_cave.speleothem_cluster), line for line.
   [CF_CLUSTER, pointed node, height_ip, wetness_fp, density_fp, radius_ip, thickness_ip, search range, hdiff, hdev,
    chance_max_f, edge, center, base_stone_bm, lava_block, water_state, pointed_block,
    (22/12) mode (-1: up to 26.3; 26.4: 0 floor and ceiling, 1 floor only, 2 ceiling only), water allowed,
    attached states (0 or 1, then the 20 states of the column's first block)] ── */
static inline int cl_eow(const VM *vm, const int32_t *pp, int s) {     // _empty_or_water
    return (st_flags(vm->L, s) & F_AIR) || pd_blk(vm, s) == pp[8];
}
static inline int cl_in(const VM *vm, const int32_t *pp, int s, int water) {     /* canPlaceAt */
    return water ? cl_eow(vm, pp, s) : (st_flags(vm->L, s) & F_AIR) != 0;
}
static int cl_room(const VM *vm, const int32_t *pp, int x, int y, int z, int d, int want, int water) {
    int n = 0;                                                                  /* getAvailableSpeleothemHeight */
    while (n < want && cl_in(vm, pp, lv_get(vm->L, x, y, z), water)) { n++; y += d; }
    return n;
}
static int cl_scan(const VM *vm, const int32_t *pp, int x, int y, int z, int rng, int d, int *out, int water) {
    int i = 1;
    while (i < rng && cl_in(vm, pp, lv_get(vm->L, x, y, z), water)) { y += d; i++; }
    if (!cl_eow(vm, pp, lv_get(vm->L, x, y, z))) { *out = y; return 1; }
    return 0;
}
static int cl_adj_water(const VM *vm, const int32_t *c, int s) {
    return (s >= 0 && s < vm->cap && vm->bm[(size_t)c[13] * vm->cap + s]) || (s >= 0 && s < vm->cap && (vm->fluid[s] & 3) == 1);
}
static int cl_can_pool(const VM *vm, const int32_t *c, const int32_t *pp, int x, int y, int z) {
    W3Level *L = vm->L;
    int s = lv_get(L, x, y, z), b = pd_blk(vm, s);
    if (b == pp[8] || b == pp[1] || b == c[16]) return 0;
    int a = lv_get(L, x, y + 1, z);
    if (a >= 0 && a < vm->cap && (vm->fluid[a] & 3) == 1) return 0;
    static const int HZ[4] = {2, 5, 3, 4};
    for (int i = 0; i < 4; i++)
        if (!cl_adj_water(vm, c, lv_get(L, x + MF_D[HZ[i]][0], y, z + MF_D[HZ[i]][2]))) return 0;
    return cl_adj_water(vm, c, lv_get(L, x, y - 1, z));
}
static void cl_replace_base(VM *vm, const int32_t *pp, int x, int y, int z, int n, int d) {
    for (int i = 0; i < n; i++) {
        int s = lv_get(vm->L, x, y, z);
        if (!(s >= 0 && s < vm->cap && vm->bm[(size_t)pp[2] * vm->cap + s])) return;
        lv_set(vm, x, y, z, pp[7]);
        y += d;
    }
}
static int cl_sp_height(VM *vm, const int32_t *c, Xr *r, float dens, int dx, int dz, int maxh) {
    if (xr_float(r) > dens) return 0;
    int dist = abs(dx) + abs(dz);
    double t = dist / (double)c[12];
    double half = maxh / 2.0;
    double m = t < 0.0 ? half : t > 1.0 ? 0.0 : half + t * (0.0 - half);
    float mean = (float)m;
    float g = (float)xr_gaussian(vm, r);
    float u = g * (float)c[9];
    float v = mean + u;
    if (v < 0.0f) v = 0.0f;
    if (v > (float)maxh) v = (float)maxh;
    return (int)v;
}
static int speleothem_cluster(VM *vm, const int32_t *c, Xr *r, int x, int y, int z) {
    W3Level *L = vm->L;
    const int32_t *pp = vm->prog + c[1];
    if (!cl_eow(vm, pp, lv_get(L, x, y, z))) return 0;
    int height = ip_eval(vm, c[2], r);
    float wet = fp_eval(vm, c[3], r);
    float dens = fp_eval(vm, c[4], r);
    int xr = ip_eval(vm, c[5], r), zr = ip_eval(vm, c[5], r);
    int rng = c[7], hdiff = c[8], mode = c[17], water = c[18];
    const int32_t *att = c[19] ? c + 20 : NULL;
    float cmax; memcpy(&cmax, &c[10], 4);
    for (int dx = -xr; dx <= xr; dx++)
        for (int dz = -zr; dz <= zr; dz++) {
            int a1 = xr - abs(dx), a2 = zr - abs(dz), de = a1 < a2 ? a1 : a2;
            float t = (float)de / (float)c[11];
            float chf;
            if (t < 0.0f) chf = cmax;
            else if (t > 1.0f) chf = 1.0f;
            else { float k = 1.0f - cmax; float u = t * k; chf = cmax + u; }
            double chance = (double)chf;
            int px = x + dx, pz = z + dz;
            if (!cl_in(vm, pp, lv_get(L, px, y, pz), water)) continue;
            int ceil, floor_;
            int hc = cl_scan(vm, pp, px, y, pz, rng, 1, &ceil, water);
            int hf = cl_scan(vm, pp, px, y, pz, rng, -1, &floor_, water);
            int room = height;                               /* getMaxHeightForThisColumn */
            if (mode > 0 && hc && hf && ceil - floor_ - 1 < room) room = ceil - floor_ - 1;
            if (mode == 1) hc = 0;
            if (mode == 2) hf = 0;
            if (!hc && !hf) continue;
            int want_pool = xr_float(r) < wet;
            int hcf = hf, cfloor = floor_;
            if (want_pool && hf && cl_can_pool(vm, c, pp, px, floor_, pz)) {
                cfloor = floor_ - 1;
                lv_set(vm, px, floor_, pz, c[15]);
            }
            int want_ct = xr_double(r) < chance, ct_h, gm_h;
            if (hc && want_ct && pd_blk(vm, lv_get(L, px, ceil, pz)) != c[14]) {
                cl_replace_base(vm, pp, px, ceil, pz, ip_eval(vm, c[6], r), 1);
                int mh = hcf ? (height < ceil - cfloor ? height : ceil - cfloor) : room;
                ct_h = cl_sp_height(vm, c, r, dens, dx, dz, mh);
            } else ct_h = 0;
            int want_gm = xr_double(r) < chance;
            if (hcf && want_gm && pd_blk(vm, lv_get(L, px, cfloor, pz)) != c[14]) {
                cl_replace_base(vm, pp, px, cfloor, pz, ip_eval(vm, c[6], r), -1);
                if (hc) { int v = ct_h + (xr_int(r, 2 * hdiff + 1) - hdiff); gm_h = v > 0 ? v : 0; }
                else gm_h = cl_sp_height(vm, c, r, dens, dx, dz, room);
            } else gm_h = 0;
            int a_ct, a_gm;
            if (hc && hcf && ceil - ct_h <= cfloor + gm_h) {
                int lo = ceil - ct_h > cfloor + 1 ? ceil - ct_h : cfloor + 1;
                int hi = cfloor + gm_h < ceil - 1 ? cfloor + gm_h : ceil - 1;
                int bottom = xr_int(r, (hi + 1) - lo + 1) + lo;
                a_ct = ceil - bottom;
                a_gm = bottom - 1 - cfloor;
            } else { a_ct = ct_h; a_gm = gm_h; }
            if (mode >= 0 && hc) a_ct = cl_room(vm, pp, px, ceil - 1, pz, -1, a_ct, water);
            if (mode >= 0 && hcf) a_gm = cl_room(vm, pp, px, cfloor + 1, pz, 1, a_gm, water);
            int nb = xr_next(r, 1) != 0;
            int merge = nb && a_ct > 0 && a_gm > 0 && hc && hcf && a_ct + a_gm == ceil - cfloor - 1;
            if (hc) pd_grow_at(vm, pp, px, ceil - 1, pz, 0, a_ct, merge, att);
            if (hcf) pd_grow_at(vm, pp, px, cfloor + 1, pz, 1, a_gm, merge, att);
        }
    return 1;
}

/* ── (22/12) 26.4: the ice crevasse (deco_cave.crevasse = CrevasseFeature), line for line.
   [CF_CREVASSE, carve_depth_ip, fill_depth_ip, max_length, max_width, min_footprint, cursor range, column range,
    tapering_f, turn_factor_f, twistiness_f, carvable_bm, barrier_bm, fill_sp, surface_sp] ── */
#define CRV_R 24                                    /* the branches stay within max_length / 2 + max_width of it */
#define CRV_W (2 * CRV_R + 1)
typedef struct { int y, bottom, orig; char on, keep; } CrvCol;
static int crv_bm(const VM *vm, int row, int s) { return s >= 0 && s < vm->cap && vm->bm[(size_t)row * vm->cap + s]; }
static int crv_surface(const VM *vm, const int32_t *p, int x, int cy, int z, int range, int *sy, int *ss) {
    W3Level *L = vm->L;
    int y = cy + range / 2, lo = y - range;
    if (lo < MIN_Y) lo = MIN_Y;
    int above = st_flags(L, lv_get(L, x, y + 1, z)) & F_AIR;
    for (; y >= lo; y--) {
        int s = lv_get(L, x, y, z);
        if (above && crv_bm(vm, p[11], s)) { *sy = y; *ss = s; return 1; }
        above = st_flags(L, s) & F_AIR;
    }
    return 0;
}
static CrvCol *crv_at(CrvCol *c, int dx, int dz) {
    if (dx < -CRV_R || dx > CRV_R || dz < -CRV_R || dz > CRV_R) return NULL;
    c += (dx + CRV_R) * CRV_W + dz + CRV_R;
    return c->on ? c : NULL;
}
static int crv_steep(CrvCol *c, int dx, int dz) {
    CrvCol *a = crv_at(c, dx, dz);
    for (int i = 0; i < 4; i++) {
        CrvCol *n = crv_at(c, dx + MF_D[2 + i][0], dz + MF_D[2 + i][2]);
        if (n && abs(a->y - n->y) > 1) return 1;
    }
    return 0;
}
static int crevasse(VM *vm, const int32_t *p, Xr *r, int x, int y, int z) {
    W3Level *L = vm->L;
    int carve = ip_eval(vm, p[1], r);
    if (y <= MIN_Y + carve) return 0;
    int blen = p[3] / 2, n = 0;
    float yaw0 = xr_float(r) * ((float)3.14159265358979323846 * 2.0f);
    int fill = ip_eval(vm, p[2], r);
    float taper, turnf, twist;
    memcpy(&taper, &p[8], 4); memcpy(&turnf, &p[9], 4); memcpy(&twist, &p[10], 4);
    CrvCol *c = (CrvCol *)calloc((size_t)CRV_W * CRV_W, sizeof(CrvCol));
    int16_t (*q)[2] = (int16_t (*)[2])malloc(sizeof(int16_t) * 2 * CRV_W * CRV_W);
    if (!c || !q) { free(c); free(q); return 0; }
    for (int dir = 0; dir < 2; dir++) {
        float yaw = yaw0 + (float)dir * (float)3.14159265358979323846, acc = 0.0f;
        double cx = x, cz = z;
        int py = y;
        for (int st = 0; st < blen; st++) {
            cx += cos((double)yaw); cz += sin((double)yaw);      /* (the step first, then the turn: bytecode) */
            float td = (float)xr_gaussian(vm, r), tm = xr_float(r);
            acc *= 0.5f;
            float a = td * tm; a = a * twist; acc += a;
            float b = acc * turnf; yaw += b;
            int bx = (int)floor(cx), bz = (int)floor(cz), sy, ss;
            if (!crv_surface(vm, p, bx, py, bz, p[6], &sy, &ss)) continue;
            float pr = (float)st / (float)blen, tk = pr * taper; tk = 1.0f - tk;
            float rad = (float)p[4] * 0.5f; rad = rad * tk; if (rad < 0.5f) rad = 0.5f;
            float r2 = rad * rad, dp = (float)carve * tk;
            int md = (int)dp, er = ceil_f(rad);
            if (md < 1) md = 1;
            for (int xx = bx - er; xx <= bx + er; xx++)
                for (int zz = bz - er; zz <= bz + er; zz++) {
                    float fx = (float)(xx - bx), fz = (float)(zz - bz), fa = fx * fx, fb = fz * fz;
                    int gx = xx - x, gz = zz - z, cy, cs, d = 1;
                    if (fa + fb > r2 || gx < -CRV_R || gx > CRV_R || gz < -CRV_R || gz > CRV_R || crv_at(c, gx, gz)) continue;
                    if (!crv_surface(vm, p, xx, sy, zz, p[7], &cy, &cs)) continue;
                    while (d < md && crv_bm(vm, p[11], lv_get(L, xx, cy - d, zz))) d++;
                    CrvCol *k = c + (gx + CRV_R) * CRV_W + gz + CRV_R;
                    k->on = 1; k->y = cy; k->bottom = cy - (d - 1); k->orig = cs;
                }
            py = sy;
        }
    }
    if (crv_at(c, 0, 0) && !crv_steep(c, 0, 0)) {            /* the columns joined to the start by small steps */
        q[0][0] = q[0][1] = 0; n = 1; crv_at(c, 0, 0)->keep = 1;
        for (int i = 0; i < n; i++)
            for (int d = 0; d < 4; d++) {
                int gx = q[i][0] + MF_D[2 + d][0], gz = q[i][1] + MF_D[2 + d][2];
                CrvCol *k = crv_at(c, gx, gz);
                if (!k || k->keep || crv_steep(c, gx, gz)) continue;
                k->keep = 1; q[n][0] = (int16_t)gx; q[n][1] = (int16_t)gz; n++;
            }
    }
    if (n < p[5]) { free(c); free(q); return 0; }
    int low = INT32_MAX;
    for (int i = 0; i < CRV_W * CRV_W; i++) { c[i].on = c[i].keep; if (c[i].on && c[i].y < low) low = c[i].y; }
    int level = y - fill < low - 1 ? y - fill : low - 1;
    static const int HZ[4] = {2, 5, 3, 4};
    for (int i = 0; i < CRV_W * CRV_W; i++) {                /* sorted: x, then z */
        if (!c[i].on) continue;
        int gx = i / CRV_W - CRV_R, gz = i % CRV_W - CRV_R, wx = x + gx, wz = z + gz, done = 0;
        for (int yy = c[i].y; yy >= c[i].bottom; yy--) {
            int fs = sp_eval(vm, p[13], r, wx, yy, wz, 0), wet = fs >= 0 && yy <= level, put = wet ? fs : vm->air;
            if (!wet) {
                int open = 0;
                for (int d = 0; d < 4 && !open; d++) {
                    int s = lv_get(L, wx + MF_D[HZ[d]][0], yy, wz + MF_D[HZ[d]][2]);
                    open = s >= 0 && s < vm->cap && (vm->fluid[s] & 3) != 0;
                }
                if (open) break;
            }
            for (int d = 0; d < 4; d++) {
                int ax = MF_D[HZ[d]][0], az = MF_D[HZ[d]][2], s = lv_get(L, wx + ax, yy, wz + az);
                CrvCol *k;
                if (crv_bm(vm, p[12], s)) continue;
                k = crv_at(c, gx + ax, gz + az);
                if (k && yy >= k->bottom && yy <= k->y) continue;
                if (pd_blk(vm, s) == pd_blk(vm, put)) continue;
                lv_set(vm, wx + ax, yy, wz + az, c[i].orig);
            }
            lv_set(vm, wx, yy, wz, put);
            if (wet && yy == c[i].bottom) {
                int s = lv_get(L, wx, yy - 1, wz);
                if (!crv_bm(vm, p[12], s) && pd_blk(vm, s) != pd_blk(vm, put)) lv_set(vm, wx, yy - 1, wz, c[i].orig);
            }
            done = 1;
        }
        if (done) {
            int s = sp_eval(vm, p[14], r, wx, c[i].y, wz, 0);
            if (s >= 0) lv_set(vm, wx, c[i].y, wz, s);
        }
    }
    free(c); free(q);
    return 1;
}

static int place_cf(VM *vm, int n, Xr *r, int x, int y, int z) {
    const int32_t *p = vm->prog + n;
    W3Level *L = vm->L;
    if (!lv_can_write(L, x, y, z)) return 0;
    switch (p[0]) {
    case CF_NONE: return 0;
    case CF_TREE: return tree_place(vm, p, r, x, y, z);
    case CF_VEG_PATCH: return veg_patch(vm, p, r, x, y, z);
    case CF_MULTIFACE: return multiface_growth(vm, p, r, x, y, z);
    case CF_SCULK: return sculk_patch(vm, p, r, x, y, z);
    case CF_POINTED: return pointed_dripstone(vm, p, r, x, y, z);
    case CF_CLUSTER: return speleothem_cluster(vm, p, r, x, y, z);
    case CF_CREVASSE: return crevasse(vm, p, r, x, y, z);
    case CF_PY: {
        uint64_t st[2] = { r->lo, r->hi };
        int res = vm->pyf(p[1], x, y, z, st);
        r->lo = st[0]; r->hi = st[1];
        return res;
    }
    case CF_ORE: case CF_SCATTERED_ORE: {
        int size = p[1], nt = p[3];
        float dc; memcpy(&dc, &p[2], 4);
        const uint8_t *rows[16]; int32_t kind[16], state[16]; float prob[16];
        if (nt > 16) nt = 16;
        for (int t = 0; t < nt; t++) {
            const int32_t *e = p + 4 + 4 * t;
            rows[t] = vm->bm + (size_t)e[0] * vm->cap; kind[t] = e[1]; memcpy(&prob[t], &e[2], 4); state[t] = e[3];
        }
        return ore_core(L, r, x, y, z, size, nt, rows, kind, prob, state, dc, vm->cap, p[0] == CF_SCATTERED_ORE, vm);
    }
    case CF_SIMPLE_BLOCK: {
        int s = sp_eval(vm, p[1], r, x, y, z, 1);
        if (s < 0 || !survives(vm, s, x, y, z)) return 0;
        if (s < vm->cap && vm->lower[s] >= 0) {
            int a = lv_get(L, x, y + 1, z);
            if (!(st_flags(L, a) & F_AIR)) {
                // (03/12) 26.3 (p[2]): or a replaceable block with the same fluid (tall seagrass in water)
                int fa = a < vm->cap ? vm->fluid[a] & 7 : 0, fs = vm->fluid[s] & 7;
                if (!p[2] || !(st_flags(L, a) & F_REPLACEABLE) || fa != fs) return 0;
            }
            int lo = waterlog(vm, vm->lower[s], x, y, z), hi = waterlog(vm, vm->upper[s], x, y + 1, z);
            lv_set(vm, x, y, z, lo);
            lv_set(vm, x, y + 1, z, hi);
        } else lv_set(vm, x, y, z, s);
        return 1;
    }
    case CF_RANDOM_PATCH: {
        int tries = p[1], xz = p[2] + 1, ys = p[3] + 1, k = 0;
        for (int i = 0; i < tries; i++) {
            int dx = xr_int(r, xz); dx -= xr_int(r, xz);
            int dy = xr_int(r, ys); dy -= xr_int(r, ys);
            int dz = xr_int(r, xz); dz -= xr_int(r, xz);
            if (pf_place(vm, p[4], r, x + dx, y + dy, z + dz)) k++;
        }
        return k > 0;
    }
    case CF_BLOCK_COLUMN: {
        int dx = p[1], dy = p[2], dz = p[3], allow = p[4], tip = p[5], nl = p[6];
        int hs[16], tot = 0;
        if (nl > 16) nl = 16;
        for (int i = 0; i < nl; i++) { hs[i] = ip_eval(vm, p[7 + 2 * i], r); tot += hs[i]; }
        if (tot == 0) return 0;
        int nx = x + dx, ny = y + dy, nz = z + dz;
        for (int i = 0; i < tot; i++) {
            if (!pr_eval(vm, allow, nx, ny, nz)) {
                int rem = tot - i;
                for (int k = tip ? 0 : nl - 1; tip ? k < nl : k >= 0; k += tip ? 1 : -1) {
                    if (rem <= 0) break;
                    int t = hs[k] < rem ? hs[k] : rem;
                    hs[k] -= t; rem -= t;
                }
                break;
            }
            nx += dx; ny += dy; nz += dz;
        }
        int cx = x, cy = y, cz = z;
        for (int i = 0; i < nl; i++)
            for (int c = 0; c < hs[i]; c++) {
                lv_set(vm, cx, cy, cz, sp_eval(vm, p[8 + 2 * i], r, cx, cy, cz, 0));
                cx += dx; cy += dy; cz += dz;
            }
        return 1;
    }
    case CF_RANDOM_SELECTOR: {
        int k = p[2];
        for (int i = 0; i < k; i++) {
            float ch; memcpy(&ch, &p[3 + 2 * i], 4);
            if (xr_float(r) < ch) return pf_place(vm, p[4 + 2 * i], r, x, y, z);
        }
        return pf_place(vm, p[1], r, x, y, z);
    }
    case CF_SIMPLE_RANDOM: return pf_place(vm, p[2 + xr_int(r, p[1])], r, x, y, z);
    case CF_RANDOM_BOOL: { int b = xr_next(r, 1) != 0; return pf_place(vm, b ? p[1] : p[2], r, x, y, z); }
    case CF_WEIGHTED: {
        int k = p[1], tot = p[2];
        if (k == 0) return 0;
        int v = xr_int(r, tot), sel = p[4 + 2 * (k - 1)];
        for (int i = 0; i < k; i++) { v -= p[3 + 2 * i]; if (v < 0) { sel = p[4 + 2 * i]; break; } }
        return pf_place(vm, sel, r, x, y, z);
    }
    case CF_SEQUENCE:
        for (int i = 0; i < p[1]; i++) if (!pf_place(vm, p[2 + i], r, x, y, z)) return 0;
        return 1;
    case CF_SEAGRASS: {
        float pr; memcpy(&pr, &p[1], 4);
        int a = x + xr_int(r, 8); a -= xr_int(r, 8);
        int c = z + xr_int(r, 8); c -= xr_int(r, 8);
        int h = lv_h(L, 1, a, c);
        if (!is_water_block(vm, lv_get(L, a, h, c))) return 0;
        int tall = xr_double(r) < (double)pr;
        int s = tall ? p[3] : p[2];
        if (!survives(vm, s, a, h, c)) return 0;
        if (tall) {
            if (is_water_block(vm, lv_get(L, a, h + 1, c))) { lv_set(vm, a, h, c, p[3]); lv_set(vm, a, h + 1, c, p[4]); }
        } else lv_set(vm, a, h, c, s);
        return 1;
    }
    case CF_KELP: {   // [CF_KELP, top_default, body, age20..25]
        int h = lv_h(L, 1, x, z), yy = h, nplaced = 0;
        if (!is_water_block(vm, lv_get(L, x, yy, z))) return 0;
        int top = p[1], body = p[2];
        int ht = 1 + xr_int(r, 10);
        for (int i = 0; i <= ht; i++) {
            if (is_water_block(vm, lv_get(L, x, yy, z)) && is_water_block(vm, lv_get(L, x, yy + 1, z)) && survives(vm, body, x, yy, z)) {
                if (i == ht) { lv_set(vm, x, yy, z, p[3 + xr_int(r, 4)]); nplaced++; }
                else lv_set(vm, x, yy, z, body);
            } else if (i > 0) {
                if (!survives(vm, top, x, yy - 1, z) || blk(vm, lv_get(L, x, yy - 2, z)) == blk(vm, top)) break;
                lv_set(vm, x, yy - 1, z, p[3 + xr_int(r, 4)]);
                nplaced++;
                break;
            }
            yy++;
        }
        return nplaced > 0;
    }
    case CF_SEA_PICKLE: {   // [CF_SEA_PICKLE, count_ip, p1..p4]
        int cnt = ip_eval(vm, p[1], r), k = 0;
        for (int i = 0; i < cnt; i++) {
            int a = x + xr_int(r, 8); a -= xr_int(r, 8);
            int c = z + xr_int(r, 8); c -= xr_int(r, 8);
            int h = lv_h(L, 1, a, c);
            int s = p[2 + xr_int(r, 4)];
            if (!is_water_block(vm, lv_get(L, a, h, c)) || !survives(vm, s, a, h, c)) continue;
            lv_set(vm, a, h, c, s);
            k++;
        }
        return k > 0;
    }
    case CF_SPRING: {   // [CF_SPRING, valid_bm, req_below, rock, hole, state]
        int vb = p[1];
        if (!bm_has(vm, vb, lv_get(L, x, y + 1, z))) return 0;
        if (p[2] && !bm_has(vm, vb, lv_get(L, x, y - 1, z))) return 0;
        int s = lv_get(L, x, y, z);
        if (!(st_flags(L, s) & F_AIR) && !bm_has(vm, vb, s)) return 0;
        static const int nb[5][3] = {{-1,0,0},{1,0,0},{0,0,-1},{0,0,1},{0,-1,0}};
        int rock = 0, hole = 0;
        for (int i = 0; i < 5; i++) {
            int t = lv_get(L, x + nb[i][0], y + nb[i][1], z + nb[i][2]);
            rock += bm_has(vm, vb, t);
            hole += (st_flags(L, t) & F_AIR) != 0;
        }
        if (rock == p[3] && hole == p[4]) { lv_set(vm, x, y, z, p[5]); return 1; }
        return 0;
    }
    case CF_DISK: {   // [CF_DISK, sp, target_pr, half_height, radius_ip]
        int hh = p[3];
        int top = y + hh, bottom = y - hh - 1;
        int rad = ip_eval(vm, p[4], r), any = 0;
        for (int zz = z - rad; zz <= z + rad; zz++)
            for (int xx = x - rad; xx <= x + rad; xx++) {
                if ((xx - x) * (xx - x) + (zz - z) * (zz - z) > rad * rad) continue;
                for (int yy = top; yy > bottom; yy--) {
                    if (!pr_eval(vm, p[2], xx, yy, zz)) continue;
                    int s = sp_eval(vm, p[1], r, xx, yy, zz, 1);
                    if (s < 0) continue;
                    lv_set(vm, xx, yy, zz, s);
                    any = 1;
                }
            }
        return any;
    }
    case CF_VINES: {   // [CF_VINES, up, north, south, west, east]
        if (!(st_flags(L, lv_get(L, x, y, z)) & F_AIR)) return 0;
        static const int d[5][3] = {{0,1,0},{0,0,-1},{0,0,1},{-1,0,0},{1,0,0}};
        for (int i = 0; i < 5; i++)
            if (st_flags(L, lv_get(L, x + d[i][0], y + d[i][1], z + d[i][2])) & F_FULL) { lv_set(vm, x, y, z, p[1 + i]); return 1; }
        return 0;
    }
    case CF_BAMBOO: {   // [CF_BAMBOO, prob_f, podzol_bm, default, trunk, top_large, final_large, top_small, podzol]
        if (!(st_flags(L, lv_get(L, x, y, z)) & F_AIR)) return 0;
        if (!survives(vm, p[3], x, y, z)) return 1;
        float pr; memcpy(&pr, &p[1], 4);
        int h = xr_int(r, 12) + 5;
        if (xr_float(r) < pr) {
            int rad = xr_int(r, 4) + 1;
            for (int xx = x - rad; xx <= x + rad; xx++)
                for (int zz = z - rad; zz <= z + rad; zz++) {
                    if ((xx - x) * (xx - x) + (zz - z) * (zz - z) > rad * rad) continue;
                    int py = lv_h(L, 0, xx, zz) - 1;
                    if (bm_has(vm, p[2], lv_get(L, xx, py, zz))) lv_set(vm, xx, py, zz, p[8]);
                }
        }
        int yy = y;
        for (int i = 0; i < h && (st_flags(L, lv_get(L, x, yy, z)) & F_AIR); i++) { lv_set(vm, x, yy, z, p[4]); yy++; }
        if (yy - y >= 3) { lv_set(vm, x, yy, z, p[6]); lv_set(vm, x, yy - 1, z, p[5]); lv_set(vm, x, yy - 2, z, p[7]); }
        return 1;
    }
    }
    return 0;
}

// ── entry: one top-level placed feature ─────────────────────────────────────
W3_EXPORT int w3_vm_place(VM *vm, W3Level *L, const W3Biomes *B, const uint8_t *biome_ok, uint64_t *rng,
                          int node, int x, int y, int z) {
    vm->L = L;
    vm->biome_ok = biome_ok;
    g_bio = B;
    Xr r = { rng[0], rng[1] };
    int res = pf_place(vm, node, &r, x, y, z);
    rng[0] = r.lo; rng[1] = r.hi;
    return res;
}

// (22/11) several top-level features of a chunk in one call: feature i runs with the random
// setSeed(seeds[i]) (WorldgenRandom.setFeatureSeed done by the caller) and the biome table oks + 256 * okidx[i]
static inline uint64_t mix13(uint64_t z) {
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}
W3_EXPORT void w3_vm_decorate(VM *vm, W3Level *L, const W3Biomes *B, const uint8_t *oks, int n, const int32_t *nodes,
                              const int32_t *okidx, const int64_t *seeds, int x, int y, int z) {
    vm->L = L;
    g_bio = B;
    for (int i = 0; i < n; i++) {
        uint64_t lo = (uint64_t)seeds[i] ^ 0x6A09E667F3BCC909ULL;
        Xr r = { mix13(lo), mix13(lo + 0x9E3779B97F4A7C15ULL) };
        if ((r.lo | r.hi) == 0) { r.lo = 0x9E3779B97F4A7C15ULL; r.hi = 0x6A09E667F3BCC909ULL; }
        vm->biome_ok = oks + (size_t)okidx[i] * 256;
        pf_place(vm, nodes[i], &r, x, y, z);
    }
}

W3_EXPORT int w3_vm_size(void) { return (int)sizeof(VM); }

/* ═══════════════════════════════════════════════════════════════════════════
   (22/11) the mesher's light (world3d_mesh.Mesher.light / _vert_light), same results as the numpy code
   (np.roll wraps around the padded chunk's edges, kept as is).
   ═══════════════════════════════════════════════════════════════════════════ */
#define LI(y, z, x) (((size_t)(y) * D + (z)) * W + (x))
/* (23/12) by rows of bytes (16 cells at a time), a layer whose inputs did not change is left as it is: ~10x faster,
 * the same values. */
static void light_row(uint8_t *b, const uint8_t *a, const uint8_t *n, const uint8_t *s, const uint8_t *lo, const uint8_t *hi,
                      const uint8_t *w, const uint8_t *e, int W) {
    for (int x = 0; x < W; x++) {              /* max of the neighbours - 1 (never below 0), or the cell's own */
        uint8_t m = n[x] > s[x] ? n[x] : s[x];
        uint8_t m2 = w[x] > e[x] ? w[x] : e[x], m3 = lo[x] > hi[x] ? lo[x] : hi[x];
        m = m > m2 ? m : m2; m = m > m3 ? m : m3;
        m = (uint8_t)((m > 1 ? m : 1) - 1);
        b[x] = a[x] > m ? a[x] : m;
    }
}

static void light_spread(uint8_t **pa, uint8_t **pb, uint8_t *chg, uint8_t *chg2, uint8_t *row, const uint8_t *op,
                         const uint8_t *em, int H, int D, int W, int iters) {
    memset(chg, 1, (size_t)H);
    for (int it = 0; it < iters; it++) {
        int any = 0;
        for (int y = 0; y < H; y++) {
            int yb = y ? y - 1 : H - 1, yt = y + 1 < H ? y + 1 : 0;
            chg2[y] = 0;
            if (!chg[y] && !chg[yb] && !(em && chg[yt])) continue;
            const uint8_t *A = pa[y], *B = pa[yb], *T = em ? pa[yt] : B;       /* (sky: not from above) */
            uint8_t *O = pb[y];
            for (int z = 0; z < D; z++) {
                const uint8_t *a = A + (size_t)z * W;
                const uint8_t *o = op + ((size_t)y * D + z) * W;
                row[0] = a[W - 1]; memcpy(row + 1, a, (size_t)W); row[W + 1] = a[0];
                uint8_t *b = O + (size_t)z * W;
                light_row(b, a, A + (size_t)(z ? z - 1 : D - 1) * W, A + (size_t)(z + 1 < D ? z + 1 : 0) * W,
                          B + (size_t)z * W, T + (size_t)z * W, row, row + 2, W);
                if (em) {
                    const uint8_t *e = em + ((size_t)y * D + z) * W;
                    for (int x = 0; x < W; x++) { uint8_t v = b[x], c = v < e[x] ? v : e[x]; b[x] = o[x] ? c : v; }
                } else
                    for (int x = 0; x < W; x++) b[x] = o[x] ? 0 : b[x];
            }
            if (memcmp(O, A, (size_t)D * W)) { chg2[y] = 1; any = 1; }
        }
        for (int y = 0; y < H; y++) if (chg2[y]) { uint8_t *u = pa[y]; pa[y] = pb[y]; pb[y] = u; }
        uint8_t *u = chg; chg = chg2; chg2 = u;
        if (!any) break;
    }
}

W3_EXPORT void w3_light(const uint8_t *dp, const uint8_t *op, const uint8_t *em, int H, int D, int W,
                        uint8_t *sky_o, uint8_t *blk_o) {
    const size_t N = (size_t)H * D * W, S = (size_t)D * W;
    uint8_t *buf = (uint8_t *)malloc(2 * N + S + (size_t)W + 2 + 2 * (size_t)H);
    uint8_t **pa = (uint8_t **)malloc(2 * (size_t)H * sizeof(uint8_t *));
    if (!buf || !pa) { free(buf); free(pa); memset(sky_o, 15, N); memset(blk_o, 0, N); return; }
    uint8_t **pb = pa + H, *left = buf + 2 * N, *row = left + S, *chg = row + W + 2, *chg2 = chg + H;
    for (int y = 0; y < H; y++) { pa[y] = buf + (size_t)y * S; pb[y] = buf + N + (size_t)y * S; }
    memset(left, 15, S);                            /* what is left of the light: 15 - the dampening above */
    for (int y = H - 1; y >= 0; y--) {
        const uint8_t *d = dp + (size_t)y * S, *o = op + (size_t)y * S;
        uint8_t *a = pa[y];
        for (size_t k = 0; k < S; k++) {
            a[k] = o[k] ? 0 : left[k];
            left[k] = left[k] > d[k] ? (uint8_t)(left[k] - d[k]) : 0;
        }
    }
    light_spread(pa, pb, chg, chg2, row, op, NULL, H, D, W, 6);
    for (int y = 0; y < H; y++) memcpy(sky_o + (size_t)y * S, pa[y], S);
    int any = 0;
    for (size_t i = 0; i < N && !any; i++) any = em[i] != 0;
    if (!any) memset(blk_o, 0, N);
    else {
        for (int y = 0; y < H; y++) memcpy(pa[y], em + (size_t)y * S, S);
        light_spread(pa, pb, chg, chg2, row, op, em, H, D, W, 8);
        for (int y = 0; y < H; y++) memcpy(blk_o + (size_t)y * S, pa[y], S);
    }
    free(buf); free(pa);
}

// (23/12) the same from the block states: damp / opaque / emit per state (n of them)
W3_EXPORT void w3_light_st(const uint16_t *pad, const uint8_t *damp, const uint8_t *opaque, const uint8_t *emit, int n,
                           int H, int D, int W, uint8_t *sky_o, uint8_t *blk_o) {
    const size_t N = (size_t)H * D * W;
    uint8_t *b = (uint8_t *)malloc(3 * N);
    if (!b) { memset(sky_o, 15, N); memset(blk_o, 0, N); return; }
    for (size_t k = 0; k < N; k++) {
        const int s = pad[k] < n ? pad[k] : 0;
        b[k] = damp[s]; b[N + k] = opaque[s]; b[2 * N + k] = emit[s];
    }
    w3_light(b, b + N, b + 2 * N, H, D, W, sky_o, blk_o);
    free(b);
}

// per face corner: smooth sky / block light and AO → L [n][4][3]; ao: [4 corners][s1, s2, cc][x, y, z]
W3_EXPORT void w3_vert_light(int n, const int64_t *ys, const int64_t *zs, const int64_t *xs, int dx, int dy, int dz,
                             const int32_t *ao, const uint8_t *sky, const uint8_t *blk, const uint8_t *op,
                             int H, int D, int W, uint8_t *L) {
    for (int k = 0; k < n; k++) {
        int oy = (int)ys[k] + 1 + dy, oz = (int)zs[k] + 1 + dz, ox = (int)xs[k] + 1 + dx;
        size_t i0 = LI(oy, oz, ox);
        int s0 = sky[i0], b0 = blk[i0];
        for (int c = 0; c < 4; c++) {
            int o[3], ss = s0, bs = b0, cnt = 1;
            for (int j = 0; j < 3; j++) {
                const int32_t *off = ao + (c * 3 + j) * 3;
                int yy = oy + off[1], zz = oz + off[2], xx = ox + off[0];
                yy = yy < 0 ? 0 : yy > H - 1 ? H - 1 : yy;
                zz = zz < 0 ? 0 : zz > D - 1 ? D - 1 : zz;
                xx = xx < 0 ? 0 : xx > W - 1 ? W - 1 : xx;
                size_t i = LI(yy, zz, xx);
                o[j] = op[i] != 0;
                if (!o[j]) { ss += sky[i]; bs += blk[i]; cnt++; }
            }
            int a = (o[0] && o[1]) ? 0 : 3 - (o[0] + o[1] + o[2]);
            int ls = ss * 17 / cnt, lb = bs * 17 / cnt;
            uint8_t *q = L + ((size_t)k * 4 + c) * 3;
            q[0] = (uint8_t)(ls > 255 ? 255 : ls);
            q[1] = (uint8_t)(lb > 255 ? 255 : lb);
            q[2] = (uint8_t)a;
        }
    }
}
#undef LI

/* ═══════════════════════════════════════════════════════════════════════════
   (22/11) surface rules (world3d.SurfaceRule) compiled to an int program, evaluated per cell.
   What C doesn't compute (2D noises per column, 3D noises / temperature / badlands bands per cell) is
   "deferred": the cell is left pending and its need recorded; Python fills the values (vectorised) and the
   pending cells are evaluated again. Same results as the numpy evaluation.
   ═══════════════════════════════════════════════════════════════════════════ */
enum { SR_BLOCK = 1, SR_SEQ, SR_COND, SR_CELLVAL,
       SC_BIOME = 20, SC_COL_RANGE, SC_CELL_RANGE, SC_VGRAD, SC_YABOVE, SC_WATER, SC_STONE, SC_NOT, SC_APS,
       SC_HOLE, SC_STEEP, SC_CELL_TRUE };

typedef struct {
    const int32_t *prog;
    const uint8_t *btab;          // biome tables [k][256]
    int n;
    const int64_t *x, *y, *z, *col, *sa, *sb, *wh;
    int32_t *biome;               // per cell (INT32_MIN: not yet)
    const W3Biomes *B;
    const int64_t *depth, *minsurf;
    const uint8_t *steep;
    const double *colv;           // [kc][256]
    const uint8_t *colknown;      // [kc]
    uint8_t *colneed;             // [kc]
    const double *cellv;          // [kk][n]
    const uint8_t *cellknown;     // [kk][n]
    uint8_t *cellneed;            // [kk][n]
} SR;

#define SR_PENDING (-2)

static inline double sr_d(const int32_t *p) { double d; memcpy(&d, p, 8); return d; }

static W3_TLS BCache *g_srbc = NULL;
static int sr_biome(SR *s, int i) {
    if (s->biome[i] == INT32_MIN)
        s->biome[i] = g_srbc ? bc_biome(g_srbc, s->B, (int)s->x[i], (int)s->y[i], (int)s->z[i])
                             : w3_biome(s->B, (int)s->x[i], (int)s->y[i], (int)s->z[i]);
    return s->biome[i];
}

static inline int64_t sr_getseed(int64_t x, int64_t y, int64_t z) {
    int32_t a = (int32_t)(uint32_t)((uint64_t)x * 3129871ULL);
    int64_t v = (int64_t)a ^ (int64_t)((uint64_t)z * 116129781ULL) ^ y;
    v = (int64_t)((uint64_t)v * (uint64_t)v * 42317861ULL + (uint64_t)v * 11ULL);
    return v >> 16;
}

static int sr_cond(SR *s, int n, int i) {
    const int32_t *p = s->prog + n;
    switch (p[0]) {
    case SC_BIOME: {
        int b = sr_biome(s, i);
        b = b < 0 ? 0 : b > 255 ? 255 : b;
        return s->btab[(size_t)p[1] * 256 + b];
    }
    case SC_COL_RANGE: {                      // [k, lo(2), hi(2)]
        int k = p[1];
        if (!s->colknown[k]) { s->colneed[k] = 1; return SR_PENDING; }
        double v = s->colv[(size_t)k * 256 + s->col[i]];
        return v >= sr_d(p + 2) && v <= sr_d(p + 4);
    }
    case SC_CELL_RANGE: {                     // [k, lo(2), hi(2)]
        size_t j = (size_t)p[1] * s->n + i;
        if (!s->cellknown[j]) { s->cellneed[j] = 1; return SR_PENDING; }
        double v = s->cellv[j];
        return v >= sr_d(p + 2) && v <= sr_d(p + 4);
    }
    case SC_CELL_TRUE: {                      // [k]: a 0/1 cell value (temperature)
        size_t j = (size_t)p[1] * s->n + i;
        if (!s->cellknown[j]) { s->cellneed[j] = 1; return SR_PENDING; }
        return s->cellv[j] != 0.0;
    }
    case SC_VGRAD: {                          // [top, bot, lo(2), hi(2)]
        int64_t y = s->y[i], top = p[1], bot = p[2];
        if (y <= bot) return 1;
        if (y >= top) return 0;
        double prob = 1.0 + (double)(y - bot) / (double)(top - bot) * (0.0 - 1.0);
        uint64_t flo, fhi; memcpy(&flo, p + 3, 8); memcpy(&fhi, p + 5, 8);
        Xr r = { (uint64_t)sr_getseed(s->x[i], y, s->z[i]) ^ flo, fhi };
        if (r.lo == 0 && r.hi == 0) { r.lo = 0x9E3779B97F4A7C15ULL; r.hi = 0x6A09E667F3BCC909ULL; }
        float f = (float)(xr_long(&r) >> 40) * 5.9604645E-8f;
        return (double)f < prob;
    }
    case SC_YABOVE:                           // [anchor, mul, add]
        return s->y[i] + (p[3] ? s->sa[i] : 0) >= (int64_t)p[1] + s->depth[s->col[i]] * p[2];
    case SC_WATER:                            // [offset, mul, add]
        if (s->wh[i] == INT64_MIN) return 1;
        return s->y[i] + (p[3] ? s->sa[i] : 0) >= s->wh[i] + p[1] + s->depth[s->col[i]] * p[2];
    case SC_STONE: {                          // [offset, add_surface_depth, range, ceiling, k_secondary]
        int64_t sd = p[4] ? s->sb[i] : s->sa[i];
        int64_t sdep = p[2] ? s->depth[s->col[i]] : 0, sec = 0;
        if (p[3]) {
            int k = p[5];
            if (!s->colknown[k]) { s->colneed[k] = 1; return SR_PENDING; }
            double v = s->colv[(size_t)k * 256 + s->col[i]];
            sec = (int64_t)(0.0 + (v - -1.0) / (1.0 - -1.0) * ((double)p[3] - 0.0));
        }
        return sd <= 1 + p[1] + sdep + sec;
    }
    case SC_NOT: { int v = sr_cond(s, p[1], i); return v == SR_PENDING ? v : !v; }
    case SC_APS: return s->y[i] >= s->minsurf[s->col[i]];
    case SC_HOLE: return s->depth[s->col[i]] <= 0;
    case SC_STEEP: return s->steep[s->col[i]] != 0;
    }
    return 0;
}

// a rule → a state id, -1 none, SR_PENDING
static int sr_rule(SR *s, int n, int i) {
    const int32_t *p = s->prog + n;
    switch (p[0]) {
    case SR_BLOCK: return p[1];
    case SR_SEQ:
        for (int k = 0; k < p[1]; k++) { int v = sr_rule(s, p[2 + k], i); if (v != -1) return v; }
        return -1;
    case SR_COND: {
        int c = sr_cond(s, p[1], i);
        if (c == SR_PENDING) return c;
        return c ? sr_rule(s, p[2], i) : -1;
    }
    case SR_CELLVAL: {                        // [k]: the state id is a cell value (badlands bands)
        size_t j = (size_t)p[1] * s->n + i;
        if (!s->cellknown[j]) { s->cellneed[j] = 1; return SR_PENDING; }
        return (int)s->cellv[j];
    }
    }
    return -1;
}

// evaluates the cells (only those with pending[i] when only_pending); returns how many are pending
W3_EXPORT int w3_surface(SR *s, int root, int only_pending, uint8_t *pending, int32_t *out) {
    int np = 0;
    BCache C;
    g_srbc = bc_init(&C, s->B) ? &C : NULL;
    for (int i = 0; i < s->n; i++) {
        if (only_pending && !pending[i]) continue;
        int v = sr_rule(s, root, i);
        if (v == SR_PENDING) { pending[i] = 1; np++; }
        else { pending[i] = 0; out[i] = v; }
    }
    if (g_srbc) bc_free(&C);
    g_srbc = NULL;
    return np;
}

W3_EXPORT int w3_sr_size(void) { return (int)sizeof(SR); }

/* ═══════════════════════════════════════════════════════════════════════════
   (22/11) chunk meshes: full cubes, water and lava faces (world3d_mesh.Mesher.mesh without the block models),
   same vertices in the same order as the numpy code. Vertex = 36 bytes (world3d_mesh.VERT).
   ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    const uint16_t *pad; int H;               // [H][18][18]
    const uint8_t *kind, *opaque, *leaf, *water, *emissive;   // per state
    int nstates;
    const int32_t *cube_off, *cube_n, *cube_tot;              // per state: first variant, count, total weight
    const int32_t *var_w;                                     // per variant
    const int32_t *var_face;                                  // per variant [6][4]: layer, tint, layer2, tint2
    const float *var_uv;                                      // per variant [6][4][2]
    const uint8_t *fixed_tint;                                // per state rgb (tint kind 4)
    const uint8_t *tints;                                     // [6][16][16][3]
    const uint8_t *sky, *blk;                                 // pad-shaped
    const int32_t *ao;                                        // [6][4][3][3] (x, y, z)
    int water_layer, lava_layer;
} MeshIn;

static const int M_NRM[6][3] = {{0,-1,0},{0,1,0},{0,0,-1},{0,0,1},{-1,0,0},{1,0,0}};
static const float M_CORN[6][4][3] = {        // (x, y, z)
    {{0,0,1},{1,0,1},{1,0,0},{0,0,0}}, {{0,1,0},{1,1,0},{1,1,1},{0,1,1}}, {{1,1,0},{0,1,0},{0,0,0},{1,0,0}},
    {{0,1,1},{1,1,1},{1,0,1},{0,0,1}}, {{0,1,0},{0,1,1},{0,0,1},{0,0,0}}, {{1,1,1},{1,1,0},{1,0,0},{1,0,1}} };
enum { MK_AIR = 0, MK_CUBE, MK_MODEL, MK_WATER, MK_LAVA };
#define MFL_TINT_OVERLAY 1
#define MFL_WATER 2
#define MFL_LEAVES 4
#define MFL_EMISSIVE 16
#define MFL_LAVA 32
#define MFL_TOP 64

static inline int m_at(const MeshIn *m, int y, int z, int x) { return m->pad[((size_t)y * 18 + z) * 18 + x]; }
#define MST(tab, s) ((s) < m->nstates ? (tab)[s] : 0)

/* (23/12) what each cell of the padded chunk is (bits), read once: the faces are then found 16 cells at a time */
enum { MB_CUBE = 0, MB_OPAQUE, MB_LEAF, MB_WATER, MB_LAVA };
static uint8_t *m_classes(const MeshIn *m) {
    const size_t N = (size_t)m->H * 18 * 18;
    uint8_t *lut = (uint8_t *)calloc(65536, 1), *c = (uint8_t *)malloc(N + 16);
    if (!lut || !c) { free(lut); free(c); return NULL; }
    for (int s = 0; s < m->nstates && s < 65536; s++)
        lut[s] = (uint8_t)((m->kind[s] == MK_CUBE) << MB_CUBE | (m->opaque[s] != 0) << MB_OPAQUE | (m->leaf[s] != 0) << MB_LEAF
                           | (m->water[s] != 0) << MB_WATER | (m->kind[s] == MK_LAVA) << MB_LAVA);
    for (size_t k = 0; k < N; k++) c[k] = lut[m->pad[k]];
    memset(c + N, 0, 16);
    free(lut);
    return c;
}
static inline unsigned m_bits(const uint8_t *p, int bit) {     // of 16 cells: which have it
#if defined(__SSE2__) || defined(_M_X64)
    return (unsigned)_mm_movemask_epi8(_mm_sll_epi16(_mm_loadu_si128((const __m128i *)p), _mm_cvtsi32_si128(7 - bit)));
#else
    unsigned r = 0;
    for (int k = 0; k < 16; k++) r |= (unsigned)((p[k] >> bit) & 1) << k;
    return r;
#endif
}
static inline int m_low(unsigned b) { int k = 0; while (!(b & 1)) { b >>= 1; k++; } return k; }

static void m_light(const MeshIn *m, const uint8_t *cls, int f, int y, int z, int x, uint8_t L[4][3]) {
    static const unsigned DIV[5] = { 0, 65536, 32768, 21846, 16384 };       // v / n = v * DIV[n] >> 16 (v < 32768)
    int oy = y + 1 + M_NRM[f][1], oz = z + 1 + M_NRM[f][2], ox = x + 1 + M_NRM[f][0];
    int H = m->H, D = 18, W = 18;
    size_t i0 = ((size_t)oy * D + oz) * W + ox;
    const int in = oy >= 1 && oy <= H - 2 && oz >= 1 && oz <= D - 2 && ox >= 1 && ox <= W - 2;
    int s0 = m->sky[i0], b0 = m->blk[i0];
    for (int c = 0; c < 4; c++) {
        int o[3], ss = s0, bs = b0, cnt = 1;
        for (int j = 0; j < 3; j++) {
            const int32_t *off = m->ao + ((f * 4 + c) * 3 + j) * 3;
            size_t i;
            if (in) i = (size_t)((int64_t)i0 + (off[1] * D + off[2]) * W + off[0]);
            else {
                int yy = oy + off[1], zz = oz + off[2], xx = ox + off[0];
                yy = yy < 0 ? 0 : yy > H - 1 ? H - 1 : yy;
                zz = zz < 0 ? 0 : zz > D - 1 ? D - 1 : zz;
                xx = xx < 0 ? 0 : xx > W - 1 ? W - 1 : xx;
                i = ((size_t)yy * D + zz) * W + xx;
            }
            o[j] = (cls[i] >> MB_OPAQUE) & 1;
            const int k = 1 - o[j];
            ss += k * m->sky[i]; bs += k * m->blk[i]; cnt += k;
        }
        int a = (o[0] && o[1]) ? 0 : 3 - (o[0] + o[1] + o[2]);
        unsigned ls = (unsigned)(ss * 17) * DIV[cnt] >> 16, lb = (unsigned)(bs * 17) * DIV[cnt] >> 16;
        L[c][0] = (uint8_t)(ls > 255 ? 255 : ls);
        L[c][1] = (uint8_t)(lb > 255 ? 255 : lb);
        L[c][2] = (uint8_t)a;
    }
}

static void m_quad(uint8_t *v, int f, const float pos[4][3], const float uv[4][2], int layer, int layer2,
                   const uint8_t rgb[3], int flags, uint8_t L[4][3]) {
    for (int c = 0; c < 4; c++) {
        uint8_t *p = v + c * 36;
        memcpy(p, pos[c], 12);
        memcpy(p + 12, uv[c], 8);
        uint16_t l1 = (uint16_t)layer, l2 = (uint16_t)layer2;
        memcpy(p + 20, &l1, 2); memcpy(p + 22, &l2, 2);
        p[24] = rgb[0]; p[25] = rgb[1]; p[26] = rgb[2]; p[27] = (uint8_t)flags;
        p[28] = (uint8_t)(int8_t)(M_NRM[f][0] * 127); p[29] = (uint8_t)(int8_t)(M_NRM[f][1] * 127);
        p[30] = (uint8_t)(int8_t)(M_NRM[f][2] * 127); p[31] = L[c][2];
        p[32] = L[c][0]; p[33] = L[c][1]; p[34] = 0; p[35] = 0;
    }
}

// fill = 0: counts only. Returns solid quads; *nwater = water quads.
W3_EXPORT int w3_mesh(const MeshIn *m, int fill, uint8_t *solid, uint8_t *water, int *nwater) {
    int ns = 0, nw = 0, H = m->H;
    uint8_t *cls = m_classes(m);                                  // (23/12)
    if (!cls) { *nwater = 0; return 0; }
    static const float UVQ[4][2] = {{0,0},{1,0},{1,1},{0,1}};
    for (int f = 0; f < 6; f++) {
        int dx = M_NRM[f][0], dy = M_NRM[f][1], dz = M_NRM[f][2];
        const int64_t to = (int64_t)(dy * 18 + dz) * 18 + dx;
#define M_ROWS(need) \
        for (int y = 0; y < H - 2; y++) \
            for (int z = 0; z < 16; z++) { \
                const uint8_t *cs = cls + ((size_t)(y + 1) * 18 + z + 1) * 18 + 1, *ct = cs + to; \
                unsigned fm = m_bits(cs, need); \
                if (!fm) continue; \
                fm &= ~m_bits(ct, MB_OPAQUE);
        // cubes
        M_ROWS(MB_CUBE)
                fm &= ~(m_bits(cs, MB_LEAF) & m_bits(ct, MB_LEAF));
                for (; fm; fm &= fm - 1) {
                    if (!fill) { ns++; continue; }
                    const int x = m_low(fm), s = m_at(m, y + 1, z + 1, x + 1);
                    if (fill) {
                        int vi = m->cube_off[s];
                        if (m->cube_n[s] > 1) {
                            int64_t h = ((int64_t)x * 3129871) ^ ((int64_t)z * 116129781) ^ (int64_t)y;
                            h = (int64_t)(((uint64_t)h * (uint64_t)h * 42317861ULL + (uint64_t)h * 11ULL) & 0xFFFFFFFFULL);
                            int64_t r = (h >> 16) % m->cube_tot[s], acc = 0;
                            for (int k = 0; k < m->cube_n[s]; k++) {
                                int w = m->var_w[m->cube_off[s] + k];
                                if (r >= acc && r < acc + w) { vi = m->cube_off[s] + k; }
                                acc += w;
                            }
                        }
                        const int32_t *fc = m->var_face + ((size_t)vi * 6 + f) * 4;
                        int tk, flags = 0, l2 = 65535;
                        if (fc[2] >= 0) { l2 = fc[2]; tk = fc[3]; flags |= MFL_TINT_OVERLAY; } else tk = fc[1];
                        if (MST(m->leaf, s)) flags |= MFL_LEAVES;
                        if (MST(m->emissive, s)) flags |= MFL_EMISSIVE;
                        if (f == 1) flags |= MFL_TOP;
                        uint8_t rgb[3] = {255, 255, 255};
                        if (tk == 1 || tk == 2 || tk == 3 || tk == 5) memcpy(rgb, m->tints + (((size_t)tk * 16 + z) * 16 + x) * 3, 3);
                        else if (tk == 4) memcpy(rgb, m->fixed_tint + (size_t)s * 3, 3);
                        float pos[4][3], uv[4][2];
                        for (int c = 0; c < 4; c++) {
                            pos[c][0] = (float)x + M_CORN[f][c][0]; pos[c][1] = (float)(y - 64) + M_CORN[f][c][1];
                            pos[c][2] = (float)z + M_CORN[f][c][2];
                            uv[c][0] = m->var_uv[(((size_t)vi * 6 + f) * 4 + c) * 2];
                            uv[c][1] = m->var_uv[(((size_t)vi * 6 + f) * 4 + c) * 2 + 1];
                        }
                        uint8_t L[4][3];
                        m_light(m, cls, f, y, z, x, L);
                        m_quad(solid + (size_t)ns * 144, f, pos, uv, fc[0], l2, rgb, flags, L);
                    }
                    ns++;
                }
            }
        // water
        M_ROWS(MB_WATER)
                fm &= ~m_bits(ct, MB_WATER);
                for (; fm; fm &= fm - 1) {
                    if (!fill) { nw++; continue; }
                    const int x = m_low(fm);
                    if (fill) {
                        int above = MST(m->water, m_at(m, y + 2, z + 1, x + 1));
                        float hy = above ? 1.0f : 0.875f, pos[4][3];
                        for (int c = 0; c < 4; c++) {
                            pos[c][0] = (float)x + M_CORN[f][c][0];
                            pos[c][1] = (float)(y - 64) + (M_CORN[f][c][1] == 1 ? hy : 0.0f);
                            pos[c][2] = (float)z + M_CORN[f][c][2];
                        }
                        uint8_t L[4][3];
                        m_light(m, cls, f, y, z, x, L);
                        m_quad(water + (size_t)nw * 144, f, pos, UVQ, m->water_layer, 65535,
                               m->tints + (((size_t)3 * 16 + z) * 16 + x) * 3, MFL_WATER | (f == 1 ? MFL_TOP : 0), L);
                    }
                    nw++;
                }
            }
        // lava
        M_ROWS(MB_LAVA)
                fm &= ~m_bits(ct, MB_LAVA);
                for (; fm; fm &= fm - 1) {
                    if (!fill) { ns++; continue; }
                    const int x = m_low(fm);
                    if (fill) {
                        float pos[4][3];
                        float hy = 1.0f;
                        if (f != 0) hy = MST(m->kind, m_at(m, y + 2, z + 1, x + 1)) == MK_LAVA ? 1.0f : 0.875f;
                        for (int c = 0; c < 4; c++) {
                            pos[c][0] = (float)x + M_CORN[f][c][0];
                            pos[c][1] = (float)(y - 64) + (M_CORN[f][c][1] == 1 ? hy : 0.0f);
                            pos[c][2] = (float)z + M_CORN[f][c][2];
                        }
                        uint8_t L[4][3];
                        for (int c = 0; c < 4; c++) { L[c][0] = 255; L[c][1] = 255; L[c][2] = 3; }
                        static const uint8_t W255[3] = {255, 255, 255};
                        m_quad(solid + (size_t)ns * 144, f, pos, UVQ, m->lava_layer, 65535, W255, MFL_EMISSIVE | MFL_LAVA, L);
                    }
                    ns++;
                }
            }
    }
    free(cls);
    *nwater = nw;
    return ns;
}
#undef M_ROWS
#undef MST

// block models (world3d_mesh.Mesher._models): per state groups (multipart) of weighted variants of baked quads
typedef struct {
    const int32_t *st_g;          // per state: first group, count (2 ints), -1 if none
    const int32_t *grp;           // per group: first variant, count, total weight
    const int32_t *var;           // per variant: weight, first quad, count
    const float *qf;              // per quad: pts[4][3], uvs[4][2], nrm[3] (23 floats)
    const int32_t *qi;            // per quad: layer, tint, cullface (-1)
    const uint8_t *plant;         // per state
    int nst;
} ModelTab;

W3_EXPORT int w3_mesh_models(const MeshIn *m, const ModelTab *t, int fill, uint8_t *out) {
    int nq = 0, H = m->H;
    for (int y = 0; y < H - 2; y++)
        for (int z = 0; z < 16; z++)
            for (int x = 0; x < 16; x++) {
                int s = m_at(m, y + 1, z + 1, x + 1);
                if (s >= m->nstates || m->kind[s] != MK_MODEL || s >= t->nst || t->st_g[2 * s] < 0) continue;
                int g0 = t->st_g[2 * s], gn = t->st_g[2 * s + 1];
                size_t ci = ((size_t)(y + 1) * 18 + z + 1) * 18 + x + 1;
                int sl = m->sky[ci] * 17, bl = m->blk[ci] * 17;
                for (int g = g0; g < g0 + gn; g++) {
                    const int32_t *G = t->grp + 3 * g;
                    int vi = G[0];
                    if (G[1] > 1) {
                        int64_t h = ((int64_t)x * 3129871) ^ ((int64_t)z * 116129781) ^ (int64_t)y;
                        h = (int64_t)(((uint64_t)h * (uint64_t)h * 42317861ULL + (uint64_t)h * 11ULL) & 0xFFFFFFFFULL);
                        int64_t r = (h >> 16) % G[2];
                        for (int k = 0; k < G[1]; k++) {
                            r -= t->var[3 * (G[0] + k)];
                            if (r < 0) { vi = G[0] + k; break; }
                        }
                    }
                    const int32_t *V = t->var + 3 * vi;
                    for (int q = V[1]; q < V[1] + V[2]; q++) {
                        const int32_t *Q = t->qi + 3 * q;
                        if (Q[2] >= 0) {
                            int ny = y + 1 + M_NRM[Q[2]][1], nz = z + 1 + M_NRM[Q[2]][2], nx = x + 1 + M_NRM[Q[2]][0];
                            int ns = m_at(m, ny, nz, nx);
                            if (ns < m->nstates && m->opaque[ns]) continue;
                        }
                        if (fill) {
                            const float *F = t->qf + 23 * (size_t)q;
                            int tk = Q[1];
                            uint8_t rgb[3] = {255, 255, 255};
                            if (tk == 1 || tk == 2 || tk == 3 || tk == 5) memcpy(rgb, m->tints + (((size_t)tk * 16 + z) * 16 + x) * 3, 3);
                            else if (tk == 4) memcpy(rgb, m->fixed_tint + (size_t)s * 3, 3);
                            int flags = (t->plant[s] ? 8 : 0) | (m->leaf[s] ? MFL_LEAVES : 0) | (m->emissive[s] ? MFL_EMISSIVE : 0);
                            uint8_t *v = out + (size_t)nq * 144;
                            for (int c = 0; c < 4; c++) {
                                uint8_t *p = v + c * 36;
                                float pos[3] = { (float)x + F[c * 3], (float)(y - 64) + F[c * 3 + 1], (float)z + F[c * 3 + 2] };
                                memcpy(p, pos, 12);
                                memcpy(p + 12, F + 12 + c * 2, 8);
                                uint16_t l1 = (uint16_t)Q[0], l2 = 65535;
                                memcpy(p + 20, &l1, 2); memcpy(p + 22, &l2, 2);
                                p[24] = rgb[0]; p[25] = rgb[1]; p[26] = rgb[2]; p[27] = (uint8_t)flags;
                                for (int a = 0; a < 3; a++) p[28 + a] = (uint8_t)(int8_t)(F[20 + a] * 127.0f);
                                p[31] = 3;
                                p[32] = (uint8_t)(sl > 255 ? 255 : sl); p[33] = (uint8_t)(bl > 255 ? 255 : bl); p[34] = 0; p[35] = 0;
                            }
                        }
                        nq++;
                    }
                }
            }
    return nq;
}

// (22/11) deco_core.Level._heightmaps: WORLD_SURFACE, OCEAN_FLOOR, MOTION_BLOCKING, …_NO_LEAVES (+ the _WG copies)
// b [H][ncol]; out [6][ncol] (top y + 1, or MIN_Y)
W3_EXPORT void w3_heightmaps(const uint16_t *b, int H, int ncol, const uint16_t *flags, const uint8_t *fluid,
                             const uint8_t *leaf, int nst, int32_t *out) {
    for (int c = 0; c < ncol; c++) {
        int h[4] = { MIN_Y, MIN_Y, MIN_Y, MIN_Y }, left = 4;
        for (int y = H - 1; y >= 0 && left; y--) {
            int s = b[(size_t)y * ncol + c];
            int f = s < nst ? flags[s] : 0, fl = s < nst ? fluid[s] : 0, lf = s < nst ? leaf[s] : 0;
            int mb = (f & 2) || fl;
            int ok[4] = { !(f & 1), (f & 2) != 0, mb, mb && !lf };
            for (int k = 0; k < 4; k++) if (h[k] == MIN_Y && ok[k]) { h[k] = y + MIN_Y + 1; left--; }
        }
        for (int k = 0; k < 4; k++) out[(size_t)k * ncol + c] = h[k];
        out[(size_t)4 * ncol + c] = h[0];
        out[(size_t)5 * ncol + c] = h[1];
    }
}

// (22/11) the surface rules' cells of a chunk (world3d.World3D.chunk): stone within `win` of an air / fluid run
// above or below, or at y <= 8; with their stone depths and water height. Returns the count (≤ cap).
W3_EXPORT int w3_surface_cells(const uint8_t *flat, int H, int ncol, int win, int cap, int64_t *yi, int64_t *ci,
                               int64_t *sa_o, int64_t *sb_o, int64_t *wh_o) {
    int64_t *sa = (int64_t *)malloc((size_t)H * sizeof(int64_t)), *wh = (int64_t *)malloc((size_t)H * sizeof(int64_t));
    int n = 0;
    for (int c = 0; c < ncol; c++) {
        int64_t cnt = 0, ffy = INT64_MIN;
        for (int y = H - 1; y >= 0; y--) {
            uint8_t v = flat[(size_t)y * ncol + c];
            if (v == 1) { cnt = 0; ffy = INT64_MIN; }
            else if (v == 0) cnt++;
            else if (ffy == INT64_MIN) ffy = (int64_t)y + MIN_Y + 1;
            sa[y] = cnt; wh[y] = ffy;
        }
        int64_t last = -1;
        for (int y = 0; y < H; y++) {
            uint8_t v = flat[(size_t)y * ncol + c];
            if (v != 0) { last = y; continue; }
            int64_t sb = y - last;
            if (sa[y] <= win || sb <= win || y + MIN_Y <= 8) {
                if (n < cap) { yi[n] = y; ci[n] = c; sa_o[n] = sa[y]; sb_o[n] = sb; wh_o[n] = wh[y]; }
                n++;
            }
        }
    }
    free(sa); free(wh);
    return n;
}

/* ═══════════════════════════════════════════════════════════════════════════
   (26/11) the far terrain from the real (decorated) blocks: per column up to 4 vertical runs of cube blocks
   (canopies, trunks, ground) and the water surface; meshed by cells of s × s columns (the highest column of the
   cell stands for it): tops with corner AO, sides banded like the ground (top block / 3 below / deeper).
   ═══════════════════════════════════════════════════════════════════════════ */
typedef struct {
    const uint8_t *kind;         // per state: 0 nothing, 1 cube, 2 water (or waterlogged), 3 lava, 4 thin top (snow, carpets)
    const int32_t *face;         // per state [8]: top layer, top tint, top l2, top t2, side layer, side tint, side l2, side t2
    const uint8_t *flags;        // per state: 4 leaves, 16 emissive
    const uint8_t *fixed;        // per state rgb (tint kind 4)
    int nst, water_layer, lava_layer;
} LodTab;

#define LSEG 4
typedef struct { int n; int top[LSEG], bot[LSEG], st[LSEG], sub[LSEG], deep[LSEG]; int water; int wlava; } LCol;

static void lod_column(const uint16_t *b, int W, int D, int i, int k, const LodTab *t, LCol *c) {
    c->n = 0; c->water = INT32_MIN; c->wlava = 0;
    int y = HEIGHT - 1;
    while (y >= 0 && c->n < LSEG) {
        int s = b[((size_t)y * D + k) * W + i];
        int kd = s < t->nst ? t->kind[s] : 0;
        if (kd == 2 || kd == 3) {
            if (c->n == 0 && c->water == INT32_MIN) { c->water = y + MIN_Y + 1; c->wlava = kd == 3; }
            y--; continue;
        }
        if (kd != 1 && kd != 4) { y--; continue; }
        int top = y, st = s;
        int yy = y - 1;
        while (yy >= 0) {
            int s2 = b[((size_t)yy * D + k) * W + i];
            int k2 = s2 < t->nst ? t->kind[s2] : 0;
            if (k2 != 1 && k2 != 4) break;
            yy--;
        }
        int bot = yy + 1;                     // lowest y of the run
        int n = c->n;
        c->top[n] = top + MIN_Y + 1; c->bot[n] = bot + MIN_Y; c->st[n] = st;
        int ys = top - 1 >= bot ? top - 1 : top, yd = top - 4 >= bot ? top - 4 : ys;
        c->sub[n] = b[((size_t)ys * D + k) * W + i];
        c->deep[n] = b[((size_t)yd * D + k) * W + i];
        // (27/11) under a canopy's top the side is still leaves (a birch trunk just below made white streaks)
        if (st < t->nst && (t->flags[st] & 4) && !(c->sub[n] < t->nst && (t->flags[c->sub[n]] & 4)))
            c->sub[n] = st;
        c->n++;
        // solid ground (7+ blocks down to the sea or lower, or the last run): nothing below is seen. (06/12) A thick
        // run that ends above the sea (a windswept floating island, an overhang) keeps its bottom: it was drawn down
        // to the ground as a pillar; what is under it comes as the next runs
        if (top - bot >= 7 && (bot + MIN_Y < 63 || c->n >= LSEG)) { c->bot[n] = MIN_Y - 64; break; }
        y = bot - 1;
    }
}

static inline int lc_top(const LCol *c) {
    int t = c->n ? c->top[0] : MIN_Y - 64;
    if (c->water != INT32_MIN && c->water > t) t = c->water;
    return t;
}

static void lod_tint(const LodTab *t, const uint8_t *tints, int tw, int ci, int cj, int s, int tk, uint8_t rgb[3]) {
    rgb[0] = rgb[1] = rgb[2] = 255;
    if (tk == 1 || tk == 2 || tk == 3 || tk == 5) {
        int kk = tk == 5 ? 3 : tk - 1;
        memcpy(rgb, tints + (((size_t)cj * tw + ci) * 4 + kk) * 3, 3);
    } else if (tk == 4 && s >= 0 && s < t->nst) memcpy(rgb, t->fixed + (size_t)s * 3, 3);
}

static void lod_quad(uint8_t *v, int f, const float pos[4][3], float us, float vs, int layer, int layer2,
                     const uint8_t rgb[3], int flags, const int ao[4]) {
    for (int c = 0; c < 4; c++) {
        uint8_t *p = v + c * 36;
        float uv[2] = { (c == 1 || c == 2) ? us : 0.0f, (c >= 2) ? vs : 0.0f };
        memcpy(p, pos[c], 12);
        memcpy(p + 12, uv, 8);
        uint16_t l1 = (uint16_t)layer, l2 = (uint16_t)layer2;
        memcpy(p + 20, &l1, 2); memcpy(p + 22, &l2, 2);
        p[24] = rgb[0]; p[25] = rgb[1]; p[26] = rgb[2]; p[27] = (uint8_t)flags;
        p[28] = (uint8_t)(int8_t)(M_NRM[f][0] * 127); p[29] = (uint8_t)(int8_t)(M_NRM[f][1] * 127);
        p[30] = (uint8_t)(int8_t)(M_NRM[f][2] * 127); p[31] = (uint8_t)ao[c];
        p[32] = 255; p[33] = 0; p[34] = 0; p[35] = 0;
    }
}

// b: the level window [HEIGHT][D][W] from (bx0, bz0); the tile (x0, z0, size) in cells of s; tints [(size/s+2)²][4][3]
// (per cell, grass foliage water dry). Positions relative to (x0, 0, z0). fill 0: counts. → solid quads (*nw water).
W3_EXPORT int w3_lod_mesh(const uint16_t *b, int W, int D, int bx0, int bz0, int x0, int z0, int size, int s,
                          const LodTab *t, const uint8_t *tints, int fill, uint8_t *solid, uint8_t *water, int *nw) {
    int n = size / s, g = n + 2;
    LCol *cells = (LCol *)malloc((size_t)g * g * sizeof(LCol));
    if (!cells) { *nw = 0; return 0; }
    for (int cj = 0; cj < g; cj++)
        for (int ci = 0; ci < g; ci++) {
            LCol *best = &cells[cj * g + ci];
            best->n = 0; best->water = INT32_MIN; best->wlava = 0;
            int bt = INT32_MIN, have = 0;
            if (s >= 2) {
                // (04/12) cells of 2+ blocks: the column of the median height (the upper one), not the tallest — a
                // cell touching one tree was a whole cube of leaves (rows of dark squares); a forest stays a canopy
                int tops[64], cnt = 0;
                for (int dz = 0; dz < s; dz++)
                    for (int dx = 0; dx < s; dx++) {
                        int x = x0 + (ci - 1) * s + dx, z = z0 + (cj - 1) * s + dz;
                        int i = x - bx0, k = z - bz0;
                        if (i < 0 || i >= W || k < 0 || k >= D || cnt >= 64) continue;
                        LCol c; lod_column(b, W, D, i, k, t, &c);
                        tops[cnt++] = lc_top(&c);
                    }
                if (cnt) {
                    for (int a = 1; a < cnt; a++) {          // insertion sort (≤ 64)
                        int v = tops[a], q = a - 1;
                        while (q >= 0 && tops[q] > v) { tops[q + 1] = tops[q]; q--; }
                        tops[q + 1] = v;
                    }
                    int want = tops[cnt / 2];
                    for (int dz = 0; dz < s && !have; dz++)
                        for (int dx = 0; dx < s && !have; dx++) {
                            int x = x0 + (ci - 1) * s + dx, z = z0 + (cj - 1) * s + dz;
                            int i = x - bx0, k = z - bz0;
                            if (i < 0 || i >= W || k < 0 || k >= D) continue;
                            LCol c; lod_column(b, W, D, i, k, t, &c);
                            if (lc_top(&c) == want) { *best = c; have = 1; }
                        }
                }
                continue;
            }
            for (int dz = 0; dz < s; dz++)
                for (int dx = 0; dx < s; dx++) {
                    int x = x0 + (ci - 1) * s + dx, z = z0 + (cj - 1) * s + dz;
                    int i = x - bx0, k = z - bz0;
                    if (i < 0 || i >= W || k < 0 || k >= D) continue;
                    LCol c; lod_column(b, W, D, i, k, t, &c);
                    int tp = lc_top(&c);
                    if (!have || tp > bt) { *best = c; bt = tp; have = 1; }
                }
        }
    const int flat = s >= 2 ? 128 : 0;    // (04/12) cells of 2+ blocks: one colour (the texture's average)
    int ns = 0, nwq = 0;
    static const int SD[4][3] = {{4, -1, 0}, {5, 1, 0}, {2, 0, -1}, {3, 0, 1}};   // face, di, dj
    for (int cj = 1; cj <= n; cj++)
        for (int ci = 1; ci <= n; ci++) {
            const LCol *c = &cells[cj * g + ci];
            float X = (float)((ci - 1) * s), Z = (float)((cj - 1) * s), S = (float)s;
            // water surface
            if (c->water != INT32_MIN && (c->n == 0 || c->water > c->top[0])) {
                if (fill) {
                    float wy = (float)c->water - 0.125f;
                    float pos[4][3] = {{X, wy, Z}, {X + S, wy, Z}, {X + S, wy, Z + S}, {X, wy, Z + S}};
                    int ao[4] = {3, 3, 3, 3};
                    uint8_t rgb[3];
                    if (c->wlava) {
                        rgb[0] = rgb[1] = rgb[2] = 255;
                        lod_quad(solid + (size_t)ns * 144, 1, pos, S, S, t->lava_layer, 65535, rgb, 16 | 32 | 64 | flat, ao);
                    } else {
                        lod_tint(t, tints, g, ci, cj, -1, 3, rgb);
                        lod_quad(water + (size_t)nwq * 144, 1, pos, S, S, t->water_layer, 65535, rgb, 2 | 64, ao);
                    }
                }
                if (c->wlava) ns++; else nwq++;
            }
            for (int q = 0; q < c->n; q++) {
                int st = c->st[q];
                const int32_t *fc = t->face + (size_t)st * 8;
                int fl = st < t->nst ? t->flags[st] : 0;
                // top (only if nothing of this column right above)
                if (fill) {
                    float y = (float)c->top[q];
                    float pos[4][3] = {{X, y, Z}, {X + S, y, Z}, {X + S, y, Z + S}, {X, y, Z + S}};
                    // corner AO from the 8 cells around (their first run higher than this top)
                    int ao[4];
                    static const int CO[4][2] = {{-1, -1}, {1, -1}, {1, 1}, {-1, 1}};   // TL TR BR BL = (x0,z0) (x1,z0) (x1,z1) (x0,z1)
                    for (int k2 = 0; k2 < 4; k2++) {
                        int ox = CO[k2][0], oz = CO[k2][1];
                        const LCol *a1 = &cells[cj * g + ci + ox], *a2 = &cells[(cj + oz) * g + ci], *a3 = &cells[(cj + oz) * g + ci + ox];
                        int o1 = a1->n && a1->top[0] > c->top[q], o2 = a2->n && a2->top[0] > c->top[q], o3 = a3->n && a3->top[0] > c->top[q];
                        ao[k2] = (o1 && o2) ? 0 : 3 - (o1 + o2 + o3);
                    }
                    uint8_t rgb[3];
                    int tk = fc[3] >= 0 && fc[2] >= 0 ? fc[3] : fc[1], l2 = fc[2] >= 0 ? fc[2] : 65535;
                    lod_tint(t, tints, g, ci, cj, st, tk, rgb);
                    lod_quad(solid + (size_t)ns * 144, 1, pos, S, S, fc[0], l2, rgb, fl | 64 | flat | (fc[2] >= 0 ? 1 : 0), ao);
                }
                ns++;
                // (06/12) the underside of a thick run that floats (its bottom kept by lod_column): faces are culled,
                // without it the island was hollow from below
                if (c->bot[q] > MIN_Y && c->top[q] - c->bot[q] >= 7) {
                    if (fill) {
                        int ds = c->deep[q] < t->nst ? c->deep[q] : st;
                        const int32_t *df = t->face + (size_t)ds * 8;
                        float y = (float)c->bot[q];
                        float pos[4][3];
                        for (int c4 = 0; c4 < 4; c4++) {
                            pos[c4][0] = X + M_CORN[0][c4][0] * S;
                            pos[c4][1] = y;
                            pos[c4][2] = Z + M_CORN[0][c4][2] * S;
                        }
                        int ao[4] = {3, 3, 3, 3};
                        uint8_t rgb[3];
                        lod_tint(t, tints, g, ci, cj, ds, df[5], rgb);
                        lod_quad(solid + (size_t)ns * 144, 0, pos, S, S, df[4], 65535, rgb,
                                 (ds < t->nst ? t->flags[ds] : 0) | flat, ao);
                    }
                    ns++;
                }
                // sides: this run minus the neighbour's runs
                for (int d = 0; d < 4; d++) {
                    const LCol *nb = &cells[(cj + SD[d][2]) * g + ci + SD[d][1]];
                    // (27/11) at the tile's edge the neighbour is another tile, maybe at another cell size: the side
                    // goes 2 cells + 2 blocks lower than the neighbour (a skirt) — no crack for the sky or the sun
                    LCol low;
                    int ni = ci + SD[d][1], nj = cj + SD[d][2];
                    if (ni < 1 || ni > n || nj < 1 || nj > n) {
                        low = *nb;
                        int m = 2 * s + 2;
                        for (int r = 0; r < low.n; r++) {
                            low.top[r] -= m;
                            if (low.top[r] < low.bot[r]) low.top[r] = low.bot[r];
                        }
                        nb = &low;
                    }
                    int lo = c->bot[q], hi = c->top[q];
                    // the uncovered intervals of [lo, hi): walk down from hi
                    int y1 = hi;
                    while (y1 > lo) {
                        // the neighbour's run covering y1-1, if any
                        int cov = -1;
                        for (int r = 0; r < nb->n; r++) if (nb->bot[r] <= y1 - 1 && y1 - 1 < nb->top[r]) { cov = r; break; }
                        if (cov >= 0) { y1 = nb->bot[cov] > lo ? nb->bot[cov] : lo; continue; }
                        // free from y1 down to the next neighbour run top (or lo)
                        int y0 = lo;
                        for (int r = 0; r < nb->n; r++) if (nb->top[r] <= y1 - 1 && nb->top[r] > y0) y0 = nb->top[r];
                        // bands: [hi-1, hi) top block, [hi-4, hi-1) sub, below deep
                        int bands[3][3] = {{hi - 1, hi, st}, {hi - 4, hi - 1, c->sub[q]}, {INT32_MIN / 2, hi - 4, c->deep[q]}};
                        for (int bi = 0; bi < 3; bi++) {
                            int a = bands[bi][0] > y0 ? bands[bi][0] : y0, bb = bands[bi][1] < y1 ? bands[bi][1] : y1;
                            if (bb <= a) continue;
                            if (fill) {
                                int bs = bands[bi][2];
                                const int32_t *bf = t->face + (size_t)(bs < t->nst ? bs : st) * 8;
                                int bfl = bs < t->nst ? t->flags[bs] : 0;
                                int f = SD[d][0];
                                float pos[4][3];
                                for (int c4 = 0; c4 < 4; c4++) {
                                    pos[c4][0] = X + M_CORN[f][c4][0] * S;
                                    pos[c4][1] = M_CORN[f][c4][1] > 0.5f ? (float)bb : (float)a;
                                    pos[c4][2] = Z + M_CORN[f][c4][2] * S;
                                }
                                int ao[4];
                                for (int c4 = 0; c4 < 4; c4++) ao[c4] = (M_CORN[f][c4][1] > 0.5f) ? 3 : (a == y0 && y0 > lo ? 1 : 2);
                                uint8_t rgb[3];
                                int tk = bf[7] >= 0 && bf[6] >= 0 ? bf[7] : bf[5], l2 = bf[6] >= 0 ? bf[6] : 65535;
                                lod_tint(t, tints, g, ci, cj, bs, tk, rgb);
                                lod_quad(solid + (size_t)ns * 144, f, pos, S, (float)(bb - a), bf[4], l2, rgb, bfl | flat | (bf[6] >= 0 ? 1 : 0), ao);
                            }
                            ns++;
                        }
                        y1 = y0;
                    }
                }
            }
        }
    free(cells);
    *nw = nwq;
    return ns;
}

// (06/12) a shader pack's vertices from SSA's (qtui/view3d_pack.PackRenderer.convert, the same arithmetic): VERT
// (36 bytes: pos 3f, uv 2f, layer u16, layer2 u16, tint 4u8, nrm 4i8, light 4u8) → PVERT (48 bytes: pos 3f, uv 2f,
// lm 2i16, col 4u8, nrm 4i8, mid 2f, tan 4i8, ent 2i16). n4 vertices (whole quads); the base copy of every vertex,
// then the overlay copy of the quads whose 4 corners have a second layer (layer2 != 65535). ent_lut: the pack's
// entity per layer (nlut layers); alpha4: the colour alpha per AO level 0..3; ids: water, lava, leaves, plant.
// out: n4 + 4 x (overlay quads) vertices. Returns the vertices written.
static inline int w3__abs8(int8_t x) { return x == -128 ? -128 : (x < 0 ? -x : x); }   // numpy's int8 abs

static void w3__pvert(const uint8_t *vv, const double *uvq, int lay, int white, const int64_t *ent_lut,
                      int64_t nlut, const uint8_t *alpha4, const int64_t *ids, uint8_t *o)
{
    const double INSET = 0.25 / 16.0, K = 1.0 - 2.0 * (0.25 / 16.0);
    memset(o, 0, 48);
    memcpy(o, vv, 12);                                           // pos
    int64_t col = lay % 64, row = lay / 64;
    float u = (float)((((double)col + INSET) + uvq[0] * K) / 64.0);
    float w = (float)((((double)row + INSET) + uvq[1] * K) / 64.0);
    memcpy(o + 12, &u, 4);
    memcpy(o + 16, &w, 4);
    const uint8_t *li = vv + 32;
    int16_t lm0 = (int16_t)((int)li[1] * 240 / 255), lm1 = (int16_t)((int)li[0] * 240 / 255);
    memcpy(o + 20, &lm0, 2);
    memcpy(o + 22, &lm1, 2);
    const uint8_t *tint = vv + 24;
    o[24] = white ? 255 : tint[0];
    o[25] = white ? 255 : tint[1];
    o[26] = white ? 255 : tint[2];
    const int8_t *nr = (const int8_t *)(vv + 28);
    int a = nr[3] < 0 ? 0 : (nr[3] > 3 ? 3 : nr[3]);
    o[27] = alpha4[a];
    o[28] = (uint8_t)nr[0];
    o[29] = (uint8_t)nr[1];
    o[30] = (uint8_t)nr[2];
    float mu = (float)(((double)col + 0.5) / 64.0), mv = (float)(((double)row + 0.5) / 64.0);
    memcpy(o + 32, &mu, 4);
    memcpy(o + 36, &mv, 4);
    int8_t *t = (int8_t *)(o + 40);
    int ny = w3__abs8(nr[1]) > 60, nx = w3__abs8(nr[0]) > 60;
    if (ny) t[0] = 127;
    if (nx) t[2] = nr[0] > 0 ? -127 : 127;
    if (!(ny || nx)) t[0] = nr[2] > 0 ? 127 : -127;
    t[3] = 127;
    int64_t e = (lay >= 0 && lay < nlut) ? ent_lut[lay] : 0;
    int fl = tint[3];
    if (e == 0 && (fl & 2)) e = ids[0];          // FL_WATER
    if (e == 0 && (fl & 32)) e = ids[1];         // FL_LAVA
    if (e == 0 && (fl & 4)) e = ids[2];          // FL_LEAVES
    if (e == 0 && (fl & 8)) e = ids[3];          // FL_PLANT
    int16_t e16 = (int16_t)e;
    memcpy(o + 44, &e16, 2);
}

W3_EXPORT int64_t w3_pack_convert(const uint8_t *v, int64_t n4, const int64_t *ent_lut, int64_t nlut,
                                  const uint8_t *alpha4, const int64_t *ids, uint8_t *out, int64_t nout)
{
    int64_t q = n4 / 4, k = 0, nov = 0;
    for (int64_t i = 0; i < q; i++) {
        const uint8_t *qv = v + i * 4 * 36;
        int all2 = 1;
        for (int c = 0; c < 4; c++) {
            uint16_t l2;
            memcpy(&l2, qv + c * 36 + 22, 2);
            if (l2 == 65535) all2 = 0;
        }
        if (all2) nov++;
    }
    if (q * 4 + nov * 4 > nout) return -1;
    double uvq[4][2];
    for (int pass = 0; pass < 2; pass++) {
        for (int64_t i = 0; i < q; i++) {
            const uint8_t *qv = v + i * 4 * 36;
            uint16_t lays[4], lays2[4];
            int all2 = 1;
            for (int c = 0; c < 4; c++) {
                memcpy(&lays[c], qv + c * 36 + 20, 2);
                memcpy(&lays2[c], qv + c * 36 + 22, 2);
                if (lays2[c] == 65535) all2 = 0;
            }
            if (pass == 1 && !all2) continue;
            // the quad's uv: one texture stretched over a repeated cell, or moved into [0, 1] (as numpy did)
            for (int d = 0; d < 2; d++) {
                double x[4], lo, hi;
                for (int c = 0; c < 4; c++) {
                    float f;
                    memcpy(&f, qv + c * 36 + 12 + 4 * d, 4);
                    x[c] = (double)f;
                }
                lo = hi = x[0];
                for (int c = 1; c < 4; c++) { if (x[c] < lo) lo = x[c]; if (x[c] > hi) hi = x[c]; }
                double rng = hi - lo;
                int big = rng > 1.0001;
                for (int c = 0; c < 4; c++) {
                    double y = x[c];
                    if (big) y = (y - lo) / (rng > 1e-6 ? rng : 1e-6);
                    else if (lo < -1e-4 || lo + rng > 1.0001) y = y - floor(lo);
                    uvq[c][d] = y < 0.0 ? 0.0 : (y > 1.0 ? 1.0 : y);
                }
            }
            for (int c = 0; c < 4; c++) {
                const uint8_t *vv = qv + c * 36;
                int fl = vv[27];
                int has2 = lays2[c] != 65535, tint_ov = (fl & 1) != 0;
                if (pass == 0)
                    w3__pvert(vv, uvq[c], lays[c], tint_ov && has2, ent_lut, nlut, alpha4, ids, out + k * 48);
                else
                    w3__pvert(vv, uvq[c], has2 ? lays2[c] : lays[c], !tint_ov, ent_lut, nlut, alpha4, ids,
                              out + k * 48);
                k++;
            }
        }
    }
    return k;
}
