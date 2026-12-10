"""Análisis del banco de disquetes virtuales de un dispositivo o imagen.

La lógica de validación replica la del gestor original (0x4057a0 y 0x40bee0) para
poder decir qué vería ese programa, y añade clases que él no distingue.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from ..core.blockio import BlockSource, CancelToken
from ..core.layout import (
    GEOMETRY_BY_SIZE,
    LABEL_PREFIX,
    MAX_BLOCK_OFFSET,
    MAX_BLOCK_TAG,
    META_SECTOR,
    SECTOR_SIZE,
    SLOT_BYTES,
    SLOT_SECTORS,
    UPDATE_TIME_TAG,
    VENDOR_MAX_SLOTS,
    FloppyGeometry,
    slot_capacity,
)
from ..fs.fat import Bpb, FatKind, FatReport, FatVolume, parse_bpb


class SlotState(str, Enum):
    USED = "usado"
    EMPTY = "vacío"
    DAMAGED = "dañado"
    TERMINATOR = "terminador"
    BLANK = "sin datos"
    UNKNOWN = "desconocido"


#: Valor que espera el gestor para aceptar un slot (0x4057a0).
VENDOR_OK = 0


@dataclass
class SlotInfo:
    index: int
    offset: int
    state: SlotState
    in_range: bool
    vendor_status: int
    bpb: Bpb | None = None
    geometry: FloppyGeometry | None = None
    label: str = ""
    label_raw: bytes = b""
    update_time: str = ""
    file_count: int = 0
    bytes_used: int = 0
    fat_issues: list[str] = field(default_factory=list)
    fat_errors: int = 0
    report: FatReport | None = None
    residual_tail: bool = False
    image_sectors: int = 0

    @property
    def has_content(self) -> bool:
        return self.state is SlotState.USED

    @property
    def is_vendor_label(self) -> bool:
        return self.label == f"{LABEL_PREFIX}{self.index}"


@dataclass
class BankReport:
    path: str
    size: int
    capacity_slots: int
    declared_max_block: int | None
    has_update_tag: bool
    effective_limit: int
    terminator_slot: int | None
    slots: list[SlotInfo]
    is_bank: bool
    confidence: str
    evidence: list[str]
    bad_reads: list[tuple[int, int]] = field(default_factory=list)

    def used_slots(self) -> list[SlotInfo]:
        return [s for s in self.slots if s.state is SlotState.USED]

    def in_range(self) -> list[SlotInfo]:
        return [s for s in self.slots if s.in_range]

    def orphans(self) -> list[SlotInfo]:
        """Slots con datos que el gestor no puede alcanzar."""
        return [s for s in self.slots if not s.in_range and s.state is SlotState.USED]


def vendor_mount_status(boot: bytes) -> int:
    """Devuelve lo mismo que la rutina de montaje del gestor para un sector de arranque.

    0 = aceptado; 0x14 = sin BPB ni tabla de particiones; 0x11 = BPB imposible.
    Se reimplementa de forma literal, con su particularidad de aceptar un MBR
    cuya primera entrada apunte a una partición.
    """
    if boot[0] == 0xEB and boot[2] == 0x90 and boot[0x15] & 0xF0 == 0xF0:
        hidden = 0
    else:
        if boot[0x1BE] not in (0x80, 0x00):
            return 0x14
        hidden = int.from_bytes(boot[0x1C6:0x1CA], "little")
        if hidden != 0:
            return 0x03  # El gestor releería otra zona; aquí se trata como no apto.
    spc = boot[0x0D]
    if spc == 0:
        return 0x11
    reserved = int.from_bytes(boot[0x0E:0x10], "little")
    root = int.from_bytes(boot[0x11:0x13], "little") >> 4
    total = int.from_bytes(boot[0x13:0x15], "little") or int.from_bytes(boot[0x20:0x24], "little")
    fat = int.from_bytes(boot[0x16:0x18], "little") or int.from_bytes(boot[0x24:0x28], "little")
    clusters = (total - boot[0x10] * fat - root - reserved - hidden) // spc
    return VENDOR_OK if clusters > 0 else 0x11


def parse_meta_sector(sector: bytes) -> tuple[str, int | None, bool]:
    """Devuelve ``(update_time, max_block, has_update_tag)`` del sector 0xBFF."""
    has_tag = sector.startswith(UPDATE_TIME_TAG)
    when = ""
    if has_tag:
        raw = sector[len(UPDATE_TIME_TAG) : 48].split(b"\0", 1)[0]
        when = raw.decode("ascii", "replace")
    max_block: int | None = None
    tail = sector[MAX_BLOCK_OFFSET:]
    if tail.startswith(MAX_BLOCK_TAG):
        m = re.match(rb"\s*(\d+)", tail[len(MAX_BLOCK_TAG) :])
        if m:
            max_block = int(m.group(1))
    return when, max_block, has_tag


def _inspect_slot(
    src: BlockSource, index: int, in_range: bool, deep: bool, bad: list[tuple[int, int]]
) -> SlotInfo:
    offset = index * SLOT_BYTES
    boot, b = src.read_tolerant(offset, SECTOR_SIZE)
    bad.extend(b)
    meta, b = src.read_tolerant(offset + META_SECTOR * SECTOR_SIZE, SECTOR_SIZE)
    bad.extend(b)
    update_time, _, _ = parse_meta_sector(meta)

    info = SlotInfo(
        index=index,
        offset=offset,
        state=SlotState.UNKNOWN,
        in_range=in_range,
        vendor_status=vendor_mount_status(boot),
        update_time=update_time,
    )

    if not boot.strip(b"\0") or not boot.strip(b"\xff") or not boot.strip(b"\xf6"):
        info.state = SlotState.BLANK
        return info

    # Terminador del gestor: copia del boot del slot anterior con el salto a cero
    # (RE 0x40c420; verificado en el slot 100 de la muestra).
    if boot[0:3] == b"\0\0\0" and boot[510:512] == b"\x55\xaa" and parse_bpb(boot) is not None:
        info.state = SlotState.TERMINATOR
        info.bpb = parse_bpb(boot)
        return info

    bpb = parse_bpb(boot)
    if bpb is None:
        info.state = SlotState.UNKNOWN
        return info

    info.bpb = bpb
    info.label_raw = bpb.volume_label
    size = bpb.total_sectors * bpb.bytes_per_sector
    info.geometry = GEOMETRY_BY_SIZE.get(size)
    info.image_sectors = bpb.total_sectors

    if not deep:
        info.state = SlotState.USED
        return info

    if size > SLOT_BYTES:
        info.state = SlotState.DAMAGED
        info.fat_issues.append(
            f"El BPB declara {size} B y no cabe en un slot de {SLOT_BYTES} B"
        )
        info.fat_errors = 1
        return info

    data, b = src.read_tolerant(offset, size)
    bad.extend(b)
    try:
        vol = FatVolume(data, bpb)
        report = vol.check()
    except (ValueError, IndexError) as exc:
        info.state = SlotState.DAMAGED
        info.fat_issues.append(str(exc))
        info.fat_errors = 1
        return info

    info.report = report
    info.label = _clean_label(report.label) or _clean_label(
        bpb.volume_label.decode("cp850", "replace")
    )
    info.label_raw = _raw_label(report) or bpb.volume_label
    live = [e for e in report.entries if not e.deleted and not e.is_volume]
    files = [e for e in live if not e.is_dir]
    info.file_count = len(files)
    info.bytes_used = sum(e.size for e in files)
    info.fat_issues = [f"{i.code}: {i.message}" for i in report.issues]
    info.fat_errors = sum(1 for i in report.issues if i.severity == "error")
    if bpb.kind is not FatKind.FAT12:
        info.fat_issues.append(f"Tipo FAT inesperado para un disquete: {bpb.kind.value}")

    if info.fat_errors:
        info.state = SlotState.DAMAGED
    elif files or report.used_clusters:
        info.state = SlotState.USED
    else:
        info.state = SlotState.EMPTY

    # Restos de datos entre el final de la imagen y el sector de metadatos.
    tail_start = offset + size
    tail_len = META_SECTOR * SECTOR_SIZE - size
    if tail_len > 0:
        tail, b = src.read_tolerant(tail_start, tail_len)
        bad.extend(b)
        info.residual_tail = bool(tail.strip(b"\0"))
    return info


def _clean_label(label: str) -> str:
    """Etiqueta para mostrar: hasta el primer NUL, como la tratan los controles antiguos."""
    return "".join(c for c in label.split("\0", 1)[0] if c.isprintable()).strip()


def _raw_label(report: FatReport) -> bytes:
    for e in report.entries:
        if e.is_volume and not e.deleted:
            return e.raw_name
    return b""


def scan_bank(
    src: BlockSource,
    deep: bool = True,
    max_slots: int | None = None,
    cancel: CancelToken | None = None,
    progress: object | None = None,
) -> BankReport:
    """Recorre la rejilla de slots.

    Revisa toda la capacidad del dispositivo, también lo que el gestor no alcanza.
    """
    capacity = slot_capacity(src.size)
    bad: list[tuple[int, int]] = []

    first_meta, b = src.read_tolerant(META_SECTOR * SECTOR_SIZE, SECTOR_SIZE) if src.size >= SLOT_BYTES else (bytes(SECTOR_SIZE), [])
    bad.extend(b)
    _, max_block, has_tag = parse_meta_sector(first_meta)

    # Regla del gestor (0x409d60 y 0x40bee0): MAX BLOCK si existe; si solo hay
    # UPDATE TIME, 100; si no hay ninguna, 0.
    if max_block is not None:
        limit = max_block
    elif has_tag:
        limit = VENDOR_MAX_SLOTS
    else:
        limit = 0
    effective = min(limit, capacity, VENDOR_MAX_SLOTS)

    slots: list[SlotInfo] = []
    terminator: int | None = None
    total = capacity if max_slots is None else min(capacity, max_slots)
    for i in range(total):
        if cancel:
            cancel.check()
        info = _inspect_slot(src, i, i < effective, deep, bad)
        if info.state is SlotState.TERMINATOR and terminator is None:
            terminator = i
        slots.append(info)
        if progress is not None:
            progress(i + 1, total)  # type: ignore[operator]

    evidence: list[str] = []
    score = 0
    if has_tag:
        evidence.append("El sector 0xBFF del slot 0 lleva UPDATE TIME:")
        score += 2
    if max_block is not None:
        evidence.append(f"MAX BLOCK:{max_block:03d} en el slot 0")
        score += 2
    if terminator is not None:
        evidence.append(f"Terminador del gestor en el slot {terminator}")
        score += 2
    aligned = sum(1 for s in slots if s.bpb is not None)
    if aligned >= 2:
        evidence.append(f"{aligned} sectores de arranque FAT alineados a la rejilla de 1,5 MiB")
        score += 1 if aligned < 5 else 2
    labelled = sum(1 for s in slots if s.is_vendor_label)
    if labelled:
        evidence.append(f"{labelled} volúmenes con etiqueta FLPPY<n> coherente con su posición")
        score += 2

    confidence = "alta" if score >= 5 else "media" if score >= 3 else "baja"
    return BankReport(
        path=src.path,
        size=src.size,
        capacity_slots=capacity,
        declared_max_block=max_block,
        has_update_tag=has_tag,
        effective_limit=effective,
        terminator_slot=terminator,
        slots=slots,
        is_bank=score >= 3,
        confidence=confidence,
        evidence=evidence,
        bad_reads=bad,
    )


def find_offgrid_boot_sectors(
    src: BlockSource, cancel: CancelToken | None = None, step_sectors: int = 1
) -> list[tuple[int, int]]:
    """Busca sectores de arranque fuera de la rejilla.

    Devuelve pares ``(lba, desplazamiento respecto a la rejilla)``; sirve para detectar
    imágenes desplazadas y para recuperar una tabla perdida.
    """
    out: list[tuple[int, int]] = []
    for pos, chunk in src.iter_chunks(cancel=cancel):
        for i in range(0, len(chunk), SECTOR_SIZE * step_sectors):
            sec = chunk[i : i + SECTOR_SIZE]
            if (
                len(sec) == SECTOR_SIZE
                and sec[510:512] == b"\x55\xaa"
                and sec[0] in (0xEB, 0xE9)
                and parse_bpb(sec) is not None
            ):
                lba = (pos + i) // SECTOR_SIZE
                if lba % SLOT_SECTORS:
                    out.append((lba, lba % SLOT_SECTORS))
    return out
