"""
qtui/biome_area.py — (q517) the size of the biome under a point of the map, and its outline.

BiomeArea counts the patch of one biome that holds a block: every cell reached from it through
cells that share a side, in the same biome, at the height the map reads the biomes at (Layers →
Biomes at). Two scales:
  1:1  every block, one by one, with the biome the game gives that block (its 1:4 cells and the
       zoom that jags their edges) — the exact number of blocks;
  1:4  the game's 4 x 4-block cells — much faster, a little apart from it at the edges.
The world is read by tiles, on several threads, only where the patch goes. The tiles come from
MapEngine._gen_ids: what is counted is what the map shows at that scale.
"""
from __future__ import annotations

import math
import os
import threading
from collections import defaultdict

import numpy as np

import cubiomes_wrap as cw

MC_1_15, MC_1_18 = 18, cw.MC_VERSIONS["Java 1.18"]
N = {1: 256, 4: 128}                    # cells per tile side
MAX_CELLS = 400_000_000                 # a patch larger than this is not counted to its end


def _components(mask):
    """The parts of a tile joined by a side: (labels uint16 of the shape of mask, 0 outside;
    sizes by label). Runs of each row joined to those they touch on the row above."""
    h, w = mask.shape
    if mask.all():
        return np.ones((h, w), np.uint16), np.array([0, h * w], np.int64)
    pad = np.zeros((h, w + 1), np.int8)
    pad[:, :w] = mask
    d = np.diff(np.concatenate(([0], pad.reshape(-1))))
    st, en = np.flatnonzero(d == 1), np.flatnonzero(d == -1)          # [st, en) in rows of w + 1
    lab = np.zeros((h, w), np.uint16)
    n = len(st)
    if not n:
        return lab, np.zeros(1, np.int64)
    j0 = np.searchsorted(en, st + w + 1, "right").tolist()            # runs just below that touch
    j1 = np.searchsorted(st, en + w + 1, "left").tolist()
    par = list(range(n))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a
    for i in range(n):
        for j in range(j0[i], j1[i]):
            a, b = find(i), find(j)
            if a != b:
                par[max(a, b)] = min(a, b)
    _u, ids = np.unique(np.array([find(i) for i in range(n)]), return_inverse=True)
    ids = ids.reshape(-1) + 1
    ln = en - st
    lab[mask] = np.repeat(ids, ln)                                    # (the runs are in row order)
    return lab, np.bincount(ids, weights=ln, minlength=int(ids.max()) + 1).astype(np.int64)


class BiomeArea:
    """One patch: counted by run() (its thread), drawn by paths()."""

    def __init__(self, world_key, by, dim, x, z, scale):
        self.world_key, self.by, self.dim = world_key, by, int(dim)
        self.x, self.z, self.scale = int(x), int(z), int(scale)
        self.n = N[self.scale]
        self.biome = None
        self.cells = 0
        self.box = None                 # cells: x0, z0, x1, z1 (last ones included)
        self.state = "run"              # run / done / big / cancelled / error
        self.error = ""
        self.masks = {}                 # (tx, tz) -> bool tile, once done
        self._levels = {}
        self._tl = threading.local()
        self.cancel = threading.Event()

    @property
    def blocks(self):
        return self.cells * self.scale * self.scale

    @property
    def read_y(self):
        """The height it is read at, in words."""
        if self.dim:
            return "at Y 64"
        if self.world_key[1] < MC_1_18:
            return ""                                             # (the same at every height)
        by = self.by
        return "at the surface" if by[0] == "surface" else f"at Y {by[1]}"

    def size(self):
        x0, z0, x1, z1 = self.box
        return (x1 - x0 + 1) * self.scale, (z1 - z0 + 1) * self.scale

    # ── reading the world ───────────────────────────────────────────────────
    def _lib(self):
        lib = getattr(self._tl, "lib", None)
        if lib is None:
            seed, mc, large = self.world_key
            lib = cw.make_worker_lib()
            lib.setup_and_seed(mc, seed, large_biomes=large, dim=self.dim)
            self._tl.lib = lib
        return lib

    def _ids(self, tx, tz):
        n, s = self.n, self.scale
        gx, gz = tx * n, tz * n
        lib = self._lib()
        mc = self.world_key[1]
        if s == 1 and self.dim == 1 and mc < MC_1_15:             # (q524) one biome per chunk
            c = np.frombuffer(lib.gen_biomes_region(gx >> 4, gz >> 4, n // 16 + 1, n // 16 + 1, 16, y=64),
                              np.int32).reshape(n // 16 + 1, n // 16 + 1)
            ix, iz = (np.arange(gx, gx + n) >> 4) - (gx >> 4), (np.arange(gz, gz + n) >> 4) - (gz >> 4)
            return c[np.ix_(iz, ix)]
        if s == 1 and (self.dim == 1 or (not self.dim and mc < MC_1_18)):
            return self._ids_old(lib, gx, gz, n) if mc < MC_1_15 else self._ids_plane(lib, gx, gz, n)
        from .map_engine import MapEngine
        return MapEngine._gen_ids(lib, self.world_key, self.by, gx, gz, n, s,
                                  lambda: not self.cancel.is_set())

    def _ids_plane(self, lib, gx, gz, n):
        """1.15 – 1.17 (at y 0, as these versions do) and the End: the biomes are flat, only the
        zoom depends on y. Done here, from Minecraft's own steps (BiomeManager): older cubiomes
        libraries had these edges wrong."""
        import hashlib
        import struct
        y = (64 if self.dim else 0) - 2
        qx, qz = (gx - 2) >> 2, (gz - 2) >> 2
        w = n // 4 + 3                                            # 1:4 cells per side
        src = np.frombuffer(lib.gen_biomes_region(qx, qz, w, w, 4), np.int32).reshape(w, w)
        sha = np.uint64(int.from_bytes(hashlib.sha256(struct.pack(
            "<Q", self.world_key[0] & 0xFFFFFFFFFFFFFFFF)).digest()[:8], "little"))
        A, B = np.uint64(6364136223846793005), np.uint64(1442695040888963407)

        def step(s, v):
            return s * (s * A + B) + v
        X = np.broadcast_to(np.arange(qx, qx + w, dtype=np.int64)[None, :], (w, w)).astype(np.uint64)
        Z = np.broadcast_to(np.arange(qz, qz + w, dtype=np.int64)[:, None], (w, w)).astype(np.uint64)
        cells = []
        for k in (0, 1):
            Y = np.full((w, w), (y >> 2) + k, np.int64).astype(np.uint64)
            s = np.full((w, w), sha)
            for v in (X, Y, Z, X, Y, Z):
                s = step(s, v)
            got = []
            for _ in range(3):
                got.append((((s >> np.uint64(24)) & np.uint64(1023)).astype(np.int64) - 512) * 36)
                s = step(s, sha)
            cells.append(got)
        bx, bz = np.arange(gx - 2, gx - 2 + n), np.arange(gz - 2, gz - 2 + n)
        ix, iz = np.meshgrid((bx >> 2) - qx, (bz >> 2) - qz)
        dx, dz = np.meshgrid((bx & 3) * 10240, (bz & 3) * 10240)
        dy = (y & 3) * 10240
        best = out = None
        for i in range(8):                                        # (the order the game tries them in)
            ax, ay, az = i >> 2 & 1, i >> 1 & 1, i & 1
            at = (iz + az, ix + ax)
            cx, cy, cz = cells[ay]
            d = ((cx[at] + dx - 40960 * ax) ** 2 + (cy[at] + dy - 40960 * ay) ** 2
                 + (cz[at] + dz - 40960 * az) ** 2)
            if best is None:
                best, out = d, src[at]
            else:
                m = d < best
                best, out = np.where(m, d, best), np.where(m, src[at], out)
        return out

    @staticmethod
    def _ids_old(lib, gx, gz, n):
        """Before 1.15: the game's last layer (blocks), that the map does not use."""
        import ctypes
        r = cw.Range(1, gx, gz, n, n, 0, 1)
        with lib._lock:
            need = max(int(lib._lib.getMinCacheSize(lib._gen, 1, n, 1, n)), n * n)
            buf = (ctypes.c_int * need)()
            if lib._lib.genBiomes(lib._gen, buf, r):
                raise ValueError("this version has no 1:1 biomes")
            return np.frombuffer(buf, np.int32, n * n).reshape(n, n).copy()

    def _load(self, t):
        if self.cancel.is_set():
            return t, None
        ids = self._ids(*t)
        if ids is None:
            return t, None
        lab, sizes = _components(ids == self.biome)
        return t, (lab.copy() if lab.base is not None else lab, sizes)

    # ── counting ────────────────────────────────────────────────────────────
    def run(self, progress=None):
        try:
            self._run(progress)
        except Exception as ex:                         # noqa: BLE001 — shown on the map
            self.state, self.error = "error", str(ex) or type(ex).__name__
        if self.cancel.is_set() and self.state == "run":
            self.state = "cancelled"

    def _run(self, progress):
        from concurrent.futures import ThreadPoolExecutor
        n, s = self.n, self.scale
        cx, cz = self.x // s, self.z // s
        t0 = (cx // n, cz // n)
        first = self._ids(*t0)
        if first is None:
            return
        self.biome = int(first[cz - t0[1] * n, cx - t0[0] * n])
        tiles, reached = {}, {}
        front = {t0: [(np.array([cz - t0[1] * n]), np.array([cx - t0[0] * n]))]}
        bx = [cx, cz, cx, cz]
        rng = np.arange(n)
        nw = max(1, min(16, (os.cpu_count() or 4) - 2))
        ex = ThreadPoolExecutor(nw)
        try:
            while front and not self.cancel.is_set():
                todo = [t for t in front if t not in tiles]
                for i in range(0, len(todo), nw * 4):
                    for t, got in ex.map(self._load, todo[i:i + nw * 4]):
                        if got is None:
                            return
                        tiles[t] = got
                new = defaultdict(list)
                for t, entries in front.items():
                    lab, sizes = tiles[t]
                    had = reached.setdefault(t, set())
                    found = set()
                    for r, c in entries:
                        found.update(np.unique(lab[r, c]).tolist())
                    found -= had
                    found.discard(0)
                    if not found:
                        continue
                    had |= found
                    self.cells += int(sum(sizes[k] for k in found))
                    m = np.isin(lab, list(found)) if len(sizes) > 2 else lab > 0
                    rows, cols = np.flatnonzero(m.any(1)), np.flatnonzero(m.any(0))
                    bx = [min(bx[0], t[0] * n + int(cols[0])), min(bx[1], t[1] * n + int(rows[0])),
                          max(bx[2], t[0] * n + int(cols[-1])), max(bx[3], t[1] * n + int(rows[-1]))]
                    for (dx, dz), edge, at in (((-1, 0), m[:, 0], n - 1), ((1, 0), m[:, -1], 0),
                                               ((0, -1), m[0], n - 1), ((0, 1), m[-1], 0)):
                        k = rng[edge]
                        if len(k):
                            fix = np.full(len(k), at)
                            new[(t[0] + dx, t[1] + dz)].append((k, fix) if dx else (fix, k))
                front = new
                self.box = tuple(bx)
                if self.cells > MAX_CELLS:
                    self.state = "big"
                    break
                if progress is not None:
                    progress()
        finally:
            ex.shutdown(wait=True, cancel_futures=True)
        if self.cancel.is_set():
            return
        for t, had in reached.items():
            if had:
                lab, sizes = tiles[t]
                self.masks[t] = np.isin(lab, list(had)) if len(had) < len(sizes) - 1 else lab > 0
        if self.state == "run":
            self.state = "done"

    # ── its outline ─────────────────────────────────────────────────────────
    def _cells_at(self, t, lv):
        """The tile's cells lv x lv at once (bool), None when it is not in the patch."""
        m = self.masks.get(t)
        if m is None or lv == 1:
            return m
        k = ("m", t, lv)
        got = self._levels.get(k)
        if got is None:
            q = self.n // lv
            got = self._levels[k] = m.reshape(q, lv, q, lv).mean((1, 3)) >= 0.5
        return got

    def path(self, t, lv):
        """QPainterPath (blocks, from the tile's corner) of the edges of the patch in tile t."""
        k = ("p", t, lv)
        got = self._levels.get(k)
        if got is not None:
            return got
        from PySide6.QtGui import QPainterPath
        m = self._cells_at(t, lv)
        q = m.shape[0]
        g = np.zeros((q + 2, q + 2), bool)
        g[1:-1, 1:-1] = m
        for (dx, dz), dst, src in (((-1, 0), np.s_[1:-1, 0], np.s_[:, -1]), ((1, 0), np.s_[1:-1, -1], np.s_[:, 0]),
                                   ((0, -1), np.s_[0, 1:-1], np.s_[-1, :]), ((0, 1), np.s_[-1, 1:-1], np.s_[0, :])):
            o = self._cells_at((t[0] + dx, t[1] + dz), lv)
            if o is not None:
                g[dst] = o[src]
        inn = g[1:-1, 1:-1]
        u = lv * self.scale
        path = QPainterPath()

        def runs(edge):                 # (row, first, past the last) of each run of a bool grid
            p = np.zeros((edge.shape[0], edge.shape[1] + 2), np.int8)
            p[:, 1:-1] = edge
            d = np.diff(p, axis=1)
            r, a = np.nonzero(d == 1)
            _r, b = np.nonzero(d == -1)
            return zip(r.tolist(), a.tolist(), b.tolist())
        for off, e in ((0, inn & ~g[:-2, 1:-1]), (1, inn & ~g[2:, 1:-1])):
            for r, a, b in runs(e):
                path.moveTo(a * u, (r + off) * u); path.lineTo(b * u, (r + off) * u)
        for off, e in ((0, (inn & ~g[1:-1, :-2]).T), (1, (inn & ~g[1:-1, 2:]).T)):
            for r, a, b in runs(e):
                path.moveTo((r + off) * u, a * u); path.lineTo((r + off) * u, b * u)
        self._levels[k] = path
        return path

    def level(self, bpp):
        """How many cells at once, so that they stay about a pixel wide at least."""
        lv = 1
        while lv < self.n // 8 and lv * self.scale < bpp:
            lv *= 2
        return lv

    def visible(self, x0, z0, x1, z1):
        w = self.n * self.scale
        a, b, c, d = (math.floor(v / w) for v in (x0, z0, x1, z1))
        if (c - a + 1) * (d - b + 1) > len(self.masks):
            return [t for t in self.masks if a <= t[0] <= c and b <= t[1] <= d]
        return [(i, j) for j in range(b, d + 1) for i in range(a, c + 1) if (i, j) in self.masks]
