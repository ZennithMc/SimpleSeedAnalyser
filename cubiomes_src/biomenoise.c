#ifdef __AVX2__
#include <immintrin.h>
#if defined(_WIN64) && defined(__GNUC__) && !defined(__clang__)
/* (see climbatch.inc.c: GCC bug 54412) */
__asm__(".macro vmovapd args:vararg\n\tvmovupd \\args\n.endm\n"
        ".macro vmovaps args:vararg\n\tvmovups \\args\n.endm\n"
        ".macro vmovdqa args:vararg\n\tvmovdqu \\args\n.endm\n");
#endif
#endif
#include "biomenoise.h"
#include <limits.h>

#include "tables/btree18.h"
#include "tables/btree192.h"
#include "tables/btree19.h"
#include "tables/btree20.h"
#include "tables/btree21wd.h"
#include "tables/btree262.h"
#include "tables/btree263.h"
#include "tables/btree264.h"   /* SSA (26.4): the game's own tree (RTree, 19 children), maxima - 1 (see tb_class) */

#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <math.h>
#include <float.h>


//==============================================================================
// Noise
//==============================================================================


void initSurfaceNoise(SurfaceNoise *sn, int dim, uint64_t seed)
{
    uint64_t s;
    setSeed(&s, seed);
    octaveInit(&sn->octmin, &s, sn->oct+0, -15, 16);
    octaveInit(&sn->octmax, &s, sn->oct+16, -15, 16);
    octaveInit(&sn->octmain, &s, sn->oct+32, -7, 8);
    if (dim == DIM_END)
    {
        sn->xzScale = 2.0;
        sn->yScale = 1.0;
        sn->xzFactor = 80;
        sn->yFactor = 160;
    }
    else // DIM_OVERWORLD
    {
        octaveInit(&sn->octsurf, &s, sn->oct+40, -3, 4);
        skipNextN(&s, 262*10);
        octaveInit(&sn->octdepth, &s, sn->oct+44, -15, 16);
        sn->xzScale = 0.9999999814507745;
        sn->yScale = 0.9999999814507745;
        sn->xzFactor = 80;
        sn->yFactor = 160;
    }
}

void initSurfaceNoiseBeta(SurfaceNoiseBeta *snb, uint64_t seed)
{
    uint64_t s;
    setSeed(&s, seed);

    octaveInitBeta(&snb->octmin, &s, snb->oct+0, 16, 684.412, 0.5, 1.0, 2.0);
    octaveInitBeta(&snb->octmax, &s, snb->oct+16, 16, 684.412, 0.5, 1.0, 2.0);
    octaveInitBeta(&snb->octmain, &s, snb->oct+32, 8, 684.412/80.0, 0.5, 1.0, 2.0);
    skipNextN(&s, 262*8);
    octaveInitBeta(&snb->octcontA, &s, snb->oct+40, 10, 1.121, 0.5, 1.0, 2.0);
    octaveInitBeta(&snb->octcontB, &s, snb->oct+50, 16, 200.0, 0.5, 1.0, 2.0);
}

double sampleSurfaceNoiseBetween(const SurfaceNoise *sn, int x, int y, int z,
    double noiseMin, double noiseMax)
{
    double persist, amp;
    double dx, dy, dz, sy;
    int i;

    double xzScale = 684.412 * sn->xzScale;
    double yScale = 684.412 * sn->yScale;
    double vmin = 0;
    double vmax = 0;

    persist = 1.0 / 32768.0;
    amp = 64.0;

    for (i = 15; i >= 0; i--)
    {
        dx = x * xzScale * persist;
        dz = z * xzScale * persist;
        sy = yScale * persist;
        dy = y * sy;

        vmin += samplePerlin(&sn->octmin.octaves[i], dx, dy, dz, sy, dy) * amp;
        vmax += samplePerlin(&sn->octmax.octaves[i], dx, dy, dz, sy, dy) * amp;
        if (vmin - amp > noiseMax && vmax - amp > noiseMax)
            return noiseMax;
        if (vmin + amp < noiseMin && vmax + amp < noiseMin)
            return noiseMin;

        amp *= 0.5;
        persist *= 2.0;
    }

    double xzStep = xzScale / sn->xzFactor;
    double yStep = yScale / sn->yFactor;
    double vmain = 0.5;

    persist = 1.0 / 128.0;
    amp = 0.05 * 128.0;

    for (i = 7; i >= 0; i--)
    {
        dx = x * xzStep * persist;
        dz = z * xzStep * persist;
        sy = yStep * persist;
        dy = y * sy;

        vmain += samplePerlin(&sn->octmain.octaves[i], dx, dy, dz, sy, dy) * amp;
        if (vmain - amp > 1) return vmax;
        if (vmain + amp < 0) return vmin;

        amp *= 0.5;
        persist *= 2.0;
    }

    return clampedLerp(vmain, vmin, vmax);
}

double sampleSurfaceNoise(const SurfaceNoise *sn, int x, int y, int z)
{
    double xzScale = 684.412 * sn->xzScale;
    double yScale = 684.412 * sn->yScale;
    double xzStep = xzScale / sn->xzFactor;
    double yStep = yScale / sn->yFactor;

    double minNoise = 0;
    double maxNoise = 0;
    double mainNoise = 0;
    double persist = 1.0;
    double contrib = 1.0;
    double dx, dy, dz, sy, ty;
    int i;

    for (i = 0; i < 16; i++)
    {
        dx = maintainPrecision(x * xzScale * persist);
        dy = maintainPrecision(y * yScale  * persist);
        dz = maintainPrecision(z * xzScale * persist);
        sy = yScale * persist;
        ty = y * sy;

        minNoise += samplePerlin(&sn->octmin.octaves[i], dx, dy, dz, sy, ty) * contrib;
        maxNoise += samplePerlin(&sn->octmax.octaves[i], dx, dy, dz, sy, ty) * contrib;

        if (i < 8)
        {
            dx = maintainPrecision(x * xzStep * persist);
            dy = maintainPrecision(y * yStep  * persist);
            dz = maintainPrecision(z * xzStep * persist);
            sy = yStep * persist;
            ty = y * sy;
            mainNoise += samplePerlin(&sn->octmain.octaves[i], dx, dy, dz, sy, ty) * contrib;
        }
        persist *= 0.5;
        contrib *= 2.0;
    }

    return clampedLerp(0.5 + 0.05*mainNoise, minNoise/512.0, maxNoise/512.0);
}

//==============================================================================
// Nether (1.16+) and End (1.9+) Biome Generation
//==============================================================================

void setNetherSeed(NetherNoise *nn, uint64_t seed)
{
    uint64_t s;
    setSeed(&s, seed);
    doublePerlinInit(&nn->temperature, &s, &nn->oct[0], &nn->oct[2], -7, 2);
    setSeed(&s, seed+1);
    doublePerlinInit(&nn->humidity, &s, &nn->oct[4], &nn->oct[6], -7, 2);
}

/* Gets the 3D nether biome at scale 1:4 (for 1.16+).
 */
int getNetherBiome(const NetherNoise *nn, int x, int y, int z, float *ndel)
{
    const float npoints[5][4] = {
        { 0,    0,      0,              nether_wastes       },
        { 0,   -0.5,    0,              soul_sand_valley    },
        { 0.4,  0,      0,              crimson_forest      },
        { 0,    0.5,    0.375*0.375,    warped_forest       },
        {-0.5,  0,      0.175*0.175,    basalt_deltas       },
    };

    y = 0;
    float temp = sampleDoublePerlin(&nn->temperature, x, y, z);
    float humidity = sampleDoublePerlin(&nn->humidity, x, y, z);

    int i, id = 0;
    float dmin = FLT_MAX;
    float dmin2 = FLT_MAX;
    for (i = 0; i < 5; i++)
    {
        float dx = npoints[i][0] - temp;
        float dy = npoints[i][1] - humidity;
        float dsq = dx*dx + dy*dy + npoints[i][2];
        if (dsq < dmin)
        {
            dmin2 = dmin;
            dmin = dsq;
            id = i;
        }
        else if (dsq < dmin2)
            dmin2 = dsq;
    }

    if (ndel)
        *ndel = sqrtf(dmin2) - sqrtf(dmin);

    id = (int) npoints[id][3];
    return id;
}


static void fillRad3D(int *out, int x, int y, int z, int sx, int sy, int sz,
    int id, float rad)
{
    int r, rsq;
    int i, j, k;
    r = (int) (rad);
    if (r <= 0)
        return;
    rsq = (int) floor(rad * rad);

    for (k = -r; k <= r; k++)
    {
        int ak = y+k;
        if (ak < 0 || ak >= sy)
            continue;
        int ksq = k*k;
        int *yout = &out[(int64_t)ak*sx*sz];

        for (j = -r; j <= r; j++)
        {
            int aj = z+j;
            if (aj < 0 || aj >= sz)
                continue;
            int jksq = j*j + ksq;
            for (i = -r; i <= r; i++)
            {
                int ai = x+i;
                if (ai < 0 || ai >= sx)
                    continue;
                int ijksq = i*i + jksq;
                if (ijksq > rsq)
                    continue;

                yout[(int64_t)aj*sx+ai] = id;
            }
        }
    }
}

int (*ssaNetherGrid)(const NetherNoise *nn, int *out, Range r);     // SSA (23/12): by tiles of 8 x 8 cells (climbatch.inc.c)

int mapNether3D(const NetherNoise *nn, int *out, Range r, float confidence)
{
    int64_t i, j, k;
    if (r.sy <= 0)
        r.sy = 1;
    if (ssaNetherGrid && r.scale > 3 && r.sx >= 3 && r.sz >= 3 && ssaNetherGrid(nn, out, r))
        return 0;
    if (r.scale <= 3)
    {
        printf("mapNether3D() invalid scale for this function\n");
        return 1;
    }
    int scale = r.scale / 4;

    memset(out, 0, sizeof(int) * r.sx*r.sy*r.sz);

    // The noisedelta is the distance between the first and second closest
    // biomes within the noise space. Dividing this by the greatest possible
    // gradient (~0.05) gives a minimum diameter of voxels around the sample
    // cell that will have the same biome.
    float invgrad = 1.0 / (confidence * 0.05 * 2) / scale;

    for (k = 0; k < r.sy; k++)
    {
        int *yout = &out[k*r.sx*r.sz];

        for (j = 0; j < r.sz; j++)
        {
            for (i = 0; i < r.sx; i++)
            {
                if (yout[j*r.sx+i])
                    continue;
                //yout[j*w+i] = getNetherBiome(nn, x+i, y+k, z+j, NULL);
                //continue;

                float noisedelta;
                int xi = (r.x+i)*scale;
                int yk = (r.y+k);
                int zj = (r.z+j)*scale;
                int v = getNetherBiome(nn, xi, yk, zj, &noisedelta);
                yout[j*r.sx+i] = v;
                float cellrad = noisedelta * invgrad;
                fillRad3D(out, i, j, k, r.sx, r.sy, r.sz, v, cellrad);
            }
        }
    }
    return 0;
}

int mapNether2D(const NetherNoise *nn, int *out, int x, int z, int w, int h)
{
    Range r = {4, x, z, w, h, 0, 1};
    return mapNether3D(nn, out, r, 1.0);
}

int genNetherScaled(const NetherNoise *nn, int *out, Range r, int mc, uint64_t sha)
{
    if (r.scale <= 0) r.scale = 4;
    if (r.sy == 0) r.sy = 1;

    uint64_t siz = (uint64_t)r.sx*r.sy*r.sz;

    if (mc <= MC_1_15)
    {
        uint64_t i;
        for (i = 0; i < siz; i++)
            out[i] = nether_wastes;
        return 0;
    }

    if (r.scale == 1)
    {
        Range s = getVoronoiSrcRange(r);
        int *src;
        if (siz > 1)
        {   // the source range is large enough that we can try optimizing
            src = out + siz;
            int err = mapNether3D(nn, src, s, 1.0);
            if (err)
                return err;
        }
        else
        {
            src = NULL;
        }

        int i, j, k;
        int *p = out;
        for (k = 0; k < r.sy; k++)
        {
            for (j = 0; j < r.sz; j++)
            {
                for (i = 0; i < r.sx; i++)
                {
                    int x4, z4, y4;
                    voronoiAccess3D(sha, r.x+i, r.y+k, r.z+j, &x4, &y4, &z4);
                    if (src)
                    {
                        x4 -= s.x; y4 -= s.y; z4 -= s.z;
                        *p = src[(int64_t)y4*s.sx*s.sz + (int64_t)z4*s.sx + x4];
                    }
                    else
                    {
                        *p = getNetherBiome(nn, x4, y4, z4, NULL);
                    }
                    p++;
                }
            }
        }
        return 0;
    }
    else
    {
        return mapNether3D(nn, out, r, 1.0);
    }
}


void setEndSeed(EndNoise *en, int mc, uint64_t seed)
{
    uint64_t s;
    setSeed(&s, seed);
    skipNextN(&s, 17292);
    perlinInit(&en->perlin, &s);
    en->mc = mc;
}

static int getEndBiome(int hx, int hz, const uint16_t *hmap, int hw)
{
    int i, j;
    const uint16_t ds[26] = { // (25-2*i)*(25-2*i)
        //  0    1    2    3    4    5    6    7    8    9   10   11   12
          625, 529, 441, 361, 289, 225, 169, 121,  81,  49,  25,   9,   1,
        // 13   14   15   16   17   18   19   20   21   22   23   24,  25
            1,   9,  25,  49,  81, 121, 169, 225, 289, 361, 441, 529, 625,
    };

    const uint16_t *p_dsi = ds + (hx < 0);
    const uint16_t *p_dsj = ds + (hz < 0);
    const uint16_t *p_elev = hmap;
    uint32_t h;

    if (abs(hx) <= 15 && abs(hz) <= 15)
        h = 64 * (hx*hx + hz*hz);
    else
        h = 14401;

    for (j = 0; j < 25; j++)
    {
        uint16_t dsj = p_dsj[j];
        uint16_t e;
        uint32_t u;

        // force unroll for(i=0;i<25;i++) in a cross compatible way
        #define x5(i,x)    { x; i++; x; i++; x; i++; x; i++; x; i++; }
        #define for25(i,x) { i = 0; x5(i,x) x5(i,x) x5(i,x) x5(i,x) x5(i,x) }
        for25(i,
            if unlikely(e = p_elev[i])
            {
                if ((u = (p_dsi[i] + (uint32_t)dsj) * e) < h)
                    h = u;
            }
        );
        #undef for25
        #undef x5
        p_elev += hw;
    }

    if (h < 3600)
        return end_highlands;
    else if (h <= 10000)
        return end_midlands;
    else if (h <= 14400)
        return end_barrens;

    return small_end_islands;
}

/* SSA (end): the small-island weight of an End grid point (the 1:16 grid of
 * mapEndBiome and getEndHeightNoise): 0, or (|rx|*3439 + |rz|*147) % 13 + 9 where
 * the simplex is below -0.9 outside the centre. A height column reads 25 x 25 of
 * them and the next column almost the same ones, so they are kept per thread
 * while the noise (its permutation, the only part sampleSimplex2D reads) stays
 * the same. Same values. */
#define EISLE_N 8192
typedef struct { int64_t x, z; uint32_t gen; uint16_t v; } EIsleCell;
typedef struct { uint8_t d[256]; uint32_t gen; EIsleCell c[EISLE_N]; } EIsleCache;
static __thread EIsleCache *g_eisle;

static EIsleCache *eisle_ctx(const EndNoise *en)
{
    if (!g_eisle && !(g_eisle = (EIsleCache*) calloc(1, sizeof(EIsleCache))))
        return NULL;
    EIsleCache *C = g_eisle;
    if (C->gen == 0 || memcmp(C->d, en->perlin.d, 256) != 0)
    {
        memcpy(C->d, en->perlin.d, 256);
        if (++C->gen == 0)
        {
            memset(C->c, 0, sizeof(C->c));
            C->gen = 1;
        }
    }
    return C;
}

static inline uint16_t eisle_raw(const EndNoise *en, int64_t rx, int64_t rz)
{
    uint64_t rsq = rx*rx + rz*rz;
    if (rsq > 4096 && sampleSimplex2D(&en->perlin, rx, rz) < -0.9f)
        return (uint16_t)((unsigned int)(
                fabsf((float)rx) * 3439.0f + fabsf((float)rz) * 147.0f
            ) % 13 + 9);
    return 0;
}

static inline uint16_t eisle(EIsleCache *C, const EndNoise *en, int64_t rx, int64_t rz)
{
    if (!C)
        return eisle_raw(en, rx, rz);
    uint32_t hh = ((uint32_t)rx * 0x9E3779B1u) ^ ((uint32_t)rz * 0x85EBCA6Bu);
    hh ^= hh >> 15;
    EIsleCell *e = &C->c[hh & (EISLE_N - 1)];
    if (e->gen == C->gen && e->x == rx && e->z == rz)
        return e->v;
    uint16_t v = eisle_raw(en, rx, rz);
    e->x = rx; e->z = rz; e->v = v; e->gen = C->gen;
    return v;
}

#ifdef __AVX2__
/* SSA (23/12): sampleSimplex2D(p, x + i, z) < -0.9f for i < 8, by eight in single precision (the lattice in double):
 * bit i of the result; *near_: those within 1e-3 of the limit, for the exact function. */
static __attribute__((noinline)) unsigned simplex8(const PerlinNoise *p, int64_t x, int64_t z, unsigned *near_)
{
    const double SKEW = 0.5 * (sqrt(3) - 1.0), UNSKEW = (3.0 - sqrt(3)) / 6.0;
    const __m256d y = _mm256_set1_pd((double) z);
    __m128i hx4[2], hz4[2]; __m128 X4[2], Y4[2];
    for (int k = 0; k < 2; k++)
    {
        const __m256d a = _mm256_add_pd(_mm256_set1_pd((double)(x + 4*k)), _mm256_setr_pd(0, 1, 2, 3));
        const __m256d hf = _mm256_mul_pd(_mm256_add_pd(a, y), _mm256_set1_pd(SKEW));
        const __m256d hx = _mm256_floor_pd(_mm256_add_pd(a, hf)), hz = _mm256_floor_pd(_mm256_add_pd(y, hf));
        const __m256d m = _mm256_mul_pd(_mm256_add_pd(hx, hz), _mm256_set1_pd(UNSKEW));
        X4[k] = _mm256_cvtpd_ps(_mm256_sub_pd(a, _mm256_sub_pd(hx, m)));
        Y4[k] = _mm256_cvtpd_ps(_mm256_sub_pd(y, _mm256_sub_pd(hz, m)));
        hx4[k] = _mm256_cvtpd_epi32(hx); hz4[k] = _mm256_cvtpd_epi32(hz);
    }
    const __m256 x0 = _mm256_set_m128(X4[1], X4[0]), y0 = _mm256_set_m128(Y4[1], Y4[0]);
    const __m256i hx = _mm256_set_m128i(hx4[1], hx4[0]), hz = _mm256_set_m128i(hz4[1], hz4[0]);
    const __m256i one = _mm256_set1_epi32(1), ff = _mm256_set1_epi32(255);
    const __m256i ox = _mm256_and_si256(_mm256_castps_si256(_mm256_cmp_ps(x0, y0, _CMP_GT_OQ)), one), oz = _mm256_xor_si256(ox, one);
    const __m256 u = _mm256_set1_ps((float) UNSKEW), u2 = _mm256_set1_ps((float)(2.0 * UNSKEW - 1.0));
    const __m256 X[3] = { x0, _mm256_add_ps(_mm256_sub_ps(x0, _mm256_cvtepi32_ps(ox)), u), _mm256_add_ps(x0, u2) };
    const __m256 Y[3] = { y0, _mm256_add_ps(_mm256_sub_ps(y0, _mm256_cvtepi32_ps(oz)), u), _mm256_add_ps(y0, u2) };
    const __m256i dx[3] = { _mm256_setzero_si256(), ox, one }, dz[3] = { _mm256_setzero_si256(), oz, one };
    const __m256 GX = _mm256_setr_ps(1, -1, 1, -1, 1, -1, 1, -1), GY = _mm256_setr_ps(1, 1, -1, -1, 0, 0, 0, 0);
    const __m256 GY2 = _mm256_setr_ps(1, -1, 1, -1, 1, -1, 1, -1);
    __m256 t = _mm256_setzero_ps();
    for (int c = 0; c < 3; c++)
    {   // (the table is followed by the rest of the structure: 4 bytes can be read from its last one)
        __m256i g = _mm256_i32gather_epi32((const int*) p->d, _mm256_and_si256(_mm256_add_epi32(hz, dz[c]), ff), 1);
        g = _mm256_add_epi32(_mm256_add_epi32(_mm256_and_si256(g, ff), hx), dx[c]);
        g = _mm256_and_si256(_mm256_i32gather_epi32((const int*) p->d, _mm256_and_si256(g, ff), 1), ff);
        const __m256i q = _mm256_srli_epi32(_mm256_mullo_epi32(g, _mm256_set1_epi32(43)), 9);          // g / 12
        g = _mm256_sub_epi32(g, _mm256_mullo_epi32(q, _mm256_set1_epi32(12)));
        const __m256 hi = _mm256_castsi256_ps(_mm256_cmpgt_epi32(g, _mm256_set1_epi32(7)));
        const __m256 gx = _mm256_andnot_ps(hi, _mm256_permutevar8x32_ps(GX, g));
        const __m256 gy = _mm256_blendv_ps(_mm256_permutevar8x32_ps(GY, g), _mm256_permutevar8x32_ps(GY2, g), hi);
        __m256 r = _mm256_sub_ps(_mm256_sub_ps(_mm256_set1_ps(0.5f), _mm256_mul_ps(X[c], X[c])), _mm256_mul_ps(Y[c], Y[c]));
        r = _mm256_max_ps(r, _mm256_setzero_ps());
        r = _mm256_mul_ps(r, r);
        t = _mm256_add_ps(t, _mm256_mul_ps(_mm256_mul_ps(r, r), _mm256_add_ps(_mm256_mul_ps(gx, X[c]), _mm256_mul_ps(gy, Y[c]))));
    }
    t = _mm256_mul_ps(t, _mm256_set1_ps(70.0f));
    const unsigned lo = (unsigned) _mm256_movemask_ps(_mm256_cmp_ps(t, _mm256_set1_ps(-0.901f), _CMP_LT_OQ));
    const unsigned up = (unsigned) _mm256_movemask_ps(_mm256_cmp_ps(t, _mm256_set1_ps(-0.899f), _CMP_LT_OQ));
    *near_ = up & ~lo;
    return lo;
}
#endif

/* the weights of the points rx .. rx + n - 1 of a row (eisle), those not known by eight */
static void eisle_row(EIsleCache *C, const EndNoise *en, int64_t rx, int64_t rz, int n, uint16_t *out)
{
    int i = 0;
#ifdef __AVX2__
    for (; i + 8 <= n; i += 8)
    {
        unsigned miss = C ? 0 : 255;
        for (int k = 0; C && k < 8; k++)
        {
            uint32_t hh = ((uint32_t)(rx+i+k) * 0x9E3779B1u) ^ ((uint32_t)rz * 0x85EBCA6Bu);
            hh ^= hh >> 15;
            const EIsleCell *e = &C->c[hh & (EISLE_N - 1)];
            if (e->gen == C->gen && e->x == rx+i+k && e->z == rz) out[i+k] = e->v;
            else miss |= 1u << k;
        }
        if (__builtin_popcount(miss) < 4)       // (one point alone: a third of the eight)
        {
            for (; miss; miss &= miss - 1)
            {
                const int k = __builtin_ctz(miss);
                out[i+k] = eisle(C, en, rx+i+k, rz);
            }
            continue;
        }
        unsigned nr, m = simplex8(&en->perlin, rx + i, rz, &nr);
        for (int k = 0; k < 8; k++)
        {
            const int64_t x = rx + i + k;
            uint16_t v = 0;
            if ((nr >> k) & 1)
                v = eisle_raw(en, x, rz);
            else if (((m >> k) & 1) && x*x + rz*rz > 4096)
                v = (uint16_t)((unsigned int)(fabsf((float)x) * 3439.0f + fabsf((float)rz) * 147.0f) % 13 + 9);
            out[i+k] = v;
            if (C)
            {
                uint32_t hh = ((uint32_t)x * 0x9E3779B1u) ^ ((uint32_t)rz * 0x85EBCA6Bu);
                hh ^= hh >> 15;
                EIsleCell *e = &C->c[hh & (EISLE_N - 1)];
                e->x = x; e->z = rz; e->v = v; e->gen = C->gen;
            }
        }
    }
#endif
    for (; i < n; i++)
        out[i] = eisle(C, en, rx + i, rz);
}

int mapEndBiome(const EndNoise *en, int *out, int x, int z, int w, int h)
{
    int64_t i, j;
    int64_t hw = w + 26;
    int64_t hh = h + 26;
    uint16_t *hmap = (uint16_t*) malloc(sizeof(*hmap) * hw * hh);
    EIsleCache *C = (hw * hh <= 4096) ? eisle_ctx(en) : NULL;   // SSA (end)

    for (j = 0; j < hh; j++)
    {
        uint16_t *row = hmap + (int64_t)j*hw;
        if (w * (int64_t)h > 4)
            eisle_row(C, en, (int64_t)x - 12, (int64_t)z + j - 12, (int)hw, row);
        else                                        // (a cell alone: its neighbour asked just before, most often)
            for (i = 0; i < hw; i++)
                row[i] = eisle(C, en, (int64_t)x + i - 12, (int64_t)z + j - 12);
        for (i = 0; i < hw; i++)
            row[i] *= row[i];
    }

    for (j = 0; j < h; j++)
    {
        for (i = 0; i < w; i++)
        {
            int64_t hx = (i+x);
            int64_t hz = (j+z);
            uint64_t rsq = hx * hx + hz * hz;

            if (rsq <= 4096L)
                out[j*w+i] = the_end;
            else
            {
                hx = 2*hx + 1;
                hz = 2*hz + 1;
                if (en->mc > MC_1_13)
                {   // add outer end rings
                    rsq = hx * hx + hz * hz;
                    if ((int)rsq < 0)
                    {
                        out[j*w+i] = end_barrens;
                        continue;
                    }
                }
                uint16_t *p_elev = &hmap[(hz/2-z)*hw + (hx/2-x)];
                out[j*w+i] = getEndBiome(hx, hz, p_elev, hw);
            }
        }
    }

    free(hmap);
    return 0;
}

int mapEnd(const EndNoise *en, int *out, int x, int z, int w, int h)
{
    int cx = x >> 2;
    int cz = z >> 2;
    int64_t cw = ((x+w) >> 2) + 1 - cx;
    int64_t ch = ((z+h) >> 2) + 1 - cz;

    int *buf = (int*) malloc(sizeof(int) * cw * ch);
    mapEndBiome(en, buf, cx, cz, cw, ch);

    int i, j;

    for (j = 0; j < h; j++)
    {
        int cj = ((z+j) >> 2) - cz;
        for (i = 0; i < w; i++)
        {
            int ci = ((x+i) >> 2) - cx;
            int v = buf[cj*cw+ci];
            out[j*w+i] = v;
        }
    }

    free(buf);
    return 0;
}

/* Samples the End height. The coordinates used here represent eight blocks per
 * cell. By default a range of 12 cells is sampled, which can be overriden for
 * optimization purposes.
 */
float getEndHeightNoise(const EndNoise *en, int x, int z, int range)
{
    int hx = x / 2;
    int hz = z / 2;
    int oddx = x % 2;
    int oddz = z % 2;
    int i, j;

    int64_t h = 64 * (x*(int64_t)x + z*(int64_t)z);
    if (range == 0)
        range = 12;

    EIsleCache *C = eisle_ctx(en);                   // SSA (end)
    uint16_t row[64];
    for (j = -range; j <= range; j++)
    {
        const int rows = 2*range + 1 <= 64;
        if (rows)
            eisle_row(C, en, (int64_t)hx - range, (int64_t)hz + j, 2*range + 1, row);
        for (i = -range; i <= range; i++)
        {
            int64_t rx = hx + i;
            int64_t rz = hz + j;
            uint64_t rsq;
            uint16_t v = rows ? row[i + range] : eisle(C, en, rx, rz);
            if (v)
            {
                rx = (oddx - i * 2);
                rz = (oddz - j * 2);
                rsq = rx*rx + rz*rz;
                int64_t noise = rsq * v*v;
                if (noise < h)
                    h = noise;
            }
        }
    }

    float ret = 100 - sqrtf((float) h);
    if (ret < -100) ret = -100;
    if (ret > 80) ret = 80;
    return ret;
}

void sampleNoiseColumnEnd(double column[],
    const SurfaceNoise *sn, const EndNoise *en, int x, int z,
    int colymin, int colymax)
{
    // clamped (32 + 46 - y) / 64.0
    static const double upper_drop[] = {
           1.0,    1.0,    1.0,    1.0,    1.0,    1.0,    1.0,    1.0, // 0-7
           1.0,    1.0,    1.0,    1.0,    1.0,    1.0,    1.0, 63./64, // 8-15
        62./64, 61./64, 60./64, 59./64, 58./64, 57./64, 56./64, 55./64, // 16-23
        54./64, 53./64, 52./64, 51./64, 50./64, 49./64, 48./64, 47./64, // 24-31
        46./64 // 32
    };
    // clamped (y - 1) / 7.0
    static const double lower_drop[] = {
          0.0,  0.0, 1./7, 2./7, 3./7, 4./7, 5./7, 6./7, // 0-7
          1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0, // 8-15
          1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0, // 16-23
          1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0,  1.0, // 24-31
          1.0, // 32
    };

    int y;
    if (en->mc > MC_1_13)
    {   // add outer end rings
        uint64_t rsq = (uint64_t) x * x + (uint64_t) z * z;
        if ((int)rsq < 0)
        {
            for (y = colymin; y <= colymax; y++)
                column[y - colymin] = nan("");
            return;
        }
    }

    // depth is between [-108, +72]
    // noise is between [-128, +128]
    // for a sold block we need the upper drop as:
    //  (72 + 128) * u - 3000 * (1-u) > 0 => upper_drop = u < 15/16
    // which occurs at y = 18 for the highest relevant noise cell
    // for the lower drop we need:
    //  (72 + 128) * l - 30 * (1-l) > 0 => lower_drop = l > 3/23
    // which occurs at y = 3 for the lowest relevant noise cell

    double depth = getEndHeightNoise(en, x, z, 0) - 8.0f;
    for (y = colymin; y <= colymax; y++)
    {
        if (lower_drop[y] == 0.0) {
            column[y - colymin] = -30;
            continue;
        }
        double noise = sampleSurfaceNoiseBetween(sn, x, y, z, -128, +128);
        double clamped = noise + depth;
        clamped = lerp(upper_drop[y], -3000, clamped);
        clamped = lerp(lower_drop[y], -30, clamped);
        column[y - colymin] = clamped;
    }
}

/* Given bordering noise columns and a fractional position between those,
 * determine the surface block height (i.e. where the interpolated noise > 0).
 * Note that the noise columns should be of size: ncolxz[ colymax-colymin+1 ]
 */
int getSurfaceHeight(
        const double ncol00[], const double ncol01[],
        const double ncol10[], const double ncol11[],
        int colymin, int colymax, int blockspercell, double dx, double dz)
{
    int y, celly;
    for (celly = colymax-1; celly >= colymin; celly--)
    {
        int idx = celly - colymin;
        double v000 = ncol00[idx];
        double v001 = ncol01[idx];
        double v100 = ncol10[idx];
        double v101 = ncol11[idx];
        double v010 = ncol00[idx+1];
        double v011 = ncol01[idx+1];
        double v110 = ncol10[idx+1];
        double v111 = ncol11[idx+1];

        for (y = blockspercell - 1; y >= 0; y--)
        {
            double dy = y / (double) blockspercell;
            double noise = lerp3(dy, dx, dz, // Note: not x, y, z
                v000, v010, v100, v110,
                v001, v011, v101, v111);
            if (noise > 0)
                return celly * blockspercell + y;
        }
    }
    return 0;
}

int getEndSurfaceHeight(int mc, uint64_t seed, int x, int z)
{
    EndNoise en;
    setEndSeed(&en, mc, seed);

    SurfaceNoise sn;
    initSurfaceNoise(&sn, DIM_END, seed);

    // end noise columns vary on a grid of cell size = eight
    int cellx = (x >> 3);
    int cellz = (z >> 3);
    double dx = (x & 7) / 8.0;
    double dz = (z & 7) / 8.0;

    // abusing enum for local compile time constants rather than enumeration
    enum { y0 = 0, y1 = 32, yn = y1-y0+1 };
    double ncol00[yn];
    double ncol01[yn];
    double ncol10[yn];
    double ncol11[yn];
    sampleNoiseColumnEnd(ncol00, &sn, &en, cellx, cellz, y0, y1);
    sampleNoiseColumnEnd(ncol01, &sn, &en, cellx, cellz+1, y0, y1);
    sampleNoiseColumnEnd(ncol10, &sn, &en, cellx+1, cellz, y0, y1);
    sampleNoiseColumnEnd(ncol11, &sn, &en, cellx+1, cellz+1, y0, y1);

    return getSurfaceHeight(ncol00, ncol01, ncol10, ncol11, y0, y1, 4, dx, dz);
}

int mapEndSurfaceHeight(float *y, const EndNoise *en, const SurfaceNoise *sn,
    int x, int z, int w, int h, int scale, int ymin)
{
    if (scale != 1 && scale != 2 && scale != 4 && scale != 8)
        return 1;

    int y0 = ymin >> 2;
    if (y0 <  2) y0 =  2;
    if (y0 > 17) y0 = 17;
    int y1 = 18;
    int yn = y1 - y0 + 1;
    double cellmid = scale > 1 ? scale / 16.0 : 0;
    int cellsiz = 8 / scale;
    int cx = floordiv(x, cellsiz);
    int cz = floordiv(z, cellsiz);
    int cw = floordiv(x + w - 1, cellsiz) - cx + 2;
    int i, j;

    double *buf = malloc(sizeof(double) * yn * cw * 2);
    double *ncol[2];
    ncol[0] = buf;
    ncol[1] = buf + yn * cw;

    for (i = 0; i < cw; i++)
        sampleNoiseColumnEnd(ncol[1]+i*yn, sn, en, cx+i, cz+0, y0, y1);

    for (j = 0; j < h; j++)
    {
        int cj = floordiv(z + j, cellsiz);
        int dj = z + j - cj * cellsiz;
        if (j == 0 || dj == 0)
        {
            double *tmp = ncol[0];
            ncol[0] = ncol[1];
            ncol[1] = tmp;
            for (i = 0; i < cw; i++)
                sampleNoiseColumnEnd(ncol[1]+i*yn, sn, en, cx+i, cj+1, y0, y1);
        }

        for (i = 0; i < w; i++)
        {
            int ci = floordiv(x + i, cellsiz);
            int di = x + i - ci * cellsiz;
            double dx = di / (double) cellsiz + cellmid;
            double dz = dj / (double) cellsiz + cellmid;
            double *ncol0 = ncol[0] + (ci - cx) * yn;
            double *ncol1 = ncol[1] + (ci - cx) * yn;
            y[j*w+i] = getSurfaceHeight(ncol0, ncol1, ncol0+yn, ncol1+yn,
                y0, y1, 4, dx, dz);
        }
    }

    free(buf);
    return 0;
}

int genEndScaled(const EndNoise *en, int *out, Range r, int mc, uint64_t sha)
{
    if (mc < MC_1_0)
        return 1;
    if (r.sy == 0)
        r.sy = 1;

    if (mc <= MC_1_8)
    {
        uint64_t i, siz = (uint64_t)r.sx*r.sy*r.sz;
        for (i = 0; i < siz; i++)
            out[i] = the_end;
        return 0;
    }

    int err, iy;

    if (r.scale == 1)
    {
        Range s = getVoronoiSrcRange(r);
        err = mapEnd(en, out, s.x, s.z, s.sx, s.sz);
        if (err) return err;

        if (mc <= MC_1_14)
        {   // up to 1.14 voronoi noise is planar
            Layer lvoronoi;
            memset(&lvoronoi, 0, sizeof(Layer));
            lvoronoi.startSalt = getLayerSalt(10);
            err = mapVoronoi114(&lvoronoi, out, r.x, r.z, r.sx, r.sz);
            if (err) return err;
        }
        else
        {   // in 1.15 voronoi noise varies vertically in the End
            int *src = out + (int64_t)r.sx*r.sy*r.sz;
            memmove(src, out, sizeof(int)*s.sx*s.sz);
            for (iy = 0; iy < r.sy; iy++)
            {
                mapVoronoiPlane(
                    sha, out+r.sx*r.sz*iy, src,
                    r.x,r.z,r.sx,r.sz, r.y+iy,
                    s.x,s.z,s.sx,s.sz);
            }
            return 0; // 3D expansion is done => return
        }
    }
    else if (r.scale == 4)
    {
        err = mapEnd(en, out, r.x, r.z, r.sx, r.sz);
        if (err) return err;
    }
    else if (r.scale == 16)
    {
        err = mapEndBiome(en, out, r.x, r.z, r.sx, r.sz);
        if (err) return err;
    }
    else
    {
        float d = r.scale / 8.0;
        int i, j;
        for (j = 0; j < r.sz; j++)
        {
            for (i = 0; i < r.sx; i++)
            {
                int64_t hx = (int64_t)((i+r.x) * d);
                int64_t hz = (int64_t)((j+r.z) * d);
                uint64_t rsq = hx*hx + hz*hz;
                if (rsq <= 16384L)
                {
                    out[j*r.sx+i] = the_end;
                    continue;
                }
                else if (mc > MC_1_13 && (int)(rsq) < 0)
                {
                    out[j*r.sx+i] = end_barrens;
                    continue;
                }
                float h = getEndHeightNoise(en, hx, hz, 4);
                if (h > 40)
                    out[j*r.sx+i] = end_highlands;
                else if (h >= 0)
                    out[j*r.sx+i] = end_midlands;
                else if (h >= -20)
                    out[j*r.sx+i] = end_barrens;
                else
                    out[j*r.sx+i] = small_end_islands;
            }
        }
    }

    // expanding 2D into 3D
    for (iy = 1; iy < r.sy; iy++)
    {
        int64_t i, siz = (int64_t)r.sx*r.sz;
        for (i = 0; i < siz; i++)
            out[iy*siz + i] = out[i];
    }

    return 0;
}


//==============================================================================
// Overworld and Nether Biome Generation 1.18
//==============================================================================

static int init_climate_seed(
    DoublePerlinNoise *dpn, PerlinNoise *oct,
    uint64_t xlo, uint64_t xhi, int large, int nptype, int nmax
    )
{
    Xoroshiro pxr;
    int n = 0;

    switch (nptype)
    {
    case NP_SHIFT: {
        static const double amp[] = {1, 1, 1, 0};
        // md5 "minecraft:offset"
        pxr.lo = xlo ^ 0x080518cf6af25384;
        pxr.hi = xhi ^ 0x3f3dfb40a54febd5;
        n += xDoublePerlinInit(dpn, &pxr, oct, amp, -3, 4, nmax);
        } break;

    case NP_TEMPERATURE: {
        static const double amp[] = {1.5, 0, 1, 0, 0, 0};
        // md5 "minecraft:temperature" or "minecraft:temperature_large"
        pxr.lo = xlo ^ (large ? 0x944b0073edf549db : 0x5c7e6b29735f0d7f);
        pxr.hi = xhi ^ (large ? 0x4ff44347e9d22b96 : 0xf7d86f1bbc734988);
        n += xDoublePerlinInit(dpn, &pxr, oct, amp, large ? -12 : -10, 6, nmax);
        } break;

    case NP_HUMIDITY: {
        static const double amp[] = {1, 1, 0, 0, 0, 0};
        // md5 "minecraft:vegetation" or "minecraft:vegetation_large"
        pxr.lo = xlo ^ (large ? 0x71b8ab943dbd5301 : 0x81bb4d22e8dc168e);
        pxr.hi = xhi ^ (large ? 0xbb63ddcf39ff7a2b : 0xf1c8b4bea16303cd);
        n += xDoublePerlinInit(dpn, &pxr, oct, amp, large ? -10 : -8, 6, nmax);
        } break;

    case NP_CONTINENTALNESS: {
        static const double amp[] = {1, 1, 2, 2, 2, 1, 1, 1, 1};
        // md5 "minecraft:continentalness" or "minecraft:continentalness_large"
        pxr.lo = xlo ^ (large ? 0x9a3f51a113fce8dc : 0x83886c9d0ae3a662);
        pxr.hi = xhi ^ (large ? 0xee2dbd157e5dcdad : 0xafa638a61b42e8ad);
        n += xDoublePerlinInit(dpn, &pxr, oct, amp, large ? -11 : -9, 9, nmax);
        } break;

    case NP_EROSION: {
        static const double amp[] = {1, 1, 0, 1, 1};
        // md5 "minecraft:erosion" or "minecraft:erosion_large"
        pxr.lo = xlo ^ (large ? 0x8c984b1f8702a951 : 0xd02491e6058f6fd8);
        pxr.hi = xhi ^ (large ? 0xead7b1f92bae535f : 0x4792512c94c17a80);
        n += xDoublePerlinInit(dpn, &pxr, oct, amp, large ? -11 : -9, 5, nmax);
        } break;

    case NP_WEIRDNESS: {
        static const double amp[] = {1, 2, 1, 0, 0, 0};
        // md5 "minecraft:ridge"
        pxr.lo = xlo ^ 0xefc8ef4d36102b34;
        pxr.hi = xhi ^ 0x1beeeb324a0f24ea;
        n += xDoublePerlinInit(dpn, &pxr, oct, amp, -7, 6, nmax);
        } break;

    default:
        printf("unsupported climate parameter %d\n", nptype);
        exit(1);
    }
    return n;
}

void setBiomeSeed(BiomeNoise *bn, uint64_t seed, int large)
{
    Xoroshiro pxr;
    xSetSeed(&pxr, seed);
    uint64_t xlo = xNextLong(&pxr);
    uint64_t xhi = xNextLong(&pxr);

    int n = 0, i = 0;
    for (; i < NP_MAX; i++)
        n += init_climate_seed(&bn->climate[i], bn->oct+n, xlo, xhi, large, i, -1);

    if ((size_t)n > sizeof(bn->oct) / sizeof(*bn->oct))
    {
        printf("setBiomeSeed(): BiomeNoise is malformed, buffer too small\n");
        exit(1);
    }
    bn->nptype = -1;
}

/* SSA (bio): one climate noise of setBiomeSeed(bn, seed, large) — the same
 * octaves, built alone (the others untouched). Returns the octaves used. */
int setBiomeSeedPara(DoublePerlinNoise *dpn, PerlinNoise *oct, uint64_t seed,
    int large, int nptype)
{
    Xoroshiro pxr;
    xSetSeed(&pxr, seed);
    uint64_t xlo = xNextLong(&pxr);
    uint64_t xhi = xNextLong(&pxr);
    return init_climate_seed(dpn, oct, xlo, xhi, large, nptype, -1);
}

void setBetaBiomeSeed(BiomeNoiseBeta *bnb, uint64_t seed)
{
    uint64_t seedScratch;
    setSeed(&seedScratch, seed*9871);
    octaveInitBeta(bnb->climate, &seedScratch, bnb->oct,
        4, 0.025/1.5, 0.25, 0.55, 2.0);
    setSeed(&seedScratch, seed*39811);
    octaveInitBeta(bnb->climate+1, &seedScratch, bnb->oct+4,
        4, 0.05/1.5, 1./3, 0.55, 2.0);
    setSeed(&seedScratch, seed*0x84a59L);
    octaveInitBeta(bnb->climate+2, &seedScratch, bnb->oct+8,
        2, 0.25/1.5, 10./17, 0.55, 2.0);
    bnb->nptype = -1;
}


enum { SP_CONTINENTALNESS, SP_EROSION, SP_RIDGES, SP_WEIRDNESS };

static void addSplineVal(Spline *rsp, float loc, Spline *val, float der)
{
    rsp->loc[rsp->len] = loc;
    rsp->val[rsp->len] = val;
    rsp->der[rsp->len] = der;
    rsp->len++;
    //if (rsp->len > 12) {
    //    printf("addSplineVal(): too many spline points\n");
    //    exit(1);
    //}
}

static Spline *createFixSpline(SplineStack *ss, float val)
{
    FixSpline *sp = &ss->fstack[ss->flen++];
    sp->len = 1;
    sp->val = val;
    return (Spline*)sp;
}

static float getOffsetValue(float weirdness, float continentalness)
{
    float f0 = 1.0F - (1.0F - continentalness) * 0.5F;
    float f1 = 0.5F * (1.0F - continentalness);
    float f2 = (weirdness + 1.17F) * 0.46082947F;
    float off = f2 * f0 - f1;
    if (weirdness < -0.7F)
        return off > -0.2222F ? off : -0.2222F;
    else
        return off > 0 ? off : 0;
}

static Spline *createSpline_38219(SplineStack *ss, float f, int bl)
{
    Spline *sp = &ss->stack[ss->len++];
    sp->typ = SP_RIDGES;

    float i = getOffsetValue(-1.0F, f);
    float k = getOffsetValue( 1.0F, f);
    float l = 1.0F - (1.0F - f) * 0.5F;
    float u = 0.5F * (1.0F - f);
    l = u / (0.46082947F * l) - 1.17F;

    if (-0.65F < l && l < 1.0F)
    {
        float p, q, r, s;
        u = getOffsetValue(-0.65F, f);
        p = getOffsetValue(-0.75F, f);
        q = (p - i) * 4.0F;
        r = getOffsetValue(l, f);
        s = (k - r) / (1.0F - l);

        addSplineVal(sp, -1.0F,     createFixSpline(ss, i), q);
        addSplineVal(sp, -0.75F,    createFixSpline(ss, p), 0);
        addSplineVal(sp, -0.65F,    createFixSpline(ss, u), 0);
        addSplineVal(sp, l-0.01F,   createFixSpline(ss, r), 0);
        addSplineVal(sp, l,         createFixSpline(ss, r), s);
        addSplineVal(sp, 1.0F,      createFixSpline(ss, k), s);
    }
    else
    {
        u = (k - i) * 0.5F;
        if (bl) {
            addSplineVal(sp, -1.0F, createFixSpline(ss, i > 0.2 ? i : 0.2), 0);
            addSplineVal(sp,  0.0F, createFixSpline(ss, lerp(0.5F, i, k)), u);
        } else {
            addSplineVal(sp, -1.0F, createFixSpline(ss, i), u);
        }
        addSplineVal(sp, 1.0F,      createFixSpline(ss, k), u);
    }
    return sp;
}

static Spline *createFlatOffsetSpline(
    SplineStack *ss, float f, float g, float h, float i, float j, float k)
{
    Spline *sp = &ss->stack[ss->len++];
    sp->typ = SP_RIDGES;

    float l = 0.5F * (g - f); if (l < k) l = k;
    float m = 5.0F * (h - g);

    addSplineVal(sp, -1.0F, createFixSpline(ss, f), l);
    addSplineVal(sp, -0.4F, createFixSpline(ss, g), l < m ? l : m);
    addSplineVal(sp,  0.0F, createFixSpline(ss, h), m);
    addSplineVal(sp,  0.4F, createFixSpline(ss, i), 2.0F*(i-h));
    addSplineVal(sp,  1.0F, createFixSpline(ss, j), 0.7F*(j-i));

    return sp;
}

static Spline *createLandSpline(
    SplineStack *ss, float f, float g, float h, float i, float j, float k, int bl)
{
    Spline *sp1 = createSpline_38219(ss, lerp(i, 0.6F, 1.5F), bl);
    Spline *sp2 = createSpline_38219(ss, lerp(i, 0.6F, 1.0F), bl);
    Spline *sp3 = createSpline_38219(ss, i, bl);
    const float ih = 0.5F * i;
    Spline *sp4 = createFlatOffsetSpline(ss, f-0.15F, ih, ih, ih, i*0.6F, 0.5F);
    Spline *sp5 = createFlatOffsetSpline(ss, f, j*i, g*i, ih, i*0.6F, 0.5F);
    Spline *sp6 = createFlatOffsetSpline(ss, f, j, j, g, h, 0.5F);
    Spline *sp7 = createFlatOffsetSpline(ss, f, j, j, g, h, 0.5F);

    Spline *sp8 = &ss->stack[ss->len++];
    sp8->typ = SP_RIDGES;
    addSplineVal(sp8, -1.0F, createFixSpline(ss, f), 0.0F);
    addSplineVal(sp8, -0.4F, sp6, 0.0F);
    addSplineVal(sp8,  0.0F, createFixSpline(ss, h + 0.07F), 0.0F);

    Spline *sp9 = createFlatOffsetSpline(ss, -0.02F, k, k, g, h, 0.0F);
    Spline *sp = &ss->stack[ss->len++];
    sp->typ = SP_EROSION;
    addSplineVal(sp, -0.85F, sp1, 0.0F);
    addSplineVal(sp, -0.7F,  sp2, 0.0F);
    addSplineVal(sp, -0.4F,  sp3, 0.0F);
    addSplineVal(sp, -0.35F, sp4, 0.0F);
    addSplineVal(sp, -0.1F,  sp5, 0.0F);
    addSplineVal(sp,  0.2F,  sp6, 0.0F);
    if (bl) {
        addSplineVal(sp, 0.4F,  sp7, 0.0F);
        addSplineVal(sp, 0.45F, sp8, 0.0F);
        addSplineVal(sp, 0.55F, sp8, 0.0F);
        addSplineVal(sp, 0.58F, sp7, 0.0F);
    }
    addSplineVal(sp, 0.7F, sp9, 0.0F);
    return sp;
}

float getSpline(const Spline *sp, const float *vals)
{
    if (!sp || sp->len <= 0 || sp->len >= 12)
    {
        printf("getSpline(): bad parameters\n");
        exit(1);
    }

    if (sp->len == 1)
        return ((FixSpline*)sp)->val;

    float f = vals[sp->typ];
    int i;

    for (i = 0; i < sp->len; i++)
        if (sp->loc[i] >= f)
            break;
    if (i == 0 || i == sp->len)
    {
        if (i) i--;
        float v = getSpline(sp->val[i], vals);
        return v + sp->der[i] * (f - sp->loc[i]);
    }
    const Spline *sp1 = sp->val[i-1];
    const Spline *sp2 = sp->val[i];
    float g = sp->loc[i-1];
    float h = sp->loc[i];
    float k = (f - g) / (h - g);
    float l = sp->der[i-1];
    float m = sp->der[i];
    float n = getSpline(sp1, vals);
    float o = getSpline(sp2, vals);
    float p = l * (h - g) - (o - n);
    float q = -m * (h - g) + (o - n);
    float r = lerp(k, n, o) + k * (1.0F - k) * lerp(k, p, q);
    return r;
}

void initBiomeNoise(BiomeNoise *bn, int mc)
{
    SplineStack *ss = &bn->ss;
    memset(ss, 0, sizeof(*ss));
    Spline *sp = &ss->stack[ss->len++];
    sp->typ = SP_CONTINENTALNESS;

    Spline *sp1 = createLandSpline(ss, -0.15F, 0.00F, 0.0F, 0.1F, 0.00F, -0.03F, 0);
    Spline *sp2 = createLandSpline(ss, -0.10F, 0.03F, 0.1F, 0.1F, 0.01F, -0.03F, 0);
    Spline *sp3 = createLandSpline(ss, -0.10F, 0.03F, 0.1F, 0.7F, 0.01F, -0.03F, 1);
    Spline *sp4 = createLandSpline(ss, -0.05F, 0.03F, 0.1F, 1.0F, 0.01F,  0.01F, 1);

    addSplineVal(sp, -1.10F, createFixSpline(ss,  0.044F), 0.0F);
    addSplineVal(sp, -1.02F, createFixSpline(ss, -0.2222F), 0.0F);
    addSplineVal(sp, -0.51F, createFixSpline(ss, -0.2222F), 0.0F);
    addSplineVal(sp, -0.44F, createFixSpline(ss, -0.12F), 0.0F);
    addSplineVal(sp, -0.18F, createFixSpline(ss, -0.12F), 0.0F);
    addSplineVal(sp, -0.16F, sp1, 0.0F);
    addSplineVal(sp, -0.15F, sp1, 0.0F);
    addSplineVal(sp, -0.10F, sp2, 0.0F);
    addSplineVal(sp,  0.25F, sp3, 0.0F);
    addSplineVal(sp,  1.00F, sp4, 0.0F);

    bn->sp = sp;
    bn->mc = mc;
}


/// Biome sampler for MC 1.18
int sampleBiomeNoise(const BiomeNoise *bn, int64_t *np, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags)
{
    if (bn->nptype >= 0)
    {   // initialized for a specific climate parameter
        if (np)
            memset(np, 0, NP_MAX*sizeof(*np));
        int64_t id = (int64_t) (10000.0 * sampleClimatePara(bn, np, x, z));
        return (int) id;
    }

    float t = 0, h = 0, c = 0, e = 0, d = 0, w = 0;
    double px = x, pz = z;
    // SSA (sh): SAMPLE_SSA_SCATTERED, the scattered Perlin (same values)
    double (*sdp)(const DoublePerlinNoise *, double, double, double) =
        (sample_flags & SAMPLE_SSA_SCATTERED) ? sampleDoublePerlinScattered : sampleDoublePerlin;
    if (!(sample_flags & SAMPLE_NO_SHIFT))
    {
        px += sdp(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
        pz += sdp(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
    }

    c = sdp(&bn->climate[NP_CONTINENTALNESS], px, 0, pz);
    e = sdp(&bn->climate[NP_EROSION], px, 0, pz);
    w = sdp(&bn->climate[NP_WEIRDNESS], px, 0, pz);

    if (!(sample_flags & SAMPLE_NO_DEPTH))
    {
        float np_param[] = {
            c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
        };
        double off = getSpline(bn->sp, np_param) + 0.015F;

        //double py = y + sdp(&bn->shift, y, z, x) * 4.0;
        d = 1.0 - (y * 4) / 128.0 - 83.0/160.0 + off;
    }

    t = sdp(&bn->climate[NP_TEMPERATURE], px, 0, pz);
    h = sdp(&bn->climate[NP_HUMIDITY], px, 0, pz);

    int64_t l_np[6];
    int64_t *p_np = np ? np : l_np;
    p_np[0] = (int64_t)(10000.0F*t);
    p_np[1] = (int64_t)(10000.0F*h);
    p_np[2] = (int64_t)(10000.0F*c);
    p_np[3] = (int64_t)(10000.0F*e);
    p_np[4] = (int64_t)(10000.0F*d);
    p_np[5] = (int64_t)(10000.0F*w);

    int id = none;
    if (!(sample_flags & SAMPLE_NO_BIOME))
        id = climateToBiome(bn->mc, (const uint64_t*)p_np, dat);
    return id;
}

static int climateToBiomeHint(int mc, const uint64_t np[6], int *hint);
/* SSA (p95): sampleBiomeNoise(bn, NULL, x, y, z, NULL, 0) with a leaf hint
 * (see climateToBiomeHint): same result, for grids of neighbouring cells. */
#define SDPH(dpn, x, y, z) (scat ? sampleDoublePerlinScattered(dpn, x, y, z) : sampleDoublePerlin(dpn, x, y, z))
static int sampleBiomeNoiseHint(const BiomeNoise *bn, int x, int y, int z, int *hint,
    uint64_t *dat, uint32_t sample_flags)
{
    int64_t *np = NULL;
    const int scat = (sample_flags & SAMPLE_SSA_SCATTERED) != 0;
    if (bn->nptype >= 0)
    {   // initialized for a specific climate parameter
        if (np)
            memset(np, 0, NP_MAX*sizeof(*np));
        int64_t id = (int64_t) (10000.0 * sampleClimatePara(bn, np, x, z));
        return (int) id;
    }

    float t = 0, h = 0, c = 0, e = 0, d = 0, w = 0;
    double px = x, pz = z;
    if (!(sample_flags & SAMPLE_NO_SHIFT))
    {
        px += SDPH(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
        pz += SDPH(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
    }

    c = SDPH(&bn->climate[NP_CONTINENTALNESS], px, 0, pz);
    e = SDPH(&bn->climate[NP_EROSION], px, 0, pz);
    w = SDPH(&bn->climate[NP_WEIRDNESS], px, 0, pz);

    if (!(sample_flags & SAMPLE_NO_DEPTH))
    {
        float np_param[] = {
            c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
        };
        double off = getSpline(bn->sp, np_param) + 0.015F;

        //double py = y + SDPH(&bn->shift, y, z, x) * 4.0;
        d = 1.0 - (y * 4) / 128.0 - 83.0/160.0 + off;
    }

    t = SDPH(&bn->climate[NP_TEMPERATURE], px, 0, pz);
    h = SDPH(&bn->climate[NP_HUMIDITY], px, 0, pz);

    int64_t l_np[6];
    int64_t *p_np = np ? np : l_np;
    p_np[0] = (int64_t)(10000.0F*t);
    p_np[1] = (int64_t)(10000.0F*h);
    p_np[2] = (int64_t)(10000.0F*c);
    p_np[3] = (int64_t)(10000.0F*e);
    p_np[4] = (int64_t)(10000.0F*d);
    p_np[5] = (int64_t)(10000.0F*w);

    int id = none;
    if (!(sample_flags & SAMPLE_NO_BIOME))
        id = dat ? climateToBiome(bn->mc, (const uint64_t*)p_np, dat)
                 : climateToBiomeHint(bn->mc, (const uint64_t*)p_np, hint);
    return id;
}
#undef SDPH

// Note: Climate noise is sampled at a 1:1 scale.
int sampleBiomeNoiseBeta(const BiomeNoiseBeta *bnb, int64_t *np, double *nv,
    int x, int z)
{
    if (bnb->nptype >= 0 && np)
        memset(np, 0, 2*sizeof(*np));
    double t, h, f;
    f = sampleOctaveBeta17Biome(&bnb->climate[2], x, z) * 1.1 + 0.5;

    t = (sampleOctaveBeta17Biome(&bnb->climate[0], x, z) *
        0.15 + 0.7) * 0.99 + f * 0.01;
    t = 1 - (1 - t) * (1 - t);
    t = (t < 0) ? 0 : t;
    t = (t > 1) ? 1 : t;
    if (bnb->nptype == NP_TEMPERATURE)
        return (int64_t) (10000.0F * t);

    h = (sampleOctaveBeta17Biome(&bnb->climate[1], x, z) *
        0.15 + 0.5) * 0.998 + f * 0.002;
    h = (h < 0) ? 0 : h;
    h = (h > 1) ? 1 : h;
    if (bnb->nptype == NP_HUMIDITY)
        return (int64_t) (10000.0F * h * t);

    if (nv)
    {
        nv[0] = t;
        nv[1] = h;
    }
    return getOldBetaBiome((float) t, (float) h);
}


int getOldBetaBiome(float t, float h)
{
    static const uint8_t biome_table_beta_1_7[64*64] = 
    {
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,1,1,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,1,1,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        6,6,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,
        9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,
        9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,
        9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,
        9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,0,0,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,
        9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,
        9,9,9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,
        9,9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,
        9,9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,
        9,9,9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,
        9,9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,
        9,9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,
        9,9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,
        9,9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,
        9,9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,
        9,9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,
        9,9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,
        9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,
        9,9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,
        9,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,2,2,2,2,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,2,2,2,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,2,2,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,2,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,2,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,2,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,2,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,2,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,2,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,7,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,7,8,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,2,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,8,8,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,4,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,8,8,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,2,4,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,8,8,
        5,5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,4,4,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,8,8,
        5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        2,4,4,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,8,8,
        5,5,5,5,5,5,5,5,5,5,5,5,5,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,
        4,4,4,4,4,4,4,4,4,4,4,4,4,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,8,8,
    };
    static const int bmap[] = {
        plains, desert, forest, taiga, swamp, snowy_tundra, savanna,
        seasonal_forest, rainforest, shrubland
    };
    int idx = (int)(t * 63) + (int)(h * 63) * 64;
    return bmap[ biome_table_beta_1_7[idx] ];
}


static
uint64_t get_np_dist(const uint64_t np[6], const BiomeTree *bt, int idx)
{
    uint64_t ds = 0, node = bt->nodes[idx];
    uint64_t a, b, d;
    uint32_t i;

    for (i = 0; i < 6; i++)
    {
        idx = (node >> 8*i) & 0xFF;
        a = np[i] - bt->param[2*idx + 1];
        b = bt->param[2*idx + 0] - np[i];
        d = (int64_t)a > 0 ? a : (int64_t)b > 0 ? b : 0;
        d = d * d;
        ds += d;
    }
    return ds;
}

/* SSA (sh): a lower bound of the distance to every leaf under a node, tighter than
 * the node's own box. The trees hold each surface biome twice, at depth 0 and at
 * depth 1, mixed in the same branches: a node's box spans depths 0 .. 1 and the
 * depth, the largest term at the surface (y 0: about 0.5 from both), adds nothing
 * to its distance — the search then opens most branches. Here each node keeps the
 * bounding box of its leaves of each depth class (depth 0; depth 1; the others:
 * caves, deep dark), its bound being the nearest of them. A branch is skipped when
 * all its leaves are at least the current best distance away: it could not have
 * changed the result (only a strictly nearer leaf replaces the best, and the best
 * leaf's distance is the bound) — and never opened when its own box is that far,
 * as get_resulting_node. The leaves themselves keep their exact box: same
 * traversal order, same leaves, same strict comparisons as get_resulting_node /
 * grn_bound. A distance stops being added once it reaches the bound it is
 * compared with (a sum of squares only grows; such a value is only compared). */
enum { TB_NC = 3, TB_NB = TB_NC + 1 };   /* box TB_NC: the node's own box */
/* nkid (26.4): the children of a node up to its last real one (the padding after it is skipped) */
typedef struct { const uint64_t *nodes; const int32_t *box; const uint8_t *mask; const uint8_t *nkid; int bounded; } TreeBoxes;
static TreeBoxes g_tbox[16];
static volatile int g_tbox_lock;

static int tb_class(int32_t dlo, int32_t dhi)
{   // (26.4) the game's tree, every maximum - 1 (Parameter.distance: v - max + 1
    // above it): the depth points 0 and 1 are (0, -1) and (10000, 9999) there
    if (dlo == 0 && (dhi == 0 || dhi == -1)) return 0;
    if (dlo == 10000 && (dhi == 10000 || dhi == 9999)) return 1;
    return 2;
}

/* (26.4) the padding of a node with fewer children than the tree's order: a
   box (1e9, 1e9) far from every point, never opened (a leaf: byte 7 0xFE) */
static inline int tb_dummy(const BiomeTree *bt, uint64_t node)
{
    return bt->param[2*(node & 0xFF)] >= 1000000000;
}

/* fills the class boxes of node idx (reached at depth) from its leaves; 0: the
   tree is not as expected (a node met twice) */
static int tb_fill(const BiomeTree *bt, int32_t *box, uint8_t *mask, uint8_t *nkid, uint8_t *seen, int idx, int depth)
{
    if (seen[idx])
        return 0;
    seen[idx] = 1;
    int32_t *bx = box + (size_t)idx * TB_NB * 12;
    {   // the node's own box, as get_np_dist reads it
        uint64_t node = bt->nodes[idx];
        for (int k = 0; k < 6; k++)
        {
            int pi = (node >> 8*k) & 0xFF;
            bx[TB_NC*12 + 2*k + 0] = bt->param[2*pi + 0];
            bx[TB_NC*12 + 2*k + 1] = bt->param[2*pi + 1];
        }
    }
    if (bt->steps[depth] == 0 && tb_dummy(bt, bt->nodes[idx]))
    {   // (26.4) a padding leaf: in no class
        mask[idx] = 0;
        return 1;
    }
    if (bt->steps[depth] == 0)
    {   // a leaf: its own box, in its class
        uint64_t node = bt->nodes[idx];
        int32_t lo[6], hi[6];
        for (int k = 0; k < 6; k++)
        {
            int pi = (node >> 8*k) & 0xFF;
            lo[k] = bt->param[2*pi + 0];
            hi[k] = bt->param[2*pi + 1];
        }
        int c = tb_class(lo[4], hi[4]);
        for (int k = 0; k < 6; k++)
        {
            bx[c*12 + 2*k + 0] = lo[k];
            bx[c*12 + 2*k + 1] = hi[k];
        }
        mask[idx] = (uint8_t)(1 << c);
        return 1;
    }
    uint32_t step;
    do
    {
        step = bt->steps[depth];
        depth++;
    }
    while (idx+step >= bt->len);
    uint64_t node = bt->nodes[idx];
    uint32_t inner = node >> 48;
    mask[idx] = 0;
    nkid[idx] = 0;
    for (uint32_t i = 0; i < bt->order; i++)
    {
        if (!tb_fill(bt, box, mask, nkid, seen, inner, depth))
            return 0;
        if (!tb_dummy(bt, bt->nodes[inner]))
            nkid[idx] = (uint8_t)(i + 1);
        const int32_t *cb = box + (size_t)inner * TB_NB * 12;
        for (int c = 0; c < TB_NC; c++)
        {
            if (!((mask[inner] >> c) & 1))
                continue;
            if (!((mask[idx] >> c) & 1))
            {
                memcpy(bx + c*12, cb + c*12, 12 * sizeof(int32_t));
                mask[idx] |= (uint8_t)(1 << c);
                continue;
            }
            for (int k = 0; k < 6; k++)
            {
                if (cb[c*12 + 2*k + 0] < bx[c*12 + 2*k + 0]) bx[c*12 + 2*k + 0] = cb[c*12 + 2*k + 0];
                if (cb[c*12 + 2*k + 1] > bx[c*12 + 2*k + 1]) bx[c*12 + 2*k + 1] = cb[c*12 + 2*k + 1];
            }
        }
        inner += step;
        if (inner >= bt->len)
            break;
    }
    if (!mask[idx])
        return tb_dummy(bt, node);  // (26.4) a padding node: no leaf under it
    if ((mask[idx] & 3) == 3 && bx[TB_NC*12 + 8] <= 0 && bx[TB_NC*12 + 9] >= 9999)
        mask[idx] |= 0x80;          // depths 0 and 1 under a box spanning both: the classes are worth reading
    return 1;
}

static int tree_bounded(const BiomeTree *bt, int idx, int depth);

static const TreeBoxes *tree_boxes(const BiomeTree *bt)
{
    int i;
    for (i = 0; i < 16; i++)
    {
        const uint64_t *n = __atomic_load_n(&g_tbox[i].nodes, __ATOMIC_ACQUIRE);
        if (!n)
            break;
        if (n == bt->nodes)
            return g_tbox[i].box ? &g_tbox[i] : NULL;
    }
    while (__atomic_exchange_n(&g_tbox_lock, 1, __ATOMIC_ACQUIRE))
        ;
    const TreeBoxes *res = NULL;
    for (i = 0; i < 16; i++)
    {
        const uint64_t *n = __atomic_load_n(&g_tbox[i].nodes, __ATOMIC_ACQUIRE);
        if (!n || n == bt->nodes)
            break;
    }
    if (i < 16 && g_tbox[i].nodes == bt->nodes)
    {
        res = g_tbox[i].box ? &g_tbox[i] : NULL;
    }
    else if (i < 16)
    {
        int32_t *box = (int32_t*) calloc((size_t)bt->len * TB_NB * 12, sizeof(int32_t));
        uint8_t *mask = (uint8_t*) calloc(bt->len, 1);
        uint8_t *nkid = (uint8_t*) calloc(bt->len, 1);
        uint8_t *seen = (uint8_t*) calloc(bt->len, 1);
        int ok = box && mask && nkid && seen && bt->order < 256 && tb_fill(bt, box, mask, nkid, seen, 0, 0);
        free(seen);
        if (!ok)
        {   // not built: the plain searches (remembered, not retried)
            free(box); free(mask); free(nkid);
            box = NULL; mask = NULL; nkid = NULL;
        }
        g_tbox[i].box = box;
        g_tbox[i].mask = mask;
        g_tbox[i].nkid = nkid;
        g_tbox[i].bounded = box ? tree_bounded(bt, 0, 0) : 0;
        __atomic_store_n(&g_tbox[i].nodes, bt->nodes, __ATOMIC_RELEASE);
        res = box ? &g_tbox[i] : NULL;
    }
    __atomic_store_n(&g_tbox_lock, 0, __ATOMIC_RELEASE);
    return res;
}

/* get_np_dist on a box, or a value >= bound as soon as the sum reaches it */
static inline uint64_t tb_dist_lt(const uint64_t np[6], const int32_t *b, uint64_t bound)
{
    uint64_t ds = 0, a, c, d;
    for (int k = 0; k < 6; k++)
    {
        a = np[k] - (uint64_t)(int64_t)b[2*k + 1];
        c = (uint64_t)(int64_t)b[2*k + 0] - np[k];
        d = (int64_t)a > 0 ? a : (int64_t)c > 0 ? c : 0;
        ds += d * d;
        if (ds >= bound)
            return ds;
    }
    return ds;
}

/* the distance to a node's own box (get_np_dist: a leaf's exact distance) or, when
   larger, to the nearest of its class boxes; or a value >= bound. Never below the
   node's own distance: only branches get_resulting_node opens are opened. */
static inline uint64_t tb_node_lt(const uint64_t np[6], const TreeBoxes *tb, int idx, uint64_t bound)
{
    const int32_t *bx = tb->box + (size_t)idx * TB_NB * 12;
    uint64_t own = tb_dist_lt(np, bx + TB_NC*12, bound);
    uint32_t m = tb->mask[idx];
    if (own >= bound || !(m & 0x80))
        return own;
    uint64_t best = bound;
    int any = 0;
    for (int c = 0; c < TB_NC; c++)
    {
        if (!((m >> c) & 1))
            continue;
        uint64_t d = tb_dist_lt(np, bx + c*12, best);
        if (!any || d < best)
            best = d;
        any = 1;
    }
    return best > own ? best : own;
}

/* get_resulting_node on the decoded boxes */
static int grn_tb(const uint64_t np[6], const BiomeTree *bt, const TreeBoxes *tb, int idx,
    int alt, uint64_t ds, int depth)
{
    if (bt->steps[depth] == 0)
        return idx;
    uint32_t step;
    do
    {
        step = bt->steps[depth];
        depth++;
    }
    while (idx+step >= bt->len);

    uint64_t node = bt->nodes[idx];
    uint16_t inner = node >> 48;

    int leaf = alt;
    uint32_t i, n;

    for (i = 0, n = tb->nkid[idx]; i < n; i++)
    {
        uint64_t ds_inner = tb_node_lt(np, tb, inner, ds);
        if (ds_inner < ds)
        {
            int leaf2 = grn_tb(np, bt, tb, inner, leaf, ds, depth);
            uint64_t ds_leaf2;
            if (inner == leaf2)
                ds_leaf2 = ds_inner;
            else
                ds_leaf2 = tb_node_lt(np, tb, leaf2, ds);
            if (ds_leaf2 < ds)
            {
                ds = ds_leaf2;
                leaf = leaf2;
            }
        }

        inner += step;
        if (inner >= bt->len)
            break;
    }

    return leaf;
}

static int grn_bound_tb(const uint64_t np[6], const BiomeTree *bt, const TreeBoxes *tb, int idx,
    uint64_t *pds, int depth);

/* (26.4) a leaf near np: from the root, the child whose box is the nearest, down to a leaf */
static int tb_greedy(const uint64_t np[6], const BiomeTree *bt, const TreeBoxes *tb)
{
    int idx = 0, depth = 0;
    while (bt->steps[depth] != 0)
    {
        uint32_t step;
        do
        {
            step = bt->steps[depth];
            depth++;
        }
        while (idx+step >= bt->len);
        uint32_t inner = bt->nodes[idx] >> 48;
        int best = (int) inner;
        uint64_t bd = (uint64_t)-1;
        for (uint32_t i = 0, n = tb->nkid[idx]; i < n; i++)
        {
            uint64_t d = tb_node_lt(np, tb, inner, bd);
            if (d < bd)
            {
                bd = d;
                best = (int) inner;
            }
            inner += step;
            if (inner >= bt->len)
                break;
        }
        idx = best;
    }
    return idx;
}

static
int get_resulting_node(const uint64_t np[6], const BiomeTree *bt, int idx,
    int alt, uint64_t ds, int depth)
{
    if (depth == 0 && idx == 0)
    {   // SSA (sh): the whole search, on the decoded boxes
        const TreeBoxes *tb = tree_boxes(bt);
        if (tb && alt == 0 && ds == (uint64_t)-1 && tb->bounded)
        {   // (26.4) the search without a candidate (climateToBiome without dat): a
            // leaf near np first (this thread's last result, or the greedy descent),
            // then the bounded search, which then gives the same leaf (the first one
            // in traversal order among the nearest: see grn_bound) but opens far
            // fewer branches (the game's trees, 19 children per node since 26.3)
            static __thread const uint64_t *tl_nodes;
            static __thread int tl_leaf;
            int c = tl_nodes == bt->nodes ? tl_leaf : tb_greedy(np, bt, tb);
            uint64_t b = get_np_dist(np, bt, c) + 1;
            int r = grn_bound_tb(np, bt, tb, 0, &b, 0);
            if (r >= 0)
            {
                tl_nodes = bt->nodes;
                tl_leaf = r;
                return r;
            }
        }
        if (tb)
            return grn_tb(np, bt, tb, idx, alt, ds, depth);
    }
    if (bt->steps[depth] == 0)
        return idx;
    uint32_t step;
    do
    {
        step = bt->steps[depth];
        depth++;
    }
    while (idx+step >= bt->len);

    uint64_t node = bt->nodes[idx];
    uint16_t inner = node >> 48;

    int leaf = alt;
    uint32_t i, n;

    for (i = 0, n = bt->order; i < n; i++)
    {
        uint64_t ds_inner = get_np_dist(np, bt, inner);
        if (ds_inner < ds)
        {
            int leaf2 = get_resulting_node(np, bt, inner, leaf, ds, depth);
            uint64_t ds_leaf2;
            if (inner == leaf2)
                ds_leaf2 = ds_inner;
            else
                ds_leaf2 = get_np_dist(np, bt, leaf2);
            if (ds_leaf2 < ds)
            {
                ds = ds_leaf2;
                leaf = leaf2;
            }
        }

        inner += step;
        if (inner >= bt->len)
            break;
    }

    return leaf;
}

/* SSA (p92): exact per-leaf climate limits, see biomenoise.h */
static const BiomeTree *ssa_btree(int mc);

/* decoded leaf boxes of a tree, built once per table */
typedef struct { int n; int32_t (*lo)[6], (*hi)[6]; uint8_t *id; int32_t *slo[6], *shi[6];
    int *order[6], *rank[6]; } LeafBoxes;    // (23/12) the leaves by lo[k], and the place of each
static const LeafBoxes *g_leafbox[64];

static int cmp_i64(const void *a, const void *b)
{
    int64_t x = *(const int64_t*)a, y = *(const int64_t*)b;
    return (x > y) - (x < y);
}

static const LeafBoxes *leaf_boxes(int mc, const BiomeTree *bt)
{   // called with g_bli_lock held
    if (g_leafbox[mc])
        return g_leafbox[mc];
    LeafBoxes *lb = (LeafBoxes*) calloc(1, sizeof(*lb));
    lb->lo = (int32_t (*)[6]) malloc(bt->len * sizeof(*lb->lo));
    lb->hi = (int32_t (*)[6]) malloc(bt->len * sizeof(*lb->hi));
    lb->id = (uint8_t*) malloc(bt->len);
    for (uint32_t i = 0; i < bt->len; i++)
    {
        uint64_t ni = bt->nodes[i];
        if ((ni >> 56) != 0xFF)
            continue;
        for (int k = 0; k < 6; k++)
        {
            int idx = (ni >> 8*k) & 0xFF;
            lb->lo[lb->n][k] = bt->param[2*idx + 0];
            lb->hi[lb->n][k] = bt->param[2*idx + 1];
        }
        lb->id[lb->n++] = (ni >> 48) & 0xFF;
    }
    for (int k = 0; k < 6; k++)
    {
        lb->slo[k] = (int32_t*) malloc((lb->n + 8) * sizeof(int32_t));
        lb->shi[k] = (int32_t*) malloc((lb->n + 8) * sizeof(int32_t));
        for (int i = 0; i < lb->n; i++)
        {
            lb->slo[k][i] = lb->lo[i][k];
            lb->shi[k][i] = lb->hi[i][k];
        }
        lb->order[k] = (int*) malloc((lb->n + 1) * sizeof(int));
        lb->rank[k] = (int*) malloc((lb->n + 1) * sizeof(int));
        int64_t *key = (int64_t*) malloc((lb->n + 1) * sizeof(int64_t));
        for (int i = 0; i < lb->n; i++)
            key[i] = (int64_t) lb->slo[k][i] * (1LL << 32) + i;
        qsort(key, lb->n, sizeof(*key), cmp_i64);
        for (int p = 0; p < lb->n; p++)
        {
            const int i = (int)(key[p] & 0x7fffffff);
            lb->order[k][p] = i;
            lb->rank[k][i] = p;
        }
        free(key);
    }
    g_leafbox[mc] = lb;
    return lb;
}

/* does the union of the intervals [lo, hi] (n of them, in increasing lo) whose threshold is not beyond T cover [A, B]?
 * (thresholds: s * t <= s * T) */
typedef struct { int32_t lo, hi, t; } CovEnt;
static int covers(const CovEnt *e, int n, int32_t A, int32_t B, int s, int32_t T)
{
    if (A > B)
    {   // (26.4) a point of the game's tree, (v, v - 1): at a distance v - B from
        // the values above B, A - v below A; an interval is at least as near
        // for every value iff it contains that one (lo <= A, hi >= B)
        for (int q = 0; q < n; q++)
            if (e[q].lo <= A && e[q].hi >= B && s * e[q].t <= s * T)
                return 1;
        return 0;
    }
    int32_t reach = A - 1;
    for (int q = 0; q < n && reach < B; q++)
    {
        if (e[q].lo > reach + 1)
            break;
        if (e[q].hi > reach && s * e[q].t <= s * T)
            reach = e[q].hi;
    }
    return reach >= B;
}

/* Allowed interval of every parameter for each leaf of 'biome'.
 * Leaf j "beats" leaf i at the value v of parameter k when it is strictly
 * closer to v in k and at least as close as i in every other parameter, for
 * any value of these. With j's interval containing i's in a parameter, j is
 * at least as close there for any value; in ONE other parameter m this may be
 * replaced by a family of leaves whose m-intervals together cover i's (for
 * any value of m one of them is at least as close). i is then never the
 * nearest leaf: v is outside i's allowed interval for k. */
static __attribute__((noinline)) void miss_bits(uint8_t *restrict mb, const int32_t *restrict sl, const int32_t *restrict sh,
    int n, int32_t a, int32_t b, int bit)
{   // vectorizes
    for (int j = 0; j < n; j++)
        mb[j] |= (uint8_t)(((sl[j] > a) | (sh[j] < b)) ? bit : 0);
}

static int leaf_limits(const LeafBoxes *lb, int biome, int (*out)[12], int max)
{   /* (23/12) without sorting: the leaves are sorted once per table (LeafBoxes.rank), the nearest threshold that
     * covers is found by halving its value: 3 times faster, the same limits */
    int n = 0;
    const int nw = (lb->n + 63) / 64;
    int cap = 256;
    int *cand = (int*) malloc(cap * sizeof(int));
    uint8_t *mbits = (uint8_t*) malloc(lb->n + 8);
    uint64_t *bits = (uint64_t*) malloc((nw + 1) * sizeof(uint64_t));
    CovEnt *te = (CovEnt*) malloc(cap * sizeof(CovEnt));
    int (*ord)[6] = (int (*)[6]) malloc(cap * sizeof(*ord));       // ord[0 .. no[m] - 1][m]: those of use, by lo[m]
    for (int i = 0; i < lb->n; i++)
    {
        if (lb->id[i] != biome)
            continue;
        if (n >= max)
        {
            n = -1;
            break;
        }
        const int32_t *lo = lb->lo[i], *hi = lb->hi[i];
        // leaves that contain i in at least 4 of the 6 parameters
        // (miss bit q: j's interval does not contain i's in parameter q)
        memset(mbits, 0, lb->n);
        for (int q = 0; q < 6; q++)
            miss_bits(mbits, lb->slo[q], lb->shi[q], lb->n, lo[q], hi[q], 1 << q);
        int nc = 0, no[6];
        for (int j = 0; j < lb->n; j++)
        {
            const uint8_t x = mbits[j], y = x & (x - 1);
            if ((y & (y - 1)) || j == i)        // more than two
                continue;
            if (nc == cap)
            {
                cap *= 2;
                cand = (int*) realloc(cand, cap * sizeof(int));
                te = (CovEnt*) realloc(te, cap * sizeof(CovEnt));
                ord = (int (*)[6]) realloc(ord, cap * sizeof(*ord));
            }
            cand[nc++] = j;
        }
        for (int m = 0; m < 6; m++)
        {
            memset(bits, 0, nw * sizeof(uint64_t));
            for (int c = 0; c < nc; c++)
            {
                const int r = lb->rank[m][cand[c]];
                bits[r >> 6] |= 1ULL << (r & 63);
            }
            int p = 0;
            for (int w = 0; w < nw; w++)
                for (uint64_t b = bits[w]; b; b &= b - 1)
                {
                    const int j = lb->order[m][w * 64 + __builtin_ctzll(b)];
                    const int x = mbits[j] & ~(1 << m);
                    if (!(x & (x - 1)))         // contains i in all but m and one more at most: of use with m
                        ord[p++][m] = j;
                }
            no[m] = p;
        }
        for (int k = 0; k < 6; k++)
        {
            int32_t L = INT32_MIN, H = INT32_MAX;
            for (int m = 0; m < 6; m++)
            {
                if (m == k)
                    continue;
                const int deny = ~((1 << k) | (1 << m)) & 63;
                for (int side = 0; side < 2; side++)
                {
                    // members of the family and the value from which each
                    // one is strictly closer in k (above: v >= t, below: v <= t)
                    int nf = 0;
                    int32_t tmin = INT32_MAX, tmax = INT32_MIN;
                    for (int c = 0; c < no[m]; c++)
                    {
                        const int j = ord[c][m];
                        if (mbits[j] & deny)
                            continue;
                        int32_t jlo = lb->lo[j][k], jhi = lb->hi[j][k], t;
                        if (side == 0)
                        {
                            if (jhi <= hi[k]) continue;
                            t = jlo <= hi[k] ? hi[k] + 1 : ((jlo + hi[k]) >> 1) + 1;
                            if (t > H) continue;        // cannot improve
                        }
                        else
                        {
                            if (jlo >= lo[k]) continue;
                            int32_t sum = jhi + lo[k];
                            t = jhi >= lo[k] ? lo[k] - 1 : ((sum >> 1) + (sum & 1)) - 1;
                            if (t < L) continue;
                        }
                        if (t < tmin) tmin = t;
                        if (t > tmax) tmax = t;
                        te[nf].lo = lb->lo[j][m]; te[nf].hi = lb->hi[j][m]; te[nf].t = t;
                        nf++;
                    }
                    if (nf == 0)
                        continue;
                    const int s = side == 0 ? 1 : -1;
                    int32_t near_ = side == 0 ? tmin : tmax, far_ = side == 0 ? tmax : tmin;
                    if (!covers(te, nf, lo[m], hi[m], s, far_))
                        continue;
                    // the nearest threshold whose members cover
                    while (near_ != far_)
                    {
                        const int32_t mid = side == 0 ? near_ + (far_ - near_) / 2 : near_ - (near_ - far_) / 2;
                        if (covers(te, nf, lo[m], hi[m], s, mid))
                            far_ = mid;
                        else
                            near_ = mid + s;
                    }
                    if (side == 0) { if (far_ - 1 < H) H = far_ - 1; }
                    else           { if (far_ + 1 > L) L = far_ + 1; }
                }
            }
            out[n][2*k+0] = L;
            out[n][2*k+1] = H;
        }
        n++;
    }
    free(cand); free(te); free(ord); free(bits); free(mbits);
    return n;
}

static volatile int g_bli_lock;

int getBiomeLeafLimits(int mc, int biome, int (*out)[12], int max)
{
    const BiomeTree *bt = ssa_btree(mc);
    if (!bt || mc < 0 || mc >= 64)
        return -1;
    while (__atomic_exchange_n(&g_bli_lock, 1, __ATOMIC_ACQUIRE))
        ;
    const LeafBoxes *lb = leaf_boxes(mc, bt);
    __atomic_store_n(&g_bli_lock, 0, __ATOMIC_RELEASE);
    return leaf_limits(lb, biome, out, max);
}

/* SSA (19/10): the raw leaves of the climate tree for 'biome' — the game's
 * own parameter points (OverworldBiomeBuilder): out[i] = {Tlo, Thi, Hlo, Hhi,
 * Clo, Chi, Elo, Ehi, Dlo, Dhi, Wlo, Whi} (×10000). Returns their number,
 * -1 when unsupported. */
int getBiomeLeafBoxes(int mc, int biome, int (*out)[12], int max)
{
    const BiomeTree *bt = ssa_btree(mc);
    if (!bt || mc < 0 || mc >= 64)
        return -1;
    while (__atomic_exchange_n(&g_bli_lock, 1, __ATOMIC_ACQUIRE))
        ;
    const LeafBoxes *lb = leaf_boxes(mc, bt);
    __atomic_store_n(&g_bli_lock, 0, __ATOMIC_RELEASE);
    int n = 0;
    for (int i = 0; i < lb->n && n < max; i++)
    {
        if (lb->id[i] != biome)
            continue;
        for (int k = 0; k < 6; k++)
        {   // (26.4) the game's maxima (the tree holds them - 1)
            out[n][2*k] = lb->lo[i][k];
            out[n][2*k+1] = lb->hi[i][k] + (mc >= MC_26_4);
        }
        n++;
    }
    return n;
}

/* SSA (bio): the biomes the climate tree of 'mc' can give (its leaves), as
 * bit masks of the ids 0..63 (*b) and 128..191 (*m). Returns 0 when unknown
 * (no tree, or an id outside those ranges). */
int ssaTreeBiomes(int mc, uint64_t *b, uint64_t *m)
{
    const BiomeTree *bt = ssa_btree(mc);
    *b = *m = 0;
    if (!bt || mc < 0 || mc >= 64)
        return 0;
    while (__atomic_exchange_n(&g_bli_lock, 1, __ATOMIC_ACQUIRE))
        ;
    const LeafBoxes *lb = leaf_boxes(mc, bt);
    __atomic_store_n(&g_bli_lock, 0, __ATOMIC_RELEASE);
    for (int i = 0; i < lb->n; i++)
    {
        int id = lb->id[i];
        if (id < 64) *b |= 1ULL << id;
        else if (id >= 128 && id < 192) *m |= 1ULL << (id - 128);
        else return 0;
    }
    return 1;
}

const BiomeLeafInfo *getBiomeLeafInfo(int mc, int biome);

/* SSA (26.4) see biomenoise.h. getBiomeCenters skipped the biomes without an
 * entry in the getBiomeParaLimits tables (sulfur_caves, dappled_forest): none
 * was ever found. The hull is exact: outside it no leaf of the biome can be the
 * nearest (getBiomeLeafLimits). */
const int *ssaTreeParaLimits(int mc, int biome)
{
    static int *g_tpl[64][256];
    if (mc < MC_1_18 || mc >= 64 || biome < 0 || biome >= 256 || !isOverworld(mc, biome))
        return NULL;
    int *p = __atomic_load_n(&g_tpl[mc][biome], __ATOMIC_ACQUIRE);
    if (p)
        return p + 1;
    uint64_t b, m;
    if (!ssaTreeBiomes(mc, &b, &m))
        return NULL;
    if (!(biome < 64 ? (b >> biome) & 1 : biome >= 128 && biome < 192 && ((m >> (biome - 128)) & 1)))
        return NULL;
    const BiomeLeafInfo *bi = getBiomeLeafInfo(mc, biome);
    int *a = (int*) malloc(13 * sizeof(int));
    if (!a)
        return NULL;
    a[0] = biome;
    for (int k = 0; k < 12; k++)
        a[1 + k] = bi ? bi->hull[k] : ((k & 1) ? INT_MAX : INT_MIN);
    int *exp = NULL;
    if (!__atomic_compare_exchange_n(&g_tpl[mc][biome], &exp, a, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
    {
        free(a);
        a = exp;
    }
    return a + 1;
}

/* per-biome reduced leaf data, computed once and shared by all threads */
static const BiomeLeafInfo *g_bli[64][256];

static int rows_sub(const int *a, const int *b, int n)
{   // interval row a contained in row b
    for (int k = 0; k < n; k += 2)
        if (a[k] < b[k] || a[k+1] > b[k+1])
            return 0;
    return 1;
}

static int reduce_rows(int *rows, int n, int w)
{   // drop rows contained in another row (keep one of equal rows)
    int m = 0;
    for (int i = 0; i < n; i++)
    {
        int *ri = rows + i*w, drop = 0;
        for (int j = 0; j < n && !drop; j++)
        {
            if (j == i) continue;
            int *rj = rows + j*w;
            if (rows_sub(ri, rj, w) && (!rows_sub(rj, ri, w) || j < i))
                drop = 1;
        }
        if (!drop)
            memmove(rows + m*w, ri, w*sizeof(int)), m++;
    }
    return m;
}

/* The pruning relies on the tree search returning a nearest leaf, which holds
 * when every node box (below the root) contains the boxes of its children.
 * True for the 1.18 - 26.3 tables except 26.2, checked here once per table. */
static int tree_bounded(const BiomeTree *bt, int idx, int depth)
{
    if (bt->steps[depth] == 0)
        return 1;
    uint32_t step;
    do
    {
        step = bt->steps[depth];
        depth++;
    }
    while (idx+step >= bt->len);
    uint64_t node = bt->nodes[idx];
    uint16_t inner = node >> 48;
    for (uint32_t i = 0; i < bt->order; i++)
    {
        uint64_t c = bt->nodes[inner];
        if (tb_dummy(bt, c))
        {   // (26.4) padding: never opened
            inner += step;
            if (inner >= bt->len)
                break;
            continue;
        }
        if (idx != 0)
        {
            for (int k = 0; k < 6; k++)
            {
                int pi = (node >> 8*k) & 0xFF, ci = (c >> 8*k) & 0xFF;
                if (bt->param[2*ci] < bt->param[2*pi] ||
                    bt->param[2*ci+1] > bt->param[2*pi+1])
                    return 0;
            }
        }
        if ((c >> 56) != 0xFF && !tree_bounded(bt, inner, depth))
            return 0;
        inner += step;
        if (inner >= bt->len)
            break;
    }
    return 1;
}

const BiomeLeafInfo *getBiomeLeafInfo(int mc, int biome)
{
    if (mc < MC_1_18 || mc >= 64 || biome < 0 || biome >= 256)
        return NULL;
    const BiomeLeafInfo *p = __atomic_load_n(&g_bli[mc][biome], __ATOMIC_ACQUIRE);
    if (p)
        return p;
    while (__atomic_exchange_n(&g_bli_lock, 1, __ATOMIC_ACQUIRE))
        ;
    p = g_bli[mc][biome];
    static signed char exact[64];   // 0 unknown, 1 exact, -1 not
    if (!exact[mc])
        exact[mc] = (ssa_btree(mc) && tree_bounded(ssa_btree(mc), 0, 0)) ? 1 : -1;
    if (!p && exact[mc] > 0)
    {
        int max = 4096;
        int (*lf)[12] = (int (*)[12]) malloc(max * sizeof(*lf));
        int n = leaf_limits(leaf_boxes(mc, ssa_btree(mc)), biome, lf, max);
        if (n >= 0)
        {
            BiomeLeafInfo *bi = (BiomeLeafInfo*) calloc(1, sizeof(*bi));
            int (*th)[4] = (int (*)[4]) malloc((n ? n : 1) * sizeof(*th));
            for (int k = 0; k < 6; k++)
            {
                bi->hull[2*k] = INT_MAX; bi->hull[2*k+1] = INT_MIN;
            }
            for (int i = 0; i < n; i++)
            {
                for (int k = 0; k < 6; k++)
                {
                    if (lf[i][2*k]   < bi->hull[2*k])   bi->hull[2*k]   = lf[i][2*k];
                    if (lf[i][2*k+1] > bi->hull[2*k+1]) bi->hull[2*k+1] = lf[i][2*k+1];
                }
                th[i][0] = lf[i][0]; th[i][1] = lf[i][1];
                th[i][2] = lf[i][2]; th[i][3] = lf[i][3];
            }
            bi->nth = reduce_rows(&th[0][0], n, 4);
            bi->nlf = reduce_rows(&lf[0][0], n, 12);
            lf = (int (*)[12]) realloc(lf, (bi->nlf ? bi->nlf : 1) * sizeof(*lf));
            bi->th = (const int (*)[4]) th;
            bi->lf = (const int (*)[12]) lf;
            lf = NULL;
            p = bi;
            __atomic_store_n(&g_bli[mc][biome], p, __ATOMIC_RELEASE);
        }
        free(lf);
    }
    __atomic_store_n(&g_bli_lock, 0, __ATOMIC_RELEASE);
    return p;
}

int setupBiomePrune(BiomePrune *bp, int mc, const int *ids, int n)
{
    memset(bp, 0, sizeof(*bp));
    if (n <= 0 || n > BPRUNE_MAX)
        return 0;
    for (int i = 0; i < n; i++)
    {
        const BiomeLeafInfo *bi = getBiomeLeafInfo(mc, ids[i]);
        if (!bi)
            return 0;
        bp->b[i] = bi;
    }
    bp->n = n;
    // sampling order: most pruning per octave first. Pruning ~ share of the
    // [-1, 1] range outside the union of the candidates' hulls.
    static const int para[5] = { 0, 1, 5, 3, 2 };     // T, H, W, E, C
    static const double cost[5] = { 2, 2, 3, 4, 6 };  // octaves
    double score[5];
    for (int q = 0; q < 5; q++)
    {
        int k = para[q];
        // union length of the hull intervals clipped to [-10000, 10000]
        int lo[BPRUNE_MAX], hi[BPRUNE_MAX], m = 0;
        for (int i = 0; i < n; i++)
        {
            int a = bp->b[i]->hull[2*k], b = bp->b[i]->hull[2*k+1];
            if (a < -10000) a = -10000;
            if (b > 10000) b = 10000;
            if (a <= b) { lo[m] = a; hi[m] = b; m++; }
        }
        for (int i = 1; i < m; i++)         // sort by lo
            for (int j = i; j > 0 && lo[j] < lo[j-1]; j--)
            {
                int t = lo[j]; lo[j] = lo[j-1]; lo[j-1] = t;
                t = hi[j]; hi[j] = hi[j-1]; hi[j-1] = t;
            }
        double cov = 0; int end = -10001;
        for (int i = 0; i < m; i++)
        {
            int a = lo[i] > end ? lo[i] : end;
            if (hi[i] > a) cov += hi[i] - a;
            if (hi[i] > end) end = hi[i];
        }
        score[q] = (1.0 - cov / 20000.0) / cost[q];
        bp->order[q] = k;
    }
    for (int i = 1; i < 5; i++)             // stable sort, best score first
        for (int j = i; j > 0 && score[j] > score[j-1] + 1e-9; j--)
        {
            double t = score[j]; score[j] = score[j-1]; score[j-1] = t;
            int o = bp->order[j]; bp->order[j] = bp->order[j-1]; bp->order[j-1] = o;
        }
    return 1;
}

static inline uint32_t hull_keep(const BiomePrune *bp, uint32_t alive, int k, int64_t v)
{
    uint32_t a = alive;
    while (a)
    {
        int i = __builtin_ctz(a);
        a &= a - 1;
        const int *h = bp->b[i]->hull;
        if (v < h[2*k] || v > h[2*k+1])
            alive &= ~(1U << i);
    }
    return alive;
}

/* SSA (p92): see biomenoise.h. Same arithmetic as sampleBiomeNoise(), with the
 * climate parameters computed cheapest first and checked after each one. */
#define SDP(dpn, x, y, z) (scat ? sampleDoublePerlinScattered(dpn, x, y, z) : sampleDoublePerlin(dpn, x, y, z))
#define NEED(k) do { if (need) need(ctx, (k)); } while (0)

/* SSA (bio): bound of |samplePerlin| (improved noise: sup ≈ 1.0363; measured
 * 1.0357 on 40 M hill-climbed points), with a margin */
#define PERLIN_ABS_MAX 1.08

static void perlin_ia(const PerlinNoise *noise, double x0, double x1, double y0, double y1,
    double z0, double z1, double *lo, double *hi);

/* SSA (bio): the sum of the octave amplitudes of a climate noise (A + B), from
 * its definition: octaves not built yet (built on demand) have no amplitude set */
static double dp_amp_sum(const DoublePerlinNoise *dp, int k)
{
    static double cache[NP_MAX];
    (void)dp;
    if (cache[k] == 0)
    {
        static const double a_t[] = {1.5, 0, 1, 0, 0, 0}, a_h[] = {1, 1, 0, 0, 0, 0};
        static const double a_c[] = {1, 1, 2, 2, 2, 1, 1, 1, 1}, a_e[] = {1, 1, 0, 1, 1};
        static const double a_s[] = {1, 1, 1, 0}, a_w[] = {1, 2, 1, 0, 0, 0};
        const double *a; int len;
        switch (k) {
        case NP_TEMPERATURE: a = a_t; len = 6; break;
        case NP_HUMIDITY: a = a_h; len = 6; break;
        case NP_CONTINENTALNESS: a = a_c; len = 9; break;
        case NP_EROSION: a = a_e; len = 5; break;
        case NP_SHIFT: a = a_s; len = 4; break;
        default: a = a_w; len = 6; break;
        }
        static const double persist_ini[] = { 0, 1, 2./3, 4./7, 8./15, 16./31, 32./63, 64./127, 128./255, 256./511 };
        double persist = persist_ini[len], s = 0;
        for (int i = 0; i < len; i++, persist *= 0.5)
            s += a[i] * persist;
        cache[k] = 2 * s * (1 + 1e-12);     // octA + octB (same amplitudes), rounded up
    }
    return cache[k];
}

/* SSA (bio): sampleDoublePerlin(dp, x, 0, z) for the climate k of a pruned
 * sample, octave pair by octave pair (largest first): as soon as the partial
 * sum ± the most the other octaves can add (PERLIN_ABS_MAX × their amplitudes)
 * misses the hull of every alive candidate in k, returns 0 (the cell is
 * rejected, the remaining octaves are never sampled). Else 1 and *out = the
 * value, summed in sampleDoublePerlin's own order (bit-identical). */
static inline int sdp_prog(const DoublePerlinNoise *dp, double x, double z, int scat,
    const BiomePrune *bp, uint32_t alive, int k, double *out,
    void (*need)(void *, int), void *ctx)
{
    const double f = 337.0 / 331.0;
    if (need) need(ctx, k | (1 << 4));      // the noise and its first octave pair
    const OctaveNoise *oa = &dp->octA, *ob = &dp->octB;
    int na = oa->octcnt, nb = ob->octcnt, n = na > nb ? na : nb;
    double pa[16], pb[16];
    double rem = dp_amp_sum(dp, k);
    double s = 0;
    const double xb = x * f, zb = z * f;
    // the span of the alive candidates' hulls in k, as bounds on the octave sum s
    // (a partial sum ± r entirely outside it: no candidate; inside a gap between
    // hulls is left to the exact check after the full sum)
    int hl = INT_MAX, hh = INT_MIN;
    for (uint32_t a = alive; a; a &= a - 1)
    {
        const int *h = bp->b[__builtin_ctz(a)]->hull;
        if (h[2*k] < hl) hl = h[2*k];
        if (h[2*k+1] > hh) hh = h[2*k+1];
    }
    const double A = dp->amplitude * 10000.0;
    const double sl = ((double)hl - 3) / A - 1e-9, sh = ((double)hh + 3) / A + 1e-9;
    const int chk = n > 1 && (sl > -rem * PERLIN_ABS_MAX || sh < rem * PERLIN_ABS_MAX);
    for (int i = 0; i < n; i++)
    {
        if (need && i) need(ctx, k | ((i + 1) << 4));   // octave pair i built on demand
        if (i < na)
        {
            const PerlinNoise *p = oa->octaves + i;
            double lf = p->lacunarity;
            double ax = maintainPrecision(x * lf), ay = maintainPrecision(0 * lf), az = maintainPrecision(z * lf);
            pa[i] = scat ? samplePerlinScattered(p, ax, ay, az) : samplePerlin(p, ax, ay, az, 0, 0);
            s += p->amplitude * pa[i];
            rem -= p->amplitude;
        }
        if (i < nb)
        {
            const PerlinNoise *p = ob->octaves + i;
            double lf = p->lacunarity;
            double ax = maintainPrecision(xb * lf), ay = maintainPrecision(0 * f * lf), az = maintainPrecision(zb * lf);
            pb[i] = scat ? samplePerlinScattered(p, ax, ay, az) : samplePerlin(p, ax, ay, az, 0, 0);
            s += p->amplitude * pb[i];
            rem -= p->amplitude;
        }
        if (chk && i + 1 < n)
        {
            double r = (rem > 0 ? rem : 0) * PERLIN_ABS_MAX;
            if (s + r < sl || s - r > sh)
                return 0;
        }
    }
    double va = 0, vb = 0;
    for (int i = 0; i < na; i++) va += oa->octaves[i].amplitude * pa[i];
    for (int i = 0; i < nb; i++) vb += ob->octaves[i].amplitude * pb[i];
    double v = 0;
    v += va;
    v += vb;
    *out = v * dp->amplitude;
    return 1;
}
static inline __attribute__((always_inline))
int pruned_impl(const BiomeNoise *bn, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags, const BiomePrune *bp, uint32_t alive,
    void (*need)(void *, int), void *ctx)
{
    float t = 0, h = 0, c = 0, e = 0, d = 0, w = 0;
    int64_t p_np[6];
    double px = x, pz = z;
    uint32_t a;
    const int scat = (sample_flags & SAMPLE_SSA_SCATTERED) != 0;
    int i, j, th = 0;
    if (!(sample_flags & SAMPLE_NO_SHIFT))
    {
        NEED(NP_SHIFT);
        px += SDP(&bn->climate[NP_SHIFT], x, 0, z) * 4.0;
        pz += SDP(&bn->climate[NP_SHIFT], z, x, 0) * 4.0;
    }
    // parameters in the prepared order (most selective per octave first)
    for (int q = 0; q < 5; q++)
    {
        int k = bp->order[q];
        double vk;                                // (k: the climate index = p_np index)
        if (!sdp_prog(&bn->climate[k], px, pz, scat, bp, alive, k, &vk, need, ctx))
            return -2;                            // (bio) no candidate can be there
        switch (k)
        {
        case 0:
            t = vk;
            p_np[0] = (int64_t)(10000.0F*t);
            break;
        case 1:
            h = vk;
            p_np[1] = (int64_t)(10000.0F*h);
            break;
        case 2:
            c = vk;
            p_np[2] = (int64_t)(10000.0F*c);
            break;
        case 3:
            e = vk;
            p_np[3] = (int64_t)(10000.0F*e);
            break;
        default:
            w = vk;
            p_np[5] = (int64_t)(10000.0F*w);
            break;
        }
        if (!(alive = hull_keep(bp, alive, k, p_np[k]))) return -2;
        th |= (k == 0) + 2*(k == 1);
        if (th == 3)
        {   // T and H known: some T×H rectangle of a candidate must hold them
            th = 4;
            for (a = alive; a; a &= a - 1)
            {
                i = __builtin_ctz(a);
                const BiomeLeafInfo *bi = bp->b[i];
                for (j = 0; j < bi->nth; j++)
                {
                    const int *r = bi->th[j];
                    if (p_np[0] >= r[0] && p_np[0] <= r[1] && p_np[1] >= r[2] && p_np[1] <= r[3])
                        break;
                }
                if (j == bi->nth)
                    alive &= ~(1U << i);
            }
            if (!alive) return -2;
        }
    }

    if (!(sample_flags & SAMPLE_NO_DEPTH))
    {
        float np_param[] = {
            c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
        };
        double off = getSpline(bn->sp, np_param) + 0.015F;
        d = 1.0 - (y * 4) / 128.0 - 83.0/160.0 + off;
    }
    p_np[4] = (int64_t)(10000.0F*d);
    if (!(alive = hull_keep(bp, alive, 4, p_np[4]))) return -2;
    for (a = alive; a; a &= a - 1)
    {   // some leaf of the candidate must contain all six parameters
        i = __builtin_ctz(a);
        const BiomeLeafInfo *bi = bp->b[i];
        for (j = 0; j < bi->nlf; j++)
        {
            const int *r = bi->lf[j];
            if (p_np[0] >= r[0] && p_np[0] <= r[1] && p_np[1] >= r[2] && p_np[1] <= r[3] &&
                p_np[2] >= r[4] && p_np[2] <= r[5] && p_np[3] >= r[6] && p_np[3] <= r[7] &&
                p_np[4] >= r[8] && p_np[4] <= r[9] && p_np[5] >= r[10] && p_np[5] <= r[11])
                break;
        }
        if (j < bi->nlf)
            break;
    }
    if (!a) return -2;

    return climateToBiome(bn->mc, (const uint64_t*)p_np, dat);
}

/* ── SSA (bio): exact bounds of the climate noises over a box ───────────────
 * perlin_ia: the range of samplePerlin over a box of its own coordinates
 * (interval arithmetic on the same formula: corner dot products are linear,
 * the fade is increasing, lerp((1-t)a + tb) is extreme at an end of t), cell
 * by lattice cell (up to 16 cells, else ±PERLIN_ABS_MAX). Then the DoublePerlin
 * sum over its octaves. Every value sampleDoublePerlin gives in the box is in
 * [lo, hi] (with a small margin for the rounding). */
static const double ia_gx[16] = { 1,-1, 1,-1, 1,-1, 1,-1, 0, 0, 0, 0, 1, 0,-1, 0 };
static const double ia_gy[16] = { 1, 1,-1,-1, 0, 0, 0, 0, 1,-1, 1,-1, 1,-1, 1,-1 };
static const double ia_gz[16] = { 0, 0, 0, 0, 1, 1,-1,-1, 1, 1,-1,-1, 0, 1, 0,-1 };

static inline double ia_fade(double d) { return d*d*d * (d * (d*6.0-15.0) + 10.0); }
static inline void ia_dot(uint8_t g, double a0, double a1, double b0, double b1,
    double c0, double c1, double *lo, double *hi)
{
    g &= 0xf;
    double gx = ia_gx[g], gy = ia_gy[g], gz = ia_gz[g];
    double l = 0, h = 0;
    if (gx > 0) { l += a0; h += a1; } else if (gx < 0) { l -= a1; h -= a0; }
    if (gy > 0) { l += b0; h += b1; } else if (gy < 0) { l -= b1; h -= b0; }
    if (gz > 0) { l += c0; h += c1; } else if (gz < 0) { l -= c1; h -= c0; }
    *lo = l; *hi = h;
}
static inline void ia_lerp(double t0, double t1, double al, double ah, double bl, double bh,
    double *lo, double *hi)
{
    double l0 = (1-t0)*al + t0*bl, l1 = (1-t1)*al + t1*bl;
    double h0 = (1-t0)*ah + t0*bh, h1 = (1-t1)*ah + t1*bh;
    *lo = l0 < l1 ? l0 : l1;
    *hi = h0 > h1 ? h0 : h1;
}

/* one lattice cell (h1, h2, h3), local coordinates in [u0,u1]×[v0,v1]×[w0,w1] ⊂ [0,1]³ */
static void perlin_cell_ia(const PerlinNoise *noise, uint8_t h1, uint8_t h2, uint8_t h3,
    double u0, double u1, double v0, double v1, double w0, double w1, double *lo, double *hi)
{
    const uint8_t *idx = noise->d;
    typedef struct vec2 { uint8_t a, b; } vec2;
    vec2 q1 = { idx[h1], idx[h1+1] };
    q1.a += h2; q1.b += h2;
    vec2 q2 = { idx[q1.a], idx[q1.a+1] };
    vec2 q3 = { idx[q1.b], idx[q1.b+1] };
    q2.a += h3; q2.b += h3; q3.a += h3; q3.b += h3;
    vec2 q4 = { idx[q2.a], idx[q2.a+1] };
    vec2 q5 = { idx[q2.b], idx[q2.b+1] };
    vec2 q6 = { idx[q3.a], idx[q3.a+1] };
    vec2 q7 = { idx[q3.b], idx[q3.b+1] };
    double L[8][2];
    ia_dot(q4.a, u0,   u1,   v0,   v1,   w0,   w1,   &L[0][0], &L[0][1]);   // l1
    ia_dot(q6.a, u0-1, u1-1, v0,   v1,   w0,   w1,   &L[1][0], &L[1][1]);   // l2
    ia_dot(q5.a, u0,   u1,   v0-1, v1-1, w0,   w1,   &L[2][0], &L[2][1]);   // l3
    ia_dot(q7.a, u0-1, u1-1, v0-1, v1-1, w0,   w1,   &L[3][0], &L[3][1]);   // l4
    ia_dot(q4.b, u0,   u1,   v0,   v1,   w0-1, w1-1, &L[4][0], &L[4][1]);   // l5
    ia_dot(q6.b, u0-1, u1-1, v0,   v1,   w0-1, w1-1, &L[5][0], &L[5][1]);   // l6
    ia_dot(q5.b, u0,   u1,   v0-1, v1-1, w0-1, w1-1, &L[6][0], &L[6][1]);   // l7
    ia_dot(q7.b, u0-1, u1-1, v0-1, v1-1, w0-1, w1-1, &L[7][0], &L[7][1]);   // l8
    double t10 = ia_fade(u0), t11 = ia_fade(u1);
    double t20 = ia_fade(v0), t21 = ia_fade(v1);
    double t30 = ia_fade(w0), t31 = ia_fade(w1);
    double a0, a1, b0, b1, c0, c1, d0, d1;
    ia_lerp(t10, t11, L[0][0], L[0][1], L[1][0], L[1][1], &a0, &a1);   // l1
    ia_lerp(t10, t11, L[2][0], L[2][1], L[3][0], L[3][1], &b0, &b1);   // l3
    ia_lerp(t10, t11, L[4][0], L[4][1], L[5][0], L[5][1], &c0, &c1);   // l5
    ia_lerp(t10, t11, L[6][0], L[6][1], L[7][0], L[7][1], &d0, &d1);   // l7
    double e0, e1, f0, f1;
    ia_lerp(t20, t21, a0, a1, b0, b1, &e0, &e1);
    ia_lerp(t20, t21, c0, c1, d0, d1, &f0, &f1);
    ia_lerp(t30, t31, e0, e1, f0, f1, lo, hi);
}

/* range of samplePerlin(noise, x, y, z, 0, 0) for x∈[x0,x1], y∈[y0,y1], z∈[z0,z1] */
static void perlin_ia(const PerlinNoise *noise, double x0, double x1, double y0, double y1,
    double z0, double z1, double *lo, double *hi)
{
    double X0 = x0 + noise->a, X1 = x1 + noise->a;
    double Z0 = z0 + noise->c, Z1 = z1 + noise->c;
    double Y0, Y1;
    if (y0 == 0.0 && y1 == 0.0) { Y0 = Y1 = noise->b; }  // samplePerlin's own y = 0 path
    else { Y0 = y0 + noise->b; Y1 = y1 + noise->b; }
    double ix0 = floor(X0), ix1 = floor(X1), iy0 = floor(Y0), iy1 = floor(Y1);
    double iz0 = floor(Z0), iz1 = floor(Z1);
    double ncell = (ix1 - ix0 + 1) * (iy1 - iy0 + 1) * (iz1 - iz0 + 1);
#ifndef IA_MAXCELL
#define IA_MAXCELL 2
#endif
    if (ncell > IA_MAXCELL)
    {
        *lo = -PERLIN_ABS_MAX; *hi = PERLIN_ABS_MAX;
        return;
    }
    double l = INFINITY, h = -INFINITY;
    for (double ix = ix0; ix <= ix1; ix++)
    for (double iy = iy0; iy <= iy1; iy++)
    for (double iz = iz0; iz <= iz1; iz++)
    {
        double u0 = (X0 > ix ? X0 : ix) - ix, u1 = (X1 < ix+1 ? X1 : ix+1) - ix;
        double v0 = (Y0 > iy ? Y0 : iy) - iy, v1 = (Y1 < iy+1 ? Y1 : iy+1) - iy;
        double w0 = (Z0 > iz ? Z0 : iz) - iz, w1 = (Z1 < iz+1 ? Z1 : iz+1) - iz;
        if (y0 == 0.0 && y1 == 0.0) v0 = v1 = noise->d2;
        double cl, ch;
        perlin_cell_ia(noise, (uint8_t)(int)ix, (uint8_t)(int)iy, (uint8_t)(int)iz,
            u0, u1, v0, v1, w0, w1, &cl, &ch);
        if (cl < l) l = cl;
        if (ch > h) h = ch;
    }
    if (l < -PERLIN_ABS_MAX) l = -PERLIN_ABS_MAX;
    if (h > PERLIN_ABS_MAX) h = PERLIN_ABS_MAX;
    *lo = l; *hi = h;
}

static void octave_ia(const OctaveNoise *on, double x0, double x1, double y0, double y1,
    double z0, double z1, double *lo, double *hi)
{
    double l = 0, h = 0;
    for (int i = 0; i < on->octcnt; i++)
    {
        const PerlinNoise *p = on->octaves + i;
        double lf = p->lacunarity, pl, ph;
        perlin_ia(p, maintainPrecision(x0 * lf), maintainPrecision(x1 * lf),
            maintainPrecision(y0 * lf), maintainPrecision(y1 * lf),
            maintainPrecision(z0 * lf), maintainPrecision(z1 * lf), &pl, &ph);
        l += p->amplitude * pl;
        h += p->amplitude * ph;
    }
    *lo = l; *hi = h;
}

void ssaDoublePerlinBound(const DoublePerlinNoise *dp, double x0, double x1,
    double y0, double y1, double z0, double z1, double *lo, double *hi)
{
    const double f = 337.0 / 331.0;
    double al, ah, bl, bh;
    octave_ia(&dp->octA, x0, x1, y0, y1, z0, z1, &al, &ah);
    octave_ia(&dp->octB, x0*f, x1*f, y0*f, y1*f, z0*f, z1*f, &bl, &bh);
    double m = 1e-9 * (1 + fabs(al) + fabs(ah) + fabs(bl) + fabs(bh));
    *lo = (al + bl - m) * dp->amplitude;
    *hi = (ah + bh + m) * dp->amplitude;
}

/* which alive candidates of bp can be somewhere the climates are within
 * [lo[k], hi[k]] (×10000, k = T,H,C,E,·,W; only the bits of 'known' are set) */
uint32_t ssaPruneBox(const BiomePrune *bp, uint32_t alive, const double *lo,
    const double *hi, int known)
{
    uint32_t out = 0;
    for (uint32_t a = alive; a; a &= a - 1)
    {
        int i = __builtin_ctz(a), k;
        const BiomeLeafInfo *bi = bp->b[i];
        for (k = 0; k < 6; k++)
            if (((known >> k) & 1) && (hi[k] < bi->hull[2*k] || lo[k] > bi->hull[2*k+1]))
                break;
        if (k < 6)
            continue;
        int j;
        for (j = 0; j < bi->nlf; j++)
        {
            const int *r = bi->lf[j];
            for (k = 0; k < 6; k++)
                if (((known >> k) & 1) && (hi[k] < r[2*k] || lo[k] > r[2*k+1]))
                    break;
            if (k == 6)
                break;
        }
        if (j < bi->nlf)
            out |= 1u << i;
    }
    return out;
}

int sampleBiomeNoisePruned(const BiomeNoise *bn, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags, const BiomePrune *bp, uint32_t alive)
{
    return pruned_impl(bn, x, y, z, dat, sample_flags, bp, alive, NULL, NULL);
}

/* SSA (bio): the same, the climate noises of bn built on demand: need(ctx, k)
 * is called before climate[k] is read (k = NP_SHIFT, T, H, C, E, W) */
int sampleBiomeNoisePrunedLz(const BiomeNoise *bn, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags, const BiomePrune *bp, uint32_t alive,
    void (*need)(void *, int), void *ctx)
{
    return pruned_impl(bn, x, y, z, dat, sample_flags, bp, alive, need, ctx);
}
#undef NEED
#undef SDP

/* ── SSA (23/12): the climate tree as a table ───────────────────────────────────
 * The tree is a layout of boxes: temperature × humidity × continentalness × erosion × weirdness,
 * each one at depth 0 and at depth 1, and a few cave biomes (their own depths). The limits of the
 * boxes cut each climate into a few intervals; inside a cell of that grid, the boxes that hold the
 * point are always the same, and one that holds it is nearer than any other of its depth: the leaf of
 * a cell is looked for once (by the tree's search, the first time a point falls in it), then read.
 *   - above the lowest / highest limit of a climate: every leaf is farther by the same amount at
 *     least, and those that touch that limit by exactly that: as on the limit;
 *   - the depth: the box at depth 0 (1) is the nearest leaf if it is nearer than depth 1 (0) and than
 *     each cave leaf (their whole distances, computed), else the nearest of those. A tie, or no box around
 *     the point: the tree is searched.
 * The same leaf as get_resulting_node, ties included (the first one met, among equals). */
#define BT_CUTS 40                      /* limits of a climate, at most (28) */
#define BT_CAVE 16
typedef struct {
    const uint64_t *nodes;              /* set last: ready */
    int ok, n[6], ncave;
    int32_t low[6], high[6];            /* the lowest and the highest values of the leaves */
    int32_t cut[6][BT_CUTS];            /* first integer of each interval but the first; then INT_MAX */
    int32_t dep[2][2];
    int32_t cave[BT_CAVE][12];
    int cleaf[BT_CAVE];
    uint32_t mul[6];
    uint16_t *leaf[2];                  /* + 2; 0: not looked for yet, 1: search the tree */
    uint8_t *one[2];                    /* 1 one leaf (of depth 0 / 1) holds the cell, 2 several, 0 not looked for yet */
} BiomeTab;
static BiomeTab g_btab[16];
static volatile int g_btab_lock;

static void btab_make(BiomeTab *B, const BiomeTree *bt)
{
    const TreeBoxes *tb = tree_boxes(bt);
    memset(B, 0, sizeof(*B));
    if (!tb || !tb->bounded || bt->len > 65000)
        return;
    int hd[2] = {0, 0};
    for (uint32_t i = 0; i < bt->len; i++)
    {
        uint64_t node = bt->nodes[i];
        if ((node >> 56) != 0xFF || tb_dummy(bt, node))
            continue;                   /* not a leaf */
        int32_t bx[12];
        for (int k = 0; k < 6; k++)
        {
            int pi = (node >> 8*k) & 0xFF;
            bx[2*k] = bt->param[2*pi]; bx[2*k+1] = bt->param[2*pi+1];
        }
        int c = tb_class(bx[8], bx[9]);
        if (c == 2)
        {
            if (B->ncave == BT_CAVE) return;
            B->cleaf[B->ncave] = (int)i;
            memcpy(B->cave[B->ncave++], bx, sizeof(bx));
            continue;
        }
        if (hd[c] && (B->dep[c][0] != bx[8] || B->dep[c][1] != bx[9])) return;
        B->dep[c][0] = bx[8]; B->dep[c][1] = bx[9]; hd[c] = 1;
        for (int k = 0; k < 6; k++)
        {
            if (k == 4) continue;
            for (int s = 0; s < 2; s++)
            {
                int32_t v = s ? bx[2*k+1] + 1 : bx[2*k];
                int j;
                for (j = 0; j < B->n[k] && B->cut[k][j] != v; j++)
                    ;
                if (j < B->n[k]) continue;
                if (B->n[k] >= BT_CUTS - 8) return;
                for (j = B->n[k]++; j > 0 && B->cut[k][j-1] > v; j--)
                    B->cut[k][j] = B->cut[k][j-1];
                B->cut[k][j] = v;
            }
        }
    }
    if (!hd[0] || !hd[1]) return;
    size_t n = 1;
    for (int k = 5; k >= 0; k--)
    {
        if (k == 4) continue;
        B->low[k] = B->cut[k][0]; B->high[k] = B->cut[k][B->n[k]-1] - 1;
        /* intervals [cut j, cut j+1): n - 1; the first and the last limits: the outside, as the edge */
        for (int j = 0; j + 1 < B->n[k]; j++) B->cut[k][j] = j + 2 < B->n[k] ? B->cut[k][j+1] : INT_MAX;
        B->n[k] -= 1;
        for (int j = B->n[k] - 1; j < BT_CUTS; j++) B->cut[k][j] = INT_MAX;
        B->mul[k] = (uint32_t)n;
        n *= B->n[k];
    }
    if (n > ((size_t)1 << 23)) return;
    B->leaf[0] = (uint16_t*) calloc(n, sizeof(uint16_t));
    B->leaf[1] = (uint16_t*) calloc(n, sizeof(uint16_t));
    B->one[0] = (uint8_t*) calloc(n, 1);
    B->one[1] = (uint8_t*) calloc(n, 1);
    B->ok = B->leaf[0] && B->leaf[1] && B->one[0] && B->one[1];
}

static const BiomeTab *biome_tab(const BiomeTree *bt)
{
    int i;
    for (i = 0; i < 16; i++)
    {
        const uint64_t *n = __atomic_load_n(&g_btab[i].nodes, __ATOMIC_ACQUIRE);
        if (n == bt->nodes) return g_btab[i].ok ? &g_btab[i] : NULL;
        if (!n) break;
    }
    if (i == 16) return NULL;
    while (__atomic_exchange_n(&g_btab_lock, 1, __ATOMIC_ACQUIRE))
        ;
    for (i = 0; i < 16; i++)
        if (!g_btab[i].nodes || g_btab[i].nodes == bt->nodes) break;
    if (i < 16 && !g_btab[i].nodes)
    {
        btab_make(&g_btab[i], bt);
        __atomic_store_n(&g_btab[i].nodes, bt->nodes, __ATOMIC_RELEASE);
    }
    __atomic_store_n(&g_btab_lock, 0, __ATOMIC_RELEASE);
    return i < 16 && g_btab[i].ok ? &g_btab[i] : NULL;
}

/* how many of the limits c[0 .. ] (INT_MAX past the last) are <= v */
static inline int btab_pos(const int32_t *c, int n, int32_t v)
{
    int p = 0;
#ifdef __AVX2__
    const __m256i x = _mm256_set1_epi32(v);
    for (int j = 0; j < n; j += 8)
        p += 8 - __builtin_popcount((unsigned)_mm256_movemask_ps(_mm256_castsi256_ps(
                 _mm256_cmpgt_epi32(_mm256_loadu_si256((const __m256i*)(c + j)), x))));
#else
    while (p < n && c[p] <= v) p++;
#endif
    return p;
}

static inline uint64_t btab_d2(int64_t v, int64_t lo, int64_t hi)
{
    int64_t a = v - hi, b = lo - v, d = a > 0 ? a : b > 0 ? b : 0;
    return (uint64_t)(d * d);
}

/* is the cell `at` (which holds np) in one leaf only of depth class c? */
static int btab_one(const BiomeTab *B, const BiomeTree *bt, int c, size_t at, const int64_t *np)
{
    uint8_t v = __atomic_load_n(&B->one[c][at], __ATOMIC_RELAXED);
    if (v) return v == 1;
    int64_t q[6];
    for (int k = 0; k < 6; k++)         // (past the limits: as on them)
        q[k] = k == 4 ? 0 : np[k] < B->low[k] ? B->low[k] : np[k] > B->high[k] ? B->high[k] : np[k];
    int s = 0;
    for (uint32_t i = 0; i < bt->len && s < 2; i++)
    {
        uint64_t node = bt->nodes[i];
        if ((node >> 56) != 0xFF || tb_dummy(bt, node)) continue;
        int in = 1;
        for (int k = 0; k < 6 && in; k++)
        {
            int pi = (node >> 8*k) & 0xFF;
            const int32_t lo = bt->param[2*pi], hi = bt->param[2*pi+1];
            in = k == 4 ? tb_class(lo, hi) == c : q[k] >= lo && q[k] <= hi;
        }
        s += in;
    }
    __atomic_store_n(&B->one[c][at], (uint8_t)(s == 1 ? 1 : 2), __ATOMIC_RELAXED);
    return s == 1;
}

/* the leaf of np, or -1: search the tree. one: not NULL, *one = no other leaf is as near (no tie) */
static int btab_leaf_one(const uint64_t np[6], const BiomeTree *bt, int *one)
{
    const BiomeTab *B = biome_tab(bt);
    if (!B) return -1;
    size_t at = 0;
    uint64_t out = 0;                   /* past the limits: the distance to the edge */
    for (int k = 0; k < 6; k++)
    {
        if (k == 4) continue;
        const int64_t v = (int64_t)np[k];
        if (v < B->low[k] || v > B->high[k])
        {
            if (v < -1000000 || v > 1000000) return -1;
            out += btab_d2(v, B->low[k], B->high[k]);
        }
        at += (size_t)B->mul[k] * btab_pos(B->cut[k], B->n[k] - 1, (int32_t)v);
    }
    const int64_t d = (int64_t)np[4];
    if (d < -1000000 || d > 1000000) return -1;
    const uint64_t d0 = btab_d2(d, B->dep[0][0], B->dep[0][1]), d1 = btab_d2(d, B->dep[1][0], B->dep[1][1]);
    if (d0 == d1) return -1;
    const int c = d1 < d0;
    const uint64_t best = out + (c ? d1 : d0);
    uint64_t near_ = best;              /* a cave leaf nearer than the box */
    int cave = -1, tie = 0;
    for (int i = 0; i < B->ncave; i++)
    {
        const int32_t *b = B->cave[i];
        uint64_t s = btab_d2(d, b[8], b[9]);
        for (int k = 0; k < 6 && s <= near_; k++)
            if (k != 4) s += btab_d2((int64_t)np[k], b[2*k], b[2*k+1]);
        if (s > near_) continue;
        tie = s == near_;
        near_ = s; cave = i;
    }
    if (cave >= 0)
    {
        if (tie) return -1;
        if (one) *one = 1;
        return B->cleaf[cave];
    }
    uint16_t *cell = &B->leaf[c][at];
    uint16_t v = __atomic_load_n(cell, __ATOMIC_RELAXED);
    if (one) *one = v != 1 && btab_one(B, bt, c, at, (const int64_t *)np);
    if (v) return (int)v - 2;           /* (1: -1) */
    /* the first time: at the depth of the box itself, searched in the tree */
    uint64_t q[6];
    memcpy(q, np, sizeof(q));
    q[4] = (uint64_t)(int64_t)(c ? 10000 : 0);
    int l = get_resulting_node(q, bt, 0, 0, -1, 0);
    /* it must hold the point (brought back inside the limits) in the five other climates */
    const uint64_t node = bt->nodes[l];
    int in = 1;
    for (int k = 0; k < 6 && in; k++)
    {
        int pi = (node >> 8*k) & 0xFF;
        const int32_t lo = bt->param[2*pi], hi = bt->param[2*pi+1];
        if (k == 4) { in = lo == B->dep[c][0] && hi == B->dep[c][1]; continue; }
        const int p = btab_pos(B->cut[k], B->n[k] - 1, (int32_t)(int64_t)np[k]);
        const int first = p == 0, last = p == B->n[k] - 1;
        if (!first && !(lo <= B->cut[k][p-1])) in = 0;
        if (!last && !(hi >= B->cut[k][p] - 1)) in = 0;
        if (first && lo > B->low[k]) in = 0;
        if (last && hi < B->high[k]) in = 0;
    }
    v = (uint16_t)(in ? l + 2 : 1);
    __atomic_store_n(cell, v, __ATOMIC_RELAXED);
    return (int)v - 2;
}
static inline int btab_leaf(const uint64_t np[6], const BiomeTree *bt) { return btab_leaf_one(np, bt, NULL); }

ATTR(hot, flatten)
int climateToBiome(int mc, const uint64_t np[6], uint64_t *dat)
{
    static const BiomeTree btree18 = {
        btree18_steps, &btree18_param[0][0], btree18_nodes, btree18_order,
        sizeof(btree18_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree192 = {
        btree192_steps, &btree192_param[0][0], btree192_nodes, btree192_order,
        sizeof(btree192_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree19 = {
        btree19_steps, &btree19_param[0][0], btree19_nodes, btree19_order,
        sizeof(btree19_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree20 = {
        btree20_steps, &btree20_param[0][0], btree20_nodes, btree20_order,
        sizeof(btree20_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree21wd = {
        btree21wd_steps, &btree21wd_param[0][0], btree21wd_nodes, btree21wd_order,
        sizeof(btree21wd_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree262 = {
        btree262_steps, &btree262_param[0][0], btree262_nodes, btree262_order,
        sizeof(btree262_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree263 = {
        btree263_steps, &btree263_param[0][0], btree263_nodes, btree263_order,
        sizeof(btree263_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree264 = {
        btree264_steps, &btree264_param[0][0], btree264_nodes, btree264_order,
        sizeof(btree264_nodes) / sizeof(uint64_t)
    };

    const BiomeTree *bt;
    int idx;

    if (mc >= MC_26_4)
        bt = &btree264;
    else if (mc >= MC_26_3)
        bt = &btree263;
    else if (mc >= MC_26_2)
        bt = &btree262;
    else if (mc >= MC_1_21_WD)
        bt = &btree21wd;
    else if (mc >= MC_1_20_6)
        bt = &btree20;
    else if (mc >= MC_1_19_4)
        bt = &btree19;
    else if (mc >= MC_1_19_2)
        bt = &btree192;
    else
        bt = &btree18;

    idx = btab_leaf(np, bt);                    // SSA (23/12): the table first
    if (idx >= 0)
    {
        if (dat)
        {   // the leaf given stays, unless one is strictly nearer
            int alt = (int) *dat;
            if (alt != 0 && alt != idx && get_np_dist(np, bt, alt) <= get_np_dist(np, bt, idx))
                idx = alt;
            *dat = (uint64_t) idx;
        }
        return (bt->nodes[idx] >> 48) & 0xFF;
    }

    if (dat)
    {
        int alt = (int) *dat;
        uint64_t ds = get_np_dist(np, bt, alt);
        idx = get_resulting_node(np, bt, 0, alt, ds, 0);
        *dat = (uint64_t) idx;
    }
    else
    {
        idx = get_resulting_node(np, bt, 0, 0, -1, 0);
    }

    return (bt->nodes[idx] >> 48) & 0xFF;
}

/* SSA (p95): the tree search of get_resulting_node, started with a distance
 * bound and no candidate. It returns the first leaf, in traversal order, among
 * the nearest ones -- as the unbounded search does -- provided the bound is
 * above the nearest distance (else -1). Same traversal and same strict
 * comparisons as get_resulting_node; only branches whose box is at least the
 * bound away are skipped earlier. (Passing the hint as 'alt' with dist+1, as a
 * first version did, was NOT exact: a branch with no better leaf returns the
 * hint, which then lowers the bound to its own distance and hides an earlier
 * leaf at the same distance.) */
/* grn_bound on the decoded boxes (tree_boxes) */
static int grn_bound_tb(const uint64_t np[6], const BiomeTree *bt, const TreeBoxes *tb, int idx,
    uint64_t *pds, int depth)
{
    if (bt->steps[depth] == 0)
        return idx;
    uint32_t step;
    do
    {
        step = bt->steps[depth];
        depth++;
    }
    while (idx+step >= bt->len);

    uint64_t node = bt->nodes[idx];
    uint16_t inner = node >> 48;
    int leaf = -1;
    uint32_t i, n;

    for (i = 0, n = tb->nkid[idx]; i < n; i++)
    {
        uint64_t ds_inner = tb_node_lt(np, tb, inner, *pds);
        if (ds_inner < *pds)
        {
            uint64_t ds_sub = *pds;
            int leaf2 = grn_bound_tb(np, bt, tb, inner, &ds_sub, depth);
            if (leaf2 >= 0)
            {
                uint64_t ds_leaf2 = (inner == leaf2) ? ds_inner : tb_node_lt(np, tb, leaf2, *pds);
                if (ds_leaf2 < *pds)
                {
                    *pds = ds_leaf2;
                    leaf = leaf2;
                }
            }
        }
        inner += step;
        if (inner >= bt->len)
            break;
    }
    return leaf;
}

static int grn_bound(const uint64_t np[6], const BiomeTree *bt, int idx,
    uint64_t *pds, int depth)
{
    if (depth == 0 && idx == 0)
    {   // SSA (sh): on the decoded boxes
        const TreeBoxes *tb = tree_boxes(bt);
        if (tb)
            return grn_bound_tb(np, bt, tb, idx, pds, depth);
    }
    if (bt->steps[depth] == 0)
        return idx;
    uint32_t step;
    do
    {
        step = bt->steps[depth];
        depth++;
    }
    while (idx+step >= bt->len);

    uint64_t node = bt->nodes[idx];
    uint16_t inner = node >> 48;
    int leaf = -1;
    uint32_t i, n;

    for (i = 0, n = bt->order; i < n; i++)
    {
        uint64_t ds_inner = get_np_dist(np, bt, inner);
        if (ds_inner < *pds)
        {
            uint64_t ds_sub = *pds;
            int leaf2 = grn_bound(np, bt, inner, &ds_sub, depth);
            if (leaf2 >= 0)
            {
                uint64_t ds_leaf2 = (inner == leaf2) ? ds_inner : get_np_dist(np, bt, leaf2);
                if (ds_leaf2 < *pds)
                {
                    *pds = ds_leaf2;
                    leaf = leaf2;
                }
            }
        }
        inner += step;
        if (inner >= bt->len)
            break;
    }
    return leaf;
}

/* climateToBiome(mc, np, NULL) using the leaf of a neighbouring cell to get a
 * tight starting bound: same result, most branches cut at once.
 * *hint: leaf index in/out, < 0 = none. */
static int climateToBiomeHint(int mc, const uint64_t np[6], int *hint)
{
    const BiomeTree *bt = ssa_btree(mc);
    int idx = btab_leaf(np, bt);                // SSA (23/12): the table first
    if (idx >= 0)
    {
        *hint = idx;
        return (bt->nodes[idx] >> 48) & 0xFF;
    }
    if (*hint >= 0 && (uint32_t)*hint < bt->len)
    {
        uint64_t ds = get_np_dist(np, bt, *hint) + 1;
        idx = grn_bound(np, bt, 0, &ds, 0);
    }
    if (idx < 0)
        idx = get_resulting_node(np, bt, 0, 0, -1, 0);
    *hint = idx;
    return (bt->nodes[idx] >> 48) & 0xFF;
}


static const BiomeTree *ssa_btree(int mc)
{
    if (mc < MC_1_18)
        return NULL;
    static const BiomeTree btree18 = {
        btree18_steps, &btree18_param[0][0], btree18_nodes, btree18_order,
        sizeof(btree18_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree192 = {
        btree192_steps, &btree192_param[0][0], btree192_nodes, btree192_order,
        sizeof(btree192_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree19 = {
        btree19_steps, &btree19_param[0][0], btree19_nodes, btree19_order,
        sizeof(btree19_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree20 = {
        btree20_steps, &btree20_param[0][0], btree20_nodes, btree20_order,
        sizeof(btree20_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree21wd = {
        btree21wd_steps, &btree21wd_param[0][0], btree21wd_nodes, btree21wd_order,
        sizeof(btree21wd_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree262 = {
        btree262_steps, &btree262_param[0][0], btree262_nodes, btree262_order,
        sizeof(btree262_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree263 = {
        btree263_steps, &btree263_param[0][0], btree263_nodes, btree263_order,
        sizeof(btree263_nodes) / sizeof(uint64_t)
    };
    static const BiomeTree btree264 = {
        btree264_steps, &btree264_param[0][0], btree264_nodes, btree264_order,
        sizeof(btree264_nodes) / sizeof(uint64_t)
    };

    const BiomeTree *bt;

    if (mc >= MC_26_4)
        bt = &btree264;
    else if (mc >= MC_26_3)
        bt = &btree263;
    else if (mc >= MC_26_2)
        bt = &btree262;
    else if (mc >= MC_1_21_WD)
        bt = &btree21wd;
    else if (mc >= MC_1_20_6)
        bt = &btree20;
    else if (mc >= MC_1_19_4)
        bt = &btree19;
    else if (mc >= MC_1_19_2)
        bt = &btree192;
    else
        bt = &btree18;

    return bt;
}

const SsaBiomeCells *ssaBiomeCells(int mc)
{
    static SsaBiomeCells C[64]; static signed char st[64]; static volatile int lock;
    if (mc < MC_1_18 || mc >= 64) return NULL;
    int s = __atomic_load_n(&st[mc], __ATOMIC_ACQUIRE);
    if (!s)
    {
        while (__atomic_exchange_n(&lock, 1, __ATOMIC_ACQUIRE))
            ;
        if (!st[mc])
        {
            const BiomeTree *bt = ssa_btree(mc);
            const BiomeTab *B = bt ? biome_tab(bt) : NULL;
            if (B)
            {
                C[mc].mc = mc; C[mc].tab = B; C[mc].tree = bt;
                for (int k = 0; k < 6; k++)
                {
                    C[mc].n[k] = k == 4 ? 0 : B->n[k] - 1;
                    for (int i = 0; i < 48; i++)
                        C[mc].cut[k][i] = i < C[mc].n[k] ? (float) B->cut[k][i] : INFINITY;
                }
            }
            __atomic_store_n(&st[mc], (signed char)(B ? 1 : -1), __ATOMIC_RELEASE);
        }
        s = st[mc];
        __atomic_store_n(&lock, 0, __ATOMIC_RELEASE);
    }
    return s > 0 ? &C[mc] : NULL;
}

int ssaBiomeOfCell(const SsaBiomeCells *S, const uint8_t idx[6], int one, int *leaf)
{
    const BiomeTab *B = (const BiomeTab *) S->tab;
    const BiomeTree *bt = (const BiomeTree *) S->tree;
    const size_t at = (size_t)B->mul[0] * idx[0] + (size_t)B->mul[1] * idx[1] + (size_t)B->mul[2] * idx[2]
        + (size_t)B->mul[3] * idx[3] + (size_t)B->mul[5] * idx[5];
    int v = __atomic_load_n(&B->leaf[0][at], __ATOMIC_RELAXED);
    if (!v || (one && !__atomic_load_n(&B->one[0][at], __ATOMIC_RELAXED)))
    {   // a point of the cell: the first value of each interval
        int64_t np[6]; int o = 0;
        for (int k = 0; k < 6; k++)
            np[k] = k == 4 ? 0 : idx[k] ? B->cut[k][idx[k] - 1] : B->low[k];
        v = btab_leaf_one((const uint64_t *) np, bt, one ? &o : NULL) + 2;
    }
    if (v < 2 || (one && B->one[0][at] != 1)) return -1;
    if (leaf) *leaf = v - 2;
    return (bt->nodes[v - 2] >> 48) & 0xFF;
}

/* SSA (23/12): the biome where the climates are v (T, H, C, E, ·, W, ×10000, each to CLIMATE_ERR), at the
 * quart height y — what sampleBiomeNoise gives there — or -3 when v is not precise enough to say:
 * every integer the climates can be truncated to is tried (two values where v is next to an integer; the
 * depth: the spline moves by at most 20 × the error, 90 on its steep part, measured 14.3 and 61), and all must fall
 * on the same leaf of the tree. For the depth, the two ends are enough when no leaf has a limit between
 * them: the difference of the distances to two leaves is then monotonous.
 * coarse: the search of the scales above 1:4 (*dat = 0).
 * only: not NULL, the leaf (climateToBiome's *dat), and -3 too where another leaf is as near (where the search
 * starts from would matter). */
#define CLIMATE_ERR 0.05
int ssaBiomeOfClimates(const BiomeNoise *bn, const float v[6], int y, int coarse, int *only)
{
    const BiomeTree *bt = ssa_btree(bn->mc);
    if (!bt) return -3;
    int64_t lo[6], hi[6];
    for (int k = 0; k < 6; k++) {
        if (k == 4) continue;
        lo[k] = (int64_t)((double)v[k] - CLIMATE_ERR);
        hi[k] = (int64_t)((double)v[k] + CLIMATE_ERR);
    }
    const float c = v[2] / 10000.0F, e = v[3] / 10000.0F, w = v[5] / 10000.0F;
    float np_param[] = {
        c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
    };
    double off = getSpline(bn->sp, np_param) + 0.015F;
    float d = 1.0 - (y * 4) / 128.0 - 83.0/160.0 + off;
    const double ed = (c > -0.19F && c < -0.09F ? 90 : 20) * CLIMATE_ERR + 0.05;
    lo[4] = (int64_t)(10000.0 * d - ed);
    hi[4] = (int64_t)(10000.0 * d + ed);
    /* the depths where a leaf starts or ends */
    static int edges[64][64], n_edges[64];
    const int mc = bn->mc;
    if (mc < 0 || mc >= 64) return -3;
    int ne = __atomic_load_n(&n_edges[mc], __ATOMIC_ACQUIRE);
    if (!ne) {
        static int lock;
        while (__atomic_exchange_n(&lock, 1, __ATOMIC_ACQUIRE))
            ;
        ne = n_edges[mc];
        for (uint32_t i = 0; !ne || i < bt->len; i++) {
            if (i >= bt->len) break;
            int pi = (bt->nodes[i] >> 32) & 0xFF;
            for (int s = 0; s < 2; s++) {
                int x = bt->param[2*pi + s], q;
                for (q = 0; q < ne && edges[mc][q] != x; q++)
                    ;
                if (q == ne && ne < 63) edges[mc][ne++] = x;
                else if (q == ne) ne = 64;
            }
            if (ne >= 64) break;
        }
        __atomic_store_n(&n_edges[mc], ne, __ATOMIC_RELEASE);
        __atomic_store_n(&lock, 0, __ATOMIC_RELEASE);
    }
    if (ne >= 64) return -3;
    int every = coarse;                     /* every depth in between, not only the ends */
    if (hi[4] - lo[4] > 1)
        for (int q = 0; q < ne && !every; q++)
            every = edges[mc][q] >= lo[4] && edges[mc][q] <= hi[4];
    int dim[6], nd = 0;
    for (int k = 0; k < 6; k++)
        if (k != 4 && lo[k] != hi[k]) dim[nd++] = k;
    if (nd > 2) return -3;
    int64_t np[6];
    for (int k = 0; k < 6; k++) np[k] = lo[k];
    int leaf = -1, id = -1;
    const int64_t step = every || hi[4] == lo[4] ? 1 : hi[4] - lo[4];
    if ((hi[4] - lo[4]) / step > 4) return -3;
    for (int m = 0; m < (1 << nd); m++) {
        for (int q = 0; q < nd; q++) np[dim[q]] = (m >> q) & 1 ? hi[dim[q]] : lo[dim[q]];
        for (np[4] = lo[4]; np[4] <= hi[4]; np[4] += step) {
            if (coarse) {
                uint64_t dat = 0;
                int r = climateToBiome(mc, (const uint64_t *)np, &dat);
                if (id >= 0 && r != id) return -3;
                id = r;
            } else {
                int one = 0, l = btab_leaf_one((const uint64_t *)np, bt, only ? &one : NULL);
                if (only && (l < 0 || !one)) return -3;
                if (l < 0) l = get_resulting_node((const uint64_t *)np, bt, 0, 0, -1, 0);
                int r = (bt->nodes[l] >> 48) & 0xFF;
                if (leaf >= 0 && l != leaf && (step > 1 || only || r != id)) return -3;
                leaf = l; id = r;
            }
        }
    }
    if (only) *only = leaf;
    return id;
}

/* ── SSA (p93): climate noises with shared, on-demand octaves ─────────────
 * Same constants as init_climate_seed() (checked equal sample by sample
 * against setClimateParaSeed in tests/perlin_check.c). */
static int climate_para_def(int nptype, int large, const double **amp,
    int *omin, int *len, uint64_t *xl, uint64_t *xh)
{
    static const double a_temp[]  = {1.5, 0, 1, 0, 0, 0};
    static const double a_humi[]  = {1, 1, 0, 0, 0, 0};
    static const double a_cont[]  = {1, 1, 2, 2, 2, 1, 1, 1, 1};
    static const double a_eros[]  = {1, 1, 0, 1, 1};
    static const double a_weird[] = {1, 2, 1, 0, 0, 0};
    switch (nptype)
    {
    // NP_SHIFT == NP_DEPTH: setClimateParaSeed treats it as depth (C, E, W),
    // not supported here (the caller keeps setClimateParaSeed)
    case NP_TEMPERATURE:
        *amp = a_temp; *omin = large ? -12 : -10; *len = 6;
        *xl = large ? 0x944b0073edf549db : 0x5c7e6b29735f0d7f;
        *xh = large ? 0x4ff44347e9d22b96 : 0xf7d86f1bbc734988; return 1;
    case NP_HUMIDITY:
        *amp = a_humi; *omin = large ? -10 : -8; *len = 6;
        *xl = large ? 0x71b8ab943dbd5301 : 0x81bb4d22e8dc168e;
        *xh = large ? 0xbb63ddcf39ff7a2b : 0xf1c8b4bea16303cd; return 1;
    case NP_CONTINENTALNESS:
        *amp = a_cont; *omin = large ? -11 : -9; *len = 9;
        *xl = large ? 0x9a3f51a113fce8dc : 0x83886c9d0ae3a662;
        *xh = large ? 0xee2dbd157e5dcdad : 0xafa638a61b42e8ad; return 1;
    case NP_EROSION:
        *amp = a_eros; *omin = large ? -11 : -9; *len = 5;
        *xl = large ? 0x8c984b1f8702a951 : 0xd02491e6058f6fd8;
        *xh = large ? 0xead7b1f92bae535f : 0x4792512c94c17a80; return 1;
    case NP_WEIRDNESS:
        *amp = a_weird; *omin = -7; *len = 6;
        *xl = 0xefc8ef4d36102b34; *xh = 0x1beeeb324a0f24ea; return 1;
    }
    return 0;
}

int climLazyGet(ClimLazy *cl, DoublePerlinNoise *view, uint64_t seed,
    int large, int nptype, int nmax)
{
    if (!cl->valid || cl->seed != seed || cl->large != large || cl->nptype != nptype)
    {
        const double *amp;
        int omin, len, i, n;
        uint64_t xl, xh;
        if (!climate_para_def(nptype, large, &amp, &omin, &len, &xl, &xh))
            return 0;
        Xoroshiro pxr;
        xSetSeed(&pxr, seed);
        uint64_t xlo = xNextLong(&pxr);
        uint64_t xhi = xNextLong(&pxr);
        pxr.lo = xlo ^ xl;
        pxr.hi = xhi ^ xh;
        // xDoublePerlinInit: octA then octB, each xOctaveInit draws 2 longs
        cl->xloA = xNextLong(&pxr); cl->xhiA = xNextLong(&pxr);
        cl->xloB = xNextLong(&pxr); cl->xhiB = xNextLong(&pxr);
        cl->amp = amp; cl->omin = omin; cl->len = len;
        for (i = n = 0; i < len; i++)
            if (amp[i] != 0)
                cl->idx[n++] = i;
        cl->tot = n;
        cl->haveA = cl->haveB = 0;
        // xDoublePerlinInit's amplitude: len without leading/trailing zeros
        int tl = len;
        for (i = len-1; i >= 0 && amp[i] == 0.0; i--) tl--;
        for (i = 0; amp[i] == 0.0; i++) tl--;
        static const double amp_ini[] = {
            0, 5./6, 10./9, 15./12, 20./15, 25./18, 30./21, 35./24, 40./27, 45./30,
        };
        cl->amplitude = amp_ini[tl];
        cl->seed = seed; cl->large = large; cl->nptype = nptype; cl->valid = 1;
    }
    int na = cl->tot, nb = cl->tot;
    if (nmax > 0)
    {
        na = (nmax + 1) >> 1;
        nb = nmax - na;
        if (na > cl->tot) na = cl->tot;
        if (nb > cl->tot) nb = cl->tot;
    }
    while (cl->haveA < na && cl->haveB < nb && cl->haveA == cl->haveB)
    {   // SSA (clim): octaves A and B of the same rank, two at a time
        int k = cl->haveA, i = cl->idx[k];
        Xoroshiro ra, rb;
        xOctaveSeed(&ra, cl->xloA, cl->xhiA, cl->omin, i);
        xOctaveSeed(&rb, cl->xloB, cl->xhiB, cl->omin, i);
        xPerlinInitPair(&cl->octA[k], &ra, &cl->octB[k], &rb);
        xOctaveSet(&cl->octA[k], cl->amp, cl->omin, cl->len, i);
        xOctaveSet(&cl->octB[k], cl->amp, cl->omin, cl->len, i);
        cl->haveA++; cl->haveB++;
    }
    while (cl->haveA < na)
    {
        xOctaveInitOne(&cl->octA[cl->haveA], cl->xloA, cl->xhiA, cl->amp,
            cl->omin, cl->len, cl->idx[cl->haveA]);
        cl->haveA++;
    }
    while (cl->haveB < nb)
    {
        xOctaveInitOne(&cl->octB[cl->haveB], cl->xloB, cl->xhiB, cl->amp,
            cl->omin, cl->len, cl->idx[cl->haveB]);
        cl->haveB++;
    }
    view->amplitude = cl->amplitude;
    view->octA.octaves = cl->octA;
    view->octA.octcnt = na;
    view->octB.octaves = cl->octB;
    view->octB.octcnt = nb;
    return 1;
}

void setClimateParaSeed(BiomeNoise *bn, uint64_t seed, int large, int nptype, int nmax)
{
    Xoroshiro pxr;
    xSetSeed(&pxr, seed);
    uint64_t xlo = xNextLong(&pxr);
    uint64_t xhi = xNextLong(&pxr);
    if (nptype == NP_DEPTH)
    {
        int n = 0;
        n += init_climate_seed(bn->climate + NP_CONTINENTALNESS,
            bn->oct + n, xlo, xhi, large,    NP_CONTINENTALNESS, nmax);
        n += init_climate_seed(bn->climate + NP_EROSION,
            bn->oct + n, xlo, xhi, large,    NP_EROSION, nmax);
        n += init_climate_seed(bn->climate + NP_WEIRDNESS,
            bn->oct + n, xlo, xhi, large,    NP_WEIRDNESS, nmax);
    }
    else
    {
        init_climate_seed(bn->climate + nptype, bn->oct, xlo, xhi, large, nptype, nmax);
    }
    bn->nptype = nptype;
}

double sampleClimatePara(const BiomeNoise *bn, int64_t *np, double x, double z)
{
    if (bn->nptype == NP_DEPTH)
    {
        float c, e, w;
        c = sampleDoublePerlin(bn->climate + NP_CONTINENTALNESS, x, 0, z);
        e = sampleDoublePerlin(bn->climate + NP_EROSION, x, 0, z);
        w = sampleDoublePerlin(bn->climate + NP_WEIRDNESS, x, 0, z);

        float np_param[] = {
            c, e, -3.0F * ( fabsf( fabsf(w) - 0.6666667F ) - 0.33333334F ), w,
        };
        double off = getSpline(bn->sp, np_param) + 0.015F;
        int y = 0;
        float d = 1.0 - (y * 4) / 128.0 - 83.0/160.0 + off;
        if (np)
        {
            np[2] = (int64_t)(10000.0F*c);
            np[3] = (int64_t)(10000.0F*e);
            np[4] = (int64_t)(10000.0F*d);
            np[5] = (int64_t)(10000.0F*w);
        }
        return d;
    }
    double p = sampleDoublePerlin(bn->climate + bn->nptype, x, 0, z);
    if (np)
        np[bn->nptype] = (int64_t)(10000.0F*p);
    return p;
}

void genBiomeNoiseChunkSection(const BiomeNoise *bn, int out[4][4][4],
    int cx, int cy, int cz, uint64_t *dat)
{
    uint64_t buf = 0;
    int i, j, k;
    int x4 = cx * 4, y4 = cy * 4, z4 = cz * 4;
    if (dat == NULL)
        dat = &buf;
    if (*dat == 0)
    {   // try to determine the ending point of the last chunk section
        sampleBiomeNoise(bn, NULL, x4+3, y4-1, z4+3, dat, 0);
    }

    // iteration order is important
    for (i = 0; i < 4; ++i) {
        for (j = 0; j < 4; ++j) {
            for (k = 0; k < 4; ++k) {
                out[i][j][k] = sampleBiomeNoise(bn, NULL, x4+i, y4+j, z4+k, dat, 0);
            }
        }
    }
}

/* SSA (23/12): the same grid by tiles of 8 x 8 cells (climbatch.inc.c, set by session_engine.c when it is
 * loaded; NULL: one cell after the other). 0: it cannot, nothing written. */
int (*ssaBiomeGrid)(const BiomeNoise *bn, int *out, Range r, int opt);
int (*ssaBiomeLeaves)(const BiomeNoise *bn, int x, int z, int w, int h, int y, int *ids, int *leaves);

static void genBiomeNoise3D(const BiomeNoise *bn, int *out, Range r, int opt)
{
    if (ssaBiomeGrid && bn->nptype < 0 && r.sx >= 4 && r.sz >= 4 && ssaBiomeGrid(bn, out, r, opt))
        return;
    uint64_t dat = 0;
    uint64_t *p_dat = opt ? &dat : NULL;
    uint32_t flags = opt ? SAMPLE_NO_SHIFT : 0;
    int hint = -1;
    int i, j, k;
    int *p = out;
    int scale = r.scale > 4 ? r.scale / 4 : 1;
    int mid = scale / 2;
    for (k = 0; k < r.sy; k++)
    {
        int yk = (r.y+k);
        for (j = 0; j < r.sz; j++)
        {
            int zj = (r.z+j)*scale + mid;
            for (i = 0; i < r.sx; i++)
            {
                int xi = (r.x+i)*scale + mid;
                // SSA (p95): same results as sampleBiomeNoise(bn, NULL, xi,
                // yk, zj, p_dat, flags); faster tree search at 1:4 (hint),
                // table-gradient Perlin (faster at every scale, measured)
                *p = sampleBiomeNoiseHint(bn, xi, yk, zj, &hint, p_dat,
                        flags | SAMPLE_SSA_SCATTERED);
                p++;
            }
        }
    }
}

int genBiomeNoiseScaled(const BiomeNoise *bn, int *out, Range r, uint64_t sha)
{
    if (r.sy == 0)
        r.sy = 1;

    uint64_t siz = (uint64_t)r.sx*r.sy*r.sz;
    int i, j, k;

    if (r.scale == 1)
    {
        Range s = getVoronoiSrcRange(r);
        int *src;
        if (siz > 1)
        {   // the source range is large enough that we can try optimizing
            src = out + siz;
            genBiomeNoise3D(bn, src, s, 0);
        }
        else
        {
            src = NULL;
        }

        int *p = out;
        for (k = 0; k < r.sy; k++)
        {
            for (j = 0; j < r.sz; j++)
            {
                for (i = 0; i < r.sx; i++)
                {
                    int x4, z4, y4;
                    voronoiAccess3D(sha, r.x+i, r.y+k, r.z+j, &x4, &y4, &z4);
                    y4 = ssaClampQuartY118(y4);     // (26.4) as the game's chunks
                    if (src)
                    {
                        x4 -= s.x; y4 -= s.y; z4 -= s.z;
                        *p = src[(int64_t)y4*s.sx*s.sz + (int64_t)z4*s.sx + x4];
                    }
                    else
                    {
                        *p = sampleBiomeNoise(bn, 0, x4, y4, z4, 0, 0);
                    }
                    p++;
                }
            }
        }
    }
    else
    {
        // There is (was?) an optimization that causes MC-241546, and should
        // not be enabled for accurate results. However, if the scale is higher
        // than 1:4, the accuracy becomes questionable anyway. Furthermore
        // situations that want to use a higher scale are usually better off
        // with a faster, if imperfect, result.
        genBiomeNoise3D(bn, out, r, r.scale > 4);
    }
    return 0;
}

static void genColumnNoise(const SurfaceNoiseBeta *snb, SeaLevelColumnNoiseBeta *dest,
    double cx, double cz, double lacmin)
{
    dest->contASample = sampleOctaveAmp(&snb->octcontA, cx, 0, cz, 0, 0, 1);
    dest->contBSample = sampleOctaveAmp(&snb->octcontB, cx, 0, cz, 0, 0, 1);
    sampleOctaveBeta17Terrain(&snb->octmin, dest->minSample, cx, cz, 0, lacmin);
    sampleOctaveBeta17Terrain(&snb->octmax, dest->maxSample, cx, cz, 0, lacmin);
    sampleOctaveBeta17Terrain(&snb->octmain, dest->mainSample, cx, cz, 1, lacmin);
}

static void processColumnNoise(double *out, const SeaLevelColumnNoiseBeta *src,
    const double climate[2])
{
    double humi = 1 - climate[0] * climate[1];
    humi *= humi;
    humi *= humi;
    humi = 1 - humi;
    double contA = (src->contASample + 256) / 512 * humi;
    contA = (contA > 1) ? 1.0 : contA;
    double contB = src->contBSample / 8000;
    if (contB < 0)
        contB = -contB * 0.3;
    contB = contB*3-2;
    if (contB < 0)
    {
        contB /= 2;
        contB = (contB < -1) ? -1.0 / 1.4 / 2 : contB / 1.4 / 2;
        contA = 0;
    }
    else
    {
        contB = (contB > 1) ? 1.0/8 : contB/8;
    }
    contA = (contA < 0) ? 0.5 : contA+0.5;
    contB = (contB * 17.0) / 16;
    contB = 17.0 / 2 + contB * 4;
    const double *low = src->minSample;
    const double *high = src->maxSample;
    const double *selector = src->mainSample;
    int i;
    for (i = 0; i <= 1; i++)
    {
        double chooseLHS;
        double procCont = ((i + 7 - contB) * 12) / contA;
        procCont = (procCont < 0) ? procCont*4 : procCont;
        double lSample = low[i] / 512;
        double hSample = high[i] / 512;
        double sSample = (selector[i] / 10 + 1) / 2;
        chooseLHS = (sSample < 0.0) ? lSample : (sSample > 1) ? hSample :
            lSample + (hSample - lSample) * sSample;
        chooseLHS -= procCont;
        out[i] = chooseLHS;
    }
}

static double lerp4(
    const double a[2], const double b[2], const double c[2], const double d[2],
    double dy, double dx, double dz)
{
    double b00 = a[0] + (a[1] - a[0]) * dy;
    double b01 = b[0] + (b[1] - b[0]) * dy;
    double b10 = c[0] + (c[1] - c[0]) * dy;
    double b11 = d[0] + (d[1] - d[0]) * dy;
    double b0 = b00 + (b10 - b00) * dz;
    double b1 = b01 + (b11 - b01) * dz;
    return b0 + (b1 - b0) * dx;
}

double approxSurfaceBeta(const BiomeNoiseBeta *bnb, const SurfaceNoiseBeta *snb,
    int x, int z)
{
    // TODO: sample vertically to get a more accurate height value
    double climate[2];
    sampleBiomeNoiseBeta(bnb, NULL, climate, x, z);
    double cols[2];
    SeaLevelColumnNoiseBeta colNoise;
    genColumnNoise(snb, &colNoise, x*0.25, z*0.25, 0);
    processColumnNoise(cols, &colNoise, climate);
    return 63 + (cols[0]*0.125 + cols[1]*0.875) * 0.5;
}

int genBiomeNoiseBetaScaled(const BiomeNoiseBeta *bnb,
    const SurfaceNoiseBeta *snb, int *out, Range r)
{
    if (!snb || r.scale >= 4)
    {
        int i, j;
        int mid = r.scale >> 1;
        for (j = 0; j < r.sz; j++)
        {
            int z = (r.z+j)*r.scale + mid;
            for (i = 0; i < r.sx; i++)
            {
                double climate[2];
                int x = (r.x+i)*r.scale + mid;
                int id = sampleBiomeNoiseBeta(bnb, NULL, climate, x, z);

                if (snb)
                {
                    double cols[2];
                    SeaLevelColumnNoiseBeta colNoise;
                    genColumnNoise(snb, &colNoise, x*0.25, z*0.25, 4.0/r.scale);
                    processColumnNoise(cols, &colNoise, climate);
                    if (cols[0]*0.125 + cols[1]*0.875 <= 0)
                        id = (climate[0] < 0.5) ? frozen_ocean : ocean;
                }
                out[(int64_t)j*r.sx + i] = id;
            }
        }
        return 0;
    }

    int cellwidth = r.scale >> 1;
    int cx1 = r.x >> (2 >> cellwidth);
    int cz1 = r.z >> (2 >> cellwidth);
    int cx2 = cx1 + (r.sx >> (2 >> cellwidth)) + 1;
    int cz2 = cz1 + (r.sz >> (2 >> cellwidth)) + 1;
    int steps = 4 >> cellwidth;
    int minDim, maxDim;
    if (cx2-cx1 > cz2-cz1) {
        maxDim = cx2-cx1;
        minDim = cz2-cz1;
    } else {
        maxDim = cz2-cz1;
        minDim = cx2-cx1;
    }
    int bufLen = minDim * 2 + 1;

    int i, j, x, z, cx, cz;
    int xStart = cx1;
    int zStart = cz1;
    int idx = 0;
    SeaLevelColumnNoiseBeta *buf = (SeaLevelColumnNoiseBeta*) (out + (int64_t)r.sx * r.sz);
    SeaLevelColumnNoiseBeta *colNoise;
    double cols[8];
    double climate[2];
    static const int off[] = { 1, 4, 7, 10, 13 };

    // Diagonal traversal of range region, in order to minimize size of saved
    // column noise buffer
    int stripe;
    for (stripe = 0; stripe < maxDim + minDim - 1; stripe++)
    {
        cx = xStart;
        cz = zStart;
        while (cx < cx2 && cz >= cz1)
        {
            int csx = (cx * 4) & ~15; // start of chunk coordinates
            int csz = (cz * 4) & ~15;
            int ci = cx & 3;
            int cj = cz & 3;

            colNoise = &buf[idx];
            if (stripe == 0)
                genColumnNoise(snb, colNoise, cx, cz, 0);
            sampleBiomeNoiseBeta(bnb, NULL, climate, csx+off[ci], csz+off[cj]);
            processColumnNoise(&cols[0], colNoise, climate);

            colNoise = &buf[(idx + minDim + 1) % bufLen];
            if (cz == cz1)
                genColumnNoise(snb, colNoise, cx+1, cz, 0);
            sampleBiomeNoiseBeta(bnb, NULL, climate, csx+off[ci+1], csz+off[cj]);
            processColumnNoise(&cols[2], colNoise, climate);

            colNoise = &buf[(idx + minDim) % bufLen];
            if (cx == cx1)
                genColumnNoise(snb, colNoise, cx, cz+1, 0);
            sampleBiomeNoiseBeta(bnb, NULL, climate, csx+off[ci], csz+off[cj+1]);
            processColumnNoise(&cols[4], colNoise, climate);

            colNoise = &buf[idx];
            genColumnNoise(snb, colNoise, cx+1, cz+1, 0);
            sampleBiomeNoiseBeta(bnb, NULL, climate, csx+off[ci+1], csz+off[cj+1]);
            processColumnNoise(&cols[6], colNoise, climate);

            // scale=1: cellwidth=0, steps=4
            // scale=4: cellwidth=2, steps=1
            for (j = 0; j < steps; j++)
            {
                z = cz * steps + j;
                if (z < r.z || z >= r.z + r.sz)
                    continue;
                for (i = 0; i < steps; i++)
                {
                    x = cx * steps + i;
                    if (x < r.x || x >= r.x + r.sx)
                        continue;
                    int mid = r.scale >> 1;
                    int bx = x * r.scale + mid;
                    int bz = z * r.scale + mid;
                    int id = sampleBiomeNoiseBeta(bnb, NULL, climate, bx, bz);
                    double dx = (bx & 3) * 0.25;
                    double dz = (bz & 3) * 0.25;
                    if (lerp4(cols+0, cols+2, cols+4, cols+6, 7./8, dx, dz) <= 0)
                        id = (climate[0] < 0.5) ? frozen_ocean : ocean;
                    out[(int64_t)(z - r.z) * r.sx + (x - r.x)] = id;
                }
            }

            cx++;
            cz--;
            idx = (idx+1) % bufLen;
        }
        if (zStart < cz2-1)
            zStart++;
        else
            xStart++;
        if (stripe+1 < minDim)
            idx = (idx + minDim-stripe-1) % bufLen;
        else if (stripe+1 > maxDim)
            idx = (idx + stripe-maxDim+2) % bufLen;
        else if (xStart > cx1)
            idx = (idx + 1) % bufLen;
    }
    return 0;
}


int getBiomeDepthAndScale(int id, double *depth, double *scale, int *grass)
{
    const int dh = 62; // default height
    double s = 0, d = 0, g = 0;
    switch (id) {
    case ocean:                         s = 0.100; d = -1.000; g = dh; break;
    case plains:                        s = 0.050; d =  0.125; g = dh; break;
    case desert:                        s = 0.050; d =  0.125; g =  0; break;
    case mountains:                     s = 0.500; d =  1.000; g = dh; break;
    case forest:                        s = 0.200; d =  0.100; g = dh; break;
    case taiga:                         s = 0.200; d =  0.200; g = dh; break;
    case swamp:                         s = 0.100; d = -0.200; g = dh; break;
    case river:                         s = 0.000; d = -0.500; g = 60; break;
    case frozen_ocean:                  s = 0.100; d = -1.000; g = dh; break;
    case frozen_river:                  s = 0.000; d = -0.500; g = 60; break;
    case snowy_tundra:                  s = 0.050; d =  0.125; g = dh; break;
    case snowy_mountains:               s = 0.300; d =  0.450; g = dh; break;
    case mushroom_fields:               s = 0.300; d =  0.200; g =  0; break;
    case mushroom_field_shore:          s = 0.025; d =  0.000; g =  0; break;
    case beach:                         s = 0.025; d =  0.000; g = 64; break;
    case desert_hills:                  s = 0.300; d =  0.450; g =  0; break;
    case wooded_hills:                  s = 0.300; d =  0.450; g = dh; break;
    case taiga_hills:                   s = 0.300; d =  0.450; g = dh; break;
    case mountain_edge:                 s = 0.300; d =  0.800; g = dh; break;
    case jungle:                        s = 0.200; d =  0.100; g = dh; break;
    case jungle_hills:                  s = 0.300; d =  0.450; g = dh; break;
    case jungle_edge:                   s = 0.200; d =  0.100; g = dh; break;
    case deep_ocean:                    s = 0.100; d = -1.800; g = dh; break;
    case stone_shore:                   s = 0.800; d =  0.100; g = 64; break;
    case snowy_beach:                   s = 0.025; d =  0.000; g = 64; break;
    case birch_forest:                  s = 0.200; d =  0.100; g = dh; break;
    case birch_forest_hills:            s = 0.300; d =  0.450; g = dh; break;
    case dark_forest:                   s = 0.200; d =  0.100; g = dh; break;
    case snowy_taiga:                   s = 0.200; d =  0.200; g = dh; break;
    case snowy_taiga_hills:             s = 0.300; d =  0.450; g = dh; break;
    case giant_tree_taiga:              s = 0.200; d =  0.200; g = dh; break;
    case giant_tree_taiga_hills:        s = 0.300; d =  0.450; g = dh; break;
    case wooded_mountains:              s = 0.500; d =  1.000; g = dh; break;
    case savanna:                       s = 0.050; d =  0.125; g = dh; break;
    case savanna_plateau:               s = 0.025; d =  1.500; g = dh; break;
    case badlands:                      s = 0.200; d =  0.100; g =  0; break;
    case wooded_badlands_plateau:       s = 0.025; d =  1.500; g =  0; break;
    case badlands_plateau:              s = 0.025; d =  1.500; g =  0; break;
    case warm_ocean:                    s = 0.100; d = -1.000; g =  0; break;
    case lukewarm_ocean:                s = 0.100; d = -1.000; g = dh; break;
    case cold_ocean:                    s = 0.100; d = -1.000; g = dh; break;
    case deep_warm_ocean:               s = 0.100; d = -1.800; g =  0; break;
    case deep_lukewarm_ocean:           s = 0.100; d = -1.800; g = dh; break;
    case deep_cold_ocean:               s = 0.100; d = -1.800; g = dh; break;
    case deep_frozen_ocean:             s = 0.100; d = -1.800; g = dh; break;
    case sunflower_plains:              s = 0.050; d =  0.125; g = dh; break;
    case desert_lakes:                  s = 0.250; d =  0.225; g =  0; break;
    case gravelly_mountains:            s = 0.500; d =  1.000; g = dh; break;
    case flower_forest:                 s = 0.400; d =  0.100; g = dh; break;
    case taiga_mountains:               s = 0.400; d =  0.300; g = dh; break;
    case swamp_hills:                   s = 0.300; d = -0.100; g = dh; break;
    case ice_spikes:                    s = 0.450; d =  0.425; g =  0; break;
    case modified_jungle:               s = 0.400; d =  0.200; g = dh; break;
    case modified_jungle_edge:          s = 0.400; d =  0.200; g = dh; break;
    case tall_birch_forest:             s = 0.400; d =  0.200; g = dh; break;
    case tall_birch_hills:              s = 0.500; d =  0.550; g = dh; break;
    case dark_forest_hills:             s = 0.400; d =  0.200; g = dh; break;
    case snowy_taiga_mountains:         s = 0.400; d =  0.300; g = dh; break;
    case giant_spruce_taiga:            s = 0.200; d =  0.200; g = dh; break;
    case giant_spruce_taiga_hills:      s = 0.200; d =  0.200; g = dh; break;
    case modified_gravelly_mountains:   s = 0.500; d =  1.000; g = dh; break;
    case shattered_savanna:             s = 1.225; d = 0.3625; g = dh; break;
    case shattered_savanna_plateau:     s = 1.212; d =  1.050; g = dh; break;
    case eroded_badlands:               s = 0.200; d =  0.100; g =  0; break;
    case modified_wooded_badlands_plateau: s = 0.300; d = 0.450; g = 0; break;
    case modified_badlands_plateau:     s = 0.300; d =  0.450; g =  0; break;
    case bamboo_jungle:                 s = 0.200; d =  0.100; g = dh; break;
    case bamboo_jungle_hills:           s = 0.300; d =  0.450; g = dh; break;
    default:
        return 0;
    }
    if (scale) *scale = s;
    if (depth) *depth = d;
    if (grass) *grass = g;
    return 1;
}


Range getVoronoiSrcRange(Range r)
{
    if (r.scale != 1)
    {
        printf("getVoronoiSrcRange() expects input range with scale 1:1\n");
        exit(1);
    }

    Range s; // output has scale 1:4
    int x = r.x - 2;
    int z = r.z - 2;
    s.scale = 4;
    s.x = x >> 2;
    s.z = z >> 2;
    s.sx = ((x + r.sx) >> 2) - s.x + 2;
    s.sz = ((z + r.sz) >> 2) - s.z + 2;
    if (r.sy < 1)
    {
        s.y = s.sy = 0;
    }
    else
    {
        int ty = r.y - 2;
        s.y = ty >> 2;
        s.sy = ((ty + r.sy) >> 2) - s.y + 2;
    }
    return s;
}


