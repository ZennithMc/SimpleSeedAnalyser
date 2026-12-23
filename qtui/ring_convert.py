"""
qtui/ring_convert.py — (q521) an OR « at least K » whose conditions are the same test at N points
of a circle, written by hand (sol 0, sol 22, sol 45…), as one Ring iterator.

find(model, uid)     → (what to change, "") or (None, why not)
convert(model, uids) → how many were changed (one undo step)
Only when the ring tests exactly the same places: every search result stays the same.
"""
from __future__ import annotations

import math
import os

from custom_search import RING_MAX, ring_points

_BOX = ("x1", "z1", "x2", "z2")
_OWN = ("_uid", "_parent", "label", "save") + _BOX + ("rmax", "radial", "square_side", "area_mode", "at_x", "at_z")


def _plain(v):
    """Compared by value: (None, "-1300") and [None, "-1300"] are the same range."""
    if isinstance(v, dict):
        return tuple(sorted((k, _plain(x)) for k, x in v.items()))
    if isinstance(v, (list, tuple)):
        return tuple(_plain(x) for x in v)
    return v


def _label(labels):
    """« sol 0 W<=3000 », « sol 22 W<=3000 »… → « sol W<=3000 »"""
    if any(not t for t in labels):
        return ""
    a = os.path.commonprefix(labels)
    a = a[:a.rfind(" ") + 1]                                 # (whole words)
    b = os.path.commonprefix([t[len(a):][::-1] for t in labels])[::-1]
    b = b[b.find(" "):] if " " in b else ""
    t = " ".join((a.strip() + " " + b.strip()).split())
    return t if len(t) >= 2 else ""


def _circle(at, n, w, h):
    """(radius, half a step?, corner x, corner z): the ring whose points, moved by the corner of the
    areas (w x h, around their point), are exactly `at`; None when there is none."""
    want = sorted(at)
    mx, mz = sum(p[0] for p in at) / n, sum(p[1] for p in at) / n
    near = lambda v: (round(v), round(v) - 1, round(v) + 1)
    for ox in near(mx):
        for oz in near(mz):
            if not (-w - 1 <= ox <= 1 and -h - 1 <= oz <= 1):         # (a circle centred elsewhere)
                continue
            r0 = sum(math.hypot(x - ox, z - oz) for x, z in at) / n
            for r in near(r0):
                for half in (False, True):
                    if r >= 1 and sorted((dx + ox, dz + oz) for _d, dx, dz in ring_points(
                            dict(radius=r, points=n, half=half))) == want:
                        return r, half, ox, oz
    return None


def find(model, uid):
    g = model.get(uid)
    if g is None or g.get("type") != "logic_or":
        return None, "not an OR gate"
    kids = [c for c in model.conds if c.get("_parent") == uid]
    n = len(kids)
    if n < 3:
        return None, "a ring needs 3 conditions or more"
    if n > RING_MAX:
        return None, f"a ring has {RING_MAX} points at most"
    if any(not c.get("enabled", True) for c in kids):
        return None, "one of its conditions is disabled"
    under = {c["_uid"] for c in kids}
    if any(c.get("_parent") in under for c in model.conds):
        return None, "some of its conditions have conditions of their own"
    if any(c.get("from_origin") or c.get("ignore_ref") or c.get("dy_on") for c in kids):
        return None, "one of its conditions is not simply placed around the gate"
    # height tests are placed by their centre (at_x, at_z); the others are boxes
    spots = all("at_x" in c for c in kids)
    if not spots and any(int(c.get("rmax", 0) or 0) or (c.get("area_mode") == 0 and int(c.get("radial", 0) or 0))
                         or "at_x" in c for c in kids):
        return None, "its conditions are not placed on a circle around the gate"
    same = [{k: _plain(v) for k, v in c.items() if k not in _OWN and not k.startswith("_")} for c in kids]
    if any(s != same[0] for s in same[1:]):
        return None, "its conditions do not all test the same thing"
    if spots:
        shapes = {(int(c.get("rmax", 0) or 0), int(c.get("radial", 0) or 0), c.get("area_mode"))
                  + tuple(int(c.get(k, 0) or 0) - int(c.get("at_" + k[0], 0) or 0) for k in _BOX) for c in kids}
        at = [(int(c.get("at_x", 0) or 0), int(c.get("at_z", 0) or 0)) for c in kids]
        w = h = 0
    else:
        boxes = []
        for c in kids:
            x1, z1, x2, z2 = (int(c.get(k, 0) or 0) for k in _BOX)
            boxes.append((min(x1, x2), min(z1, z2), max(x1, x2), max(z1, z2)))
        shapes = {(b[2] - b[0], b[3] - b[1]) for b in boxes}
        w, h = boxes[0][2] - boxes[0][0], boxes[0][3] - boxes[0][1]
        at = [(b[0], b[1]) for b in boxes]
    if len(shapes) != 1:
        return None, "its areas do not all have the same size"
    got = _circle(at, n, w, h)
    if got is None:
        return None, "its areas are not at equal distances on a circle around the gate"
    r, half, ox, oz = got
    from custom_search import gate_bounds                       # (q532) « at least » only: a ring has no upper limit
    need, most = gate_bounds(g.get("params"), n)
    if most is not None or need > n:
        return None, "it does not ask for at least a number of its conditions"
    return dict(uid=uid, kids=[c["_uid"] for c in kids], radius=r, points=n, min_pass=need, half=half,
                box=None if spots else (ox, oz, ox + w, oz + h), label=_label([(c.get("label") or "").strip() for c in kids])), ""


def candidates(model):
    return [c["_uid"] for c in model.conds if c.get("type") == "logic_or" and find(model, c["_uid"])[0]]


def convert(model, uids):
    plans = [p for p in (find(model, u)[0] for u in uids) if p]
    for p in plans:
        g = model.get(p["uid"])
        g["type"] = "ring"
        g["params"] = dict(radius=p["radius"], points=p["points"], min_pass=p["min_pass"], half=p["half"])
        k = model.get(p["kids"][0])
        k["label"] = p["label"] or k.get("label", "")
        if p["box"] is None:                      # placed by its centre: on the point itself
            ax, az = int(k["at_x"]), int(k["at_z"])
            k.update(at_x=0, at_z=0, x1=int(k["x1"]) - ax, x2=int(k["x2"]) - ax,
                     z1=int(k["z1"]) - az, z2=int(k["z2"]) - az)
        else:
            x1, z1, x2, z2 = p["box"]
            k.update(x1=x1, z1=z1, x2=x2, z2=z2, rmax=0, radial=0)
            if x1 == -x2 and z1 == -z2 and x2 == z2:
                k.update(area_mode=1, square_side=x2 - x1)
            else:
                k.update(area_mode=2, square_side=0)
        drop = set(p["kids"][1:])
        model.conds = [c for c in model.conds if c["_uid"] not in drop]
    if plans:
        model._touch("Convert to a ring" if len(plans) == 1 else f"Convert {len(plans)} gates to rings")
    return len(plans)


def saved(model, uids):
    """How many conditions fewer it makes."""
    return sum(len(p["kids"]) - 1 for p in (find(model, u)[0] for u in uids) if p)
