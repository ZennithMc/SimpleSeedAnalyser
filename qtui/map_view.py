"""
qtui/map_view.py — the interactive biome map.

  * drag to pan (with inertia), wheel / pinch to zoom around the cursor with a
    smooth animation, double-click to zoom in, arrows / +/- / Home keys
  * progressive rendering: a coarser cached tile is stretched over any tile that
    is still generating (no holes); tiles are requested centre-first, a ring
    around the view is prefetched, and stale requests are skipped
  * noise overlay (climate noises, octaves, approximate height, exact Y) with
    its own palette and opacity, plus octave gradient arrows (∇ field) or the
    raw Perlin lattice vectors of one octave
  * structures, spawn, strongholds and origin as crisp pixel-art icons
  * live read-out (block, biome, noise value) — right-click menu — Ctrl+G
"""
from __future__ import annotations

import colorsys
import math
import time

from PySide6.QtCore import QElapsedTimer, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter,
                           QPainterPath, QPen, QPixmap, QRegion)
from PySide6.QtWidgets import QInputDialog, QLabel, QMenu, QToolButton, QVBoxLayout, QWidget

import cubiomes_wrap as cw
import noise_palettes as npal
from . import struct_icons

from . import icons, memory, theme
from .map_engine import CLIMATE, SCALES, TILE, MapEngine, octave_arrays

MIN_BPP, MAX_BPP = 1 / 32, 1024.0      # blocks per screen pixel
STRUCT_MAX_BPP = 48.0                  # structures hidden when zoomed out further


def _struct_max():
    """STRUCT_MAX_BPP, or the Settings value (17/10)."""
    try:
        from . import prefs
        return max(4.0, min(256.0, float(prefs.get("struct_max_bpp"))))
    except Exception:
        return STRUCT_MAX_BPP
def _struct_limit(key):
    """(31/10) the zoom (blocks / pixel) up to which `key`'s icons show: its own
    Settings value, else the global one."""
    try:
        from . import prefs
        v = prefs.struct_limits().get(key)
        if v is not None:
            return max(1.0, min(256.0, float(v)))
    except Exception:
        pass
    return _struct_max()


def _struct_max_any():
    """The largest of the limits (the structures are computed up to it)."""
    try:
        from . import prefs
        return max([_struct_max()] + [max(1.0, min(256.0, float(v))) for v in prefs.struct_limits().values()])
    except Exception:
        return _struct_max()


def _pref(key, default):
    """(22/10) a Settings value, or the default if prefs is unavailable."""
    try:
        from . import prefs
        return prefs.get(key)
    except Exception:
        return default


BOX_MAX_BPP = 4.0                      # real footprints of the structures from this zoom
def _jig_mc(mc):
    try:
        import jigsaw
        return jigsaw.MC_FIRST <= int(mc) <= jigsaw.MC_LAST
    except Exception:
        return False


CV_PIECE_TYPES = ("end_city", "fortress", "bastion")   # (18/10) cubiomes-viewer red boxes
CV_BB_MAX_BPP = 2.0                    # cubiomes-viewer: blocks2pix > 0.5
END_SHIP_PIECE = 12                    # cubiomes finders.h End city piece enum (END_SHIP)
FORTRESS_BRIDGE_SPAWNER = 5            # cubiomes finders.h piece enum (BRIDGE_SPAWNER)
JIG_MAX_BPP = 1.0                      # (24/10) village / outpost pieces from this zoom
MS_MAX_BPP = 2.0                       # (29/10) mineshaft corridors from this zoom
PIECES_MAX_BPP = 2.0                   # stronghold pieces from this zoom (03/10)
# (29/10) zoomed out (only icons): the icons of each 4096-block structure block are
# drawn once into a pixmap and blitted (thousands of icons: 180 ms → a few ms a frame)
ICON_CACHE_BPP = 4.01                  # above BOX_MAX_BPP: icons only
# (31/10) drawing order of the structures, deepest first (the rest: 0, the surface)
DRAW_DEPTH = {"ancient_city": -6, "trial_chambers": -5, "mineshaft": -4, "buried_treasure": -3,
              "ocean_ruin": -2, "shipwreck": -2, "monument": -2, "bastion": -1, "fortress": -1}
PLAN_MAX_BPP = 4.0                     # (31/10) village / outpost / camp top views from this zoom
PLAN_HD_BPP = 0.5            # (05/11) ≥ 2 px / block: the plans' block textures
PLAN_CHEST_BPP = 1.0                   # their loot chests from this zoom
CHEST_COL = QColor(255, 201, 40)       # the loot chests (yellow)
ANIM_ICON_BUDGET = 3000      # (31/10) icons drawn one by one while zooming (more: scaled blocks)
ICON_CACHE_BYTES = 256 << 20
PIECE_MARGIN = 160                     # blocks: the farthest piece / box from its start
ARROW_UNIFORM = {"White": "#f2f2f2", "Black": "#111111", "Cyan": "#33e0ff", "Yellow": "#ffe14d"}


def _fmt_blocks(d):
    return (f"{d:,.0f} blocks" if d >= 1.5 else f"{d:.1f} block").replace(",", " ")


def _pil_to_qimage(img) -> QImage:
    img = img.convert("RGBA")
    data = img.tobytes("raw", "RGBA")
    return QImage(data, img.width, img.height, img.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


def _default_noise_palette():
    """Startup noise palette: one of the extended palettes (Eclipse / Nocturne)."""
    import random
    pool = [n for n in getattr(npal, "STOP_BUILTINS", {}) if n in npal.NOISE_PALETTE_NAMES]
    return random.choice(pool) if pool else "Aurora"


class _SelBus(QObject):
    """(18/10) details of the selected structure, back from the helper process"""
    done = Signal(object, object)


class MapView(QWidget):
    hover = Signal(object, object, str)      # block x, block z, biome name ((11/12) any size: no overflow far out)
    status = Signal(str)
    overlayChanged = Signal()
    picked = Signal(dict)                    # area drawn in pick mode (see start_pick)
    pickCancelled = Signal()
    measureChanged = Signal(bool)            # measuring tool on / off
    f116Checked = Signal(object, object)     # (10/10) [(Feat, ok, detail)] | None, error

    MEASURE = True                           # the ruler tool exists on this map
    DIMS_ALLOWED = True                      # (18/10) Nether / End may be shown here
    STRUCT_LEGEND = True                     # the structure legend may be drawn

    def __init__(self, world, parent=None, link=None):
        super().__init__(parent)
        self.world = world
        self.link = link
        self.engine = link.engine if link is not None else MapEngine(world)
        self.cx = 0.0
        self.cz = 0.0
        self.bpp = 8.0
        self.right_inset = 0                     # width covered by the Layers drawer
        self._style = {"icon_px": 22}            # shared with the linked maps
        self.visible = {"__spawn": True, "__strongholds": True, "__origin": True,
                        "village": True, "zombie_village": True, "pillager_outpost": True, "desert_pyramid": True,
                        "jungle_temple": True, "swamp_hut": True, "igloo": True, "mansion": True,
                        # (18/10) Nether / End
                        "fortress": True, "bastion": True, "ruined_portal_nether": True,
                        "end_city": True, "end_gateway": True}
        # noise overlay state
        self.ov = dict(noise=None, octave=None, caves=True, palette=_default_noise_palette(), opacity=1.0,
                       arrows=False, arrow_mode="Gradient", arrow_color="Direction",
                       arrow_density=1.0, arrow_length=1.0, arrow_y=0.0,
                       dim=0)                       # (18/10) 0 overworld, -1 Nether, 1 End
        self._drag = None
        self._vel = (0.0, 0.0)
        self._last_move = None
        self._target_bpp = None
        self._zoom_anchor = None
        self._icon_cache: dict = {}
        self._ui_libs: dict = {}
        self._arrows = None                      # (key, [(wx, wz, dx, dz, t, vy), …], note)
        self._arrow_key = None
        # session overlays: condition zones and result markers (world coords)
        self.zones = []       # dict(shape="circle"/"rect", cx, cz, r | x1, z1, x2, z2, color, label, active)
        self.markers = []     # dict(x, z, label, color[, num, detail])
        self.hit_style = "detailed"   # how numbered markers are drawn: simple / detailed
        self.legend = []      # detailed: dict(num, name, color, where) per active condition
        self.legend_top = 12
        # detailed legend = a switchboard: click a row to show / hide that
        # condition on the map, keep the button down and slide over the rows to
        # switch many at once (99-condition sessions), right-click = only this
        # one, click the title = all / none, wheel = scroll a long list.
        self.legend_hidden = set()            # condition numbers not drawn
        self.legend_scroll = 0                # first row shown
        self._legend_rows = []                # [(QRectF, num)] of the last paint
        self._legend_box = None               # QRectF of the last paint
        self._legend_head = None              # QRectF of the title (all / none)
        self._legend_drag = None              # None or (show?: bool, touched: set)
        self._legend_drag_last = None
        self._pick = None     # None or dict(kind="circle"/"rect"/"point", start=(wx, wz), cur=(wx, wz))
        # measuring tool (ruler): polylines in world coords, kept until cleared
        self.measuring = False
        self.measures = []                    # finished polylines: [[(x, z), …], …]
        self._mcur = []                       # polyline being drawn
        self._mhover = None                   # cursor (world) for the live segment
        self._mpress = None                   # press position (click vs drag)
        self._mdbl = False
        self.pin = None                       # (x, z, label) from "Paste seed + coordinates"
        self._struct_counts = {}              # structures drawn in the last paint (legend)
        if link is not None:
            link.add(self)    # shared layers / view (see map_link.py)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._repaint = QTimer(self, singleShot=True, interval=12, timeout=self.update)
        for sig in (self.engine.tileReady, self.engine.structuresReady, self.engine.landmarksReady):
            sig.connect(self._schedule)
        world.changed.connect(self._on_world)

        self._anim = QTimer(self, interval=15, timeout=self._animate)   # zoom easing + inertia
        self._anim.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock = QElapsedTimer(); self._clock.start()
        self._arrow_timer = QTimer(self, singleShot=True, interval=70, timeout=self._compute_arrows)
        self._hover_timer = QTimer(self, singleShot=True, interval=30, timeout=self._do_readout)
        self._hover_pos = None
        self._build_overlay()
        self._sync_dim_bar()
        theme.signals.changed.connect(self._on_theme)

    @property
    def icon_px(self):
        return self._style["icon_px"]

    @icon_px.setter
    def icon_px(self, v):
        self._style["icon_px"] = int(v)
        if self.link is not None:
            self.link.repaint_all()

    # (15/11) each structure's icon may be bigger or smaller than the others (the
    # arrow of its chip in the Layers panel): a factor per layer key
    _SCALE_OF = {"zombie_village": "village", "igloo_basement": "igloo", "end_city_ship": "end_city",
                 "stronghold": "__strongholds", "spawn": "__spawn"}

    def icon_scale(self, key):
        sc = self._style.get("icon_scale") or {}
        f = sc.get(key)
        if f is None:
            f = sc.get(self._SCALE_OF.get(key, key), 1.0)
        return float(f)

    def icon_size(self, key):
        return max(8, int(round(self.icon_px * self.icon_scale(key))))

    def set_icon_scale(self, key, factor):
        sc = dict(self._style.get("icon_scale") or {})
        if abs(float(factor) - 1.0) < 1e-6:
            sc.pop(key, None)
        else:
            sc[key] = float(factor)
        self._style["icon_scale"] = sc
        if self.link is not None:
            self.link.repaint_all()
        else:
            self.update()

    def _icon_margin(self):
        sc = self._style.get("icon_scale") or {}
        return int(math.ceil(self.icon_px * max([1.0] + [float(v) for v in sc.values()])))

    # ── dimension (18/10) ───────────────────────────────────────────────────
    DIMS = {"Overworld": 0, "Nether": -1, "End": 1}

    @property
    def dim(self) -> int:
        d = self.ov.get("dim", 0)
        return d if d in (-1, 1) else 0

    def set_dim(self, d):
        """Show another dimension (shared by the linked maps). The Nether and
        the End are shown at 1:8 of the Overworld: Overworld → Nether / End
        divides the coordinates by 8, back to the Overworld multiplies them."""
        d = d if d in (-1, 1) else 0
        old = self.dim
        if d == old:
            return
        self._stop_motion()
        if getattr(self, "selected", None) is not None:
            self.select_structure(None)
        # (18/10) the Nether AND the End at 1:8 of the Overworld (Édouard): going
        # there divides by 8, coming back multiplies — Nether ↔ End keeps the
        # numbers (before: the End kept the Nether's ÷ 8 and the Overworld got it)
        scale = {0: 1.0, -1: 0.125, 1: 0.125}
        f = scale[d] / scale[old]
        if f != 1.0:
            self.cx, self.cz = self.cx * f, self.cz * f
        self.ov["dim"] = d
        self._arrows = None
        if self.link is not None:
            for v in self.link.views:
                if v is not self:
                    v._stop_motion()
                    v.cx, v.cz = self.cx, self.cz
                    v._sync_dim_bar()
        self._sync_dim_bar()
        self._view_changed()
        self.overlayChanged.emit()
        if self.link is not None:
            self.link.overlay_changed(self)
        if getattr(self, "_hover_pos", None) is not None and self._readout.isVisible():
            self._hover_timer.start()

    def set_dims_allowed(self, on):
        """A page whose map is the overworld only (Stronghold, Draw): no
        dimension switch, and the shared view goes back to the overworld when
        that page is shown."""
        self.DIMS_ALLOWED = bool(on)
        bar = getattr(self, "_dim_bar", None)
        if bar is not None:
            bar.setVisible(self.DIMS_ALLOWED)

    def _sync_dim_bar(self):
        bar = getattr(self, "_dim_bar", None)
        if bar is not None:
            bar.setVisible(self.DIMS_ALLOWED)
            name = next(k for k, v in self.DIMS.items() if v == self.dim)
            bar.blockSignals(True); bar.set_value(name); bar.blockSignals(False)

    def tp_command(self, x, z, y=None):
        """/tp to (x, z) in the dimension shown (execute in … for the Nether / End)."""
        yy = "~" if y is None else str(y)
        if self.dim == -1:
            return f"/execute in minecraft:the_nether run tp @s {x} {yy} {z}"
        if self.dim == 1:
            return f"/execute in minecraft:the_end run tp @s {x} {yy} {z}"
        return f"/tp @s {x} {yy} {z}"

    # ── floating controls ───────────────────────────────────────────────────
    def _tool(self, name, tip, fn):
        b = QToolButton(self)
        b.setObjectName("MapTool")
        icons.bind(b, name, 18)
        b.setToolTip(tip)
        b.setFixedSize(32, 32)
        b.clicked.connect(fn)
        return b

    def _build_overlay(self):
        box = QWidget(self)
        lay = QVBoxLayout(box); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(6)
        lay.addWidget(self._tool("plus", "Zoom in  (+)", lambda: self.zoom_smooth(1 / 2)))
        lay.addWidget(self._tool("minus", "Zoom out  (−)", lambda: self.zoom_smooth(2)))
        lay.addSpacing(4)
        lay.addWidget(self._tool("home", "Centre on 0, 0  (Home)", lambda: self.center_on(0, 0)))
        # (22/10) « Centre on spawn » removed: the spawn is near 0, 0 (the method stays)
        self._ruler = None
        if self.MEASURE:
            lay.addSpacing(4)
            self._ruler = self._tool("ruler", "Measure distances  (M)\n"
                                     "Click to add points · double-click / Enter / right-click to finish\n"
                                     "Shift: straight line (8 directions) · Backspace: undo a point\n"
                                     "Esc: leave the tool", self.toggle_measure)
            self._ruler.setCheckable(True)
            lay.addWidget(self._ruler)
        box.move(12, 12); box.adjustSize()
        self._controls = box
        # (18/10) Overworld | Nether | End, at the top, right of the tools
        from .widgets import Segmented
        self._dim_bar = Segmented(list(self.DIMS), "Overworld", self)
        self._dim_bar.setObjectName("DimBar")
        self._dim_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._style_dim_bar()
        self._dim_bar.setToolTip("Dimension shown  (Ctrl+1 Overworld · Ctrl+2 Nether · Ctrl+3 End)\n"
                                 "Overworld → Nether / End: coordinates ÷ 8; back to the Overworld: × 8.")
        self._dim_bar.changed.connect(lambda n: self.set_dim(self.DIMS[n]))
        self._dim_bar.adjustSize()
        self._dim_bar.move(56, 12)
        self._readout = QLabel(self)
        self._readout.setObjectName("MapReadout")
        self._readout.setFont(theme.mono_font(9))
        self._readout.hide()

    def _style_dim_bar(self):
        bar = getattr(self, "_dim_bar", None)
        if bar is not None:           # opaque: readable over a busy map
            bar.setStyleSheet(f"QWidget#DimBar {{ background: {theme.BG1}; border-radius: 7px; }}")

    def _on_theme(self):
        self._style_dim_bar()
        icons.refresh(self)
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_readout()

    def showEvent(self, e):
        super().showEvent(e)
        if not self.DIMS_ALLOWED and self.dim != 0:     # (18/10) overworld-only page
            self.set_dim(0)
        # a linked map may have moved / changed layers while this one was hidden
        if self.ov["arrows"] and self.ov["noise"] in CLIMATE and self._arrows is None:
            self._arrow_timer.start()

    def _place_readout(self):
        self._readout.adjustSize()
        self._readout.move(12, self.height() - self._readout.height() - 12)

    # ── coordinates ─────────────────────────────────────────────────────────
    def to_screen(self, x, z):
        return ((x - self.cx) / self.bpp + self.width() / 2,
                (z - self.cz) / self.bpp + self.height() / 2)

    def to_world(self, sx, sy):
        return (self.cx + (sx - self.width() / 2) * self.bpp,
                self.cz + (sy - self.height() / 2) * self.bpp)

    def center_on(self, x, z, bpp=None):
        self._stop_motion()
        self.cx, self.cz = float(x), float(z)
        if bpp is not None:
            self.bpp = max(MIN_BPP, min(MAX_BPP, bpp))
        self._view_changed()

    def center_on_spawn(self):
        sp = self.engine.landmarks.get("spawn")
        if self.dim == 1:                       # the End: the main island
            self.center_on(0, 0)
        elif sp:
            self.center_on(*((sp[0] // 8, sp[1] // 8) if self.dim == -1 else sp))

    def _zoom_to(self, nb, anchor):
        wx, wz = self.to_world(anchor.x(), anchor.y())
        nb = max(MIN_BPP, min(MAX_BPP, nb))
        self.cx = wx - (anchor.x() - self.width() / 2) * nb
        self.cz = wz - (anchor.y() - self.height() / 2) * nb
        self.bpp = nb

    def zoom_by(self, factor, anchor=None):
        self._zoom_to(self.bpp * factor, anchor or QPointF(self.width() / 2, self.height() / 2))
        self._view_changed()

    def zoom_smooth(self, factor, anchor=None):
        """Animated zoom: the target accumulates, the view eases towards it."""
        base = self._target_bpp if self._target_bpp is not None else self.bpp
        self._target_bpp = max(MIN_BPP, min(MAX_BPP, base * factor))
        self._zoom_anchor = anchor or QPointF(self.width() / 2, self.height() / 2)
        if not self._anim.isActive():
            self._clock.restart(); self._anim.start(self._frame_ms())

    def _frame_ms(self):
        """(15/11) the step of the zoom / inertia animations: one per refresh of the
        screen (it was 15 ms = 66 images / s at most, even on a 144 or 360 Hz
        screen). The frames follow as fast as the map draws them, up to the screen."""
        try:
            hz = float(self.screen().refreshRate())
        except Exception:
            hz = 60.0
        return int(max(2, min(15, 1000.0 / max(30.0, hz))))

    def _animate(self):
        dt = min(0.05, self._clock.restart() / 1000.0)
        moving = False
        if self._target_bpp is not None:
            k = 1.0 - math.exp(-dt * 18.0)                # critically damped easing
            lb, lt = math.log(self.bpp), math.log(self._target_bpp)
            if abs(lt - lb) < 0.004:
                self._zoom_to(self._target_bpp, self._zoom_anchor)
                self._target_bpp = None
            else:
                self._zoom_to(math.exp(lb + (lt - lb) * k), self._zoom_anchor)
                moving = True
        vx, vz = self._vel
        if self._drag is None and (abs(vx) > 2 or abs(vz) > 2):   # inertia (px/s)
            self.cx -= vx * dt * self.bpp
            self.cz -= vz * dt * self.bpp
            decay = math.exp(-dt * 5.0)
            self._vel = (vx * decay, vz * decay)
            moving = True
        else:
            self._vel = (0.0, 0.0)
        self._view_changed()
        if not moving:
            self._anim.stop()

    def _stop_motion(self):
        self._target_bpp = None
        self._vel = (0.0, 0.0)
        self._anim.stop()

    def _view_changed(self):
        self.update()
        if self.ov["arrows"] and self.ov["noise"] in CLIMATE:
            self._arrow_timer.start()
        if self.link is not None:
            self.link.moved(self)

    def _schedule(self):
        if not self._repaint.isActive():
            self._repaint.start()

    def _on_world(self):
        self._ui_libs.clear()
        self._arrows = None
        self._view_changed()
        if getattr(self, "_hover_pos", None) is not None and getattr(self, "_readout", None) is not None and self._readout.isVisible():
            self._hover_timer.start()

    def set_overlay(self, **kw):
        self.ov.update(kw)
        self._arrows = None
        self._view_changed()
        # the cursor readout follows a noise / octave / caves change without a
        # mouse move (08/10: it kept the previous noise's value)
        if getattr(self, "_hover_pos", None) is not None and getattr(self, "_readout", None) is not None and self._readout.isVisible():
            self._hover_timer.start()
        self.overlayChanged.emit()
        if self.link is not None:
            self.link.overlay_changed(self)

    # ── painting ────────────────────────────────────────────────────────────
    def _tile_scale(self, noise=False):
        mn = self.engine.min_scale(0 if noise else self.dim)
        if noise and mn > 1 and self.ov.get("noise") in ("Exact Y", "Approx height"):
            mn = 1                         # (10/10 bis) 1:1 tiles: Exact Y 1.16 per block,
                                           # Approx height interpolated between its 1:4 cells
        s = mn
        for k in SCALES:
            if mn <= k <= self.bpp * 2:
                s = k
        return s

    def _round_clip(self):
        """(15/11) the rounded corners as a pixel region (rectangles): an antialiased clip
        PATH made every drawing of the frame (thousands of icons, badges, tiles) go
        through a mask — the map painted 2 to 3 times slower. The border drawn at the
        end smooths the corners."""
        key = (self.width(), self.height())
        if getattr(self, "_clip_key", None) != key:
            from PySide6.QtGui import QRegion
            w, h, r = self.width(), self.height(), 10
            reg = QRegion(r, 0, max(0, w - 2 * r), h) + QRegion(0, r, w, max(0, h - 2 * r))
            for cx, cy in ((r, r), (w - r, r), (r, h - r), (w - r, h - r)):
                reg += QRegion(cx - r, cy - r, 2 * r, 2 * r, QRegion.RegionType.Ellipse)
            self._clip_reg, self._clip_key = reg, key
        return self._clip_reg

    _frame_hook = None                      # (15/11) its drawer: a frame of the map

    def paintEvent(self, _e):
        if self._frame_hook is not None:
            self._frame_hook()
        p = QPainter(self)
        p.setClipRegion(self._round_clip())
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        self.engine.begin_frame()
        # with a noise layer the NOISE is computed first (it used to wait for
        # the biome tiles under it — beta tester, 28/09), and under an opaque
        # one the biomes are not computed at all (only cached ones are drawn)
        seed_view = self.engine.seed_view
        noise_on = bool(self.ov["noise"]) and not seed_view and (
            self.dim == 0 or self._end_height())     # overworld noises; (18/10) End height
        opaque = noise_on and self.ov["opacity"] >= 0.999
        if seed_view:                     # structure-seed view: no biomes (Alt+S)
            p.fillRect(self.rect(), QColor("#161c26" if not theme.IS_LIGHT else "#dfe3ea"))
        elif not self._paint_base_cached(p, noise_on, opaque):
            self._base = None
            p.fillRect(self.rect(), QColor(theme.BG0))
            self._paint_base(p, noise_on, opaque)
        self.engine.end_frame()
        self._paint_grid(p)
        self._paint_origin(p)
        self._paint_arrows(p)
        self._icon_hits = []
        self._icon_hits_w = []
        self._chest_hits = []                 # (31/10) (sx, sy, key, structure x, z, chest)
        self._area_hits = []                  # (31/10) (x0, z0, x1, z1, key, x, z, plan | None)
        self._paint_structures(p)
        self._paint_selected(p)
        self._paint_zones(p)
        self._paint_pin(p)
        self._paint_measures(p)
        self._paint_struct_legend(p)
        self._paint_scale_bar(p)
        if getattr(self, "_pieces_shown", False):
            self._paint_height_legend(p)
        if seed_view:
            self._paint_seed_view_tag(p)
        p.setClipping(False)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.LINE2), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        p.end()
        n = self.engine.pending_count()
        self.status.emit(f"Generating… {n} job{'s' if n > 1 else ''} left" if n else "")

    def _paint_base(self, p, noise_on, opaque):
        """The biomes, and the noise layer over them."""
        self._layer_full = True
        self._paint_layer(p, noise=False, fetch=not opaque, boost=-4 if noise_on else 0)
        if noise_on:
            p.setOpacity(self.ov["opacity"])
            # magnified (< 1 block per pixel): crisp blocks, like cubiomes-viewer
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.bpp >= 1.0)
            self._paint_layer(p, noise=True, boost=2)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            p.setOpacity(1.0)

    _base = None

    def _paint_base_cached(self, p, noise_on, opaque):
        """(15/11) While the map pans at a fixed zoom over places already computed, the
        picture of the tiles (biomes + noise) is kept: the next frame scrolls it by the
        whole device pixels moved and only draws the strips that came into view (the
        tiles were stretched again on the whole screen at every frame). A tile received,
        a zoom, a palette, a layer, the size: drawn again in full. While the zoom
        animates: as before. False = not handled (the caller draws as before)."""
        if self._target_bpp is not None or self.width() < 8 or self.height() < 8:
            return False
        d = max(1.0, self.devicePixelRatioF())
        W, H = int(math.ceil(self.width() * d)), int(math.ceil(self.height() * d))
        ov = self.ov
        key = (self.bpp, self.dim, W, H, d, self.engine.epoch, self.engine.palette, self.engine.tile_ver,
               theme.BG0, opaque, noise_on and (ov.get("noise"), ov.get("octave"), ov.get("caves"),
                                                ov.get("palette"), ov.get("opacity")))
        # the view's top-left corner in device pixels of this zoom, rounded: the picture
        # sits on whole device pixels (at most half a pixel from the exact place)
        X = round((self.cx / self.bpp - self.width() / 2) * d)
        Z = round((self.cz / self.bpp - self.height() / 2) * d)
        cx_, cz_ = self.cx, self.cz
        b = self._base
        try:
            # the centre that puts the corner exactly on (X, Z)
            self.cx = (X / d + self.width() / 2) * self.bpp
            self.cz = (Z / d + self.height() / 2) * self.bpp
            if b is not None and b[1] == key and b[4] and abs(X - b[2]) < W // 2 and abs(Z - b[3]) < H // 2:
                pm = b[0]
                dx, dz = X - b[2], Z - b[3]
                if dx or dz:
                    pm.scroll(-dx, -dz, pm.rect())
                    q = QPainter(pm)
                    q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                    # the strips uncovered (device pixels → the painter's units), 1 px more
                    reg = QRegion()
                    if dx > 0:
                        reg += QRegion(W - dx - 1, 0, dx + 1, H)
                    elif dx < 0:
                        reg += QRegion(0, 0, -dx + 1, H)
                    if dz > 0:
                        reg += QRegion(0, H - dz - 1, W, dz + 1)
                    elif dz < 0:
                        reg += QRegion(0, 0, W, -dz + 1)
                    q.scale(1 / d, 1 / d)
                    q.setClipRegion(reg)
                    q.scale(d, d)
                    q.fillRect(QRectF(0, 0, self.width(), self.height()), QColor(theme.BG0))
                    self._paint_base(q, noise_on, opaque)
                    q.end()
                    self._base = (pm, key, X, Z, self._layer_full)
            else:
                pm = b[0] if b is not None and b[0].width() == W and b[0].height() == H else QPixmap(W, H)
                pm.setDevicePixelRatio(d)
                pm.fill(QColor(theme.BG0))
                q = QPainter(pm)
                q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                self._paint_base(q, noise_on, opaque)
                q.end()
                self._base = (pm, key, X, Z, self._layer_full)
        finally:
            self.cx, self.cz = cx_, cz_
        p.drawPixmap(0, 0, self._base[0])
        return True

    def _visible_tiles(self, s, ring=0):
        span = TILE * s
        x0, z0 = self.to_world(0, 0)
        x1, z1 = self.to_world(self.width(), self.height())
        tx0, tx1 = math.floor(x0 / span) - ring, math.floor(x1 / span) + ring
        tz0, tz1 = math.floor(z0 / span) - ring, math.floor(z1 / span) + ring
        ctx, ctz = self.cx / span, self.cz / span
        tiles = [(tx, tz) for tz in range(tz0, tz1 + 1) for tx in range(tx0, tx1 + 1)]
        tiles.sort(key=lambda t: (t[0] + 0.5 - ctx) ** 2 + (t[1] + 0.5 - ctz) ** 2)
        return tiles, span

    def noise_shown(self):
        """(22/10) a noise / height layer is drawn over the biomes right now."""
        n = self.ov.get("noise")
        return bool(n) and n != "Off" and (self.dim == 0 or self._end_height())

    def _end_height(self):
        """(18/10) « Approx height » in the End = the island surface, like
        cubiomes-viewer's height view there (the climate noises: overworld)."""
        return self.dim == 1 and self.ov.get("noise") == "Approx height"

    def _get(self, noise, s, tx, tz, prio, fetch=True):
        if noise:
            if self._end_height():
                spec = ("End height", None, False)
                return self.engine.noise_tile(spec, self.ov["palette"], s, tx, tz, prio, fetch)
            spec = (self.ov["noise"], self.ov["octave"], self.ov["caves"])
            return self.engine.noise_tile(spec, self.ov["palette"], s, tx, tz, prio, fetch)
        return self.engine.tile(s, tx, tz, prio, fetch, dim=self.dim)

    def _paint_layer(self, p: QPainter, noise: bool, fetch=True, boost=0):
        """fetch=False: draw what is cached, request nothing (biomes under an
        opaque noise layer). boost: priority offset (noise before biomes)."""
        s = self._tile_scale(noise)
        animating = self._anim.isActive()
        tiles, span = self._visible_tiles(s)
        # (31/10) Exact Y (heavy): the tiles nearest the centre first, nothing asked
        # while the zoom animates (the scales it passes through are not wanted)
        exact = noise and self.ov.get("noise") == "Exact Y"
        if exact and animating:
            fetch = False
        for i, (tx, tz) in enumerate(tiles):
            sx, sy = self.to_screen(tx * span, tz * span)
            size = span / self.bpp
            target = QRectF(sx, sy, size + 0.6, size + 0.6)       # +0.6: no seams
            prio = (max(2, 30 - i) if exact else (10 if i < 4 else 6)) + boost
            pm = self._get(noise, s, tx, tz, prio, fetch)
            if pm is not None:
                p.drawPixmap(target, pm, QRectF(pm.rect()))
            else:
                if fetch:
                    self._layer_full = False          # (15/11) a tile still missing: drawn again
                self._paint_fallback(p, noise, s, tx, tz, target)
        if not animating and fetch and not exact:                  # prefetch ring
            ring, _ = self._visible_tiles(s, ring=1)
            seen = set(tiles)
            for (tx, tz) in ring:
                if (tx, tz) not in seen:
                    self._get(noise, s, tx, tz, max(0, boost))

    def _paint_fallback(self, p, noise, s, tx, tz, target):
        """Stretch a coarser cached tile (or finer ones) over a tile still generating."""
        if not noise:                     # quick coarse version of this very tile
            pm = self.engine.preview(s, tx, tz, self.dim)
            if pm is not None:
                p.drawPixmap(target, pm, QRectF(pm.rect()))
                return
        for s2 in SCALES:
            if s2 <= s:
                continue
            ratio = s2 // s
            ptx, ptz = tx // ratio, tz // ratio
            pm = self._get(noise, s2, ptx, ptz, 0, fetch=False)
            if pm is None:
                continue
            sub = pm.width() / ratio
            src = QRectF((tx - ptx * ratio) * sub, (tz - ptz * ratio) * sub, sub, sub)
            p.drawPixmap(target, pm, src)
            return
        # finer tiles (after a zoom out) — draw the four children if cached
        idx = SCALES.index(s)
        if idx > 0:
            s1 = SCALES[idx - 1]
            r = s // s1
            for dz in range(r):
                for dx in range(r):
                    pm = self._get(noise, s1, tx * r + dx, tz * r + dz, 0, fetch=False)
                    if pm is not None:
                        w = target.width() / r
                        p.drawPixmap(QRectF(target.x() + dx * w, target.y() + dz * w, w + 0.6, w + 0.6),
                                     pm, QRectF(pm.rect()))

    # ── coordinate grid (like cubiomes-viewer), 01/10 ─────────────────────────
    GRID_STEPS = (16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768,
                  65536, 131072, 262144, 524288, 1048576)

    def grid_step(self):
        """Spacing in blocks actually drawn, or None (grid off).
        ov['grid_step'] 0 = Auto (lines ≥ ~64 px apart); a fixed step that would
        be too dense when zoomed out is doubled until lines are ≥ 8 px apart."""
        if not self.visible.get("__grid"):
            return None
        want = int(self.ov.get("grid_step", 0) or 0)
        if want <= 0:
            return next((g for g in self.GRID_STEPS if g / self.bpp >= 64), self.GRID_STEPS[-1])
        g = want
        while g / self.bpp < 8 and g < (1 << 26):
            g *= 2
        return g

    def _paint_grid(self, p: QPainter):
        g = self.grid_step()
        if g is None:
            return
        x0, z0 = self.to_world(0, 0)
        x1, z1 = self.to_world(self.width(), self.height())
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        minor = QPen(QColor(255, 255, 255, 46), 1)
        major = QPen(QColor(255, 255, 255, 92), 1)        # every 8 lines (region at chunk step)
        axis = QPen(QColor(255, 255, 255, 150), 1)
        dark = QPen(QColor(0, 0, 0, 60), 1)               # under each line: readable on snow
        big = g * 8
        lab = g / self.bpp >= 56
        xs, zs = [], []
        k = math.floor(x0 / g)
        while k * g <= x1:
            wx = k * g
            sx = round(self.to_screen(wx, 0)[0])
            pen = axis if wx == 0 else (major if wx % big == 0 else minor)
            p.setPen(dark); p.drawLine(sx + 1, 0, sx + 1, self.height())
            p.setPen(pen); p.drawLine(sx, 0, sx, self.height())
            xs.append((sx, wx)); k += 1
        k = math.floor(z0 / g)
        while k * g <= z1:
            wz = k * g
            sy = round(self.to_screen(0, wz)[1])
            pen = axis if wz == 0 else (major if wz % big == 0 else minor)
            p.setPen(dark); p.drawLine(0, sy + 1, self.width(), sy + 1)
            p.setPen(pen); p.drawLine(0, sy, self.width(), sy)
            zs.append((sy, wz)); k += 1
        if lab:                                            # coordinates along the edges
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setFont(theme.mono_font(7))
            fm = p.fontMetrics()
            for sx, wx in xs:
                t = f"{wx:,}".replace(",", " ")
                self._halo_text(p, sx + 3, fm.ascent() + 3, t)
            for sy, wz in zs:
                t = f"{wz:,}".replace(",", " ")
                self._halo_text(p, 3, sy - 3, t)
        p.restore()

    @staticmethod
    def _halo_text(p, x, y, t):
        p.setPen(QColor(0, 0, 0, 170))
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            p.drawText(QPointF(x + dx, y + dy), t)
        p.setPen(QColor(255, 255, 255, 220))
        p.drawText(QPointF(x, y), t)

    def _paint_origin(self, p: QPainter):
        if self.visible.get("__origin"):
            ox, oy = self.to_screen(0, 0)
            if -20 < ox < self.width() + 20 and -20 < oy < self.height() + 20:
                # (19/11) the same icon as its chip in the Layers panel (struct_icons « origin »)
                pm = self._icon("origin")
                h = pm.width() / pm.devicePixelRatio() / 2
                p.drawPixmap(QRectF(ox - h, oy - h, 2 * h, 2 * h), pm, QRectF(pm.rect()))

    def _icon(self, key):
        sz = self.icon_size(key)
        k = (key, sz)
        pm = self._icon_cache.get(k)
        if pm is None:
            pm = struct_icons.pixmap(key, sz, max(2.0, self.devicePixelRatioF()))
            self._icon_cache[k] = pm
        return pm

    def _draw_icon(self, p, key, x, z, ref=None):
        pm = self._icon(key)
        if pm is None:
            return
        sx, sy = self.to_screen(x, z)
        h = self.icon_size(key) / 2
        if key == "spawn":                       # a pin points at the spot with its tip
            sy -= h * 0.85
        if -h <= sx <= self.width() + h and -h <= sy <= self.height() + h:
            p.drawPixmap(int(sx - h), int(sy - h), pm)
            # (18/10) clickable: (screen centre, key, structure position)
            rx, rz = ref if ref is not None else (x, z)
            self.__dict__.setdefault("_icon_hits", []).append(
                (sx, sy, key, int(math.floor(rx)), int(math.floor(rz))))

    # ── (10/10) 1.16 dungeons / lava lakes ─────────────────────────────────
    # (10/10 bis) the real ones (exact terrain), drawn with their icon like the
    # other structures. Each 256-block block costs ~0.3 s of CPU (the terrain is
    # rebuilt), so they show up to F116_MAX_BPP — not to the structures' 48 —
    # nearest blocks first. Lava lakes are common: a little closer.
    F116_MAX_BPP = {"dungeon": 4.0, "lava_lake": 2.0}
    F116_SURF_BPP = 4.0                                   # surface lakes only: rarer
    F116_SEED_BPP = {"dungeon": 0.5, "lava_lake": 2.0}    # Alt+S: the 48-bit attempts (dots)
    F116_ICON_BPP = {"dungeon": 0.25, "lava_lake": 0.75}  # Y labels, lake shapes
    F116_DOT_BPP = F116_MAX_BPP                           # (legend, older callers)

    def f116_yrange(self):
        lo, hi = self.ov.get("f116_y", (-64, 319))
        if (int(lo), int(hi)) == (0, 255):           # (30/10) the old 1.16 « all »
            return -64, 319
        return int(lo), int(hi)

    F116_MODERN_BPP = 2.0      # (30/10) 1.18+ dungeons: Python decoration, ~5 s a block

    def f116_max_bpp(self, key):
        try:                                   # (31/10) Settings → Map, per structure
            from . import prefs
            own = prefs.struct_limits().get(key)
        except Exception:
            own = None
        v = self._f116_max_bpp(key)
        return v if own is None else min(v, float(own))

    def _f116_max_bpp(self, key):
        if self.engine.seed_view:
            return self.F116_SEED_BPP[key]
        if key == "dungeon" and int(self.world.mc) >= 22:
            return self.F116_MODERN_BPP
        if key == "lava_lake" and self.ov.get("f116_surface_only", False):
            return self.F116_SURF_BPP
        return self.F116_MAX_BPP[key]

    def _paint_features116(self, p: QPainter, x0, z0, x1, z1, counts):
        """1.16 dungeons and lava lakes (feature116): icons coloured… by their
        icon, the lake's lava columns, the dungeon room and a Y label zoomed in;
        the layers panel's Y range / « surface only » hide the others. Hover /
        right-click read self._f116_hits."""
        self._f116_hits = []
        if not self.world.structure_available("dungeon"):     # (30/10) 1.16 → 26.3
            return
        from .struct_boxes import grad_rgb
        import feature116 as f116
        unchecked = []
        ylo, yhi = self.f116_yrange()
        B = self.engine.FEAT_BLOCK
        fetch = not self._anim.isActive()
        sv = self.engine.seed_view
        self.engine.f116_centre = (self.cx, self.cz)
        surf_only = self.ov.get("f116_surface_only", False)
        for key in ("lava_lake", "dungeon"):
            if not self.visible.get(key) or self.bpp > self.f116_max_bpp(key) \
                    or not self.world.structure_available(key):
                continue
            icons = (not sv) or self.bpp <= self.F116_ICON_BPP[key]
            labels = self.bpp <= self.F116_ICON_BPP[key]
            confirmed = getattr(self, "f116_checked", {})
            blocks = [(bx, bz) for bz in range(math.floor(z0 / B), math.floor(z1 / B) + 1)
                      for bx in range(math.floor(x0 / B), math.floor(x1 / B) + 1)]
            blocks.sort(key=lambda b: (b[0] * B + B / 2 - self.cx) ** 2 + (b[1] * B + B / 2 - self.cz) ** 2)
            for bx, bz in blocks:
                v = self.engine.features116(key, bx, bz, fetch)
                if not v:
                    continue
                feats, cols = v
                above = cols.get("above", frozenset()) if (sv and self.ov.get("f116_ground", True)) else ()
                only_real = self.ov.get("f116_only_real", True)
                for f in feats:
                    if above and f in above:
                        continue
                    if key == "lava_lake" and surf_only and not f.surface:
                        continue
                    ok = confirmed.get((self.world.seed, f.kind, f.x, f.y, f.z), True if f.real else None)
                    if ok is False and only_real:
                        continue
                    if not (x0 - 16 <= f.x <= x1 + 16 and z0 - 16 <= f.z <= z1 + 16):
                        continue
                    ry = f116.real_y(self.world.seed, f)
                    if ry is not None:
                        if not (ylo <= ry <= yhi):
                            continue
                    elif not f.surface and not (ylo <= f.y <= yhi):
                        continue
                    elif f.surface and (ylo > 0 or yhi < 255):
                        continue
                    fy = f.y if ry is None else ry
                    sx, sy = self.to_screen(f.x + 0.5, f.z + 0.5)
                    r, g, b = grad_rgb(min(1.0, max(0.0, (fy - (-64 if int(self.world.mc) >= 22 else 0))
                                                    / (144.0 if int(self.world.mc) >= 22 else 80.0))))
                    col = QColor(r, g, b)
                    if x0 <= f.x <= x1 and z0 <= f.z <= z1:
                        counts[key] = counts.get(key, 0) + 1
                    if labels and ok is None and int(self.world.mc) in (19, 20):
                        unchecked.append(f)          # (30/10) the 1.16.1 check: 1.16 only
                    self._f116_hits.append((sx, sy, f))
                    if key == "lava_lake" and labels and (not f.surface or f.exact):
                        self._draw_lake_cols(p, f, cols.get((f.ox, f.oz)))
                    if key == "dungeon" and self.bpp <= 0.125:
                        self._draw_room(p, f, col)
                    if not icons:                     # Alt+S zoomed out: the attempts as dots
                        p.save()
                        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                        p.setPen(QPen(QColor(16, 20, 28, 200), 1))
                        p.setBrush(QColor("#ff6a1f") if key == "lava_lake" else col)
                        rr = 3.2 if key == "lava_lake" else 2.4
                        p.drawEllipse(QPointF(sx, sy), rr, rr)
                        p.restore()
                        continue
                    k = key
                    if key == "dungeon" and ok:
                        k = "dungeon_ok"
                    elif key == "lava_lake" and f.surface:
                        k = "lava_lake_surface"
                    if ok is None:                    # a potential / unsure one
                        p.save(); p.setOpacity(0.45)
                        self._draw_icon(p, k, f.x + 0.5, f.z + 0.5)
                        p.restore()
                    else:
                        self._draw_icon(p, k, f.x + 0.5, f.z + 0.5)
                    if not labels or (ok is None and self.ov.get("f116_auto", True)):
                        continue
                    ytxt = ("Y ground" if f.surface and ry is None else f"Y {fy}")
                    txt = ytxt + ("  ✓" if ok else ("  ✗" if ok is False else "  ?"))
                    self._chips.append((QRectF(sx - 1, sy + self.icon_px / 2 + 12, 2, 2), txt,
                                        QColor(120, 220, 160) if ok else
                                        (QColor(150, 156, 168) if ok is None else col)))
        # the unsure ones on screen are checked with Minecraft by themselves (a
        # moment after the map stops moving)
        if unchecked and self.ov.get("f116_auto", True):
            self._f116_auto_list = unchecked
            if not hasattr(self, "_f116_timer"):
                self._f116_timer = QTimer(self); self._f116_timer.setSingleShot(True)
                self._f116_timer.timeout.connect(self._f116_auto)
            if not self._f116_timer.isActive():     # repaints must not push it back
                self._f116_timer.start(600)

    def _draw_lake_cols(self, p: QPainter, f, cols):
        if not cols:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 106, 31, 120))
        for i in range(256):
            if cols[i]:
                a, b = divmod(i, 16)
                sx0, sy0 = self.to_screen(f.ox + a, f.oz + b)
                sx1, sy1 = self.to_screen(f.ox + a + 1, f.oz + b + 1)
                p.drawRect(QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0))
        p.restore()

    def _draw_room(self, p: QPainter, f, col):
        """The dungeon room (walls included) and the spawner block."""
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        c = QColor(col); c.setAlpha(200)
        p.setPen(QPen(c, 1.2, Qt.PenStyle.DashLine))
        fill = QColor(col); fill.setAlpha(30); p.setBrush(fill)
        sx0, sy0 = self.to_screen(f.x - f.sx - 1, f.z - f.sz - 1)
        sx1, sy1 = self.to_screen(f.x + f.sx + 2, f.z + f.sz + 2)
        p.drawRect(QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0))
        p.restore()

    def _f116_auto(self):
        """Send the potential dungeons / lakes on screen to Minecraft (300 at
        most, the nearest to the centre first; each one only once)."""
        import spawn_check as sc
        if self._anim.isActive():
            self._f116_timer.start(600); return
        if not sc.status()[0]:
            return
        pend = self.__dict__.setdefault("_f116_pending", set())
        seed = self.world.seed
        todo = [f for f in getattr(self, "_f116_auto_list", ())
                if (seed, f.kind, f.x, f.y, f.z) not in pend]
        if not todo:
            return
        cx, cy = self.width() / 2, self.height() / 2
        todo.sort(key=lambda f: sum((a - b) ** 2 for a, b in zip(self.to_screen(f.x, f.z), (cx, cy))))
        todo = todo[:300]
        for f in todo:
            pend.add((seed, f.kind, f.x, f.y, f.z))
        self.check_features116(todo, quiet=True)

    def check_features116(self, feats, quiet=False):
        """Ask the real Minecraft 1.16.1 whether these dungeons / lava lakes
        exist; the map then marks them ✓ / ✗ (f116_checked)."""
        import feature116 as f116
        import spawn_check as sc
        ok, why = sc.status()
        if not ok:
            self.status.emit("Minecraft check unavailable: " + str(why))
            return
        if not hasattr(self, "_f116_conn"):
            self._f116_conn = True
            self.f116Checked.connect(self._on_f116_checked)
        seed = self.world.seed
        self.status.emit(f"Minecraft 1.16.1: checking {len(feats)} dungeon(s) / lava lake(s)…")
        self._f116_quiet = quiet
        self._f116_seed = seed
        f116.check(seed, list(feats), lambda r, e, s=seed: self.f116Checked.emit((s, r), e))

    def _on_f116_checked(self, res, err):
        seed, r = res
        if r is None:
            self.status.emit("Minecraft check failed: " + str(err))
            for k in list(getattr(self, "_f116_pending", ())):
                if k[0] == seed:
                    self._f116_pending.discard(k)       # retried on the next paint
            return
        d = self.__dict__.setdefault("f116_checked", {})
        n_ok = 0
        for f, ok, _det in r:
            if ok is None:
                continue
            d[(seed, f.kind, f.x, f.y, f.z)] = bool(ok)
            n_ok += bool(ok)
        n = sum(1 for _f, ok, _d in r if ok is not None)
        if len(r) == 1 and r[0][1] is not None:
            f, ok, det = r[0]
            self.status.emit(f"Minecraft 1.16.1: {f.name.lower()} at {f.x} {f.y} {f.z} — "
                             + ("exists ✓ " if ok else "not generated ✗ ") + f"({det})")
        else:
            self.status.emit(f"Minecraft 1.16.1: {n_ok} of {n} exist (✓ on the map).")
        self.update()

    def feature116_at(self, sx, sy, radius=None):
        """The 1.16 dungeon / lava lake drawn nearest the screen point, or None."""
        r = radius if radius is not None else max(8.0, self.icon_px * 0.6)
        best, bd = None, r * r
        for (fx, fy, f) in getattr(self, "_f116_hits", ()):
            d = (fx - sx) ** 2 + (fy - sy) ** 2
            if d <= bd:
                best, bd = f, d
        return best

    def _cv_pieces(self, key, x, z):
        """(18/10) Pieces (End city, fortress) or the variant box (bastion) of
        the structure at (x, z), cached per world."""
        cache = self.__dict__.setdefault("_cvp_cache", {})
        ck = (self.world.key, key, x, z)
        got = cache.get(ck)
        if got is None:
            lib = self._ui_lib(cw.STRUCTURE_DIM.get(key, 0))
            if key == "bastion":
                got = ("bb", lib.variant_bb(key, x, z))
            else:
                got = ("pieces", lib.struct_pieces(key, x, z))
            if len(cache) > 4000:
                cache.clear()
            cache[ck] = got
        return got

    def _draw_cv_pieces(self, p: QPainter, key, x, z):
        """(18/10) As cubiomes-viewer with its bounding boxes on: the variant box
        in red (QColor(192, 0, 0, 160), the icon then at its centre), every
        piece outlined (QColor(192, 0, 0, 128), 1 px) and the fortress
        spawners. Returns the icon position (block) or None."""
        kind, data = self._cv_pieces(key, x, z)
        if not data:
            return None
        for b_ in ([data] if kind == "bb" else data):              # (31/10) right-click
            self._area_hits.append((b_[0], b_[1], b_[2], b_[3], key, int(x), int(z), None))
        if not self._new_look():                 # (15/11) Settings → Map: the drawings as before
            return self._draw_cv_pieces_classic(p, key, kind, data)
        # (14/11 bis) same boxes as cubiomes-viewer, drawn in the structure's own colour:
        # filled pieces with a bright edge instead of thin dark red lines
        col = self._struct_qcolor(key)
        edge = QColor(col).lighter(135); edge.setAlpha(235)
        fill = QColor(col); fill.setAlpha(64)
        dark = QColor(0, 0, 0, 110)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, self.bpp < 2.0)
        k = 1.0 / self.bpp                                  # pixels per block
        centre = None
        if kind == "bb":
            bx0, bz0, bx1, bz1 = data
            sx0, sy0 = self.to_screen(bx0, bz0)
            r = QRectF(int(sx0), int(sy0), int((bx1 - bx0 + 1) * k), int((bz1 - bz0 + 1) * k))
            rad = min(5.0, r.width() / 6, r.height() / 6)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(dark, 3.4)); p.drawRoundedRect(r, rad, rad)
            p.setBrush(fill)
            p.setPen(QPen(edge, 1.6)); p.drawRoundedRect(r, rad, rad)
            centre = ((bx0 + bx1 + 1) / 2.0, (bz0 + bz1 + 1) / 2.0)
        else:
            p.setPen(QPen(edge, 1.0))
            p.setBrush(fill)
            spawners = []
            for (a0, c0, a1, c1, typ, rot, _y0, _y1) in data:
                px, py = self.to_screen(a0, c0)
                dx, dy = (a1 - a0 + 1) * k, (c1 - c0 + 1) * k
                p.drawRect(QRectF(int(px), int(py), int(dx), int(dy)))
                if key == "fortress" and typ == FORTRESS_BRIDGE_SPAWNER:
                    off = ((0, -1), (1, 0), (0, 1), (-1, 0))[rot & 3]
                    ox = off[0] - (1 if a0 < 0 else 0)
                    oz = off[1] - (1 if c0 < 0 else 0)
                    r = QRectF(int(px), int(py), k, k)
                    r.translate((dx - k) / 2 + k * ox, (dy - k) / 2 + k * oz)
                    spawners.append(r)
            if spawners:                                     # the blaze spawners stand out
                p.setPen(QPen(QColor(40, 20, 0, 220), 1.0))
                p.setBrush(QColor(255, 196, 60, 235))
                for r in spawners:
                    m = max(0.0, (4.0 - r.width()) / 2)      # never smaller than 4 px
                    p.drawRect(r.adjusted(-m, -m, m, m))
        p.restore()
        return centre

    def _draw_cv_pieces_classic(self, p, key, kind, data):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        k = 1.0 / self.bpp                                  # pixels per block
        centre = None
        if kind == "bb":
            bx0, bz0, bx1, bz1 = data
            sx0, sy0 = self.to_screen(bx0, bz0)
            p.setPen(QPen(QColor(192, 0, 0, 160), 1))
            p.drawRect(QRectF(int(sx0), int(sy0), int((bx1 - bx0 + 1) * k), int((bz1 - bz0 + 1) * k)))
            centre = ((bx0 + bx1 + 1) / 2.0, (bz0 + bz1 + 1) / 2.0)
        else:
            pen = QPen(QColor(192, 0, 0, 128)); pen.setCosmetic(True); pen.setWidth(0)
            p.setPen(pen)
            for (a0, c0, a1, c1, typ, rot, _y0, _y1) in data:
                px, py = self.to_screen(a0, c0)
                dx, dy = (a1 - a0 + 1) * k, (c1 - c0 + 1) * k
                p.drawRect(QRectF(int(px), int(py), int(dx), int(dy)))
                if key == "fortress" and typ == FORTRESS_BRIDGE_SPAWNER:
                    off = ((0, -1), (1, 0), (0, 1), (-1, 0))[rot & 3]
                    ox = off[0] - (1 if a0 < 0 else 0)
                    oz = off[1] - (1 if c0 < 0 else 0)
                    r = QRectF(int(px), int(py), k, k)
                    r.translate((dx - k) / 2 + k * ox, (dy - k) / 2 + k * oz)
                    p.drawRect(r)
        p.restore()
        return centre

    @staticmethod
    def _new_look():
        """(15/11) Settings → Map → « New look of the structures »: the plans with their
        coloured rim and clearer colours, the new boxes. Off: everything as before."""
        try:
            from . import prefs
            return bool(prefs.get("plans_enhanced"))
        except Exception:
            return True

    # (15/11) the plans' new look ─ (gamma < 1 lifts the dark ones, saturation)
    _PLAN_TONE = {"ancient_city": (0.60, 1.25), "fortress": (0.52, 1.35), "ruined_portal": (0.68, 1.30),
                  "ruined_portal_nether": (0.68, 1.30), "bastion": (0.78, 1.20), "mineshaft": (0.86, 1.15),
                  "jungle_temple": (0.88, 1.30), "mansion": (0.90, 1.20), "stronghold": (0.92, 1.10),
                  "trail_ruins": (0.85, 1.25), "swamp_hut": (0.90, 1.20)}

    # (15/11) a noisy texture softened (share of a 3 × 3 average), and the light from the top
    # left that gives the flat roofs some volume (± this share across the plan)
    _PLAN_SOFT = {"jungle_temple": 0.70, "trail_ruins": 0.35, "desert_pyramid": 0.30}
    _PLAN_LIGHT = {"mansion": 0.20, "swamp_hut": 0.16, "end_city": 0.12, "monument": 0.10,
                   "jungle_temple": 0.14, "igloo": 0.08, "bastion": 0.10}

    def _plan_enhance(self, key, raw, w, h, s=1):
        """The plan's picture with clearer colours and a rim of the structure's colour
        around its outline (it then stands out on any biome and is colour-coded like its
        icon). raw: RGBA bytes, s: pixels per block. → (bytes, width, height, margin in pixels)"""
        import numpy as np
        a = np.frombuffer(bytes(raw), dtype=np.uint8).reshape(h, w, 4)
        rgb = a[..., :3].astype(np.float32)
        gamma, sat = self._PLAN_TONE.get(key, (1.0, 1.12))
        if gamma != 1.0:
            rgb = 255.0 * (rgb / 255.0) ** gamma
        lum = rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114
        rgb = lum[..., None] + (rgb - lum[..., None]) * sat
        soft = self._PLAN_SOFT.get(key, 0.0)
        if soft and w > 2 and h > 2:             # the average of the solid neighbours only
            m = (a[..., 3] >= 250).astype(np.float32)
            pr = np.pad(rgb * m[..., None], ((s, s), (s, s), (0, 0)))
            pm_ = np.pad(m, ((s, s), (s, s)))
            acc = np.zeros_like(rgb)
            cnt = np.zeros_like(m)
            for dy in (0, s, 2 * s):
                for dx in (0, s, 2 * s):
                    acc += pr[dy:dy + h, dx:dx + w]
                    cnt += pm_[dy:dy + h, dx:dx + w]
            blur = acc / np.maximum(cnt, 1.0)[..., None]
            rgb = np.where(m[..., None] > 0, rgb * (1.0 - soft) + blur * soft, rgb)
        yy, xx = np.mgrid[0:h, 0:w]
        t = (xx / max(1.0, w - 1.0) + yy / max(1.0, h - 1.0)) / 2.0      # 0 top left … 1 bottom right
        rgb = rgb * (1.0 + self._PLAN_LIGHT.get(key, 0.06) * (1.0 - 2.0 * t))[..., None]
        rgb = np.clip(rgb, 0, 255)
        r2 = 2 * s
        r1 = max(1, s)
        pad = r2 + 1
        H, W = h + 2 * pad, w + 2 * pad
        out = np.zeros((H, W, 4), dtype=np.uint8)
        out[pad:pad + h, pad:pad + w, :3] = rgb.astype(np.uint8)
        out[pad:pad + h, pad:pad + w, 3] = a[..., 3]
        solid = np.zeros((H, W), dtype=bool)
        solid[pad:pad + h, pad:pad + w] = a[..., 3] >= 250          # (its sun shadow is not the outline)

        def grow(m, r):                          # square dilation, separable
            g = m.copy()
            for d in range(1, r + 1):
                g[:, d:] |= m[:, :-d]; g[:, :-d] |= m[:, d:]
            v = g.copy()
            for d in range(1, r + 1):
                v[d:, :] |= g[:-d, :]; v[:-d, :] |= g[d:, :]
            return v
        # the rim follows the OUTER outline only: the small gaps inside the structure (between
        # the pieces of a bastion, of trail ruins…) are closed first and keep their own look
        solid = ~grow(~grow(solid, r2), r2)
        near, far = grow(solid, r1), grow(solid, r2)
        c = self._struct_qcolor(key)
        col = (int(c.red() * 0.55 + 115), int(c.green() * 0.55 + 115), int(c.blue() * 0.55 + 115))
        ring2 = far & ~near
        ring1 = near & ~solid
        out[ring2] = (col[0], col[1], col[2], 110)
        out[ring1] = (col[0], col[1], col[2], 245)
        return out.tobytes(), W, H, pad

    def _plan_show(self, key, plan, which, raw, hd):
        """(pixmap, margin in blocks) to draw for this plan: as before, or with the new look"""
        if hd is None:
            pm = self._plan_pixmap(plan, which, raw)
            s = 1
        else:
            pm, s = hd, max(1, round(hd.width() / max(1, plan["w"])))
        if not self._new_look():
            return pm, 0.0
        cache = self.__dict__.setdefault("_plan_new", {})
        k = (id(plan), which, hd is not None)
        got = cache.get(k)
        if got is None or got[0] is not plan:
            try:
                from PySide6.QtGui import QImage
                img = pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
                w, h = img.width(), img.height()
                data = bytes(img.constBits())[: img.bytesPerLine() * h]
                if img.bytesPerLine() != w * 4:
                    data = b"".join(data[y * img.bytesPerLine(): y * img.bytesPerLine() + w * 4] for y in range(h))
                b, W, H, pad = self._plan_enhance(key, data, w, h, s)
                new = QPixmap.fromImage(QImage(b, W, H, W * 4, QImage.Format.Format_RGBA8888).copy())
                got = (plan, new, pad / float(s))
            except Exception:
                got = (plan, pm, 0.0)
            while len(cache) >= memory.plan_count(48):   # (an HD one is a few MB; 15/11 the RAM)
                cache.pop(next(iter(cache)))
            cache[k] = got
        return got[1], got[2]

    _SCOL = {}

    @classmethod
    def _struct_qcolor(cls, key):
        c = cls._SCOL.get(key)
        if c is None:
            from . import struct_icons
            c = cls._SCOL[key] = QColor(struct_icons.color(key)) if struct_icons.known(key) \
                else QColor(255, 110, 60)
        return c

    def _plan_pending(self, key, x, z):
        """(15/11) its top view is being computed right now"""
        eng = self.engine
        return (getattr(eng, "epoch", None), "jig", key, int(x), int(z)) in getattr(eng, "pieces_pending", ())

    def _draw_footprint(self, p: QPainter, key, x, z):
        """Real size of a structure: solid = exact, dashed = approximate."""
        from .struct_boxes import footprint
        fp = footprint(key, x, z, self.world.seed, getattr(self.world, "mc", None))
        if fp is None:
            return
        for one in (fp if isinstance(fp, list) else [fp]):
            self._draw_box(p, *one, key=key)
            self._area_hits.append((one[0], one[1], one[2], one[3], key, int(x), int(z), None))

    _JIG_COL = {"street": (150, 140, 120), "center": (255, 200, 60), "house": (255, 110, 60),
                "deco": (120, 200, 120),
                # (29/10) mineshafts
                "room": (230, 170, 90), "corridor": (180, 130, 70), "crossing": (210, 150, 80),
                "stairs": (160, 120, 90),
                # (30/10) ruined portals
                "portal": (190, 90, 240)}

    # ── (31/10) the top view of a village / outpost / camp (jigsaw_plan) ──
    def _plan_layer(self, plan):
        """(31/10) (image bytes, chests) to show: a mansion's X-ray floor (Layers
        panel: ov « mansion_floor », 0 = the roof) or the plan itself."""
        fl = plan.get("floors")
        if fl:
            f = int(plan.get("sel_floor", 0) or 0)      # (31/10) chosen in its bubble
            if f in fl:
                return fl[f], plan.get("floor_chests", {}).get(f, []), f
            if f:
                return None, [], f                 # no such floor here: nothing
        return plan["rgba"], plan.get("chests", []), 0

    def _plan_pixmap(self, plan, which=0, raw=None):
        cache = self.__dict__.setdefault("_plan_pm", {})
        k = (id(plan), which)
        got = cache.get(k)
        if got is None or got[0] is not plan:
            from PySide6.QtGui import QImage
            img = QImage(raw if raw is not None else plan["rgba"], plan["w"], plan["h"], plan["w"] * 4,
                         QImage.Format.Format_RGBA8888).copy()
            if len(cache) > memory.plan_count(300):
                cache.clear()
            got = cache[k] = (plan, QPixmap.fromImage(img))
        return got[1]

    def _plan_hd(self, plan):
        """(05/11) the plan's HD pixmap (jigsaw_plan.hd_image), the last 40 kept."""
        if "nm" not in plan and "pc" not in plan:
            return None
        cache = self.__dict__.setdefault("_plan_hd_pm", {})
        got = cache.get(id(plan))
        if got is not None and got[0] is plan:
            return got[1]
        try:
            import jigsaw_plan
            r = jigsaw_plan.hd_image(plan)
        except Exception:
            r = None
        if r is None:
            plan.pop("nm", None)
            plan.pop("pc", None)
            return None
        from PySide6.QtGui import QImage
        img = QImage(r[0], r[1], r[2], r[1] * 4, QImage.Format.Format_RGBA8888).copy()
        while len(cache) >= memory.plan_count(40):
            cache.pop(next(iter(cache)))
        cache[id(plan)] = (plan, QPixmap.fromImage(img))
        return cache[id(plan)][1]

    def _draw_plan(self, p: QPainter, key, x, z, plan):
        x0, z0, w, h = plan["x0"], plan["z0"], plan["w"], plan["h"]
        sx0, sy0 = self.to_screen(x0, z0)
        sx1, sy1 = self.to_screen(x0 + w, z0 + h)
        if sx1 < 0 or sy1 < 0 or sx0 > self.width() or sy0 > self.height():
            return
        raw, chests, which = self._plan_layer(plan)
        if raw is None:
            return
        hd = self._plan_hd(plan) if self.bpp <= PLAN_HD_BPP and which == 0 else None
        self._area_hits.append((x0, z0, x0 + w - 1, z0 + h - 1, key, int(x), int(z), (plan, raw)))
        p.save()
        pm, mg = self._plan_show(key, plan, which, raw, hd)   # (15/11) as before, or with the new look
        e = mg / self.bpp                 # its rim goes a little beyond the plan
        # (05/11) zoomed in: the blocks' textures (4 px / block)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,
                        self.bpp > (1.0 / 4 if hd is not None else 1.0))
        p.drawPixmap(QRectF(sx0 - e, sy0 - e, sx1 - sx0 + 2 * e, sy1 - sy0 + 2 * e), pm,
                     QRectF(0, 0, pm.width(), pm.height()))
        if self.bpp <= PLAN_CHEST_BPP and chests:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            s = 1.0 / self.bpp
            dark = QColor(24, 18, 4, 230)
            for ch in chests:
                cx_, cy_ = self.to_screen(ch[0], ch[2])
                if s >= 5:                         # zoomed in: the chest block itself
                    p.setPen(QPen(dark, max(1.0, s / 8)))
                    p.setBrush(CHEST_COL)
                    r = QRectF(cx_ + s * 0.08, cy_ + s * 0.08, s * 0.84, s * 0.84)
                    p.drawRoundedRect(r, s * 0.15, s * 0.15)
                    p.setPen(QPen(dark, max(1.0, s / 10)))
                    p.drawLine(QPointF(r.left(), r.top() + r.height() * 0.42),
                               QPointF(r.right(), r.top() + r.height() * 0.42))
                    hx, hy = cx_ + s / 2, cy_ + s / 2
                else:                              # a yellow dot with a soft halo
                    hx, hy = cx_ + s / 2, cy_ + s / 2
                    rr = max(2.3, min(3.6, 1.1 * s))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(255, 201, 40, 70))
                    p.drawEllipse(QPointF(hx, hy), rr + 2.6, rr + 2.6)
                    p.setPen(QPen(dark, 1.1))
                    p.setBrush(CHEST_COL)
                    p.drawEllipse(QPointF(hx, hy), rr, rr)
                self._chest_hits.append((hx, hy, key, x, z, ch))
        p.restore()

    def chest_hit_at(self, sx, sy):
        best, bd = None, max(7.0, 0.6 / self.bpp) ** 2
        for h in getattr(self, "_chest_hits", ()):
            d = (h[0] - sx) ** 2 + (h[1] - sy) ** 2
            if d <= bd:
                best, bd = h, d
        return best

    def open_chest(self, hit):
        """The loot window of the chest's structure, scrolled to that chest."""
        _sx, _sy, key, x, z, ch = hit
        seed, mc, _large = self.world.key
        from . import struct_icons
        from .loot_dialog import LootDialog
        from .struct_bubble import loot_key
        lk = loot_key(key) or key
        d = LootDialog(lk, seed, mc, x, z, f"{struct_icons.label(key)}  X {x}  Z {z}", self.window(),
                       focus=(ch[0], ch[1], ch[2]))
        d.show()

    @staticmethod
    def chest_label(table):
        n = str(table).split("/")[-1].replace("village_", "").replace("bastion_", "bastion ")
        n = n.replace("_", " ").replace("bastion other", "bastion").replace("ancient city ice box", "ice box")
        if n == "abandoned mineshaft":
            return "Minecart chest"
        if n == "nether bridge":
            return "Fortress chest"
        if n == "woodland mansion":
            return "Mansion chest"
        return n[:1].upper() + n[1:] + " chest"

    def _draw_jigsaw(self, p: QPainter, boxes):
        """(24/10) the exact pieces of a village / pillager outpost (jigsaw.py),
        (29/10) of a mineshaft. Drawn once per zoom into a pixmap (a mineshaft:
        ~90 pieces, dozens on screen), blitted while panning."""
        if not boxes:
            return
        if self._anim.isActive():
            return self._draw_jigsaw_(p, boxes)
        x0 = min(b[0] for b in boxes); z0 = min(b[1] for b in boxes)
        x1 = max(b[2] for b in boxes) + 1; z1 = max(b[3] for b in boxes) + 1
        sx0, sy0 = self.to_screen(x0, z0)
        sx1, sy1 = self.to_screen(x1, z1)
        if sx1 < 0 or sy1 < 0 or sx0 > self.width() or sy0 > self.height():
            return
        wpx, hpx = (x1 - x0) / self.bpp + 4, (z1 - z0) / self.bpp + 4
        if wpx > 1600 or hpx > 1600:
            return self._draw_jigsaw_(p, boxes)
        cache = self.__dict__.setdefault("_jig_pm", {})
        dpr = max(1.0, self.devicePixelRatioF())
        k = (id(boxes), len(boxes), x0, z0, self.bpp, dpr, self._new_look())
        pm = cache.get(k)
        if pm is None:
            pm = QPixmap(int(wpx * dpr) + 1, int(hpx * dpr) + 1)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            cx_, cz_ = self.cx, self.cz
            # draw as if the view's corner were (x0, z0) - 2 px
            self.cx = x0 - 2 * self.bpp + self.width() / 2 * self.bpp
            self.cz = z0 - 2 * self.bpp + self.height() / 2 * self.bpp
            try:
                self._draw_jigsaw_(q, boxes, clip=False)
            finally:
                self.cx, self.cz = cx_, cz_
            q.end()
            if len(cache) > memory.plan_count(400):
                cache.clear()
            cache[k] = pm
        p.drawPixmap(int(round(sx0)) - 2, int(round(sy0)) - 2, pm)

    def _draw_jigsaw_(self, p: QPainter, boxes, clip=True):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        new = self._new_look()
        for (bx0, bz0, bx1, bz1, kind, _y0, _y1) in boxes:
            sx0, sy0 = self.to_screen(bx0, bz0)
            sx1, sy1 = self.to_screen(bx1 + 1, bz1 + 1)
            if clip and (sx1 < 0 or sy1 < 0 or sx0 > self.width() or sy0 > self.height()):
                continue
            r, g, b = self._JIG_COL.get(kind, (255, 110, 60))
            if not new:                                # (15/11) as before
                col = QColor(r, g, b, 200 if kind != "street" else 150)
                p.setPen(QPen(col, 1.0 if kind == "street" else 1.4))
                p.setBrush(QColor(r, g, b, 60 if kind != "street" else 45))
            elif kind in ("street", "corridor"):       # (14/11 bis) paths: a plain band, no outline
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(r, g, b, 120))
            else:                                      # buildings / rooms: filled, a crisp darker edge
                p.setPen(QPen(QColor(int(r * 0.45), int(g * 0.45), int(b * 0.45), 235), 1.0))
                p.setBrush(QColor(r, g, b, 150))
            p.drawRect(QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0))
        p.restore()

    _BOX_PENS = {}

    def _draw_box(self, p: QPainter, bx0, bz0, bx1, bz1, exact, key=None):
        """(14/11 bis) in the structure's colour, over a dark edge that keeps it readable on
        any biome. Exact footprint: a soft filled frame. Approximate: only its four corners
        (« about here, about this size ») instead of a dashed rectangle."""
        sx0, sy0 = self.to_screen(bx0, bz0)
        sx1, sy1 = self.to_screen(bx1 + 1, bz1 + 1)
        if sx1 < 0 or sy1 < 0 or sx0 > self.width() or sy0 > self.height():
            return
        if sx1 - sx0 < 3 and sy1 - sy0 < 3:          # (29/10) under the icon anyway
            return
        if not self._new_look():                     # (15/11) as before: orange, dashed when approximate
            st = self._BOX_PENS.get(bool(exact))
            if st is None:
                col = QColor(255, 110, 60, 230 if exact else 170)
                pen = QPen(col, 1.6 if exact else 1.2)
                if not exact:
                    pen.setStyle(Qt.PenStyle.DashLine)
                fill = QColor(col); fill.setAlpha(28 if exact else 14)
                st = self._BOX_PENS[bool(exact)] = (pen, fill)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setPen(st[0])
            p.setBrush(st[1])
            self._box_state = None
            p.drawRect(QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0))
            return
        st = self._BOX_PENS.get((key, bool(exact)))
        if st is None:
            base = self._struct_qcolor(key)            # towards white: readable on a biome of its own colour
            col = QColor(int(base.red() * 0.6 + 102), int(base.green() * 0.6 + 102), int(base.blue() * 0.6 + 102))
            col.setAlpha(245 if exact else 235)
            fill = QColor(col); fill.setAlpha(44 if exact else 0)
            dark = QPen(QColor(0, 0, 0, 120), 3.6)
            pen = QPen(col, 1.7)
            for q in (dark, pen):
                q.setCapStyle(Qt.PenCapStyle.RoundCap)
                q.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            st = self._BOX_PENS[(key, bool(exact))] = (pen, fill, dark)
        self._box_state = None                         # (pens are set here for every box)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0)
        if exact:
            rad = min(4.0, r.width() / 5, r.height() / 5)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(st[2]); p.drawRoundedRect(r, rad, rad)
            p.setBrush(st[1])
            p.setPen(st[0]); p.drawRoundedRect(r, rad, rad)
            return
        n = max(4.0, min(16.0, min(r.width(), r.height()) * 0.24))
        corners = []
        for cx, cy, dx, dy in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                               (r.right(), r.bottom(), -1, -1), (r.left(), r.bottom(), 1, -1)):
            corners.append([QPointF(cx + dx * n, cy), QPointF(cx, cy), QPointF(cx, cy + dy * n)])
        p.setBrush(Qt.BrushStyle.NoBrush)
        for pen in (st[2], st[0]):
            p.setPen(pen)
            for c in corners:
                p.drawPolyline(c)

    # (18/10) the special piece of each kind: stronghold portal room, End ship
    _PIECE_KINDS = {
        "stronghold": dict(special=None, col=(63, 214, 160), label="Portal Y"),
        "end_city": dict(special=END_SHIP_PIECE, col=(206, 150, 255), label="Ship Y"),
    }

    def _piece_legend(self, pieces, kind="stronghold", chips=False):
        """The height legend (max Y, portal room / ship) of the stronghold / End
        city nearest to the centre; pieces: (x0, y0, z0, x1, y1, z1, type)."""
        import stronghold_eyes as se
        special = se.PORTAL_ROOM if kind == "stronghold" else self._PIECE_KINDS[kind]["special"]
        # (19/11) over a plan in the new look the pieces are not coloured by height:
        # no height legend (its gradient was the old colours), only the labels
        plan_new = chips and self._new_look()
        d = min(abs(q[0] - self.cx) + abs(q[2] - self.cz) for q in pieces)
        if not plan_new and d < getattr(self, "_legend_d", 1e18):
            self._legend_d = d
            self._legend_range = (min(q[4] for q in pieces), max(q[4] for q in pieces))
            self._legend_kind = kind
            pr = next((q for q in pieces if q[6] == special), None)
            self._legend_portal = ((pr[4], pr[1] + 3) if kind == "stronghold" else (pr[4], pr[1])) \
                if pr else None
        if not plan_new:
            self._pieces_shown = True
        if chips:                         # (05/11) over a plan: the same labels
            from .struct_boxes import grad_rgb
            spec = self._PIECE_KINDS[kind]
            ylo = min(q[4] for q in pieces); span = max(1, max(q[4] for q in pieces) - ylo)
            top = max(pieces, key=lambda q: q[4])
            pr = next((q for q in pieces if q[6] == special), None)
            if pr is not None:
                same = top is pr or pr[4] == top[4] and (top[0], top[2]) == (pr[0], pr[2])
                self._chips.append((self._srect(pr[0], pr[2], pr[3], pr[5]),
                                    f"{spec['label']} {pr[4]}" + (" = max" if same else ""),
                                    QColor(*spec["col"])))
            if pr is None or top is not pr:
                self._chips.append((self._srect(top[0], top[2], top[3], top[5]), f"max Y {top[4]}",
                                    QColor(214, 222, 234) if plan_new else
                                    QColor(*grad_rgb((top[4] - ylo) / span))))

    def _draw_pieces(self, p: QPainter, pieces, kind="stronghold"):
        """Every piece of a stronghold / an End city (18/10) (like
        cubiomes-viewer), coloured by its height; the portal room / the ship
        stands out (thick outline)."""
        from .struct_boxes import grad_rgb
        import stronghold_eyes as se
        spec = self._PIECE_KINDS[kind]
        special = se.PORTAL_ROOM if kind == "stronghold" else spec["special"]
        scol = QColor(*spec["col"])
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        ylo = min(q[4] for q in pieces); yhi = max(q[4] for q in pieces)
        span = max(1, yhi - ylo)

        def height_rgb(y):
            return grad_rgb((y - ylo) / span)
        self._piece_legend(pieces, kind)
        top_piece = max(pieces, key=lambda q: q[4])
        portal = None
        for pc in sorted(pieces, key=lambda q: q[4]):          # higher pieces on top
            x0, y0, z0, x1, y1, z1, t = pc
            if t == special:
                portal = pc
                continue
            sx0, sy0 = self.to_screen(x0, z0)
            sx1, sy1 = self.to_screen(x1 + 1, z1 + 1)
            r, g, b = height_rgb(y1)
            if self._new_look():
                p.setPen(QPen(QColor(int(r * 0.5), int(g * 0.5), int(b * 0.5), 240), 1))   # (14/11 bis) filled
                p.setBrush(QColor(r, g, b, 135))
            else:                                      # (15/11) as before
                p.setPen(QPen(QColor(r, g, b, 235), 1))
                p.setBrush(QColor(r, g, b, 60))
            p.drawRect(QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0))
        if portal is not None:
            x0, y0, z0, x1, y1, z1, t = portal
            sx0, sy0 = self.to_screen(x0, z0)
            sx1, sy1 = self.to_screen(x1 + 1, z1 + 1)
            rect = QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0)
            p.setPen(QPen(QColor(255, 255, 255, 240), 3))
            fb_ = QColor(scol); fb_.setAlpha(150)
            p.setBrush(fb_)
            p.drawRect(rect)
            r, g, b = height_rgb(y1)
            p.setPen(QPen(QColor(r, g, b), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect.adjusted(3, 3, -3, -3))
        # labels: the portal room top (under the room) and the highest point of the
        # stronghold (on its highest piece) — merged when they are the same piece
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tx0, _, tz0, tx1, ty1, tz1, _t = top_piece
        if portal is not None:
            x0, y0, z0, x1, y1, z1, t = portal
            same = top_piece is portal or y1 == ty1 and (tx0, tz0) == (x0, z0)
            txt = f"{spec['label']} {y1}" + (" = max" if same else "")
            self._chips.append((self._srect(x0, z0, x1, z1), txt, QColor(scol)))
        if portal is None or not (top_piece is portal):
            r, g, b = height_rgb(ty1)
            self._chips.append((self._srect(tx0, tz0, tx1, tz1), f"max Y {ty1}", QColor(r, g, b)))
        p.restore()

    def _paint_chips(self, p: QPainter):
        if self._chips:
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            for (rect, txt, col) in self._chips:
                self._chip(p, rect, txt, col)
            p.restore()

    def _srect(self, x0, z0, x1, z1):
        sx0, sy0 = self.to_screen(x0, z0)
        sx1, sy1 = self.to_screen(x1 + 1, z1 + 1)
        return QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0)

    def _chip(self, p: QPainter, room: QRectF, text, col):
        """A small rounded label inside the room (just above it while the room is
        still too small on screen to hold it)."""
        f = QFont(theme.ui_font(7)); f.setBold(True); p.setFont(f)
        w = p.fontMetrics().horizontalAdvance(text) + 10
        cx, cy = room.center().x(), room.center().y()
        if w > room.width() + 6 or room.height() < 18:
            cy = room.top() - 10
        r = QRectF(cx - w / 2, cy - 8, w, 16)
        if r.right() < 0 or r.left() > self.width() or r.bottom() < 0 or r.top() > self.height():
            return
        bg = QColor(16, 20, 28, 225)
        p.setPen(QPen(col, 1.4)); p.setBrush(bg)
        p.drawRoundedRect(r, 8, 8)
        p.setPen(col.lighter(125))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_height_legend(self, p: QPainter):
        """Height colours of the stronghold pieces (bottom left): from the lowest
        to the highest piece top of the stronghold nearest the centre."""
        from .struct_boxes import grad_rgb
        from PySide6.QtGui import QLinearGradient
        lo, hi = getattr(self, "_legend_range", (0, 1))
        portal = getattr(self, "_legend_portal", None)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = 230.0, 10.0
        x, y = 14.0, self.height() - 80.0
        bg = QColor(theme.BG1 or "#1b1f27"); bg.setAlpha(225)
        p.setPen(QPen(QColor(theme.LINE2), 1)); p.setBrush(bg)
        p.drawRoundedRect(QRectF(x - 8, y - 20, w + 46, 82), 8, 8)
        g = QLinearGradient(x, 0, x + w, 0)
        for k in range(11):
            g.setColorAt(k / 10, QColor(*grad_rgb(k / 10)))
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(g)
        p.drawRoundedRect(QRectF(x, y, w, h), 3, 3)
        f = QFont(theme.ui_font(7.5)); p.setFont(f)
        p.setPen(QColor(theme.TEXT2 or theme.TEXT))
        kind = getattr(self, "_legend_kind", "stronghold")
        name = "End city" if kind == "end_city" else "Stronghold"
        p.drawText(QPointF(x, y - 6), f"{name} pieces: top Y, lowest → highest")
        p.drawText(QRectF(x, y + h + 1, 60, 12), Qt.AlignmentFlag.AlignLeft, f"Y {lo}")
        p.drawText(QRectF(x + w - 60, y + h + 1, 60, 12), Qt.AlignmentFlag.AlignRight, f"Y {hi}")
        # the two heights that matter (stronghold nearest the centre)
        fb = QFont(theme.ui_font(8.5)); fb.setBold(True); p.setFont(fb)
        p.setPen(QColor(*grad_rgb(1.0)))
        p.drawText(QPointF(x, y + h + 30), f"▲ {name} max Y {hi}")
        if portal is not None:
            p.setPen(QColor(*self._PIECE_KINDS[kind]["col"]))
            p.drawText(QPointF(x, y + h + 46),
                       f"▣ Portal room top Y {portal[0]}   ·   frames Y {portal[1]}"
                       if kind == "stronghold" else
                       f"▣ Ship: Y {portal[1]} → {portal[0]}  (elytra on board)")
        p.restore()

    def _paint_seed_view_tag(self, p: QPainter):
        """'Structure seed' chip (top left) while biomes are ignored."""
        from PySide6.QtGui import QFont
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = QFont(theme.ui_font(9)); f.setBold(True); p.setFont(f)
        txt = "Structure seed · potential positions, biomes ignored   Alt+S"
        w = p.fontMetrics().horizontalAdvance(txt) + 22
        r = QRectF((self.width() - w) / 2, 10, w, 26)      # top centre (buttons on the left)
        bg = QColor(theme.BG1 or "#1b1f27"); bg.setAlpha(235)
        p.setPen(QPen(QColor(theme.ACCENT), 1.2)); p.setBrush(bg)
        p.drawRoundedRect(r, 13, 13)
        p.setPen(QColor(theme.TEXT))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        p.restore()

    def _block_icons(self, key, bx, bz, fetch, show_z):
        """[(x, z, icon key)] of one structure type in one structure block, or
        None while it is computed."""
        pts = self.engine.structures(key, bx, bz, fetch)
        if pts is None:
            return None, None
        zset = self.engine.abandoned(bx, bz) if key == "village" and pts else ()
        bset = self.engine.with_basement(bx, bz) if key == "igloo" and pts else ()
        sset = self.engine.with_ship(bx, bz) if key == "end_city" and pts else ()
        out = []
        for (x, z) in pts:
            k = key
            if sset and (x, z) in sset:
                k = "end_city_ship"
            elif zset and (x, z) in zset:
                k = "zombie_village"
                if not show_z:
                    continue
            elif key == "village" and not self.visible.get("village"):
                continue
            elif bset and (x, z) in bset:
                k = "igloo_basement"
            out.append((x, z, k))
        return out, (id(pts), id(zset), id(bset), id(sset))

    def _paint_icon_blocks(self, p, x0, z0, x1, z1, counts, fetch, show_z, dim_types):
        """(29/10) zoomed out: the icons of each structure block drawn once into a
        pixmap (per zoom / icon size / layers / data), then blitted; while the zoom
        animates, the last pixmap of the block is drawn scaled.
        (15/11) far out, n x n blocks share one pixmap (a block was ~85 px wide at
        1:48: 300 small pictures per frame, each with its margin), and the state of
        each block is remembered until one of its results arrives."""
        B = self.engine.STRUCT_BLOCK
        eng = self.engine                     # (15/11) shared by the linked maps (one budget)
        cache = eng.__dict__.setdefault("_iblk", {})
        last = eng.__dict__.setdefault("_iblk_last", {})
        keys = [k for k, on in self.visible.items()
                if on and not k.startswith("__") and k in dim_types and self.world.structure_available(k)]
        dpr = max(1.0, self.devicePixelRatioF())
        m = self._icon_margin()                            # pixel margin around the block
        animating = self._anim.isActive()
        if not animating or getattr(self, "_iblk_nbpp", None) is None:
            self._iblk_nbpp = self.bpp                     # the grouping changes only at rest
        n = 1
        while n < 16 and n * B / self._iblk_nbpp < 240:
            n *= 2
        S = B * n
        base = (self.world.key, self.dim, self.engine.seed_view, self.icon_px, dpr, tuple(keys), show_z,
                tuple(sorted((self._style.get("icon_scale") or {}).items())))
        memo = self.__dict__.setdefault("_iblk_sig", {})
        if getattr(self, "_iblk_sig_base", None) != (base, self.engine.epoch):
            memo.clear()
            self._iblk_sig_base = (base, self.engine.epoch)
        ver = self.engine.block_ver
        budget = [ANIM_ICON_BUDGET]
        used = 0
        icpm = {}
        for sbz in range(math.floor(z0 / S), math.floor(z1 / S) + 1):
            for sbx in range(math.floor(x0 / S), math.floor(x1 / S) + 1):
                sigs = []
                for bz in range(sbz * n, sbz * n + n):
                    for bx in range(sbx * n, sbx * n + n):
                        inside = x0 - B < bx * B <= x1 and z0 - B < bz * B <= z1
                        want = fetch and inside
                        v = ver.get((bx, bz), 0)
                        mm = memo.get((bx, bz))
                        if mm is not None and mm[0] == v and (mm[1] or not want):
                            sigs.append(mm[2])
                            continue
                        sig = []
                        for key in keys:
                            pts = self.engine.structures(key, bx, bz, want)
                            if pts is None:
                                sig.append(None)
                                continue
                            sig.append((id(pts), len(pts),
                                        id(self.engine.abandoned(bx, bz)) if key == "village" else 0,
                                        id(self.engine.with_basement(bx, bz)) if key == "igloo" else 0,
                                        id(self.engine.with_ship(bx, bz)) if key == "end_city" else 0))
                        sig = tuple(sig)
                        memo[(bx, bz)] = (v, want, sig)
                        sigs.append(sig)
                if len(memo) > 20000:
                    memo.clear()
                bsig = (sbx, sbz, n) + base + (tuple(sigs),)
                ck = bsig + (self.bpp,)
                ent = cache.pop(ck, None)
                if ent is not None:
                    cache[ck] = ent                        # the most recent last (dropped last)
                if ent is None and animating:
                    lk = last.get(bsig)
                    ent = cache.get(lk) if lk is not None else None
                if ent is None:
                    lists = []
                    for bz in range(sbz * n, sbz * n + n):
                        for bx in range(sbx * n, sbx * n + n):
                            lists += [self._block_icons(key, bx, bz, False, show_z)[0] or [] for key in keys]
                    ent = self._build_icon_block(sbx * S, sbz * S, S, lists, m, dpr)
                    cache[ck] = ent
                    last[bsig] = ck
                    eng._iblk_bytes = getattr(eng, "_iblk_bytes", 0) + ent[3]
                    # never below what two frames need (a fine zoom on a HiDPI screen)
                    lim = max(ICON_CACHE_BYTES, 2 * getattr(self, "_iblk_frame", 0))
                    while eng._iblk_bytes > lim and len(cache) > 1:
                        old = next(iter(cache))
                        eng._iblk_bytes -= cache.pop(old)[3]
                    if len(last) > 4 * len(cache) + 2000:
                        for lk in [lk for lk, ck_ in last.items() if ck_ not in cache]:
                            del last[lk]
                pm, ebpp, hits, _nb, tot = ent
                used += ent[3]
                sc = ebpp / self.bpp
                sx, sy = self.to_screen(sbx * S, sbz * S)
                if sc == 1.0:
                    p.drawPixmap(int(round(sx)) - m, int(round(sy)) - m, pm)
                elif len(hits) <= budget[0]:
                    # (31/10) while the zoom animates: each icon at its own size (a
                    # scaled block made them grow / shrink until the zoom stopped)
                    # (15/11) the loop without calls (thousands of icons per frame)
                    budget[0] -= len(hits)
                    h = self._icon_margin() / 2                       # the biggest half size
                    ib = 1.0 / self.bpp
                    ox = self.width() / 2 - self.cx * ib               # = to_screen(x)
                    oy = self.height() / 2 - self.cz * ib
                    xmax, ymax = self.width() + h, self.height() + h
                    dp = p.drawPixmap
                    for (wx, wz, k, _rx, _rz) in hits:
                        ix = wx * ib + ox
                        if -h <= ix <= xmax:
                            iy = wz * ib + oy
                            if -h <= iy <= ymax:
                                got = icpm.get(k)
                                if got is None:
                                    got = icpm[k] = (self._icon(k), self.icon_size(k) / 2)
                                ic, hk = got
                                if ic is not None:
                                    dp(int(ix - hk), int(iy - hk), ic)
                else:
                    w = pm.width() / pm.devicePixelRatio()
                    p.drawPixmap(QRectF(sx - m * sc, sy - m * sc, w * sc, w * sc), pm,
                                 QRectF(0, 0, pm.width(), pm.height()))
                self._icon_hits_w.append(hits)
                # the legend counts what is on screen
                if x0 <= sbx * S and sbx * S + S - 1 <= x1 and z0 <= sbz * S and sbz * S + S - 1 <= z1:
                    for k, c in tot.items():
                        counts[k] = counts.get(k, 0) + c
                else:
                    for (wx, wz, k, _rx, _rz) in hits:
                        if x0 <= wx <= x1 and z0 <= wz <= z1:
                            counts[k] = counts.get(k, 0) + 1
        self._iblk_frame = used

    def _build_icon_block(self, ox, oz, size, lists, m, dpr):
        side = int(math.ceil(size / self.bpp)) + 2 * m
        pm = QPixmap(int(side * dpr), int(side * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        hits, tot = [], {}
        half = {}
        for icons in lists:
            for (x, z, k) in icons:
                ic = self._icon(k)
                if ic is None:
                    continue
                h = half.get(k)
                if h is None:
                    h = half[k] = self.icon_size(k) / 2
                lx, ly = (x - ox) / self.bpp + m, (z - oz) / self.bpp + m
                q.drawPixmap(int(lx - h), int(ly - h), ic)
                hits.append((x, z, k, int(math.floor(x)), int(math.floor(z))))
                tot[k] = tot.get(k, 0) + 1
        q.end()
        return pm, self.bpp, hits, pm.width() * pm.height() * 4, tot

    _box_state = None

    def _paint_structures(self, p: QPainter):
        p.save()
        self._box_state = None
        try:
            self._paint_structures_(p)
        finally:
            p.restore()
            self._box_state = None

    def _paint_structures_(self, p: QPainter):
        x0, z0 = self.to_world(0, 0)
        x1, z1 = self.to_world(self.width(), self.height())
        counts = self._struct_counts = {}
        self._chips = []                      # stronghold labels, drawn over the icons
        self._pieces_shown = False
        self._legend_d = 1e18
        # (22/10) Settings → Map: no structures at all over a noise / height layer
        # (instant, nothing switched off: back on the biomes they are there again)
        hide_all = _pref("hide_structs_on_noise", False) and self.noise_shown()
        boxes_on = _pref("struct_boxes", True)
        if hide_all:
            self._f116_hits = []
            return
        if self.bpp <= _struct_max_any():
            B = self.engine.STRUCT_BLOCK
            fetch = not self._anim.isActive()
            # abandoned villages follow the Village switch (no switch of their
            # own, 01/10); they keep their own icon
            show_z = bool(self.visible.get("village"))
            dim_types = cw.DIM_STRUCTURE_TYPES[self.dim]          # (18/10) this dimension's
            # (31/10) each structure up to its own zoom (Settings → Map)
            dim_types = {k: v for k, v in dim_types.items() if self.bpp <= _struct_limit(k)}
            # (29/10) only what can show: the view + the icon (+ pieces / boxes zoomed in)
            mg = self._icon_margin() * self.bpp + (PIECE_MARGIN if self.bpp <= BOX_MAX_BPP else 0)
            vx0, vz0, vx1, vz1 = x0 - mg, z0 - mg, x1 + mg, z1 + mg
            if self.bpp >= ICON_CACHE_BPP:
                self._paint_icon_blocks(p, x0, z0, x1, z1, counts, fetch, show_z, dim_types)
                dim_types = ()                            # done
            # (31/10) the deepest structures first: the higher ones are drawn over
            # them (a village over the ancient city under it)
            for key, on in sorted(self.visible.items(), key=lambda kv: DRAW_DEPTH.get(kv[0], 0)):
                if not on or key.startswith("__") or key not in dim_types:
                    continue
                if not self.world.structure_available(key):
                    continue
                for bz in range(math.floor(z0 / B), math.floor(z1 / B) + 1):
                    for bx in range(math.floor(x0 / B), math.floor(x1 / B) + 1):
                        pts = self.engine.structures(key, bx, bz, fetch) or ()
                        zset = self.engine.abandoned(bx, bz) if key == "village" and pts else ()
                        bset = self.engine.with_basement(bx, bz) if key == "igloo" and pts else ()
                        sset = self.engine.with_ship(bx, bz) if key == "end_city" and pts else ()
                        for (x, z) in pts:
                            if not (vx0 <= x <= vx1 and vz0 <= z <= vz1):
                                continue
                            k = key
                            if sset and (x, z) in sset:
                                k = "end_city_ship"
                            elif zset and (x, z) in zset:
                                k = "zombie_village"
                                if not show_z:
                                    continue
                            elif key == "village" and not self.visible.get("village"):
                                continue
                            elif bset and (x, z) in bset:
                                k = "igloo_basement"
                            if x0 <= x <= x1 and z0 <= z <= z1:
                                counts[k] = counts.get(k, 0) + 1
                            ix, iz = x, z
                            if key == "end_city" and self.bpp <= PLAN_MAX_BPP and boxes_on and \
                                    isinstance(self.engine.jigsaw_pieces(key, x, z, fetch), dict):
                                # (05/11) the city's top view (jigsaw_plan), no icon over it
                                self._draw_plan(p, k, x, z, self.engine.jigsaw_pieces(key, x, z, False))
                                self._box_state = None
                                _k, pcs = self._cv_pieces(key, x, z)
                                if pcs:                   # the legend (city top, ship Y)
                                    self._piece_legend([(a0, y0_, c0, a1, y1_, c1, t_)
                                                        for (a0, c0, a1, c1, t_, _r, y0_, y1_) in pcs],
                                                       "end_city", chips=True)
                                hsx, hsy = self.to_screen(ix, iz)
                                self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                continue
                            if key == "end_city":
                                # (18/10) coloured by height like the strongholds
                                if self.bpp <= PIECES_MAX_BPP:
                                    _k, pcs = self._cv_pieces(key, x, z)
                                    if pcs:
                                        self._draw_pieces(p, [(a0, y0_, c0, a1, y1_, c1, t_)
                                                              for (a0, c0, a1, c1, t_, _r, y0_, y1_) in pcs],
                                                          kind="end_city")
                                        for b_ in pcs:
                                            self._area_hits.append((b_[0], b_[1], b_[2], b_[3], k, int(x),
                                                                    int(z), None))
                                        self._box_state = None
                                        self._pieces_shown = True
                            elif key == "bastion" and self.bpp <= PLAN_MAX_BPP and boxes_on and \
                                    self.engine.jigsaw_pieces(key, x, z, fetch):
                                # (31/10) the bastion's top view (jigsaw_plan), no icon over it
                                jp = self.engine.jigsaw_pieces(key, x, z, False)
                                if isinstance(jp, dict):
                                    self._draw_plan(p, k, x, z, jp)
                                    self._box_state = None
                                    hsx, hsy = self.to_screen(ix, iz)
                                    self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                    continue
                                if self.bpp <= JIG_MAX_BPP:
                                    self._draw_jigsaw(p, jp)
                                    self._box_state = None
                            elif key == "fortress" and self.bpp <= PLAN_MAX_BPP and boxes_on and \
                                    isinstance(self.engine.jigsaw_pieces(key, x, z, fetch), dict):
                                # (31/10) the fortress's top view (jigsaw_plan), no icon over it
                                self._draw_plan(p, k, x, z, self.engine.jigsaw_pieces(key, x, z, False))
                                self._box_state = None
                                hsx, hsy = self.to_screen(ix, iz)
                                self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                continue
                            elif key in CV_PIECE_TYPES:
                                # (18/10) cubiomes-viewer's red pieces / box
                                if self.bpp < CV_BB_MAX_BPP:
                                    c = self._draw_cv_pieces(p, key, x, z)
                                    self._box_state = None
                                    if c is not None:
                                        ix, iz = c
                            elif key in ("ruined_portal", "shipwreck", "ocean_ruin", "igloo", "desert_pyramid",
                                         "jungle_temple", "swamp_hut", "monument", "desert_well",
                                         "trail_ruins", "trial_chambers", "ruined_portal_nether",
                                         "end_gateway") and \
                                    self.bpp <= PLAN_MAX_BPP and boxes_on and \
                                    isinstance(self.engine.jigsaw_pieces(key, x, z, fetch), dict):
                                # (05/11) their top view (jigsaw_plan), no icon over it
                                self._draw_plan(p, k, x, z, self.engine.jigsaw_pieces(key, x, z, False))
                                self._box_state = None
                                hsx, hsy = self.to_screen(ix, iz)
                                self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                continue
                            elif self.bpp <= BOX_MAX_BPP and boxes_on:
                                jp = None
                                if key in ("village", "pillager_outpost", "abandoned_camp") and \
                                        self.bpp <= PLAN_MAX_BPP and _jig_mc(self.world.mc):
                                    jp = self.engine.jigsaw_pieces(key, x, z, fetch)
                                    if isinstance(jp, dict):      # (31/10) the top view
                                        self._draw_plan(p, k, x, z, jp)
                                        self._box_state = None
                                        jp = None
                                        # (31/10) no icon over the plan: still clickable
                                        hsx, hsy = self.to_screen(ix, iz)
                                        self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                        continue
                                elif key == "mineshaft" and self.bpp <= PLAN_MAX_BPP:
                                    jp = self.engine.jigsaw_pieces(key, x, z, fetch)
                                    if isinstance(jp, dict):      # (31/10) the top view
                                        if self.bpp <= PLAN_CHEST_BPP and not jp.get("chests"):
                                            mc_ = self.engine.mineshaft_chests(x, z, fetch)
                                            if mc_:
                                                jp["chests"] = mc_
                                        self._draw_plan(p, k, x, z, jp)
                                        self._box_state = None
                                        hsx, hsy = self.to_screen(ix, iz)
                                        self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                        continue
                                    if self.bpp > MS_MAX_BPP:
                                        jp = None
                                elif key == "ancient_city" and self.dim == 0 and \
                                        self.bpp <= PLAN_MAX_BPP and int(self.world.mc) >= 23:
                                    jp = self.engine.jigsaw_pieces(key, x, z, fetch)
                                    if isinstance(jp, dict):      # (31/10) the top view
                                        self._draw_plan(p, k, x, z, jp)
                                        self._box_state = None
                                        hsx, hsy = self.to_screen(ix, iz)
                                        self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                        continue
                                    if self.bpp > JIG_MAX_BPP:
                                        jp = None
                                elif key == "mansion" and self.dim == 0 and self.bpp <= PLAN_MAX_BPP:
                                    jp = self.engine.jigsaw_pieces(key, x, z, fetch)
                                    if isinstance(jp, dict):      # (31/10) the top view
                                        self._draw_plan(p, k, x, z, jp)
                                        self._box_state = None
                                        hsx, hsy = self.to_screen(ix, iz)
                                        self._icon_hits.append((hsx, hsy, k, int(x), int(z)))
                                        continue
                                    if self.bpp > JIG_MAX_BPP:
                                        jp = None
                                elif key == "ruined_portal" and self.dim == 0:
                                    jp = self.engine.jigsaw_pieces(key, x, z, fetch)
                                if jp:
                                    self._draw_jigsaw(p, jp)
                                    self._box_state = None
                                    for b_ in jp:
                                        self._area_hits.append((b_[0], b_[1], b_[2], b_[3], k, int(x),
                                                                int(z), None))
                                elif not self._plan_pending(key, x, z):
                                    # (15/11) no box while its plan is being computed (it flashed
                                    # for a moment before the plan); the box stays where no plan comes
                                    self._draw_footprint(p, key, x, z)
                            self._draw_icon(p, k, ix, iz, ref=(x, z))
        if self.dim != 0:                 # (18/10) no 1.16 features / landmarks there
            self._f116_hits = []
            self._paint_chips(p)          # the End cities' « Ship Y » / « max Y »
            return
        self._paint_features116(p, x0, z0, x1, z1, counts)
        lm = self.engine.landmarks
        if self.engine.seed_view:         # spawn / strongholds depend on biomes
            return
        if self.visible.get("__strongholds"):
            info = lm.get("sh_info", {})
            show_eyes = self.bpp <= 64
            pieces_on = self.bpp <= PIECES_MAX_BPP
            cull = max(200.0, (self.icon_size("stronghold") + 48) * self.bpp)   # (15/11) icon + badge
            for (x, z) in lm.get("strongholds", ()):
                if x0 <= x <= x1 and z0 <= z <= z1:
                    counts["stronghold"] = counts.get("stronghold", 0) + 1
                if not (x0 - cull <= x <= x1 + cull and z0 - cull <= z <= z1 + cull):
                    continue                      # off screen: nothing to draw (128 of them)
                near = x0 - 200 <= x <= x1 + 200 and z0 - 200 <= z <= z1 + 200
                if near and self.bpp <= PLAN_MAX_BPP and \
                        isinstance(self.engine.jigsaw_pieces("stronghold", x, z,
                                                             not self._anim.isActive()), dict):
                    # (31/10) the X-ray plan (jigsaw_plan), no icon over it
                    self._draw_plan(p, "stronghold", x, z,
                                    self.engine.jigsaw_pieces("stronghold", x, z, False))
                    hsx, hsy = self.to_screen(x, z)
                    self.__dict__.setdefault("_icon_hits", []).append(
                        (hsx, hsy, "stronghold", int(x), int(z)))
                    pcs = self.engine.stronghold_pieces(x, z, not self._anim.isActive())
                    if pcs:                       # the legend (max Y, portal Y) stays
                        self._piece_legend(pcs, chips=True)
                    ei = info.get((x, z))
                    if show_eyes and ei is not None:
                        self._draw_eye_badge(p, x, z, int(ei[0]))
                    continue
                if pieces_on and near:
                    pcs = self.engine.stronghold_pieces(x, z, not self._anim.isActive())
                    if pcs:
                        self._draw_pieces(p, pcs)
                        for q in pcs:
                            self._area_hits.append((q[0], q[2], q[3], q[5], "stronghold", int(x),
                                                    int(z), None))
                        self._pieces_shown = True
                self._draw_icon(p, "stronghold", x, z)
                ei = info.get((x, z))
                if show_eyes and ei is not None:
                    self._draw_eye_badge(p, x, z, int(ei[0]))
        self._paint_chips(p)
        if self.visible.get("__spawn") and lm.get("spawn"):
            self._draw_icon(p, "spawn", *lm["spawn"])

    # ── session overlays ────────────────────────────────────────────────────
    def set_zones(self, zones):
        self.zones = list(zones or [])
        self.update()

    def set_markers(self, markers):
        self.markers = list(markers or [])
        self.update()

    def start_pick(self, kind="circle", origin=None):
        """Let the user draw an area on the map. kind: 'circle' (drag from the
        centre), 'rect' (drag a corner to the other) or 'point' (click).
        `origin`: for a circle, force the centre (e.g. the parent's position)
        — the drag then only sets the radius. Emits picked(dict) / pickCancelled."""
        self._pick = dict(kind=kind, origin=origin, start=None, cur=None)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocus()
        self.update()

    def cancel_pick(self):
        if self._pick is not None:
            self._pick = None
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            self.pickCancelled.emit()

    def _pick_result(self):
        pk = self._pick
        (sx, sz), (cx, cz) = pk["start"], pk["cur"]
        if pk["kind"] == "point":
            return dict(kind="point", x=int(round(sx)), z=int(round(sz)))
        if pk["kind"] == "circle":
            ox, oz = pk["origin"] if pk["origin"] is not None else (sx, sz)
            r = int(round(math.hypot(cx - ox, cz - oz)))
            return dict(kind="circle", x=int(round(ox)), z=int(round(oz)), r=max(1, r))
        x1, x2 = sorted((int(round(sx)), int(round(cx))))
        z1, z2 = sorted((int(round(sz)), int(round(cz))))
        return dict(kind="rect", x1=x1, z1=z1, x2=x2, z2=z2)

    def _paint_zones(self, p: QPainter):
        if not (self.zones or self.markers or self._pick):
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = p.font(); f.setPointSizeF(8.5); f.setBold(True); p.setFont(f)
        # (19/10) Simple follows what was hidden in Detailed's legend
        hid = self.legend_hidden if (self.legend or self.hit_style == "simple") else ()
        dm = self.dim                     # (18/10) the zones of the dimension shown
        items = [zn for zn in self.zones if int(zn.get("dim", 0) or 0) == dm
                 and (not hid or zn.get("num") not in hid or zn.get("active"))]
        if self._pick and self._pick.get("start") is not None and self._pick.get("cur") is not None:
            r = self._pick_result()
            col = theme.ACCENT
            if r["kind"] == "circle":
                items.append(dict(shape="circle", cx=r["x"], cz=r["z"], r=r["r"], color=col,
                                  label=f"r = {r['r']}", active=True))
            elif r["kind"] == "rect":
                items.append(dict(shape="rect", x1=r["x1"], z1=r["z1"], x2=r["x2"], z2=r["z2"],
                                  color=col, active=True,
                                  label=f"{r['x2'] - r['x1']} × {r['z2'] - r['z1']}"))
        for zn in items:
            c = QColor(zn.get("color", theme.ACCENT))
            active = zn.get("active", False)
            fill = QColor(c); fill.setAlpha(46 if active else 22)
            pen = QPen(c, 2.0 if active else 1.3)
            if zn.get("dashed"):
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen); p.setBrush(fill)
            if zn["shape"] == "circle":
                x, y = self.to_screen(zn["cx"], zn["cz"])
                rr = max(2.0, zn["r"] / self.bpp)
                p.drawEllipse(QPointF(x, y), rr, rr)
                tl = QPointF(x - rr * 0.707, y - rr * 0.707)
            else:
                x1, y1 = self.to_screen(zn["x1"], zn["z1"])
                x2, y2 = self.to_screen(zn["x2"] + 1, zn["z2"] + 1)
                rect = QRectF(QPointF(x1, y1), QPointF(x2, y2)).normalized()
                if rect.width() < 2 and rect.height() < 2:
                    rect = QRectF(rect.center().x() - 3, rect.center().y() - 3, 6, 6)
                p.drawRect(rect)
                tl = rect.topLeft()
            if zn.get("grid"):
                self._paint_spiral_grid(p, zn)
            lab = zn.get("label")
            if lab:
                fm = p.fontMetrics()
                w = fm.horizontalAdvance(lab) + 10
                box = QRectF(tl.x(), tl.y() - 18, w, 16)
                bg = QColor(theme.BG1); bg.setAlpha(225)
                p.setPen(Qt.PenStyle.NoPen); p.setBrush(bg)
                p.drawRoundedRect(box, 4, 4)
                p.setPen(c)
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, lab)
        if self.hit_style == "simple":
            self._paint_hit_badges(p)
        else:
            self._paint_hit_markers(p)
        if self.legend:
            self._paint_legend(p)
        if self._pick and self._pick.get("start") is None:
            hint = {"circle": "Drag to draw the radius" + ("" if self._pick["origin"] is None
                                                          else " (centred on the parent)"),
                    "rect": "Drag from one corner to the other",
                    "point": "Click the position"}[self._pick["kind"]] + "  ·  Esc to cancel"
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(hint) + 20
            box = QRectF((self.width() - w) / 2, 12, w, 26)
            bg = QColor(theme.BG1); bg.setAlpha(235)
            p.setPen(QPen(QColor(theme.ACCENT), 1)); p.setBrush(bg)
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor(theme.TEXT))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, hint)
        p.restore()

    SPIRAL_MAX_MARKS = 6000

    def _paint_spiral_grid(self, p: QPainter, zn):
        """(22/10) Every position a spiral iterator tests: a small black « + »
        (cell × step, inside its square or circle), when they are far enough
        apart on screen to be told apart."""
        g = zn["grid"]
        st = max(1, int(g["step"]))
        if st / self.bpp < 6:                         # too dense to read: nothing
            return
        vx0, vz0 = self.to_world(0, 0)
        vx1, vz1 = self.to_world(self.width(), self.height())
        if zn["shape"] == "circle":
            r = zn["r"]
            x1, z1, x2, z2 = zn["cx"] - r, zn["cz"] - r, zn["cx"] + r, zn["cz"] + r
        else:
            x1, z1, x2, z2 = zn["x1"], zn["z1"], zn["x2"], zn["z2"]
        x1, z1 = max(x1, math.floor(vx0)), max(z1, math.floor(vz0))
        x2, z2 = min(x2, math.ceil(vx1)), min(z2, math.ceil(vz1))
        if x1 > x2 or z1 > z2:
            return
        ox, oz = int(g.get("ox", 0)), int(g.get("oz", 0))   # (q446) grid origin
        ix1, ix2 = -(-(x1 - ox) // st), (x2 - ox) // st
        iz1, iz2 = -(-(z1 - oz) // st), (z2 - oz) // st
        n = (ix2 - ix1 + 1) * (iz2 - iz1 + 1)
        if n <= 0 or n > self.SPIRAL_MAX_MARKS:
            return
        rsq = g.get("rmax_sq")
        ax, az = g["ax"], g["az"]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pts = []
        for iz in range(iz1, iz2 + 1):
            for ix in range(ix1, ix2 + 1):
                wx, wz = ox + ix * st, oz + iz * st
                if rsq and (wx - ax) ** 2 + (wz - az) ** 2 >= rsq:
                    continue
                sx, sy = self.to_screen(wx + 0.5, wz + 0.5)
                # (22/10) snapped to whole pixels: every « + » drawn the same
                # (fractional positions were rounded differently, one darker on
                # the left, the next on the right…)
                pts.append((int(math.floor(sx)), int(math.floor(sy))))
        from PySide6.QtCore import QRect
        halo, ink = QColor(255, 255, 255, 150), QColor(0, 0, 0, 235)
        for sx, sy in pts:                            # 1-px black + on a 3-px white halo
            p.fillRect(QRect(sx - 4, sy - 1, 9, 3), halo)
            p.fillRect(QRect(sx - 1, sy - 4, 3, 9), halo)
        for sx, sy in pts:
            p.fillRect(QRect(sx - 3, sy, 7, 1), ink)
            p.fillRect(QRect(sx, sy - 3, 1, 7), ink)
        p.restore()

    # ── result overlay: numbered hits ───────────────────────────────────────
    def _num_pill(self, p, cx, cy, num, color, h=16):
        """'#n' pill centred on (cx, cy), in the condition's colour."""
        txt = f"#{num}"
        w = max(h, p.fontMetrics().horizontalAdvance(txt) + 9)
        r = QRectF(cx - w / 2, cy - h / 2, w, h)
        c = QColor(color)
        p.setPen(QPen(QColor(0, 0, 0, 190), 1.2)); p.setBrush(c)
        p.drawRoundedRect(r, h / 2, h / 2)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        p.setPen(QColor("#10131a") if lum > 150 else QColor("#ffffff"))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        return r

    def _hit_groups(self):
        """Markers on screen, grouped when they (nearly) coincide."""
        groups = []
        # (19/10) Simple follows what was hidden in Detailed's legend
        hid = self.legend_hidden if (self.legend or self.hit_style == "simple") else ()
        for m in self.markers:
            if hid and m.get("num") in hid:
                continue
            if int(m.get("dim", 0) or 0) != self.dim:      # (18/10) other dimension
                continue
            x, y = self.to_screen(m["x"], m["z"])
            if not (-30 <= x <= self.width() + 30 and -30 <= y <= self.height() + 30):
                continue
            for g in groups:
                if abs(g["x"] - x) <= 10 and abs(g["y"] - y) <= 10:
                    g["items"].append(m)
                    break
            else:
                groups.append(dict(x=x, y=y, items=[m]))
        return groups

    def _paint_hit_badges(self, p):
        """Simple mode: a dot at the exact spot + small '#n' pills above it."""
        f = p.font(); f.setPointSizeF(7.2); f.setBold(True); p.setFont(f)
        for g in self._hit_groups():
            x, y = g["x"], g["y"]
            p.setPen(QPen(QColor(0, 0, 0, 200), 1)); p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(x, y), 2.6, 2.6)
            items = sorted(g["items"], key=lambda m: m.get("num", 0))
            ws = [max(16, p.fontMetrics().horizontalAdvance(f"#{m.get('num', '?')}") + 9) for m in items]
            tot = sum(ws) + 2 * (len(ws) - 1)
            cx = x - tot / 2
            for m, w in zip(items, ws):
                self._num_pill(p, cx + w / 2, y - 13, m.get("num", "?"), m.get("color", theme.ACCENT))
                cx += w + 2

    def _paint_hit_markers(self, p):
        """Detailed mode: crosshair at the exact spot, a '#n' pill, and a label
        '#n name / X … Z …' placed where it overlaps nothing (leader line)."""
        groups = self._hit_groups()
        f = p.font(); f.setPointSizeF(7.2); f.setBold(True); p.setFont(f)
        for g in groups:                        # crosshairs first (under the labels)
            x, y = g["x"], g["y"]
            c = QColor(g["items"][0].get("color", theme.ACCENT))
            p.setPen(QPen(QColor(0, 0, 0, 160), 3)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(x, y), 6, 6)
            p.setPen(QPen(c, 1.8)); p.drawEllipse(QPointF(x, y), 6, 6)
            for a, b in (((-10, 0), (-4, 0)), ((4, 0), (10, 0)), ((0, -10), (0, -4)), ((0, 4), (0, 10))):
                p.drawLine(QPointF(x + a[0], y + a[1]), QPointF(x + b[0], y + b[1]))
        if not any(m.get("label") or m.get("num") for g in groups for m in g["items"]):
            return
        fb = QFont(self.font()); fb.setPointSizeF(8); fb.setBold(True)
        fd = theme.mono_font(7.5)
        placed = [QRectF(g["x"] - 11, g["y"] - 11, 22, 22) for g in groups]
        for g in sorted(groups, key=lambda g: (g["y"], g["x"])):
            x, y = g["x"], g["y"]
            items = sorted(g["items"], key=lambda m: m.get("num", 0))
            lines = []
            for m in items:
                lines.append((m, m.get("label") or "", m.get("detail") or ""))
            p.setFont(fb); fmb = p.fontMetrics()
            p.setFont(fd); fmd = p.fontMetrics()
            pill_w = 26
            w = 12 + max(pill_w + 4 + max(fmb.horizontalAdvance(t) for _m, t, _d in lines),
                         fmd.horizontalAdvance(lines[0][2]) + pill_w + 4)
            row_h = 16
            h = 8 + row_h * len(lines) + (13 if lines[0][2] else 0)
            box = None
            for k in range(40):                 # right / left of the spot, then further down
                dy = (k // 4) * (h * 0.6 + 4)
                for dx_sign, up in ((1, 1), (1, 0), (-1, 1), (-1, 0)):
                    bx = x + 16 if dx_sign > 0 else x - 16 - w
                    by = (y - h - 6 if up else y + 6) + (dy if not up else -dy)
                    cand = QRectF(bx, by, w, h)
                    if all(not cand.intersects(r) for r in placed) and \
                            cand.left() > -w / 2 and cand.right() < self.width() + w / 2:
                        box = cand
                        break
                if box is not None:
                    break
            if box is None:
                box = QRectF(x + 16, y + 6, w, h)
            placed.append(box.adjusted(-3, -3, 3, 3))
            # leader line from the spot to the box
            anchor = QPointF(box.left() if box.left() > x else box.right(),
                             min(max(y, box.top() + 8), box.bottom() - 8))
            p.setPen(QPen(QColor(0, 0, 0, 140), 3)); p.drawLine(QPointF(x, y), anchor)
            p.setPen(QPen(QColor(theme.TEXT2), 1.2)); p.drawLine(QPointF(x, y), anchor)
            # (08/10) lighter, so the map under the bubbles stays readable
            bg = QColor(theme.BG1); bg.setAlpha(150)
            ln = QColor(theme.LINE2); ln.setAlpha(170)
            p.setPen(QPen(ln, 1)); p.setBrush(bg)
            p.drawRoundedRect(box, 5, 5)
            yy = box.top() + 4
            for m, t, _d in lines:
                p.setFont(fb)
                self._num_pill(p, box.left() + 6 + pill_w / 2, yy + row_h / 2, m.get("num", "?"),
                               m.get("color", theme.ACCENT), h=14)
                p.setFont(fb); p.setPen(QColor(theme.TEXT))
                p.drawText(QRectF(box.left() + 10 + pill_w, yy, w, row_h),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, t)
                yy += row_h
            if lines[0][2]:
                p.setFont(fd); p.setPen(QColor(theme.TEXT2))
                p.drawText(QRectF(box.left() + 10 + pill_w, yy - 1, w, 13),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, lines[0][2])

    def _paint_legend(self, p):
        """Detailed mode: every active condition, its number and where it was
        satisfied (✓ container passed, — not located). Clickable: see
        legend_hidden (hidden rows are dimmed, their zone / marker not drawn)."""
        rows = self.legend
        hid = self.legend_hidden
        fb = QFont(self.font()); fb.setPointSizeF(8.5); fb.setBold(False)
        fp = QFont(self.font()); fp.setPointSizeF(7.2); fp.setBold(True)
        fd = theme.mono_font(7.5)
        p.setFont(fb); fmb = p.fontMetrics()
        p.setFont(fd); fmd = p.fontMetrics()
        row_h = 18
        top = self.legend_top
        avail = max(row_h * 3, self.height() - top - 60)
        nfit = max(1, int((avail - 48) // row_h))
        scroll = max(0, min(self.legend_scroll, max(0, len(rows) - nfit)))
        self.legend_scroll = scroll
        shown = rows[scroll:scroll + nfit]
        above, below = scroll, max(0, len(rows) - scroll - len(shown))
        name_w = min(190, max(fmb.horizontalAdvance(r["name"]) for r in rows))
        where_w = max(fmd.horizontalAdvance(r["where"]) for r in rows)
        title = f"CONDITIONS · {len(rows) - len(hid & {r['num'] for r in rows})}/{len(rows)} shown"
        p.setFont(fp)
        w = max(10 + 30 + 6 + name_w + 12 + where_w + 10, p.fontMetrics().horizontalAdvance(title) + 60)
        extra = (1 if above else 0) + (1 if below else 0)
        h = 26 + row_h * (len(shown) + extra) + 4
        box = QRectF(self.width() - w - 12, top, w, h)
        self._legend_box = box
        self._legend_rows = []
        bg = QColor(theme.BG1); bg.setAlpha(235)
        p.setPen(QPen(QColor(theme.LINE2), 1)); p.setBrush(bg)
        p.drawRoundedRect(box, 8, 8)
        self._legend_head = QRectF(box.left(), box.top(), w, 22)
        p.setFont(fp); p.setPen(QColor(theme.TEXT3))
        p.drawText(QRectF(box.left() + 10, box.top() + 5, w - 20, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        p.setPen(QColor(theme.ACCENT))
        p.drawText(QRectF(box.left() + 10, box.top() + 5, w - 20, 16),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   "all" if hid else "none")
        y = box.top() + 24
        if above:
            p.setFont(fb); p.setPen(QColor(theme.TEXT3))
            p.drawText(QRectF(box.left() + 46, y, w - 56, row_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"▲ {above} more (wheel)")
            y += row_h
        for r in shown:
            off = r["num"] in hid
            rr = QRectF(box.left() + 4, y, w - 8, row_h)
            self._legend_rows.append((rr, r["num"]))
            p.setFont(fp)
            p.setOpacity(0.35 if off else 1.0)
            self._num_pill(p, box.left() + 10 + 15, y + row_h / 2, r["num"],
                           theme.TEXT3 if off else r["color"], h=14)
            p.setFont(fb)
            p.setPen(QColor(theme.TEXT if (r["where"] != "—" and not off) else theme.TEXT3))
            name = fmb.elidedText(r["name"], Qt.TextElideMode.ElideRight, int(name_w))
            p.drawText(QRectF(box.left() + 46, y, name_w, row_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
            p.setFont(fd); p.setPen(QColor(theme.TEXT2 if (r["where"] != "—" and not off) else theme.TEXT3))
            p.drawText(QRectF(box.right() - 10 - where_w, y, where_w, row_h),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, r["where"])
            p.setOpacity(1.0)
            y += row_h
        if below:
            p.setFont(fb); p.setPen(QColor(theme.TEXT3))
            p.drawText(QRectF(box.left() + 46, y, w - 56, row_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"▼ {below} more (wheel)")

    # ── legend interaction ──────────────────────────────────────────────────
    def _legend_hit(self, pos):
        """'row' + num, 'head', 'box' (inside the legend) or None."""
        if not self.legend or self._legend_box is None or not self._legend_box.contains(pos):
            return None, None
        for rr, num in self._legend_rows:
            if rr.contains(pos):
                return "row", num
        if self._legend_head is not None and self._legend_head.contains(pos):
            return "head", None
        return "box", None

    def _legend_set(self, num, show):
        if show:
            self.legend_hidden.discard(num)
        else:
            self.legend_hidden.add(num)

    def _legend_press(self, e):
        """True if the press was for the legend (then the map does not pan)."""
        kind, num = self._legend_hit(e.position())
        if kind is None:
            return False
        nums = [r["num"] for r in self.legend]
        if e.button() == Qt.MouseButton.RightButton:
            if kind == "row":                   # only this one (again: all)
                others = set(nums) - {num}
                if self.legend_hidden == others:
                    self.legend_hidden = set()
                else:
                    self.legend_hidden = others
        elif e.button() == Qt.MouseButton.LeftButton:
            if kind == "head":
                self.legend_hidden = set() if self.legend_hidden else set(nums)
            elif kind == "row":
                show = num in self.legend_hidden
                self._legend_set(num, show)
                self._legend_drag = (show, {num})
                self._legend_drag_last = num
        self.update()
        return True

    def legend_reset(self):
        self.legend_hidden = set()
        self.legend_scroll = 0
        self.update()

    def _draw_eye_badge(self, p: QPainter, x, z, eyes):
        """'n/12' pill under a stronghold, coloured like the classic UI."""
        from .stronghold_dialogs import eye_color
        sx, sy = self.to_screen(x, z)
        if not (-40 <= sx <= self.width() + 40 and -40 <= sy <= self.height() + 40):
            return
        # (15/11) the pill drawn once per eye count into a pixmap, then blitted: 128
        # strongholds zoomed out were 128 antialiased pills + texts each frame
        dpr = max(1.0, self.devicePixelRatioF())
        cache = self.__dict__.setdefault("_eye_pm", {})
        ent = cache.get((eyes, dpr))
        if ent is None:
            f = QFont(self.font()); f.setPointSizeF(7.5); f.setBold(True)
            txt = f"{eyes}/12"
            w = QFontMetrics(f).horizontalAdvance(txt) + 10
            pm = QPixmap(int(math.ceil((w + 2) * dpr)), int(math.ceil(16 * dpr)))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            q.setFont(f)
            r = QRectF(1, 1, w, 14)
            q.setPen(QPen(QColor(0, 0, 0, 170), 1)); q.setBrush(QColor(eye_color(eyes)))
            q.drawRoundedRect(r, 7, 7)
            q.setPen(QColor("#10131a") if eyes >= 5 else QColor("#ffffff"))
            q.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
            q.end()
            ent = cache[(eyes, dpr)] = (pm, w)
        pm, w = ent
        p.drawPixmap(QPointF(sx - w / 2 - 1, sy + self.icon_size("stronghold") / 2), pm)

    # ── (18/10) a clicked structure: bigger icon + bubble with its details ──
    def _iter_hits(self):
        """(screen x, screen y, key, x, z) of the icons of the last paint: the ones
        drawn one by one, then the cached blocks' (world positions, 29/10)."""
        yield from getattr(self, "_icon_hits", ())
        for hits in getattr(self, "_icon_hits_w", ()):
            for (wx, wz, key, x, z) in hits:
                sx, sy = self.to_screen(wx, wz)
                yield sx, sy, key, x, z

    def area_hit_at(self, sx, sy):
        """(31/10) the structure drawn under a screen point (its plan where it is not
        transparent, its pieces / footprint boxes): (key, x, z) — the last drawn wins."""
        wx, wz = self.to_world(sx, sy)
        bx, bz = int(math.floor(wx)), int(math.floor(wz))
        for (x0, z0, x1, z1, key, x, z, pl) in reversed(getattr(self, "_area_hits", ())):
            if not (x0 <= bx <= x1 and z0 <= bz <= z1):
                continue
            if pl is not None:
                plan, raw = pl
                i = ((bz - plan["z0"]) * plan["w"] + (bx - plan["x0"])) * 4 + 3
                if not (0 <= i < len(raw)) or raw[i] == 0:
                    continue
            return key, x, z
        return None

    def icon_hit_at(self, sx, sy):
        best, bd = None, None
        for (hx, hy, key, x, z) in self._iter_hits():
            d = (hx - sx) ** 2 + (hy - sy) ** 2
            lim = max(10.0, self.icon_size(key) * 0.6) ** 2      # (15/11) its own size
            if d <= lim and (bd is None or d < bd):
                best, bd = (key, x, z), d
        return best

    def _bubble(self):
        b = self.__dict__.get("_sbubble")
        if b is None:
            from .struct_bubble import StructBubble
            b = self._sbubble = StructBubble(self)
            b.closed.connect(lambda: self.select_structure(None))
            b.lootRequested.connect(self._open_loot)
            b.lootTableRequested.connect(self._open_loot_table)
            b.floorRequested.connect(self._set_mansion_floor)
            bus = self._sel_bus = _SelBus(self)
            bus.done.connect(self._sel_details)
        return b

    def _mansion_plan(self, tok):
        """(31/10) the selected structure's plan when it has floors to choose (a
        mansion; (05/11) an igloo with its basement)."""
        if tok is None or tok[0] not in ("mansion", "igloo", "igloo_basement"):
            return None
        ek = "igloo" if tok[0].startswith("igloo") else tok[0]
        jp = self.engine.jigsaw_pieces(ek, tok[1], tok[2], False)
        return jp if isinstance(jp, dict) and jp.get("floors") else None

    def _floor_kw(self, tok, f=None):
        jp = self._mansion_plan(tok)
        if jp is None:
            return {}
        return dict(floor=int(jp.get("sel_floor", 0) or 0) if f is None else int(f),
                    floor_labels=jp.get("floor_labels"))

    def _floor_of_sel(self, tok):
        """The floor shown for the selected mansion (None: not a mansion plan)."""
        jp = self._mansion_plan(tok)
        return None if jp is None else int(jp.get("sel_floor", 0) or 0)

    def _set_mansion_floor(self, f):
        """(31/10) the bubble's Roof / Floor 1-3: that mansion's view on the map."""
        tok = getattr(self, "selected", None)
        jp = self._mansion_plan(tok)
        if jp is None:
            return
        jp["sel_floor"] = int(f)
        got = self.__dict__.get("_sel_cache", {}).get(tok)
        if got is not None:
            self._bubble().show_for(tok[0], got["rows"], got["tps"], subtitle=self._sel_sub(tok),
                                    **self._floor_kw(tok, f))
            self._place_bubble()
        self.update()

    def _open_loot(self):
        """(25/10) The loot of the selected structure's chests."""
        sel = getattr(self, "selected", None)
        if sel is None:
            return
        key, x, z = sel[:3]
        seed, mc, _large = self.world.key
        from . import struct_icons
        from .loot_dialog import LootDialog
        from .struct_bubble import loot_key
        lk = loot_key(key)
        if lk is None:
            return
        d = LootDialog(lk, seed, mc, x, z, f"{struct_icons.label(key)}  X {x}  Z {z}", self.window())
        d.show()

    def _open_loot_table(self):
        """(06/11) The loot tables of the selected structure's chests."""
        sel = getattr(self, "selected", None)
        if sel is None:
            return
        seed, mc, _large = self.world.key
        import loot_engine as le
        from .loot_table_dialog import LootTableDialog
        from .struct_bubble import loot_key
        sub = None
        try:
            from .world import current_exact
            ex = current_exact()
            if ex in (le.MC_SUBVERSIONS.get(int(mc)) or []):
                sub = ex
        except Exception:                                # noqa: BLE001
            pass
        lk = loot_key(sel[0]) or sel[0]
        d = LootTableDialog(le.loot_version(int(mc), sub), None, self.window(), structure=lk,
                            compute=(seed, int(mc), sel[1], sel[2], sub) if loot_key(sel[0]) else None)
        d.show()

    def _sel_sub(self, tok):
        key, x, z, dim = tok[:4]
        return {-1: "Nether", 1: "The End"}.get(dim, "Overworld") + f"   ·   X {x}   Z {z}"

    def select_structure(self, hit):
        """hit = (key, x, z) or None (deselect)."""
        b = self._bubble()
        if hit is None:
            if getattr(self, "selected", None) is not None:
                self.selected = None
                b.hide()
                self.update()
            return
        key, x, z = hit
        tok = (key, x, z, self.dim, self.world.key)
        self.selected = tok
        got = self.__dict__.setdefault("_sel_cache", {}).get(tok)
        if got is not None:
            b.show_for(key, got["rows"], got["tps"], subtitle=self._sel_sub(tok),
                       **self._floor_kw(tok))
        else:
            b.show_for(key, [], [("Here", self.tp_command(x, z))], loading=True,
                       subtitle=self._sel_sub(tok))
            seed, mc, large = self.world.key
            dim = self.dim
            bus = self._sel_bus
            fallback = self.tp_command(x, z)

            def work():
                try:
                    import struct_info
                    from .map_engine import _eye_pool
                    res = _eye_pool().submit(struct_info.details, seed, mc, large, key, x, z,
                                             dim).result()
                except Exception as e:                      # noqa: BLE001
                    res = dict(rows=[("Details", f"unavailable ({type(e).__name__})")],
                               tps=[("Here", fallback)])
                bus.done.emit(tok, res)
            import threading
            threading.Thread(target=work, daemon=True).start()
        self._place_bubble()
        self.update()

    def _sel_details(self, tok, res):
        cache = self.__dict__.setdefault("_sel_cache", {})
        if len(cache) > 500:
            cache.clear()
        cache[tok] = res
        if tok == getattr(self, "selected", None):
            self._bubble().show_for(tok[0], res["rows"], res["tps"], subtitle=self._sel_sub(tok),
                                    **self._floor_kw(tok))
            self._place_bubble()

    def _sel_screen(self):
        sel = getattr(self, "selected", None)
        if sel is None:
            return None
        key, x, z = sel[:3]
        for (hx, hy, k, rx, rz) in self._iter_hits():
            if (rx, rz) == (x, z) and (k == key or k.startswith(key) or key.startswith(k)):
                return hx, hy, k
        sx, sy = self.to_screen(x, z)
        return sx, sy, key

    def _paint_selected(self, p: QPainter):
        """The selected structure: its icon 1.6 × bigger in a white ring (as
        cubiomes-viewer enlarges the selected one)."""
        sel = getattr(self, "selected", None)
        if sel is None:
            return
        if sel[3] != self.dim or sel[4] != self.world.key:
            self.selected = None
            if self.__dict__.get("_sbubble") is not None:
                self._sbubble.hide()
            return
        sx, sy, key = self._sel_screen()
        big = int(round(self.icon_size(key) * 1.6))
        pm = struct_icons.pixmap(key, big, max(2.0, self.devicePixelRatioF()))
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = big * 0.62
        p.setPen(QPen(QColor(255, 255, 255, 235), 2.2))
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawEllipse(QPointF(sx, sy), r, r)
        p.drawPixmap(int(sx - big / 2), int(sy - big / 2), pm)
        p.restore()
        QTimer.singleShot(0, self._place_bubble)

    def _place_bubble(self):
        b = self.__dict__.get("_sbubble")
        if b is None or not b.isVisible() or getattr(self, "selected", None) is None:
            return
        sp = self._sel_screen()
        if sp is None:
            return
        sx, sy, _k = sp
        off = self.icon_px + 6
        w, h = b.width(), b.height()
        right = self.width() - int(getattr(self, "right_inset", 0) or 0) - 8   # not under Layers
        x = sx + off
        if x + w > right:
            x = sx - off - w
        y = sy - h / 2
        x = max(8, min(right - w, x))
        y = max(8, min(self.height() - h - 8, y))
        pos = (int(x), int(y))
        if (b.x(), b.y()) != pos:
            b.move(*pos)

    def stronghold_near(self, sx, sy, radius_px=14):
        best, bd = None, radius_px * radius_px
        if self.dim != 0:                        # (18/10) overworld landmarks only
            return None
        for (x, z) in self.engine.landmarks.get("strongholds", ()):
            ox, oy = self.to_screen(x, z)
            d = (ox - sx) ** 2 + (oy - sy) ** 2
            if d <= bd:
                best, bd = (x, z), d
        return best

    def show_stronghold(self, x, z):
        from .stronghold_dialogs import StrongholdDetailsDialog
        StrongholdDetailsDialog(self.world.seed, self.world.mc, x, z, self).exec()

    def show_all_strongholds(self):
        from .stronghold_dialogs import StrongholdListDialog
        dlg = StrongholdListDialog(self.world.seed, self.world.mc,
                                   self.engine.landmarks.get("strongholds"), self)
        dlg.goto.connect(lambda x, z: self.center_on(x, z, min(self.bpp, 8)))
        dlg.show()

    def _paint_scale_bar(self, p: QPainter):
        raw = 120 * self.bpp
        mag = 10 ** math.floor(math.log10(max(raw, 1e-9)))
        blocks = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw * 0.6)
        w = blocks / self.bpp
        x = self.width() - self.right_inset - w - 18
        y = self.height() - 20
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        bg = QColor(theme.BG1); bg.setAlpha(225)
        p.setBrush(bg)
        p.setFont(theme.ui_font(8))
        label = f"{blocks:,.0f} blocks".replace(",", " ") if blocks >= 1 else f"{blocks:g} block"
        g = self.grid_step()
        if g is not None:                                  # the grid spacing in use
            label += "  ·  grid " + {16: "chunk", 512: "region"}.get(g, f"{g:,}".replace(",", " "))
        tw = p.fontMetrics().horizontalAdvance(label) + 16
        bw = max(w + 20, tw)                               # the box fits the text too
        bx = min(x - 10, self.width() - self.right_inset - 8 - bw)
        p.drawRoundedRect(QRectF(bx, y - 22, bw, 32), 6, 6)
        x = bx + (bw - w) / 2
        p.setPen(QPen(QColor(theme.TEXT), 2))
        p.drawLine(QPointF(x, y), QPointF(x + w, y))
        p.drawLine(QPointF(x, y - 4), QPointF(x, y + 2))
        p.drawLine(QPointF(x + w, y - 4), QPointF(x + w, y + 2))
        p.drawText(QRectF(bx, y - 20, bw, 14), Qt.AlignmentFlag.AlignCenter, label)

    # ── structure legend (what the icons on screen are) ─────────────────────
    def legend_on(self):
        return self.STRUCT_LEGEND and bool(self._style.get("legend", True))

    def set_legend(self, on):
        self._style["legend"] = bool(on)
        if self.link is not None:
            self.link.repaint_all()
        else:
            self.update()

    def _legend_rows_struct(self):
        rows = []
        lm = self.engine.landmarks
        ow = self.dim == 0
        if ow and self.visible.get("__spawn") and lm.get("spawn"):
            rows.append(("spawn", "Spawn", None))
        if ow and self.visible.get("__strongholds") and lm.get("strongholds"):
            rows.append(("stronghold", "Stronghold", self._struct_counts.get("stronghold", 0)))
        dim_types = cw.DIM_STRUCTURE_TYPES[self.dim]
        for key, on in self.visible.items():
            if not on or key.startswith("__") or key not in dim_types:
                continue
            if not self.world.structure_available(key):
                continue
            zoomed_out = self.bpp > _struct_limit(key)
            rows.append((key, struct_icons.label(key),
                         None if zoomed_out else self._struct_counts.get(key, 0)))
            if key == "village":
                rows.append(("zombie_village", struct_icons.label("zombie_village"),
                             None if zoomed_out else self._struct_counts.get("zombie_village", 0)))
            if key == "igloo":
                rows.append(("igloo_basement", struct_icons.label("igloo_basement"),
                             None if zoomed_out else self._struct_counts.get("igloo_basement", 0)))
            if key == "end_city":
                rows.append(("end_city_ship", struct_icons.label("end_city_ship"),
                             None if zoomed_out else self._struct_counts.get("end_city_ship", 0)))
        for key in (("lava_lake", "dungeon") if ow else ()):     # (10/10)
            if self.visible.get(key) and self.world.structure_available(key):
                far = self.bpp > self.f116_max_bpp(key)
                lo, hi = self.f116_yrange()
                lab = struct_icons.label(key) + ("" if (lo, hi) == (-64, 319) else f" · Y {lo}–{hi}")
                rows.append((key, lab, None if far else self._struct_counts.get(key, 0)))
        return rows, self.bpp > _struct_max_any()

    def _paint_struct_legend(self, p: QPainter):
        """(29/10) drawn into a pixmap, redrawn when its rows change — at most
        every 0.2 s while the counts change (panning)."""
        if not self.legend_on() or self._pick is not None:
            return
        rows, zoomed_out = self._legend_rows_struct()
        if not rows:
            return
        dpr = max(1.0, self.devicePixelRatioF())
        geo = (self._controls.geometry().bottom(), self.height(), dpr, theme.BG1, theme.TEXT,
               zoomed_out)
        shape = (tuple((k, l) for k, l, _n in rows), geo)
        full = (tuple(rows), geo)
        c = getattr(self, "_legend_pm", None)
        now = time.monotonic()
        if c is not None and (c[0] == full or (c[1] == shape and now - c[2] < 0.2)):
            p.drawPixmap(c[4], c[5], c[3])
            return
        top = self._controls.geometry().bottom() + 12
        y0 = max(0, top - 2)
        hh = max(1, min(self.height(), int(top + 22 + 19 * (len(rows) + 1) + 12)) - y0)
        pm = QPixmap(int((self._legend_w(rows, zoomed_out) + 8) * dpr), int(hh * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        q.translate(-10, -y0)                      # only the legend's box, not the map
        self._paint_struct_legend_(q, rows, zoomed_out)
        q.end()
        self._legend_pm = (full, shape, now, pm, 10, y0)
        p.drawPixmap(10, y0, pm)

    def _legend_w(self, rows, zoomed_out):
        fb = theme.ui_font(8.3); fh = theme.ui_font(7.2, QFont.Weight.Bold); fn = theme.mono_font(7.8)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(fb)
        w = 10 + 16 + 7 + max(fm.horizontalAdvance(r[1]) for r in rows) + 12 + \
            QFontMetrics(fn).horizontalAdvance("0000000") + 10
        w = max(w, QFontMetrics(fh).horizontalAdvance("ON SCREEN") + 20)
        if zoomed_out:
            w = max(w, fm.horizontalAdvance("zoom in for structures") + 20)
        return w

    def _paint_struct_legend_(self, p: QPainter, rows, zoomed_out):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fb = theme.ui_font(8.3); fh = theme.ui_font(7.2, QFont.Weight.Bold); fn = theme.mono_font(7.8)
        p.setFont(fb); fm = p.fontMetrics()
        row_h, ic = 19, 16
        name_w = max(fm.horizontalAdvance(r[1]) for r in rows)
        p.setFont(fn); cnt_w = max([p.fontMetrics().horizontalAdvance(str(r[2])) for r in rows
                                    if r[2] is not None] + [0])
        w = 10 + ic + 7 + name_w + (12 + cnt_w if cnt_w else 0) + 10
        foot = "zoom in for structures" if zoomed_out else ""
        p.setFont(fh); w = max(w, p.fontMetrics().horizontalAdvance("ON SCREEN") + 20)
        if foot:
            p.setFont(fb); w = max(w, fm.horizontalAdvance(foot) + 20)
        top = self._controls.geometry().bottom() + 12
        avail = self.height() - top - 70
        nfit = max(0, int((avail - 24 - (row_h if foot else 0)) // row_h))
        if nfit <= 0:
            p.restore(); return
        shown = rows[:nfit]
        h = 22 + row_h * len(shown) + (row_h if foot else 0) + 6
        box = QRectF(12, top, w, h)
        bg = QColor(theme.BG1); bg.setAlpha(228)
        p.setPen(QPen(QColor(theme.LINE2), 1)); p.setBrush(bg)
        p.drawRoundedRect(box, 8, 8)
        p.setFont(fh); p.setPen(QColor(theme.TEXT3))
        p.drawText(QRectF(box.left() + 10, box.top() + 5, w - 20, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "ON SCREEN")
        y = box.top() + 22
        for key, label, n in shown:
            pm = struct_icons.pixmap(key, ic, max(2.0, self.devicePixelRatioF()))
            dim = (n == 0) or (n is None and key not in ("spawn",))
            p.setOpacity(0.45 if dim else 1.0)
            if pm is not None:
                p.drawPixmap(int(box.left() + 10), int(y + (row_h - ic) / 2), pm)
            p.setFont(fb); p.setPen(QColor(theme.TEXT if not dim else theme.TEXT3))
            p.drawText(QRectF(box.left() + 10 + ic + 7, y, name_w + 2, row_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
            if n is not None and cnt_w:
                p.setFont(fn); p.setPen(QColor(theme.TEXT2))
                p.drawText(QRectF(box.right() - 10 - cnt_w, y, cnt_w, row_h),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(n))
            p.setOpacity(1.0)
            y += row_h
        if foot:
            p.setFont(fb); p.setPen(QColor(theme.TEXT3))
            p.drawText(QRectF(box.left() + 10, y, w - 20, row_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, foot)
        p.restore()

    # ── pin (Paste seed + coordinates) ──────────────────────────────────────
    def set_pin(self, x, z, label=""):
        self.pin = (float(x), float(z), label, self.world.seed)
        self.update()

    def clear_pin(self):
        if self.pin is not None:
            self.pin = None
            self.update()

    def _paint_pin(self, p: QPainter):
        if self.pin is None:
            return
        x, z, label, seed = self.pin
        if seed != self.world.seed:              # a pin belongs to the seed it came with
            return
        sx, sy = self.to_screen(x + 0.5, z + 0.5)
        if not (-40 < sx < self.width() + 40 and -60 < sy < self.height() + 40):
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath(); path.moveTo(sx, sy)
        path.cubicTo(sx - 6, sy - 9, sx - 9, sy - 13, sx - 9, sy - 18)
        path.cubicTo(sx - 9, sy - 23, sx - 5, sy - 27, sx, sy - 27)
        path.cubicTo(sx + 5, sy - 27, sx + 9, sy - 23, sx + 9, sy - 18)
        path.cubicTo(sx + 9, sy - 13, sx + 6, sy - 9, sx, sy)
        p.setPen(QPen(QColor(0, 0, 0, 170), 3)); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPath(path)
        p.setPen(QPen(QColor(255, 255, 255), 1.4)); p.setBrush(QColor(theme.ACCENT)); p.drawPath(path)
        p.setBrush(QColor(255, 255, 255)); p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(sx, sy - 18), 3, 3)
        text = label or f"{int(x)}, {int(z)}"
        self._label_pill(p, QPointF(sx, sy - 36), text, QColor(theme.TEXT), QColor(theme.ACCENT))
        p.restore()

    def _label_pill(self, p, c, text, fg, line, font=None):
        p.setFont(font or theme.mono_font(8))
        fm = p.fontMetrics()
        w, h = fm.horizontalAdvance(text) + 14, fm.height() + 6
        r = QRectF(c.x() - w / 2, c.y() - h / 2, w, h)
        # stay inside the map (left of the Layers drawer)
        right = self.width() - self.right_inset - 6
        r.moveLeft(max(6.0, min(r.left(), right - w)))
        r.moveTop(max(6.0, min(r.top(), self.height() - 6 - h)))
        bg = QColor(theme.BG1); bg.setAlpha(235)
        p.setPen(QPen(line, 1)); p.setBrush(bg)
        p.drawRoundedRect(r, h / 2, h / 2)
        p.setPen(fg)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        return r

    # ── measuring tool ──────────────────────────────────────────────────────
    MEASURE_COLOR = "#ffd24a"

    def toggle_measure(self, on=None):
        on = (not self.measuring) if on is None or not isinstance(on, bool) else on
        if not self.MEASURE:
            return
        if not on and self._mcur:
            self._measure_finish()
        self.measuring = on
        self._mhover = None
        if self._ruler is not None and self._ruler.isChecked() != on:
            self._ruler.setChecked(on)
        if on:
            self.setFocus()
        self.update()
        self.measureChanged.emit(on)

    def clear_measures(self):
        self.measures = []
        self._mcur = []
        self.update()

    def _measure_point(self, pos, shift):
        x, z = self.to_world(pos.x(), pos.y())
        x, z = math.floor(x) + 0.5, math.floor(z) + 0.5      # block centres
        if shift and self._mcur:
            ax, az = self._mcur[-1]
            dx, dz = x - ax, z - az
            ang = round(math.atan2(dz, dx) / (math.pi / 4)) * (math.pi / 4)
            d = math.hypot(dx, dz)
            if abs(math.cos(ang)) > 0.5 and abs(math.sin(ang)) > 0.5:
                k = round(d / math.sqrt(2))                  # diagonal: whole blocks on both axes
                x, z = ax + k * math.copysign(1, math.cos(ang)), az + k * math.copysign(1, math.sin(ang))
            else:
                x, z = ax + round(d * math.cos(ang)), az + round(d * math.sin(ang))
        return (x, z)

    def _measure_finish(self):
        if len(self._mcur) >= 2:
            self.measures.append(self._mcur)
        self._mcur = []
        self.update()

    @staticmethod
    def _plen(pts):
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))

    def _paint_measures(self, p: QPainter):
        live = self._mcur + ([self._mhover] if (self.measuring and self._mcur and self._mhover) else [])
        if not (self.measures or live or self.measuring):
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self.MEASURE_COLOR)
        halo = QPen(QColor(0, 0, 0, 160), 4.2); halo.setCapStyle(Qt.PenCapStyle.RoundCap)
        line = QPen(col, 2); line.setStyle(Qt.PenStyle.DashLine); line.setDashPattern([5, 3])
        f = theme.mono_font(8)
        for pts, is_live in [(m, False) for m in self.measures] + ([(live, True)] if len(live) >= 1 else []):
            sp = [QPointF(*self.to_screen(x, z)) for x, z in pts]
            for pen in (halo, line):
                p.setPen(pen)
                for a, b in zip(sp, sp[1:]):
                    p.drawLine(a, b)
            p.setPen(QPen(QColor(255, 255, 255), 1.2)); p.setBrush(col)
            for q in sp[:len(sp) - (1 if is_live and len(sp) > 1 else 0)]:
                p.drawEllipse(q, 3.6, 3.6)
            # per-segment length (only when there is room for it)
            if len(pts) > 2 or not is_live:
                for (a, b), (qa, qb) in zip(zip(pts, pts[1:]), zip(sp, sp[1:])):
                    if math.hypot(qb.x() - qa.x(), qb.y() - qa.y()) < 70 or len(pts) == 2:
                        continue
                    d = math.hypot(b[0] - a[0], b[1] - a[1])
                    self._label_pill(p, (qa + qb) / 2, _fmt_blocks(d), QColor(theme.TEXT2),
                                     QColor(theme.LINE2), theme.mono_font(7.5))
            if len(pts) >= 2:
                tot = self._plen(pts)
                (ax, az), (bx, bz) = pts[0], pts[-1]
                if len(pts) == 2:
                    txt = (f"{_fmt_blocks(tot)}   ΔX {bx - ax:+,.0f}  ΔZ {bz - az:+,.0f}"
                           f"   ·   Nether {_fmt_blocks(tot / 8)}").replace(",", " ")
                else:
                    txt = f"Σ {_fmt_blocks(tot)}   ·   {len(pts) - 1} segments   ·   Nether {_fmt_blocks(tot / 8)}"
                end = sp[-1]
                dy = -18 if end.y() > 40 else 20
                self._label_pill(p, QPointF(end.x(), end.y() + dy), txt, col, col, f)
        if self.measuring:
            hint = ("Measure — click: add a point · double-click / Enter / right-click: finish · "
                    "Shift: straight · Backspace: undo · Esc: leave")
            if not self._mcur:
                hint = "Measure — click on the map to start · Esc or M: leave the tool"
            self._label_pill(p, QPointF((self.width() - self.right_inset) / 2, 22), hint, QColor(theme.TEXT), col, theme.ui_font(8.3))
        p.restore()

    # ── octave arrows ──────────────────────────────────────────────────────
    def _ui_noise(self, noise):
        key = (self.world.key, noise)
        nm = self._ui_libs.get(key)
        if nm is None:
            nm = cw.NoiseMapLib(self.world.seed, nptype=cw.NOISE_PARAMS[noise],
                                large=self.world.large_biomes)
            self._ui_libs[key] = nm
        return nm

    def octave_info(self, noise):
        try:
            return self._ui_noise(noise).octave_info()
        except Exception:
            return None

    def _compute_arrows(self):
        """World-anchored arrow list, recomputed only when the view settles;
        while moving, the cached arrows are simply re-projected (fluid)."""
        noise = self.ov["noise"]
        if not (self.ov["arrows"] and noise in CLIMATE):
            self._arrows = None
            return
        try:
            nm = self._ui_noise(noise)
        except Exception:
            return
        w_world, h_world = self.width() * self.bpp, self.height() * self.bpp
        wx0, wz0 = self.cx - w_world / 2, self.cz - h_world / 2
        dens, note, out = self.ov["arrow_density"], "", []
        if self.ov["arrow_mode"] == "Lattice":
            oc = self.ov["octave"]
            pair, stream = (0, 0) if oc is None else (oc[0], 1 if oc[1] else 0)
            cap = int(max(600, min(9000, round(3600 * dens))))
            res = nm.gen_octave_perlin_vectors(wx0, wz0, wx0 + w_world, wz0 + h_world,
                                               self.ov["arrow_y"], 1, pair, stream, cap=cap)
            if res is None:
                note = "Lattice vectors need a newer libcubiomes (rebuild)."
            else:
                wx, wz, gx, gy, gz = res
                if len(wx) == 0:
                    note = "This octave's lattice is coarser than the view — zoom out."
                for k in range(len(wx)):
                    h = math.hypot(gx[k], gz[k])
                    if h > 1e-9:
                        out.append((wx[k], wz[k], gx[k] / h, gz[k] / h, abs(gy[k]), gy[k], 0.45))
        else:
            import numpy as np
            spacing_px = 46.0 / max(0.25, dens)
            gsc = max(1, int(round(spacing_px * self.bpp)))
            gx0, gz0 = int(math.floor(wx0 / gsc)) - 1, int(math.floor(wz0 / gsc)) - 1
            W = min(110, max(3, int(math.ceil(w_world / gsc)) + 3))
            H = min(90, max(3, int(math.ceil(h_world / gsc)) + 3))
            arr = np.asarray(octave_arrays(nm, gx0, gz0, W, H, gsc, self.ov["octave"]), np.float64)
            gzz, gxx = np.gradient(arr)
            mag = np.hypot(gxx, gzz)
            mmax = float(mag.max()) if mag.size else 0.0
            if mmax > 1e-12:
                for j in range(1, H - 1):
                    for i in range(1, W - 1):
                        mv = mag[j, i]
                        if mv < mmax * 0.045:
                            continue
                        t = min(1.0, mv / mmax)
                        out.append(((gx0 + i) * gsc, (gz0 + j) * gsc, gxx[j, i] / mv, gzz[j, i] / mv,
                                    t, 0.0, 0.32 + 0.68 * t))
        self._arrows = (self.bpp, out, note)
        self.update()

    def _arrow_color(self, dx, dz, t, vy):
        mode = self.ov["arrow_color"]
        if mode in ARROW_UNIFORM:
            return QColor(ARROW_UNIFORM[mode])
        if mode == "Magnitude":
            r, g, b = colorsys.hsv_to_rgb((210.0 - 210.0 * max(0.0, min(1.0, t))) / 360.0, 0.82, 0.97)
        else:
            hue = (math.atan2(dz, dx) / math.pi * 180.0 + 180.0) % 360.0
            v = 0.97 if vy == 0 else (0.75 + 0.25 * max(-1.0, min(1.0, vy)))
            r, g, b = colorsys.hsv_to_rgb(hue / 360.0, 0.74, v)
        return QColor(int(r * 255), int(g * 255), int(b * 255))

    def _paint_arrows(self, p: QPainter):
        if not (self.ov["arrows"] and self.ov["noise"] in CLIMATE) or self.dim != 0:
            return
        if self._arrows is None:
            self._arrow_timer.start()
            return
        _bpp0, arrows, note = self._arrows
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        base = (22.0 if self.ov["arrow_mode"] == "Lattice" else 46.0 / max(0.25, self.ov["arrow_density"]) * 1.15)
        L0 = base * self.ov["arrow_length"]
        W, H = self.width(), self.height()
        for (wx, wz, dx, dz, t, vy, lf) in arrows:
            sx, sy = self.to_screen(wx, wz)
            if sx < -24 or sx > W + 24 or sy < -24 or sy > H + 24:
                continue
            ln = L0 * lf if self.ov["arrow_mode"] != "Lattice" else L0
            ex, ey = sx + dx * ln, sy + dz * ln
            col = self._arrow_color(dx, dz, t, vy)
            pen = QPen(col, 1.8); pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(sx, sy), QPointF(ex, ey))
            a = math.atan2(dz, dx)
            for s in (-0.45, 0.45):
                p.drawLine(QPointF(ex, ey), QPointF(ex - 8 * math.cos(a + s), ey - 8 * math.sin(a + s)))
            if self.ov["arrow_mode"] == "Lattice":
                p.setBrush(col); p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(sx, sy), 2, 2)
        if note:
            p.setPen(QColor(theme.WARN)); p.setFont(theme.ui_font(9, theme.QFont.Weight.DemiBold))
            p.drawText(QPointF(58, 24), note)

    # ── interaction ─────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        if self._pick is not None:
            if e.button() == Qt.MouseButton.LeftButton:
                w = self.to_world(e.position().x(), e.position().y())
                self._pick["start"] = w; self._pick["cur"] = w
                if self._pick["kind"] == "point":
                    r = self._pick_result(); self._pick = None
                    self.setCursor(Qt.CursorShape.CrossCursor); self.update()
                    self.picked.emit(r)
            elif e.button() == Qt.MouseButton.RightButton:
                self.cancel_pick()
            return
        if self._legend_press(e):
            return
        if self.measuring and e.button() == Qt.MouseButton.LeftButton:
            self._mpress = e.position()              # a click adds a point, a drag pans
        if e.button() == Qt.MouseButton.LeftButton:
            self._stop_motion()
            self._drag = (e.position(), self.cx, self.cz)
            self._last_move = (e.position(), time.perf_counter())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._legend_drag is not None:       # sliding over the rows, button down
            kind, num = self._legend_hit(pos)
            show, touched = self._legend_drag
            if kind == "row":
                # every row between the last one and this one (a fast slide
                # skips rows between two mouse events)
                idx = [n for _r, n in self._legend_rows]
                last = self._legend_drag_last if self._legend_drag_last in idx else num
                a, b = sorted((idx.index(last), idx.index(num)))
                for n in idx[a:b + 1]:
                    if n not in touched:
                        touched.add(n)
                        self._legend_set(n, show)
                self._legend_drag_last = num
                self.update()
            return
        if self._drag is None and self.legend:
            kind, _n = self._legend_hit(pos)
            want = Qt.CursorShape.PointingHandCursor if kind in ("row", "head") else None
            if want is not None:
                if self.cursor().shape() != want:
                    self.setCursor(want)
                self._readout.hide()
                return
            if self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
                self.setCursor(Qt.CursorShape.CrossCursor)
        if self._pick is not None and self._pick.get("start") is not None:
            self._pick["cur"] = self.to_world(pos.x(), pos.y())
            self.update()
        if self.measuring:
            self._mhover = self._measure_point(pos, bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            if self._mcur and self._drag is None:
                self.update()
        if self._drag is not None:
            start, cx, cz = self._drag
            self.cx = cx - (pos.x() - start.x()) * self.bpp
            self.cz = cz - (pos.y() - start.y()) * self.bpp
            now = time.perf_counter()
            lp, lt = self._last_move
            dt = max(1e-3, now - lt)
            vx, vz = (pos.x() - lp.x()) / dt, (pos.y() - lp.y()) / dt
            ovx, ovz = self._vel
            self._vel = (0.6 * vx + 0.4 * ovx, 0.6 * vz + 0.4 * ovz)
            try:                                       # (17/10) Settings: no inertia
                from . import prefs as _pf
                if not _pf.get("inertia"):
                    self._vel = (0.0, 0.0)
            except Exception:
                pass
            self._last_move = (pos, now)
            self._view_changed()
        self._hover_pos = pos
        if not self._hover_timer.isActive():
            self._hover_timer.start()

    def mouseReleaseEvent(self, e):
        if self._legend_drag is not None:
            self._legend_drag = None
            return
        if self._pick is not None and self._pick.get("start") is not None \
                and e.button() == Qt.MouseButton.LeftButton:
            self._pick["cur"] = self.to_world(e.position().x(), e.position().y())
            r = self._pick_result()
            self._pick = None
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            self.picked.emit(r)
            return
        if self.measuring and e.button() == Qt.MouseButton.LeftButton and self._mpress is not None:
            d = e.position() - self._mpress
            self._mpress = None
            if abs(d.x()) + abs(d.y()) < 5:
                pt = self._measure_point(e.position(),
                                         bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier))
                if not self._mcur or pt != self._mcur[-1]:
                    self._mcur.append(pt)
                self._drag = None
                self._vel = (0.0, 0.0)
                self.setCursor(Qt.CursorShape.CrossCursor)
                self.update()
                return
        if e.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            start = self._drag[0]
            self._drag = None
            self.setCursor(Qt.CursorShape.CrossCursor)
            d = e.position() - start
            if abs(d.x()) + abs(d.y()) < 5 and not self.measuring:
                # (18/10) a click (not a drag): select the structure under it
                ch = self.chest_hit_at(e.position().x(), e.position().y())   # (31/10) a chest
                if ch is not None:
                    self.open_chest(ch)
                    self._vel = (0.0, 0.0)
                    return
                self.select_structure(self.icon_hit_at(e.position().x(), e.position().y()))
                self._vel = (0.0, 0.0)
                return
            if time.perf_counter() - self._last_move[1] > 0.08:   # stopped before release
                self._vel = (0.0, 0.0)
            if abs(self._vel[0]) > 40 or abs(self._vel[1]) > 40:
                self._clock.restart(); self._anim.start(self._frame_ms())
            else:
                self._vel = (0.0, 0.0)

    def mouseDoubleClickEvent(self, e):
        if self._legend_press(e):               # a quick 2nd click on the legend
            return                              # switches again (no zoom)
        if self.measuring:                      # the 1st click placed the end point
            if e.button() == Qt.MouseButton.LeftButton:
                self._measure_finish()
            return
        if self.visible.get("__strongholds"):
            sh = self.stronghold_near(e.position().x(), e.position().y(), 10)
            if sh is not None:
                self.show_stronghold(*sh)
                return
        self.zoom_smooth(1 / 2, e.position())

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.pixelDelta().y()
        if d and self._legend_hit(e.position())[0] is not None:
            step = max(1, abs(d) // 40)
            self.legend_scroll = max(0, self.legend_scroll - step if d > 0 else self.legend_scroll + step)
            self.update()
            return
        if d:
            try:
                from . import prefs as _pf
                sp = max(0.25, min(3.0, float(_pf.get("zoom_speed"))))
            except Exception:
                sp = 1.0
            self.zoom_smooth(0.8 ** (d / 120.0 * sp), e.position())

    def leaveEvent(self, _e):
        self._readout.hide()

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape and getattr(self, "selected", None) is not None \
                and self._pick is None and not self.measuring:
            self.select_structure(None)
            return
        if k == Qt.Key.Key_Escape and self._pick is not None:
            self.cancel_pick()
            return
        if self.measuring:
            if k == Qt.Key.Key_Escape:
                if self._mcur:
                    self._mcur = []; self.update()
                else:
                    self.toggle_measure(False)
                return
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._measure_finish(); return
            if k == Qt.Key.Key_Backspace:
                if self._mcur:
                    self._mcur.pop()
                elif self.measures:
                    self._mcur = self.measures.pop()[:-1]     # reopen the last line
                self.update(); return
        if k == Qt.Key.Key_M and self.MEASURE and not (e.modifiers() & (
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self.toggle_measure(); return
        if k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_smooth(1 / 2)
        elif k == Qt.Key.Key_Minus:
            self.zoom_smooth(2)
        elif k == Qt.Key.Key_Home:
            self.center_on(0, 0)
        elif k == Qt.Key.Key_G and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.goto_dialog()
        elif (k in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
              and getattr(self, "arrow_handler", None) is not None):
            # a page can take the arrows (Sessions: ↑ / ↓ = previous / next
            # result, ← / → nothing — moving the map was useless there, 01/10)
            self.arrow_handler(k)
        else:
            step = 90 * self.bpp
            moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
                     Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
            if k in moves:
                dx, dz = moves[k]
                self.cx += dx; self.cz += dz
                self._view_changed()
            else:
                super().keyPressEvent(e)

    def _prestart_3d(self, x, z):
        """(06/12) "View in 3D" hovered: a part of the 3D view's processes start now, ready for (x, z)."""
        try:
            seed, mc, large = self.world.key
            from .view3d import prestart
            prestart(seed, mc, large, x, z, None)        # the version is looked up in its thread
        except Exception:
            pass

    def open_3d(self, x, z):
        """(21/11) The 3D view of the world around (x, z)."""
        seed, mc, large = self.world.key
        try:
            import world3d as w3
            ver = w3.data_for(mc).get("version")
            if w3.data_for(mc).get("surface_rule") is None:
                raise ValueError("the 3D view doesn't support this version yet")
        except Exception as ex:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "3D view", str(ex))
            return
        from .view3d_intro import confirm_first          # (09/12) the first time ever: a short note
        if not confirm_first(self.window()):
            return
        from .view3d import View3DWindow
        w = View3DWindow(seed, mc, x, z, large=large, version=ver)
        self._v3d = getattr(self, "_v3d", [])
        self._v3d = [v for v in self._v3d if v.isVisible()] + [w]
        w.show()

    def contextMenuEvent(self, e):
        if self._pick is not None:
            return
        if self.measuring and self._mcur:            # right-click = finish the line
            self._measure_finish()
            return
        x, z = (int(math.floor(v)) for v in self.to_world(e.pos().x(), e.pos().y()))
        m = QMenu(self)
        # (06/12) "View in 3D" first, as a coloured banner (it was one line among the others)
        want_3d = []
        if self.dim == 0 and self.world.mc >= cw.MC_VERSIONS["Java 1.18"]:
            from .menu_banner import add_banner
            add_banner(m, "cube3d", "View in 3D", f"Fly over the real world at X {x}, Z {z}",
                       lambda: want_3d.append(True), on_hover=lambda: self._prestart_3d(x, z))
            m.addSeparator()
        # (18/10) a structure under the cursor: its bubble only (no menu as well:
        # two bubbles at once, Édouard) — the /tp are copied from the bubble
        shit = self.icon_hit_at(e.pos().x(), e.pos().y())
        if shit is None:                              # (31/10) on its plan / pieces
            shit = self.area_hit_at(e.pos().x(), e.pos().y())
        if shit is not None:
            self.select_structure(shit)
            return
        s_acts = {}
        # (10/10) a 1.16 dungeon / lava lake under the cursor
        ft = self.feature116_at(e.pos().x(), e.pos().y())
        a_ftp = a_fck = a_fall = a_floot = None
        if ft is not None:
            key = "dungeon" if ft.kind == 0 else "lava_lake"
            t = m.addAction(struct_icons.icon(key, 16), ft.text()); t.setEnabled(False)
            if ft.kind == 0:                         # (30/10) its chests
                a_floot = m.addAction("Loot of this dungeon…")
            a_ftp = m.addAction(f"Copy {ft.tp(self.world.seed)}")
            if int(self.world.mc) in (19, 20):
                a_fck = m.addAction("Check it with Minecraft 1.16.1")
            m.addSeparator()
        n_vis = sum(1 for _x, _y, f in getattr(self, "_f116_hits", ()) if not f.real) \
            if int(self.world.mc) in (19, 20) else 0
        if n_vis:                                # (10/10 bis) the uncertain ones only
            a_fall = m.addAction(f"Check the {min(n_vis, 300)} unsure dungeons / lava lakes on screen "
                                 "with Minecraft")
            m.addSeparator()
        sh = (self.stronghold_near(e.pos().x(), e.pos().y())
              if self.visible.get("__strongholds") and self.dim == 0 else None)
        a_sh = a_all = None
        if sh is not None:
            a_sh = m.addAction(struct_icons.icon("stronghold", 16), f"Stronghold details  ({sh[0]}, {sh[1]})…")
            a_all = m.addAction("All strongholds of this seed…")
            m.addSeparator()
        a_clim = None
        if self.dim == 0 and self.world.mc >= cw.MC_VERSIONS["Java 1.18"]:   # (19/10)
            a_clim = m.addAction(f"Climate requirements of {self._biome_at(x, z)}…")
            m.addSeparator()
        a1 = m.addAction(f"Copy coordinates   {x}, {z}")
        a2 = m.addAction("Copy /tp command" + {-1: "  (Nether)", 1: "  (End)"}.get(self.dim, ""))
        m.addSeparator()
        # (q445) « Centre map here » removed: dragging the map does it, Ctrl+G for exact coordinates
        a4 = m.addAction("Go to coordinates…\tCtrl+G")
        a5 = m.addAction("Paste seed + coordinates…\tCtrl+Shift+V")
        a_me = a_mc = a_pin = None
        if self.pin is not None and self.pin[3] != self.world.seed:
            self.pin = None
        if self.MEASURE or self.measures or self.pin is not None:
            m.addSeparator()
        if self.MEASURE:
            a_me = m.addAction(icons.icon("ruler", 16), ("Stop measuring" if self.measuring
                                                          else "Measure distances") + "\tM")
        if self.measures:
            a_mc = m.addAction(f"Clear measurements ({len(self.measures)})")
        if self.pin is not None:
            a_pin = m.addAction(icons.icon("pin", 16), "Remove the pin")
        act = m.exec(e.globalPos())
        if want_3d:
            self.open_3d(x, z)
            return
        if act is not None and act is a_clim:
            self.show_biome_climate(x, z)
            return
        if act is not None and act in s_acts:
            QGuiApplication.clipboard().setText(s_acts[act])
            return
        if act is not None and act is a5:
            w = self.window()
            if hasattr(w, "paste_seed_coords"):
                w.paste_seed_coords()
            return
        if act is not None and act is a_me:
            self.toggle_measure(); return
        if act is not None and act is a_mc:
            self.clear_measures(); return
        if act is not None and act is a_pin:
            self.clear_pin(); return
        cb = QGuiApplication.clipboard()
        if act is not None and act is a_floot:
            seed, mc, _large = self.world.key
            from .loot_dialog import LootDialog
            d = LootDialog("dungeon", seed, mc, ft.x, ft.z,
                           f"Dungeon  X {ft.x}  Y {ft.y}  Z {ft.z}", self.window())
            d.show()
            return
        if act is not None and act is a_ftp:
            cb.setText(ft.tp(self.world.seed)); return
        if act is not None and act is a_fck:
            self.check_features116([ft]); return
        if act is not None and act is a_fall:
            vis = [f for (_x, _y, f) in self._f116_hits if not f.real]
            cx, cy = self.width() / 2, self.height() / 2
            vis.sort(key=lambda f: sum((a - b) ** 2 for a, b in zip(self.to_screen(f.x, f.z), (cx, cy))))
            self.check_features116(vis[:300]); return
        if act is not None and act is a_sh:
            self.show_stronghold(*sh)
            return
        if act is not None and act is a_all:
            self.show_all_strongholds()
            return
        if act is a1:
            cb.setText(f"{x} {z}")
        elif act is a2:
            cb.setText(self.tp_command(x, z))
        elif act is not None and act is a4:
            self.goto_dialog()

    def show_biome_climate(self, x=None, z=None):
        """(19/10) the climate requirements of every biome; at (x, z): that
        biome, with the spot's values."""
        from .biome_climate_dialog import BiomeClimateDialog
        pt = bid = None
        where = ""
        if x is not None:
            pt = self.climate_point(x, z)
            try:
                bid = self._ui_lib(0).get_biome_at(x, z, scale=1, y=320)
            except Exception:
                bid = None
            where = f"X {x}  Z {z}"
        dlg = BiomeClimateDialog(self.world.mc, biome=bid, point=pt, where=where, parent=self)
        dlg.exec(); dlg.deleteLater()

    def goto_dialog(self):
        txt, ok = QInputDialog.getText(self, "Go to coordinates", "X, Z  (blocks):",
                                       text=f"{int(self.cx)}, {int(self.cz)}")
        if not ok:
            return
        parts = [t for t in txt.replace(",", " ").split() if t]
        try:
            x, z = int(float(parts[0])), int(float(parts[-1]))
        except (ValueError, IndexError, OverflowError):
            return
        if abs(x) >= 2 ** 31 or abs(z) >= 2 ** 31:
            return                              # (11/12) not a coordinate (a seed typed in, say)
        self.center_on(x, z)

    # ── read-out ────────────────────────────────────────────────────────────
    def _ui_lib(self, dim=0):
        key = (self.world.key, "lib", dim)
        lib = self._ui_libs.get(key)
        if lib is None:
            lib = cw.make_worker_lib()
            lib.setup_and_seed(self.world.mc, self.world.seed, large_biomes=self.world.large_biomes,
                               dim=dim)
            self._ui_libs[key] = lib
        return lib

    def _biome_at(self, x, z):
        dim = self.dim
        scale = 1 if (dim or self.world.mc >= cw.MC_VERSIONS["Java 1.18"]) else 4
        try:
            bid = self._ui_lib(dim).get_biome_at(x, z, scale=scale, y=(0 if dim else 320))
        except Exception:
            return "?"
        try:                        # (17/10) the version's own name (Mountains in 1.16…)
            from biome_catalog import biome_name_for
            return biome_name_for(int(self.world.mc), int(bid))
        except Exception:
            return cw.BIOME_NAMES.get(bid, f"biome {bid}")

    def _noise_at(self, x, z):
        noise = self.ov["noise"]
        try:
            if noise in CLIMATE:
                # (22/10) at the spot's 1:4 cell, like the search conditions and the
                # small T H C E W read-out (was the block-level value: a few
                # hundredths apart from it)
                v = float(octave_arrays(self._ui_noise(noise), x >> 2, z >> 2, 1, 1, 4,
                                        self.ov["octave"])[0, 0])
                reg = "" if self.ov["octave"] else npal.regime_label_at(noise, v)
                return f"{noise} {v:+.4f}" + (f" · {reg}" if reg else "")
            if noise == "Approx height":
                key = (self.world.key, "height")
                hm = self._ui_libs.get(key)
                if hm is None:
                    hm = cw.HeightMapLib(self._ui_lib()); hm.set_seed(self.world.seed)
                    self._ui_libs[key] = hm
                h, _ = hm.gen_height_grid(x >> 2, z >> 2, 1, 1)
                return f"≈ Y {float(h[0, 0]):.0f}"
            if noise == "Exact Y" and int(self.world.mc) in (19, 20):     # (10/10 bis)
                import feature116 as _f116
                y = int(_f116.surface_grid(self.world.mc, self.world.seed, x, z, 1, 1, 1,
                                           self.ov["caves"])[0, 0])
                return f"Y {y}"
            if noise == "Exact Y":
                key = (self.world.key, "terrain")
                eng = self._ui_libs.get(key)
                if eng is None:
                    import terrain
                    eng = terrain.TerrainEngine(self.world.seed, self.world.mc, bool(self.world.key[2]))
                    self._ui_libs[key] = eng
                return f"Y {eng.exact_y(x, z, caves=self.ov['caves'])}"
        except Exception:
            return ""
        return ""

    def _do_readout(self):
        if self._hover_pos is None or not self.rect().contains(self._hover_pos.toPoint()):
            return
        x, z = (int(math.floor(v)) for v in self.to_world(self._hover_pos.x(), self._hover_pos.y()))
        name = self._biome_at(x, z)
        extra = self._noise_at(x, z) if (self.ov["noise"] and self.dim == 0) else ""
        if self._end_height():              # (18/10) as cubiomes-viewer: « Y~n »
            try:
                y = float(self._ui_lib().end_height_grid(x, z, 1, 1, 1)[0, 0])
                extra = f"Y~{int(math.floor(y))}" if y > 0 else "void"
            except Exception:
                extra = ""
        ft = self.feature116_at(self._hover_pos.x(), self._hover_pos.y())   # (10/10)
        if ft is not None:
            ok = getattr(self, "f116_checked", {}).get((self.world.seed, ft.kind, ft.x, ft.y, ft.z),
                                                       True if ft.real else None)
            import feature116 as _f116
            ry = _f116.real_y(self.world.seed, ft)
            extra = (extra + "    ·    " if extra else "") + ft.text() + (
                "  ✓ exact terrain" if (ft.real and ok) else
                (f"  ✓ in Minecraft" + (f", top lava Y {ry}" if ry is not None else ""))
                if ok else ("  ✗ not generated" if ok is False else "  ? potential (not checked)"))
        chh = self.chest_hit_at(self._hover_pos.x(), self._hover_pos.y())       # (31/10)
        if chh is not None:
            c = chh[5]
            extra = (extra + "    ·    " if extra else "") + \
                f"{self.chest_label(c[3])}  X {c[0]} Y {c[1]} Z {c[2]}  —  click: its loot"
        base = f"X {x}    Z {z}    ·    {name}" + (f"    ·    {extra}" if extra else "")
        clim = self._climate_readout(x, z)
        if clim:
            # (19/10) the 5 climate noises of the spot, small, whatever the layer
            import html as _html
            self._readout.setTextFormat(Qt.TextFormat.RichText)
            self._readout.setText(
                f"<span style='white-space:pre'>{_html.escape(base)}</span>"
                f"<span style='white-space:pre; color:{theme.TEXT3}; font-size:8pt'>"
                f"      {_html.escape(clim)}</span>")
        else:
            self._readout.setTextFormat(Qt.TextFormat.PlainText)
            self._readout.setText(base)
        self._readout.show()
        self._place_readout()
        self.hover.emit(x, z, name)

    def climate_point(self, x, z):
        """(19/10) [T, H, C, E, D, W] ×10000 at (x, z) — overworld 1.18+ only,
        depth taken as the surface (0) — or None."""
        if self.dim != 0 or self.world.mc < cw.MC_VERSIONS["Java 1.18"]:
            return None
        try:
            r = self._ui_lib(0).climate_at(x, z, 320)
        except Exception:
            return None
        if r is None:
            return None
        np6 = list(r[1]); np6[4] = 0
        return np6

    def climate_raw(self, x, z):
        """(22/10) the 5 climate noises at the spot's 1:4 cell, as the noise maps
        and the search conditions (climate min/max, GPU tests) read them: no
        biome shift. ×10000, or None outside a 1.18+ overworld."""
        if self.dim != 0 or self.world.mc < cw.MC_VERSIONS["Java 1.18"]:
            return None
        out = {}
        try:
            for k, nm in (("T", "Temperature"), ("H", "Humidity"), ("C", "Continentalness"),
                          ("E", "Erosion"), ("W", "Weirdness")):
                v = float(self._ui_noise(nm).gen_noise_grid(x >> 2, z >> 2, 1, 1, 4)[0, 0])
                out[k] = int(round(v * 10000))
        except Exception:
            return None
        return out

    def _climate_readout(self, x, z):
        p = self.climate_raw(x, z)
        if p is None:
            return ""
        return "  ".join(f"{k} {p[k]:+d}" for k in ("T", "H", "C", "E", "W"))

    def _update_readout(self, pos):          # kept for tests / external callers
        self._hover_pos = pos
        self._do_readout()
