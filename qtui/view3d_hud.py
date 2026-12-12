"""qtui/view3d_hud.py — (27/11) the 3D view's overlays: the status card (frame rate, speed, generation), the
position card (seed, version, coordinates, facing, biome, the climate noises), the hints chip, the copy panel
(Enter: /tp and the rest to copy) and a short toast.

Everything is drawn over the OpenGL view as child widgets; none of them takes the mouse except the copy panel.
(12/12) The view is a window of its own (view3d_gl.View3DGL, a QOpenGLWindow): no widget can be drawn over it. The cards
are children of a HudHost, never on screen, drawn into images when they change and drawn by the view over its frame;
the copy panel is a frameless window over the view (CopyPanel.as_window).
"""
import math

from PySide6.QtCore import Qt, QTimer, QRectF, Signal, QPropertyAnimation, QEasingCurve, QEvent, QPoint
from PySide6.QtGui import QColor, QPainter, QPen, QGuiApplication
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout,
                               QWidget)

MONO = "Cascadia Mono, Consolas, 'DejaVu Sans Mono', monospace"
CARD_QSS = """
QFrame#V3Card { background: rgba(11, 15, 23, 178); border: 1px solid rgba(255, 255, 255, 30);
                border-radius: 11px; }
QLabel { background: transparent; color: #e9eef6; }
QLabel#V3Muted { color: rgba(220, 228, 240, 140); font-size: 9pt; }
QLabel#V3Key { color: rgba(220, 228, 240, 150); font-size: 9pt; }
QLabel#V3Val { font-family: %s; font-size: 10pt; color: #f3f6fb; }
QLabel#V3Big { font-family: %s; font-size: 15pt; font-weight: 600; color: #ffffff; }
QLabel#V3Unit { color: rgba(220, 228, 240, 150); font-size: 9pt; }
QLabel#V3Title { font-family: %s; font-size: 11pt; font-weight: 600; color: #ffffff; }
QLabel#V3Pill { background: rgba(122, 162, 255, 50); color: #cfe0ff; border-radius: 8px; padding: 1px 8px;
                font-size: 9pt; font-weight: 600; }
QLabel#V3Sec { color: rgba(170, 196, 255, 200); font-size: 8pt; font-weight: 700; letter-spacing: 1px; }
""" % (MONO, MONO, MONO)


def _transparent(w):
    w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    for c in w.findChildren(QWidget):
        c.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


def _lab(text="", name=None):
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    return lab


def mc_angles(yaw, pitch):
    """The view's yaw / pitch (deg; forward = (cos yaw, sin pitch, sin yaw)) → the game's (yaw 0 = south, +Z;
    pitch > 0 = down)."""
    y = (yaw - 90.0 + 180.0) % 360.0 - 180.0
    return y, -pitch


def facing(mc_yaw):
    a = (mc_yaw + 360.0) % 360.0
    if a >= 315 or a < 45:
        return "South", "+Z"
    if a < 135:
        return "West", "−X"
    if a < 225:
        return "North", "−Z"
    return "East", "+X"


EYE = 1.62                              # the player's eyes above the feet: the /tp takes the feet


def feet(cam):
    return float(cam[0]), float(cam[1]) - EYE, float(cam[2])


# ── (12/12) the cards' parent, off screen: their images for the view ─────────────────────────────────────────────
class HudHost(QWidget):
    """The overlays' parent (the size of the view; never on screen). Each card added with track() is drawn into an
    image when it changed (a paint of it or of one of its children); layers() gives the visible ones to draw."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._cards = []
        self._owner = {}          # widget → its card
        self._ver = {}            # card → version (bumped when it changed)
        self._img = {}            # card → (version, QImage)
        self._busy = False
        self.show()

    def track(self, card):
        self._cards.append(card)
        self._ver[card] = 1
        for w in [card] + card.findChildren(QWidget):
            self._owner[w] = card
            w.installEventFilter(self)

    def eventFilter(self, o, e):
        if not self._busy and e.type() == QEvent.Type.Paint:
            c = self._owner.get(o)
            if c is not None:
                self._ver[c] += 1
        return False

    def layers(self):
        """[(key, x, y, QImage, version, alpha)] of the visible cards, x / y in the view's logical pixels, the
        images at their device pixel ratio (the view scales them)."""
        out = []
        for c in self._cards:
            if not c.isVisible() or c.width() <= 0 or c.height() <= 0:
                continue
            v = self._ver[c]
            got = self._img.get(c)
            if got is None or got[0] != v:
                self._busy = True
                try:
                    img = c.grab().toImage()
                finally:
                    self._busy = False
                got = self._img[c] = (v, img)
            out.append((id(c), c.x(), c.y(), got[1], v, 1.0))
        return out


# ── a small bar for a value in [-1, 1] ──────────────────────────────────────
class _Bar(QWidget):
    def __init__(self, color):
        super().__init__()
        self.v = 0.0
        self.c = QColor(color)
        self.setFixedSize(54, 6)

    def set(self, v):
        v = max(-1.0, min(1.0, float(v)))
        if abs(v - self.v) > 1e-4:
            self.v = v
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(r, 3, 3)
        mid = r.center().x()
        x = mid + self.v * r.width() / 2
        a, b = min(mid, x), max(mid, x)
        p.setBrush(self.c)
        p.drawRoundedRect(QRectF(a, r.top(), max(1.5, b - a), r.height()), 3, 3)
        p.setPen(QPen(QColor(255, 255, 255, 90), 1))
        p.drawLine(int(mid), 0, int(mid), self.height())


class _Progress(QWidget):
    def __init__(self):
        super().__init__()
        self.f = 0.0
        self.setFixedHeight(4)

    def set(self, f):
        self.f = max(0.0, min(1.0, f))
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 30))
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 2, 2)
        p.setBrush(QColor(110, 200, 150))
        p.drawRoundedRect(QRectF(0, 0, max(4.0, self.width() * self.f), self.height()), 2, 2)


# ── the status card (top left) ──────────────────────────────────────────────
class StatusCard(QFrame):
    """Frame rate, flying speed, the generation; or a message (loading, errors) through setText."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("V3Card")
        self.setStyleSheet(CARD_QSS)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 14, 9)
        v.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.dot = _lab("●")
        self.fps = _lab("—", "V3Big")
        top.addWidget(self.dot)
        top.addWidget(self.fps)
        top.addWidget(_lab("fps", "V3Unit"))
        top.addSpacing(14)
        self.speed = _lab("—", "V3Big")
        top.addWidget(self.speed)
        top.addWidget(_lab("blocks/s", "V3Unit"))
        top.addStretch(1)
        v.addLayout(top)
        self.gen = _lab("", "V3Muted")
        self.bar = _Progress()
        self.extra = _lab("", "V3Muted")
        self.msg = _lab("", "V3Val")
        self.msg.setWordWrap(True)
        self.msg.setMaximumWidth(520)
        self.details = _lab("", "V3Muted")         # (11/12) F3: where the frame's time goes
        self.details.setStyleSheet(f"font-family: {MONO}; font-size: 8.5pt;")
        for w in (self.gen, self.bar, self.extra, self.msg, self.details):
            v.addWidget(w)
            w.hide()
        self._top = top
        _transparent(self)

    def setText(self, text):
        """A message instead of the figures (loading, errors); "" → the figures."""
        self.msg.setText(text)
        self.msg.setVisible(bool(text))
        self.adjustSize()

    def set_details(self, text):
        """(11/12) the frame's details under the figures ("" → hidden)."""
        self.details.setText(text)
        self.details.setVisible(bool(text))
        self.adjustSize()

    def set_state(self, fps, speed, busy, frac, done, left, extra=""):
        self.msg.hide()
        col = "#5fd08a" if fps >= 55 else "#f2c14e" if fps >= 30 else "#ef6b6b"
        self.dot.setStyleSheet(f"color: {col}; font-size: 11pt;")
        self.fps.setText(f"{fps:.0f}")
        self.speed.setText(f"{speed:.0f}" if speed >= 100 else f"{speed:.3g}")     # (12/12) not "2e+03"
        self.gen.setVisible(busy)
        self.bar.setVisible(busy)
        if busy:
            self.gen.setText(f"Generating · {done} done · {left} to go" if left else "Starting the generators…")
            self.bar.set(frac)
        self.extra.setText(extra)
        self.extra.setVisible(bool(extra))
        self.adjustSize()


# ── the position card (top right) ───────────────────────────────────────────
NOISES = (("Temperature", "#ff9b6b"), ("Humidity", "#6bc4ff"), ("Continentalness", "#c59bff"),
          ("Erosion", "#f2c14e"), ("Depth", "#7fd6b0"), ("Weirdness", "#ff7fb8"), ("Peaks & valleys", "#9fb2ff"))


class InfoCard(QFrame):
    """Seed, version, coordinates (the feet, as F3), block / chunk, facing, biome; the climate noises below."""

    def __init__(self, parent, seed, version, large):
        super().__init__(parent)
        self.setObjectName("V3Card")
        self.setStyleSheet(CARD_QSS)
        v = QVBoxLayout(self)
        v.setContentsMargins(13, 9, 13, 10)
        v.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.seed = _lab(str(seed), "V3Title")
        head.addWidget(self.seed)
        head.addStretch(1)
        pill = _lab(f"Java {version}" + (" · Large biomes" if large else ""), "V3Pill")
        head.addWidget(pill)
        v.addLayout(head)
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(2)
        self.rows = {}
        for i, k in enumerate(("XYZ", "Block", "Chunk", "Facing", "Biome")):
            g.addWidget(_lab(k, "V3Key"), i, 0)
            val = _lab("", "V3Val")
            g.addWidget(val, i, 1)
            self.rows[k] = val
        v.addLayout(g)
        self.nbox = QWidget()
        nv = QVBoxLayout(self.nbox)
        nv.setContentsMargins(0, 4, 0, 0)
        nv.setSpacing(3)
        nv.addWidget(_lab("NOISES", "V3Sec"))
        ng = QGridLayout()
        ng.setHorizontalSpacing(10)
        ng.setVerticalSpacing(1)
        self.nvals, self.nbars = [], []
        for i, (name, col) in enumerate(NOISES):
            ng.addWidget(_lab(name, "V3Key"), i, 0)
            b = _Bar(col)
            ng.addWidget(b, i, 1)
            val = _lab("", "V3Val")
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val.setMinimumWidth(64)
            ng.addWidget(val, i, 2)
            self.nvals.append(val)
            self.nbars.append(b)
        nv.addLayout(ng)
        v.addWidget(self.nbox)
        _transparent(self)

    def set_position(self, cam, yaw, pitch, biome):
        x, y, z = feet(cam)
        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
        my, mp = mc_angles(yaw, pitch)
        f, ax = facing(my)
        self.rows["XYZ"].setText(f"{x:.3f} / {y:.3f} / {z:.3f}")
        self.rows["Block"].setText(f"{bx} {by} {bz}")
        self.rows["Chunk"].setText(f"{bx >> 4} {by >> 4} {bz >> 4}   in  {bx & 15} {by & 15} {bz & 15}")
        self.rows["Facing"].setText(f"{f} ({ax})   {my:.1f} / {mp:.1f}")
        self.rows["Biome"].setText(biome or "—")
        self.layout().activate()

    def set_noises(self, np6):
        """[T, H, C, E, D, W] × 10000 (cubiomes) → the values and bars; + peaks & valleys from W."""
        if np6 is None:
            for v in self.nvals:
                v.setText("—")
            return
        t, h, c, e, d, w = (x / 10000.0 for x in np6)
        pv = -(abs(abs(w) - 0.6666667) - 0.33333334) * 3.0
        for i, val in enumerate((t, h, c, e, d, w, pv)):
            self.nvals[i].setText(f"{val:+.4f}")
            self.nbars[i].set(val)

    def show_noises(self, on):
        self.nbox.setVisible(bool(on))
        self.adjustSize()


# ── hints (bottom centre, fading) ───────────────────────────────────────────
class HintChip(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("V3Card")
        self.setStyleSheet(CARD_QSS)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 6, 14, 6)
        self.lab = _lab("", "V3Muted")
        self.lab.setTextFormat(Qt.TextFormat.RichText)
        h.addWidget(self.lab)
        _transparent(self)
        self.eff = QGraphicsOpacityEffect(self)
        self.eff.setOpacity(0.0)
        self.setGraphicsEffect(self.eff)
        self.anim = QPropertyAnimation(self.eff, b"opacity", self)
        self.anim.setDuration(380)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.finished.connect(lambda: self.eff.opacity() < 0.01 and self.hide())
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self._fade(0.0))
        self.hide()

    def show_hint(self, parts, ms=4500):
        """parts: [(key, what)]."""
        k = "<span style='color:#ffffff; font-weight:600'>{}</span>"
        self.lab.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(f"{k.format(a)}&nbsp;{b}" for a, b in parts))
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()
        self._fade(1.0)
        if ms:
            self.timer.start(ms)
        else:
            self.timer.stop()

    def hide_hint(self):
        self.timer.stop()
        self._fade(0.0)

    def _fade(self, to):
        self.anim.stop()
        self.anim.setStartValue(self.eff.opacity())
        self.anim.setEndValue(to)
        self.anim.start()

    def place(self):
        p = self.parentWidget()
        if p is not None:
            self.move((p.width() - self.width()) // 2, p.height() - self.height() - 22)


class Toast(HintChip):
    def show_text(self, text, ms=1800):
        self.lab.setText(f"<span style='color:#ffffff'>{text}</span>")
        self.adjustSize()
        p = self.parentWidget()
        if p is not None:
            self.move((p.width() - self.width()) // 2, p.height() - self.height() - 64)
        self.show()
        self.raise_()
        self._fade(1.0)
        self.timer.start(ms)


# ── the copy panel (Enter) ──────────────────────────────────────────────────
class CopyPanel(QFrame):
    """What to copy where the camera is: the exact /tp first. Enter or 1 copies it; 2 – 6 the others; clicks
    too; Esc closes."""
    copied = Signal(str, str)           # (label, text)
    closed = Signal()
    goto = Signal(object)               # (27/11) (x, y or None, z, yaw or None, pitch or None), the game's

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("V3Card")
        self.setStyleSheet(CARD_QSS + """
            QFrame#V3Item { background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 18);
                            border-radius: 8px; }
            QFrame#V3Item[sel="true"] { background: rgba(122, 162, 255, 46); border-color: rgba(150, 185, 255, 140); }
            QLabel#V3Num { background: rgba(255, 255, 255, 30); border-radius: 6px; color: #ffffff;
                           font-weight: 700; font-size: 9pt; min-width: 18px; max-width: 18px; qproperty-alignment: AlignCenter; }
            QLabel#V3Code { font-family: %s; font-size: 10pt; color: #f3f6fb; }
        """ % MONO)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 13, 16, 13)
        v.setSpacing(7)
        t = QHBoxLayout()
        t.addWidget(_lab("Copy", "V3Title"))
        t.addStretch(1)
        t.addWidget(_lab("Enter or 1 – 6 · click · G: go to · Esc to close", "V3Muted"))
        v.addLayout(t)
        self.box = QVBoxLayout()
        self.box.setSpacing(5)
        v.addLayout(self.box)
        # (27/11) the other way: go to a place (a /tp, F3's XYZ, "x y z", "x z")
        from PySide6.QtWidgets import QLineEdit
        g = QHBoxLayout()
        g.setSpacing(8)
        g.addWidget(_lab("Go to", "V3Key"))
        self.field = QLineEdit()
        self.field.setPlaceholderText("paste a /tp, F3's XYZ, or x y z  (G or Ctrl+V)")
        self.field.setStyleSheet("QLineEdit { background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,30);"
                                 " border-radius: 7px; padding: 4px 8px; color: #f3f6fb; font-family: %s; }"
                                 "QLineEdit:focus { border-color: rgba(150,185,255,170); }" % MONO)
        self.field.returnPressed.connect(self._go)
        g.addWidget(self.field, 1)
        v.addLayout(g)
        self.items, self.frames, self.sel = [], [], 0
        self.hide()

    def as_window(self, anchor):
        """(12/12) a frameless window of its own, centred over anchor (the 3D view's container): no widget can be
        drawn over the view's own window. Enter: enter(), as the view's shortcut did (the field's too)."""
        self._anchor = anchor
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.field.installEventFilter(self)
        self.hide()

    def eventFilter(self, o, e):
        if o is self.field and e.type() == QEvent.Type.KeyPress and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.enter()
            return True
        return False

    @staticmethod
    def parse_place(text):
        """A /tp (relative ~ left out), F3's "XYZ: x / y / z", "x y z" or "x z" → (x, y | None, z, yaw | None,
        pitch | None) or None. Whole x / z are block coordinates: the block's centre, like /tp."""
        import re
        t = re.sub(r"@\w+(\[[^\]]*\])?", " ", text)
        t = re.sub(r"minecraft:\w+", " ", t)
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", t)]
        if len(nums) < 2:
            return None
        whole = re.findall(r"-?\d+(?:\.\d+)?", t)

        def centre(i):
            return nums[i] + 0.5 if "." not in whole[i] else nums[i]
        if len(nums) == 2:
            return centre(0), None, centre(1), None, None
        yaw = nums[3] if len(nums) >= 5 else None
        pitch = nums[4] if len(nums) >= 5 else None
        return centre(0), nums[1], centre(2), yaw, pitch

    def _go(self):
        r = self.parse_place(self.field.text())
        if r is None:
            self.field.selectAll()
            return
        self.goto.emit(r)
        self.close_panel()

    def enter(self):
        """Enter (the window's shortcut): go when a place is typed, else copy the selected line."""
        if self.field.hasFocus() and self.field.text().strip():
            self._go()
        else:
            self.copy(self.sel)

    def open(self, items):
        """items: [(label, text)]."""
        while self.box.count():
            w = self.box.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.items, self.frames = list(items), []
        for i, (label, text) in enumerate(self.items):
            f = QFrame()
            f.setObjectName("V3Item")
            f.setCursor(Qt.CursorShape.PointingHandCursor)
            h = QHBoxLayout(f)
            h.setContentsMargins(9, 6, 12, 6)
            h.setSpacing(10)
            h.addWidget(_lab(str(i + 1), "V3Num"))
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(_lab(label, "V3Muted"))
            code = _lab(text, "V3Code")
            col.addWidget(code)
            h.addLayout(col, 1)
            for c in f.findChildren(QWidget):
                c.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            f.mousePressEvent = lambda e, i=i: self.copy(i)
            f.enterEvent = lambda e, i=i: self._hover(i)
            self.box.addWidget(f)
            self.frames.append(f)
        self._select(0)
        from PySide6.QtGui import QCursor
        self._cur0 = QCursor.pos()              # the panel opens under a still cursor: no hover until it moves
        self.adjustSize()
        p = getattr(self, "_anchor", None) or self.parentWidget()
        self.setMaximumWidth(max(420, p.width() - 80) if p else 900)
        self.adjustSize()
        if p is not None:
            pos = QPoint((p.width() - self.width()) // 2, max(20, (p.height() - self.height()) // 2))
            self.move(p.mapToGlobal(pos) if self.isWindow() else pos)
        self.field.clear()
        self.show()
        self.raise_()
        if self.isWindow():
            self.activateWindow()
        self.setFocus()

    def _hover(self, i):
        from PySide6.QtGui import QCursor
        if QCursor.pos() != getattr(self, "_cur0", None):
            self._select(i)

    def _select(self, i):
        self.sel = i
        for k, f in enumerate(self.frames):
            f.setProperty("sel", "true" if k == i else "false")
            f.style().unpolish(f)
            f.style().polish(f)

    def copy(self, i):
        if 0 <= i < len(self.items):
            label, text = self.items[i]
            QGuiApplication.clipboard().setText(text)
            self.copied.emit(label, text)
        self.close_panel()

    def close_panel(self):
        if self.isVisible():
            self.hide()
            self.closed.emit()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.enter()
        elif k == Qt.Key.Key_Escape:
            self.close_panel()
        elif k in (Qt.Key.Key_Down, Qt.Key.Key_Tab):
            self._select((self.sel + 1) % max(1, len(self.items)))
        elif k == Qt.Key.Key_Up:
            self._select((self.sel - 1) % max(1, len(self.items)))
        elif Qt.Key.Key_1 <= k <= Qt.Key.Key_9:
            self.copy(int(k) - int(Qt.Key.Key_1))
        elif k == Qt.Key.Key_G or k == Qt.Key.Key_Slash:
            self.field.setFocus()
            if k == Qt.Key.Key_Slash:
                self.field.setText("/")
        elif k == Qt.Key.Key_V and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.field.setText(QGuiApplication.clipboard().text().strip())
            self.field.setFocus()
            self._go()
        else:
            super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        QTimer.singleShot(0, self._maybe_close)

    def _maybe_close(self):
        from PySide6.QtWidgets import QApplication
        f = QApplication.focusWidget()
        if f is self or (f is not None and self.isAncestorOf(f)):
            return
        self.close_panel()


def copy_items(seed, version, cam, yaw, pitch):
    """[(label, text)] for the copy panel, the exact /tp first."""
    x, y, z = feet(cam)
    my, mp = mc_angles(yaw, pitch)
    bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
    tp = f"/tp @s {x:.2f} {y:.2f} {z:.2f} {my:.1f} {mp:.1f}"
    return [("Teleport here, looking the same way", tp),
            ("Teleport to this block", f"/tp @s {bx} {by} {bz}"),
            ("From any dimension", f"/execute in minecraft:overworld run tp @s {x:.2f} {y:.2f} {z:.2f} {my:.1f} {mp:.1f}"),
            ("Coordinates", f"{bx} {by} {bz}"),
            ("Seed", str(seed)),
            ("Seed, version and place", f"Seed {seed} · Java {version} · {bx} {by} {bz}")]
