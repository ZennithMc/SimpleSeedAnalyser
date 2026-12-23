"""tools/view3d/build_struct3d_data.py — (28/11) the structures of each version for the 3D view, from the game's
data generator (as build_world3d_data.py):

    python3 build_struct3d_data.py <datagen root> <out file loot_tables/structures3d.json.gz>

Per version:
  "steps":     {step: [[structure names], …]} in the order ChunkGenerator.applyBiomeDecoration gives them their
               feature seed index (one index per group):
                 1.18.2   Registry.STRUCTURE_FEATURE order, one group per StructureFeature (its configured
                          features together), StructureFeature.STEP;
                 1.19.2   BuiltinStructures / Structures.bootstrap order (the world's registry is a copy of the
                          built-in one: RegistryAccess.builtinCopy, resources override in place);
                 1.19.3+  the registry is loaded from the data pack: resource order (alphabetical).
  "structure": {name: the structure's JSON without spawn_overrides} (1.18.2: 1.19.2's, which Mojang made
               reproduce 1.18's hard-coded configs, restricted to 1.18.2's structures);
  "biome_tags": {tag: values} of data/minecraft/tags/worldgen/biome (the has_structure/… tags);
  "processor_list": {name: JSON} (fossils, jigsaw pieces: 1.18.2 / 1.19.2 jars have none).
The jar the 3D view reads the templates from may be another version (the nearest installed): these keep the
order and the settings of the version shown.
"""
import glob
import gzip
import json
import os
import sys

VERSIONS = ("1.18.2", "1.19.2", "1.19.4", "1.20.6", "1.21.1", "1.21.3", "1.21.4", "1.21.5", "1.21.11",
            "26.1", "26.2", "26.3", "26.4")

# 1.18.2: Registry.STRUCTURE_FEATURE (reports/registries.json order) and StructureFeature.STEP
_STEP_118 = {"pillager_outpost": "surface_structures", "mineshaft": "underground_structures",
             "mansion": "surface_structures", "jungle_pyramid": "surface_structures",
             "desert_pyramid": "surface_structures", "igloo": "surface_structures",
             "ruined_portal": "surface_structures", "shipwreck": "surface_structures",
             "swamp_hut": "surface_structures", "stronghold": "strongholds", "monument": "surface_structures",
             "ocean_ruin": "surface_structures", "fortress": "underground_decoration",
             "endcity": "surface_structures", "buried_treasure": "underground_structures",
             "village": "surface_structures", "nether_fossil": "underground_decoration",
             "bastion_remnant": "surface_structures"}
# 1.19.2: BuiltinStructures (bytecode: its <clinit> keys, the same order as Structures.bootstrap's registrations)
_ORDER_119 = ("pillager_outpost", "mineshaft", "mineshaft_mesa", "mansion", "jungle_pyramid", "desert_pyramid",
              "igloo", "shipwreck", "shipwreck_beached", "swamp_hut", "stronghold", "monument", "ocean_ruin_cold",
              "ocean_ruin_warm", "fortress", "nether_fossil", "end_city", "buried_treasure", "bastion_remnant",
              "village_plains", "village_desert", "village_savanna", "village_snowy", "village_taiga",
              "ruined_portal", "ruined_portal_desert", "ruined_portal_jungle", "ruined_portal_swamp",
              "ruined_portal_mountain", "ruined_portal_ocean", "ruined_portal_nether", "ancient_city")


def _load(d):
    out = {}
    for p in sorted(glob.glob(os.path.join(d, "*.json"))):
        with open(p) as f:
            out[os.path.basename(p)[:-5]] = json.load(f)
    return out


def _tags(root):
    d = os.path.join(root, "data/minecraft/tags/worldgen/biome")
    out = {}
    for p in glob.glob(os.path.join(d, "**", "*.json"), recursive=True):
        with open(p) as f:
            out["minecraft:" + os.path.relpath(p, d)[:-5].replace(os.sep, "/")] = json.load(f).get("values", [])
    return out


def _clean(d):
    return {k: v for k, v in d.items() if k != "spawn_overrides"}


def version(root, v):
    if v == "1.18.2":
        conf = _load(os.path.join(root, v, "reports/worldgen/minecraft/worldgen/configured_structure_feature"))
        s119 = _load(os.path.join(root, "1.19.2", "reports/minecraft/worldgen/structure"))
        with open(os.path.join(root, v, "reports/registries.json")) as f:
            reg = json.load(f)["minecraft:worldgen/structure_feature"]["entries"]
        types = [k.split(":", 1)[1] for k, _ in sorted(reg.items(), key=lambda e: e[1]["protocol_id"])]
        steps = {}
        for t in types:
            grp = [n for n in sorted(conf) if conf[n]["type"].split(":", 1)[1] == t]
            steps.setdefault(_STEP_118[t], []).append(grp)
        struct = {}
        for n in conf:
            if n not in s119:
                raise SystemExit(f"1.18.2 {n}: not in 1.19.2")
            struct[n] = _clean(s119[n])
            struct[n]["step"] = _STEP_118[conf[n]["type"].split(":", 1)[1]]
    else:
        d = os.path.join(root, v, "reports/minecraft/worldgen/structure") if v == "1.19.2" else \
            os.path.join(root, v, "data/minecraft/worldgen/structure")
        s = _load(d)
        struct = {n: _clean(x) for n, x in s.items()}
        names = list(_ORDER_119) if v == "1.19.2" else sorted(s)
        if set(names) != set(s):
            raise SystemExit(f"{v}: order {sorted(set(names) ^ set(s))}")
        steps = {}
        for n in names:
            steps.setdefault(s[n].get("step", "surface_structures"), []).append([n])
    pl = {"1.18.2": "reports/worldgen/minecraft/worldgen/processor_list",
          "1.19.2": "reports/minecraft/worldgen/processor_list"}.get(v, "data/minecraft/worldgen/processor_list")
    return {"steps": steps, "structure": struct, "biome_tags": _tags(os.path.join(root, v)),
            "processor_list": _load(os.path.join(root, v, pl))}


def main():
    root, out = sys.argv[1], sys.argv[2]
    res = {}
    if os.path.exists(out):             # (19/12) the versions without a folder in <root> are kept
        with gzip.open(out, "rt") as f:
            res = json.load(f)
    res.update({v: version(root, v) for v in VERSIONS if os.path.isdir(os.path.join(root, v))})
    with gzip.open(out, "wt") as f:
        json.dump(res, f, separators=(",", ":"), sort_keys=True)
    for v, d in res.items():
        print(v, len(d["structure"]), "structures,", len(d["biome_tags"]), "tags,",
              {k: len(x) for k, x in d["steps"].items()})


if __name__ == "__main__":
    main()
