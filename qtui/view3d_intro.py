"""qtui/view3d_intro.py — (09/12) the 3D view's first-time note: shown once ever, the first time "View in 3D" is
clicked (QSettings view3d/intro_seen), before the view opens.

    confirm_first(parent) → True: open the view (already seen, or "Open the 3D view"); False: "Not now"

A painted header (an island of blocks under the map workspace's colours, the sun, the title and an EXPERIMENTAL
pill), four short points with their stickers (news_icons), the controls in one line, two buttons.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import motion, theme

KEY = "view3d/intro_seen"

POINTS = (
    ("spark", "#f5c242", "Experimental",
     "New and still growing: you may meet a few rough edges."),
    ("grass_block", "#5fae55", "Nearly block for block",
     "Generated as Minecraft does it: 99.4 – 100 % of the blocks match real servers. A few can differ "
     "(dense forests depend on the order the game loads its chunks)."),
    ("bolt", "#f5b82e", "Heavy on your PC",
     "It uses most of your CPU, plenty of RAM and the GPU. Esc → Settings to lower the quality."),
    ("palette", "#c98a4a", "Your Minecraft's textures",
     "Read from your installed Minecraft Java, never changed. Imported shader packs are experimental."),
)


# (09/12) the checks against real servers (tools/view3d/NOTES_decoration.md: same seed, whole columns from the
# bedrock up, structures included, the server's chunk order logged): version, share of identical blocks, what differs
ACCURACY = (
    ("1.18.2", "99.84 %", "glow lichen (its order depends on the server's whole history), bamboo jungle next to "
                          "mangroves, a gravel blob in water"),
    ("1.19.2", "99.97 %", ""),
    ("1.19.4", "99.84 %", "bamboo jungle next to mangroves, a gravel blob in water"),
    ("1.20.6", "100.00 %", ""), ("1.21.1", "100.00 %", ""), ("1.21.4", "100.00 %", ""),
    ("1.21.5", "100.00 %", ""), ("1.21.11", "100.00 %", ""), ("26.1", "100.00 %", ""),
    ("26.2", "99.99 %", "clay and moss patches in lush caves under the oceans"),
    ("26.3", "99.96 %", "44 of 52 biomes at 100 %: a pale moss patch (pale garden 99.42 %), one cave (jagged peaks "
                        "99.85 %), brown mushrooms under canopies (they need light)"),
)


def accuracy_html():
    """the table for a tooltip"""
    import html
    rows = "".join(
        f"<tr><td style='padding-right:10px'><b>{v}</b></td><td style='padding-right:10px'>{pc}</td>"
        f"<td>{html.escape(n)}</td></tr>" for v, pc, n in ACCURACY)
    return ("<b>Compared with real Minecraft servers</b><br>"
            "Same seed, every block from the bedrock up, structures included, the server's own chunk order.<br>"
            f"<table cellspacing='0' cellpadding='2' style='margin-top:4px'>{rows}</table>"
            "<div style='margin-top:4px'>In the 3D view itself about 99.4 %: the game decorates chunks in the order "
            "it loads them, so dense forests, sculk and ore blobs follow your own path.<br>"
            "Not checked on a server: 1.21.3 (SSA's 1.21.9 is drawn as 1.21.11).</div>")


def _settings():
    return QSettings("SSA", "SimpleSeedAnalyser")


def seen() -> bool:
    try:
        v = _settings().value(KEY, False)
        return v in (True, "true", "1", 1)
    except Exception:
        return False


def confirm_first(parent=None) -> bool:
    """The note the first time only; True when the 3D view should open."""
    if seen():
        return True
    try:
        _settings().setValue(KEY, True)          # once, whatever the answer
    except Exception:
        pass
    d = View3DIntro(parent)
    return d.exec() == QDialog.DialogCode.Accepted


class _Hero(QWidget):
    """The header: the map workspace's gradient, a sun, an island of blocks with two trees, the title."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(156)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
        c1, c2 = theme.ws_pair("map")
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0.0, QColor(c1))
        g.setColorAt(1.0, QColor(c2))
        p.fillPath(path, g)
        p.save()
        p.setClipPath(path)
        sky = QLinearGradient(r.topLeft(), r.bottomLeft())             # glass light from the top
        sky.setColorAt(0.0, QColor(255, 255, 255, 50))
        sky.setColorAt(0.6, QColor(255, 255, 255, 0))
        p.fillRect(r, sky)
        sun = QPointF(r.right() - 64, r.top() + 40)
        rg = QRadialGradient(sun, 70)
        rg.setColorAt(0.0, QColor(255, 244, 200, 200))
        rg.setColorAt(0.25, QColor(255, 236, 170, 90))
        rg.setColorAt(1.0, QColor(255, 236, 170, 0))
        p.fillRect(r, rg)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 250, 225))
        p.drawRect(QRectF(sun.x() - 9, sun.y() - 9, 18, 18))         # a square sun, as in the game
        self._island(p, QPointF(r.right() - 160, r.bottom() - 50))
        p.restore()
        on = QColor(theme.on_accent(c1))
        p.setPen(on)
        f = theme.ui_font(19)
        f.setWeight(QFont.Weight.Bold)
        p.setFont(f)
        p.drawText(QRectF(28, 34, r.width() - 260, 36), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "View in 3D")
        f2 = theme.ui_font(10)
        p.setFont(f2)
        sub = QColor(on)
        sub.setAlphaF(0.85)
        p.setPen(sub)
        p.drawText(QRectF(28, 72, r.width() - 260, 40), Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                   "Fly through the seed's real world,\nblock for block.")
        # the EXPERIMENTAL pill
        f3 = theme.ui_font(7.5)
        f3.setWeight(QFont.Weight.Bold)
        f3.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        p.setFont(f3)
        w = p.fontMetrics().horizontalAdvance("EXPERIMENTAL") + 18
        pill = QRectF(28, 120, w, 20)
        pc = QColor(on)
        pc.setAlphaF(0.20)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pc)
        p.drawRoundedRect(pill, 10, 10)
        p.setPen(on)
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, "EXPERIMENTAL")
        p.end()

    def _island(self, p, base):
        """A small floating island of blocks (back to front): grass, dirt and stone sides, a pond, two trees."""
        u = 9.5                                         # half the width of a block's top
        h = u * 0.58                                    # half its height on screen
        hgt = {}
        for i in range(-4, 5):
            for j in range(-4, 5):
                if math.hypot(i * 0.95, j * 1.05) > 4.2:
                    continue
                hgt[(i, j)] = 2 + int(round(2.4 * math.exp(-((i + 1.4) ** 2 + (j - 1.0) ** 2) / 5.5)))
        water = {(2, 1), (2, 2), (1, 2), (3, 0), (2, 0)}
        for ij in water:
            if ij in hgt:
                hgt[ij] = 2
        trees = {(-2, 1): 3, (0, -2): 2}

        def poly(*pts):
            return QPolygonF([QPointF(x, y) for x, y in pts])

        def prism(cx, cy, n, top, sides):
            """a column of n blocks whose top face is centred on (cx, cy); sides: [(colour left, right, blocks)]"""
            y = cy
            for left, right, k in sides:                # bands from the top down
                if k <= 0:
                    continue
                y2 = y + 2 * h * k
                p.setBrush(QColor(left))
                p.drawPolygon(poly((cx - u, y), (cx, y + h), (cx, y2 + h), (cx - u, y2)))
                p.setBrush(QColor(right))
                p.drawPolygon(poly((cx, y + h), (cx + u, y), (cx + u, y2), (cx, y2 + h)))
                y = y2
            p.setBrush(QColor(top))
            p.drawPolygon(poly((cx, cy - h), (cx + u, cy), (cx, cy + h), (cx - u, cy)))

        p.setPen(QPen(QColor(10, 20, 10, 45), 0.5))
        sh = QRadialGradient(QPointF(base.x(), base.y() + 52), 70)   # its shadow far below
        sh.setColorAt(0.0, QColor(0, 0, 0, 40))
        sh.setColorAt(1.0, QColor(0, 0, 0, 0))
        for (i, j) in sorted(hgt, key=lambda ij: (ij[0] + ij[1], ij[0])):
            n = hgt[(i, j)]
            sx = base.x() + (i - j) * u
            sy = base.y() + (i + j) * h - (n - 1) * 2 * h
            if (i, j) in water:
                prism(sx, sy, n, "#5aa8f0", [("#3f86cc", "#336fab", 1), ("#7d7368", "#625a51", n - 1)])
            else:
                prism(sx, sy, n, "#7fcf5c", [("#8a5a33", "#6b4426", 1), ("#8a8f96", "#6f747b", n - 1)])
                p.setBrush(QColor("#5fae55"))           # the grass over the sides
                p.drawPolygon(poly((sx - u, sy), (sx, sy + h), (sx, sy + h + 2.4), (sx - u, sy + 2.4)))
                p.setBrush(QColor("#4f9447"))
                p.drawPolygon(poly((sx, sy + h), (sx + u, sy), (sx + u, sy + 2.4), (sx, sy + h + 2.4)))
            if (i, j) in trees:
                th = trees[(i, j)]
                prism(sx, sy - 2 * h * (th - 1), th - 1, "#9c7b4e", [("#6e5232", "#57401f", th - 1)])
                ly = sy - 2 * h * th
                for di, dj in ((-1, 0), (0, -1), (0, 0), (1, 0), (0, 1)):
                    prism(sx + (di - dj) * u, ly + (di + dj) * h, 1, "#5cb04a", [("#3f8a35", "#32702a", 1)])
                prism(sx, ly - 2 * h, 1, "#6cc456", [("#3f8a35", "#32702a", 1)])


class View3DIntro(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        from . import news_icons
        self.setWindowTitle("3D view")
        self.setModal(True)
        self.setMinimumWidth(580)
        self.setObjectName("View3DIntro")
        self.setStyleSheet(
            f"#View3DIntro {{ background: {theme.BG1}; }}"
            f"#IntroRowTitle {{ font-weight: 600; }}"
            f"#IntroRowText {{ color: {theme.TEXT2}; }}"
            f"#IntroKeys {{ color: {theme.TEXT3}; font-size: 8.5pt; }}")
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 16, 16, 14)
        v.setSpacing(14)
        v.addWidget(_Hero(self))
        rows = QVBoxLayout()
        rows.setContentsMargins(10, 0, 10, 0)
        rows.setSpacing(12)
        for kind, col, title, text in POINTS:
            h = QHBoxLayout()
            h.setSpacing(12)
            tile = QLabel()
            tile.setFixedSize(34, 34)
            tile.setPixmap(self._tile(news_icons, kind, col))
            h.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)
            tv = QVBoxLayout()
            tv.setSpacing(1)
            a = QLabel(title)
            a.setObjectName("IntroRowTitle")
            if kind == "grass_block":                   # (09/12) the per-version checks, on hover
                a.setText(f"{title}   <span style='color:{theme.TEXT3}; font-weight:400'>ⓘ by version</span>")
                a.setTextFormat(Qt.TextFormat.RichText)
                a.setToolTip(accuracy_html())
                a.setCursor(Qt.CursorShape.WhatsThisCursor)
            b = QLabel(text)
            b.setObjectName("IntroRowText")
            b.setWordWrap(True)
            tv.addWidget(a)
            tv.addWidget(b)
            h.addLayout(tv, 1)
            rows.addLayout(h)
        v.addLayout(rows)
        keys = QLabel("WASD / ZQSD to fly  ·  Space / Shift: up, down  ·  mouse to look  ·  "
                      "Esc: settings  ·  F11: full screen")
        keys.setObjectName("IntroKeys")
        keys.setWordWrap(True)
        keys.setContentsMargins(10, 2, 10, 0)
        v.addWidget(keys)
        bar = QHBoxLayout()
        bar.addStretch(1)
        no = QPushButton("Not now")
        no.clicked.connect(self.reject)
        go = QPushButton("Open the 3D view")
        go.setProperty("kind", "primary")
        go.setDefault(True)
        go.clicked.connect(self.accept)
        bar.addWidget(no)
        bar.addWidget(go)
        v.addLayout(bar)
        go.setFocus()

    @staticmethod
    def _tile(news_icons, kind, col):
        """news_icons' row tile look (tinted square + sticker) for a given kind."""
        from PySide6.QtGui import QPixmap
        size, dpr = 34, 2.0
        pm = QPixmap(int(size * dpr), int(size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(col)
        c.setAlphaF(0.18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(0, 0, size, size), 9.5, 9.5)
        e = QColor(col)
        e.setAlphaF(0.35)
        p.setPen(QPen(e, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), 9.5, 9.5)
        isz = size * 0.80
        ic = news_icons.sticker(kind, int(round(isz)), dpr)
        o = (size - isz) / 2
        p.drawPixmap(QRectF(o, o, isz, isz), ic, QRectF(ic.rect()))
        p.end()
        return pm

    def showEvent(self, e):
        super().showEvent(e)
        try:
            if motion.enabled():
                motion.fade_in(self, 220)
        except Exception:
            pass
