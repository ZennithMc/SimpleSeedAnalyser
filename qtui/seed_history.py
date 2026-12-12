"""Seed history (q444): the last 100 seeds loaded in SSA (the world seed: typed,
dice, Paste seed, library, Seedcracking, a clicked result…), with the version
and the world type they were seen with, newest first. A seed seen again goes
back to the top instead of being listed twice. Saved in the data folder
(seed_history.json); Tools → « Seed history… » lists them.
"""
from __future__ import annotations

import json
import os
import time

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QVBoxLayout)

MAX = 100


def _path() -> str:
    import ssa_paths
    return os.path.join(ssa_paths.data_dir(), "seed_history.json")


class SeedHistory(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.items: list[dict] = []          # {"seed", "version", "large", "t"}, newest first
        self._timer = None
        try:
            with open(_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            for it in data.get("seeds", [])[:MAX]:
                self.items.append({"seed": int(it["seed"]), "version": str(it.get("version", "")),
                                   "large": bool(it.get("large", False)), "t": float(it.get("t", 0))})
        except FileNotFoundError:
            pass
        except Exception as e:                       # a broken file must not stop SSA
            print(f"[seed history] could not read {_path()}: {e}")

    def add(self, seed, version, large):
        seed = int(seed)
        top = self.items[0] if self.items else None
        if top and top["seed"] == seed and top["version"] == version and top["large"] == bool(large):
            return
        self.items = [it for it in self.items if it["seed"] != seed]
        self.items.insert(0, {"seed": seed, "version": str(version), "large": bool(large),
                              "t": time.time()})
        del self.items[MAX:]
        self.changed.emit()
        self._later()

    def clear(self):
        self.items = []
        self.changed.emit()
        self.save()

    def _later(self):
        """Written 2 s after the last change (arrowing through results loads a
        seed per key press)."""
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setSingleShot(True)
            self._timer.timeout.connect(self.save)
        self._timer.start(2000)

    def save(self):
        if self._timer is not None:
            self._timer.stop()
        try:
            p = _path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "seeds": self.items}, f, indent=1)
            os.replace(tmp, p)                       # never a half-written file
        except Exception as e:
            print(f"[seed history] could not save: {e}")


_HIST = None


def history() -> SeedHistory:
    global _HIST
    if _HIST is None:
        _HIST = SeedHistory()
    return _HIST


def track(world):
    """Records the world seed every time it changes (not the random seed SSA
    starts with: the seed restored from the last session comes as a change)."""
    h = history()
    world.changed.connect(lambda: h.add(world.seed, world.version_name, world.large_biomes))


class SeedHistoryDialog(QDialog):
    """Tools → Seed history: load / copy a seed seen before."""

    def __init__(self, world, on_load=None, parent=None):
        super().__init__(parent)
        from . import brand
        self._brand = brand
        self.world = world
        self.on_load = on_load
        self.setWindowTitle("Seed history")
        self.setMinimumSize(460, 520)
        lay = QVBoxLayout(self); lay.setContentsMargins(20, 18, 20, 16); lay.setSpacing(8)
        t = QLabel("Seed history"); t.setObjectName("PageTitle"); lay.addWidget(t)
        b = QLabel(f"The last {MAX} seeds loaded in SSA, newest first. Double-click: open it on the map.")
        b.setObjectName("Body"); b.setWordWrap(True); lay.addWidget(b)
        self.list = QListWidget(); self.list.setIconSize(QSize(28, 28))
        self.list.itemDoubleClicked.connect(lambda _it: self._load())
        self.list.currentRowChanged.connect(lambda _r: self._sync_buttons())
        lay.addWidget(self.list, 1)
        r = QHBoxLayout()
        self.clear_b = QPushButton("Clear history…"); self.clear_b.setProperty("kind", "ghost")
        self.clear_b.clicked.connect(self._clear)
        r.addWidget(self.clear_b); r.addStretch(1)
        self.copy_b = QPushButton("Copy seed"); self.copy_b.setProperty("kind", "ghost")
        self.copy_b.clicked.connect(self._copy)
        close_b = QPushButton("Close"); close_b.setProperty("kind", "ghost"); close_b.clicked.connect(self.reject)
        self.load_b = QPushButton("Load"); self.load_b.setDefault(True); self.load_b.clicked.connect(self._load)
        for w in (self.copy_b, close_b, self.load_b):
            r.addWidget(w)
        lay.addLayout(r)
        self._fill()
        history().changed.connect(self._fill)

    def _fill(self):
        self.list.clear()
        for it in history().items:
            when = time.strftime("%d/%m/%Y %H:%M", time.localtime(it["t"])) if it["t"] else ""
            extra = "  ·  Large biomes" if it["large"] else ""
            li = QListWidgetItem(QIcon(self._brand.sigil(it["seed"], 28)),
                                 f"{it['seed']}\n{it['version']}{extra}  ·  {when}")
            li.setData(Qt.ItemDataRole.UserRole, it)
            self.list.addItem(li)
        if self.list.count():
            self.list.setCurrentRow(0)
        self._sync_buttons()

    def _cur(self):
        li = self.list.currentItem()
        return li.data(Qt.ItemDataRole.UserRole) if li is not None else None

    def _sync_buttons(self):
        on = self._cur() is not None
        self.load_b.setEnabled(on); self.copy_b.setEnabled(on)
        self.clear_b.setEnabled(bool(history().items))

    def _copy(self):
        it = self._cur()
        if it:
            QGuiApplication.clipboard().setText(str(it["seed"]))

    def _load(self):
        it = self._cur()
        if not it:
            return
        from .world import VERSION_NAMES
        ver = it["version"] if it["version"] in VERSION_NAMES else None
        self.world.set(seed=it["seed"], version_name=ver, large_biomes=it["large"])
        if self.on_load:
            self.on_load()
        self.accept()

    def _clear(self):
        if QMessageBox.question(self, "Seed history", "Forget the whole seed history?") \
                == QMessageBox.StandardButton.Yes:
            history().clear()
