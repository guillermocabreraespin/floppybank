"""Copias en forma de árbol que produce el gestor (``FLOPPYnnn/``) y su relación con el banco."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..fs.fat import FatVolume
from .bank import BankReport, SlotInfo

DIR_RE = re.compile(r"^(?:FLOPPY|FIMG)(\d{3})$", re.IGNORECASE)
ZIP_DIR_RE = re.compile(r"^disco_(\d+)$", re.IGNORECASE)


@dataclass
class BackupDisk:
    """Un disquete respaldado como árbol de ficheros."""

    slot: int
    path: Path
    files: dict[str, tuple[int, str]] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.files

    @property
    def has_only_info(self) -> bool:
        return set(self.files) == {"INFO"}


@dataclass
class SlotComparison:
    slot: int
    backup: BackupDisk | None
    missing_on_device: list[str]
    extra_on_device: list[str]
    different: list[str]
    identical: list[str]

    @property
    def matches(self) -> bool:
        return bool(self.identical) and not (
            self.missing_on_device or self.extra_on_device or self.different
        )


def load_backup_tree(root: Path) -> dict[int, BackupDisk]:
    """Carga directorios ``FLOPPYnnn`` o ``FIMGnnn``. La posición sale del nombre."""
    out: dict[int, BackupDisk] = {}
    for child in sorted(root.iterdir()):
        m = DIR_RE.match(child.name)
        if not m or not child.is_dir():
            continue
        disk = BackupDisk(int(m.group(1)), child)
        for f in sorted(child.rglob("*")):
            if f.is_file():
                data = f.read_bytes()
                rel = f.relative_to(child).as_posix()
                disk.files[rel] = (len(data), hashlib.sha256(data).hexdigest())
        out[disk.slot] = disk
    return out


def slot_files(volume: FatVolume) -> dict[str, tuple[int, str]]:
    """Ficheros de un volumen con su tamaño y hash, sin ruido del sistema anfitrión."""
    out: dict[str, tuple[int, str]] = {}
    for e in volume.walk():
        if e.deleted or e.is_volume or e.is_dir:
            continue
        if e.path.lower().startswith("system volume information/"):
            continue
        data = volume.read_file(e)
        out[e.path] = (len(data), hashlib.sha256(data).hexdigest())
    return out


def compare_slot(slot: SlotInfo, volume: FatVolume | None, disk: BackupDisk | None) -> SlotComparison:
    current = slot_files(volume) if volume else {}
    wanted = disk.files if disk else {}
    # Clave en mayúsculas: FAT no distingue mayúsculas de minúsculas.
    cur = {k.upper(): v for k, v in current.items()}
    # Un KEBA de 0 bytes en el respaldo es la etiqueta de volumen exportada como fichero.
    want = {k.upper(): v for k, v in wanted.items() if not (k.upper() == "KEBA" and v[0] == 0)}
    if want and "KEBA" in cur and cur["KEBA"][0] == 0:
        del cur["KEBA"]
    return SlotComparison(
        slot=slot.index,
        backup=disk,
        missing_on_device=sorted(k for k in want if k not in cur),
        extra_on_device=sorted(k for k in cur if k not in want),
        different=sorted(k for k in want if k in cur and cur[k] != want[k]),
        identical=sorted(k for k in want if k in cur and cur[k] == want[k]),
    )


def find_content_duplicates(bank: BankReport, disks: dict[int, BackupDisk]) -> dict[int, list[int]]:
    """Agrupa respaldos con contenido idéntico (ayuda a detectar errores de copia)."""
    groups: dict[str, list[int]] = {}
    for slot, disk in disks.items():
        if disk.files:
            key = hashlib.sha256(repr(sorted(disk.files.items())).encode()).hexdigest()
            groups.setdefault(key, []).append(slot)
    return {v[0]: v for v in groups.values() if len(v) > 1}
