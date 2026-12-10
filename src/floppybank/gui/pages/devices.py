"""Dispositivos: USB conectados, mapa de particiones y disquetes que contienen."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ...analysis.bank import SlotState
from ...analysis.summary import (
    bank_segments,
    describe_device,
    describe_layout,
    friendly,
    looks_like_bank,
    plural,
    summarize,
)
from ...core.blockio import BlockSource
from ...core.devices import DeviceInfo, device_layout, list_devices, lsblk_snapshot, unmount_device
from ...core.errors import FloppyBankError
from ...core.partitions import DiskLayout, Segment, SegmentKind, layout_from_source
from ..session import Session
from ..theme import LEVEL_FRAMES, SLOT_COLORS, human_size
from ..widgets import DiskBar, SlotGrid, h1, h2, legend, make_table, muted, table_item

REFRESH_MS = 2500
IMAGE_KEY = "__imagen__"


class DevicesPage(QWidget):
    openPath = Signal(str)
    slotChosen = Signal(int)
    navigate = Signal(int)
    targetLost = Signal()

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        self.devs: list[DeviceInfo] = []
        self._snapshot = ""
        self.current: DeviceInfo | None = None
        self.layout_now: DiskLayout | None = None
        self.selected_key: str | None = None
        self.image_path: str | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(h1("Dispositivos"))

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_list())
        split.addWidget(self._build_detail())
        split.setSizes([290, 910])
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)

        session.analysisChanged.connect(self._analysis)
        session.targetChanged.connect(self._target_changed)

        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.refresh()

    # --- Lista -------------------------------------------------------------

    def _build_list(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 8, 0)
        lay.addWidget(h2("USB conectados"))
        self.list = QListWidget()
        self.list.setObjectName("deviceList")
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._item_changed)
        lay.addWidget(self.list, 1)
        self.empty_hint = muted("Conecte un USB: aparecerá aquí automáticamente.")
        lay.addWidget(self.empty_hint)
        image = QPushButton("Abrir una imagen de USB…")
        image.setToolTip("Trabajar con una copia guardada (.img, .bin), sin el USB conectado.")
        image.clicked.connect(self._open_image)
        lay.addWidget(image)
        return w

    def poll(self) -> None:
        """Detecta conexiones y cambios. Consulta al sistema; no toca los USB."""
        try:
            snapshot = lsblk_snapshot()
        except FloppyBankError:
            return
        if snapshot != self._snapshot:
            self.refresh(snapshot)

    def refresh(self, snapshot: str | None = None) -> None:
        try:
            snapshot = snapshot if snapshot is not None else lsblk_snapshot()
            self.devs = list_devices(snapshot=snapshot)
        except FloppyBankError as exc:
            self.description.setText(str(exc))
            return
        self._snapshot = snapshot

        target = self.session.target
        if target and target.is_device and target.path not in {d.path for d in self.devs}:
            self.targetLost.emit()

        self.list.blockSignals(True)
        self.list.clear()
        for d in self.devs:
            name = f"{d.vendor} {d.model}".strip() or d.path
            kind = "Emulador de disquetes" if looks_like_bank(d) else (
                plural(len(d.part_entries), "partición", "particiones") if d.part_entries else "Sin particiones"
            )
            item = QListWidgetItem(f"{name}\n{human_size(d.size)} · {kind}\n{d.path}")
            item.setData(Qt.ItemDataRole.UserRole, d.path)
            self.list.addItem(item)
        if self.image_path:
            item = QListWidgetItem(f"Imagen guardada\n{Path(self.image_path).name}")
            item.setData(Qt.ItemDataRole.UserRole, IMAGE_KEY)
            self.list.addItem(item)
        self.empty_hint.setVisible(not self.devs)

        keys = [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]
        key = self.selected_key if self.selected_key in keys else (keys[0] if keys else None)
        if key is not None:
            self.list.setCurrentRow(keys.index(key))
        self.list.blockSignals(False)
        self.selected_key = key
        self._show_selected()

    def select_path(self, path: str) -> None:
        self.selected_key = path
        self.refresh()

    def _item_changed(self, item: QListWidgetItem | None) -> None:
        if item is not None:
            self.selected_key = item.data(Qt.ItemDataRole.UserRole)
            self._show_selected()

    def _open_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Imagen del dispositivo", "", "Imágenes (*.img *.bin *.raw);;Todos (*)")
        if path:
            self.openPath.emit(path)

    def _target_changed(self) -> None:
        target = self.session.target
        if target and not target.is_device:
            self.image_path = target.path
            self.selected_key = IMAGE_KEY
            self.refresh()
        elif target:
            self.selected_key = target.path
            self.refresh()

    # --- Detalle -----------------------------------------------------------

    def _build_detail(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 0, 0, 0)
        lay.setSpacing(8)
        self.title = h2("")
        lay.addWidget(self.title)
        self.description = muted("")
        lay.addWidget(self.description)

        self.mount_banner = QFrame()
        self.mount_banner.setObjectName("banner")
        mb = QHBoxLayout(self.mount_banner)
        mb.setContentsMargins(10, 6, 10, 6)
        self.mount_text = QLabel(
            "Este USB está montado. Abrir sus ficheros desde el explorador puede modificarlo, "
            "aunque solo los lea."
        )
        self.mount_text.setWordWrap(True)
        self.unmount_btn = QPushButton("Desmontar")
        self.unmount_btn.clicked.connect(self._unmount)
        mb.addWidget(self.mount_text, 1)
        mb.addWidget(self.unmount_btn)
        lay.addWidget(self.mount_banner)

        self.bar_title = muted("Particiones: lo que ve el ordenador")
        lay.addWidget(self.bar_title)
        self.bar = DiskBar()
        self.bar.segmentClicked.connect(self._segment_clicked)
        lay.addWidget(self.bar)

        self.table = make_table(["Zona", "Tipo", "Sistema", "Etiqueta", "Tamaño", "Usado", "Libre", "Inicio", "Montada en"])
        self.table.setMaximumHeight(150)
        self.table.itemSelectionChanged.connect(self._row_selected)
        lay.addWidget(self.table)
        self.table_note = muted("")
        lay.addWidget(self.table_note)

        actions = QHBoxLayout()
        self.analyze_btn = QPushButton("Analizar este USB")
        self.analyze_btn.setObjectName("primary")
        self.analyze_btn.setToolTip("Busca disquetes y comprueba su estado. Solo lee. Puede pedir su contraseña para acceder al USB.")
        self.analyze_btn.clicked.connect(self._analyze)
        backup = QPushButton("Hacer una copia de seguridad")
        backup.clicked.connect(lambda: self.navigate.emit(5))
        actions.addWidget(self.analyze_btn)
        actions.addWidget(backup)
        actions.addStretch(1)
        lay.addLayout(actions)

        self.results = QWidget()
        r = QVBoxLayout(self.results)
        r.setContentsMargins(0, 4, 0, 0)
        r.setSpacing(8)
        self.summary_frame = QFrame()
        sf = QVBoxLayout(self.summary_frame)
        sf.setContentsMargins(12, 8, 12, 8)
        self.summary_title = QLabel("")
        self.summary_title.setObjectName("h2")
        self.summary_points = QLabel("")
        self.summary_points.setWordWrap(True)
        self.steps_row = QHBoxLayout()
        sf.addWidget(self.summary_title)
        sf.addWidget(self.summary_points)
        sf.addLayout(self.steps_row)
        r.addWidget(self.summary_frame)
        r.addWidget(muted("Lo que hay realmente en el USB"))
        self.real_bar = DiskBar()
        r.addWidget(self.real_bar)
        r.addWidget(muted("Disquetes: cada cuadro es una posición. Pulse uno para verlo."))
        self.grid = SlotGrid()
        self.grid.slotClicked.connect(self.slotChosen)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.grid)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        r.addWidget(scroll, 1)
        r.addWidget(
            legend(
                [
                    ("con datos", SLOT_COLORS[SlotState.USED]),
                    ("vacío", SLOT_COLORS[SlotState.EMPTY]),
                    ("dañado", SLOT_COLORS[SlotState.DAMAGED]),
                    ("fin del banco", SLOT_COLORS[SlotState.TERMINATOR]),
                    ("más oscuro: oculto", "#111"),
                ]
            )
        )
        self.evidence = muted("")
        self.evidence.setToolTip("Indicios técnicos en los que se basa el análisis")
        r.addWidget(self.evidence)
        lay.addWidget(self.results, 1)
        # Sin resultados, el espacio sobrante queda abajo en lugar de separar los bloques.
        self.filler = QWidget()
        lay.addWidget(self.filler, 1)
        return w

    def _selected_is_target(self) -> bool:
        target = self.session.target
        if not target:
            return False
        return (self.selected_key == IMAGE_KEY and not target.is_device) or self.selected_key == target.path

    def _show_selected(self) -> None:
        key = self.selected_key
        self.current = next((d for d in self.devs if d.path == key), None)
        self.mount_banner.setVisible(False)
        if self.current is not None:
            d = self.current
            self.title.setText(f"{d.vendor} {d.model}".strip() + f" · {human_size(d.size)} · serie {d.serial or 'desconocida'}")
            self.description.setText(describe_device(d))
            self.layout_now = device_layout(d)
            self.mount_banner.setVisible(d.is_mounted)
            self.analyze_btn.setVisible(True)
        elif key == IMAGE_KEY and self.image_path:
            self.title.setText(f"Imagen: {Path(self.image_path).name}")
            self.analyze_btn.setVisible(False)
            try:
                with BlockSource(self.image_path) as src:
                    self.layout_now = layout_from_source(src)
                    self.title.setText(f"Imagen: {Path(self.image_path).name} · {human_size(src.size)}")
                self.description.setText(describe_layout(self.layout_now))
            except OSError as exc:
                self.layout_now = None
                self.description.setText(f"No se puede leer la imagen: {exc}")
        else:
            self.title.setText("Ningún USB conectado")
            self.description.setText("Conecte un USB o abra una imagen guardada.")
            self.layout_now = None
            self.analyze_btn.setVisible(False)
        self._show_layout()
        self._analysis()

    def _show_layout(self) -> None:
        layout = self.layout_now
        segments = layout.segments if layout else []
        self.bar.set_segments(segments)
        self.table.setRowCount(len(segments))
        for r, s in enumerate(segments):
            values = [
                s.name,
                s.type_name or s.kind.value,
                s.fstype or "—",
                s.label or "—",
                human_size(s.length),
                human_size(s.fs_used) if s.fs_used is not None else "—",
                human_size(s.fs_avail) if s.fs_avail is not None else "—",
                human_size(s.start) if s.start else "0",
                ", ".join(s.mountpoints) or "no",
            ]
            for c, v in enumerate(values):
                self.table.setItem(r, c, table_item(v))
        self.table.resizeColumnsToContents()
        if layout:
            note = f"Tabla de particiones: {layout.table}."
            self.table_note.setText(" ".join([note, *layout.notes]))
        else:
            self.table_note.setText("")

    def _segment_clicked(self, index: int) -> None:
        self.table.selectRow(index)

    def _row_selected(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.bar.select(row)

    def _analyze(self) -> None:
        if self.current:
            self.openPath.emit(self.current.path)

    def _unmount(self) -> None:
        d = self.current
        if d is None:
            return
        answer = QMessageBox.question(
            self,
            "Desmontar",
            f"¿Desmontar {d.path}?\n\nSe guardarán los cambios pendientes del sistema y se dejará de poder "
            "acceder desde el explorador. Linux también retirará su marca de «volumen en uso» del USB; "
            "no se tocan los disquetes.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            nodes = unmount_device(d)
        except FloppyBankError as exc:
            QMessageBox.critical(self, "Desmontar", str(exc))
            return
        self.session.audit.record("desmontar", d.path, volumenes=nodes)
        self.session.logChanged.emit()
        self.refresh()

    # --- Resultado del análisis ---------------------------------------------

    def _analysis(self) -> None:
        bank, diag = self.session.bank, self.session.diagnosis
        if not (bank and diag and self._selected_is_target()):
            self.results.setVisible(False)
            self.filler.setVisible(True)
            self.grid.set_bank(None)
            return
        self.results.setVisible(True)
        self.filler.setVisible(False)
        self.grid.set_bank(bank)
        summary = summarize(bank, diag)
        self.summary_frame.setObjectName(LEVEL_FRAMES[summary.level])
        self.summary_frame.style().unpolish(self.summary_frame)
        self.summary_frame.style().polish(self.summary_frame)
        self.summary_title.setText(summary.title)
        self.summary_points.setText("\n".join(summary.points))
        while self.steps_row.count():
            child = self.steps_row.takeAt(0)
            widget = child.widget()
            if widget:
                widget.deleteLater()
        for step in summary.next_steps:
            b = QPushButton(step.text)
            page = step.page
            b.clicked.connect(lambda _=False, p=page: self.navigate.emit(p))
            self.steps_row.addWidget(b)
        self.steps_row.addStretch(1)
        segs: list[Segment] = bank_segments(bank) if bank.is_bank else []
        self.real_bar.set_segments(segs)
        self.real_bar.setVisible(bool(segs) and any(s.kind is not SegmentKind.REST for s in segs))
        self.evidence.setText("Indicios: " + friendly(" · ".join(bank.evidence)) if bank.evidence else "")
