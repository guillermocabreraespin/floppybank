"""Clonación: copias completas, restauración, clonado y recuperación individual."""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...analysis.bank import scan_bank
from ...core.audit import default_dir
from ...core.blockio import BlockSource, Fingerprint
from ...core.devices import (
    assert_writable_target,
    get_device,
    list_devices,
    open_device,
)
from ...core.errors import FloppyBankError, SafetyError
from ...core.layout import SECTOR_SIZE, slot_offset
from ...fs.fat import parse_bpb
from ...ops.imaging import (
    BackupManifest,
    compare_sources,
    copy_to_working_image,
    create_backup,
    restore_image,
    verify_backup,
)
from ..session import Session
from ..widgets import h1, mono_font, muted
from ..workers import JobBar


class ClonePage(QWidget):
    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(h1("Clonación"))
        lay.addWidget(muted("Las copias se verifican por hash al terminar. Una imagen nunca sobrescribe a otra."))

        grid = QHBoxLayout()
        grid.addWidget(self._box_backup())
        grid.addWidget(self._box_restore())
        lay.addLayout(grid)
        lay.addWidget(self._box_tools())

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(mono_font(10))
        lay.addWidget(self.output, 1)
        self.job = JobBar()
        self.job.error.connect(lambda m: QMessageBox.warning(self, "Clonación", m))
        lay.addWidget(self.job)

    # --- Copia ------------------------------------------------------------

    def _box_backup(self) -> QGroupBox:
        box = QGroupBox("Crear imagen completa")
        form = QVBoxLayout(box)
        form.addWidget(muted("Copia el objetivo abierto (dispositivo o imagen) a un fichero disperso."))
        b = QPushButton("Crear copia del objetivo…")
        b.setObjectName("primary")
        b.clicked.connect(self._backup)
        form.addWidget(b)
        v = QPushButton("Verificar una copia…")
        v.clicked.connect(self._verify)
        form.addWidget(v)
        w = QPushButton("Crear copia de trabajo escribible…")
        w.clicked.connect(self._workcopy)
        form.addWidget(w)
        return box

    def _backup(self) -> None:
        s = self.session
        if s.source is None or s.target is None:
            QMessageBox.information(self, "Copia", "Abra primero un dispositivo o una imagen")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Guardar copia", "dispositivo.img", "Imágenes (*.img)")
        if not path:
            return
        out = Path(path)
        src = s.source
        serial = s.target.device.serial if s.target.device else ""

        def work(cancel, progress):  # type: ignore[no-untyped-def]
            return create_backup(src, out, serial=serial, cancel=cancel, progress=progress, audit=s.audit)

        def done(m: BackupManifest) -> None:
            if s.target:
                s.target.backup_image = out
            s.logChanged.emit()
            self.output.setPlainText(
                f"Copia verificada: {out}\nSHA-256: {m.sha256}\nTamaño: {m.size} B\n"
                f"Regiones ilegibles: {len(m.bad_regions)}"
            )

        self.job.start("Creando copia…", work, done)

    def _verify(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Copia", "", "Imágenes (*.img *.bin);;Todos (*)")
        if not path:
            return

        def work(cancel, progress):  # type: ignore[no-untyped-def]
            return verify_backup(Path(path), cancel=cancel)

        self.job.start(
            "Verificando…", work,
            lambda ok: self.output.setPlainText(("Copia correcta: " if ok else "NO COINCIDE CON SU MANIFIESTO: ") + path),
            lambda m: self.output.setPlainText(f"No se pudo verificar: {m}"),
        )

    def _workcopy(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "Imagen original", "", "Imágenes (*.img *.bin);;Todos (*)")
        if not src:
            return
        dst, _ = QFileDialog.getSaveFileName(self, "Copia de trabajo", str(Path(src).with_suffix(".trabajo.img")))
        if not dst:
            return
        self.job.start(
            "Copiando…",
            lambda c, p: copy_to_working_image(Path(src), Path(dst)),
            lambda r: self.output.setPlainText(f"Copia de trabajo: {r}\nÁbrala en Dispositivos para repararla."),
        )

    # --- Restauración y clonado ------------------------------------------

    def _box_restore(self) -> QGroupBox:
        box = QGroupBox("Restaurar o clonar en un USB")
        form = QFormLayout(box)
        self.device = QComboBox()
        refresh = QPushButton("Actualizar")
        refresh.clicked.connect(self._refresh)
        row = QHBoxLayout()
        row.addWidget(self.device, 1)
        row.addWidget(refresh)
        form.addRow("Destino", row)
        self.image = QLineEdit()
        pick = QPushButton("Elegir…")
        pick.clicked.connect(self._pick_image)
        row2 = QHBoxLayout()
        row2.addWidget(self.image, 1)
        row2.addWidget(pick)
        form.addRow("Imagen", row2)
        self.safety = QLineEdit()
        pick2 = QPushButton("Elegir…")
        pick2.clicked.connect(self._pick_safety)
        row3 = QHBoxLayout()
        row3.addWidget(self.safety, 1)
        row3.addWidget(pick2)
        form.addRow("Copia del destino", row3)
        warn = QFrame()
        warn.setObjectName("banner")
        w = QVBoxLayout(warn)
        w.addWidget(QLabel("Exige una copia verificada del destino, y que esté desmontado."))
        form.addRow(warn)
        self.restore_btn = QPushButton("Escribir imagen en el USB…")
        self.restore_btn.setObjectName("danger")
        self.restore_btn.clicked.connect(self._restore)
        form.addRow(self.restore_btn)
        self._refresh()
        self.session.readOnlyChanged.connect(lambda v: self.restore_btn.setEnabled(not v))
        self.restore_btn.setEnabled(not self.session.read_only)
        return box

    def _refresh(self) -> None:
        self.device.clear()
        try:
            for d in list_devices():
                self.device.addItem(d.display, d.path)
        except FloppyBankError as exc:
            self.output.setPlainText(str(exc))

    def _pick_image(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, "Imagen a escribir", "", "Imágenes (*.img *.bin);;Todos (*)")
        if p:
            self.image.setText(p)

    def _pick_safety(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, "Copia del destino", "", "Imágenes (*.img *.bin);;Todos (*)")
        if p:
            self.safety.setText(p)

    def _restore(self) -> None:
        s = self.session
        try:
            if s.read_only:
                raise SafetyError("Modo de solo lectura activo")
            dev_path = self.device.currentData()
            image = Path(self.image.text().strip())
            safety = Path(self.safety.text().strip())
            if not dev_path or not image.is_file() or not safety.is_file():
                raise FloppyBankError("Indique destino, imagen y copia del destino")
            dev = get_device(dev_path)
            assert_writable_target(dev, dev.serial, dev.size)
            manifest = BackupManifest.load(safety)
            if manifest.size != dev.size or (manifest.serial and manifest.serial != dev.serial):
                raise SafetyError("La copia indicada no corresponde a este dispositivo")
            with BlockSource(image) as im:
                if im.size > dev.size:
                    raise SafetyError("La imagen no cabe en el destino")
        except (FloppyBankError, OSError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "Restaurar", str(exc))
            return
        answer, ok = QInputDialog.getText(
            self,
            "Confirmar escritura en dispositivo físico",
            f"Se sobrescribirá:\n{dev.display}\ncon {image.name}\n\nEscriba la serie {dev.serial} para confirmar:",
        )
        if not ok or answer.strip() != dev.serial:
            s.audit.record("restauración cancelada", dev_path)
            s.logChanged.emit()
            return

        def work(cancel, progress):  # type: ignore[no-untyped-def]
            if not verify_backup(safety, cancel=cancel):
                raise SafetyError("La copia del destino no coincide con su manifiesto")
            fd = open_device(dev_path, write=True)
            try:
                with BlockSource(dev_path, fd=os.dup(fd)) as cur:
                    fp = Fingerprint.take(cur, dev.serial)
                return restore_image(
                    image, dev_path, fp, manifest.sha256, default_dir() / "journals",
                    allow_block_device=True, fd=fd, cancel=cancel, progress=progress, audit=s.audit,
                )
            finally:
                os.close(fd)

        def done(written: int) -> None:
            s.logChanged.emit()
            self.output.setPlainText(f"Escritos y verificados {written} B en {dev.display}")

        self.job.start("Escribiendo en el USB…", work, done)

    # --- Otras herramientas ----------------------------------------------

    def _box_tools(self) -> QGroupBox:
        box = QGroupBox("Recuperar y comparar sin conectar el dispositivo")
        row = QHBoxLayout(box)
        row.addWidget(QLabel("Posición"))
        self.rec_slot = QSpinBox()
        self.rec_slot.setRange(0, 99999)
        row.addWidget(self.rec_slot)
        rec = QPushButton("Recuperar disquete desde una copia…")
        rec.clicked.connect(self._recover)
        row.addWidget(rec)
        row.addSpacing(16)
        cmp_btn = QPushButton("Comparar dos imágenes o dispositivos…")
        cmp_btn.clicked.connect(self._compare)
        row.addWidget(cmp_btn)
        row.addStretch(1)
        return box

    def _recover(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "Copia completa", "", "Imágenes (*.img *.bin);;Todos (*)")
        if not src:
            return
        slot = self.rec_slot.value()
        try:
            with BlockSource(src) as s:
                base = slot_offset(slot)
                bpb = parse_bpb(s.read(base, SECTOR_SIZE))
                if bpb is None:
                    raise FloppyBankError(f"El slot {slot} no tiene un sector de arranque válido")
                dst, _ = QFileDialog.getSaveFileName(self, "Guardar disquete", f"slot{slot:03d}.dsk")
                if not dst:
                    return
                data = s.read(base, bpb.total_sectors * bpb.bytes_per_sector)
                with open(dst, "wb") as f:
                    f.write(data)
        except (FloppyBankError, OSError) as exc:
            QMessageBox.critical(self, "Recuperar", str(exc))
            return
        self.output.setPlainText(f"Disquete del slot {slot} guardado en {dst} ({len(data)} B)")

    def _compare(self) -> None:
        a, _ = QFileDialog.getOpenFileName(self, "Primera imagen")
        if not a:
            return
        b, _ = QFileDialog.getOpenFileName(self, "Segunda imagen")
        if not b:
            return

        def work(cancel, progress):  # type: ignore[no-untyped-def]
            with BlockSource(a) as sa, BlockSource(b) as sb:
                d = compare_sources(sa, sb, cancel=cancel, progress=progress)
                ba, bb = scan_bank(sa, deep=False), scan_bank(sb, deep=False)
            return d, ba, bb

        def done(result: tuple) -> None:
            d, ba, bb = result
            lines = [
                f"A: {a}\nB: {b}",
                f"Tamaños: {d.size_a} / {d.size_b} B",
                "IDÉNTICOS" if d.identical else f"~{d.differing_bytes_estimate} bytes distintos en {len(d.differing_slots)} slots",
                f"MAX BLOCK A/B: {ba.declared_max_block} / {bb.declared_max_block}",
                f"Slots distintos: {d.differing_slots[:80]}",
            ]
            lines += [f"  {s:#012x} - {e:#012x}" for s, e in d.differing_regions[:40]]
            self.output.setPlainText("\n".join(lines))

        self.job.start("Comparando…", work, done)
