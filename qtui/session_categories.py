"""
qtui/session_categories.py — (q516) the categories of the session library.

A category = a name, a colour, a picture and the sessions put in it. Kept beside the
sessions, never inside them (like the pictures): library/categories.json

  {"list": [{"id", "name", "color", "open"}], "of": {entry file name: id}, "open0": true}

« of » without an entry = uncategorised. A category's picture is in pictures.json under
"cat-<id>" (gallery, screenshot, sigil), like a session's.
"""
from __future__ import annotations

import json
import os
import uuid

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QDrag, QFont, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from . import icons, theme

MIME_SESSIONS = "application/x-ssa-sessions"
MIME_CATEGORY = "application/x-ssa-session-category"
ROLE = Qt.ItemDataRole.UserRole
NONE = ""                                  # the id of « Uncategorised »


# ── storage ─────────────────────────────────────────────────────────────────
def _file():
    from .session_library import lib_dir
    return os.path.join(lib_dir(), "categories.json")


def load() -> dict:
    d = {}
    try:
        with open(_file(), encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        pass
    except Exception:                       # unreadable: put aside, never written over
        try:
            os.replace(_file(), _file() + f".bad-{uuid.uuid4().hex[:4]}")
        except OSError:
            pass
    if not isinstance(d, dict):
        d = {}
    cats = [c for c in d.get("list") or [] if isinstance(c, dict) and c.get("id") and c.get("name")]
    ids = {c["id"] for c in cats}
    of = {k: v for k, v in (d.get("of") or {}).items() if v in ids}
    return {"list": cats, "of": of, "open0": bool(d.get("open0", True))}


def save(d) -> None:
    tmp = _file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _file())


def categories() -> list:
    return load()["list"]


def category(cid):
    return next((c for c in load()["list"] if c["id"] == cid), None)


def category_of(path) -> str:
    return load()["of"].get(os.path.basename(path or ""), NONE)


def assign(paths, cid) -> None:
    """Puts entries in a category (NONE: out of any)."""
    d = load()
    if cid and not any(c["id"] == cid for c in d["list"]):
        return
    for p in paths:
        b = os.path.basename(p)
        if cid:
            d["of"][b] = cid
        else:
            d["of"].pop(b, None)
    if cid:                                 # what was just put there is seen
        for c in d["list"]:
            if c["id"] == cid:
                c["open"] = True
    else:
        d["open0"] = True
    save(d)


def forget(path) -> None:
    d = load()
    if d["of"].pop(os.path.basename(path), None) is not None:
        save(d)


def create(name=None) -> str:
    from .seed_store import SHELF_COLORS
    d = load()
    used = [c.get("color") for c in d["list"]]
    col = min(SHELF_COLORS, key=lambda c: (used.count(c), SHELF_COLORS.index(c)))
    names = {c["name"].lower() for c in d["list"]}
    base = name or "New category"
    nm, k = base, 2
    while nm.lower() in names:
        nm, k = f"{base} {k}", k + 1
    cid = uuid.uuid4().hex[:8]
    d["list"].append(dict(id=cid, name=nm, color=col, open=True))
    save(d)
    return cid


def update(cid, **kw) -> None:
    d = load()
    if cid == NONE:
        if "open" in kw:
            d["open0"] = bool(kw["open"])
    for c in d["list"]:
        if c["id"] == cid:
            c.update(kw)
    save(d)


def remove(cid) -> None:
    """The category only: its sessions become uncategorised, its picture goes to _trash."""
    from .session_library import drop_picture
    d = load()
    d["list"] = [c for c in d["list"] if c["id"] != cid]
    d["of"] = {k: v for k, v in d["of"].items() if v != cid}
    save(d)
    try:
        drop_picture(pic_key(cid))
    except Exception:                       # noqa: BLE001
        pass


def move(cid, before=None) -> None:
    """Puts the category before another one (None: last)."""
    d = load()
    c = next((x for x in d["list"] if x["id"] == cid), None)
    if c is None or cid == before:
        return
    L = [x for x in d["list"] if x["id"] != cid]
    i = next((k for k, x in enumerate(L) if x["id"] == before), len(L))
    L.insert(i, c)
    d["list"] = L
    save(d)


def pic_key(cid) -> str:
    return f"cat-{cid}"


def cat_pixmap(cat, size, dpr=2.0):
    """The category's picture, or a folder on its colour."""
    from .session_library import entry_pixmap, picture_of
    if cat.get("id") and picture_of(pic_key(cat["id"])):
        return entry_pixmap(dict(path=pic_key(cat["id"]), types=[]), size, dpr)
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(cat.get("color") or theme.TEXT3)
    g = QLinearGradient(0, 0, size, size)
    a = QColor(c); a.setAlphaF(0.55)
    b = QColor(c); b.setAlphaF(0.20)
    g.setColorAt(0, a); g.setColorAt(1, b)
    p.setPen(QPen(_soft(c, 0.55), 1)); p.setBrush(QBrush(g))
    p.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), size * 0.26, size * 0.26)
    k = size * 0.50
    ic = icons.pixmap("folder" if cat.get("id") else "sessions", int(k), "#ffffff")
    p.setOpacity(0.92)
    p.drawPixmap(QRectF((size - k) / 2, (size - k) / 2, k, k), ic, QRectF(ic.rect()))
    p.end()
    return pm


def _soft(color, a):
    c = QColor(color); c.setAlphaF(a)
    return c


def _plural(n, w):
    return f"{n:,} {w}{'' if n == 1 else 's'}".replace(",", " ")


# ── the list ────────────────────────────────────────────────────────────────
class LibList(QListWidget):
    """The categories and their sessions. Items carry either a category (dict with « cat »)
    or a session's meta. Sessions are dragged onto a category, a category among the others."""
    toggled = Signal(str)                       # a category's header clicked
    dropped = Signal(list, str)                 # session paths, category id
    moved = Signal(str, object)                 # category id, the one it goes before (or None)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LibList")
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSpacing(1)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setAutoScroll(True)
        self.drop_cat = None                    # the category lit under the drag
        self.drop_before = None                 # (category id, after?) a category is dragged
        self._press = None

    def cat_at(self, pos):
        it = self.itemAt(pos)
        if it is None:                          # below the last one
            it = self.item(self.count() - 1) if self.count() else None
        if it is None:
            return None
        d = it.data(ROLE)
        return d["cat"]["id"] if "cat" in d else d.get("_cat", NONE)

    def selected_sessions(self):
        return [i.data(ROLE) for i in self.selectedItems() if "cat" not in i.data(ROLE)]

    # a click on a header opens / closes it
    def mousePressEvent(self, e):
        self._press = None
        it = self.itemAt(e.position().toPoint())
        if e.button() == Qt.MouseButton.LeftButton and it is not None and "cat" in it.data(ROLE) \
                and not (e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
            self._press = it.data(ROLE)["cat"]["id"]
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        k, self._press = self._press, None
        it = self.itemAt(e.position().toPoint())
        if k is not None and it is not None and "cat" in it.data(ROLE) and it.data(ROLE)["cat"]["id"] == k:
            self.toggled.emit(k)

    # drag
    def startDrag(self, _actions):
        self._press = None
        it = self.currentItem()
        ses = self.selected_sessions()
        md = QMimeData()
        if ses:
            md.setData(MIME_SESSIONS, "\n".join(m["path"] for m in ses).encode("utf-8"))
            text, col = (ses[0]["name"] if len(ses) == 1 else _plural(len(ses), "session")), theme.ACCENT
        elif it is not None and "cat" in it.data(ROLE) and it.data(ROLE)["cat"]["id"]:
            c = it.data(ROLE)["cat"]
            md.setData(MIME_CATEGORY, c["id"].encode())
            text, col = c["name"], c.get("color") or theme.ACCENT
        else:
            return
        d = QDrag(self)
        d.setMimeData(md)
        pm = _drag_pixmap(text, col, len(ses))
        d.setPixmap(pm)
        d.setHotSpot(QPoint(14, 14))
        d.exec(Qt.DropAction.MoveAction)
        self._clear_drop()

    def _clear_drop(self):
        self.drop_cat = self.drop_before = None
        self.viewport().update()

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if e.source() is self and (md.hasFormat(MIME_SESSIONS) or md.hasFormat(MIME_CATEGORY)):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        super().dragMoveEvent(e)                # (its auto-scroll near the edges)
        md, pos = e.mimeData(), e.position().toPoint()
        if md.hasFormat(MIME_SESSIONS):
            self.drop_cat = self.cat_at(pos)
        else:
            cid = self.cat_at(pos)
            it = self.itemAt(pos)
            after = False
            if it is not None and "cat" in it.data(ROLE):
                after = pos.y() > self.visualItemRect(it).center().y()
            else:
                after = True
            self.drop_before = (cid, after)
        e.acceptProposedAction()
        self.viewport().update()

    def dragLeaveEvent(self, e):
        super().dragLeaveEvent(e)
        self._clear_drop()

    def dropEvent(self, e):
        md = e.mimeData()
        cat, bef = self.drop_cat, self.drop_before
        self._clear_drop()
        e.setDropAction(Qt.DropAction.MoveAction)
        e.accept()
        # (sent once the drag is over: the list is filled again)
        later = lambda f, *a: QTimer.singleShot(0, lambda: f.emit(*a))
        if md.hasFormat(MIME_SESSIONS) and cat is not None:
            later(self.dropped, bytes(md.data(MIME_SESSIONS)).decode("utf-8").split("\n"), cat)
        elif md.hasFormat(MIME_CATEGORY) and bef is not None:
            cid = bytes(md.data(MIME_CATEGORY)).decode()
            ids = [c["id"] for c in categories()]
            t, after = bef
            if t == NONE:
                later(self.moved, cid, None)
            elif t in ids:
                i = ids.index(t) + (1 if after else 0)
                while i < len(ids) and ids[i] == cid:
                    i += 1
                later(self.moved, cid, ids[i] if i < len(ids) else None)


def _drag_pixmap(text, col, n):
    f = theme.ui_font(9.5, QFont.Weight.DemiBold)
    from PySide6.QtGui import QFontMetrics
    fm = QFontMetrics(f)
    text = fm.elidedText(text, Qt.TextElideMode.ElideRight, 240)
    w, h = fm.horizontalAdvance(text) + 40, 32
    off = 5 if n > 1 else 0
    pm = QPixmap((w + off + 2) * 2, (h + off + 2) * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for k in ((1, 0) if off else (0,)):
        r = QRectF(1 + k * off, 1 + k * off, w - 1, h - 1)
        p.setPen(QPen(QColor(col), 1.2)); p.setBrush(QColor(theme.BG2))
        p.drawRoundedRect(r, 10, 10)
    p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(col))
    p.drawEllipse(QPointF(16, h / 2 + 1), 4, 4)
    p.setFont(f); p.setPen(QColor(theme.TEXT))
    p.drawText(QRectF(28, 1, w - 32, h - 1), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
    p.end()
    return pm


class RowDelegate(QStyledItemDelegate):
    """The headers (a category) and, through the library's own card painter, the sessions —
    set in under their category, along a thread of its colour."""
    HEAD, INSET = 60, 20

    def __init__(self, dlg, card):
        super().__init__(dlg)
        self.dlg, self.card = dlg, card
        self.turn = {}                          # category id → 0 closed … 1 open (its chevron)

    def sizeHint(self, opt, idx):
        d = idx.data(ROLE) or {}
        return QSize(opt.rect.width(), self.HEAD if "cat" in d else self.card.H)

    def paint(self, p, opt, idx):
        d = idx.data(ROLE)
        if not d:
            return
        if "cat" in d:
            self._head(p, opt, d)
            return
        col = d.get("_col")
        if col is None:                         # no category at all: the plain list
            self.card.paint(p, opt, idx)
            return
        from PySide6.QtWidgets import QStyleOptionViewItem
        o = QStyleOptionViewItem(opt)
        o.rect = opt.rect.adjusted(self.INSET, 0, 0, 0)
        self.card.paint(p, o, idx)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        lit = self.dlg.list.drop_cat == d.get("_cat")
        x = opt.rect.left() + 9.5
        y0, y1, ym = opt.rect.top() - 2, opt.rect.bottom() + 2, opt.rect.center().y()
        p.setPen(QPen(_soft(col, 0.95 if lit else 0.50), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        path = QPainterPath(QPointF(x, y0))
        if d.get("_last"):
            path.lineTo(x, ym - 6)
            path.quadTo(x, ym, x + 6, ym)
        else:
            path.lineTo(x, y1)
            path.moveTo(x, ym)
            path.lineTo(x + 6, ym)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.restore()

    def _head(self, p, opt, d):
        c, n = d["cat"], d["n"]
        cid = c["id"]
        col = QColor(c.get("color") or theme.TEXT3)
        L = self.dlg.list
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = QRectF(opt.rect).adjusted(1, 4, -3, -3)
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        hov = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        lit = L.drop_cat == cid
        g = QLinearGradient(r.topLeft(), r.topRight())
        k = 0.44 if lit else 0.34 if sel else 0.27 if hov else 0.21
        g.setColorAt(0, _soft(col, k)); g.setColorAt(1, _soft(col, k * 0.22))
        p.setPen(QPen(_soft(col, 1.0 if lit else 0.85 if sel else 0.45 if hov else 0.28), 2.0 if lit else 1.0))
        p.setBrush(QBrush(g))
        p.drawRoundedRect(r, 13, 13)
        ts = 38
        pm = cat_pixmap(c, ts)
        p.drawPixmap(QRectF(r.left() + 9, r.center().y() - ts / 2, ts, ts), pm, QRectF(pm.rect()))
        # the chevron: turns while it opens
        t = self.turn.get(cid, 1.0 if d["open"] else 0.0)
        cx, cy = r.right() - 19, r.center().y()
        p.save()
        p.translate(cx, cy); p.rotate(90 * t)
        pen = QPen(QColor(theme.TEXT if hov or sel else theme.TEXT2), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap); pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolyline([QPointF(-2.4, -4.6), QPointF(2.4, 0), QPointF(-2.4, 4.6)])
        p.restore()
        # closed: a glimpse of what is inside
        right = cx - 16
        if t < 0.99 and d.get("peek"):
            from .session_library import entry_pixmap
            p.setOpacity(1.0 - t)
            s, step = 26, 17
            x = right - s
            for m in d["peek"][:4]:
                q = entry_pixmap(m, s)
                p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(theme.BG1))
                p.drawRoundedRect(QRectF(x - 1.5, cy - s / 2 - 1.5, s + 3, s + 3), 8, 8)
                p.drawPixmap(QRectF(x, cy - s / 2, s, s), q, QRectF(q.rect()))
                x -= step
            p.setOpacity(1.0)
            right = x + step - 8
        x0 = r.left() + 9 + ts + 12
        w = max(20.0, right - x0)
        p.setFont(theme.ui_font(10.8, QFont.Weight.Bold)); p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x0, r.top() + 7, w, 21), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(c["name"], Qt.TextElideMode.ElideRight, int(w)))
        p.setFont(theme.ui_font(8.4)); p.setPen(QColor(theme.TEXT2))
        sub = _plural(n, "session") if n else "empty — drag sessions here"
        p.drawText(QRectF(x0, r.top() + 27, w, 17), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight, int(w)))
        if L.drop_before is not None and L.drop_before[0] == cid and cid:      # a category goes here
            y = opt.rect.bottom() + 0.5 if L.drop_before[1] else opt.rect.top() + 0.5
            p.setPen(QPen(QColor(theme.ACCENT), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(r.left() + 4, y), QPointF(r.right() - 4, y))
        p.restore()


# ── the right side: a category ───────────────────────────────────────────────
class _Banner(QWidget):
    """The category's picture, large and soft, under its colour."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(132)
        self.cat = None
        self._bg = None

    def set(self, cat):
        self.cat = cat
        self._bg = None
        from .session_library import picture_of
        if picture_of(pic_key(cat["id"])):
            pm = cat_pixmap(cat, 256, 1.0)
            img = pm.toImage()
            s = img.width()
            mid = img.copy(int(s * .12), int(s * .30), int(s * .76), int(s * .40))
            # blurred: made tiny, then large again
            sm = mid.scaled(28, 15, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._bg = sm.scaled(560, 300, Qt.AspectRatioMode.IgnoreAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        self.update()

    def paintEvent(self, e):
        if self.cat is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath(); path.addRoundedRect(r, 14, 14)
        p.setClipPath(path)
        col = QColor(self.cat.get("color") or theme.ACCENT)
        if self._bg is not None:
            p.drawImage(r, self._bg)
            p.fillRect(r, QColor(0, 0, 0, 70))
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0, _soft(col, 0.50 if self._bg is not None else 0.42))
        g.setColorAt(1, _soft(col, 0.06))
        p.fillRect(r, QBrush(g))
        d = QLinearGradient(r.topLeft(), r.bottomLeft())
        d.setColorAt(0.35, QColor(0, 0, 0, 0)); d.setColorAt(1, QColor(0, 0, 0, 120))
        p.fillRect(r, QBrush(d))
        p.setClipping(False)
        p.setPen(QPen(_soft(col, 0.55), 1)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 14, 14)


class _Swatch(QPushButton):
    def __init__(self, color, tip=""):
        super().__init__()
        self.color, self.on = color, False
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tip or color)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self.rect().center() + QPointF(0.5, 0.5).toPoint()
        hov = self.underMouse()
        if self.color is None:                  # any colour
            from PySide6.QtGui import QConicalGradient
            g = QConicalGradient(QPointF(c), 0)
            for i in range(7):
                g.setColorAt(i / 6, QColor.fromHsv(int(i * 60) % 360, 170, 235))
            p.setBrush(QBrush(g))
        else:
            p.setBrush(QColor(self.color))
        p.setPen(Qt.PenStyle.NoPen)
        rad = 9.5 if hov or self.on else 8.5
        p.drawEllipse(QPointF(c), rad, rad)
        if self.on:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.TEXT), 1.6))
            p.drawEllipse(QPointF(c), 12, 12)


class _TileDelegate(QStyledItemDelegate):
    """One session of the category: its picture, its name on two lines."""
    T, W, H = 76, 118, 132

    def sizeHint(self, opt, idx):
        return QSize(self.W, self.H)

    def paint(self, p, opt, idx):
        m = idx.data(ROLE)
        if not m:
            return
        from .session_library import entry_pixmap
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = QRectF(opt.rect).adjusted(2, 2, -2, -2)
        hov = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        if hov or sel:
            p.setPen(QPen(_soft(theme.ACCENT, 0.7 if sel else 0.35), 1))
            p.setBrush(_soft(theme.ACCENT, 0.16 if sel else 0.09))
            p.drawRoundedRect(r, 12, 12)
        t = self.T
        pm = entry_pixmap(m, t)
        p.drawPixmap(QRectF(r.center().x() - t / 2, r.top() + 8, t, t), pm, QRectF(pm.rect()))
        p.setFont(theme.ui_font(8.6, QFont.Weight.DemiBold)); p.setPen(QColor(theme.TEXT if hov or sel else theme.TEXT2))
        fm = p.fontMetrics()
        w = int(r.width() - 10)
        words, lines, cur = m["name"].split(), [], ""
        while words:
            nx = (cur + " " + words[0]).strip()
            if fm.horizontalAdvance(nx) <= w or not cur:
                cur = nx; words.pop(0)
            else:
                lines.append(cur); cur = ""
                if len(lines) == 1:
                    cur = " ".join(words); words = []
        lines.append(cur)
        y = r.top() + t + 13
        for ln in lines[:2]:
            p.drawText(QRectF(r.left() + 5, y, w, 15), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(ln, Qt.TextElideMode.ElideRight, w))
            y += 15
        p.restore()


class CategoryPage(QWidget):
    """The selected category: its name, colour and picture, its sessions."""
    changed = Signal()                          # name / colour / picture / order
    named = Signal(str, str)                    # id, its name being typed
    openSession = Signal(str)
    showSession = Signal(str)
    saveHere = Signal(str)
    deleteAsked = Signal(str)
    pictureAsked = Signal(str, object)          # id, where the menu goes

    def __init__(self):
        super().__init__()
        from .seed_store import SHELF_COLORS
        from .session_library import _PicLabel
        from .widgets import section_title
        self.cid = None
        v = QVBoxLayout(self); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(10)
        self.banner = _Banner()
        b = QHBoxLayout(self.banner); b.setContentsMargins(18, 14, 18, 14); b.setSpacing(16)
        self.pic = _PicLabel(); self.pic.setFixedSize(96, 96)
        self.pic.setToolTip("Its picture: the gallery, a screenshot, a seed's sigil…")
        self.pic.clicked.connect(lambda: self.pictureAsked.emit(
            self.cid, self.pic.mapToGlobal(self.pic.rect().bottomLeft())))
        b.addWidget(self.pic, 0, Qt.AlignmentFlag.AlignVCenter)
        nc = QVBoxLayout(); nc.setSpacing(0); nc.addStretch(1)
        self.name = QLineEdit(); self.name.setObjectName("CatName"); self.name.setPlaceholderText("Name")
        self.name.setMaxLength(80)
        self.name.setStyleSheet("QLineEdit#CatName { font-size: 18pt; font-weight: 800; color: #ffffff; padding: 3px 9px;"
                                " background: transparent; border: 1px solid transparent; border-radius: 9px; }"
                                "QLineEdit#CatName:hover { border-color: rgba(255,255,255,70); }"
                                "QLineEdit#CatName:focus { border-color: rgba(255,255,255,170);"
                                " background: rgba(0,0,0,90); }")
        self.name.editingFinished.connect(self._rename)
        self.name.textEdited.connect(self._name_typed)        # (q517) saved while it is typed
        nc.addWidget(self.name)
        self.sub = QLabel(""); self.sub.setContentsMargins(11, 0, 0, 0)
        self.sub.setStyleSheet("color: rgba(255,255,255,205); font-size: 9.5pt; background: transparent;")
        nc.addWidget(self.sub); nc.addStretch(1)
        b.addLayout(nc, 1)
        v.addWidget(self.banner)
        row = QHBoxLayout(); row.setSpacing(4)
        row.addWidget(section_title("Colour")); row.addSpacing(10)
        self.sw = []
        for c in SHELF_COLORS:
            s = _Swatch(c); s.clicked.connect(lambda _=False, c=c: self._colour(c))
            self.sw.append(s); row.addWidget(s)
        self.any = _Swatch(None, "Any colour…"); self.any.clicked.connect(self._any_colour)
        row.addWidget(self.any)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(section_title("Sessions"))
        self.tiles = QListWidget(); self.tiles.setObjectName("LibList")
        self.tiles.setViewMode(QListWidget.ViewMode.IconMode)
        self.tiles.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.tiles.setMovement(QListWidget.Movement.Static)
        self.tiles.setUniformItemSizes(True); self.tiles.setMouseTracking(True)
        self.tiles.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.tiles.verticalScrollBar().setSingleStep(24)
        self.tiles.setItemDelegate(_TileDelegate(self.tiles))
        self.tiles.itemClicked.connect(lambda it: self.tiles.setCurrentItem(it))
        self.tiles.itemDoubleClicked.connect(lambda it: self.openSession.emit(it.data(ROLE)["path"]))
        self.tiles.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tiles.customContextMenuRequested.connect(self._tile_menu)
        v.addWidget(self.tiles, 1)
        self.empty = QLabel("Nothing here yet.\nDrag sessions onto this category, or select several of them "
                            "(Ctrl / Shift + click) and choose it.")
        self.empty.setObjectName("Muted"); self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        v.addWidget(self.empty, 1)
        acts = QHBoxLayout(); acts.setSpacing(6)
        self.b_here = QPushButton("  Save current session here"); self.b_here.setProperty("kind", "primary")
        icons.bind(self.b_here, "plus", 16, "on_accent", "on_accent")
        self.b_here.clicked.connect(lambda: self.saveHere.emit(self.cid))
        acts.addWidget(self.b_here); acts.addStretch(1)
        self.b_del = QPushButton("Delete category"); self.b_del.setProperty("kind", "ghost")
        self.b_del.setStyleSheet(f"QPushButton {{ color: {theme.DANGER}; }}")
        self.b_del.setToolTip("Its sessions are kept: they become uncategorised")
        self.b_del.clicked.connect(lambda: self.deleteAsked.emit(self.cid))
        acts.addWidget(self.b_del)
        v.addLayout(acts)

    def show_cat(self, cat, metas):
        self.cid = cat["id"]
        real = bool(cat["id"])
        self.banner.set(cat)
        self.pic.setPixmap(cat_pixmap(cat, 96)); self.pic.setEnabled(real)
        self.name.setText(cat["name"]); self.name.setReadOnly(not real)
        res = sum(m["n_res"] for m in metas)
        self.sub.setText(_plural(len(metas), "session") + (f"  ·  {_plural(res, 'result')}" if res else ""))
        cols = [s.color for s in self.sw]
        for s in self.sw:
            s.on = s.color == cat.get("color"); s.setVisible(True); s.setEnabled(real); s.update()
        self.any.on = real and cat.get("color") not in cols; self.any.setEnabled(real); self.any.update()
        self.b_del.setVisible(real)
        self.tiles.clear()
        for m in metas:
            it = QListWidgetItem(); it.setData(ROLE, m)
            it.setSizeHint(QSize(_TileDelegate.W, _TileDelegate.H))
            it.setToolTip(m["name"] + (f"\n{m['description']}" if m["description"] else "") +
                          "\nDouble-click: open in the editor")
            self.tiles.addItem(it)
        self.tiles.setVisible(bool(metas)); self.empty.setVisible(not metas)

    def edit_name(self):
        self.name.setFocus(); self.name.selectAll()

    def _name_typed(self, txt):
        if self.cid and txt.strip():
            update(self.cid, name=txt.strip())
            self.named.emit(self.cid, txt.strip())

    def _rename(self):
        c = category(self.cid) if self.cid else None
        n = self.name.text().strip()
        if c is None:
            return
        if not n:
            self.name.setText(c["name"])
        elif n != c["name"]:
            update(self.cid, name=n)
            self.changed.emit()

    def _colour(self, c):
        if self.cid:
            update(self.cid, color=c)
            self.changed.emit()

    def _any_colour(self):
        from .color_picker import pick_color
        c = category(self.cid) if self.cid else None
        if c is None:
            return
        got = pick_color(self, c.get("color") or theme.ACCENT, "Category colour")
        if got:
            self._colour(QColor(got).name())

    def _tile_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        it = self.tiles.itemAt(pos)
        if it is None:
            return
        m = it.data(ROLE)
        menu = QMenu(self)
        a = menu.addAction(icons.icon("folder", 16), "Open in the editor")
        b = menu.addAction(icons.icon("sessions", 16), "Show its details")
        c = menu.addAction("Remove from the category") if self.cid else None
        got = menu.exec(self.tiles.viewport().mapToGlobal(pos))
        if got is None:
            return
        if got is a:
            self.openSession.emit(m["path"])
        elif got is b:
            self.showSession.emit(m["path"])
        elif got is c:
            assign([m["path"]], NONE)
            self.changed.emit()


class _CatPill(QPushButton):
    """« Move to »: a category, with its picture."""

    def __init__(self, cat, text=None):
        super().__init__("  " + (text or cat["name"]).replace("&", "&&"))      # (a lone & is a shortcut mark)
        self.setObjectName("CatPill")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        from PySide6.QtGui import QIcon
        self.setIcon(QIcon(cat_pixmap(cat, 26))); self.setIconSize(QSize(26, 26))
        col = QColor(cat.get("color") or theme.TEXT3)
        rgb = f"{col.red()}, {col.green()}, {col.blue()}"
        self.setStyleSheet(f"QPushButton#CatPill {{ text-align: left; padding: 6px 14px 6px 8px; min-height: 28px;"
                           f" border-radius: 12px; font-weight: 600; color: {theme.TEXT};"
                           f" background: rgba({rgb}, 45); border: 1px solid rgba({rgb}, 110); }}"
                           f"QPushButton#CatPill:hover {{ background: rgba({rgb}, 95); border-color: rgba({rgb}, 230); }}")


class SelectionPage(QWidget):
    """Several sessions selected: where to put them."""
    moveTo = Signal(str)
    newCategory = Signal()

    def __init__(self):
        super().__init__()
        from .widgets import FlowLayout, section_title
        v = QVBoxLayout(self); v.setContentsMargins(4, 6, 4, 4); v.setSpacing(12)
        self.title = QLabel(""); self.title.setStyleSheet("font-size: 17pt; font-weight: 800;")
        v.addWidget(self.title)
        self.names = QLabel(""); self.names.setObjectName("Muted"); self.names.setWordWrap(True)
        v.addWidget(self.names)
        v.addSpacing(6)
        v.addWidget(section_title("Move to"))
        self.box = QWidget(); self.flow = FlowLayout(self.box, h_spacing=8, v_spacing=8)
        v.addWidget(self.box)
        h = QLabel("You can also drag them onto a category."); h.setObjectName("Muted")
        v.addWidget(h)
        v.addStretch(1)

    def show_sel(self, metas):
        self.title.setText(f"{_plural(len(metas), 'session')} selected")
        ns = [m["name"] for m in metas]
        self.names.setText(", ".join(ns[:8]) + (f"  + {len(ns) - 8}" if len(ns) > 8 else ""))
        while self.flow.count():
            it = self.flow.takeAt(0)
            if it is not None and it.widget() is not None:
                it.widget().hide(); it.widget().deleteLater()
        for c in categories():
            b = _CatPill(c); b.clicked.connect(lambda _=False, i=c["id"]: self.moveTo.emit(i))
            self.flow.addWidget(b); b.show()
        b = _CatPill(dict(id="", name="", color=theme.ACCENT), "New category…")
        b.setIcon(icons.icon("plus", 20, theme.ACCENT)); b.clicked.connect(self.newCategory.emit)
        self.flow.addWidget(b); b.show()
        if any(m.get("_cat") for m in metas):
            b = _CatPill(dict(id="", name="Uncategorised", color=theme.TEXT3))
            b.clicked.connect(lambda: self.moveTo.emit(NONE))
            self.flow.addWidget(b); b.show()
