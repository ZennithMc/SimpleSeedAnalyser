"""
qtui/layers_panel.py — right-hand "Layers" panel of the map: what to show and how.

  * Landmarks & structures (one toggle each, unavailable ones greyed)
  * Noise overlay: climate noises, approximate height, exact Y — palette,
    opacity, octave selection (all / up to / only one) with each octave's share,
    octave arrows (gradient field or raw Perlin lattice vectors)
  * Display: biome colours, icon size
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QSizePolicy,
                               QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget)

import cubiomes_wrap as cw
import noise_palettes as npal

from . import icons, struct_icons, theme
from .palette_combo import fill_palette_combo
from .map_engine import CLIMATE, palette_names
from .map_view import ARROW_UNIFORM
from .widgets import LabeledSlider, Segmented, body, hline, section_title

def _qa(col, a):
    """a QColor with alpha (theme._rgba gives a stylesheet string)"""
    c = QColor(col)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def _save_icon_style(style):
    """(15/11) the icons' size (and each structure's) come back at the next launch"""
    try:
        import json
        from PySide6.QtCore import QSettings
        qs = QSettings("SSA", "SimpleSeedAnalyser")
        qs.setValue("map/icon_px", int(style.get("icon_px", 22)))
        qs.setValue("map/icon_scale", json.dumps(style.get("icon_scale") or {}))
    except Exception:                                   # noqa: BLE001
        pass


# (q524) the first game version of a structure (the tips of what an older world lacks)
_FIRST = {"desert_pyramid": "1.3", "jungle_temple": "1.3", "swamp_hut": "1.4", "monument": "1.8", "igloo": "1.9",
          "end_city": "1.9", "mansion": "1.11", "ocean_ruin": "1.13", "shipwreck": "1.13",
          "buried_treasure": "1.13", "pillager_outpost": "1.14", "ruined_portal": "1.16",
          "ruined_portal_nether": "1.16", "bastion": "1.16", "ancient_city": "1.19", "trail_ruins": "1.20",
          "trial_chambers": "1.21", "abandoned_camp": "26.3", "dungeon": "1.16"}
LANDMARKS = [("__spawn", "Spawn", "spawn"), ("__strongholds", "Strongholds", "stronghold"),
             ("__origin", "Origin (0, 0)", "origin_cross")]
SURFACE = ["village", "pillager_outpost", "desert_pyramid", "jungle_temple", "swamp_hut",
           "igloo", "mansion", "monument", "shipwreck", "ocean_ruin", "ruined_portal",
           "buried_treasure", "trail_ruins", "ancient_city", "trial_chambers", "abandoned_camp",
           "mineshaft", "desert_well"]
NOISE_CHOICES = ["Off", "Temperature", "Humidity", "Continentalness", "Erosion", "Weirdness",
                 "Approx height", "Exact Y"]
# keyboard shortcuts of the noise layer (on any page with a map)
NOISE_KEYS = {"Off": "Alt+B", "Temperature": "Alt+T", "Humidity": "Alt+H",
              "Continentalness": "Alt+C", "Erosion": "Alt+E", "Weirdness": "Alt+W",
              "Approx height": "Alt+Y", "Exact Y": "Alt+Shift+Y"}


def _qicon(key: str) -> QIcon:
    return struct_icons.icon(key, 18)


class LayerChip(QCheckBox):
    """(14/11) A layer of the map as a chip: its icon and name, lit in its own
    colour when shown. Still a QCheckBox (isChecked / toggled / setEnabled /
    tooltip are the ones the panel has always used); only its look changes."""

    sizeRequested = Signal(object)          # (15/11) the chip asks for its icon-size popup

    def __init__(self, label, icon, color):
        super().__init__(label)
        self._icon, self._col = icon, QColor(color)
        self._t = 0.0
        self._hv = False
        self._an = None
        self.size_tag = ""                      # "S", "L", "XL"… when its icon is resized
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.toggled.connect(self._glide)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 44, 30)

    def minimumSizeHint(self):
        return QSize(64, 30)

    def hitButton(self, pos):                    # the whole chip is the switch
        return self.rect().contains(pos) and not self._in_size(pos)

    def _size_zone(self):
        """(15/11) the small arrow on the right of a chip that is on: its icon's size"""
        return QRectF(self.width() - 20, 0, 20, self.height())

    def _in_size(self, pos):
        return self.isChecked() and self.isEnabled() and self._size_zone().contains(QPointF(pos))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._in_size(e.position()):
            e.accept()
            self.sizeRequested.emit(self)
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        hz = self._in_size(e.position())
        if hz != getattr(self, "_hz", False):
            self._hz = hz
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Icon size" if hz else getattr(self, "_tip", ""))
            self.update()

    def setToolTip(self, t):
        if t != "Icon size":
            self._tip = t
        super().setToolTip(t)

    def _glide(self, on):
        from . import motion
        to = 1.0 if on else 0.0
        if self._an is not None:
            try:
                self._an.stop()
            except RuntimeError:
                pass
            self._an = None
        if not motion.enabled() or not self.isVisible():
            self._t = to
            self.update()
            return
        t0 = self._t

        def step(t):
            self._t = t0 + (to - t0) * t
            self.update()
        self._an = motion.run(self, 150, step)

    def enterEvent(self, e):
        super().enterEvent(e)
        self._hv = True
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._hv = False
        if getattr(self, "_hz", False):
            self._hz = False
            super().setToolTip(getattr(self, "_tip", ""))
        self.update()

    def paintEvent(self, e):
        if self._an is None:
            self._t = 1.0 if self.isChecked() else 0.0
        # (15/11) the chip floats over the map: every frame of the map (pan, zoom)
        # repainted the 20+ chips — each state is now drawn once, then blitted
        dpr = max(1.0, self.devicePixelRatioF())
        key = (self.width(), self.height(), dpr, round(self._t, 3), self._hv, self.isEnabled(),
               self.hasFocus(), self.text(), self.font().key(), theme.BG2, theme.LINE2,
               theme.HOVER_LINE, theme.TEXT, theme.TEXT2, self.size_tag, getattr(self, "_hz", False))
        if getattr(self, "_pm_key", None) != key:
            pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            self._paint_chip(q)
            q.end()
            self._pm, self._pm_key = pm, key
        QPainter(self).drawPixmap(0, 0, self._pm)

    def _paint_chip(self, p):
        t, on = self._t, self.isEnabled()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not on:
            p.setOpacity(0.38)
        r = QRectF(self.rect()).adjusted(0.5, 1.5, -0.5, -1.5)
        c = self._col.name()
        base = QColor(theme.BG2)                 # (15/11) an opaque base: the panel floats over the map,
        base.setAlphaF(0.94)                     # the chips must read whatever is behind
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(base)
        p.drawRoundedRect(r, 9, 9)
        bg = QColor(self._col)
        bg.setAlphaF(0.20 * t + (0.07 if self._hv and on else 0.0))
        line = QColor(theme._mix(theme.HOVER_LINE if self._hv and on else theme.LINE2, c, 0.66 * t))
        if self.hasFocus():
            line = QColor(theme.TEXT2)
        p.setBrush(bg)
        p.setPen(QPen(line, 1))
        p.drawRoundedRect(r, 9, 9)
        pm = self._icon.pixmap(36, 36)
        p.setOpacity((0.38 if not on else 1.0) * (0.62 + 0.38 * t))
        p.drawPixmap(QRectF(r.left() + 7, r.center().y() - 9, 18, 18), pm, QRectF(pm.rect()))
        p.setOpacity(0.38 if not on else 1.0)
        f = QFont(self.font())
        f.setPointSizeF(8.25)
        f.setWeight(QFont.Weight.DemiBold if t > 0.5 else QFont.Weight.Medium)
        p.setFont(f)
        # (15/11) on: a small arrow on the right for the icon's size (its size when changed)
        glyph = t > 0.5 and on and (self._hv or self.size_tag)
        if glyph:
            z = self._size_zone().adjusted(0, 4, -3, -4)
            hz = getattr(self, "_hz", False)
            if hz:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_qa(self._col, 0.28))
                p.drawRoundedRect(z, 6, 6)
            col = QColor(theme._mix(theme.TEXT2, c, 0.55)) if not hz else QColor(theme.TEXT)
            if self.size_tag:
                g = QFont(self.font()); g.setPointSizeF(6.6); g.setBold(True)
                p.setFont(g); p.setPen(col)
                p.drawText(z.adjusted(0, -5, 0, -5), Qt.AlignmentFlag.AlignCenter, self.size_tag)
                cy = z.center().y() + 5
            else:
                cy = z.center().y()
            p.setPen(QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            cx = z.center().x()
            p.drawLine(QPointF(cx - 3, cy - 1.5), QPointF(cx, cy + 1.5))
            p.drawLine(QPointF(cx, cy + 1.5), QPointF(cx + 3, cy - 1.5))
            p.setFont(f)
        p.setPen(QColor(theme._mix(theme.TEXT2, theme.TEXT, t)))
        tr = QRectF(r.left() + 29, r.top(), r.width() - 33 - (14 if t > 0.5 and on else 0), r.height())
        while p.fontMetrics().horizontalAdvance(self.text()) > tr.width() and f.pointSizeF() > 7.3:
            f.setPointSizeF(f.pointSizeF() - 0.25)           # a long name is set a little smaller
            p.setFont(f)
        p.drawText(tr, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, int(tr.width())))


ICON_SIZES = [(0.7, "S"), (1.0, "M"), (1.3, "L"), (1.6, "XL"), (2.0, "XXL")]


def size_tag(factor):
    f = float(factor)
    best = min(ICON_SIZES, key=lambda x: abs(x[0] - f))
    return "" if abs(f - 1.0) < 1e-6 else best[1]


class _SizeCell(QWidget):
    """one size of the popup: the structure's icon at that size, its letter"""
    picked = Signal(float)

    def __init__(self, icon_key, px, factor, tag, color, current):
        super().__init__()
        self.f, self.tag, self.col, self.cur = factor, tag, QColor(color), current
        self.pm = struct_icons.pixmap(icon_key, max(10, min(46, int(round(px * factor)))), 2.0)
        self._hv = False
        self.setFixedSize(54, 74)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, e):
        self._hv = True; self.update()

    def leaveEvent(self, e):
        self._hv = False; self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.picked.emit(self.f)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.cur or self._hv:
            p.setPen(QPen(_qa(self.col, 0.75 if self.cur else 0.35), 1.2))
            p.setBrush(_qa(self.col, 0.22 if self.cur else 0.10))
            p.drawRoundedRect(r, 10, 10)
        if self.pm is not None:
            w = self.pm.width() / self.pm.devicePixelRatio()
            p.drawPixmap(QPointF(r.center().x() - w / 2, 27 - w / 2), self.pm)
        f = QFont(self.font()); f.setPointSizeF(7.6); f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT if self.cur else theme.TEXT2))
        p.drawText(QRectF(r.left(), r.bottom() - 20, r.width(), 16), Qt.AlignmentFlag.AlignCenter, self.tag)


class _SizePopup(QWidget):
    """(15/11) the size of one structure's icons on the map: five sizes, shown"""
    picked = Signal(float)

    def __init__(self, parent, icon_key, label, px, factor, color):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.col = QColor(color)
        v = QVBoxLayout(self); v.setContentsMargins(12, 10, 12, 10); v.setSpacing(6)
        t = QLabel(f"{label.upper()} · ICON SIZE")
        tf = theme.ui_font(7.0); tf.setBold(True); tf.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        t.setFont(tf); t.setStyleSheet(f"color: {theme.TEXT2}; background: transparent;")
        v.addWidget(t)
        row = QHBoxLayout(); row.setSpacing(4)
        cur = min(ICON_SIZES, key=lambda x: abs(x[0] - float(factor)))[0]
        for f, tag in ICON_SIZES:
            c = _SizeCell(icon_key, px, f, tag, color, f == cur)
            c.picked.connect(self._pick)
            row.addWidget(c)
        v.addLayout(row)

    def _pick(self, f):
        self.picked.emit(f)
        self.close()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        base = QColor(theme.BG2); base.setAlphaF(0.98)
        p.setBrush(base)
        p.setPen(QPen(_qa(self.col, 0.45), 1))
        p.drawRoundedRect(r, 12, 12)


class LayersPanel(QWidget):
    changed = Signal()

    def __init__(self, map_view, world, parent=None):
        super().__init__(parent)
        self.setObjectName("SidePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(304)             # (14/11) two chips side by side
        self.setProperty("float", "1")      # (15/11) over the map: less transparent than the other panels
        self.map = map_view
        self.world = world
        self.boxes: dict = {}

        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)
        head = body("Layers"); head.setObjectName("PageTitle")
        head.setStyleSheet("font-size: 11pt; padding: 14px 16px 8px 16px;")
        outer.addWidget(head)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bodyw = QWidget(); lay = QVBoxLayout(bodyw)
        lay.setContentsMargins(16, 4, 14, 16); lay.setSpacing(4)
        scroll.setWidget(bodyw)
        outer.addWidget(scroll, 1)

        # ── (18/10) dimension ──────────────────────────────────────────
        lay.addWidget(section_title("Dimension"))
        self.dim_seg = Segmented(["Overworld", "Nether", "End"], "Overworld")
        self.dim_seg.setToolTip("Dimension of the map  (Ctrl+1 / Ctrl+2 / Ctrl+3)\n"
                                "Overworld ↔ Nether keeps the same place (coordinates ÷ 8 / × 8).")
        self.dim_seg.changed.connect(
            lambda n: self.map.set_dim({"Overworld": 0, "Nether": -1, "End": 1}[n]))
        lay.addWidget(self.dim_seg)
        lay.addSpacing(10)

        def _box():
            w = QWidget(); bl = QVBoxLayout(w)
            bl.setContentsMargins(0, 0, 0, 0); bl.setSpacing(4)
            return w, bl

        class _Grid(QGridLayout):                # (14/11) the chips two by two
            def __init__(self, parent=None):
                super().__init__(parent)
                self.setContentsMargins(0, 0, 0, 0); self.setSpacing(4)
                self.setColumnStretch(0, 1); self.setColumnStretch(1, 1)
                self.n = 0

            def put(self, wd):
                self.addWidget(wd, self.n // 2, self.n % 2)
                self.n += 1
                self.__dict__.setdefault("all", []).append(wd)

            def repack(self, shown):               # (q524) no holes where chips are hidden
                self.n = 0
                for wd in self.__dict__.get("all", []):
                    self.removeWidget(wd)
                    if shown(wd):
                        self.addWidget(wd, self.n // 2, self.n % 2)
                        self.n += 1

        # ── landmarks & structures ──────────────────────────────────────
        self._lm_box, lml = _box()
        lay.addWidget(self._lm_box)
        lml.addWidget(section_title("Landmarks"))
        lmg = _Grid(); lml.addLayout(lmg)
        for key, label, ikey in LANDMARKS:
            tg = self._toggle(key, label, ikey)
            if key != "__strongholds":
                lmg.put(tg)
                continue
            # (22/10) the list of the 128 strongholds: a small button on the chip's side
            srow = QHBoxLayout(); srow.setSpacing(2); srow.setContentsMargins(0, 0, 0, 0)
            srow.addWidget(tg, 1)
            sh = QToolButton(); icons.bind(sh, "more", 16)
            sh.setAutoRaise(True); sh.setFixedSize(22, 26)
            sh.setToolTip("All strongholds of the seed: eyes, top Y, broken portals…")
            sh.clicked.connect(lambda: self.map.show_all_strongholds())
            srow.addWidget(sh)
            hold = QWidget(); hold.setLayout(srow)
            lmg.put(hold)
        lml.addSpacing(10)
        row = QHBoxLayout(); row.setSpacing(4)
        row.addWidget(section_title("Structures")); row.addStretch(1)
        for txt, val in (("All", True), ("None", False)):
            b = QPushButton(txt); b.setProperty("kind", "ghost")
            b.setStyleSheet("padding: 1px 8px; min-height: 14px; font-size: 8pt;")
            b.clicked.connect(lambda _=False, v=val: self._set_all(v))
            row.addWidget(b)
        lay.addLayout(row)
        from condition_types import DISABLED_TYPES
        self._sboxes = {}
        sb0 = QWidget(); sl0 = _Grid(sb0); lay.addWidget(sb0); self._sboxes[0] = sb0
        for key in SURFACE:
            if key in DISABLED_TYPES:            # temporarily hidden (abandoned camp, 01/10)
                self.map.visible[key] = False
                continue
            if key in cw.DIM_STRUCTURE_TYPES[0]:
                label = struct_icons.label(key)
                tg = self._toggle(key, label, key)
                if key == "village":             # abandoned villages: own icon, same switch (01/10)
                    tg.setToolTip("Also shows abandoned (zombie) villages, ≈ 2 % of villages,\n"
                                  "with their own icon.")
                sl0.put(tg)
        for d in (-1, 1):                        # (18/10) Nether / End structures
            sbd = QWidget(); sld = _Grid(sbd); lay.addWidget(sbd); self._sboxes[d] = sbd
            for key in cw.DIM_STRUCTURE_TYPES[d]:
                tg = self._toggle(key, struct_icons.label(key), key)
                if key == "end_city":
                    tg.setToolTip("Only where the island is high enough (as the game).\n"
                                  "Cities with an end ship have their own icon.")
                elif key == "fortress":
                    tg.setToolTip("From 1.16 a fortress only exists where no bastion\n"
                                  "took the place.")
                elif key == "end_gateway":
                    tg.setToolTip("Scattered return gateways of the outer islands (not the\n"
                                  "20 that appear when the dragon dies).")
                sld.put(tg)
        # (10/10) 1.16 dungeons / lava lakes, with a Y range
        self._f116_box, f116l = _box()
        lay.addWidget(self._f116_box)
        _outer_lay, lay = lay, f116l                   # (18/10) overworld only: own box
        lay.addSpacing(6)
        lay.addWidget(section_title("Features"))
        for key, tip in (("dungeon", "The dungeons that really generate: SSA rebuilds the terrain (caves,\n"
                                     "ravines, lakes / geodes, mineshafts) like Minecraft, block for block.\n"
                                     "Shown from 4 blocks/pixel. 1.16 / 1.17: near a village / outpost (not\n"
                                     "modelled) they are marked « ? ». Right-click one: the loot of its chests."),
                         ("lava_lake", "The lava lakes that really generate, with their real top lava Y\n"
                                       "(surface ones on the ground), from the exact terrain.\n"
                                       "Shown from 2 blocks/pixel (4 with « Surface »), shape + Y from 0.75.")):
            tg = self._toggle(key, struct_icons.label(key), key)
            tg.setToolTip(tip)
            if key != "lava_lake":
                lay.addWidget(tg)
                continue
            # (10/10 bis) « Surface »: only the surface lakes — shown while the
            # lava lakes are on
            lrow = QHBoxLayout(); lrow.setSpacing(8); lrow.setContentsMargins(0, 0, 0, 0)
            lrow.addWidget(tg)
            self.f116_surf = QCheckBox("Surface")
            self.f116_surf.setChecked(bool(self.map.ov.get("f116_surface_only", False)))
            self.f116_surf.setToolTip("Only the lava lakes placed on the ground. Off: every lava lake.")
            self.f116_surf.setVisible(tg.isChecked())

            def _surf(on):
                self.map.ov["f116_surface_only"] = bool(on)
                self.map.update(); self.changed.emit()
            self.f116_surf.toggled.connect(_surf)
            tg.toggled.connect(self.f116_surf.setVisible)
            lrow.addWidget(self.f116_surf)
            lrow.addStretch(1)
            lay.addLayout(lrow)
        yrow = QHBoxLayout(); yrow.setSpacing(6)
        yrow.addWidget(body("Y", muted=True))
        from PySide6.QtWidgets import QSpinBox
        lo, hi = self.map.f116_yrange()                 # (30/10) -64 → 319 (1.18+)
        self.f116_lo = QSpinBox(); self.f116_lo.setRange(-64, 319); self.f116_lo.setValue(int(lo))
        self.f116_hi = QSpinBox(); self.f116_hi.setRange(-64, 319); self.f116_hi.setValue(int(hi))
        for w in (self.f116_lo, self.f116_hi):
            w.setToolTip("Only the dungeons (spawner Y) / lava lakes (top lava Y) in this range.\n"
                         "Surface lakes are shown with the full range only.")
            w.valueChanged.connect(self._f116_y)
        yrow.addWidget(self.f116_lo); yrow.addWidget(body("to", muted=True)); yrow.addWidget(self.f116_hi)
        yrow.addStretch(1)
        lay.addLayout(yrow)
        lay = _outer_lay
        # (17/10) the 3 options of the 1.16 features (attempts below the ground,
        # Minecraft check of the unsure ones, hide the ones it does not have) are
        # no longer in the panel: always on, as they were by default
        for key in ("f116_ground", "f116_auto", "f116_only_real"):
            self.map.ov[key] = True
        # coordinate grid (like cubiomes-viewer), 01/10
        grow = QHBoxLayout(); grow.setSpacing(6)
        self.grid = QCheckBox("Grid")
        self.grid.setIcon(icons.icon("grid", 16))
        self.grid.setChecked(bool(self.map.visible.get("__grid")))
        self.grid.setToolTip("Coordinate lines on the map, with their X / Z along the edges.\n"
                             "Every 8th line is brighter (with Chunks: the 512-block regions);\n"
                             "X = 0 and Z = 0 are the brightest.")
        self.grid_step = QComboBox()
        for lab, v in (("Auto", 0), ("Chunks (16)", 16), ("64", 64), ("256", 256),
                       ("Regions (512)", 512), ("1 024", 1024), ("4 096", 4096), ("16 384", 16384)):
            self.grid_step.addItem(lab, v)
        i = self.grid_step.findData(int(self.map.ov.get("grid_step", 0) or 0))
        self.grid_step.setCurrentIndex(max(0, i))
        self.grid_step.setToolTip("Line spacing in blocks. Auto follows the zoom; a fixed spacing\n"
                                  "that would be too dense when zoomed out is doubled until readable.")
        self.grid_step.setEnabled(self.grid.isChecked())

        def _grid_on(on):
            self.map.visible["__grid"] = on
            self.grid_step.setEnabled(on)
            self.map.update(); self.changed.emit()

        def _grid_step(_i):
            self.map.ov["grid_step"] = int(self.grid_step.currentData() or 0)
            self.map.update(); self.changed.emit()
        self.grid.toggled.connect(_grid_on)
        self.grid_step.currentIndexChanged.connect(_grid_step)
        grow.addWidget(self.grid); grow.addWidget(self.grid_step, 1)
        lay.addSpacing(4); lay.addLayout(grow)
        self.legend = QCheckBox("Legend on the map")
        self.legend.setIcon(icons.icon("legend", 16))
        self.legend.setToolTip("A small card on the map: the icons shown and how many of each are on screen.")
        lay.addWidget(self.legend)
        lay.addSpacing(12); lay.addWidget(hline()); lay.addSpacing(10)

        # ── noise overlay ──────────────────────────────────────────────
        lay.addWidget(section_title("Noise overlay"))
        self.noise_dim_note = body("Climate noises and heights are the Overworld's: back to it "
                                   "to see them (Ctrl+1).", muted=True, small=True)
        self.noise_dim_note.setVisible(False)
        lay.addWidget(self.noise_dim_note)
        self.noise = QComboBox(); self.noise.addItems(NOISE_CHOICES)
        for i, name in enumerate(NOISE_CHOICES):
            self.noise.setItemData(i, f"{name}  ({NOISE_KEYS[name]})" if name != "Off"
                                   else f"Biomes only, no noise  ({NOISE_KEYS[name]})",
                                   Qt.ItemDataRole.ToolTipRole)
        self.noise.currentTextChanged.connect(self._on_noise)
        lay.addWidget(self.noise)
        self.noise_box = QWidget(); nl = QVBoxLayout(self.noise_box)
        nl.setContentsMargins(0, 6, 0, 0); nl.setSpacing(6)
        prow = QHBoxLayout(); prow.setSpacing(6)
        prow.addWidget(body("Palette", wrap=False))
        self.npal = QComboBox()
        fill_palette_combo(self.npal, self.map.ov["palette"])
        self._tint_npal()
        self.npal.currentIndexChanged.connect(self._on_npal)
        prow.addWidget(self.npal, 1)
        ed = QToolButton(); icons.bind(ed, "palette", 17)
        ed.setToolTip("Palette editor: create / edit your own noise palettes")
        ed.clicked.connect(self.open_palette_editor)
        prow.addWidget(ed)
        pal_row = QWidget(); prow.setContentsMargins(0, 6, 0, 0); pal_row.setLayout(prow)
        lay.addWidget(pal_row)                   # (15/11) the palette can be chosen while the overlay is off
        self.opacity = LabeledSlider("Opacity", 5, 100, self.map.ov["opacity"] * 100, "{:.0f} %")
        self.opacity.changed.connect(lambda v: self.map.set_overlay(opacity=v / 100.0))
        nl.addWidget(self.opacity)
        self.caves = QCheckBox("Include caves"); self.caves.setChecked(True)
        self.caves.toggled.connect(lambda on: self.map.set_overlay(caves=on))
        nl.addWidget(self.caves)

        # octaves
        self.oct_box = QWidget(); ol = QVBoxLayout(self.oct_box)
        ol.setContentsMargins(0, 6, 0, 0); ol.setSpacing(6)
        ol.addWidget(section_title("Octaves"))
        self.oct_mode = Segmented(["All", "Up to", "Only"], "All")
        self.oct_mode.changed.connect(lambda _v: self._apply_octave())
        ol.addWidget(self.oct_mode)
        self.oct_list = QListWidget(); self.oct_list.setFixedHeight(150); self.oct_list.setFont(theme.mono_font(9))
        self.oct_list.currentRowChanged.connect(lambda _r: self._oct_picked())
        self.oct_list.itemClicked.connect(lambda _it: self._oct_picked())   # (12/12) the same row again
        ol.addWidget(self.oct_list)
        self.oct_hint = body("", muted=True, small=True)
        self.oct_hint.setVisible(False)
        ol.addWidget(self.oct_hint)

        # arrows
        ol.addSpacing(4)
        self.arrows = QCheckBox("Show octave arrows")
        self.arrows.setToolTip("Gradient / lattice vectors of the climate noise  (Alt+G;"
                               " Alt+Shift+G: Gradient ↔ Lattice)")
        self.arrows.toggled.connect(self._on_arrows)
        ol.addWidget(self.arrows)
        self.arrow_box = QWidget(); al = QVBoxLayout(self.arrow_box)
        al.setContentsMargins(0, 2, 0, 0); al.setSpacing(6)
        self.arrow_mode = Segmented(["Gradient", "Lattice"], "Gradient")
        self.arrow_mode.changed.connect(self._on_arrow_mode)
        al.addWidget(self.arrow_mode)
        self.arrow_hint = body("", muted=True, small=True)
        al.addWidget(self.arrow_hint)
        crow = QHBoxLayout(); crow.addWidget(body("Colour", wrap=False))
        self.arrow_color = QComboBox()
        self.arrow_color.addItems(["Direction", "Magnitude"] + list(ARROW_UNIFORM))
        self.arrow_color.currentTextChanged.connect(lambda v: self.map.set_overlay(arrow_color=v))
        crow.addWidget(self.arrow_color, 1); al.addLayout(crow)
        self.arrow_density = LabeledSlider("Density", 0.3, 3.0, 1.0, "{:.1f}×", 0.1)
        self.arrow_density.changed.connect(lambda v: self.map.set_overlay(arrow_density=v))
        al.addWidget(self.arrow_density)
        self.arrow_length = LabeledSlider("Length", 0.4, 3.0, 1.0, "{:.1f}×", 0.1)
        self.arrow_length.changed.connect(lambda v: self.map.set_overlay(arrow_length=v))
        al.addWidget(self.arrow_length)
        self.arrow_y = LabeledSlider("Lattice Y slice", -64, 320, 0, "Y {:.0f}")
        self.arrow_y.changed.connect(lambda v: self.map.set_overlay(arrow_y=v))
        al.addWidget(self.arrow_y)
        ol.addWidget(self.arrow_box)
        nl.addWidget(self.oct_box)
        self.arrow_box.setVisible(False)
        lay.addWidget(self.noise_box)
        lay.addSpacing(12); lay.addWidget(hline()); lay.addSpacing(10)

        # ── crunchiness of the seed (classic UI's heatmap, 27/09) ──────
        from .crunch_view import CrunchView, DelayedTipTitle, GradientLegend
        self._crunch_box, cbl = _box()             # (q524) gone before 1.18
        lay.addWidget(self._crunch_box)
        _lay0, lay = lay, cbl
        lay.addWidget(DelayedTipTitle(section_title("Crunchiness"),
            "Each cell: one octave (streams A, B) of a climate noise, |y − 0.5| of its\n"
            "lattice offset. Score: the weighted mean of these octave offsets —\n"
            "the Crunchiness condition's scale: 0 = crunchy, ≈ 0.25 = random, 0.5 = bland.\n"
            "Click a cell or a score to show it on the map."))
        self.crunch = CrunchView()
        self.crunch.picked.connect(self._crunch_pick)
        self.crunch.hovered.connect(self._crunch_info)
        lay.addWidget(self.crunch)
        self.crunch_line = QLabel(""); self.crunch_line.setObjectName("Muted")
        self.crunch_line.setWordWrap(True)
        self.crunch_line.setStyleSheet("font-size: 8pt;")
        lay.addWidget(self.crunch_line)
        lay.addWidget(GradientLegend())
        lay.addSpacing(12); lay.addWidget(hline()); lay.addSpacing(10)
        lay = _lay0

        # ── display ────────────────────────────────────────────────────
        lay.addWidget(section_title("Display"))
        lay.addWidget(body("Biome colours"))
        brow = QHBoxLayout(); brow.setSpacing(6)
        self.palette = QComboBox(); self.palette.addItems(palette_names())
        if self.map.engine.palette in palette_names():
            self.palette.setCurrentText(self.map.engine.palette)
        self.palette.currentTextChanged.connect(self._on_palette)
        brow.addWidget(self.palette, 1)
        bed = QToolButton(); icons.bind(bed, "palette", 17)
        bed.setToolTip("Biome colours: create / edit your own palettes")
        bed.clicked.connect(self.open_biome_palettes)
        brow.addWidget(bed)
        lay.addLayout(brow)
        # (q504) the height the biomes are read at (1.18+ Overworld: biomes in 3D)
        lay.addSpacing(6)
        lay.addWidget(body("Biomes at"))
        yrow = QHBoxLayout(); yrow.setSpacing(6)
        self.by_seg = Segmented(["Top", "Fixed Y", "Surface"], "Top")
        for lb, tip in (("Top", "The biomes at the top of the world (Y 320), as always: the cave "
                                "biomes are never there."),
                        ("Fixed Y", "The biomes at this height (e.g. 0 or -40: the cave biomes)."),
                        ("Surface", "Each column at its terrain height: the cave biomes show where "
                                    "they reach the surface. Exact terrain at 1:1 (slower), "
                                    "approximate height further out (as the search's « Surface »).")):
            self.by_seg.buttons[lb].setToolTip(tip)
        self.by_seg.changed.connect(lambda _v: self._on_biome_y())
        yrow.addWidget(self.by_seg, 1)
        from PySide6.QtWidgets import QSpinBox
        self.by_y = QSpinBox(); self.by_y.setRange(-64, 319); self.by_y.setPrefix("Y ")
        self.by_y.setValue(0); self.by_y.setKeyboardTracking(False)
        self.by_y.setToolTip("The height the biomes are read at")
        self.by_y.valueChanged.connect(lambda _v: self._on_biome_y())
        lay.addLayout(yrow)
        # (q505) the Y on its own line: beside the three buttons it made the panel wider than its
        # 304 px (everything in it then overflowed to the right)
        self.by_y_row = QWidget()
        yr2 = QHBoxLayout(self.by_y_row); yr2.setContentsMargins(0, 2, 0, 0); yr2.setSpacing(6)
        yr2.addWidget(self.by_y)
        yr2.addStretch(1)
        self.by_y_row.setVisible(False)
        lay.addWidget(self.by_y_row)
        self.by_note = body("", muted=True, small=True)
        self.by_note.setVisible(False)
        lay.addWidget(self.by_note)
        world.changed.connect(self._sync_biome_y)
        self.map.overlayChanged.connect(self._sync_biome_y)
        lay.addSpacing(8)
        self.size = LabeledSlider("Icon size", 12, 40, self.map.icon_px, "{:.0f} px")
        self.size.changed.connect(self._on_size)
        lay.addWidget(self.size)
        self.size.hide()           # (19/11) sizes: the arrow of each chip, and Settings → Map → Icon size
        lay.addStretch(1)

        world.changed.connect(self._refresh_availability)
        world.changed.connect(self._crunch_refresh)
        self._era_palette = dict(self.ERA_PALETTE)
        world.changed.connect(self._apply_era_palette)
        self._apply_era_palette()
        theme.signals.changed.connect(self._crunch_info)      # colour baked in its style
        self.map.overlayChanged.connect(self._crunch_current)
        self.map.overlayChanged.connect(self._sync_dim)
        self._refresh_availability()
        self._on_noise("Off")
        self._crunch_refresh()
        self._sync_dim()

    def _sync_dim(self):
        """(18/10) Show the layers of the map's dimension."""
        d = self.map.dim
        self.dim_seg.blockSignals(True)
        self.dim_seg.set_value({0: "Overworld", -1: "Nether", 1: "End"}[d])
        self.dim_seg.blockSignals(False)
        self._lm_box.setVisible(d == 0)
        self._f116_box.setVisible(d == 0 and self.world.structure_available("dungeon"))
        for k, w in self._sboxes.items():
            w.setVisible(k == d)
        # (18/10) the End has its height view (Approx height = the islands'
        # surface, as cubiomes-viewer); the climate noises are the Overworld's
        self.noise.setEnabled(d in (0, 1))
        self.noise_box.setEnabled(d in (0, 1))
        cur = self.noise.currentText()
        if d == 1:
            self.noise_dim_note.setText("End: « Approx height » shows the islands' surface "
                                        "(cubiomes-viewer's height view). The climate noises "
                                        "are the Overworld's (Ctrl+1).")
        else:
            self.noise_dim_note.setText("Climate noises and heights are the Overworld's: back to it "
                                        "to see them (Ctrl+1).")
        self.noise_dim_note.setVisible(d == -1 or (d == 1 and cur not in ("Off", "Approx height")))

    # ── crunchiness ────────────────────────────────────────────────────────
    def _crunch_refresh(self):
        modern = self.world.mc >= cw.MC_VERSIONS["Java 1.18"]
        self.crunch.setEnabled(modern)
        self._crunch_box.setVisible(modern)
        if modern:
            self.crunch.set_seed(self.world.seed, self.world.large_biomes)
        self._crunch_info()

    def _crunch_info(self):
        if self.world.mc < cw.MC_VERSIONS["Java 1.18"]:
            self.crunch_line.setText("Climate noises exist from Java 1.18.")
            self.crunch_line.setStyleSheet(f"font-size: 8pt; color: {theme.TEXT3};")
            return
        d = self.crunch.describe(self.crunch.hover)
        if d is None:
            from .crunch_view import CLIMATES as _CL
            best = [(v["score"], n) for (cid, _a, n) in _CL
                    for v in [self.crunch.data.get(cid, {})] if v.get("score") is not None]
            if best:
                s, n = min(best)
                d = (f"Most crunchy: {n} ({s:.2f}; 0 = crunchy, 0.5 = bland) · hover a cell for details",
                     QColor(theme.TEXT2))
            else:
                d = ("—", QColor(theme.TEXT3))
        text, col = d
        self.crunch_line.setText(text)
        self.crunch_line.setStyleSheet(f"font-size: 8pt; color: {col.name()};")

    def _crunch_pick(self, name, pair, is_b):
        if self.noise.currentText() != name:
            self.noise.setCurrentText(name)
        if pair is None:
            self.oct_mode.set_value("All")
        else:
            self.oct_mode.set_value("Only")
            for i in range(self.oct_list.count()):
                if tuple(self.oct_list.item(i).data(Qt.ItemDataRole.UserRole)) == (pair, bool(is_b)):
                    self.oct_list.blockSignals(True)
                    self.oct_list.setCurrentRow(i)
                    self.oct_list.blockSignals(False)
                    break
        self._apply_octave()
        self._crunch_current()

    def _crunch_current(self):
        from .crunch_view import CLIMATES as _CL
        ov = self.map.ov
        cid = next((c for c, _a, n in _CL if n == ov.get("noise")), None)
        cur = None
        if cid is not None:
            o = ov.get("octave")
            if not o:
                cur = (cid, None, False)
            elif o[2]:                                   # "Only"
                cur = (cid, int(o[0]), bool(o[1]))
        if cur != self.crunch.current:
            self.crunch.current = cur
            self.crunch.update()

    # ── noise palette editor ───────────────────────────────────────────────
    def open_palette_editor(self):
        ed = getattr(self, "_pal_editor", None)
        if ed is not None and ed.isVisible():
            ed.raise_(); ed.activateWindow()
            return
        if ed is not None:                       # (23/12) the closed one is not kept
            ed.deleteLater()
        from .palette_editor import PaletteEditor
        cur_noise = self.noise.currentText()
        modern = self.world.mc >= cw.MC_VERSIONS["Java 1.18"]
        ed = PaletteEditor(self.map.ov["palette"], None if cur_noise == "Off" else cur_noise,
                           modern=modern, parent=self.window())
        ed.applied.connect(self._editor_applied)
        ed.palettesChanged.connect(self._reload_palettes)
        ed.edited_live.connect(self._palette_live)
        self._pal_editor = ed
        ed.show()
        ed._show_on_map()                    # overlay on, edited noise + palette

    def _on_npal(self, _i):
        v = self.npal.currentData()
        if v:
            self.map.set_overlay(palette=v)
        self._tint_npal()

    def _tint_npal(self):
        """The closed combo shows the chosen palette's name in its colour."""
        from .palette_combo import name_color
        v = self.npal.currentData()
        c = name_color(v).name() if v else theme.TEXT
        self.npal.setStyleSheet(f"QComboBox {{ color: {c}; font-weight: 600; }}")

    def _reload_palettes(self):
        cur = self.map.ov["palette"]
        ok = cur in npal.NOISE_PALETTE_NAMES
        fill_palette_combo(self.npal, cur if ok else "Semantic")
        self._tint_npal()
        if not ok:
            self.map.set_overlay(palette="Semantic")

    def _editor_applied(self, palette, map_noise):
        self._reload_palettes()
        if self.noise.currentText() != map_noise:
            self.noise.setCurrentText(map_noise)
        i = self.npal.findData(palette)
        if i >= 0:
            self.npal.blockSignals(True); self.npal.setCurrentIndex(i); self.npal.blockSignals(False)
            self._tint_npal()
        self.map.set_overlay(palette=palette)

    def _palette_live(self, name):
        self.map.engine.palette_edited(name)
        if self.map.link is not None:
            self.map.link.repaint_all()
        else:
            self.map.update()

    # ── landmarks / structures ─────────────────────────────────────────────
    def _toggle(self, key, label, icon_key):
        cb = LayerChip(label, _qicon(icon_key),
                       struct_icons.color(icon_key) if struct_icons.known(icon_key) else theme.TEXT2)
        cb.setChecked(bool(self.map.visible.get(key, False)))
        cb.toggled.connect(lambda on, k=key: self._on_toggle(k, on))
        if key != "__origin":                       # (15/11) its icon's size: the chip's arrow
            cb.size_tag = size_tag(self.map.icon_scale(key))
            cb.sizeRequested.connect(lambda chip, k=key, ik=icon_key, lb=label: self._size_popup(chip, k, ik, lb))
        self.boxes[key] = cb
        return cb

    def _size_popup(self, chip, key, icon_key, label):
        col = struct_icons.color(icon_key) if struct_icons.known(icon_key) else theme.ACCENT
        pop = _SizePopup(self, icon_key, label, self.map.icon_px, self.map.icon_scale(key), col)
        pop.picked.connect(lambda f, k=key, c=chip: self._set_icon_scale(k, f, c))
        pop.adjustSize()
        g = chip.mapToGlobal(chip.rect().bottomRight())
        pop.move(g.x() - pop.width() + 4, g.y() + 4)
        pop.show()

    def _set_icon_scale(self, key, f, chip):
        self.map.set_icon_scale(key, f)
        chip.size_tag = size_tag(f)
        chip.update()
        _save_icon_style(self.map._style)

    def _on_toggle(self, key, on):
        self.map.visible[key] = on
        self.map.update()
        self.changed.emit()

    def _f116_y(self, _v=None):
        lo, hi = self.f116_lo.value(), self.f116_hi.value()
        self.map.ov["f116_y"] = (min(lo, hi), max(lo, hi))
        self.map.update()
        self.changed.emit()

    def _set_all(self, on):
        d = self.map.dim                                  # (18/10) the dimension shown
        for key, cb in self.boxes.items():
            if not key.startswith("__") and cb.isEnabled() and cw.STRUCTURE_DIM.get(key, 0) == d:
                cb.setChecked(on)

    # default biome colours by era (03/10): Cooler & Brighter before 1.18, True
    # Colors from 1.18; a palette chosen by hand is kept for that era
    ERA_PALETTE = {False: "Cooler & Brighter (Zennith)", True: "True Colors (ShowMe7)"}

    def _era(self):
        return self.world.mc >= cw.MC_VERSIONS["Java 1.18"]

    def _apply_era_palette(self):
        era = self._era()
        if era == getattr(self, "_pal_era", None):
            return
        self._pal_era = era
        want = self._era_palette.get(era)
        if want in palette_names() and self.palette.currentText() != want:
            self.palette.setCurrentText(want)

    def _on_biome_y(self):
        mode = {"Top": "top", "Fixed Y": "fixed", "Surface": "surface"}.get(self.by_seg.value(), "top")
        self.by_y_row.setVisible(mode == "fixed")
        self.map.engine.set_biome_y(mode, self.by_y.value())
        self._sync_biome_y()
        self.map.update()

    def _sync_biome_y(self, *_):
        """(q504) Biomes at: 1.18+ Overworld only (before, and in the Nether / End, one biome
        per column); Surface needs the rebuilt libcubiomes."""
        ok = self.world.mc >= cw.MC_VERSIONS["Java 1.18"] and self.map.dim == 0
        self.by_seg.setEnabled(ok)
        self.by_y.setEnabled(ok)
        try:
            surf = hasattr(cw.get_lib()._lib, "ssa_map_surface_biomes")
        except Exception:
            surf = False
        self.by_seg.buttons["Surface"].setEnabled(ok and (surf or self.by_seg.value() == "Surface"))
        note = ""
        if not ok:
            note = ("Biomes have a height from Java 1.18 (Overworld)." if self.map.dim == 0 else
                    "Overworld only.")
        elif self.by_seg.value() == "Surface" and not surf:
            note = "Surface needs the rebuilt libcubiomes (py tools/build_native.py --cubiomes)."
        self.by_note.setText(note)
        self.by_note.setVisible(bool(note) and self.by_seg.value() != "Top")

    def _on_palette(self, name):
        if not hasattr(self, "_era_palette"):
            self._era_palette = dict(self.ERA_PALETTE)
        self._era_palette[self._era()] = name
        self.map.engine.set_palette(name)
        self.map.update()

    def open_biome_palettes(self):
        """(22/10) The biome palette editor; the palette kept there is shown."""
        from .biome_palette_editor import BiomePaletteEditor
        win = self.window()
        dlg = BiomePaletteEditor(self.map.engine, self.world.mc, self.palette.currentText(), win)
        dlg.exec()
        chosen = dlg.chosen
        dlg.deleteLater()
        names = palette_names()
        self.palette.blockSignals(True)
        self.palette.clear(); self.palette.addItems(names)
        keep = chosen if chosen in names else (self.map.engine.palette if self.map.engine.palette in names
                                               else names[0])
        self.palette.setCurrentText(keep)
        self.palette.blockSignals(False)
        if chosen:
            self._on_palette(keep)
        self.map.engine.set_palette(keep, force=True)
        self.map.update()

    def _on_size(self, v):
        self.map.icon_px = int(v)
        self.map.update()
        _save_icon_style(self.map._style)

    def _refresh_availability(self):
        for key, cb in self.boxes.items():
            if key.startswith("__"):
                continue
            ok = self.world.structure_available(key)
            cb.setEnabled(ok)
            if not hasattr(cb, "_tip_on"):                 # (q524) its own tip comes back
                cb._tip_on = cb.toolTip()
            first = _FIRST.get(key)
            cb.setToolTip(cb._tip_on if ok else ("Not shown before Java 1.16." if key in ("desert_well", "lava_lake", "dungeon") else
                                                 "Shown from Java 1.13." if key == "end_gateway" else
                                                 f"Not in the game before Java {first}." if first else
                                                 f"Not generated in {self.world.version_name}"))
            cb.setVisible(ok or self.world.full)           # an old world lists only what it has
        gone = {cb for cb in self.boxes.values() if cb.isHidden()}
        for sb in self._sboxes.values():
            sb.layout().repack(lambda w: w not in gone)
        self._f116_box.setVisible(self.map.dim == 0 and self.world.structure_available("dungeon"))
        modern = self.world.mc >= cw.MC_VERSIONS["Java 1.18"]
        m = self.noise.model()
        # (10/10) "Approx height" also before 1.18 (cubiomes mapApproxHeight:
        # biome depth / scale + surface noise, like cubiomes-viewer's height map)
        # (10/10 bis) "Exact Y" in 1.16 too: the exact 1.16.1 terrain (terrain116)
        v116 = int(self.world.mc) in (19, 20)
        pre_ok = ("Off",) + (("Approx height",) if self.world.mc >= 10 else ()) + (("Exact Y",) if v116 else ())
        for i, name in enumerate(NOISE_CHOICES):
            m.item(i).setEnabled(modern or name in pre_ok)      # (q527) both ways: Approx height stayed
                                                                # greyed after a visit to 1.0 – 1.6
        if not modern and self.noise.currentText() not in pre_ok:
            self.noise.setCurrentText("Off")
        self.noise.setToolTip("" if modern else
                              ("1.16: Approx height and Exact Y (the exact 1.16.1 terrain);\n"
                               "the climate noises exist from Java 1.18." if v116 else
                               "The heights and the climate noises are not made for\n"
                               "worlds before Java 1.7." if self.world.mc < 10 else
                               "Before 1.18: Approx height only (the climate noises\n"
                               "and Exact Y exist from Java 1.18, noise-based generation)."))
        if self.noise.currentText() in CLIMATE:
            self._fill_octaves(self.noise.currentText())

    # ── noise ──────────────────────────────────────────────────────────────
    def _on_noise(self, name):
        noise = None if name == "Off" else name
        self.noise_box.setVisible(noise is not None)
        self.caves.setVisible(noise == "Exact Y")
        self.oct_box.setVisible(noise in CLIMATE)
        if noise in CLIMATE:
            self._fill_octaves(noise)
        self.map.set_overlay(noise=noise, octave=self._octave_spec() if noise in CLIMATE else None)
        if hasattr(self, "dim_seg"):
            self._sync_dim()

    def _fill_octaves(self, noise):
        self.oct_list.blockSignals(True)
        self.oct_list.clear()
        info = self.map.octave_info(noise)
        if info:
            a, b = info
            total = sum(abs(x) for x in a) + sum(abs(x) for x in b) or 1.0
            cum = 0.0
            for i in range(max(len(a), len(b))):
                for stream, amps in (("A", a), ("B", b)):
                    if i < len(amps):
                        cum += abs(amps[i])
                        it = QListWidgetItem(f"{i}{stream}   {abs(amps[i]) / total * 100:4.1f} %"
                                             f"   Σ {cum / total * 100:5.1f} %")
                        it.setToolTip(f"Octave {i}{stream}: {abs(amps[i]) / total * 100:.1f} % of the noise, "
                                      f"{cum / total * 100:.1f} % cumulated")
                        it.setData(Qt.ItemDataRole.UserRole, (i, stream == "B"))
                        self.oct_list.addItem(it)
            # (22/10) the column legend as a tooltip (was a line of text)
            self.oct_list.setToolTip("Octave · share of the final noise · cumulated share Σ\n"
                                     "(A and B are the two Perlin streams of the double noise)")
            self.oct_hint.setText("")
        else:
            self.oct_hint.setText("Octave data needs a newer libcubiomes.")
            self.oct_hint.setVisible(True)
        self.oct_list.setCurrentRow(0)
        self.oct_list.blockSignals(False)
        self._sync_oct_enabled()

    def _sync_oct_enabled(self):
        """(12/12) The list is always usable (it was disabled under « All »: no click, no scrolling);
        under « All » no row is highlighted (none is used)."""
        self.oct_list.setEnabled(True)
        it = self.oct_list.currentItem()
        if self.oct_mode.value() == "All":
            self.oct_list.clearSelection()
        elif it is not None and not it.isSelected():
            it.setSelected(True)

    def _oct_picked(self):
        """(12/12) An octave clicked (or chosen with the keys) under « All »: that octave alone (« Only »)."""
        if self.oct_mode.value() == "All" and self.oct_list.currentItem() is not None:
            self.oct_mode.set_value("Only")
        self._apply_octave()

    def _octave_spec(self):
        mode = self.oct_mode.value()
        it = self.oct_list.currentItem()
        if mode == "All" or it is None:
            return None
        pair, inclb = it.data(Qt.ItemDataRole.UserRole)
        return (int(pair), bool(inclb), mode == "Only")

    def _apply_octave(self):
        self._sync_oct_enabled()
        if self.map.ov["noise"] in CLIMATE:
            self.map.set_overlay(octave=self._octave_spec())

    def _on_arrows(self, on):
        self.arrow_box.setVisible(on)
        self._on_arrow_mode(self.arrow_mode.value(), apply=False)
        self.map.set_overlay(arrows=on)

    def _on_arrow_mode(self, mode, apply=True):
        lattice = mode == "Lattice"
        self.arrow_y.setVisible(lattice)
        self.arrow_hint.hide()                 # (22/10) explanation → tooltip
        self.arrow_mode.setToolTip(
            "Raw Perlin lattice gradient vectors of the selected octave (true 3D: they "
            "change with the Y slice). Hue = direction, brightness = vertical part."
            if lattice else
            "Arrows point uphill in the displayed noise (all octaves, up to one, or only one); "
            "length = slope.")
        if apply:
            self.map.set_overlay(arrow_mode=mode)
