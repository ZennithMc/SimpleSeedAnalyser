"""menu_banner.py — (06/12) a menu's lead entry drawn as a coloured banner (the map's right-click: "View in 3D").

    add_banner(menu, icon, title, subtitle, on_click, ws="map", on_hover=None) → the QWidgetAction

The banner is the first thing of the menu: the workspace's two colours in a gradient, the icon in a light tile, a
title and a line under it, a chevron. Hover: brighter, a soft light under the cursor, the chevron moves; a shine
crosses it once when the menu opens (animations off: none). Click or Enter / Space: on_click() and the menu closes.
"""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget, QWidgetAction

from . import icons, motion, theme


class MenuBanner(QWidget):
    def __init__(self, menu, icon, title, subtitle, on_click, ws="map", on_hover=None):
        super().__init__(menu)
        self._on_hover = on_hover    # (06/12) called once, the first time the mouse comes on it (or it has focus)
        self._menu, self._icon, self._title, self._sub, self._click, self._ws = menu, icon, title, subtitle, on_click, ws
        self._hover = 0.0            # 0 → 1, animated
        self._shine = -1.0           # the opening shine, 0 → 1 (−1: none)
        self._mouse = None
        self._down = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip("")
        if motion.enabled():
            QTimer.singleShot(90, self._start_shine)

    def sizeHint(self):
        return QSize(350, 58)

    def minimumSizeHint(self):
        return QSize(260, 58)

    # ── animation ───────────────────────────────────────────────────────────
    def _start_shine(self):
        def step(t):
            self._shine = t
            self.update()

        def done():
            self._shine = -1.0
            self.update()
        self._shine_anim = motion.run(self, 900, step, done)

    def _set_hover(self, on):
        target = 1.0 if on else 0.0
        if not motion.enabled():
            self._hover = target
            self.update()
            return
        a0 = self._hover

        def step(t):
            self._hover = a0 + (target - a0) * t
            self.update()
        self._hover_anim = motion.run(self, 160, step)

    # ── events ─────────────────────────────────────────────────────────────
    def _hovered(self):
        cb, self._on_hover = self._on_hover, None
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def enterEvent(self, e):
        self._set_hover(True)
        self._hovered()
        super().enterEvent(e)

    def focusInEvent(self, e):
        self._hovered()
        super().focusInEvent(e)

    def leaveEvent(self, e):
        self._mouse = None
        self._down = False
        self._set_hover(False)
        super().leaveEvent(e)

    def mouseMoveEvent(self, e):
        self._mouse = e.position()
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._down = True
            self.update()
        e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._down and self.rect().contains(e.position().toPoint()):
            self._activate()
        self._down = False
        self.update()
        e.accept()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._activate()
            return
        super().keyPressEvent(e)

    def _activate(self):
        cb = self._click
        self._click = None
        if cb is not None:
            cb()
        try:
            self._menu.close()
        except RuntimeError:
            pass

    # ── painting ───────────────────────────────────────────────────────────
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        path = QPainterPath()
        path.addRoundedRect(r, 9, 9)
        c1, c2 = theme.ws_pair(self._ws)
        h = self._hover
        k = 1.0 + 0.12 * h - (0.08 if self._down else 0.0)
        a, b = QColor(theme._shade(c1, k)), QColor(theme._shade(c2, k))
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0.0, a)
        g.setColorAt(1.0, b)
        p.fillPath(path, g)
        p.save()
        p.setClipPath(path)
        # a light from the top (glass), and under the cursor when hovered
        top = QLinearGradient(r.topLeft(), r.bottomLeft())
        top.setColorAt(0.0, QColor(255, 255, 255, 46))
        top.setColorAt(0.55, QColor(255, 255, 255, 0))
        p.fillRect(r, top)
        if self._mouse is not None and h > 0.01:
            rg = QRadialGradient(self._mouse, 90)
            rg.setColorAt(0.0, QColor(255, 255, 255, int(55 * h)))
            rg.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(r, rg)
        # a few faint isometric blocks on the right, like terrain (they rise a little when hovered)
        on0 = QColor(theme.on_accent(c1))
        u = 6.0
        bx0, by0 = r.right() - 74, r.bottom() + 3 - 3 * h
        for (i, j, k) in ((0, 0, 0), (1, 0, 0), (1, 0, 1), (2, 0, 0), (2, 0, 1), (2, 0, 2), (3, 0, 0), (3, 0, 1),
                          (4, 0, 0), (5, 0, 0)):
            cx0 = bx0 + i * u * 1.75
            cy0 = by0 - k * u * 1.0 - (i % 2) * u * 0.5
            top = [QPointF(cx0, cy0 - u), QPointF(cx0 + u * 0.87, cy0 - u * 1.5), QPointF(cx0 + u * 1.74, cy0 - u),
                   QPointF(cx0 + u * 0.87, cy0 - u * 0.5)]
            left = [QPointF(cx0, cy0 - u), QPointF(cx0 + u * 0.87, cy0 - u * 0.5), QPointF(cx0 + u * 0.87, cy0 + u * 0.5),
                    QPointF(cx0, cy0)]
            right = [QPointF(cx0 + u * 0.87, cy0 - u * 0.5), QPointF(cx0 + u * 1.74, cy0 - u),
                     QPointF(cx0 + u * 1.74, cy0), QPointF(cx0 + u * 0.87, cy0 + u * 0.5)]
            for poly, al in ((top, 46), (left, 26), (right, 16)):
                col = QColor(on0)
                col.setAlpha(int(al * (0.8 + 0.4 * h)))
                pp = QPainterPath()
                pp.moveTo(poly[0])
                for q in poly[1:]:
                    pp.lineTo(q)
                pp.closeSubpath()
                p.fillPath(pp, col)
        if self._shine >= 0.0:                       # the opening shine: a slanted band crossing once
            x = r.left() - 80 + (r.width() + 160) * self._shine
            sg = QLinearGradient(QPointF(x - 50, r.top()), QPointF(x + 50, r.bottom()))
            al = int(70 * (1.0 - abs(2 * self._shine - 1) ** 3))
            sg.setColorAt(0.0, QColor(255, 255, 255, 0))
            sg.setColorAt(0.5, QColor(255, 255, 255, al))
            sg.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(r, sg)
        p.restore()
        on = QColor(theme.on_accent(c1))
        edge = QColor(on)
        edge.setAlpha(int(40 + 60 * h))
        p.setPen(QPen(edge, 1.0))
        p.drawPath(path)
        # icon tile
        tile = QRectF(r.left() + 9, r.center().y() - 19, 38, 38)
        tc = QColor(on)
        tc.setAlpha(int(34 + 16 * h))
        tp = QPainterPath()
        tp.addRoundedRect(tile, 8, 8)
        p.fillPath(tp, tc)
        pm = icons.pixmap(self._icon, 26, on.name())
        p.drawPixmap(QRectF(tile.center().x() - 13, tile.center().y() - 13, 26, 26), pm, QRectF(pm.rect()))
        # texts
        tx = tile.right() + 11
        p.setPen(on)
        f = theme.ui_font(10.5)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.drawText(QRectF(tx, r.top() + 8, r.right() - tx - 80, 22), Qt.AlignmentFlag.AlignLeft
                   | Qt.AlignmentFlag.AlignVCenter, self._title)
        sub = QColor(on)
        sub.setAlpha(190)
        p.setPen(sub)
        p.setFont(theme.ui_font(8.5))
        fm = p.fontMetrics()
        w = r.right() - tx - 80
        p.drawText(QRectF(tx, r.top() + 29, w, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(self._sub, Qt.TextElideMode.ElideRight, int(w)))
        # chevron (moves a little when hovered)
        cx, cy = r.right() - 17 + 3 * h, r.center().y()
        cp = QPen(on, 2.0)
        cp.setCapStyle(Qt.PenCapStyle.RoundCap)
        cp.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(cp)
        p.drawPolyline([QPointF(cx - 3.5, cy - 6), QPointF(cx + 2.5, cy), QPointF(cx - 3.5, cy + 6)])
        if self.hasFocus():
            fp = QColor(on)
            fp.setAlpha(150)
            p.setPen(QPen(fp, 1.4, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(2, 2, -2, -2), 7, 7)
        p.end()


def add_banner(menu, icon, title, subtitle, on_click, ws="map", on_hover=None):
    """The banner as the menu's next entry (put it first). Returns the QWidgetAction."""
    act = QWidgetAction(menu)
    w = MenuBanner(menu, icon, title, subtitle, on_click, ws, on_hover)
    act.setDefaultWidget(w)
    menu.addAction(act)
    return act
