"""Distribución de un disco: tablas MBR/GPT, particiones y huecos.

En un dispositivo los datos vienen del sistema (no hace falta leerlo ni pedir permisos).
En una imagen se interpreta su tabla. Un banco de disquetes no tiene tabla: su sector 0
es un sector de arranque FAT12, con ``55AA`` y texto donde un MBR llevaría las entradas,
así que la firma por sí sola no basta para considerarlo una tabla de particiones.
"""
from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass, field
from enum import Enum

from .blockio import BlockSource
from .layout import SECTOR_SIZE

#: Hasta este tamaño, un hueco es alineación normal (1 MiB es lo habitual), no espacio aprovechable.
MIN_GAP = 1024 * 1024

MBR_TYPES = {
    0x01: "FAT12", 0x04: "FAT16 (<32 MB)", 0x05: "Extendida", 0x06: "FAT16", 0x07: "NTFS/exFAT",
    0x0B: "FAT32", 0x0C: "FAT32 (LBA)", 0x0E: "FAT16 (LBA)", 0x0F: "Extendida (LBA)",
    0x82: "Linux swap", 0x83: "Linux", 0x8E: "Linux LVM", 0xA5: "FreeBSD", 0xA6: "OpenBSD",
    0xAF: "Apple HFS", 0xEE: "GPT protectora", 0xEF: "EFI",
}
_EXTENDED = {0x05, 0x0F, 0x85}

GPT_TYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "Sistema EFI",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Datos de Windows",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Datos de Linux",
    "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux swap",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Reservada de Microsoft",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Recuperación de Windows",
}


class SegmentKind(str, Enum):
    PARTITION = "partición"
    FILESYSTEM = "sistema de ficheros"
    FREE = "sin asignar"
    HIDDEN = "no visible"
    UNKNOWN = "sin formato reconocible"
    BANK = "banco de disquetes"
    ORPHAN = "disco oculto"
    REST = "sin usar"


@dataclass
class Segment:
    """Una zona contigua del disco."""

    start: int
    length: int
    kind: SegmentKind
    name: str = ""
    fstype: str = ""
    label: str = ""
    type_name: str = ""
    mountpoints: list[str] = field(default_factory=list)
    fs_used: int | None = None
    fs_avail: int | None = None
    bootable: bool = False

    @property
    def end(self) -> int:
        return self.start + self.length


@dataclass
class DiskLayout:
    size: int
    table: str  # "MBR", "GPT" o "ninguna"
    segments: list[Segment]
    notes: list[str] = field(default_factory=list)

    @property
    def partitions(self) -> list[Segment]:
        return [s for s in self.segments if s.kind is SegmentKind.PARTITION]


def fill_gaps(parts: list[Segment], size: int) -> list[Segment]:
    """Ordena las zonas e intercala el espacio sin asignar que sea relevante."""
    out: list[Segment] = []
    pos = 0
    for p in sorted(parts, key=lambda s: s.start):
        if p.start - pos > MIN_GAP:
            out.append(Segment(pos, p.start - pos, SegmentKind.FREE, "Sin asignar"))
        out.append(p)
        pos = max(pos, p.end)
    if size - pos > MIN_GAP:
        out.append(Segment(pos, size - pos, SegmentKind.FREE, "Sin asignar"))
    return out


def _bpb_fs_size(sector: bytes) -> tuple[str, int] | None:
    """Tipo y tamaño de un sistema FAT que empiece en este sector."""
    from ..fs.fat import parse_bpb  # Evita la dependencia circular en la carga.

    bpb = parse_bpb(sector)
    if bpb is None:
        return None
    return bpb.kind.value, bpb.total_sectors * bpb.bytes_per_sector


def parse_mbr_entries(sector: bytes, disk_size: int) -> list[tuple[int, int, int, bool]] | None:
    """Entradas ``(tipo, lba, sectores, arrancable)`` o ``None`` si no es un MBR coherente."""
    if len(sector) < 512 or sector[510:512] != b"\x55\xaa":
        return None
    entries = []
    for i in range(4):
        e = sector[0x1BE + i * 16 : 0x1BE + (i + 1) * 16]
        status, ptype = e[0], e[4]
        lba, count = struct.unpack("<II", e[8:16])
        if ptype == 0 and count == 0:
            continue
        if status not in (0x00, 0x80) or ptype == 0 or count == 0 or lba == 0:
            return None
        if (lba + count) * SECTOR_SIZE > disk_size:
            return None
        entries.append((ptype, lba, count, status == 0x80))
    spans = sorted((lba, lba + count) for _, lba, count, _ in entries)
    for (_, end), (start, _) in zip(spans, spans[1:]):
        if start < end:
            return None
    return entries


def _parse_gpt(src: BlockSource) -> list[Segment] | None:
    if src.size < 34 * SECTOR_SIZE:
        return None
    head = src.read(SECTOR_SIZE, SECTOR_SIZE)
    if head[:8] != b"EFI PART":
        return None
    table_lba, count, entry_size = struct.unpack("<QII", head[72:88])
    if not 128 <= entry_size <= 4096 or count > 4096 or (table_lba * SECTOR_SIZE + count * entry_size) > src.size:
        return None
    raw = src.read(table_lba * SECTOR_SIZE, count * entry_size)
    out = []
    for i in range(count):
        e = raw[i * entry_size : (i + 1) * entry_size]
        if not e[:16].strip(b"\0"):
            continue
        first, last = struct.unpack("<QQ", e[32:48])
        if last < first or (last + 1) * SECTOR_SIZE > src.size:
            continue
        guid = str(uuid.UUID(bytes_le=e[:16]))
        out.append(
            Segment(
                first * SECTOR_SIZE,
                (last - first + 1) * SECTOR_SIZE,
                SegmentKind.PARTITION,
                f"Partición {i + 1}",
                type_name=GPT_TYPES.get(guid, guid),
                label=e[56:128].decode("utf-16-le", "replace").split("\0")[0],
            )
        )
    return out


def _segment_from_mbr(src: BlockSource, n: int, ptype: int, lba: int, count: int, boot: bool) -> Segment:
    seg = Segment(
        lba * SECTOR_SIZE,
        count * SECTOR_SIZE,
        SegmentKind.PARTITION,
        f"Partición {n}",
        type_name=MBR_TYPES.get(ptype, f"Tipo {ptype:#04x}"),
        bootable=boot,
    )
    first = src.read_tolerant(seg.start, SECTOR_SIZE)[0]
    fs = _bpb_fs_size(first)
    if fs:
        seg.fstype = fs[0]
    return seg


def _logical_partitions(src: BlockSource, ext_lba: int, first_n: int) -> list[Segment]:
    """Sigue la cadena de EBR, con un límite para no entrar en bucles de datos corruptos."""
    out: list[Segment] = []
    current = ext_lba
    seen: set[int] = set()
    while current not in seen and len(out) < 128:
        seen.add(current)
        if (current + 1) * SECTOR_SIZE > src.size:
            break
        entries = parse_mbr_entries(src.read(current * SECTOR_SIZE, SECTOR_SIZE), src.size * 2)
        if not entries:
            break
        following = None
        for ptype, lba, count, boot in entries:
            if ptype in _EXTENDED:
                following = ext_lba + lba
            elif (current + lba + count) * SECTOR_SIZE <= src.size:
                out.append(_segment_from_mbr(src, first_n + len(out), ptype, current + lba, count, boot))
        if following is None:
            break
        current = following
    return out


def layout_from_source(src: BlockSource) -> DiskLayout:
    """Lee la distribución de una imagen. Solo lee."""
    if src.size < SECTOR_SIZE:
        return DiskLayout(src.size, "ninguna", [], ["Demasiado pequeña para contener una tabla"])
    sector0 = src.read(0, SECTOR_SIZE)
    entries = parse_mbr_entries(sector0, src.size)

    if entries and any(e[0] == 0xEE for e in entries):
        gpt = _parse_gpt(src)
        if gpt is not None:
            for seg in gpt:
                fs = _bpb_fs_size(src.read_tolerant(seg.start, SECTOR_SIZE)[0])
                if fs:
                    seg.fstype = fs[0]
            return DiskLayout(src.size, "GPT", fill_gaps(gpt, src.size))
        return DiskLayout(src.size, "GPT", [], ["Tabla GPT dañada: la cabecera no es válida"])

    if entries:
        parts: list[Segment] = []
        logical: list[Segment] = []
        for n, (ptype, lba, count, boot) in enumerate(entries, 1):
            if ptype in _EXTENDED:
                logical = _logical_partitions(src, lba, 5)
                continue
            parts.append(_segment_from_mbr(src, n, ptype, lba, count, boot))
        return DiskLayout(src.size, "MBR", fill_gaps(parts + logical, src.size))

    fs = _bpb_fs_size(sector0)
    if fs:
        return _whole_disk(src.size, fs[0], min(fs[1], src.size))
    return DiskLayout(
        src.size, "ninguna", [Segment(0, src.size, SegmentKind.UNKNOWN, "Todo el disco")],
        ["No hay tabla de particiones ni sistema de ficheros en el sector 0"],
    )


def _whole_disk(size: int, fstype: str, fs_size: int, label: str = "", mounts: list[str] | None = None,
                used: int | None = None, avail: int | None = None) -> DiskLayout:
    """Disco sin tabla con un sistema de ficheros en el sector 0."""
    segs = [
        Segment(0, fs_size, SegmentKind.FILESYSTEM, "Volumen visible", fstype=fstype, label=label,
                mountpoints=mounts or [], fs_used=used, fs_avail=avail)
    ]
    notes: list[str] = []
    if size - fs_size >= MIN_GAP:
        segs.append(Segment(fs_size, size - fs_size, SegmentKind.HIDDEN, "No visible para el ordenador"))
        notes.append("El sistema de ficheros ocupa solo el principio del disco; el ordenador no ve el resto.")
    return DiskLayout(size, "ninguna", segs, notes)


def human_fstype(fstype: str) -> str:
    return {"vfat": "FAT", "ntfs": "NTFS", "exfat": "exFAT", "ext4": "ext4", "iso9660": "ISO 9660"}.get(fstype, fstype)


def segment_widths(lengths: list[int], total_px: int, min_px: int = 42) -> list[int]:
    """Anchos de una barra: proporcionales, pero cada zona sigue siendo visible y pulsable.

    Un banco de 150 MB en un USB de 8 GB sería menos de un 2 % del ancho.
    """
    if not lengths:
        return []
    count = len(lengths)
    min_px = min(min_px, total_px // count)
    widths = [min_px] * count
    spare = total_px - min_px * count
    total = sum(lengths) or 1
    for i, n in enumerate(lengths):
        widths[i] += spare * n // total
    widths[max(range(count), key=lambda i: lengths[i])] += total_px - sum(widths)
    return widths
