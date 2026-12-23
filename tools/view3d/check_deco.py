"""World3D + decoration vs a server's chunks, biome by biome (chunks from make_check_world.py, 4x4 generated).
    python3 check_deco.py <world dir> <chunks.json> <mc> [biome …]"""
import os, sys, json, time, collections
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servercheck"))
import numpy as np
import anvil


_RENAMED = {"minecraft:grass": "minecraft:short_grass",          # 1.20.3
            "minecraft:chain": "minecraft:iron_chain"}         # (28/11) 1.21.9


def server_chunk(world, cx, cz):
    """The saved chunk's block names [y, z, x]; (27/11) as generated: flowing fluids (their ticks ran while the
    server kept the chunk loaded) count as air, bubble columns as water."""
    c = anvil.chunk(world, cx, cz)
    if c is None or anvil.status(c) not in ("full", "minecraft:full"):
        return None
    arr = np.empty((384, 16, 16), object)
    arr[:] = "minecraft:air"
    for (x, y, z, n, p) in anvil.blocks(c, [""]):
        n = _RENAMED.get(n, n)                   # (28/11) older versions' names
        if n in ("minecraft:water", "minecraft:lava") and p.get("level", "0") != "0":
            n = "minecraft:air"
        elif n == "minecraft:bubble_column":
            n = "minecraft:water"
        arr[y + 64, z & 15, x & 15] = n
    return arr
import world3d as w3, deco
from blocks3d import PALETTE as P

world, spec, mc = sys.argv[1], json.load(open(sys.argv[2])), int(sys.argv[3])
only = sys.argv[4:] or None
W = w3.World3D(spec["seed"], mc)
D = deco.Decorator(W)
if os.environ.get("STRUCT_JAR"):                 # (27/11) + the structures (struct3d), templates from this jar
    import struct3d
    W.structures = D.structures = struct3d.StructWorld(spec["seed"], mc, os.environ["STRUCT_JAR"])
gt = go = 0
for b, (cx0, cz0) in spec["biomes"].items():
    if only and b not in only: continue
    M = int(os.environ.get("MARGIN", "1"))
    N = int(os.environ.get("SIZE", "2"))               # (27/11) compared: N × N chunks from (cx0, cz0)
    lv = D.level(cx0 - 1 - M, cz0 - 1 - M, N + 2 * M + 2, N + 2 * M + 2)
    t0 = time.time()
    for cx in range(cx0 - 1 - M, cx0 + N + 1 + M):
        for cz in range(cz0 - 1 - M, cz0 + N + 1 + M):
            lv.add(cx, cz, W.chunk(cx, cz, freeze=False).blocks.copy())
    t1 = time.time()
    order = [(cx, cz) for cx in range(cx0 - M, cx0 + N + M) for cz in range(cz0 - M, cz0 + N + M)]
    if os.environ.get("ORDER") == "zx":
        order = [(cx, cz) for cz in range(cz0 - M, cz0 + N + M) for cx in range(cx0 - M, cx0 + N + M)]
    elif os.environ.get("ORDER") == "rev":
        order = order[::-1]
    elif os.environ.get("ORDER", "").startswith("log:"):        # the server's own order (tools: decoagent)
        logp = os.environ["ORDER"][4:]
        seen, lo = set(), []
        for line in open(logp):
            f = line.split()
            if f[0] != "E":
                continue
            ca, cb = line.split("[", 1)[1].split("]", 1)[0].split(",")
            c = (int(ca), int(cb))
            if c not in seen:
                seen.add(c)
                lo.append(c)
        allw = {(cx, cz) for cx in range(cx0 - M, cx0 + N + M) for cz in range(cz0 - M, cz0 + N + M)}
        order = [c for c in lo if c in allw]
    elif os.environ.get("ORDER") == "cheb":
        order.sort(key=lambda c: max(abs(c[0] - (cx0 - 1)), abs(c[1] - (cz0 - 1))))
    elif os.environ.get("ORDER") == "chebc":
        order.sort(key=lambda c: max(abs(c[0] - cx0 - 0.5), abs(c[1] - cz0 - 0.5)))
    elif os.environ.get("ORDER") == "euc":
        order.sort(key=lambda c: (c[0] - cx0 + 1) ** 2 + (c[1] - cz0 + 1) ** 2)
    for cx, cz in order:
        D.decorate(lv, cx, cz)
    t2 = time.time()
    tot = ok = 0; diff = collections.Counter(); where = {}
    names = None
    for cx in range(cx0, cx0 + N):
        for cz in range(cz0, cz0 + N):
            s = server_chunk(world, cx, cz)
            if s is None: continue
            names = np.array(P.block, object)
            ids = lv.chunks[(cx, cz)]
            mine = names[ids]
            flow = np.array([(P.fluid[i] != 0 and not P.fluid_src[i] and "level=0" not in P.names[i])
                             for i in range(len(P.names))], bool)[ids]
            mine = np.where(flow, "minecraft:air", mine)          # (27/11) flowing fluids: as the server's
            sv = np.vectorize(lambda n: n if n != "minecraft:cave_air" else "minecraft:air")(s)
            mine = np.where(mine == "minecraft:cave_air", "minecraft:air", mine)
            nonair = (sv != "minecraft:air") | (mine != "minecraft:air")
            ys = np.nonzero(nonair.any(axis=(1, 2)))[0]
            surf = W.chunk(cx, cz).height.min() + 64
            lo = 0 if os.environ.get("FULL") else max(0, surf - 12)
            for y in range(lo, 384):
                a, m = sv[y], mine[y]
                msk = (a != "minecraft:air") | (m != "minecraft:air")
                tot += int(msk.sum()); eq = msk & (a == m); ok += int(eq.sum())
                for zz, xx in zip(*np.nonzero(msk & (a != m))):
                    k = (m[zz, xx].split(":")[1], a[zz, xx].split(":")[1]); diff[k] += 1
                    if os.environ.get("ALL"):              # (22/12) every block that differs
                        print("  ", cx * 16 + int(xx), y - 64, cz * 16 + int(zz), *k)
                    where.setdefault(k, (cx * 16 + xx, y - 64, cz * 16 + zz))
    gt += tot; go += ok
    print(f"{b:24s} {tot:6d} {100.0 * ok / max(1, tot):6.2f}%  terrain {t1 - t0:.1f}s deco {t2 - t1:.1f}s  " +
          ", ".join(f"{m}->{a}:{n}{where[(m, a)]}" for (m, a), n in diff.most_common(int(os.environ.get("TOP", "6")))), flush=True)
print(f"ALL {gt} {100.0 * go / max(1, gt):.2f}%")
print("missing:", sorted(D.missing))
