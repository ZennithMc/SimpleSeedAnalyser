"""qtui/view3d_gl.py — (21/11) the 3D view's OpenGL renderer (QOpenGLWidget, GL 3.3 core):
shadow map → terrain (HDR) → sky → water (refraction / reflection) → tone mapping.

Chunks arrive as vertex arrays (world3d_mesh.VERT, 4 vertices per quad) with add_chunk(); the camera flies like
Minecraft's creative flight (27/11: keys from View3DGL.binds, click = mouse look until Esc, wheel = speed)."""
import collections
import math
import time

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal, QSize, QPoint
from PySide6.QtGui import QSurfaceFormat, QMatrix4x4, QVector3D, QVector2D, QCursor
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
                              QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture, QOpenGLVertexArrayObject,
                              QOpenGLVersionFunctionsFactory, QOpenGLVersionProfile)
from PySide6.QtOpenGLWidgets import QOpenGLWidget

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
STRIDE = 36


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
                 "pvao", "pvbo", "pn", "pwvao", "pwvbo", "pwn")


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


class View3DGL(QOpenGLWidget):
    fps_changed = Signal(float)
    moved = Signal()
    speed_changed = Signal(float)         # (27/11) the wheel changed the flying speed
    capture_changed = Signal(bool)        # the mouse is (not) held for looking around
    escaped = Signal()                    # Esc: the window opens its Settings

    def __init__(self, parent=None, pack_path=None):
        super().__init__(parent)
        # (27/11) a shader pack (qtui/view3d_pack.py) needs a compatibility context (gl_Vertex, gl_ModelView…)
        self.pack_path = pack_path
        self.pack_r = None
        fmt = QSurfaceFormat()
        if pack_path:
            fmt.setVersion(4, 5)
            fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
        else:
            fmt.setVersion(3, 3)
            fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setDepthBufferSize(24)
        fmt.setSamples(0)
        self.setFormat(fmt)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(False)
        self.f = None
        self.ok = False
        self.error = ""
        self.chunks = {}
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
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1)

    # ── public ──────────────────────────────────────────────────────────────
    def add_chunk(self, key, origin, solid, water, size=16, lod=0, mask=True, replaces=()):
        """lod: 0 a detailed chunk, 1 the far terrain from the real blocks, 2 the coarse height tiles. The mask
        hides the far terrain under detailed chunks and the coarse tiles under both (mask=False: not; a list of
        (origin, size, lod): those). replaces: keys dropped when this one is on the GPU (a group of chunks merged
        into one draw; it takes over their marks)."""
        if mask is True:
            mask = [(origin, size, int(lod))] if int(lod) < 2 else []
        elif not mask:
            mask = []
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
        self._pending.append((key, origin, solid, water, size, int(lod), list(mask), tuple(replaces), pk))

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
            self.p_terrain = self._prog(SH.TERRAIN_VS, SH.TERRAIN_FS)
            self.p_water = self._prog(SH.WATER_VS, SH.WATER_FS)
            self.p_shadow = self._prog(SH.SHADOW_VS, SH.SHADOW_FS)
            self.p_sky = self._prog(SH.QUAD_VS, SH.SKY_FS)
            self.p_post = self._prog(SH.QUAD_VS, SH.POST_FS)
            self.p_lut = self._prog(SH.QUAD_VS, SH.LUT_FS)
            self.p_fxaa = self._prog(SH.QUAD_VS, SH.FXAA_FS)
            self.p_cloud = self._prog(SH.QUAD_VS, SH.CLOUD_FS)
            ff = QOpenGLFramebufferObjectFormat()
            ff.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
            ff.setInternalTextureFormat(GL_RGBA16F)
            self.lut = QOpenGLFramebufferObject(QSize(192, 96), ff)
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
            if self.pack_path:
                t_p = time.perf_counter()
                self._init_pack()
                self._t_init_pack = time.perf_counter() - t_p
            self.ok = True
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.error = str(e)
            self.ok = False

    def _init_pack(self):
        try:
            import shaderpack
            from qtui.view3d_pack import PackRenderer
            r = PackRenderer(shaderpack.load(self.pack_path))
            if r.init(self):
                self.pack_r = r
            else:
                self.error = r.error
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.error = f"shader pack: {e}"
            self.pack_r = None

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
        for c in self.chunks.values():           # the VAOs keep the IBO binding: rebind
            for vao in (c.vao, c.wvao):
                if vao is not None:
                    vao.bind()
                    self.ibo.bind()
                    vao.release()

    # (26/11) cascaded shadow maps: half sizes (blocks) per quality
    CASCADES = {0: (), 1: (128.0,), 2: (48.0, 220.0), 3: (40.0, 150.0, 600.0), 4: (40.0, 150.0, 600.0)}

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
            t.setMaximumAnisotropy(16.0)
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
        for loc, size, typ, norm, off in ((0, 3, GL_FLOAT, False, 0), (1, 2, GL_FLOAT, False, 12),
                                          (2, 2, GL_UNSIGNED_SHORT, False, 20), (3, 4, GL_UNSIGNED_BYTE, True, 24),
                                          (4, 4, GL_BYTE, True, 28), (5, 4, GL_UNSIGNED_BYTE, True, 32)):
            f.glEnableVertexAttribArray(loc)
            f.glVertexAttribPointer(loc, size, typ, 1 if norm else 0, STRIDE, _vp(off))
        self.ibo.bind()
        vao.release()
        vbo.release()
        return vao, vbo

    def _flush(self):
        for k in self._drop:
            c = self.chunks.pop(k, None)
            if c is not None:
                if c.marks:
                    self._mask_dirty = True           # its part of the mask goes with it
                for o in (c.vao, c.vbo, c.wvao, c.wvbo, c.pvao, c.pvbo, c.pwvao, c.pwvbo):
                    if o is not None:
                        o.destroy()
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
            key, origin, solid, water, size, lod, mask, repl, pk = item
            marks = list(mask)
            for m in mask:
                self._mark(*m)
            for rk in repl:
                c = self.chunks.pop(rk, None)
                if c is not None:
                    marks += c.marks or []
                    for o in (c.vao, c.vbo, c.wvao, c.wvbo, c.pvao, c.pvbo, c.pwvao, c.pwvbo):
                        if o is not None:
                            o.destroy()
            old = self.chunks.pop(key, None)
            if old is not None:
                for o in (old.vao, old.vbo, old.wvao, old.wvbo, old.pvao, old.pvbo, old.pwvao, old.pwvbo):
                    if o is not None:
                        o.destroy()
            c = _Chunk()
            c.key, c.origin = key, np.asarray(origin, np.float64)
            c.size, c.lod = size, lod
            c.marks = marks
            self._ensure_ibo(max(len(solid), len(water)) // 4 + 1)
            c.vao = c.vbo = c.wvao = c.wvbo = None
            c.pvao = c.pvbo = c.pwvao = c.pwvbo = None
            c.pn = c.pwn = 0
            if pk is not None and self.pack_r is not None:
                ps, pw = pk
                c.n, c.wn = 0, 0
                c.pn, c.pwn = len(ps) // 4, len(pw) // 4
                self._ensure_ibo(max(len(ps), len(pw)) // 4 + 1)
                if c.pn:
                    c.pvao, c.pvbo = self._pvao_for(ps)
                if c.pwn:
                    c.pwvao, c.pwvbo = self._pvao_for(pw)
                self.chunks[key] = c
                continue
            c.n = len(solid) // 4
            c.wn = len(water) // 4
            if c.n:
                c.vao, c.vbo = self._vao_for(solid)
            if c.wn:
                c.wvao, c.wvbo = self._vao_for(water)
            self.chunks[key] = c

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
        if not self.ok:
            return
        f = self.f
        self._flush()
        self._upload_textures()
        self._upload_mask()
        dpr = self.devicePixelRatioF()
        w, h = max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))
        if self.pack_r is not None:
            # (27/11) the shader pack draws the whole frame
            self.pack_r.mask_tex = self._mask_tex
            self.pack_r.render(self, w, h, self.defaultFramebufferObject())
            self._frames += 1
            return
        if self.fbo is None or self._fbo_size != (w, h):
            self._make_fbos(w, h)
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
        f.glEnable(GL_DEPTH_TEST)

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
        for ci, S in enumerate(casc):
            # (27/11) the outer cascades every 2nd / 4th frame (staggered), moved with the camera between
            every = (1, 2, 4)[ci]
            old = cache[ci]
            Z = max(400.0, S * 1.5)
            texel = 2 * S / self.shadow_size
            self._sbias[ci] = 2.0 * texel / (2 * Z)
            self._stexel[ci] = 1.0 / self.shadow_size
            if (old is not None and (self._frame_no + ci) % every and np.allclose(old[1], light_dir, atol=1e-4)
                    and np.linalg.norm(self.cam - old[2]) < S * 0.25):
                svs.append(old[0] @ translate(self.cam - old[2]))
                continue
            c = self.cam + fwd * S * (0.45 if ci == 0 else 0.6)
            cl = lv[:3, :3] @ c
            cl = np.floor(cl / texel) * texel
            center_rel = lv[:3, :3].T @ cl - self.cam
            sv = ortho(-S, S, -S, S, -Z, Z) @ lv @ translate(-center_rel)
            svs.append(sv)
            cache[ci] = (sv, np.array(light_dir), self.cam.copy())
            fb = self.shadows[ci][1]
            fb.bind()
            f.glViewport(0, 0, self.shadow_size, self.shadow_size)
            f.glClear(GL_DEPTH_BUFFER_BIT)
            p.setUniformValue("u_vp", _qm(sv))
            reach = S * 1.8
            items = []
            for ch in self.chunks.values():
                if ch.n == 0 or ch.lod == 2:
                    continue
                if ch.lod == 1 and ci == 0 and len(casc) > 1:
                    continue                    # the far terrain is under the detailed chunks there
                o = ch.origin - self.cam
                hs = ch.size / 2
                if abs(o[0] + hs - center_rel[0]) > reach + hs or abs(o[2] + hs - center_rel[2]) > reach + hs:
                    continue
                items.append((o, ch))
            self._draw(p, items)
            fb.release()
        p.release()
        f.glDisable(GL_POLYGON_OFFSET_FILL)
        while len(svs) < 3:
            svs.append(np.eye(4) * 0.0 + translate((1e6, 1e6, 1e6)))
        self._svs = svs

        # terrain
        self.fbo.bind()
        f.glViewport(0, 0, w, h)
        f.glClearColor(0, 0, 0, 1)
        f.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        f.glEnable(GL_CULL_FACE)
        f.glCullFace(GL_BACK)
        planes = self._frustum(vp)
        p = self.p_terrain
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
        f.glActiveTexture(GL_TEXTURE0)
        self.tex.bind(0)
        p.setUniformValue1i("u_tex", 0)
        f.glActiveTexture(GL_TEXTURE0 + 4)
        self._mask_tex.bind(4)
        p.setUniformValue1i("u_mask", 4)
        p.setUniformValue("u_mask_org", QVector2D(*self.mask_org))
        visible = []
        for ch in self.chunks.values():
            o = ch.origin - self.cam
            hs = ch.size / 2
            if math.hypot(o[0] + hs, o[2] + hs) > self.far + ch.size:
                continue
            if not self._in_frustum(planes, o, ch.size):
                continue
            visible.append((o, ch))
        self._draw(p, [e for e in visible if e[1].n])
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

        # water: the scene so far copied, then the surfaces
        if any(ch.wn for _, ch in visible):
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
            visible.sort(key=lambda e: -(e[0][0] ** 2 + e[0][2] ** 2))
            self._draw(p, [e for e in visible if e[1].wn], water=True)
            p.release()
            f.glActiveTexture(GL_TEXTURE0)

        # (27/11) the clouds over the scene, before the tone mapping (in front of the mountains, from above too)
        if self.clouds > 0.0:
            f.glBindFramebuffer(GL_READ_FRAMEBUFFER, self.fbo.handle())
            f.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, self.fbo2.handle())
            f.glBlitFramebuffer(0, 0, w, h, 0, 0, w, h, GL_DEPTH_BUFFER_BIT, GL_NEAREST)
            self.fbo.bind()
            f.glViewport(0, 0, w, h)
            f.glDisable(GL_DEPTH_TEST)
            f.glDisable(GL_CULL_FACE)
            f.glEnable(GL_BLEND)
            f.glBlendFunc(1, 0x0302)                  # ONE, SRC_ALPHA: colour + scene × transmittance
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
            self.depth2.bind(3)
            p.setUniformValue1i("u_depth", 3)
            f.glActiveTexture(GL_TEXTURE0)
            self.quad_vao.bind()
            f.glDrawArrays(GL_TRIANGLES, 0, 3)
            self.quad_vao.release()
            p.release()
            f.glBlendFunc(1, 0)                       # back to the default: Qt composes the widget with it
            f.glDisable(GL_BLEND)
            f.glEnable(GL_DEPTH_TEST)
        self.fbo.release()

        # tone mapping (+ SSAO) into the widget, or into an image for FXAA
        if self.fxaa:
            self.fbo_ldr.bind()
        else:
            f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
        f.glViewport(0, 0, w, h)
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
        p.setUniformValue1i("u_hdr", 0)
        p.setUniformValue1f("u_exposure", float(self.exposure * (1.0 + 1.4 * (1.0 - day))))
        p.setUniformValue1f("u_bloom", 1.0 if self.bloom else 0.0)
        p.setUniformValue1f("u_contrast", float(self.contrast))
        p.setUniformValue1f("u_saturation", float(self.saturation))
        self.quad_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        self.quad_vao.release()
        p.release()
        if self.fxaa:
            self.fbo_ldr.release()
            f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
            f.glViewport(0, 0, w, h)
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
        self._frames += 1

    def _draw(self, p, items, water=False):
        """(27/11) the chunks' draws with the uniform locations looked up once (not by name per chunk)."""
        if not items:
            return
        f = self.f
        loc_lod, loc_off = p.uniformLocation("u_lod"), p.uniformLocation("u_offset")
        last = None
        vao = None
        for o, ch in items:
            if ch.lod != last:
                p.setUniformValue1f(loc_lod, float(ch.lod))
                last = ch.lod
            p.setUniformValue(loc_off, float(o[0]), float(o[1]), float(o[2]))
            vao = ch.wvao if water else ch.vao
            vao.bind()
            f.glDrawElements(GL_TRIANGLES, (ch.wn if water else ch.n) * 6, GL_UNSIGNED_INT, _vp(0))
        vao.release()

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
    def _held(self, action):
        k = self._keys
        return bool(k & self.binds.get(action, set())) or any(int(x) in k for x in _EXTRA.get(action, ()))

    def _tick(self):
        now = time.perf_counter()
        # (27/11) frames at the chosen rate (max_fps; 0 = as fast as possible) from a 1 ms precise timer
        if self.max_fps > 0:
            if now < self._next_frame:
                return
            step = 1.0 / self.max_fps
            self._next_frame = max(self._next_frame + step, now - step)
        dt = min(now - self._last, 0.25)
        self._last = now
        self._fly(dt)
        if self.isVisible():
            self.update()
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
