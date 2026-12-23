"""tools/view3d/build_blocks3d.py — (21/11) the block-state properties for the 3D view, dumped from the game
(tools/view3d/BlockDump.java, run against the 26.2 and 26.3 jars) → loot_tables/blocks3d.json.gz

    python3 build_blocks3d.py blocks262.tsv blocks263.tsv <out.json.gz>
    python3 build_blocks3d.py --add blocks264.tsv world3d_26.4.json.gz <blocks3d.json.gz>     # (22/12) a version's new blocks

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


def add(tsv, world, table):
    """(22/12) the blocks of a newer version that the table hasn't got (the others keep their states); « blocks
    motion » from the version's block tags (26.4: BlockState.blocksMotion is gone)."""
    with gzip.open(table, "rt", encoding="utf-8") as f:
        t = json.load(f)
    with gzip.open(world, "rt", encoding="utf-8") as f:
        motion = set(json.load(f)["block_tags"]["minecraft:blocks_motion_in_heightmap"])
    n = 0
    for name, blk in parse(tsv).items():
        if name in t["blocks"]:
            continue
        blk.pop("order", None)
        blk.setdefault("props", [])
        for st in blk["states"].values():
            st[0] = (st[0] & ~2) | (2 if name in motion else 0)
        t["blocks"][name] = blk
        n += 1
    with gzip.open(table, "wt", encoding="utf-8") as f:
        json.dump(t, f, separators=(",", ":"))
    print(n, "blocks added")


def main():
    if sys.argv[1] == "--add":
        return add(*sys.argv[2:5])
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
