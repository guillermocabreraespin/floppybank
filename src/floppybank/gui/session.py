"""Estado de la aplicación y puerta única para cualquier escritura desde la interfaz."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..analysis.backup import BackupDisk, load_backup_tree
from ..analysis.bank import BankReport, scan_bank
from ..analysis.diagnostics import Diagnosis, diagnose
from ..core.audit import AuditLog, default_dir
from ..core.blockio import BlockSource, Fingerprint
from ..core.devices import (
    DeviceInfo,
    assert_writable_target,
    get_device,
    open_device,
)
from ..core.errors import SafetyError
from ..ops import repair as rp
from ..ops.imaging import BackupManifest, verify_backup
from .widgets import mono_font


@dataclass
class Target:
    """Lo que se está analizando, tal como era al seleccionarlo."""

    path: str
    is_device: bool
    fingerprint: Fingerprint
    device: DeviceInfo | None = None
    backup_image: Path | None = None

    @property
    def display(self) -> str:
        return self.device.display if self.device else self.path


class Session(QObject):
    """Modelo compartido por todas las páginas."""

    targetChanged = Signal()
    analysisChanged = Signal()
    readOnlyChanged = Signal(bool)
    logChanged = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.audit = AuditLog()
        self.target: Target | None = None
        self.source: BlockSource | None = None
        self.bank: BankReport | None = None
        self.diagnosis: Diagnosis | None = None
        self.backups: dict[int, BackupDisk] | None = None
        self.backup_dir: Path | None = None
        self._read_only = True

    @property
    def read_only(self) -> bool:
        return self._read_only

    def set_read_only(self, value: bool) -> None:
        self._read_only = value
        self.audit.record("modo", result="solo lectura" if value else "escritura habilitada")
        self.readOnlyChanged.emit(value)
        self.logChanged.emit()

    def open_target(self, path: str) -> None:
        """Abre siempre en solo lectura."""
        self.close_target()
        is_device = path.startswith("/dev/")
        device = get_device(path) if is_device else None
        fd = open_device(path) if is_device else None
        src = BlockSource(path, fd=fd)
        self.source = src
        self.target = Target(
            path,
            is_device,
            Fingerprint.take(src, device.serial if device else ""),
            device,
        )
        self.bank = None
        self.diagnosis = None
        self.audit.record("abrir", path, solo_lectura=True, size=src.size)
        self.targetChanged.emit()
        self.logChanged.emit()

    def close_target(self) -> None:
        if self.source:
            self.source.close()
        self.source = None
        self.target = None
        self.bank = None
        self.diagnosis = None

    def load_backups(self, directory: Path | None) -> None:
        self.backup_dir = directory
        self.backups = load_backup_tree(directory) if directory else None

    def run_analysis(self, cancel=None, progress=None) -> tuple[BankReport, Diagnosis]:  # type: ignore[no-untyped-def]
        assert self.source is not None
        bank = scan_bank(self.source, cancel=cancel, progress=progress)
        return bank, diagnose(self.source, bank, self.backups)

    def set_analysis(self, result: tuple[BankReport, Diagnosis]) -> None:
        self.bank, self.diagnosis = result
        self.analysisChanged.emit()

    def reopen(self) -> None:
        """Tras escribir: reabre y refresca la huella, para que refleje el nuevo estado."""
        if not self.target:
            return
        path = self.target.path
        backup = self.target.backup_image
        self.open_target(path)
        if self.target:
            self.target.backup_image = backup

    def apply_plan_guarded(self, plan: rp.RepairPlan, parent: QWidget) -> Path | None:
        """Única vía de escritura de la interfaz. Aplica todas las barreras de seguridad."""
        if self.target is None or self.source is None:
            raise SafetyError("No hay ningún objetivo abierto")
        if self._read_only:
            raise SafetyError("La aplicación está en modo de solo lectura. Desactívelo arriba para continuar.")
        target = self.target
        writes = plan.selected_writes()
        if not writes:
            raise SafetyError("No hay acciones seleccionadas")

        preview = rp.preview(self.source, plan)

        fd: int | None = None
        backup_sha: str | None = None
        allow_device = False
        if target.is_device:
            assert target.device is not None
            fresh = get_device(target.path)
            assert_writable_target(fresh, target.device.serial, target.device.size)
            backup_sha = self._require_backup(target, parent)
            if backup_sha is None:
                return None
            allow_device = True

        dialog = ConfirmDialog(target, plan, preview, parent)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.audit.record("reparación cancelada", target.path)
            self.logChanged.emit()
            return None

        if target.is_device:
            fd = open_device(target.path, write=True)
        try:
            journal = rp.apply_plan(
                plan,
                target.path,
                target.fingerprint,
                default_dir() / "journals",
                backup_sha256=backup_sha,
                allow_block_device=allow_device,
                fd=fd,
                audit=self.audit,
            )
        finally:
            if fd is not None:
                os.close(fd)
        self.reopen()
        self.logChanged.emit()
        return journal

    def _require_backup(self, target: Target, parent: QWidget) -> str | None:
        """Exige una copia verificada del mismo dispositivo y con su mismo tamaño."""
        path = target.backup_image
        if path is None:
            chosen, _ = QFileDialog.getOpenFileName(
                parent, "Copia de seguridad completa de este dispositivo", str(Path.home()), "Imágenes (*.img *.bin);;Todos (*)"
            )
            if not chosen:
                return None
            path = Path(chosen)
        manifest = BackupManifest.load(path)
        assert target.device is not None
        if manifest.size != target.device.size:
            raise SafetyError("La copia no tiene el tamaño de este dispositivo")
        if manifest.serial and manifest.serial != target.device.serial:
            raise SafetyError(f"La copia es de otro dispositivo (serie {manifest.serial})")
        if not verify_backup(path):
            raise SafetyError("La copia no coincide con su manifiesto")
        target.backup_image = path
        return manifest.sha256


class ConfirmDialog(QDialog):
    """Muestra exactamente lo que se va a escribir y pide confirmación expresa."""

    def __init__(self, target: Target, plan: rp.RepairPlan, preview: list[rp.PreviewEntry], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Confirmar escritura")
        self.resize(760, 520)
        self.required = target.device.serial if target.device else Path(target.path).name
        lay = QVBoxLayout(self)

        banner = QFrame()
        banner.setObjectName("bannerDanger" if target.is_device else "banner")
        b = QVBoxLayout(banner)
        title = QLabel(("DISPOSITIVO FÍSICO: " if target.is_device else "Imagen: ") + target.display)
        title.setWordWrap(True)
        b.addWidget(title)
        lay.addWidget(banner)

        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setFont(mono_font(10))
        lines: list[str] = []
        for a in plan.actions:
            if a.selected:
                lines.append(f"• {a.title}\n    {a.rationale}")
                if a.destructive_note:
                    lines.append(f"    ATENCIÓN: {a.destructive_note}")
        lines.append("\nEscrituras:")
        total = 0
        destructive = False
        for p in preview:
            total += p.changed_sectors
            destructive = destructive or p.overwrites_nonblank
            lines.append(
                f"  {p.offset:#012x}  {p.length:8d} B  cambian {p.changed_bytes:8d} B en "
                f"{p.changed_sectors:5d} sectores  {p.description}"
            )
        lines.append(f"\nSectores que cambiarían: {total}")
        text.setPlainText("\n".join(lines))
        lay.addWidget(text, 1)

        if destructive:
            warn = QLabel("Se sobrescribirán sectores que ahora contienen datos.")
            warn.setStyleSheet("color: #e5534b; font-weight: 600;")
            lay.addWidget(warn)

        lay.addWidget(QLabel(f"Para confirmar, escriba: <b>{self.required}</b>"))
        self.field = QLineEdit()
        lay.addWidget(self.field)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.addButton("Escribir", QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName("danger")
        self.ok.setEnabled(False)
        self.field.textChanged.connect(lambda t: self.ok.setEnabled(t.strip() == self.required))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
