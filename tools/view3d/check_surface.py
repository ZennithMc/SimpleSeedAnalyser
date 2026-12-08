"""World3D surface blocks vs a real server's chunks (natural terrain blocks of the top layers).
    python3 check_surface.py <world dir> <seed> <mc> [n chunks]"""
import os, sys, time, collections
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servercheck"))
import numpy as np
import anvil, world3d as w3

TERRAIN = ("stone", "dirt", "grass_block", "sand", "sandstone", "red_sand", "red_sandstone", "gravel",
           "terracotta", "podzol", "coarse_dirt", "mud", "snow_block", "powder_snow", "calcite",
           "deepslate", "mycelium", "packed_ice", "ice", "bedrock", "water", "lava", "tuff", "dripstone_block",
           "moss_block", "rooted_dirt", "clay", "blue_ice", "smooth_basalt", "mud")
def is_terrain(n):
    n = n.split(":")[-1]
    return n in TERRAIN or n.endswith("_terracotta")

def server_chunk(world, cx, cz):
    c = anvil.chunk(world, cx, cz)
    if c is None or anvil.status(c) not in ("full", "minecraft:full"):
        return None
    arr = np.empty((384, 16, 16), object); arr[:] = "minecraft:air"
    for (x, y, z, n, p) in anvil.blocks(c, [""]):
        arr[y + 64, z & 15, x & 15] = n
    return arr

def main():
    world, seed, mc = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    nmax = int(sys.argv[4]) if len(sys.argv) > 4 else 12
    W = w3.World3D(seed, mc)
    reg = os.path.join(world, "region")
    tot = ok = 0
    diff = collections.Counter()
    done = 0
    t_all = 0.0
    for cx in range(-6, 7):
        for cz in range(-6, 7):
            if done >= nmax: break
            s = server_chunk(world, cx, cz)
            if s is None: continue
            t = time.time(); c = W.chunk(cx, cz); t_all += time.time() - t
            done += 1
            names = np.array(w3.PALETTE.block, object)
            mine = names[c.blocks]
            for z in range(16):
                for x in range(16):
                    col = s[:, z, x]
                    ys = [y for y in range(383, -1, -1) if is_terrain(col[y])]
                    if not ys: continue
                    top = ys[0]
                    for y in range(top, max(top - 8, -1), -1):
                        if not is_terrain(col[y]): continue
                        tot += 1
                        a, b = col[y].split(":")[-1], mine[y, z, x].split(":")[-1]
                        if a == b: ok += 1
                        else: diff[(b, a)] += 1
    print(f"chunks {done}, {t_all / max(1, done) * 1000:.0f} ms/chunk; blocks {tot}, same {ok} ({100.0 * ok / max(1, tot):.2f} %)")
    for (m, s_), n in diff.most_common(15):
        print(f"   SSA {m:16s} server {s_:16s} {n}")


if __name__ == "__main__":
    main()
