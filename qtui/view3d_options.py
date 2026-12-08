"""qtui/view3d_options.py — (26/11) the 3D view's settings (27/11: in SSA's Settings style — a sidebar of pages,
rows in rounded groups): Display (quality preset, screen, frame rate, FOV), World (render distance in chunks,
distant terrain, horizon), Lighting (shadows, reflections, ambient occlusion, clouds, fog), Colours, Controls
(mouse sensitivity, look mode, flying) and Keys.

Everything is saved at once in QSettings under "view3d/…". The first time, the view starts in Low (any PC).
The distances need the world to be generated again ("Apply distances"); VSync applies when the view opens.
"""
import math
import os

from PySide6.QtCore import QRectF, QSettings, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider,
                               QVBoxLayout, QWidget)

KEY = "view3d/"

# the presets' part of the settings; distances: radius (chunks of full detail), far_lod (blocks of distant terrain
# made from the real blocks), lod (blocks of coarse horizon), far_quality (FAR_LEVELS)
PRESETS = {
    "Low":    {"radius": 6, "far_lod": 384, "lod": 768, "far_quality": 0, "shadow_q": 1, "ssr": False,
               "ssao": False, "fxaa": True, "bloom": False, "clouds": True},
    "Medium": {"radius": 8, "far_lod": 512, "lod": 1024, "far_quality": 1, "shadow_q": 2, "ssr": True,
               "ssao": False, "fxaa": True, "bloom": True, "clouds": True},
    "High":   {"radius": 8, "far_lod": 768, "lod": 1024, "far_quality": 1, "shadow_q": 3, "ssr": True,
               "ssao": True, "fxaa": True, "bloom": True, "clouds": True},
    "Ultra":  {"radius": 12, "far_lod": 1024, "lod": 2048, "far_quality": 2, "shadow_q": 4, "ssr": True,
               "ssao": True, "fxaa": True, "bloom": True, "clouds": True},
}
PRESET_KEYS = set().union(*PRESETS.values())

ACTIONS = [("forward", "Forward"), ("back", "Back"), ("left", "Strafe left"), ("right", "Strafe right"),
           ("up", "Fly up"), ("down", "Fly down"), ("sprint", "Sprint")]

DEFAULTS = dict(PRESETS["Low"], **{
    "preset": "Low",
    "fog": 1.0, "exposure": 1.0, "contrast": 1.0, "saturation": 1.0, "fov": 70.0,
    # (27/11) frame rate and controls
    "max_fps": 60, "vsync": True, "fullscreen": True, "hud": True, "info": True, "noises": True, "time_of_day": 0.30, "stream": True,
    "shader_pack": "",
    "mouse_mode": "capture", "sensitivity": 1.0, "invert_y": False,
    "fly_speed": 20.0, "sprint_mul": 2.5, "smooth": True, "fly_pitch": False,
})

SHADOWS = ["Off", "Low (1 cascade)", "Medium (2 cascades)", "High (3 cascades)", "Ultra (3 cascades, 4096)"]

DISTANCES = ("radius", "far_lod", "lod", "far_quality")

# the distant terrain's cells: 1 block out to the first distance, 2 to the second, 4 to the third, then 8
FAR_LEVELS = ((128, 256, 448), (256, 448, 640), (384, 640, 960))
FAR_NAMES = ["Low", "Medium", "High"]

FPS_STEPS = list(range(30, 261, 10))          # + Unlimited, like the game's slider


def far_levels(s):
    return FAR_LEVELS[max(0, min(len(FAR_LEVELS) - 1, int(s.get("far_quality", 1))))]


def default_keys():
    """W A S D, or Z Q S D on a French / Belgian keyboard (AZERTY); Space, Shift, Ctrl."""
    keys = {"forward": Qt.Key.Key_W, "back": Qt.Key.Key_S, "left": Qt.Key.Key_A, "right": Qt.Key.Key_D,
            "up": Qt.Key.Key_Space, "down": Qt.Key.Key_Shift, "sprint": Qt.Key.Key_Control}
    try:
        loc = QGuiApplication.inputMethod().locale()
        from PySide6.QtCore import QLocale
        if loc.language() == QLocale.Language.French and loc.territory() != QLocale.Country.Canada:
            keys["forward"], keys["left"] = Qt.Key.Key_Z, Qt.Key.Key_Q
    except Exception:
        pass
    return {k: int(v) for k, v in keys.items()}


def key_name(k):
    names = {int(Qt.Key.Key_Shift): "Shift", int(Qt.Key.Key_Control): "Ctrl", int(Qt.Key.Key_Alt): "Alt",
             int(Qt.Key.Key_Meta): "Meta", int(Qt.Key.Key_Space): "Space"}
    return names.get(int(k)) or QKeySequence(int(k)).toString() or f"key {int(k)}"


def load():
    """The saved settings, completed with the defaults (types kept)."""
    qs = QSettings("SSA", "SimpleSeedAnalyser")
    out = {}
    for k, d in DEFAULTS.items():
        v = qs.value(KEY + k, d)
        try:
            if isinstance(d, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")
            elif isinstance(d, int):
                v = int(v)
            elif isinstance(d, float):
                v = float(v)
            else:
                v = str(v)
        except (TypeError, ValueError):
            v = d
        out[k] = v
    out["far_lod"] = min(out["far_lod"], out["lod"])
    # (04/12) the 3D view opens in full screen: once, the saved "off" (F11 used to save it) becomes on
    try:
        if int(qs.value(KEY + "full_v", 0)) < 2:
            out["fullscreen"] = True
            qs.setValue(KEY + "fullscreen", True)
            qs.setValue(KEY + "full_v", 2)
    except (TypeError, ValueError):
        pass
    dk = default_keys()
    for a, _ in ACTIONS:
        try:
            out["key_" + a] = int(qs.value(KEY + "key_" + a, dk[a]))
        except (TypeError, ValueError):
            out["key_" + a] = dk[a]
    return out


def save(s):
    qs = QSettings("SSA", "SimpleSeedAnalyser")
    for k in list(DEFAULTS) + ["key_" + a for a, _ in ACTIONS]:
        if k in s:
            qs.setValue(KEY + k, s[k])


def apply_gl(gl, s):
    """The settings that apply at once: look, frame rate, controls."""
    gl.shadow_q = int(s["shadow_q"])
    gl.ssr, gl.ssao, gl.fxaa, gl.bloom = bool(s["ssr"]), bool(s["ssao"]), bool(s["fxaa"]), bool(s["bloom"])
    gl.clouds = 1.0 if s["clouds"] else 0.0
    gl.fog, gl.exposure = float(s["fog"]), float(s["exposure"])
    gl.contrast, gl.saturation = float(s["contrast"]), float(s["saturation"])
    gl.fov = float(s["fov"])
    gl.time_of_day = float(s["time_of_day"])
    gl.max_fps = int(s["max_fps"])
    gl.mouse_mode = s["mouse_mode"] if s["mouse_mode"] in ("capture", "drag") else "capture"
    if gl.mouse_mode != "capture":
        gl.release_mouse()
    gl.sensitivity, gl.invert_y = float(s["sensitivity"]), bool(s["invert_y"])
    gl.speed, gl.sprint_mul = float(s["fly_speed"]), float(s["sprint_mul"])
    gl.smooth, gl.fly_pitch = bool(s["smooth"]), bool(s["fly_pitch"])
    gl.binds = {a: {int(s["key_" + a])} for a, _ in ACTIONS}
    gl.update()


def _clock(t):
    m = int(round(float(t) * 24 * 60)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


class _Slider(QWidget):
    """A slider over [lo, hi] with its value shown; log=True: geometric steps; labels: {value: text}."""
    changed = Signal(float)

    def __init__(self, lo, hi, step, fmt="{:.2f}", log=False, special=None, parent=None):
        super().__init__(parent)
        self.lo, self.hi, self.step, self.fmt, self.log, self.special = lo, hi, step, fmt, log, special or {}
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.s = QSlider(Qt.Orientation.Horizontal)
        n = 200 if log else int(round((hi - lo) / step))
        self.s.setRange(0, n)
        self.lab = QLabel()
        self.lab.setMinimumWidth(76)
        self.lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(self.s, 1)
        h.addWidget(self.lab)
        self.s.valueChanged.connect(self._moved)

    def value(self):
        if self.log:
            v = math.exp(math.log(self.lo) + self.s.value() / 200 * (math.log(self.hi) - math.log(self.lo)))
            return float(f"{v:.3g}")
        return self.lo + self.s.value() * self.step

    def setValue(self, v):
        if self.log:
            v = min(max(float(v), self.lo), self.hi)
            t = (math.log(v) - math.log(self.lo)) / (math.log(self.hi) - math.log(self.lo))
            self.s.blockSignals(True)
            self.s.setValue(int(round(t * 200)))
            self.s.blockSignals(False)
            self._show(v)
            return
        self.s.blockSignals(True)
        self.s.setValue(int(round((float(v) - self.lo) / self.step)))
        self.s.blockSignals(False)
        self._show(self.value())

    def _show(self, v):
        self.lab.setText(self.special.get(v, None) or (self.fmt(v) if callable(self.fmt) else self.fmt.format(v)))

    def _moved(self, _):
        self._show(self.value())
        self.changed.emit(self.value())


class _KeyButton(QPushButton):
    """A key binding: click, then press the key (Esc: keep the old one)."""
    picked = Signal(int)

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = int(key)
        self.waiting = False
        self.setMinimumWidth(110)
        self.clicked.connect(self._wait)
        self._show()

    def _show(self):
        self.setText("> press a key <" if self.waiting else key_name(self.key))

    def set_key(self, k):
        self.key = int(k)
        self.waiting = False
        self._show()

    def _wait(self):
        self.waiting = True
        self._show()
        self.grabKeyboard()

    def keyPressEvent(self, e):
        if not self.waiting:
            return super().keyPressEvent(e)
        self.releaseKeyboard()
        self.waiting = False
        if e.key() != Qt.Key.Key_Escape:
            self.key = int(e.key())
            self.picked.emit(self.key)
        self._show()

    def focusOutEvent(self, e):
        if self.waiting:
            self.releaseKeyboard()
            self.waiting = False
            self._show()
        super().focusOutEvent(e)


class _Segmented(QWidget):
    """(27/11) a row of choices, the chosen one lit in the accent colour (Low | Medium | High…)."""
    changed = Signal(int)

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.items = list(items)
        self.cur = 0
        self.hover = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        fm = self.fontMetrics()
        self.w = max(fm.horizontalAdvance(t) for t in self.items) + 26
        self.setFixedHeight(32)
        self.setFixedWidth(self.w * len(self.items) + 8)

    def sizeHint(self):
        return QSize(self.width(), 32)

    def setCurrentIndex(self, i, emit=False):
        i = max(0, min(len(self.items) - 1, int(i)))
        if i != self.cur:
            self.cur = i
            self.update()
            if emit:
                self.changed.emit(i)

    def currentIndex(self):
        return self.cur

    def currentText(self):
        return self.items[self.cur]

    def setCurrentText(self, t, emit=True):
        if t in self.items:
            self.setCurrentIndex(self.items.index(t), emit)

    def _at(self, x):
        k = int((x - 4) // self.w)
        return k if 0 <= k < len(self.items) else -1

    def mouseMoveEvent(self, e):
        k = self._at(e.position().x())
        if k != self.hover:
            self.hover = k
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        k = self._at(e.position().x())
        if k >= 0 and k != self.cur:
            self.cur = k
            self.update()
            self.changed.emit(k)

    def paintEvent(self, _e):
        from qtui import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        bg = QColor(theme.TEXT)
        bg.setAlphaF(0.06)
        line = QColor(theme.LINE)
        p.setPen(QPen(line, 1))
        p.setBrush(bg)
        p.drawRoundedRect(r, 9, 9)
        acc = QColor(theme.ACCENT)
        for k, t in enumerate(self.items):
            cr = QRectF(4 + k * self.w, 3, self.w, self.height() - 6)
            if k == self.cur:
                f = QColor(acc)
                f.setAlphaF(0.28)
                e = QColor(acc)
                e.setAlphaF(0.75)
                p.setPen(QPen(e, 1))
                p.setBrush(f)
                p.drawRoundedRect(cr.adjusted(1, 0, -1, 0), 7, 7)
            elif k == self.hover:
                h = QColor(theme.TEXT)
                h.setAlphaF(0.07)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(h)
                p.drawRoundedRect(cr.adjusted(1, 0, -1, 0), 7, 7)
            p.setPen(QColor(theme.TEXT if k == self.cur else theme.TEXT2))
            f = p.font()
            f.setBold(k == self.cur)
            p.setFont(f)
            p.drawText(cr, Qt.AlignmentFlag.AlignCenter, t)


class GraphicsDialog(QDialog):
    """(27/11) the 3D view's Settings: every change applies and is saved at once; the distances when "Apply
    distances" generates the world again."""
    regenerate = Signal()

    # key, title, icon, workspace colour, line under the title
    PAGES = [("display", "Display", "eye", "map", "Quality, screen, frame rate and field of view."),
             ("shaders", "Shaders", "layers", "drawing", "A Minecraft shader pack drawing the view (Photon is included)."),
             ("world", "World", "globe", "sessions", "How far the world is drawn (in chunks, like the game)."),
             ("lighting", "Lighting", "spark", "loot", "Time of day, sky, shadows, reflections and ambient light."),
             ("colours", "Colours", "palette", "drawing", "Brightness and colour grading."),
             ("controls", "Controls", "crosshair", "seedcrack", "Mouse sensitivity, looking around and flying."),
             ("keys", "Keys", "keyboard", "home", "Which key does what (click one, then press the new key).")]

    def __init__(self, view, parent=None):
        super().__init__(parent or view)
        from qtui import icons, motion, theme
        from qtui.settings_dialog import SettingsNav
        self.setWindowTitle("3D view settings")
        self.resize(940, 640)
        self.view = view
        self.s = load()
        self._busy = False
        self._group = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(10, 10, 10, 0)
        row.setSpacing(10)
        outer.addLayout(row, 1)
        side = QFrame()
        side.setObjectName("SidePanel")
        side.setFixedWidth(214)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(12, 16, 12, 12)
        sv.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(10)
        mk = QLabel()
        mk.setFixedSize(26, 26)
        mk.setPixmap(icons.pixmap("gear", 22, theme.ACCENT))
        top.addWidget(mk)
        tt = QLabel("Settings")
        tt.setObjectName("PageTitle")
        top.addWidget(tt)
        top.addStretch(1)
        sv.addLayout(top)
        sub = QLabel("3D view")
        sub.setObjectName("Muted")
        sv.addWidget(sub)
        self.nav = SettingsNav([(k, lab, ic, ws) for k, lab, ic, ws, _d in self.PAGES])
        sv.addWidget(self.nav, 1)
        # (27/11) what the bar under the view did
        self.shot = QPushButton("  Screenshot")
        self.shot.setToolTip("F2")
        self.shot.setIcon(icons.icon("image", 16))
        self.shot.clicked.connect(lambda: self.view._screenshot())
        sv.addWidget(self.shot)
        self.back = QPushButton("  Back to the view")
        self.back.setToolTip("Esc")
        self.back.setIcon(icons.icon("play", 16))
        self.back.setProperty("kind", "primary")
        self.back.clicked.connect(self.close)
        sv.addWidget(self.back)
        row.addWidget(side)
        self.stack = motion.FadeStack(slide=16, ms=220)
        row.addWidget(self.stack, 1)
        for key, label, ic, ws, line in self.PAGES:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.Shape.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            inner = QWidget()
            inner.setProperty("ws", ws)
            lay = QVBoxLayout(inner)
            lay.setContentsMargins(18, 14, 18, 18)
            lay.setSpacing(8)
            lay.addWidget(self._header(label, ic, ws, line))
            lay.addSpacing(4)
            self._group = None
            getattr(self, f"_page_{key}")(lay)
            lay.addStretch(1)
            sc.setWidget(inner)
            self.stack.addWidget(sc)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)
        bar = QFrame()
        bar.setObjectName("SetBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(8)
        self.note = QLabel("Changes apply at once and are kept.")
        self.note.setObjectName("Muted")
        bl.addWidget(self.note, 1)
        self.apply_d = QPushButton("Apply distances")
        self.apply_d.setProperty("kind", "primary")
        self.apply_d.setToolTip("Generates the world again around the camera with the new distances")
        bl.addWidget(self.apply_d)
        outer.addWidget(bar)

        self._fill()
        self._connect()
        self._dist_state()
        self._pack_note()

    # ── layout helpers ──
    def _header(self, label, ic, ws, sub):
        from qtui import brand, theme
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(14)
        tile = QLabel()
        tile.setFixedSize(46, 46)
        tile.setPixmap(brand.icon_tile(ic, theme.ws_color(ws), 46, 24))
        h.addWidget(tile)
        v = QVBoxLayout()
        v.setSpacing(2)
        t = QLabel(label)
        t.setObjectName("SetPageTitle")
        v.addWidget(t)
        s = QLabel(sub)
        s.setObjectName("Muted")
        s.setWordWrap(True)
        v.addWidget(s)
        h.addLayout(v, 1)
        return w

    def _section(self, lay, text):
        from qtui.settings_dialog import SetGroup
        from qtui.widgets import section_title
        lab = section_title(text)
        lab.setObjectName("SetSection")
        lay.addSpacing(6)
        lay.addWidget(lab)
        self._group = SetGroup()
        self._group.label = lab
        lay.addWidget(self._group)

    def _row(self, lay, title, desc, control):
        from qtui.settings_dialog import SetGroup, SettingRow
        if self._group is None:
            self._group = SetGroup()
            lay.addWidget(self._group)
        r = SettingRow(title, desc, control)
        self._group.add(r)
        return r

    @staticmethod
    def _switch():
        from qtui.settings_dialog import Switch
        return Switch(False)

    @staticmethod
    def _slider(*a, **k):
        w = _Slider(*a, **k)
        w.setFixedWidth(300)
        return w

    # ── pages ──
    def _page_display(self, lay):
        self._section(lay, "Quality")
        self.preset = _Segmented(list(PRESETS) + ["Custom"])
        self._row(lay, "Graphics", "Low runs on any PC; Ultra wants a strong graphics card and many cores. "
                  "Changing any quality setting makes it Custom.", self.preset)
        self._section(lay, "Screen")
        self.fullscreen = self._switch()
        self._row(lay, "Fullscreen", "The 3D view opens in full screen. F11 switches for this view only.",
                  self.fullscreen)
        self.hud = self._switch()
        self._row(lay, "Overlays", "Frame rate, flying speed and the generation top left, the position card top "
                  "right (F3 shows / hides them all).", self.hud)
        self.info = self._switch()
        self._row(lay, "Position card", "Seed, version, coordinates, facing and biome, top right. Enter: a /tp to "
                  "copy.", self.info)
        self.noises = self._switch()
        self._row(lay, "Noise values", "Temperature, humidity, continentalness, erosion, depth, weirdness and peaks "
                  "& valleys where you are (1.18+), in the position card.", self.noises)
        self.max_fps = self._slider(FPS_STEPS[0], FPS_STEPS[-1] + 10, 10, "{:.0f} fps",
                                    special={FPS_STEPS[-1] + 10: "Unlimited"})
        self._row(lay, "Max framerate", "Frames per second at most. Unlimited: as many as the PC can draw.",
                  self.max_fps)
        self.vsync = self._switch()
        self._row(lay, "VSync", "Frames in step with the screen: no tearing, at most its refresh rate. "
                  "Applies the next time the 3D view opens.", self.vsync)
        self.fov = self._slider(30, 110, 1, "{:.0f}", special={70: "Normal", 110: "Quake Pro"})
        self._row(lay, "Field of view", "How wide you see, like the game's FOV.", self.fov)

    def _page_shaders(self, lay):
        from PySide6.QtWidgets import QFileDialog
        self._section(lay, "Shader pack")
        self.pack_choice = _Segmented(["Off", "Photon", "Other"])
        self._row(lay, "Shaders", "Off: SSA's own look. Photon: the shader pack by SixthSurge, as in the game "
                  "with Iris or OptiFine. Other: a pack of yours (.zip).", self.pack_choice)
        self.pack_file = QPushButton("Choose a pack…")
        self.pack_file.setToolTip("A Minecraft shader pack (.zip) for Iris / OptiFine")

        def choose():
            path, _ = QFileDialog.getOpenFileName(self, "Shader pack", "", "Shader pack (*.zip)")
            if path:
                self._set("shader_pack", path, preset=False)
                self._fill()
                self._pack_note()
        self.pack_file.clicked.connect(choose)
        self.pack_name = QLabel("")
        self.pack_name.setObjectName("Muted")
        self._row(lay, "Other pack", "", self.pack_file)
        # (06/12) an imported pack: SSA rebuilds the Iris / OptiFine pipeline itself and only Photon is tested
        from . import theme
        self.pack_warn = QLabel("⚠  Imported shader packs are experimental and very unstable. SSA rebuilds the "
                                "Iris / OptiFine pipeline itself and only Photon is tested: expect wrong colours, "
                                "missing effects, a black or frozen view, even a crash. Switch back to Off or Photon "
                                "if it goes wrong.")
        self.pack_warn.setWordWrap(True)
        self.pack_warn.setStyleSheet(f"QLabel {{ color: {theme.WARN}; background: {theme._rgba(theme.WARN, 0.12)}; "
                                     f"border: 1px solid {theme._rgba(theme.WARN, 0.45)}; border-radius: 8px; "
                                     f"padding: 8px 10px; }}")
        lay.addSpacing(2)
        lay.addWidget(self.pack_warn)
        self.pack_warn.setVisible(self._pack_value() == 2)
        self.pack_apply = QPushButton("Apply now (reopens the view)")
        self.pack_apply.setProperty("kind", "primary")
        self.pack_apply.clicked.connect(self._pack_reopen)
        self._row(lay, "Apply", "A shader pack needs the view to open again (a new OpenGL context). "
                  "Generating starts over, around the camera.", self.pack_apply)
        hint = QLabel("With a pack on, the look is the pack's: the Lighting and Colours settings of SSA don't "
                      "apply, the pack has its own (shadows, clouds, water, colours). Packs are heavy: a strong "
                      "graphics card is advised.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addSpacing(4)
        lay.addWidget(hint)
        self._section(lay, "Credits")
        cr = QLabel("Photon Shaders © 2021–2025 Benjamin Stott (SixthSurge) — github.com/sixthsurge/photon. "
                    "Shipped unchanged with SSA under its license (in the pack's LICENSE file).")
        cr.setWordWrap(True)
        cr.setObjectName("Muted")
        self._row(lay, "Photon", "", cr)

    def _pack_value(self):
        v = self.s.get("shader_pack", "")
        return 0 if not v else 1 if v == "photon" else 2

    def _pack_changed(self, i):
        if self._busy:
            return
        if i == 2:
            cur = self.s.get("shader_pack", "")
            if not cur or cur == "photon":
                self.pack_file.click()
                if self.s.get("shader_pack", "") in ("", "photon"):
                    self._fill()
                return
            return
        self._set("shader_pack", "" if i == 0 else "photon", preset=False)
        self._pack_note()

    def _pack_note(self):
        w = getattr(self, "pack_warn", None)
        if w is not None:
            w.setVisible(self._pack_value() == 2)
        cur = getattr(self.view, "_pack_setting", None)
        changed = self.s.get("shader_pack", "") != cur
        self.pack_apply.setEnabled(changed)
        if changed:
            self.note.setText("Shader pack changed: “Apply now” on the Shaders page, or when the view opens again.")

    def _pack_reopen(self):
        self.close()
        self.view.reopen()

    def _page_world(self, lay):
        self._section(lay, "Distances")
        self.radius = self._slider(2, 32, 1, "{:.0f} chunks")
        self._row(lay, "Render distance", "Every block, plant and tree around you, like the game. "
                  "Above 12 chunks it takes long to generate.", self.radius)
        self.far_lod = self._slider(0, 128, 2, "{:.0f} chunks", special={0: "Off"})
        self._row(lay, "Distant terrain", "Beyond the render distance, made from the real blocks (trees, snow, "
                  "sand, water…) with fewer details the farther it is.", self.far_lod)
        self.lod = self._slider(16, 128, 4, "{:.0f} chunks")
        self._row(lay, "Horizon", "Simple terrain out to there, so the world never ends abruptly.", self.lod)
        self.far_quality = _Segmented(FAR_NAMES)
        self._row(lay, "Distant detail", "How long the distant terrain keeps whole blocks: "
                  + " / ".join(f"{a[0] // 16}" for a in FAR_LEVELS) + " chunks.", self.far_quality)
        self._section(lay, "Exploring")
        self.stream = self._switch()
        self._row(lay, "Generate as you move", "Like the game: the world is made around you wherever you fly, "
                  "and what is far behind is let go.", self.stream)
        hint = QLabel("New distances show once applied: “Apply distances” (below) generates the world again "
                      "around the camera, keeping what is already made.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addSpacing(4)
        lay.addWidget(hint)

    def _page_lighting(self, lay):
        self._section(lay, "Light")
        self.shadow_q = _Segmented(["Off", "Low", "Medium", "High", "Ultra"])
        self._row(lay, "Shadows", "Sharp near you, softer far away (1 to 3 levels; Ultra: finer).", self.shadow_q)
        self.ssao = self._switch()
        self._row(lay, "Ambient occlusion", "Soft shade in corners and under leaves, close to you.", self.ssao)
        self.bloom = self._switch()
        self._row(lay, "Bloom", "A glow around the brightest things (the sun on water, lava).", self.bloom)
        self._section(lay, "Sky")
        self.time_of_day = self._slider(0.0, 0.995, 0.005, _clock)
        self._row(lay, "Time of day", "Sunrise at 6:00, noon, sunset at 18:00, the night and its moonlight.",
                  self.time_of_day)
        self.clouds = self._switch()
        self._row(lay, "Clouds", "", self.clouds)
        self.fog = self._slider(0.0, 3.0, 0.05, "{:.2f}", special={0.0: "Off"})
        self._row(lay, "Fog", "The haze that blues the distance.", self.fog)
        self._section(lay, "Water")
        self.ssr = self._switch()
        self._row(lay, "Water reflections", "The landscape mirrored in the water.", self.ssr)
        self._section(lay, "Edges")
        self.fxaa = self._switch()
        self._row(lay, "Anti-aliasing", "Smooths the jagged edges (FXAA).", self.fxaa)

    def _page_colours(self, lay):
        self._section(lay, "Picture")
        self.exposure = self._slider(0.4, 2.5, 0.05, "{:.2f}")
        self._row(lay, "Brightness", "", self.exposure)
        self.contrast = self._slider(0.6, 1.5, 0.02, "{:.2f}")
        self._row(lay, "Contrast", "", self.contrast)
        self.saturation = self._slider(0.0, 1.8, 0.05, "{:.2f}")
        self._row(lay, "Saturation", "", self.saturation)
        self.reset = QPushButton("Reset colours")
        self._row(lay, "Default colours", "Brightness, contrast and saturation back to 1.", self.reset)

    def _page_controls(self, lay):
        self._section(lay, "Mouse")
        self.sensitivity = self._slider(0.1, 3.0, 0.05, "{:.0%}")
        self._row(lay, "Mouse sensitivity", "How fast the view turns with the mouse.", self.sensitivity)
        self.invert_y = self._switch()
        self._row(lay, "Invert mouse", "Moving the mouse up looks down.", self.invert_y)
        self.mouse_mode = _Segmented(["Click", "Drag"])
        self._row(lay, "Looking around", "Click: like the game, the mouse turns the view until Esc. "
                  "Drag: hold a button and drag.", self.mouse_mode)
        self._section(lay, "Flying")
        self.fly_speed = self._slider(1.0, 2000.0, 1, "{:.3g} blocks/s", log=True)
        self._row(lay, "Flying speed", "Also with the mouse wheel while flying (the game's creative flight: "
                  "about 11 blocks/s).", self.fly_speed)
        self.sprint_mul = self._slider(1.0, 10.0, 0.5, "× {:.1f}")
        self._row(lay, "Sprint", "How much faster with the Sprint key.", self.sprint_mul)
        self.smooth = self._switch()
        self._row(lay, "Smooth flight", "Speeds up and slows down like the game, instead of starting and "
                  "stopping at once.", self.smooth)
        self.fly_pitch = self._switch()
        self._row(lay, "Fly where you look", "Forward climbs and dives with the view (the game keeps it level).",
                  self.fly_pitch)

    def _page_keys(self, lay):
        self._section(lay, "Movement")
        self.keys = {}
        for a, label in ACTIONS:
            b = _KeyButton(self.s["key_" + a])
            b.setMinimumWidth(140)
            b.picked.connect(lambda k, a=a: self._set("key_" + a, int(k), preset=False))
            self.keys[a] = b
            self._row(lay, label, "", b)
        self._section(lay, "Always")
        for t, d in (("Arrow keys", "Move too, whatever the keys above."),
                     ("Mouse wheel", "Flying speed."), ("Esc", "These settings (Esc again: back to the view)."),
                     ("Enter", "Copy a /tp to where you are (and the seed, coordinates…)."),
                     ("F2", "Screenshot."), ("F3", "Overlays."), ("F11", "Fullscreen.")):
            lab = QLabel("")
            self._row(lay, t, d, lab)
        self.reset_keys = QPushButton("Reset keys")
        self._section(lay, "Defaults")
        self._row(lay, "Default keys", "W A S D (Z Q S D on a French keyboard), Space, Shift, Ctrl.",
                  self.reset_keys)

    # ── values ──
    def _connect(self):
        self.preset.changed.connect(lambda i: self._preset(self.preset.currentText()))
        for k in ("radius", "far_lod", "lod"):
            getattr(self, k).changed.connect(self._dist)
        self.far_quality.changed.connect(self._dist)
        self.shadow_q.changed.connect(lambda x: self._set("shadow_q", int(x)))
        for k in ("ssr", "ssao", "fxaa", "bloom", "clouds"):
            getattr(self, k).toggled.connect(lambda x, k=k: self._set(k, bool(x)))
        for k in ("vsync", "invert_y", "smooth", "fly_pitch", "hud", "info", "noises", "stream"):
            getattr(self, k).toggled.connect(lambda x, k=k: self._set(k, bool(x), preset=False))
        self.fullscreen.toggled.connect(self._full)
        for k in ("fov", "fog", "exposure", "contrast", "saturation", "sensitivity", "fly_speed", "sprint_mul",
                  "time_of_day"):
            getattr(self, k).changed.connect(lambda x, k=k: self._set(k, float(x), preset=False))
        self.max_fps.changed.connect(
            lambda x: self._set("max_fps", 0 if x > FPS_STEPS[-1] else int(x), preset=False))
        self.mouse_mode.changed.connect(
            lambda i: self._set("mouse_mode", "capture" if i == 0 else "drag", preset=False))
        self.apply_d.clicked.connect(self._apply_d)
        self.pack_choice.changed.connect(self._pack_changed)
        self.reset.clicked.connect(self._reset)
        self.reset_keys.clicked.connect(self._reset_keys)

    def _fill(self):
        self._busy = True
        s = self.s
        self.preset.setCurrentText(s["preset"] if s["preset"] in PRESETS else "Custom", emit=False)
        self.radius.setValue(s["radius"])
        self.far_lod.setValue(s["far_lod"] // 16)
        self.lod.setValue(s["lod"] // 16)
        self.far_quality.setCurrentIndex(s["far_quality"])
        self.shadow_q.setCurrentIndex(s["shadow_q"])
        for k in ("ssr", "ssao", "fxaa", "bloom", "clouds", "vsync", "invert_y", "smooth", "fly_pitch", "hud",
                  "info", "noises", "stream"):
            w = getattr(self, k)
            w.blockSignals(True)
            w.setChecked(bool(s[k]))
            w._slide(bool(s[k]))
            w.blockSignals(False)
        self.fullscreen.blockSignals(True)
        self.fullscreen.setChecked(self.view.isFullScreen())
        self.fullscreen._slide(self.view.isFullScreen())
        self.fullscreen.blockSignals(False)
        for k in ("fov", "fog", "exposure", "contrast", "saturation", "sensitivity", "fly_speed", "sprint_mul",
                  "time_of_day"):
            getattr(self, k).setValue(s[k])
        self.max_fps.setValue(FPS_STEPS[-1] + 10 if s["max_fps"] <= 0 else s["max_fps"])
        self.mouse_mode.setCurrentIndex(0 if s["mouse_mode"] == "capture" else 1)
        self.pack_choice.setCurrentIndex(self._pack_value())
        if getattr(self, "pack_warn", None) is not None:
            self.pack_warn.setVisible(self._pack_value() == 2)
        sp_ = s.get("shader_pack", "")
        self.pack_file.setText("Choose a pack…" if sp_ in ("", "photon") else os.path.basename(sp_))
        for a, b in self.keys.items():
            b.set_key(s["key_" + a])
        self._busy = False

    def _commit(self):
        save(self.s)
        apply_gl(self.view.gl, self.s)
        self.view.settings_changed(self.s)

    def _set(self, k, v, preset=True):
        if self._busy:
            return
        self.s[k] = v
        if preset and k in PRESET_KEYS and self.s["preset"] != "Custom":
            self.s["preset"] = "Custom"
            self.preset.setCurrentText("Custom", emit=False)
        self._commit()

    def _preset(self, name):
        if self._busy:
            return
        if name not in PRESETS:
            self.s["preset"] = name
            save(self.s)
            return
        self.s.update(PRESETS[name])
        self.s["preset"] = name
        self._fill()
        self._commit()
        self._dist_state()

    def _full(self, on):
        if self._busy:
            return
        self.s["fullscreen"] = bool(on)
        save(self.s)
        self.view.set_fullscreen(bool(on))

    def full_changed(self, on):
        """The window went in / out of the full screen (F11, Esc): the switch follows."""
        self._busy = True
        self.fullscreen.setChecked(bool(on))
        self._busy = False

    def _dist(self, _=None):
        if self._busy:
            return
        if self.far_lod.value() > self.lod.value():
            self._busy = True
            self.far_lod.setValue(self.lod.value())
            self._busy = False
        self._set("radius", int(self.radius.value()))
        self._set("far_lod", int(self.far_lod.value()) * 16)
        self._set("lod", int(self.lod.value()) * 16)
        self._set("far_quality", self.far_quality.currentIndex())
        self._dist_state()

    def _dist_state(self):
        cur = self.view.distances()
        need = tuple(self.s[k] for k in DISTANCES) != tuple(cur)
        self.apply_d.setEnabled(need)
        self.note.setText("New distances: apply them to generate the world again." if need else
                          "Changes apply at once and are kept.")

    def _apply_d(self):
        self.regenerate.emit()
        self._dist_state()

    def _reset(self):
        for k in ("exposure", "contrast", "saturation"):
            self.s[k] = DEFAULTS[k]
        self._fill()
        self._commit()

    def _reset_keys(self):
        for a, k in default_keys().items():
            self.s["key_" + a] = k
        self._fill()
        self._commit()

    def speed_from_view(self, v):
        """The wheel changed the speed: the slider follows (no save loop)."""
        self.s["fly_speed"] = float(v)
        self._busy = True
        self.fly_speed.setValue(v)
        self._busy = False
