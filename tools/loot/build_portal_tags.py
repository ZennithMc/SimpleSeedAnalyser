"""tools/loot/build_portal_tags.py — (19/12) adds one version to loot_tables/ruined_portal.json.gz:
the biomes of its has_structure/ruined_portal_<kind> tags (read in its jar, tags resolved) and the
setups of its ruined portal structures (worldgen/structure/ruined_portal*.json: placement, air
pocket probability, mossiness).

    py tools/loot/build_portal_tags.py <client.jar> <cubiomes mc>
"""
import gzip
import json
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KINDS = ("standard", "desert", "jungle", "swamp", "mountain", "ocean", "nether")


def tags(z):
    names = set(z.namelist())
    pre = "data/minecraft/tags/worldgen/biome/"

    def res(t, seen=()):
        p = pre + t + ".json"
        if p not in names:
            return set()
        out = set()
        for v in json.loads(z.read(p))["values"]:
            v = v["id"] if isinstance(v, dict) else v
            if v.startswith("#"):
                t2 = v[1:].split(":", 1)[-1]
                if t2 not in seen:
                    out |= res(t2, seen + (t,))
            else:
                out.add(v.split(":", 1)[-1])
        return out
    return {k: sorted(res("has_structure/ruined_portal_" + k)) for k in KINDS}


def setups(z):
    out = {}
    for k in KINDS:
        n = "ruined_portal" if k == "standard" else "ruined_portal_" + k
        p = "data/minecraft/worldgen/structure/" + n + ".json"
        if p not in z.namelist():
            return None
        s = json.loads(z.read(p))
        out[k] = [[e["placement"], float(e["weight"]), float(e.get("air_pocket_probability", 0.0))]
                  for e in s["setups"]]
    return out


def main(jar, mc):
    p = os.path.join(HERE, "loot_tables", "ruined_portal.json.gz")
    with gzip.open(p, "rt", encoding="utf-8") as f:
        d = json.load(f)
    z = zipfile.ZipFile(jar)
    d["tags"][str(mc)] = tags(z)
    st = setups(z)
    if st is not None:
        d["setups"][str(mc)] = st
    with gzip.open(p, "wt", encoding="utf-8") as f:
        json.dump(d, f, separators=(",", ":"))
    print(mc, {k: len(v) for k, v in d["tags"][str(mc)].items()}, "setups" if st else "no setups")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
