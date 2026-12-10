"""Ingeniería inversa: mapa de estructura, visor hexadecimal, búsqueda y comparación."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...analysis.bank import scan_bank
from ...analysis.structure import RegionKind, carve, slot_regions
from ...core.blockio import BlockSource
from ...core.layout import SECTOR_SIZE, SLOT_BYTES
from ...ops.imaging import compare_sources
from ..session import Session
from ..theme import REGION_COLORS, human_size
from ..widgets import HexView, RegionBar, h1, legend, make_table, muted, table_item
from ..workers import JobBar


class ReversePage(QWidget):
    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(h1("Ingeniería inversa"))
        self.job = JobBar()
        self.job.error.connect(lambda m: QMessageBox.warning(self, "Operación", m))
        tabs = QTabWidget()
        tabs.addTab(self._build_structure(), "Estructura y sectores")
        tabs.addTab(self._build_carve(), "Búsqueda de estructuras")
        tabs.addTab(self._build_compare(), "Comparar estructuras")
        lay.addWidget(tabs, 1)
        lay.addWidget(self.job)
        session.analysisChanged.connect(self._on_analysis)
        session.targetChanged.connect(self._on_target)

    # --- Estructura -------------------------------------------------------

    def _build_structure(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        row.addWidget(QLabel("Posición"))
        self.slot = QSpinBox()
        self.slot.setRange(0, 0)
        self.slot.valueChanged.connect(self._slot_changed)
        row.addWidget(self.slot)
        row.addSpacing(16)
        row.addWidget(QLabel("Ir a offset o LBA"))
        self.goto = QLineEdit()
        self.goto.setPlaceholderText("0x180000  o  lba:3071")
        self.goto.setMaximumWidth(220)
        self.goto.returnPressed.connect(self._goto)
        row.addWidget(self.goto)
        prev_btn = QPushButton("◀ Sector")
        prev_btn.clicked.connect(lambda: self._step(-1))
        next_btn = QPushButton("Sector ▶")
        next_btn.clicked.connect(lambda: self._step(1))
        row.addWidget(prev_btn)
        row.addWidget(next_btn)
        row.addStretch(1)
        lay.addLayout(row)

        self.bar = RegionBar()
        self.bar.regionClicked.connect(lambda r: self._show(r.start))
        lay.addWidget(self.bar)
        lay.addWidget(legend([(k.value, REGION_COLORS[k]) for k in RegionKind if k is not RegionKind.OUTSIDE]))

        split = QSplitter(Qt.Orientation.Horizontal)
        self.regions = make_table(["Offset", "LBA", "Tamaño", "Tipo", "Detalle"])
        self.regions.itemSelectionChanged.connect(self._region_selected)
        split.addWidget(self.regions)
        right = QWidget()
        r = QVBoxLayout(right)
        r.setContentsMargins(0, 0, 0, 0)
        self.position = muted("")
        r.addWidget(self.position)
        self.hex = HexView()
        r.addWidget(self.hex, 1)
        split.addWidget(right)
        split.setSizes([360, 800])
        lay.addWidget(split, 1)
        self.offset = 0
        self._region_list: list = []
        return w

    def _on_target(self) -> None:
        src = self.session.source
        if src is None:
            self.hex.clear()
            return
        self.slot.setRange(0, max(src.size // SLOT_BYTES - 1, 0))
        self._show(0)

    def _on_analysis(self) -> None:
        self._slot_changed(self.slot.value())

    def show_slot(self, index: int) -> None:
        self.slot.setValue(index)
        self._slot_changed(index)

    def _slot_changed(self, index: int) -> None:
        bank = self.session.bank
        if bank and index < len(bank.slots):
            self._region_list = slot_regions(bank.slots[index])
            self.bar.set_regions(self._region_list)
            self.regions.setRowCount(len(self._region_list))
            for row, reg in enumerate(self._region_list):
                self.regions.setItem(row, 0, table_item(f"{reg.start:#x}"))
                self.regions.setItem(row, 1, table_item(reg.start // SECTOR_SIZE, align_right=True))
                self.regions.setItem(row, 2, table_item(human_size(reg.length), align_right=True))
                self.regions.setItem(row, 3, table_item(reg.kind.value, REGION_COLORS[reg.kind]))
                self.regions.setItem(row, 4, table_item(reg.label))
            self.regions.resizeColumnsToContents()
        if self.session.source:
            self._show(index * SLOT_BYTES)

    def _region_selected(self) -> None:
        row = self.regions.currentRow()
        if 0 <= row < len(self._region_list):
            self._show(self._region_list[row].start)

    def _goto(self) -> None:
        text = self.goto.text().strip().lower()
        try:
            value = int(text[4:], 0) * SECTOR_SIZE if text.startswith("lba:") else int(text, 0)
        except ValueError:
            QMessageBox.warning(self, "Ir a", "Valor no válido")
            return
        self._show(value)

    def _step(self, sectors: int) -> None:
        self._show(self.offset + sectors * SECTOR_SIZE)

    def _show(self, offset: int) -> None:
        src = self.session.source
        if src is None:
            return
        offset = max(0, min(offset, src.size - 1))
        offset -= offset % SECTOR_SIZE
        self.offset = offset
        data, bad = src.read_tolerant(offset, min(SECTOR_SIZE * 4, src.size - offset))
        self.hex.show_bytes(data, offset)
        slot, rel = divmod(offset, SLOT_BYTES)
        extra = " · CONTIENE SECTORES ILEGIBLES" if bad else ""
        self.position.setText(
            f"Offset {offset:#x} · LBA {offset // SECTOR_SIZE} · posición {slot} sector {rel // SECTOR_SIZE:#x}{extra}"
        )

    # --- Búsqueda ---------------------------------------------------------

    def _build_carve(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(muted(
            "Recorre los sectores buscando sectores de arranque, directorios y firmas de fichero. "
            "Un resultado indica que ahí empieza algo con ese aspecto, no que el fichero esté completo."
        ))
        row = QHBoxLayout()
        self.carve_sign = QCheckBox("Incluir firmas de fichero (ZIP, PDF, JPEG…)")
        go = QPushButton("Buscar en todo el objetivo")
        go.setObjectName("primary")
        go.clicked.connect(self._carve)
        row.addWidget(self.carve_sign)
        row.addWidget(go)
        row.addStretch(1)
        lay.addLayout(row)
        self.carve_table = make_table(["Offset", "Posición", "Sector", "Tipo", "Detalle"])
        self.carve_table.itemDoubleClicked.connect(self._carve_open)
        lay.addWidget(self.carve_table, 1)
        self.carve_summary = muted("")
        lay.addWidget(self.carve_summary)
        return w

    def _carve(self) -> None:
        src = self.session.source
        if src is None:
            return
        signatures = self.carve_sign.isChecked()
        self.job.start(
            "Buscando estructuras…",
            lambda c, p: carve(src, include_signatures=signatures, cancel=c, progress=p),
            self._carve_done,
        )

    def _carve_done(self, hits: list) -> None:
        shown = hits[:5000]
        self.carve_table.setRowCount(len(shown))
        for r, h in enumerate(shown):
            self.carve_table.setItem(r, 0, table_item(f"{h.offset:#x}"))
            self.carve_table.setItem(r, 1, table_item(h.slot, align_right=True))
            self.carve_table.setItem(r, 2, table_item(f"{(h.offset % SLOT_BYTES) // SECTOR_SIZE:#x}"))
            self.carve_table.setItem(r, 3, table_item(h.kind))
            self.carve_table.setItem(r, 4, table_item(h.detail))
        self.carve_table.resizeColumnsToContents()
        extra = f" (se muestran {len(shown)})" if len(hits) > len(shown) else ""
        self.carve_summary.setText(f"{len(hits)} coincidencias{extra}.")

    def _carve_open(self, item) -> None:  # type: ignore[no-untyped-def]
        text = self.carve_table.item(item.row(), 0).text()
        self._show(int(text, 16))

    # --- Comparación ------------------------------------------------------

    def _build_compare(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(muted("Compara el objetivo abierto con otra imagen, por ejemplo un USB funcional frente a uno dañado."))
        row = QHBoxLayout()
        self.cmp_path = QLineEdit()
        self.cmp_path.setPlaceholderText("Imagen a comparar")
        browse = QPushButton("Elegir…")
        browse.clicked.connect(self._pick_compare)
        go = QPushButton("Comparar")
        go.setObjectName("primary")
        go.clicked.connect(self._compare)
        row.addWidget(self.cmp_path, 1)
        row.addWidget(browse)
        row.addWidget(go)
        lay.addLayout(row)
        self.cmp_table = make_table(["Posición", "Estado A", "Estado B", "Etiqueta A", "Etiqueta B", "Ficheros A/B", "Bytes distintos"])
        lay.addWidget(self.cmp_table, 1)
        self.cmp_summary = muted("")
        lay.addWidget(self.cmp_summary)
        return w

    def _pick_compare(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Imagen", "", "Imágenes (*.img *.bin *.raw);;Todos (*)")
        if path:
            self.cmp_path.setText(path)

    def _compare(self) -> None:
        src = self.session.source
        path = self.cmp_path.text().strip()
        if src is None or not path or not Path(path).exists():
            QMessageBox.warning(self, "Comparar", "Abra un objetivo e indique una imagen existente")
            return

        def work(cancel, progress):  # type: ignore[no-untyped-def]
            with BlockSource(path) as other:
                diff = compare_sources(src, other, cancel=cancel, progress=progress)
                bank_b = scan_bank(other, cancel=cancel)
            return diff, bank_b

        self.job.start("Comparando…", work, self._compare_done)

    def _compare_done(self, result: tuple) -> None:
        diff, bank_b = result
        bank_a = self.session.bank
        slots = diff.differing_slots
        self.cmp_table.setRowCount(len(slots))
        for r, s in enumerate(slots):
            a = bank_a.slots[s] if bank_a and s < len(bank_a.slots) else None
            b = bank_b.slots[s] if s < len(bank_b.slots) else None
            values = [
                s,
                a.state.value if a else "—",
                b.state.value if b else "—",
                a.label if a else "",
                b.label if b else "",
                f"{a.file_count if a else '–'} / {b.file_count if b else '–'}",
                "",
            ]
            for c, v in enumerate(values):
                self.cmp_table.setItem(r, c, table_item(v))
        self.cmp_table.resizeColumnsToContents()
        self.cmp_summary.setText(
            "Idénticos." if diff.identical else
            f"{len(slots)} slots distintos; {diff.differing_bytes_estimate} bytes; {len(diff.differing_regions)} regiones. "
            f"Tamaños: {diff.size_a} / {diff.size_b} B."
        )
