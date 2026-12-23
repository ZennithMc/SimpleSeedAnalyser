"""(18/12) Diagnostic: SimpleSeedAnalyser with a watchdog that records what the
program is doing whenever the window stops responding.

    py tools/stall_probe.py

SSA starts as usual. Whenever its window does not respond for more than
STALL_MS, the stacks of every thread are written to stall_report.txt (in the
SSA folder), sampled every SAMPLE_MS while the stall lasts. Nothing in SSA is
changed: this file only starts it, with a heartbeat on the window's event loop.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

STALL_MS = 300          # the window counts as stuck beyond this
SAMPLE_MS = 100         # stacks sampled this often during a stall
BEAT_MS = 20            # heartbeat of the event loop
MAX_STALLS = 300        # the report stops growing after that many

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPORT = os.path.join(ROOT, "stall_report.txt")

_last_beat = [time.monotonic()]
_running = [True]


def _stack_of(frame, limit=40):
    lines = traceback.format_stack(frame, limit=limit)
    return "".join(lines)


def _thread_names():
    return {t.ident: t.name for t in threading.enumerate()}


def _watchdog():
    main_id = threading.main_thread().ident
    n_stalls = 0
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(f"SSA stall report — started {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"stall = window unresponsive > {STALL_MS} ms; stacks sampled every {SAMPLE_MS} ms\n"
                f"python {sys.version.split()[0]}\n\n")
        f.flush()
        while _running[0]:
            time.sleep(BEAT_MS / 1000.0)
            gap = time.monotonic() - _last_beat[0]
            if gap * 1000.0 < STALL_MS:
                continue
            # a stall: sample until the heartbeat comes back
            n_stalls += 1
            if n_stalls > MAX_STALLS:
                continue
            t_start = time.monotonic() - gap
            samples = {}                 # main-thread stack -> count
            others_first = None
            while _running[0] and (time.monotonic() - _last_beat[0]) * 1000.0 >= STALL_MS:
                frames = sys._current_frames()
                fr = frames.get(main_id)
                st = _stack_of(fr) if fr is not None else "(no Python frame: inside C/C++ code)\n"
                samples[st] = samples.get(st, 0) + 1
                if others_first is None:
                    names = _thread_names()
                    parts = []
                    for tid, tfr in frames.items():
                        if tid == main_id or tid == threading.get_ident():
                            continue
                        parts.append(f"--- thread {names.get(tid, tid)} ---\n{_stack_of(tfr, 12)}")
                    others_first = "".join(parts)
                time.sleep(SAMPLE_MS / 1000.0)
            dur = time.monotonic() - t_start
            f.write(f"===== stall #{n_stalls} at {time.strftime('%H:%M:%S')}: {dur * 1000:.0f} ms "
                    f"({sum(samples.values())} samples) =====\n")
            for st, k in sorted(samples.items(), key=lambda x: -x[1]):
                f.write(f"--- main thread, {k} sample(s) ---\n{st}")
            if others_first:
                f.write("--- other threads (first sample) ---\n" + others_first)
            f.write("\n")
            f.flush()


def main():
    sys.path.insert(0, ROOT)
    os.chdir(ROOT)
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    original_exec = QApplication.exec

    def exec_with_heartbeat(*a, **k):     # (app.exec() or QApplication.exec(): static in PySide6)
        t = QTimer()
        t.setInterval(BEAT_MS)

        def beat():
            _last_beat[0] = time.monotonic()
        t.timeout.connect(beat)
        t.start()
        _last_beat[0] = time.monotonic()
        threading.Thread(target=_watchdog, name="stall-watchdog", daemon=True).start()
        print(f"[stall_probe] watching the window; report: {REPORT}", flush=True)
        try:
            return original_exec()
        finally:
            _running[0] = False
            t.stop()

    QApplication.exec = staticmethod(exec_with_heartbeat)
    import ssa_qt
    return ssa_qt.main()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
