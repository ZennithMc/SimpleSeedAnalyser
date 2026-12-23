"""
qtui/session_model.py — the conditions of a custom session, as a TREE.

Storage: a flat list of condition dicts in the engine format (custom_search /
.session). Each dict gets a private stable id ``_uid`` and the parent link is
kept as ``_parent`` (uid, or 0 = world origin). The engine's ``relative``
(1-based position of the parent in the list) is recomputed on export, so
moving / deleting / pasting conditions can never corrupt the links again.

The flat order is always a depth-first walk of the tree (parents before their
children), which is also the order shown in the UI.
"""
from __future__ import annotations

import copy
import itertools

from PySide6.QtCore import QObject, Signal

from condition_types import CONDITION_TYPES, TYPE_COLORS

_uid = itertools.count(1)

TYPE_INFO = {t["key"]: t for t in CONDITION_TYPES}
# types that exist in imported cubiomes-viewer sessions but have no editor form
IMPORTED_TYPES = {
    "stronghold": "Stronghold (any)", "mineshaft": "Mineshaft", "desert_well": "Desert well",
}
# types that take dependent conditions (children) meaningfully
CONTAINERS = {"spiral", "ring", "distance", "logic_or", "logic_not", "scale_to_nether", "scale_to_overworld"}
NO_AREA = {"ring", "distance", "scale_to_nether", "scale_to_overworld", "logic_or", "logic_not", "crunchiness"}
# (q519) no « From 0, 0 »: they have no place, or only convert their parent's
NO_ORIGIN = {"scale_to_nether", "scale_to_overworld", "crunchiness", "difference"}
NO_INSTANCES = {"spawn_feature116", "elytra_spawn", "spiral", "ring", "distance", "scale_to_nether", "scale_to_overworld", "crunchiness", "logic_or",
                "logic_not", "first_stronghold", "spawn", "climate_minmax", "climate_center",
                "climate_noise", "climate_extreme", "noise_sample", "biome_filter",
                "nether_biomes", "end_biomes",
                "biome_sample", "height", "precise_y", "difference"}


def type_name(t: str) -> str:
    info = TYPE_INFO.get(t)
    if info:
        return info["name"]
    return IMPORTED_TYPES.get(t, t.replace("_", " ").capitalize())


def type_color(t: str) -> str:
    from . import struct_icons
    if struct_icons.known(t):                  # same colour as its icon everywhere
        return struct_icons.color(t)
    return TYPE_COLORS.get(t, "#9aa3b8")


def type_icon(t: str, size: int = 16):
    """Structure icon for structure types, colour dot for the others."""
    from . import struct_icons
    if struct_icons.known(t):
        return struct_icons.icon(t, size)
    return None


def icon_type(c: dict) -> str:
    """The icon / colour key of a condition: its type, except an abandoned-village
    filter, which shows the abandoned (zombie) village icon."""
    t = c.get("type", "")
    if t == "village" and (c.get("params") or {}).get("variant") == "abandoned":
        return "zombie_village"
    if t == "igloo" and (c.get("params") or {}).get("variant") == "basement":
        return "igloo_basement"
    if t == "end_city" and (c.get("params") or {}).get("variant") == "with_ship":
        return "end_city_ship"
    return t


def coord_dim(get, uid, depth=0):
    """Dimension of the coordinates a condition hands to its children (18/10):
    a Nether / End condition gives positions of its dimension, « Scale to
    Nether / Overworld » converts, gates and iterators pass their parent's.
    get(uid) -> condition dict. None = the world origin (no dimension)."""
    from condition_types import cond_dim
    c = get(uid) if uid else None
    if c is None or depth > 200:
        return None
    t = c.get("type", "")
    if t == "scale_to_nether":
        return -1
    if t == "scale_to_overworld":
        return 0
    if t in ("logic_or", "logic_not", "spiral", "ring", "distance"):
        if c.get("from_origin"):                         # (q519) 0, 0 is 0, 0 in every dimension
            return None
        return coord_dim(get, c.get("_parent", 0), depth + 1)
    return cond_dim(c)


def display_name(c: dict, zone=True) -> str:
    """The custom label; without one, (15/11) a name made from the condition's own
    settings (Settings → Searches: « Name the conditions from their settings »).
    zone=False: without the area (the conditions list shows it in its own column)."""
    lab = (c.get("label") or "").strip()
    if lab:
        return lab
    if _auto_on():
        try:
            return auto_name(c, zone)
        except Exception:                            # noqa: BLE001 — never a broken list
            pass
    return type_name(c.get("type", ""))


def _auto_on() -> bool:
    try:
        from . import prefs
        return bool(prefs.get("auto_names"))
    except Exception:                                # noqa: BLE001
        return False


def _n(v) -> str:
    """12 000 · -11 500 · 0.25"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f == int(f):
        return f"{int(f):,}".replace(",", " ")
    return f"{f:g}"


def _range(name, r, invert=False) -> str:
    lo, hi = (list(r) + [None, None])[:2] if isinstance(r, (list, tuple)) else (None, None)
    if lo is None and hi is None:
        return name
    if invert:
        if lo is not None and hi is not None:
            return f"{name} outside {_n(lo)}…{_n(hi)}"
        return f"{name} < {_n(lo)}" if lo is not None else f"{name} > {_n(hi)}"
    if lo is not None and hi is not None:
        return f"{name} {_n(lo)}…{_n(hi)}"
    return f"{name} ≥ {_n(lo)}" if lo is not None else f"{name} ≤ {_n(hi)}"


def _biomes(ids, mc=None, most=2) -> str:
    try:
        from biome_catalog import biome_display_name
        names = [biome_display_name(int(b), mc) for b in (ids or [])]
    except Exception:                                # noqa: BLE001
        names = [str(b) for b in (ids or [])]
    if not names:
        return ""
    return ", ".join(names[:most]) + (f" +{len(names) - most}" if len(names) > most else "")


def _biome_y_bits(p):
    """(q504) The height a biome condition reads the biomes at, when not the top (Y 256)."""
    try:
        from custom_search import biome_y_mode, biome_y_of
        m = biome_y_mode(p)
    except Exception:
        return []
    return ["at surface"] if m == "surface" else [f"at Y {biome_y_of(p)}"] if m == "fixed" else []


def _yr(p, lo0, hi0, invert=False) -> str:
    lo = p.get("y_min", lo0)
    hi = p.get("y_max", hi0)
    if lo is None or hi is None or (int(lo) <= lo0 and int(hi) >= hi0):
        return ""
    return ("Y outside " if invert else "Y ") + f"{_n(lo)}…{_n(hi)}"


def auto_name(c: dict, zone=True) -> str:
    """(15/11) A short name from the settings that tell this condition apart:
    « Continentalness ≤ -11 500 · r 2 000 », « Village ×2 · abandoned · □ 512 »,
    « Stronghold ≥ 10 eyes ». Shown wherever the condition is named while it has no
    label of its own; nothing is stored (the session files do not change)."""
    t = c.get("type", "")
    p = c.get("params") or {}
    name = type_name(t)
    bits = []
    variant = p.get("variant")
    labels = {"abandoned": "abandoned", "not_abandoned": "not abandoned", "basement": "with basement",
              "no_basement": "no basement", "dense": "dense", "with_ship": "with ship",
              "without_ship": "no ship", "underground": "underground", "surface": "surface"}
    if t in ("climate_minmax", "climate_center", "noise_sample"):
        para = str(p.get("para") or "")
        inv = bool(p.get("invert"))
        if t == "climate_minmax":
            name = para + (" min" if int(p.get("locate", 0) or 0) == 1 else " max")
            name = _range(name, p.get("range"), inv)
        else:
            name = _range(para, p.get("range"), inv)
            if t == "noise_sample":
                name += f" {int(p.get('coverage_pct', 50) or 50)} %"
            else:
                name += " centre"
    elif t == "crunchiness":
        clim = {0: "Temperature", 1: "Humidity", 2: "Continentalness", 3: "Erosion", 5: "Weirdness"}
        name = f"Crunchiness {clim.get(int(p.get('climate', 2) or 2), '')}".strip()
        name += (" ≥ " if int(p.get("mode", 0) or 0) == 1 else " ≤ ") + _n(p.get("threshold", 0.1))
    elif t in ("height", "precise_y"):
        y = _yr(p, -64, 320, bool(p.get("invert")))
        name = (("Exact " if t == "precise_y" else "Approx ") + y) if y else type_name(t)
    elif t == "ravine":                              # (08/12)
        op = p.get("mode", "open") != "any"
        if op:
            bits.append("open")
        for k, w in (("min_len", "long"), ("min_depth", "deep" if op else "tall"), ("min_width", "wide")):
            v = int(p.get(k, 0) or 0)
            if v:
                bits.append(f"≥ {v} {w}")
    elif t in ("dungeon", "lava_lake"):
        y = "" if (p.get("y_min", 0), p.get("y_max", 255)) == (0, 255) else _yr(p, -64, 320)
        if variant in labels:
            bits.append(labels[variant])
        if y:
            bits.append(y)
    elif t == "biome_center":
        b = _biomes([p.get("biome_id")]) if p.get("biome_id") is not None else ""
        name = (b or name) + " centre"
        if int(p.get("min_size", 1) or 1) > 1:
            bits.append(f"≥ {_n(p['min_size'])} chunks²")
        if int(p.get("count", 1) or 1) > 1:
            bits.append(f"×{p['count']}")
        bits += _biome_y_bits(p)                                      # (q504)
    elif t in ("biome_filter", "biome_sample", "nether_biomes", "end_biomes"):
        inc = _biomes(p.get("biomes_incl"))
        exc = _biomes(p.get("biomes_excl"))
        if inc:
            name = inc
        if exc:
            name = (name if inc else type_name(t)) + " · not " + exc
        if t == "biome_sample":
            if p.get("mode") == "min_count":
                bits.append(f"≥ {_n(p.get('blocks_count', 0))} blocks")
            else:
                bits.append(f"{int(p.get('coverage_pct', 50) or 50)} %")
        if t in ("biome_filter", "biome_sample"):
            bits += _biome_y_bits(p)                                  # (q504)
    elif t == "first_stronghold":
        name = "Stronghold"
        if int(p.get("min_eyes", 0) or 0) > 0:
            bits.append(f"{'=' if p.get('exact_eyes') else '≥'} {p['min_eyes']} eyes")
        if p.get("maxy_enabled"):
            bits.append(f"Y ≥ {p.get('min_max_y', 60)}")
        if p.get("corrupt_enabled"):
            bits.append("broken portal")
    elif t == "elytra_spawn":
        bits.append(f"≤ {_n(p.get('radius', 10000))}")
    elif t == "spiral":
        st = int(p.get("step", 16) or 16)
        bits.append(f"step {_n(st)}")
        if places_text(p):
            bits.append(places_text(p))
    elif t == "ring":
        bits.append(ring_text(p))
    elif t == "distance":
        bits.append(distance_text(p))
    elif t == "logic_or":
        name, more = gate_text(p, short=True)                         # (q532)
        if more:
            bits.append(more)
    elif t == "difference":
        name = difference_text(p)
    else:
        if variant in labels:
            bits.append(labels[variant])
        if t == "village":
            for k, w in (("houses", "houses"), ("smiths", "forges")):
                r = p.get(k)
                if isinstance(r, (list, tuple)) and any(v is not None for v in r[:2]):
                    bits.append(_range(w, r))
        if t == "bastion" and p.get("starts"):
            st = {"units": "housing", "hoglin_stable": "stables", "treasure": "treasure", "bridge": "bridge"}
            bits.append("/".join(st.get(x, str(x)) for x in p["starts"]))
    inst = c.get("instances", 1)
    if t not in NO_INSTANCES and t not in NO_AREA:
        try:
            inst = int(inst)
        except (TypeError, ValueError):
            inst = 1
        if inst == 0:
            name = "No " + name[:1].lower() + name[1:]
        elif inst > 1:
            name += f" ×{inst}"
    z = _zone_short(c) if zone else ""
    out = " · ".join([name] + bits)
    return out + (f" · {z}" if z else "")


def named_auto(c: dict) -> bool:
    """the condition is shown under its automatic name (no label of its own)"""
    return not (c.get("label") or "").strip() and _auto_on()


def detail_text(c: dict) -> str:
    """(15/11) the list's second column: the area as before — or, under an automatic
    name (which already holds the area, the count, the main settings), only what
    the name does not say"""
    if not named_auto(c):
        return area_text(c)
    t = c.get("type", "")
    p = c.get("params") or {}
    bits = []
    if t == "climate_center":
        sc = int(p.get("scale", 16) or 16)
        mx = int(p.get("max_size", 0) or 0)
        bits.append(f"≥ {int(p.get('min_size', 1) or 1)}" + (f"…{mx}" if mx else "") + f" cells 1:{sc}")
    if t in ("climate_minmax", "climate_center", "noise_sample") and int(p.get("nmax", -1) or -1) == -2:
        from condition_types import octave_display      # (12/12) the map's numbering
        bits.append("octaves " + "+".join(octave_display(p.get("para", "Temperature"), x)
                                          for x in (p.get("octaves") or [])))   # (q446) picked
    elif t in ("climate_minmax", "climate_center", "noise_sample") and int(p.get("nmax", -1) or -1) >= 0:
        bits.append(f"octaves ≤ {int(p['nmax'])}")
    if t == "precise_y" and not p.get("caves", True):
        bits.append("no caves")
    if c.get("dy_on"):
        bits.append(f"ΔY ≤ {int(c.get('dy_max', 0) or 0)}")
    zs = _zone_short(c)
    if zs == "box":
        x1, z1, x2, z2 = (int(c.get(k, 0) or 0) for k in ("x1", "z1", "x2", "z2"))
        zs = f"({x1}, {z1}) → ({x2}, {z2})"
    elif zs.startswith("r "):
        zs = "r ≤ " + zs[2:]
    return (origin_text(c) + " · ".join(([zs] if zs else []) + bits)).rstrip(" ·")


def _zone_short(c: dict) -> str:
    """r 2 000 · □ 512 · box — the area, in a few characters"""
    t = c.get("type", "")
    if t in NO_AREA or TYPE_INFO.get(t, {}).get("no_area") or t == "first_stronghold":
        return ""
    rmax = int(c.get("rmax", 0) or 0)
    if not rmax and c.get("area_mode") == 0 and int(c.get("radial", 0) or 0) > 0:
        rmax = int(c["radial"]) + 1
    if rmax:
        return f"r {_n(rmax - 1)}"
    x1, z1, x2, z2 = (int(c.get(k, 0) or 0) for k in ("x1", "z1", "x2", "z2"))
    if x1 == x2 and z1 == z2:
        return ""
    if x1 == -x2 and z1 == -z2 and x2 - x1 == z2 - z1:
        return f"□ {_n(x2 - x1)}"
    return "box"


def places_text(p: dict) -> str:
    """(q522) « ≥ 3 places, 500 apart » of a spiral that counts, "" otherwise"""
    from custom_search import spiral_places
    n, d = spiral_places(p)
    return "" if n <= 1 else f"≥ {n} places" + (f", {_n(d)} apart" if d else "")


def distance_text(p: dict) -> str:
    """(q522) « 100 … 900 blocks »"""
    from custom_search import distance_middle, distance_range
    lo, hi = distance_range(p)
    return (f"{_n(lo)} … {_n(hi)} blocks" if lo and hi else f"≤ {_n(hi)} blocks" if hi else
            f"≥ {_n(lo)} blocks" if lo else "any distance") + (" · middle" if distance_middle(p) else "")   # (23/12)


def ring_text(p: dict) -> str:
    """(q520) « r 88 · ≥ 15 of 16 », (q532) « r 100 … 250 · … »"""
    from custom_search import ring_need, ring_points, ring_radii
    rr = ring_radii(p)
    return (f"r {_n(rr[0])}" + (f" … {_n(rr[-1])}" if len(rr) > 1 else "")
            + f" · ≥ {ring_need(p)} of {len(ring_points(p))}")


def gate_text(p: dict, short=False):
    """(q532) (name, « at least 6 pass ») of an OR gate in its mode"""
    from custom_search import gate_mode
    m, k = gate_mode(p), int(p.get("min_pass", 1) or 1)
    return {"any": ("OR logic gate", ""), "all": ("AND logic gate", "" if short else "all pass"),
            "at_least": ("OR logic gate", f"≥ {k} pass" if short else f"at least {k} pass"),
            "at_most": ("Logic gate", f"≤ {k} pass" if short else f"at most {k} pass"),
            "exactly": ("Logic gate", f"= {k} pass" if short else f"exactly {k} pass"),
            "none": ("Logic gate", "none passes")}[m]


def difference_text(p: dict) -> str:
    """(q532) « Height difference ≥ 50 »"""
    w = str(p.get("what") or "height")
    return _range(("Height" if w == "height" else w) + " difference",
                  [None if v in ("", None) else v for v in (list(p.get("range") or ()) + [None, None])[:2]])


def origin_text(c: dict) -> str:
    """(q519) « from 0, 0 · » before the area of a linked condition measured from the origin."""
    return "from 0, 0 · " if c.get("from_origin") and (c.get("_parent") or c.get("relative")) else ""


def area_text(c: dict) -> str:
    """Short human description of the search area / main parameter."""
    return (origin_text(c) + _area_text(c)).rstrip(" ·")


def _area_text(c: dict) -> str:
    t = c.get("type", "")
    p = c.get("params", {})
    if t in NO_AREA:
        if t == "crunchiness":
            return f"score {'≤' if int(p.get('mode', 0)) == 0 else '≥'} {p.get('threshold', 0.1):g}"
        if t == "ring":                                                # (q520)
            return ring_text(p)
        if t == "distance":                                            # (q522)
            return distance_text(p)
        if t == "logic_or":                                            # (19/10, q532)
            return gate_text(p)[1]
        return ""
    if t == "elytra_spawn":                       # (24/10) its own radius, no area
        try:
            r = int(p.get("radius", 10000) or 10000)
        except (TypeError, ValueError):
            r = 10000
        return f"≤ {r:,} blocks".replace(",", " ") + ("" if p.get("ortho", True) else " · in portal only")
    if t == "climate_center":                     # flood fill: size and scale
        sc = int(p.get("scale", 16) or 16)
        mx = int(p.get("max_size", 0) or 0)
        base = f"≥ {int(p.get('min_size', 1) or 1)}" + (f"…{mx}" if mx else "") + f" cells 1:{sc}"
        x1, z1, x2, z2 = (int(c.get(k, 0)) for k in ("x1", "z1", "x2", "z2"))
        if not int(c.get("rmax", 0) or 0) and x1 == x2 and z1 == z2:
            return base + f" · within ±{128 * sc}"
    elif t == "spiral":
        _st = int(p.get('step', 16) or 512)
        base = (f"step {_st // 16} chunk{'s' if _st != 16 else ''}"
                if p.get("step_unit") == "chunks" and _st % 16 == 0
                else f"step {_st} block{'s' if _st != 1 else ''}") + (f" · {places_text(p)}" if places_text(p) else "")
    else:
        base = ""
    rmax = int(c.get("rmax", 0) or 0)
    if not rmax and c.get("area_mode") == 0 and int(c.get("radial", 0) or 0) > 0:
        rmax = int(c["radial"]) + 1
    if t == "first_stronghold":
        bits = []
        if int(p.get("min_eyes", 0) or 0) > 0:
            bits.append(f"{'=' if p.get('exact_eyes') else '≥'}{p['min_eyes']} eyes")
        if p.get("maxy_enabled"):
            what = "room Y" if p.get("maxy_target") == "room" else "top Y"
            bits.append(f"{what} ≥ {p.get('min_max_y', 60)}")
        if p.get("corrupt_enabled"):
            bits.append("broken portal")
        if str(p.get("sh_scope", "")) == "All 128" or (not p.get("sh_scope") and p.get("scan_128")):
            bits.append("any of 128")
        elif str(p.get("sh_scope", "")) == "Ring 3":
            bits.append("first ring")
        if p.get("sh_anchor") == "portal":
            bits.append("@ end portal")
        return " · ".join(bits) or "exists"
    if rmax:
        zone = f"r ≤ {rmax - 1}"
    else:
        x1, z1, x2, z2 = (int(c.get(k, 0)) for k in ("x1", "z1", "x2", "z2"))
        if x1 == -x2 and z1 == -z2 and x2 - x1 == z2 - z1:
            zone = f"□ {x2 - x1}"
        else:
            zone = f"({x1}, {z1}) → ({x2}, {z2})"
    if t in ("height", "precise_y"):
        zone += f" · Y {p.get('y_min', '?')}…{p.get('y_max', '?')}"
    if t in ("dungeon", "lava_lake"):              # (10/10) Y only when narrowed
        lo, hi = int(p.get("y_min", 0) or 0), int(p.get("y_max", 255) if p.get("y_max") is not None else 255)
        if (lo, hi) != (0, 255):
            zone += f" · Y {lo}…{hi}"
        if t == "lava_lake" and p.get("variant") in ("underground", "surface"):
            zone += f" · {p['variant']}"
        if c.get("dy_on"):                         # (10/10 ter) height link to the parent
            zone += f" · ΔY ≤ {int(c.get('dy_max', 0) or 0)}"
    inst = c.get("instances", 1)
    if t not in NO_INSTANCES:
        if inst == 0:
            zone = "none in " + zone
        elif inst and int(inst) > 1:
            zone += f" · ×{inst}"
    return (base + " · " + zone) if base else zone


def new_condition(t: str) -> dict:
    """A fresh condition of type t with the editor defaults."""
    info = TYPE_INFO.get(t, {})
    params = {}
    for k, spec in info.get("params", {}).items():
        d = spec.get("default")
        if spec.get("type") == "dual_height_slider":
            lo, hi = d if d else (spec.get("min", -64), spec.get("max", 320))
            params["y_min"], params["y_max"] = lo, hi
            continue
        params[k] = copy.deepcopy(d)
    c = {"type": t, "label": "", "enabled": True, "relative": 0, "params": params,
         "instances": 1, "ignore_ref": False}
    if t in NO_AREA:
        c.update(area_mode=1, radial=0, rmax=0, x1=0, z1=0, x2=0, z2=0, square_side=0)
    elif info.get("no_area"):
        c.update(area_mode=1, square_side=60_000_000, radial=0, rmax=0,
                 x1=-30_000_000, z1=-30_000_000, x2=30_000_000, z2=30_000_000)
    else:
        # area 0 by default (01/10): the user types the size he wants; before,
        # every new condition started at 1 024 blocks (2 048 for a spiral)
        c.update(area_mode=0, radial=0, rmax=0, x1=0, z1=0, x2=0, z2=0, square_side=0)
    if info.get("requires_at"):
        c["at_x"], c["at_z"] = 0, 0
    return c


_GEOM_KEYS = ("area_mode", "radial", "rmax", "square_side", "x1", "z1", "x2", "z2")


def convert_condition(old: dict, t: str) -> dict:
    """"Change type" (08/10): a fresh condition of type t that keeps everything
    of `old` that means the same thing for t — label, enabled, the area (when
    both types have one), the instances / ignore-the-parent's-instance options,
    the "at" centre, and every parameter both types have with a value t accepts
    (same kind; a choice among t's options). Before: only the area, and not even
    that (the test looked at a key the new condition never has) → a structure
    changed into another one lost its precise radius."""
    c = new_condition(t)
    for k in ("label", "enabled"):
        if k in old:
            c[k] = copy.deepcopy(old[k])
    ot = old.get("type", "")
    if t not in NO_AREA and ot not in NO_AREA and not TYPE_INFO.get(t, {}).get("no_area") \
            and not TYPE_INFO.get(ot, {}).get("no_area"):
        for k in _GEOM_KEYS:
            if k in old:
                c[k] = copy.deepcopy(old[k])
        if "at_x" in c and "at_x" in old:
            c["at_x"], c["at_z"] = old.get("at_x", 0), old.get("at_z", 0)
    if t not in NO_INSTANCES and ot not in NO_INSTANCES and "instances" in old:
        c["instances"] = old["instances"]
    if "ignore_ref" in old:
        c["ignore_ref"] = bool(old["ignore_ref"])
    if old.get("from_origin") and t not in NO_ORIGIN:
        c["from_origin"] = True
    if t in ("dungeon", "lava_lake") and "dy_on" in old:     # (10/10 ter)
        c["dy_on"], c["dy_max"] = bool(old["dy_on"]), int(old.get("dy_max", 8) or 8)
    specs = TYPE_INFO.get(t, {}).get("params", {})
    op = old.get("params") or {}
    for k, v in op.items():
        if k not in c["params"]:
            continue
        d = c["params"][k]
        spec = specs.get(k, {})
        opts = spec.get("options")
        if opts is not None and v not in opts:
            continue
        if d is None or v is None:
            if d is None:
                c["params"][k] = copy.deepcopy(v)
            continue
        if isinstance(d, bool) != isinstance(v, bool):
            continue
        num = (int, float)
        if isinstance(d, num) and isinstance(v, num):
            c["params"][k] = type(d)(v) if not isinstance(d, bool) else bool(v)
        elif type(d) is type(v):
            c["params"][k] = copy.deepcopy(v)
    return c


class SessionModel(QObject):
    """Tree of conditions + undo-free, signal-driven editing."""
    changed = Signal()                     # structure or content changed
    selectionChanged = Signal(int)         # uid (0 = none)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.conds: list[dict] = []
        self.name = "Untitled session"
        self.path = None
        self.dirty = False

    # ── ids / tree helpers ──────────────────────────────────────────────────
    def get(self, uid):
        for c in self.conds:
            if c["_uid"] == uid:
                return c
        return None

    def children(self, uid):
        return [c for c in self.conds if c.get("_parent", 0) == uid]

    def roots(self):
        return self.children(0)

    def depth(self, uid):
        d, c = 0, self.get(uid)
        while c and c.get("_parent", 0):
            d += 1
            c = self.get(c["_parent"])
        return d

    def subtree(self, uid):
        out = []

        def walk(u):
            for ch in self.children(u):
                out.append(ch["_uid"])
                walk(ch["_uid"])
        walk(uid)
        return out

    def ancestors_enabled(self, uid):
        c = self.get(uid)
        while c:
            if not c.get("enabled", True):
                return False
            c = self.get(c.get("_parent", 0)) if c.get("_parent", 0) else None
        return True

    def _reorder(self):
        """Flat order = depth-first walk (stable within siblings)."""
        order = []

        def walk(u):
            for ch in [c for c in self.conds if c.get("_parent", 0) == u]:
                order.append(ch)
                walk(ch["_uid"])
        walk(0)
        # orphans (should not happen) are appended as roots
        seen = {id(c) for c in order}
        for c in self.conds:
            if id(c) not in seen:
                c["_parent"] = 0
                order.append(c)
        self.conds = order

    def _touch(self, what="Edit"):
        self._reorder()
        self.dirty = True
        self._push(what)
        self.changed.emit()

    # ── undo / redo (27/09): a snapshot of the tree after every change ──────
    HISTORY = 300

    def _snap(self):
        return [copy.deepcopy(c) for c in self.conds]

    def _reset_history(self):
        self._hist = [(self._snap(), "")]
        self._hi = 0

    def _push(self, what):
        if not hasattr(self, "_hist"):
            self._reset_history()
            return
        del self._hist[self._hi + 1:]              # a new change drops the redo branch
        self._hist.append((self._snap(), what))
        if len(self._hist) > self.HISTORY:
            self._hist.pop(0)
        self._hi = len(self._hist) - 1

    def can_undo(self):
        return getattr(self, "_hi", 0) > 0

    def can_redo(self):
        return hasattr(self, "_hist") and self._hi < len(self._hist) - 1

    def undo_text(self):
        return self._hist[self._hi][1] if self.can_undo() else ""

    def redo_text(self):
        return self._hist[self._hi + 1][1] if self.can_redo() else ""

    def undo(self):
        if not self.can_undo():
            return ""
        what = self._hist[self._hi][1]
        self._hi -= 1
        self.conds = [copy.deepcopy(c) for c in self._hist[self._hi][0]]
        self.dirty = True
        self.changed.emit()
        return what

    def redo(self):
        if not self.can_redo():
            return ""
        self._hi += 1
        self.conds = [copy.deepcopy(c) for c in self._hist[self._hi][0]]
        self.dirty = True
        self.changed.emit()
        return self._hist[self._hi][1]

    # ── import / export ─────────────────────────────────────────────────────
    def load(self, conditions, name=None, path=None):
        """Replace the session with engine-format conditions (links = relative)."""
        conds = [copy.deepcopy(c) for c in conditions]
        uids = [next(_uid) for _ in conds]
        for i, c in enumerate(conds):
            c["_uid"] = uids[i]
            r = int(c.get("relative", 0) or 0)
            c["_parent"] = uids[r - 1] if 0 < r <= len(conds) and r != i + 1 else 0
            for k in ("_orig_relative", "_rel_in_batch", "parent_idx"):
                c.pop(k, None)
        # break cycles: any node whose ancestor chain loops is re-rooted
        by = {c["_uid"]: c for c in conds}
        for c in conds:
            seen, p = {c["_uid"]}, c.get("_parent", 0)
            while p:
                if p in seen:
                    c["_parent"] = 0
                    break
                seen.add(p)
                p = by[p].get("_parent", 0) if p in by else 0
        self.conds = conds
        self.name = name or self.name
        self.path = path
        self._reorder()
        self.dirty = False
        self._reset_history()
        self.changed.emit()

    def export(self, only=None):
        """Engine-format list (deep copies): `relative` = 1-based parent position.
        `only`: optional set of uids (their links outside the set go to origin)."""
        src = [c for c in self.conds if only is None or c["_uid"] in only]
        pos = {c["_uid"]: i + 1 for i, c in enumerate(src)}
        out = []
        for c in src:
            d = {k: copy.deepcopy(v) for k, v in c.items() if not k.startswith("_")}
            d["relative"] = pos.get(c.get("_parent", 0), 0)
            out.append(d)
        return out

    # ── editing ─────────────────────────────────────────────────────────────
    def add(self, cond, parent=0, after=None):
        c = copy.deepcopy(cond)
        c["_uid"] = next(_uid)
        c["_parent"] = parent if (parent and self.get(parent)) else 0
        if after and self.get(after):
            i = self.conds.index(self.get(after)) + 1
            self.conds.insert(i, c)
        else:
            self.conds.append(c)
        self._touch("Add a condition")
        return c["_uid"]

    def update(self, uid, cond):
        c = self.get(uid)
        if c is None:
            return
        keep = {k: c[k] for k in ("_uid", "_parent")}
        c.clear()
        c.update(copy.deepcopy({k: v for k, v in cond.items() if not k.startswith("_")}))
        c.update(keep)
        self._touch("Edit a condition")

    def update_many(self, conds_by_uid, what="Edit conditions"):
        """(22/10) Several conditions edited at once: one undo step."""
        n = 0
        for uid, cond in conds_by_uid.items():
            c = self.get(uid)
            if c is None:
                continue
            keep = {k: c[k] for k in ("_uid", "_parent")}
            c.clear()
            c.update(copy.deepcopy({k: v for k, v in cond.items() if not k.startswith("_")}))
            c.update(keep)
            n += 1
        if n:
            self._touch(what)
        return n

    def remove(self, uids):
        """Removes exactly these conditions (08/10). The conditions linked to a
        removed one stay, relative to the origin (0, 0) — before, the whole
        subtree went with it. Returns the number of conditions re-rooted."""
        drop = {u for u in uids if self.get(u) is not None}
        moved = 0
        for c in self.conds:
            if c["_uid"] not in drop and c.get("_parent", 0) in drop:
                c["_parent"] = 0
                moved += 1
        self.conds = [c for c in self.conds if c["_uid"] not in drop]
        self._touch(f"Remove {len(drop)} condition{'s' if len(drop) != 1 else ''}")
        return moved

    def set_enabled(self, uid, on):
        c = self.get(uid)
        if c is not None:
            c["enabled"] = bool(on)
            self._touch("Enable a condition" if on else "Disable a condition")

    def reparent(self, uid, new_parent, before=None):
        """Move uid (with its subtree) under new_parent (0 = root), optionally
        before sibling `before`. Refuses to move a node into its own subtree."""
        c = self.get(uid)
        if c is None or uid == new_parent or new_parent in self.subtree(uid):
            return False
        c["_parent"] = new_parent if self.get(new_parent) else 0
        self.conds.remove(c)
        if before and self.get(before):
            self.conds.insert(self.conds.index(self.get(before)), c)
        else:
            self.conds.append(c)
        self._touch("Move a condition")
        return True

    def reparent_many(self, uids, new_parent):
        """(22/10) Several conditions under one parent in one step (one undo).
        A selected condition whose parent is selected too keeps that parent
        (the subtree moves with it). Returns how many moved."""
        sel = [u for u in uids if self.get(u) is not None]
        sset = set(sel)
        roots = [u for u in sel if self.get(u).get("_parent", 0) not in sset]
        if new_parent and (self.get(new_parent) is None or
                           any(new_parent == u or new_parent in self.subtree(u) for u in roots)):
            return 0
        n = 0
        for u in roots:
            c = self.get(u)
            if c.get("_parent", 0) != new_parent:
                c["_parent"] = new_parent
                self.conds.remove(c); self.conds.append(c)
                n += 1
        if n:
            self._touch("Change the parent" if n == 1 else f"Change the parent of {n} conditions")
        return n

    def move(self, uid, delta):
        """Move among its siblings (delta = -1 up, +1 down)."""
        c = self.get(uid)
        if c is None:
            return
        sib = self.children(c.get("_parent", 0))
        i = sib.index(c)
        j = i + delta
        if not 0 <= j < len(sib):
            return
        a, b = self.conds.index(sib[i]), self.conds.index(sib[j])
        self.conds[a], self.conds[b] = self.conds[b], self.conds[a]
        self._touch("Reorder")

    def duplicate(self, uid):
        c = self.get(uid)
        if c is None:
            return 0
        mapping = {}
        new_uid = None
        for u in [uid] + self.subtree(uid):
            src = self.get(u)
            d = copy.deepcopy(src)
            d["_uid"] = next(_uid)
            mapping[u] = d["_uid"]
            d["_parent"] = mapping.get(src.get("_parent", 0), src.get("_parent", 0))
            if u == uid:
                new_uid = d["_uid"]
                if d.get("label"):
                    d["label"] = d["label"] + " (copy)"
            self.conds.append(d)
        self._touch("Duplicate")
        return new_uid

    def clear(self):
        self.conds = []
        self._touch("Clear")

    # ── clipboard (cubiomes-viewer compatible hex + SSA extension) ──────────
    def copy_text(self, uids):
        """Selected conditions (+ their subtrees) as text: one '#Cond:' hex line
        (readable by cubiomes-viewer) followed by '#SSAx:' (exact SSA copy)."""
        import json
        from cubiomes_session_writer import _SSA_ONLY, _SSA_TO_F, _encode_condition, origin_link
        keep = []
        for u in uids:
            keep.append(u)
            keep.extend(self.subtree(u))
        sel = [c["_uid"] for c in self.conds if c["_uid"] in set(keep)]
        conds = self.export(only=set(sel))
        lines = []
        for i, c in enumerate(conds, start=1):
            full = dict(origin_link(c, conds), save=i)
            if c.get("type") in _SSA_TO_F and c.get("type") not in _SSA_ONLY:
                try:
                    lines.append("#Cond: " + _encode_condition(full, i))
                    lines.append("#Desc: #SSAx: " + json.dumps(full, separators=(",", ":")))
                    continue
                except Exception:
                    pass
            lines.append("#Desc: #SSA: " + json.dumps(full, separators=(",", ":")))
        return "\n".join(lines)

    def paste_text(self, text, parent=0):
        """Append pasted conditions (cubiomes-viewer hex or SSA text).
        Links inside the pasted block are kept; roots go under `parent`."""
        from cubiomes_session import parse_conditions_from_text
        r = parse_conditions_from_text(text)
        conds = r.get("conditions", [])
        if not conds:
            return 0, r.get("unsupported", [])
        uids = [next(_uid) for _ in conds]
        for i, c in enumerate(conds):
            rel = int(c.get("relative", 0) or 0) if c.get("_rel_in_batch", True) else 0
            for k in ("_orig_relative", "_rel_in_batch", "parent_idx", "save"):
                c.pop(k, None)
            c["_uid"] = uids[i]
            c["_parent"] = uids[rel - 1] if 0 < rel <= len(conds) and rel != i + 1 else parent
            self.conds.append(c)
        self._touch("Paste")
        return len(conds), r.get("unsupported", [])
