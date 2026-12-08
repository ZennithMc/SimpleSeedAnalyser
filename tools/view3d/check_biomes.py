"""World3D vs server, biome by biome (chunks listed by make_check_world.py).
    python3 check_biomes.py <world dir> <chunks.json>"""
import os, sys, json, collections
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servercheck"))
_a = sys.argv
import numpy as np
from check_surface import server_chunk, is_terrain  # noqa
import world3d as w3
world, spec = _a[1], json.load(open(_a[2]))
W = w3.World3D(spec["seed"], spec["mc"])
names = np.array(w3.PALETTE.block, object)
only = _a[3:] or None
gt = go = 0
for b, (cx0, cz0) in spec["biomes"].items():
    if only and b not in only: continue
    tot = ok = 0; diff = collections.Counter(); where = collections.defaultdict(list)
    for cx in (cx0, cx0 + 1):
        for cz in (cz0, cz0 + 1):
            s = server_chunk(world, cx, cz)
            if s is None: continue
            c = W.chunk(cx, cz); names = np.array(w3.PALETTE.block, object); mine = names[c.blocks]
            for z in range(16):
                for x in range(16):
                    col = s[:, z, x]
                    ys = [y for y in range(383, -1, -1) if is_terrain(col[y])]
                    if not ys: continue
                    top = ys[0]
                    for y in range(top, max(top - 8, -1), -1):
                        if not is_terrain(col[y]): continue
                        tot += 1
                        a, m = col[y].split(":")[-1], mine[y, z, x].split(":")[-1]
                        if a == m: ok += 1
                        else:
                            diff[(m, a)] += 1
                            if len(where[(m, a)]) < 2: where[(m, a)].append((cx * 16 + x, y - 64, cz * 16 + z))
    gt += tot; go += ok
    print(f"{b:26s} {tot:6d}  {100.0 * ok / max(1, tot):6.2f} %  " +
          ", ".join(f"{m}->{a}:{n} {where[(m, a)][0]}" for (m, a), n in diff.most_common(4)))
print(f"ALL {gt} {100.0 * go / max(1, gt):.2f} %")
