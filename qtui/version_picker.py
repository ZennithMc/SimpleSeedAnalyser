"""
qtui/version_picker.py — (22/12) the Minecraft version, chosen in two steps on one small panel: the major
versions (newest first), and under them the releases of the one opened — those that generate the same world
held together in one block. The panel opens on the version in use; typing « 1.7.10 » finds it too.
In motion (Settings › Animations): the mark glides to the major version clicked and its light follows, the panel
takes the height its releases need, they come in one after the other; the one chosen fills before the panel closes.
(14/11: every release at once — too large since the map goes back to 1.0.)

    pk = VersionPicker(rows, current, tips, parent)
        rows     [(major, [(exact, world name)])], oldest first   e.g. ("1.21", [("1.21.2", "Java 1.21.3"), …])
        current  the exact version in use ("1.21.8")
        tips     {world name: "1.21.2 → 1.21.4"}
    pk.picked(exact, world name)
    pk.popup_under(button)

The choice goes through the same function as the former menu, which stays on a right click of the version button.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from . import motion, theme

PAD, HEAD, COLS = 16, 32, 6
CW, CH, GAP, LINE = 56, 28, 4, 34                # a chip, the space between two, a line of chips
FOOT = 32                                        # under the releases
LINES = 3                                        # of releases, at most (1.21: three)


class VersionPicker(QWidget):
    picked = Signal(str, str)
    closed_at = 0.0                              # (class) when a panel last closed: a click on its
                                                 # button that closed it does not open it again

    def __init__(self, rows, current, tips=None, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.current, self.tips = current, tips or {}
        self.rows = list(reversed(rows))
        self.typed, self.hot = "", None
        self.mark = self._mark = self._from = None      # the mark: where it goes, where it is, where it was
        self.tall = self._tall0 = self._tall1 = 0.0     # the panel's height now, before, at the end
        self.t = 1.0                                    # the opening of a major version, 0 → 1
        self.going, self.go_t = None, 0.0               # the release chosen, its filling 0 → 1
        self._an = None
        self.majors, y = [], PAD + HEAD
        for i, (major, _items) in enumerate(self.rows):
            self.majors.append((QRectF(PAD + (i % COLS) * (CW + GAP), y + (i // COLS) * LINE, CW, CH), major))
        y += ((len(self.rows) + COLS - 1) // COLS) * LINE
        self.sep_y = y + 5
        self.low_y = y + 16
        w = COLS * CW + (COLS - 1) * GAP
        # the window keeps its largest height, the panel is drawn as tall as it needs (nothing is resized)
        self.setFixedSize(int(w + 2 * PAD), int(self.low_y + LINES * LINE + FOOT))
        own = next((m for m, items in self.rows if any(ex == current for ex, _n in items)), None)
        self._open(own or self.rows[0][0])

    def _open(self, major):
        """The releases of a major version, in blocks (one world each); a block goes on the next line whole
        when it does not fit, except those longer than a line."""
        self.major, self.chips, self.groups = major, [], []
        col = line = 0
        items = dict(self.rows).get(major, [])
        blocks = []
        for ex, name in items:
            if not blocks or blocks[-1][0] != name:
                blocks.append((name, []))
            blocks[-1][1].append(ex)
        for name, exs in blocks:
            if col and col + len(exs) > COLS:
                col, line = 0, line + 1
            rects = []
            for ex in exs:
                if col == COLS:
                    col, line = 0, line + 1
                r = QRectF(PAD + col * (CW + GAP), self.low_y + line * LINE, CW, CH)
                self.chips.append((r, ex, name))
                if rects and rects[-1].top() == r.top():
                    rects[-1] = rects[-1].united(r)
                else:
                    rects.append(QRectF(r))
                col += 1
            self.groups += [(r, name) for r in rects]
        self.hot = None
        self._tall0, self._tall1 = self.tall, self.low_y + (line + 1) * LINE + FOOT
        self._from = QRectF(self._mark) if self._mark is not None else None
        self.mark = next(r for r, m in self.majors if m == major)
        if self._an is not None:
            try:
                self._an.stop()
            except RuntimeError:
                pass
            self._an = None
        if self._from is None or not self.isVisible() or not motion.enabled():
            self._step(1.0)
        else:
            self._step(0.0)
            self._an = motion.run(self, 260, self._step)

    def _step(self, t):
        """One picture of the opening: t 0 → 1 (already eased)."""
        self.t = t
        self.tall = self._tall0 + (self._tall1 - self._tall0) * t if self._from is not None else self._tall1
        a, b = self._from or self.mark, self.mark
        self._mark = QRectF(a.left() + (b.left() - a.left()) * t, a.top() + (b.top() - a.top()) * t, b.width(), b.height())
        self.update()

    def _in(self, r):
        """How far the chip of rectangle r has come in: one after the other, left to right, line by line."""
        k = (r.left() - PAD) / (CW + GAP) + (r.top() - self.low_y) / LINE * 2
        return max(0.0, min(1.0, self.t * 2.0 - k * 0.11))

    # ── showing ──────────────────────────────────────────────────────────────
    def popup_under(self, button):
        p = button.mapToGlobal(QPoint(0, button.height() + 6))
        scr = button.screen().availableGeometry() if button.screen() else None
        x = p.x() + button.width() - self.width()            # right edges aligned
        if scr is not None:
            x = max(scr.left() + 8, min(x, scr.right() - self.width() - 8))
        self.move(x, p.y())
        fade = motion.enabled() and QGuiApplication.platformName() in ("windows", "xcb", "cocoa")
        if fade:
            self.setWindowOpacity(0.0)
        self.show()
        if fade:
            motion.run(self, 130, self.setWindowOpacity, lambda: self.setWindowOpacity(1.0))

    def closeEvent(self, e):
        if self.going is not None:               # a release is chosen, its colour fills: the end closes it
            e.ignore()
            return
        VersionPicker.closed_at = time.monotonic()
        super().closeEvent(e)

    def keyPressEvent(self, e):
        k, t = e.key(), e.text()
        if k == Qt.Key.Key_Escape:
            self.close()
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            hit = self._typed_hit()
            if hit is not None:
                self._choose(*hit)
        elif k == Qt.Key.Key_Backspace:
            self._type(self.typed[:-1])
        elif t and t in "0123456789.":
            self._type(self.typed + t)
        else:
            super().keyPressEvent(e)

    def _type(self, text):
        """« 1.7.1 »: the major version it is in opens, its first release that starts so lights up."""
        if text and not any(ex.startswith(text) for _m, items in self.rows for ex, _n in items):
            return                               # no such version: the key does nothing
        self.typed = text
        hit = self._typed_hit()
        if hit is not None:
            from .world import major_of
            if major_of(hit[0]) != self.major:
                self._open(major_of(hit[0]))
            self.hot = ("chip", next(i for i, c in enumerate(self.chips) if c[1] == hit[0]))
        self.update()

    def _typed_hit(self):
        if not self.typed:
            return None
        every = [it for _m, items in self.rows for it in items]
        return next((it for it in every if it[0] == self.typed), None) or \
            next((it for m, items in self.rows if m == self.typed for it in items[-1:]), None) or \
            next((it for it in every if it[0].startswith(self.typed)), None)

    def _choose(self, exact, name):
        if self.going is not None:
            return

        def done():
            self.going = None
            self.close()
            self.picked.emit(exact, name)
        i = next((k for k, c in enumerate(self.chips) if c[1] == exact), None)
        if not motion.enabled() or not self.isVisible() or i is None:      # (1.0, 1.1: from the first step)
            done()
            return
        self.going = i

        def step(t):
            self.go_t = t
            self.update()
        motion.run(self, 130, step, done)

    # ── the hand ─────────────────────────────────────────────────────────────
    def _at(self, pos):
        for kind, lst in (("major", self.majors), ("chip", self.chips)):
            for i, it in enumerate(lst):
                if it[0].adjusted(-2, -3, 2, 3).contains(pos):
                    return kind, i
        return None

    def mouseMoveEvent(self, e):
        h = self._at(e.position())
        if h != self.hot:
            self.hot = h
            self.setCursor(Qt.CursorShape.PointingHandCursor if h is not None else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        if self.hot is not None:
            self.hot = None
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        h = self._at(e.position())
        if h is None:
            if e.position().y() > self.tall:     # under the panel: outside, as anywhere else
                self.close()
            return
        if self.going is not None:
            return
        if h[0] == "chip":
            self._choose(*self.chips[h[1]][1:])
            return
        major = self.majors[h[1]][1]
        items = dict(self.rows)[major]
        if len(items) == 1:                      # 1.0, 1.1: nothing more to choose
            self._choose(*items[0])
            return
        self.typed = ""
        if major != self.major:
            self._open(major)
        self.hot = h

    # ── the picture ──────────────────────────────────────────────────────────
    def paintEvent(self, e):
        from .world import major_of
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        L, R, C, VC = (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight, Qt.AlignmentFlag.AlignCenter,
                       Qt.AlignmentFlag.AlignVCenter)
        acc, acc2 = QColor(theme.ACCENT), QColor(theme.ACCENT2 or theme.ACCENT)

        def tint(c, a):
            c = QColor(c)
            c.setAlphaF(max(0.0, min(1.0, a)))
            return c
        # the panel: the workspace's two colours in its depth, and a light under the version opened
        panel = QRectF(0.5, 0.5, self.width() - 1, self.tall - 1)
        g = QLinearGradient(panel.topLeft(), panel.bottomRight())
        g.setColorAt(0, motion.mix(theme.BG1, acc, 0.20))
        g.setColorAt(0.55, motion.mix(theme.BG1, acc, 0.07))
        g.setColorAt(1, motion.mix(theme.BG1, acc2, 0.15))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(panel, 16, 16)
        glow = QRadialGradient(self._mark.center(), 120)
        glow.setColorAt(0, tint(acc, 0.24))
        glow.setColorAt(1, tint(acc, 0.0))
        p.setBrush(glow)
        p.drawRoundedRect(panel, 16, 16)
        edge = QLinearGradient(panel.topLeft(), panel.bottomLeft())
        edge.setColorAt(0, tint(acc, 0.55))
        edge.setColorAt(1, tint(acc2, 0.16))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(edge, 1))
        p.drawRoundedRect(panel, 16, 16)
        f = QFont(theme._pick(theme.DISPLAY_FAMILIES))
        f.setPointSizeF(11.5)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        head = QRectF(PAD, PAD - 5, self.width() - 2 * PAD, HEAD - 6)
        p.drawText(head, L | VC, "Minecraft version")
        if self.typed:
            p.setFont(theme.num_font(10.0, QFont.Weight.Bold))
            p.setPen(acc)
            p.drawText(head, R | VC, self.typed + "▏")
        else:
            p.setFont(theme.ui_font(8.0))
            p.setPen(QColor(theme.TEXT3))
            p.drawText(head, R | VC, "or type it: 1.7.10")

        def full(r):
            g = QLinearGradient(r.topLeft(), r.bottomRight())
            g.setColorAt(0, acc)
            g.setColorAt(1, acc2)
            p.setBrush(g)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, 8, 8)
            p.setPen(QColor(theme.ON_ACCENT))

        own = major_of(self.current or "0")
        p.setFont(theme.num_font(9.6, QFont.Weight.Bold))
        for i, (r, major) in enumerate(self.majors):
            hot = self.hot == ("major", i)
            p.setBrush(tint(theme.TEXT, 0.14 if hot and major != self.major else 0.055))
            p.setPen(QPen(tint(theme.TEXT, 0.20 if hot else 0.07), 1))
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        p.setBrush(tint(acc, 0.30))              # the mark, gliding
        p.setPen(QPen(tint(acc, 0.95), 1.2))
        p.drawRoundedRect(self._mark.adjusted(0.6, 0.6, -0.6, -0.6), 9, 9)
        for i, (r, major) in enumerate(self.majors):
            hot = self.hot == ("major", i)
            if major == own:                     # where the version in use is
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(acc)
                p.drawEllipse(QPointF(r.right() - 7, r.top() + 7), 2.2, 2.2)
            p.setPen(QColor(theme.TEXT if hot or major == self.major else theme.TEXT2))
            p.drawText(r, C, major)
        p.setPen(QPen(tint(theme.TEXT, 0.10), 1))
        p.drawLine(QPointF(PAD, self.sep_y), QPointF(self.width() - PAD, self.sep_y))
        p.save()
        p.setClipRect(QRectF(0, self.sep_y + 1, self.width(), max(0.0, self.tall - FOOT - self.sep_y + 2)))
        hot_name = self.chips[self.hot[1]][2] if self.hot is not None and self.hot[0] == "chip" else None
        for r, name in self.groups:              # the releases of one world, together
            k = self._in(r)
            p.setBrush(tint(theme.TEXT, (0.10 if name == hot_name else 0.055) * k))
            p.setPen(QPen(tint(theme.TEXT, (0.20 if name == hot_name else 0.07) * k), 1))
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        p.setFont(theme.num_font(9.0, QFont.Weight.DemiBold))
        for i, (r, exact, _name) in enumerate(self.chips):
            hot = self.hot == ("chip", i)
            k = self._in(r)
            if k <= 0.0:
                continue
            p.setOpacity(k)
            r = r.translated(0, (1.0 - k) * 9)
            if i == self.going:                  # chosen: the colour fills it from its centre
                d = (1.0 - self.go_t) * CW * 0.32
                full(r.adjusted(1.5 + d, 1.5 + d * 0.4, -1.5 - d, -1.5 - d * 0.4))
            elif exact == self.current and self.going is None:
                full(r.adjusted(1.5, 1.5, -1.5, -1.5))
            elif hot:
                p.setBrush(tint(theme.TEXT, 0.16))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), 8, 8)
                p.setPen(QColor(theme.TEXT))
            else:
                p.setPen(QColor(theme.TEXT2))
            p.drawText(r, C, exact)
        p.restore()
        foot = QRectF(PAD, self.tall - FOOT + 2, self.width() - 2 * PAD, 18)
        p.setFont(theme.ui_font(8.0))
        p.setPen(QColor(theme.TEXT3))
        if hot_name is not None and self.tips.get(hot_name):
            one = "→" not in self.tips[hot_name]
            txt = self.tips[hot_name] + ("" if one else " — the same world")
        else:
            txt = "One block = the same world."
        p.drawText(foot, L | VC, txt)
        p.drawText(foot, R | VC, f"in use: {self.current}")
