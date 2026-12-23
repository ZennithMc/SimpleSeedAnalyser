"""(17/12) Results safety for the Sessions page — ShowMe7 lost his results when a new search started.

- backups: before results are cleared or replaced, the whole session (conditions + results) is written
  to <data dir>/backups/ (in a thread, like the autosave); the newest KEEP_BACKUPS are kept.
- journal: every result found by a search is appended at once to <data dir>/results_journal.txt
  (a header line per search); kept even through a hard crash. Over JOURNAL_MAX it becomes
  results_journal.1.txt (one older file kept).
- RecoverDialog: the backups, newest first; Open puts one back as an unsaved session.
"""
from __future__ import annotations

import os
import re
import threading
import time

KEEP_BACKUPS = 10
JOURNAL_MAX = 100 * 1024 * 1024

_SEP = "__"
_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{6})__(.*?)__(.*)__(\d+)\.session$")


def _data_dir():
    import ssa_paths
    return ssa_paths.data_dir()


def backups_dir():
    p = os.path.join(_data_dir(), "backups")
    os.makedirs(p, exist_ok=True)
    return p


def journal_path():
    return os.path.join(_data_dir(), "results_journal.txt")


def _safe(s, n=40):
    s = re.sub(r"[^\w .,()+-]", "_", str(s or "")).strip()
    s = s.replace(_SEP, "_")
    return (s or "session")[:n]


# ── backups ─────────────────────────────────────────────────────────────────
_threads = []


def write_backup(writer, args, name, n, reason):
    """writer(path, args) writes a session file (SessionsPage._write_args_to). Runs in a thread;
    the newest KEEP_BACKUPS backups are kept. Returns the backup's path."""
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    path = os.path.join(backups_dir(), f"{stamp}{_SEP}{_safe(reason, 24)}{_SEP}{_safe(name)}{_SEP}{int(n)}.session")

    def work():
        try:
            writer(path, args)
            prune()
        except Exception:
            import traceback
            traceback.print_exc()
    t = threading.Thread(target=work, name="ssa-results-backup", daemon=True)
    _threads[:] = [x for x in _threads if x.is_alive()]
    _threads.append(t)
    t.start()
    return path


def join_backups(timeout=30):
    """At close: the backups being written are finished."""
    for t in list(_threads):
        if t.is_alive():
            t.join(timeout)


def list_backups():
    """[(path, when, reason, name, n)], newest first."""
    out = []
    try:
        d = backups_dir()
        names = os.listdir(d)
    except OSError:
        return out
    for f in names:
        m = _NAME_RE.match(f)
        if not m:
            continue
        st, reason, name, n = m.groups()
        when = f"{st[:10]} {st[11:13]}:{st[13:15]}:{st[15:17]}"
        out.append((os.path.join(d, f), when, reason.replace("_", " "), name, int(n)))
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def prune():
    for p, *_ in list_backups()[KEEP_BACKUPS:]:
        try:
            os.remove(p)
        except OSError:
            pass


# ── journal ─────────────────────────────────────────────────────────────────
_jlock = threading.Lock()


def _journal_write(text):
    with _jlock:
        p = journal_path()
        try:
            with open(p, "a", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
            if os.path.getsize(p) > JOURNAL_MAX:
                os.replace(p, os.path.join(os.path.dirname(p), "results_journal.1.txt"))
        except OSError:
            pass


def journal_header(what, name, mc, start, mode):
    _journal_write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} · {what} · {name} · MC {mc} · "
                   f"start {start} · {mode}\n")


def journal_saved_start(old, new, why):
    """(q514) The Saved start moved on by a search: written down, so that it can be found again."""
    _journal_write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} · saved start · {old} → {new} · {why}\n")


def journal_add(rows):
    if rows:
        _journal_write("".join(f"{int(s)}\n" for s, _d in rows))


# ── recovery dialog ─────────────────────────────────────────────────────────
def _fmt_n(n):
    return f"{n:,}".replace(",", " ")


class RecoverDialog:
    """Built on demand (Qt imported here only). .chosen = the backup to open, or None."""

    def __new__(cls, parent=None):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QPushButton, QTreeWidget,
                                       QTreeWidgetItem, QVBoxLayout, QAbstractItemView)

        class _Dlg(QDialog):
            def __init__(self, parent):
                super().__init__(parent)
                self.setWindowTitle("Recover results")
                self.resize(640, 380)
                self.chosen = None
                v = QVBoxLayout(self)
                v.addWidget(QLabel(
                    f"Before results are cleared or replaced, SSA keeps a copy of the session "
                    f"(the last {KEEP_BACKUPS}).\nEvery seed found is also written at once to "
                    f"results_journal.txt, even if SSA crashes."))
                self.tree = QTreeWidget()
                self.tree.setHeaderLabels(["When", "Session", "Results", "Kept because"])
                self.tree.setRootIsDecorated(False)
                self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
                for p, when, reason, name, n in list_backups():
                    it = QTreeWidgetItem([when, name, _fmt_n(n), reason])
                    it.setData(0, 256, p)
                    self.tree.addTopLevelItem(it)
                for c in range(3):
                    self.tree.resizeColumnToContents(c)
                if self.tree.topLevelItemCount():
                    self.tree.setCurrentItem(self.tree.topLevelItem(0))
                self.tree.itemDoubleClicked.connect(lambda *_: self._open())
                v.addWidget(self.tree, 1)
                bb = QDialogButtonBox()
                self.b_open = bb.addButton("Open", QDialogButtonBox.ButtonRole.AcceptRole)
                self.b_open.setEnabled(self.tree.topLevelItemCount() > 0)
                self.b_open.clicked.connect(self._open)
                b_dir = QPushButton("Show the folder")
                b_dir.setToolTip("The folder of these copies")
                b_dir.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(backups_dir())))
                bb.addButton(b_dir, QDialogButtonBox.ButtonRole.ActionRole)
                b_j = QPushButton("Open the journal")
                b_j.setEnabled(os.path.exists(journal_path()))
                b_j.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(journal_path())))
                bb.addButton(b_j, QDialogButtonBox.ButtonRole.ActionRole)
                bb.addButton(QDialogButtonBox.StandardButton.Close)
                bb.rejected.connect(self.reject)
                v.addWidget(bb)

            def _open(self):
                it = self.tree.currentItem()
                if it is not None:
                    self.chosen = (it.data(0, 256), it.text(1))
                    self.accept()

        return _Dlg(parent)
