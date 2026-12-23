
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
    for (i = 0; i < 256; i++)
    {
        int j = nextInt(seed, 256 - i) + i;
        uint8_t n = idx[i];
        idx[i] = idx[j];
        idx[j] = n;
    }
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
    for (i = 0; i < 256; i++)
    {
        int j = xNextInt(xr, 256 - i) + i;
        uint8_t n = idx[i];
        idx[i] = idx[j];
        idx[j] = n;
    }
    idx[256] = idx[0];
    double i2 = floor(noise->b);
    double d2 = noise->b - i2;
    noise->h2 = (int) i2;
    noise->d2 = d2;
    noise->t2 = d2*d2*d2 * (d2 * (d2*6.0-15.0) + 10.0);
}

/* SSA (23/12): samplePerlin on AVX2 (libcubiomes needs it already), else the gradients by table: the same
 * operations in the same order as the original, so the same values to the last bit; 2 to 3 times faster. */
#if defined(__GNUC__) && defined(__x86_64__) && !defined(SP_NOAVX)
#define SP_AVX2 1
#include <immintrin.h>
#if defined(_WIN64) && defined(__GNUC__) && !defined(__clang__)
/* GCC for 64-bit Windows may save an AVX register on the 16-aligned stack with an aligned move (GCC bug
 * 54412): the assembler is told to use the unaligned form (the same speed) */
__asm__(".macro vmovapd args:vararg\n\tvmovupd \\args\n.endm\n"
        ".macro vmovaps args:vararg\n\tvmovups \\args\n.endm\n"
        ".macro vmovdqa args:vararg\n\tvmovdqu \\args\n.endm\n");
#endif
#endif
static const double g_gx[16] = { 1,-1, 1,-1, 1,-1, 1,-1, 0, 0, 0, 0, 1, 0,-1, 0 };
static const double g_gy[16] = { 1, 1,-1,-1, 0, 0, 0, 0, 1,-1, 1,-1, 1,-1, 1,-1 };
static const double g_gz[16] = { 0, 0, 0, 0, 1, 1,-1,-1, 1, 1,-1,-1, 0, 1, 0,-1 };
static inline double GT(uint8_t g, double a, double b, double c)
{
    g &= 15;
    return g_gx[g] * a + g_gy[g] * b + g_gz[g] * c;
}

#ifdef SP_AVX2
__attribute__((target("avx2")))
#endif
double samplePerlin(const PerlinNoise *noise, double d1, double d2, double d3,
        double yamp, double ymax)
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
        double yclamp = ymax >= 0.0 && ymax < d2 ? ymax : d2;
        /* (24/10) ImprovedNoise.noise: Mth.floor(d7 / yScale + (double)1.0E-7F) — the
         * epsilon was missing: a corner of the base 3D noise now and then fell on the
         * other side of a floor -> density off by ~0.002, Exact Y off by 1 block */
        d2 -= floor(yclamp / yamp + 1.0000000116860974e-07) * yamp;
    }

    const uint8_t *idx = noise->d;

#ifdef SP_AVX2
    // SSA (23/12): the 8 corners by 4 (AVX2), the same operations in the same order
    const uint8_t a1 = idx[h1] + h2, b1 = idx[h1+1] + h2;
    const uint8_t a2 = idx[a1] + h3, a3 = idx[a1+1] + h3, b2 = idx[b1] + h3, b3 = idx[b1+1] + h3;
    const int g0 = idx[a2] & 15, g1 = idx[b2] & 15, g2 = idx[a3] & 15, g3 = idx[b3] & 15;
    const int g4 = idx[a2+1] & 15, g5 = idx[b2+1] & 15, g6 = idx[a3+1] & 15, g7 = idx[b3+1] & 15;
#define G4(t, a, b, c, d) _mm256_insertf128_pd(_mm256_castpd128_pd256(_mm_loadh_pd(_mm_load_sd(t + a), t + b)), _mm_loadh_pd(_mm_load_sd(t + c), t + d), 1)
    // order: x, x-1 at y; x, x-1 at y-1
    const __m256d X = _mm256_add_pd(_mm256_set1_pd(d1), _mm256_setr_pd(0, -1, 0, -1));
    const __m256d Y = _mm256_add_pd(_mm256_set1_pd(d2), _mm256_setr_pd(0, 0, -1, -1));
    __m256d lo = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(G4(g_gx, g0, g1, g2, g3), X), _mm256_mul_pd(G4(g_gy, g0, g1, g2, g3), Y)),
                               _mm256_mul_pd(G4(g_gz, g0, g1, g2, g3), _mm256_set1_pd(d3)));
    __m256d hi = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(G4(g_gx, g4, g5, g6, g7), X), _mm256_mul_pd(G4(g_gy, g4, g5, g6, g7), Y)),
                               _mm256_mul_pd(G4(g_gz, g4, g5, g6, g7), _mm256_set1_pd(d3 - 1)));
    // along x: (l1, l5 | l3, l7) + t1 * ((l2, l6 | l4, l8) - …)
    const __m256d a = _mm256_unpacklo_pd(lo, hi), b = _mm256_unpackhi_pd(lo, hi);
    const __m256d l = _mm256_add_pd(a, _mm256_mul_pd(_mm256_set1_pd(t1), _mm256_sub_pd(b, a)));
    // along y, then z
    const __m128d p = _mm256_castpd256_pd128(l), q = _mm256_extractf128_pd(l, 1);
    const __m128d r = _mm_add_pd(p, _mm_mul_pd(_mm_set1_pd(t2), _mm_sub_pd(q, p)));
    const double r0 = _mm_cvtsd_f64(r), r1 = _mm_cvtsd_f64(_mm_unpackhi_pd(r, r));
    return r0 + t3 * (r1 - r0);
#else
    // SSA (23/12): the gradients by table (no jump on the hash), as libcubiomes
    const uint8_t a1 = idx[h1] + h2, b1 = idx[h1+1] + h2;
    const uint8_t a2 = idx[a1] + h3, a3 = idx[a1+1] + h3, b2 = idx[b1] + h3, b3 = idx[b1+1] + h3;
    double l1 = GT(idx[a2],   d1,   d2,   d3);
    double l2 = GT(idx[b2],   d1-1, d2,   d3);
    double l3 = GT(idx[a3],   d1,   d2-1, d3);
    double l4 = GT(idx[b3],   d1-1, d2-1, d3);
    double l5 = GT(idx[a2+1], d1,   d2,   d3-1);
    double l6 = GT(idx[b2+1], d1-1, d2,   d3-1);
    double l7 = GT(idx[a3+1], d1,   d2-1, d3-1);
    double l8 = GT(idx[b3+1], d1-1, d2-1, d3-1);

    l1 = lerp(t1, l1, l2);
    l3 = lerp(t1, l3, l4);
    l5 = lerp(t1, l5, l6);
    l7 = lerp(t1, l7, l8);

    l1 = lerp(t2, l1, l3);
    l5 = lerp(t2, l5, l7);

    return lerp(t3, l1, l5);
#endif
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

void xOctaveLegacyInit(OctaveNoise *noise, Xoroshiro *xr, PerlinNoise *octaves, int omin, int len)
{
    int i;
    int end = omin+len-1;
    double persist = 1.0 / ((1LL << len) - 1.0);
    double lacuna = pow(2.0, end);

    if (len < 1 || end > 0)
    {
        printf("xOctaveLegacyInit(): unsupported octave range\n");
        return;
    }

    if (end == 0)
    {
        xPerlinInit(&octaves[0], xr);
        octaves[0].amplitude = persist;
        octaves[0].lacunarity = lacuna;
        persist *= 2.0;
        lacuna *= 0.5;
        i = 1;
    }
    else
    {
        xSkipN(xr, -end*262);
        i = 0;
    }

    for (; i < len; i++)
    {
        xPerlinInit(&octaves[i], xr);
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
        {0xc613bf766619f992, 0x954753f86691b86a}, // md5 "octave_-16"
        {0x7eee475a921c6cf5, 0xf2bd39426f8da413}, // md5 "octave_-15"
        {0xfc0027cef9683114, 0xb758d3954dcbfdd3}, // md5 "octave_-14"
        {0xd1fc8a05be565eca, 0xdc2a3915cbdda25b}, // md5 "octave_-13"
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
    static const double lacuna_ini[] = { // -omin = 3..16
        1, .5, .25, 1./8, 1./16, 1./32, 1./64, 1./128, 1./256, 1./512, 1./1024,
        1./2048, 1./4096, 1./8192, 1./16384, 1./32768, 1./65536
    };
    static const double persist_ini[] = { // len = 4..16
        0, 1, 2./3, 4./7, 8./15, 16./31, 32./63, 64./127, 128./255, 256./511, 512./1023,
        1024./2047, 2048./4095, 4096./8191, 8192./16383, 16384./32767, 32768./65535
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
        pxr.lo = xlo ^ md5_octave_n[16 + omin + i][0];
        pxr.hi = xhi ^ md5_octave_n[16 + omin + i][1];
        xPerlinInit(&octaves[n], &pxr);
        octaves[n].amplitude = amplitudes[i] * persist;
        octaves[n].lacunarity = lacuna;
        n++;
    }

    noise->octaves = octaves;
    noise->octcnt = n;
    return n;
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
    n += xOctaveInit(&noise->octA, xr, octaves+n, amplitudes, omin, len, na);
    n += xOctaveInit(&noise->octB, xr, octaves+n, amplitudes, omin, len, nb);

    // trim amplitudes of zero
    for (i = len-1; i >= 0 && amplitudes[i] == 0.0; i--)
        len--;
    for (i = 0; amplitudes[i] == 0.0; i++)
        len--;
    static const double amp_ini[] = { // (5 ./ 3) * len / (len + 1), len = 2..16
        0, 5./6, 10./9, 15./12, 20./15, 25./18, 30./21, 35./24, 40./27, 45./30,
        50./33, 55./36, 60./39, 65./42, 70./45, 75./48, 80./51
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

