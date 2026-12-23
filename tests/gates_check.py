"""(22/12, q532) Random trees of conditions (gates, rings of any size, Difference, distance, spirals, NOT)
against an evaluator written apart, in C and in Python, and by whole searches.
    python tests/gates_check.py SEED SECONDS SEARCHES"""
import itertools,math,sys,os,random,threading,copy,time; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import custom_search as cs, cubiomes_wrap as cw
def cond(t,rel,params=None,**k):
    c=dict(type=t,label="",enabled=True,relative=rel,params=params or {},instances=k.pop("inst",1),ignore_ref=False,area_mode=2,radial=0,rmax=0,square_side=0,x1=0,z1=0,x2=0,z2=0); c.update(k); return c
P=["Temperature","Humidity","Continentalness","Erosion","Weirdness"]
def tree(r):
    act=[]
    def leaf(rel,f):
        ox,oz,w=r.randint(-300,300),r.randint(-300,300),r.choice([0,0,64,200])
        k=r.random()
        if k<.4:
            w,h=r.choice([(0,0),(0,0),(6,6),(64,64),(200,90),(40,300)]); wh=r.choice(["height","height"]+P); u=30 if wh=="height" else 2500
            lo=r.choice([None,r.randint(-u,u)]); hi=r.choice([None,None,r.randint(-u,u)]); c=cond("difference",rel,dict(what=wh,stat=r.choice(["mean","min","max"]),range=[None if lo is None else str(lo),None if hi is None else str(hi)]),x1=ox,z1=oz,x2=ox+w,z2=oz+h)
            if r.random()<.3: q=r.choice([5,40,130]); c.update(rmax=q+1,radial=q,area_mode=0,x1=-q,z1=-q,x2=q,z2=q)
            act.append(c); return
        if k<.8:
            hi=r.random()<.5; v=r.randint(-3500,3500); c=cond("climate_minmax",rel,dict(para=r.choice(P),mode=9 if not hi else 6,locate=0 if hi else 1,range=[v,None] if hi else [None,v],nmax=-1,invert=False),x1=ox,z1=oz,x2=ox+w,z2=oz+w)
        else: w=r.choice([500,900]); c=cond(r.choice(["village","ruined_portal"]),rel,dict(variant="any"),x1=ox-w,z1=oz-w,x2=ox+w,z2=oz+w,inst=r.choice([1,1,2]))
        if f: c["from_origin"]=True
        act.append(c)
    def node(rel,d):
        f=rel and r.random()<.35; k=r.random()
        if d>=3 or k<.45 or len(act)>9: leaf(rel,f); return
        if k<.65: c=cond("spiral",rel,dict(step=r.choice([64,128]),step_unit="blocks",grid=r.choice(["world","reference"]),use_gpu=False,places=r.choice([1,2,3,5]),apart=r.choice([0,100,170])),x1=-128,z1=-128,x2=r.choice([64,128]),z2=128)
        elif k<.76: c=cond("distance",rel,dict(min_dist=r.choice([0,100,400]),max_dist=r.choice([0,300,900]),others=r.choice(["compare","middle"])))
        elif k<.84: c=cond("ring",rel,dict(radius=r.choice([0,40,88,150,333]),points=(n:=r.choice([3,5,8,12,16])),min_pass=r.randint(1,n),**(dict(radius_max=r.choice([0,30,100,170,240]),radius_step=r.choice([13,30,50,1000])) if r.random()<.75 else {})))
        elif k<.95: c=cond("logic_or",rel,r.choice([dict(min_pass=r.choice([1,1,2])),dict(mode=r.choice(["any","all","at_least","at_most","exactly","none"]),min_pass=r.randint(1,3))]))
        else: c=cond("logic_not",rel)
        if f: c["from_origin"]=True
        act.append(c); me=len(act)
        for _ in range(r.randint(1,3)): node(me,d+1)
    for _ in range(r.randint(1,2)): node(0,0)
    return act
def spiralpos(c,a):
    st=c["params"]["step"]; g=a if c["params"]["grid"]=="reference" else (0,0)
    import custom_search as q
    return list(q._spiral_positions(a[0]+c["x1"],a[1]+c["z1"],a[0]+c["x2"],a[1]+c["z2"],st,0,a[0],a[1],g[0],g[1]))
LIB=cw.CubiomesLib()
found={}
def clim(seed,mc,para,qx,qz):
    return CN(seed,para,qx,qz)
def CN(seed,para,qx,qz):
    k=(seed,para)
    if k not in _cn:
        if len(_cn)>50: _cn.clear()
        _cn[k]=cw.NoiseMapLib(seed,cw.NOISE_PARAMS[para])
    return float(_cn[k].gen_noise_grid(qx,qz,1,1,4)[0][0])*10000
_cn={}
def oracle(act,seed,mc,memo):
    LIB.setup_and_seed(mc,seed); found.clear()
    kids=lambda i:[j for j,c in enumerate(act) if c["relative"]==i+1]
    def leaf(i,a):
        k=(i,a)
        if k not in memo:
            c=copy.deepcopy(act[i]); c["relative"]=0; c.pop("from_origin",None)
            for q,o in(("x1",a[0]),("x2",a[0]),("z1",a[1]),("z2",a[1])): c[q]+=o
            memo[k]=cs.check_seed([c],seed,mc)[0]
        return memo[k]
    def val(c,x,z):
        k=("v",c["params"]["what"],x>>2,z>>2)
        if k not in memo:
            memo[k]=LIB.approx_height(x>>2<<2,z>>2<<2) if k[1]=="height" else clim(seed,mc,k[1],x>>2,z>>2)
        return memo[k]
    def area(c,x,z):
        if c["rmax"]: w=h=2*(c["rmax"]-1)
        else: w,h=c["x2"]-c["x1"],c["z2"]-c["z1"]
        m=max(w,h); n=1 if m<8 else min(9,m//16+2 if (m//16)%2 else m//16+3)
        off=lambda s:[0] if n==1 else [s*i//(n-1)-s//2 for i in range(n)]
        V=[val(c,x+dx,z+dz) for dz in off(h) for dx in off(w) if not c["rmax"] or dx*dx+dz*dz<=(c["rmax"]-1)**2]
        return dict(mean=sum(V)/len(V),min=min(V),max=max(V))[c["params"]["stat"]]
    def ev(i,a,cen=None):
        c=act[i]
        if c.get("from_origin"): a=(0,0)
        t=c["type"]
        if c.get("from_origin"): cen=None
        if t=="difference":
            ref=cen or a; q=c["params"]["range"]; d=area(c,a[0]+(c["x1"]+c["x2"])//2,a[1]+(c["z1"]+c["z2"])//2)-area(c,*ref)
            return (q[0] is None or d>=float(q[0])) and (q[1] is None or d<=float(q[1]))
        if t=="logic_or":
            K=kids(i); g=sum(ev(j,a,cen) for j in K); k=c["params"]["min_pass"]; m=c["params"].get("mode") or "at_least"
            return not K or dict(any=g>=1,all=g==len(K),at_least=g>=k,at_most=g<=k,exactly=g==k,none=g==0)[m]
        if t=="ring":
            n=c["params"]["points"]; K=kids(i); R0,R1,st=c["params"]["radius"],c["params"].get("radius_max",0),c["params"].get("radius_step",16)
            if not K: return True
            for R in sorted(set(list(range(R0,R1,max(st,math.ceil((R1-R0)/255))))+[R1])) if R1>R0 else [R0]:
                if sum(all(ev(j,(a[0]+int(math.floor(R*math.cos(2*math.pi*q/n)+.5+1e-9)),a[1]+int(math.floor(R*math.sin(2*math.pi*q/n)+.5+1e-9))),a) for j in K) for q in range(n))>=c["params"]["min_pass"]:
                    if i not in found: found[i]=R
                    return True
            return False
        if t=="distance" and c["params"].get("others")=="middle" and len(kids(i))>1: return middle(i,a,cen) is not None
        if t=="distance":
            PL=[places(j,a,cen) for j in kids(i)]
            if any(p==[] for p in PL): return False
            lo,hi=c["params"]["min_dist"],c["params"]["max_dist"]
            for combo in itertools.product(*[p if p else [None] for p in PL]):
                pts=[p for p in combo if p is not None]
                if all(lo<=math.dist(p,q) and (hi==0 or math.dist(p,q)<=hi) for p,q in itertools.combinations(pts,2)): return True
            return False
        if t=="logic_not": return not any(ev(j,a,None if False else cen) for j in kids(i))
        if t=="spiral":
            st=c["params"]["step"]; g=a if c["params"]["grid"]=="reference" else (0,0)
            X=[x for x in range(a[0]+c["x1"],a[0]+c["x2"]+1) if (x-g[0])%st==0]; Z=[z for z in range(a[1]+c["z1"],a[1]+c["z2"]+1) if (z-g[1])%st==0]
            P=spiralpos(c,a); assert sorted(P)==sorted((x,z) for x in X for z in Z)
            acc=[]
            for p in P:
                if any(math.dist(p,q)<c["params"]["apart"] for q in acc): continue
                if all(ev(j,p) for j in kids(i)):
                    acc.append(p)
                    if len(acc)>=c["params"]["places"]: return True
            return False
        return leaf(i,a)
    def middle(i,a,cen):                     # (23/12) where the conditions after the first two pass, halfway
        c=act[i]; K=sorted(kids(i)); A=places(K[0],a,cen); B=places(K[1],a,cen) if A else []
        lo,hi=c["params"]["min_dist"],c["params"]["max_dist"]
        for p in A or []:
            for q in B or []:
                if lo<=math.dist(p,q) and (hi==0 or math.dist(p,q)<=hi):
                    m=((p[0]+q[0])//2,(p[1]+q[1])//2)
                    if all(ev(j,m,cen) for j in K[2:]): return m
        return None
    def places(j,a,cen=None):
        c=act[j]
        if c.get("from_origin"): a=(0,0)
        if c["type"] in("village","ruined_portal") and c["instances"]==1:
            k=copy.deepcopy(c); k["relative"]=0; k.pop("from_origin",None)
            for q,o in(("x1",a[0]),("x2",a[0]),("z1",a[1]),("z2",a[1])): k[q]+=o
            ctx=cs.EvalContext(cw.CubiomesLib(),mc,seed); r=cs._struct_collect(ctx,k,(0,0),maxn=4096,stop_at=4096)[1]
            return [tuple(p) for p in r]
        if not ev(j,a,cen): return []
        if c["type"]=="difference": return [(a[0]+(c["x1"]+c["x2"])//2,a[1]+(c["z1"]+c["z2"])//2)]
        if c["type"]=="distance" and c["params"].get("others")=="middle" and len(kids(j))>1: return [middle(j,a,None if c.get("from_origin") else cen)]
        if c["type"] in("logic_or","logic_not","ring","distance"): return [tuple(a)]
        # one place: read from the engine on the part alone
        sub=[copy.deepcopy(act[j])]; m={j+1:1}
        for q in range(j+1,len(act)):
            if act[q]["relative"] in m: d=copy.deepcopy(act[q]); d["relative"]=m[act[q]["relative"]]; sub.append(d); m[q+1]=len(sub)
        sub[0]["relative"]=0; sub[0].pop("from_origin",None)
        if sub[0]["type"]=="spiral":
            for p in spiralpos(c,a):
                if all(ev(q,p) for q in kids(j)): return [tuple(p)]
        for q,o in(("x1",a[0]),("x2",a[0]),("z1",a[1]),("z2",a[1])): sub[0][q]+=o
        return [tuple(cs.check_seed(sub[:1]+[cond("climate_minmax",1,dict(para="Temperature",mode=6,locate=0,range=[-99999,None],nmax=-1,invert=False))],seed,mc)[3][0])]
    return all(ev(i,(0,0)) for i,c in enumerate(act) if c["relative"]==0)
def main():
    seed0=int(sys.argv[1]); r=random.Random(seed0); n=bad=gated=pyc=pas=anc=0; T=time.time(); mc=28; srch=sbad=0; rg=[0,0]
    while time.time()-T<float(sys.argv[2]):
        act=tree(r)
        if not any(c["type"]=="difference" or c["params"].get("mode") or c["params"].get("radius_max") for c in act): continue
        a2=cs.active_conditions(act); g=any(c.get("from_origin") and c["relative"] for c in a2); gated+=g
        for sd in [r.getrandbits(62) for _ in range(4)]:
            o=oracle(act,sd,mc,{}); res=cs.check_seed(act,sd,mc); n+=1; pas+=o
            if bool(res[0])!=o: bad+=1; print("DIFF",seed0,sd,act); 
            for c,ps in zip(res[1],res[3]):
                if c["type"]=="ring" and res[0] and ps and c.get("_ring"): rg[0]+=1; rg[1]+= len(c["_ring"])!=c["params"]["points"] or sum(q[2] for q in c["_ring"])<c["params"]["min_pass"]
            for c,an in zip(res[1],res[2]): anc+= bool(c.get("from_origin")) and an!=(0,0)
            if n%4==0: 
                p=cs._explain_seed_py(act,sd,mc)[0]; pyc+=p!=o
        if srch<int(sys.argv[3]) and pas:
            st=r.getrandbits(60); N=150; got=[]; cs.evaluate_session(act,st,N,mc,1,threading.Event(),lambda s,*k:got.append(int(s)),lambda *k:None)
            exp=[st+i for i in range(N) if oracle(act,st+i,mc,{})]; srch+=1
            if sorted(got)!=exp: sbad+=1; print("SEARCH DIFF",len(got),len(exp),act)
    print(f"trees+seeds {n}, passing {pas}, with a gated one {gated}, C≠oracle {bad}, Python≠oracle {pyc}, wrong anchors {anc}, searches {srch} different {sbad}, ring reports {rg[0]} wrong {rg[1]}")
if __name__=="__main__": main()
