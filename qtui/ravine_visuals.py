"""
qtui/ravine_visuals.py — (08/12) the Ravine condition chosen on pictures.

    RavineModePicker(value)   two cards: a ravine open to the sky (the sun, the grass cut through) or any ravine
                              (the ground intact, a hidden canyon lit by its lava). chosen(str): "open" / "any"
    RavineScene(mode, length, depth, width)
                              the ravine itself, drawn in two views: across (a cut through the ground — drag its
                              rims for the width, its floor for the depth) and from above (a winding crack — drag
                              its end for the length). 0 = no minimum. changed(length, depth, width)
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import motion, theme

MAX_LEN, MAX_DEPTH, MAX_WIDTH = 112, 64, 20


def _c(hex_, alpha=1.0):
    c = QColor(hex_)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def _mix(a, b, t):
    return QColor(theme._mix(a, b, t))


def _jag(i, seed=7):
    """a fixed small step for block-like walls (deterministic)"""
    v = math.sin(i * 12.9898 + seed * 78.233) * 43758.5453
    return v - math.floor(v)


# ── the two modes, as cards ───────────────────────────────────────────────────
class RavineModePicker(QWidget):
    chosen = Signal(str)
    NAMES = ["open", "any"]
    SHOWN = {"open": "Open to the sky", "any": "Any ravine"}
    TIPS = {"open": "Only the ravines you can see from the surface on land: SSA builds the exact terrain "
                    "and checks that the ravine cuts through it (slower).",
            "any": "Every ravine that generates, even deep underground or under the sea: the seed alone "
                   "tells (very fast)."}

    def __init__(self, value="open", parent=None):
        super().__init__(parent)
        self.value_ = value if value in self.NAMES else "open"
        self._hot = None
        self.setMouseTracking(True)
        self.setFixedHeight(92)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_value(self, v):
        if v in self.NAMES and v != self.value_:
            self.value_ = v
            self.update()

    def _cards(self):
        w = (self.width() - 8) / 2.0
        return [QRectF(i * (w + 8), 0, w, self.height()).adjusted(0.5, 0.5, -0.5, -0.5) for i in range(2)]

    def _at(self, pos):
        for n, r in zip(self.NAMES, self._cards()):
            if r.contains(pos):
                return n
        return None

    def mouseMoveEvent(self, e):
        h = self._at(e.position())
        if h != self._hot:
            self._hot = h
            self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._hot = None
        self.update()

    def mousePressEvent(self, e):
        v = self._at(e.position())
        if e.button() == Qt.MouseButton.LeftButton and v and v != self.value_:
            self.chosen.emit(v)

    def event(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.Type.ToolTip:
            v = self._at(QPointF(e.pos()))
            if v:
                QToolTip.showText(e.globalPos(), self.TIPS[v], self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)

    @staticmethod
    def _scene(p, r, open_):
        """a little landscape: ground layers and a canyon (open: to the sky; any: hidden below)"""
        top = r.top() + (r.height() - 22) * (0.42 if open_ else 0.30)
        bottom = r.bottom() - 20
        cx = r.center().x()
        sky = QLinearGradient(r.topLeft(), QPointF(r.left(), top))
        if open_:
            sky.setColorAt(0, QColor("#7fb6f0")); sky.setColorAt(1, QColor("#cfe6ff"))
        else:
            sky.setColorAt(0, QColor("#2b3550")); sky.setColorAt(1, QColor("#56627e"))
        p.fillRect(QRectF(r.left(), r.top(), r.width(), top - r.top()), sky)
        if open_:                                     # the sun
            g = QRadialGradient(QPointF(r.right() - 22, r.top() + 14), 16)
            g.setColorAt(0, _c("#fff3b0", 0.95)); g.setColorAt(0.45, _c("#ffd25e", 0.8)); g.setColorAt(1, _c("#ffd25e", 0))
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(g)
            p.drawEllipse(QPointF(r.right() - 22, r.top() + 14), 16, 16)
        # ground: grass, dirt, stone, deepslate
        p.fillRect(QRectF(r.left(), top, r.width(), bottom - top), QColor("#7c7f86"))
        p.fillRect(QRectF(r.left(), bottom - (bottom - top) * 0.28, r.width(), (bottom - top) * 0.28), QColor("#4c4f59"))
        p.fillRect(QRectF(r.left(), top + 3, r.width(), 6), QColor("#8a6142"))
        p.fillRect(QRectF(r.left(), top, r.width(), 3.5), QColor("#5fae48"))
        # the canyon
        u = 3.2
        if open_:
            c0, c1 = top - 0.5, bottom - 6
        else:
            c0, c1 = top + (bottom - top) * 0.33, bottom - 5
        path = QPainterPath()
        n = int((c1 - c0) / u)
        left, right = [], []
        for i in range(n + 1):
            y = c0 + i * u
            t = i / max(1, n)
            half = (16 - 9 * t) * (1.0 if open_ else 0.75) + (_jag(i) - 0.5) * 3
            left.append(QPointF(cx - half, y)); right.append(QPointF(cx + half * 0.9 + (_jag(i, 3) - 0.5) * 2, y))
        path.moveTo(left[0])
        for q in left[1:]:
            path.lineTo(q)
        for q in reversed(right):
            path.lineTo(q)
        path.closeSubpath()
        if open_:
            g = QLinearGradient(QPointF(cx, c0), QPointF(cx, c1))
            g.setColorAt(0, QColor("#b9d4ef")); g.setColorAt(0.25, QColor("#30343d")); g.setColorAt(1, QColor("#16181d"))
        else:
            g = QLinearGradient(QPointF(cx, c0), QPointF(cx, c1))
            g.setColorAt(0, QColor("#15161b")); g.setColorAt(1, QColor("#25191a"))
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(g); p.drawPath(path)
        if open_:                                     # a stream at the bottom
            p.setBrush(_c("#3f8fe0", 0.95))
            p.drawRect(QRectF(left[-1].x() + 1, c1 - 2, right[-1].x() - left[-1].x() - 2, 3))
        else:                                         # lava and its glow
            p.setBrush(QColor("#ff7a1f"))
            p.drawRect(QRectF(left[-1].x() + 1, c1 - 2.5, right[-1].x() - left[-1].x() - 2, 3))
            gl = QRadialGradient(QPointF(cx, c1), 22)
            gl.setColorAt(0, _c("#ff8a2a", 0.55)); gl.setColorAt(1, _c("#ff8a2a", 0))
            p.setBrush(gl); p.drawEllipse(QPointF(cx, c1), 22, 22)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        a = theme.ACCENT
        for name, r in zip(self.NAMES, self._cards()):
            on, hov = name == self.value_, name == self._hot
            path = QPainterPath()
            path.addRoundedRect(r, 11, 11)
            p.fillPath(path, QColor(theme._mix(theme.field_bg(), a, 0.20 if on else 0.06 if hov else 0.0)))
            p.save()
            p.setClipPath(path)
            self._scene(p, r, name == "open")
            if not on:
                p.fillRect(r, _c(theme.field_bg(), 0.35 if hov else 0.5))
            # the label band
            band = QRectF(r.left(), r.bottom() - 20, r.width(), 20)
            p.fillRect(band, _c(theme.field_bg(), 0.92))
            p.restore()
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(a) if on else QColor(theme.LINE2 if hov else theme.LINE), 1.6 if on else 1))
            p.drawPath(path)
            f = theme.ui_font(8.6)
            f.setWeight(QFont.Weight.DemiBold if on else QFont.Weight.Medium)
            p.setFont(f)
            p.setPen(QColor(theme.TEXT if on else theme.TEXT2))
            p.drawText(QRectF(r.left(), r.bottom() - 20, r.width(), 20), Qt.AlignmentFlag.AlignCenter, self.SHOWN[name])
        p.end()


# ── the ravine, across and from above, with its three handles ─────────────────
class RavineScene(QWidget):
    changed = Signal(int, int, int)            # length, depth, width (0 = no minimum)

    SECTION_H = 214
    TOP_H = 74

    def __init__(self, mode="open", length=0, depth=0, width=0, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.len_, self.depth, self.width_ = int(length), int(depth), int(width)
        self._m = 1.0 if mode == "open" else 0.0        # 1 open … 0 underground (animated)
        self._hot = None                                # "width" / "depth" / "len"
        self._drag = None
        self._anim = None
        self._t = 0.0                                   # the stream's ripples
        self.setMouseTracking(True)
        self.setFixedHeight(self.SECTION_H + 10 + self.TOP_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._tick = QTimer(self)
        self._tick.setInterval(60)
        self._tick.timeout.connect(self._step)

    # ── values ────────────────────────────────────────────────────────────────
    def values(self):
        return self.len_, self.depth, self.width_

    def set_values(self, length, depth, width):
        self.len_, self.depth, self.width_ = int(length), int(depth), int(width)
        self.update()

    def set_mode(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        target = 1.0 if mode == "open" else 0.0
        if not motion.enabled():
            self._m = target
            self.update()
            return
        start = self._m

        def step(t):
            self._m = start + (target - start) * t
            self.update()
        self._anim = motion.run(self, 420, step)

    def showEvent(self, e):
        super().showEvent(e)
        if motion.enabled():
            self._tick.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._tick.stop()

    def _step(self):
        self._t += 0.06
        self.update(self._section_rect().toRect())

    # ── geometry ──────────────────────────────────────────────────────────────
    def _section_rect(self):
        return QRectF(0.5, 0.5, self.width() - 1, self.SECTION_H)

    def _top_rect(self):
        return QRectF(0.5, self.SECTION_H + 10, self.width() - 1, self.TOP_H - 0.5)

    def _surface_y(self):
        r = self._section_rect()
        return r.top() + 44

    def _scales(self):
        """px per block across (sx) and down (sy): ravines are narrow, the width is drawn larger"""
        r = self._section_rect()
        return r.width() * 0.40 / MAX_WIDTH, (r.bottom() - 30 - self._surface_y()) / MAX_DEPTH

    def _shown_width(self):
        return self.width_ if self.width_ > 0 else 9

    def _shown_depth(self):
        return self.depth if self.depth > 0 else 34

    def _canyon(self):
        """(top y, bottom y, half width at the top in px) of the drawn canyon"""
        sx, sy = self._scales()
        ys = self._surface_y()
        # open: from the surface down; any: a canyon hidden lower, the ground intact above it
        y0 = ys + (1.0 - self._m) * 26
        y1 = y0 + self._shown_depth() * sy
        return y0, y1, self._shown_width() * sx / 2.0

    def _handles(self):
        y0, y1, hw = self._canyon()
        cx = self._section_rect().center().x()
        tr = self._top_rect()
        lx = self._len_x()
        return {"width": [QPointF(cx - hw, y0 + 2), QPointF(cx + hw, y0 + 2)],
                "depth": [QPointF(cx, y1)],
                "len": [QPointF(lx, tr.center().y())]}

    def _len_x(self):
        tr = self._top_rect()
        x0, x1 = tr.left() + 18, tr.right() - 18
        v = self.len_ if self.len_ > 0 else 0
        return x0 + (x1 - x0) * v / MAX_LEN

    def _hit(self, pos):
        best, bd = None, 13.0
        for k, pts in self._handles().items():
            for q in pts:
                d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
                if d < bd:
                    best, bd = k, d
        if best is None and self._top_rect().contains(pos):
            best = "len"
        return best

    # ── mouse ────────────────────────────────────────────────────────────────
    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag:
            self._drag_to(pos)
            return
        h = self._hit(pos)
        if h != self._hot:
            self._hot = h
            self.setCursor({"width": Qt.CursorShape.SizeHorCursor, "depth": Qt.CursorShape.SizeVerCursor,
                            "len": Qt.CursorShape.SizeHorCursor}.get(h, Qt.CursorShape.ArrowCursor))
            self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        if not self._drag:
            self._hot = None
            self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        h = self._hit(e.position())
        if h:
            self._drag = h
            self._drag_to(e.position())

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = None
            self.update()

    def mouseDoubleClickEvent(self, e):
        h = self._hit(e.position())                     # double-click: no minimum
        if h == "width":
            self.width_ = 0
        elif h == "depth":
            self.depth = 0
        elif h == "len":
            self.len_ = 0
        else:
            return
        self.update()
        self.changed.emit(self.len_, self.depth, self.width_)

    def _drag_to(self, pos):
        sx, sy = self._scales()
        cx = self._section_rect().center().x()
        if self._drag == "width":
            v = int(round(abs(pos.x() - cx) * 2 / sx))
            self.width_ = max(0, min(MAX_WIDTH, v))
        elif self._drag == "depth":
            y0, _y1, _hw = self._canyon()
            v = int(round((pos.y() - y0) / sy))
            self.depth = max(0, min(MAX_DEPTH, v))
        elif self._drag == "len":
            tr = self._top_rect()
            x0, x1 = tr.left() + 18, tr.right() - 18
            v = int(round((pos.x() - x0) / (x1 - x0) * MAX_LEN))
            self.len_ = max(0, min(MAX_LEN, v))
        self.update()
        self.changed.emit(self.len_, self.depth, self.width_)

    # ── painting ─────────────────────────────────────────────────────────────
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_section(p)
        self._paint_top(p)
        p.end()

    def _frame(self, p, r):
        path = QPainterPath()
        path.addRoundedRect(r, 11, 11)
        return path

    def _paint_section(self, p):
        r = self._section_rect()
        clip = self._frame(p, r)
        m = self._m
        ys = self._surface_y()
        sx, s = self._scales()
        cx = r.center().x()
        y0, y1, hw = self._canyon()
        p.save()
        p.setClipPath(clip)
        # sky: day when open, a dim dusk underground
        sky = QLinearGradient(r.topLeft(), QPointF(r.left(), ys))
        sky.setColorAt(0, _mix("#26304a", "#6fa8ea", m)); sky.setColorAt(1, _mix("#4a5670", "#cfe5ff", m))
        p.fillRect(QRectF(r.left(), r.top(), r.width(), ys - r.top()), sky)
        if m > 0.02:
            g = QRadialGradient(QPointF(r.right() - 34, r.top() + 22), 26)
            g.setColorAt(0, _c("#fff4bb", 0.95 * m)); g.setColorAt(0.5, _c("#ffd25e", 0.7 * m)); g.setColorAt(1, _c("#ffd25e", 0))
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(g)
            p.drawEllipse(QPointF(r.right() - 34, r.top() + 22), 26, 26)
        # ground layers, in blocks
        bottom = r.bottom()
        p.fillRect(QRectF(r.left(), ys, r.width(), bottom - ys), QColor("#7b7e86"))
        dsl = ys + 40 * s
        p.fillRect(QRectF(r.left(), dsl, r.width(), bottom - dsl), QColor("#4b4e58"))
        p.fillRect(QRectF(r.left(), ys + 1 * s, r.width(), 3 * s), QColor("#8a6142"))
        p.fillRect(QRectF(r.left(), ys, r.width(), max(2.0, 1 * s)), QColor("#5fae48"))
        # speckles: darker stone, gravel, a few ores (fixed, like blocks)
        b = 6.0
        p.setPen(Qt.PenStyle.NoPen)
        k = 0
        y = ys + 4 * s + b
        while y < bottom - b:
            x = r.left() + (_jag(k, 17) * b)
            while x < r.right() - b:
                v = _jag(k, 29)
                if v < 0.10:
                    p.setBrush(_c("#000000", 0.13)); p.drawRect(QRectF(x, y, b, b))
                elif v < 0.13:
                    p.setBrush(_c("#ffffff", 0.10)); p.drawRect(QRectF(x, y, b, b))
                elif v < 0.135:
                    p.setBrush(_c("#e2b07a", 0.55)); p.drawRect(QRectF(x + 1.5, y + 1.5, 3, 3))
                elif v < 0.138:
                    p.setBrush(_c("#7fe0e8", 0.6)); p.drawRect(QRectF(x + 1.5, y + 1.5, 3, 3))
                x += b
                k += 1
            y += b
        # the canyon: block-stepped walls, narrowing to its floor
        n = max(2, int((y1 - y0) / max(3.0, 2 * s)))
        left, right = [], []
        for i in range(n + 1):
            t = i / n
            yy = y0 + (y1 - y0) * t
            half = hw * (1.0 - 0.55 * t ** 1.4)
            jl = (_jag(i) - 0.5) * sx * 0.9
            jr = (_jag(i, 5) - 0.5) * sx * 0.9
            left.append(QPointF(cx - half + jl, yy))
            right.append(QPointF(cx + half + jr, yy))
        path = QPainterPath(QPointF(left[0]))
        for i in range(1, len(left)):                  # stair steps (Minecraft blocks)
            path.lineTo(QPointF(left[i - 1].x(), left[i].y())); path.lineTo(left[i])
        path.lineTo(right[-1])
        for i in range(len(right) - 2, -1, -1):
            path.lineTo(QPointF(right[i + 1].x(), right[i].y())); path.lineTo(right[i])
        path.closeSubpath()
        inside = QLinearGradient(QPointF(cx, y0), QPointF(cx, y1))
        inside.setColorAt(0, _mix("#16171c", "#a9c8ea", m)); inside.setColorAt(0.18, _mix("#121318", "#3a3f4a", m))
        inside.setColorAt(1, QColor("#121317"))
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(inside); p.drawPath(path)
        # the floor: a stream (open) or lava (underground)
        fl, fr = left[-1].x(), right[-1].x()
        if m > 0.5:
            p.setBrush(_c("#3d8fe6", 0.95))
            p.drawRect(QRectF(fl + 1, y1 - 3, max(2.0, fr - fl - 2), 3.5))
            p.setPen(QPen(_c("#cfe8ff", 0.7), 1))
            for k in range(3):
                xx = fl + 3 + ((self._t * 9 + k * 11) % max(4.0, fr - fl - 6))
                p.drawLine(QPointF(xx, y1 - 2), QPointF(xx + 3, y1 - 2))
        else:
            p.setBrush(QColor("#ff7a1f"))
            p.drawRect(QRectF(fl + 1, y1 - 3, max(2.0, fr - fl - 2), 3.5))
            gl = QRadialGradient(QPointF(cx, y1), 34)
            gl.setColorAt(0, _c("#ff8a2a", 0.45)); gl.setColorAt(1, _c("#ff8a2a", 0))
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(gl); p.drawEllipse(QPointF(cx, y1), 34, 34)
        # dimensions
        acc = QColor(theme.ACCENT)
        dim = QPen(_c("#ffffff", 0.85), 1.2, Qt.PenStyle.DashLine)
        p.setPen(dim)
        p.drawLine(QPointF(cx - hw, y0 - 9), QPointF(cx + hw, y0 - 9))
        xr = cx + hw + 22
        p.drawLine(QPointF(xr, y0), QPointF(xr, y1))
        f = theme.ui_font(8.4)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        word = "deep" if self.mode == "open" else "tall"
        self._label(p, QPointF(cx, y0 - 20), (f"≥ {self.width_} wide" if self.width_ else "any width"),
                    self._hot == "width" or self._drag == "width")
        anyd = "any depth" if self.mode == "open" else "any height"
        self._label(p, QPointF(xr + 4, (y0 + y1) / 2), (f"≥ {self.depth} {word}" if self.depth else anyd),
                    self._hot == "depth" or self._drag == "depth", left=True)
        # handles
        for k, pts in self._handles().items():
            if k == "len":
                continue
            hot = self._hot == k or self._drag == k
            for q in pts:
                p.setPen(QPen(QColor("#ffffff"), 1.6))
                p.setBrush(acc if hot else _c(theme.ACCENT, 0.75))
                p.drawEllipse(q, 6.5 if hot else 5.0, 6.5 if hot else 5.0)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawPath(clip)

    def _label(self, p, at, text, hot, left=False):
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(text) + 14
        h = 19
        rr = QRectF(at.x() if left else at.x() - w / 2, at.y() - h / 2, w, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c(theme.ACCENT, 0.95) if hot else _c("#0e1016", 0.62))
        p.drawRoundedRect(rr, 9.5, 9.5)
        p.setPen(QColor(theme.on_accent(theme.ACCENT)) if hot else QColor("#ffffff"))
        p.drawText(rr, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_top(self, p):
        r = self._top_rect()
        clip = self._frame(p, r)
        p.save()
        p.setClipPath(clip)
        p.fillRect(r, QColor("#5c9e49"))
        # grass patches
        for i in range(int(r.width() / 9)):
            x = r.left() + i * 9 + _jag(i, 11) * 6
            y = r.top() + 6 + _jag(i, 13) * (r.height() - 12)
            p.fillRect(QRectF(x, y, 5, 5), _c("#78bb5c" if i % 3 else "#4d8a3c", 0.9))
        x0, x1 = r.left() + 18, r.right() - 18
        cy = r.center().y()
        lx = self._len_x()

        def wiggle(x):
            return cy + math.sin((x - x0) / 23.0) * 9 + math.sin((x - x0) / 9.0) * 2.5

        def crack(xa, xb, width, col):
            pts_l, pts_r = [], []
            n = max(2, int((xb - xa) / 4))
            for i in range(n + 1):
                x = xa + (xb - xa) * i / n
                t = (x - x0) / max(1.0, x1 - x0)
                hw = width * (0.35 + 0.65 * math.sin(math.pi * min(1.0, max(0.0, t))))
                yy = wiggle(x)
                pts_l.append(QPointF(x, yy - hw)); pts_r.append(QPointF(x, yy + hw))
            path = QPainterPath(pts_l[0])
            for q in pts_l[1:]:
                path.lineTo(q)
            for q in reversed(pts_r):
                path.lineTo(q)
            path.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(col); p.drawPath(path)
        # the whole possible ravine, faint; then the wanted length, dark and deep
        crack(x0, x1, 6.5, _c("#1a1c22", 0.22))
        if self.len_ > 0:
            crack(x0, lx, 7.5, QColor("#1b1d24"))
            crack(x0 + 2, lx - 2, 2.2, _c("#3d8fe6", 0.85) if self._m > 0.5 else _c("#ff7a1f", 0.9))
        # ruler
        p.setPen(QPen(_c("#ffffff", 0.75), 1))
        f = theme.ui_font(7.4)
        p.setFont(f)
        for v in (0, 25, 50, 75, 100):
            xx = x0 + (x1 - x0) * v / MAX_LEN
            p.drawLine(QPointF(xx, r.bottom() - 9), QPointF(xx, r.bottom() - 4))
            p.drawText(QRectF(xx - 15, r.bottom() - 21, 30, 12), Qt.AlignmentFlag.AlignCenter, str(v))
        # the handle and its value
        hot = self._hot == "len" or self._drag == "len"
        q = QPointF(lx, wiggle(lx))
        p.setPen(QPen(QColor("#ffffff"), 1.6))
        p.setBrush(QColor(theme.ACCENT) if hot else _c(theme.ACCENT, 0.8))
        p.drawEllipse(q, 7 if hot else 5.5, 7 if hot else 5.5)
        f = theme.ui_font(8.4)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        word = "long, open" if self.mode == "open" else "long"
        txt = f"≥ {self.len_} blocks {word}" if self.len_ else "any length"
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(txt) + 14
        bx = min(max(lx - w / 2, r.left() + 4), r.right() - w - 4)
        self._label(p, QPointF(bx, r.top() + 13), txt, hot, left=True)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawPath(clip)
