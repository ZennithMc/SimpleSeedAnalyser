"""world3d_263.py — (03/12) the 26.3 worldgen data in the form the 3D view reads (26.2's): 26.3 made the whole
worldgen data-driven again — features are records (no "config" object), block states are "minecraft:x" or
{"id", "properties"}, block state providers have their own registry (worldgen/block_state_provider: named ones),
the surface is the "material rules" (named rules and conditions), noises are NormalNoise.Parameters
(base_octave / amplitude_modifiers).

adapt(data) rewrites a loaded world3d_26.3.json.gz in place:
  - configured features (and every inline feature) → {"type", "config": {…}};
  - block states {"id", "properties"} → {"Name", "Properties"};
  - noises → {"firstOctave", "amplitudes"} (the same values: checked on all the 63 noises 26.2 has too);
  - the overworld material rule → one surface rule tree (references resolved, ore veins dropped: the terrain
    places them before the surface, the same blocks).
What changed in the code (providers, placements, feature algorithms) is in deco_core / deco_features (mc ≥ 35).
"""
from __future__ import annotations

FEATURE_TYPES = frozenset("minecraft:" + t for t in (
    "bamboo", "block_blob", "block_column", "block_pile", "blue_ice", "bonus_chest", "chorus_plant", "coral_claw",
    "coral_tree", "delta_feature", "disk", "end_gateway", "end_island", "end_platform", "end_podium", "end_spike",
    "fallen_tree", "fill_layer", "fossil", "freeze_top_layer", "geode", "huge_brown_mushroom", "huge_fungus",
    "huge_red_mushroom", "iceberg", "lake", "large_dripstone", "monster_room", "multiface_growth",
    "netherrack_replace_blobs", "no_op", "ore", "overlay", "projected_random_patchy_square",
    "random_boolean_selector", "random_neighbor_spread", "random_selector", "replace_single_block", "root_system",
    "scattered_ore", "sculk_patch", "sequence", "simple_block", "simple_random_selector", "single_block_pillar",
    "speleothem", "speleothem_cluster", "spike", "spring_feature", "stepped_column_cluster", "template", "tree",
    "underwater_magma", "vegetation_patch", "vines", "void_start_platform", "waterlogged_vegetation_patch",
    "weighted_random_selector",
    "large_speleothem", "crevasse"))      # (19/12) 26.4 (large_dripstone with its block a parameter; the ice crevasse)


def _t(o):
    t = o.get("type", "")
    return t if ":" in t else "minecraft:" + t


def _walk(o):
    if isinstance(o, list):
        return [_walk(x) for x in o]
    if not isinstance(o, dict):
        return o
    if "id" in o and set(o) <= {"id", "properties"} and isinstance(o["id"], str):     # a block state
        s = {"Name": o["id"] if ":" in o["id"] else "minecraft:" + o["id"]}
        if o.get("properties"):
            s["Properties"] = dict(o["properties"])
        return s
    if isinstance(o.get("type"), str) and _t(o) in FEATURE_TYPES and "config" not in o:
        return {"type": _t(o), "config": {k: _walk(v) for k, v in o.items() if k != "type"}}
    return {k: _walk(v) for k, v in o.items()}


def _noise(n):
    if "base_octave" not in n:
        return n
    c = int(n.get("octave_count", 1))
    return {"firstOctave": int(n["base_octave"]),
            "amplitudes": [float(a) for a in (n.get("amplitude_modifiers") or [1.0] * c)]}


def material_surface(d):
    """The overworld's material rule as one surface rule tree of the older form."""
    rules, conds = d.get("material_rules", {}), d.get("material_conditions", {})

    def full(n):
        return n if ":" in n else "minecraft:" + n

    def cond(c):
        if isinstance(c, str):
            return cond(conds[full(c)])
        c = dict(c)
        if _t(c) == "minecraft:not":
            c["invert"] = cond(c["invert"])
        return c

    def rule(r):
        if isinstance(r, str):
            return rule(rules[full(r)])
        t = _t(r)
        if t == "minecraft:ore_vein":
            return None
        if t == "minecraft:sequence":
            return {"type": t, "sequence": [x for x in (rule(q) for q in r["sequence"]) if x is not None]}
        if t == "minecraft:condition":
            then = rule(r["then_run"])
            return None if then is None else {"type": t, "if_true": cond(r["if_true"]), "then_run": then}
        if t == "minecraft:block":
            st = r["result_state"]
            if isinstance(st, str):
                st = {"Name": full(st)}
            elif "id" in st:
                st = _walk(st)
            return {"type": t, "result_state": st}
        return dict(r)
    return rule(d.get("material_rule") or "minecraft:overworld")


def adapt(d):
    if d.get("_adapted_263"):
        return d
    d["noises"] = {k: _noise(v) for k, v in d.get("noises", {}).items()}
    if d.get("surface_rule") is None and d.get("material_rules"):
        d["surface_rule"] = material_surface(d)
    d["configured_features"] = {k: _walk(v) for k, v in d.get("configured_features", {}).items()}
    d["placed_features"] = {k: _walk(v) for k, v in d.get("placed_features", {}).items()}
    d["block_state_providers"] = {k: _walk(v) for k, v in d.get("block_state_providers", {}).items()}
    d["_adapted_263"] = True
    return d
