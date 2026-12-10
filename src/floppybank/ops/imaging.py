"""Copia completa, restauración, clonación y comparación de dispositivos e imágenes."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..core.audit import AuditLog
from ..core.blockio import (
    BlockSource,
    CancelToken,
    Fingerprint,
    WritePolicy,
    WriteRegion,
    WriteSession,
)
from ..core.errors import SafetyError
from ..core.layout import SLOT_BYTES

Progress = Callable[[int, int], None]
CHUNK = 1024 * 1024


@dataclass
class BackupManifest:
    source: str
    size: int
    sha256: str
    created_at: str
    serial: str = ""
    bad_regions: list[tuple[int, int]] = field(default_factory=list)
    nonzero_bytes: int = 0

    def save(self, image_path: Path) -> Path:
        path = image_path.with_suffix(image_path.suffix + ".json")
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        return path

    @classmethod
    def load(cls, image_path: Path) -> BackupManifest:
        path = image_path.with_suffix(image_path.suffix + ".json")
        raw = json.loads(path.read_text(encoding="utf-8"))
        # Manifiesto de tools/forensic_acquire.py, con otros nombres de campo.
        for old, new in (("size_bytes", "size"), ("device", "source"), ("acquired_at", "created_at")):
            if old in raw and new not in raw:
                raw[new] = raw[old]
        raw["bad_regions"] = [
            (r["offset"], r["length"]) if isinstance(r, dict) else tuple(r) for r in raw.get("bad_regions", [])
        ]
        known = {k: raw[k] for k in cls.__dataclass_fields__ if k in raw}
        return cls(**known)


def check_free_space(directory: Path, needed: int) -> None:
    free = shutil.disk_usage(directory).free
    if free < needed:
        raise SafetyError(f"Espacio insuficiente en {directory}: hacen falta {needed} B, hay {free} B")


def create_backup(
    src: BlockSource,
    out: Path,
    serial: str = "",
    cancel: CancelToken | None = None,
    progress: Progress | None = None,
    audit: AuditLog | None = None,
) -> BackupManifest:
    """Crea una copia dispersa y la verifica releyéndola. Nunca sobrescribe."""
    if out.exists():
        raise SafetyError(f"{out} ya existe: no se sobrescribe una copia")
    out.parent.mkdir(parents=True, exist_ok=True)
    check_free_space(out.parent, src.size)
    h = hashlib.sha256()
    nonzero = 0
    bad: list[tuple[int, int]] = []
    tmp = out.with_name(out.name + ".part")
    zero = bytes(CHUNK)
    try:
        with open(tmp, "xb") as f:
            for pos in range(0, src.size, CHUNK):
                if cancel:
                    cancel.check()
                n = min(CHUNK, src.size - pos)
                data, b = src.read_tolerant(pos, n)
                bad.extend(b)
                h.update(data)
                if data == zero[: len(data)]:
                    f.seek(n, os.SEEK_CUR)
                else:
                    f.write(data)
                    nonzero += n
                if progress:
                    progress(pos + n, src.size)
            f.truncate(src.size)
            f.flush()
            os.fsync(f.fileno())
        # Verificación independiente del fichero resultante.
        with BlockSource(tmp) as check:
            actual = check.sha256(cancel=cancel)
        if actual != h.hexdigest():
            raise SafetyError("La copia no coincide con lo leído: se descarta")
        tmp.rename(out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    manifest = BackupManifest(
        src.path,
        src.size,
        h.hexdigest(),
        time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        serial,
        bad,
        nonzero,
    )
    manifest.save(out)
    if audit:
        audit.record("backup", src.path, sha256=manifest.sha256, image=str(out), size=src.size)
    return manifest


def verify_backup(image: Path, cancel: CancelToken | None = None) -> bool:
    manifest = BackupManifest.load(image)
    with BlockSource(image) as src:
        return src.size == manifest.size and src.sha256(cancel=cancel) == manifest.sha256


def copy_to_working_image(source_image: Path, dest: Path) -> Path:
    """Copia de trabajo escribible; preserva los huecos de una imagen dispersa."""
    if dest.exists():
        raise SafetyError(f"{dest} ya existe")
    check_free_space(dest.parent, source_image.stat().st_blocks * 512)
    with open(source_image, "rb") as src, open(dest, "xb") as dst:
        size = os.fstat(src.fileno()).st_size
        pos = 0
        while pos < size:
            try:
                start = os.lseek(src.fileno(), pos, os.SEEK_DATA)
            except OSError:
                break
            end = os.lseek(src.fileno(), start, os.SEEK_HOLE)
            src.seek(start)
            dst.seek(start)
            remaining = end - start
            while remaining:
                data = src.read(min(CHUNK, remaining))
                if not data:
                    break
                dst.write(data)
                remaining -= len(data)
            pos = end
        dst.truncate(size)
    os.chmod(dest, stat.S_IRUSR | stat.S_IWUSR)
    return dest


def restore_image(
    image: Path,
    target: str,
    fingerprint: Fingerprint,
    backup_sha256: str | None,
    journal_dir: Path,
    allow_block_device: bool = False,
    fd: int | None = None,
    cancel: CancelToken | None = None,
    progress: Progress | None = None,
    audit: AuditLog | None = None,
) -> int:
    """Escribe una imagen completa en un destino de igual o mayor tamaño."""
    with BlockSource(image) as src:
        if src.size > fingerprint.size:
            raise SafetyError(
                f"La imagen ({src.size} B) no cabe en el destino ({fingerprint.size} B)"
            )
        policy = WritePolicy(
            regions=[WriteRegion(0, src.size - (src.size % 512), "restauración completa")],
            fingerprint=fingerprint,
            journal_dir=journal_dir,
            backup_sha256=backup_sha256,
            allow_block_device=allow_block_device,
            reason=f"restaurar {image}",
        )
        written = 0
        with WriteSession(target, policy, fd=fd) as ws:
            try:
                with BlockSource(target, fd=os.dup(fd) if fd is not None else None) as cur:
                    for pos, data in src.iter_chunks(cancel=cancel):
                        if len(data) % 512:
                            data = data + bytes(512 - len(data) % 512)
                        # Solo se escriben los bloques que difieren: desgaste y diario mínimos.
                        if cur.read(pos, len(data)) != data:
                            ws.write(pos, data)
                            written += len(data)
                        if progress:
                            progress(pos + len(data), src.size)
                bad = ws.verify()
                if bad:
                    raise SafetyError(f"Verificación fallida en {len(bad)} bloques; primero: {bad[0]}")
            except BaseException:
                # Cancelación o fallo a medias: no se deja un destino mezclado.
                ws.rollback()
                raise
    if audit:
        audit.record("restore", target, image=str(image), written=written)
    return written


@dataclass
class DeviceDiff:
    size_a: int
    size_b: int
    differing_bytes_estimate: int
    differing_slots: list[int]
    differing_regions: list[tuple[int, int]]

    @property
    def identical(self) -> bool:
        return self.size_a == self.size_b and not self.differing_regions


def compare_sources(
    a: BlockSource,
    b: BlockSource,
    block: int = 64 * 1024,
    cancel: CancelToken | None = None,
    progress: Progress | None = None,
) -> DeviceDiff:
    """Compara dos orígenes y devuelve regiones distintas fusionadas a tamaño de bloque."""
    size = min(a.size, b.size)
    regions: list[tuple[int, int]] = []
    slots: set[int] = set()
    diff = 0
    start: int | None = None
    for pos in range(0, size, block):
        if cancel:
            cancel.check()
        n = min(block, size - pos)
        da, _ = a.read_tolerant(pos, n)
        db, _ = b.read_tolerant(pos, n)
        if da != db:
            diff += sum(x != y for x, y in zip(da, db))
            slots.add(pos // SLOT_BYTES)
            if start is None:
                start = pos
        elif start is not None:
            regions.append((start, pos))
            start = None
        if progress:
            progress(pos + n, size)
    if start is not None:
        regions.append((start, size))
    if a.size != b.size:
        regions.append((size, max(a.size, b.size)))
    return DeviceDiff(a.size, b.size, diff, sorted(slots), regions)
