"""tools/view3d/build_world3d_data.py — (21/11) the worldgen data of each version for the 3D view,
from the game's own data generator (Mojang's data, like loot_tables/):

    java -cp <server classpath> net.minecraft.data.Main --server --reports --output <dir>

    python3 build_world3d_data.py <datagen root> <out dir>
        <datagen root>/<version>/…  →  <out dir>/world3d_<version>.json.gz

Kept per version: the overworld surface rule (or 26.3+ material rules), the noise parameters,
the biomes' climate and colours, the placed / configured features (vegetation), the sea level.
"""
import glob
import gzip
import json
import os
import sys


def _find(root, rel):
    for pre in ("data/minecraft/worldgen", "reports/minecraft/worldgen", "reports/worldgen/minecraft/worldgen"):
        p = os.path.join(root, pre, rel)
        if os.path.exists(p):
            return p
    return None


def _dir(root, rel):
    for pre in ("data/minecraft/worldgen", "reports/minecraft/worldgen", "reports/worldgen/minecraft/worldgen"):
        p = os.path.join(root, pre, rel)
        if os.path.isdir(p):
            return p
    return None


def _load_dir(d):
    out = {}
    if d is None:
        return out
    for p in glob.glob(os.path.join(d, "**", "*.json"), recursive=True):
        key = "minecraft:" + os.path.relpath(p, d)[:-5].replace(os.sep, "/")
        with open(p) as f:
            out[key] = json.load(f)
    return out


def _color(v):
    if v is None:
        return None
    if isinstance(v, str):
        return int(v.lstrip("#"), 16)
    return int(v)


def _biome(b):
    e = b.get("effects", {})
    a = b.get("attributes", {})
    out = dict(temperature=float(b["temperature"]), downfall=float(b.get("downfall", 0.5)),
               modifier=b.get("temperature_modifier", "none"))
    out["water_color"] = _color(e.get("water_color"))
    out["water_fog_color"] = _color(e.get("water_fog_color") or a.get("minecraft:visual/water_fog_color"))
    out["sky_color"] = _color(e.get("sky_color") or a.get("minecraft:visual/sky_color"))
    out["fog_color"] = _color(e.get("fog_color") or a.get("minecraft:visual/fog_color"))
    out["grass_color"] = _color(e.get("grass_color"))
    out["foliage_color"] = _color(e.get("foliage_color"))
    out["dry_foliage_color"] = _color(e.get("dry_foliage_color"))
    out["grass_modifier"] = e.get("grass_color_modifier", "none")
    out["features"] = b.get("features", [])
    return out


def _jar_tags(version):
    """The block tags of the version's jar (resolved to block names)."""
    import zipfile
    jars = glob.glob(f"/mnt/user-data/uploads/versions/{version}-*/{version}-*.jar")
    if not jars:
        return {}
    raw = {}
    with zipfile.ZipFile(jars[0]) as z:
        for n in z.namelist():
            for pre in ("data/minecraft/tags/block/", "data/minecraft/tags/blocks/"):
                if n.startswith(pre) and n.endswith(".json"):
                    raw["minecraft:" + n[len(pre):-5]] = json.loads(z.read(n))["values"]
    out = {}

    def res(t, seen=()):
        if t in out:
            return out[t]
        r = []
        for v in raw.get(t, []):
            if isinstance(v, dict):
                v = v["id"]
            if v.startswith("#"):
                if v[1:] not in seen:
                    r += res(v[1:], seen + (t,))
            else:
                r.append(v)
        out[t] = sorted(set(r))
        return out[t]
    for t in raw:
        res(t)
    return out


def _biome_order(root):
    for rel in ("reports/biome_parameters/minecraft/overworld.json", "reports/worldgen/minecraft/dimension/overworld.json"):
        p = os.path.join(root, rel)
        if os.path.exists(p):
            with open(p) as f:
                d = json.load(f)
            lst = d.get("biomes") or d["generator"]["biome_source"]["biomes"]
            out = []
            for e in lst:
                if e["biome"] not in out:
                    out.append(e["biome"])
            return out
    return []


def build(root, out_dir, version):
    ns = _find(root, "noise_settings/overworld.json")
    if ns is None:
        print(version, "no noise settings")
        return
    with open(ns) as f:
        settings = json.load(f)
    noises = {k: v for k, v in _load_dir(_dir(root, "noise")).items()}
    biomes = {k: _biome(v) for k, v in _load_dir(_dir(root, "biome")).items()}
    data = dict(version=version, sea_level=settings.get("sea_level", 63),
                noise=settings.get("noise"), default_block=settings.get("default_block"),
                default_fluid=settings.get("default_fluid"),
                surface_rule=settings.get("surface_rule"), material_rule=settings.get("material_rule"),
                noises=noises, biomes=biomes,
                material_rules=_load_dir(_dir(root, "material_rule")),
                material_conditions=_load_dir(_dir(root, "material_condition")),
                placed_features=_load_dir(_dir(root, "placed_feature")),
                configured_features=_load_dir(_dir(root, "configured_feature") or _dir(root, "feature")),
                biome_order=_biome_order(root), block_tags=_jar_tags(version),
                # (03/12) 26.3+: the named block state providers (worldgen/block_state_provider)
                block_state_providers=_load_dir(_dir(root, "block_state_provider")))
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, f"world3d_{version}.json.gz")
    with gzip.open(p, "wt", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    print(version, len(noises), "noises", len(biomes), "biomes", os.path.getsize(p) // 1024, "KB")


if __name__ == "__main__":
    src, dst = sys.argv[1], sys.argv[2]
    for v in sorted(os.listdir(src)):
        if os.path.isdir(os.path.join(src, v)):
            build(os.path.join(src, v), dst, v)
