"""Acceso de bajo nivel a bloques, de solo lectura salvo sesión de escritura explícita.

Todo el acceso de lectura pasa por :class:`BlockSource`, que no tiene ningún método
de escritura. La escritura solo existe en :class:`WriteSession`, que exige un destino
identificado, una huella que se recomprueba justo antes de escribir, una lista de
regiones autorizadas y un diario con la imagen previa de cada rango modificado.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import TracebackType
from typing import BinaryIO

from .errors import (
    BoundsError,
    Cancelled,
    DeviceChangedError,
    FloppyBankError,
    SafetyError,
)
from .layout import SECTOR_SIZE

BLKGETSIZE64 = 0x80081272
CHUNK = 1024 * 1024


class CancelToken:
    """Bandera de cancelación compartida entre la interfaz y una operación."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise Cancelled("Operación cancelada por el usuario")


def _device_size(fd: int) -> int:
    import fcntl
    import struct

    buf = fcntl.ioctl(fd, BLKGETSIZE64, b"\0" * 8)
    return int(struct.unpack("<Q", buf)[0])


class BlockSource:
    """Origen de bloques legible: un fichero de imagen o un dispositivo."""

    def __init__(self, path: str | os.PathLike[str], fd: int | None = None) -> None:
        self.path = str(path)
        self._fd = fd if fd is not None else os.open(self.path, os.O_RDONLY | os.O_CLOEXEC)
        st = os.fstat(self._fd)
        self.is_block_device = stat.S_ISBLK(st.st_mode)
        self.size = _device_size(self._fd) if self.is_block_device else st.st_size

    def __enter__(self) -> BlockSource:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def read(self, offset: int, length: int) -> bytes:
        """Lee exactamente ``length`` bytes; falla si se sale de los límites."""
        if offset < 0 or length < 0 or offset + length > self.size:
            raise BoundsError(
                f"Lectura fuera de límites: {offset}+{length} > {self.size} en {self.path}"
            )
        out = bytearray()
        while len(out) < length:
            data = os.pread(self._fd, length - len(out), offset + len(out))
            if not data:
                raise OSError(f"EOF inesperado en {self.path} a {offset + len(out)}")
            out += data
        return bytes(out)

    def read_tolerant(self, offset: int, length: int) -> tuple[bytes, list[tuple[int, int]]]:
        """Lee rellenando con ceros lo ilegible; devuelve datos y rangos fallidos."""
        try:
            return self.read(offset, length), []
        except BoundsError:
            raise
        except OSError:
            pass
        out = bytearray()
        bad: list[tuple[int, int]] = []
        for pos in range(offset, offset + length, SECTOR_SIZE):
            n = min(SECTOR_SIZE, offset + length - pos)
            try:
                out += self.read(pos, n)
            except OSError:
                out += bytes(n)
                bad.append((pos, n))
        return bytes(out), bad

    def read_sectors(self, lba: int, count: int = 1) -> bytes:
        return self.read(lba * SECTOR_SIZE, count * SECTOR_SIZE)

    def iter_chunks(
        self,
        offset: int = 0,
        length: int | None = None,
        chunk: int = CHUNK,
        cancel: CancelToken | None = None,
    ) -> Iterator[tuple[int, bytes]]:
        end = self.size if length is None else offset + length
        pos = offset
        while pos < end:
            if cancel:
                cancel.check()
            n = min(chunk, end - pos)
            data, _ = self.read_tolerant(pos, n)
            yield pos, data
            pos += n

    def sha256(
        self, offset: int = 0, length: int | None = None, cancel: CancelToken | None = None
    ) -> str:
        h = hashlib.sha256()
        for _, data in self.iter_chunks(offset, length, cancel=cancel):
            h.update(data)
        return h.hexdigest()


@dataclass(frozen=True)
class Fingerprint:
    """Identidad de un destino en el momento de seleccionarlo."""

    path: str
    size: int
    serial: str
    probe_sha256: str

    @classmethod
    def take(cls, src: BlockSource, serial: str = "") -> Fingerprint:
        return cls(src.path, src.size, serial, _probe_hash(src))


def _probe_hash(src: BlockSource) -> str:
    """Hash de muestras repartidas por el destino: cambia si se sustituye o se altera."""
    h = hashlib.sha256()
    h.update(str(src.size).encode())
    n = 64
    length = 64 * 1024
    for i in range(n):
        pos = (src.size - length) * i // max(n - 1, 1) if src.size > length else 0
        pos -= pos % SECTOR_SIZE
        data, _ = src.read_tolerant(pos, min(length, src.size - pos))
        h.update(data)
    return h.hexdigest()


@dataclass(frozen=True)
class WriteRegion:
    """Rango en bytes [start, end) autorizado para escritura."""

    start: int
    end: int
    label: str = ""

    def contains(self, offset: int, length: int) -> bool:
        return self.start <= offset and offset + length <= self.end


@dataclass
class WriteRecord:
    offset: int
    length: int
    before_sha256: str
    after_sha256: str
    journal_offset: int


@dataclass
class WritePolicy:
    """Condiciones que debe cumplir una sesión de escritura."""

    regions: Sequence[WriteRegion]
    fingerprint: Fingerprint
    journal_dir: Path
    #: Hash de la copia de seguridad completa verificada; obligatorio en dispositivos.
    backup_sha256: str | None = None
    reason: str = ""
    allow_block_device: bool = False
    extra: dict[str, str] = field(default_factory=dict)


class WriteSession:
    """Escritura controlada con diario de deshacer.

    Reglas que aplica:

    * un dispositivo de bloques exige ``allow_block_device`` y una copia verificada;
    * se abre con ``O_EXCL``, por lo que el kernel rechaza un dispositivo montado;
    * la huella se recomprueba antes de escribir;
    * toda escritura debe caer dentro de una región autorizada y alineada a sector;
    * antes de cada escritura se guarda la imagen previa en el diario.
    """

    def __init__(self, path: str, policy: WritePolicy, fd: int | None = None) -> None:
        self.path = path
        self.policy = policy
        self.records: list[WriteRecord] = []
        self._external_fd = fd
        self._fd = -1
        self._journal: BinaryIO | None = None
        self.journal_path: Path | None = None
        self.size = 0

    def __enter__(self) -> WriteSession:
        self._open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close(failed=exc_type is not None)

    def _open(self) -> None:
        st = os.stat(self.path)
        is_block = stat.S_ISBLK(st.st_mode)
        if is_block:
            if not self.policy.allow_block_device:
                raise SafetyError("Esta sesión no está autorizada a escribir en un dispositivo")
            if not self.policy.backup_sha256:
                raise SafetyError("Falta una copia de seguridad verificada del dispositivo")
        if not self.policy.regions:
            raise SafetyError("La sesión no tiene regiones de escritura autorizadas")

        # Comprobación de huella a través de un descriptor independiente; si el acceso se
        # obtuvo mediante UDisks2, el proceso no puede abrir la ruta por sí mismo.
        probe_fd = os.dup(self._external_fd) if self._external_fd is not None else None
        with BlockSource(self.path, fd=probe_fd) as probe:
            current = Fingerprint.take(probe, self.policy.fingerprint.serial)
        if current != self.policy.fingerprint:
            raise DeviceChangedError(
                "El destino ha cambiado desde que se seleccionó: "
                f"{self.policy.fingerprint} != {current}"
            )

        if self._external_fd is not None:
            self._fd = self._external_fd
        else:
            flags = os.O_RDWR | os.O_CLOEXEC
            if is_block:
                flags |= os.O_EXCL
            try:
                self._fd = os.open(self.path, flags)
            except OSError as exc:
                raise SafetyError(
                    f"No se puede abrir {self.path} para escribir ({exc}). "
                    + ("Desmonte el dispositivo." if is_block else "Trabaje sobre una copia de esta imagen.")
                ) from exc
        self.size = _device_size(self._fd) if is_block else os.fstat(self._fd).st_size

        self.policy.journal_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.journal_path = self.policy.journal_dir / f"journal-{stamp}-{os.getpid()}.bin"
        self._journal = open(self.journal_path, "xb")

    def _check(self, offset: int, length: int) -> None:
        if offset % SECTOR_SIZE or length % SECTOR_SIZE or length <= 0:
            raise BoundsError(f"Escritura no alineada a sector: {offset}+{length}")
        if offset < 0 or offset + length > self.size:
            raise BoundsError(f"Escritura fuera del destino: {offset}+{length} > {self.size}")
        if not any(r.contains(offset, length) for r in self.policy.regions):
            raise BoundsError(f"Escritura fuera de las regiones autorizadas: {offset}+{length}")

    def write(self, offset: int, data: bytes) -> None:
        if self._journal is None:
            raise FloppyBankError("La sesión de escritura no está abierta")
        self._check(offset, len(data))
        before = os.pread(self._fd, len(data), offset)
        if len(before) != len(data):
            raise OSError(f"Lectura previa incompleta a {offset}")
        journal_offset = self._journal.tell()
        self._journal.write(before)
        self._journal.flush()
        os.fsync(self._journal.fileno())
        written = 0
        while written < len(data):
            written += os.pwrite(self._fd, data[written:], offset + written)
        self.records.append(
            WriteRecord(
                offset,
                len(data),
                hashlib.sha256(before).hexdigest(),
                hashlib.sha256(data).hexdigest(),
                journal_offset,
            )
        )

    def verify(self) -> list[int]:
        """Relee lo escrito y devuelve los offsets que no coinciden."""
        os.fsync(self._fd)
        # Sin esto se releería la caché de páginas y no lo que hay en el USB.
        os.posix_fadvise(self._fd, 0, 0, os.POSIX_FADV_DONTNEED)
        bad: list[int] = []
        for rec in self.records:
            data = os.pread(self._fd, rec.length, rec.offset)
            if hashlib.sha256(data).hexdigest() != rec.after_sha256:
                bad.append(rec.offset)
        return bad

    def rollback(self) -> None:
        """Restaura la imagen previa de todo lo escrito en esta sesión."""
        if self._journal is None or self.journal_path is None:
            raise FloppyBankError("La sesión de escritura no está abierta")
        self._journal.flush()
        with open(self.journal_path, "rb") as j:
            for rec in reversed(self.records):
                j.seek(rec.journal_offset)
                data = j.read(rec.length)
                os.pwrite(self._fd, data, rec.offset)
        os.fsync(self._fd)
        self.records.clear()

    def close(self, failed: bool = False) -> None:
        if self._fd >= 0:
            if not failed:
                os.fsync(self._fd)
            if self._external_fd is None:
                os.close(self._fd)
            self._fd = -1
        if self._journal is not None:
            self._journal.close()
            self._journal = None
        if self.journal_path is not None:
            meta = {
                "target": self.path,
                "reason": self.policy.reason,
                "fingerprint": asdict(self.policy.fingerprint),
                "backup_sha256": self.policy.backup_sha256,
                "failed": failed,
                "records": [asdict(r) for r in self.records],
            }
            self.journal_path.with_suffix(".json").write_text(
                json.dumps(meta, indent=2), encoding="utf-8"
            )


def undo_from_journal(journal_json: Path, target: str) -> int:
    """Aplica un diario guardado sobre un fichero de imagen. Devuelve bytes restaurados.

    Solo admite ficheros: deshacer sobre un dispositivo debe hacerse restaurando la copia.
    """
    if stat.S_ISBLK(os.stat(target).st_mode):
        raise SafetyError("Use la restauración de copia para deshacer en un dispositivo")
    meta = json.loads(journal_json.read_text(encoding="utf-8"))
    total = 0
    with open(journal_json.with_suffix(".bin"), "rb") as j, open(target, "r+b") as t:
        for rec in reversed(meta["records"]):
            j.seek(rec["journal_offset"])
            t.seek(rec["offset"])
            t.write(j.read(rec["length"]))
            total += rec["length"]
    return total
