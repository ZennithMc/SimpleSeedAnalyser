"""tests/features118_check.py — (22/12) the 1.18+ dungeons and lava lakes of the C engine (features118.inc.c):
  * dungeons: the same as prefeatures118.py / dungeon_loot.area, chests and loot seeds included;
  * lava lakes: the same as deco.py (the game's own data, checked block by block against servers).
    py tests/features118_check.py [seconds] [random seed]"""
import ctypes as C
import os
import random
import sys
import time

R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, R)
os.environ["SSA_W3_NOVM"] = "1"


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    rnd = random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 1)
    import cubiomes_wrap as cw
    import deco
    import deco_core as dc
    import deco_features as df
    import desert_well
    import dungeon_loot as dl
    import world3d as w3
    L = cw.get_lib()._lib
    assert desert_well.register_terrain(L), "no terrain library"
    for f in (L.ssa_dungeons118, L.ssa_lakes118):
        f.restype = C.c_int
    L.ssa_dungeons118.argtypes = [C.c_int, C.c_uint64, C.c_int, C.c_int, C.c_void_p, C.c_int]
    L.ssa_lakes118.argtypes = [C.c_int, C.c_uint64, C.c_int, C.c_int, C.c_void_p, C.c_void_p]
    got = []
    lake = df.FEATURES["minecraft:lake"]

    def rec(ctx, lv, r, pos, cfg):
        ok = lake(ctx, lv, r, pos, cfg)
        if ok:
            h = 8 if ctx.w.mc >= 33 else 0
            got.append((pos[0] - h, pos[1] - 4, pos[2] - h))
        return ok
    df.FEATURES["minecraft:lake"] = rec
    vs = (22, 23, 24, 25, 26, 27, 28, 29, 32, 33, 34, 35, 36)
    n = [0] * 4
    bad = 0
    end = time.time() + secs
    while time.time() < end:
        mc, seed = rnd.choice(vs), rnd.getrandbits(63)
        X, Z = rnd.randint(-3000, 3000), rnd.randint(-3000, 3000)
        want = {}
        dl._CACHE.clear()
        for d in dl.area(seed, mc, X * 16, Z * 16, X * 16 + 95, Z * 16 + 95):
            want.setdefault((d[0] >> 4, d[2] >> 4), []).append(tuple(d[:6]) + ([tuple(c) for c in d[6]],))
        W = w3.World3D(seed, mc)
        D = deco.Decorator(W)
        blk = {}
        for cx in range(X, X + 6):
            for cz in range(Z, Z + 6):
                b = (C.c_int64 * 210)()
                k = L.ssa_dungeons118(mc, seed, cx, cz, b, 14)
                eng = [tuple(v[:6]) + ([tuple(v[7 + 4 * c:11 + 4 * c]) for c in range(v[6])],)
                       for v in (b[15 * i:15 * i + 15] for i in range(max(0, k)))]
                n[0] += 1
                n[1] += len(eng)
                if k < 0 or eng != want.get((cx, cz), []):
                    bad += 1
                    print("DUNGEON", mc, seed, (cx, cz), eng, want.get((cx, cz)))
                r = dc.JRand()
                ds = r.set_decoration_seed(dc.s64(seed), cx * 16, cz * 16)
                go = []
                for i, ch in ((0, 9), (1, 200)):
                    r.set_feature_seed(ds, i, 1)
                    if r.next_float() < dc.f32(1.0 / ch):
                        go.append(i)
                if not go:
                    continue
                lv = D.level(cx - 1, cz - 1, 3, 3)
                for a in (-1, 0, 1):
                    for c in (-1, 0, 1):
                        q = (cx + a, cz + c)
                        if q not in blk:
                            blk[q] = W.chunk(q[0], q[1], freeze=False).blocks
                        lv.add(q[0], q[1], blk[q].copy())
                lv.center = (cx, cz)
                got.clear()
                for i in go:
                    r.set_feature_seed(ds, i, 1)
                    D.place_placed(lv, r, D.order[1][i], (cx * 16, -64, cz * 16), top=D.order[1][i])
                p = (C.c_int32 * 6)()
                k = L.ssa_lakes118(mc, seed, cx, cz, p, None)
                eng = [tuple(p[3 * i:3 * i + 3]) for i in range(max(0, k))]
                n[2] += 1
                n[3] += len(got)
                if eng != got:
                    bad += 1
                    print("LAKE", mc, seed, (cx, cz), eng, got)
    print(f"dungeons: {n[0]} chunks, {n[1]} found; lava lakes: {n[2]} attempts, {n[3]} lakes; bad {bad}")
    return bad


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
