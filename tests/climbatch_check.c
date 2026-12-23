/* climbatch_check.c — (23/12) climbatch.inc.c against the scalar noise.
 *   cells:   the biomes of 8 x 8 tiles (cbp_biome / cb_biome, their ids) = sampleBiomeNoise, none lost
 *   squares: every value inside a square is within the bounds cb_squares gives
 * gcc -O3 -fwrapv -mavx2 -Icubiomes_src tests/climbatch_check.c cubiomes_src/{biomenoise,noise,biomes,util,layers}.c -lm -o /tmp/cbc && /tmp/cbc 1 20000 */
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <limits.h>
#include <stdlib.h>
#include "noise.h"
#include "biomenoise.h"
typedef struct {ClimLazy clazy[8]; uint64_t seed; int large;} SsaEnv;
#define CLIM_PMAX 1.08
#define SHIFT_MAX 9.7
double sampleDoublePerlinScattered(const DoublePerlinNoise*,double,double,double);
#define EXPORT
#include "climbatch.inc.c"
static long cells(unsigned long long s, long N){static SsaEnv e;long n=0,bad=0,unk=0,poss=0;int64_t w=0;
#define RU (s=s*6364136223846793005ULL+1442695040888963407ULL,(double)(s>>11)/9007199254740992.0)
 static BiomeNoise bn;static PerlinNoise oc[6][18];
 for(long it=0;it<N;it++){int mc=it%2?35:22+(int)(RU*15);initBiomeNoise(&bn,mc);bn.nptype=-1;e.seed=s^(s<<17);for(int k=0;k<6;k++)setBiomeSeedPara(&bn.climate[k],oc[k],e.seed,0,k);
  double range=it%3==0?20:it%3==1?3000:30000;double cx[8],cz[8],PX[64],PZ[64];int x0=(int)(RU*range*2-range),z0=(int)(RU*range*2-range),st=it%5==0?8:1;for(int i=0;i<8;i++){cx[i]=x0+i*st;cz[i]=z0+i*st;}
  cb_shift(&bn.climate[4],cx,cz,0,PX,PZ);BiomePrune bp;int y=(int)(RU*90)-10;
  uint64_t bb,bm;ssaTreeBiomes(mc,&bb,&bm);int id[16],q=0;for(int b=0;b<192&&q<6;b++){int in=b<64?(bb>>b)&1:b>=128?(bm>>(b-128))&1:0;if(in&&it%64==0&&RU<.12)id[q++]=b;else if(in&&it%64&&(b%50)==(it%50))id[q++]=b;}if(!q)id[q++]=1;
  if(!setupBiomePrune(&bp,mc,id,q))continue;const CbPlan*P=getenv("NOP")?NULL:cbp_get(&bp,mc);int16_t ids[64];uint64_t keep=cb_biome(&e,0,&bp,P,(1u<<q)-1,PX,PZ,64,~0ULL,&w,&bn,y,0,ids);
  for(int i=0;i<64;i++){int64_t np[6];int r=sampleBiomeNoise(&bn,np,(int)cx[i&7],y,(int)cz[i>>3],0,0);n++;int want=0;for(int k=0;k<q;k++)want|=id[k]==r;
   if(!((keep>>i)&1)){if(want){bad++;printf("LOST mc %d id %d np %ld %ld %ld %ld %ld %ld\n",mc,r,np[0],np[1],np[2],np[3],np[4],np[5]);}continue;}poss++;
   if(ids[i]==-3){unk++;continue;}if(ids[i]!=r){bad++;double px=cx[i&7]+4*sampleDoublePerlinScattered(&bn.climate[4],cx[i&7],0,cz[i>>3]);
     printf("WRONG mc %d y %d is %d got %d np %ld %ld %ld %ld %ld %ld  px err %.2g  val",mc,y,r,ids[i],np[0],np[1],np[2],np[3],np[4],np[5],px-PX[i]);
     float val[65];static const int K[5]={0,1,2,3,5};for(int k=0;k<5;k++){CbSpec S={K[k],-1,0,-INFINITY,INFINITY,0,0,{0},{0}};uint64_t in;cb_range(&e,&S,PX,PZ,64,~0ULL,&in,&w,val,NULL);printf(" %.3f",val[i]);}printf("\n");}}}
 printf("%ld cells, %ld possible, wrong %ld, unsure %ld (%.1f%%)\n",n,poss,bad,unk,100.*unk/(poss+1));
 return bad;}
static long squares(unsigned long long s, long N){static SsaEnv e;long n=0,bad=0;int64_t w=0;double worst=0,width[6]={0};
 static const int K[5]={0,1,2,3,5};
 for(long it=0;it<N;it++){e.seed=s^(s<<17);double cx[8],cz[8];double x0=floor(RU*6000-3000),z0=floor(RU*6000-3000),st=1<<(int)(RU*7),rad=exp(RU*6)*.5;for(int i=0;i<8;i++){cx[i]=x0+i*st;cz[i]=z0+i*st;}
  for(int q=0;q<5;q++){int k=K[q];float lo[64],hi[64];CbSpec S={k,(it&3)?-1:1+(int)(RU*5),0,-INFINITY,INFINITY,0,0,{0},{0}};cb_squares(&e,&S,cx,cz,rad,~0ULL,&w,lo,hi);if(lo[0]!=lo[0])continue;DoublePerlinNoise d;climLazyGet(&e.clazy[k],&d,e.seed,0,k,S.nmax);
   for(int i=0;i<64;i++)for(int r=0;r<6;r++){double a=RU*2-1,b=RU*2-1;if(r<3){a=a<0?-1:1;b=b<0?-1:1;}double v=1e4*sampleDoublePerlinScattered(&d,cx[i&7]+a*rad,0,cz[i>>3]+b*rad);n++;width[k]+=hi[i]-lo[i];
     double x=v<lo[i]?lo[i]-v:v>hi[i]?v-hi[i]:0;if(x>.1){bad++;if(x>worst){worst=x;printf("k %d nmax %d rad %.2f v %.1f bounds %.1f %.1f\n",k,S.nmax,rad,v,lo[i],hi[i]);}}}}}
 printf("%ld points, outside %ld, worst %.2f\n",n,bad,worst);
 return bad;}
int main(int ac,char**av){long s=ac>1?atol(av[1]):1,N=ac>2?atol(av[2]):20000;return cells(s,N)+squares(s,N/4)?1:0;}
