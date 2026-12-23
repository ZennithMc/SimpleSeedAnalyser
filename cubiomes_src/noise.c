
#include "noise.h"

#include <math.h>
#include <stdio.h>

// grad()
#if 0
static double indexedLerp(int idx, double d1, double d2, double d3)
{
    const double cEdgeX[] = { 1.0,-1.0, 1.0,-1.0, 1.0,-1.0, 1.0,-1.0,
                              0.0, 0.0, 0.0, 0.0, 1.0, 0.0,-1.0, 0.0 };
    const double cEdgeY[] = { 1.0, 1.0,-1.0,-1.0, 0.0, 0.0, 0.0, 0.0,
                              1.0,-1.0, 1.0,-1.0, 1.0,-1.0, 1.0,-1.0 };
    const double cEdgeZ[] = { 0.0, 0.0, 0.0, 0.0, 1.0, 1.0,-1.0,-1.0,
                              1.0, 1.0,-1.0,-1.0, 0.0, 1.0, 0.0,-1.0 };

    idx &= 0xf;
    return cEdgeX[idx] * d1 + cEdgeY[idx] * d2 + cEdgeZ[idx] * d3;
}
#else
ATTR(hot, const)
static inline double indexedLerp(uint8_t idx, double a, double b, double c)
{
   switch (idx & 0xf)
   {
   case 0:  return  a + b;
   case 1:  return -a + b;
   case 2:  return  a - b;
   case 3:  return -a - b;
   case 4:  return  a + c;
   case 5:  return -a + c;
   case 6:  return  a - c;
   case 7:  return -a - c;
   case 8:  return  b + c;
   case 9:  return -b + c;
   case 10: return  b - c;
   case 11: return -b - c;
   case 12: return  a + b;
   case 13: return -b + c;
   case 14: return -a + b;
   case 15: return -b - c;
   }
   UNREACHABLE();
   return 0;
}
#endif

/* SSA (p93): same gradient by table lookup. The switch above is an indirect
 * jump on the permutation value: perfect when neighbouring samples fall in
 * the same lattice cell (grid scans, gradient descents), ~100 ns per Perlin
 * sample when the samples are scattered (Monte Carlo), because every jump is
 * mispredicted. The table form costs ~23 ns either way and gives the same
 * value (components are +-1 or 0: g.(a,b,c) is exactly the switch's sum, a
 * zero component only adding +-0.0) -- checked bit-identical on 30 M samples. */
static const double g_grad_x[16] = { 1,-1, 1,-1, 1,-1, 1,-1, 0, 0, 0, 0, 1, 0,-1, 0 };
static const double g_grad_y[16] = { 1, 1,-1,-1, 0, 0, 0, 0, 1,-1, 1,-1, 1,-1, 1,-1 };
static const double g_grad_z[16] = { 0, 0, 0, 0, 1, 1,-1,-1, 1, 1,-1,-1, 0, 1, 0,-1 };
static inline double indexedLerpT(uint8_t idx, double a, double b, double c)
{
    idx &= 0xf;
    return g_grad_x[idx] * a + g_grad_y[idx] * b + g_grad_z[idx] * c;
}

#ifdef __AVX2__
#include <immintrin.h>
#if defined(_WIN64) && defined(__GNUC__) && !defined(__clang__)
/* (see climbatch.inc.c: GCC bug 54412) */
__asm__(".macro vmovapd args:vararg\n\tvmovupd \\args\n.endm\n"
        ".macro vmovaps args:vararg\n\tvmovups \\args\n.endm\n"
        ".macro vmovdqa args:vararg\n\tvmovdqu \\args\n.endm\n");
#endif
/* SSA (23/12): the 8 corners of samplePerlin by 4 (AVX2): the same operations in the same order, so the same value to
 * the last bit; no jump on the hash (samplePerlin's switch), half the work of the table (samplePerlinScattered). */
static inline __attribute__((always_inline)) double corners8(const uint8_t *idx, uint8_t h1, uint8_t h2, uint8_t h3,
    double d1, double d2, double d3, double t1, double t2, double t3)
{
    const uint8_t a1 = idx[h1] + h2, b1 = idx[h1+1] + h2;
    const uint8_t a2 = idx[a1] + h3, a3 = idx[a1+1] + h3, b2 = idx[b1] + h3, b3 = idx[b1+1] + h3;
    const int g0 = idx[a2] & 15, g1 = idx[b2] & 15, g2 = idx[a3] & 15, g3 = idx[b3] & 15;
    const int g4 = idx[a2+1] & 15, g5 = idx[b2+1] & 15, g6 = idx[a3+1] & 15, g7 = idx[b3+1] & 15;
#define G4(t, a, b, c, d) _mm256_insertf128_pd(_mm256_castpd128_pd256(_mm_loadh_pd(_mm_load_sd(t + a), t + b)), _mm_loadh_pd(_mm_load_sd(t + c), t + d), 1)
    const __m256d X = _mm256_add_pd(_mm256_set1_pd(d1), _mm256_setr_pd(0, -1, 0, -1));
    const __m256d Y = _mm256_add_pd(_mm256_set1_pd(d2), _mm256_setr_pd(0, 0, -1, -1));
    const __m256d lo = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(G4(g_grad_x, g0, g1, g2, g3), X), _mm256_mul_pd(G4(g_grad_y, g0, g1, g2, g3), Y)),
                                     _mm256_mul_pd(G4(g_grad_z, g0, g1, g2, g3), _mm256_set1_pd(d3)));
    const __m256d hi = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(G4(g_grad_x, g4, g5, g6, g7), X), _mm256_mul_pd(G4(g_grad_y, g4, g5, g6, g7), Y)),
                                     _mm256_mul_pd(G4(g_grad_z, g4, g5, g6, g7), _mm256_set1_pd(d3 - 1)));
#undef G4
    // along x: (l1, l5 | l3, l7) + t1 * ((l2, l6 | l4, l8) - ...), then y, then z
    const __m256d a = _mm256_unpacklo_pd(lo, hi), b = _mm256_unpackhi_pd(lo, hi);
    const __m256d l = _mm256_add_pd(a, _mm256_mul_pd(_mm256_set1_pd(t1), _mm256_sub_pd(b, a)));
    const __m128d p = _mm256_castpd256_pd128(l), q = _mm256_extractf128_pd(l, 1);
    const __m128d r = _mm_add_pd(p, _mm_mul_pd(_mm_set1_pd(t2), _mm_sub_pd(q, p)));
    const double r0 = _mm_cvtsd_f64(r), r1 = _mm_cvtsd_f64(_mm_unpackhi_pd(r, r));
    return r0 + t3 * (r1 - r0);
}
#endif

void perlinInit(PerlinNoise *noise, uint64_t *seed)
{
    int i = 0;
    //memset(noise, 0, sizeof(*noise));
    noise->a = nextDouble(seed) * 256.0;
    noise->b = nextDouble(seed) * 256.0;
    noise->c = nextDouble(seed) * 256.0;
    noise->amplitude = 1.0;
    noise->lacunarity = 1.0;

    uint8_t *idx = noise->d;
    for (i = 0; i < 256; i++)
    {
        idx[i] = i;
    }
    uint64_t s = *seed;     // SSA (clim): a local state (the byte stores may alias it)
    for (i = 0; i < 256; i++)
    {
        int j = nextInt(&s, 256 - i) + i;
        uint8_t n = idx[i];
        idx[i] = idx[j];
        idx[j] = n;
    }
    *seed = s;
    idx[256] = idx[0];
    double i2 = floor(noise->b);
    double d2 = noise->b - i2;
    noise->h2 = (int) i2;
    noise->d2 = d2;
    noise->t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);
}

void xPerlinInit(PerlinNoise *noise, Xoroshiro *xr)
{
    int i = 0;
    //memset(noise, 0, sizeof(*noise));
    noise->a = xNextDouble(xr) * 256.0;
    noise->b = xNextDouble(xr) * 256.0;
    noise->c = xNextDouble(xr) * 256.0;
    noise->amplitude = 1.0;
    noise->lacunarity = 1.0;

    uint8_t *idx = noise->d;
    for (i = 0; i < 256; i++)
    {
        idx[i] = i;
    }
    Xoroshiro r = *xr;      // SSA (clim): a local state (see xPerlinInitPair)
    for (i = 0; i < 256; i++)
    {
        int j = xNextInt(&r, 256 - i) + i;
        uint8_t n = idx[i];
        idx[i] = idx[j];
        idx[j] = n;
    }
    *xr = r;
    idx[256] = idx[0];
    double i2 = floor(noise->b);
    double d2 = noise->b - i2;
    noise->h2 = (int) i2;
    noise->d2 = d2;
    noise->t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);
}

/* SSA (clim): two xPerlinInit() at once, interleaved — the two shuffles are
 * independent chains, so they overlap in the CPU (~1.4× faster than one after
 * the other). Same draws, same results as xPerlinInit(a, xa); xPerlinInit(b, xb). */
void xPerlinInitPair(PerlinNoise *na_, Xoroshiro *xa, PerlinNoise *nb_, Xoroshiro *xb)
{
    na_->a = xNextDouble(xa) * 256.0;
    na_->b = xNextDouble(xa) * 256.0;
    na_->c = xNextDouble(xa) * 256.0;
    nb_->a = xNextDouble(xb) * 256.0;
    nb_->b = xNextDouble(xb) * 256.0;
    nb_->c = xNextDouble(xb) * 256.0;
    na_->amplitude = nb_->amplitude = 1.0;
    na_->lacunarity = nb_->lacunarity = 1.0;
    uint8_t *ia = na_->d, *ib = nb_->d;
    int i;
    for (i = 0; i < 256; i++)
    {
        ia[i] = i;
        ib[i] = i;
    }
    // the RNG states in locals: through the pointers, every byte store of the
    // shuffle (uint8_t may alias them) forced a reload of the states
    Xoroshiro ra = *xa, rb = *xb;
    for (i = 0; i < 256; i++)
    {
        int ja = xNextInt(&ra, 256 - i) + i;
        int jb = xNextInt(&rb, 256 - i) + i;
        uint8_t t = ia[i]; ia[i] = ia[ja]; ia[ja] = t;
        t = ib[i]; ib[i] = ib[jb]; ib[jb] = t;
    }
    *xa = ra; *xb = rb;
    ia[256] = ia[0];
    ib[256] = ib[0];
    PerlinNoise *nn[2] = { na_, nb_ };
    for (i = 0; i < 2; i++)
    {
        double i2 = floor(nn[i]->b);
        double d2 = nn[i]->b - i2;
        nn[i]->h2 = (int) i2;
        nn[i]->d2 = d2;
        nn[i]->t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);
    }
}

double samplePerlin(const PerlinNoise *noise, double d1, double d2, double d3,
        double yamp, double ymin)
{
    uint8_t h1, h2, h3;
    double t1, t2, t3;

    if (d2 == 0.0)
    {
        d2 = noise->d2;
        h2 = noise->h2;
        t2 = noise->t2;
    }
    else
    {
        d2 += noise->b;
        double i2 = floor(d2);
        d2 -= i2;
        h2 = (int) i2;
        t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);
    }

    d1 += noise->a;
    d3 += noise->c;

    double i1 = floor(d1);
    double i3 = floor(d3);
    d1 -= i1;
    d3 -= i3;

    h1 = (int) i1;
    h3 = (int) i3;

    t1 = d1*d1*d1 * (d1 * (d1*6.0-15.0) + 10.0);
    t3 = d3*d3*d3 * (d3 * (d3*6.0-15.0) + 10.0);

    if (yamp)
    {
        double yclamp = ymin < d2 ? ymin : d2;
        d2 -= floor(yclamp / yamp) * yamp;
    }

    const uint8_t *idx = noise->d;

#ifdef __AVX2__
    return corners8(idx, h1, h2, h3, d1, d2, d3, t1, t2, t3);   // (23/12) the same values
#endif
#if 1
    // try to promote optimizations that can utilize the {xh, xl} registers
    typedef struct vec2 { uint8_t a, b; } vec2;

    vec2 v1 = { idx[h1], idx[h1+1] };
    v1.a += h2;
    v1.b += h2;

    vec2 v2 = { idx[v1.a], idx[v1.a+1] };
    vec2 v3 = { idx[v1.b], idx[v1.b+1] };
    v2.a += h3;
    v2.b += h3;
    v3.a += h3;
    v3.b += h3;

    vec2 v4 = { idx[v2.a], idx[v2.a+1] };
    vec2 v5 = { idx[v2.b], idx[v2.b+1] };
    vec2 v6 = { idx[v3.a], idx[v3.a+1] };
    vec2 v7 = { idx[v3.b], idx[v3.b+1] };

    double l1 = indexedLerp(v4.a, d1,   d2,   d3);
    double l5 = indexedLerp(v4.b, d1,   d2,   d3-1);
    double l2 = indexedLerp(v6.a, d1-1, d2,   d3);
    double l6 = indexedLerp(v6.b, d1-1, d2,   d3-1);
    double l3 = indexedLerp(v5.a, d1,   d2-1, d3);
    double l7 = indexedLerp(v5.b, d1,   d2-1, d3-1);
    double l4 = indexedLerp(v7.a, d1-1, d2-1, d3);
    double l8 = indexedLerp(v7.b, d1-1, d2-1, d3-1);
#else
    uint8_t a1 = idx[h1]   + h2;
    uint8_t b1 = idx[h1+1] + h2;

    uint8_t a2 = idx[a1]   + h3;
    uint8_t b2 = idx[b1]   + h3;
    uint8_t a3 = idx[a1+1] + h3;
    uint8_t b3 = idx[b1+1] + h3;

    double l1 = indexedLerp(idx[a2],   d1,   d2,   d3);
    double l2 = indexedLerp(idx[b2],   d1-1, d2,   d3);
    double l3 = indexedLerp(idx[a3],   d1,   d2-1, d3);
    double l4 = indexedLerp(idx[b3],   d1-1, d2-1, d3);
    double l5 = indexedLerp(idx[a2+1], d1,   d2,   d3-1);
    double l6 = indexedLerp(idx[b2+1], d1-1, d2,   d3-1);
    double l7 = indexedLerp(idx[a3+1], d1,   d2-1, d3-1);
    double l8 = indexedLerp(idx[b3+1], d1-1, d2-1, d3-1);
#endif

    l1 = lerp(t1, l1, l2);
    l3 = lerp(t1, l3, l4);
    l5 = lerp(t1, l5, l6);
    l7 = lerp(t1, l7, l8);

    l1 = lerp(t2, l1, l3);
    l5 = lerp(t2, l5, l7);

    return lerp(t3, l1, l5);
}

/* copy of samplePerlin() with the table gradient (scattered samples) */
double samplePerlinScattered(const PerlinNoise *noise, double d1, double d2, double d3)
{
    const double yamp = 0, ymin = 0;
    uint8_t h1, h2, h3;
    double t1, t2, t3;

    if (d2 == 0.0)
    {
        d2 = noise->d2;
        h2 = noise->h2;
        t2 = noise->t2;
    }
    else
    {
        d2 += noise->b;
        double i2 = floor(d2);
        d2 -= i2;
        h2 = (int) i2;
        t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);
    }

    d1 += noise->a;
    d3 += noise->c;

    double i1 = floor(d1);
    double i3 = floor(d3);
    d1 -= i1;
    d3 -= i3;

    h1 = (int) i1;
    h3 = (int) i3;

    t1 = d1*d1*d1 * (d1 * (d1*6.0-15.0) + 10.0);
    t3 = d3*d3*d3 * (d3 * (d3*6.0-15.0) + 10.0);

    if (yamp)
    {
        double yclamp = ymin < d2 ? ymin : d2;
        d2 -= floor(yclamp / yamp) * yamp;
    }

    const uint8_t *idx = noise->d;

#ifdef __AVX2__
    return corners8(idx, h1, h2, h3, d1, d2, d3, t1, t2, t3);   // (23/12) the same values
#endif
#if 1
    // try to promote optimizations that can utilize the {xh, xl} registers
    typedef struct vec2 { uint8_t a, b; } vec2;

    vec2 v1 = { idx[h1], idx[h1+1] };
    v1.a += h2;
    v1.b += h2;

    vec2 v2 = { idx[v1.a], idx[v1.a+1] };
    vec2 v3 = { idx[v1.b], idx[v1.b+1] };
    v2.a += h3;
    v2.b += h3;
    v3.a += h3;
    v3.b += h3;

    vec2 v4 = { idx[v2.a], idx[v2.a+1] };
    vec2 v5 = { idx[v2.b], idx[v2.b+1] };
    vec2 v6 = { idx[v3.a], idx[v3.a+1] };
    vec2 v7 = { idx[v3.b], idx[v3.b+1] };

    double l1 = indexedLerpT(v4.a, d1,   d2,   d3);
    double l5 = indexedLerpT(v4.b, d1,   d2,   d3-1);
    double l2 = indexedLerpT(v6.a, d1-1, d2,   d3);
    double l6 = indexedLerpT(v6.b, d1-1, d2,   d3-1);
    double l3 = indexedLerpT(v5.a, d1,   d2-1, d3);
    double l7 = indexedLerpT(v5.b, d1,   d2-1, d3-1);
    double l4 = indexedLerpT(v7.a, d1-1, d2-1, d3);
    double l8 = indexedLerpT(v7.b, d1-1, d2-1, d3-1);
#else
    uint8_t a1 = idx[h1]   + h2;
    uint8_t b1 = idx[h1+1] + h2;

    uint8_t a2 = idx[a1]   + h3;
    uint8_t b2 = idx[b1]   + h3;
    uint8_t a3 = idx[a1+1] + h3;
    uint8_t b3 = idx[b1+1] + h3;

    double l1 = indexedLerpT(idx[a2],   d1,   d2,   d3);
    double l2 = indexedLerpT(idx[b2],   d1-1, d2,   d3);
    double l3 = indexedLerpT(idx[a3],   d1,   d2-1, d3);
    double l4 = indexedLerpT(idx[b3],   d1-1, d2-1, d3);
    double l5 = indexedLerpT(idx[a2+1], d1,   d2,   d3-1);
    double l6 = indexedLerpT(idx[b2+1], d1-1, d2,   d3-1);
    double l7 = indexedLerpT(idx[a3+1], d1,   d2-1, d3-1);
    double l8 = indexedLerpT(idx[b3+1], d1-1, d2-1, d3-1);
#endif

    l1 = lerp(t1, l1, l2);
    l3 = lerp(t1, l3, l4);
    l5 = lerp(t1, l5, l6);
    l7 = lerp(t1, l7, l8);

    l1 = lerp(t2, l1, l3);
    l5 = lerp(t2, l5, l7);

    return lerp(t3, l1, l5);
}

static
void samplePerlinBeta17Terrain(const PerlinNoise *noise, double *v,
        double d1, double d3, double yLacAmp)
{
    int genFlag = -1;
    double l1 = 0;
    double l3 = 0;
    double l5 = 0;
    double l7 = 0;

    d1 += noise->a;
    d3 += noise->c;
    const uint8_t *idx = noise->d;
    int i1 = (int) floor(d1);
    int i3 = (int) floor(d3);
    d1 -= i1;
    d3 -= i3;
    double t1 = d1*d1*d1 * (d1 * (d1*6.0-15.0) + 10.0);
    double t3 = d3*d3*d3 * (d3 * (d3*6.0-15.0) + 10.0);

    i1 &= 0xff;
    i3 &= 0xff;

    double d2;
    int i2, yi, yic = 0, gfCopy = 0;
    for (yi = 0; yi <= 7; yi++)
    {
        d2 = yi*noise->lacunarity*yLacAmp+noise->b;
        i2 = ((int) floor(d2)) & 0xff;
        if (yi == 0 || i2 != genFlag)
        {
            yic = yi;
            gfCopy = genFlag;
            genFlag = i2;
        }
    }
    genFlag = gfCopy;

    double t2;
    for (yi = yic; yi <= 8; yi++)
    {
        d2 = yi*noise->lacunarity*yLacAmp+noise->b;
        i2 = (int) floor(d2);
        d2 -= i2;
        t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);

        i2 &= 0xff;

        if (yi == 0 || i2 != genFlag)
        {
            genFlag = i2;
            int a1 = idx[i1]   + i2;
            int b1 = idx[i1+1] + i2;

            int a2 = idx[a1]   + i3;
            int a3 = idx[a1+1] + i3;
            int b2 = idx[b1]   + i3;
            int b3 = idx[b1+1] + i3;

            double m1 = indexedLerp(idx[a2],   d1,   d2,   d3);
            double l2 = indexedLerp(idx[b2],   d1-1, d2,   d3);
            double m3 = indexedLerp(idx[a3],   d1,   d2-1, d3);
            double l4 = indexedLerp(idx[b3],   d1-1, d2-1, d3);
            double m5 = indexedLerp(idx[a2+1], d1,   d2,   d3-1);
            double l6 = indexedLerp(idx[b2+1], d1-1, d2,   d3-1);
            double m7 = indexedLerp(idx[a3+1], d1,   d2-1, d3-1);
            double l8 = indexedLerp(idx[b3+1], d1-1, d2-1, d3-1);

            l1 = lerp(t1, m1, l2);
            l3 = lerp(t1, m3, l4);
            l5 = lerp(t1, m5, l6);
            l7 = lerp(t1, m7, l8);
        }

        if (yi >= 7)
        {
            double n1 = lerp(t2, l1, l3);
            double n5 = lerp(t2, l5, l7);

            v[yi-7] += lerp(t3, n1, n5) * noise->amplitude;
        }
    }
}

static double simplexGrad(int idx, double x, double y, double z, double d)
{
    double con = d - x*x - y*y - z*z;
    if (con < 0)
        return 0;
    con *= con;
    return con * con * indexedLerp(idx, x, y, z);
}

double sampleSimplex2D(const PerlinNoise *noise, double x, double y)
{
    const double SKEW = 0.5 * (sqrt(3) - 1.0);
    const double UNSKEW = (3.0 - sqrt(3)) / 6.0;

    double hf = (x + y) * SKEW;
    int hx = (int)floor(x + hf);
    int hz = (int)floor(y + hf);
    double mhxz = (hx + hz) * UNSKEW;
    double x0 = x - (hx - mhxz);
    double y0 = y - (hz - mhxz);
    int offx = (x0 > y0);
    int offz = !offx;
    double x1 = x0 - offx + UNSKEW;
    double y1 = y0 - offz + UNSKEW;
    double x2 = x0 - 1.0 + 2.0 * UNSKEW;
    double y2 = y0 - 1.0 + 2.0 * UNSKEW;
    int gi0 = noise->d[0xff & (hz)];
    int gi1 = noise->d[0xff & (hz + offz)];
    int gi2 = noise->d[0xff & (hz + 1)];
    gi0 = noise->d[0xff & (gi0 + hx)];
    gi1 = noise->d[0xff & (gi1 + hx + offx)];
    gi2 = noise->d[0xff & (gi2 + hx + 1)];
    double t = 0;
    t += simplexGrad(gi0 % 12, x0, y0, 0.0, 0.5);
    t += simplexGrad(gi1 % 12, x1, y1, 0.0, 0.5);
    t += simplexGrad(gi2 % 12, x2, y2, 0.0, 0.5);
    return 70.0 * t;
}

void octaveInit(OctaveNoise *noise, uint64_t *seed, PerlinNoise *octaves,
        int omin, int len)
{
    int i;
    int end = omin+len-1;
    double persist = 1.0 / ((1LL << len) - 1.0);
    double lacuna = pow(2.0, end);

    if (len < 1 || end > 0)
    {
        printf("octavePerlinInit(): unsupported octave range\n");
        return;
    }

    if (end == 0)
    {
        perlinInit(&octaves[0], seed);
        octaves[0].amplitude = persist;
        octaves[0].lacunarity = lacuna;
        persist *= 2.0;
        lacuna *= 0.5;
        i = 1;
    }
    else
    {
        skipNextN(seed, -end*262);
        i = 0;
    }

    for (; i < len; i++)
    {
        perlinInit(&octaves[i], seed);
        octaves[i].amplitude = persist;
        octaves[i].lacunarity = lacuna;
        persist *= 2.0;
        lacuna *= 0.5;
    }

    noise->octaves = octaves;
    noise->octcnt = len;
}

void octaveInitBeta(OctaveNoise *noise, uint64_t *seed, PerlinNoise *octaves,
    int octcnt, double lac, double lacMul, double persist, double persistMul)
{
    int i;
    for (i = 0; i < octcnt; i++)
    {
        perlinInit(&octaves[i], seed);
        octaves[i].amplitude = persist;
        octaves[i].lacunarity = lac;
        persist *= persistMul;
        lac *= lacMul;
    }
    noise->octaves = octaves;
    noise->octcnt = octcnt;
}

int xOctaveInit(OctaveNoise *noise, Xoroshiro *xr, PerlinNoise *octaves,
        const double *amplitudes, int omin, int len, int nmax)
{
    static const uint64_t md5_octave_n[][2] = {
        {0xb198de63a8012672, 0x7b84cad43ef7b5a8}, // md5 "octave_-12"
        {0x0fd787bfbc403ec3, 0x74a4a31ca21b48b8}, // md5 "octave_-11"
        {0x36d326eed40efeb2, 0x5be9ce18223c636a}, // md5 "octave_-10"
        {0x082fe255f8be6631, 0x4e96119e22dedc81}, // md5 "octave_-9"
        {0x0ef68ec68504005e, 0x48b6bf93a2789640}, // md5 "octave_-8"
        {0xf11268128982754f, 0x257a1d670430b0aa}, // md5 "octave_-7"
        {0xe51c98ce7d1de664, 0x5f9478a733040c45}, // md5 "octave_-6"
        {0x6d7b49e7e429850a, 0x2e3063c622a24777}, // md5 "octave_-5"
        {0xbd90d5377ba1b762, 0xc07317d419a7548d}, // md5 "octave_-4"
        {0x53d39c6752dac858, 0xbcd1c5a80ab65b3e}, // md5 "octave_-3"
        {0xb4a24d7a84e7677b, 0x023ff9668e89b5c4}, // md5 "octave_-2"
        {0xdffa22b534c5f608, 0xb9b67517d3665ca9}, // md5 "octave_-1"
        {0xd50708086cef4d7c, 0x6e1651ecc7f43309}, // md5 "octave_0"
    };
    static const double lacuna_ini[] = { // -omin = 3..12
        1, .5, .25, 1./8, 1./16, 1./32, 1./64, 1./128, 1./256, 1./512, 1./1024,
        1./2048, 1./4096,
    };
    static const double persist_ini[] = { // len = 4..9
        0, 1, 2./3, 4./7, 8./15, 16./31, 32./63, 64./127, 128./255, 256./511,
    };
#if DEBUG
    if (-omin < 0 || -omin >= (int) (sizeof(lacuna_ini)/sizeof(double)) ||
        len < 0 || len >= (int) (sizeof(persist_ini)/sizeof(double)))
    {
        printf("Fatal: octave initialization out of range\n");
        exit(1);
    }
#endif
    double lacuna = lacuna_ini[-omin];
    double persist = persist_ini[len];
    uint64_t xlo = xNextLong(xr);
    uint64_t xhi = xNextLong(xr);
    int i = 0, n = 0;

    for (; i < len && n != nmax; i++, lacuna *= 2.0, persist *= 0.5)
    {
        if (amplitudes[i] == 0)
            continue;
        Xoroshiro pxr;
        pxr.lo = xlo ^ md5_octave_n[12 + omin + i][0];
        pxr.hi = xhi ^ md5_octave_n[12 + omin + i][1];
        xPerlinInit(&octaves[n], &pxr);
        octaves[n].amplitude = amplitudes[i] * persist;
        octaves[n].lacunarity = lacuna;
        n++;
    }

    noise->octaves = octaves;
    noise->octcnt = n;
    return n;
}


/* SSA (p93): initialise only octave number i (index in 'amplitudes', which
 * must be non-zero) of an octave noise, exactly as xOctaveInit() would, given
 * the two longs xOctaveInit draws first (xlo, xhi). Lets several octave
 * counts (nmax) of the same climate noise share their octaves, initialised
 * on demand. persist / lacunarity: xOctaveInit multiplies by 0.5 / 2.0 per
 * step, which is exact, so ldexp gives the same values. */
void xOctaveInitOne(PerlinNoise *octave, uint64_t xlo, uint64_t xhi,
        const double *amplitudes, int omin, int len, int i)
{
    static const uint64_t md5_octave_n[][2] = {
        {0xb198de63a8012672, 0x7b84cad43ef7b5a8}, // md5 "octave_-12"
        {0x0fd787bfbc403ec3, 0x74a4a31ca21b48b8}, // md5 "octave_-11"
        {0x36d326eed40efeb2, 0x5be9ce18223c636a}, // md5 "octave_-10"
        {0x082fe255f8be6631, 0x4e96119e22dedc81}, // md5 "octave_-9"
        {0x0ef68ec68504005e, 0x48b6bf93a2789640}, // md5 "octave_-8"
        {0xf11268128982754f, 0x257a1d670430b0aa}, // md5 "octave_-7"
        {0xe51c98ce7d1de664, 0x5f9478a733040c45}, // md5 "octave_-6"
        {0x6d7b49e7e429850a, 0x2e3063c622a24777}, // md5 "octave_-5"
        {0xbd90d5377ba1b762, 0xc07317d419a7548d}, // md5 "octave_-4"
        {0x53d39c6752dac858, 0xbcd1c5a80ab65b3e}, // md5 "octave_-3"
        {0xb4a24d7a84e7677b, 0x023ff9668e89b5c4}, // md5 "octave_-2"
        {0xdffa22b534c5f608, 0xb9b67517d3665ca9}, // md5 "octave_-1"
        {0xd50708086cef4d7c, 0x6e1651ecc7f43309}, // md5 "octave_0"
    };
    static const double lacuna_ini[] = { // -omin = 3..12
        1, .5, .25, 1./8, 1./16, 1./32, 1./64, 1./128, 1./256, 1./512, 1./1024,
        1./2048, 1./4096,
    };
    static const double persist_ini[] = { // len = 4..9
        0, 1, 2./3, 4./7, 8./15, 16./31, 32./63, 64./127, 128./255, 256./511,
    };
    Xoroshiro pxr;
    pxr.lo = xlo ^ md5_octave_n[12 + omin + i][0];
    pxr.hi = xhi ^ md5_octave_n[12 + omin + i][1];
    xPerlinInit(octave, &pxr);
    octave->amplitude = amplitudes[i] * ldexp(persist_ini[len], -i);
    octave->lacunarity = ldexp(lacuna_ini[-omin], i);
    (void)lacuna_ini;
}

/* SSA (clim): the parts of xOctaveInitOne — the RNG of octave i, and its
 * amplitude / lacunarity — to build octaves two at a time (xPerlinInitPair) */
void xOctaveSeed(Xoroshiro *pxr, uint64_t xlo, uint64_t xhi, int omin, int i)
{
    static const uint64_t md5_octave_n[][2] = {
        {0xb198de63a8012672, 0x7b84cad43ef7b5a8}, {0x0fd787bfbc403ec3, 0x74a4a31ca21b48b8},
        {0x36d326eed40efeb2, 0x5be9ce18223c636a}, {0x082fe255f8be6631, 0x4e96119e22dedc81},
        {0x0ef68ec68504005e, 0x48b6bf93a2789640}, {0xf11268128982754f, 0x257a1d670430b0aa},
        {0xe51c98ce7d1de664, 0x5f9478a733040c45}, {0x6d7b49e7e429850a, 0x2e3063c622a24777},
        {0xbd90d5377ba1b762, 0xc07317d419a7548d}, {0x53d39c6752dac858, 0xbcd1c5a80ab65b3e},
        {0xb4a24d7a84e7677b, 0x023ff9668e89b5c4}, {0xdffa22b534c5f608, 0xb9b67517d3665ca9},
        {0xd50708086cef4d7c, 0x6e1651ecc7f43309},
    };
    pxr->lo = xlo ^ md5_octave_n[12 + omin + i][0];
    pxr->hi = xhi ^ md5_octave_n[12 + omin + i][1];
}

void xOctaveSet(PerlinNoise *octave, const double *amplitudes, int omin, int len, int i)
{
    static const double lacuna_ini[] = {
        1, .5, .25, 1./8, 1./16, 1./32, 1./64, 1./128, 1./256, 1./512, 1./1024,
        1./2048, 1./4096,
    };
    static const double persist_ini[] = {
        0, 1, 2./3, 4./7, 8./15, 16./31, 32./63, 64./127, 128./255, 256./511,
    };
    octave->amplitude = amplitudes[i] * ldexp(persist_ini[len], -i);
    octave->lacunarity = ldexp(lacuna_ini[-omin], i);
}


double sampleOctaveAmp(const OctaveNoise *noise, double x, double y, double z,
        double yamp, double ymin, int ydefault)
{
    double v = 0;
    int i;
    for (i = 0; i < noise->octcnt; i++)
    {
        PerlinNoise *p = noise->octaves + i;
        double lf = p->lacunarity;
        double ax = maintainPrecision(x * lf);
        double ay = ydefault ? -p->b : maintainPrecision(y * lf);
        double az = maintainPrecision(z * lf);
        double pv = samplePerlin(p, ax, ay, az, yamp * lf, ymin * lf);
        v += p->amplitude * pv;
    }
    return v;
}

double sampleOctave(const OctaveNoise *noise, double x, double y, double z)
{
    double v = 0;
    int i;
    for (i = 0; i < noise->octcnt; i++)
    {
        PerlinNoise *p = noise->octaves + i;
        double lf = p->lacunarity;
        double ax = maintainPrecision(x * lf);
        double ay = maintainPrecision(y * lf);
        double az = maintainPrecision(z * lf);
        double pv = samplePerlin(p, ax, ay, az, 0, 0);
        v += p->amplitude * pv;
    }
    return v;
}

double sampleOctaveBeta17Biome(const OctaveNoise *noise, double x, double z)
{
    double v = 0;
    int i;
    for (i = 0; i < noise->octcnt; i++)
    {
        PerlinNoise *p = noise->octaves + i;
        double lf = p->lacunarity;
        double ax = maintainPrecision(x * lf) + p->a;
        double az = maintainPrecision(z * lf) + p->b;
        double pv = sampleSimplex2D(p, ax, az);
        v += p->amplitude * pv;
    }
    return v;
}

void sampleOctaveBeta17Terrain(const OctaveNoise *noise, double *v,
        double x, double z, int yLacFlag, double lacmin)
{
    v[0] = 0.0;
    v[1] = 0.0;
    int i;
    for (i = 0; i < noise->octcnt; i++)
    {
        PerlinNoise *p = noise->octaves + i;
        double lf = p->lacunarity;
        if (lacmin && lf > lacmin)
            continue;
        double ax = maintainPrecision(x * lf);
        double az = maintainPrecision(z * lf);
        samplePerlinBeta17Terrain(p, v, ax, az, yLacFlag ? 0.5 : 1.0);
    }
}


void doublePerlinInit(DoublePerlinNoise *noise, uint64_t *seed,
        PerlinNoise *octavesA, PerlinNoise *octavesB, int omin, int len)
{   // require: len >= 1 && omin+len <= 0
    noise->amplitude = (10.0 / 6.0) * len / (len + 1);
    octaveInit(&noise->octA, seed, octavesA, omin, len);
    octaveInit(&noise->octB, seed, octavesB, omin, len);
}

/**
 * Sets up a DoublePerlinNoise generator (MC 1.18+).
 * @noise:      Object to be initialized
 * @xr:         Xoroshiro random object
 * @octaves:    Octaves buffer, size has to be 2x (# non-zeros in amplitudes)
 * @amplitudes: Octave amplitude, needs at least one non-zero
 * @omin:       First octave
 * @len:        Length of amplitudes array
 * @nmax:       Number of octaves available in buffer (can be <=0 to ignore)
 * @return Number of octaves used (see octaves buffer size).
 */
int xDoublePerlinInit(DoublePerlinNoise *noise, Xoroshiro *xr,
        PerlinNoise *octaves, const double *amplitudes, int omin, int len, int nmax)
{
    int i, n = 0, na = -1, nb = -1;
    if (nmax > 0)
    {
        na = (nmax + 1) >> 1;
        nb = nmax - na;
    }
    /* SSA (clim): xOctaveInit(octA) then xOctaveInit(octB), their octaves of the
     * same rank built two at a time (xPerlinInitPair) — same draws, same noise */
    {
        uint64_t xloA = xNextLong(xr), xhiA = xNextLong(xr);
        uint64_t xloB = xNextLong(xr), xhiB = xNextLong(xr);
        int idx[16], cnt = 0;
        for (i = 0; i < len && i < 16; i++)
            if (amplitudes[i] != 0)
                idx[cnt++] = i;
        int ca = (na >= 0 && na < cnt) ? na : cnt;
        int cb = (nb >= 0 && nb < cnt) ? nb : cnt;
        PerlinNoise *pa = octaves, *pb = octaves + ca;
        int k, m = ca > cb ? ca : cb;
        for (k = 0; k < m; k++)
        {
            if (k < ca && k < cb)
            {
                Xoroshiro ra, rb;
                xOctaveSeed(&ra, xloA, xhiA, omin, idx[k]);
                xOctaveSeed(&rb, xloB, xhiB, omin, idx[k]);
                xPerlinInitPair(&pa[k], &ra, &pb[k], &rb);
                xOctaveSet(&pa[k], amplitudes, omin, len, idx[k]);
                xOctaveSet(&pb[k], amplitudes, omin, len, idx[k]);
            }
            else if (k < ca)
                xOctaveInitOne(&pa[k], xloA, xhiA, amplitudes, omin, len, idx[k]);
            else
                xOctaveInitOne(&pb[k], xloB, xhiB, amplitudes, omin, len, idx[k]);
        }
        noise->octA.octaves = pa; noise->octA.octcnt = ca;
        noise->octB.octaves = pb; noise->octB.octcnt = cb;
        n = ca + cb;
    }

    // trim amplitudes of zero
    for (i = len-1; i >= 0 && amplitudes[i] == 0.0; i--)
        len--;
    for (i = 0; amplitudes[i] == 0.0; i++)
        len--;
    static const double amp_ini[] = { // (5 ./ 3) * len / (len + 1), len = 2..9
        0, 5./6, 10./9, 15./12, 20./15, 25./18, 30./21, 35./24, 40./27, 45./30,
    };
    noise->amplitude = amp_ini[len];
    return n;
}

double sampleDoublePerlin(const DoublePerlinNoise *noise,
        double x, double y, double z)
{
    const double f = 337.0 / 331.0;
    double v = 0;

    v += sampleOctave(&noise->octA, x, y, z);
    v += sampleOctave(&noise->octB, x*f, y*f, z*f);

    return v * noise->amplitude;
}

/* SSA (p93): sampleDoublePerlin() for scattered samples (Monte Carlo): same
 * value, gradient by table (see samplePerlinScattered). */
static double sampleOctaveScattered(const OctaveNoise *noise, double x, double y, double z)
{
    double v = 0;
    int i;
    for (i = 0; i < noise->octcnt; i++)
    {
        PerlinNoise *p = noise->octaves + i;
        double lf = p->lacunarity;
        double ax = maintainPrecision(x * lf);
        double ay = maintainPrecision(y * lf);
        double az = maintainPrecision(z * lf);
        double pv = samplePerlinScattered(p, ax, ay, az);
        v += p->amplitude * pv;
    }
    return v;
}

double sampleDoublePerlinScattered(const DoublePerlinNoise *noise,
        double x, double y, double z)
{
    const double f = 337.0 / 331.0;
    double v = 0;

    v += sampleOctaveScattered(&noise->octA, x, y, z);
    v += sampleOctaveScattered(&noise->octB, x*f, y*f, z*f);

    return v * noise->amplitude;
}

