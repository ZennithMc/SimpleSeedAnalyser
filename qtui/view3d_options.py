"""qtui/view3d_options.py — (26/11) the 3D view's settings (27/11: in SSA's Settings style — a sidebar of pages,
rows in rounded groups). (12/12) Graphics (the presets as cards, from Minimum to Maximum, and the essentials),
Advanced (rendering, light, sky & water, distances, colours, screen), Shaders (the pack and its own settings,
qtui/view3d_settings_ui.PackOptions) and Controls (mouse, flying, keys); a search over everything.

Everything is saved at once in QSettings under "view3d/…". The first time, the view starts in Low (any PC).
The distances need the world to be generated again ("Apply distances"); VSync applies when the view opens.
"""
import math
import os

from PySide6.QtCore import QRectF, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

KEY = "view3d/"

# (12/12) the presets set everything that costs: the look, the distances and the render scale (like a game's graphics
# presets); changing any of it makes the choice Custom. From the lowest possible to the highest possible.
# far_lod / lod in blocks (0: Off); far_quality: FAR_LEVELS
_FAST = {"render_path": "fast", "shadow_q": 0, "ssr": False, "ssao": False, "bloom": False}
PRESETS = {
    "Minimum":     dict(_FAST, far_quality=0, fxaa=False, clouds=False, aniso=1,
                        radius=4, far_lod=0, lod=0, render_scale=50),
    "Performance": dict(_FAST, far_quality=0, fxaa=True, clouds=True, aniso=1,
                        radius=16, far_lod=0, lod=0, render_scale=100),
    "Balanced":    {"render_path": "fancy", "far_quality": 1, "shadow_q": 0, "ssr": True, "ssao": False,
                    "fxaa": True, "bloom": True, "clouds": True, "aniso": 4,
                    "radius": 16, "far_lod": 0, "lod": 0, "render_scale": 100},
    "Quality":     {"render_path": "fancy", "far_quality": 1, "shadow_q": 3, "ssr": True, "ssao": True,
                    "fxaa": True, "bloom": True, "clouds": True, "aniso": 16,
                    "radius": 16, "far_lod": 512, "lod": 0, "render_scale": 100},
    "Ultra":       {"render_path": "fancy", "far_quality": 2, "shadow_q": 4, "ssr": True, "ssao": True,
                    "fxaa": True, "bloom": True, "clouds": True, "aniso": 16,
                    "radius": 24, "far_lod": 1024, "lod": 1536, "render_scale": 100},
    "Maximum":     {"render_path": "fancy", "far_quality": 2, "shadow_q": 4, "ssr": True, "ssao": True,
                    "fxaa": True, "bloom": True, "clouds": True, "aniso": 16,
                    "radius": 32, "far_lod": 2048, "lod": 2048, "render_scale": 100},
}
# name, level (the card's picture), what it sets, cost (1 … 5)
PRESET_CARDS = [("Minimum", 0, "The lightest possible: 4 chunks, Fast, half resolution. Any PC.", 1),
                ("Performance", 1, "Fast rendering, 16 chunks. Laptops, small graphics cards.", 2),
                ("Balanced", 2, "SSA's full look without shadows, 16 chunks. Most PCs.", 3),
                ("Quality", 3, "Shadows, ambient occlusion, distant terrain to 32 chunks.", 4),
                ("Ultra", 4, "Fine shadows, 24 chunks, distant terrain and horizon far out.", 5),
                ("Maximum", 5, "Everything at its highest: 32 chunks, terrain to the horizon.", 5)]
OLD_PRESETS = {"Low": "Performance", "Medium": "Balanced", "High": "Quality", "Ultra": "Ultra"}
ANISO = [1, 2, 4, 8, 16]
DIST_DEFAULTS = {"radius": 16, "far_lod": 0, "lod": 0}      # (11/12) like the game: 16 chunks, nothing beyond
PRESET_KEYS = set().union(*PRESETS.values())

ACTIONS = [("forward", "Forward"), ("back", "Back"), ("left", "Strafe left"), ("right", "Strafe right"),
           ("up", "Fly up"), ("down", "Fly down"), ("sprint", "Sprint")]

DEFAULTS = dict(PRESETS["Performance"], **{
    "preset": "Performance",
    "fog": 1.0, "exposure": 1.0, "contrast": 1.0, "saturation": 1.0, "fov": 70.0,
    # (27/11) frame rate and controls
    "fsr": True, "max_fps": 360, "vsync": True, "fullscreen": True, "hud": True, "info": True, "noises": True, "time_of_day": 0.30, "stream": True,
    "shader_pack": "",
    "mouse_mode": "capture", "sensitivity": 1.0, "invert_y": False,
    "fly_speed": 20.0, "sprint_mul": 2.5, "smooth": True, "fly_pitch": False,
})

SHADOWS = ["Off", "Low (1 cascade)", "Medium (2 cascades)", "High (3 cascades)", "Ultra (3 cascades, 4096)"]

DISTANCES = ("radius", "far_lod", "lod", "far_quality")

# the distant terrain's cells: 1 block out to the first distance, 2 to the second, 4 to the third, then 8
FAR_LEVELS = ((128, 256, 448), (256, 448, 640), (384, 640, 960))
FAR_NAMES = ["Low", "Medium", "High"]

FPS_STEPS = list(range(30, 361, 10))          # + Unlimited, like the game's slider (12/12: up to 360)


# (11/12) Windows: which graphics card runs SSA — the same setting as Settings → Display → Graphics (per program,
# HKCU\Software\Microsoft\DirectX\UserGpuPreferences: "GpuPreference=2;" high performance, "=0;" Windows decides).
# Laptops with two cards often run Python on the integrated one.
_GPU_KEY = r"Software\Microsoft\DirectX\UserGpuPreferences"


def gpu_pref_get():
    """2: high performance set for this program, 0: not (Windows decides), None: not Windows."""
    if os.name != "nt":
        return None
    try:
        import sys
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _GPU_KEY) as k:
            v, _ = winreg.QueryValueEx(k, sys.executable)
        return 2 if "GpuPreference=2" in str(v) else 0
    except OSError:
        return 0


def gpu_pref_set(high):
    """Sets it for this program (sys.executable: SSA's .exe, or python.exe when run from the sources). True if done."""
    if os.name != "nt":
        return False
    try:
        import sys
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _GPU_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, sys.executable, 0, winreg.REG_SZ, "GpuPreference=2;" if high else "GpuPreference=0;")
        return True
    except OSError:
        return False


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
    # (11/12) once: the new defaults for the frame rate — the distances (16 chunks, no distant terrain or horizon)
    # and no shadows in Low / Medium (a Custom choice keeps its shadows)
    try:
        if int(qs.value(KEY + "perf_v", 0)) < 1:
            out.update(DIST_DEFAULTS)
            if out["preset"] in ("Low", "Medium"):
                out["shadow_q"] = 0
            for k in list(DIST_DEFAULTS) + ["shadow_q"]:
                qs.setValue(KEY + k, out[k])
            qs.setValue(KEY + "perf_v", 1)
        # (12/12) once: the rendering and the texture filtering from the preset (a Custom choice keeps the
        # look it had: Fancy, 16×)
        if int(qs.value(KEY + "perf_v", 0)) < 3:
            src = PRESETS.get(out["preset"], {"render_path": "fancy", "aniso": 16})
            for k in ("render_path", "aniso"):
                out[k] = src[k]
                qs.setValue(KEY + k, out[k])
        # (11/12) once: the old default limit (60) becomes Unlimited — with VSync, the screen's own rate
        if int(qs.value(KEY + "perf_v", 0)) < 2:
            if int(out["max_fps"]) == 60:
                out["max_fps"] = 0
                qs.setValue(KEY + "max_fps", 0)
            qs.setValue(KEY + "perf_v", 2)
        if int(qs.value(KEY + "perf_v", 0)) < 3:
            qs.setValue(KEY + "perf_v", 3)
        # (12/12) once: the new presets (they set the distances too). The old name's new preset when every value
        # matches it, else Custom: nothing the user chose changes
        if int(qs.value(KEY + "perf_v", 0)) < 4:
            nm = OLD_PRESETS.get(out["preset"], out["preset"])
            if nm not in PRESETS or any(out.get(k) != v for k, v in PRESETS[nm].items()):
                nm = "Custom"
            out["preset"] = nm
            qs.setValue(KEY + "preset", nm)
            qs.setValue(KEY + "perf_v", 4)
        # (12/12) once: Unlimited no longer follows the screen (no limit at all, VSync off): who had it gets 360 —
        # with VSync, still the screen's own rate
        if int(qs.value(KEY + "perf_v", 0)) < 5:
            if int(out["max_fps"]) <= 0:
                out["max_fps"] = 360
                qs.setValue(KEY + "max_fps", 360)
            qs.setValue(KEY + "perf_v", 5)
    except (TypeError, ValueError):
        pass
    if out["preset"] not in PRESETS:
        out["preset"] = "Custom"
    if out["lod"] > 0:
        out["far_lod"] = min(out["far_lod"], out["lod"])
    out["render_scale"] = max(50, min(100, int(out["render_scale"])))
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
    gl.vsync_pref = bool(s["vsync"])            # (12/12) the swap interval follows at once (View3DGL._sync_swap)
    gl.render_scale = max(50, min(100, int(s["render_scale"]))) / 100.0
    gl.fsr = bool(s.get("fsr", True))
    gl.fast = s.get("render_path") == "fast"
    gl.aniso = int(s.get("aniso", 16))
    gl.mouse_mode = s["mouse_mode"] if s["mouse_mode"] in ("capture", "drag") else "capture"
    if gl.mouse_mode != "capture":
        gl.release_mouse()
    gl.sensitivity, gl.invert_y = float(s["sensitivity"]), bool(s["invert_y"])
    gl.speed, gl.sprint_mul = float(s["fly_speed"]), float(s["sprint_mul"])
    gl.smooth, gl.fly_pitch = bool(s["smooth"]), bool(s["fly_pitch"])
    gl.binds = {a: {int(s["key_" + a])} for a, _ in ACTIONS}
    gl.update()


def pack_opts_get(name):
    """(12/12) the user's options of a shader pack (by its name): {option: True / False / text}."""
    import json
    try:
        v = QSettings("SSA", "SimpleSeedAnalyser").value(KEY + "pack_opts/" + str(name), "")
        d = json.loads(v) if v else {}
        return {str(k): (v if isinstance(v, bool) else str(v)) for k, v in d.items()} if isinstance(d, dict) else {}
    except (TypeError, ValueError):
        return {}


def pack_opts_set(name, d):
    import json
    QSettings("SSA", "SimpleSeedAnalyser").setValue(KEY + "pack_opts/" + str(name), json.dumps(dict(d or {})))


def pack_name(path):
    return os.path.splitext(os.path.basename(str(path).rstrip("/\\")))[0] if path else ""


def recommend(renderer):
    """(12/12) the preset that suits this graphics card (its OpenGL name), roughly."""
    import re
    r = (renderer or "").lower()
    if not r or any(w in r for w in ("llvmpipe", "softpipe", "software", "basic render", "swiftshader")):
        return "Minimum"
    m = re.search(r"rtx\s*(\d)0(\d)0", r)
    if m:
        series, tier = int(m.group(1)), int(m.group(2))
        if (series >= 4 and tier >= 7) or (series == 3 and tier >= 8):
            return "Ultra"
        if series == 2 and tier <= 6:
            return "Balanced"
        return "Quality"
    m = re.search(r"\brx\s*(\d{3,4})", r)
    if m:
        n = int(m.group(1))
        if n >= 7600:
            return "Ultra" if n % 1000 >= 700 or n >= 9000 else "Quality"
        if n >= 6000:
            return "Quality"
        return "Balanced"
    if re.search(r"gtx\s*(9|10|16)\d\d", r) or "arc a3" in r or "radeon pro" in r:
        return "Balanced"
    if "arc" in r and ("a7" in r or "b5" in r or "b7" in r):
        return "Quality"
    if any(w in r for w in ("intel", "uhd", "iris", "vega", "radeon(tm) graphics", "radeon graphics",
                            "apple", "mali", "adreno")):
        return "Performance"
    return "Balanced"


def _clock(t):
    m = int(round(float(t) * 24 * 60)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


class _Slider(QWidget):
    """A slider over [lo, hi] with its value shown (and typed in); log=True: geometric steps; special: {value: text}.
    (12/12) drawn by hand (view3d_settings_ui.SliderTrack): a click puts the value where it lands, a drag follows the
    mouse to the nearest step, the wheel and the arrow keys move one step; the value can be typed (Enter)."""
    changed = Signal(float)

    def __init__(self, lo, hi, step, fmt="{:.2f}", log=False, special=None, parent=None):
        super().__init__(parent)
        from qtui.view3d_settings_ui import SliderTrack, ValueEdit
        self.lo, self.hi, self.step, self.fmt, self.log, self.special = lo, hi, step, fmt, log, special or {}
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        n = 200 if log else int(round((hi - lo) / step))
        self.s = SliderTrack(n)
        self.lab = ValueEdit(self._parse)
        h.addWidget(self.s, 1)
        h.addWidget(self.lab)
        self.s.moved.connect(self._moved)
        self.lab.typed.connect(self._typed)
        self.lab.fit([self._text(self._val(p)) for p in range(n + 1)])   # (12/12) the box fits every value

    def _val(self, pos):
        if self.log:
            v = math.exp(math.log(self.lo) + pos / 200 * (math.log(self.hi) - math.log(self.lo)))
            return float(f"{v:.3g}")
        v = self.lo + pos * self.step
        return round(v, 6)

    def value(self):
        return self._val(self.s.pos)

    def _pos(self, v):
        if self.log:
            v = min(max(float(v), self.lo), self.hi)
            return int(round((math.log(v) - math.log(self.lo)) / (math.log(self.hi) - math.log(self.lo)) * 200))
        return int(round((float(v) - self.lo) / self.step))

    def setValue(self, v):
        self.s.set_pos(self._pos(v))
        self._show(float(v) if self.log else self.value())

    def _text(self, v):
        t = self.special.get(v, None)
        if t is None:
            t = self.fmt(v) if callable(self.fmt) else self.fmt.format(v)
        return t

    def _show(self, v):
        self.lab.show_text(self._text(v))

    def _moved(self, _):
        self._show(self.value())
        self.changed.emit(self.value())

    def _parse(self, text):
        t = text.strip().lower()
        for v, name in self.special.items():
            if t == str(name).lower():
                return v
        import re
        m = re.search(r"-?\d+(?:[.,]\d+)?", t)
        if not m:
            return None
        v = float(m.group(0).replace(",", "."))
        if "%" in t and not callable(self.fmt) and "%" not in self.fmt and "{:.0%}" not in self.fmt:
            pass
        if callable(self.fmt) is False and "{:.0%}" in self.fmt:
            v /= 100.0
        return min(max(v, self.lo), self.hi)

    def _typed(self, v):
        if self.log:
            self.s.set_pos(self._pos(v))
            self._show(float(f"{float(v):.3g}"))
            self.changed.emit(float(f"{float(v):.3g}"))
            return
        self.s.set_pos(self._pos(v))
        self._moved(None)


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
    distances" generates the world again. (12/12) Four pages: Graphics (the presets as cards, the essentials),
    Advanced (everything else, in groups), Shaders (the pack and its own settings) and Controls; a search over all."""
    regenerate = Signal()

    # key, title, icon, workspace colour, line under the title
    PAGES = [("graphics", "Graphics", "spark", "map", "Pick a preset, then fine-tune what matters most."),
             ("advanced", "Advanced", "tools", "loot", "Every setting of the look, the distances and the screen."),
             ("shaders", "Shaders", "layers", "drawing", "A Minecraft shader pack drawing the view, and its own options."),
             ("controls", "Controls", "keyboard", "seedcrack", "Mouse, flying and keys.")]

    def __init__(self, view, parent=None):
        super().__init__(parent or view)
        from qtui import icons, motion, theme
        from qtui.settings_dialog import SettingsNav
        self.setWindowTitle("3D view settings")
        self.resize(1080, 740)
        self.view = view
        self.s = load()
        self._busy = False
        self._group = None
        self._rows = []                         # (page, row) for the search
        self._scrolls = []
        self.pack_ui = None
        self.note = QLabel("Changes apply at once and are kept.")      # (the bar below; made first: pages write in it)
        self.note.setObjectName("Muted")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(10, 10, 10, 0)
        row.setSpacing(10)
        outer.addLayout(row, 1)
        side = QFrame()
        side.setObjectName("SidePanel")
        side.setFixedWidth(224)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(12, 16, 12, 12)
        sv.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(10)
        mk = QLabel()
        mk.setFixedSize(26, 26)
        mk.setPixmap(icons.pixmap("cube3d", 22, theme.ACCENT))
        top.addWidget(mk)
        tt = QLabel("3D view")
        tt.setObjectName("PageTitle")
        top.addWidget(tt)
        top.addStretch(1)
        sv.addLayout(top)
        from PySide6.QtWidgets import QLineEdit
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", 16), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._search)
        self.search.installEventFilter(self)
        sv.addWidget(self.search)
        self.nav = SettingsNav([(k, lab, ic, ws) for k, lab, ic, ws, _d in self.PAGES])
        sv.addWidget(self.nav, 1)
        self.shot = QPushButton("  Screenshot")
        self.shot.setToolTip("F2")
        self.shot.setIcon(icons.icon("image", 16))
        self.shot.clicked.connect(lambda: self.view._screenshot())
        sv.addWidget(self.shot)
        self.cover = QPushButton("  As the seed's cover")          # (18/12) in the Seed Library
        self.cover.setToolTip("Shift+F2  ·  this view as the seed's cover in the Seed Library")
        self.cover.setIcon(icons.icon("star", 16))
        self.cover.clicked.connect(lambda: self.view._shot_cover())
        sv.addWidget(self.cover)
        self.back = QPushButton("  Back to the view")
        self.back.setToolTip("Esc")
        self.back.setIcon(icons.icon("play", 16))
        self.back.setProperty("kind", "primary")
        self.back.clicked.connect(self.close)
        sv.addWidget(self.back)
        row.addWidget(side)
        self.stack = motion.FadeStack(slide=16, ms=220)
        row.addWidget(self.stack, 1)
        for pi, (key, label, ic, ws, line) in enumerate(self.PAGES):
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.Shape.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            inner = QWidget()
            inner.setProperty("ws", ws)
            lay = QVBoxLayout(inner)
            lay.setContentsMargins(20, 14, 20, 20)
            lay.setSpacing(8)
            lay.addWidget(self._header(label, ic, ws, line))
            lay.addSpacing(4)
            self._group = None
            self._page = pi
            getattr(self, f"_page_{key}")(lay)
            lay.addStretch(1)
            sc.setWidget(inner)
            self.stack.addWidget(sc)
            self._scrolls.append(sc)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)
        bar = QFrame()
        bar.setObjectName("SetBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(8)
        bl.addWidget(self.note, 1)
        # (12/12) one Apply for everything that can't change at once: the distances (the world generated again),
        # the shader pack's options (its programs made again), another pack (the view opens again)
        self.apply_d = QPushButton("  Apply")
        self.apply_d.setProperty("kind", "primary")
        self.apply_d.setMinimumWidth(120)
        self.apply_d.setIcon(icons.icon("check", 16))
        bl.addWidget(self.apply_d)
        outer.addWidget(bar)
        self._results = None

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

    def _row(self, lay, title, desc, control, impact=None):
        from qtui.settings_dialog import SetGroup
        from qtui.view3d_settings_ui import Row
        if self._group is None:
            self._group = SetGroup()
            lay.addWidget(self._group)
        r = Row(title, desc, control, impact)
        self._group.add(r)
        self._rows.append((self._page, r))
        return r

    @staticmethod
    def _switch():
        from qtui.settings_dialog import Switch
        return Switch(False)

    @staticmethod
    def _slider(*a, **k):
        w = _Slider(*a, **k)
        w.setFixedWidth(330)
        return w

    # ── pages ──
    def _page_graphics(self, lay):
        from PySide6.QtWidgets import QButtonGroup, QGridLayout
        from qtui.view3d_settings_ui import PresetCard
        self._section(lay, "Presets")
        self._group.setVisible(False)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.cards = {}
        self.card_group = QButtonGroup(self)
        self.card_group.setExclusive(False)
        for i, (name, level, line, cost) in enumerate(PRESET_CARDS):
            c = PresetCard(name, level, line, cost)
            c.clicked.connect(lambda _=False, n=name: self._preset(n))
            grid.addWidget(c, i // 3, i % 3)
            self.cards[name] = c
        lay.addLayout(grid)
        rec = recommend(getattr(getattr(self.view, "gl", None), "renderer", ""))
        if rec in self.cards:
            self.cards[rec].recommended = True
        card = getattr(getattr(self.view, "gl", None), "renderer", "") or "this graphics card"
        self.custom_note = QLabel("")
        self.custom_note.setObjectName("Muted")
        self.custom_note.setWordWrap(True)
        lay.addWidget(self.custom_note)
        self._rec_line = f"Recommended for {card}: {rec}."
        self._section(lay, "Essentials")
        self.radius = self._slider(2, 32, 1, "{:.0f} chunks")
        self._row(lay, "Render distance", "Every block, plant and tree around you, like the game. Beyond 16 chunks "
                  "it takes long to generate.", self.radius, "heavy")
        self.max_fps = self._slider(FPS_STEPS[0], FPS_STEPS[-1] + 10, 10, "{:.0f} fps",
                                    special={FPS_STEPS[-1] + 10: "Unlimited"})
        self._row(lay, "Max framerate", "Frames per second at most. With VSync, never more than the screen's rate. "
                  "Unlimited: no limit at all, even beyond the screen's rate (VSync off) — the PC works harder for "
                  "no smoother picture.", self.max_fps)
        self.vsync = self._switch()
        self._row(lay, "VSync", "Frames in step with the screen: no tearing, at most its refresh rate (not with "
                  "Unlimited).", self.vsync, "light")
        self.render_scale = self._slider(50, 100, 5, "{:.0f} %", special={100: "Full"})
        self._row(lay, "Render scale", "The 3D image is worked out at this share of the screen's size, then "
                  "enlarged: lower is much faster, a little softer.", self.render_scale, "heavy")
        self.fsr = _Segmented(["Smooth", "FSR 1"])
        self.fsr_row = self._row(lay, "Upscaling", "How the smaller image is enlarged (Render scale below 100 %). "
                                 "FSR 1: AMD's upscaler, sharper edges and details — on any graphics card. Not with "
                                 "a shader pack (it has its own).", self.fsr, "light")
        self.fov = self._slider(30, 110, 1, "{:.0f}°", special={70: "Normal", 110: "Quake Pro"})
        self._row(lay, "Field of view", "How wide you see, like the game's FOV.", self.fov, "light")
        go = QPushButton("Shader options  ›")
        go.clicked.connect(lambda: self.nav.setCurrentRow(2))
        self.pack_quick = _Segmented(["Off", "Photon", "Your pack"])
        qb = QWidget()
        qh = QHBoxLayout(qb)
        qh.setContentsMargins(0, 0, 0, 0)
        qh.setSpacing(8)
        qh.addWidget(self.pack_quick)
        qh.addWidget(go)
        self._row(lay, "Shaders", "A Minecraft shader pack instead of SSA's own look (Photon is included).", qb,
                  "heavy")

    def _page_advanced(self, lay):
        self._section(lay, "Rendering")
        self.render_path = _Segmented(["Fast", "Fancy"])
        self._row(lay, "Rendering", "Fast: like the game's Fast graphics — no shadows, reflections or volumetric "
                  "clouds, simpler water. Fancy: SSA's full look (the settings below).", self.render_path, "heavy")
        self.aniso = _Segmented(["Off", "2×", "4×", "8×", "16×"])
        self._row(lay, "Texture filtering", "Sharper textures far away and at a slant (anisotropic filtering).",
                  self.aniso, "medium")
        self.fxaa = self._switch()
        self._row(lay, "Anti-aliasing", "Smooths the jagged edges (FXAA).", self.fxaa, "light")
        self._section(lay, "Light & shadows")
        self.shadow_q = _Segmented(["Off", "Low", "Medium", "High", "Ultra"])
        self._fancy_rows = [self._row(lay, "Shadows", "Sharp near you, softer far away (1 to 3 levels; Ultra: finer).",
                                      self.shadow_q, "heavy")]
        self.ssao = self._switch()
        self._fancy_rows.append(self._row(lay, "Ambient occlusion", "Soft shade in corners and under leaves, close "
                                          "to you.", self.ssao, "medium"))
        self.bloom = self._switch()
        self._fancy_rows.append(self._row(lay, "Bloom", "A glow around the brightest things (the sun on water, "
                                          "lava).", self.bloom, "light"))
        self._section(lay, "Sky & water")
        self.time_of_day = self._slider(0.0, 0.995, 0.005, _clock)
        self._row(lay, "Time of day", "Sunrise at 6:00, noon, sunset at 18:00, the night and its moonlight.",
                  self.time_of_day)
        self.clouds = self._switch()
        self._fancy_rows.append(self._row(lay, "Clouds", "Volumetric clouds.", self.clouds, "medium"))
        self.fog = self._slider(0.0, 3.0, 0.05, "{:.2f}", special={0.0: "Off"})
        self._row(lay, "Fog", "The haze that blues the distance.", self.fog, "light")
        self.ssr = self._switch()
        self._fancy_rows.append(self._row(lay, "Water reflections", "The landscape mirrored in the water.", self.ssr,
                                          "medium"))
        self._section(lay, "Distances")
        self.far_lod = self._slider(0, 128, 2, "{:.0f} chunks", special={0: "Off"})
        self._row(lay, "Distant terrain", "Beyond the render distance, made from the real blocks (trees, snow, sand, "
                  "water…) with fewer details the farther it is.", self.far_lod, "heavy")
        self.lod = self._slider(12, 128, 4, "{:.0f} chunks", special={12: "Off"})     # (11/12) 12: Off
        self._row(lay, "Horizon", "Simple terrain out to there, so the world never ends abruptly.", self.lod,
                  "medium")
        self.far_quality = _Segmented(FAR_NAMES)
        self._row(lay, "Distant detail", "How long the distant terrain keeps whole blocks: "
                  + " / ".join(f"{a[0] // 16}" for a in FAR_LEVELS) + " chunks.", self.far_quality, "medium")
        self.stream = self._switch()
        self._row(lay, "Generate as you move", "Like the game: the world is made around you wherever you fly, "
                  "and what is far behind is let go.", self.stream)
        self._section(lay, "Colours")
        self.exposure = self._slider(0.4, 2.5, 0.05, "{:.2f}")
        self._row(lay, "Brightness", "", self.exposure)
        self.contrast = self._slider(0.6, 1.5, 0.02, "{:.2f}")
        self._row(lay, "Contrast", "", self.contrast)
        self.saturation = self._slider(0.0, 1.8, 0.05, "{:.2f}")
        self._row(lay, "Saturation", "", self.saturation)
        self.reset = QPushButton("Reset colours")
        self._row(lay, "Default colours", "Brightness, contrast and saturation back to 1.", self.reset)
        self._section(lay, "Screen")
        self.fullscreen = self._switch()
        self._row(lay, "Fullscreen", "The 3D view opens in full screen. F11 switches for this view only.",
                  self.fullscreen)
        self.hud = self._switch()
        self._row(lay, "Overlays", "Frame rate, flying speed and the generation top left, the position card top "
                  "right (F3: the overlays, then with the frame's details, then none).", self.hud)
        self.info = self._switch()
        self._row(lay, "Position card", "Seed, version, coordinates, facing and biome, top right. Enter: a /tp to "
                  "copy.", self.info)
        self.noises = self._switch()
        self._row(lay, "Noise values", "Temperature, humidity, continentalness, erosion, depth, weirdness and peaks "
                  "& valleys where you are (1.18+), in the position card.", self.noises)
        self.gpu_pref = None
        if gpu_pref_get() is not None:
            # (11/12) the card SSA runs on (laptops: often the integrated one)
            self.gpu_pref = _Segmented(["Windows decides", "High performance"])
            card = getattr(getattr(self.view, "gl", None), "renderer", "") or "unknown"
            self.gpu_row = self._row(
                lay, "Graphics card", f"Now: {card}. High performance asks Windows to run SSA on the strong graphics "
                "card (laptops with two cards). Restart SSA to apply.", self.gpu_pref)

    def _page_shaders(self, lay):
        from PySide6.QtWidgets import QFileDialog, QButtonGroup
        from qtui import theme
        from qtui.view3d_settings_ui import PackCard
        self._section(lay, "Shader pack")
        self._group.setVisible(False)
        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.pack_cards = [PackCard("Off", "SSA's own look: the lightest.", "eye", theme.ws_color("map")),
                           PackCard("Photon", "By SixthSurge, as in the game with Iris.", "spark",
                                    theme.ws_color("loot")),
                           PackCard("Your pack", "A pack of yours (.zip) — experimental.", "folder",
                                    theme.ws_color("drawing"))]
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        for i, c in enumerate(self.pack_cards):
            grp.addButton(c, i)
            cards.addWidget(c)
            c.clicked.connect(lambda _=False, i=i: self._pack_changed(i))
        lay.addLayout(cards)
        self.pack_file = QPushButton("Choose a pack…")
        self.pack_file.setToolTip("A Minecraft shader pack (.zip) for Iris / OptiFine")

        def choose():
            path, _ = QFileDialog.getOpenFileName(self, "Shader pack", "", "Shader pack (*.zip)")
            if path:
                self._set("shader_pack", path, preset=False)
                self._fill()
                self._pack_note()
                self._build_pack_ui()
        self.pack_file.clicked.connect(choose)
        self.pack_warn = QLabel("⚠  Imported shader packs are experimental: SSA rebuilds the Iris / OptiFine pipeline "
                                "itself and only Photon is tested — expect wrong colours, missing effects, a black or "
                                "frozen view, even a crash. Switch back to Off or Photon if it goes wrong.")
        self.pack_warn.setWordWrap(True)
        self.pack_warn.setStyleSheet(f"QLabel {{ color: {theme.WARN}; background: {theme._rgba(theme.WARN, 0.12)}; "
                                     f"border: 1px solid {theme._rgba(theme.WARN, 0.45)}; border-radius: 8px; "
                                     f"padding: 8px 10px; }}")
        lay.addSpacing(2)
        lay.addWidget(self.pack_warn)
        self._section(lay, "Pack")
        self._pack_group = self._group
        self.pack_file_row = self._row(lay, "Your pack", "Iris / OptiFine shader packs (.zip).", self.pack_file)
        # the pack's own settings
        self._section(lay, "The pack's settings")
        self.pack_profile = _Segmented(["Low", "Medium", "High", "Ultra", "Custom"])
        self.pack_profile_row = self._row(lay, "Profile", "The pack's own quality presets (they set its shadows, "
                                          "fog, reflections…).", self.pack_profile, "heavy")
        self.pack_opts_reset = QPushButton("Reset all")
        self.pack_opts_reset.clicked.connect(self._pack_opts_reset)
        ab = QWidget()
        ah = QHBoxLayout(ab)
        ah.setContentsMargins(0, 0, 0, 0)
        ah.setSpacing(8)
        ah.addWidget(self.pack_opts_reset)
        self.pack_changes = QLabel("")
        self.pack_changes.setObjectName("Muted")
        ah.insertWidget(0, self.pack_changes)
        self.pack_opts_row = self._row(lay, "Changes", "Apply (below) makes the pack's programs again with them, in a "
                                       "few seconds; the world stays.", ab)
        self.pack_box = QVBoxLayout()
        self.pack_box.setContentsMargins(0, 6, 0, 0)
        lay.addLayout(self.pack_box)
        self.pack_none = QLabel("Choose Photon or a pack of yours to see its settings here.")
        self.pack_none.setObjectName("Muted")
        self.pack_box.addWidget(self.pack_none)
        self._section(lay, "Credits")
        cr = QLabel("Photon Shaders © 2021–2025 Benjamin Stott (SixthSurge) — github.com/sixthsurge/photon. "
                    "Shipped unchanged with SSA under its license (in the pack's LICENSE file).")
        cr.setWordWrap(True)
        cr.setObjectName("Muted")
        self._row(lay, "Photon", "", cr)
        self._build_pack_ui()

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
        self.fly_speed = self._slider(1.0, 2000.0, 1, lambda v: (f"{v:.0f}" if v >= 100 else f"{v:.3g}") + " blocks/s",
                                      log=True)      # (12/12) not "2e+03 blocks/s"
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
        self._section(lay, "Keys")
        self.keys = {}
        for a, label in ACTIONS:
            b = _KeyButton(self.s["key_" + a])
            b.setMinimumWidth(140)
            b.picked.connect(lambda k, a=a: self._set("key_" + a, int(k), preset=False))
            self.keys[a] = b
            self._row(lay, label, "", b)
        self.reset_keys = QPushButton("Reset keys")
        self._row(lay, "Default keys", "W A S D (Z Q S D on a French keyboard), Space, Shift, Ctrl.",
                  self.reset_keys)
        self._section(lay, "Always")
        for t, d in (("Arrow keys", "Move too, whatever the keys above."),
                     ("Mouse wheel", "Flying speed."), ("Esc", "These settings (Esc again: back to the view)."),
                     ("Enter", "Copy a /tp to where you are (and the seed, coordinates…)."),
                     ("F2", "Screenshot."), ("Shift+F2", "This view as the seed's cover in the Seed Library."), ("F3", "Overlays, then the frame's details, then none."), ("F11", "Fullscreen.")):
            self._row(lay, t, d, None)

    # ── the shader pack's own settings ──
    def _pack_obj(self):
        """The ShaderPack of the chosen setting (None: Off / not found)."""
        try:
            from qtui.view3d import pack_path
            import shaderpack
            p = pack_path(self.s.get("shader_pack", ""))
            return shaderpack.load(p) if p else None
        except Exception:
            return None

    def _build_pack_ui(self):
        from qtui.view3d_settings_ui import PackOptions
        if self.pack_ui is not None:
            self.pack_ui.setParent(None)
            self.pack_ui.deleteLater()
            self.pack_ui = None
        pk = self._pack_obj()
        on = pk is not None and bool(pk.screens())
        self.pack_none.setVisible(not on)
        if pk is not None and not pk.screens():
            self.pack_none.setText("This pack has no settings screen.")
        for r in (self.pack_profile_row, self.pack_opts_row):
            r.setVisible(on)
        if not on:
            self._pack_state()
            return
        self.pack_ui = PackOptions(pk, pack_opts_get(pk.name))
        self.pack_ui.changed.connect(self._pack_opts_changed)
        self.pack_box.addWidget(self.pack_ui)
        profs = list(pk.profiles())
        names = [pk.lang().get(f"profile.{p}") or p.title() for p in profs]
        self._profiles = profs
        old = self.pack_profile
        self.pack_profile = _Segmented(names + ["Custom"])
        self.pack_profile.changed.connect(self._pack_profile_changed)
        lay = self.pack_profile_row.layout()
        lay.replaceWidget(old, self.pack_profile)
        old.setParent(None)
        old.deleteLater()
        self.pack_profile_row.setVisible(bool(profs))
        self._pack_state()

    def _pack_current_profile(self):
        ui = self.pack_ui
        if ui is None:
            return len(getattr(self, "_profiles", []))
        for i, p in enumerate(self._profiles):
            vals = ui.pack.profiles()[p]
            if all(k not in ui.opts or k in ui.iris or ui.value(k) == (v if isinstance(v, bool) else str(v))
                   for k, v in vals.items()):
                return i
        return len(self._profiles)

    def _pack_state(self):
        ui = self.pack_ui
        if ui is None:
            return
        self._busy = True
        self.pack_profile.setCurrentIndex(self._pack_current_profile(), emit=False)
        self._busy = False
        self.pack_opts_reset.setEnabled(bool(ui.values()))
        n = len(ui.values())
        self.pack_changes.setText(f"{n} option{'s' if n != 1 else ''} changed" if n else "The pack's defaults")
        self._update_apply()

    def _pack_opts_changed(self):
        ui = self.pack_ui
        pack_opts_set(ui.pack.name, ui.values())
        self._pack_state()

    def _pack_profile_changed(self, i):
        if self._busy or self.pack_ui is None or i >= len(self._profiles):
            return
        ui = self.pack_ui
        vals = dict(ui.values())
        for k, v in ui.pack.profiles()[self._profiles[i]].items():
            if k in ui.opts and k not in ui.iris:
                vals[k] = v if isinstance(v, bool) else str(v)
        ui.set_values(vals)

    def _pack_opts_reset(self):
        if self.pack_ui is not None:
            self.pack_ui.set_values({})

    def _opts_pending(self):
        """The shader pack's options differ from those it runs with (same pack, running)."""
        ui = self.pack_ui
        if ui is None or getattr(self.view.gl, "pack_r", None) is None:
            return False
        same_pack = self.s.get("shader_pack", "") == getattr(self.view, "_pack_setting", None)
        running = {k: v for k, v in dict(getattr(self.view.gl, "pack_opts", {}) or {}).items() if k not in ui.iris}
        return same_pack and ui.values() != running

    def _pending(self):
        """What Apply would do: [text]."""
        out = []
        if tuple(self.s[k] for k in DISTANCES) != tuple(self.view.distances()):
            out.append("the distances (the world is generated again)")
        if self.s.get("shader_pack", "") != getattr(self.view, "_pack_setting", None):
            out.append("another shader pack (the view opens again)")
        elif self._opts_pending():
            out.append("the shader options (a few seconds)")
        return out

    def _update_apply(self, done=""):
        if not hasattr(self, "apply_d"):
            return
        p = self._pending()
        self.apply_d.setEnabled(bool(p))
        self.apply_d.setToolTip("Applies " + "; ".join(p) if p else "Nothing to apply: changes apply at once.")
        if p:
            self.note.setText("To apply: " + ", ".join(p) + ".")
        else:
            self.note.setText(done or "Changes apply at once and are kept.")

    def _apply_all(self):
        """(12/12) Apply: another pack → the view opens again (with everything); else the pack's options, then the
        distances."""
        p = self._pending()
        if not p:
            return
        if self.s.get("shader_pack", "") != getattr(self.view, "_pack_setting", None):
            self._pack_reopen()
            return
        done = []
        if self._opts_pending():
            self.note.setText("Making the shader pack's programs again…")
            self.apply_d.setEnabled(False)
            QGuiApplication.processEvents()
            err = self.view.apply_pack_options(self.pack_ui.values())
            done.append(f"the shader options could not apply ({err})" if err else "shader options applied")
        if tuple(self.s[k] for k in DISTANCES) != tuple(self.view.distances()):
            self.regenerate.emit()
            done.append("generating with the new distances")
        self._update_apply(done[0][:1].upper() + "; ".join(done)[1:] + "." if done else "")

    # ── search ──
    def eventFilter(self, o, e):
        from PySide6.QtCore import QEvent
        if o is self.search and e.type() == QEvent.Type.KeyPress and self._results is not None \
                and self._results.isVisible():
            k = e.key()
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                n = self._results.count()
                if n:
                    i = (self._results.currentRow() + (1 if k == Qt.Key.Key_Down else -1)) % n
                    self._results.setCurrentRow(i)
                return True
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                it = self._results.currentItem() or self._results.item(0)
                if it is not None:
                    self._go(it)
                return True
            if k == Qt.Key.Key_Escape:
                self.search.clear()
                return True
        return False

    def _search(self, t):
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        from qtui import theme
        q = t.strip().lower()
        if self._results is None:
            self._results = QListWidget(self)
            self._results.setStyleSheet(
                f"QListWidget {{ background: {theme.BG2}; border: 1px solid {theme.LINE2}; border-radius: 10px; "
                f"padding: 4px; outline: 0; }} QListWidget::item {{ padding: 6px 8px; border-radius: 7px; }}"
                f"QListWidget::item:selected, QListWidget::item:hover {{ background: {theme._rgba(theme.ACCENT, 0.18)}; "
                f"color: {theme.TEXT}; }}")
            self._results.itemClicked.connect(self._go)
            self._results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if not q:
            self._results.hide()
            return
        self._results.clear()
        names = [p[1] for p in self.PAGES]
        hits = []
        for page, r in self._rows:
            if q in r.search_text:
                hits.append((0 if r.title.lower().startswith(q) else 1, r.title, names[page], ("row", page, r)))
        ui = self.pack_ui
        if ui is not None:
            for k in ui.opts:
                lab = ui.label(k)
                if q in lab.lower() or q in k.lower() or q in ui.comment(k).lower():
                    sc = ui.find_screen(k)
                    hits.append((2, lab, f"{ui.pack_title} › {ui.screen_label(sc) if sc else ''}".rstrip(" ›"),
                                 ("pack", k)))
        hits.sort(key=lambda h: (h[0], h[1]))
        for _o, title, where, data in hits[:14]:
            it = QListWidgetItem(f"{title}      —  {where}")
            it.setData(Qt.ItemDataRole.UserRole, data)
            self._results.addItem(it)
        if not hits:
            it = QListWidgetItem("No setting matches")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self._results.addItem(it)
        g = self.search.geometry()
        pt = self.search.mapTo(self, g.bottomLeft() - g.topLeft())
        w = 480
        h = min(14, max(1, self._results.count())) * 32 + 12
        self._results.setGeometry(pt.x(), pt.y() + 4, w, h)
        self._results.setCurrentRow(0)
        self._results.show()
        self._results.raise_()

    def _go(self, it):
        data = it.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._results.hide()
        if data[0] == "row":
            _k, page, r = data
            self.nav.setCurrentRow(page)
            QTimer.singleShot(260, lambda: (self._scrolls[page].ensureWidgetVisible(r, 40, 80), r.flash()))
        else:
            self.nav.setCurrentRow(2)
            r = self.pack_ui.open_option(data[1])
            if r is not None:
                QTimer.singleShot(300, lambda: self._scrolls[2].ensureWidgetVisible(r, 40, 120))

    # ── values ──
    def _connect(self):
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
        self.render_scale.changed.connect(lambda x: (self._set("render_scale", int(x)), self._fsr_state()))
        self.fsr.changed.connect(lambda i: self._set("fsr", i == 1, preset=False))
        self.render_path.changed.connect(lambda i: (self._set("render_path", "fast" if i == 0 else "fancy"),
                                                    self._fill()))
        self.aniso.changed.connect(lambda i: self._set("aniso", ANISO[max(0, min(len(ANISO) - 1, int(i)))]))
        if self.gpu_pref is not None:
            self.gpu_pref.changed.connect(self._gpu_changed)
        self.max_fps.changed.connect(
            lambda x: self._set("max_fps", 0 if x > FPS_STEPS[-1] else int(x), preset=False))
        self.mouse_mode.changed.connect(
            lambda i: self._set("mouse_mode", "capture" if i == 0 else "drag", preset=False))
        self.apply_d.clicked.connect(self._apply_all)
        self.pack_quick.changed.connect(self._pack_changed)
        self.reset.clicked.connect(self._reset)
        self.reset_keys.clicked.connect(self._reset_keys)

    def _fill(self):
        self._busy = True
        s = self.s
        cur = s["preset"] if s["preset"] in PRESETS else "Custom"
        for name, c in self.cards.items():
            c.setChecked(name == cur)
        self.custom_note.setText(self._rec_line + ("  Your settings are Custom: pick a preset to start from it."
                                                   if cur == "Custom" else ""))
        self.radius.setValue(s["radius"])
        self.far_lod.setValue(s["far_lod"] // 16)
        self.lod.setValue(max(12, s["lod"] // 16) if s["lod"] > 0 else 12)
        self.render_scale.setValue(s["render_scale"])
        self.fsr.setCurrentIndex(1 if s.get("fsr", True) else 0, emit=False)
        self._fsr_state()
        self.render_path.setCurrentIndex(0 if s.get("render_path") == "fast" else 1, emit=False)
        a = int(s.get("aniso", 16))
        self.aniso.setCurrentIndex(min(range(len(ANISO)), key=lambda i: abs(ANISO[i] - a)), emit=False)
        if self.gpu_pref is not None:
            self.gpu_pref.setCurrentIndex(1 if gpu_pref_get() == 2 else 0, emit=False)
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
        fancy = s.get("render_path") != "fast"
        for r in self._fancy_rows:                  # (12/12) what the Fast rendering doesn't draw: dimmed
            r.setEnabled(fancy)
            r.setToolTip("" if fancy else "Fancy rendering only (Rendering, above).")
        pv = self._pack_value()
        self.pack_quick.setCurrentIndex(pv)
        for i, c in enumerate(self.pack_cards):
            c.setChecked(i == pv)
        self.pack_warn.setVisible(pv == 2)
        sp_ = s.get("shader_pack", "")
        self.pack_file.setText("Choose a pack…" if sp_ in ("", "photon") else os.path.basename(sp_))
        for a, b in self.keys.items():
            b.set_key(s["key_" + a])
        self._busy = False

    def _fsr_state(self):
        """(12/12) the upscaling only matters below 100 %: said, but it can be chosen anyway (it was greyed out)."""
        on = int(self.s.get("render_scale", 100)) < 100
        self.fsr_row.setToolTip("" if on else "Used once the Render scale is below 100 %.")

    def _commit(self):
        save(self.s)
        apply_gl(self.view.gl, self.s)
        self.view.settings_changed(self.s)

    def _set(self, k, v, preset=True):
        if self._busy:
            return
        self.s[k] = v
        if preset and k in PRESET_KEYS and self.s["preset"] != "Custom":
            if self.s["preset"] in PRESETS and PRESETS[self.s["preset"]].get(k) != v:
                self.s["preset"] = "Custom"
                for c in self.cards.values():
                    c.setChecked(False)
                self.custom_note.setText(self._rec_line + "  Your settings are Custom: pick a preset to start "
                                         "from it.")
        self._commit()

    def _preset(self, name):
        if self._busy:
            return
        if name not in PRESETS:
            return
        self.s.update(PRESETS[name])
        self.s["preset"] = name
        if self.s["lod"] > 0:
            self.s["far_lod"] = min(self.s["far_lod"], self.s["lod"])
        self._fill()
        self._commit()
        # (12/12) a preset sets the distances too: the world made again with them at once
        if tuple(self.s[k] for k in DISTANCES) != tuple(self.view.distances()):
            self.regenerate.emit()
        self._dist_state()

    def _gpu_changed(self, i):
        """(11/12) written at once for this program; takes effect when SSA starts again."""
        if self._busy:
            return
        if not gpu_pref_set(int(i) == 1):
            self._busy = True
            self.gpu_pref.setCurrentIndex(1 if gpu_pref_get() == 2 else 0, emit=False)
            self._busy = False
            return
        try:
            self.note.setText("Graphics card: restart SSA to apply.")
        except Exception:
            pass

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
        lod_on = self.lod.value() > 12
        if lod_on and self.far_lod.value() > self.lod.value():
            self._busy = True
            self.far_lod.setValue(self.lod.value())
            self._busy = False
        self._set("radius", int(self.radius.value()))
        self._set("far_lod", int(self.far_lod.value()) * 16)
        self._set("lod", int(self.lod.value()) * 16 if lod_on else 0)
        self._set("far_quality", self.far_quality.currentIndex())
        self._dist_state()

    def _dist_state(self):
        self._update_apply()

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

    # ── shader pack choice ──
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
        self._fill()
        self._pack_note()
        self._build_pack_ui()

    def _pack_note(self):
        self.pack_warn.setVisible(self._pack_value() == 2)
        self.pack_file_row.setVisible(self._pack_value() == 2)
        self._pack_group.refresh()
        self._update_apply()

    def _pack_reopen(self):
        self.close()
        self.view.reopen()
