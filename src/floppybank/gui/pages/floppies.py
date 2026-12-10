"""Disquetes: posiciones del banco y biblioteca de imágenes locales."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...analysis.bank import SlotInfo
from ...core.errors import FloppyBankError, SafetyError
from ...core.layout import GEOMETRIES, GEOMETRY_BY_KEY, SECTOR_SIZE, VENDOR_GEOMETRIES
from ...formats.imagefile import compare_bytes, inspect_image, load_raw
from ...fs.fat import FatVolume
from ...fs.fatformat import format_image
from ...ops import repair as rp
from ..session import Session
from ..theme import SLOT_COLORS, human_size
from ..widgets import h1, make_table, mono_font, muted, table_item

IMAGE_FILTER = "Disquetes (*.dsk *.img *.ima *.flp *.vfd *.imd *.vhd *.bin);;Todos (*)"


class FloppiesPage(QWidget):
    planReady = Signal(object)

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        self.visible_slots: list[SlotInfo] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(h1("Disquetes"))
        tabs = QTabWidget()
        tabs.addTab(self._build_positions(), "Posiciones del banco")
        tabs.addTab(self._build_library(), "Biblioteca de imágenes")
        lay.addWidget(tabs, 1)
        session.analysisChanged.connect(self.refresh)

    # --- Posiciones -------------------------------------------------------

    def _build_positions(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.show_all = QCheckBox("Mostrar también los discos ocultos (con datos, pero que el emulador no puede seleccionar)")
        self.show_all.setChecked(True)
        self.show_all.toggled.connect(self.refresh)
        row.addWidget(self.show_all)
        row.addStretch(1)
        lay.addLayout(row)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.table = make_table(["Posición", "Estado", "Etiqueta", "Geometría", "Ficheros", "Tamaño", "Actualizado"])
        self.table.itemSelectionChanged.connect(self._selected)
        split.addWidget(self.table)

        right = QWidget()
        r = QVBoxLayout(right)
        r.setContentsMargins(8, 0, 0, 0)
        self.info = muted("Seleccione una posición")
        r.addWidget(self.info)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Fichero", "Tamaño", "Attr", "Fecha"])
        r.addWidget(self.tree, 1)
        split.addWidget(right)
        split.setSizes([620, 460])
        lay.addWidget(split, 1)

        actions = QHBoxLayout()
        spec: list[tuple[str, Callable[[], None]]] = [
            ("Exportar imagen…", self._export),
            ("Extraer ficheros…", self._extract),
            ("Importar imagen…", self._import),
            ("Duplicar en…", self._duplicate),
            ("Renombrar…", self._rename),
            ("Formatear…", self._format),
        ]
        self.action_buttons: list[QPushButton] = []
        for text, fn in spec:
            b = QPushButton(text)
            b.clicked.connect(self._guard(fn))
            actions.addWidget(b)
            self.action_buttons.append(b)
        actions.addStretch(1)
        lay.addLayout(actions)
        lay.addWidget(muted("Las acciones que escriben pasan por la confirmación con previsualización y exigen salir del modo de solo lectura."))
        return w

    def _guard(self, fn: Callable[[], None]) -> Callable[[], None]:
        def run() -> None:
            try:
                fn()
            except (FloppyBankError, OSError) as exc:
                QMessageBox.critical(self, "Disquetes", str(exc))

        return run

    def refresh(self) -> None:
        bank = self.session.bank
        self.table.setRowCount(0)
        self.tree.clear()
        if not bank:
            self.visible_slots = []
            return
        self.visible_slots = [
            s for s in bank.slots if s.in_range or (self.show_all.isChecked() and s.has_content)
        ]
        self.table.setRowCount(len(self.visible_slots))
        for r, s in enumerate(self.visible_slots):
            color = SLOT_COLORS[s.state] if s.state.value != "vacío" else None
            self.table.setItem(r, 0, table_item(f"{s.index}{'' if s.in_range else ' (oculta)'}"))
            self.table.setItem(r, 1, table_item(s.state.value, color))
            self.table.setItem(r, 2, table_item(s.label))
            self.table.setItem(r, 3, table_item(s.geometry.name if s.geometry else "—"))
            self.table.setItem(r, 4, table_item(s.file_count, align_right=True))
            self.table.setItem(r, 5, table_item(human_size(s.bytes_used) if s.bytes_used else "", align_right=True))
            self.table.setItem(r, 6, table_item(s.update_time))
        self.table.resizeColumnsToContents()

    def select_slot(self, index: int) -> None:
        for r, s in enumerate(self.visible_slots):
            if s.index == index:
                self.table.selectRow(r)
                return

    def _current(self) -> SlotInfo:
        row = self.table.currentRow()
        if not 0 <= row < len(self.visible_slots):
            raise FloppyBankError("Seleccione una posición")
        return self.visible_slots[row]

    def _selected(self) -> None:
        self.tree.clear()
        row = self.table.currentRow()
        if not 0 <= row < len(self.visible_slots):
            return
        s = self.visible_slots[row]
        parts = [f"Posición {s.index}, en el byte {s.offset:#x}"]
        if s.bpb:
            p = s.bpb
            parts.append(
                f"{p.total_sectors} sectores · {p.cylinders} cil. · {p.heads} cab. · {p.sectors_per_track} sec/pista · "
                f"{p.kind.value} · OEM {p.oem.decode('latin1').strip()} · medio {p.media:#x}"
            )
        parts.extend(s.fat_issues[:6])
        self.info.setText("\n".join(parts))
        if s.report:
            nodes: dict[str, QTreeWidgetItem] = {}
            for e in s.report.entries:
                if e.is_volume or e.name in (".", ".."):
                    continue
                parent_path = e.path.rpartition("/")[0]
                item = QTreeWidgetItem(
                    [
                        (e.name + "  (borrado)") if e.deleted else e.name,
                        "" if e.is_dir else str(e.size),
                        f"{e.attr:02x}",
                        e.timestamp,
                    ]
                )
                parent = nodes.get(parent_path)
                if parent:
                    parent.addChild(item)
                else:
                    self.tree.addTopLevelItem(item)
                nodes[e.path] = item
            self.tree.expandAll()
            self.tree.resizeColumnToContents(0)

    def _image_bytes(self, s: SlotInfo) -> bytes:
        assert self.session.source is not None
        if s.bpb is None:
            raise FloppyBankError(f"El slot {s.index} no tiene BPB: use Ingeniería inversa para volcarlo")
        return self.session.source.read(s.offset, s.bpb.total_sectors * s.bpb.bytes_per_sector)

    def _export(self) -> None:
        s = self._current()
        path, _ = QFileDialog.getSaveFileName(self, "Exportar imagen", f"slot{s.index:03d}.dsk", IMAGE_FILTER)
        if not path:
            return
        out = Path(path)
        data = self._image_bytes(s)
        with open(out, "wb") as f:
            f.write(data)
        digest = hashlib.sha256(data).hexdigest()
        assert self.session.target is not None
        self.session.audit.record("exportar", self.session.target.path, slot=s.index, salida=str(out), sha256=digest)
        self.session.logChanged.emit()
        QMessageBox.information(self, "Exportar", f"{len(data)} B escritos.\nSHA-256: {digest}")

    def _extract(self) -> None:
        s = self._current()
        directory = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if not directory:
            return
        vol = FatVolume(self._image_bytes(s), s.bpb)
        root = Path(directory) / f"slot{s.index:03d}"
        count = 0
        root_resolved = root.resolve()
        for e in vol.walk():
            if e.deleted or e.is_volume or e.name in (".", ".."):
                continue
            target = (root / e.path).resolve()
            # Un directorio corrupto no debe poder escribir fuera de la carpeta elegida.
            if not target.is_relative_to(root_resolved):
                raise SafetyError(f"Ruta no válida en el directorio: {e.path!r}")
            if e.is_dir:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(vol.read_file(e))
                count += 1
        QMessageBox.information(self, "Extraer", f"{count} ficheros en {root}")

    def _apply(self, action: rp.RepairAction) -> None:
        assert self.session.target is not None
        plan = rp.RepairPlan(self.session.target.path, [action])
        journal = self.session.apply_plan_guarded(plan, self)
        if journal:
            self.planReady.emit(journal)

    def _import(self) -> None:
        s = self._current()
        path, _ = QFileDialog.getOpenFileName(self, "Imagen a importar", "", IMAGE_FILTER)
        if not path:
            return
        info = inspect_image(path)
        if not info.convertible:
            raise FloppyBankError(f"{info.kind.value}: " + "; ".join(info.notes))
        if info.geometry is None or info.geometry.vendor_type is None:
            msg = f"{Path(path).name} no es uno de los formatos del gestor original (1,44 MB, 1,2 MB y 720 KB)."
            if QMessageBox.question(self, "Formato", msg + "\n¿Continuar?") != QMessageBox.StandardButton.Yes:
                return
        assert self.session.source is not None
        self._apply(rp.action_import_image(self.session.source, s.index, load_raw(path, info.kind), Path(path).name))

    def _duplicate(self) -> None:
        s = self._current()
        bank = self.session.bank
        assert bank is not None and self.session.source is not None
        dest, ok = QInputDialog.getInt(self, "Duplicar", "Posición de destino:", 0, 0, bank.capacity_slots - 1)
        if not ok:
            return
        if dest == s.index:
            raise FloppyBankError("El origen y el destino son el mismo slot")
        if s.bpb is None:
            raise FloppyBankError("El origen no tiene BPB")
        size = s.bpb.total_sectors * s.bpb.bytes_per_sector
        self._apply(rp.action_restore_from_slot(self.session.source, s.index, dest, size))

    def _rename(self) -> None:
        s = self._current()
        assert self.session.source is not None
        name, ok = QInputDialog.getText(self, "Renombrar", "Etiqueta de volumen (hasta 11 caracteres):", text=s.label)
        if ok and name:
            self._apply(rp.action_relabel(self.session.source, s.index, name))

    def _format(self) -> None:
        s = self._current()
        assert self.session.source is not None
        names = [g.name for g in VENDOR_GEOMETRIES]
        name, ok = QInputDialog.getItem(self, "Formatear", "Formato:", names, 0, False)
        if ok:
            geo = next(g for g in VENDOR_GEOMETRIES if g.name == name)
            self._apply(rp.action_format(self.session.source, s.index, geo.key))

    # --- Biblioteca -------------------------------------------------------

    def _build_library(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.lib_dir = QLineEdit()
        self.lib_dir.setPlaceholderText("Carpeta con imágenes")
        browse = QPushButton("Elegir carpeta…")
        browse.clicked.connect(self._choose_lib)
        row.addWidget(self.lib_dir, 1)
        row.addWidget(browse)
        lay.addLayout(row)

        self.lib = make_table(["Fichero", "Formato", "Tamaño", "Geometría", "Sistema", "OEM", "SHA-256", "Notas"])
        self.lib.itemSelectionChanged.connect(self._lib_selected)
        lay.addWidget(self.lib, 2)
        self.lib_info = QPlainTextEdit()
        self.lib_info.setReadOnly(True)
        self.lib_info.setFont(mono_font(10))
        lay.addWidget(self.lib_info, 1)

        actions = QHBoxLayout()
        for text, fn in (
            ("Crear imagen nueva…", self._create),
            ("Verificar", self._verify),
            ("Comparar con…", self._compare_lib),
            ("Duplicar…", self._dup_file),
            ("Renombrar…", self._rename_file),
        ):
            b = QPushButton(text)
            b.clicked.connect(self._guard(fn))
            actions.addWidget(b)
        actions.addStretch(1)
        lay.addLayout(actions)
        self.lib_paths: list[Path] = []
        return w

    def _choose_lib(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Carpeta de imágenes", self.lib_dir.text())
        if d:
            self.lib_dir.setText(d)
            self.load_library(Path(d))

    def load_library(self, directory: Path) -> None:
        exts = {".dsk", ".img", ".ima", ".flp", ".vfd", ".imd", ".vhd", ".bin", ".td0"}
        self.lib_paths = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in exts)
        self.lib.setRowCount(len(self.lib_paths))
        for r, p in enumerate(self.lib_paths):
            # Una imagen de dispositivo no se trata como disquete: solo se identifica su tamaño.
            size = p.stat().st_size
            if size > 8 * 1024 * 1024:
                row = [p.name, "imagen de dispositivo", human_size(size), "—", "—", "—", "", "Ábrala desde Dispositivos"]
            else:
                try:
                    info = inspect_image(p)
                    digest = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
                    row = [
                        p.name,
                        info.kind.value,
                        human_size(size),
                        info.geometry.name if info.geometry else "—",
                        info.fs_type,
                        info.bpb.oem.decode("latin1").strip() if info.bpb else "—",
                        digest,
                        "; ".join(info.notes),
                    ]
                except FloppyBankError as exc:
                    row = [p.name, "error", human_size(size), "—", "—", "—", "", str(exc)]
            for c, v in enumerate(row):
                self.lib.setItem(r, c, table_item(v))
        self.lib.resizeColumnsToContents()

    def _lib_current(self) -> Path:
        r = self.lib.currentRow()
        if not 0 <= r < len(self.lib_paths):
            raise FloppyBankError("Seleccione una imagen")
        return self.lib_paths[r]

    def _lib_selected(self) -> None:
        r = self.lib.currentRow()
        if not 0 <= r < len(self.lib_paths) or self.lib_paths[r].stat().st_size > 8 * 1024 * 1024:
            return
        self.lib_info.setPlainText(describe_image(self.lib_paths[r]))

    def _verify(self) -> None:
        self.lib_info.setPlainText(describe_image(self._lib_current()))

    def _create(self) -> None:
        dlg = CreateImageDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Crear imagen", dlg.label.text() or "nueva.img", IMAGE_FILTER)
        if not path:
            return
        out = Path(path)
        if out.exists():
            raise SafetyError(f"{out} ya existe")
        geo = GEOMETRY_BY_KEY[dlg.geometry.currentData()]
        out.write_bytes(format_image(geo, dlg.label.text(), fill=dlg.fill.value()))
        self.load_library(out.parent)
        self.lib_dir.setText(str(out.parent))

    def _compare_lib(self) -> None:
        a = self._lib_current()
        path, _ = QFileDialog.getOpenFileName(self, "Comparar con", str(a.parent), IMAGE_FILTER)
        if not path:
            return
        diffs, sample = compare_bytes(load_raw(a), load_raw(path))
        lines = [f"{a.name} / {Path(path).name}: {diffs} bytes distintos"]
        lines += [f"{off:#010x} (sector {off // SECTOR_SIZE}): {x:02x} != {y:02x}" for off, x, y in sample[:200]]
        self.lib_info.setPlainText("\n".join(lines))

    def _dup_file(self) -> None:
        a = self._lib_current()
        path, _ = QFileDialog.getSaveFileName(self, "Duplicar", str(a.with_name(a.stem + "_copia" + a.suffix)))
        if not path:
            return
        out = Path(path)
        if out.exists():
            raise SafetyError(f"{out} ya existe")
        out.write_bytes(a.read_bytes())
        self.load_library(a.parent)

    def _rename_file(self) -> None:
        a = self._lib_current()
        name, ok = QInputDialog.getText(self, "Renombrar", "Nuevo nombre:", text=a.name)
        if ok and name and name != a.name:
            out = a.with_name(Path(name).name)
            if out.exists():
                raise SafetyError(f"{out} ya existe")
            a.rename(out)
            self.load_library(a.parent)


def describe_image(path: Path) -> str:
    """Informe técnico de una imagen, con verificación de su sistema de ficheros."""
    info = inspect_image(path)
    lines = [f"Fichero: {path}", f"Formato: {info.kind.value}", f"Tamaño: {info.file_size} B (lógico {info.logical_size} B)"]
    if info.bpb:
        p = info.bpb
        lines += [
            f"Capacidad declarada: {p.total_sectors * p.bytes_per_sector} B",
            f"Sectores: {p.total_sectors}  Pistas (cilindros): {p.cylinders}  Cabezales: {p.heads}  Sectores/pista: {p.sectors_per_track}",
            f"Sistema: {p.kind.value}  Clústeres: {p.cluster_count}  Sectores/clúster: {p.sectors_per_cluster}  Medio: {p.media:#x}",
            f"OEM: {p.oem!r}",
        ]
    for note in info.notes:
        lines.append(f"Nota: {note}")
    if info.convertible and info.bpb:
        raw = load_raw(path, info.kind)
        if len(raw) >= info.bpb.total_sectors * info.bpb.bytes_per_sector:
            rep = FatVolume(raw, info.bpb).check()
            lines.append(
                f"Integridad FAT: {'correcta' if rep.ok else 'CON ERRORES'}; usados {rep.used_clusters}, "
                f"libres {rep.free_clusters}, defectuosos {rep.bad_clusters}, perdidos {rep.lost_clusters}"
            )
            lines += [f"  [{i.severity}] {i.message}" for i in rep.issues]
            lines.append("Ficheros:")
            lines += [
                f"  {e.attr:02x} {e.size:8d} {e.timestamp:19} {e.path}{' (borrado)' if e.deleted else ''}"
                for e in rep.entries
                if e.name not in (".", "..")
            ]
    return "\n".join(lines)


class CreateImageDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Crear imagen")
        form = QFormLayout(self)
        self.geometry = QComboBox()
        for g in GEOMETRIES:
            self.geometry.addItem(f"{g.name} ({g.cylinders}/{g.heads}/{g.sectors_per_track})", g.key)
        self.label = QLineEdit()
        self.label.setMaxLength(11)
        self.fill = QSpinBox()
        self.fill.setRange(0, 255)
        self.fill.setValue(0xF6)
        self.fill.setDisplayIntegerBase(16)
        self.fill.setPrefix("0x")
        form.addRow("Geometría", self.geometry)
        form.addRow("Etiqueta", self.label)
        form.addRow("Relleno de datos", self.fill)
        form.addRow(QLabel("El gestor original usa 0xF6."))
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        form.addRow(box)
