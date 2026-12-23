"""
(q506) What else runs in SSA's process while the 3D view draws — for F3 + F4.

* CPU time of every Python thread (its own counters: GetThreadTimes on Windows,
  /proc/self/task on Linux) and of the whole process (the rest = native threads:
  C engine, CUDA, Qt, drivers), as a share of one core over the last interval;
* where each busy Python thread is (its innermost frame);
* the GIL wait: how long the drawing thread waits to get Python back after
  handing it over (time.sleep(0)). A Python thread that keeps running makes it
  wait up to the switch interval (5 ms) — time the frame loses « outside the frame ».

Cheap: a handful of system calls per sample, taken at most every 0.5 s and only
while the detailed F3 is shown.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time

_NT = os.name == "nt"


def _win():
    import ctypes as ct
    from ctypes import wintypes as wt
    k32 = ct.WinDLL("kernel32", use_last_error=True)
    k32.OpenThread.restype = wt.HANDLE
    k32.OpenThread.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.GetThreadTimes.argtypes = [wt.HANDLE] + [ct.POINTER(wt.FILETIME)] * 4
    k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ct.POINTER(wt.FILETIME)] * 4
    k32.GetCurrentProcess.restype = wt.HANDLE
    k32.CloseHandle.argtypes = [wt.HANDLE]
    return ct, wt, k32


_W = None


def _ft(f):
    return ((f.dwHighDateTime << 32) | f.dwLowDateTime) / 1e7


def _thread_cpu(tid):
    """CPU seconds (user + kernel) of the thread tid of this process, or None."""
    global _W
    if _NT:
        try:
            if _W is None:
                _W = _win()
            ct, wt, k32 = _W
            h = k32.OpenThread(0x0800, False, int(tid))         # THREAD_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                a, b, k, u = (wt.FILETIME() for _ in range(4))
                if not k32.GetThreadTimes(h, ct.byref(a), ct.byref(b), ct.byref(k), ct.byref(u)):
                    return None
                return _ft(k) + _ft(u)
            finally:
                k32.CloseHandle(h)
        except Exception:
            return None
    try:
        with open(f"/proc/self/task/{int(tid)}/stat") as fh:
            f = fh.read().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
    except Exception:
        return None


def _process_cpu():
    global _W
    if _NT:
        try:
            if _W is None:
                _W = _win()
            ct, wt, k32 = _W
            a, b, k, u = (wt.FILETIME() for _ in range(4))
            if k32.GetProcessTimes(k32.GetCurrentProcess(), ct.byref(a), ct.byref(b), ct.byref(k), ct.byref(u)):
                return _ft(k) + _ft(u)
            return None
        except Exception:
            return None
    try:
        t = os.times()
        return t.user + t.system
    except Exception:
        return None


_FRAME = re.compile(r'^\s+File "(.*)", line (\S+) in (.*?)\s*$')
_HEAD = re.compile(r'^(?:Current thread|Thread) (0x[0-9a-fA-F]+)')


class _Stacks:
    """(q508) The Python stacks of the threads as TEXT (faulthandler.dump_traceback into a
    file of its own). sys._current_frames() kept the frames — and their locals — alive:
    a painting function's QPainter / QImage could then be destroyed later, from another
    thread and in any order (« QPaintDevice: Cannot destroy paint device that is being
    painted », SSA crashed, 20/12). The text keeps nothing alive."""

    def __init__(self):
        import tempfile
        self.f = tempfile.TemporaryFile()

    def read(self, only=None):
        """{thread ident: [(file, line, function), innermost first]} (only: that ident)."""
        import faulthandler
        f = self.f
        f.seek(0)
        f.truncate()
        faulthandler.dump_traceback(f, all_threads=True)
        f.flush()
        f.seek(0)
        out, cur = {}, None
        for ln in f.read().decode("utf-8", "replace").splitlines():
            m = _HEAD.match(ln)
            if m:
                cur = int(m.group(1), 16)
                if only is not None and cur != only:
                    cur = None
                else:
                    out[cur] = []
                continue
            if cur is None:
                continue
            m = _FRAME.match(ln)
            if m:
                out[cur].append((m.group(1), m.group(2), m.group(3)))
        return out


def _ssa_own(fn):
    base = os.path.basename(fn)
    return "site-packages" not in fn and "lib" + os.sep + "python" not in fn.lower() \
        and "lib/python" not in fn.lower() and not fn.startswith("<frozen") \
        and not base.startswith(("threading", "queue", "selectors", "_base", "thread.py"))


def _where(stack):
    """file:function:line of a thread's innermost SSA frame (or its innermost one)."""
    for fn, line, func in stack or ():
        if _ssa_own(fn):
            return f"{os.path.basename(fn)}:{func}:{line}"
    if stack:
        return f"{os.path.basename(stack[0][0])}:{stack[0][2]}"
    return "?"


def _ssa_frame(stack):
    """file:function ← caller of the innermost SSA frame of a stack."""
    stack = stack or []
    for i, (fn, _line, func) in enumerate(stack):
        if _ssa_own(fn):
            up = stack[i + 1][2] if i + 1 < len(stack) else ""
            return f"{os.path.basename(fn)}:{func}" + (f" ← {up}" if up else "")
    return "?"


class _MainSampler:
    """(q507) Where the drawing (main) thread spends its time: its stack read every
    `step` seconds by a small thread (as text, see _Stacks). A sample in ssa_qt.py:main
    (app.exec) = inside Qt's own C++ (events, painting of other windows, the swap) or idle."""

    def __init__(self, step=0.01):
        self.step = step
        self.main = threading.main_thread().ident
        self.counts = {}
        self.n = 0
        self.alive = time.monotonic()
        self.lock = threading.Lock()
        self.th = threading.Thread(target=self._run, name="ssa-f3-sampler", daemon=True)
        self.th.start()

    def _run(self):
        st = _Stacks()
        while time.monotonic() - self.alive < 3.0:      # stops when F3 + F4 is closed
            time.sleep(self.step)
            try:
                k = _ssa_frame(st.read(self.main).get(self.main))
            except Exception:
                k = "?"
            with self.lock:
                self.counts[k] = self.counts.get(k, 0) + 1
                self.n += 1

    def take(self):
        self.alive = time.monotonic()
        with self.lock:
            c, n = self.counts, self.n
            self.counts, self.n = {}, 0
        return c, n


def _who(o):
    """A short name for an event's receiver: its class, its objectName, its parent's class."""
    try:
        n = type(o).__name__
        if n in ("QObject", "QWidget", "QWindow"):          # a C++ class PySide does not know: its real name
            try:
                n = o.metaObject().className()
            except Exception:
                pass
        on = o.objectName()
        if on:
            n += f"({on})"
        par = o.parent()
        if par is not None and type(o).__name__ in ("QTimer", "QWidgetWindow", "QWindow", "QObject", "QWidget",
                                                    "QPropertyAnimation", "QVariantAnimation", "_Bus", "QLabel"):
            n += f" in {type(par).__name__}" + (f"({par.objectName()})" if par.objectName() else "")
        return n
    except Exception:
        return "?"


def _animations():
    """(q511) The animations running in SSA's windows (a finished one is deleted): what keeps a
    window drawing again and again."""
    try:
        from PySide6.QtCore import QAbstractAnimation
        from PySide6.QtWidgets import QApplication
        seen = {}
        for tl in QApplication.topLevelWidgets():
            for a in tl.findChildren(QAbstractAnimation):
                if a.state() != QAbstractAnimation.State.Running:
                    continue
                par = a.parent()
                tgt = getattr(a, "targetObject", lambda: None)()
                who = _who(tgt if tgt is not None else par)
                k = f"{type(tl).__name__} › {type(a).__name__} on {who}" + \
                    (f" ({a.duration()} ms" + (", loops" if a.loopCount() != 1 else "") + ")")
                seen[k] = seen.get(k, 0) + 1
        if not seen:
            return "animations  none running"
        top = sorted(seen.items(), key=lambda kv: -kv[1])[:5]
        return f"animations  {sum(seen.values())} running: " + " · ".join(
            k + (f" ×{n}" if n > 1 else "") for k, n in top)
    except Exception as e:
        return f"animations  ({type(e).__name__}: {e})"


class _EventCount:
    """(q510) What the whole application handles per second while F3 + F4 is shown: paints
    (widgets drawn again), timers, queued signals from threads (MetaCall), by receiver — the
    other windows of SSA run on the drawing thread too. Removes itself 3 s after the last read."""

    KINDS = {12: "paint", 1: "timer", 43: "queued", 77: "update"}

    def __init__(self):
        from PySide6.QtCore import QObject, QCoreApplication

        cnt = self

        class _F(QObject):
            def eventFilter(self, o, e):
                try:
                    k = cnt.KINDS.get(int(e.type().value))
                except Exception:
                    k = None
                if k is not None:
                    if k == "paint":                    # by window: the 3D one, or another of SSA
                        try:
                            win = o.window()
                            wn = type(win).__name__
                            mod = type(win).__module__ or ""
                        except Exception:
                            wn, mod = "?", ""
                        k = "paint3d" if wn in ("View3DWindow", "HudHost") or mod.startswith("qtui.view3d") else "paint"
                        w = _who(o) if k == "paint3d" else f"{wn} › {_who(o)}"
                    else:
                        w = _who(o)
                    d = cnt.c.setdefault(k, {})
                    d[w] = d.get(w, 0) + 1
                if time.monotonic() - cnt.alive > 3.0 and not cnt.removed:
                    cnt.removed = True
                    try:
                        QCoreApplication.instance().removeEventFilter(self)
                    except Exception:
                        pass
                return False
        self.c = {}
        self.t = time.monotonic()
        self.alive = self.t
        self.removed = False
        self.f = _F()
        QCoreApplication.instance().installEventFilter(self.f)

    def take(self):
        now = time.monotonic()
        self.alive = now
        c, dt = self.c, max(1e-3, now - self.t)
        self.c, self.t = {}, now
        return c, dt


class ThreadProbe:
    """Call sample() at most every `every` seconds; lines() gives the last result."""

    def __init__(self, every=0.5):
        self.every = every
        self._t = None
        self._last = {}               # native id -> cpu seconds
        self._proc = None
        self._lines = ["threads  measuring…"]
        self._gil = []                # (time, ms) of the last GIL waits
        self._ms = None               # main-thread sampler
        self._st = None               # stacks as text

    def gil_probe(self):
        """From the drawing thread: hand Python over and time getting it back."""
        t0 = time.perf_counter()
        time.sleep(0)
        ms = (time.perf_counter() - t0) * 1000.0
        now = time.monotonic()
        self._gil.append((now, ms))
        self._gil = [g for g in self._gil if now - g[0] < 3.0][-40:]

    def sample(self):
        now = time.monotonic()
        if self._t is not None and now - self._t < self.every:
            return self._lines
        self.gil_probe()
        ths = {t.native_id: t for t in threading.enumerate() if getattr(t, "native_id", None)}
        cur = {tid: _thread_cpu(tid) for tid in ths}
        proc = _process_cpu()
        try:
            if self._st is None:
                self._st = _Stacks()
            stacks = self._st.read()
        except Exception:
            stacks = {}
        if self._t is None:
            self._t, self._last, self._proc = now, cur, proc
            return self._lines
        dt = max(1e-3, now - self._t)
        rows, py_sum = [], 0.0
        for tid, c in cur.items():
            p = self._last.get(tid)
            if c is None or p is None:
                continue
            pct = max(0.0, (c - p) / dt * 100.0)
            py_sum += pct
            t = ths[tid]
            rows.append((pct, t.name, _where(stacks.get(t.ident))))
        rows.sort(key=lambda r: -r[0])
        tot = None if (proc is None or self._proc is None) else max(0.0, (proc - self._proc) / dt * 100.0)
        self._t, self._last, self._proc = now, cur, proc
        cores = os.cpu_count() or 1
        L = []
        head = (f"process CPU {tot:.0f} % of a core ({tot / cores:.1f} % of the {cores})"
                if tot is not None else "process CPU ?")
        nat = f" · native threads (C engine, CUDA, Qt, driver) {max(0.0, tot - py_sum):.0f} %" \
            if tot is not None else ""
        L.append(f"threads  {head} · Python threads {py_sum:.0f} %{nat}")
        busy = [r for r in rows if r[0] >= 2.0][:6]
        if busy:
            L.append("busy  " + " · ".join(f"{n} {p:.0f} % ({w})" for p, n, w in busy))
        else:
            L.append("busy  no Python thread above 2 % of a core")
        g = [m for _t, m in self._gil]
        sw = sys.getswitchinterval() * 1000.0
        gil = (f"GIL wait  last {g[-1]:.2f} ms · max {max(g):.2f} ms (3 s)" if g else "GIL wait  ?") + \
            f" · switch interval {sw:.0f} ms" + \
            ("  ← another Python thread keeps running" if g and max(g) > 1.0 else "")
        L.append(gil)
        try:
            if self._ms is None or not self._ms.th.is_alive():
                self._ms = _MainSampler()
            c, n = self._ms.take()
            if n:
                top = sorted(c.items(), key=lambda kv: -kv[1])[:6]
                L.append(f"main thread ({n} samples)  " +
                         " · ".join(f"{k} {v * 100.0 / n:.0f} %" for k, v in top))
        except Exception as e:
            L.append(f"main thread  ({type(e).__name__}: {e})")
        try:                                       # (q510) the events of the whole application
            if getattr(self, "_ev", None) is None or self._ev.removed:
                self._ev = _EventCount()
            c, edt = self._ev.take()
            labels = {"paint3d": "paints/s 3D window", "paint": "paints/s other windows",
                      "update": "updates/s", "timer": "timers/s", "queued": "queued signals/s"}
            for k in ("paint3d", "paint", "update", "timer", "queued"):
                d = c.get(k) or {}
                tot = sum(d.values())
                top = sorted(d.items(), key=lambda kv: -kv[1])[:5]
                L.append(f"{labels[k]}  {tot / edt:.0f}" + (": " + " · ".join(f"{w} {v / edt:.0f}" for w, v in top)
                                                            if top else ""))
            L.append(_animations())
        except Exception as e:
            L.append(f"events  ({type(e).__name__}: {e})")
        names = {}
        for t in ths.values():
            k = re.sub(r"[_-]?\d+(_\d+)?$", "", t.name) or t.name
            names[k] = names.get(k, 0) + 1
        L.append(f"python threads  {len(ths)}: " +
                 ", ".join(f"{k}" + (f" ×{n}" if n > 1 else "") for k, n in sorted(names.items(), key=lambda x: -x[1])))
        self._lines = L
        return L
