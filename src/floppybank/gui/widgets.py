"""Controles propios: rejilla de slots, mapa de regiones y visor hexadecimal."""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..analysis.bank import BankReport, SlotState
from ..analysis.structure import Region
from ..core.partitions import Segment, SegmentKind, segment_widths
from . import theme


def mono_font(size: int = 11) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPointSize(size)
    return font


def h1(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("h1")
    return lab


def h2(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("h2")
    return lab


def muted(text: str = "") -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(True)
    return lab


def card(title: str, value: str = "", sub: str = "") -> tuple[QFrame, QLabel, QLabel]:
    frame = QFrame()
    frame.setObjectName("card")
    lay = QVBoxLayout(frame)
    t = muted(title)
    v = QLabel(value)
    v.setObjectName("cardValue")
    s = muted(sub)
    lay.addWidget(t)
    lay.addWidget(v)
    lay.addWidget(s)
    return frame, v, s


def make_table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(True)
    t.setAlternatingRowColors(False)
    t.setSortingEnabled(False)
    return t


def table_item(value: object, color: str | None = None, align_right: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(str(value))
    if color:
        item.setForeground(QColor(color))
    if align_right:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return item


class SlotGrid(QWidget):
    """Una celda por slot; distingue además lo que queda fuera del alcance del gestor."""

    slotClicked = Signal(int)
    CELL = 13
    GAP = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.bank: BankReport | None = None
        self.limit = 0
        self.selected: int | None = None
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def set_bank(self, bank: BankReport | None, limit: int = 800) -> None:
        self.bank = bank
        if bank is None:
            self.limit = 0
        else:
            # Hasta el último slot con datos, para no pintar miles de celdas vacías.
            interesting = [s.index for s in bank.slots if s.state is not SlotState.BLANK]
            top = (max(interesting) + 1) if interesting else 0
            self.limit = min(max(top, bank.effective_limit), limit, len(bank.slots))
        self.updateGeometry()
        self.update()

    def _cols(self) -> int:
        return max(self.width() // (self.CELL + self.GAP), 1)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        cols = max(width // (self.CELL + self.GAP), 1)
        rows = (self.limit + cols - 1) // cols
        return max(rows * (self.CELL + self.GAP), self.CELL)

    def sizeHint(self) -> QSize:
        return QSize(600, self.heightForWidth(600))

    def minimumSizeHint(self) -> QSize:
        return QSize(100, self.heightForWidth(max(self.width(), 100)))

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.setMinimumHeight(self.heightForWidth(self.width()))
        super().resizeEvent(event)

    def _cell_rect(self, index: int) -> QRect:
        cols = self._cols()
        row, col = divmod(index, cols)
        return QRect(col * (self.CELL + self.GAP), row * (self.CELL + self.GAP), self.CELL, self.CELL)

    def _index_at(self, event: QMouseEvent) -> int | None:
        x, y = event.position().x(), event.position().y()
        col = int(x // (self.CELL + self.GAP))
        row = int(y // (self.CELL + self.GAP))
        cols = self._cols()
        if col >= cols:
            return None
        idx = row * cols + col
        return idx if idx < self.limit else None

    def paintEvent(self, event: QPaintEvent) -> None:
        if self.bank is None:
            return
        p = QPainter(self)
        for i in range(self.limit):
            slot = self.bank.slots[i]
            rect = self._cell_rect(i)
            p.fillRect(rect, QColor(theme.SLOT_COLORS[slot.state]))
            if not slot.in_range:
                # Tramado: datos no seleccionables desde el emulador.
                p.fillRect(rect, QColor(0, 0, 0, 110))
            if i == self.selected:
                p.setPen(QPen(QColor("#ffffff"), 2))
                p.drawRect(rect.adjusted(0, 0, -1, -1))
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        idx = self._index_at(event)
        if idx is not None and self.bank:
            s = self.bank.slots[idx]
            text = f"Posición {idx} — {s.state.value}"
            if s.label:
                text += f"\n{s.label}"
            if s.file_count:
                text += f"\n{s.file_count} ficheros, {theme.human_size(s.bytes_used)}"
            if not s.in_range:
                text += "\nOculta: el emulador no puede seleccionarla"
            QToolTip.showText(event.globalPosition().toPoint(), text, self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        idx = self._index_at(event)
        if idx is not None:
            self.selected = idx
            self.update()
            self.slotClicked.emit(idx)


class DiskBar(QWidget):
    """Mapa de un disco: una zona por partición, con su ocupación sombreada."""

    segmentClicked = Signal(int)
    HEIGHT = 58
    #: Lo justo para leer el nombre y el tamaño de cualquier zona, por pequeña que sea.
    MIN_SEGMENT = 118

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.segments: list[Segment] = []
        self.selected: int | None = None
        self.setFixedHeight(self.HEIGHT)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_segments(self, segments: list[Segment]) -> None:
        self.segments = segments
        self.selected = None
        self.update()

    def select(self, index: int | None) -> None:
        self.selected = index
        self.update()

    def _rects(self) -> list[QRect]:
        widths = segment_widths([s.length for s in self.segments], self.width(), self.MIN_SEGMENT)
        out, x = [], 0
        for w in widths:
            out.append(QRect(x, 0, w, self.height()))
            x += w
        return out

    def _at(self, x: float) -> int | None:
        for i, r in enumerate(self._rects()):
            if r.left() <= x <= r.right():
                return i
        return None

    @staticmethod
    def color_for(seg: Segment) -> str:
        return theme.FS_COLORS.get(seg.fstype) or theme.SEGMENT_COLORS[seg.kind]

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.fillRect(self.rect(), QColor(theme.PANEL))
        for i, (seg, rect) in enumerate(zip(self.segments, self._rects())):
            base = QColor(self.color_for(seg))
            inner = rect.adjusted(1, 1, -1, -1)
            # Parte libre más apagada; la ocupada, en su color.
            p.fillRect(inner, base.darker(165) if seg.fs_used is not None else base)
            if seg.fs_used is not None and seg.length:
                used_w = int(inner.width() * min(seg.fs_used / seg.length, 1))
                if seg.fs_used:
                    p.fillRect(QRect(inner.left(), inner.top(), max(used_w, 2), inner.height()), base)
            if i == self.selected:
                p.setPen(QPen(QColor("#ffffff"), 2))
                p.drawRect(rect.adjusted(1, 1, -2, -2))
            light = seg.kind in (SegmentKind.FREE, SegmentKind.REST, SegmentKind.UNKNOWN, SegmentKind.HIDDEN)
            p.setPen(QColor(theme.TEXT if light or seg.fs_used is not None else "#0b1320"))
            text_rect = rect.adjusted(8, 4, -6, -4)
            title = p.fontMetrics().elidedText(seg.name, Qt.TextElideMode.ElideRight, text_rect.width())
            sub = p.fontMetrics().elidedText(
                " · ".join(x for x in (theme.human_size(seg.length), seg.fstype, seg.label) if x),
                Qt.TextElideMode.ElideRight,
                text_rect.width(),
            )
            p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, title)
            p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, sub)
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        i = self._at(event.position().x())
        if i is None:
            return
        s = self.segments[i]
        lines = [s.name, f"{s.kind.value} — {theme.human_size(s.length)}"]
        if s.fstype:
            lines.append(f"Sistema: {s.fstype}")
        if s.label:
            lines.append(f"Etiqueta: {s.label}")
        if s.fs_used is not None:
            lines.append(f"Usado: {theme.human_size(s.fs_used)}")
        if s.mountpoints:
            lines.append(f"Montado en {', '.join(s.mountpoints)}")
        lines.append(f"Empieza en el byte {s.start:#x}")
        QToolTip.showText(event.globalPosition().toPoint(), "\n".join(lines), self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        i = self._at(event.position().x())
        if i is not None:
            self.select(i)
            self.segmentClicked.emit(i)


def legend(items: list[tuple[str, str]]) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    for name, color in items:
        swatch = QLabel()
        swatch.setFixedSize(12, 12)
        swatch.setStyleSheet(f"background: {color}; border-radius: 2px;")
        lay.addWidget(swatch)
        lay.addWidget(muted(name))
        lay.addSpacing(8)
    lay.addStretch(1)
    return w


class RegionBar(QWidget):
    """Barra proporcional con la composición interna de un slot."""

    regionClicked = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.regions: list[Region] = []
        self.setFixedHeight(32)
        self.setMouseTracking(True)

    def set_regions(self, regions: list[Region]) -> None:
        self.regions = regions
        self.update()

    def _span(self) -> tuple[int, int]:
        if not self.regions:
            return 0, 1
        start = min(r.start for r in self.regions)
        end = max(r.end for r in self.regions)
        return start, max(end - start, 1)

    def _rect(self, r: Region) -> QRect:
        start, span = self._span()
        w = self.width()
        x = int((r.start - start) * w / span)
        rw = max(int(r.length * w / span), 2)
        return QRect(x, 0, rw, self.height())

    def _at(self, x: float) -> Region | None:
        for r in self.regions:
            if self._rect(r).contains(int(x), 5):
                return r
        return None

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        for r in self.regions:
            p.fillRect(self._rect(r), QColor(theme.REGION_COLORS[r.kind]))
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        r = self._at(event.position().x())
        if r:
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"{r.kind.value}\nOffset {r.start:#x}\n{theme.human_size(r.length)}\n{r.label}",
                self,
            )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        r = self._at(event.position().x())
        if r:
            self.regionClicked.emit(r)


def hexdump(data: bytes, base: int = 0, width: int = 16) -> str:
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i : i + width]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        hexs = hexs[: 8 * 3 - 1] + "  " + hexs[8 * 3 :] if len(chunk) > 8 else hexs
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{base + i:012x}  {hexs:<49}  {text}")
    return "\n".join(lines)


class HexView(QPlainTextEdit):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(mono_font())
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)

    def show_bytes(self, data: bytes, base: int) -> None:
        self.setPlainText(hexdump(data, base))
