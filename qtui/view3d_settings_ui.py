"""qtui/view3d_settings_ui.py — (12/12) the pieces of the 3D view's settings window (qtui/view3d_options.GraphicsDialog):

    SliderTrack     a slider drawn by hand: a click puts the value where it lands, a drag follows the mouse to the
                    nearest step (a small move is never lost), wheel and arrow keys move one step
    ValueEdit       the value beside a slider, typed in (Enter) — "Off", "Unlimited"… understood
    Row             one setting: title (+ its cost: Light / Medium / Heavy), description, control
    PresetCard      a graphics preset as a card: a little landscape drawn more richly as the preset rises, its name,
                    what it sets, a cost meter; "Recommended" on the one that suits this PC
    PackCard        a shader pack choice (Off / Photon / a pack of yours)
    PackOptions     the shader pack's own settings screen (as Iris shows it): its menus, switches, choices and
                    sliders with the pack's names and help, what was changed marked, a search
"""
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF,
                           QRadialGradient)
from PySide6.QtWidgets import (QAbstractButton, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

IMPACT = {"light": ("Light", "#5fd08a"), "medium": ("Medium", "#f2c14e"), "heavy": ("Heavy", "#ef7b6b")}


def _theme():
    from qtui import theme
    return theme


def _col(hex_, a=1.0):
    c = QColor(hex_)
    c.setAlphaF(max(0.0, min(1.0, c.alphaF() * a)))
    return c


# ── slider ──────────────────────────────────────────────────────────────────
class SliderTrack(QWidget):
    """Positions 0 … n; moved: (position) while it moves (each new step once)."""
    moved = Signal(int)

    def __init__(self, n, parent=None):
        super().__init__(parent)
        self.n = max(1, int(n))
        self.pos = 0
        self._drag = False
        self._hover = False
        self.ticks = self.n <= 16
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return QSize(220, 28)

    def _x0(self):
        return 10.0

    def _x1(self):
        return self.width() - 10.0

    def _x_of(self, p):
        return self._x0() + (self._x1() - self._x0()) * p / self.n

    def _p_at(self, x):
        t = (x - self._x0()) / max(1.0, self._x1() - self._x0())
        return int(round(max(0.0, min(1.0, t)) * self.n))

    def set_pos(self, p, emit=False):
        p = max(0, min(self.n, int(p)))
        if p != self.pos:
            self.pos = p
            self.update()
            if emit:
                self.moved.emit(p)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = True
            self.setFocus()
            self.set_pos(self._p_at(e.position().x()), emit=True)

    def mouseMoveEvent(self, e):
        if self._drag:
            self.set_pos(self._p_at(e.position().x()), emit=True)

    def mouseReleaseEvent(self, e):
        self._drag = False
        self.update()

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def wheelEvent(self, e):
        d = 1 if e.angleDelta().y() > 0 else -1 if e.angleDelta().y() < 0 else 0
        if d:
            self.set_pos(self.pos + d, emit=True)
        e.accept()

    def keyPressEvent(self, e):
        k = e.key()
        big = max(1, self.n // 10)
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Down: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: 1,
                Qt.Key.Key_PageDown: -big, Qt.Key.Key_PageUp: big}.get(k)
        if step:
            self.set_pos(self.pos + step, emit=True)
        elif k == Qt.Key.Key_Home:
            self.set_pos(0, emit=True)
        elif k == Qt.Key.Key_End:
            self.set_pos(self.n, emit=True)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e):
        th = _theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)
        cy = self.height() / 2.0
        x0, x1 = self._x0(), self._x1()
        xh = self._x_of(self.pos)
        groove = QRectF(x0, cy - 2.5, x1 - x0, 5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_col(th.TEXT, 0.12))
        p.drawRoundedRect(groove, 2.5, 2.5)
        acc = QColor(th.ACCENT)
        g = QLinearGradient(QPointF(x0, 0), QPointF(max(x0 + 1, xh), 0))
        g.setColorAt(0, _col(th.ACCENT, 0.55))
        g.setColorAt(1, acc)
        p.setBrush(g)
        p.drawRoundedRect(QRectF(x0, cy - 2.5, max(5.0, xh - x0), 5), 2.5, 2.5)
        if self.ticks and self.n > 1:
            for i in range(self.n + 1):
                x = self._x_of(i)
                p.setBrush(_col("#ffffff", 0.55) if i <= self.pos else _col(th.TEXT, 0.28))
                p.drawEllipse(QPointF(x, cy), 1.3, 1.3)
        r = 8.5 if (self._drag or self._hover) else 7.5
        if self._drag or self.hasFocus():
            p.setBrush(_col(th.ACCENT, 0.22))
            p.drawEllipse(QPointF(xh, cy), r + 5, r + 5)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawEllipse(QPointF(xh, cy + 1.2), r, r)
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(acc, 2.0))
        p.drawEllipse(QPointF(xh, cy), r, r)


class ValueEdit(QLineEdit):
    """The value shown beside a slider; typed in, Enter applies (parse(text) → value or None)."""
    typed = Signal(object)

    def __init__(self, parse, parent=None):
        super().__init__(parent)
        self.parse = parse
        self.setFixedWidth(96)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        th = _theme()
        self.setStyleSheet(f"QLineEdit {{ background: transparent; border: 1px solid transparent; border-radius: 7px;"
                           f" padding: 3px 6px; color: {th.TEXT}; font-weight: 600; }}"
                           f"QLineEdit:hover {{ border-color: {th.LINE2}; }}"
                           f"QLineEdit:focus {{ border-color: {th.ACCENT}; background: {th._rgba(th.TEXT, 0.05)}; }}")
        self.setToolTip("Type a value, then Enter")
        self.returnPressed.connect(self._enter)
        self._shown = ""
        self._fit = ()

    def fit(self, texts):
        """(12/12) wide enough for the longest of these texts in the font really used (it was cut at 96 px)."""
        self._fit = tuple(texts)
        if self.isVisible():
            self._refit()

    def _refit(self):
        if not self._fit:
            return
        from PySide6.QtGui import QFont, QFontMetrics
        self.ensurePolished()
        f = QFont(self.font())
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        self.setFixedWidth(max(96, max(fm.horizontalAdvance(t) for t in self._fit) + 28))

    def showEvent(self, e):
        self._refit()
        super().showEvent(e)

    def show_text(self, t):
        self._shown = t
        if not self.hasFocus():
            self.setText(t)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.setText(self._shown)

    def _enter(self):
        v = self.parse(self.text())
        if v is not None:
            self.typed.emit(v)
        self.clearFocus()


# ── a setting's row ─────────────────────────────────────────────────────────
class Row(QFrame):
    """Title (and its cost), description, control on the right; search_text for the window's search."""

    def __init__(self, title, desc, control, impact=None, parent=None):
        super().__init__(parent)
        from qtui.widgets import body
        self.setObjectName("SetRow")
        self.title = title
        self.search_text = f"{title} {desc}".lower()
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 11, 14, 11)
        h.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(3)
        tr = QHBoxLayout()
        tr.setSpacing(8)
        t = QLabel(title)
        t.setObjectName("SetTitle")
        tr.addWidget(t)
        if impact in IMPACT:
            tr.addWidget(impact_chip(impact))
        tr.addStretch(1)
        left.addLayout(tr)
        self.desc = None
        if desc:
            self.desc = body(desc, muted=True, small=True)
            left.addWidget(self.desc)
        h.addLayout(left, 1)
        if control is not None:
            h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self._flash = 0.0

    def flash(self):
        """A short glow (the search led here)."""
        from qtui import motion
        if not motion.enabled():
            return

        def step(t):
            self._flash = math.sin(t * math.pi)
            self.update()
        motion.run(self, 900, step)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._flash > 0.01:
            th = _theme()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(_col(th.ACCENT, 0.9 * self._flash), 1.5))
            p.setBrush(_col(th.ACCENT, 0.14 * self._flash))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 10, 10)


def impact_chip(level):
    name, col = IMPACT[level]
    lab = QLabel(name)
    lab.setToolTip({"light": "Costs little: change it freely.",
                    "medium": "Costs some frames per second.",
                    "heavy": "Costs a lot: lower it first when the view is slow."}[level])
    lab.setStyleSheet(f"QLabel {{ color: {col}; background: {_theme()._rgba(col, 0.13)}; border: 1px solid "
                      f"{_theme()._rgba(col, 0.40)}; border-radius: 7px; padding: 0px 7px; font-size: 7.5pt; "
                      f"font-weight: 700; }}")
    return lab


# ── presets ─────────────────────────────────────────────────────────────────
def draw_landscape(p, r, level, pal):
    """A little landscape in r, richer as level (0 … 5) rises: blocky and flat at 0; far hills, a sun with its glow,
    trees, shade and haze at 5. pal: (sky top, sky bottom, near, far)."""
    p.save()
    path = QPainterPath()
    path.addRoundedRect(r, 10, 10)
    p.setClipPath(path)
    sky = QLinearGradient(r.topLeft(), r.bottomLeft())
    sky.setColorAt(0, QColor(pal[0]))
    sky.setColorAt(1, QColor(pal[1]))
    p.fillRect(r, sky)
    # the sun (and its glow from the third level)
    sx, sy = r.left() + r.width() * 0.74, r.top() + r.height() * (0.34 - 0.02 * level)
    if level >= 2:
        g = QRadialGradient(QPointF(sx, sy), r.height() * (0.25 + 0.06 * level))
        g.setColorAt(0, QColor(255, 236, 190, 150 + 15 * level))
        g.setColorAt(1, QColor(255, 236, 190, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawEllipse(QPointF(sx, sy), r.height() * 0.6, r.height() * 0.6)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 244, 214))
    if level == 0:
        p.drawRect(QRectF(sx - 6, sy - 6, 12, 12))
    else:
        p.drawEllipse(QPointF(sx, sy), 6 + level * 0.6, 6 + level * 0.6)
    # hills: the farther ones paler (haze), the steps finer as the level rises (blocky below Ultra)
    layers = 1 + (level + 1) // 2
    step = max(2.0, 11.0 - level * 2.0)
    smooth = level >= 4

    def hill(x, far, ph):
        u = (x - r.left()) / r.width()
        return (0.55 * math.sin(u * (7.5 - far * 1.8) + ph) + 0.30 * math.sin(u * 14.0 + ph * 1.7)
                + 0.15 * math.sin(u * 27.0 + ph * 0.6))
    for k in range(layers):
        far = layers - 1 - k                       # 0 = nearest
        base = r.top() + r.height() * (0.78 - 0.15 * far)
        amp = r.height() * (0.16 + 0.05 * far)
        ph = 1.9 * far + 0.4
        c = QColor(pal[2]) if far == 0 else QColor(pal[3])
        if far > 0:
            hz = QColor(pal[1])
            t = min(0.7, 0.18 + 0.2 * far)
            c = QColor(int(c.red() * (1 - t) + hz.red() * t), int(c.green() * (1 - t) + hz.green() * t),
                       int(c.blue() * (1 - t) + hz.blue() * t))
        pts = []
        x = r.left()
        while x <= r.right() + step:
            y = base - amp * hill(x, far, ph)
            if not smooth:
                y = round(y / step) * step
                pts.append(QPointF(x, y))
                pts.append(QPointF(x + step, y))
            else:
                pts.append(QPointF(x, y))
            x += step
        poly = QPolygonF([QPointF(r.left(), r.bottom())] + pts + [QPointF(r.right(), r.bottom())])
        p.setPen(Qt.PenStyle.NoPen)
        if far == 0 and not smooth:                # dirt under a band of grass, like the game's blocks
            p.setBrush(QColor(134, 96, 67))
            p.drawPolygon(poly)
            band = QPolygonF(pts + [QPointF(pt.x(), pt.y() + max(3.0, step * 0.6)) for pt in reversed(pts)])
            p.setBrush(c)
            p.drawPolygon(band)
        else:
            if far == 0:
                g = QLinearGradient(QPointF(0, base - amp), QPointF(0, r.bottom()))
                g.setColorAt(0, c.lighter(115))
                g.setColorAt(1, c.darker(140))
                p.setBrush(g)
            else:
                p.setBrush(c)
            p.drawPolygon(poly)
        if far == 0 and level >= 3:              # trees on the near hills
            tc = QColor(pal[2]).darker(165)
            for i in range(8 + level * 3):
                tx = r.left() + 6 + (i * 41.0 % (r.width() - 12))
                ty = base - amp * hill(tx, far, ph)
                sz = 3.4 + (i % 3) * 0.9
                p.setBrush(tc)
                p.drawEllipse(QPointF(tx, ty - sz * 0.9), sz, sz * 1.15)
    if level >= 4:                               # shade at the foot, haze over the distance
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0.45, QColor(255, 255, 255, 0))
        g.setColorAt(0.62, QColor(255, 255, 255, 30))
        g.setColorAt(1.0, QColor(0, 0, 0, 70))
        p.fillRect(r, g)
    if level == 0:                               # chunky pixels
        p.setPen(QPen(QColor(0, 0, 0, 28), 1))
        for gx in range(int(r.left()), int(r.right()), 8):
            p.drawLine(QPointF(gx, r.top()), QPointF(gx, r.bottom()))
        for gy in range(int(r.top()), int(r.bottom()), 8):
            p.drawLine(QPointF(r.left(), gy), QPointF(r.right(), gy))
    p.restore()


PALETTES = [("#8fb4d9", "#c9d8e6", "#5f8f4e", "#7b9a74"),
            ("#6fa6e0", "#cfe2f2", "#4f8f45", "#7aa37a"),
            ("#4d8fdc", "#bcd9f2", "#3f8a3f", "#6f9e7f"),
            ("#3b78d0", "#f2d7b0", "#3d7f39", "#7896a4"),
            ("#2d5fb8", "#f6c48f", "#3a6f33", "#6e7fa8"),
            ("#24479b", "#f8b37a", "#2f6130", "#6a6fa6")]


class PresetCard(QAbstractButton):
    """A graphics preset: picture, name, what it sets, a cost meter; checked = chosen."""

    def __init__(self, name, level, line, cost, parent=None):
        super().__init__(parent)
        self.name, self.level, self.line, self.cost = name, int(level), line, int(cost)
        self.recommended = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(196, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(158)
        self._hover = 0.0
        self.setToolTip(line)

    def sizeHint(self):
        return QSize(214, 158)

    def enterEvent(self, e):
        self._hover = 1.0
        self.update()

    def leaveEvent(self, e):
        self._hover = 0.0
        self.update()

    def paintEvent(self, _e):
        th = _theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        on = self.isChecked()
        acc = QColor(th.ACCENT)
        if on:                                     # the chosen one glows
            for k, a in ((4.0, 0.10), (2.0, 0.18)):
                p.setPen(QPen(_col(th.ACCENT, a * 2), k))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(-0.5, -0.5, 0.5, 0.5), 13, 13)
        p.setPen(QPen(acc if on else _col(th.TEXT, 0.14 + 0.10 * self._hover), 1.5 if on else 1.0))
        p.setBrush(_col(th.TEXT, 0.045 + 0.03 * self._hover) if not on else _col(th.ACCENT, 0.10))
        p.drawRoundedRect(r, 13, 13)
        art = QRectF(r.left() + 6, r.top() + 6, r.width() - 12, 72)
        draw_landscape(p, art, self.level, PALETTES[max(0, min(5, self.level))])
        # name, line, cost
        f = QFont(self.font())
        f.setPointSizeF(10.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(th.TEXT))
        p.drawText(QRectF(r.left() + 12, art.bottom() + 8, r.width() - 24, 20),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.name)
        f.setBold(False)
        f.setPointSizeF(8.0)
        p.setFont(f)
        p.setPen(QColor(th.TEXT2))
        p.drawText(QRectF(r.left() + 12, art.bottom() + 28, r.width() - 24, 34),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, self.line)
        # cost: five bars
        bx, by = r.right() - 12 - 5 * 7, art.bottom() + 12
        for i in range(5):
            hb = 4 + i * 2.4
            lit = i < self.cost
            cc = QColor(IMPACT["light"][1] if self.cost <= 2 else IMPACT["medium"][1] if self.cost <= 3
                        else IMPACT["heavy"][1])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(cc if lit else _col(th.TEXT, 0.15))
            p.drawRoundedRect(QRectF(bx + i * 7, by + 14 - hb, 5, hb), 1.5, 1.5)
        if self.recommended:
            txt = "Recommended"
            f.setPointSizeF(7.5)
            f.setBold(True)
            p.setFont(f)
            w = p.fontMetrics().horizontalAdvance(txt) + 16
            chip = QRectF(art.right() - w - 6, art.top() + 6, w, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 24, 32, 200))
            p.drawRoundedRect(chip, 9, 9)
            p.setPen(QColor("#9ef0b8"))
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, txt)
        if on:                                     # a check in the corner
            c = QPointF(art.left() + 16, art.top() + 16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(acc)
            p.drawEllipse(c, 10, 10)
            p.setPen(QPen(QColor(th.ON_ACCENT), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawPolyline(QPolygonF([QPointF(c.x() - 4.5, c.y()), QPointF(c.x() - 1, c.y() + 3.5),
                                      QPointF(c.x() + 5, c.y() - 3.5)]))


class PackCard(QAbstractButton):
    """A shader pack choice: an icon tile, its name and a line; checked = chosen."""

    def __init__(self, name, line, icon, colour, parent=None):
        super().__init__(parent)
        self.name, self.line, self.icon_name, self.colour = name, line, icon, colour
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(76)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._hover = False

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def paintEvent(self, _e):
        from qtui import brand
        th = _theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        on = self.isChecked()
        p.setPen(QPen(QColor(th.ACCENT) if on else _col(th.TEXT, 0.16 if self._hover else 0.11), 1.5 if on else 1.0))
        p.setBrush(_col(th.ACCENT, 0.10) if on else _col(th.TEXT, 0.06 if self._hover else 0.035))
        p.drawRoundedRect(r, 12, 12)
        pm = brand.icon_tile(self.icon_name, self.colour, 44, 22)
        p.drawPixmap(QRectF(r.left() + 14, r.center().y() - 22, 44, 44), pm, QRectF(pm.rect()))
        f = QFont(self.font())
        f.setPointSizeF(10.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(th.TEXT))
        p.drawText(QRectF(r.left() + 70, r.top() + 12, r.width() - 80, 22), Qt.AlignmentFlag.AlignVCenter, self.name)
        f.setBold(False)
        f.setPointSizeF(8.0)
        p.setFont(f)
        p.setPen(QColor(th.TEXT2))
        p.drawText(QRectF(r.left() + 70, r.top() + 34, r.width() - 80, 32),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, self.line)


# ── the shader pack's own settings ──────────────────────────────────────────
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class PackOptions(QWidget):
    """The pack's menus (shaders.properties' screens), its options with their names and help (lang/en_US.lang).
    changed(): an option was changed (values() holds them, only those that differ from the pack's defaults)."""
    changed = Signal()

    def __init__(self, pack, values, parent=None):
        super().__init__(parent)
        self.pack = pack
        self.opts = pack.options()
        self.scr = pack.screens()
        self.sliders = pack.sliders()
        self.L = pack.lang()
        self.iris = pack.iris_only()                # (12/12) need Iris itself: off, not offered
        self.vals = {k: v for k, v in dict(values or {}).items() if k in self.opts and k not in self.iris}
        self.path = [""]
        self.query = ""
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.back = QPushButton("‹")
        self.back.setFixedSize(30, 30)
        self.back.setToolTip("Back")
        self.back.clicked.connect(self.go_back)
        bar.addWidget(self.back)
        self.crumbs = QHBoxLayout()
        self.crumbs.setSpacing(2)
        bar.addLayout(self.crumbs, 1)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find an option…")
        self.find.setClearButtonEnabled(True)
        self.find.setFixedWidth(210)
        self.find.textChanged.connect(self._search)
        bar.addWidget(self.find)
        v.addLayout(bar)
        from qtui.settings_dialog import SetGroup
        self.group = SetGroup()
        v.addWidget(self.group)
        self.rows = []
        self.show_screen("")

    # names
    @property
    def pack_title(self):
        import re
        n = self.pack.name.replace("_", " ").strip()
        n = re.sub(r"\s+v(\d)", r" v\1", n)
        return n[:1].upper() + n[1:]

    def label(self, k):
        return self.L.get(f"option.{k}") or k.replace("_", " ").title()

    def comment(self, k):
        return self.L.get(f"option.{k}.comment", "")

    def screen_label(self, s):
        return self.L.get(f"screen.{s}") or s.replace("_", " ").title()

    def value_label(self, k, v):
        t = self.L.get(f"value.{k}.{v}")
        if t:
            return t
        if v is True:
            return "On"
        if v is False:
            return "Off"
        n = _num(v)
        pre, suf = self.L.get(f"prefix.{k}", ""), self.L.get(f"suffix.{k}", "")
        if n is not None:
            s = f"{n:g}" if abs(n) < 1e6 else str(v)
            return f"{pre}{s}{suf}"
        return f"{pre}{str(v).replace('_', ' ').title()}{suf}"

    def default(self, k):
        kind, d, _vals = self.opts[k]
        return bool(d) if kind == "bool" else str(d)

    def value(self, k):
        return self.vals.get(k, self.default(k))

    def values(self):
        return dict(self.vals)

    def set_value(self, k, v):
        if v == self.default(k):
            self.vals.pop(k, None)
        else:
            self.vals[k] = v
        self.changed.emit()

    def set_values(self, vals):
        self.vals = {k: v for k, v in dict(vals or {}).items() if k in self.opts and k not in self.iris
                     and v != self.default(k)}
        self._rebuild()
        self.changed.emit()

    # navigation
    def show_screen(self, s):
        if s == "":
            self.path = [""]
        elif s in self.path:
            self.path = self.path[:self.path.index(s) + 1]
        else:
            self.path.append(s)
        self._rebuild()

    def go_back(self):
        if self.query:
            self.find.clear()
            return
        if len(self.path) > 1:
            self.path.pop()
            self._rebuild()

    def find_screen(self, k):
        """The screen listing option k (the first found)."""
        for s, items in self.scr.items():
            if k in items:
                return s
        return ""

    def open_option(self, k):
        s = self.find_screen(k)
        chain = []
        cur = s
        for _ in range(8):                         # its parents back to the main screen
            chain.insert(0, cur)
            if cur == "":
                break
            par = next((ps for ps, it in self.scr.items() if f"[{cur}]" in it), "")
            cur = par
        self.find.blockSignals(True)
        self.find.clear()
        self.find.blockSignals(False)
        self.query = ""
        self.path = [c for c in chain if c != ""]
        self.path.insert(0, "")
        self._rebuild()
        for r in self.rows:
            if getattr(r, "key", None) == k:
                QTimer.singleShot(60, r.flash)
                return r
        return None

    def _search(self, t):
        self.query = t.strip().lower()
        self._rebuild()

    def _crumbs(self):
        while self.crumbs.count():
            w = self.crumbs.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        th = _theme()
        items = [(s, self.pack_title if s == "" else self.screen_label(s)) for s in self.path]
        if self.query:
            items = [("", self.pack_title), (None, f"Search: “{self.find.text().strip()}”")]
        for i, (s, name) in enumerate(items):
            last = i == len(items) - 1
            b = QPushButton(name)
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"QPushButton {{ border: 0; background: transparent; padding: 4px 6px; color: "
                            f"{th.TEXT if last else th.TEXT2}; font-weight: {700 if last else 500}; }}"
                            f"QPushButton:hover {{ color: {th.ACCENT}; }}")
            if s is not None and not last:
                b.clicked.connect(lambda _=False, s=s: (self.find.clear(), self.show_screen(s)))
            self.crumbs.addWidget(b)
            if not last:
                sep = QLabel("›")
                sep.setStyleSheet(f"color: {th.TEXT3};")
                self.crumbs.addWidget(sep)
        self.crumbs.addStretch(1)
        self.back.setEnabled(len(self.path) > 1 or bool(self.query))

    def _rebuild(self):
        for r in self.rows:
            r.hide()
            r.setParent(None)
            r.deleteLater()
        self.rows = []
        self.group.rows = []
        self._crumbs()
        if self.query:
            q = self.query
            keys = [k for k in self.opts if q in k.lower() or q in self.label(k).lower() or q in self.comment(k).lower()]
            items = keys[:60]
        else:
            items = self.scr.get(self.path[-1], [])
        n = 0
        for it in items:
            if it.startswith("<") or it == "*":
                continue
            if it.startswith("["):
                s = it[1:-1]
                if s not in self.scr:
                    continue
                r = self._screen_row(s)
            elif it in self.opts:
                r = self._option_row(it)
            else:
                continue
            self.group.add(r)
            self.rows.append(r)
            n += 1
        if not n:
            lab = Row("Nothing here", "No option matches." if self.query else "This menu is empty.", None)
            self.group.add(lab)
            self.rows.append(lab)
        self.group.update()

    def _count(self, s, depth=0):
        n = 0
        for it in self.scr.get(s, []):
            if it.startswith("[") and depth < 6:
                n += self._count(it[1:-1], depth + 1)
            elif it in self.opts:
                n += 1
        return n

    def _screen_row(self, s):
        th = _theme()
        go = QPushButton("›")
        go.setProperty("kind", "ghost")
        go.setFixedWidth(46)
        go.setCursor(Qt.CursorShape.PointingHandCursor)
        go.clicked.connect(lambda _=False, s=s: self.show_screen(s))
        n = self._count(s)
        desc = self.L.get(f"screen.{s}.comment", "") or f"{n} setting{'s' if n != 1 else ''}"
        r = Row(self.screen_label(s), desc, go)
        r.setCursor(Qt.CursorShape.PointingHandCursor)
        r.mousePressEvent = lambda e, s=s: self.show_screen(s)
        r.key = None
        # changed options inside: a dot
        inside = self._changed_inside(s)
        if inside:
            go.setText(f"{inside} changed  ›")
            go.setFixedWidth(120)
            go.setStyleSheet(f"QPushButton {{ color: {th.ACCENT}; }}")
        return r

    def _changed_inside(self, s, depth=0):
        if depth > 6:
            return 0
        n = 0
        for it in self.scr.get(s, []):
            if it.startswith("["):
                n += self._changed_inside(it[1:-1], depth + 1)
            elif it in self.vals:
                n += 1
        return n

    def _option_row(self, k):
        from qtui.settings_dialog import Switch
        kind, d, vals = self.opts[k]
        cur = self.value(k)
        if k in self.iris:                         # (12/12) needs Iris' own features: not in SSA
            lab = QLabel("Needs Iris")
            lab.setObjectName("Muted")
            r = Row(self.label(k), "Not available in SSA: this needs Iris itself (its custom images). Kept off.", lab)
            r.key = k
            r.setEnabled(False)
            return r
        if k == "INFO":                            # the pack's own credit line, not a setting
            lab = QLabel(self.value_label(k, cur))
            lab.setObjectName("Muted")
            r = Row(self.label(k), "", lab)
            r.key = k
            return r
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        reset = QPushButton("↺")
        reset.setFixedSize(26, 26)
        reset.setToolTip(f"Back to the pack's default: {self.value_label(k, self.default(k))}")
        reset.setVisible(k in self.vals)
        if kind == "bool":
            ctl = Switch(bool(cur))

            def tog(on, k=k, reset=reset):
                self.set_value(k, bool(on))
                reset.setVisible(k in self.vals)
            ctl.toggled.connect(tog)
        elif k in self.sliders and vals and len(vals) > 2:
            from qtui.view3d_options import _Slider
            idx = vals.index(cur) if cur in vals else (vals.index(d) if d in vals else 0)
            ctl = _Slider(0, len(vals) - 1, 1, fmt=lambda i, k=k, vals=vals: self.value_label(k, vals[int(round(i))]))
            ctl.setFixedWidth(300)
            ctl.setValue(idx)

            def slid(i, k=k, vals=vals, reset=reset):
                self.set_value(k, vals[int(round(i))])
                reset.setVisible(k in self.vals)
            ctl.changed.connect(slid)
        else:
            ctl = QComboBox()
            ctl.setMinimumWidth(180)
            for v in vals or []:
                ctl.addItem(self.value_label(k, v), v)
            if cur not in (vals or []):
                ctl.addItem(self.value_label(k, cur), cur)
            ctl.setCurrentIndex(max(0, ctl.findData(cur)))

            def pick(i, k=k, ctl=ctl, reset=reset):
                self.set_value(k, ctl.itemData(i))
                reset.setVisible(k in self.vals)
            ctl.currentIndexChanged.connect(pick)

        def back(_=False, k=k, ctl=ctl, reset=reset):
            dv = self.default(k)
            self.vals.pop(k, None)
            if kind == "bool":
                ctl.blockSignals(True)
                ctl.setChecked(bool(dv))
                ctl._slide(bool(dv))
                ctl.blockSignals(False)
            elif isinstance(ctl, QComboBox):
                ctl.blockSignals(True)
                ctl.setCurrentIndex(max(0, ctl.findData(dv)))
                ctl.blockSignals(False)
            else:
                ctl.setValue(vals.index(dv) if dv in vals else 0)
            reset.setVisible(False)
            self.changed.emit()
        reset.clicked.connect(back)
        h.addWidget(reset)
        h.addWidget(ctl)
        desc = self.comment(k)
        if len(desc) > 150:                        # long help: its start, all of it in the tooltip
            desc = desc[:147].rsplit(" ", 1)[0] + "…"
        if self.query:
            sc = self.find_screen(k)
            desc = (f"In {self.screen_label(sc)}.  " if sc else "") + desc
        r = Row(self.label(k), desc, box)
        r.key = k
        r.setToolTip(f"{k}\n{self.comment(k)}")
        return r
