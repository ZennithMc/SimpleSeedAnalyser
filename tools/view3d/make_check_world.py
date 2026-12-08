"""A server world for check_surface.py with many biomes: seed S, a few chunks in each target biome.
    python3 make_check_world.py <server dir (from mkserver.py)> <seed> <mc> <out json>"""
import json, os, shutil, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servercheck"))
import cubiomes_wrap as cw, biome_catalog as bc
src, seed, mc, outj = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
TARGETS = ["badlands", "eroded_badlands", "wooded_badlands", "jagged_peaks", "frozen_peaks", "stony_peaks",
           "snowy_slopes", "grove", "frozen_ocean", "deep_frozen_ocean", "swamp", "mangrove_swamp",
           "cherry_grove", "desert", "mushroom_fields", "windswept_gravelly_hills", "old_growth_pine_taiga",
           "stony_shore", "snowy_beach", "ice_spikes", "windswept_savanna", "dark_forest", "beach", "meadow"]
lib = cw.CubiomesLib(); lib.setup_and_seed(mc, seed)
f = bc._lib_funcs()
name = {i: f.biome2str(mc, i).decode() for i in range(256) if f.biome2str(mc, i)}
found = {}
for r in range(0, 6000, 96):
    for dx in range(-r, r + 1, 96):
        for dz in (-r, r) if abs(dx) != r else range(-r, r + 1, 96):
            b = name.get(lib.get_biome_at(dx, dz, 4, 320))
            if b in TARGETS and b not in found:
                found[b] = (dx >> 4, dz >> 4)
    if len(found) == len(TARGETS): break
print(len(found), "of", len(TARGETS), "biomes:", found)
chunks = sorted({(cx + i, cz + j) for cx, cz in found.values() for i in (0, 1) for j in (0, 1)})
json.dump(dict(seed=seed, mc=mc, biomes=found, chunks=chunks), open(outj, "w"))
