"""tools/view3d/build_blocks3d.py — (21/11) the block-state properties for the 3D view, dumped from the game
(tools/view3d/BlockDump.java, run against the 26.2 and 26.3 jars) → loot_tables/blocks3d.json.gz

    python3 build_blocks3d.py blocks262.tsv blocks263.tsv <out.json.gz>

Per block: its properties (name, values in game order), its default state, and per state:
flags (1 air, 2 blocks motion, 4 solid, 8 replaceable, 16 fluid, 32 occludes, 64 sturdy top, 128 full collision,
256 solid render, 1024 sturdy bottom, 2048 sturdy side), fluid ('-' / 'water:8' …), light, map colour.
"""
import gzip, json, sys


def parse(path):
    out = {}
    for line in open(path):
        st, fl, fluid, light, col, damp = line.rstrip("\n").split("\t")
        name, _, props = st.partition("[")
        props = props.rstrip("]")
        b = out.setdefault(name, {"order": [], "states": {}})
        kv = [p.split("=", 1) for p in props.split(",")] if props else []
        if not b["order"]:
            b["props"] = [[k, []] for k, _ in kv]
        for i, (k, v) in enumerate(kv):
            if v not in b["props"][i][1]:
                b["props"][i][1].append(v)
        f = int(fl)
        fluid = fluid.replace("minecraft:", "")
        b["states"][props] = [f & ~512, fluid, int(light), int(col), int(damp)]
        if f & 512:
            b["default"] = props
        b["order"].append(props)
    return out


def main():
    a = parse(sys.argv[1])
    b = parse(sys.argv[2])
    for name, blk in b.items():
        if name not in a:
            a[name] = blk
    for blk in a.values():
        blk.pop("order", None)
        blk.setdefault("props", [])
    with gzip.open(sys.argv[3], "wt", encoding="utf-8") as f:
        json.dump({"blocks": a}, f, separators=(",", ":"))


if __name__ == "__main__":
    main()
