"""
qtui/version_cover.py — (q524) a tool that starts at a later Minecraft version than the
world shown: its page is covered by a short note, with the two ways out, instead of
controls that could not work.

    VersionCover(page, world, "The Loot Finder", first=19, first_name="1.16")
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import icons, theme


class VersionCover(QWidget):
    openMap = Signal()

    def __init__(self, page, world, tool, first=19, first_name="1.16"):
        super().__init__(page)
        self.page, self.world, self.first = page, world, int(first)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card = QFrame()
        card.setObjectName("Card")
        card.setFixedWidth(460)
        v = QVBoxLayout(card)
        v.setContentsMargins(26, 22, 26, 22)
        v.setSpacing(10)
        self.title = QLabel()
        self.title.setObjectName("PanelTitle")
        self.title.setWordWrap(True)
        self.text = QLabel()
        self.text.setWordWrap(True)
        v.addWidget(self.title)
        v.addWidget(self.text)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.new = QPushButton()
        self.new.setProperty("kind", "primary")
        self.new.clicked.connect(self._newest)
        mp = QPushButton("Open the map")
        icons.bind(mp, "map", 16)
        mp.clicked.connect(self.openMap.emit)
        row.addWidget(self.new)
        row.addWidget(mp)
        row.addStretch(1)
        v.addSpacing(4)
        v.addLayout(row)
        lay.addWidget(card)
        self.tool, self.first_name = tool, first_name
        page.installEventFilter(self)
        world.changed.connect(self.sync)
        self.sync()

    def _newest(self):
        from .world import VERSION_NAMES
        self.world.set(version_name=VERSION_NAMES[-1])

    def sync(self):
        on = int(self.world.mc) < self.first
        if on:
            from .world import VERSION_NAMES, current_exact
            self.title.setText(f"{self.tool} starts at Java {self.first_name}")
            self.text.setText(f"The world shown is Java {current_exact(self.world.version_name)}. "
                              "The map shows its biomes and structures; this tool is not made for it yet.")
            self.new.setText(f"Switch to {VERSION_NAMES[-1]}")
            self.setGeometry(self.page.rect())
            self.raise_()
        self.setVisible(on)

    def eventFilter(self, o, e):
        if o is self.page and e.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest) \
                and self.isVisible():
            self.setGeometry(self.page.rect())
            self.raise_()
        return False

    def paintEvent(self, _e):
        p = QPainter(self)
        c = QColor(theme.BG0 if hasattr(theme, "BG0") else theme.BG1)
        c.setAlpha(225)
        p.fillRect(self.rect(), c)
