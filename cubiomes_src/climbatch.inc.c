/* climbatch.inc.c — (23/12) the climate noises at many positions at once (AVX2), included by session_engine.c.
 *
 * cb_range: is climate k in [lo, hi] at each of up to 64 positions? Octave pair by octave pair (largest
 * first), as clim_point_decide, 8 positions at a time in single precision. The answer is only given where
 * it is sure — the partial sum, ± what the other octaves can add, ± CB_TOL for the rounding — so that:
 *   - a position answered « out » is out for the exact sum in double precision too (and « in » is in);
 *   - the others (a value within CB_TOL of a limit: ~1 in 10 000) are left to the exact test.
 * The conditions use it to throw away positions / cells / samples; what is kept goes through the same
 * exact code as before: the same results.
 *
 * Rounding: the lattice coordinates and their fractional part are computed in double precision, then the
 * 8 corners in single precision: the measured error is below 1e-6 per octave (0.01 on the ×10000 scale
 * for a whole climate); CB_TOL is 100 times that. */
#ifndef CLIMBATCH_INC
#define CLIMBATCH_INC
#ifdef __AVX2__
#define CB_ON 1
#include <immintrin.h>
#if defined(_WIN64) && defined(__GNUC__) && !defined(__clang__)
/* GCC for 64-bit Windows keeps the stack 16-aligned but may save an AVX register there with an aligned
 * move (GCC bug 54412): the assembler is told to use the unaligned form (the same speed) */
__asm__(".macro vmovapd args:vararg\n\tvmovupd \\args\n.endm\n"
        ".macro vmovaps args:vararg\n\tvmovups \\args\n.endm\n"
        ".macro vmovdqa args:vararg\n\tvmovdqu \\args\n.endm\n");
#endif

#define CB_N   64                           /* positions of a call */
#define CB_TOL 1.0                          /* on the ×10000 scale */
#define CB_INL static inline __attribute__((always_inline))

CB_INL __m256 cb_pk(const float *t, __m256i h)   /* t[h & 15] */
{
    __m256 lo = _mm256_permutevar8x32_ps(_mm256_loadu_ps(t), h);
    __m256 hi = _mm256_permutevar8x32_ps(_mm256_loadu_ps(t + 8), h);
    return _mm256_blendv_ps(lo, hi, _mm256_castsi256_ps(_mm256_slli_epi32(h, 28)));
}
CB_INL __m256 cb_split(const double *x, __m256d lf, __m256d a, __m256i *cell)   /* x·lf + a: cell and fraction */
{
    __m256d p = _mm256_add_pd(_mm256_mul_pd(_mm256_loadu_pd(x), lf), a);
    __m256d q = _mm256_add_pd(_mm256_mul_pd(_mm256_loadu_pd(x + 4), lf), a);
    __m256d fp = _mm256_floor_pd(p), fq = _mm256_floor_pd(q);
    *cell = _mm256_inserti128_si256(_mm256_castsi128_si256(_mm256_cvttpd_epi32(fp)), _mm256_cvttpd_epi32(fq), 1);
    return _mm256_insertf128_ps(_mm256_castps128_ps256(_mm256_cvtpd_ps(_mm256_sub_pd(p, fp))),
                                _mm256_cvtpd_ps(_mm256_sub_pd(q, fq)), 1);
}
CB_INL __m256 cb_fade(__m256 t)
{
    __m256 u = _mm256_sub_ps(_mm256_mul_ps(t, _mm256_set1_ps(6)), _mm256_set1_ps(15));
    u = _mm256_add_ps(_mm256_mul_ps(t, u), _mm256_set1_ps(10));
    return _mm256_mul_ps(_mm256_mul_ps(_mm256_mul_ps(t, t), t), u);
}
CB_INL __m256 cb_lerp(__m256 t, __m256 a, __m256 b)
{
    return _mm256_add_ps(a, _mm256_mul_ps(t, _mm256_sub_ps(b, a)));
}

/* the coordinate that is the same everywhere (z = 0; for y = 0 the noise holds them) */
static void cb_const_z(const PerlinNoise *p, double *t, double *d, uint8_t *h)
{
    double f = floor(p->c), q = p->c - f;
    *d = q; *h = (uint8_t)(int)f;
    *t = q*q*q * (q * (q*6.0-15.0) + 10.0);
}
/* The gradients of the two corners along that coordinate, merged: corner value = A·x + B·z + C, the
 * tables (index: hash & 15) of its lower (0) and upper (1) half */
static void cb_grads(double amp, double tc, double dc, int z0, float *A0, float *B0, float *C0,
                     float *A1, float *B1, float *C1)
{
    static const float gx[16] = {1,-1,1,-1,1,-1,1,-1,0,0,0,0,1,0,-1,0};
    static const float gy[16] = {1,1,-1,-1,0,0,0,0,1,-1,1,-1,1,-1,1,-1};
    static const float gz[16] = {0,0,0,0,1,1,-1,-1,1,1,-1,-1,0,1,0,-1};
    const float *gb = z0 ? gy : gz, *gc = z0 ? gz : gy;
    const double u = (1 - tc) * amp, w = tc * amp;
    const float fu = (float)u, fw = (float)w, cu = (float)(u * dc), cw = (float)(w * (dc - 1));
    for (int k = 0; k < 16; k++) {
        A0[k] = fu * gx[k]; B0[k] = fu * gb[k]; C0[k] = cu * gc[k];
        A1[k] = fw * gx[k]; B1[k] = fw * gb[k]; C1[k] = cw * gc[k];
    }
}

/* s[i] += amp × Perlin(x[i]·lf, 0, z[i]·lf), i < n rounded up to 8 (the arrays hold that much, set).
 * z0 = 1: Perlin(x[i]·lf, z[i]·lf, 0) (the second noise of the local shift). */
CB_INL int cb_hmin(__m256i v)
{
    __m128i a = _mm_min_epi32(_mm256_castsi256_si128(v), _mm256_extracti128_si256(v, 1));
    a = _mm_min_epi32(a, _mm_shuffle_epi32(a, 0x4e)); a = _mm_min_epi32(a, _mm_shuffle_epi32(a, 0xb1));
    return _mm_cvtsi128_si32(a);
}
CB_INL int cb_hmax(__m256i v)
{
    __m128i a = _mm_max_epi32(_mm256_castsi256_si128(v), _mm256_extracti128_si256(v, 1));
    a = _mm_max_epi32(a, _mm_shuffle_epi32(a, 0x4e)); a = _mm_max_epi32(a, _mm_shuffle_epi32(a, 0xb1));
    return _mm_cvtsi128_si32(a);
}
static __attribute__((noinline)) void cb_octave(const PerlinNoise *p, double lf, double amp,
                                                const double *x, const double *z, float *s, int n, int z0)
{
    float dx[CB_N + 8], dz[CB_N + 8];
    int h1[CB_N + 8], h3[CB_N + 8];
    uint8_t H[8][CB_N + 8];
    n = (n + 7) & ~7;
    __m256i mn1 = _mm256_set1_epi32(INT_MAX), mx1 = _mm256_set1_epi32(INT_MIN), mn3 = mn1, mx3 = mx1;
    {
        const __m256d vlf = _mm256_set1_pd(lf), va = _mm256_set1_pd(p->a), vc = _mm256_set1_pd(z0 ? p->b : p->c);
        for (int i = 0; i < n; i += 8) {
            __m256i c;
            _mm256_storeu_ps(dx + i, cb_split(x + i, vlf, va, &c)); _mm256_storeu_si256((__m256i *)(h1 + i), c);
            mn1 = _mm256_min_epi32(mn1, c); mx1 = _mm256_max_epi32(mx1, c);
            _mm256_storeu_ps(dz + i, cb_split(z + i, vlf, vc, &c)); _mm256_storeu_si256((__m256i *)(h3 + i), c);
            mn3 = _mm256_min_epi32(mn3, c); mx3 = _mm256_max_epi32(mx3, c);
        }
    }
    double tc = p->t2, dc = p->d2;              /* the constant coordinate: fade, fraction, cell */
    uint8_t hc = p->h2;
    if (z0) cb_const_z(p, &tc, &dc, &hc);
    const uint8_t *d = p->d;
    float A0[16], B0[16], C0[16], A1[16], B1[16], C1[16];
    cb_grads(amp, tc, dc, z0, A0, B0, C0, A1, B1, C1);
    const int u0 = cb_hmin(mn1), v0_ = cb_hmin(mn3);
    if ((int64_t)cb_hmax(mx1) - u0 <= 2 && (int64_t)cb_hmax(mx3) - v0_ <= 1) {
        /* all in 3 × 2 lattice cells: their 4 × 3 corners once, then chosen (4 times faster) */
        float A[3][4], B[3][4], C[3][4];
        for (int a = 0; a < 4; a++) {
            const uint8_t e = d[(uint8_t)(u0 + a)];
            uint8_t lo[3], hi[3];
            for (int b = 0; b < 3; b++) {
                if (z0) { const uint8_t q = d[(uint8_t)(e + v0_ + b)] + hc; lo[b] = d[q] & 15; hi[b] = d[q + 1] & 15; }
                else {
                    const uint8_t v = e + hc;
                    lo[b] = d[(uint8_t)(d[v] + v0_ + b)] & 15; hi[b] = d[(uint8_t)(d[v + 1] + v0_ + b)] & 15;
                }
                A[b][a] = A0[lo[b]] + A1[hi[b]]; B[b][a] = B0[lo[b]] + B1[hi[b]]; C[b][a] = C0[lo[b]] + C1[hi[b]];
            }
        }
        const __m256 A01 = _mm256_loadu_ps(A[0]), B01 = _mm256_loadu_ps(B[0]), C01 = _mm256_loadu_ps(C[0]);
        const __m256 A12 = _mm256_loadu_ps(A[1]), B12 = _mm256_loadu_ps(B[1]), C12 = _mm256_loadu_ps(C[1]);
        const __m256i vu = _mm256_set1_epi32(u0), vv = _mm256_set1_epi32(v0_), i1 = _mm256_set1_epi32(1);
        const __m256 one = _mm256_set1_ps(1);
        for (int i = 0; i < n; i += 8) {
            __m256 X = _mm256_loadu_ps(dx + i), Z = _mm256_loadu_ps(dz + i);
            __m256 X1 = _mm256_sub_ps(X, one), Z1 = _mm256_sub_ps(Z, one);
            __m256 tx = cb_fade(X), tz = cb_fade(Z);
            __m256i k = _mm256_add_epi32(_mm256_sub_epi32(_mm256_loadu_si256((const __m256i *)(h1 + i)), vu),
                                         _mm256_slli_epi32(_mm256_sub_epi32(_mm256_loadu_si256((const __m256i *)(h3 + i)), vv), 2));
            __m256i k1 = _mm256_add_epi32(k, i1);
#define CB_PT(TA, TB, TC, kk, XX, ZZ) _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(_mm256_permutevar8x32_ps(TA, kk), XX), \
            _mm256_mul_ps(_mm256_permutevar8x32_ps(TB, kk), ZZ)), _mm256_permutevar8x32_ps(TC, kk))
            __m256 l0 = cb_lerp(tx, CB_PT(A01, B01, C01, k, X, Z), CB_PT(A01, B01, C01, k1, X1, Z));
            __m256 l1 = cb_lerp(tx, CB_PT(A12, B12, C12, k, X, Z1), CB_PT(A12, B12, C12, k1, X1, Z1));
            _mm256_storeu_ps(s + i, _mm256_add_ps(_mm256_loadu_ps(s + i), cb_lerp(tz, l0, l1)));
        }
        return;
    }
    if (z0)
        for (int i = 0; i < n; i++) {
            uint8_t a1 = (uint8_t)h1[i], b2 = (uint8_t)h3[i];
            uint8_t v0 = d[a1] + b2, v1 = d[a1 + 1] + b2;
            uint8_t q0 = d[v0] + hc, q1 = d[v1] + hc, q2 = d[v0 + 1] + hc, q3 = d[v1 + 1] + hc;
            H[0][i] = d[q0]; H[1][i] = d[q0 + 1]; H[2][i] = d[q1]; H[3][i] = d[q1 + 1];
            H[4][i] = d[q2]; H[5][i] = d[q2 + 1]; H[6][i] = d[q3]; H[7][i] = d[q3 + 1];
        }
    else
        for (int i = 0; i < n; i++) {
            uint8_t a1 = (uint8_t)h1[i], b3 = (uint8_t)h3[i];
            uint8_t v0 = d[a1] + hc, v1 = d[a1 + 1] + hc;
            uint8_t q0 = d[v0] + b3, q1 = d[v0 + 1] + b3, q2 = d[v1] + b3, q3 = d[v1 + 1] + b3;
            H[0][i] = d[q0]; H[4][i] = d[q0 + 1]; H[1][i] = d[q1]; H[5][i] = d[q1 + 1];
            H[2][i] = d[q2]; H[6][i] = d[q2 + 1]; H[3][i] = d[q3]; H[7][i] = d[q3 + 1];
        }
#define CB_H(k) _mm256_cvtepu8_epi32(_mm_loadl_epi64((const __m128i *)(H[k] + i)))
#define CB_CORNER(lo, hi, X, Z) _mm256_add_ps(_mm256_add_ps( \
        _mm256_mul_ps(_mm256_add_ps(cb_pk(A0, lo), cb_pk(A1, hi)), X), \
        _mm256_mul_ps(_mm256_add_ps(cb_pk(B0, lo), cb_pk(B1, hi)), Z)), \
        _mm256_add_ps(cb_pk(C0, lo), cb_pk(C1, hi)))
    const __m256 one = _mm256_set1_ps(1);
    for (int i = 0; i < n; i += 8) {
        __m256 X = _mm256_loadu_ps(dx + i), Z = _mm256_loadu_ps(dz + i);
        __m256 X1 = _mm256_sub_ps(X, one), Z1 = _mm256_sub_ps(Z, one);
        __m256 tx = cb_fade(X), tz = cb_fade(Z);
        __m256i h0 = CB_H(0), h1v = CB_H(1);
        __m256 l0 = CB_CORNER(h0, h1v, X, Z);
        h0 = CB_H(2); h1v = CB_H(3);
        l0 = cb_lerp(tx, l0, CB_CORNER(h0, h1v, X1, Z));
        h0 = CB_H(4); h1v = CB_H(5);
        __m256 l1 = CB_CORNER(h0, h1v, X, Z1);
        h0 = CB_H(6); h1v = CB_H(7);
        l1 = cb_lerp(tx, l1, CB_CORNER(h0, h1v, X1, Z1));
        _mm256_storeu_ps(s + i, _mm256_add_ps(_mm256_loadu_ps(s + i), cb_lerp(tz, l0, l1)));
    }
}

#define CB_CURV 14.3
#define CB_DFADE(t) _mm256_mul_ps(_mm256_mul_ps(f30, _mm256_mul_ps(t, t)), _mm256_mul_ps(_mm256_sub_ps(one, t), _mm256_sub_ps(one, t)))
/* The same on a grid of 8 × 8 positions: s[8·j + i] += amp × Perlin(U[i]·lf, 0, V[j]·lf). The corners of
 * a lattice cell are read once for all the positions in it: 1.5 ns per position when the grid is finer
 * than the lattice, never slower than cb_octave.
 * z0 = 1: Perlin(U[i]·lf, V[j]·lf, 0) (the second noise of the local shift). */
static __attribute__((noinline)) void cb_tile(const PerlinNoise *p, double lf, double amp,
                                              const double *U, const double *V, float *s, int z0)
{
    double tc = p->t2, dc = p->d2;              /* the constant coordinate: fade, fraction, cell */
    uint8_t hc = p->h2;
    if (z0) cb_const_z(p, &tc, &dc, &hc);
    float A0[16], B0[16], C0[16], A1[16], B1[16], C1[16];
    cb_grads(amp, tc, dc, z0, A0, B0, C0, A1, B1, C1);
    int h1[8], h3[8]; float dv[8], tv[8];
    __m256i c;
    const __m256d vlf = _mm256_set1_pd(lf);
    const __m256 x = cb_split(U, vlf, _mm256_set1_pd(p->a), &c); _mm256_storeu_si256((__m256i *)h1, c);
    __m256 vv = cb_split(V, vlf, _mm256_set1_pd(z0 ? p->b : p->c), &c); _mm256_storeu_si256((__m256i *)h3, c);
    _mm256_storeu_ps(dv, vv); _mm256_storeu_ps(tv, cb_fade(vv));
    const uint8_t *d = p->d;
    uint8_t Q[4][8];
    for (int i = 0; i < 8; i++) {
        if (i && h1[i] == h1[i - 1]) { for (int k = 0; k < 4; k++) Q[k][i] = Q[k][i - 1]; continue; }
        uint8_t a1 = (uint8_t)h1[i];
        if (z0) { Q[0][i] = d[a1]; Q[2][i] = d[a1 + 1]; Q[1][i] = Q[3][i] = 0; }
        else {
            uint8_t v0 = d[a1] + hc, v1 = d[a1 + 1] + hc;
            Q[0][i] = d[v0]; Q[1][i] = d[v0 + 1]; Q[2][i] = d[v1]; Q[3][i] = d[v1 + 1];
        }
    }
    const __m256 tx = cb_fade(x), x1 = _mm256_sub_ps(x, _mm256_set1_ps(1));
    __m256 P0 = x, M0 = x, P1 = x, M1 = x;      /* the lower / upper edge of the row's cells: P + M·v */
    for (int j = 0; j < 8; j++) {
        if (!j || h3[j] != h3[j - 1]) {
            const uint8_t b = (uint8_t)h3[j];
            uint8_t H[8][8];
            for (int i = 0; i < 8; i++) {
                if (i && h1[i] == h1[i - 1]) { for (int k = 0; k < 8; k++) H[k][i] = H[k][i - 1]; continue; }
                if (z0) {
                    for (int k = 0; k < 2; k++) {
                        uint8_t q = Q[2 * k][i] + b, r0 = d[q] + hc, r1 = d[q + 1] + hc;
                        H[2 * k][i] = d[r0]; H[2 * k + 1][i] = d[r0 + 1];
                        H[2 * k + 4][i] = d[r1]; H[2 * k + 5][i] = d[r1 + 1];
                    }
                } else {
                    for (int k = 0; k < 4; k++) { uint8_t q = Q[k][i] + b; H[k][i] = d[q]; H[k + 4][i] = d[q + 1]; }
                }
            }
#define CB_HV(k) _mm256_cvtepu8_epi32(_mm_loadl_epi64((const __m128i *)H[k]))
#define CB_E2(a, b, lo, hi) _mm256_add_ps(cb_pk(a, lo), cb_pk(b, hi))
#define CB_EDGE(k, P, M) do { \
            __m256i lo_ = CB_HV(k), hi_ = CB_HV(k + 1); \
            __m256 pa_ = _mm256_add_ps(_mm256_mul_ps(CB_E2(A0, A1, lo_, hi_), x), CB_E2(C0, C1, lo_, hi_)); \
            __m256 ma_ = CB_E2(B0, B1, lo_, hi_); \
            lo_ = CB_HV(k + 2); hi_ = CB_HV(k + 3); \
            __m256 pb_ = _mm256_add_ps(_mm256_mul_ps(CB_E2(A0, A1, lo_, hi_), x1), CB_E2(C0, C1, lo_, hi_)); \
            P = cb_lerp(tx, pa_, pb_); M = cb_lerp(tx, ma_, CB_E2(B0, B1, lo_, hi_)); } while (0)
            CB_EDGE(0, P0, M0);
            CB_EDGE(4, P1, M1);
        }
        __m256 a = _mm256_add_ps(P0, _mm256_mul_ps(M0, _mm256_set1_ps(dv[j])));
        __m256 b = _mm256_add_ps(P1, _mm256_mul_ps(M1, _mm256_set1_ps(dv[j] - 1)));
        _mm256_storeu_ps(s + 8 * j, _mm256_add_ps(_mm256_loadu_ps(s + 8 * j), cb_lerp(_mm256_set1_ps(tv[j]), a, b)));
    }
}

/* What a climate condition reads: climate `para`, its first nmax octaves (-1: all) or the picked ones
 * (omask, as SsaCond.climate_omask; 0: nmax), and its limits. dp: the climate's noise when it is
 * already built whole (NULL: from env->clazy, its octaves built on demand). */
#define CB_GAPS 3
typedef struct {
    int para, nmax; uint32_t omask; double lo, hi; const DoublePerlinNoise *dp;
    int ng; float g0[CB_GAPS], g1[CB_GAPS];     /* values inside [lo, hi] that are out all the same: ]g0, g1[ */
} CbSpec;

/* the octaves of Q: their stream (0 A, 1 B), rank and amplitude, largest pairs first; 0: no answer possible */
typedef struct {
    ClimLazy *cl; const PerlinNoise *oa, *ob; double A, rem;
    int no; uint8_t oq[18], oi[18]; double am[18];
} CbOct;
static int cb_octaves(SsaEnv *env, const CbSpec *Q, CbOct *O, int64_t *work)
{
    const int para = Q->para;
    if (para == NP_DEPTH || para < 0 || para >= NP_MAX) return 0;
    ClimLazy *cl = O->cl = Q->dp ? NULL : &env->clazy[para];
    if (cl && !(cl->valid && cl->seed == env->seed && cl->large == env->large && cl->nptype == para && cl->haveA > 0)) {
        DoublePerlinNoise v;
        if (!climLazyGet(cl, &v, env->seed, env->large, para, Q->nmax == 1 && !Q->omask ? 1 : 2)) return 0;
        *work += 200;
    }
    O->oa = cl ? cl->octA : Q->dp->octA.octaves; O->ob = cl ? cl->octB : Q->dp->octB.octaves;
    const int tot = cl ? cl->tot : Q->dp->octA.octcnt;
    if (tot > 9 || (!cl && Q->dp->octB.octcnt != tot)) return 0;
    const double persist = cl ? ldexp(1.0, cl->len - 1) / (ldexp(1.0, cl->len) - 1.0) : 0;
    O->no = 0; O->rem = 0;
    for (int i = 0; i < tot; i++)
        for (int q = 0; q < 2; q++) {
            if (Q->omask ? !(Q->omask & (1u << (16 * q + i))) : Q->nmax > 0 && 2 * i + q >= Q->nmax) continue;
            O->oq[O->no] = (uint8_t)q; O->oi[O->no] = (uint8_t)i;
            O->am[O->no] = cl ? cl->amp[cl->idx[i]] * ldexp(persist, -cl->idx[i]) : (q ? O->ob : O->oa)[i].amplitude;
            O->rem += O->am[O->no++];
        }
    O->rem *= 1 + 1e-12;
    O->A = (cl ? cl->amplitude : Q->dp->amplitude) * 10000.0;
    return 1;
}
/* octave o of the list, built if it was not */
static inline const PerlinNoise *cb_oct(SsaEnv *env, const CbSpec *Q, CbOct *O, int o, int64_t *work)
{
    const int i = O->oi[o], q = O->oq[o];
    if (O->cl && (q ? O->cl->haveB : O->cl->haveA) <= i) {
        DoublePerlinNoise v;
        climLazyGet(O->cl, &v, env->seed, env->large, Q->para, 2 * (i + 1));
        *work += 200;
    }
    return (q ? O->ob : O->oa) + i;
}

/* Climate Q in [lo, hi] at the positions of `act`?  n > 0: (x[i], 0, z[i]), i < n ≤ CB_N;  n = 0: the 8 × 8
 * grid x[i & 7], z[i >> 3].  *in: bit i when it surely is; returned: the bits of those not decided (the
 * other bits of act are surely out). The octaves are built on demand (env->clazy). *work: + the cost
 * (1: a Perlin sample of cb_octave). No answer possible (the depth…): every bit returned undecided.
 * val: not NULL, the values themselves are wanted (×10000, to CB_TOL): nothing is answered « in », and val[i]
 * is filled for the positions returned; *val = NAN when there is none (the depth…). */
typedef struct {                            /* the intervals of a climate (ssaBiomeCells) and where the positions are */
    const float *cut; int n;
    uint8_t a[CB_N], b[CB_N];               /* the interval; a < b: too close to a limit to say */
} CbCells;
/* the 8 values v ± r: the first and the last interval they can be in */
CB_INL int cb_cells8(const CbCells *K, __m256 v, __m256 r, uint8_t *a, uint8_t *b, int all)     /* bits: a = b */
{
    __m256 lo = _mm256_sub_ps(v, r), hi = _mm256_add_ps(v, r);
    __m256i na = _mm256_setzero_si256(), nb = na;
    for (int i = 0; i < K->n; i++) {
        const __m256 c = _mm256_broadcast_ss(K->cut + i);
        na = _mm256_sub_epi32(na, _mm256_castps_si256(_mm256_cmp_ps(c, lo, _CMP_LE_OQ)));
        nb = _mm256_sub_epi32(nb, _mm256_castps_si256(_mm256_cmp_ps(c, hi, _CMP_LE_OQ)));
    }
    const int eq = _mm256_movemask_ps(_mm256_castsi256_ps(_mm256_cmpeq_epi32(na, nb)));
    if (eq || all) {
        int32_t t[8], u[8];
        _mm256_storeu_si256((__m256i *)t, na); _mm256_storeu_si256((__m256i *)u, nb);
        for (int i = 0; i < 8; i++) { a[i] = (uint8_t)t[i]; b[i] = (uint8_t)u[i]; }
    }
    return eq;
}

/* cells: not NULL (with val = NULL), which interval each position is in, instead of « in »: a position is done as
 * soon as the octaves left cannot take it out of its interval. Returned: « in », and the undecided ones (a < b) */
static uint64_t cb_range(SsaEnv *env, const CbSpec *Q, const double *x, const double *z, int n,
                         uint64_t act, uint64_t *in, int64_t *work, float *val, CbCells *cells)
{
    CbOct O;
    *in = 0;
    if (val) val[CB_N] = 0;
    if (!act || !cb_octaves(env, Q, &O, work)) return act;
    const int no = O.no;
    const double A = O.A, f = 337.0 / 331.0, tol = CB_TOL / A;
    double rem = O.rem;
    double X[CB_N + 8], Z[CB_N + 8];
    float s[CB_N + 8];
    uint8_t id[CB_N + 8];
    int m = 0, grid = n == 0;
#define CB_PACK(XX, ZZ, ss) do { m = 0; for (uint64_t b_ = act; b_; b_ &= b_ - 1, m++) { \
        int j_ = __builtin_ctzll(b_); X[m] = XX; Z[m] = ZZ; s[m] = ss; id[m] = (uint8_t)j_; } \
        for (int j_ = m; j_ < ((m + 7) & ~7); j_++) { X[j_] = X[m - 1]; Z[j_] = Z[m - 1]; s[j_] = 0; } } while (0)
    if (grid && __builtin_popcountll(act) <= 8) { CB_PACK(x[j_ & 7], z[j_ >> 3], 0); grid = 0; }
    else if (grid) memset(s, 0, sizeof(float) * 64);
    else CB_PACK(x[j_], z[j_], 0);
    for (int o = 0; o < no; o++) {
        const PerlinNoise *p = cb_oct(env, Q, &O, o, work);
        const int q = O.oq[o];
        const double lf = q ? p->lacunarity * f : p->lacunarity;
        if (grid) { cb_tile(p, lf, p->amplitude, x, z, s, 0); *work += 16; }
        else { cb_octave(p, lf, p->amplitude, X, Z, s, m, 0); *work += (m + 7) & ~7; }
        rem -= O.am[o];
        const double r = (o + 1 < no && rem > 0 ? rem : 0) * CLIM_PMAX;
        const __m256 ol = _mm256_set1_ps((float)(Q->lo / A - r - tol)), oh = _mm256_set1_ps((float)(Q->hi / A + r + tol));
        const __m256 il = _mm256_set1_ps((float)(Q->lo / A + r + tol)), ih = _mm256_set1_ps((float)(Q->hi / A - r - tol));
        uint64_t bo = 0, bi = 0;
        for (int j = 0, e = grid ? 64 : m; j < e; j += 8) {
            __m256 w = _mm256_loadu_ps(s + j);
            bo |= (uint64_t)(unsigned)_mm256_movemask_ps(_mm256_or_ps(_mm256_cmp_ps(w, ol, _CMP_LT_OQ),
                                                                      _mm256_cmp_ps(w, oh, _CMP_GT_OQ))) << j;
            bi |= (uint64_t)(unsigned)_mm256_movemask_ps(_mm256_and_ps(_mm256_cmp_ps(w, il, _CMP_GT_OQ),
                                                                       _mm256_cmp_ps(w, ih, _CMP_LT_OQ))) << j;
        }
        if (val) bi = 0;
        if (cells) {
            bi = 0;
            const int last = o + 1 == no;
            if (last || ((o & 1) && 2 * o >= no - 1)) {      /* (sooner, the octaves left decide nearly nothing) */
                const __m256 vA = _mm256_set1_ps((float)A), vr = _mm256_set1_ps((float)(r * A + 2));
                for (int j = 0, e = grid ? 64 : m; j < e; j += 8) {
                    uint8_t a_[8], b_[8];
                    int eq = cb_cells8(cells, _mm256_mul_ps(_mm256_loadu_ps(s + j), vA), vr, a_, b_, last);
                    bi |= (uint64_t)(unsigned)eq << j;
                    if (last) eq = 255;
                    for (; eq; eq &= eq - 1) {
                        const int q_ = __builtin_ctz(eq), i_ = grid ? j + q_ : j + q_ < m ? id[j + q_] : -1;
                        if (i_ >= 0 && (!grid || (act >> i_) & 1)) { cells->a[i_] = a_[q_]; cells->b[i_] = b_[q_]; }
                    }
                }
                bi &= ~bo;
            }
        }
        for (int g = 0; g < Q->ng; g++) {       /* (only with val: « in » does not look at them) */
            const float g0 = (float)(Q->g0[g] / A + r + tol), g1 = (float)(Q->g1[g] / A - r - tol);
            if (!(g0 < g1)) continue;
            const __m256 vl = _mm256_set1_ps(g0), vh = _mm256_set1_ps(g1);
            for (int j = 0, e = grid ? 64 : m; j < e; j += 8) {
                __m256 w = _mm256_loadu_ps(s + j);
                bo |= (uint64_t)(unsigned)_mm256_movemask_ps(_mm256_and_ps(_mm256_cmp_ps(w, vl, _CMP_GT_OQ),
                                                                           _mm256_cmp_ps(w, vh, _CMP_LT_OQ))) << j;
            }
        }
        if (grid) {
            *in |= bi & act;
            act &= ~(bo | bi);
            if (!act) return 0;
            if (o + 1 < no && __builtin_popcountll(act) <= 8) {
                float t[64];
                memcpy(t, s, sizeof(t));
                CB_PACK(x[j_ & 7], z[j_ >> 3], t[j_]);
                grid = 0;
            }
            continue;
        }
        const uint64_t cur = m >= 64 ? ~0ULL : (1ULL << m) - 1, left = cur & ~(bo | bi);
        for (uint64_t b = bi & cur; b; b &= b - 1) *in |= 1ULL << id[__builtin_ctzll(b)];
        if (!left) return 0;
        if (left != cur) {                  /* the undecided ones, closed up */
            int k = 0;
            for (uint64_t b = left; b; b &= b - 1, k++) {
                int j = __builtin_ctzll(b);
                X[k] = X[j]; Z[k] = Z[j]; s[k] = s[j]; id[k] = id[j];
            }
            m = k;
            for (; k < ((m + 7) & ~7); k++) { X[k] = X[m - 1]; Z[k] = Z[m - 1]; }
        }
    }
    if (val) {
        val[CB_N] = 1;
        if (grid) for (int i = 0; i < 64; i++) val[i] = s[i] * (float)A;
        else for (int i = 0; i < m; i++) val[id[i]] = s[i] * (float)A;
    }
    if (grid) return act;
    uint64_t und = 0;
    for (int i = 0; i < m; i++) und |= 1ULL << id[i];
    return und;
}

/* The local shift of the 1:4 cells (x[i], z[i]), i < n (n = 0: the 8 × 8 grid): px, pz = the positions where
 * their climates are read (sampleBiomeNoise), to 1e-5 of a cell. dp: the shift noise, built. */
static void cb_shift(const DoublePerlinNoise *dp, const double *x, const double *z, int n, double *px, double *pz)
{
    const double f = 337.0 / 331.0, A = dp->amplitude * 4.0;
    float s[2][CB_N + 8];
    const int m = n ? (n + 7) & ~7 : 64;
    double qx[CB_N + 8], qz[CB_N + 8];
    if (n & 7) {                            /* (whole groups of 8) */
        memcpy(qx, x, n * sizeof(double)); memcpy(qz, z, n * sizeof(double));
        for (int i = n; i < m; i++) { qx[i] = x[n - 1]; qz[i] = z[n - 1]; }
        x = qx; z = qz;
    }
    memset(s[0], 0, sizeof(float) * m); memset(s[1], 0, sizeof(float) * m);
    for (int q = 0; q < 2; q++) {
        const OctaveNoise *on = q ? &dp->octB : &dp->octA;
        for (int i = 0; i < on->octcnt; i++) {
            const PerlinNoise *p = on->octaves + i;
            const double lf = q ? p->lacunarity * f : p->lacunarity;
            if (n) {
                cb_octave(p, lf, p->amplitude, x, z, s[0], n, 0);
                cb_octave(p, lf, p->amplitude, z, x, s[1], n, 1);
            } else {
                cb_tile(p, lf, p->amplitude, x, z, s[0], 0);
                cb_tile(p, lf, p->amplitude, z, x, s[1], 1);     /* (its rows are the columns) */
            }
        }
    }
    if (n) for (int i = 0; i < n; i++) { px[i] = x[i] + s[0][i] * A; pz[i] = z[i] + s[1][i] * A; }
    else for (int i = 0; i < 64; i++) {
        px[i] = x[i & 7] + s[0][i] * A; pz[i] = z[i >> 3] + s[1][(i & 7) * 8 + (i >> 3)] * A;
    }
}

/* cb_tile with the slopes: s += amp·P, and w += amp × the most |P| can differ from it within `rad` (lattice
 * units) of the position along each axis: |dP/du|·rad + |dP/dv|·rad + CB_CURV·rad² (the second derivatives of
 * the noise: |Puu| + 2|Puv| + |Pvv| ≤ 28.125, whatever its gradients), and never more than its whole range. */
static __attribute__((noinline)) void cb_tile_slope(const PerlinNoise *p, double lf, double amp, double rad,
                                                    const double *U, const double *V, float *s, float *w)
{
    float A0[16], B0[16], C0[16], A1[16], B1[16], C1[16];
    cb_grads(amp, p->t2, p->d2, 0, A0, B0, C0, A1, B1, C1);
    const uint8_t hc = p->h2, *d = p->d;
    int h1[8], h3[8]; float dv[8], tv[8], gv[8];
    __m256i c;
    const __m256d vlf = _mm256_set1_pd(lf);
    const __m256 x = cb_split(U, vlf, _mm256_set1_pd(p->a), &c); _mm256_storeu_si256((__m256i *)h1, c);
    __m256 vv = cb_split(V, vlf, _mm256_set1_pd(p->c), &c); _mm256_storeu_si256((__m256i *)h3, c);
    const __m256 one = _mm256_set1_ps(1), f30 = _mm256_set1_ps(30);
    _mm256_storeu_ps(dv, vv); _mm256_storeu_ps(tv, cb_fade(vv)); _mm256_storeu_ps(gv, CB_DFADE(vv));
    const __m256 tx = cb_fade(x), gx = CB_DFADE(x), x1 = _mm256_sub_ps(x, one);
    const __m256 vr = _mm256_set1_ps((float)rad), cv = _mm256_set1_ps((float)(CB_CURV * rad * rad * amp));
    const __m256 cap = _mm256_set1_ps((float)(CLIM_PMAX * amp)), sg = _mm256_set1_ps(-0.0f);
    __m256 P0 = x, M0 = x, P1 = x, M1 = x, dP0 = x, dM0 = x, dP1 = x, dM1 = x;
    for (int j = 0; j < 8; j++) {
        if (!j || h3[j] != h3[j - 1]) {
            const uint8_t b = (uint8_t)h3[j];
            uint8_t H[8][8];
            for (int i = 0; i < 8; i++) {
                if (i && h1[i] == h1[i - 1]) { for (int k = 0; k < 8; k++) H[k][i] = H[k][i - 1]; continue; }
                uint8_t a1 = (uint8_t)h1[i], v0 = d[a1] + hc, v1 = d[a1 + 1] + hc;
                uint8_t q[4] = { (uint8_t)(d[v0] + b), (uint8_t)(d[v0 + 1] + b), (uint8_t)(d[v1] + b), (uint8_t)(d[v1 + 1] + b) };
                for (int k = 0; k < 4; k++) { H[k][i] = d[q[k]]; H[k + 4][i] = d[q[k] + 1]; }
            }
#define CB_EDGE2(k, P, M, dP, dM) do { \
            __m256i lo_ = CB_HV(k), hi_ = CB_HV(k + 1); \
            __m256 aa_ = CB_E2(A0, A1, lo_, hi_), ab_ = CB_E2(B0, B1, lo_, hi_); \
            __m256 pa_ = _mm256_add_ps(_mm256_mul_ps(aa_, x), CB_E2(C0, C1, lo_, hi_)); \
            lo_ = CB_HV(k + 2); hi_ = CB_HV(k + 3); \
            __m256 ba_ = CB_E2(A0, A1, lo_, hi_), bb_ = CB_E2(B0, B1, lo_, hi_); \
            __m256 pb_ = _mm256_add_ps(_mm256_mul_ps(ba_, x1), CB_E2(C0, C1, lo_, hi_)); \
            P = cb_lerp(tx, pa_, pb_); M = cb_lerp(tx, ab_, bb_); \
            dP = _mm256_add_ps(_mm256_mul_ps(gx, _mm256_sub_ps(pb_, pa_)), cb_lerp(tx, aa_, ba_)); \
            dM = _mm256_mul_ps(gx, _mm256_sub_ps(bb_, ab_)); } while (0)
            CB_EDGE2(0, P0, M0, dP0, dM0);
            CB_EDGE2(4, P1, M1, dP1, dM1);
        }
        const __m256 v0 = _mm256_set1_ps(dv[j]), v1 = _mm256_set1_ps(dv[j] - 1), tz = _mm256_set1_ps(tv[j]);
        __m256 a = _mm256_add_ps(P0, _mm256_mul_ps(M0, v0)), b = _mm256_add_ps(P1, _mm256_mul_ps(M1, v1));
        __m256 val = cb_lerp(tz, a, b);
        __m256 du = cb_lerp(tz, _mm256_add_ps(dP0, _mm256_mul_ps(dM0, v0)), _mm256_add_ps(dP1, _mm256_mul_ps(dM1, v1)));
        __m256 dw = _mm256_add_ps(_mm256_mul_ps(_mm256_set1_ps(gv[j]), _mm256_sub_ps(b, a)), cb_lerp(tz, M0, M1));
        __m256 e = _mm256_add_ps(_mm256_mul_ps(vr, _mm256_add_ps(_mm256_andnot_ps(sg, du), _mm256_andnot_ps(sg, dw))), cv);
        e = _mm256_min_ps(e, _mm256_add_ps(cap, _mm256_andnot_ps(sg, val)));    /* |P(there) - P| ≤ its bound + |P| */
        _mm256_storeu_ps(s + 8 * j, _mm256_add_ps(_mm256_loadu_ps(s + 8 * j), val));
        _mm256_storeu_ps(w + 8 * j, _mm256_add_ps(_mm256_loadu_ps(w + 8 * j), e));
    }
}

/* The 8 × 8 squares of centres (x[i & 7], z[i >> 3]) and half-side rad (climate units): those of `act`
 * where climate Q can be in [lo, hi] somewhere. vlo, vhi: the bounds of its values there (*vlo = NAN: none). */
static uint64_t cb_squares(SsaEnv *env, const CbSpec *Q, const double *x, const double *z, double rad,
                           uint64_t act, int64_t *work, float *vlo, float *vhi)
{
    *vlo = NAN;
    CbOct O;
    if (!act || !cb_octaves(env, Q, &O, work)) return act;
    const double A = O.A, f = 337.0 / 331.0, tol = CB_TOL / A;
    double rem = O.rem;
    int any = 0;
    float s[64], w[64];
    memset(s, 0, sizeof(s)); memset(w, 0, sizeof(w));
    for (int o = 0; o < O.no; o++) {
        const double lf = (O.cl ? ldexp(1.0, O.cl->omin + O.cl->idx[O.oi[o]]) : (O.oq[o] ? O.ob : O.oa)[O.oi[o]].lacunarity);
        if (lf * rad > 0.3) break;                      /* (it says nothing more: any value in the square) */
        const PerlinNoise *p = cb_oct(env, Q, &O, o, work);
        const double l = O.oq[o] ? p->lacunarity * f : p->lacunarity;
        cb_tile_slope(p, l, p->amplitude, l * rad, x, z, s, w);
        *work += 32; any = 1;
        rem -= O.am[o];
        if (o + 1 < O.no && O.oi[o + 1] == O.oi[o]) continue;       /* (by pairs) */
        const double r = (rem > 0 ? rem : 0) * CLIM_PMAX * (1 + 1e-9);
        const __m256 ol = _mm256_set1_ps((float)(Q->lo / A - r - tol)), oh = _mm256_set1_ps((float)(Q->hi / A + r + tol));
        uint64_t bo = 0;
        for (int j = 0; j < 64; j += 8) {
            __m256 q = _mm256_loadu_ps(s + j), e = _mm256_loadu_ps(w + j);
            bo |= (uint64_t)(unsigned)_mm256_movemask_ps(_mm256_or_ps(_mm256_cmp_ps(_mm256_add_ps(q, e), ol, _CMP_LT_OQ),
                                                                      _mm256_cmp_ps(_mm256_sub_ps(q, e), oh, _CMP_GT_OQ))) << j;
        }
        if (!(act &= ~bo)) return 0;
    }
    if (any) {
        const float r = (float)((rem > 0 ? rem : 0) * CLIM_PMAX * (1 + 1e-9));
        for (int j = 0; j < 64; j++) { vlo[j] = (s[j] - w[j] - r) * (float)A; vhi[j] = (s[j] + w[j] + r) * (float)A; }
    }
    return act;
}

/* the span of what the `alive` biomes of bp accept of climate k; 0: no limit */
static inline int cb_span(const BiomePrune *bp, uint32_t alive, int k, const BiomeNoise *bn, CbSpec *s)
{
    int hl = INT_MAX, hh = INT_MIN;
    for (uint32_t a = alive; a; a &= a - 1) {
        const int *h = bp->b[__builtin_ctz(a)]->hull;
        if (h[2 * k] < hl) hl = h[2 * k];
        if (h[2 * k + 1] > hh) hh = h[2 * k + 1];
    }
    if (hl <= -30000 && hh >= 30000) return 0;
    CbSpec q = { k, -1, 0, hl - 1.0, hh + 1.0, bn ? &bn->climate[k] : NULL, 0, {0}, {0} };   /* (truncated to integers) */
    *s = q;
    return 1;
}

/* ── The plan of a set of biomes ─────────────────────────────────────────────
 * All the leaves (boxes of climates) of the biomes looked for, as bits: for each climate, its values are cut
 * into intervals, and each interval has the set of the leaves that hold it. A position starts with all the
 * leaves; each climate read keeps those of its interval; no leaf left: none of the biomes can be there. The
 * next climate is only asked to be where the leaves left around (the tile) still accept it.
 * The climates are read in the order that costs the least on average (on a sample of the world's climates). */
#define CBP_W    8                              /* leaves: 64 × 8 */
#define CBP_CUTS 72                             /* limits of one climate (+ 8: read by eight) */
#define CBP_TOL  2.0f                           /* the value's rounding and its truncation to an integer */
typedef struct CbPlan {
    const BiomeLeafInfo *b[BPRUNE_MAX]; int nb;
    int order[5], w, mc;
    const SsaBiomeCells *cells;                 /* the limits of the whole tree (cut: those) */
    int n[6];                                   /* limits: n + 1 intervals */
    float cut[6][CBP_CUTS + 8];
    uint64_t mask[6][CBP_CUTS + 1][CBP_W];
    uint64_t cand[BPRUNE_MAX][CBP_W];
} CbPlan;
#define CBP_MAX 512
static CbPlan *g_cbp[CBP_MAX];
static int g_cbp_n;
static volatile int g_cbp_lock;

static inline int cbp_pos(const float *c, int n, float v)       /* how many limits are <= v */
{
    int p = 0;
    const __m256 x = _mm256_set1_ps(v);
    for (int j = 0; j < n; j += 8)
        p += __builtin_popcount((unsigned)_mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(c + j), x, _CMP_LE_OQ)));
    return p;
}

/* climates of the world, to order the plans: 24 seeds × 128 places far apart */
#define CBP_SMP 3072
static float g_cbp_smp[CBP_SMP][6];
static void cbp_sample(void)
{
    static int done;
    if (done) return;
    ClimLazy *cl = (ClimLazy *)calloc(1, sizeof(ClimLazy));
    if (!cl) return;
    static const int P[5] = {0, 1, 2, 3, 5};
    for (int s = 0; s < CBP_SMP / 128; s++)
        for (int q = 0; q < 5; q++) {
            DoublePerlinNoise v;
            if (!climLazyGet(cl, &v, 0x9E3779B97F4A7C15ULL * (s + 1), 0, P[q], -1)) continue;
            for (int i = 0; i < 128; i++)
                g_cbp_smp[128 * s + i][P[q]] = (float)(10000.0 * sampleDoublePerlinScattered(&v, (i % 16) * 2311, 0, (i / 16) * 2741));
        }
    free(cl);
    done = 1;
}

static CbPlan *cbp_make(const BiomePrune *bp, int mc)
{
    CbPlan *P = (CbPlan *)calloc(1, sizeof(CbPlan));
    if (!P) return NULL;
    P->nb = bp->n; P->mc = mc;
    if (!(P->cells = ssaBiomeCells(mc))) { free(P); return NULL; }
    int nl = 0;
    for (int e = 0; e < bp->n; e++) {
        P->b[e] = bp->b[e];
        nl += bp->b[e]->nlf;
    }
    if (nl > 64 * CBP_W || nl == 0) { free(P); return NULL; }
    P->w = (nl + 63) / 64;
    static const int K[5] = {0, 1, 2, 3, 5};
    for (int q = 0; q < 5; q++) {
        const int k = K[q];
        /* the limits of the whole tree: those of these leaves are among them, or inside an interval
         * (which then counts for the leaf) */
        int32_t c[CBP_CUTS]; const int n = P->cells->n[k];
        for (int i = 0; i < n; i++) c[i] = (int32_t)P->cells->cut[k][i];
        P->n[k] = n;
        for (int i = 0; i < CBP_CUTS + 8; i++) P->cut[k][i] = i < n ? (float)c[i] : INFINITY;
        int l = 0;
        for (int e = 0; e < bp->n; e++)
            for (int j = 0; j < bp->b[e]->nlf; j++, l++) {
                const int *r = bp->b[e]->lf[j];
                P->cand[e][l >> 6] |= 1ULL << (l & 63);
                for (int i = 0; i <= n; i++) {              /* interval i: [c[i-1], c[i]) */
                    const int64_t a = i ? c[i - 1] : -200000, b = i < n ? c[i] - 1 : 200000;
                    if (r[2 * k] <= b && r[2 * k + 1] >= a) P->mask[k][i][l >> 6] |= 1ULL << (l & 63);
                }
            }
    }
    /* the order: how many places of the sample are left after each set of climates */
    cbp_sample();
    static const double cost[5] = { 2, 2, 6, 4, 3 };        /* T, H, C, E, W: octaves read, about */
    double left[32];
    for (int S = 0; S < 32; S++) {
        int c = 0;
        for (int i = 0; i < CBP_SMP; i++) {
            uint64_t m[CBP_W], any = 0;
            for (int w = 0; w < P->w; w++) m[w] = ~0ULL;
            if (P->w == nl / 64 + (nl % 64 != 0) && nl % 64) m[P->w - 1] = (1ULL << (nl % 64)) - 1;
            for (int q = 0; q < 5; q++)
                if ((S >> q) & 1) {
                    const uint64_t *a = P->mask[K[q]][cbp_pos(P->cut[K[q]], P->n[K[q]], g_cbp_smp[i][K[q]])];
                    for (int w = 0; w < P->w; w++) m[w] &= a[w];
                }
            for (int w = 0; w < P->w; w++) any |= m[w];
            c += any != 0;
        }
        left[S] = (double)c / CBP_SMP;
    }
    double best = 1e30;
    int o[5];
    for (o[0] = 0; o[0] < 5; o[0]++) for (o[1] = 0; o[1] < 5; o[1]++) for (o[2] = 0; o[2] < 5; o[2]++)
    for (o[3] = 0; o[3] < 5; o[3]++) for (o[4] = 0; o[4] < 5; o[4]++) {
        int S = 0; double c = 0;
        for (int q = 0; q < 5; q++) { if ((S >> o[q]) & 1) { c = 1e30; break; } c += cost[o[q]] * (left[S] + 0.002); S |= 1 << o[q]; }
        if (c < best - 1e-12) { best = c; for (int q = 0; q < 5; q++) P->order[q] = K[o[q]]; }
    }
    return P;
}

/* the plan of the biomes of bp (shared by every thread, kept), NULL: too many leaves */
static const CbPlan *cbp_get(const BiomePrune *bp, int mc)
{
    for (int pass = 0; pass < 2; pass++) {
        const int n = __atomic_load_n(&g_cbp_n, __ATOMIC_ACQUIRE);
        for (int i = 0; i < n; i++)
            if (g_cbp[i]->mc == mc && g_cbp[i]->nb == bp->n && !memcmp(g_cbp[i]->b, bp->b, bp->n * sizeof(bp->b[0]))) {
                if (pass) __atomic_store_n(&g_cbp_lock, 0, __ATOMIC_RELEASE);
                return g_cbp[i];
            }
        if (!pass) while (__atomic_exchange_n(&g_cbp_lock, 1, __ATOMIC_ACQUIRE)) {}
    }
    CbPlan *P = g_cbp_n < CBP_MAX ? cbp_make(bp, mc) : NULL;
    if (P) { g_cbp[g_cbp_n] = P; __atomic_store_n(&g_cbp_n, g_cbp_n + 1, __ATOMIC_RELEASE); }
    __atomic_store_n(&g_cbp_lock, 0, __ATOMIC_RELEASE);
    return P;
}

/* what the leaves U still accept of climate k: its span and its widest gaps. 0: nothing refused */
static int cbp_span(const CbPlan *P, const uint64_t *U, int k, const BiomeNoise *bn, CbSpec *s)
{
    const int n = P->n[k];
    const float *c = P->cut[k];
    int first = -1, last = -1, ng = 0, prev = 0;
    float g0[CB_GAPS], g1[CB_GAPS];
    for (int i = 0; i <= n; i++) {
        uint64_t a = 0;
        for (int w = 0; w < P->w; w++) a |= P->mask[k][i][w] & U[w];
        if (!a) continue;
        if (first < 0) first = i;
        else if (prev != i - 1) {
            float a0 = c[prev], a1 = c[i - 1];          /* a gap: [c[prev], c[i-1]) */
            if (ng < CB_GAPS) { g0[ng] = a0; g1[ng++] = a1; }
            else {
                int m = 0;
                for (int g = 1; g < ng; g++) if (g1[g] - g0[g] < g1[m] - g0[m]) m = g;
                if (a1 - a0 > g1[m] - g0[m]) { g0[m] = a0; g1[m] = a1; }
            }
        }
        prev = last = i;
    }
    CbSpec q = { k, -1, 0, first <= 0 ? -INFINITY : c[first - 1] - 1.0, last < 0 || last == n ? INFINITY : c[last] + 1.0,
                 bn ? &bn->climate[k] : NULL, ng, {0}, {0} };
    for (int g = 0; g < ng; g++) { q.g0[g] = g0[g] + 1; q.g1[g] = g1[g] - 1; }
    *s = q;
    return first > 0 || last < n || ng;
}

/* the leaves (of `set`, w words) that hold a value of [v0, v1] of climate k; 0: none */
static inline int cbp_and(const CbPlan *P, int k, float v0, float v1, uint64_t *set)
{
    const int a = cbp_pos(P->cut[k], P->n[k], v0), b = cbp_pos(P->cut[k], P->n[k], v1);
    uint64_t any = 0;
    if (a == b) for (int w = 0; w < P->w; w++) any |= set[w] &= P->mask[k][a][w];
    else
        for (int w = 0; w < P->w; w++) {
            uint64_t m = 0;
            for (int i = a; i <= b; i++) m |= P->mask[k][i][w];
            any |= set[w] &= m;
        }
    return any != 0;
}

static inline void cbp_start(const CbPlan *P, uint32_t alive, uint64_t *U)
{
    for (int w = 0; w < P->w; w++) U[w] = 0;
    for (uint32_t a = alive; a; a &= a - 1)
        for (int w = 0; w < P->w; w++) U[w] |= P->cand[__builtin_ctz(a)][w];
}

/* The 8 × 8 squares (cb_squares) of `act` where one of the alive biomes can be somewhere */
static uint64_t cbp_squares(SsaEnv *env, const BiomeNoise *bn, const CbPlan *P, uint32_t alive,
                            const double *x, const double *z, double rad, uint64_t act, int64_t *work)
{
    uint64_t U[CBP_W], set[64][CBP_W];
    cbp_start(P, alive, U);
    for (int i = 0; i < 64; i++) memcpy(set[i], U, P->w * sizeof(uint64_t));
    for (int q = 0; q < 5 && act; q++) {
        CbSpec s;
        const int k = P->order[q];
        if (!cbp_span(P, U, k, bn, &s)) continue;
        float lo[64], hi[64];
        act = cb_squares(env, &s, x, z, rad, act, work, lo, hi);
        if (!act || lo[0] != lo[0]) continue;
        for (int w = 0; w < P->w; w++) U[w] = 0;
        for (uint64_t b = act; b; b &= b - 1) {
            const int i = __builtin_ctzll(b);
            if (!cbp_and(P, k, lo[i] - CBP_TOL, hi[i] + CBP_TOL, set[i])) act &= ~(1ULL << i);
            else for (int w = 0; w < P->w; w++) U[w] |= set[i][w];
        }
    }
    return act;
}

/* cb_biome with a plan */
static uint64_t cbp_biome(SsaEnv *env, const BiomeNoise *bn, const CbPlan *P, uint32_t alive, const double *px,
                          const double *pz, int n, uint64_t keep, int64_t *work,
                          const BiomeNoise *sb, int y, int coarse, int16_t *ids)
{
    float val[6][CB_N + 1];
    CbCells cl[6];
    uint64_t U[CBP_W], set[CB_N][CBP_W];
    int known = 0;
    /* far above the ground, only the intervals of the climates count; else their values too (the depth) */
    const int top = !ids || ssaBiomeTop(y);
    cbp_start(P, alive, U);
    for (int i = 0; i < CB_N; i++) memcpy(set[i], U, P->w * sizeof(uint64_t));
    for (int q = 0; q < 5 && keep; q++) {
        CbSpec s;
        const int k = P->order[q];
        if (!cbp_span(P, U, k, bn, &s) && !ids) continue;
        uint64_t in;
        CbCells *K = &cl[k];
        K->cut = P->cut[k]; K->n = P->n[k];
        if (top) {
            memset(K->a, 255, sizeof(K->a));
            keep = cb_range(env, &s, px, pz, n, keep, &in, work, NULL, K);
            keep |= in;
            if (!keep || K->a[__builtin_ctzll(keep)] == 255) continue;      /* (no answer: the depth…) */
        } else {
            keep = cb_range(env, &s, px, pz, n, keep, &in, work, val[k], NULL);
            if (!keep || val[k][CB_N] == 0) continue;
            for (int j = 0; j < CB_N; j += 8)
                if ((keep >> j) & 255) cb_cells8(K, _mm256_loadu_ps(val[k] + j), _mm256_set1_ps(CBP_TOL), K->a + j, K->b + j, 1);
        }
        known |= 1 << k;
        const int f = __builtin_ctzll(keep), a = K->a[f];
        int same = a == K->b[f];
        for (uint64_t b = keep; b && same; b &= b - 1) same = K->a[__builtin_ctzll(b)] == a && K->b[__builtin_ctzll(b)] == a;
        if (same) {                                     /* (the same interval for all) */
            int sub = 1;
            for (int w = 0; w < P->w; w++) sub &= (U[w] & ~P->mask[k][a][w]) == 0;
            if (sub) continue;
        }
        for (int w = 0; w < P->w; w++) U[w] = 0;
        for (uint64_t b = keep; b; b &= b - 1) {
            const int i = __builtin_ctzll(b);
            uint64_t any = 0;
            for (int e = K->a[i]; e <= K->b[i]; e++)
                for (int w = 0; w < P->w; w++) any |= set[i][w] & P->mask[k][e][w];
            if (!any) { keep &= ~(1ULL << i); continue; }
            for (int w = 0; w < P->w; w++) {
                uint64_t m = 0;
                for (int e = K->a[i]; e <= K->b[i]; e++) m |= P->mask[k][e][w];
                U[w] |= set[i][w] &= m;
            }
        }
    }
    if (ids)
        for (uint64_t b = keep; b; b &= b - 1) {
            const int i = __builtin_ctzll(b);
            ids[i] = -3;
            if (known != 0x2f) continue;
            if (top) {
                uint8_t c[6] = { cl[0].a[i], cl[1].a[i], cl[2].a[i], cl[3].a[i], 0, cl[5].a[i] };
                if (c[0] != cl[0].b[i] || c[1] != cl[1].b[i] || c[2] != cl[2].b[i] || c[3] != cl[3].b[i] || c[5] != cl[5].b[i]) continue;
                const int id = ssaBiomeOfCell(P->cells, c, 0, NULL);
                if (id >= 0) ids[i] = (int16_t)id;
            } else {
                const float v[6] = { val[0][i], val[1][i], val[2][i], val[3][i], 0, val[5][i] };
                ids[i] = (int16_t)ssaBiomeOfClimates(sb, v, y, coarse, NULL);
            }
        }
    return keep;
}

/* Of the positions `keep` (climate coordinates, as cb_range), those where a biome of bp (the `alive` ones) can
 * be: the climates one after the other, each biome crossed out where its span is missed, then its
 * temperature × humidity squares, then its leaves (without the depth). bn: the biome noise when it is built
 * whole (NULL: env->clazy).
 * ids: not NULL, the biomes themselves at the positions kept (sb: the biome noise, for its spline; y, coarse: see
 * ssaBiomeOfClimates), -3 where the exact sampler has to say. */
static uint64_t cb_biome(SsaEnv *env, const BiomeNoise *bn, const BiomePrune *bp, const CbPlan *P, uint32_t alive, const double *px,
                         const double *pz, int n, uint64_t keep, int64_t *work,
                         const BiomeNoise *sb, int y, int coarse, int16_t *ids)
{
    if (P) return cbp_biome(env, bn, P, alive, px, pz, n, keep, work, sb, y, coarse, ids);
    float val[6][CB_N + 1];
    uint32_t al[CB_N];
    int known = 0;
    for (uint64_t b = keep; b; b &= b - 1) al[__builtin_ctzll(b)] = alive;
    for (int q = 0; q < 5 && keep; q++) {
        CbSpec s;
        const int k = bp->order[q];
        if (!cb_span(bp, alive, k, bn, &s)) continue;
        uint64_t in;
        keep = cb_range(env, &s, px, pz, n, keep, &in, work, val[k], NULL);
        if (val[k][CB_N] == 0) continue;
        known |= 1 << k;
        const float *v = val[k];
        if (alive & (alive - 1))                    /* several biomes: each one's own span */
            for (uint64_t b = keep; b; b &= b - 1) {
                const int i = __builtin_ctzll(b);
                uint32_t a = al[i];
                for (uint32_t c = a; c; c &= c - 1) {
                    const int e = __builtin_ctz(c), *h = bp->b[e]->hull;
                    if (v[i] < (float)h[2 * k] - 2 || v[i] > (float)h[2 * k + 1] + 2) a &= ~(1u << e);
                }
                if (!(al[i] = a)) keep &= ~(1ULL << i);
            }
        if ((known & 3) == 3 && k < 2)
            for (uint64_t b = keep; b; b &= b - 1) {
                const int i = __builtin_ctzll(b);
                const float T = val[0][i], W = val[1][i];
                uint32_t a = al[i];
                for (uint32_t c = a; c; c &= c - 1) {
                    const int e = __builtin_ctz(c);
                    const BiomeLeafInfo *bi = bp->b[e];
                    int j;
                    for (j = 0; j < bi->nth; j++) {
                        const int *r = bi->th[j];
                        if (T >= (float)r[0] - 2 && T <= (float)r[1] + 2 && W >= (float)r[2] - 2 && W <= (float)r[3] + 2) break;
                    }
                    if (j == bi->nth) a &= ~(1u << e);
                }
                if (!(al[i] = a)) keep &= ~(1ULL << i);
            }
    }
    for (uint64_t b = keep; b; b &= b - 1) {
        const int i = __builtin_ctzll(b);
        int ok = 0;
        for (uint32_t c = al[i]; c && !ok; c &= c - 1) {
            const BiomeLeafInfo *bi = bp->b[__builtin_ctz(c)];
            for (int j = 0; j < bi->nlf && !ok; j++) {
                const int *r = bi->lf[j];
                ok = 1;
                for (int k = 0; k < 6 && ok; k++)
                    if ((known >> k) & 1) ok = val[k][i] >= (float)r[2 * k] - 2 && val[k][i] <= (float)r[2 * k + 1] + 2;
            }
        }
        if (!ok) keep &= ~(1ULL << i);
    }
    if (ids && keep) {
        for (int k = 0; k < 6; k++) {
            if (k == NP_DEPTH || ((known >> k) & 1)) continue;
            CbSpec s = { k, -1, 0, -INFINITY, INFINITY, bn ? &bn->climate[k] : NULL, 0, {0}, {0} };
            uint64_t in;
            cb_range(env, &s, px, pz, n, keep, &in, work, val[k], NULL);
            if (val[k][CB_N] != 0) known |= 1 << k;
        }
        for (uint64_t b = keep; b; b &= b - 1) {
            const int i = __builtin_ctzll(b);
            const float v[6] = { val[0][i], val[1][i], val[2][i], val[3][i], 0, val[5][i] };
            ids[i] = known == 0x2f ? (int16_t)ssaBiomeOfClimates(sb, v, y, coarse, NULL) : -3;
        }
    }
    return keep;
}

/* genBiomeNoise3D (biomenoise.c) by tiles of 8 × 8 cells: the climates of the 64 at once, the exact sampler where they
 * are too close to a limit. The climates do not depend on y: read once for all the layers. opt (above 1:4): the
 * search starts from the leaf of the cell before, which only matters where two leaves are equally near (one = 1). */
static int cb_biome_grid(const BiomeNoise *bn, int *out, Range r, int opt)
{
    const SsaBiomeCells *S = ssaBiomeCells(bn->mc);
    if (!S || r.sy < 1) return 0;
    int top = 1;
    for (int k = 0; k < r.sy; k++) top &= ssaBiomeTop(r.y + k);
    if (opt && (!top || r.sy != 1)) return 0;
    static const int K[5] = {NP_TEMPERATURE, NP_HUMIDITY, NP_WEIRDNESS, NP_EROSION, NP_CONTINENTALNESS};
    const int scale = r.scale > 4 ? r.scale / 4 : 1, mid = scale / 2;
    const int64_t layer = (int64_t)r.sx * r.sz;
    int *leaf = NULL;
    if (opt && !(leaf = (int *)malloc(layer * sizeof(int)))) return 0;
    for (int tj = 0; tj < r.sz; tj += 8)
        for (int ti = 0; ti < r.sx; ti += 8) {
            double cx[8], cz[8], PX[CB_N], PZ[CB_N];
            uint64_t act = ~0ULL;
            if (r.sx - ti < 8) act &= 0x0101010101010101ULL * ((1u << (r.sx - ti)) - 1);
            if (r.sz - tj < 8) act &= (1ULL << (8 * (r.sz - tj))) - 1;
            for (int q = 0; q < 8; q++) {
                cx[q] = (double)((int64_t)(r.x + ti + q) * scale + mid); cz[q] = (double)((int64_t)(r.z + tj + q) * scale + mid);
            }
            if (!opt) cb_shift(&bn->climate[NP_SHIFT], cx, cz, 0, PX, PZ);
            float val[6][CB_N + 1]; CbCells cl[6];
            int64_t work = 0; int ok = 1;
            for (int q = 0; q < 5; q++) {
                const int k = K[q];
                CbSpec s = { k, -1, 0, -INFINITY, INFINITY, &bn->climate[k], 0, {0}, {0} };
                uint64_t in;
                if (top) {
                    cl[k].cut = S->cut[k]; cl[k].n = S->n[k];
                    memset(cl[k].a, 255, CB_N);
                    cb_range(NULL, &s, opt ? cx : PX, opt ? cz : PZ, opt ? 0 : 64, act, &in, &work, NULL, &cl[k]);
                    ok &= cl[k].a[0] != 255;
                } else {
                    cb_range(NULL, &s, PX, PZ, 64, act, &in, &work, val[k], NULL);
                    ok &= val[k][CB_N] != 0;
                }
            }
            for (uint64_t b = act; b; b &= b - 1) {
                const int i = __builtin_ctzll(b);
                const int64_t at = (int64_t)(tj + (i >> 3)) * r.sx + ti + (i & 7);
                if (top) {
                    uint8_t c[6]; int id = -1, lf = 0;
                    if (ok && cl[0].a[i] == cl[0].b[i] && cl[1].a[i] == cl[1].b[i] && cl[2].a[i] == cl[2].b[i]
                        && cl[3].a[i] == cl[3].b[i] && cl[5].a[i] == cl[5].b[i]) {
                        for (int k = 0; k < 6; k++) c[k] = k == 4 ? 0 : cl[k].a[i];
                        id = ssaBiomeOfCell(S, c, opt, &lf);
                    }
                    if (opt) { out[at] = id; leaf[at] = id < 0 ? -1 : lf; continue; }
                    if (id < 0) id = sampleBiomeNoise(bn, NULL, r.x + ti + (i & 7), r.y, r.z + tj + (i >> 3), NULL, SAMPLE_SSA_SCATTERED);
                    for (int k = 0; k < r.sy; k++) out[at + k * layer] = id;
                } else {
                    const float v[6] = { val[0][i], val[1][i], val[2][i], val[3][i], 0, val[5][i] };
                    for (int k = 0; k < r.sy; k++) {
                        int id = ok ? ssaBiomeOfClimates(bn, v, r.y + k, 0, NULL) : -3;
                        if (id < 0) id = sampleBiomeNoise(bn, NULL, r.x + ti + (i & 7), r.y + k, r.z + tj + (i >> 3), NULL, SAMPLE_SSA_SCATTERED);
                        out[at + k * layer] = id;
                    }
                }
            }
        }
    if (opt) {
        uint64_t dat = 0;
        for (int64_t i = 0; i < layer; i++) {
            if (leaf[i] >= 0) { dat = (uint64_t)leaf[i]; continue; }
            out[i] = sampleBiomeNoise(bn, NULL, (r.x + (int)(i % r.sx)) * scale + mid, r.y, (r.z + (int)(i / r.sx)) * scale + mid,
                                      &dat, SAMPLE_NO_SHIFT | SAMPLE_SSA_SCATTERED);
        }
        free(leaf);
    }
    return 1;
}
/* ssaBiomeLeaves (biomenoise.h): the biomes around a stronghold (locateBiome) */
static int cb_biome_leaves(const BiomeNoise *bn, int x, int z, int w, int h, int y, int *ids, int *leaves)
{
    if (!ssaBiomeCells(bn->mc) || bn->nptype >= 0) return 0;
    static const int K[5] = {NP_TEMPERATURE, NP_HUMIDITY, NP_WEIRDNESS, NP_EROSION, NP_CONTINENTALNESS};
    for (int tj = 0; tj < h; tj += 8)
        for (int ti = 0; ti < w; ti += 8) {
            double cx[8], cz[8], PX[CB_N], PZ[CB_N];
            float val[6][CB_N + 1];
            uint64_t act = ~0ULL, in; int64_t work = 0;
            if (w - ti < 8) act &= 0x0101010101010101ULL * ((1u << (w - ti)) - 1);
            if (h - tj < 8) act &= (1ULL << (8 * (h - tj))) - 1;
            for (int q = 0; q < 8; q++) { cx[q] = x + ti + q; cz[q] = z + tj + q; }
            cb_shift(&bn->climate[NP_SHIFT], cx, cz, 0, PX, PZ);
            for (int q = 0; q < 5; q++) {
                CbSpec s = { K[q], -1, 0, -INFINITY, INFINITY, &bn->climate[K[q]], 0, {0}, {0} };
                cb_range(NULL, &s, PX, PZ, 64, act, &in, &work, val[K[q]], NULL);
                if (val[K[q]][CB_N] == 0) return 0;
            }
            for (uint64_t b = act; b; b &= b - 1) {
                const int i = __builtin_ctzll(b), at = (tj + (i >> 3)) * w + ti + (i & 7);
                const float v[6] = { val[0][i], val[1][i], val[2][i], val[3][i], 0, val[5][i] };
                leaves[at] = -1;
                ids[at] = ssaBiomeOfClimates(bn, v, y, 0, &leaves[at]);
            }
        }
    return 1;
}

extern int (*ssaBiomeGrid)(const BiomeNoise *bn, int *out, Range r, int opt);

/* mapNether3D (biomenoise.c) by tiles of 8 × 8 cells: temperature and humidity of the 64 at once, the nearest of the
 * 5 biome points; a cell almost as near to two of them is read by getNetherBiome. (The biome does not depend on y.) */
static int cb_nether_grid(const NetherNoise *nn, int *out, Range r)
{
    static const float NP[5][4] = { {0, 0, 0, nether_wastes}, {0, -0.5f, 0, soul_sand_valley}, {0.4f, 0, 0, crimson_forest},
        {0, 0.5f, 0.375f * 0.375f, warped_forest}, {-0.5f, 0, 0.175f * 0.175f, basalt_deltas} };
    const int scale = r.scale / 4;
    const double f = 337.0 / 331.0;
    const int64_t layer = (int64_t)r.sx * r.sz;
    for (int tj = 0; tj < r.sz; tj += 8)
        for (int ti = 0; ti < r.sx; ti += 8) {
            double cx[2][8], cz[2][8];
            float V[2][CB_N], B[CB_N], M[CB_N]; int32_t I[CB_N];
            for (int q = 0; q < 8; q++) {
                cx[0][q] = (double)((int64_t)(r.x + ti + q) * scale); cz[0][q] = (double)((int64_t)(r.z + tj + q) * scale);
                cx[1][q] = cx[0][q] * f; cz[1][q] = cz[0][q] * f;
            }
            memset(V, 0, sizeof V);
            for (int c = 0; c < 2; c++) {
                const DoublePerlinNoise *dp = c ? &nn->humidity : &nn->temperature;
                for (int s = 0; s < 2; s++) {
                    const OctaveNoise *o = s ? &dp->octB : &dp->octA;
                    for (int k = 0; k < o->octcnt; k++) {
                        const PerlinNoise *p = o->octaves + k;
                        cb_tile(p, p->lacunarity, p->amplitude * dp->amplitude, cx[s], cz[s], V[c], 0);
                    }
                }
            }
            for (int i = 0; i < CB_N; i++) { B[i] = 1e30f; M[i] = 1e30f; I[i] = 0; }
            for (int n = 0; n < 5; n++) {
                const float a = NP[n][0], b = NP[n][1], w = NP[n][2];
                for (int i = 0; i < CB_N; i++) {              /* vectorizes */
                    const float dx = a - V[0][i], dy = b - V[1][i], d = dx * dx + dy * dy + w;
                    const int less = d < B[i];
                    const float m = M[i] < d ? M[i] : d;
                    M[i] = less ? B[i] : m; I[i] = less ? n : I[i]; B[i] = less ? d : B[i];
                }
            }
            const int w = r.sx - ti < 8 ? r.sx - ti : 8, h = r.sz - tj < 8 ? r.sz - tj : 8;
            for (int j = 0; j < h; j++)
                for (int i = 0; i < w; i++) {
                    const int q = 8 * j + i;
                    int id = (int)NP[I[q]][3];
                    if (M[q] - B[q] < 5e-4f) id = getNetherBiome(nn, (r.x + ti + i) * scale, r.y, (r.z + tj + j) * scale, NULL);
                    for (int k = 0; k < r.sy; k++) out[k * layer + (int64_t)(tj + j) * r.sx + ti + i] = id;
                }
        }
    return 1;
}
__attribute__((constructor)) static void cb_biome_grid_on(void) { ssaBiomeGrid = cb_biome_grid; ssaBiomeLeaves = cb_biome_leaves; ssaNetherGrid = cb_nether_grid; }
EXPORT void ssa_set_biome_grid(int on)                   /* (tests) */
{
    ssaBiomeGrid = on ? cb_biome_grid : NULL; ssaBiomeLeaves = on ? cb_biome_leaves : NULL; ssaNetherGrid = on ? cb_nether_grid : NULL;
}
#endif  /* __AVX2__ */
#endif
