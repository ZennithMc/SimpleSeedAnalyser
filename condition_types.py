"""
condition_types.py — Catalogue of the custom-session condition types (pure
data, no GUI toolkit): parameters of each type, colours, climate octave
tables. Shared by the classic Tk editor (condition_editor.py) and the Qt
workspace (qtui/).
"""
from __future__ import annotations

from typing import Optional

# Paramètres eye-count / max-Y / corrupted, copiés de l'onglet Stronghold
# (search_end_portal_seeds + ruined_portal.search_corrupted_portals). Partagés
# par les conditions "stronghold" et "first_stronghold".
_STRONGHOLD_PARAMS = {
    # (All 128 désactivé — toujours le premier stronghold.)
    # ── Eye count (0 = filtre désactivé ; 1-12 = actif) ──
    "min_eyes":    {"type": "int",  "label": "🔎 Min eyes (0 = off)", "default": 0, "min": 0, "max": 12},
    "exact_eyes":  {"type": "bool", "label": "     Exact count (not ≥)", "default": False},
    "eye_gpu":     {"type": "bool", "label": "     GPU CUDA (fast eye scan)", "default": True},
    "eye_full":    {"type": "bool", "label": "     Complete search (1.18+, slower)", "default": False},
    # ── Max Y ──
    "maxy_enabled": {"type": "bool", "label": "📏 Max Y filter", "default": False},
    "min_max_y":    {"type": "int",  "label": "     Stronghold top Y ≥", "default": 60, "min": -64, "max": 320},
    # ── Corrupted end portal (1.13-1.17) ──
    "corrupt_enabled": {"type": "bool", "label": "💥 Corruptible portal (1.13-1.17)", "default": False},
    "min_frames":      {"type": "int", "label": "     Min frames under footprint", "default": 1, "min": 0, "max": 12},
}


CONDITION_TYPES = [
    # ── Iterators ──
    {
        "key": "spiral",
        "name": "Spiral iterator",
        "category": "Iterators",
        "icon": "🌀",
        "desc": "",
        "params": {
            # stored in BLOCKS like cubiomes-viewer (position = cell × step);
            # « step_unit » only chooses how the editor shows it (01/10)
            "step": {"type": "spiral_step", "label": "Step", "default": 16},
            # (q446) where the grid of positions starts (ShowMe7): on the reference
            # position (reference + n × step) or on the world grid (n × step, as
            # cubiomes-viewer). Absent (older sessions, cubiomes-viewer) = world.
            "grid": {"type": "choice", "label": "Grid",
                     "options": [("On the reference (reference + n × step)", "reference"),
                                 ("World grid (n × step, cubiomes-viewer)", "world")],
                     "default": "reference",
                     "tip": "Under another condition (a structure, a located climate…): "
                            "« On the reference » tests its very position first, then steps "
                            "from it; « World grid » snaps to multiples of the step, like "
                            "cubiomes-viewer. At the top level both are the same."},
            # (q522) more than one place
            "places": {"type": "int", "label": "Places that must pass, at least", "default": 1, "min": 1, "max": 64,
                       "tip": "1: the first place where the conditions under it pass (as before). 3: they must "
                              "pass at 3 places of the area. The conditions linked to it are placed around the "
                              "first one."},
            "apart": {"type": "int", "label": "Blocks between two of them, at least", "default": 0, "min": 0,
                      "max": 60000000,
                      "tip": "Places closer than this to one already counted are not counted: without it, the "
                             "same large biome seen from two steps counts twice."},
            # (19/10) ring_gpu: the positions scanned on the GPU (top-level spiral,
            # with a crunchiness ticked GPU; climate tests under it)
            "use_gpu": {"type": "bool", "label": "GPU CUDA: scan the positions on the GPU",
                        "default": False,
                        "tip": "Top-level spiral of a session with a crunchiness ticked GPU: "
                               "the GPU tests every position against the climate tests under "
                               "the spiral (point tests and « at least N » ORs of climate / "
                               "biome boxes) and the CPU checks the whole session at the "
                               "positions it keeps only. Same results, much faster."},
        },
    },

    # (q520) N points of a circle in one condition (was: N conditions under an OR « at least K »)
    {"key": "ring", "name": "Ring iterator", "category": "Iterators", "icon": "◯",
     "desc": "Points at equal distances on a circle. The conditions placed under it are tested "
             "at each point; it passes when enough points pass (e.g. cherry at 15 points of 16).",
     "params": {"radius": {"type": "int", "label": "Radius (blocks)", "default": 100, "min": 1, "max": 30000000},
                # (q532) a ring of any size
                "radius_max": {"type": "int", "label": "Up to … blocks (0 = this size only)", "default": 0, "min": 0,
                               "max": 30000000,
                               "tip": "Any size: every radius from « Radius » to this one is tried, the smallest first. "
                                      "The first that passes is the ring; its size is shown with the result."},
                "radius_step": {"type": "int", "label": "Try a size every … blocks", "default": 16, "min": 1,
                                "max": 1000000,
                                "tip": "Fewer sizes are faster. 256 sizes at most: a smaller step is then widened."},
                "points": {"type": "int", "label": "Points on the circle", "default": 16, "min": 2, "max": 64},
                "min_pass": {"type": "int", "label": "At least … points must pass", "default": 15,
                             "min": 1, "max": 64},
                "half": {"type": "bool", "label": "Turn the points by half a step", "default": False,
                         "tip": "Unticked: the first point is due east (0°). Ticked: the points are half-way "
                                "between those places, e.g. between the points of another ring."}}},

    # ── Structures ──
    {"key": "first_stronghold", "name": "Stronghold",  "category": "Structures", "icon": "🏰", "desc": "", "no_area": True, "params": dict(_STRONGHOLD_PARAMS)},
    {"key": "monument",         "name": "Ocean monument",    "category": "Structures", "icon": "🌊", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "mansion",          "name": "Woodland mansion",  "category": "Structures", "icon": "🏚", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "outpost",          "name": "Pillager outpost",  "category": "Structures", "icon": "🗼", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "hut",              "name": "Swamp hut",         "category": "Structures", "icon": "🧙", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "desert_pyramid",   "name": "Desert pyramid",    "category": "Structures", "icon": "🏜", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "jungle_temple",    "name": "Jungle temple",     "category": "Structures", "icon": "🌿", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "ruined_portal",    "name": "Ruined portal (overworld)", "category": "Structures", "icon": "🌀", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "shipwreck",        "name": "Shipwreck",         "category": "Structures", "icon": "⛵", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "treasure",         "name": "Buried treasure",   "category": "Structures", "icon": "💰", "desc": "", "params": {}},
    # (15/11) the engine has always searched them (custom_search « mineshaft », the C builder,
    # the cubiomes-viewer sessions); only the menu entry was missing
    {"key": "mineshaft",        "name": "Mineshaft",         "category": "Structures", "icon": "⛏", "desc": "", "params": {}},
    {"key": "ancient_city",     "name": "Ancient city",      "category": "Structures", "icon": "🏛", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "trial_chambers",   "name": "Trial chambers",    "category": "Structures", "icon": "⚔", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "ocean_ruin",       "name": "Ocean ruin",        "category": "Structures", "icon": "🌊", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "trail_ruins",      "name": "Trail ruins",       "category": "Structures", "icon": "🏺", "desc": "", "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    # (30/10) desert wells, every version: the chunk's well attempt (1 in 1000), then
    # where the game tests it — the biome (1.16 / 1.17: the chunk's; 1.18+: at the
    # spot's surface), sand on top, no hole under the base (exact terrain).
    {"key": "desert_well",      "name": "Desert well",       "category": "Structures", "icon": "🪣",
     "desc": "A desert well that really generates: SSA tests the biome where the game does "
             "and the terrain (sand on top, no hole under its base). GPU: 1.16 / 1.17 only "
             "(from 1.18 the well depends on the whole seed).",
     "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (1.16 / 1.17)", "default": False}}},
    # TEMPORARILY DISABLED (01/10, Édouard): its generation (salt, rules) changes
    # with almost every small Minecraft version — right once, wrong now. Hidden
    # from the condition menu and the map; the code stays (a loaded session
    # that has one still runs it). Remove « disabled » to bring it back.
    # (10/10) 1.16 features placed per chunk, from the 48 low bits (checked in
    # Minecraft 1.16.1): Y range on the spawner / top lava layer. A dungeon
    # attempt only becomes a dungeon next to a cave; a lake needs rock around.
    # (22/12) 1.17 and later: features118.inc.c; y_range « world »: 0 … 255, -64 … 320 from 1.18
    {"key": "dungeon", "name": "Dungeon", "category": "Structures", "icon": "💀",
     "desc": "The dungeons the terrain allows: SSA rebuilds the caves and runs the game's own attempts. "
             "A few can differ in the game (about 1 in 20; more in the deep dark, near an ancient city).",
     "params": {
         "y_range": {"type": "dual_height_slider", "label": "Spawner Y", "default": (0, 255),
                     "min": 0, "max": 255, "world": True}}},
    {"key": "lava_lake", "name": "Lava lake", "category": "Structures", "icon": "🔥",
     "desc": "The lava lakes the terrain allows (a lake needs rock around it). Position: the centre of its "
             "16×16 box; Y: its top lava layer.",
     "params": {
         "variant": {"type": "choice", "label": "Lakes",
                     "options": ["any", "underground", "surface"],
                     "labels": {"any": "Any", "underground": "Underground",
                                "surface": "Surface"},
                     "segmented": True, "default": "any"},
         "y_range": {"type": "dual_height_slider", "label": "Lava Y", "default": (0, 255),
                     "min": 0, "max": 255, "world": True},
         "use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    # (08/12) ravines, every version (1.16.1+): where one starts and its path come from the seed (the
    # game's canyon carver); « open to the sky » builds the exact terrain along it (cubiomes_src/ravine.inc.c)
    {"key": "ravine", "name": "Ravine", "category": "Structures", "icon": "🏞",
     "desc": "",
     "params": {
         "mode": {"type": "choice", "label": "Ravines", "options": ["open", "any"],
                  "labels": {"open": "Open to the sky", "any": "Any ravine"}, "segmented": True,
                  "default": "open"},
         "min_len": {"type": "int", "label": "Min length (blocks)", "default": 0, "min": 0, "max": 112},
         "min_depth": {"type": "int", "label": "Min depth (blocks)", "default": 0, "min": 0, "max": 64},
         "min_width": {"type": "int", "label": "Min width (blocks)", "default": 0, "min": 0, "max": 20}}},
    {"key": "abandoned_camp",   "name": "Abandoned camp",    "category": "Structures", "icon": "⛺",
     "desc": "Java 26.3+. Abandoned camps: spacing 37 / separation 8 chunks, in forests, taigas, "
             "jungles, savanna, meadow, cherry grove, swamp, pale garden, wooded badlands "
             "(checked against the 26.3 game files, 18/10).",
     "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {
        "key": "igloo",
        "name": "Igloo",
        "category": "Structures",
        "icon": "🏔",
        "desc": "",
        "params": {
            "variant": {"type": "choice", "label": "Basement",
                         "options": ["any", "basement", "no_basement"],
                         "labels": {"any": "Any", "basement": "With basement",
                                    "no_basement": "Without"},
                         "segmented": True,
                         "default": "any"},
            "use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False},
        },
    },
    {
        "key": "village",
        "name": "Village",
        "category": "Structures",
        "icon": "🏘",
        "desc": "",
        "params": {
            "variant": {"type": "choice", "label": "Abandoned (zombie village)",
                         "options": ["any", "abandoned", "not_abandoned"],
                         "labels": {"any": "Any", "abandoned": "Abandoned",
                                    "not_abandoned": "Not abandoned"},
                         "segmented": True,
                         "default": "any"},
            # (05/11) its houses and smiths (village_filter: the exact layout, terrain
            # included → the whole seed; checked on the other conditions' candidates)
            "houses": {"type": "range", "label": "Houses", "default": None, "int": True,
                       "tip": "Number of houses of the village (empty = no bound). Farms, "
                              "animal pens, hay piles and meeting points are not houses.\n"
                              "Exact layout with the real terrain: depends on the whole seed "
                              "(checked after the other conditions, ~10 ms per village)."},
            "smiths": {"type": "range", "label": "Forges", "default": None, "int": True,
                       "tip": "Number of forges with a loot chest (empty = no bound): the "
                              "smith's house that has one in this village type — weaponsmith, "
                              "toolsmith or armorer (plains: weaponsmith; desert: weaponsmith "
                              "and toolsmith; savanna, snowy, taiga: some of their smith "
                              "houses)."},
            "use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False},
        },
    },
    # ── Nether / End (18/10): the cubiomes-viewer conditions, same rules
    # (positions in the coordinates of THEIR dimension: put a « Scale to
    # Nether » before a Nether condition linked to an overworld one) ──
    {"key": "fortress", "name": "Nether fortress", "category": "Nether", "icon": "🏯",
     "desc": "Nether fortress start positions (Nether coordinates). From 1.16 a fortress "
             "only exists where no bastion took the place.",
     "params": {
         "variant": {"type": "choice", "label": "Layout",
                     "options": ["any", "dense"],
                     "labels": {"any": "Any", "dense": "Dense crossings"},
                     "segmented": True, "default": "any",
                     "tip": "Dense: the start and its bridge crossings form a 2×2 block "
                            "(cubiomes-viewer « dense bridge crossings »). The position "
                            "becomes the centre of that block."},
         "use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False},
     }},
    {"key": "bastion", "name": "Bastion remnant", "category": "Nether", "icon": "🏰",
     "desc": "Bastion remnant positions (Nether coordinates).",
     "params": {
         "starts": {"type": "multi_choice", "label": "Type",
                    "options": ["units", "hoglin_stable", "treasure", "bridge"],
                    "labels": {"units": "Housing units", "hoglin_stable": "Hoglin stables",
                               "treasure": "Treasure room", "bridge": "Bridge"},
                    "default": [],
                    "tip": "None ticked = any bastion. Ticked = only these types "
                           "(cubiomes-viewer start pieces)."},
         "use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False},
     }},
    {"key": "ruined_portal_nether", "name": "Ruined portal (Nether)", "category": "Nether",
     "icon": "🌀", "desc": "Ruined portals of the Nether (Nether coordinates).",
     "params": {"use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False}}},
    {"key": "nether_biomes", "name": "Nether at scale", "category": "Nether", "icon": "🔥",
     "desc": "Nether biomes sampled on a grid over the area (Nether coordinates), like "
             "cubiomes-viewer « Nether at scale ».",
     "params": {
         "biomes_incl": {"type": "biome_list", "label": "Biomes", "dim": -1, "default": []},
         "biomes_excl": {"type": "biome_list", "label": "Excluded biomes", "dim": -1,
                         "default": [], "empty_text": "None"},
         "match_any":   {"type": "bool", "label": "Any of the biomes is enough (else all)",
                         "default": False},
         "scale":       {"type": "choice", "label": "Scale",
                         "options": [("1:1 (block)", 1), ("1:4", 4), ("1:16 (chunk)", 16),
                                     ("1:64", 64), ("1:256", 256)],
                         "default": 4},
     }},
    {"key": "end_city", "name": "End city", "category": "End", "icon": "🏙",
     "desc": "End city positions (End coordinates), with the terrain check (the city needs "
             "a high enough island).",
     "params": {
         "variant": {"type": "choice", "label": "End ship",
                     "options": ["any", "with_ship", "without_ship"],
                     "labels": {"any": "Any", "with_ship": "With a ship",
                                "without_ship": "Without"},
                     "segmented": True, "default": "any"},
         "use_gpu": {"type": "bool", "label": "GPU CUDA (48-bit only)", "default": False},
     }},
    {"key": "elytra_spawn", "name": "Elytra on End spawn", "category": "End", "icon": "🪽",
     "no_area": True,
     "desc": "An End ship elytra that the game itself teleports to the End spawn platform "
             "(1.18+, checked in 26.3). A second city's piece (mostly its ship) carves the "
             "bow of the first ship, then a return gateway generates at the elytra frame's "
             "level: its shape removes the frame's wall, the frame drops the elytra into the "
             "portal (or next to it) and it lands on the platform at 100 48 0. Load the city "
             "(come within a few chunks), then go back to the spawn platform.",
     "params": {
         "radius": {"type": "int", "label": "Elytra within (blocks of 0, 0)", "default": 10000,
                    "min": 1000, "max": 30000,
                    "tip": "Each 48-bit family scans every End city up to this distance: "
                           "10 000 is as fast per result as farther."},
         "ortho": {"type": "bool", "label": "Also 1 block away (≈ 1 in 6)", "default": True,
                   "tip": "« same »: the portal replaces the frame, the elytra spawns inside it "
                          "(always teleported). « 1 block away »: the elytra lands next to the "
                          "portal and must slide in (≈ 18 % in our simulation)."},
     }},
    {"key": "end_gateway", "name": "End gateway", "category": "End", "icon": "🌌",
     "desc": "Scattered return gateways of the outer islands (End coordinates). Not the 20 "
             "gateways that appear when the dragon is killed.",
     "params": {}},
    {"key": "end_biomes", "name": "End at scale", "category": "End", "icon": "🌑",
     "desc": "End biomes sampled on a grid over the area (End coordinates), like "
             "cubiomes-viewer « End at scale ».",
     "params": {
         "biomes_incl": {"type": "biome_list", "label": "Biomes", "dim": 1, "default": []},
         "biomes_excl": {"type": "biome_list", "label": "Excluded biomes", "dim": 1,
                         "default": [], "empty_text": "None"},
         "match_any":   {"type": "bool", "label": "Any of the biomes is enough (else all)",
                         "default": False},
         "scale":       {"type": "choice", "label": "Scale",
                         "options": [("1:1 (block)", 1), ("1:4", 4), ("1:16 (chunk)", 16),
                                     ("1:64", 64)],
                         "default": 16},
     }},

    # ── Biomes ──
    {
        "key": "biome_filter",
        "name": "Overworld at scale",
        "category": "Biomes",
        "icon": "🌿",
        "desc": "",
        "params": {
            "biomes_incl": {"type": "biome_list", "label": "Biomes",
                             "default": []},
            # (q443) the engine, the import and the export knew every scale;
            # the form had no menu (stuck at 1:4)
            "scale":       {"type": "choice", "label": "Scale",
                             "options": [("1:1 (block)", 1), ("1:4", 4), ("1:16 (chunk)", 16),
                                         ("1:64", 64), ("1:256", 256)],
                             "default": 4},
            # (q504) the height the biomes are read at (the form also sets "y")
            "y_mode":      {"type": "biome_y", "label": "Biomes at", "default": "top"},
            "use_gpu":     {"type": "bool",
                             "label": "GPU CUDA (1.18+, full grid, required-present)",
                             "default": False},
        },
    },
    {
        "key": "biome_sample",
        "name": "Biome samples",
        "category": "Biomes",
        "icon": "🎲",
        "desc": "",
        "params": {
            "biomes_incl":    {"type": "biome_list", "label": "Biomes",
                                "default": []},
            "mode":           {"type": "exclusive_pair", "label": "Mode",
                                "default": "coverage",
                                "options": [
                                    ("min_count", "Minimum block count", "blocks_count"),
                                    ("coverage",  "Required coverage",   "coverage_pct"),
                                ]},
            "blocks_count":   {"type": "int", "label": "",
                                "default": 0, "min": 0, "max": 10_000_000_000},
            "blocks_scale":   {"type": "choice", "label": "Sampling step",
                                "options": ["1/4 (fast)", "1/1 (precise)"],
                                "default": "1/4 (fast)"},
            "coverage_pct":   {"type": "percent", "label": "",
                                "default": 50, "min": 0, "max": 100},
            "confidence_pct": {"type": "percent", "label": "Confidence",
                                "default": 95, "min": 1, "max": 99.99},
            "yield_samples":  {"type": "bool",
                                "label": "Yield individual samples (children tested around each sample)",
                                "default": False},
            # (q504) the height the biomes are read at (the form also sets "y")
            "y_mode":      {"type": "biome_y", "label": "Biomes at", "default": "top"},
            "use_gpu":        {"type": "bool",
                                "label": "GPU CUDA (1.18+, noise biomes)",
                                "default": False},
        },
    },
    {
        "key": "biome_center",
        "name": "Locate biome center",
        "category": "Biomes",
        "icon": "🎯",
        "desc": "",
        "params": {
            "biome_id":  {"type": "biome_single", "label": "Biome",
                           "default": 0},
            # cubiomes keeps it as a 32-bit int: record-size biomes go far past
            # the old 10 000 cap (01/10)
            "min_size":  {"type": "int", "label": "Minimum size (chunks²)",
                           "default": 1, "min": 1, "max": 2_000_000_000},
            "tolerance": {"type": "int", "label": "Border tolerance (chunks)",
                           "default": 4, "min": 0, "max": 32},
            "count":     {"type": "int", "label": "Min centers",
                           "default": 1, "min": -1, "max": 16},
            # (q504) the height the biomes are read at (the form also sets "y")
            "y_mode":      {"type": "biome_y", "label": "Biomes at", "default": "top"},
            "use_gpu":   {"type": "bool",
                           "label": "GPU CUDA (1.18+, full grid, biome present)",
                           "default": False},
        },
    },
    {
        "key": "climate_minmax",
        "name": "Locate climate extreme",
        "category": "Biomes",
        "icon": "🌡",
        "section_title": "Locate climate extreme",
        "desc": "Find the position of the min or max value of a climate noise "
                "in the search area, and (optionally) test it against a range.",
        "params": {
            "para":   {"type": "choice", "label": "Climate parameter",
                        "options": ["Temperature", "Humidity",
                                    "Continentalness", "Erosion", "Weirdness"],
                        "default": "Temperature"},
            "locate": {"type": "choice", "label": "Locate",
                        "options": [
                            ("Locate max (strongest positive)", 0),
                            ("Locate min (strongest negative)", 1),
                        ],
                        "default": 0},
            "range":  {"type": "range", "label": "Value range",
                        "default": (None, None)},
            "nmax":   {"type": "octave_choice", "label": "Generate up to octave",
                        "default": -1, "depends_on": "para"},
            "invert": {"type": "bool",  "label": "Invert test",
                        "default": False},
            "use_gpu": {"type": "bool",
                        "label": "GPU CUDA (1.18+, full octaves, non-inverted)",
                        "default": False},
        },
    },
    {
        "key": "climate_center",
        "name": "Locate climate center",
        "category": "Biomes",
        "icon": "🎯",
        "section_title": "Locate climate center",
        # coarse flood fill (01/10, idea of CoffeeAddicted): the connected
        # region of ONE climate value around the reference position
        "desc": "Measures the connected region where a climate value stays in "
                "the range, starting from the reference position (coarse flood "
                "fill, like biome size checks but for one climate noise). Passes "
                "when the region is big enough; dependent conditions are tested "
                "at its centre. Explored within the area: only the part inside it is "
                "measured (area 0 = no border, explored within ±128 cells).",
        "params": {
            "para":     {"type": "choice", "label": "Climate parameter",
                          "options": ["Temperature", "Humidity",
                                      "Continentalness", "Erosion", "Weirdness"],
                          "default": "Continentalness"},
            "range":    {"type": "range", "label": "Value range",
                          "default": (None, None)},
            "invert":   {"type": "bool",  "label": "Outside the range",
                          "default": False},
            "nmax":     {"type": "octave_choice", "label": "Generate up to octave",
                          "default": -1, "depends_on": "para"},
            "scale":    {"type": "choice", "label": "Cell size (scale)",
                          "options": [("1:4 (fine, slow)", 4), ("1:16 (chunk)", 16),
                                      ("1:64", 64), ("1:256 (coarse, fast)", 256)],
                          "default": 16},
            # (18/12, ShowMe7) up to 10 M cells (the engine's window: 4096 × 4096 cells)
            "min_size": {"type": "int", "label": "Minimum region size (cells)",
                          "default": 64, "min": 1, "max": 10_000_000,
                          "warn_above": (1_000_000, "Above 1 M cells: slow, and up to ~70 MB of memory "
                                                    "per search thread.")},
            "max_size": {"type": "int", "label": "Maximum region size (cells, 0 = none)",
                          "default": 0, "min": 0, "max": 10_000_000,
                          "warn_above": (1_000_000, "Above 1 M cells: slow, and up to ~70 MB of memory "
                                                    "per search thread.")},
            # (18/12, ShowMe7) with a maximum: a region cut by the border is measured inside the area
            "clip":     {"type": "bool", "label": "Count only inside the area",
                          "default": False,
                          "tip": "With a maximum size: a region that goes past the area's border is\n"
                                 "measured on its part inside the area (and can pass). Unticked, it\n"
                                 "fails, its real size being unknown."},
            # (18/12, ShowMe7) other climates every counted cell must also be in (T2 AND H2…)
            "extra":    {"type": "climate_ranges", "mode": "multi",
                          "label": "Also require, in every counted cell"},
        },
    },
    {
        # (18/12, ShowMe7) cubiomes-viewer « Climate parameters » (F_CLIMATE_NOISE): the engine
        # and the import had it, the editor did not. Exact min / max of each climate over the
        # area, every octave (as cubiomes-viewer).
        "key": "climate_noise",
        "name": "Climate parameters",
        "category": "Biomes",
        "icon": "🌡",
        "section_title": "Climate parameters",
        "desc": "For each climate you set: « reach » — somewhere in the area its value falls in the "
                "range; « stay within » — everywhere in the area it stays inside the range. All of "
                "them at once. Exact over the area, every octave (as cubiomes-viewer).",
        "params": {
            "climates": {"type": "climate_ranges", "mode": "noise", "label": "Climates"},
        },
    },
    {
        "key": "crunchiness",
        "name": "Crunchiness",
        "category": "Biomes",
        "icon": "🌊",
        "section_title": "Climate noise crunchiness",
        "no_radial": True,
        "info_help": True,
        "desc": "",
        "params": {
            "climate": {"type": "choice", "label": "Climate parameter",
                          "options": [("Temperature",       0),
                                       ("Humidity",          1),
                                       ("Continentalness",   2),
                                       ("Erosion",           3),
                                       ("Weirdness",         5)],
                          "default": 2},
            "octaves":  {"type": "octave_grid", "label": "Octaves",
                          "default": {"0A": True, "0B": True,
                                       "1A": False, "1B": False,
                                       "2A": False, "2B": False,
                                       "3A": False, "3B": False,
                                       "4A": False, "4B": False,
                                       "5A": False, "5B": False,
                                       # (18/12) continentalness: 9 octave pairs
                                       "6A": False, "6B": False,
                                       "7A": False, "7B": False,
                                       "8A": False, "8B": False}},
            "weighting": {"type": "choice", "label": "Weighting",
                           "options": ["Equal",
                                        "Commission (35/35/11/11/4/4)",
                                        "First octave dominant",
                                        "Custom"],
                           "default": "Equal"},
            "custom_weights": {"type": "weight_matrix",
                                "label": "Custom weights",
                                "default": {}},
            "mode":      {"type": "choice", "label": "Mode",
                           "options": [("Crunchy (score ≤ threshold)", 0),
                                        ("Bland (score ≥ threshold)",   1)],
                           "default": 0},
            "threshold": {"type": "slider_with_entry",
                           "label": "Threshold",
                           "min": 0.001, "max": 0.5, "step": 0.001,
                           "default": 0.10},
            "use_gpu":   {"type": "bool", "label": "GPU CUDA acceleration",
                           "default": False},
        },
    },
    {
        "key": "height",
        "name": "Approx Y",
        "category": "Biomes",
        "icon": "⛰",
        "desc": "Fast approximate surface Y (noise heightmap). Passes if any sampled "
                "block in the radial zone around (at x,z) has a Y inside the range.",
        "radial_only": True,    # only the radial area mode + a mandatory "at: x z"
        "requires_at": True,
        "params": {
            "y_range": {"type": "dual_height_slider", "label": "Height (Y)",
                        "default": (-64, 320), "min": -64, "max": 320},
            "invert": {"type": "bool",  "label": "Outside range",
                        "default": False},
        },
    },
    {
        "key": "precise_y",
        "name": "Exact Y",
        "category": "Biomes",
        "icon": "⛰",
        "desc": "Block-exact surface Y (full 1.18+ terrain, exact CPU engine). Samples a grid "
                "over the radial zone around (at x,z); passes if any sample's Y is in "
                "range. Heavier than Approx Y — best placed after cheaper filters.",
        "radial_only": True,
        "requires_at": True,
        "params": {
            "y_range": {"type": "dual_height_slider", "label": "Height (Y)",
                        "default": (-64, 320), "min": -64, "max": 320},
            "caves":  {"type": "bool",  "label": "Include caves",
                        "default": True},
            "invert": {"type": "bool",  "label": "Outside range",
                        "default": False},
            # (option « Use GPU » retirée : le GPU FP32 était approché et plus lent
            #  que le moteur CPU exact ; les anciennes sessions qui l'ont restent
            #  valides — le paramètre est ignoré.)
        },
    },
    {
        "key": "noise_sample",
        "name": "Climate noise samples",
        "category": "Biomes",
        "icon": "📍",
        "section_title": "Climate noise samples",
        "desc": "Sample a climate parameter across the area (Monte-Carlo) and pass "
                "if at least the required proportion of samples fall inside the "
                "value range. Equivalent to cubiomes-viewer 'Climate noise samples' "
                "(F_NOISE_SAMPLE).",
        "params": {
            "para":   {"type": "choice", "label": "Climate parameter",
                        "options": ["Temperature", "Humidity",
                                    "Continentalness", "Erosion", "Weirdness"],
                        "default": "Continentalness"},
            "nmax":   {"type": "octave_choice", "label": "Generate up to octave",
                        "default": -1, "depends_on": "para"},
            "range":  {"type": "range", "label": "If value is in range",
                        "default": (None, None)},
            "invert": {"type": "bool",  "label": "Invert range",
                        "default": False},
            "coverage_pct":   {"type": "percent", "label": "Required coverage",
                                "default": 50, "min": 0, "max": 100},
            "confidence_pct": {"type": "percent", "label": "Confidence",
                                "default": 95, "min": 1, "max": 99.99},
            "yield_samples":  {"type": "bool",
                                "label": "Yield individual samples (children tested around each sample)",
                                "default": False},
            "use_gpu":        {"type": "bool",
                                "label": "GPU CUDA (1.18+, full octaves)",
                                "default": False},
            # (18/12, ShowMe7) other climates every counted sample must also be in
            "extra":          {"type": "climate_ranges", "mode": "multi",
                                "label": "Also require, at every counted sample"},
        },
    },

    # ── World ──
    {"key": "spawn", "name": "Spawn", "category": "World", "icon": "🌍", "desc": "", "params": {}},
    # (09/10) a PRESET, not a condition: choosing it adds the two biome
    # conditions of spawn_check.prefilter_conditions(); every result is then
    # checked by the real Minecraft 1.16.1 (where the new player appears)
    {"key": "spawn116_preset", "name": "Buggy spawn 1.16 (preset)", "category": "World",
     "icon": "🌋", "preset": True,
     "desc": "Adds the two biome conditions of the 1.16 buggy-spawn search: no spawn can be "
             "found near (0, 0), so the spawn stays at (8, 64, 8) inside the terrain; when no "
             "sand / red sand column is near either, the player stays there — in a cave, lava, "
             "water, a structure or the stone. Each result is then checked "
             "with the real Minecraft 1.16.1 (Java, as the broken-portal check).",
     "params": {}},
    {"key": "mansion_spawn116_preset", "name": "Mansion spawn 1.16 (preset)", "category": "World",
     "icon": "🏚", "preset": True,
     "desc": "Adds a mansion near the spawn: the 1.16 spawn search goes down through the "
             "mansion to the grass under its foundations, and the joining player is put in a "
             "column where he does not collide — when there is none, he stays inside the "
             "mansion, its floor or its cobblestone foundations. Each result is then checked "
             "with the real Minecraft 1.16.1 (about 1 % are such spawns).",
     "params": {}},
    {"key": "elytra_spawn_preset", "name": "Elytra on End spawn (preset)", "category": "End",
     "icon": "🪽", "preset": True,
     "desc": "A ready session: the « Elytra on End spawn » condition in 48-bit family mode "
             "(1.18+, checked in 26.3). Results show « elytra in the portal » or « 1 block "
             "away » with the elytra's coordinates. About one result per 15-30 min on a "
             "24-thread CPU.",
     "params": {}},
    {"key": "spawn_feature116", "name": "Fallback spawn feature (1.16)", "category": "World",
     "icon": "🕳", "no_area": True,
     "desc": "1.16 fallback spawn: the joining player stays at (8.5, 65, 8.5). True when a "
             "dungeon (chunk 0, 0) or a lava lake (the four chunks around 0, 0) of 1.16.1 "
             "falls on his feet / head: the 48 low bits first (fast), then the exact 1.16.1 "
             "terrain says whether it really generates (caves, lakes, mineshafts).",
     "params": {
         "kind": {"type": "choice", "label": "Feature",
                  "options": ["dungeon", "lava_lake"],
                  "labels": {"dungeon": "Dungeon", "lava_lake": "Lava lake"},
                  "segmented": True, "default": "dungeon"},
     }},
    {"key": "dungeon_spawn116_preset", "name": "Dungeon spawn 1.16 (preset)", "category": "World",
     "icon": "💀", "preset": True,
     "desc": "The buggy-spawn preset + a dungeon on the fallback point: the player starts "
             "in a dungeon room, its floor, its ceiling or its spawner. The dungeon is checked "
             "with the exact 1.16.1 terrain (it really generates); where the player really "
             "appears is then checked with Minecraft 1.16.1 (the spawn search reads trees "
             "and plants, not modelled).",
     "params": {}},
    {"key": "lavalake_spawn116_preset", "name": "Lava lake spawn 1.16 (preset)", "category": "World",
     "icon": "🔥", "preset": True,
     "desc": "The buggy-spawn preset + an underground lava lake on the fallback point: the "
             "player starts with his feet or his head in its lava. The lake is checked with "
             "the exact 1.16.1 terrain; where the player really appears is then checked with "
             "Minecraft 1.16.1 (the spawn search reads trees and plants, not modelled).",
     "params": {}},
    {"key": "slime", "name": "Slime chunk",    "category": "World", "icon": "🟢", "desc": "",
     "params": {}},

    # ── Helpers ──
    {"key": "logic_or",           "name": "OR / AND logic gate", "category": "Helpers", "icon": "∨",
     "desc": "Counts how many of its conditions pass: any of them (OR), all of them (AND), at least, at most or "
             "exactly a number, or none. E.g. cherry in at least 6 of 8 directions. "
             "cubiomes-viewer reads it as a plain OR (None: as a NOT).",
     "params": {"mode": {"type": "choice", "label": "Passes when", "default": "any",      # (q532)
                         "options": [("Any of its conditions passes (OR)", "any"),
                                     ("All of them pass (AND)", "all"),
                                     ("At least … pass", "at_least"), ("At most … pass", "at_most"),
                                     ("Exactly … pass", "exactly"), ("None passes", "none")]},
                "min_pass": {"type": "int", "label": "How many", "default": 1, "min": 1, "max": 256}}},
    # (q522)
    {"key": "distance", "name": "Distance / Middle gate", "category": "Helpers", "icon": "↔",
     "desc": "Put two conditions (or more) under it: they must all pass, and the places they are found at must be "
             "this far apart, two by two. For a structure, every one of its area is tried; for anything else, the "
             "place it is found at. "
             # (23/12)
             "With three conditions or more, the others can be tested in the middle of the first two instead: « two "
             "villages, and a cherry grove halfway between them ».",
     "params": {"min_dist": {"type": "int", "label": "At least … blocks apart", "default": 0, "min": 0, "max": 60000000},
                "max_dist": {"type": "int", "label": "At most … blocks apart (0 = no limit)", "default": 500, "min": 0,
                             "max": 60000000},
                "others": {"type": "choice", "label": "The others", "default": "compare",
                           "options": [("Must be as far apart too", "compare"),
                                       ("Tested in the middle of the first two", "middle")],
                           "tip": "Middle: the first two conditions of the list (every structure of their area is tried) "
                                  "give two places; the conditions after them are tested halfway between."}}},
    # (q532)
    {"key": "difference", "name": "Difference", "category": "Helpers", "icon": "Δ",
     "desc": "Compares two places: the height (or a climate) here, minus the same at the reference. Under a ring, the "
             "reference is its centre: « at least 50 » = the edge is 50 blocks above the middle, at any altitude. "
             "Elsewhere it is the place of its parent (0, 0 without one).",
     "params": {"what": {"type": "choice", "label": "Compare", "default": "height",
                         "options": [("Surface height (Approx Y)", "height"), ("Temperature", "Temperature"),
                                     ("Humidity", "Humidity"), ("Continentalness", "Continentalness"),
                                     ("Erosion", "Erosion"), ("Weirdness", "Weirdness")]},
                "range": {"type": "range", "label": "Here minus the reference", "default": ("50", None), "signed": True,
                          "tip": "Blocks for a height, values × 10000 for a climate. Above 0: higher here; below 0: "
                                 "lower here. Empty = no bound."},
                "stat": {"type": "choice", "label": "Over the area", "default": "mean",
                         "options": [("Its average", "mean"), ("Its lowest value", "min"), ("Its highest value", "max")],
                         "tip": "The area is read every 16 blocks (9 × 9 places at most), and one of the same size "
                                "around the reference."}}},
    {"key": "logic_not",          "name": "NOT logic gate",     "category": "Helpers", "icon": "¬", "desc": "", "params": {}},
    {"key": "scale_to_nether",    "name": "Scale to Nether",    "category": "Helpers", "icon": "↘", "desc": "", "params": {}},
    {"key": "scale_to_overworld", "name": "Scale to Overworld", "category": "Helpers", "icon": "↗", "desc": "", "params": {}},
]



# Couleurs par catégorie pour le header de l'éditeur
CATEGORY_COLORS = {
    "Iterators":  "#5fb3ff",
    "Structures": "#26d96b",
    "Nether":     "#ff6b35",
    "End":        "#c9a0ff",
    "Biomes":     "#5dd4a0",
    "World":      "#5dd4d4",
    "Helpers":    "#cccccc",
}

# Couleurs par type (correspond aux toggles structures dans le panel)
TYPE_COLORS = {
    "spiral":            "#5fb3ff",
    "ring":              "#5fb3ff",
    "distance":          "#cccccc",
    "difference":        "#a0c070",
    "stronghold":        "#9c5dff",
    "first_stronghold":  "#9c5dff",
    "village":           "#d4ad6a",
    "monument":          "#5dd4d4",
    "mansion":           "#a06d40",
    "outpost":           "#c87060",
    "hut":               "#7da846",
    "igloo":             "#aac8e0",
    "desert_pyramid":    "#e0c878",
    "jungle_temple":     "#5d9c4f",
    "ruined_portal":     "#9c5dff",
    "shipwreck":         "#a0a0a0",
    "treasure":          "#e0b040",
    "mineshaft":         "#806040",
    "ravine":            "#8a7a66",
    "ancient_city":      "#6080a0",
    "trial_chambers":    "#b06090",
    "trail_ruins":       "#a08060",
    "abandoned_camp":    "#dedede",
    "ocean_ruin":        "#4090b0",
    "desert_well":       "#e0c878",
    "dungeon":           "#7c8a96",
    "lava_lake":         "#ff6a1f",
    "fortress":          "#ff6b35",
    "bastion":           "#e05020",
    "end_city":          "#d4a0ff",
    "ruined_portal_nether": "#b84bd6",
    "end_gateway":       "#7fe0d0",
    "elytra_spawn":      "#e8c86a",
    "nether_biomes":     "#d0503a",
    "end_biomes":        "#b8a8e8",
    "spawn":             "#5dd4d4",
    "slime":             "#78d850",
    "scale_to_nether":   "#ff9050",
    "scale_to_overworld":"#50b0ff",
    "logic_or":          "#cccccc",
    "logic_not":         "#cccccc",
    "climate_extreme":   "#5dd4a0",
    "climate_minmax":    "#5dd4a0",
    "climate_noise":     "#3db890",
    "noise_sample":      "#2da880",
    "biome_filter":      "#40c870",
    "biome_sample":      "#50d880",
    "biome_center":      "#30b860",
    "height":            "#a0c070",
    "precise_y":         "#80b850",
}


# Octave ranges per climate noise (Minecraft 1.18+ generator).
# Each entry says how many octave pairs are available in the dropdown.
# The menu shows iA, iB for each i in [0, count-1].
# So count=2 → 4 entries (0A, 0B, 1A, 1B), count=9 → 18 entries (0A..8B).
#
# Values match the Cubiomes Viewer UI :
#   Temperature     : 0A → 1B  (4 entries)
#   Humidity        : 0A → 1B  (4 entries)
#   Continentalness : 0A → 8B  (18 entries)
#   Erosion         : 0A → 3B  (8 entries)
#   Weirdness       : 0A → 2B  (6 entries)
OCTAVE_RANGES = {
    "Temperature":     {"count": 2},
    "Humidity":        {"count": 2},
    "Continentalness": {"count": 9},
    "Erosion":         {"count": 4},
    "Weirdness":       {"count": 3},
}


def _octave_options_for_para(para_name: str) -> list:
    """Build the list of octave choices for a given climate parameter.
    Format matches Cubiomes Viewer: 'all', '0A', '0B', '1A', '1B', ...
    where the letter alternates between the two octave sets in a double
    perlin noise. So Continentalness with 9 octaves → 0A..8B = 18 entries
    + 'all' at the start."""
    info = OCTAVE_RANGES.get(para_name)
    if info is None:
        return ["all"]
    count = info["count"]
    opts = ["all"]
    for i in range(count):
        opts.append(f"{i}A")
        opts.append(f"{i}B")
    return opts


def _get_type_info(key: str) -> Optional[dict]:
    for t in CONDITION_TYPES:
        if t["key"] == key:
            return t
    return None


def _types_in_category(cat: str) -> list:
    return [t for t in CONDITION_TYPES if t["category"] == cat]


# ─────────────────────────────────────────────────────────────────────
# Octave dropdown options — cubiomes-viewer-compatible labels
# ─────────────────────────────────────────────────────────────────────
# Native climate amplitudes from cubiomes biomenoise.c (1.18+):
_CLIMATE_AMPS = {
    "Temperature":     [1.5, 0, 1, 0, 0, 0],
    "Humidity":        [1, 1, 0, 0, 0, 0],
    "Continentalness": [1, 1, 2, 2, 2, 1, 1, 1, 1],
    "Erosion":         [1, 1, 0, 1, 1],
    "Weirdness":       [1, 2, 1, 0, 0, 0],
}
# firstOctave (negative; period_A = 4 << |firstOctave - i|)
_CLIMATE_FIRST_OCTAVE = {
    "Temperature":     -10,   # large = -12
    "Humidity":        -8,    # large = -10
    "Continentalness": -9,    # large = -11
    "Erosion":         -9,    # large = -11
    "Weirdness":       -7,
}

def octave_max_amplitude(climate_name: str, nmax: int = -1) -> float:
    """Theoretical maximum |value| of a 1.18+ climate noise (Minecraft units, ×1
    — the parameters are this × 10 000) when only its first `nmax` octave halves
    are kept (-1 = all), exactly as cubiomes builds it (08/10):
    xDoublePerlinInit keeps the first (nmax+1)/2 octaves of stream A and the rest
    of B; octave i weighs amplitudes[i] · persist_ini[len] · 2^-i; the double
    noise multiplies by (5/3) · len' / (len' + 1) (len' = the span of non-zero
    amplitudes). Each Perlin octave is bounded by 1."""
    amps = _CLIMATE_AMPS.get(climate_name, [])
    if not amps:
        return 0.0
    n_full = len(amps)
    persist0 = (1 << (n_full - 1)) / ((1 << n_full) - 1.0)      # persist_ini[len]
    w = [a * persist0 / (1 << i) for i, a in enumerate(amps) if a != 0]
    nz = [i for i, a in enumerate(amps) if a != 0]
    span = nz[-1] - nz[0] + 1
    dp_amp = (5.0 / 3.0) * span / (span + 1)
    if nmax is None or nmax < 0:
        na = nb = len(w)
    else:
        na = (nmax + 1) >> 1
        nb = nmax - na
    return dp_amp * (sum(w[:na]) + sum(w[:nb]))


def _build_octave_options(climate_name: str, large: bool = False):
    """Return a list of (label, value) tuples for the octave dropdown.

    `value` is the `nmax` integer to pass to the C engine:
      -1  → use all octaves (Σ.. (all))
       N  → cap at N halves (octave halves in cubiomes' order: 0A, 0B, 1A, 1B…)
    Labels (08/10): 'Σ..1A   1:256   x1.904762   66.67 %' — the period of the
    octave, the theoretical maximum of the noise with the octaves up to it (as
    cubiomes-viewer: × 10 000 for the conditions' units) and its share of the
    full noise's.
    Before: a rounded per-octave weight ('all x4.500000') that was no maximum."""
    amps = _CLIMATE_AMPS.get(climate_name, [])
    if not amps:
        return [("Σ.. (all)", -1)]
    first_oct = _CLIMATE_FIRST_OCTAVE.get(climate_name, -10)
    if large:
        first_oct -= 2  # cubiomes large biomes uses larger period
    full = octave_max_amplitude(climate_name, -1) or 1.0

    def _m(v):                      # cubiomes-viewer style: x<max amplitude>
        return f"x{v:.6f}"
    options = [(f"Σ.. (all)   {_m(full)}   100.00 %", -1)]
    nmax_counter = 0
    rank = -1
    for i, a in enumerate(amps):
        if a == 0:
            continue
        rank += 1                   # (12/12) named by rank among the real octaves (map's numbering)
        period_A = 4 << (abs(first_oct) - i) if (abs(first_oct) - i) >= 0 else 4
        period_B = max(1, round(period_A * 331 / 337))
        for half, period in (("A", period_A), ("B", period_B)):
            nmax_counter += 1
            mx = octave_max_amplitude(climate_name, nmax_counter)
            options.append((f"Σ..{rank}{half}   1:{period}   {_m(mx)}   {mx / full * 100:6.2f} %",
                            nmax_counter))
    return options




# ─────────────────────────────────────────────────────────────────────
# (q446) Picked octaves and noise tiling
# ─────────────────────────────────────────────────────────────────────
# A climate condition reads « All » octaves (nmax -1), « Up to » the first N
# halves in cubiomes' order (nmax N: 0A, 0B, 1A, 1B… of the NON-ZERO octaves),
# or (nmax PICK_OCTAVES) the octaves listed in params["octaves"], labels like
# "0A" / "2B" (the octave's index in the amplitude list, as the menu shows it).
PICK_OCTAVES = -2
_LARGE_FIRST_OCTAVE = {"Temperature": -12, "Humidity": -10, "Continentalness": -11,
                       "Erosion": -11, "Weirdness": -7}      # Weirdness has no large variant
WORLD_BORDER = 29_999_984


def octave_display(climate_name: str, label: str) -> str:
    """(12/12) How an octave is NAMED to the user: its rank among the noise's real octaves, as the
    map's octave list and the crunchiness show them (Temperature: 0, 1 — not 0, 2: its amplitude
    list has zeros; Erosion: 0 1 2 3, not 0 1 3 4). The stored label (amplitude index) is unchanged."""
    s = str(label).upper()
    try:
        i, stream = int(s[:-1]), s[-1]
    except (ValueError, IndexError):
        return str(label)
    nz = [k for k, a in enumerate(_CLIMATE_AMPS.get(climate_name, [])) if a]
    return f"{nz.index(i)}{stream}" if i in nz else str(label)


def octave_labels(climate_name: str) -> list:
    """['0A', '0B', '2A', '2B', …]: the non-zero octaves of a climate noise."""
    out = []
    for i, a in enumerate(_CLIMATE_AMPS.get(climate_name, [])):
        if a:
            out += [f"{i}A", f"{i}B"]
    return out


def octaves_of(params: dict) -> tuple:
    """(A, B): the amplitude indices of the octaves a climate condition reads,
    from its « nmax » (and « octaves » when picked)."""
    name = params.get("para", "Temperature")
    nz = [i for i, a in enumerate(_CLIMATE_AMPS.get(name, [])) if a]
    try:
        nmax = int(params.get("nmax", -1) if params.get("nmax") is not None else -1)
    except (TypeError, ValueError):
        nmax = -1
    if nmax == PICK_OCTAVES:
        labs = set(str(x).upper() for x in (params.get("octaves") or []))
        return ([i for i in nz if f"{i}A" in labs], [i for i in nz if f"{i}B" in labs])
    if nmax is None or nmax <= 0:
        return (nz, nz)
    na = (nmax + 1) >> 1
    return (nz[:na], nz[:nmax - na])


def octave_mask(params: dict) -> int:
    """The engine's octave mask of a PICKED condition (0 otherwise): bit k of
    the low 16 = the k-th non-zero octave of stream A, of the high 16 = of B."""
    try:
        if int(params.get("nmax", -1)) != PICK_OCTAVES:
            return 0
    except (TypeError, ValueError):
        return 0
    name = params.get("para", "Temperature")
    nz = [i for i, a in enumerate(_CLIMATE_AMPS.get(name, [])) if a]
    a_idx, b_idx = octaves_of(params)
    m = 0
    for k, i in enumerate(nz):
        if i in a_idx:
            m |= 1 << k
        if i in b_idx:
            m |= 1 << (16 + k)
    return m


def octave_tile(climate_name: str, a_idx, b_idx, large: bool = False):
    """Size in blocks after which these octaves repeat exactly (0 = none
    selected). Octave i of stream A repeats every 1024 << (−firstOctave − i)
    blocks (a power of 2: 256 lattice cells); stream B samples at ×337/331, so
    its octave i repeats 331× further. Together: the largest period of the
    selected octaves, ×331 when a B octave is in."""
    fo = (_LARGE_FIRST_OCTAVE if large else _CLIMATE_FIRST_OCTAVE).get(climate_name, -10)
    idx = list(a_idx) + list(b_idx)
    if not idx:
        return 0
    base = max(1024 << max(0, -fo - i) for i in idx)
    return base * (331 if list(b_idx) else 1)


# types hidden for now (kept in the code, see « disabled » above)
# (q524) the game versions a condition can be used in: key -> (first cubiomes version, why not before).
# Structures: since when they are in the game; the rest: what SSA (or the noises it reads) starts at.
_CLIM = (22, "the climate noises exist from Java 1.18 on.")
_S116 = (19, "SSA does this one from Java 1.16 on.")
_Y118 = (22, "SSA searches the surface height from Java 1.18 on.")      # (q532: it found nothing before, silently)
FIRST_MC = {
    "desert_pyramid": (6, "not in the game before Java 1.3."), "jungle_temple": (6, "not in the game before Java 1.3."),
    "hut": (7, "not in the game before Java 1.4."), "monument": (11, "not in the game before Java 1.8."),
    "igloo": (12, "not in the game before Java 1.9."), "end_city": (12, "not in the game before Java 1.9."),
    "mansion": (14, "not in the game before Java 1.11."), "shipwreck": (16, "not in the game before Java 1.13."),
    "treasure": (16, "not in the game before Java 1.13."), "ocean_ruin": (16, "not in the game before Java 1.13."),
    "end_gateway": (16, "the outer islands' gateways can be placed from Java 1.13 on."),
    "end_biomes": (16, "the End has only one biome before Java 1.13."),
    "outpost": (17, "not in the game before Java 1.14."), "ruined_portal": (19, "not in the game before Java 1.16."),
    "ruined_portal_nether": (19, "not in the game before Java 1.16."),
    "bastion": (19, "not in the game before Java 1.16."),
    "nether_biomes": (19, "the Nether has only one biome before Java 1.16."),
    "ancient_city": (23, "not in the game before Java 1.19."), "trail_ruins": (25, "not in the game before Java 1.20."),
    "trial_chambers": (26, "not in the game before Java 1.21."),
    "abandoned_camp": (35, "not in the game before Java 26.3."),
    "climate_minmax": _CLIM, "climate_center": _CLIM, "climate_noise": _CLIM, "noise_sample": _CLIM,
    "crunchiness": _CLIM, "difference": _CLIM, "elytra_spawn": (22, "it works from Java 1.18 on."),
    "elytra_spawn_preset": (22, "it works from Java 1.18 on."),
    "desert_well": _S116, "ravine": _S116, "precise_y": _Y118, "height": _Y118,
    "dungeon": _S116, "lava_lake": _S116, "spawn_feature116": _S116, "spawn116_preset": _S116,
    "mansion_spawn116_preset": _S116, "dungeon_spawn116_preset": _S116, "lavalake_spawn116_preset": _S116,
}


def version_reason(key, mc):
    """(q524) '' when the condition can be used in cubiomes version mc, else why not."""
    first, why = FIRST_MC.get(key, (0, ""))
    if int(mc) < first:
        return why
    for t in CONDITION_TYPES:
        if t["key"] == key and t.get("versions") and int(mc) not in t["versions"]:
            return "it exists in Java 1.16 only."
    return ""


# (q526) … and the options of a condition: option -> (first version, last version, why not outside them).
# The form greys them, Start refuses a condition that uses one (custom_search.version_biome_problem).
_GPU118 = (22, 999, "the GPU does this one from Java 1.18 on (before, the search runs on the CPU).")
OPTION_MC = {
    "first_stronghold": {
        "eyes": (19, 999, "the eyes of the portal are known from Java 1.16 on."),
        "maxy": (19, 999, "the height of the stronghold is known from Java 1.16 on."),
        "corrupt": (19, 21, "a portal can be broken in Java 1.16 and 1.17 only (from 1.18 its frames are protected)."),
        "scope": (19, 999, "only the first stronghold is searched before Java 1.16."),
        "anchor": (19, 999, "the place of the end portal is known from Java 1.16 on.")},
    "village": {
        "types": (19, 999, "the type of a village is known from Java 1.16 on."),
        "houses": (19, 999, "the houses are known from Java 1.16 on."),
        "smiths": (19, 999, "the forges are known from Java 1.16 on."),
        "starts": (19, 999, "the start pieces are known from Java 1.16 on."),
        "variant": (13, 999, "abandoned villages are in the game from Java 1.10 on.")},
    "igloo": {"variant": (19, 999, "the basement is known from Java 1.16 on.")},
    "fortress": {"variant": (11, 999, "the layout is known from Java 1.8 on."),
                 "use_gpu": (19, 999, "the GPU does this one from Java 1.16 on (before, the search runs on the CPU).")},
    "lava_lake": {"use_gpu": (19, 21, "the GPU does this one in Java 1.16 and 1.17 only (else the CPU).")},
    "desert_well": {"use_gpu": (19, 21, "the GPU does this one in Java 1.16 and 1.17 only (else the CPU).")},
    "biome_filter": {"use_gpu": _GPU118}, "biome_sample": {"use_gpu": _GPU118},
    "biome_center": {"use_gpu": _GPU118}, "spiral": {"use_gpu": _GPU118},
}


def option_reason(key, option, mc):
    """(q526) '' when the option of this condition can be used in cubiomes version mc, else why not."""
    first, last, why = OPTION_MC.get(key, {}).get(option, (0, 999, ""))
    return "" if first <= int(mc) <= last else why


def options_in_use(cond):
    """(q526) The options of OPTION_MC that filter this condition (its GPU boxes are not filters)."""
    p, t = cond.get("params") or {}, cond.get("type")
    some = (lambda k: any(x not in (None, "") for x in (p.get(k) or ())))
    if t == "first_stronghold":
        sc = p.get("sh_scope")
        on = {"eyes": bool(p.get("eye_enabled")) or str(p.get("min_eyes") or 0) not in ("0", "0.0"),
              "maxy": p.get("maxy_enabled"), "corrupt": p.get("corrupt_enabled"),
              "scope": str(sc) in ("All 128", "Ring 3") if sc is not None else p.get("scan_128"),
              "anchor": p.get("sh_anchor") == "portal"}
    elif t == "village":
        on = {k: some(k) for k in ("types", "houses", "smiths", "starts")}
        on["variant"] = (p.get("variant") or "any") != "any"
    elif t in ("igloo", "fortress"):
        on = {"variant": (p.get("variant") or "any") != "any"}
    else:
        on = {}
    return [k for k, v in on.items() if v]


DISABLED_TYPES = {t["key"]: t["disabled"] for t in CONDITION_TYPES if t.get("disabled")}


# ── (18/10) dimension of each condition: where its positions are ────────────
# 0 = overworld (default), -1 = Nether, 1 = End. A Nether / End condition reads
# and writes coordinates of its own dimension (cubiomes-viewer convention).
NETHER_TYPES = {"fortress", "bastion", "ruined_portal_nether", "nether_biomes"}
END_TYPES = {"end_city", "end_gateway", "end_biomes", "elytra_spawn"}
DIM_NAMES = {0: "Overworld", -1: "Nether", 1: "End"}


def cond_dim(cond_or_type) -> int:
    """Dimension of a condition (dict) or condition type (str). An imported
    cubiomes-viewer biome filter keeps its own `dim` parameter."""
    if isinstance(cond_or_type, dict):
        t = cond_or_type.get("type", "")
        if t == "biome_filter":
            d = (cond_or_type.get("params") or {}).get("dim", "overworld")
            return {"nether": -1, "end": 1}.get(d, 0)
    else:
        t = cond_or_type
    if t in NETHER_TYPES:
        return -1
    if t in END_TYPES:
        return 1
    return 0


# (19/10) conditions without a place of their own: they work at their parent's
# spot (a gate, a spiral), so they are in their parent's dimension
DIM_NEUTRAL = {"logic_or", "logic_not", "spiral", "ring", "distance"}


def eff_dim(active, i) -> int:
    """Dimension of the coordinates of active[i] (0-based) in an engine-format
    list (« relative » = 1-based parent). A gate / spiral takes its parent's
    (a « Scale to Nether » parent: the Nether); a root one, its children's."""
    seen = set()
    k = i
    while 0 <= k < len(active) and k not in seen:
        seen.add(k)
        c = active[k]
        t = c.get("type", "")
        if t == "scale_to_nether" and k != i:
            return -1
        if t == "scale_to_overworld" and k != i:
            return 0
        if t not in DIM_NEUTRAL:
            return cond_dim(c)
        k = int(c.get("relative", 0) or 0) - 1
    # a root gate: the first child (any depth) that has a dimension
    todo = [i]
    while todo:
        j = todo.pop(0)
        for m, c in enumerate(active):
            if int(c.get("relative", 0) or 0) == j + 1 and m not in seen:
                seen.add(m)
                if c.get("type", "") in DIM_NEUTRAL:
                    todo.append(m)
                elif c.get("type", "") == "scale_to_nether":
                    return -1
                else:
                    return cond_dim(c)
    return 0


# cubiomes-viewer start-piece table (search.cpp g_start_pieces), in its order:
# bit i of a condition's « varstart » = entry i. (structure key, piece name)
START_PIECES = [
    ("village", "plains_fountain_01"),
    ("village", "plains_meeting_point_1"),
    ("village", "plains_meeting_point_2"),
    ("village", "plains_meeting_point_3"),
    ("village", "desert_meeting_point_1"),
    ("village", "desert_meeting_point_2"),
    ("village", "desert_meeting_point_3"),
    ("village", "savanna_meeting_point_1"),
    ("village", "savanna_meeting_point_2"),
    ("village", "savanna_meeting_point_3"),
    ("village", "savanna_meeting_point_4"),
    ("village", "taiga_meeting_point_1"),
    ("village", "taiga_meeting_point_2"),
    ("village", "snowy_meeting_point_1"),
    ("village", "snowy_meeting_point_2"),
    ("village", "snowy_meeting_point_3"),
    ("bastion", "units"),
    ("bastion", "hoglin_stable"),
    ("bastion", "treasure"),
    ("bastion", "bridge"),
    ("ruined_portal", "giant_ruined_portal_1"),
    ("ruined_portal", "giant_ruined_portal_2"),
    ("ruined_portal", "giant_ruined_portal_3"),
    ("ruined_portal", "ruined_portal_1"),
    ("ruined_portal", "ruined_portal_2"),
    ("ruined_portal", "ruined_portal_3"),
    ("ruined_portal", "ruined_portal_4"),
    ("ruined_portal", "ruined_portal_5"),
    ("ruined_portal", "ruined_portal_6"),
    ("ruined_portal", "ruined_portal_7"),
    ("ruined_portal", "ruined_portal_8"),
    ("ruined_portal", "ruined_portal_9"),
    ("ruined_portal", "ruined_portal_10"),
]


def start_bits(stype_key: str, names) -> int:
    """varstart bits of the start pieces `names` of a structure."""
    bits = 0
    for i, (k, n) in enumerate(START_PIECES):
        if k == stype_key and n in set(names or ()):
            bits |= 1 << i
    return bits


def start_names(stype_key: str, bits: int) -> list:
    """Start-piece names of a structure encoded in varstart `bits`."""
    return [n for i, (k, n) in enumerate(START_PIECES) if k == stype_key and bits >> i & 1]

