"""Mapa de estructura del dispositivo y búsqueda por firmas de restos en sectores."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from ..core.blockio import BlockSource, CancelToken
from ..core.layout import META_SECTOR, SECTOR_SIZE, SLOT_BYTES
from ..fs.fat import parse_bpb
from .bank import BankReport, SlotInfo, SlotState


class RegionKind(str, Enum):
    BOOT = "arranque"
    FAT = "FAT"
    ROOT = "directorio raíz"
    DATA = "datos"
    FREE = "libre"
    TAIL = "resto tras imagen"
    META = "metadatos"
    TERMINATOR = "terminador"
    BLANK = "vacío"
    UNKNOWN = "desconocido"
    OUTSIDE = "fuera de la rejilla"


@dataclass(frozen=True)
class Region:
    start: int
    length: int
    kind: RegionKind
    slot: int | None
    label: str = ""

    @property
    def end(self) -> int:
        return self.start + self.length


def slot_regions(slot: SlotInfo) -> list[Region]:
    """Regiones de un slot según lo que se sabe de él."""
    b = slot.offset
    out: list[Region] = []
    meta = b + META_SECTOR * SECTOR_SIZE
    if slot.state is SlotState.TERMINATOR:
        out.append(Region(b, SECTOR_SIZE, RegionKind.TERMINATOR, slot.index, "Fin del banco"))
        out.append(Region(b + SECTOR_SIZE, SLOT_BYTES - SECTOR_SIZE, RegionKind.UNKNOWN, slot.index, "Restos sin usar"))
        return out
    if slot.bpb is None:
        kind = RegionKind.BLANK if slot.state is SlotState.BLANK else RegionKind.UNKNOWN
        return [Region(b, SLOT_BYTES, kind, slot.index, slot.state.value)]

    p = slot.bpb
    bps = p.bytes_per_sector
    out.append(Region(b, p.reserved_sectors * bps, RegionKind.BOOT, slot.index, "Boot/BPB"))
    out.append(Region(b + p.first_fat_sector * bps, p.num_fats * p.sectors_per_fat * bps, RegionKind.FAT, slot.index, f"{p.num_fats} copias FAT"))
    out.append(Region(b + p.first_root_sector * bps, p.root_dir_sectors * bps, RegionKind.ROOT, slot.index, f"{p.root_entries} entradas"))
    data_start = b + p.first_data_sector * bps
    data_len = max(p.total_sectors - p.first_data_sector, 0) * bps
    if slot.report is not None and p.cluster_count:
        used = slot.report.used_clusters * p.sectors_per_cluster * bps
        if used:
            out.append(Region(data_start, used, RegionKind.DATA, slot.index, f"{slot.file_count} ficheros"))
        if data_len > used:
            out.append(Region(data_start + used, data_len - used, RegionKind.FREE, slot.index, "Clústeres libres (aprox.)"))
    else:
        out.append(Region(data_start, data_len, RegionKind.DATA, slot.index))
    image_end = b + p.total_sectors * bps
    if meta > image_end:
        out.append(Region(image_end, meta - image_end, RegionKind.TAIL, slot.index, "Datos previos" if slot.residual_tail else "Sin usar"))
    out.append(Region(meta, SECTOR_SIZE, RegionKind.META, slot.index, slot.update_time or "Sin marca"))
    return [r for r in out if r.length > 0]


def device_map(bank: BankReport) -> list[Region]:
    out: list[Region] = []
    for s in bank.slots:
        out.extend(slot_regions(s))
    last = bank.capacity_slots * SLOT_BYTES
    if bank.size > last:
        out.append(Region(last, bank.size - last, RegionKind.OUTSIDE, None, "Cola sin slot completo"))
    return out


def region_at(regions: list[Region], offset: int) -> Region | None:
    for r in regions:
        if r.start <= offset < r.end:
            return r
    return None


#: Firmas por sector. Una firma solo indica que allí *empieza* algo con ese aspecto.
SIGNATURES: dict[str, bytes] = {
    "ZIP": b"PK\x03\x04",
    "OLE (doc/xls antiguos)": b"\xd0\xcf\x11\xe0",
    "PDF": b"%PDF",
    "PNG": b"\x89PNG",
    "JPEG": b"\xff\xd8\xff",
    "RAR": b"Rar!",
    "7z": b"7z\xbc\xaf",
    "GZIP": b"\x1f\x8b\x08",
    "PE/DOS": b"MZ",
}
#: Patrón de entrada de directorio 8.3 con fecha plausible, para localizar directorios huérfanos.
_DIR_NAME = re.compile(rb"[A-Z0-9_$~!#%&'()\-@^{}`]{1,8} {0,7}[A-Z0-9_$ ]{3}[\x00-\x3f]")


@dataclass
class CarveHit:
    offset: int
    kind: str
    detail: str = ""

    @property
    def slot(self) -> int:
        return self.offset // SLOT_BYTES


def looks_like_directory(sector: bytes) -> bool:
    """Heurística: la mayoría de las primeras entradas de 32 bytes parecen 8.3 válidas."""
    if not sector[:32].strip(b"\0"):
        return False
    good = checked = 0
    for off in range(0, 512, 32):
        e = sector[off : off + 32]
        if e[0] == 0:
            break
        checked += 1
        if e[0] == 0xE5 or e[11] == 0x0F or _DIR_NAME.match(e[:12]):
            good += 1
    return checked >= 2 and good == checked


def carve(
    src: BlockSource,
    start: int = 0,
    length: int | None = None,
    include_signatures: bool = True,
    cancel: CancelToken | None = None,
    progress: object | None = None,
) -> list[CarveHit]:
    """Busca estructuras conocidas alineadas a sector. Solo lee."""
    out: list[CarveHit] = []
    total = length if length is not None else src.size - start
    for pos, chunk in src.iter_chunks(start, total, cancel=cancel):
        if progress is not None:
            progress(pos - start + len(chunk), total)  # type: ignore[operator]
        if not chunk.strip(b"\0"):
            continue
        for i in range(0, len(chunk) - SECTOR_SIZE + 1, SECTOR_SIZE):
            sec = chunk[i : i + SECTOR_SIZE]
            if sec[510:512] == b"\x55\xaa" and sec[0] in (0xEB, 0xE9):
                bpb = parse_bpb(sec)
                if bpb is not None:
                    out.append(
                        CarveHit(
                            pos + i,
                            "Boot FAT",
                            f"{bpb.oem.decode('latin1').strip()} {bpb.total_sectors * bpb.bytes_per_sector} B",
                        )
                    )
                    continue
            if looks_like_directory(sec):
                out.append(CarveHit(pos + i, "Directorio", sec[:11].decode("cp850", "replace").strip()))
                continue
            if include_signatures:
                for name, magic in SIGNATURES.items():
                    if sec.startswith(magic):
                        if name == "PE/DOS" and sec[0x18:0x1a] not in (b"\x40\x00", b"\x1c\x00"):
                            continue
                        out.append(CarveHit(pos + i, name))
                        break
    return out
