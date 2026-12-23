"""
qtui/hits_view.py — (q518) what a clicked result shows on the map: its conditions, by group.

A session can hold more than a hundred conditions: a number or a label for each hid the map. Here
the conditions are grouped as the session groups them — one group per OR gate (the 16 points of a
ring…), one for the conditions checked at an iterator's spot, one per structure — and each group
has a colour.
  Simple    a dot where each condition is satisfied, the icon for a structure. No text.
  Detailed  + the points of a ring joined, a hollow dot where one was not found, one name per
            group with its score (15/16), and a panel of the groups (a click opens one).
In both, the point under the cursor shows its card (name, place, value) and its zone, and the
other groups fade. The numbers hidden from the panel are MapView.legend_hidden, as before.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap

from . import struct_icons, theme

PALETTE = ("#4cc2ff", "#ff9f43", "#b388ff", "#2ee6a6", "#ffd84d", "#ff6b8b", "#7d9bff", "#9be15d")
DARK = QColor(8, 12, 20, 215)
# conditions with an icon that are not a place of their own (drawn as a dot)
NOT_PLACES = ("climate", "biome", "nether_biomes", "end_biomes", "height", "precise_y", "noise",
              "crunchiness", "slime", "spawn", "scale_", "logic_", "spiral", "ring", "distance")
GATES = ("logic_or", "logic_not", "ring", "distance")
SCALES = ("scale_to_nether", "scale_to_overworld")
LEFT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
RIGHT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight


def short(name):
    """« Falaise : >= 15/16 directions » → « Falaise » (its score is written beside)."""
    for sep in (" : ", ": "):
        if sep in name:
            return name.split(sep)[0].strip() or name
    return name


def build(active, anchors, pos, status, zone_of, dim_of):
    """The groups of an explained seed. status: #n -> ok / alt / skip / fail / culprit."""
    from .session_model import display_name, icon_type, type_color
    n = len(active)
    by = {}

    def parent(i):
        r = int(active[i].get("relative", 0) or 0)
        return r - 1 if 1 <= r <= n and r - 1 != i else None

    def owners(i):                       # the gates and iterators over it, the nearest first
        out, seen = [], set()
        i = parent(i)
        while i is not None and i not in seen:
            seen.add(i)
            if active[i].get("type") in GATES + ("spiral",) and i in by:     # (parents come first)
                out.append(i)
            i = parent(i)
        return out
    groups = []

    def add(key, **kw):
        g = by[key] = dict(items=[], **kw)
        groups.append(g)
        return g
    colours = 0
    for i, c in enumerate(active):
        t = c.get("type", "")
        own = owners(i)
        if t in SCALES:
            continue
        inside = next((k for k in reversed(own) if active[k].get("type") in ("logic_not", "ring")
                       or (active[k].get("params") or {}).get("mode") == "none"), None)      # (q532) a gate « None »
        if inside is not None:           # what a NOT holds has no place: the NOT says it all;
            by[inside]["nums"].append(i + 1)     # what a ring holds: its points (q520)
            continue
        num, st = i + 1, status.get(i + 1)
        if t in GATES or t == "spiral":
            kids = [k + 1 for k in range(n) if parent(k) == i]
            g = add(i, kind={"logic_or": "or", "logic_not": "not"}.get(t, "iter"), name=display_name(c), nums=[num],
                    ok=st == "ok", bad=st == "culprit", score=(sum(status.get(k) == "ok" for k in kids), len(kids)),
                    pos=pos[i], dim=0, color="#ffffff")
            if t == "logic_or":                          # (q532) its mode
                from custom_search import gate_bounds
                most = gate_bounds(c.get("params"), len(kids))[1]
                if most == 0:
                    g["kind"], g["score"] = "not", None
                elif most is not None:
                    g["score"] = (g["score"][0], most)
            if t in ("logic_or", "ring") and g["kind"] != "not":
                g["kind"] = "or"
                g["color"] = PALETTE[colours % len(PALETTE)]
                colours += 1
            if t == "distance":                          # (q522) a line between the places compared
                g["kind"], g["color"] = "dist", "#ffd24a"
                from custom_search import distance_middle
                at = [k for k in range(n) if parent(k) == i and pos[k] is not None]
                if distance_middle(c.get("params")):     # (23/12) the ends only: the others are in between
                    ends = [k for k in range(n) if parent(k) == i][:2]
                    at, g["middle"] = [k for k in at if k in ends], True
                g["pair"], g["dim"] = [tuple(pos[k][:2]) for k in at], int(dim_of(active[at[0]]) or 0) if at else 0
            if t == "spiral" and len(c.get("_ring") or ()) > 1:            # (q522) the places it counted
                for k, (px, pz, _ok) in enumerate(c["_ring"]):
                    g["items"].append(dict(num=num, name=f"Place {k + 1} of {len(c['_ring'])}", pos=(px, pz), st="ok",
                                           dim=0, icon=None, i=i, color="#ffffff", place=True,
                                           zone=dict(shape="circle", cx=px, cz=pz, r=1, dim=0)))
                g["places"] = len(c["_ring"])
            if t == "ring":                              # (q520) one dot per point of the circle
                from custom_search import ring_points, ring_radii
                pts = c.get("_ring") or []
                if len(ring_radii(c.get("params"))) > 1 and pts and pos[i] is not None:      # (q532) the size found
                    size = round(math.hypot(pts[0][0] - pos[i][0], pts[0][1] - pos[i][1]))
                    g["name"] = f"r {size}  ·  {(c.get('label') or '').strip() or 'Ring iterator'}"
                g["score"] = (sum(1 for q in pts if q[2]), len(ring_points(c.get("params"))))
                kid = next((active[k - 1] for k in kids), None)
                what = display_name(kid) if len(kids) == 1 else f"{len(kids)} conditions"
                for (deg, _dx, _dz), (px, pz, okp) in zip(ring_points(c.get("params")), pts):
                    z = zone_of(kid, (px, pz), label="") if kid is not None else None
                    d = int(dim_of(kid) or 0) if kid is not None else 0
                    g["items"].append(dict(num=num, name=f"{deg:g}°  {what}", pos=(px, pz) if okp else None,
                                           st="ok" if okp else "alt", dim=d, icon=None, i=i,
                                           zone=z or dict(shape="circle", cx=px, cz=pz, r=1, dim=d), color=g["color"]))
                g["items"].sort(key=lambda it: float(it["name"].split("°")[0]))
            continue
        place = struct_icons.known(t) and not t.startswith(NOT_PLACES)
        d = int(dim_of(c) or 0)
        it = dict(num=num, name=display_name(c), pos=pos[i] if t != "crunchiness" else None, st=st, dim=d,
                  zone=zone_of(c, anchors[i], label="") if anchors[i] is not None else None,
                  icon=icon_type(c) if place else None, color=type_color(icon_type(c)), i=i)
        if own and active[own[0]].get("type") == "logic_or":
            g = by[own[0]]
        elif place or t == "crunchiness":
            g = add(("one", i), kind="one", name=it["name"], nums=[], color=it["color"], dim=d,
                    icon=icon_type(c), pos=it["pos"], ok=st == "ok", bad=st == "culprit")
        elif own:
            g = by[own[0]]
        else:
            g = by.get(("at", pos[i], d)) or add(("at", pos[i], d), kind="at", name=it["name"], nums=[], dim=d,
                                                 color=it["color"], pos=pos[i], ok=True, bad=False)
        g["items"].append(it)
        g["nums"].append(num)
        g["dim"] = d
        if g["kind"] == "at":
            g["ok"] = g["ok"] and st == "ok"
            if len(g["items"]) > 1:
                g["name"], g["color"] = f"{len(g['items'])} conditions, same place", "#ffffff"
        if g["kind"] in ("at", "iter"):
            g["bad"] = g["bad"] or st == "culprit"
    return [g for g in groups if g["items"] or g["kind"] in ("not", "or", "dist")]


class HitsView:
    """Drawn over a MapView, and its mouse."""
    W = 268
    ROW, SUB = 30, 21

    def __init__(self, view):
        self.v = view
        self.groups, self.ok, self.detail = [], True, None
        self.focus = None                # (group, item | None) under the cursor
        self.open = set()                # groups opened in the panel: their first number
        self._dots = []                  # [(x, y, group, item)] of the last paint
        self._pm = {}
        self._panel = None               # (key, pixmap)
        self._rows, self._box, self._link = [], None, None
        self._slide = None               # hiding / showing while sliding over the panel

    # ── data ────────────────────────────────────────────────────────────────
    def set(self, groups, ok=True, detail=None):
        self.groups, self.ok, self.detail = groups or [], ok, detail
        self.focus = None
        self._dots, self._rows, self._box, self._panel = [], [], None, None

    @property
    def simple(self):
        return self.v.hit_style == "simple"

    def reset(self):
        self.open.clear()

    # ── small drawings ──────────────────────────────────────────────────────
    def _dot(self, colour, r, hollow=False):
        dpr = max(1.0, self.v.devicePixelRatioF())
        k = (colour, r, hollow, dpr)
        pm = self._pm.get(k)
        if pm is None:
            s = int(math.ceil(r * 2 + 7))
            pm = QPixmap(int(s * dpr), int(s * dpr)); pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm); p.setRenderHint(QPainter.RenderHint.Antialiasing)
            c = QPointF(s / 2, s / 2)
            p.setPen(QPen(DARK, 3.2)); p.setBrush(QColor(8, 12, 20, 110) if hollow else Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, r, r)
            if hollow:
                p.setPen(QPen(QColor(colour), 1.6, Qt.PenStyle.DotLine)); p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                p.setPen(QPen(QColor("#ffffff"), 1.3)); p.setBrush(QColor(colour))
            p.drawEllipse(c, r, r)
            p.end()
            self._pm[k] = pm
        return pm

    def _put(self, p, x, y, colour, r, hollow=False):
        pm = self._dot(colour, r, hollow)
        s = pm.width() / pm.devicePixelRatio() / 2
        p.drawPixmap(QPointF(x - s, y - s), pm)

    @staticmethod
    def _target(p, x, y, colour, r=8.0):
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(DARK, 3.6)); p.drawEllipse(QPointF(x, y), r, r)
        p.setPen(QPen(QColor(colour), 1.8)); p.drawEllipse(QPointF(x, y), r, r)
        p.setPen(QPen(DARK, 1.2)); p.setBrush(QColor(colour)); p.drawEllipse(QPointF(x, y), 2.8, 2.8)

    @staticmethod
    def _pin(p, x, y, colour, key, hot=False):
        r = 15 if hot else 13
        bg = QColor(theme.BG1); bg.setAlpha(238)
        p.setPen(QPen(DARK, 3.4)); p.setBrush(bg); p.drawEllipse(QPointF(x, y), r, r)
        p.setPen(QPen(QColor(colour), 2)); p.drawEllipse(QPointF(x, y), r, r)
        p.drawPixmap(QRect(int(x) - 9, int(y) - 9, 18, 18), struct_icons.pixmap(key, 18))

    # ── on the map ──────────────────────────────────────────────────────────
    def _off(self, g, it=None):
        hid = self.v.legend_hidden
        return it["num"] in hid if it is not None else bool(g["nums"]) and all(k in hid for k in g["nums"])

    def _screen(self, xz, margin=40):
        x, y = self.v.to_screen(xz[0] + 0.5, xz[1] + 0.5)
        return (x, y) if -margin <= x <= self.v.width() + margin and -margin <= y <= self.v.height() + margin \
            else None

    @staticmethod
    def _middle(z):
        return (z["cx"], z["cz"]) if z["shape"] == "circle" else ((z["x1"] + z["x2"]) / 2, (z["z1"] + z["z2"]) / 2)

    @staticmethod
    def _ring(pts):
        """The points in order when they go all the way round, else None."""
        if len(pts) < 6:
            return None
        cx, cy = sum(q[0] for q in pts) / len(pts), sum(q[1] for q in pts) / len(pts)
        o = sorted((math.atan2(q[1] - cy, q[0] - cx), q) for q in pts)
        gaps = [b[0] - a[0] for a, b in zip(o, o[1:])] + [o[0][0] + 2 * math.pi - o[-1][0]]
        return [q for _a, q in o] if max(gaps) < math.radians(100) else None

    def paint(self, p):
        """The groups, under the panel and the card."""
        v = self.v
        self._dots = []
        if not self.groups:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        detailed = not self.simple
        fo = self.focus
        fade = lambda g: 0.25 if fo is not None and fo[0] is not g else 1.0
        here = [g for g in self.groups if g["kind"] != "not" and not self._off(g)]
        busy = []                                        # places the names keep clear
        if detailed:
            for g in here:
                if g["kind"] != "or":
                    continue
                o = self._ring([v.to_screen(it["pos"][0] + 0.5, it["pos"][1] + 0.5) for it in g["items"]
                                if it["pos"] is not None and it["dim"] == v.dim and not self._off(g, it)])
                if o is None:
                    continue
                k = len(o)
                q = [QPointF(*c) for c in o]
                path = QPainterPath(q[0])
                for i in range(k):
                    a, b, c, d = q[i - 1], q[i], q[(i + 1) % k], q[(i + 2) % k]
                    path.cubicTo(b + (c - a) / 6, c - (d - b) / 6, c)
                p.setOpacity(fade(g) * 0.6)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(8, 12, 20, 170), 4)); p.drawPath(path)
                p.setPen(QPen(QColor(g["color"]), 2)); p.drawPath(path)
        for g in here:
            if g["kind"] == "dist" and len(g["pair"]) > 1 and g["dim"] == v.dim:
                p.setOpacity(fade(g))
                self._gap(p, g["pair"], busy, g.get("middle"))
        p.setOpacity(1.0)
        if fo is not None and fo[1] is not None:
            self._zone(p, fo[1]["zone"], fo[0]["color"] if fo[0]["kind"] == "or" else fo[1]["color"])
        for g in here:
            p.setOpacity(fade(g))
            if g["kind"] == "iter" and g["pos"] is not None and g["dim"] == v.dim:
                at = self._screen(g["pos"])
                if at is not None:
                    self._target(p, *at, "#ffffff")
                    busy.append(QRectF(at[0] - 10, at[1] - 10, 20, 20))
            seen = []
            for it in g["items"]:
                if it["dim"] != v.dim or self._off(g, it):
                    continue
                col = g["color"] if g["kind"] in ("or", "at") else it["color"]
                if it["pos"] is None:
                    if detailed and g["kind"] == "or" and it["zone"] is not None:
                        at = self._screen(self._middle(it["zone"]))
                        if at is not None:
                            self._put(p, *at, col, 4.6, True)
                            self._dots.append((*at, g, it))
                    continue
                at = self._screen(it["pos"])
                if at is None:
                    continue
                self._dots.append((*at, g, it))
                same = any(abs(at[0] - a) < 3 and abs(at[1] - b) < 3 for a, b in seen)
                seen.append(at)
                if same or (g["kind"] == "iter" and it["icon"] is None and g["pos"] is not None
                            and max(abs(it["pos"][0] - g["pos"][0]), abs(it["pos"][1] - g["pos"][1])) <= 4):
                    continue                             # (under the iterator's own mark)
                hot = fo is not None and fo[1] is it
                if it["icon"]:
                    self._pin(p, *at, col, it["icon"], hot)
                    busy.append(QRectF(at[0] - 15, at[1] - 15, 30, 30))
                elif g["kind"] == "at" or it.get("place"):
                    self._target(p, *at, col)
                    busy.append(QRectF(at[0] - 10, at[1] - 10, 20, 20))
                else:
                    self._put(p, *at, col, 7.4 if hot else 5.2)
                    busy.append(QRectF(at[0] - 7, at[1] - 7, 14, 14))
        p.setOpacity(1.0)
        if detailed:
            if fo is None or fo[1] is None:
                self._names(p, here, busy)
        p.restore()

    def _gap(self, p, at, busy, middle=False):
        """(q522) The distance between the places a Distance gate compares."""
        f = theme.mono_font(8)
        for i in range(len(at)):
            for j in range(i + 1, len(at)):
                a, b = (QPointF(*self.v.to_screen(q[0] + 0.5, q[1] + 0.5)) for q in (at[i], at[j]))
                p.setPen(QPen(QColor(8, 12, 20, 180), 4.4)); p.drawLine(a, b)
                pen = QPen(QColor("#ffd24a"), 2); pen.setDashPattern([5, 3])
                p.setPen(pen); p.drawLine(a, b)
                q = a + (b - a) * (0.27 if middle else 0.5)      # (23/12: what is tested in the middle is drawn there)
                if math.hypot(b.x() - a.x(), b.y() - a.y()) > 60 and 0 < q.x() < self.v.width() and 0 < q.y() < self.v.height():
                    d = math.hypot(at[i][0] - at[j][0], at[i][1] - at[j][1])
                    busy.append(self.v._label_pill(p, q, f"{d:,.0f} blocks".replace(",", " "), QColor("#ffd24a"),
                                                   QColor("#ffd24a"), f))

    def _zone(self, p, z, colour):
        if z is None or int(z.get("dim", 0) or 0) != self.v.dim:
            return
        v = self.v
        c = QColor(colour); f = QColor(c); f.setAlpha(52)
        for pen, br in ((QPen(QColor(8, 12, 20, 170), 4), Qt.BrushStyle.NoBrush), (QPen(c, 2), f)):
            p.setPen(pen); p.setBrush(br)
            if z["shape"] == "circle":
                r = max(2.0, z["r"] / v.bpp)
                p.drawEllipse(QPointF(*v.to_screen(z["cx"], z["cz"])), r, r)
            else:
                r = QRectF(QPointF(*v.to_screen(z["x1"], z["z1"])), QPointF(*v.to_screen(z["x2"] + 1, z["z2"] + 1)))
                p.drawRect(r.normalized())

    def _names(self, p, groups, busy):
        """One name per group, where it covers no point."""
        v = self.v
        f = theme.ui_font(8.6, QFont.Weight.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        right = self._box.left() - 8 if self._box is not None else v.width() - 8
        pts_of = {}
        for x, y, g, it in self._dots:
            if it["pos"] is not None:
                pts_of.setdefault(id(g), []).append((x, y))
        for g in groups:
            if self.focus is not None and self.focus[0] is not g:
                continue
            pts = list(pts_of.get(id(g), ()))
            if g["kind"] == "iter" and g["pos"] is not None and g["dim"] == v.dim:
                at = self._screen(g["pos"], 0)
                pts = [at] if at is not None else pts
            pts = sorted({(round(a), round(b)) for a, b in pts}, key=lambda q: q[1])
            if not pts:
                continue
            score = "{}/{}".format(*g["score"]) if g["kind"] == "or" else ""
            name = fm.elidedText(short(g["name"]) if score else g["name"], Qt.TextElideMode.ElideRight, 150)
            sw = fm.horizontalAdvance(score) + 7 if score else 0
            w, h = fm.horizontalAdvance(name) + 20 + sw + (11 if score else 0), 21
            best = None
            for x, y in pts:
                for dx, dy in ((-w / 2, -h - 15), (18, -h / 2), (-w - 18, -h / 2), (-w / 2, 16)):
                    r = QRectF(x + dx, y + dy, w, h)
                    if r.left() < 8 or r.right() > right or r.top() < 46 or r.bottom() > v.height() - 8:
                        continue
                    k = sum(1 for b in busy if b.intersects(r))
                    if best is None or k < best[0]:
                        best = (k, r)
                    if k == 0:
                        break
                if best is not None and best[0] == 0:
                    break
            if best is None or best[0] > 3:              # no room: the panel has it
                continue
            r = best[1]
            busy.append(r.adjusted(-3, -3, 3, 3))
            bg = QColor(theme.BG1); bg.setAlpha(230)
            p.setPen(QPen(QColor(g["color"]), 1.2)); p.setBrush(bg)
            p.drawRoundedRect(r, h / 2, h / 2)
            x0 = r.left() + 10
            if score:
                p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(g["color"]))
                p.drawEllipse(QPointF(x0 + 3, r.center().y()), 3.5, 3.5)
                x0 += 11
                p.setPen(QColor(g["color"])); p.drawText(QRectF(r.left(), r.top(), w - 9, h), int(RIGHT), score)
            p.setPen(QColor(theme.TEXT)); p.drawText(QRectF(x0, r.top(), w, h), int(LEFT), name)

    # ── the panel ───────────────────────────────────────────────────────────
    def _lines(self):
        out = []
        for g in self.groups:
            out.append((g, None))
            if g["nums"] and g["nums"][0] in self.open:
                out += [(g, it) for it in g["items"]]
        return out

    def place_panel(self):
        """Its box and its rows (before the names, that keep clear of it)."""
        self._rows, self._box, self._link = [], None, None
        if self.simple or not self.groups:
            return
        v = self.v
        w = min(self.W, max(180, v.width() // 2 - 20))
        top = v.legend_top
        room = max(120, v.height() - top - 62)
        lines = self._lines()
        hs = [self.ROW if it is None else self.SUB for _g, it in lines]
        total = sum(hs)
        view_h = min(total, room - 42)
        self._max_scroll = max(0, total - view_h)
        v.legend_scroll = max(0, min(int(v.legend_scroll), self._max_scroll))
        x = v.width() - w - 12
        self._box = QRectF(x, top, w, view_h + 42)
        self._link = QRectF(x + w - 76, top + 6, 68, 22)
        y = top + 36 - v.legend_scroll
        for (g, it), h in zip(lines, hs):
            if y + h > top + 34 and y < top + 36 + view_h:
                self._rows.append((QRectF(x + 5, y, w - 10, h), g, it))
            y += h

    def paint_panel(self, p):
        if self._box is None:
            return
        v = self.v
        dpr = max(1.0, v.devicePixelRatioF())
        fo = self.focus
        key = (self._box.getRect(), dpr, v.legend_scroll, tuple(sorted(self.open)), tuple(sorted(v.legend_hidden)),
               theme.BG1, theme.TEXT, theme.ACCENT, id(fo[0]) if fo else 0, id(fo[1]) if fo and fo[1] else 0, v.dim)
        if self._panel is None or self._panel[0] != key:
            pm = QPixmap(int(math.ceil((self._box.width() + 2) * dpr)), int(math.ceil((self._box.height() + 2) * dpr)))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            q.translate(1 - self._box.left(), 1 - self._box.top())
            self._draw_panel(q)
            q.end()
            self._panel = (key, pm)
        p.drawPixmap(QPointF(self._box.left() - 1, self._box.top() - 1), self._panel[1])

    def _draw_panel(self, p):
        b, v = self._box, self.v
        bg = QColor(theme.BG1); bg.setAlpha(238)
        p.setPen(QPen(QColor(theme.LINE2), 1)); p.setBrush(bg); p.drawRoundedRect(b, 10, 10)
        p.setFont(theme.ui_font(8.4, QFont.Weight.Bold))
        p.setPen(QColor(theme.OK if self.ok else theme.DANGER))
        p.drawText(QRectF(b.left() + 14, b.top() + 7, b.width() - 90, 20), int(LEFT),
                   "✓  All conditions pass" if self.ok else "✗  Does not match")
        p.setPen(QColor(theme.ACCENT))
        p.drawText(QRectF(self._link.left(), b.top() + 7, self._link.width() - 5, 20), int(RIGHT),
                   "show all" if v.legend_hidden else "hide all")
        p.save()
        p.setClipRect(QRectF(b.left(), b.top() + 34, b.width(), b.height() - 40))
        for r, g, it in self._rows:
            (self._row if it is None else self._sub)(p, r, g, it)
        p.restore()
        if self._max_scroll:                             # a thin bar: there is more
            h = b.height() - 46
            k = h * h / (h + self._max_scroll)
            c = QColor(theme.TEXT3); c.setAlpha(150)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(c)
            p.drawRoundedRect(QRectF(b.right() - 5, b.top() + 36 + (h - k) * v.legend_scroll / self._max_scroll, 2.5, k),
                              1.2, 1.2)

    def _row(self, p, r, g, _it):
        col, cy, kind = g["color"], r.center().y(), g["kind"]
        opened = bool(g["nums"]) and g["nums"][0] in self.open
        if opened or (self.focus is not None and self.focus[0] is g):
            c = QColor(col); c.setAlpha(34)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(c); p.drawRoundedRect(r.adjusted(0, 1, 0, -1), 7, 7)
        p.setOpacity(0.35 if self._off(g) else 1.0)
        x = r.left() + 14
        if kind == "one":
            p.drawPixmap(QRect(int(x) - 8, int(cy) - 8, 16, 16), struct_icons.pixmap(g["icon"], 16))
        elif kind == "not":
            p.setPen(QPen(QColor(theme.TEXT3), 1.6)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(x, cy), 5, 5); p.drawLine(QPointF(x - 3.5, cy + 3.5), QPointF(x + 3.5, cy - 3.5))
        elif kind == "or":
            self._put(p, x, cy, col, 5.0)
        elif kind == "dist":
            p.drawPixmap(QRect(int(x) - 8, int(cy) - 8, 16, 16), struct_icons.pixmap("distance", 16))
        else:
            self._target(p, x, cy, col, 6.0)
        n, t = g.get("score") or (0, 0)
        if g["bad"]:
            tail, tc = "✗ fails here", theme.DANGER
        elif kind == "or":
            tail, tc = f"{n}/{t}", col
        elif kind == "dist":
            at = g["pair"]
            tail = f"{math.hypot(at[0][0] - at[1][0], at[0][1] - at[1][1]):,.0f} blocks".replace(",", " ") \
                if len(at) == 2 else "✓" if g["ok"] else "—"
            tc = col if g["ok"] else theme.TEXT3
        elif g.get("places"):
            tail, tc = f"{g['places']} places", theme.TEXT2
        elif kind == "not":
            tail, tc = ("none found" if g["ok"] else "not tested"), theme.TEXT3
        elif g["pos"] is not None:
            tail = {-1: "N ", 1: "E "}.get(g["dim"], "") + "{}, {}".format(*g["pos"][:2])
            tc = theme.TEXT2
        else:
            tail, tc = ("✓", theme.OK) if g["ok"] else ("—", theme.TEXT3)
        fm = theme.mono_font(7.8)
        tw = QFontMetrics(fm).horizontalAdvance(tail)
        p.setFont(fm); p.setPen(QColor(tc)); p.drawText(r.adjusted(0, 0, -9, 0), int(RIGHT), tail)
        room = r.width() - 29 - 14 - tw
        name = short(g["name"]) if kind == "or" else g["name"]
        if kind == "or" and not g["bad"] and r.width() > 220:
            bar = QRectF(r.right() - 9 - tw - 8 - 44, cy - 2.5, 44, 5)
            c = QColor(theme.TEXT); c.setAlpha(34)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(c); p.drawRoundedRect(bar, 2.5, 2.5)
            if n and t:
                p.setBrush(QColor(col)); p.drawRoundedRect(QRectF(bar.left(), bar.top(), 44 * n / t, 5), 2.5, 2.5)
            room -= 52
        elif kind == "iter" and len(g["items"]) - g.get("places", 0) > 1:
            name += f"  ({len(g['items']) - g.get('places', 0)})"
        ft = theme.ui_font(9)
        p.setFont(ft); p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(r.left() + 29, r.top(), room, r.height()), int(LEFT),
                   QFontMetrics(ft).elidedText(name, Qt.TextElideMode.ElideRight, int(room)))
        p.setOpacity(1.0)

    def _sub(self, p, r, g, it):
        found = it["pos"] is not None or it["st"] == "ok"
        if self.focus is not None and self.focus[1] is it:
            c = QColor(g["color"]); c.setAlpha(64)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(c); p.drawRoundedRect(r.adjusted(18, 0, 0, -1), 5, 5)
        p.setOpacity(0.35 if self._off(g, it) else 1.0)
        col = QColor(g["color"] if g["kind"] == "or" else it["color"])
        p.setPen(QPen(col if found else QColor(theme.TEXT3), 1.4)); p.setBrush(col if found else Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(r.left() + 29, r.center().y()), 2.8, 2.8)
        if it["pos"] is not None:
            tail = "{}, {}".format(*it["pos"][:2])
        else:
            tail = "✓" if found else "not tested" if it["st"] == "skip" else \
                "✗ fails here" if it["st"] == "culprit" else "not found"
        fm, ft = theme.mono_font(7.4), theme.ui_font(8.2)
        tw = QFontMetrics(fm).horizontalAdvance(tail)
        p.setFont(fm); p.setPen(QColor(theme.DANGER if it["st"] == "culprit" else theme.TEXT2 if found else theme.TEXT3))
        p.drawText(r.adjusted(0, 0, -9, 0), int(RIGHT), tail)
        room = r.width() - 40 - 14 - tw
        p.setFont(ft); p.setPen(QColor(theme.TEXT if found else theme.TEXT3))
        p.drawText(QRectF(r.left() + 40, r.top(), room, r.height()), int(LEFT),
                   QFontMetrics(ft).elidedText(it["name"], Qt.TextElideMode.ElideRight, int(room)))
        p.setOpacity(1.0)

    # ── the card of the point under the cursor ──────────────────────────────
    def paint_card(self, p):
        fo, v = self.focus, self.v
        if fo is None or fo[1] is None:
            return
        g, it = fo
        xz = it["pos"] or (self._middle(it["zone"]) if it["zone"] is not None else None)
        if xz is None or it["dim"] != v.dim:
            return
        x, y = v.to_screen(xz[0] + 0.5, xz[1] + 0.5)
        if not (0 <= x <= v.width() and 0 <= y <= v.height()):
            return
        others = [k for _x, _y, _g, k in self._dots if k is not it and k["pos"] is not None and it["pos"] is not None
                  and abs(_x - x) < 3 and abs(_y - y) < 3]
        col = g["color"] if g["kind"] == "or" else it["color"]
        ft, fs, fm = theme.ui_font(10, QFont.Weight.Bold), theme.ui_font(8), theme.mono_font(8.6)
        sub = f"{short(g['name'])}  ·  {g['score'][0]}/{g['score'][1]}" if g["kind"] == "or" else \
            (g["name"] if g["kind"] == "iter" else "")
        if it["pos"] is not None:
            where = {-1: "Nether  ", 1: "End  "}.get(it["dim"], "") + f"X {it['pos'][0]}  Z {it['pos'][1]}"
        else:
            where = "Not tested" if it["st"] == "skip" else "Not found in its zone"
        val = (self.detail(it) if self.detail is not None and it["pos"] is not None else "") or ""
        m = QFontMetrics
        w = min(330.0, max(190, m(ft).horizontalAdvance(it["name"]) + 66, m(fs).horizontalAdvance(sub) + 28,
                           m(fm).horizontalAdvance(where + "    " + val) + 28))
        h = 33 + (18 if sub else 0) + 24 + (15 * min(5, len(others)) + 5 if others else 0)
        r = QRectF(x + 18, y - h - 10, w, h)
        if r.top() < 46:
            r.moveTop(y + 14)
        edge = self._box.left() - 8 if self._box is not None else v.width() - 8
        if r.right() > edge:
            r.moveRight(x - 18)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        for k in range(6):
            p.setBrush(QColor(0, 0, 0, 14)); p.drawRoundedRect(r.adjusted(-k, 2 - k, k, 3 + k), 11 + k, 11 + k)
        bg = QColor(theme.BG1); bg.setAlpha(247)
        p.setPen(QPen(QColor(col), 1.3)); p.setBrush(bg); p.drawRoundedRect(r, 10, 10)
        x0, yy = r.left() + 13, r.top() + 8
        p.setFont(ft); p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x0, yy, w - 56, 20), int(LEFT),
                   m(ft).elidedText(it["name"], Qt.TextElideMode.ElideRight, int(w - 56)))
        p.setFont(fs); p.setPen(QColor(theme.TEXT3))
        p.drawText(QRectF(r.left(), yy, w - 13, 20), int(RIGHT), f"#{it['num']}")
        yy += 20
        if sub:
            p.setPen(QColor(col))
            p.drawText(QRectF(x0, yy, w - 26, 17), int(LEFT), m(fs).elidedText(sub, Qt.TextElideMode.ElideRight, int(w - 26)))
            yy += 18
        yy += 3
        p.setFont(fm); p.setPen(QColor(theme.TEXT if it["pos"] is not None else theme.TEXT3))
        p.drawText(QRectF(x0, yy, w, 18), int(LEFT), where)
        p.setPen(QColor(theme.TEXT2)); p.drawText(QRectF(r.left(), yy, w - 13, 18), int(RIGHT), val)
        yy += 22
        p.setFont(fs)
        for k, o in enumerate(others[:5]):
            more = k == 4 and len(others) > 5
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(o["color"])); p.drawEllipse(QPointF(x0 + 3, yy + 7.5), 2.6, 2.6)
            p.setPen(QColor(theme.TEXT2))
            t = f"and {len(others) - 4} more" if more else o["name"]
            p.drawText(QRectF(x0 + 12, yy, w - 40, 15), int(LEFT), m(fs).elidedText(t, Qt.TextElideMode.ElideRight, int(w - 40)))
            yy += 15
        p.restore()

    # ── mouse ───────────────────────────────────────────────────────────────
    def in_panel(self, pos):
        return self._box is not None and self._box.contains(pos)

    def _row_at(self, pos):
        return next(((r, g, it) for r, g, it in self._rows if r.contains(pos)), None)

    @staticmethod
    def _nums(g, it):
        return [it["num"]] if it is not None else list(g["nums"])

    def hover(self, pos):
        """The cursor moved: True when it is over the panel (the map then keeps still)."""
        new, over = None, self.in_panel(pos)
        if over:
            hit = self._row_at(pos) if pos.y() > self._box.top() + 34 else None
            new = (hit[1], hit[2]) if hit is not None else None
        elif self._dots:
            best = 121.0
            for x, y, g, it in self._dots:
                d = (x - pos.x()) ** 2 + (y - pos.y()) ** 2
                r = 225.0 if it["icon"] else 121.0
                if d <= r and d * (121.0 / r) < best:
                    best, new = d * (121.0 / r), (g, it)
        old = self.focus
        if (new is None) != (old is None) or (new is not None and (new[0] is not old[0] or new[1] is not old[1])):
            self.focus = new
            self.v.update()
        return over

    def leave(self):
        if self.focus is not None:
            self.focus = None
            self.v.update()

    def press(self, e):
        """A press on the panel: True (the map does not move)."""
        pos = e.position()
        if not self.in_panel(pos):
            return False
        hid, v = self.v.legend_hidden, self.v
        every = {n for g in self.groups for n in g["nums"]}
        left = e.button() == Qt.MouseButton.LeftButton
        if left and self._link.contains(pos):
            v.legend_hidden = set() if hid else every
        else:
            hit = self._row_at(pos) if pos.y() > self._box.top() + 34 else None
            if hit is not None:
                r, g, it = hit
                nums = self._nums(g, it)
                if e.button() == Qt.MouseButton.RightButton:       # only this one (again: all)
                    rest = every - set(nums) - ({g["nums"][0]} if it is not None else set())
                    v.legend_hidden = set() if hid == rest else rest
                elif left and pos.x() < r.left() + (29 if it is None else 38):   # its mark: hide / show
                    show = self._off(g, it)
                    self._slide = (show, set())
                    self._switch(g, it)
                elif left and it is None and len(g["items"]) > 1:
                    self.open ^= {g["nums"][0]}
                elif left:
                    at = it["pos"] if it is not None else g.get("pos")
                    if at is not None:
                        d = it["dim"] if it is not None else g["dim"]
                        if d != v.dim:
                            v.set_dim(d)
                        v.center_on(at[0], at[1])
        self._panel = None
        v.update()
        return True

    def _switch(self, g, it):
        show, done = self._slide
        k = tuple(self._nums(g, it))
        if k in done:
            return
        done.add(k)
        hid = self.v.legend_hidden
        for n in k:
            (hid.discard if show else hid.add)(n)

    def slide(self, pos):
        """Button down on a mark: the rows passed over follow. True while sliding."""
        if self._slide is None:
            return False
        hit = self._row_at(pos)
        if hit is not None:
            self._switch(hit[1], hit[2])
            self._panel = None
            self.v.update()
        return True

    def release(self):
        s, self._slide = self._slide, None
        return s is not None

    def wheel(self, e, d):
        if not self.in_panel(e.position()):
            return False
        self.v.legend_scroll = max(0, int(self.v.legend_scroll) - int(d * 60 / 120))
        self.v.update()
        return True
