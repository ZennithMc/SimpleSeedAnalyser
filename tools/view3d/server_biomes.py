"""The quart biomes stored in a server chunk (sections' biome palettes): {(qx, qy, qz): name}."""
import math, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servercheck"))
import anvil


def chunk_biomes(world, cx, cz):
    c = anvil.chunk(world, cx, cz)
    out = {}
    if c is None:
        return out
    for sec in c["sections"]:
        sy = sec["Y"]
        b = sec.get("biomes")
        if not b:
            continue
        pal = [str(p) for p in b["palette"]]
        data = b.get("data")
        if data is None or len(pal) == 1:
            vals = [0] * 64
        else:
            bits = max(1, math.ceil(math.log2(len(pal))))
            per = 64 // bits
            vals = []
            for i in range(64):
                w = int(data[i // per]) & ((1 << 64) - 1)
                vals.append((w >> ((i % per) * bits)) & ((1 << bits) - 1))
        for i, v in enumerate(vals):
            x, z, y = i & 3, (i >> 2) & 3, i >> 4
            out[(cx * 4 + x, sy * 4 + y, cz * 4 + z)] = pal[v]
    return out
