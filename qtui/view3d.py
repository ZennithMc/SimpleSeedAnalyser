"""qtui/view3d.py — (21/11) the 3D view: a seed's world around a point, generated like the game (terrain,
surface, features, trees) and drawn with the user's Minecraft textures (View3DGL).

    View3DWindow(seed, mc, x, z, large=False, version="26.2").show()

Generation runs in worker processes (world3d_jobs.region_job, 4x4-chunk regions): first the bare terrain of
the whole view (fast), then the decorated regions replace it, from the centre outward.
"""
import math
import os
import time

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtWidgets import (QVBoxLayout, QWidget, QFileDialog)

from qtui.view3d_gl import View3DGL

REGION = 8


def _workers():
    """(22/11) one process per core but one, ~300 MB each: up to 1/4 of the RAM, at most 32."""
    n = (os.cpu_count() or 2) - 1
    try:
        from qtui.memory import total_ram
        n = min(n, max(2, int(total_ram() / 4 / (300 << 20))))
    except Exception:
        n = min(n, 8)
    return max(1, min(32, n))


def _merge(parts):
    """[(dx, dz, (solid, water))] → one (solid, water), positions moved by (dx, 0, dz)."""
    out = []
    for i in (0, 1):
        sel = [(dx, dz, sw[i]) for dx, dz, sw in parts if len(sw[i])]
        if not sel:
            out.append(parts[-1][2][i][:0] if parts else np.zeros(0))
            continue
        # (06/12) one copy straight into the result (it was a copy per part, then the concatenation): ×2.3
        o = np.empty(sum(len(a) for _, _, a in sel), sel[0][2].dtype)
        k = 0
        for dx, dz, a in sel:
            seg = o[k:k + len(a)]
            seg[...] = a
            pos = seg["pos"]
            pos[:, 0] += np.float32(dx)
            pos[:, 2] += np.float32(dz)
            k += len(a)
        out.append(o)
    return out[0], out[1]


def _lib_note():
    """(04/12) for the opening report: an old libcubiomes (trial chambers' layouts in Python, slower)."""
    try:
        import jigsaw
        raw = jigsaw._c_lib()
        if raw is not None and not hasattr(raw, "ssa_jig_generate2"):
            return " · old libcubiomes: rebuild it (py tools/build_native.py --cubiomes)"
    except Exception:
        pass
    return ""


def _nearest_outside(x, z, ax, az, size, dx0, dz0, dx1, dz1):
    """(03/12) the point of the square [ax, ax + size)² outside the detailed square [dx0, dx1) × [dz0, dz1)
    nearest to (x, z) (the square's nearest point when the detail misses it)."""
    best = None
    ax1, az1 = ax + size, az + size
    for x0, x1, z0, z1 in ((ax, min(ax1, dx0), az, az1), (max(ax, dx1), ax1, az, az1),
                           (ax, ax1, az, min(az1, dz0)), (ax, ax1, max(az, dz1), az1)):
        if x0 >= x1 or z0 >= z1:
            continue
        px, pz = min(max(x, x0), x1), min(max(z, z0), z1)
        d = (px - x) ** 2 + (pz - z) ** 2
        if best is None or d < best[0]:
            best = (d, px, pz)
    if best is None:                              # all detailed (not asked for)
        return min(max(x, ax), ax1), min(max(z, az), az1)
    return best[1], best[2]


def colormaps(assets):
    """The jar's colour maps (grass, foliage, dry foliage) as uint8 [256, 256, 3] arrays."""
    maps = {}
    for k in ("grass", "foliage", "dry_foliage"):
        img = assets.texture(f"colormap/{k}") if assets is not None else None
        if img is not None:
            img = img.convertToFormat(QImage.Format.Format_RGBA8888)
            a = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(img.height(), img.bytesPerLine() // 4, 4)
            maps[k] = a[:, :img.width(), :3].copy()
    return maps


_OPEN = []                  # (27/11) windows reopened by themselves (a shader pack chosen): kept alive here
_MODELS = {}                # (04/12) jar path → BlockModels (with their textures), shared by the 3D views

# (04/12) the worker processes outlive their window for KEEP_S seconds: the next 3D view (elsewhere, another seed,
# a shader pack's reopening) takes them already started — and already ready when it is the same place
KEEP_S = 180
_SHARED = {"pool": None, "key": None, "timer": None, "hooked": False}
import threading as _threading      # noqa: E402
_SHARED_LOCK = _threading.Lock()


def _take_pool(key):
    """The kept worker pool when it suits (same jar and size, not broken), else None (an unsuitable one is shut)."""
    with _SHARED_LOCK:
        p = _SHARED["pool"]
        if p is None:
            return None
        _SHARED["pool"] = None
        tm, _SHARED["timer"] = _SHARED["timer"], None
        if tm is not None:
            tm.cancel()
        ok = _SHARED["key"] == key and not getattr(p, "_broken", False) and not getattr(p, "_shutdown_thread", False)
    if not ok:
        p.shutdown(wait=False, cancel_futures=True)
        return None
    return p


def _expire_pool(pool):
    with _SHARED_LOCK:
        if _SHARED["pool"] is not pool:
            return
        _SHARED["pool"] = _SHARED["timer"] = None
    pool.shutdown(wait=False, cancel_futures=True)


def _quit_pool():
    with _SHARED_LOCK:
        p, _SHARED["pool"] = _SHARED["pool"], None
        tm, _SHARED["timer"] = _SHARED["timer"], None
    if tm is not None:
        tm.cancel()
    if p is not None:
        p.shutdown(wait=False, cancel_futures=True)


def _hook_quit():
    """The kept pool is shut when SSA quits (GUI thread, once)."""
    if not _SHARED["hooked"]:
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_quit_pool)
        _SHARED["hooked"] = True


def _keep_pool(pool, key, keep=None):
    """A closing window's worker pool, kept KEEP_S seconds for the next 3D view (GUI thread; any thread once
    _hook_quit was called)."""
    _hook_quit()
    old = None
    with _SHARED_LOCK:
        if _SHARED["pool"] is not None and _SHARED["pool"] is not pool:
            old = _SHARED["pool"]
            if _SHARED["timer"] is not None:
                _SHARED["timer"].cancel()
        _SHARED["pool"], _SHARED["key"] = pool, key
        tm = _threading.Timer(KEEP_S if keep is None else keep, _expire_pool, args=(pool,))
        tm.daemon = True
        _SHARED["timer"] = tm
        tm.start()
    if old is not None:
        old.shutdown(wait=False, cancel_futures=True)


PRE_KEEP_S = 60            # (06/12) processes started by a hovered "View in 3D" and not used: shut after this
_H_CACHE = {}              # (06/12) (mc, seed, x, z) → surface height (the camera's place), made by prestart
_MAPS = {}                 # (06/12) jar path → colour maps


def _maps_for(a):
    m = _MAPS.get(a.path)
    if m is None:
        m = _MAPS[a.path] = colormaps(a)
    return m


def _surface_h(mc, seed, x, z, large=None):
    k = (int(mc), int(seed), int(x), int(z), large)
    h = _H_CACHE.get(k)
    if h is None:
        import terrain
        try:
            h = int(terrain.surface_grid_exact(mc, seed, x, z, 1, 1, large=large)[0, 0])
        except Exception:
            h = 80
        if len(_H_CACHE) > 64:
            _H_CACHE.clear()
        _H_CACHE[k] = h
    return h


def _pool_class():
    """(06/12) a ProcessPoolExecutor that, while its processes are being started from a thread (_spawning), never
    starts one from the GUI thread (a job submitted there waits in the queue: no freeze of the interface)."""
    from concurrent.futures import ProcessPoolExecutor

    class _Pool(ProcessPoolExecutor):
        _spawning = False

        def _adjust_process_count(self):
            if self._spawning and _threading.current_thread() is _threading.main_thread():
                return
            super()._adjust_process_count()
    return _Pool


def prestart(seed, mc, large, x, z, version):
    """(06/12) "View in 3D" hovered in the map's menu: a third of the worker processes started now (below normal
    priority) and made ready for this place, before the click — the view takes them (_take_pool). Not used: shut
    after PRE_KEEP_S seconds. Nothing when processes are already kept for this jar."""
    if _SHARED.get("pre_busy"):
        return
    _hook_quit()
    _SHARED["pre_busy"] = True

    def run():
        try:
            import multiprocessing as mp
            import mc_assets
            from world3d_jobs import init_worker, ping
            ver = version
            if ver is None:
                import world3d as w3
                d = w3.data_for(mc)
                if d.get("surface_rule") is None:
                    return
                ver = d.get("version")
            a = mc_assets.assets_for(ver or "26.2")
            if a is None:
                return
            n = _workers()
            key = (a.path, n)
            with _SHARED_LOCK:
                if _SHARED["pool"] is not None and _SHARED["key"] == key:
                    return
            maps = _maps_for(a)
            pool = _pool_class()(max_workers=n, mp_context=mp.get_context("spawn"), initializer=init_worker,
                                 initargs=(a.path, maps, _warm_args(seed, mc, large, x, z)))
            for _ in range(max(2, n // 3)):
                pool.submit(ping)
            _keep_pool(pool, key, PRE_KEEP_S)
            # (06/12) what the window reads before planning, ready too: the camera's height, the block models
            _surface_h(mc, seed, x, z, bool(large))
            if a.path not in _MODELS:
                from world3d_models import BlockModels
                _MODELS[a.path] = BlockModels(a)
            # the shader pack's text work (its programs' sources): the view's first image then only compiles
            from . import view3d_options as vo
            pp = pack_path(vo.load().get("shader_pack", ""))
            if pp:
                from .view3d_pack import prepare
                prepare(pp)
        except Exception:
            pass
        finally:
            _SHARED["pre_busy"] = False
    _threading.Thread(target=run, daemon=True).start()


def _warm_args(seed, mc, large, x, z):
    """The start a view at (x, z) warms its workers for (world3d_jobs.warm)."""
    return (int(seed), int(mc), bool(large), int(x) >> 4, int(z) >> 4)


def pack_path(setting):
    """(27/11) the shader pack file for the setting: "" none, "photon" the one SSA ships, else a path."""
    env = os.environ.get("SSA_SHADERPACK")
    if env is not None:
        setting = env
    if not setting:
        return None
    if setting == "photon":
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "shaderpacks")
        try:
            zips = sorted(f for f in os.listdir(d) if f.lower().startswith("photon") and f.endswith(".zip"))
        except OSError:
            zips = []
        return os.path.join(d, zips[-1]) if zips else None
    return setting if os.path.exists(setting) else None


class View3DWindow(QWidget):
    closed = Signal()

    def __init__(self, seed, mc, x, z, large=False, version=None, radius=None, lod=None, parent=None, far_lod=None):
        """radius / lod / far_lod: None → the graphics options (qtui/view3d_options)."""
        super().__init__(parent, Qt.WindowType.Window)
        from qtui import view3d_options as vo
        opts = vo.load()
        radius = opts["radius"] if radius is None else radius
        lod = opts["lod"] if lod is None else lod
        far_lod = opts["far_lod"] if far_lod is None else far_lod
        self.setWindowTitle(f"3D view — {seed}")
        self.resize(1280, 760)
        self.seed, self.mc, self.large = int(seed), int(mc), bool(large)
        self.x0, self.z0 = int(x), int(z)
        self.radius = int(radius)
        self.version = version
        self._pack_setting = opts["shader_pack"]
        # (12/12) the 3D image is a window of its own (QOpenGLWindow) in a container: drawn straight to the screen
        # (12/12) Unlimited: no VSync at all (no limit, even beyond the screen's rate)
        _vs = bool(opts["vsync"]) and int(opts["max_fps"]) > 0
        self.gl = View3DGL(self, pack_path=pack_path(opts["shader_pack"]), vsync=_vs)
        self.gl_box = QWidget.createWindowContainer(self.gl, self)
        self.gl_box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.gl.box = self.gl_box
        if self.gl.pack_path:                    # (12/12) the user's options of that pack
            self.gl.pack_opts = vo.pack_opts_get(vo.pack_name(self.gl.pack_path))
        vo.apply_gl(self.gl, opts)
        self._vsync_window(_vs)
        self._vsync_on = self.gl.vsync = _vs
        self.stream = bool(opts["stream"])
        self._gen = 0                 # (26/11) bumped when the view is generated again: late results dropped
        self._opts_dlg = None
        self.lod = int(lod)
        self.far_lod = int(far_lod) if far_lod is not None else 768
        if self.lod > 0:                    # (11/12) horizon Off: the distant terrain keeps its own distance
            self.far_lod = min(self.far_lod, self.lod)
        self.lod_levels = vo.far_levels(opts)         # blocks: cells of 1 / 2 / 4 blocks up to there, then 8
        self.far_quality = int(opts["far_quality"])
        self.gl.far = float(max(self.lod, self.far_lod, self.radius * 16))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.gl_box, 1)
        # (27/11) no bar: everything is in Settings (Esc). Overlays (qtui/view3d_hud): the status card (fps, speed,
        # generation) top left, the position card (seed, version, coordinates, biome, noises) top right, hints at
        # the bottom, Enter: what to copy (/tp…)
        from qtui import view3d_hud as hud
        # (12/12) the cards drawn by the 3D window over its image (their parent is never on screen)
        self.hud_host = hud.HudHost()
        self.hud_host.resize(1280, 760)
        self.status = hud.StatusCard(self.hud_host)
        self.status.move(14, 14)
        self.info = hud.InfoCard(self.hud_host, self.seed, self.version or "26.2", self.large)
        self.hint = hud.HintChip(self.hud_host)
        self.toast = hud.Toast(self.hud_host)
        for c in (self.status, self.info, self.hint, self.toast):
            self.hud_host.track(c)
        self.gl.hud_host = self.hud_host
        self.copy_panel = hud.CopyPanel(self)
        self.copy_panel.as_window(self.gl_box)
        self.copy_panel.copied.connect(lambda lab, txt: self.toast.show_text(f"Copied  ·  {txt}"))
        self.copy_panel.closed.connect(self._copy_closed)
        self.copy_panel.goto.connect(self._goto)
        self._msg = ""
        self._hints_left = 2
        self._gen_done = 0
        self._clim = None
        self._info_key = None
        self._overlays(opts)
        self._info_timer = QTimer(self)
        self._info_timer.timeout.connect(self._info_tick)
        self._info_timer.start(100)
        self.gl.time_of_day = float(opts["time_of_day"])
        self.gl.fps_changed.connect(self._fps)
        self.gl.speed_changed.connect(self._speed)
        self.gl.capture_changed.connect(self._on_capture)
        self.gl.escaped.connect(self._options)
        from PySide6.QtGui import QShortcut, QKeySequence
        sc = QShortcut(QKeySequence(Qt.Key.Key_F11), self, lambda: self.set_fullscreen(not self._is_full()))
        sc.setAutoRepeat(False)
        for k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):       # (27/11) what to copy: the /tp first
            sc = QShortcut(QKeySequence(k), self, self._copy_open)
            sc.setAutoRepeat(False)
        QShortcut(QKeySequence(Qt.Key.Key_F2), self, self._screenshot)
        sc = QShortcut(QKeySequence("Shift+F2"), self, self._shot_cover)   # (18/12) the view as the seed's cover
        sc.setAutoRepeat(False)
        sc = QShortcut(QKeySequence(Qt.Key.Key_F3), self, self._toggle_hud)
        sc.setAutoRepeat(False)                   # (12/12) F3 held: one step (then F4 for every detail)
        sc = QShortcut(QKeySequence(Qt.Key.Key_F4), self, self._toggle_full)   # (12/12) F3 + F4: every detail
        sc.setAutoRepeat(False)
        self._f3_prev = None
        self._f3_full = False
        self._want_full = bool(opts["fullscreen"])
        self._speed_save = QTimer(self)
        self._speed_save.setSingleShot(True)
        self._speed_save.timeout.connect(self._save_speed)
        self._warm = False
        self._closing = False
        self._fps_v = 0.0
        self._pool = None
        self._futures = {}
        self._sub_t = {}              # (04/12) future → when it was submitted (the opening report)
        self._stats = {}              # kind → [jobs, seconds in a worker, seconds queued, seconds back to the view]
        self._mstats = [0, 0.0, 0.0]  # results meshed / mapped on the view's side: [n, seconds, longest wait]
        self._mesh_pool = None
        self._done = {}
        self._jobs = []
        self._terrain = {}          # (cx, cz) → encoded bare terrain (world3d_jobs.encode_terrain)
        # (11/12) the caves' dark faces: kept here (near the camera) until it goes underground, then on the GPU;
        # made again by "cave" jobs where they were not kept
        self._deep = {}             # (cx, cz) → (solid, water) not on the GPU yet
        self._deep_lock = _threading.Lock()
        self._cave_up = set()       # 4 x 4 groups whose dark faces are on the GPU
        self._tops = {}             # (cx, cz) → the ground's height per column (world3d_mesh.column_tops)
        self._under = False
        self._under_raw = False     # (18/12) the camera itself underground (_under: + the linger after it)
        self._cave_left = None      # (18/12) (time, x, z) the camera was last underground
        self._cave_linger = False
        # (11/12) the groups already made stay in memory (most recently left kept, up to a share of the RAM): coming
        # back draws them again at once instead of generating them again
        import collections
        self._gcache = collections.OrderedDict()   # (gx, gz) → (solid, order, water, caps, chunks, tops, bytes)
        self._gcache_bytes = 0
        try:
            from qtui.memory import view3d_budget_mb      # (12/12) Settings › Performance › Memory for the 3D view
            self._gcache_max = int(view3d_budget_mb()) << 20
        except Exception:
            self._gcache_max = 1 << 30
        # (11/12) the drawing thread gets Python's hand back every 1 ms (5 ms by default) while the results of the
        # generation are taken in another thread: fewer hitches when flying
        import sys
        self._switch0 = sys.getswitchinterval()
        sys.setswitchinterval(0.001)
        # (11/12) what exists now is never scanned again by the full garbage collections (SSA runs one every
        # ~60 s in the drawing thread: a long hitch with a big memory) — only what is made from now on
        try:
            import gc
            gc.freeze()
        except Exception:
            pass
        self._models = None
        self._tints = None
        self._t0 = time.time()
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._poll)
        # (06/12) the loading thread starts now, not after the window's first images (OpenGL and a shader pack set up
        # on show: the jar was read 1.2 s after the opening, with Photon)
        self._start()

    # ── generation ──────────────────────────────────────────────────────────
    def _start(self):
        if self._models is not None:
            self._jobs_for_view()
            return
        # (27/11) the jar, models and tints are read and the worker processes started in a thread: the window
        # draws (and answers) from the first frame instead of freezing ~1-2 s
        import threading
        self._message("Loading the textures…")
        self._loaded = None
        threading.Thread(target=self._load_bg, daemon=True).start()
        self._load_timer = QTimer(self)
        self._load_timer.timeout.connect(self._load_check)
        self._load_timer.start(30)

    def _load_data(self, a=None, maps=None):
        """The heavy part of the loading (any thread): {assets, data, models, mesher, maps, tints, h} or None.
        a, maps: (03/12) the jar's assets and colour maps when already read."""
        import mc_assets
        import world3d as w3
        from world3d_models import BlockModels
        from world3d_mesh import Mesher, BiomeTints
        if a is None:
            a = mc_assets.assets_for(self.version or "26.2")
        if a is None:
            return None
        data = w3.data_for(self.mc)
        models = _MODELS.get(a.path)          # (04/12) kept for the next 3D views (textures already read)
        if models is None:
            models = _MODELS[a.path] = BlockModels(a)
        if maps is None:
            maps = _maps_for(a)
        h = _surface_h(self.mc, self.seed, self.x0, self.z0, self.large)      # (06/12) cached (a prestart made it)
        return {"assets": a, "models": models, "mesher": Mesher(models, data.get("block_tags", {})), "maps": maps,
                "tints": BiomeTints(maps, data["biomes"]), "h": h}

    def _load_apply(self, d):
        if d is None:
            self._message("Minecraft Java wasn't found: the 3D view needs the game's textures. Install it, or "
                          "pick its folder in SSA's Settings → Files & data → Minecraft.")
            return False
        self._models = d["models"]
        self._tex0 = (getattr(self._models, "n_read", 0), getattr(self._models, "t_read", 0.0))   # (06/12) report
        self._message("")
        self.gl.models = self._models
        self._mesher, self._maps, self._tints = d["mesher"], d["maps"], d["tints"]
        self._jar = d["assets"].path
        h = d["h"]
        keep = getattr(self, "_keep_cam", None)
        if keep is not None:                          # reopened (a shader pack chosen): the same view
            self.gl.cam = np.array(keep[0], np.float64)
            self.gl.yaw, self.gl.pitch = keep[1], keep[2]
            self._aim_from_camera()
            return True
        # camera above the centre
        self.gl.look_at((self.x0 - 40.0, max(h, 62) + 45.0, self.z0 - 40.0), (self.x0, max(h, 62), self.z0))
        self._aim_from_camera()
        self._cam_open = (float(self.gl.cam[0]), float(self.gl.cam[2]))     # (06/12) _stream_tick
        return True

    def _aim_from_camera(self):
        """(03/12) the first jobs ordered from the camera and its facing (as once it flies: _stream_tick), not
        from the start point it looks at (the regions there were taken by x, z when as far)."""
        try:
            y = math.radians(self.gl.yaw)
            self._heading = (math.cos(y), math.sin(y))
            self._cam_off = (self.x0 - float(self.gl.cam[0]), self.z0 - float(self.gl.cam[2]))
        except Exception:
            pass

    def apply_pack_options(self, opts):
        """(12/12) the shader pack's own options (Settings → Shaders): its programs made again in this window, the
        world kept. → "" or what went wrong."""
        err = self.gl.reload_pack(opts)
        if not err:
            self.toast.show_text("Shader options applied")
        return err

    def reopen(self):
        """(27/11) the same view in a new window (a shader pack needs a new OpenGL context)."""
        w = View3DWindow(self.seed, self.mc, int(self.gl.cam[0]), int(self.gl.cam[2]), large=self.large,
                         version=self.version)
        w._keep_cam = (tuple(self.gl.cam), self.gl.yaw, self.gl.pitch)
        w.resize(self.size())
        if self.isFullScreen():
            w._want_full = True
        _OPEN[:] = [x for x in _OPEN if x.isVisible()] + [w]
        w.show()
        self.close()

    def _load(self):
        """The textures, models and tints (once), and the camera above the start point."""
        return self._load_apply(self._load_data())

    def _load_bg(self):
        try:
            # (03/12) the worker processes start, and get ready (world3d_jobs.warm), while the block models and
            # textures load (before: one after the other)
            import mc_assets
            import threading
            self._t_start = time.time()
            a = mc_assets.assets_for(self.version or "26.2")
            self._t_jar = time.time()
            maps = None
            if a is not None and not self._closing and self._pool is None:
                maps = _maps_for(a)
                self._jar, self._maps = a.path, maps
                self._pool_starting = True
                threading.Thread(target=self._make_pool, daemon=True).start()
            d = self._load_data(a, maps) if a is not None else None
            self._t_load = time.time()
            if d is not None and not self._closing and self._pool is None and not getattr(self, "_pool_starting", False):
                self._jar, self._maps = d["assets"].path, d["maps"]
                self._make_pool()
            self._loaded = ("ok", d)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._loaded = ("error", e)

    def _load_check(self):
        if self._loaded is None:
            return
        self._load_timer.stop()
        kind, d = self._loaded
        if self._closing:
            return
        if kind != "ok":
            self._message(f"The 3D view could not start: {d}")
            return
        if self._load_apply(d):
            self._t_plan = time.time()            # (06/12) report: when the first plan was made
            self._jobs_for_view()

    def _make_pool(self):
        """The worker processes, started ahead (from the calling thread) — _submit waits for them (_warm)."""
        import multiprocessing as mp
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import wait as fwait, FIRST_COMPLETED
        from world3d_jobs import init_worker as wj_init, ping
        from world3d_jobs import warm
        self._pool_key = key = (self._jar, _workers())
        t_w = time.time()
        while _SHARED.get("pre_busy") and time.time() - t_w < 3.0:   # (06/12) a prestart still making its pool
            time.sleep(0.02)
        pool = _take_pool(key)                    # (04/12) the processes of a 3D view closed a moment ago
        self._warm_steps = []                     # (06/12) each new worker's cold start, step by step (report)
        self._t_pool = time.time()
        if pool is None:
            pool = _pool_class()(max_workers=_workers(), mp_context=mp.get_context("spawn"),
                                 initializer=wj_init, initargs=(self._jar, self._maps, _warm_args(
                                     self.seed, self.mc, self.large, self.x0, self.z0)))
        self._mesh_pool = ThreadPoolExecutor(max_workers=1)
        self._pool = pool
        if self._closing:
            pool.shutdown(wait=False, cancel_futures=True)
            return
        try:
            # (03/12) each worker made ready for the start (data, structures around, decoration compiled);
            # (04/12) the jobs go as soon as one is ready (they queue behind the others' warm-ups)
            # (06/12) first the processes already there (kept or started on hover: no new process to wait for),
            # the jobs go as soon as one answers; the missing processes are started by a thread meanwhile (it
            # took ~0.5 s before the first job, 16 processes started one after the other)
            n = _workers()
            wa = (self.seed, self.mc, self.large, self.x0 >> 4, self.z0 >> 4)
            have = len(getattr(pool, "_processes", None) or {})
            first = max(1, min(n, have))
            fs = [pool.submit(warm, *wa) for _ in range(first)]
            for f in fs:
                f.add_done_callback(self._warm_done)
            if first < n:
                pool._spawning = True

                def spawn_rest():
                    try:
                        for _ in range(n - first):
                            if self._closing:
                                break
                            pool.submit(warm, *wa).add_done_callback(self._warm_done)
                    except Exception:
                        pass
                    finally:
                        pool._spawning = False
                        self._t_spawned = time.time()
                import threading
                threading.Thread(target=spawn_rest, daemon=True).start()
            done, _ = fwait(fs, timeout=180, return_when=FIRST_COMPLETED)
            if not done:
                raise TimeoutError("no worker")
            next(iter(done)).result()
        except Exception:
            try:
                for f in [pool.submit(ping) for _ in range(_workers())]:
                    f.result(timeout=180)
            except Exception:
                pass
        self._t_warm = time.time()
        self._warm = True

    def _jobs_for_view(self, stream=False):
        """The jobs around (x0, z0), nearest first. stream=True (27/11): the camera moved — only what is missing
        (made or on its way: self._have), the distant regions made finer when they are closer now."""
        cx0, cz0 = self.x0 >> 4, self.z0 >> 4
        r = self.radius
        if stream:                                     # (06/12) the opening report: plans made again
            ctl = self.__dict__.setdefault("_ctl", {})
            if "drawn" not in ctl:
                ctl["replans"] = ctl.get("replans", 0) + 1
        if not stream:
            # (22/11) regions of 8 x 8 chunks, or 4 x 4 when there are too few to keep every process busy
            R = REGION
            if ((2 * r) // R + 1) ** 2 < 2 * _workers():
                R = REGION // 2
            self.region = R
            if not hasattr(self, "_t_report"):            # (03/12) the opening's times (console)
                ccx, ccz = int(math.floor(self.gl.cam[0])) >> 4, int(math.floor(self.gl.cam[2])) >> 4
                self._t_report = {"centre": (ccx // R, ccz // R)}
            self.gl.mask_org = (cx0 - 128, cz0 - 128)
            self._have, self._far_sub, self._far_loaded = set(), {}, {}
            self._det_parts = {}          # (04/12) the first region's quarters already drawn, per 4 x 4 group
            self._merged, self._member_of, self._group_got = {}, {}, {}
            self._ter_done, self._ter_sent = set(), set()
            self._cave_up = set()                      # (11/12) gone with the GPU's chunks (gl.reset)
            self._cave_left = None                     # (18/12) a new world: no linger from the old one
            with self._deep_lock:
                self._deep.clear()
        R = self.region
        regs = []
        rx0, rz0 = (cx0 - r) // R, (cz0 - r) // R
        rx1, rz1 = (cx0 + r) // R, (cz0 + r) // R
        for rx in range(rx0, rx1 + 1):
            for rz in range(rz0, rz1 + 1):
                c = ((rx + 0.5) * R - cx0, (rz + 0.5) * R - cz0)
                regs.append((self._prio(c[0] * 16.0, c[1] * 16.0) ** 2 / 256.0, rx, rz))
        regs.sort()
        lods = []
        T = 128
        # (11/12) horizon Off (0): no coarse tiles at all (the range below still held the tiles around)
        for tx in range((self.x0 - self.lod) // T, (self.x0 + self.lod) // T + 1) if self.lod > 0 else ():
            for tz in range((self.z0 - self.lod) // T, (self.z0 + self.lod) // T + 1):
                d = math.hypot((tx + 0.5) * T - self.x0, (tz + 0.5) * T - self.z0)
                if d <= self.lod + T:
                    lods.append((self._prio((tx + 0.5) * T - self.x0, (tz + 0.5) * T - self.z0), tx, tz))
        lods.sort()
        # (26/11) the far terrain from the real blocks (decorated regions of 8 x 8 chunks meshed as columns, cells
        # of 1 / 2 / 4 / 8 blocks with the distance) out to far_lod; the coarse height tiles beyond
        FR = self.FAR_REGION
        fars = []
        det = (cx0 - r, cz0 - r, cx0 + r, cz0 + r)          # chunks of the detailed area
        L = self.far_lod
        for rx in range((self.x0 - L) // (FR * 16), (self.x0 + L) // (FR * 16) + 1) if L > 0 else ():
            for rz in range((self.z0 - L) // (FR * 16), (self.z0 + L) // (FR * 16) + 1):
                if rx * FR >= det[0] and rz * FR >= det[1] and rx * FR + FR - 1 <= det[2] and rz * FR + FR - 1 <= det[3]:
                    continue                                  # all detailed
                # the distance to the region's nearest point
                nx = min(max(self.x0, rx * FR * 16), rx * FR * 16 + FR * 16)
                nz = min(max(self.z0, rz * FR * 16), rz * FR * 16 + FR * 16)
                d = math.hypot(nx - self.x0, nz - self.z0)
                if d > L:
                    continue
                lev = 1 if d < self.lod_levels[0] else 2 if d < self.lod_levels[1] else 4 if d < self.lod_levels[2] else 8
                # (03/12) its priority: from the part the detail does not cover (only that part is seen; before,
                # the regions under the camera were made first, as a distant region, while their detail waited)
                vx, vz = _nearest_outside(self.x0, self.z0, rx * FR * 16, rz * FR * 16, FR * 16,
                                          det[0] * 16, det[1] * 16, det[2] * 16 + 16, det[3] * 16 + 16)
                fars.append((self._prio(vx - self.x0, vz - self.z0), rx, rz, lev))
        fars.sort()
        self._far_level = {(rx, rz): lev for _, rx, rz, lev in fars}
        # closer now: the distant region again with smaller cells
        for (rx, rz), lev in self._far_level.items():
            if self._far_loaded.get((rx, rz), lev) > lev:
                self._have.discard(("far", rx, rz))
        G = self.GROUP["lod"]
        self._group_exp = {}
        for _, tx, tz in lods:
            gk = ("lod", tx // G, tz // G)
            if gk not in self._merged:
                self._group_exp.setdefault(gk, set()).add(("lod", tx, tz))
        have = self._have
        regs = [e for e in regs if ("deco", e[1], e[2]) not in have]
        # (11/12) regions whose groups are all in memory: drawn again from there (the mesh thread), not generated
        keep_regs = []
        for e in regs:
            if self._mesh_pool is not None and self._cached_region(e[1], e[2]):
                self._have.add(("deco", e[1], e[2]))
                self._mesh_submit(self._from_cache, e[1], e[2], self._gen)
            else:
                keep_regs.append(e)
        regs = keep_regs
        fars = [e for e in fars if ("far", e[1], e[2]) not in have]
        lods = [e for e in lods if ("lod", e[1], e[2]) not in have and ("lod", e[1], e[2]) not in self._member_of]
        # nearest first: each region's bare terrain (+2 chunks around) first, in blocks of 4 x 4 chunks made once
        # (TER) and shared by the regions; the coarse tiles interleaved (they fill the horizon fast)
        jobs, li, queued = [], 0, set(self._ter_done) | self._ter_sent
        # (28/11) the detail first: a distant region waits as a detailed one 1.4 × as far
        order = [(d, "deco", rx, rz) for d, rx, rz in regs] + [(self.FAR_WAIT * d * d / 256.0 + 1e-3, "far", rx, rz)
                                                              for d, rx, rz, _ in fars]
        if getattr(self, "_fast", False):
            # (28/11) flying fast: the detail around where the camera goes first, all of it, then the distance
            order = [e for e in order if e[1] == "deco"] + [(1e9 + k, *e[1:]) for k, e in enumerate(
                sorted(e for e in order if e[1] != "deco"))]
        order.sort()
        T4 = self.TER
        # (04/12) the region under the camera at the opening: first in 4 quarters made at the same time (each
        # decorates 4 x 4 chunks instead of 6 x 6: detail ~2 × sooner), shown until the whole region (the blocks
        # every other region gets) replaces them
        quarter = None
        if not stream and regs and R >= 4:
            quarter = (regs[0][1], regs[0][2])
        for _, kind, rx, rz in order:
            for b in self._ter_blocks(rx, rz, self.region if kind == "deco" else FR):
                if b not in queued and all((b[0] * T4 + i, b[1] * T4 + j) in self._terrain
                                           for i in range(T4) for j in range(T4)):
                    queued.add(b)                     # made before (the view generated again)
                    self._ter_done.add(b)
                if b not in queued:
                    queued.add(b)
                    jobs.append(("ter",) + b)
            if getattr(self, "_fast", False) and kind == "deco":
                jobs.append((kind, rx, rz))           # (28/11) no horizon tile between the detailed regions
                continue
            if kind == "deco" and (rx, rz) == quarter:
                S = R // 2
                jobs += [("dq", rx * 2 + i, rz * 2 + j) for i in (0, 1) for j in (0, 1)]
                self._quarter = (S, (rx, rz))
            if li < self.LOD_EARLY:
                jobs += [("lod", tx, tz) for _, tx, tz in lods[li:li + 2]]
                li += 2
            jobs.append((kind, rx, rz))
        jobs += [("lod", tx, tz) for _, tx, tz in lods[li:]]
        self._jobs = jobs
        if self._pool is None and not getattr(self, "_pool_starting", False):
            import threading
            self._pool_starting = True
            threading.Thread(target=self._make_pool, daemon=True).start()
        self._submit()
        if not self.poll.isActive():
            self.poll.start(50)

    TER = 4
    # (04/12) the horizon tiles interleaved with the first jobs (the nearest horizon soon); the others come after
    # the detailed and distant regions: short and independent, they fill the workers at the end (simulated with
    # 23 workers and Ed's job times: everything ~5 % sooner)
    LOD_EARLY = 16
    FAR_WAIT = 2.0              # (28/11) a distant region waits as a detailed one √2 × as far
    AHEAD = 2                   # jobs submitted beyond one per worker

    FAR_REGION = 8

    # ── (27/11) the world follows the camera, like the game ─────────────────
    LOOKAHEAD = 1.2             # (28/11) seconds of flight ahead the generation aims at
    FAST = 40.0                 # (28/11) blocks/s: faster, the detail goes before the distant terrain

    def _prio(self, dx, dz):
        """(28/11) a job's priority distance (blocks) from the generation's centre: what lies ahead of the flight
        (or of the view when still) comes first, what is behind waits (up to 1.8 × its distance)."""
        o = getattr(self, "_cam_off", (0.0, 0.0))   # from the camera itself (the centre is ahead of it)
        dx, dz = dx + o[0], dz + o[1]
        d = math.hypot(dx, dz)
        h = getattr(self, "_heading", None)
        if h is None or d < 1e-6:
            return d
        c = (dx * h[0] + dz * h[1]) / d
        return d * (1.0 + 0.4 * (1.0 - c))

    def _stream_tick(self):
        """(27/11) the world follows the camera; (28/11) it aims where the camera is going (its speed × LOOKAHEAD
        ahead), every 0.25 s once it moved 12 blocks, and the jobs not started yet are put back in the queue to
        be ordered again (they no longer hold the workers for places left behind)."""
        if not getattr(self, "stream", True) or self._models is None or not self._warm or not hasattr(self, "_have"):
            return
        now = time.time()
        if now - getattr(self, "_stream_t", 0.0) < 0.25:
            return
        self._stream_t = now
        v = self.gl.vel
        vx, vz = float(v[0]), float(v[2])
        sp = math.hypot(vx, vz)
        self._fast = sp > self.FAST
        if sp > 2.0:
            self._heading = (vx / sp, vz / sp)
        else:
            y = math.radians(self.gl.yaw)
            self._heading = (math.cos(y), math.sin(y))
        # (06/12) the camera hasn't moved since the opening: the first plan (ordered from the camera already,
        # _aim_from_camera) stays — it was made again at once (camera 56 blocks from the start), dropping the
        # first region's quarters
        c0 = getattr(self, "_cam_open", None)
        if c0 is None:
            c0 = self._cam_open = (float(self.gl.cam[0]), float(self.gl.cam[2]))
        if sp <= 2.0 and math.hypot(float(self.gl.cam[0]) - c0[0], float(self.gl.cam[2]) - c0[1]) < 12.0:
            return
        self._cam_open = (-1e18, -1e18)               # moved once: the usual rule from now on
        ahead = min(sp * self.LOOKAHEAD, self.radius * 16 * 0.75)
        cx = float(self.gl.cam[0]) + (vx / sp * ahead if sp > 1e-6 else 0.0)
        cz = float(self.gl.cam[2]) + (vz / sp * ahead if sp > 1e-6 else 0.0)
        if math.hypot(cx - self.x0, cz - self.z0) < 12.0:
            return
        self.x0, self.z0 = int(math.floor(cx)), int(math.floor(cz))
        self._cam_off = (self.x0 - float(self.gl.cam[0]), self.z0 - float(self.gl.cam[2]))
        ccx, ccz = self.x0 >> 4, self.z0 >> 4
        mo = self.gl.mask_org
        if abs(ccx - (mo[0] + 128)) > 40 or abs(ccz - (mo[1] + 128)) > 40:
            self.gl.set_mask_org((ccx - 128, ccz - 128))
        self._requeue_pending()
        self._unload()
        self._jobs_for_view(stream=True)

    def _requeue_pending(self):
        """(28/11) the submitted jobs no worker has started: cancelled, so that the new order decides."""
        for fut in list(self._futures):
            if fut.running() or not fut.cancel():
                continue
            kind, rx, rz = self._futures.pop(fut)
            self._sub_t.pop(fut, None)
            if kind == "ter":
                self._ter_sent.discard((rx, rz))
            else:
                self._have.discard((kind, rx, rz))
                if kind == "far":
                    self._far_sub.pop((rx, rz), None)

    def _unload(self):
        """What is now too far behind: off the GPU and forgotten (made again if the camera comes back)."""
        x, z = self.x0, self.z0

        def far_of(x0, z0, size):                 # the distance to a square's nearest point
            nx = min(max(x, x0), x0 + size)
            nz = min(max(z, z0), z0 + size)
            return math.hypot(nx - x, nz - z)
        R, FR, G, T = self.region, self.FAR_REGION, self.DET_GROUP, 128
        keep_det = self.radius * 16 + 160
        keep_far = max(self.far_lod, self.radius * 16) + 192
        keep_lod = self.lod + 320
        for key in list(self.gl.chunks):
            k0 = key[0]
            if k0 in ("det", "cap") and far_of((key[1] * G // R) * R * 16, (key[2] * G // R) * R * 16,
                                                R * 16) > keep_det:
                self.gl.remove_chunk(key)
            elif k0 == "far" and far_of(key[1] * FR * 16, key[2] * FR * 16, FR * 16) > keep_far:
                self.gl.remove_chunk(key)
                self._far_loaded.pop((key[1], key[2]), None)
            elif k0 == "lod" and far_of(key[1] * T, key[2] * T, T) > keep_lod:
                self.gl.remove_chunk(key)
            elif k0 == "g" and far_of(key[2] * 4 * T, key[3] * 4 * T, 4 * T) > keep_lod:
                self.gl.remove_chunk(key)
                for m in self._merged.pop(key[1:], []):
                    self._member_of.pop(m, None)
                    self._have.discard(m)
        for h in list(self._have):
            kind, a, b = h
            if kind == "deco" and far_of(a * R * 16, b * R * 16, R * 16) > keep_det:
                self._have.discard(h)
                self._done.pop((a, b), None)
            elif kind == "far" and far_of(a * FR * 16, b * FR * 16, FR * 16) > keep_far:
                self._have.discard(h)
            elif kind == "lod" and h not in self._member_of and far_of(a * T, b * T, T) > keep_lod:
                self._have.discard(h)
        for gk in [g for g, got in self._group_got.items() if far_of(g[1] * 4 * T, g[2] * 4 * T, 4 * T) > keep_lod]:
            del self._group_got[gk]

    def _ter_blocks(self, rx, rz, R=None):
        R, T = R or self.region, self.TER
        return [(bx, bz) for bx in range((rx * R - 2) // T, (rx * R + R + 1) // T + 1)
                for bz in range((rz * R - 2) // T, (rz * R + R + 1) // T + 1)]

    def _ready(self, job):
        if job[0] == "dq":
            return all(b in self._ter_done for b in self._ter_blocks(job[1], job[2], self._quarter[0]))
        if job[0] == "deco":
            return all(b in self._ter_done for b in self._ter_blocks(job[1], job[2]))
        if job[0] == "far":
            return all(b in self._ter_done for b in self._ter_blocks(job[1], job[2], self.FAR_REGION))
        return True

    def _submit(self):
        import world3d_jobs as wj
        if not self._warm:
            return
        while self._jobs and len(self._futures) < _workers() + self.AHEAD:
            k = next((i for i, j in enumerate(self._jobs[:64]) if self._ready(j)), None)
            if k is None:
                if self._futures:
                    break
                k = 0                           # nothing running: go on anyway (the job makes its terrain)
            kind, rx, rz = self._jobs.pop(k)
            if kind == "ter":
                self._ter_sent.add((rx, rz))
            else:
                self._have.add((kind, rx, rz))
                if kind == "far":
                    self._far_sub[(rx, rz)] = self._far_level[(rx, rz)]
            if kind == "ter":
                fut = self._pool.submit(wj.timed, wj.terrain_job, self.seed, self.mc, self.large, rx * self.TER, rz * self.TER,
                                        self.TER)
            elif kind == "lod":
                fut = self._pool.submit(wj.timed, wj.lod_job, self.seed, self.mc, self.large, rx * 128, rz * 128, 128, 4, True)
            elif kind == "dq":
                S = self._quarter[0]
                c0x, c0z = rx * S, rz * S
                ter = {(cx, cz): self._terrain[(cx, cz)] for cx in range(c0x - 2, c0x + S + 2)
                       for cz in range(c0z - 2, c0z + S + 2) if (cx, cz) in self._terrain}
                fut = self._pool.submit(wj.timed, wj.region_job, self.seed, self.mc, self.large, c0x, c0z,
                                        S, True, True, ter, False, origin=(self.x0 >> 4, self.z0 >> 4),
                                        prep=self._prep(kind))
            elif kind == "far":
                R = self.FAR_REGION
                c0x, c0z = rx * R, rz * R
                ter = {(cx, cz): self._terrain[(cx, cz)] for cx in range(c0x - 2, c0x + R + 2)
                       for cz in range(c0z - 2, c0z + R + 2) if (cx, cz) in self._terrain}
                fut = self._pool.submit(wj.timed, wj.region_job, self.seed, self.mc, self.large, c0x, c0z,
                                        R, True, True, ter, True, self._far_level[(rx, rz)],
                                        origin=(self.x0 >> 4, self.z0 >> 4))
            else:
                # (22/11) the bare terrain other jobs already made around this region (each chunk made once)
                R = self.region
                c0x, c0z = rx * R, rz * R
                ter = {(cx, cz): self._terrain[(cx, cz)] for cx in range(c0x - 2, c0x + R + 2)
                       for cz in range(c0z - 2, c0z + R + 2) if (cx, cz) in self._terrain}
                fut = self._pool.submit(wj.timed, wj.region_job, self.seed, self.mc, self.large, c0x, c0z,
                                        R, kind in ("deco", "cave"), True, ter, True,
                                        origin=(self.x0 >> 4, self.z0 >> 4),
                                        prep=self._prep(kind) if kind in ("deco", "cave") else None)
            self._futures[fut] = (kind, rx, rz)
            self._sub_t[fut] = time.time()
            if kind in ("deco", "dq") and self._is_centre(kind, rx, rz):
                self.__dict__.setdefault("_ctl", {}).setdefault(kind + "_sent", time.time())

    def _poll(self):
        done = [f for f in self._futures if f.done()]
        for fut in done:
            kind, rx, rz = self._futures.pop(fut)
            try:
                res = fut.result()
                self._took_key = (rx, rz)
                res = self._took(fut, kind, res)
            except Exception:
                import traceback
                traceback.print_exc()
                if kind == "ter":
                    self._ter_done.add((rx, rz))      # the regions make what's missing themselves
                else:
                    self._have.discard((kind, rx, rz))
                continue
            if kind != "ter" and (kind, rx, rz) not in self._have:
                continue                              # (27/11) left behind: the camera went on
            if kind != "ter":
                self._gen_done += 1
            ter = res.pop("terrain", None) if isinstance(res, dict) else None
            if ter:
                self._terrain.update(ter)
            if kind == "ter":
                self._ter_done.add((rx, rz))
                self._centre_ter()
                continue
            if "groups" in res:                 # (11/12) prepared in the worker: the textures to map, then drawn
                self._mesh_submit(self._take_groups, res, kind, rx, rz, self._gen)
                continue
            if "meshes" in res:                 # meshed in the worker: only the texture layers to map
                self._mesh_submit(self._take_meshes, res, kind, rx, rz, self._gen)
                continue
            if kind == "lod":
                self._mesh_submit(self._mesh_lod, res, rx, rz, self._gen)
                continue
            dec = kind == "deco"
            if not dec and (rx, rz) in self._done:
                continue                       # the decorated version came first
            self._mesh_submit(self._mesh_region, res, dec, rx, rz, self._gen)
        self._stream_tick()
        self._cave_tick()
        self._submit()
        self._report_times()
        n_dec = sum(1 for v in self._done.values() if v)
        tot = len(self._done)
        self._update_status(n_dec, tot)

    def _took(self, fut, kind, res):
        """(04/12) a job's result unwrapped (world3d_jobs.timed), its times counted."""
        t_sub = self._sub_t.pop(fut, None)
        if not (isinstance(res, dict) and "_res" in res):
            return res
        now = time.time()
        st = self._stats.setdefault(kind, [0, 0.0, 0.0, 0.0])
        st[0] += 1
        st[1] += res["_w"]
        if t_sub is not None:
            st[2] += max(0.0, res["_s"] - t_sub)
        st[3] += max(0.0, now - res["_s"] - res["_w"])
        if kind in ("deco", "dq") and self._is_centre(kind, *getattr(self, "_took_key", (None, None))):
            ctl = self.__dict__.setdefault("_ctl", {})
            ctl.setdefault(kind + "_start", res["_s"])
            ctl.setdefault(kind + "_end1", res["_s"] + res["_w"])          # the first one done / back
            ctl.setdefault(kind + "_back1", now)
            ctl[kind + "_end"] = max(ctl.get(kind + "_end", 0.0), res["_s"] + res["_w"])
            ctl[kind + "_back"] = max(ctl.get(kind + "_back", 0.0), now)
        return res["_res"]

    def _is_centre(self, kind, rx, rz):
        """(06/12) a job of the region under the camera at the opening (its quarters included)."""
        r = getattr(self, "_t_report", None)
        if r is None or rx is None:
            return False
        if kind == "deco":
            return (rx, rz) == r["centre"]
        q = getattr(self, "_quarter", None)
        return kind == "dq" and q is not None and q[1] == r["centre"] and (rx // 2, rz // 2) == q[1]

    def _centre_ter(self):
        """(06/12) when the bare terrain the centre region (or its first quarter) needs was all made."""
        r = getattr(self, "_t_report", None)
        if r is None:
            return
        ctl = self.__dict__.setdefault("_ctl", {})
        if "ter" not in ctl and all(b in self._ter_done for b in self._ter_blocks(*r["centre"])):
            ctl["ter"] = time.time()
        q = getattr(self, "_quarter", None)
        if "ter_q" not in ctl and q is not None and q[1] == r["centre"]:
            qs = [(q[1][0] * 2 + i, q[1][1] * 2 + j) for i in (0, 1) for j in (0, 1)]
            if any(all(b in self._ter_done for b in self._ter_blocks(x, z, q[0])) for x, z in qs):
                ctl["ter_q"] = time.time()

    def _mesh_submit(self, fn, *args):
        """(04/12) work for the view's mesh thread, timed (the opening report)."""
        t_sub = time.time()
        ms = self._mstats

        def run():
            t = time.time()
            ms[2] = max(ms[2], t - t_sub)
            try:
                fn(*args)
            finally:
                ms[0] += 1
                d = time.time() - t
                ms[1] += d
                # (06/12) the slowest result on this side, and what it was (the report)
                slow = self.__dict__.setdefault("_mslow", [0.0, ""])
                if d > slow[0]:
                    what = args[1] if fn == self._take_meshes and len(args) > 1 else getattr(fn, "__name__", "?")
                    slow[:] = [d, str(what)]
        self._mesh_pool.submit(run)

    def _warm_done(self, f):
        """(06/12) a worker's warm-up ended: its cold start's steps kept for the report (None: it was warm)."""
        try:
            r = f.result()
            if isinstance(r, tuple) and len(r) > 2 and r[2]:
                self._warm_steps.append(r[2])
        except Exception:
            pass

    def _cold_line(self):
        """(06/12) the workers started for this view: where their cold start went (median of each step), and when
        the last one was ready — '' when none was started (processes kept from a closed view)."""
        steps = [st for st in (getattr(self, "_warm_steps", ()) or ()) if "np0" in st]
        if not steps:
            return ""
        t_pool = getattr(self, "_t_pool", None) or self._t0
        names = (("process created", "t_pool", "proc"), ("Python", "proc", "np0"), ("numpy", "np0", "np1"),
                 ("waiting for its warm-up", "np1", "warm"), ("world data", "warm", "world"),
                 ("block models", "world", "models"), ("terrain", "models", "chunks"),
                 ("decoration", "chunks", "deco"), ("structures", "deco", "structs"), ("mesh", "structs", "mesh"))
        parts = []
        for label, a, b in names:
            d = []
            for st in steps:
                ta = t_pool if a == "t_pool" else st.get(a)
                tb = st.get(b)
                if ta is not None and tb is not None:
                    d.append(max(0.0, tb - ta))
            if d:
                d.sort()
                parts.append(f"{label} {d[len(d) // 2]:.2f} s")
        last = max((st.get("mesh") or st.get("warm") or 0.0) for st in steps)
        if last < self._t0:                 # (06/12) started when "View in 3D" was hovered (view3d.prestart)
            return ("3D view workers (started before the view opened, when “View in 3D” was hovered): "
                    + " · ".join(parts) + f"  (median of {len(steps)}; ready {self._t0 - last:.1f} s before)")
        return ("3D view workers (started now): " + " · ".join(parts) + f"  (median of {len(steps)} workers; "
                f"the last one ready at {last - self._t0:.1f} s)")

    def _centre_line(self):
        """(06/12) the region under the camera, step by step (seconds since the window opened): its bare terrain
        all made, its quarters and the whole region sent / started / done in a worker / back, drawn."""
        ctl = dict(getattr(self, "_ctl", {}) or {})
        if not ctl:
            return ""
        t0 = self._t0

        def t(k):
            v = ctl.get(k)
            return f"{v - t0:.1f}" if v else "–"

        def t2(v):
            return f"{v - t0:.1f}" if v else "–"
        parts = [f"terrain around it {t('ter')} s"]
        if "dq_sent" in ctl or "ter_q" in ctl:
            parts.append(f"quarters: terrain {t('ter_q')} · sent {t('dq_sent')} · started {t('dq_start')} · "
                         f"first done {t('dq_end1')} · back {t('dq_back1')} (all back {t('dq_back')})")
        parts.append(f"whole region: sent {t('deco_sent')} · started {t('deco_start')} · done {t('deco_end')} · "
                     f"back {t('deco_back')}")
        parts.append(f"drawn {t('drawn')}")
        n_ter = sum(1 for b in self._ter_blocks(*self._t_report["centre"]))
        gi, gp = getattr(self.gl, "_t_init_gl", None), getattr(self.gl, "_t_init_pack", None)
        op = ((f"OpenGL start {gi:.1f} s" + (f" (shader pack {gp:.1f} s)" if gp else "") + " · ") if gi else "")
        op += (f"window: jar read {t2(getattr(self, '_t_jar', None))} · loaded {t2(getattr(self, '_t_load', None))}"
              f" · first plan {t2(getattr(self, '_t_plan', None))} · all workers started "
              f"{t2(getattr(self, '_t_spawned', None))} · ")
        return ("3D view centre: " + op + " · ".join(parts) + f"  ({n_ter} terrain jobs under it, plans redone "
                f"while opening: {ctl.get('replans', 0)}, workers ready {(getattr(self, '_t_warm', t0) - t0):.1f} s)")

    def _report_times(self):
        """(03/12) one line in the console when the view has opened: when the textures, the workers, the detail
        under the camera and everything were ready (seconds since the window opened)."""
        r = getattr(self, "_t_report", None)
        if r is None or r.get("said") or not self._warm:
            return
        now = time.time()
        if "t_centre" not in r and self._done.get(r["centre"]):
            r["t_centre"] = now
        if "t_centre" in r:
            self.__dict__.setdefault("_ctl", {}).setdefault("drawn", r["t_centre"])
        if self._jobs or self._futures:
            return
        r["said"] = True
        t0 = self._t0

        def ts(t):
            return f"{t - t0:.1f} s" if t else "?"
        print(f"3D view opened: loaded {ts(getattr(self, '_t_load', None))} · workers ready "
              f"{ts(getattr(self, '_t_warm', None))} · detail under the camera {ts(r.get('t_centre'))} · "
              f"everything {ts(now)}  ({_workers()} workers, {self.radius} chunks of detail, distant terrain "
              f"{self.far_lod} blocks, horizon {self.lod} blocks){_lib_note()}", flush=True)
        # (08/12) the diagnostic lines (where the time went) only with SSA_3D_DETAILS=1
        if not os.environ.get("SSA_3D_DETAILS"):
            return
        # (04/12) where the time went: each kind's jobs (time in a worker), how busy the workers were, the waits
        el = max(1e-6, now - (getattr(self, "_t_warm", None) or t0))
        busy = sum(v[1] for v in self._stats.values())
        n = sum(v[0] for v in self._stats.values()) or 1
        kinds = " · ".join(f"{k} {v[0]} × {v[1] / max(1, v[0]):.2f} s" for k, v in sorted(self._stats.items()))
        ms = self._mstats
        m, t0r = self._models, getattr(self, "_tex0", (0, 0.0))
        nr, tr = getattr(m, "n_read", 0) - t0r[0], getattr(m, "t_read", 0.0) - t0r[1]
        texr = f" · {nr} textures read in {tr:.2f} s" if nr > 0 else ""
        # (06/12) the view side's slowest result and its parts (textures, layers, merge, shader pack)
        slow = getattr(self, "_mslow", None)
        if slow and slow[0] > 0.05:
            vp = dict(getattr(self, "_vparts", {}))
            g = self.gl
            for k, a in (("shader pack start", "_t_pack_init"), ("shader pack conversion", "_t_pack_conv")):
                if getattr(g, a, 0.0) > 0.0:
                    vp[k] = getattr(g, a)
            parts = ", ".join(f"{k} {v:.2f}" for k, v in vp.items() if v >= 0.01)
            texr += f" · slowest {slow[0]:.2f} s ({slow[1]})" + (f" · time in: {parts} s" if parts else "")
        print(f"3D view details: {kinds} (time in a worker) · workers busy {100.0 * busy / (_workers() * el):.0f} % · "
              f"queued {sum(v[2] for v in self._stats.values()) / n:.2f} s and back to the view "
              f"{sum(v[3] for v in self._stats.values()) / n:.2f} s on average · view side {ms[0]} results in "
              f"{ms[1]:.1f} s (longest wait {ms[2]:.1f} s){texr}", flush=True)
        cold = self._cold_line()
        if cold:
            print(cold, flush=True)
        cl = self._centre_line()
        if cl:
            print(cl, flush=True)

    def _mesh_region(self, res, dec, rx, rz, gen=None):
        from blocks3d import PALETTE as P
        if gen is not None and gen != self._gen:
            return
        try:
            remap = np.array([P.id(s) for s in res["palette"]], np.uint16)
            names = res["biome_names"]
            for (cx, cz), pad in res["chunks"].items():
                pad = remap[pad]
                tints = self._tints.chunk(res["biomes"][(cx, cz)], names, cx, cz)
                m = self._mesher.mesh(pad, tints)
                self.gl.add_chunk((cx, cz), (cx * 16.0, 0.0, cz * 16.0), m["solid"], m["water"])
            self._done[(rx, rz)] = self._done.get((rx, rz), False) or dec
        except Exception:
            import traceback
            traceback.print_exc()

    def _take_meshes(self, res, kind, rx, rz, gen=None):
        from world3d_mesh import NO_LAYER
        if gen is not None and gen != self._gen:
            return
        if (kind, rx, rz) not in self._have:
            return                              # (27/11) left behind while it was made (the camera went on)
        if kind == "cave":
            self._have.discard((kind, rx, rz))  # (11/12) taken: asked again later if its faces are let go
        try:
            # (04/12) only the layers this result uses: a worker sends every texture it ever met (refs), and a
            # 3D view opened again on kept workers got hundreds of them to load at once (4 s of waiting)
            refs = res["refs"]
            nl = len(refs)
            used = set()
            for solid_, water_ in res["meshes"].values():
                for v in (solid_, water_):
                    if len(v):
                        used.update(np.unique(v["layer"]).tolist())
                        l2 = v["layer2"]
                        used.update(np.unique(l2[l2 != NO_LAYER]).tolist())
            vp = self.__dict__.setdefault("_vparts", {})       # (06/12) where the view side's time goes (report)
            t_p = time.perf_counter()
            lut = np.zeros(nl + 1, np.uint16)
            for i in used:
                if 0 <= i < nl:
                    lut[i] = self._models.layer(refs[i])
            vp["textures"] = vp.get("textures", 0.0) + time.perf_counter() - t_p
            avg = {}

            def fix(v):
                if len(v):
                    v["layer"] = lut[np.minimum(v["layer"], nl)]
                    l2 = v["layer2"]
                    m = l2 != NO_LAYER
                    l2[m] = lut[np.minimum(l2[m], nl)]
                    # (04/12) flag 128 (far cells of 2+ blocks, the horizon): the layers of one colour
                    f = (v["tint"][:, 3] & 128) != 0
                    if f.any():
                        for fld in ("layer", "layer2"):
                            a = v[fld]
                            sel = f & (a != NO_LAYER)
                            for li in np.unique(a[sel]).tolist():
                                if li not in avg:
                                    avg[li] = self._models.avg_layer(int(li))
                                a[sel & (a == li)] = avg[li]
                        v["tint"][f, 3] &= 127
                return v
            det = {}
            for key, (solid, water) in res["meshes"].items():
                if gen is not None and gen != self._gen:
                    return
                t_p = time.perf_counter()
                solid, water = fix(solid), fix(water)
                vp["layers"] = vp.get("layers", 0.0) + time.perf_counter() - t_p
                if key == "lod":
                    self._group_add("lod", rx, rz, 128, 2, solid, water, gen)
                elif key == "lodm":
                    S = self.FAR_REGION * 16
                    self.gl.add_chunk(("far", rx, rz), (rx * float(S), 0.0, rz * float(S)), solid, water, size=S,
                                      lod=1)
                    self._far_loaded[(rx, rz)] = self._far_sub.get((rx, rz), 8)
                else:
                    det[key] = (solid, water)
            if kind == "cave":
                return                          # (11/12) cave jobs come prepared (_take_groups)
            # (27/11) the detailed chunks by 4 x 4 in one draw each (a region comes whole)
            G = self.DET_GROUP
            groups = {}
            for (cx, cz), sw in det.items():
                groups.setdefault((cx // G, cz // G), []).append(((cx, cz), sw))
            if kind == "dq":
                # (04/12) a quarter of the first region: drawn with the quarters already there, unless the whole
                # region came first
                if self._done.get(self._quarter[1]):
                    return
                r = getattr(self, "_t_report", None)
                if r is not None and "t_centre" not in r and self._quarter[1] == r["centre"]:
                    r["t_centre"] = time.time()
                for g, mem in list(groups.items()):
                    parts = self._det_parts.setdefault(g, {})
                    parts.update(dict(mem))
                    groups[g] = list(parts.items())
            else:
                for g in groups:
                    self._det_parts.pop(g, None)
            for (gx, gz), mem in groups.items():
                if gen is not None and gen != self._gen:
                    return
                t_p = time.perf_counter()
                solid, water = _merge([((cx - gx * G) * 16.0, (cz - gz * G) * 16.0, sw) for (cx, cz), sw in mem])
                vp["merge"] = vp.get("merge", 0.0) + time.perf_counter() - t_p
                marks = True if len(mem) == G * G else [((cx * 16, 0, cz * 16), 16, 0) for (cx, cz), _ in mem]
                self.gl.add_chunk(("det", gx, gz), (gx * G * 16.0, 0.0, gz * G * 16.0), solid, water,
                                  size=G * 16, mask=marks)
            if kind == "deco":
                self._done[(rx, rz)] = True
        except Exception:
            import traceback
            traceback.print_exc()

    def _prep(self, kind):
        """(11/12) what the workers prepare: (camera chunk x, z, keep) — the caves' faces only within keep chunks
        of the camera (all for a cave job, -1)."""
        ccx, ccz = self._cam_chunk()
        if kind == "cave":
            return (ccx, ccz, -1)
        # (12/12) 4th: the groups made ready to draw by the worker (not with a shader pack: it reads the full vertices)
        cmp = not (self.gl.pack_path or self.gl.pack_r is not None)
        return (ccx, ccz, self._cave_r() + self.DET_GROUP if self._under else self.DEEP_KEEP, cmp)

    def _take_groups(self, res, kind, rx, rz, gen=None):
        """(11/12, mesh thread) a detailed region prepared by its worker (world3d_mesh.prepare_groups): the texture
        layers mapped, the groups drawn (their opaque faces first) with their caves' caps, kept in memory; the caves'
        faces kept for when the camera goes underground; the ground's heights noted."""
        from world3d_mesh import NO_LAYER, merge_parts
        if gen is not None and gen != self._gen:
            return
        if (kind, rx, rz) not in self._have:
            return                              # left behind while it was made (the camera went on)
        if kind == "cave":
            self._have.discard((kind, rx, rz))  # taken: asked again later if its faces are let go
        try:
            refs = res["refs"]
            # the caves' faces kept as they came (their textures mapped when they are shown: _upload_cave)
            with self._deep_lock:
                for k, (ds, dw) in res["deep"].items():
                    self._deep[k] = (ds, dw, refs)
            if kind == "cave":
                return
            used = res.get("used")
            arrays = [a for grp in res["groups"].values() for a in grp[:3]]
            if used is None:
                used = set()
                for v in arrays:
                    if len(v):
                        used.update(np.unique(v["layer"]).tolist())
                        l2 = v["layer2"]
                        used.update(np.unique(l2[l2 != NO_LAYER]).tolist())
            lut = self._lut(refs, used)
            for v in arrays:
                self._map_layers(v, lut)
            self._tops.update(res["tops"])
            G = self.DET_GROUP
            groups = res["groups"]
            if kind == "dq":
                # a quarter of the first region: drawn with the quarters already there, unless the whole region
                # came first
                if self._done.get(self._quarter[1]):
                    return
                r = getattr(self, "_t_report", None)
                if r is not None and "t_centre" not in r and self._quarter[1] == r["centre"]:
                    r["t_centre"] = time.time()
                merged = {}
                for g, grp in groups.items():
                    parts = self._det_parts.setdefault(g, {})
                    parts[(rx, rz)] = grp
                    ps = list(parts.values())
                    # (12/12) the quarters' faces ordered again together (here)
                    merged[g] = tuple(merge_parts([(0.0, 0.0, p[i]) for p in ps]) for i in range(3)) + \
                        ([k for p in ps for k in p[3]], None)
                groups = merged
            else:
                for g in groups:
                    self._det_parts.pop(g, None)
            for (gx, gz), grp in groups.items():
                if gen is not None and gen != self._gen:
                    return
                solid, water, caps, mem = grp[:4]
                order = grp[4] if len(grp) > 4 else None     # (12/12) ordered (and compact) by the worker
                if order is None and len(solid):
                    solid, order = self.gl._order_faces(solid)
                self._show_group(gx, gz, solid, order, water, caps, mem)
                if kind == "deco" and len(mem) == G * G:
                    self._cache_put((gx, gz), solid, order, water, caps, mem,
                                    [res["tops"][k] for k in mem if k in res["tops"]])
            if kind == "deco":
                self._done[(rx, rz)] = True
        except Exception:
            import traceback
            traceback.print_exc()

    def _lut(self, refs, used):
        """(11/12) a worker's texture indices → this view's layers (only those used: a worker knows every texture it
        ever met; known ones from a cache)."""
        nl = len(refs)
        known = self.__dict__.setdefault("_ref_layer", {})
        lut = np.zeros(nl + 1, np.uint16)
        for i in used:
            if 0 <= i < nl:
                r = refs[i]
                j = known.get(r)
                if j is None:
                    j = known[r] = self._models.layer(r)
                lut[i] = j
        return lut

    @staticmethod
    def _map_layers(v, lut):
        from world3d_mesh import NO_LAYER
        if len(v):
            nl = len(lut) - 1
            v["layer"] = lut[np.minimum(v["layer"], nl)]
            l2 = v["layer2"]
            m = l2 != NO_LAYER
            l2[m] = lut[np.minimum(l2[m], nl)]

    def _upload_cave(self, gx, gz, got, gen=None):
        """(mesh thread) a group's caves: their textures mapped, merged, on the GPU (drawn underground only)."""
        from world3d_mesh import NO_LAYER, merge_parts
        if gen is not None and gen != self._gen:
            return
        G = self.DET_GROUP
        parts_s, parts_w = [], []
        for (cx, cz), (ds, dw, refs) in got.items():
            if not (len(ds) or len(dw)):
                continue
            used = set()
            for v in (ds, dw):
                if len(v):
                    used.update(np.unique(v["layer"]).tolist())
                    l2 = v["layer2"]
                    used.update(np.unique(l2[l2 != NO_LAYER]).tolist())
            lut = self._lut(refs, used)
            self._map_layers(ds, lut)                 # (theirs alone: taken out of self._deep)
            self._map_layers(dw, lut)
            off = ((cx - gx * G) * 16.0, (cz - gz * G) * 16.0)
            parts_s.append(off + (ds,))
            parts_w.append(off + (dw,))
        if (gx, gz) not in self._cave_up:
            return                                  # let go meanwhile
        if parts_s:
            solid, water = merge_parts(parts_s), merge_parts(parts_w)
            self.gl.add_chunk(("cave", gx, gz), (gx * G * 16.0, 0.0, gz * G * 16.0), solid, water,
                              size=G * 16, mask=False, deep=True)

    def _show_group(self, gx, gz, solid, order, water, caps, mem):
        G = self.DET_GROUP
        org = (gx * G * 16.0, 0.0, gz * G * 16.0)
        marks = True if len(mem) == G * G else [((cx * 16, 0, cz * 16), 16, 0) for (cx, cz) in mem]
        self.gl.add_chunk(("det", gx, gz), org, solid, water, size=G * 16, mask=marks, order=order)
        if len(caps):
            self.gl.add_chunk(("cap", gx, gz), org, caps, caps[:0], size=G * 16, mask=False, cap=True)
        else:
            self.gl.remove_chunk(("cap", gx, gz))

    def set_cache_budget(self, nbytes):
        """(12/12) the setting changed while the view is open: the kept places beyond it let go now."""
        with self._deep_lock:
            self._gcache_max = int(nbytes)
            while self._gcache_bytes > self._gcache_max and len(self._gcache) > 1:
                _, v = self._gcache.popitem(last=False)
                self._gcache_bytes -= v[6]

    def _cache_put(self, g, solid, order, water, caps, mem, tops):
        """(11/12) a group kept in memory (the least recently left ones let go beyond the budget)."""
        nb = solid.nbytes + water.nbytes + caps.nbytes + 1024 * len(tops)
        with self._deep_lock:
            old = self._gcache.pop(g, None)
            if old is not None:
                self._gcache_bytes -= old[6]
            self._gcache[g] = (solid, order, water, caps, list(mem), list(zip(mem, tops)), nb)
            self._gcache_bytes += nb
            while self._gcache_bytes > self._gcache_max and len(self._gcache) > 1:
                _, v = self._gcache.popitem(last=False)
                self._gcache_bytes -= v[6]

    def _region_groups(self, rx, rz):
        G, R = self.DET_GROUP, self.region
        n = max(1, R // G)
        return [(rx * n + i, rz * n + j) for i in range(n) for j in range(n)]

    def _cached_region(self, rx, rz):
        with self._deep_lock:
            return all(g in self._gcache for g in self._region_groups(rx, rz))

    def _from_cache(self, rx, rz, gen=None):
        """(mesh thread) a region drawn again from memory (its caves made again if the camera goes underground)."""
        if gen is not None and gen != self._gen:
            return
        if ("deco", rx, rz) not in self._have:
            return
        got = []
        with self._deep_lock:
            for g in self._region_groups(rx, rz):
                e = self._gcache.get(g)
                if e is None:
                    break
                self._gcache.move_to_end(g)
                got.append((g, e))
        if len(got) < len(self._region_groups(rx, rz)):
            self._have.discard(("deco", rx, rz))     # let go meanwhile: generated again
            return
        for (gx, gz), (solid, order, water, caps, mem, tops, _nb) in got:
            self._tops.update(dict(tops))
            self._show_group(gx, gz, solid, order, water, caps, mem)
        self._done[(rx, rz)] = True

    DET_GROUP = 4               # detailed chunks merged by 4 x 4

    # ── (11/12) the caves: their dark faces with the camera underground only ─────────────────────────────────
    DEEP_KEEP = 4               # chunks around the camera whose dark faces are kept when it is above the ground
    CAVE_R = 8                  # chunks around the camera whose caves are shown underground (≤ the render distance)
    # (18/12, Ed) out of a cave mouth / from under an overhang the caves stayed hidden at once: they stay
    # shown CAVE_LINGER_S seconds, and as long as the camera stays within CAVE_LINGER_NEAR blocks (across)
    # of where it was underground and less than CAVE_LINGER_UP blocks above the ground
    CAVE_LINGER_S = 8.0
    CAVE_LINGER_NEAR = 32.0
    CAVE_LINGER_UP = 24.0

    def _cave_r(self):
        return max(1, min(self.CAVE_R, self.radius))

    def _cam_chunk(self):
        return int(math.floor(self.gl.cam[0])) >> 4, int(math.floor(self.gl.cam[2])) >> 4

    def _surface_near(self, x, z, r=6):
        """The highest ground within r blocks of (x, z), from the lit faces (None: not known)."""
        best = None
        for cx in range((x - r) >> 4, ((x + r) >> 4) + 1):
            for cz in range((z - r) >> 4, ((z + r) >> 4) + 1):
                t = self._tops.get((cx, cz))
                if t is None:
                    continue
                x0, x1 = max(0, x - r - cx * 16), min(15, x + r - cx * 16)
                z0, z1 = max(0, z - r - cz * 16), min(15, z + r - cz * 16)
                if x0 > x1 or z0 > z1:
                    continue
                m = float(t[z0:z1 + 1, x0:x1 + 1].max())
                if m > -9999.0 and (best is None or m > best):
                    best = m
        return best

    def _cave_tick(self):
        """(main thread, with _poll) underground or not (the camera's eye under the ground of its column, 1 block
        around, 1 block of margin each way); underground: the caves around shown, nearest first — their dark faces from memory, or
        made again by "cave" jobs put first in the queue; above the ground: those jobs paused (the generation
        goes elsewhere), what is far let go."""
        if self._models is None or not hasattr(self, "_have"):
            return
        cam = self.gl.cam
        x, y, z = int(math.floor(cam[0])), float(cam[1]), int(math.floor(cam[2]))
        sfc = self._surface_near(x, z, r=1)      # (11/12) its own column (was 6 blocks: near a cliff = "underground")
        if sfc is None:
            raw = False
        elif self._under_raw:
            raw = y < sfc + 1.0
        else:
            raw = y < sfc - 1.0
        self._under_raw = raw
        now = time.monotonic()
        linger = False
        if raw:
            self._cave_left = (now, cam[0], cam[2])
        elif self._cave_left is not None:      # (18/12) just left: the caves stay a while
            t0, lx, lz = self._cave_left
            near = math.hypot(cam[0] - lx, cam[2] - lz) <= self.CAVE_LINGER_NEAR
            low = sfc is None or y < sfc + self.CAVE_LINGER_UP
            linger = (now - t0) <= self.CAVE_LINGER_S or (near and low)
            if not linger:
                self._cave_left = None
        self._cave_linger = linger
        under = raw or linger
        self._under = self.gl.underground = under
        ccx, ccz = x >> 4, z >> 4
        G, R = self.DET_GROUP, self.region
        cr = self._cave_r()

        def gdist(gx, gz):                          # chunks from the camera's to the group's nearest chunk
            dx = max(gx * G - ccx, 0, ccx - (gx * G + G - 1))
            dz = max(gz * G - ccz, 0, ccz - (gz * G + G - 1))
            return max(dx, dz)
        # let go: groups far away or no longer there, kept faces far away
        for g in list(self._cave_up):
            if gdist(*g) > cr + 3 or ("det",) + g not in self.gl.chunks:
                self.gl.remove_chunk(("cave",) + g)
                self._cave_up.discard(g)
        keep = cr + G + 2 if under else self.DEEP_KEEP + 2       # (a group shown is up to G - 1 chunks further)
        with self._deep_lock:
            for k in [k for k in self._deep if max(abs(k[0] - ccx), abs(k[1] - ccz)) > keep]:
                del self._deep[k]
        if len(self._tops) > 4 * (2 * self.radius + 24) ** 2:
            lim = self.radius + 12
            for k in [k for k in self._tops if max(abs(k[0] - ccx), abs(k[1] - ccz)) > lim]:
                del self._tops[k]
        if not under:
            # paused: the cave jobs not started go back (made again if the camera goes down again)
            if any(j[0] == "cave" for j in self._jobs):
                self._jobs = [j for j in self._jobs if j[0] != "cave"]
            for fut, job in list(self._futures.items()):
                if job[0] == "cave" and not fut.running() and fut.cancel():
                    self._futures.pop(fut, None)
                    self._sub_t.pop(fut, None)
                    self._have.discard(job)
            return
        # underground: the groups around, nearest first
        self.gl.cave_shown = set(self._cave_up)
        want = []
        for gx in range((ccx - cr) // G, (ccx + cr) // G + 1):
            for gz in range((ccz - cr) // G, (ccz + cr) // G + 1):
                g = (gx, gz)
                if g in self._cave_up or ("det",) + g not in self.gl.chunks or gdist(gx, gz) > cr:
                    continue
                want.append((gdist(gx, gz), g))
        want.sort()
        sent, need = 0, []
        for _, (gx, gz) in want:
            reg = (gx * G // R, gz * G // R)
            if not self._done.get(reg):
                continue                            # its detail still on its way (its dark faces come with it)
            mem = [(gx * G + i, gz * G + j) for i in range(G) for j in range(G)]
            with self._deep_lock:
                got = {k: self._deep[k] for k in mem if k in self._deep}
            if len(got) < len(mem):
                if reg not in need:
                    need.append(reg)
                continue
            if sent >= 2:
                continue
            sent += 1
            with self._deep_lock:
                for k in mem:
                    self._deep.pop(k, None)
            self._cave_up.add((gx, gz))
            self.gl.cave_shown = set(self._cave_up)
            self._mesh_submit(self._upload_cave, gx, gz, got, self._gen)
        # the regions to make again: first in the queue, nearest first
        queued = {(j[1], j[2]) for j in self._jobs if j[0] == "cave"}
        new = [("cave",) + r for r in need if ("cave",) + r not in self._have and r not in queued]
        if new:
            self._jobs[:0] = new
    GROUP = {"lod": 4}          # horizon tiles by 4 x 4 once all have come (distant regions alone: they get finer
                                # as the camera comes closer)

    def _group_add(self, kind, x, z, size, lod, solid, water, gen):
        """(27/11) a horizon tile / distant region drawn alone at first; when every member of its group has come,
        the group is merged into one draw that replaces them (fewer draws: the frame rate no longer falls with
        the distance)."""
        key = (kind, x, z)
        self.gl.add_chunk(key, (x * float(size), 0.0, z * float(size)), solid, water, size=size, lod=lod)
        G = self.GROUP[kind]
        gk = (kind, x // G, z // G)
        exp = self._group_exp.get(gk)
        if not exp or key not in exp:
            return
        got = self._group_got.setdefault(gk, {})
        got[key] = (solid, water)
        if len(got) < len(exp):
            return
        del self._group_got[gk]
        if gen is not None and gen != self._gen:
            return
        ox, oz = gk[1] * G * size, gk[2] * G * size
        s2, w2 = _merge([(k[1] * size - ox, k[2] * size - oz, sw) for k, sw in got.items()])
        self.gl.add_chunk(("g",) + gk, (float(ox), 0.0, float(oz)), s2, w2, size=G * size, lod=lod, mask=False,
                          replaces=list(got))
        self._merged[gk] = list(got)
        for k in got:
            self._member_of[k] = gk

    def _mesh_lod(self, res, tx, tz, gen=None):
        from world3d_mesh import lod_mesh
        if gen is not None and gen != self._gen:
            return
        try:
            m = lod_mesh(res, self._models, lambda n: self._tints.colors(n))
            self.gl.add_chunk(("lod", tx, tz), (tx * 128.0, 0.0, tz * 128.0), m["solid"], m["water"], size=128, lod=2)
        except Exception:
            import traceback
            traceback.print_exc()

    def _dec_counts(self):
        return sum(1 for v in self._done.values() if v), len(self._done)

    def _update_status(self, n_dec, tot):
        if self._msg:
            return                                    # loading / an error: the message stays
        busy = bool(self._futures or self._jobs)
        left = sum(1 for j in self._jobs if j[0] != "ter") + sum(1 for k in self._futures.values() if k[0] != "ter")
        if not busy:
            self._gen_done = 0
        done = self._gen_done
        extra = (self.gl.pack_r.pack.name if self.gl.pack_r is not None else self.gl.error or "")
        if self.gl.pack_r is not None and getattr(self, "_pack_setting", "") not in ("", "photon"):
            extra += " · experimental"                # (06/12) an imported pack
        self.status.set_state(self._fps_v, self.gl.speed, busy, done / max(1, done + left),
                              done, left if self._warm else 0, extra)

    def _message(self, text):
        """(27/11) a message in the status card instead of the figures ("" → the figures)."""
        self._msg = text
        self.status.setText(text)

    # ── (27/11) overlays: position card, hints, copy panel ──────────────────
    def _overlays(self, s):
        on = bool(s["hud"])
        self.status.setVisible(on)
        self.info.setVisible(on and bool(s["info"]))
        self.info.show_noises(bool(s["noises"]) and self.mc >= 22)
        self._place_overlays()

    def _place_overlays(self):
        if self.hud_host.size() != self.gl_box.size():
            self.hud_host.resize(self.gl_box.size())
        w = self.gl_box.width()
        self.info.adjustSize()
        self.info.move(max(14, w - self.info.width() - 14), 14)
        self.hint.place()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._place_overlays)

    def _biome_name(self, b):
        try:
            from colormaps import BIOME_NAME_TO_ID
            inv = self.__dict__.setdefault("_bnames", {v: k for k, v in BIOME_NAME_TO_ID.items()})
            n = inv.get(int(b))
        except Exception:
            n = None
        return n.replace("_", " ").title() if n else None

    def _info_tick(self):
        if not self.info.isVisible() or self._closing:
            return
        cam = self.gl.cam
        key = (round(float(cam[0]), 3), round(float(cam[1]), 3), round(float(cam[2]), 3),
               round(self.gl.yaw, 1), round(self.gl.pitch, 1))
        if key == self._info_key:
            return
        self._info_key = key
        from qtui.view3d_hud import feet
        x, y, z = (math.floor(v) for v in feet(cam))
        clim = None
        if self.mc >= 22:
            try:
                if self._clim is None:
                    import cubiomes_wrap as cw
                    self._clim = cw.CubiomesLib()
                    self._clim.setup_and_seed(self.mc, self.seed, self.large)
                clim = self._clim.climate_at(x, z, y)
            except Exception:
                clim = None
        self.info.set_position(cam, self.gl.yaw, self.gl.pitch, self._biome_name(clim[0]) if clim else None)
        if self.info.nbox.isVisible():
            self.info.set_noises(clim[1] if clim else None)
        w0 = self.info.width()
        self.info.adjustSize()
        if self.info.width() != w0:
            self._place_overlays()

    @staticmethod
    def _move_keys():
        """The movement keys as set (W A S D, Z Q S D…)."""
        try:
            from PySide6.QtGui import QKeySequence
            from qtui import view3d_options as vo
            s = vo.load()
            return "".join(QKeySequence(int(s["key_" + a])).toString()[:1] for a in ("forward", "left", "back", "right"))
        except Exception:
            return "WASD"

    def _copy_open(self):
        if self.copy_panel.isVisible():
            self.copy_panel.enter()
            return
        from qtui.view3d_hud import copy_items
        self.hint.hide_hint()
        self.copy_panel.open(copy_items(self.seed, self.version or "26.2", self.gl.cam, self.gl.yaw, self.gl.pitch))
        self.gl.release_mouse()

    def _goto(self, r):
        """(27/11) the camera to a place of the game (feet → eyes, the game's yaw / pitch → the view's); the world
        follows (Generate as you move) or is generated again around it."""
        from qtui.view3d_hud import EYE
        x, y, z, yaw, pitch = r
        cam = self.gl.cam
        self.gl.cam = np.array([x, (y + EYE) if y is not None else float(cam[1]), z], np.float64)
        if yaw is not None:
            self.gl.yaw = float(yaw) + 90.0
            self.gl.pitch = max(-89.9, min(89.9, -float(pitch)))
        self.gl.vel[:] = 0.0
        self._info_key = None
        self.toast.show_text(f"Went to  {x:.1f} {self.gl.cam[1] - EYE:.1f} {z:.1f}")
        if self.stream:
            self._stream_t = 0.0
            self._stream_tick()
        else:
            self._regenerate()

    def _copy_closed(self):
        if self._closing or not self.isVisible():
            return
        self.activateWindow()                     # (12/12) the panel is a window of its own
        self.gl.setFocus()
        if self.gl.mouse_mode == "capture" and not (self._opts_dlg is not None and self._opts_dlg.isVisible()):
            self.gl.capture_mouse()

    def _fps(self, v):
        self._fps_v = v
        self._update_status(*self._dec_counts())
        self._show_details()

    def _show_details(self):
        """(11/12) F3 (second press): a few figures — the frame's size, the CPU's and the graphics card's times, how
        steady the frames are. (12/12) F3 + F4: everything in one screenshot, to find what is slow."""
        g = self.gl
        if not g.details or self._msg:
            self.status.set_details("")
            return
        st = g.frame_stats
        # (12/12) the counters read about once a second (a toggle in between shows the last figures)
        t_now = time.perf_counter()
        last = getattr(self, "_dbg_last", None)
        if last is None or t_now - self._dbg_t >= 0.5:
            el = t_now - getattr(self, "_dbg_t", t_now - 1.0)          # s since the counters were read
            self._dbg_t = t_now
            self._dbg_last = last = g.take_cpu() + (max(0.05, el),)
        cpu, dbg, nfr, el = last
        w, h, W, H = st.get("size", (0, 0, 0, 0))
        fsr = ", FSR 1" if g.fsr and g.pack_r is None else ""
        size = f"{W}×{H}" + (f"  (3D at {w}×{h}{fsr})" if (w, h) != (W, H) else "")
        gpu = st.get("gpu")
        gtot = f"{sum(gpu.values()):.1f} ms" if gpu else ("not measured" if getattr(g, "_tmons", ()) is None else "…")
        # (11/12) how steady the frames are: the time between frames (last second)
        ts = list(g._frame_ts)
        now = time.perf_counter()
        ts = [t for t in ts if now - t <= 1.0]
        iv = [(b - a) * 1000.0 for a, b in zip(ts, ts[1:])]
        if iv:
            srt = sorted(iv)
            med = srt[len(iv) // 2]
            avg = sum(iv) / len(iv)
            hitch = sum(1 for x in iv if x > 2.0 * med)          # (11/12) frames twice as long as usual
            low = srt[min(len(srt) - 1, int(len(srt) * 0.99))]   # (12/12) the slowest 1 %
            pace = (f"frames  {avg:.1f} ms on average · slowest {max(iv):.1f} ms · "
                    f"{hitch} hitch{'es' if hitch != 1 else ''}")
        else:
            avg = low = 0.0
            pace = "frames  …"
        caves = ("caves hidden (above ground)" if not st.get("under") else
                 "caves shown (just left)" if self._cave_linger else "caves shown (underground)")
        if not self._f3_full:
            lines = [f"{size}  ·  CPU {st.get('cpu', 0.0):.1f} ms  ·  GPU {gtot}" + ("  ·  VSync" if g.vsync else ""),
                     pace,
                     f"chunks  {len(g.chunks)} on the GPU · {self.radius} of detail  ·  {caves}",
                     "F3 + F4: all the details"]
            self.status.set_details("\n".join(lines))
            return
        self.status.set_details("\n".join(self._full_details(st, cpu, dbg, nfr, size, gpu, el, avg, low, pace, caves)))

    def _full_details(self, st, cpu, dbg, nfr, size, gpu, nsec, avg, low, pace, caves):
        """(12/12) F3 + F4: what to send when the 3D view is slow or wrong — one screenshot."""
        import sys
        import gc
        from qtui import view3d_options as vo
        g = self.gl
        s = vo.load()

        def m(n):
            return f"{n / 1e6:.2f} M" if n >= 1e5 else f"{n / 1e3:.0f} k"
        try:
            import ssa_paths
            app = ssa_paths.APP_VERSION
        except Exception:
            app = "?"
        try:
            import PySide6
            qt = PySide6.__version__
        except Exception:
            qt = "?"
        gi = getattr(g, "gl_info", {}) or {}
        lines = [f"SSA {app} · Java {self.version or '?'} · seed {self.seed} · Python {sys.version.split()[0]} · "
                 f"PySide {qt} · numpy {np.__version__}",
                 f"GPU  {getattr(g, 'renderer', '') or '?'} · {gi.get('vendor', '?')} · GL {gi.get('version', '?')} · "
                 f"GLSL {gi.get('glsl', '?')}"]
        if g.pack_r is not None:
            path = f"shader pack {g.pack_r.pack.name}"
        else:
            path = ("Fast" if g.fast else "Fancy") + f" · shadows {g.shadow_q}" + "".join(
                f" · {n}" for n, on in (("SSAO", g.ssao), ("SSR", g.ssr), ("bloom", g.bloom), ("FXAA", g.fxaa),
                                        ("clouds", g.clouds > 0)) if on)
        lines.append(f"preset {s.get('preset', '?')} · {path} · textures ×{g.aniso} · "
                     f"{'one draw call (MDI)' if (g._parena if g.pack_r is not None else g._arena) is not None else 'a draw per chunk'}"
                     + (" · faces by direction" if g.face_cull else ""))
        lim = "Unlimited" if g.max_fps <= 0 else f"{g.max_fps} fps"
        lines.append(f"{size} · scale {g.render_scale * 100:.0f} % · ×{g.devicePixelRatioF():g} · screen "
                     f"{g.refresh_rate():.0f} Hz · limit {lim}" + (" · VSync" if g.vsync else " · no VSync"))
        lines.append(pace + (f" · slowest 1 % {low:.1f} ms · {1000.0 / avg:.0f} fps" if avg else ""))
        order = ("camera", "uploads", "prep", "sky", "shadows", "terrain", "water", "clouds", "post", "hud")
        ks = [k for k in order if k in cpu] + [k for k in cpu if k not in order]
        tot = sum(cpu.values())
        lines.append("CPU ms  " + " · ".join(f"{k} {cpu[k]:.2f}" for k in ks) + f"  = {tot:.2f}"
                     + (f"  ·  outside the frame {max(0.0, avg - tot):.2f} (events, other threads, swap)" if avg else ""))
        om = getattr(g, "out_ms", None) or {}
        if om and avg:                          # (q509) where « outside the frame » goes
            sw_, ev_ = om.get("swap", 0.0), om.get("events", 0.0)
            lines.append(f"outside the frame  swap {sw_:.2f} (end of the frame → shown: driver, Windows) · "
                         f"events {ev_:.2f} (shown → next frame: Qt, the other windows, timers)")
        if gpu:
            lines.append("GPU ms  " + " · ".join(f"{k} {v:.2f}" for k, v in gpu.items())
                         + f"  = {sum(gpu.values()):.2f}")
        else:
            lines.append("GPU ms  (not measured on this card)" if getattr(g, "_tmons", ()) is None else "GPU ms  …")
        fs = st.get("faces", (0, 0, 0))
        lines.append(f"faces  terrain {m(fs[1])} · water {m(fs[2])} · shadows {m(fs[0])} (drawn this frame)")
        sh = " · ".join(f"{n} {dbg.get(f'shadow{i}', 0) / nsec:.0f}/s"
                        for i, n in enumerate(("near", "middle", "far")[:len(g.CASCADES.get(g.shadow_q, ()))]))
        if g.pack_r is not None:                    # (12/12) a pack: its own shadow map, drawn at every frame
            lines.append("shadow maps  the pack's own, drawn at every frame")
        else:
            lines.append(f"shadow maps redrawn  {sh or 'none (shadows off)'}")
        lines.append(f"chunks  {len(g.chunks)} on the GPU · {st.get('visible', 0)} in view · {self.radius} of detail · "
                     f"distant terrain {s.get('far_lod', 0)} · horizon {s.get('lod', 0)}  ·  {caves}")
        A = g._arena
        mem = f" · terrain buffer {A.used * 24 / 2**20:.0f} / {A.cap * 24 / 2**20:.0f} MB" if A is not None else ""
        lines.append(f"uploads  {dbg.get('uploads', 0) / nsec:.0f} chunks/s · {dbg.get('upload_kb', 0) / 1024 / nsec:.1f}"
                     f" MB/s · {len(g._pending)} waiting{mem}")
        busy = len(self._futures)
        lines.append(f"generation  {len(self._jobs)} queued · {busy} running · {_workers()} workers")
        c = g.cam
        lines.append(f"camera  {c[0]:.1f} {c[1]:.1f} {c[2]:.1f} · yaw {g.yaw:.1f} pitch {g.pitch:.1f} · "
                     f"{g.speed:.0f} blocks/s" + (" · underground" if g.underground else ""))
        lines.append(f"memory  {self._rss_mb():.0f} MB used by SSA · gc {gc.get_count()}  ·  "
                     f"{nfr} frames measured")
        try:                                   # (q506) what else runs in SSA meanwhile
            if getattr(self, "_tprobe", None) is None:
                from qtui.thread_probe import ThreadProbe
                self._tprobe = ThreadProbe()
            lines += self._tprobe.sample()
        except Exception as e:
            lines.append(f"threads  ({type(e).__name__}: {e})")
        lines.append("F3 + F4: fewer details")
        return lines

    @staticmethod
    def _rss_mb():
        """(12/12) the memory this process uses (MB), without psutil."""
        try:
            if os.name == "nt":
                import ctypes as ct
                from ctypes import wintypes as wt

                class PMC(ct.Structure):
                    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ct.c_size_t),
                                ("WorkingSetSize", ct.c_size_t), ("QuotaPeakPagedPoolUsage", ct.c_size_t),
                                ("QuotaPagedPoolUsage", ct.c_size_t), ("QuotaPeakNonPagedPoolUsage", ct.c_size_t),
                                ("QuotaNonPagedPoolUsage", ct.c_size_t), ("PagefileUsage", ct.c_size_t),
                                ("PeakPagefileUsage", ct.c_size_t)]
                pmc = PMC()
                pmc.cb = ct.sizeof(PMC)
                k32 = ct.windll.kernel32
                k32.GetCurrentProcess.restype = wt.HANDLE
                ps = ct.windll.psapi
                ps.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ct.POINTER(PMC), wt.DWORD]
                if ps.GetProcessMemoryInfo(k32.GetCurrentProcess(), ct.byref(pmc), pmc.cb):
                    return pmc.WorkingSetSize / 2**20
                return 0.0
            with open("/proc/self/statm") as fh:
                return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20
        except Exception:
            return 0.0

    def _speed(self, v):
        self._speed_save.start(600)
        if self._opts_dlg is not None:
            self._opts_dlg.speed_from_view(v)
        self._update_status(*self._dec_counts())

    def _save_speed(self):
        from qtui import view3d_options as vo
        s = vo.load()
        s["fly_speed"] = float(self.gl.speed)
        vo.save(s)

    def _vsync_window(self, on):
        """(27/11) VSync is the window's: its format (swap interval) is taken when the native window is made."""
        try:
            from PySide6.QtGui import QSurfaceFormat
            old = QSurfaceFormat.defaultFormat()
            f = QSurfaceFormat(old)
            f.setSwapInterval(1 if on else 0)
            QSurfaceFormat.setDefaultFormat(f)
            self.winId()
            QSurfaceFormat.setDefaultFormat(old)
        except Exception:
            pass

    # ── graphics options ────────────────────────────────────────────────────
    def distances(self):
        return (self.radius, self.far_lod, self.lod, self.far_quality)

    def _options(self):
        from qtui.view3d_options import GraphicsDialog
        if self._opts_dlg is None:
            self._opts_dlg = GraphicsDialog(self)
            self._opts_dlg.regenerate.connect(self._regenerate)
            self._opts_dlg.finished.connect(lambda _r: QTimer.singleShot(0, self._resume))
        if self._opts_dlg.isVisible():
            self._opts_dlg.close()                # Esc again: back to the view
            return
        self.gl.release_mouse()
        self._opts_dlg.show()
        self._opts_dlg.raise_()
        self._opts_dlg.activateWindow()

    def _resume(self):
        """(27/11) Settings closed: back to looking around, like the game's pause menu."""
        if self._closing or not self.isVisible():
            return
        self.activateWindow()
        self.gl.setFocus()
        if self.gl.mouse_mode == "capture":
            self.gl.capture_mouse()

    # ── full screen ─────────────────────────────────────────────────────────
    def _is_full(self):
        return bool(getattr(self, "_full", False)) or self.isFullScreen()

    def set_fullscreen(self, on):
        """(27/11) F11 / Settings. Leaving gives back the size the window had (or maximized): Windows keeps a
        window that was made full screen before its first normal show at the screen's size with a title bar —
        F11 seemed to do nothing."""
        on = bool(on)
        if on:
            if not self._is_full():
                self._pre_full = (self.isMaximized(), self.geometry())
            self._full = True
            self.showFullScreen()
        else:
            self._full = False
            was_max, geo = getattr(self, "_pre_full", (False, None))
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowFullScreen)
            if was_max:
                self.showMaximized()
            else:
                self.showNormal()
                scr = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
                if geo is None or geo.width() >= scr.width() - 8 or geo.height() >= scr.height() - 8:
                    from PySide6.QtCore import QRect
                    w, h = min(1280, int(scr.width() * 0.8)), min(760, int(scr.height() * 0.8))
                    geo = QRect(scr.x() + (scr.width() - w) // 2, scr.y() + (scr.height() - h) // 2, w, h)
                QTimer.singleShot(0, lambda g=geo: (not self._is_full()) and self.setGeometry(g))
        self._on_capture(self.gl._captured)
        if self._opts_dlg is not None:
            self._opts_dlg.full_changed(on)
        # (04/12) F11 / Esc: this view only — the 3D view opens in full screen unless the Settings switch says no

    def _on_capture(self, on):
        self._update_status(*self._dec_counts())
        if self.copy_panel.isVisible() or self._closing:
            return
        if self.gl.mouse_mode == "capture" and not on:
            self.hint.show_hint([("Click", "look around"), ("Esc", "settings"), ("Enter", "copy /tp")], 0)
        elif self._hints_left > 0:                 # the controls, the first times only
            self._hints_left -= 1
            self.hint.show_hint([(self._move_keys(), "fly"), ("Wheel", "speed"), ("Enter", "copy /tp"), ("Esc", "settings"),
                                 ("F3", "overlays")], 4000)
        else:
            self.hint.hide_hint()

    def _toggle_full(self):
        """(12/12) F3 + F4 (F3 held, then F4; or F4 alone): all the details ↔ a few (the overlays shown).
        The F3 pressed just before (to hold it) does not count: what it changed is undone first."""
        from qtui import view3d_options as vo
        s = vo.load()
        prev = self._f3_prev
        self._f3_prev = None
        if prev is not None and time.monotonic() - prev[0] < 3.0:
            _t, hud, det = prev
            self.gl.details = det
            if s["hud"] != hud:
                s["hud"] = hud
                vo.save(s)
        if self.gl.details and self._f3_full:
            self._f3_full = False
        else:
            self._f3_full = True
            self.gl.details = True
            if not s["hud"]:
                s["hud"] = True
                vo.save(s)
        self._overlays(s)
        self._show_details()
        if self._opts_dlg is not None:
            self._opts_dlg.s["hud"] = s["hud"]
            self._opts_dlg._fill()

    def _toggle_hud(self):
        """F3: the overlays → (11/12) the overlays and the frame's details → nothing → the overlays."""
        from qtui import view3d_options as vo
        s = vo.load()
        self._f3_prev = (time.monotonic(), bool(s["hud"]), bool(self.gl.details))   # (12/12) for F3 + F4
        if s["hud"] and not self.gl.details:
            self.gl.details = True
        else:
            self.gl.details = False
            s["hud"] = not s["hud"]
            vo.save(s)
        self._overlays(s)
        self._show_details()
        if self._opts_dlg is not None:
            self._opts_dlg.s["hud"] = s["hud"]
            self._opts_dlg._fill()

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_want_full", False):
            self._want_full = False
            QTimer.singleShot(0, lambda: self.set_fullscreen(True))

    def settings_changed(self, s):
        self._overlays(s)
        self.stream = bool(s["stream"])

    def _regenerate(self):
        """(26/11) the world again with the saved distances, around the camera (the terrain made is kept)."""
        from qtui import view3d_options as vo
        if self._models is None:
            return
        s = vo.load()
        self._gen += 1
        for f in self._futures:
            f.cancel()
        self._futures = {}
        self._jobs = []
        self._done = {}
        self.radius, self.lod = int(s["radius"]), int(s["lod"])
        self.far_lod = min(int(s["far_lod"]), self.lod) if self.lod > 0 else int(s["far_lod"])
        self.far_quality = int(s["far_quality"])
        self.lod_levels = vo.far_levels(s)
        self.x0, self.z0 = int(math.floor(self.gl.cam[0])), int(math.floor(self.gl.cam[2]))
        self.gl.far = float(max(self.lod, self.far_lod, self.radius * 16))
        self.gl.reset()
        self._jobs_for_view()
        if not self.poll.isActive():
            self.poll.start(50)

    def _screenshot(self):
        img = self.gl.grabFramebuffer()
        p, _ = QFileDialog.getSaveFileName(self, "Screenshot", f"ssa_3d_{self.seed}.png", "PNG (*.png)")
        if p:
            img.save(p)

    def _shot_cover(self):
        """(18/12) Shift+F2: this view (without the overlays) as the seed's cover in the Seed Library —
        a screenshot on its board, chosen as the cover; a seed not kept yet is kept first (asked)."""
        from PySide6.QtWidgets import QApplication, QMessageBox
        from .seed_library import find_world, shot_as_cover
        img = self.gl.grabFramebuffer()
        if img is None or img.isNull():
            return
        win = next((w for w in QApplication.topLevelWidgets() if hasattr(w, "seed_star")), None)
        if find_world(self.seed, self.mc, self.large) is None:
            self.gl.release_mouse()                                  # (the question needs the mouse)
            r = QMessageBox.question(self, "Seed Library",
                                     f"The seed {self.seed} is not in the Seed Library yet.\n\n"
                                     "Keep it there, with this view as its cover?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.Yes)
            if r != QMessageBox.StandardButton.Yes:
                return
        x, y, z = (int(round(v)) for v in self.gl.cam[:3])
        s = shot_as_cover(win, self.seed, self.mc, self.large, img, caption=f"3D view  ·  {x} {y} {z}")
        if s is not None:
            self.toast.show_text("Kept as the seed's cover in the Seed Library")
            if win is not None and hasattr(win, "top"):
                try:
                    win.top.sync_star()
                except Exception:                                   # noqa: BLE001
                    pass

    def closeEvent(self, e):
        self._closing = True
        try:
            import sys
            sys.setswitchinterval(getattr(self, "_switch0", 0.005))
            import gc
            gc.unfreeze()
        except Exception:
            pass
        if self._opts_dlg is not None:               # (04/12) its Settings window goes with it
            self._opts_dlg.close()
        self._info_timer.stop()
        self.poll.stop()
        self.gl.timer.stop()                         # (12/12) no more frames asked for (a window: not deleted with it)
        self.hud_host.hide()
        self.copy_panel.hide()
        if self._pool is not None:
            # (04/12) this view's jobs not started are dropped; the processes are kept a moment (_keep_pool)
            for f in list(self._futures):
                f.cancel()
            key = getattr(self, "_pool_key", None)
            if key is not None and not getattr(self._pool, "_broken", False):
                _keep_pool(self._pool, key)
            else:
                self._pool.shutdown(wait=False, cancel_futures=True)
        if self._mesh_pool is not None:
            self._mesh_pool.shutdown(wait=False, cancel_futures=True)
        self.closed.emit()
        super().closeEvent(e)
