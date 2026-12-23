"""tests/old_versions_check.py — (q524) SSA against the real Minecraft, 1.0 → 1.15.2.

    python tests/old_versions_check.py [1.7.10 …]

tests/old_versions/<version>.txt.gz was written by the game's own classes (their biome layers, their
« can this structure start here » methods, and the villages' / End cities' own « valid » flag),
called from Java on the client jar of each version:
    B dim seed x z w h scale ids…      a grid of biomes (run-length: id*n)
    S dim seed name cx cz biome [valid piece]     a structure start
    R dim seed name r                  chunks -r … r were scanned for it
    P seed x z                         the biome search of the world spawn
Everything must be identical.
"""
import glob
import gzip
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import numpy as np                      # noqa: E402

import cubiomes_wrap as cw              # noqa: E402

NAME = {"Pillager_Outpost": "pillager_outpost", "Mansion": "mansion", "Jungle_Pyramid": "jungle_temple",
        "Desert_Pyramid": "desert_pyramid", "Igloo": "igloo", "Shipwreck": "shipwreck", "Swamp_Hut": "swamp_hut",
        "Monument": "monument", "Ocean_Ruin": "ocean_ruin", "Buried_Treasure": "buried_treasure",
        "Village": "village", "EndCity": "end_city", "Fortress": "fortress", "Mineshaft": "mineshaft",
        "Stronghold": "stronghold"}
# the classes that have no name of their own yet (before 1.6)
CLS = {k: v for v, ks in {"Stronghold": "dc wa xq aah ady afv", "Fortress": "ed zx abv zf acv aes",
                          "Mineshaft": "kd ajb alo yy aco ael", "Village": "xn al an abi afc agz",
                          "Temple": "zz adp afm"}.items() for k in ks.split()}
TEMPLE = {2: "Desert_Pyramid", 17: "Desert_Pyramid", 21: "Jungle_Pyramid", 22: "Jungle_Pyramid",
          6: "Swamp_Hut", 12: "Igloo", 30: "Igloo"}


def blocks(lib, mc, dim, x, z, n):
    """The biomes of n × n blocks, as the map shows them."""
    from qtui.biome_area import BiomeArea
    if dim == 1 and mc < 18:                            # the End before 1.15: one biome per chunk
        c = np.frombuffer(lib.gen_biomes_region(x >> 4, z >> 4, n // 16, n // 16, 16, y=64), np.int32)
        return np.repeat(np.repeat(c.reshape(n // 16, n // 16), 16, 0), 16, 1)
    if mc < 18:
        return np.asarray(BiomeArea._ids_old(lib, x, z, n))
    a = BiomeArea.__new__(BiomeArea)
    a.world_key, a.dim = (lib._seed, mc, False), dim
    return np.asarray(BiomeArea._ids_plane(a, lib, x, z, n))


def check(ver):
    mc = 3 + int(re.match(r"1\.(\d+)", ver)[1])
    libs, starts, scans, tot = {}, {}, {}, {}

    def lib(seed, dim):
        if (seed, dim) not in libs:
            libs[seed, dim] = v = cw.make_worker_lib()
            v.setup_and_seed(mc, seed, large_biomes=False, dim=dim)
        return libs[seed, dim]

    def add(key, n, bad):
        t = tot.setdefault(key, [0, 0])
        t[0] += n
        t[1] += bad

    for line in gzip.open(os.path.join(HERE, "old_versions", ver + ".txt.gz"), "rt"):
        p = line.split()
        if p[0] == "B":
            dim, seed, x, z, w, h, s = map(int, p[1:8])
            game = np.array([int(a) for t in p[8:] for a, _, k in [t.partition("*")] for _i in range(int(k or 1))],
                            np.int32).reshape(h, w)
            v = lib(seed, dim)
            got = blocks(v, mc, dim, x, z, w) if s == 1 else np.frombuffer(
                v.gen_biomes_region(x, z, w, h, s, y=64 if dim else 0), np.int32).reshape(h, w)
            add(f"biomes 1:{s} dim {dim}", game.size, int((got != game).sum()))
        elif p[0] == "P":
            add("spawn (biome)", 1, tuple(lib(int(p[1]), 0).get_spawn()) !=
                ((8, 8) if p[2] == "none" else (int(p[2]), int(p[3]))))
        else:
            name = CLS.get(p[3], p[3])
            dim = {"Fortress": -1, "EndCity": 1}.get(name, 0)
            if p[0] == "R":
                r = int(p[4])
                for n in (("Desert_Pyramid", "Jungle_Pyramid") + (("Swamp_Hut",) if mc >= 7 else ()) +
                          (("Igloo",) if mc >= 12 else ())) if name == "Temple" else (name,):
                    scans[dim, int(p[2]), n] = r
            elif not (len(p) > 7 and p[7] == "false"):
                if name == "Temple":
                    name = ("Jungle_Pyramid" if p[6] == "21" else "Desert_Pyramid") if mc == 6 else TEMPLE[int(p[6])]
                starts.setdefault((dim, int(p[2]), name), set()).add((int(p[4]), int(p[5])))
    for (dim, seed, n), r in scans.items():
        game, k, v, b = starts.get((dim, seed, n), set()), NAME[n], lib(seed, dim), r * 16
        if k == "mineshaft":
            pts = v.find_mineshafts(-b, -b, b + 15, b + 15, 100000)
        elif k == "stronghold":
            pts = v.find_strongholds(128)
        else:
            pts = v.find_structures_in_box(cw.ALL_STRUCTURE_TYPES[k], -b, -b, b + 15, b + 15, True, 100000)
        got = {(x >> 4, z >> 4) for x, z in pts}
        got = {c for c in got if max(abs(c[0]), abs(c[1])) <= r}
        add(k, len(game), len(game ^ got))
    bad = sum(t[1] for t in tot.values())
    print(f"{ver:7} {'OK ' if not bad else 'BAD'} " + ", ".join(
        f"{k} {n}" + (f" ({b} wrong)" if b else "") for k, (n, b) in tot.items()))
    return bad


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    vs = sys.argv[1:] or sorted((os.path.basename(f)[:-7] for f in glob.glob(os.path.join(HERE, "old_versions", "*"))),
                                key=lambda v: [int(a) for a in v.split(".")])
    sys.exit(1 if sum(check(v) for v in vs) else 0)
