"""qtui/view3d_gl.py — (21/11) the 3D view's OpenGL renderer (12/12: a QOpenGLWindow, GL 3.3 core — drawn straight
into its own window, the screen paces the frames, no copy into the widgets' window; the overlays are drawn in it too):
shadow map → terrain (HDR) → sky → water (refraction / reflection) → tone mapping.

Chunks arrive as vertex arrays (world3d_mesh.VERT, 4 vertices per quad) with add_chunk(); the camera flies like
Minecraft's creative flight (27/11: keys from View3DGL.binds, click = mouse look until Esc, wheel = speed)."""
import collections
import math
import time

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal, QSize, QPoint
from PySide6.QtGui import QSurfaceFormat, QMatrix4x4, QVector3D, QVector2D, QVector4D, QCursor
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
                              QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture, QOpenGLVertexArrayObject,
                              QOpenGLVersionFunctionsFactory, QOpenGLVersionProfile, QOpenGLTimeMonitor,
                              QOpenGLWindow)

from qtui import view3d_shaders as SH


def _gaks():
    """(04/12) user32.GetAsyncKeyState on Windows (a key's physical state), else None."""
    import os
    if os.name != "nt":
        return None
    try:
        import ctypes
        f = ctypes.windll.user32.GetAsyncKeyState
        f.argtypes = [ctypes.c_int]
        f.restype = ctypes.c_short
        return f
    except Exception:
        return None


_GAKS = _gaks()

GL_TRIANGLES, GL_UNSIGNED_INT, GL_FLOAT, GL_UNSIGNED_SHORT = 0x0004, 0x1405, 0x1406, 0x1403
GL_UNSIGNED_BYTE, GL_BYTE = 0x1401, 0x1400
GL_DEPTH_TEST, GL_CULL_FACE, GL_BLEND = 0x0B71, 0x0B44, 0x0BE2
GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT = 0x4000, 0x0100
GL_FRAMEBUFFER, GL_READ_FRAMEBUFFER, GL_DRAW_FRAMEBUFFER = 0x8D40, 0x8CA8, 0x8CA9
GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, GL_TEXTURE_2D_ARRAY = 0x8D00, 0x0DE1, 0x8C1A
GL_LEQUAL, GL_LESS, GL_NEAREST, GL_RGBA, GL_RGBA16F = 0x0203, 0x0201, 0x2600, 0x1908, 0x881A
GL_TEXTURE0, GL_POLYGON_OFFSET_FILL, GL_BACK, GL_FRONT = 0x84C0, 0x8037, 0x0405, 0x0404
STRIDE = 24                   # (12/12) compact vertices (CVERT); the meshes come as world3d_mesh.VERT (36 bytes)
GL_SHORT, GL_HALF_FLOAT = 0x1402, 0x140B
# (12/12) compact vertices (24 bytes) — made by the workers too (world3d_mesh: the same code)
from world3d_mesh import CVERT, compact, order_faces  # noqa: E402,F401


def _vp(off):
    from shiboken6 import VoidPtr
    return VoidPtr(off)


def _qm(m):
    """numpy 4x4 (row-major maths) → QMatrix4x4."""
    return QMatrix4x4(*[float(v) for v in np.asarray(m, np.float64).reshape(16)])


def perspective(fovy, aspect, near, far):
    f = 1.0 / math.tan(math.radians(fovy) / 2.0)
    m = np.zeros((4, 4))
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (far + near) / (near - far)
    m[2, 3] = 2 * far * near / (near - far)
    m[3, 2] = -1.0
    return m


def ortho(l, r, b, t, n, f):
    m = np.eye(4)
    m[0, 0] = 2 / (r - l)
    m[1, 1] = 2 / (t - b)
    m[2, 2] = -2 / (f - n)
    m[0, 3] = -(r + l) / (r - l)
    m[1, 3] = -(t + b) / (t - b)
    m[2, 3] = -(f + n) / (f - n)
    return m


def look_dir(d, up=(0.0, 1.0, 0.0)):
    """View rotation looking along d from the origin."""
    f = np.asarray(d, np.float64)
    f = f / np.linalg.norm(f)
    s = np.cross(f, up)
    if np.linalg.norm(s) < 1e-6:
        s = np.cross(f, (0.0, 0.0, 1.0))
    s /= np.linalg.norm(s)
    u = np.cross(s, f)
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    return m


def translate(t):
    m = np.eye(4)
    m[:3, 3] = t
    return m


class _Chunk:
    __slots__ = ("key", "vao", "vbo", "n", "wvao", "wvbo", "wn", "origin", "size", "lod", "marks",
                 "pvao", "pvbo", "pn", "pwvao", "pwvbo", "pwn",
                 "deep", "hid", "hid_v",
                 "nop",                       # (11/12) the first nop faces are opaque (drawn without discard)
                 "ord", "bmin", "bmax",       # (12/12) faces by facing: offsets, each facing's planes (local)
                 "cap",                       # (11/12) the black faces closing the caves (above ground only)
                 "pbase",                     # (12/12) a pack chunk: its faces before the grass sides' overlays
                 "uid",                       # (12/12) this mesh's number (the shadow maps know what they drew)
                 "pvb", "pwb",                # (12/12) a pack chunk's slices of the pack's shared buffer
                 "vbase", "wbase")            # (12/12) where its vertices are in the shared buffer (_Arena)      # (11/12) deep: the caves' dark faces (drawn underground only);
                                              # hid: entirely under more detailed terrain (at mask version hid_v)


class _Arena:
    """(12/12) every chunk's vertices in one GPU buffer, each chunk a slice of it: the terrain of a pass is drawn in
    one call (glMultiDrawElementsIndirect, View3DGL._draw_mdi), the chunk's offset given per draw (attribute 5)."""

    def __init__(self, gl, cap=4 << 20, stride=None, layout=None, inst_loc=5):
        """(12/12) stride / layout(f, stride) / inst_loc: another vertex format (a shader pack's: View3DGL._pack_layout,
        its chunk attribute at inst_loc); default: SSA's compact vertices."""
        self.gl = gl
        f = gl.f
        self.stride = STRIDE if stride is None else int(stride)
        self.layout = layout
        self.inst_loc = int(inst_loc)
        self.cap = 0
        self.free = []                       # [[first vertex, count]] in order
        self.used = 0
        self.vbo = None
        self.inst = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.inst.create()
        self.inst.bind()
        self.inst.allocate(16 * 64)
        self.inst.release()
        self.ind = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.ind.create()
        self.vao = QOpenGLVertexArrayObject(gl)
        self.vao.create()
        # glCopyBufferSubData (not in PySide's functions): the buffer's content kept when it grows
        import ctypes as ct
        import os as _os
        addr = int(gl.context().getProcAddress(b"glCopyBufferSubData") or 0)
        if not addr:
            raise RuntimeError("glCopyBufferSubData missing")
        FT = ct.WINFUNCTYPE if _os.name == "nt" else ct.CFUNCTYPE
        self._copy = FT(None, ct.c_uint, ct.c_uint, ct.c_ssize_t, ct.c_ssize_t, ct.c_ssize_t)(addr)
        # (12/12) sizes and offsets in 64 bits: QOpenGLBuffer.allocate / write take an int — beyond 2 GB (a shader
        # pack at Maximum: 2.6 GB) every chunk that needed more room failed (Ed: OverflowError, holes)
        a_data = int(gl.context().getProcAddress(b"glBufferData") or 0)
        a_sub = int(gl.context().getProcAddress(b"glBufferSubData") or 0)
        if not a_data or not a_sub:
            raise RuntimeError("glBufferData / glBufferSubData missing")
        self._bdata = FT(None, ct.c_uint, ct.c_ssize_t, ct.c_void_p, ct.c_uint)(a_data)
        self._bsub = FT(None, ct.c_uint, ct.c_ssize_t, ct.c_ssize_t, ct.c_void_p)(a_sub)
        self._grow(cap)
        del f

    def _setup(self):
        f = self.gl.f
        self.vao.bind()
        self.vbo.bind()
        if self.layout is not None:
            self.layout(f, self.stride)
        else:
            for loc, size, typ, norm, off in ((0, 4, GL_SHORT, False, 0), (1, 2, GL_HALF_FLOAT, False, 8),
                                              (2, 2, GL_UNSIGNED_SHORT, False, 12), (3, 4, GL_UNSIGNED_BYTE, True, 16),
                                              (4, 4, GL_BYTE, True, 20)):
                f.glEnableVertexAttribArray(loc)
                f.glVertexAttribPointer(loc, size, typ, 1 if norm else 0, STRIDE, _vp(off))
        self.inst.bind()
        k = self.inst_loc
        f.glEnableVertexAttribArray(k)
        f.glVertexAttribPointer(k, 4, GL_FLOAT, 0, 16, _vp(0))
        f.glVertexAttribDivisor(k, 1)
        self.gl.ibo.bind()
        self.vao.release()
        self.vbo.release()

    def _grow(self, cap):
        f = self.gl.f
        vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        vbo.create()
        vbo.bind()
        self._bdata(0x8892, int(cap) * self.stride, None, 0x88E4)    # GL_ARRAY_BUFFER, GL_STATIC_DRAW
        vbo.release()
        if self.vbo is not None:
            f.glBindBuffer(0x8F36, self.vbo.bufferId())        # GL_COPY_READ_BUFFER
            f.glBindBuffer(0x8F37, vbo.bufferId())             # GL_COPY_WRITE_BUFFER
            self._copy(0x8F36, 0x8F37, 0, 0, self.cap * self.stride)
            f.glBindBuffer(0x8F36, 0)
            f.glBindBuffer(0x8F37, 0)
            self.vbo.destroy()
        old = self.cap
        self.vbo, self.cap = vbo, int(cap)
        self._give(old, self.cap - old)
        self._setup()

    def _give(self, a, n):
        if n <= 0:
            return
        fr = self.free
        import bisect
        i = bisect.bisect_left(fr, [a, 0])
        fr.insert(i, [a, n])
        if i + 1 < len(fr) and fr[i][0] + fr[i][1] == fr[i + 1][0]:        # joins the next
            fr[i][1] += fr[i + 1][1]
            del fr[i + 1]
        if i > 0 and fr[i - 1][0] + fr[i - 1][1] == fr[i][0]:              # joins the previous
            fr[i - 1][1] += fr[i][1]
            del fr[i]

    def alloc(self, n):
        """n vertices → the first one's index (the buffer grows when no free slice is big enough)."""
        n = int(n)
        for k, (a, m) in enumerate(self.free):
            if m >= n:
                if m == n:
                    del self.free[k]
                else:
                    self.free[k] = [a + n, m - n]
                self.used += n
                return a
        self._grow(max(self.cap + n, int(self.cap * 1.5)))
        return self.alloc(n)

    def release(self, a, n):
        if a is not None and n:
            self.used -= int(n)
            self._give(int(a), int(n))

    def write(self, a, verts):
        v = np.ascontiguousarray(verts)
        self.vbo.bind()
        self._bsub(0x8892, int(a) * self.stride, int(v.nbytes), v.ctypes.data)
        self.vbo.release()


DEFAULT_BINDS = {"forward": Qt.Key.Key_W, "back": Qt.Key.Key_S, "left": Qt.Key.Key_A, "right": Qt.Key.Key_D,
                 "up": Qt.Key.Key_Space, "down": Qt.Key.Key_Shift, "sprint": Qt.Key.Key_Control}
# always on top of the bindings
_EXTRA = {"forward": (Qt.Key.Key_Up,), "back": (Qt.Key.Key_Down,), "left": (Qt.Key.Key_Left,),
          "right": (Qt.Key.Key_Right,)}


class _Pending:
    """(28/11) the chunks waiting for the GPU: the detailed ones first, then the distant terrain, then the horizon
    (a FIFO made the detail under the camera wait behind horizon tiles while flying). One deque per level: append
    and popleft stay atomic between the meshing thread and this one."""

    def __init__(self):
        self.q = (collections.deque(), collections.deque(), collections.deque())

    def append(self, item):
        self.q[min(2, max(0, int(item[5])))].append(item)

    def popleft(self):
        for d in self.q:
            try:
                return d.popleft()
            except IndexError:
                continue
        raise IndexError("empty")

    def clear(self):
        for d in self.q:
            d.clear()

    def __len__(self):
        return sum(len(d) for d in self.q)

    def __bool__(self):
        return any(self.q)


class View3DGL(QOpenGLWindow):
    fps_changed = Signal(float)
    moved = Signal()
    speed_changed = Signal(float)         # (27/11) the wheel changed the flying speed
    capture_changed = Signal(bool)        # the mouse is (not) held for looking around
    escaped = Signal()                    # Esc: the window opens its Settings

    def __init__(self, parent=None, pack_path=None, vsync=True):
        """(12/12) a window of its own: View3DWindow shows it in a container (QWidget.createWindowContainer, set as
        .box); parent: that window (not a Qt parent). vsync: the swap interval (the window's format)."""
        super().__init__()
        self.host = parent
        self.box = None               # the container widget (focus, cursor position)
        self.hud_host = None          # (12/12) view3d_hud.HudHost: the overlays drawn over the image (_draw_hud)
        self._hud = {}
        self._hud_prog = None
        self._no_hud = False
        # (27/11) a shader pack (qtui/view3d_pack.py) needs a compatibility context (gl_Vertex, gl_ModelView…)
        self.pack_path = pack_path
        self.pack_r = None
        self.pack_opts = {}           # (12/12) the user's options of the pack (View3DWindow sets them)
        fmt = QSurfaceFormat()
        if pack_path:
            fmt.setVersion(4, 5)
            fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
        else:
            fmt.setVersion(3, 3)
            fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setDepthBufferSize(24)
        fmt.setSamples(0)
        fmt.setSwapInterval(1 if vsync else 0)
        self.setFormat(fmt)
        self.f = None
        self.ok = False
        self.error = ""
        self.chunks = {}
        self._cver = 0                # (12/12) bumped when chunks come or go (_table: the chunks as arrays)
        self._tab = None
        self._pending = _Pending()               # added from the meshing thread, taken here (atomic both ends)
        self._drop = []
        self._mask_set = []
        self.mask_org = (0, 0)            # chunk coords of the detail mask's corner (256 x 256 chunks)
        self._mask = np.zeros((256, 256), np.uint8)
        self._mask_tex = None
        self._mask_reset = False
        self._mask_dirty = False
        self.models = None            # world3d_models.BlockModels (texture layers)
        self._tex_layers = 0
        self._tex_models = None
        self.cam = np.array([0.0, 120.0, 0.0])
        self.yaw, self.pitch = -90.0, -20.0
        self.fov = 70.0
        self.far = 256.0
        self.speed = 20.0
        self.time_of_day = 0.30       # 0 midnight, 0.25 sunrise, 0.5 noon, 0.75 sunset
        self.clouds = 1.0
        self.wind = 1.0
        self.exposure = 1.0
        self.fog = 1.0                # (26/11) the height fog's density (× default)
        self.shadow_size = 4096
        # (26/11) graphics settings (View3DWindow's dialog)
        self.shadow_q = 3             # 0 off, 1 one cascade, 2 two, 3 three, 4 three at 4096
        self.ssr = True               # water reflections of the scene
        self.ssao = True
        self.fxaa = True
        self.bloom = True
        self.contrast = 1.0
        self.saturation = 1.0
        self._keys = set()
        self._vk = {}                  # (04/12) Qt key → Windows virtual key (the keys' real state, _sync_keys)
        self._drag = None
        self._t0 = time.time()
        self._last = time.perf_counter()
        self._frames, self._fps_t = 0, time.perf_counter()
        # (27/11) controls (View3DWindow sets them from the options)
        self.binds = {k: {int(v)} for k, v in DEFAULT_BINDS.items()}
        self.mouse_mode = "capture"   # "capture": click to look around (Esc gives the mouse back) / "drag"
        self.sensitivity = 1.0
        self.invert_y = False
        self.sprint_mul = 2.5
        self.smooth = True            # inertia, like the game's flight
        self.fly_pitch = False        # forward climbs / dives with the view (the game: horizontal)
        self.max_fps = 120            # 0: unlimited
        self.vel = np.zeros(3)
        self._captured = False
        self._next_frame = 0.0
        self._frame_no = 0
        self.upload_ms = 4.0          # GPU uploads per frame (the rest waits for the next frames)
        # (11/12) frame rate: the caves' dark faces drawn only with the camera underground (the window says when),
        # the 3D image worked out at render_scale of the window's size, the frame's details (F3) measured
        self.underground = False
        self.face_cull = True         # (12/12) only the facings the camera can see (_facing_runs)
        self.fast = False             # (12/12) the Fast rendering (_paint_fast)
        self.aniso = 16               # (12/12) texture filtering (1: off)
        self._mde = None
        self._mdi = None              # (12/12) glMultiDrawElementsIndirect (_get_mdi) and the shared buffer (_Arena)
        self._arena = None
        self._pmdi = self._parena = None   # (12/12) the same for a shader pack (its own vertex format)
        self.cave_shown = set()       # (11/12) 4 x 4 groups whose caves are on the GPU (their caps are not drawn)
        self.render_scale = 1.0
        self.fsr = True               # (12/12) a smaller 3D image enlarged by AMD's FSR 1 (else filtered)
        self._p_easu = self._p_rcas = self._fbo_up = None
        self.details = False
        self._geo_ver = 0             # bumped when the terrain the shadows see changes (they are kept until then)
        self._mask_ver = 0
        self._tmon = None
        self._tmon_i = 0
        self.frame_stats = {}
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1)
        self.vsync = True             # (11/12) the window's (View3DWindow sets it): VSync in effect
        self.vsync_pref = True        # (12/12) the setting; in effect unless Unlimited (_sync_swap)
        self._swap_fn = None
        self._req_t = 0.0
        self._frame_ts = collections.deque(maxlen=800)     # (11/12) F3: when each frame was drawn
        # (12/12) F3 + F4: the CPU's time per pass (same names as the GPU's) and counters, summed until read
        self._cpu_acc, self._cpu_frames, self._t_stamp = {}, 0, 0.0
        self._out_acc, self.out_ms = {}, {}          # (q509) « outside the frame »: swap, events
        self.dbg = collections.Counter()
        self._uid = 0
        self.frameSwapped.connect(self._swapped)

    # ── public ──────────────────────────────────────────────────────────────
    def add_chunk(self, key, origin, solid, water, size=16, lod=0, mask=True, replaces=(), deep=False, cap=False,
                  order=None):
        """lod: 0 a detailed chunk, 1 the far terrain from the real blocks, 2 the coarse height tiles. The mask
        hides the far terrain under detailed chunks and the coarse tiles under both (mask=False: not; a list of
        (origin, size, lod): those). replaces: keys dropped when this one is on the GPU (a group of chunks merged
        into one draw; it takes over their marks). deep (11/12): the caves' dark faces of detailed chunks — drawn
        only while the camera is underground, never in the shadows. cap: the black faces closing the caves, drawn
        unless the camera is underground with the group's caves shown. order: solid already ordered (_order_faces),
        its order."""
        if mask is True:
            mask = [(origin, size, int(lod))] if int(lod) < 2 else []
        elif not mask:
            mask = []
        # (11/12) detailed chunks: the opaque faces first (drawn by a shader without discard), the cut-out ones after
        if order is None and int(lod) == 0 and len(solid):
            solid, order = self._order_faces(solid)
        pk = None
        if self.pack_r is not None or self.pack_path:
            r = self.pack_r
            if r is None:
                import shaderpack
                from qtui.view3d_pack import PackRenderer
                t_p = time.perf_counter()
                try:
                    r = self._pack_conv = getattr(self, "_pack_conv", None) or PackRenderer(
                        shaderpack.load(self.pack_path))
                except Exception:
                    r = None
                self._t_pack_init = getattr(self, "_t_pack_init", 0.0) + time.perf_counter() - t_p   # (06/12) report
            if r is not None:
                t_p = time.perf_counter()
                pk = (r.convert(solid, self.models), r.convert(water, self.models, water=True))
                self._t_pack_conv = getattr(self, "_t_pack_conv", 0.0) + time.perf_counter() - t_p
        # (12/12) compact vertices for SSA's own shaders (the shader pack converted the full ones above)
        self._pending.append((key, origin, compact(solid), compact(water), size, int(lod), list(mask),
                              tuple(replaces), pk, bool(deep), order, bool(cap)))

    def _opaque_first(self, solid):
        """(11/12) (any thread) per face: does its texture have see-through texels (a layer not known yet: yes)."""
        import threading
        lk = self.__dict__.setdefault("_cut_lock", threading.Lock())
        q = solid.reshape(-1, 4)
        lay = q["layer"][:, 0].astype(np.int64)
        with lk:
            cut = self.__dict__.get("_cutf")
            if cut is None:
                cut = np.zeros(0, bool)
            m = self.models
            imgs = getattr(m, "images", None) or []
            if len(cut) < len(imgs):
                new = [bool(np.asarray(im)[..., 3].min() < 250) for im in list(imgs[len(cut):])]
                cut = np.concatenate([cut, np.array(new, bool)])
                self._cutf = cut
        c = np.ones(len(lay), bool)
        ok = (lay >= 0) & (lay < len(cut))
        c[ok] = cut[lay[ok]]
        return c

    def _order_faces(self, solid):
        """(12/12, any thread) the faces ordered: the opaque ones then the cut-out ones (_opaque_first), each by facing
        (+x −x +y −y +z −z, then the others: plants, tilted models) — only the facings the camera can see are drawn
        (_draw). → (reordered, (offsets [15], the planes' lowest [6], highest [6] coordinate per facing)).
        (12/12 bis) the workers order their groups themselves (world3d_mesh.order_faces)."""
        return order_faces(solid, self._opaque_first(solid))

    def set_mask_org(self, org):
        """(27/11) the detail mask follows the camera: rebuilt from the chunks' marks around the new corner."""
        self.mask_org = (int(org[0]), int(org[1]))
        self._mask_dirty = True

    def _mark(self, origin, size, lod, out=None):
        """The detail mask under a chunk once it is on the GPU (not before: no hole while it waits)."""
        out = self._mask_set if out is None else out
        cx, cz = int(origin[0]) >> 4, int(origin[2]) >> 4
        v = 255 if lod == 0 else 128
        for i in range(size // 16):
            for j in range(size // 16):
                out.append((cx + i, cz + j, v))

    def remove_chunk(self, key):
        self._drop.append(key)

    def clear(self):
        self._drop += list(self.chunks)

    def reset(self):
        """(26/11) everything dropped, the detail mask too (the view generated again; set mask_org after)."""
        self._drop += list(self.chunks)
        self._pending.clear()
        self._mask_set = []
        self._mask_reset = True

    def look_at(self, pos, target):
        self.cam = np.asarray(pos, np.float64)
        d = np.asarray(target, np.float64) - self.cam
        self.yaw = math.degrees(math.atan2(d[2], d[0]))
        self.pitch = math.degrees(math.atan2(d[1], math.hypot(d[0], d[2])))
        self.update()

    def forward(self):
        y, p = math.radians(self.yaw), math.radians(self.pitch)
        return np.array([math.cos(p) * math.cos(y), math.sin(p), math.cos(p) * math.sin(y)])

    # ── GL setup ────────────────────────────────────────────────────────────
    def initializeGL(self):
        t_i = time.perf_counter()
        try:
            self._initialize_gl()
        finally:
            self._t_init_gl = time.perf_counter() - t_i            # (06/12) the opening report

    def _initialize_gl(self):
        try:
            vp = QOpenGLVersionProfile()
            cf = self.context().format()
            if self.pack_path and cf.profile() == QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile \
                    and (cf.majorVersion(), cf.minorVersion()) >= (4, 3):
                vp.setVersion(4, 5 if cf.minorVersion() >= 5 else cf.minorVersion())
                vp.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
            else:
                if self.pack_path:
                    self.error = "the shader pack needs OpenGL 4.3+ (compatibility): SSA's own look instead"
                    self.pack_path = None
                vp.setVersion(3, 3)
                vp.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
            self.f = QOpenGLVersionFunctionsFactory.get(vp, self.context())
            self.f.initializeOpenGLFunctions()
            self._mdi = None
            self._arena = None
            if not self.pack_path:
                self._mdi = self._get_mdi(cf)
            self.p_terrain = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS)
            self.p_water = self._prog(SH.WATER_VS, SH.WATER_FS)
            self.p_shadow = self._prog(SH.SHADOW_VS, SH.SHADOW_FS)
            self.p_sky = self._prog(SH.QUAD_VS, SH.SKY_FS)
            self.p_post = self._prog(SH.QUAD_VS, SH.POST_FS)
            self.p_lut = self._prog(SH.QUAD_VS, SH.LUT_FS)
            self.p_fxaa = self._prog(SH.QUAD_VS, SH.FXAA_FS)
            self.p_cloud = self._prog(SH.QUAD_VS, SH.CLOUD_FS)
            self.p_comp = self._prog(SH.QUAD_VS, SH.COMPOSITE_FS)
            self.p_terrain_op = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS_OPAQUE)
            self.p_foglut = self._prog(SH.QUAD_VS, SH.FOGLUT_FS)
            # (12/12) glMultiDrawElements (not in PySide's functions): several ranges of a chunk in one call
            self._mde = None
            try:
                import ctypes as ct
                import os as _os
                addr = int(self.context().getProcAddress(b"glMultiDrawElements") or 0)
                if addr:
                    ft = (ct.WINFUNCTYPE if _os.name == "nt" else ct.CFUNCTYPE)(
                        None, ct.c_uint, ct.POINTER(ct.c_int), ct.c_uint, ct.POINTER(ct.c_void_p), ct.c_int)
                    self._mde = ft(addr)
            except Exception:
                self._mde = None
            try:
                r = self.f.glGetString(0x1F01)                  # GL_RENDERER: the graphics card in use (F3)
                self.renderer = (r.decode(errors="replace") if isinstance(r, (bytes, bytearray)) else str(r or "")).strip()
            except Exception:
                self.renderer = ""
            self.gl_info = {}                                    # (12/12) F3 + F4: the driver's own words
            for k, e in (("version", 0x1F02), ("vendor", 0x1F00), ("glsl", 0x8B8C)):
                try:
                    v = self.f.glGetString(e)
                    self.gl_info[k] = (v.decode(errors="replace") if isinstance(v, (bytes, bytearray))
                                       else str(v or "")).strip()
                except Exception:
                    self.gl_info[k] = "?"
            ff = QOpenGLFramebufferObjectFormat()
            ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
            ff.setInternalTextureFormat(GL_RGBA16F)
            self.lut = QOpenGLFramebufferObject(QSize(192, 96), ff)
            self.foglut = QOpenGLFramebufferObject(QSize(192, 96), ff)       # (11/12) the fog's colours
            self.quad_vao = QOpenGLVertexArrayObject(self)
            self.quad_vao.create()
            self.ibo = QOpenGLBuffer(QOpenGLBuffer.Type.IndexBuffer)
            self.ibo.create()
            self._ibo_quads = 0
            self._ensure_ibo(65536)
            self.tex = None
            self.shadows = []
            self.fbo = None
            self._make_shadow()
            if self._mdi is not None:
                try:
                    self._arena = _Arena(self)
                except Exception as e:                 # a draw per chunk, as before (its shaders)
                    print(f"[3D] one draw for all chunks unavailable ({e})")
                    self._arena = self._mdi = None
                    self.p_terrain = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS)
                    self.p_water = self._prog(SH.WATER_VS, SH.WATER_FS)
                    self.p_shadow = self._prog(SH.SHADOW_VS, SH.SHADOW_FS)
                    self.p_terrain_op = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS_OPAQUE)
            if self.pack_path:
                t_p = time.perf_counter()
                # (12/12) a pack's terrain in one draw call too (its vertex shader moved by each chunk's offset,
                # view3d_pack); SSA_NO_PACK_MDI=1, or anything missing: a draw per chunk as before
                import os as _os
                self._pmdi = self._parena = None
                if not _os.environ.get("SSA_NO_PACK_MDI"):
                    try:
                        from qtui.view3d_pack import ATTR_CHUNK, PVERT
                        self._pmdi = self._get_mdi(cf)
                        if self._pmdi is not None:
                            self._parena = _Arena(self, cap=2 << 20, stride=PVERT.itemsize, layout=self._pack_layout,
                                                  inst_loc=ATTR_CHUNK)
                    except Exception as e:
                        print(f"[3D] the pack: one draw for all chunks unavailable ({e})")
                        self._pmdi = self._parena = None
                self._init_pack()
                self._t_init_pack = time.perf_counter() - t_p
            self.ok = True
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.error = str(e)
            self.ok = False

    def _get_mdi(self, cf):
        """(12/12) glMultiDrawElementsIndirect (OpenGL 4.3: the cards of the last ten years), or None — then a draw
        per chunk as before. SSA_NO_MDI=1: never.
        (12/12 bis) Asked a 3.3 core context, NVIDIA gives exactly 3.3 — and MDI never ran on Ed's RTX 5080: the
        extensions are enough (indirect draws, multi-draw, base instance: the per-chunk attribute)."""
        import os as _os
        if _os.environ.get("SSA_NO_MDI"):
            return None
        if (cf.majorVersion(), cf.minorVersion()) < (4, 3):
            ctx = self.context()
            if not all(ctx.hasExtension(e) for e in (b"GL_ARB_draw_indirect", b"GL_ARB_multi_draw_indirect",
                                                      b"GL_ARB_base_instance")):
                return None
        try:
            import ctypes as ct
            addr = int(self.context().getProcAddress(b"glMultiDrawElementsIndirect") or 0)
            if not addr:
                return None
            ft = (ct.WINFUNCTYPE if _os.name == "nt" else ct.CFUNCTYPE)(
                None, ct.c_uint, ct.c_uint, ct.c_void_p, ct.c_int, ct.c_int)
            return ft(addr)
        except Exception:
            return None

    def _init_pack(self):
        try:
            import shaderpack
            from qtui.view3d_pack import PackRenderer
            pk = shaderpack.load(self.pack_path)
            pk.set_overrides(self.pack_opts)          # (12/12) the user's options of this pack
            r = PackRenderer(pk)
            ok = r.init(self)
            if not ok and self._parena is not None:
                # (12/12) its programs moved for the single draw call did not compile: a draw per chunk (no chunk
                # is on the GPU yet)
                print(f"[3D] the pack in one draw call failed ({r.error}): a draw per chunk")
                self._pmdi = self._parena = None
                r = PackRenderer(pk)
                ok = r.init(self)
            if ok:
                self.pack_r = r
            else:
                self.error = r.error
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.error = f"shader pack: {e}"
            self.pack_r = None

    def reload_pack(self, opts):
        """(12/12) the pack's options changed: its programs made again in this window (a few seconds), the terrain
        kept. → "" or what went wrong (the pack as it was then)."""
        if not self.ok or self.pack_r is None or not self.pack_path:
            return "no shader pack running"
        import gc
        import shaderpack
        from qtui.view3d_pack import PackRenderer
        self.makeCurrent()
        try:
            pk = shaderpack.load(self.pack_path)
            pk.set_overrides(opts)
            r = PackRenderer(pk)
            if not r.init(self):
                pk.set_overrides(self.pack_opts)
                return r.error or "the pack did not start"
        except Exception as e:
            import traceback
            traceback.print_exc()
            return str(e)
        old, self.pack_r = self.pack_r, r
        self.pack_opts = dict(opts)
        del old
        gc.collect()                               # its GL objects freed now, with this context current
        self.error = ""
        self.update()
        return ""

    def _pack_layout(self, f, st):
        """(12/12) the pack's vertex format in a VAO (the vertex buffer bound): as _pvao_for."""
        from qtui.view3d_pack import ATTR_TANGENT, ATTR_ENTITY, ATTR_MID
        f.glEnableClientState(0x8074)
        f.glVertexPointer(3, GL_FLOAT, st, _vp(0))
        f.glClientActiveTexture(GL_TEXTURE0)
        f.glEnableClientState(0x8078)
        f.glTexCoordPointer(2, GL_FLOAT, st, _vp(12))
        f.glClientActiveTexture(GL_TEXTURE0 + 1)
        f.glEnableClientState(0x8078)
        f.glTexCoordPointer(2, 0x1402, st, _vp(20))
        f.glClientActiveTexture(GL_TEXTURE0)
        f.glEnableClientState(0x8076)
        f.glColorPointer(4, GL_UNSIGNED_BYTE, st, _vp(24))
        f.glEnableClientState(0x8075)
        f.glNormalPointer(GL_BYTE, st, _vp(28))
        f.glEnableVertexAttribArray(ATTR_MID)
        f.glVertexAttribPointer(ATTR_MID, 2, GL_FLOAT, 0, st, _vp(32))
        f.glEnableVertexAttribArray(ATTR_TANGENT)
        f.glVertexAttribPointer(ATTR_TANGENT, 4, GL_BYTE, 1, st, _vp(40))
        f.glEnableVertexAttribArray(ATTR_ENTITY)
        f.glVertexAttribPointer(ATTR_ENTITY, 2, 0x1402, 0, st, _vp(44))

    def _pvao_for(self, verts):
        """(27/11) a mesh in the pack's format: client-state arrays (gl_Vertex, gl_MultiTexCoord0/1, gl_Color,
        gl_Normal) + mc_midTexCoord, at_tangent, mc_Entity."""
        from qtui.view3d_pack import PVERT, ATTR_TANGENT, ATTR_ENTITY, ATTR_MID
        f = self.f
        st = PVERT.itemsize
        vao = QOpenGLVertexArrayObject(self)
        vao.create()
        vao.bind()
        vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        vbo.create()
        vbo.bind()
        vbo.allocate(verts.tobytes(), verts.nbytes)
        f.glEnableClientState(0x8074)
        f.glVertexPointer(3, GL_FLOAT, st, _vp(0))
        f.glClientActiveTexture(GL_TEXTURE0)
        f.glEnableClientState(0x8078)
        f.glTexCoordPointer(2, GL_FLOAT, st, _vp(12))
        f.glClientActiveTexture(GL_TEXTURE0 + 1)
        f.glEnableClientState(0x8078)
        f.glTexCoordPointer(2, 0x1402, st, _vp(20))
        f.glClientActiveTexture(GL_TEXTURE0)
        f.glEnableClientState(0x8076)
        f.glColorPointer(4, GL_UNSIGNED_BYTE, st, _vp(24))
        f.glEnableClientState(0x8075)
        f.glNormalPointer(GL_BYTE, st, _vp(28))
        f.glEnableVertexAttribArray(ATTR_MID)
        f.glVertexAttribPointer(ATTR_MID, 2, GL_FLOAT, 0, st, _vp(32))
        f.glEnableVertexAttribArray(ATTR_TANGENT)
        f.glVertexAttribPointer(ATTR_TANGENT, 4, GL_BYTE, 1, st, _vp(40))
        f.glEnableVertexAttribArray(ATTR_ENTITY)
        f.glVertexAttribPointer(ATTR_ENTITY, 2, 0x1402, 0, st, _vp(44))
        self.ibo.bind()
        vao.release()
        vbo.release()
        return vao, vbo

    def _prog(self, vs, fs):
        if self._mdi is not None and "uniform vec3 u_offset;" in vs:
            vs, fs = SH.mdi(vs), SH.mdi(fs)          # (12/12) the chunks' draws all at once (_draw_mdi)
        p = QOpenGLShaderProgram(self)
        if not p.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vs):
            raise RuntimeError("vertex shader: " + p.log())
        if not p.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fs):
            raise RuntimeError("fragment shader: " + p.log())
        if not p.link():
            raise RuntimeError("link: " + p.log())
        return p

    def _ensure_ibo(self, nq):
        if nq <= self._ibo_quads:
            return
        nq = max(nq, self._ibo_quads * 2)
        q = np.arange(nq, dtype=np.uint32)[:, None] * 4
        idx = (q + np.array([0, 3, 2, 0, 2, 1], np.uint32)[None, :]).astype(np.uint32)   # TL BL BR, TL BR TR
        self.ibo.bind()
        self.ibo.allocate(idx.tobytes(), idx.nbytes)
        self.ibo.release()
        self._ibo_quads = nq
        a = getattr(self, "_arena", None)
        if a is not None:
            a.vao.bind()
            self.ibo.bind()
            a.vao.release()
        for c in self.chunks.values():           # the VAOs keep the IBO binding: rebind
            for vao in (c.vao, c.wvao):
                if vao is not None:
                    vao.bind()
                    self.ibo.bind()
                    vao.release()

    # (26/11) cascaded shadow maps: half sizes (blocks) per quality
    CASCADES = {0: (), 1: (128.0,), 2: (48.0, 220.0), 3: (40.0, 150.0, 600.0), 4: (40.0, 150.0, 600.0)}
    GEO_DELAY = (0.0, 0.1, 0.25)       # (12/12) s: how late a shadow map may take new terrain (near, middle, far)
    sun_faces = True                   # (12/12) the shadows from the opaque faces turned to the sun only

    def _make_shadow(self):
        self._sv_cache = None
        for t, fb in getattr(self, "shadows", []):
            t.destroy()
        n = 4096 if self.shadow_q >= 4 else 2048
        self.shadow_size = n
        self.shadows = []
        for _ in range(max(1, len(self.CASCADES[self.shadow_q]))):
            t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
            t.setFormat(QOpenGLTexture.TextureFormat.D32F)
            t.setSize(n, n)
            t.allocateStorage(QOpenGLTexture.PixelFormat.Depth, QOpenGLTexture.PixelType.Float32)
            t.setMinMagFilters(QOpenGLTexture.Filter.Linear, QOpenGLTexture.Filter.Linear)
            t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            t.setComparisonMode(QOpenGLTexture.ComparisonMode.CompareRefToTexture)
            t.setComparisonFunction(QOpenGLTexture.ComparisonFunction.CompareLessEqual)
            ff = QOpenGLFramebufferObjectFormat()
            ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
            fb = QOpenGLFramebufferObject(QSize(n, n), ff)
            fb.bind()
            self.f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, t.textureId(), 0)
            fb.release()
            self.shadows.append((t, fb))
        self._shadow_q_made = self.shadow_q

    def _make_fbos(self, w, h):
        def depth():
            t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
            t.setFormat(QOpenGLTexture.TextureFormat.D32F)
            t.setSize(w, h)
            t.allocateStorage(QOpenGLTexture.PixelFormat.Depth, QOpenGLTexture.PixelType.Float32)
            t.setMinMagFilters(QOpenGLTexture.Filter.Nearest, QOpenGLTexture.Filter.Nearest)
            t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            return t

        def fbo(dt):
            ff = QOpenGLFramebufferObjectFormat()
            ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
            ff.setInternalTextureFormat(GL_RGBA16F)
            fb = QOpenGLFramebufferObject(QSize(w, h), ff)
            fb.bind()
            self.f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, dt.textureId(), 0)
            fb.release()
            return fb
        self.depth, self.depth2 = depth(), depth()
        self.fbo, self.fbo2 = fbo(self.depth), fbo(self.depth2)
        ff = QOpenGLFramebufferObjectFormat()
        ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
        ff.setInternalTextureFormat(0x8058)                 # GL_RGBA8: the tone-mapped image for FXAA
        self.fbo_ldr = QOpenGLFramebufferObject(QSize(w, h), ff)
        self.fbo_ldr2 = QOpenGLFramebufferObject(QSize(w, h), ff)   # (12/12) FXAA's result, for FSR to enlarge
        # (11/12) the clouds at half the resolution: colour + what they let through (alpha)
        ff = QOpenGLFramebufferObjectFormat()
        ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
        ff.setInternalTextureFormat(GL_RGBA16F)
        self.fbo_cloud = QOpenGLFramebufferObject(QSize(max(1, w // 2), max(1, h // 2)), ff)
        self._fbo_size = (w, h)

    def _upload_textures(self):
        """(27/11) the block textures as an array with room to grow (by 256 layers): only the new layers are sent
        (it was every layer, every frame, under the models' lock: stalls while the world arrived)."""
        m = self.models
        if m is not self._tex_models:
            # (27/11) other models (the first frames draw before the textures are loaded): everything again —
            # stone, layer 0, stayed the empty placeholder (black far away, holes into the caves up close)
            self._tex_models = m
            self._tex_layers = 0
            if self.tex is not None:
                self.tex.destroy()
                self.tex = None
        imgs_n = getattr(m, "images", None)
        n = len(imgs_n) if imgs_n is not None else None
        if n is not None and n == self._tex_layers and self.tex is not None:
            return
        imgs = m.texture_array() if m is not None else np.zeros((1, 16, 16, 4), np.uint8)
        L = len(imgs)
        if L == self._tex_layers and self.tex is not None:
            return
        cap = max(256, (L + 255) // 256 * 256)
        first = self._tex_layers
        if self.tex is None or cap != getattr(self, "_tex_cap", 0):
            if self.tex is not None:
                self.tex.destroy()
            t = QOpenGLTexture(QOpenGLTexture.Target.Target2DArray)
            t.setFormat(QOpenGLTexture.TextureFormat.RGBA8_UNorm)
            t.setSize(16, 16)
            t.setLayers(cap)
            t.setMipLevels(5)
            t.allocateStorage()
            # (27/11) trilinear when minified (no grain far away), sharp pixels up close
            t.setMinMagFilters(QOpenGLTexture.Filter.LinearMipMapLinear, QOpenGLTexture.Filter.Nearest)
            t.setMaximumAnisotropy(float(max(1, self.aniso)))      # (12/12) per quality
            self._aniso_made = self.aniso
            t.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
            self.tex, self._tex_cap, first = t, cap, 0
        t = self.tex
        t.bind()
        lev = imgs[first:L].astype(np.float32) / 255.0
        n = L - first
        # transparent texels take the texture's average colour (no dark fringe once filtered)
        a0 = lev[..., 3:4]
        avg = (lev[..., :3] * a0).sum((1, 2), keepdims=True) / np.maximum(a0.sum((1, 2), keepdims=True), 1e-4)
        lev[..., :3] = np.where(a0 > 0.01, lev[..., :3], avg)
        for k in range(5):
            data = (np.clip(lev, 0, 1) * 255.0 + 0.5).astype(np.uint8)
            sz = data.shape[1]
            self.f.glTexSubImage3D(GL_TEXTURE_2D_ARRAY, k, 0, 0, first, sz, sz, n, GL_RGBA, GL_UNSIGNED_BYTE,
                                   data.tobytes())
            if sz == 1:
                break
            # alpha-weighted colour, coverage-preserving alpha (cut-out leaves stay leafy far away)
            a = lev[..., 3:4]
            c = lev[..., :3] * a
            a2 = a.reshape(n, sz // 2, 2, sz // 2, 2, 1).mean((2, 4))
            c2 = c.reshape(n, sz // 2, 2, sz // 2, 2, 3).mean((2, 4)) / np.maximum(a2, 1e-4)
            a2 = np.clip(a2 * 1.35, 0, 1)
            lev = np.concatenate([c2, a2], axis=-1)
        t.release()
        self._tex_layers = L

    # ── chunk buffers ──────────────────────────────────────────────────────
    def _vao_for(self, verts):
        f = self.f
        vao = QOpenGLVertexArrayObject(self)
        vao.create()
        vao.bind()
        vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        vbo.create()
        vbo.bind()
        vbo.allocate(verts.tobytes(), verts.nbytes)
        for loc, size, typ, norm, off in ((0, 4, GL_SHORT, False, 0), (1, 2, GL_HALF_FLOAT, False, 8),
                                          (2, 2, GL_UNSIGNED_SHORT, False, 12), (3, 4, GL_UNSIGNED_BYTE, True, 16),
                                          (4, 4, GL_BYTE, True, 20)):
            f.glEnableVertexAttribArray(loc)
            f.glVertexAttribPointer(loc, size, typ, 1 if norm else 0, STRIDE, _vp(off))
        self.ibo.bind()
        vao.release()
        vbo.release()
        return vao, vbo

    def _flush(self):
        if self._drop or self._pending:
            self._cver += 1
        for k in self._drop:
            c = self.chunks.pop(k, None)
            if c is not None:
                if not c.deep:
                    self._geo_ver += 1
                if c.marks:
                    self._mask_dirty = True           # its part of the mask goes with it
                self._free(c)
        self._drop = []
        # (27/11) a few ms of uploads per frame: no frame stalls while the world arrives
        # (27/11) a deque: a chunk added while this runs is no longer lost (the list was swapped: water of the
        # horizon could show where a lost chunk's detail mask was never set)
        t0 = time.perf_counter()
        k = 0
        while self._pending:
            if k and (time.perf_counter() - t0) * 1000.0 > self.upload_ms:
                break
            k += 1
            try:
                item = self._pending.popleft()
            except IndexError:
                break
            key, origin, solid, water, size, lod, mask, repl, pk, deep, order, cap = item
            self.dbg["uploads"] += 1
            self.dbg["upload_kb"] += (len(solid) + len(water)) * STRIDE // 1024
            if not deep:
                self._geo_ver += 1
            marks = list(mask)
            for m in mask:
                self._mark(*m)
            for rk in repl:
                c = self.chunks.pop(rk, None)
                if c is not None:
                    marks += c.marks or []
                    self._free(c)
            old = self.chunks.pop(key, None)
            if old is not None:
                self._free(old)
            c = _Chunk()
            self._uid += 1
            c.uid = self._uid                         # (12/12) this mesh (the shadows know what they drew)
            c.key, c.origin = key, np.asarray(origin, np.float64)
            c.size, c.lod = size, lod
            c.marks = marks
            c.deep, c.hid, c.hid_v = deep, False, -1
            c.cap = cap
            if order is not None:
                c.ord, c.bmin, c.bmax = order
                c.nop = int(order[0][7])
            else:
                c.ord = c.bmin = c.bmax = None
                c.nop = 0
            self._ensure_ibo(max(len(solid), len(water)) // 4 + 1)
            c.vao = c.vbo = c.wvao = c.wvbo = None
            c.pvao = c.pvbo = c.pwvao = c.pwvbo = None
            c.pn = c.pwn = c.pbase = 0
            c.vbase = c.wbase = None
            c.pvb = c.pwb = None
            if pk is not None and self.pack_r is not None:
                ps, pw = pk
                c.n, c.wn = 0, 0
                c.pn, c.pwn = len(ps) // 4, len(pw) // 4
                c.pbase = len(solid) // 4 if c.ord is not None else 0
                self._ensure_ibo(max(len(ps), len(pw)) // 4 + 1)
                pa = self._parena
                if pa is not None:                    # (12/12) slices of the pack's shared buffer (one draw call)
                    try:
                        if c.pn:
                            c.pvb = pa.alloc(c.pn * 4)
                            pa.write(c.pvb, ps[:c.pn * 4])
                        if c.pwn:
                            c.pwb = pa.alloc(c.pwn * 4)
                            pa.write(c.pwb, pw[:c.pwn * 4])
                    except Exception as e:            # (12/12) said once, not at every frame (it slowed them)
                        self._arena_failed(e)
                else:
                    if c.pn:
                        c.pvao, c.pvbo = self._pvao_for(ps)
                    if c.pwn:
                        c.pwvao, c.pwvbo = self._pvao_for(pw)
                self.chunks[key] = c
                continue
            c.n = len(solid) // 4
            c.wn = len(water) // 4
            if self._arena is not None:
                # (12/12) a slice of the shared buffer (drawn with the others in one call)
                try:
                    if c.n:
                        c.vbase = self._arena.alloc(c.n * 4)
                        self._arena.write(c.vbase, solid[:c.n * 4])
                    if c.wn:
                        c.wbase = self._arena.alloc(c.wn * 4)
                        self._arena.write(c.wbase, water[:c.wn * 4])
                except Exception as e:
                    self._arena_failed(e)
                self.chunks[key] = c
                continue
            if c.n:
                c.vao, c.vbo = self._vao_for(solid)
            if c.wn:
                c.wvao, c.wvbo = self._vao_for(water)
            self.chunks[key] = c

    def _arena_failed(self, e):
        """(12/12) a chunk that found no room on the GPU: said once in the console (and in F3's line of errors)."""
        if not getattr(self, "_arena_err", None):
            import traceback
            traceback.print_exc()
            self._arena_err = str(e) or type(e).__name__
            print(f"[3D] a chunk could not be put on the graphics card ({self._arena_err}); others may be missing")

    def _free(self, c):
        """A chunk's GPU objects let go (its slices of the shared buffer given back)."""
        for o in (c.vao, c.vbo, c.wvao, c.wvbo, c.pvao, c.pvbo, c.pwvao, c.pwvbo):
            if o is not None:
                o.destroy()
        pa = getattr(self, "_parena", None)
        if pa is not None:
            if getattr(c, "pvb", None) is not None:
                pa.release(c.pvb, c.pn * 4)
                c.pvb = None
            if getattr(c, "pwb", None) is not None:
                pa.release(c.pwb, c.pwn * 4)
                c.pwb = None
        a = getattr(self, "_arena", None)
        if a is not None:
            if c.vbase is not None:
                a.release(c.vbase, c.n * 4)
                c.vbase = None
            if c.wbase is not None:
                a.release(c.wbase, c.wn * 4)
                c.wbase = None

    def _upload_mask(self):
        changed = self._mask_tex is None
        if self._mask_reset:
            self._mask_reset = False
            self._mask[:] = 0
            changed = True
        if self._mask_dirty:
            # (27/11) rebuilt from what is on the GPU (a chunk dropped, or the mask moved with the camera)
            self._mask_dirty = False
            self._mask[:] = 0
            self._mask_set = []
            for c in self.chunks.values():
                for m in c.marks or ():
                    self._mark(*m)
            changed = True
        sets, self._mask_set = self._mask_set, []
        for cx, cz, v in sets:
            i, j = cx - self.mask_org[0], cz - self.mask_org[1]
            if 0 <= i < 256 and 0 <= j < 256 and self._mask[j, i] < v:
                self._mask[j, i] = v
                changed = True
        if not changed:
            return
        self._mask_ver += 1
        if self._mask_tex is None:
            t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
            t.setFormat(QOpenGLTexture.TextureFormat.R8_UNorm)
            t.setSize(256, 256)
            t.setMipLevels(1)
            t.allocateStorage()
            t.setMinMagFilters(QOpenGLTexture.Filter.Nearest, QOpenGLTexture.Filter.Nearest)
            t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            self._mask_tex = t
        self._mask_tex.bind()
        self.f.glPixelStorei(0x0CF5, 1)
        self.f.glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, 256, 256, 0x1903, GL_UNSIGNED_BYTE, self._mask.tobytes())
        self._mask_tex.release()

    # ── frame ───────────────────────────────────────────────────────────────
    def resizeGL(self, w, h):
        pass

    def _hidden(self, ch):
        """(11/12) distant terrain entirely under more detailed terrain (the detail mask, as the shaders read it):
        not drawn at all — it was drawn, then thrown away pixel by pixel."""
        if ch.lod == 0:
            return False
        if ch.hid_v == self._mask_ver:
            return ch.hid
        n = max(1, int(ch.size) // 16)
        i0 = (int(math.floor(ch.origin[0])) >> 4) - self.mask_org[0]
        j0 = (int(math.floor(ch.origin[2])) >> 4) - self.mask_org[1]
        hid = False
        if 0 <= i0 and 0 <= j0 and i0 + n <= 256 and j0 + n <= 256:
            hid = int(self._mask[j0:j0 + n, i0:i0 + n].min()) >= (255 if ch.lod == 1 else 128)
        ch.hid, ch.hid_v = hid, self._mask_ver
        return hid

    def _tstamp(self, name):
        """(11/12) F3: a GPU time stamp between two passes; (12/12) and the CPU's time since the last one."""
        if self.details:
            t = time.perf_counter()
            k = "prep" if name == "start" else name
            self._cpu_acc[k] = self._cpu_acc.get(k, 0.0) + t - self._t_stamp
            self._t_stamp = t
        if self._tmon is not None:
            self._tmon[self._tmon_i].recordSample()
            self._tnames.append(name)

    TPASSES = ("sky", "shadows", "terrain", "water", "clouds", "post")

    def _tmon_begin(self):
        """(11/12) F3: three time monitors in turn — a frame's GPU times are read two frames later (no stall)."""
        if not self.details:
            self._tmon = None
            self.frame_stats.pop("gpu", None)
            return
        if self._tmon is None and getattr(self, "_tmons", None):
            self._tmon, self._tmon_used = self._tmons, [None, None, None]
            for m in self._tmon:
                m.reset()
        if self._tmon is None:
            if getattr(self, "_tmons", ()) is None:
                return                                    # no timer queries on this card
            try:
                ms = []
                for _ in range(3):
                    m = QOpenGLTimeMonitor(self)
                    m.setSampleCount(len(self.TPASSES) + 1)
                    if not m.create():
                        raise RuntimeError("no timer queries")
                    ms.append(m)
                self._tmon = self._tmons = ms
                self._tmon_used = [None, None, None]
            except Exception:
                self._tmon = self._tmons = None
                return
        self._tmon_i = (self._tmon_i + 1) % 3
        m, names = self._tmon[self._tmon_i], self._tmon_used[self._tmon_i]
        if names is not None:
            try:
                if m.isResultAvailable():
                    iv = m.waitForIntervals()
                    self.frame_stats["gpu"] = {n: iv[i] / 1e6 for i, n in enumerate(names[1:]) if i < len(iv)}
            except Exception:
                pass
            m.reset()
        self._tnames = []
        self._tmon_used[self._tmon_i] = self._tnames
        self._tstamp("start")

    def _sun(self):
        a = (self.time_of_day - 0.25) * 2 * math.pi            # 0 at sunrise, π/2 at noon
        d = np.array([math.cos(a), math.sin(a), 0.25])
        return d / np.linalg.norm(d)

    def _lighting(self, sun):
        """Sun colour, sky ambient, ground ambient, fog colours (CPU approximations of the sky shader)."""
        h = sun[1]
        day = float(np.clip((h + 0.08) / 0.35, 0.0, 1.0))
        warm = float(np.clip(1.0 - h / 0.45, 0.0, 1.0))
        sun_col = np.array([1.0, 0.93 - 0.35 * warm, 0.82 - 0.6 * warm]) * 2.3 * day * float(np.clip(h * 6 + 0.25, 0, 1))
        amb_sky = np.array([0.30, 0.42, 0.68]) * (0.05 + 0.42 * day) + np.array([0.012, 0.016, 0.03])
        amb_ground = np.array([0.22, 0.2, 0.17]) * (0.04 + 0.35 * day) + np.array([0.008, 0.01, 0.016])
        fog = np.array([0.50, 0.62, 0.80]) * (0.03 + 0.5 * day) + np.array([0.004, 0.006, 0.014])
        fog_sun = fog + np.array([0.9, 0.5, 0.25]) * warm * day * 0.9
        return sun_col, amb_sky, amb_ground, fog, fog_sun, day

    def paintGL(self):
        """(12/12) the frame, then the overlays over it (unless grabbed for a screenshot)."""
        t_in = time.perf_counter()
        sw = getattr(self, "_sw_t", None)          # (q509) F3: the swap → this frame (Qt's events)
        if self.details and sw is not None:
            oa = self._out_acc
            oa["events"] = oa.get("events", 0.0) + t_in - sw
        self._sw_t = None
        self._paint_frame()
        if self.ok and not self._no_hud:
            t = time.perf_counter()
            try:
                self._draw_hud()
            except Exception:
                import traceback
                traceback.print_exc()
                self.hud_host = None              # never again a broken frame for the overlays
            if self.details:
                self._cpu_acc["hud"] = self._cpu_acc.get("hud", 0.0) + time.perf_counter() - t
        if self.details and self.ok:
            self._cpu_frames += 1
        self._pt1 = time.perf_counter()

    def take_cpu(self):
        """(12/12) F3 + F4: the CPU's ms per frame for each part since the last call, and the counters; reset."""
        n = max(1, self._cpu_frames)
        cpu = {k: v * 1000.0 / n for k, v in self._cpu_acc.items()}
        self.out_ms = {k: v * 1000.0 / n for k, v in self._out_acc.items()}
        self._out_acc = {}
        dbg = dict(self.dbg)
        self._cpu_acc, self._cpu_frames = {}, 0
        self.dbg.clear()
        return cpu, dbg, n

    def _sync_swap(self):
        """(12/12) VSync as set, off with Unlimited — changed at once (Windows: wglSwapIntervalEXT on this context;
        elsewhere when the view opens again)."""
        want = bool(self.vsync_pref) and self.max_fps > 0
        if want == self.vsync:
            return
        if self._swap_fn is None:
            self._swap_fn = False
            try:
                import ctypes as ct
                import os as _os
                if _os.name == "nt":
                    addr = int(self.context().getProcAddress(b"wglSwapIntervalEXT") or 0)
                    if addr:
                        self._swap_fn = ct.WINFUNCTYPE(ct.c_int, ct.c_int)(addr)
            except Exception:
                self._swap_fn = False
        if self._swap_fn:
            try:
                self._swap_fn(1 if want else 0)
                self.vsync = want
            except Exception:
                self._swap_fn = False

    def _paint_frame(self):
        if not self.ok:
            return
        self._sync_swap()
        t_cpu = time.perf_counter()
        # (11/12) the camera moves to where it is when this image is drawn (it moved when the image was asked for:
        # drawn a little later, by a varying delay, the motion was uneven at a steady frame rate)
        dt = min(t_cpu - self._last, 0.25)
        self._last = t_cpu
        self._fly(dt)
        f = self.f
        t_up = time.perf_counter()
        self._flush()
        self._upload_textures()
        self._upload_mask()
        if self.details:
            self._t_stamp = time.perf_counter()
            self._cpu_acc["uploads"] = self._cpu_acc.get("uploads", 0.0) + self._t_stamp - t_up
            self._cpu_acc["camera"] = self._cpu_acc.get("camera", 0.0) + t_up - t_cpu
        dpr = self.devicePixelRatioF()
        W, H = max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))
        if self.pack_r is not None:
            # (27/11) the shader pack draws the whole frame; (12/12) F3: its figures too
            self._tmon_begin()
            self.pack_r.mask_tex = self._mask_tex
            self.pack_r.render(self, W, H, self.defaultFramebufferObject())
            self._frames += 1
            self._frame_ts.append(time.perf_counter())
            st = self.frame_stats
            st["cpu"] = (time.perf_counter() - t_cpu) * 1000.0
            st["faces"] = tuple(getattr(self.pack_r, "faces", (0, 0, 0)))
            st["size"] = (W, H, W, H)
            st["under"] = bool(self.underground)
            return
        # (11/12) the 3D image at render_scale of the window (the last pass enlarges it)
        rs = min(1.0, max(0.25, float(self.render_scale)))
        w, h = max(1, int(round(W * rs))), max(1, int(round(H * rs)))
        if self.tex is not None and getattr(self, "_aniso_made", None) != self.aniso:
            self.tex.bind()
            self.tex.setMaximumAnisotropy(float(max(1, self.aniso)))
            self.tex.release()
            self._aniso_made = self.aniso
        if self.fast:
            self._paint_fast(W, H, w, h, t_cpu)
            return
        if self.fbo is None or self._fbo_size != (w, h):
            self._make_fbos(w, h)
        self._faces = 0
        self._tmon_begin()
        t = time.time() - self._t0
        sun = self._sun()
        light_dir = sun if sun[1] > -0.05 else -sun            # the moon lights the night
        sun_col, amb_sky, amb_ground, fog, fog_sun, day = self._lighting(sun)
        if sun[1] <= -0.05:
            sun_col = np.array([0.35, 0.42, 0.6]) * 0.22
        near, far = 0.1, self.far * 1.6 + 200.0
        proj = perspective(self.fov, w / h, near, far)
        view = look_dir(self.forward())
        vp = proj @ view

        # the sky, once per frame, into a small panorama (sky, fog, reflections read it)
        self.lut.bind()
        f.glViewport(0, 0, 192, 96)
        f.glDisable(GL_DEPTH_TEST)
        p = self.p_lut
        p.bind()
        self._common(p, t, sun, day)
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()
        self.lut.release()
        f.glActiveTexture(GL_TEXTURE0 + 5)
        f.glBindTexture(GL_TEXTURE_2D, self.lut.texture())
        f.glTexParameteri(GL_TEXTURE_2D, 0x2801, 0x2601)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2800, 0x2601)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2802, 0x2901)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2803, 0x812F)
        f.glActiveTexture(GL_TEXTURE0)
        # (11/12) the fog's colour per direction, from the sky just made (one read per pixel after)
        self.foglut.bind()
        f.glViewport(0, 0, 192, 96)
        p = self.p_foglut
        p.bind()
        self._common(p, t, sun, day)
        p.setUniformValue("u_sun_col", QVector3D(*sun_col))
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()
        self.foglut.release()
        f.glActiveTexture(GL_TEXTURE0 + 8)
        f.glBindTexture(GL_TEXTURE_2D, self.foglut.texture())
        f.glTexParameteri(GL_TEXTURE_2D, 0x2801, 0x2601)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2800, 0x2601)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2802, 0x2901)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2803, 0x812F)
        f.glActiveTexture(GL_TEXTURE0)
        f.glEnable(GL_DEPTH_TEST)
        self._tstamp("sky")

        # shadow maps: orthographic boxes around the camera (one per cascade), snapped to their texels
        if self._shadow_q_made != self.shadow_q:
            self._make_shadow()
        casc = self.CASCADES[self.shadow_q]
        lv = look_dir(-light_dir)
        fwd = self.forward()
        svs = []
        f.glEnable(GL_DEPTH_TEST)
        f.glDepthFunc(GL_LEQUAL)
        f.glDisable(GL_CULL_FACE)
        f.glEnable(GL_POLYGON_OFFSET_FILL)
        f.glPolygonOffset(1.5, 3.0)
        p = self.p_shadow
        p.bind()
        f.glActiveTexture(GL_TEXTURE0)
        self.tex.bind(0)
        p.setUniformValue1i("u_tex", 0)
        f.glActiveTexture(GL_TEXTURE0 + 4)
        self._mask_tex.bind(4)
        p.setUniformValue1i("u_mask", 4)
        p.setUniformValue("u_mask_org", QVector2D(*self.mask_org))
        p.setUniformValue("u_cam", QVector3D(*self.cam))
        f.glActiveTexture(GL_TEXTURE0)
        self._sbias, self._stexel = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        cache = getattr(self, "_sv_cache", None)
        if cache is None or len(cache) != len(casc):
            cache = self._sv_cache = [None] * len(casc)
        self._frame_no += 1
        n_shadow = 0
        for ci, S in enumerate(casc):
            # (27/11) the outer cascades every 2nd / 4th frame (staggered), moved with the camera between
            every = (1, 2, 4)[ci]
            old = cache[ci]
            Z = max(400.0, S * 1.5)
            texel = 2 * S / self.shadow_size
            self._sbias[ci] = 2.0 * texel / (2 * Z)
            self._stexel[ci] = 1.0 / self.shadow_size
            # (11/12) the box's centre in the world, by steps of S / 8 (then snapped to its texels): a still camera
            # (or one only looking around) keeps the same box — the map is kept while the terrain is the same
            c = self.cam + fwd * S * (0.45 if ci == 0 else 0.6)
            q = S / 8.0
            c = np.round(c / q) * q
            cl = lv[:3, :3] @ c
            cl = np.floor(cl / texel) * texel
            centre_w = lv[:3, :3].T @ cl
            center_rel = centre_w - self.cam
            reach = S * 1.8
            # (12/12) what this map shows: the meshes it draws (each has its own number). It was redrawn whenever
            # any chunk came or went anywhere — the near map at every frame while the world was generated.
            # The far maps take the new terrain a little later (0.1 s / 0.25 s): fewer big redraws while flying.
            # (Which chunks it draws depends only on its box, the chunks and the detail mask: worked out again
            # only when one of these changed.)
            now = time.perf_counter()
            key = (self._cver, self._mask_ver)
            same_l = old is not None and np.allclose(old[1], light_dir, atol=1e-4)
            if same_l and (self._frame_no + ci) % every and np.linalg.norm(self.cam - old[2]) < S * 0.25:
                svs.append(old[0] @ translate(self.cam - old[2]))
                continue
            same_c = same_l and np.allclose(old[3], centre_w)
            if same_c and (old[6] == key or now - old[5] < self.GEO_DELAY[ci]):
                svs.append(old[0] @ translate(self.cam - old[2]))
                continue
            # (11/12) the caves' dark faces never (the sun doesn't get there), nor what lies under the detail;
            # (12/12) chosen for all the chunks at once
            T = self._table()
            o = T["org"] - self.cam
            hs = T["size"] / 2
            m = (T["n"] > 0) & (T["lod"] != 2) & ~T["deep"] & ~T["cap"] & ~self._hid_arr(T)
            if ci == 0 and len(casc) > 1:
                m &= T["lod"] != 1              # the far terrain is under the detailed chunks there
            m &= (np.abs(o[:, 0] + hs - center_rel[0]) <= reach + hs) & (np.abs(o[:, 2] + hs - center_rel[2]) <= reach + hs)
            rows = np.nonzero(m)[0]
            sig = hash(np.sort(T["uid"][rows]).tobytes())
            if same_c and old[4] == sig:
                cache[ci] = old[:6] + (key,)
                svs.append(old[0] @ translate(self.cam - old[2]))
                continue
            sv = ortho(-S, S, -S, S, -Z, Z) @ lv @ translate(-center_rel)
            svs.append(sv)
            cache[ci] = (sv, np.array(light_dir), self.cam.copy(), centre_w, sig, now, key)
            self.dbg[f"shadow{ci}"] += 1
            fb = self.shadows[ci][1]
            fb.bind()
            f.glViewport(0, 0, self.shadow_size, self.shadow_size)
            f.glClear(GL_DEPTH_BUFFER_BIT)
            p.setUniformValue("u_vp", _qm(sv))
            if self._arena is not None and self.face_cull and self.sun_faces:
                # (12/12) the opaque faces turned to the sun only (the others are behind them, seen from it);
                # the cut-out ones all (their holes)
                d = np.asarray(light_dir, np.float64)
                sdirs = np.array([d[0] > 0, d[0] < 0, d[1] > 0, d[1] < 0, d[2] > 0, d[2] < 0, True])
                n_shadow += self._draw_v(p, (T, None, o), part="op", rows=rows, dirs=sdirs)
                n_shadow += self._draw_v(p, (T, None, o), part="cut", rows=rows, dirs=np.ones(7, bool))
            else:
                n_shadow += self._draw_v(p, (T, None, o), rows=rows)
            fb.release()
        p.release()
        f.glDisable(GL_POLYGON_OFFSET_FILL)
        while len(svs) < 3:
            svs.append(np.eye(4) * 0.0 + translate((1e6, 1e6, 1e6)))
        self._svs = svs
        self._tstamp("shadows")

        # terrain
        self.fbo.bind()
        f.glViewport(0, 0, w, h)
        f.glClearColor(0, 0, 0, 1)
        f.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        f.glEnable(GL_CULL_FACE)
        f.glCullFace(GL_BACK)
        planes = self._frustum(vp)

        def terrain_prog(p):
            p.bind()
            self._common(p, t, light_dir, day)
            p.setUniformValue("u_vp", _qm(vp))
            self._shadow_uniforms(p)
            p.setUniformValue("u_cam", QVector3D(*self.cam))
            p.setUniformValue1f("u_wind", float(self.wind))
            p.setUniformValue("u_sun_col", QVector3D(*sun_col))
            p.setUniformValue("u_amb_sky", QVector3D(*amb_sky))
            p.setUniformValue("u_amb_ground", QVector3D(*amb_ground))
            self._fog_uniforms(p)
            p.setUniformValue1f("u_far", float(self.far))
            p.setUniformValue1i("u_foglut", 8)
            f.glActiveTexture(GL_TEXTURE0)
            self.tex.bind(0)
            p.setUniformValue1i("u_tex", 0)
            f.glActiveTexture(GL_TEXTURE0 + 4)
            self._mask_tex.bind(4)
            p.setUniformValue1i("u_mask", 4)
            p.setUniformValue("u_mask_org", QVector2D(*self.mask_org))
            f.glActiveTexture(GL_TEXTURE0)
        # (11/12) near → far: what is hidden behind is skipped sooner; (12/12) chosen at once (_visible)
        V = self._visible(planes, bool(self.underground))
        self.frame_stats["visible"] = len(V[1])
        # (11/12) the opaque faces first, by a shader without discard (the card skips what they hide before
        # working it out), then the cut-out ones and the distant terrain
        p = self.p_terrain_op
        terrain_prog(p)
        n_terrain = self._draw_v(p, V, part="op")
        p.release()
        p = self.p_terrain
        terrain_prog(p)
        n_terrain += self._draw_v(p, V, part="cut")
        p.release()

        # sky behind
        f.glDisable(GL_CULL_FACE)
        f.glDepthFunc(GL_LEQUAL)
        p = self.p_sky
        p.bind()
        self._common(p, t, sun, day)
        p.setUniformValue("u_inv_vp", _qm(np.linalg.inv(vp)))
        p.setUniformValue("u_cam", QVector3D(*self.cam))
        p.setUniformValue1f("u_clouds", float(self.clouds))
        p.setUniformValue("u_suncol_c", QVector3D(*(sun_col * 0.55 + 0.02)))
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()
        self._tstamp("terrain")

        # water: the scene so far copied, then the surfaces
        n_water = 0
        if (V[0]["wn"][V[1]] > 0).any():
            f.glBindFramebuffer(GL_READ_FRAMEBUFFER, self.fbo.handle())
            f.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, self.fbo2.handle())
            f.glBlitFramebuffer(0, 0, w, h, 0, 0, w, h, GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT, GL_NEAREST)
            self.fbo.bind()
            p = self.p_water
            p.bind()
            self._common(p, t, light_dir, day)
            p.setUniformValue("u_vp", _qm(vp))
            self._shadow_uniforms(p)
            p.setUniformValue("u_cam", QVector3D(*self.cam))
            p.setUniformValue1f("u_wind", float(self.wind))
            p.setUniformValue("u_sun_col", QVector3D(*sun_col))
            self._fog_uniforms(p)
            p.setUniformValue1f("u_far", float(self.far))
            p.setUniformValue1i("u_ssr", 1 if self.ssr else 0)
            p.setUniformValue1i("u_foglut", 8)
            p.setUniformValue("u_screen", QVector2D(w, h))
            p.setUniformValue1f("u_near", float(near))
            p.setUniformValue1f("u_farplane", float(far))
            f.glActiveTexture(GL_TEXTURE0)
            self.tex.bind(0)
            p.setUniformValue1i("u_tex", 0)
            f.glActiveTexture(GL_TEXTURE0 + 2)
            f.glBindTexture(GL_TEXTURE_2D, self.fbo2.texture())
            p.setUniformValue1i("u_scene", 2)
            f.glActiveTexture(GL_TEXTURE0 + 3)
            self.depth2.bind(3)
            p.setUniformValue1i("u_depth", 3)
            f.glActiveTexture(GL_TEXTURE0 + 4)
            self._mask_tex.bind(4)
            p.setUniformValue1i("u_mask", 4)
            p.setUniformValue("u_mask_org", QVector2D(*self.mask_org))
            n_water = self._draw_v(p, V, water=True)              # far → near
            p.release()
            f.glActiveTexture(GL_TEXTURE0)
        self._tstamp("water")

        # (27/11) the clouds over the scene, before the tone mapping (in front of the mountains, from above too);
        # (11/12) worked out at half the resolution, then laid over the scene
        if self.clouds > 0.0:
            # (11/12) the scene's depth read as it is (the clouds are drawn into their own image): no copy
            cw, chh = self.fbo_cloud.width(), self.fbo_cloud.height()
            self.fbo_cloud.bind()
            f.glViewport(0, 0, cw, chh)
            f.glDisable(GL_DEPTH_TEST)
            f.glDisable(GL_CULL_FACE)
            f.glDisable(GL_BLEND)
            p = self.p_cloud
            p.bind()
            self._common(p, t, sun, day)
            p.setUniformValue("u_inv_vp", _qm(np.linalg.inv(vp)))
            p.setUniformValue("u_cam", QVector3D(*self.cam))
            p.setUniformValue("u_fwd", QVector3D(*self.forward()))
            p.setUniformValue1f("u_clouds", float(self.clouds))
            p.setUniformValue("u_suncol_c", QVector3D(*(sun_col * 0.55 + 0.02)))
            p.setUniformValue1f("u_near", float(near))
            p.setUniformValue1f("u_farplane", float(far))
            f.glActiveTexture(GL_TEXTURE0 + 3)
            self.depth.bind(3)
            p.setUniformValue1i("u_depth", 3)
            f.glActiveTexture(GL_TEXTURE0)
            self.quad_vao.bind()
            f.glDrawArrays(GL_TRIANGLES, 0, 3)
            self.quad_vao.release()
            p.release()
            self.fbo.bind()
            f.glViewport(0, 0, w, h)
            f.glEnable(GL_BLEND)
            f.glBlendFunc(1, 0x0302)                  # ONE, SRC_ALPHA: colour + scene × transmittance
            p = self.p_comp
            p.bind()
            f.glActiveTexture(GL_TEXTURE0)
            f.glBindTexture(GL_TEXTURE_2D, self.fbo_cloud.texture())
            f.glTexParameteri(GL_TEXTURE_2D, 0x2801, 0x2601)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2800, 0x2601)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2802, 0x812F)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2803, 0x812F)
            p.setUniformValue1i("u_src", 0)
            self.quad_vao.bind()
            f.glDrawArrays(GL_TRIANGLES, 0, 3)
            self.quad_vao.release()
            p.release()
            f.glBlendFunc(1, 0)                       # back to the default: Qt composes the widget with it
            f.glDisable(GL_BLEND)
            f.glEnable(GL_DEPTH_TEST)
        self.fbo.release()
        self._tstamp("clouds")

        # tone mapping (+ SSAO) into the widget, or into an image for FXAA; (11/12) a smaller 3D image is
        # enlarged by the last pass (filtered)
        fsr = self.fsr and (w, h) != (W, H)          # (12/12) enlarged by FSR 1 at the end (_fsr)
        if self.fxaa or fsr:
            self.fbo_ldr.bind()
            f.glViewport(0, 0, w, h)
        else:
            f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
            f.glViewport(0, 0, W, H)
        f.glDisable(GL_DEPTH_TEST)
        p = self.p_post
        p.bind()
        f.glActiveTexture(GL_TEXTURE0 + 3)
        self.depth.bind(3)
        p.setUniformValue1i("u_depthtex", 3)
        p.setUniformValue1i("u_ssao", 1 if self.ssao else 0)
        p.setUniformValue1f("u_near", float(near))
        p.setUniformValue1f("u_farplane", float(far))
        p.setUniformValue1f("u_proj11", float(proj[1, 1]))
        f.glActiveTexture(GL_TEXTURE0)
        f.glBindTexture(GL_TEXTURE_2D, self.fbo.texture())
        lin = 0x2601 if (w, h) != (W, H) and not self.fxaa and not fsr else GL_NEAREST
        f.glTexParameteri(GL_TEXTURE_2D, 0x2801, lin)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2800, lin)
        p.setUniformValue1i("u_hdr", 0)
        p.setUniformValue1f("u_exposure", float(self.exposure * (1.0 + 1.4 * (1.0 - day))))
        p.setUniformValue1f("u_bloom", 1.0 if self.bloom else 0.0)
        p.setUniformValue1f("u_contrast", float(self.contrast))
        p.setUniformValue1f("u_saturation", float(self.saturation))
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()
        if fsr and not self.fxaa:
            self.fbo_ldr.release()
            self._fsr(self.fbo_ldr.texture(), w, h, W, H)
        if self.fxaa:
            self.fbo_ldr.release()
            if fsr:
                self.fbo_ldr2.bind()
                f.glViewport(0, 0, w, h)
            else:
                f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
                f.glViewport(0, 0, W, H)
            p = self.p_fxaa
            p.bind()
            f.glActiveTexture(GL_TEXTURE0)
            f.glBindTexture(GL_TEXTURE_2D, self.fbo_ldr.texture())
            f.glTexParameteri(GL_TEXTURE_2D, 0x2801, 0x2601)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2800, 0x2601)
            p.setUniformValue1i("u_ldr", 0)
            self.quad_vao.bind()
            f.glDrawArrays(GL_TRIANGLES, 0, 3)
            self.quad_vao.release()
            p.release()
            if fsr:
                self.fbo_ldr2.release()
                self._fsr(self.fbo_ldr2.texture(), w, h, W, H)
        self._tstamp("post")
        self._frames += 1
        # (11/12) F3: this frame's figures (the GPU's come two frames later)
        self._frame_ts.append(time.perf_counter())
        st = self.frame_stats
        st["cpu"] = (time.perf_counter() - t_cpu) * 1000.0
        st["faces"] = (n_shadow, n_terrain, n_water)
        st["size"] = (w, h, W, H)
        st["under"] = bool(self.underground)

    # ── (12/12) the chunks as arrays: what to draw worked out for all of them at once (numpy), not chunk by chunk
    # in Python — with 900 chunks that loop was 9 ms of every frame on a fast PC (the graphics card waited) ──────────
    def _table(self):
        T = self._tab
        if T is not None and T["ver"] == self._cver:
            return T
        chs = list(self.chunks.values())
        n = len(chs)
        T = {"ver": self._cver, "ch": chs, "hid_v": -1}
        T["org"] = np.array([c.origin for c in chs], np.float64).reshape(n, 3)
        T["size"] = np.array([c.size for c in chs], np.float64)
        T["lod"] = np.array([c.lod for c in chs], np.int32)
        T["n"] = np.array([c.n for c in chs], np.int64)
        T["nop"] = np.array([c.nop for c in chs], np.int64)
        T["wn"] = np.array([c.wn for c in chs], np.int64)
        T["deep"] = np.array([bool(c.deep) for c in chs], bool)
        T["cap"] = np.array([bool(c.cap) for c in chs], bool)
        T["vbase"] = np.array([-1 if c.vbase is None else c.vbase for c in chs], np.int64)
        T["wbase"] = np.array([-1 if c.wbase is None else c.wbase for c in chs], np.int64)
        T["ord"] = np.array([c.ord is not None for c in chs], bool)
        T["pn"] = np.array([c.pn if (c.pvao is not None or getattr(c, "pvb", None) is not None) else 0
                            for c in chs], np.int64)      # a shader pack's
        T["pwn"] = np.array([c.pwn if (c.pwvao is not None or getattr(c, "pwb", None) is not None) else 0
                             for c in chs], np.int64)
        T["pvb"] = np.array([-1 if getattr(c, "pvb", None) is None else c.pvb for c in chs], np.int64)
        T["pwb"] = np.array([-1 if getattr(c, "pwb", None) is None else c.pwb for c in chs], np.int64)
        T["pbase"] = np.array([c.pbase for c in chs], np.int64)
        T["uid"] = np.array([getattr(c, "uid", 0) for c in chs], np.int64)
        offs = np.zeros((n, 15), np.int64)
        lo = np.full((n, 6), -np.inf)
        hi = np.full((n, 6), np.inf)
        for i, c in enumerate(chs):
            if c.ord is not None:
                offs[i] = c.ord
                lo[i] = c.bmin
                hi[i] = c.bmax
        T["offs"], T["lo"], T["hi"] = offs, lo, hi
        T["hid"] = np.zeros(n, bool)
        self._tab = T
        return T

    def _hid_arr(self, T):
        if T["hid_v"] != self._mask_ver:
            T["hid"] = np.array([self._hidden(c) for c in T["ch"]], bool).reshape(len(T["ch"]))
            T["hid_v"] = self._mask_ver
        return T["hid"]

    def _visible(self, planes, under):
        """The chunks to draw this frame: (table, their rows near → far, chunk − camera for all rows)."""
        T = self._table()
        n = len(T["ch"])
        if not n:
            return T, np.zeros(0, np.int64), np.zeros((0, 3))
        o = T["org"] - self.cam
        size = T["size"]
        hs = size / 2
        d = np.hypot(o[:, 0] + hs, o[:, 2] + hs)
        m = d <= self.far + size
        if not under:
            m &= ~T["deep"]                      # (11/12) the caves' dark faces: with the camera underground only
        elif self.cave_shown:
            for i in np.nonzero(T["cap"])[0]:    # (11/12) their caves shown: no black cap in front
                k = T["ch"][i].key
                if (k[1], k[2]) in self.cave_shown:
                    m[i] = False
        m &= ~self._hid_arr(T)
        m &= self._frustum_mask(planes, o, size)
        idx = np.nonzero(m)[0]
        idx = idx[np.argsort(d[idx], kind="stable")]
        return T, idx, o

    @staticmethod
    def _frustum_mask(planes, o, size):
        """_in_frustum for all the chunks at once (their boxes from y −64 to 320)."""
        lo = np.stack([o[:, 0], o[:, 1] - 64.0, o[:, 2]], 1)
        hi = np.stack([o[:, 0] + size, o[:, 1] + 320.0, o[:, 2] + size], 1)
        m = np.ones(len(o), bool)
        for pl in planes:
            pv = np.where(np.asarray(pl[:3]) >= 0, hi, lo)
            m &= pv @ np.asarray(pl[:3], np.float64) + pl[3] >= 0
        return m

    def _draw_v(self, p, V, part=None, water=False, rows=None, dirs=None):
        """_draw for the rows of V (or the given rows): water far → near; in one call when the chunks share a
        buffer (_draw_cmds), else the old way chunk by chunk."""
        T, idx, o = V
        if rows is None:
            rows = idx
            if water:
                rows = rows[T["wn"][rows] > 0]
                dd = o[rows, 0] ** 2 + o[rows, 2] ** 2
                rows = rows[np.argsort(-dd, kind="stable")]
            elif part == "op":
                rows = rows[T["nop"][rows] > 0]
            elif part == "cut":
                rows = rows[T["n"][rows] > T["nop"][rows]]
            else:
                rows = rows[T["n"][rows] > 0]
        if not len(rows):
            return 0
        if self._arena is None:
            chs = T["ch"]
            return self._draw(p, [(o[i], chs[i]) for i in rows], water=water, part=part)
        return self._draw_cmds(T, rows, o, part, water, dirs)

    def _draw_cmds(self, T, rows, o, part, water, dirs=None):
        """(12/12) the draw commands of these rows built at once (numpy), drawn in one call."""
        m = len(rows)
        inst = np.empty((m, 4), np.float32)
        inst[:, :3] = o[rows]
        inst[:, 3] = T["lod"][rows]
        r_all = np.arange(m)
        if water:
            a = np.zeros(m, np.int64)
            b = T["wn"][rows]
            base = T["wbase"][rows]
            k_row, k_a, k_b = r_all, a, b
        else:
            n, nop = T["n"][rows], T["nop"][rows]
            if part == "op":
                first, cnt = np.zeros(m, np.int64), nop
            elif part == "cut":
                first, cnt = nop, n - nop
            else:
                first, cnt = np.zeros(m, np.int64), n
            base = T["vbase"][rows]
            facing = part is not None and self.face_cull
            has = T["ord"][rows] & facing
            # chunks drawn whole (no facings known, or all of it)
            w_rows = r_all[~has]
            parts_r, parts_a, parts_b, parts_k = [w_rows], [first[~has]], [first[~has] + cnt[~has]], \
                [np.zeros(len(w_rows), np.int64)]
            if has.any():
                hr = r_all[has]
                oo = o[rows[hr]]
                cx, cy, cz = -oo[:, 0], -oo[:, 1], -oo[:, 2]
                lo, hi = T["lo"][rows[hr]], T["hi"][rows[hr]]
                e = 0.05
                if dirs is not None:        # (12/12) the facings given (the shadows: those turned to the sun)
                    vis = np.broadcast_to(np.asarray(dirs, bool), (len(hr), 7))
                else:
                    vis = np.stack([cx > lo[:, 0] - e, cx < hi[:, 1] + e, cy > lo[:, 2] - e, cy < hi[:, 3] + e,
                                    cz > lo[:, 4] - e, cz < hi[:, 5] + e, np.ones(len(hr), bool)], 1)
                b0 = 0 if part == "op" else 7
                offs = T["offs"][rows[hr]]
                fa, fb = offs[:, b0:b0 + 7], offs[:, b0 + 1:b0 + 8]
                ok = vis & (fb > fa)
                ri, ki = np.nonzero(ok)
                parts_r.append(hr[ri])
                parts_a.append(fa[ri, ki])
                parts_b.append(fb[ri, ki])
                parts_k.append(ki + 1)
            k_row = np.concatenate(parts_r)
            k_a = np.concatenate(parts_a)
            k_b = np.concatenate(parts_b)
            kk = np.concatenate(parts_k)
            order = np.lexsort((kk, k_row))       # chunk by chunk (near → far), facings in order
            k_row, k_a, k_b = k_row[order], k_a[order], k_b[order]
        sel = k_b > k_a
        k_row, k_a, k_b = k_row[sel], k_a[sel], k_b[sel]
        if not len(k_row):
            return 0
        cmds = np.empty((len(k_row), 5), np.uint32)
        cmds[:, 0] = 6 * (k_b - k_a)
        cmds[:, 1] = 1
        cmds[:, 2] = 6 * k_a
        cmds[:, 3] = (base[k_row] if water else base[k_row]).astype(np.int64)
        cmds[:, 4] = k_row
        ok = base[k_row] >= 0
        if not ok.all():
            cmds = cmds[ok]
        return self._mdi_draw(cmds, inst, int((k_b - k_a)[ok].sum()))

    def _mdi_draw(self, cb, ib, nf, arena=None, fn=None):
        """cb: the commands (n × 5 uint32), ib: each draw's chunk (n_inst × 4 float32); arena / fn: the shader
        pack's shared buffer and its MDI function (default: SSA's)."""
        f = self.f
        A = self._arena if arena is None else arena
        if not len(cb):
            return 0
        A.inst.bind()
        A.inst.allocate(ib.tobytes(), ib.nbytes)
        A.inst.release()
        A.ind.bind()
        A.ind.allocate(cb.tobytes(), cb.nbytes)
        A.ind.release()
        f.glBindBuffer(0x8F3F, A.ind.bufferId())              # GL_DRAW_INDIRECT_BUFFER
        A.vao.bind()
        (self._mdi if fn is None else fn)(GL_TRIANGLES, GL_UNSIGNED_INT, None, len(cb), 20)
        A.vao.release()
        f.glBindBuffer(0x8F3F, 0)
        return nf

    def _draw(self, p, items, water=False, part=None):
        """(27/11) the chunks' draws with the uniform locations looked up once (not by name per chunk).
        (11/12) returns the faces drawn; part: "op" the opaque faces of detailed chunks, "cut" the others (and all
        of the distant terrain's), None all."""
        if not items:
            return 0
        if self._arena is not None:
            return self._draw_mdi(items, water, part)
        f = self.f
        loc_lod, loc_off = p.uniformLocation("u_lod"), p.uniformLocation("u_offset")
        last = None
        vao = None
        nf = 0
        mde = self._mde if self.face_cull else None
        for o, ch in items:
            first = 0
            if water:
                n = ch.wn
            elif part == "op":
                n = ch.nop
            elif part == "cut":
                n, first = ch.n - ch.nop, ch.nop
            else:
                n = ch.n
            if n <= 0:
                continue
            runs = None
            if part is not None and ch.ord is not None and self.face_cull:
                runs = self._facing_runs(ch, o, 0 if part == "op" else 7)
                if not runs:
                    continue
            if ch.lod != last:
                p.setUniformValue1f(loc_lod, float(ch.lod))
                last = ch.lod
            p.setUniformValue(loc_off, float(o[0]), float(o[1]), float(o[2]))
            vao = ch.wvao if water else ch.vao
            vao.bind()
            if runs is None:
                nf += n
                f.glDrawElements(GL_TRIANGLES, n * 6, GL_UNSIGNED_INT, _vp(first * 24))
            elif len(runs) == 1 or mde is None:
                for a, b in runs:
                    nf += b - a
                    f.glDrawElements(GL_TRIANGLES, (b - a) * 6, GL_UNSIGNED_INT, _vp(a * 24))
            else:
                import ctypes as ct
                k = len(runs)
                cnt = (ct.c_int * k)(*[(b - a) * 6 for a, b in runs])
                off = (ct.c_void_p * k)(*[a * 24 for a, b in runs])
                nf += sum(b - a for a, b in runs)
                mde(GL_TRIANGLES, cnt, GL_UNSIGNED_INT, off, k)
        if vao is not None:
            vao.release()
        return nf

    def _draw_mdi(self, items, water=False, part=None):
        """(12/12) _draw's chunks in one call: per chunk its ranges (the facings seen), its offset and level as the
        draw's attribute — no uniform, no binding, no call per chunk."""
        cmds = []
        inst = []
        nf = 0
        cull = self.face_cull
        for o, ch in items:
            base = ch.wbase if water else ch.vbase
            if base is None:
                continue
            first = 0
            if water:
                n = ch.wn
            elif part == "op":
                n = ch.nop
            elif part == "cut":
                n, first = ch.n - ch.nop, ch.nop
            else:
                n = ch.n
            if n <= 0:
                continue
            if part is not None and ch.ord is not None and cull:
                runs = self._facing_runs(ch, o, 0 if part == "op" else 7)
                if not runs:
                    continue
            else:
                runs = ((first, first + n),)
            i = len(inst)
            inst.append((o[0], o[1], o[2], ch.lod))
            for a, b in runs:
                nf += b - a
                cmds.append((6 * (b - a), 1, 6 * a, base, i))
        if not cmds:
            return 0
        f = self.f
        A = self._arena
        ib = np.asarray(inst, np.float32)
        cb = np.asarray(cmds, np.uint32)
        A.inst.bind()
        A.inst.allocate(ib.tobytes(), ib.nbytes)
        A.inst.release()
        A.ind.bind()
        A.ind.allocate(cb.tobytes(), cb.nbytes)
        A.ind.release()
        f.glBindBuffer(0x8F3F, A.ind.bufferId())              # GL_DRAW_INDIRECT_BUFFER
        A.vao.bind()
        self._mdi(GL_TRIANGLES, GL_UNSIGNED_INT, None, len(cmds), 20)
        A.vao.release()
        f.glBindBuffer(0x8F3F, 0)
        return nf

    def _facing_runs(self, ch, o, base):
        """(12/12) the ranges of faces (merged) whose facing the camera can see in this chunk: a face looking +x at
        x = p is seen from x > p — per facing, its planes' lowest / highest coordinate decide (o: chunk − camera)."""
        offs, lo, hi = ch.ord, ch.bmin, ch.bmax
        cx, cy, cz = -o[0], -o[1], -o[2]
        e = 0.05
        vis = (cx > lo[0] - e, cx < hi[1] + e, cy > lo[2] - e, cy < hi[3] + e, cz > lo[4] - e, cz < hi[5] + e, True)
        runs = []
        for k in range(7):
            a, b = int(offs[base + k]), int(offs[base + k + 1])
            if b <= a or not vis[k]:
                continue
            if runs and runs[-1][1] == a:
                runs[-1][1] = b
            else:
                runs.append([a, b])
        return runs

    def _paint_fast(self, W, H, w, h, t_cpu):
        """(12/12) the Fast rendering, like the game's: straight into the screen (or a small 8-bit image enlarged when
        the render scale is below 100 %), each shader tone mapping its own pixels — no HDR image, post pass, FXAA,
        shadows, volumetric clouds or copy of the screen for the water (see-through water, blended)."""
        f = self.f
        if not hasattr(self, "p_terrain_fast"):
            self.p_terrain_fast = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS_FAST)
            self.p_terrain_fast_op = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS_FAST_OPAQUE)
            self.p_sky_fast = self._prog(SH.QUAD_VS, SH.SKY_FS_FAST)
            self.p_water_fast = self._prog(SH.WATER_VS, SH.WATER_FS_FAST)
        self._faces = 0
        self._tmon_begin()
        t = time.time() - self._t0
        sun = self._sun()
        light_dir = sun if sun[1] > -0.05 else -sun
        sun_col, amb_sky, amb_ground, fog, fog_sun, day = self._lighting(sun)
        if sun[1] <= -0.05:
            sun_col = np.array([0.35, 0.42, 0.6]) * 0.22
        near, far = 0.1, self.far * 1.6 + 200.0
        proj = perspective(self.fov, w / h, near, far)
        vp = proj @ look_dir(self.forward())
        exposure = float(self.exposure * (1.0 + 1.4 * (1.0 - day)))
        # the sky and the fog's colours, once per frame (small panoramas)
        f.glDisable(GL_DEPTH_TEST)
        for fb, p, extra in ((self.lut, self.p_lut, None), (self.foglut, self.p_foglut, sun_col)):
            fb.bind()
            f.glViewport(0, 0, 192, 96)
            p.bind()
            self._common(p, t, sun, day)
            if extra is not None:
                p.setUniformValue("u_sun_col", QVector3D(*extra))
            self.quad_vao.bind()
            f.glDrawArrays(GL_TRIANGLES, 0, 3)
            self.quad_vao.release()
            p.release()
            fb.release()
        for unit, tex in ((5, self.lut.texture()), (8, self.foglut.texture())):
            f.glActiveTexture(GL_TEXTURE0 + unit)
            f.glBindTexture(GL_TEXTURE_2D, tex)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2801, 0x2601)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2800, 0x2601)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2802, 0x2901)
            f.glTexParameteri(GL_TEXTURE_2D, 0x2803, 0x812F)
        f.glActiveTexture(GL_TEXTURE0)
        self._tstamp("sky")
        self._tstamp("shadows")
        self._svs = [np.eye(4) * 0.0 + translate((1e6, 1e6, 1e6))] * 3
        small = (w, h) != (W, H)
        if small:
            fs = getattr(self, "fbo_fast", None)
            if fs is None or (fs.width(), fs.height()) != (w, h):
                ff = QOpenGLFramebufferObjectFormat()
                ff.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
                ff.setInternalTextureFormat(0x8058)                # GL_RGBA8
                self.fbo_fast = fs = QOpenGLFramebufferObject(QSize(w, h), ff)
            fs.bind()
        else:
            f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
        f.glViewport(0, 0, w, h)
        f.glClearColor(0, 0, 0, 1)
        f.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        f.glEnable(GL_DEPTH_TEST)
        f.glDepthFunc(GL_LEQUAL)
        f.glEnable(GL_CULL_FACE)
        f.glCullFace(GL_BACK)

        def finish(p):
            p.setUniformValue1f("u_exposure", exposure)
            p.setUniformValue1f("u_contrast", float(self.contrast))
            p.setUniformValue1f("u_saturation", float(self.saturation))
            p.setUniformValue("u_screen", QVector2D(w, h))

        def terrain_prog(p):
            p.bind()
            self._common(p, t, light_dir, day)
            finish(p)
            p.setUniformValue("u_vp", _qm(vp))
            p.setUniformValue1i("u_ncasc", 0)
            p.setUniformValue("u_cam", QVector3D(*self.cam))
            p.setUniformValue1f("u_wind", float(self.wind))
            p.setUniformValue("u_sun_col", QVector3D(*sun_col))
            p.setUniformValue("u_amb_sky", QVector3D(*amb_sky))
            p.setUniformValue("u_amb_ground", QVector3D(*amb_ground))
            self._fog_uniforms(p)
            p.setUniformValue1f("u_far", float(self.far))
            p.setUniformValue1i("u_foglut", 8)
            f.glActiveTexture(GL_TEXTURE0)
            self.tex.bind(0)
            p.setUniformValue1i("u_tex", 0)
            f.glActiveTexture(GL_TEXTURE0 + 4)
            self._mask_tex.bind(4)
            p.setUniformValue1i("u_mask", 4)
            p.setUniformValue("u_mask_org", QVector2D(*self.mask_org))
            f.glActiveTexture(GL_TEXTURE0)
        planes = self._frustum(vp)
        V = self._visible(planes, bool(self.underground))          # (12/12) chosen at once
        self.frame_stats["visible"] = len(V[1])
        p = self.p_terrain_fast_op
        terrain_prog(p)
        n_terrain = self._draw_v(p, V, part="op")
        p.release()
        p = self.p_terrain_fast
        terrain_prog(p)
        n_terrain += self._draw_v(p, V, part="cut")
        p.release()
        # the sky behind
        f.glDisable(GL_CULL_FACE)
        p = self.p_sky_fast
        p.bind()
        self._common(p, t, sun, day)
        finish(p)
        p.setUniformValue("u_inv_vp", _qm(np.linalg.inv(vp)))
        p.setUniformValue("u_cam", QVector3D(*self.cam))
        p.setUniformValue1f("u_clouds", 0.0)
        p.setUniformValue("u_suncol_c", QVector3D(*(sun_col * 0.55 + 0.02)))
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()
        self._tstamp("terrain")
        # the water, see-through, far to near
        n_water = 0
        if (V[0]["wn"][V[1]] > 0).any():
            f.glEnable(GL_BLEND)
            f.glBlendFunc(0x0302, 0x0303)                      # SRC_ALPHA, ONE_MINUS_SRC_ALPHA
            f.glDepthMask(False)
            p = self.p_water_fast
            p.bind()
            self._common(p, t, light_dir, day)
            finish(p)
            p.setUniformValue("u_vp", _qm(vp))
            p.setUniformValue1i("u_ncasc", 0)
            p.setUniformValue("u_cam", QVector3D(*self.cam))
            p.setUniformValue1f("u_wind", float(self.wind))
            p.setUniformValue("u_sun_col", QVector3D(*sun_col))
            self._fog_uniforms(p)
            p.setUniformValue1f("u_far", float(self.far))
            p.setUniformValue1i("u_foglut", 8)
            f.glActiveTexture(GL_TEXTURE0 + 4)
            self._mask_tex.bind(4)
            p.setUniformValue1i("u_mask", 4)
            p.setUniformValue("u_mask_org", QVector2D(*self.mask_org))
            f.glActiveTexture(GL_TEXTURE0)
            n_water = self._draw_v(p, V, water=True)               # far → near
            p.release()
            f.glDepthMask(True)
            f.glBlendFunc(1, 0)
            f.glDisable(GL_BLEND)
        self._tstamp("water")
        self._tstamp("clouds")
        if small:
            # the small image enlarged into the window: FSR 1 (12/12), else filtered
            self.fbo_fast.release()
            if self.fsr:
                self._fsr(self.fbo_fast.texture(), w, h, W, H)
            else:
                f.glBindFramebuffer(GL_READ_FRAMEBUFFER, self.fbo_fast.handle())
                f.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, self.defaultFramebufferObject())
                f.glBlitFramebuffer(0, 0, w, h, 0, 0, W, H, GL_COLOR_BUFFER_BIT, 0x2601)
            f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
        self._tstamp("post")
        self._frames += 1
        self._frame_ts.append(time.perf_counter())
        st = self.frame_stats
        st["cpu"] = (time.perf_counter() - t_cpu) * 1000.0
        st["faces"] = (0, n_terrain, n_water)
        st["size"] = (w, h, W, H)
        st["under"] = bool(self.underground)

    def _fsr(self, tex, w, h, W, H, sharp=0.2):
        """(12/12) AMD FidelityFX Super Resolution 1: the w × h image (tone mapped) enlarged to the window, its edges
        kept (EASU), then sharpened (RCAS, sharp: stops, 0 the sharpest) — into the window's own framebuffer."""
        f = self.f
        if self._p_easu is None:
            self._p_easu = self._prog(SH.QUAD_VS, SH.FSR_EASU_FS)
            self._p_rcas = self._prog(SH.QUAD_VS, SH.FSR_RCAS_FS)
        up = self._fbo_up
        if up is None or (up.width(), up.height()) != (W, H):
            ff = QOpenGLFramebufferObjectFormat()
            ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
            ff.setInternalTextureFormat(0x8058)                 # GL_RGBA8
            self._fbo_up = up = QOpenGLFramebufferObject(QSize(W, H), ff)
        f.glDisable(GL_DEPTH_TEST)
        f.glDisable(GL_BLEND)
        up.bind()
        f.glViewport(0, 0, W, H)
        p = self._p_easu
        p.bind()
        f.glActiveTexture(GL_TEXTURE0)
        f.glBindTexture(GL_TEXTURE_2D, tex)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2801, 0x2601)        # linear (the taps fall on texel centres)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2800, 0x2601)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2802, 0x812F)
        f.glTexParameteri(GL_TEXTURE_2D, 0x2803, 0x812F)
        p.setUniformValue1i("u_src", 0)
        sx, sy = w / W, h / H
        p.setUniformValue(p.uniformLocation("u_con0"), QVector4D(sx, sy, 0.5 * sx - 0.5, 0.5 * sy - 0.5))
        p.setUniformValue(p.uniformLocation("u_con1"), QVector4D(1.0 / w, 1.0 / h, 1.0 / w, -1.0 / h))
        p.setUniformValue(p.uniformLocation("u_con2"), QVector4D(-1.0 / w, 2.0 / h, 1.0 / w, 2.0 / h))
        p.setUniformValue(p.uniformLocation("u_con3"), QVector4D(0.0, 4.0 / h, 0.0, 0.0))
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        p.release()
        up.release()
        f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
        f.glViewport(0, 0, W, H)
        p = self._p_rcas
        p.bind()
        f.glBindTexture(GL_TEXTURE_2D, up.texture())
        p.setUniformValue1i("u_src", 0)
        p.setUniformValue1f("u_sharp", float(2.0 ** -sharp))
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()

    def _shadow_uniforms(self, p):
        f = self.f
        for i in range(3):
            p.setUniformValue(f"u_shadow_vp[{i}]", _qm(self._svs[i]))
        units = (1, 6, 7)
        for i in range(3):
            f.glActiveTexture(GL_TEXTURE0 + units[i])
            t = self.shadows[min(i, len(self.shadows) - 1)][0]
            t.bind(units[i])
            p.setUniformValue1i(f"u_shadow{i}", units[i])
        f.glActiveTexture(GL_TEXTURE0)
        p.setUniformValue1i("u_ncasc", len(self.CASCADES[self.shadow_q]))
        p.setUniformValue("u_sbias", QVector3D(*self._sbias))
        p.setUniformValue("u_stexel", QVector3D(*self._stexel))

    def _fog_uniforms(self, p):
        p.setUniformValue1f("u_fog_density", float(0.0011 * self.fog))
        p.setUniformValue1f("u_fog_base", 64.0)
        p.setUniformValue1f("u_fog_falloff", 70.0)
        # (12/12) the Fast rendering's fog: one colour per frame (the game's), the one at the centre of the view
        fw = self.forward()
        el = math.asin(max(-1.0, min(1.0, float(fw[1]))))
        p.setUniformValue(p.uniformLocation("u_fog_uv"),
                          QVector2D(math.atan2(float(fw[2]), float(fw[0])) / (2.0 * math.pi) + 0.5,
                                    0.5 + 0.5 * math.copysign(math.sqrt(abs(el) / (math.pi * 0.5)), el)))

    def _common(self, p, t, sun, day):
        p.setUniformValue1i("u_skylut", 5)
        p.setUniformValue("u_sun", QVector3D(*sun))
        p.setUniformValue1f("u_time", float(t))
        p.setUniformValue1f("u_day", float(day))

    @staticmethod
    def _frustum(m):
        pl = []
        for i in range(3):
            for s in (1, -1):
                v = m[3] + s * m[i]
                pl.append(v / np.linalg.norm(v[:3]))
        return pl

    @staticmethod
    def _in_frustum(planes, o, size=16):
        lo = np.array([o[0], -64.0 - 0.0, o[2]])
        hi = np.array([o[0] + size, 320.0, o[2] + size])
        lo[1] = -64 + o[1]
        hi[1] = 320 + o[1]
        for pl in planes:
            px = hi[0] if pl[0] >= 0 else lo[0]
            py = hi[1] if pl[1] >= 0 else lo[1]
            pz = hi[2] if pl[2] >= 0 else lo[2]
            if pl[0] * px + pl[1] * py + pl[2] * pz + pl[3] < 0:
                return False
        return True

    # ── input ───────────────────────────────────────────────────────────────
    # ── (12/12) a window, not a widget: what View3DWindow and the controls used of the widget ───────────────────────
    def setFocus(self):
        b = self.box
        if b is not None:
            b.setFocus()
        self.requestActivate()

    def setMouseTracking(self, on):
        pass                          # a window always gets the mouse's moves

    def grabMouse(self):
        self.setMouseGrabEnabled(True)

    def releaseMouse(self):
        self.setMouseGrabEnabled(False)

    def grabFramebuffer(self):
        """The 3D image without the overlays (F2), drawn now: a window's buffer is not kept after it is shown."""
        if not self.ok or self.f is None:
            return super().grabFramebuffer()
        self.makeCurrent()
        self._no_hud = True
        try:
            self.paintGL()
            self.f.glFinish()
            img = super().grabFramebuffer()
        finally:
            self._no_hud = False
        return img

    # ── (12/12) the overlays (view3d_hud.HudHost's cards), as textures over the image ─────────────────────────────
    def _draw_hud(self):
        host = self.hud_host
        if host is None:
            return
        layers = host.layers()
        if not layers and not self._hud:
            return
        f = self.f
        if self._hud_prog is None:
            self._hud_prog = self._prog(SH.HUD_VS, SH.HUD_FS)
            self._hud_vao = QOpenGLVertexArrayObject(self)
            self._hud_vao.create()
        keep = set()
        dpr = self.devicePixelRatioF()
        W, H = max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))
        f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
        f.glViewport(0, 0, W, H)
        f.glDisable(GL_DEPTH_TEST)
        f.glDisable(GL_CULL_FACE)
        f.glDisable(0x0C11)                                   # GL_SCISSOR_TEST
        f.glColorMask(True, True, True, True)
        f.glEnable(GL_BLEND)
        f.glBlendFuncSeparate(0x0302, 0x0303, 0, 1)           # over the image; the window's alpha untouched
        p = self._hud_prog
        p.bind()
        p.setUniformValue1i("u_tex", 0)
        f.glActiveTexture(GL_TEXTURE0)
        self._hud_vao.bind()
        for key, x, y, img, ver, alpha in layers:
            keep.add(key)
            e = self._hud.get(key)
            if e is None or e[1] != ver:
                if e is not None:
                    e[0].destroy()
                t = QOpenGLTexture(img, QOpenGLTexture.MipMapGeneration.DontGenerateMipMaps)
                t.setMinificationFilter(QOpenGLTexture.Filter.Linear)
                t.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
                t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
                r = max(1e-3, float(img.devicePixelRatio()))
                e = self._hud[key] = (t, ver, img.width() / r, img.height() / r)
            t, _v, lw, lh = e
            iw, ih = max(1, round(lw * dpr)), max(1, round(lh * dpr))
            # the card's place in device pixels (its image is made at this window's scale)
            px, py = round(x * dpr), round(y * dpr)
            p.setUniformValue(p.uniformLocation("u_rect"),
                              QVector4D(px / W * 2.0 - 1.0, 1.0 - (py + ih) / H * 2.0, iw / W * 2.0, ih / H * 2.0))
            p.setUniformValue1f("u_alpha", float(alpha))
            t.bind(0)
            f.glDrawArrays(GL_TRIANGLES, 0, 6)
        self._hud_vao.release()
        p.release()
        f.glDisable(GL_BLEND)
        for k in [k for k in self._hud if k not in keep]:
            self._hud.pop(k)[0].destroy()

    def _held(self, action):
        k = self._keys
        return bool(k & self.binds.get(action, set())) or any(int(x) in k for x in _EXTRA.get(action, ()))

    def refresh_rate(self):
        """(11/12) the screen's refresh rate (Hz) of the window, 60 when unknown."""
        try:
            scr = self.screen()
            r = float(scr.refreshRate()) if scr is not None else 0.0
            return r if r >= 20.0 else 60.0
        except Exception:
            return 60.0

    def _swap_driven(self):
        """(11/12) frames chained to the screen: Unlimited, or a limit at least the screen's rate with VSync — each
        frame starts as soon as the previous one is shown (VSync: the screen's own pace, exactly)."""
        return self.max_fps <= 0 or (self.vsync and self.max_fps >= self.refresh_rate() - 0.5)

    def _swapped(self):
        now = time.perf_counter()                   # (q509) F3: the end of paintGL → the swap done
        p1 = getattr(self, "_pt1", None)
        if self.details and p1 is not None:
            oa = self._out_acc
            oa["swap"] = oa.get("swap", 0.0) + now - p1
        self._pt1 = None
        self._sw_t = now
        if self._swap_driven():
            self._frame_step(time.perf_counter())

    def _frame_step(self, now):
        self._req_t = now
        if self.isVisible():
            self.update()
        else:
            # hidden: no image, the camera still follows the keys
            dt = min(now - self._last, 0.25)
            self._last = now
            self._fly(dt)

    def _tick(self):
        now = time.perf_counter()
        if self._swap_driven():
            # (11/12) the frames follow the swaps (_swapped); this only starts the chain again when it stalls
            # (hidden, the first frame)
            if now - self._req_t > 0.1:
                self._frame_step(now)
        else:
            # (27/11) frames at the chosen rate (max_fps) from a 1 ms precise timer
            if now >= self._next_frame:
                step = 1.0 / self.max_fps
                self._next_frame = max(self._next_frame + step, now - step)
                self._frame_step(now)
        if now - self._fps_t > 1.0:
            self.fps_changed.emit(self._frames / (now - self._fps_t))
            self._frames, self._fps_t = 0, now

    def _sync_keys(self):
        """(04/12) a key Qt still thinks is down but the keyboard has released is let go (Windows: with several keys
        pressed together and the wheel, a release could come flagged as an auto-repeat, or not at all — the camera
        then kept flying one way until the key was pressed again)."""
        if not self._keys or not _GAKS:
            return
        for k in list(self._keys):
            vk = self._vk.get(k)
            if vk and not (_GAKS(vk) & 0x8000):
                self._keys.discard(k)

    def _fly(self, dt):
        """(27/11) the game's creative flight: forward / sideways along the ground (the view's pitch apart, unless
        fly_pitch), Space / Shift up and down, sprint × sprint_mul; with smooth, speed eases in and out."""
        self._sync_keys()
        if dt <= 0.0:
            return
        y = math.radians(self.yaw)
        if self.fly_pitch:
            fw = self.forward()
        else:
            fw = np.array([math.cos(y), 0.0, math.sin(y)])
        right = np.array([-math.sin(y), 0.0, math.cos(y)])
        mv = np.zeros(3)
        if self._held("forward"):
            mv += fw
        if self._held("back"):
            mv -= fw
        if self._held("left"):
            mv -= right
        if self._held("right"):
            mv += right
        n = np.linalg.norm(mv)
        if n > 1e-6:
            mv /= n
        up = (1.0 if self._held("up") else 0.0) - (1.0 if self._held("down") else 0.0)
        sp = self.speed * (self.sprint_mul if self._held("sprint") else 1.0)
        target = mv * sp
        target[1] += up * sp * 0.75
        if self.smooth:
            a = 1.0 - math.exp(-dt * (9.0 if n > 1e-6 or up else 6.0))
            self.vel += (target - self.vel) * a
            if np.linalg.norm(self.vel) < 0.02 and not n and not up:
                self.vel[:] = 0.0
        else:
            self.vel = target
        if np.any(self.vel):
            self.cam = self.cam + self.vel * dt
            self.moved.emit()

    def keyPressEvent(self, e):
        if e.isAutoRepeat():
            return                     # (27/11) Windows repeats press AND release while a key is held
        if e.key() == Qt.Key.Key_Escape:
            self.release_mouse()
            self.escaped.emit()               # (27/11) the window opens Settings, like the game's pause menu
            return
        self._keys.add(int(e.key()))
        try:
            self._vk[int(e.key())] = int(e.nativeVirtualKey())
        except Exception:
            pass

    def keyReleaseEvent(self, e):
        if e.isAutoRepeat():
            return
        self._keys.discard(int(e.key()))

    def focusOutEvent(self, e):
        self._keys.clear()
        self.release_mouse()
        super().focusOutEvent(e)

    # mouse: captured like the game (click, Esc to give it back) or dragged
    def _center(self):
        return self.mapToGlobal(QPoint(self.width() // 2, self.height() // 2))

    def capture_mouse(self):
        if self._captured:
            return
        self._captured = True
        self.setFocus()
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setMouseTracking(True)
        self.grabMouse()
        QCursor.setPos(self._center())
        self.capture_changed.emit(True)

    def release_mouse(self):
        if not self._captured:
            return
        self._captured = False
        self.releaseMouse()
        self.setMouseTracking(False)
        self.unsetCursor()
        self.capture_changed.emit(False)

    def _look(self, dx, dy):
        k = 0.15 * self.sensitivity
        self.yaw += dx * k
        self.pitch = max(-89.9, min(89.9, self.pitch + (dy if self.invert_y else -dy) * k))

    def mousePressEvent(self, e):
        self.setFocus()
        if self.mouse_mode == "capture":
            if e.button() == Qt.MouseButton.LeftButton:
                self.capture_mouse()
            return
        self._drag = e.position()

    def mouseMoveEvent(self, e):
        if self._captured:
            c = self._center()
            d = e.globalPosition() - c.toPointF()
            if d.x() or d.y():
                self._look(d.x(), d.y())
                QCursor.setPos(c)
            return
        if self._drag is None:
            return
        d = e.position() - self._drag
        self._drag = e.position()
        self._look(d.x(), d.y())

    def mouseReleaseEvent(self, e):
        self._drag = None

    def wheelEvent(self, e):
        k = 1.25 if e.angleDelta().y() > 0 else 1 / 1.25
        self.speed = max(1.0, min(2000.0, self.speed * k))
        self.speed_changed.emit(self.speed)
