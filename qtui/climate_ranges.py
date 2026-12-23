"""(18/12) Climate ranges editor — the « Climate parameters » condition (cubiomes-viewer
F_CLIMATE_NOISE) and the extra climates of « Locate climate center » / « Climate noise
samples » (ShowMe7).

One row per climate noise (Temperature, Humidity, Continentalness, Erosion, Weirdness):
a bar over the noise's values with the game's own bands (T0 … T4, H0 … H4, ocean /
coast / inland, E0 … E6, valleys … peaks, from the 1.18+ overworld biome builder).

mode "noise" (Climate parameters), two ranges per climate:
    reach        somewhere in the area the value falls in it   (ok_lo / ok_hi)
    stay within  everywhere in the area it stays inside it     (ex_lo / ex_hi)
mode "multi" (extra climates), one range per climate:
    in           every counted point has its value in it       (ok_lo / ok_hi)

Values are stored as the engine reads them: integers, climate × 10 000; an unset bound
is INT_MIN / INT_MAX (as cubiomes-viewer). Lists of 6, indexed by the noise
(0 T, 1 H, 2 C, 3 E, 4 unused, 5 W).

Mouse: drag a knob (reach) or a bracket (stay within); drag inside a range to move it;
double-click a band to put the range on it (Shift: « stay within »); right-click: menu.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import theme

INT_MIN = -2147483648
INT_MAX = 2147483647
SCALE = 10000.0

# (index, name, short, domain lo, hi, colour stops, bands [(lo, hi, label)])
CLIMATES = [
    (0, "Temperature", "T", -1.2, 1.2, ["#4a7bd8", "#58b6c9", "#8cc56b", "#e0b552", "#e06a4a"],
     [(-1.2, -0.45, "T0"), (-0.45, -0.15, "T1"), (-0.15, 0.2, "T2"), (0.2, 0.55, "T3"),
      (0.55, 1.2, "T4")]),
    (1, "Humidity", "H", -1.2, 1.2, ["#c9a46a", "#b9b86a", "#86b86a", "#4fae86", "#2f8f8a"],
     [(-1.2, -0.35, "H0"), (-0.35, -0.1, "H1"), (-0.1, 0.1, "H2"), (0.1, 0.3, "H3"),
      (0.3, 1.2, "H4")]),
    (2, "Continentalness", "C", -1.2, 1.2, ["#7c4fb0", "#1f3f8f", "#2f6fc0", "#d8c58a", "#7fb05a",
                                           "#a5884e"],
     [(-1.2, -1.05, "mushroom"), (-1.05, -0.455, "deep ocean"), (-0.455, -0.19, "ocean"),
      (-0.19, -0.11, "coast"), (-0.11, 0.03, "near"), (0.03, 0.3, "mid inland"),
      (0.3, 1.2, "far inland")]),
    (3, "Erosion", "E", -1.2, 1.2, ["#8a6a5a", "#a88f6a", "#b9a77a", "#9fb08a", "#86b0a0",
                                   "#7aa0b8"],
     [(-1.2, -0.78, "E0"), (-0.78, -0.375, "E1"), (-0.375, -0.2225, "E2"), (-0.2225, 0.05, "E3"),
      (0.05, 0.45, "E4"), (0.45, 0.55, "E5"), (0.55, 1.2, "E6")]),
    (5, "Weirdness", "W", -1.2, 1.2, ["#9a6ad8", "#c66aa8", "#6a8ad8", "#6ac0a8", "#6a8ad8",
                                     "#c66aa8", "#9a6ad8"],
     [(-1.2, -0.9333, "mid"), (-0.9333, -0.7667, "high"), (-0.7667, -0.5667, "peaks"),
      (-0.5667, -0.4, "high"), (-0.4, -0.2667, "mid"), (-0.2667, -0.05, "low"),
      (-0.05, 0.05, "valley"), (0.05, 0.2667, "low"), (0.2667, 0.4, "mid"), (0.4, 0.5667, "high"),
      (0.5667, 0.7667, "peaks"), (0.7667, 0.9333, "high"), (0.9333, 1.2, "mid")]),
]


def _fmt(v):
    return f"{v:+.4f}".rstrip("0").rstrip(".").replace("+", "") if v is not None else ""


class _Bar(QWidget):
    """One climate's bar: bands, the « stay within » bracket, the « reach » knobs."""
    changed = Signal()

    PAD = 10           # left / right margin of the value axis

    def __init__(self, spec, mode, parent=None):
        super().__init__(parent)
        self.idx, self.name, self.short, self.lo, self.hi, self.stops, self.bands = spec
        self.mode = mode
        self.reach = None          # (lo, hi) in climate units, or None
        self.within = None
        self.reach_inv = False     # (19/12) « outside » the range
        self.within_inv = False
        self._drag = None          # ("reach"|"within", "lo"|"hi"|"move", offset)
        self._hover = None
        self.setMouseTracking(True)
        self.setMinimumHeight(50)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Drag the knobs (reach) or the brackets (stay within); drag inside a range "
                        "to move it.\nDouble-click a band: the range on it (Shift: « stay within »)."
                        "\nRight-click: more." if mode == "noise" else
                        "Drag the knobs; drag inside the range to move it.\n"
                        "Double-click a band: the range on it. Right-click: clear.")

    def sizeHint(self):
        return QSize(320, 50)

    # ── geometry ──────────────────────────────────────────────────────────
    def _track(self):
        return QRectF(self.PAD, 9, self.width() - 2 * self.PAD, 16)

    def _x(self, v):
        t = self._track()
        v = max(self.lo, min(self.hi, v))
        return t.left() + (v - self.lo) / (self.hi - self.lo) * t.width()

    def _v(self, x):
        t = self._track()
        f = (x - t.left()) / max(1.0, t.width())
        v = self.lo + max(0.0, min(1.0, f)) * (self.hi - self.lo)
        return round(v * SCALE) / SCALE

    def _band_at(self, v):
        for b in self.bands:
            if b[0] <= v < b[1]:
                return b
        return self.bands[-1] if v >= self.bands[-1][0] else self.bands[0]

    # ── painting ──────────────────────────────────────────────────────────
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._track()
        active = self.reach is not None or self.within is not None
        # the gradient of the noise (muted when nothing is asked)
        g = QLinearGradient(t.left(), 0, t.right(), 0)
        n = len(self.stops)
        for i, c in enumerate(self.stops):
            col = QColor(c)
            if not active:
                col = QColor(theme._mix(theme.field_bg(), c, 0.38))
            g.setColorAt(i / max(1, n - 1), col)
        path = QPainterPath(); path.addRoundedRect(t, 7, 7)
        p.fillPath(path, g)
        # the game's bands: separators + names
        f = QFont(self.font()); f.setPointSizeF(7.2); p.setFont(f)
        for (a, b, lab) in self.bands:
            xa, xb = self._x(a), self._x(b)
            if a > self.lo:
                p.setPen(QPen(QColor(0, 0, 0, 70), 1))
                p.drawLine(QPointF(xa, t.top() + 2), QPointF(xa, t.bottom() - 2))
            hov = self._hover is not None and a <= self._hover < b
            p.setPen(QColor(theme.TEXT if hov else theme.TEXT3))
            fm_w = p.fontMetrics().horizontalAdvance(lab)
            if fm_w + 2 <= xb - xa:
                p.drawText(QRectF(xa, t.bottom() + 5, xb - xa, 12), Qt.AlignmentFlag.AlignCenter, lab)
        # « stay within »: the outside dimmed, brackets at its ends
        if self.within is not None:
            wl, wh = self._x(self.within[0]), self._x(self.within[1])
            p.save(); p.setClipPath(path)
            shade = QColor(theme.BG0); shade.setAlphaF(0.72)
            if self.within_inv:                 # (19/12) stay OUT of it: the inside is forbidden
                p.fillRect(QRectF(wl, t.top(), wh - wl, t.height()), shade)
                p.fillRect(QRectF(wl, t.top(), wh - wl, t.height()),
                           QBrush(QColor(255, 255, 255, 90), Qt.BrushStyle.BDiagPattern))
            else:
                p.fillRect(QRectF(t.left(), t.top(), wl - t.left(), t.height()), shade)
                p.fillRect(QRectF(wh, t.top(), t.right() - wh, t.height()), shade)
            p.restore()
            for w, col in ((4.5, QColor(0, 0, 0, 150)), (2.0, QColor("#ffffff"))):
                pen = QPen(col, w); pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                if self.within_inv and w < 3:
                    pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                for x, s in ((wl, 1), (wh, -1)):
                    p.drawLine(QPointF(x, t.top() - 4), QPointF(x, t.bottom() + 4))
                    p.drawLine(QPointF(x, t.top() - 4), QPointF(x + 5 * s, t.top() - 4))
                    p.drawLine(QPointF(x, t.bottom() + 4), QPointF(x + 5 * s, t.bottom() + 4))
        # « reach » / « in »: a lit band with two knobs
        if self.reach is not None:
            # (19/12, Ed) a white frame with a dark edge around the chosen part (the accent band
            # was lost in the blue of Weirdness / Humidity), the bar's own colours left inside
            rl, rh = self._x(self.reach[0]), self._x(self.reach[1])
            frame = QRectF(rl, t.top() - 2, max(3.0, rh - rl), t.height() + 4)
            p.setBrush(QColor(255, 255, 255, 46) if not self.reach_inv else
                       QBrush(QColor(255, 255, 255, 110), Qt.BrushStyle.BDiagPattern))
            p.setPen(QPen(QColor(0, 0, 0, 160), 4.5))
            p.drawRoundedRect(frame, 6, 6)
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor("#ffffff"), 2)
            if self.reach_inv:                  # (19/12) somewhere OUTSIDE it: dashed, hatched
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRoundedRect(frame, 6, 6)
            for x in (rl, rh):
                p.setBrush(QColor("#ffffff")); p.setPen(QPen(QColor(0, 0, 0, 170), 2))
                p.drawEllipse(QPointF(x, t.center().y()), 6, 6)
        # the value under the mouse
        if self._hover is not None and self._drag is None:
            x = self._x(self._hover)
            p.setPen(QPen(QColor(theme.TEXT2), 1, Qt.PenStyle.DotLine))
            p.drawLine(QPointF(x, t.top()), QPointF(x, t.bottom()))
        p.end()

    # ── mouse ─────────────────────────────────────────────────────────────
    def _hit(self, x):
        cands = []
        if self.reach is not None:
            for end in ("lo", "hi"):
                xv = self._x(self.reach[0 if end == "lo" else 1])
                cands.append((abs(x - xv), "reach", end))
        if self.within is not None:
            for end in ("lo", "hi"):
                xv = self._x(self.within[0 if end == "lo" else 1])
                cands.append((abs(x - xv) + 0.5, "within", end))
        cands.sort()
        if cands and cands[0][0] <= 7:
            return cands[0][1], cands[0][2]
        v = self._v(x)
        if self.reach is not None and self.reach[0] <= v <= self.reach[1]:
            return "reach", "move"
        if self.within is not None and self.within[0] <= v <= self.within[1]:
            return "within", "move"
        return None

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._menu(e)
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        x = e.position().x()
        h = self._hit(x)
        if h is None:                       # a new « reach » range around the click
            v = self._v(x)
            self.reach = (round(max(self.lo, v - 0.05), 4), round(min(self.hi, v + 0.05), 4))
            self._drag = ("reach", "hi", 0.0)
            self.changed.emit(); self.update()
            return
        which, end = h
        rng = getattr(self, which)
        self._drag = (which, end, self._v(x) - rng[0])

    def mouseMoveEvent(self, e):
        x = e.position().x()
        self._hover = self._v(x)
        if self._drag is not None:
            which, end, off = self._drag
            rng = list(getattr(self, which))
            v = self._v(x)
            if end == "move":
                w = rng[1] - rng[0]
                a = max(self.lo, min(self.hi - w, v - off))
                rng = [round(a, 4), round(a + w, 4)]
            elif end == "lo":
                rng[0] = min(v, rng[1])
            else:
                rng[1] = max(v, rng[0])
            setattr(self, which, (rng[0], rng[1]))
            self.changed.emit()
        else:
            h = self._hit(x)
            self.setCursor(Qt.CursorShape.SizeHorCursor if h and h[1] != "move" else
                           Qt.CursorShape.OpenHandCursor if h else Qt.CursorShape.PointingHandCursor)
        self.update()

    def mouseReleaseEvent(self, _e):
        self._drag = None
        self.update()

    def leaveEvent(self, _e):
        self._hover = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        v = self._v(e.position().x())
        a, b, _lab = self._band_at(v)
        rng = (round(max(self.lo, a), 4), round(min(self.hi, b), 4))
        if self.mode == "noise" and e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.within = rng
        else:
            self.reach = rng
        self._drag = None
        self.changed.emit(); self.update()

    def _menu(self, e):
        m = QMenu(self)
        v = self._v(e.position().x())
        a, b, lab = self._band_at(v)
        if self.mode == "noise":
            m.addAction(f"Reach {lab}", lambda: self._set("reach", (a, b)))
            m.addAction(f"Stay within {lab}", lambda: self._set("within", (a, b)))
            m.addSeparator()
            m.addAction("Clear « reach »", lambda: self._set("reach", None)).setEnabled(self.reach is not None)
            m.addAction("Clear « stay within »", lambda: self._set("within", None)).setEnabled(
                self.within is not None)
        else:
            m.addAction(f"In {lab}", lambda: self._set("reach", (a, b)))
            m.addAction("Clear", lambda: self._set("reach", None)).setEnabled(self.reach is not None)
        m.exec(e.globalPosition().toPoint())

    def _set(self, which, rng):
        if rng is not None:
            rng = (round(max(self.lo, rng[0]), 4), round(min(self.hi, rng[1]), 4))
        setattr(self, which, rng)
        self.changed.emit(); self.update()


class _Glyph(QWidget):
    """(19/12) The bar's sign of a range, before its values: a knob (reach / in) or a bracket."""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(16, 16)

    def paintEvent(self, _e):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.kind == "reach":
            p.setBrush(QColor("#ffffff")); p.setPen(QPen(QColor(0, 0, 0, 170), 2))
            p.drawEllipse(QPointF(8, 8), 5, 5)
        else:
            p.setPen(QPen(QColor(theme.TEXT), 2))
            for x, s in ((4, 1), (12, -1)):
                p.drawLine(QPointF(x, 2), QPointF(x, 14))
                p.drawLine(QPointF(x, 2), QPointF(x + 3 * s, 2))
                p.drawLine(QPointF(x, 14), QPointF(x + 3 * s, 14))
        p.end()


class _Row(QFrame):
    """A climate, on a card: its name, what is asked (in words), the bar, the exact values."""
    changed = Signal()

    def __init__(self, spec, mode, parent=None):
        super().__init__(parent)
        self.spec, self.mode = spec, mode
        self.setObjectName("ClimRow")
        self.setStyleSheet(f"#ClimRow {{ background: {theme.BG2}; border: 1px solid {theme.LINE};"
                           f" border-radius: 10px; }}")
        v = QVBoxLayout(self); v.setContentsMargins(10, 8, 10, 8); v.setSpacing(4)
        head = QHBoxLayout(); head.setSpacing(6)
        self.dot = QLabel(); self.dot.setFixedSize(10, 10)
        self.dot.setStyleSheet(f"background: {spec[5][len(spec[5]) // 2]}; border-radius: 5px;")
        self.title = QLabel(spec[1])
        f = self.title.font(); f.setWeight(QFont.Weight.DemiBold); self.title.setFont(f)
        self.summary = QLabel(); self.summary.setStyleSheet(f"color: {theme.TEXT3}; font-size: 8pt;")
        self.summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.dot); head.addWidget(self.title); head.addStretch(1); head.addWidget(self.summary)
        v.addLayout(head)
        self.bar = _Bar(spec, mode)
        self.bar.changed.connect(self._bar_changed)
        v.addWidget(self.bar)
        # (19/12, Ed) the values on their own lines, each with the bar's sign (was one crowded line,
        # numbers cut: « ).7763 »)
        nums = QGridLayout(); nums.setHorizontalSpacing(6); nums.setVerticalSpacing(4)
        nums.setContentsMargins(0, 2, 0, 0)
        self.edits = {}
        groups = ((("reach", "Reach", "somewhere in the area"), ("within", "Stay within", "everywhere in the area"))
                  if mode == "noise" else (("reach", "In", "every counted point"),))
        for row, (key, lab, tip) in enumerate(groups):
            nums.addWidget(_Glyph("reach" if key == "reach" else "within"), row, 0)
            l = QLabel(lab); l.setToolTip(tip)
            l.setStyleSheet(f"color: {theme.TEXT2}; font-size: 8.5pt; font-weight: 600;")
            l.setMinimumWidth(76)
            nums.addWidget(l, row, 1)
            for col, end in ((2, "lo"), (4, "hi")):
                ed = QLineEdit(); ed.setPlaceholderText("min" if end == "lo" else "max")
                ed.setFixedWidth(84); ed.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ed.setToolTip(f"{lab} ({tip}): {'lowest' if end == 'lo' else 'highest'} value · empty = no bound")
                ed.editingFinished.connect(lambda k=key: self._typed(k))
                nums.addWidget(ed, row, col); self.edits[(key, end)] = ed
            arrow = QLabel("→"); arrow.setStyleSheet(f"color: {theme.TEXT3};")
            nums.addWidget(arrow, row, 3)
            # (19/12, Ed) « outside »: the range inverted
            tg = QPushButton("outside"); tg.setCheckable(True); tg.setCursor(Qt.CursorShape.PointingHandCursor)
            tg.setFixedHeight(24)
            tg.setToolTip({"reach": "Somewhere in the area, the value is OUTSIDE the range",
                           "within": "Everywhere in the area, the value stays OUT of the range "
                                     "(the area never touches it)"}[key] if mode == "noise" else
                          "Every counted point has its value OUTSIDE the range")
            tg.setStyleSheet(
                f"QPushButton {{ color: {theme.TEXT3}; background: transparent; border: 1px solid {theme.LINE};"
                f" border-radius: 12px; padding: 0 9px; font-size: 8pt; }}"
                f"QPushButton:hover {{ color: {theme.TEXT2}; border-color: {theme.LINE2}; }}"
                f"QPushButton:checked {{ color: {theme.ON_ACCENT}; background: {theme.ACCENT};"
                f" border-color: {theme.ACCENT}; font-weight: 600; }}")
            tg.toggled.connect(lambda on, k=key: self._inv_toggled(k, on))
            nums.addWidget(tg, row, 5)
            self.edits[(key, "inv")] = tg
        nums.setColumnStretch(6, 1)
        v.addLayout(nums)
        self._sync()

    def _bar_changed(self):
        self._sync()
        self.changed.emit()

    def _inv_toggled(self, key, on):
        setattr(self.bar, key + "_inv", bool(on))
        self.bar.update()
        self._sync()
        self.changed.emit()

    def _typed(self, key):
        vals = []
        for end in ("lo", "hi"):
            s = self.edits[(key, end)].text().strip().replace(",", ".").replace(" ", "")
            try:
                vals.append(float(s) if s else None)
            except ValueError:
                vals.append(None)
        lo, hi = vals
        if lo is None and hi is None:
            setattr(self.bar, key, None)
        else:
            lo = self.spec[3] if lo is None else lo
            hi = self.spec[4] if hi is None else hi
            if lo > hi:
                lo, hi = hi, lo
            setattr(self.bar, key, (round(lo, 4), round(hi, 4)))
        self.bar.update()
        self._sync()
        self.changed.emit()

    def _sync(self):
        b = self.bar
        for key in ("reach", "within"):
            rng = getattr(b, key)
            for i, end in enumerate(("lo", "hi")):
                ed = self.edits.get((key, end))
                if ed is not None and not ed.hasFocus():
                    ed.setText("" if rng is None else _fmt(rng[i]))
            tg = self.edits.get((key, "inv"))
            if tg is not None and tg.isChecked() != bool(getattr(b, key + "_inv")):
                tg.blockSignals(True); tg.setChecked(bool(getattr(b, key + "_inv"))); tg.blockSignals(False)
        parts = []

        def bands(rng):
            labs = [lab for (a, bb, lab) in b.bands if a < rng[1] and bb > rng[0]]
            return labs[0] if len(labs) == 1 else (f"{labs[0]} … {labs[-1]}" if labs else "")
        if b.reach is not None:
            if self.mode == "noise":
                parts.append(("reaches outside " if b.reach_inv else "reaches ") + bands(b.reach))
            else:
                parts.append(("not in " if b.reach_inv else "in ") + bands(b.reach))
        if b.within is not None:
            parts.append(("stays out of " if b.within_inv else "stays in ") + bands(b.within))
        self.summary.setText(" · ".join(parts) if parts else "any")
        self.title.setStyleSheet(f"color: {theme.TEXT if parts else theme.TEXT2};")


class ClimateRangesEditor(QWidget):
    """The rows of the five climate noises. values() / set_values() in the engine's units."""
    changed = Signal()

    def __init__(self, mode="noise", parent=None):
        super().__init__(parent)
        self.mode = mode
        v = QVBoxLayout(self); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(8)
        self.rows = {}
        for spec in CLIMATES:
            r = _Row(spec, mode)
            r.changed.connect(self.changed)
            v.addWidget(r)
            self.rows[spec[0]] = r

    @staticmethod
    def _rng(lo, hi):
        lo, hi = int(lo), int(hi)
        if lo == INT_MIN and hi == INT_MAX:
            return None
        return (max(-2.0, lo / SCALE) if lo != INT_MIN else -1.2,
                min(2.0, hi / SCALE) if hi != INT_MAX else 1.2)

    def set_values(self, ok_lo=None, ok_hi=None, ex_lo=None, ex_hi=None, cn_inv=0):
        d = [INT_MIN] * 6, [INT_MAX] * 6
        ok_lo, ok_hi = list(ok_lo or d[0]), list(ok_hi or d[1])
        ex_lo, ex_hi = list(ex_lo or d[0]), list(ex_hi or d[1])
        for i, r in self.rows.items():
            r.bar.reach = self._rng(ok_lo[i], ok_hi[i]) if i < len(ok_lo) else None
            r.bar.within = self._rng(ex_lo[i], ex_hi[i]) if (self.mode == "noise" and i < len(ex_lo)) else None
            inv = int(cn_inv or 0)
            r.bar.reach_inv = bool((inv >> i) & 1) and r.bar.reach is not None
            r.bar.within_inv = bool((inv >> (8 + i)) & 1) and r.bar.within is not None
            r._sync(); r.bar.update()

    def values(self):
        ok_lo, ok_hi = [INT_MIN] * 6, [INT_MAX] * 6
        ex_lo, ex_hi = [INT_MIN] * 6, [INT_MAX] * 6
        def ends(r, rng):        # a range on the bar's edge: no bound on that side
            lo = INT_MIN if rng[0] <= r.spec[3] + 1e-9 else int(round(rng[0] * SCALE))
            hi = INT_MAX if rng[1] >= r.spec[4] - 1e-9 else int(round(rng[1] * SCALE))
            return lo, hi
        for i, r in self.rows.items():
            if r.bar.reach is not None:
                ok_lo[i], ok_hi[i] = ends(r, r.bar.reach)
            if self.mode == "noise" and r.bar.within is not None:
                ex_lo[i], ex_hi[i] = ends(r, r.bar.within)
        inv = 0                               # (19/12) « outside », only for a range that is set
        for i, r in self.rows.items():
            if r.bar.reach is not None and r.bar.reach_inv:
                inv |= 1 << i
            if self.mode == "noise" and r.bar.within is not None and r.bar.within_inv:
                inv |= 1 << (8 + i)
        out = dict(ok_lo=ok_lo, ok_hi=ok_hi, cn_inv=inv)
        if self.mode == "noise":
            out.update(ex_lo=ex_lo, ex_hi=ex_hi)
        return out

    def any_set(self):
        return any(r.bar.reach is not None or r.bar.within is not None for r in self.rows.values())
