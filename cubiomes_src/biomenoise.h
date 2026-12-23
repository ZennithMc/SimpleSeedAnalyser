#ifndef BIOMENOISE_H_
#define BIOMENOISE_H_

#include "noise.h"
#include "layers.h"


STRUCT(Range)
{
    // Defines an area or volume for the biome generation. It is given by a
    // position, size and scaling in the horizontal axes, and an optional
    // vertical range. The vertical scaling is equal to 1:1 iff scale == 1,
    // and 1:4 (default biome scale) in all other cases!
    //
    // @scale:  Horizontal scale factor, should be one of 1, 4, 16, 64, or 256
    //          additionally a value of zero bypasses scaling and expects a
    //          manual generation entry layer.
    // @x,z:    Horizontal position, i.e. coordinates of north-west corner.
    // @sx,sz:  Horizontal size (width and height for 2D), should be positive.
    // @y       Vertical position, 1:1 iff scale==1, 1:4 otherwise.
    // @sy      Vertical size. Values <= 0 are treated equivalent to 1.
    //
    // Volumes generated with a range are generally indexed as:
    //  out [ i_y*sx*sz + i_z*sx + i_x ]
    // where i_x, i_y, i_z are indecies in their respective directions.
    //
    // EXAMPLES
    // Area at normal biome scale (1:4):
    //  Range r_2d = {4, x,z, sx,sz};
    // (C99 syntax allows ommission of the trailing zero-initialization.)
    //
    // Area at block scale (1:1) at sea level:
    //  Range r_surf = {1, x,z, sx,sz, 63};
    // (Block level scale uses voronoi sampling with 1:1 vertical scaling.)
    //
    // Area at chunk scale (1:16) near sea level:
    //  Range r_surf16 = {16, x,z, sx,sz, 15};
    // (Note that the vertical scaling is always 1:4 for non-voronoi scales.)
    //
    // Volume at scale (1:4):
    //  Range r_vol = {4, x,z, sx,sz, y,sy};

    int scale;
    int x, z, sx, sz;
    int y, sy;
};


// Nether biome generator 1.16+
STRUCT(NetherNoise)
{   // altitude and wierdness don't affect nether biomes
    // and the weight is a 5th noise parameter which is constant
    DoublePerlinNoise temperature;
    DoublePerlinNoise humidity;
    PerlinNoise oct[8]; // buffer for octaves in double perlin noise
};

// End biome generator 1.9+
STRUCT(EndNoise)
{
    PerlinNoise perlin;
    int mc;
};

STRUCT(SurfaceNoise)
{
    double xzScale, yScale;
    double xzFactor, yFactor;
    OctaveNoise octmin;
    OctaveNoise octmax;
    OctaveNoise octmain;
    OctaveNoise octsurf;
    OctaveNoise octdepth;
    PerlinNoise oct[16+16+8+4+16];
};

STRUCT(SurfaceNoiseBeta)
{
    OctaveNoise octmin;
    OctaveNoise octmax;
    OctaveNoise octmain;
    OctaveNoise octcontA;
    OctaveNoise octcontB;
    PerlinNoise oct[16+16+8+10+16];
};

STRUCT(SeaLevelColumnNoiseBeta)
{
    double contASample;
    double contBSample;
    double minSample[2];
    double maxSample[2];
    double mainSample[2];
};

STRUCT(Spline)
{
    int len, typ;
    float loc[12];
    float der[12];
    Spline *val[12];
};

STRUCT(FixSpline)
{
    int len;
    float val;
};

STRUCT(SplineStack)
{   // the stack size here is just sufficient for overworld generation
    Spline stack[42];
    FixSpline fstack[151];
    int len, flen;
};


enum
{
    NP_TEMPERATURE      = 0,
    NP_HUMIDITY         = 1,
    NP_CONTINENTALNESS  = 2,
    NP_EROSION          = 3,
    NP_SHIFT            = 4, NP_DEPTH = NP_SHIFT, // not a real climate
    NP_WEIRDNESS        = 5,
    NP_MAX
};
// Overworld biome generator for 1.18+
STRUCT(BiomeNoise)
{
    DoublePerlinNoise climate[NP_MAX];
    PerlinNoise oct[2*23]; // buffer for octaves in double perlin noise
    Spline *sp;
    SplineStack ss;
    int nptype;
    int mc;
};
// Overworld biome generator for pre-Beta 1.8
STRUCT(BiomeNoiseBeta)
{
    OctaveNoise climate[3];
    PerlinNoise oct[10];
    int nptype;
    int mc;
};


STRUCT(BiomeTree)
{
    const uint32_t *steps;
    const int32_t  *param;
    const uint64_t *nodes;
    uint32_t order;
    uint32_t len;
};

#ifdef __cplusplus
extern "C"
{
#endif

//==============================================================================
// Noise
//==============================================================================

void initSurfaceNoise(SurfaceNoise *sn, int dim, uint64_t seed);
void initSurfaceNoiseBeta(SurfaceNoiseBeta *snb, uint64_t seed);
double sampleSurfaceNoise(const SurfaceNoise *sn, int x, int y, int z);
double sampleSurfaceNoiseBetween(const SurfaceNoise *sn, int x, int y, int z,
    double noiseMin, double noiseMax);


//==============================================================================
// End (1.9+), Nether (1.16+) and Overworld (1.18+) Biome Noise Generation
//==============================================================================

/**
 * Nether biomes are 3D, and generated at scale 1:4. Use voronoiAccess3D() to
 * convert coordinates at 1:1 scale to their 1:4 access. Biome checks for
 * structures are generally done at y=0.
 *
 * The function getNetherBiome() determines the nether biome at a given
 * coordinate at scale 1:4. The parameter 'ndel' is an output noise delta for
 * optimization purposes and can be ignored (nullable).
 *
 * Use mapNether2D() to get a 2D area of nether biomes at y=0, scale 1:4.
 *
 * The mapNether3D() function attempts to optimize the generation of a volume
 * at scale 1:4. The output is indexed as:
 * out[i_y*(r.sx*r.sz) + i_z*r.sx + i_x].
 * If the optimization parameter 'confidence' has a value less than 1.0, the
 * generation will generally be faster, but can yield incorrect results in some
 * circumstances.
 *
 * The output buffer for the map-functions need only be of sufficient size to
 * hold the generated area (i.e. w*h or r.sx*r.sy*r.sz).
 */
void setNetherSeed(NetherNoise *nn, uint64_t seed);
int getNetherBiome(const NetherNoise *nn, int x, int y, int z, float *ndel);
int mapNether2D(const NetherNoise *nn, int *out, int x, int z, int w, int h);
int mapNether3D(const NetherNoise *nn, int *out, Range r, float confidence);
/**
 * The scaled Nether generation supports scales 1, 4, 16, 64, and 256.
 * It is similar to mapNether3D(), but applies voronoi zoom if necessary, and
 * fills the output buffer with nether_wastes for versions older than 1.16.
 */
int genNetherScaled(const NetherNoise *nn, int *out, Range r, int mc, uint64_t sha);

/**
 * End biome generation is based on simplex noise and varies only at a 1:16
 * chunk scale which can be generated with mapEndBiome(). The function mapEnd()
 * is a variation which also scales this up on a regular grid to 1:4. The final
 * access at a 1:1 scale uses voronoi.
 */
void setEndSeed(EndNoise *en, int mc, uint64_t seed);
int mapEndBiome(const EndNoise *en, int *out, int x, int z, int w, int h);
int mapEnd(const EndNoise *en, int *out, int x, int z, int w, int h);
int getEndSurfaceHeight(int mc, uint64_t seed, int x, int z);
int mapEndSurfaceHeight(float *y, const EndNoise *en, const SurfaceNoise *sn,
    int x, int z, int w, int h, int scale, int ymin);

/**
 * The scaled End generation supports scales 1, 4, 16, and 64.
 * The End biomes are usually 2D, but in 1.15+ there is 3D voronoi noise, which
 * is controlled by the 'sha' hash of the seed. For scales higher than 1:1, and
 * versions up to 1.14, 'sha' is ignored.
 */
int genEndScaled(const EndNoise *en, int *out, Range r, int mc, uint64_t sha);

/**
 * In 1.18 the Overworld uses a new noise map system for the biome generation.
 * The random number generation also has updated to a Xiroshiro128 algorithm.
 * The scale is 1:4, and is sampled at each point individually as there is
 * currently not much benefit from generating a volume as a whole.
 *
 * The 1.18 End generation remains similar to 1.17 and does NOT use the
 * biome noise.
 */
enum {
    SAMPLE_NO_SHIFT = 0x1,  // skip local distortions
    SAMPLE_NO_DEPTH = 0x2,  // skip depth sampling for vertical biomes
    SAMPLE_NO_BIOME = 0x4,  // do not apply climate noise to biome mapping
    SAMPLE_SSA_SCATTERED = 0x100, // SSA: sampleBiomeNoisePruned / sampleBiomeNoise, scattered Perlin (same values)
};
void initBiomeNoise(BiomeNoise *bn, int mc);
void setBiomeSeed(BiomeNoise *bn, uint64_t seed, int large);
void setBetaBiomeSeed(BiomeNoiseBeta *bnb, uint64_t seed);
int sampleBiomeNoise(const BiomeNoise *bn, int64_t *np, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags);
int sampleBiomeNoiseBeta(const BiomeNoiseBeta *bnb, int64_t *np, double *nv,
    int x, int z);
/* SSA (p93): one climate noise (T, H, C, E, W or shift) whose octaves are
 * initialised on demand and shared by every octave count: climLazyGet fills
 * 'view' with the noise setClimateParaSeed(bn, seed, large, nptype, nmax)
 * would put in bn->climate[nptype] (same octaves, same sums), initialising
 * only the octaves not yet built for this seed. Zero-initialise before use. */
typedef struct {
    uint64_t seed;
    int large, nptype, valid;
    uint64_t xloA, xhiA, xloB, xhiB;
    const double *amp;
    int omin, len, tot, haveA, haveB;
    int idx[9];
    double amplitude;
    PerlinNoise octA[9], octB[9];
} ClimLazy;
int climLazyGet(ClimLazy *cl, DoublePerlinNoise *view, uint64_t seed,
    int large, int nptype, int nmax);

/* ── SSA (p92): exact climate pruning for the 1.18+ overworld ────────────────
 * getBiomeLeafLimits: the leaves of the climate tree that give 'biome', with,
 * for each of them and each parameter (T,H,C,E,D,W), an interval outside of
 * which the leaf can never be the nearest one: some other leaf, at least as
 * close in every other parameter, is then strictly closer. Writes at most
 * 'max' leaves; returns their number, or -1 (unsupported / too many).
 *
 * getBiomeLeafInfo: the same, reduced (hull, unique T×H rectangles, unique
 * rows), computed once per (mc, biome) and shared by all threads.
 *
 * sampleBiomeNoisePruned: sampleBiomeNoise(bn, NULL, x, y, z, dat, flags)
 * computing the climate parameters cheapest first; returns -2 as soon as they
 * prove that none of the 'alive' candidates of 'bp' can be the result, else
 * exactly the biome sampleBiomeNoise would return. */
int getBiomeLeafLimits(int mc, int biome, int (*out)[12], int max);
int getBiomeLeafBoxes(int mc, int biome, int (*out)[12], int max);   /* SSA 19/10 */

typedef struct {
    int hull[12];
    int nth, nlf;
    const int (*th)[4];     /* T lo,hi, H lo,hi */
    const int (*lf)[12];
} BiomeLeafInfo;
const BiomeLeafInfo *getBiomeLeafInfo(int mc, int biome);

#define BPRUNE_MAX 16
typedef struct {
    int n;
    const BiomeLeafInfo *b[BPRUNE_MAX];
    int order[5];           /* T,H,W,E,C sampling order, most selective first */
} BiomePrune;
/* fills bp for the listed biomes; returns 0 when pruning is not possible */
int setupBiomePrune(BiomePrune *bp, int mc, const int *ids, int n);
int sampleBiomeNoisePruned(const BiomeNoise *bn, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags, const BiomePrune *bp, uint32_t alive);
/* SSA (bio): sampleBiomeNoisePruned with the noises of bn built on demand
 * (need(ctx, k) before climate[k] is read); setBiomeSeedPara builds one of them
 * exactly as setBiomeSeed does. */
int sampleBiomeNoisePrunedLz(const BiomeNoise *bn, int x, int y, int z,
    uint64_t *dat, uint32_t sample_flags, const BiomePrune *bp, uint32_t alive,
    void (*need)(void *, int), void *ctx);
/* SSA (23/12): the table of the climate tree (biomenoise.c, BiomeTab). cut[k]: the limits that cut climate k
 * (T, H, C, E, ·, W, ×10000) into its n[k] + 1 intervals. ssaBiomeOfCell: the biome of the cell of intervals
 * idx at depth 0 — far above the ground (ssaBiomeTop): whatever the depth — or -1: the tree must be searched;
 * one: also -1 where two leaves hold the cell (a tie: the search depends on where it starts);
 * leaf: not NULL, the leaf (climateToBiome's *dat). */
typedef struct { int mc, n[6]; float cut[6][48]; const void *tab, *tree; } SsaBiomeCells;
const SsaBiomeCells *ssaBiomeCells(int mc);                     /* NULL: no table */
int ssaBiomeOfCell(const SsaBiomeCells *B, const uint8_t idx[6], int one, int *leaf);
static inline int ssaBiomeTop(int y) { return y >= 62; }        /* (quart height: the depth, 1 - y/32 - 83/160 + 0.015 + a spline of 1.5 at most, is below 0.06: depth 0 is nearer than the caves, 0.2 and more) */
/* SSA (23/12): the biome of climates known to 0.05 (×10000), or -3: not precise enough to tell */
int ssaBiomeOfClimates(const BiomeNoise *bn, const float v[6], int y, int coarse, int *only);
/* SSA (23/12): ids[j*w + i] and the leaves (climateToBiome's *dat) of the 1:4 cells (x + i, y, z + j), -3 where they
 * depend on the cell before or where the exact sampler has to say. NULL: not there. 0: cannot. */
extern int (*ssaBiomeLeaves)(const BiomeNoise *bn, int x, int z, int w, int h, int y, int *ids, int *leaves);
/* SSA (23/12): mapNether3D by tiles of 8 x 8 cells (scale >= 4); NULL: not there */
extern int (*ssaNetherGrid)(const NetherNoise *nn, int *out, Range r);
int setBiomeSeedPara(DoublePerlinNoise *dpn, PerlinNoise *oct, uint64_t seed,
    int large, int nptype);
/* SSA (bio): bounds of sampleDoublePerlin(dp, x, y, z) over a box (exact
 * interval arithmetic, see biomenoise.c), and the candidates of bp that can be
 * where the climates (×10000, k = T,H,C,E,D,W; 'known' bits) are in [lo, hi]. */
void ssaDoublePerlinBound(const DoublePerlinNoise *dp, double x0, double x1,
    double y0, double y1, double z0, double z1, double *lo, double *hi);
uint32_t ssaPruneBox(const BiomePrune *bp, uint32_t alive, const double *lo,
    const double *hi, int known);
int ssaTreeBiomes(int mc, uint64_t *b, uint64_t *m);
/* SSA (26.4): a 1.18+ overworld chunk holds the biomes of quart y -16 .. 79 only
 * (ChunkAccess.getNoiseBiome clamps the quart y): the Voronoi cell a block of
 * y -64 / -63 (or 318 / 319) reads is taken there, one quart in. */
static inline int ssaClampQuartY118(int y4) { return y4 < -16 ? -16 : y4 > 79 ? 79 : y4; }
/* SSA (26.4): getBiomeParaLimits for a biome its tables lack (26.2+: the
 * hull of getBiomeLeafInfo, or no limit), same layout (id at [-1]); NULL when
 * the tree of mc does not give that biome. */
const int *ssaTreeParaLimits(int mc, int biome);
double approxSurfaceBeta(const BiomeNoiseBeta *bnb, const SurfaceNoiseBeta *snb,
    int x, int z); // doesn't really work yet

/**
 * (Alpha 1.2 - Beta 1.7) 
 * Temperature and humidity values to biome.
 */
int getOldBetaBiome(float t, float h);

/**
 * Uses the global biome tree definitions (see tables/btreeXX.h)
 * to map a noise point (i.e. climate) to the corresponding overworld biome.
 */
int climateToBiome(int mc, const uint64_t np[6], uint64_t *dat);

/**
 * Initialize BiomeNoise for only a single climate parameter.
 * If nptype == NP_DEPTH, the value is sampled at y=0. Note that this value
 * changes linearly with the height (i.e. -= y/128).
 * A maximum of nmax octaves is set, initializing only the most contributing
 * octaves up to that point. Use -1 for a full initialization.
 */
void setClimateParaSeed(BiomeNoise *bn, uint64_t seed, int large, int nptype, int nmax);
double sampleClimatePara(const BiomeNoise *bn, int64_t *np, double x, double z);

/**
 * Currently, in 1.18, we have to generate biomes one chunk at a time to get an
 * accurate mapping of the biomes in the level storage, as there is no longer a
 * unique mapping from noise points to biomes (MC-241546). Note that the results
 * from this are not suitable for chunk population/structure generation.
 * The output is in the form out[x][y][z] for the 64 biome points in the chunk
 * section. The coordinates {cx,cy,cz} are all at scale 1:16 and the 'dat'
 * argument should be the previous noise sampling and can be left NULL.
 */
void genBiomeNoiseChunkSection(const BiomeNoise *bn, int out[4][4][4],
    int cx, int cy, int cz, uint64_t *dat);

/**
 * The scaled biome noise generation applies for the Overworld version 1.18+.
 * The 'sha' hash of the seed is only required for voronoi at scale 1:1.
 * A scale of zero is interpreted as the default 1:4 scale.
 */
int genBiomeNoiseScaled(const BiomeNoise *bn, int *out, Range r, uint64_t sha);

/**
 * Generates the biomes for Beta 1.7, the surface noise is optional and enables
 * ocean mapping in areas that fall below the sea level.
 */
int genBiomeNoiseBetaScaled(const BiomeNoiseBeta *bnb, const SurfaceNoiseBeta *snb,
    int *out, Range r);


int getBiomeDepthAndScale(int id, double *depth, double *scale, int *grass);

// Gets the range in the parent/source layer which may be accessed by voronoi.
Range getVoronoiSrcRange(Range r);


#ifdef __cplusplus
}
#endif

#endif /* BIOMENOISE_H_ */



