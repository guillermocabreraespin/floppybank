"""Operaciones sobre posiciones: construir sectores y describir cambios sin escribir.

Las funciones de este módulo son puras: producen una lista de :class:`SectorWrite`.
La escritura real se hace solo en :mod:`floppybank.ops.repair`, siempre tras la
previsualización y dentro de una sesión protegida.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from ..core.blockio import BlockSource
from ..core.errors import FormatError
from ..core.layout import (
    GEOMETRY_BY_KEY,
    MAX_BLOCK_OFFSET,
    MAX_BLOCK_TAG,
    META_SECTOR,
    SECTOR_SIZE,
    SLOT_BYTES,
    UPDATE_TIME_TAG,
    FloppyGeometry,
    slot_offset,
)
from ..fs.fat import parse_bpb
from ..fs.fatformat import format_image, vendor_label


@dataclass(frozen=True)
class SectorWrite:
    """Una escritura propuesta: offset absoluto en bytes y datos."""

    offset: int
    data: bytes
    description: str = ""


def meta_offset(slot: int) -> int:
    return slot_offset(slot) + META_SECTOR * SECTOR_SIZE


def build_meta_sector(slot: int, existing_slot0: bytes | None = None, when: float | None = None) -> bytes:
    """Sector ``UPDATE TIME`` con el formato del gestor.

    En el slot 0 conserva lo que hubiera, para no perder ``MAX BLOCK``; en el resto
    parte de ceros (mismo comportamiento que 0x409ea0).
    """
    sec = bytearray(existing_slot0 if slot == 0 and existing_slot0 else bytes(SECTOR_SIZE))
    t = time.localtime(when if when is not None else time.time())
    text = UPDATE_TIME_TAG + (
        f"{t.tm_year:4d}-{t.tm_mon:02d}-{t.tm_mday:02d} "
        f"{t.tm_hour:02d}-{t.tm_min:02d}-{t.tm_sec:02d}"
    ).encode("ascii")
    # Se limpia solo el campo de la fecha para no invadir MAX BLOCK (offset 0x50).
    sec[0:MAX_BLOCK_OFFSET] = text.ljust(MAX_BLOCK_OFFSET, b"\0")
    return bytes(sec)


def build_max_block(meta_slot0: bytes, count: int) -> bytes:
    """Devuelve el sector 0xBFF del slot 0 con ``MAX BLOCK:nnn`` (0x409fd0)."""
    if not 0 <= count <= 999:
        raise FormatError(f"MAX BLOCK fuera de rango: {count}")
    sec = bytearray(meta_slot0)
    text = MAX_BLOCK_TAG + f"{count:03d}".encode("ascii")
    sec[MAX_BLOCK_OFFSET:] = text.ljust(SECTOR_SIZE - MAX_BLOCK_OFFSET, b"\0")
    return bytes(sec)


def plan_write_image(
    src: BlockSource, slot: int, image: bytes, description: str = ""
) -> list[SectorWrite]:
    """Escrituras para colocar una imagen en una posición."""
    if len(image) % SECTOR_SIZE:
        raise FormatError(f"La imagen no es múltiplo de sector: {len(image)} B")
    if len(image) > META_SECTOR * SECTOR_SIZE:
        raise FormatError(
            f"La imagen ({len(image)} B) invadiría el sector de metadatos del slot"
        )
    if not image:
        raise FormatError("Imagen vacía")
    base = slot_offset(slot)
    if base + SLOT_BYTES > src.size:
        raise FormatError(f"El slot {slot} queda fuera del dispositivo")
    if parse_bpb(image[:SECTOR_SIZE]) is None:
        raise FormatError("La imagen no tiene un sector de arranque válido")
    meta_existing = src.read(meta_offset(slot), SECTOR_SIZE)
    return [
        SectorWrite(base, image, description or f"imagen en slot {slot}"),
        SectorWrite(meta_offset(slot), build_meta_sector(slot, meta_existing), f"UPDATE TIME slot {slot}"),
    ]


def plan_format_slot(
    src: BlockSource, slot: int, geometry_key: str = "1440", quick: bool = False
) -> list[SectorWrite]:
    """Formateo de una posición con el resultado que produce el gestor."""
    geo: FloppyGeometry = GEOMETRY_BY_KEY[geometry_key]
    image = format_image(geo, vendor_label(slot))
    if quick:
        image = image[: geo.data_start * SECTOR_SIZE]
    return plan_write_image(src, slot, image, f"formateo slot {slot} ({geo.name})")


def plan_terminator(src: BlockSource, slot: int) -> list[SectorWrite]:
    """Terminador: boot del slot anterior con el salto a cero (0x40c420)."""
    if slot <= 0:
        raise FormatError("El terminador no puede estar en el slot 0")
    if slot_offset(slot) + SECTOR_SIZE > src.size:
        raise FormatError("No hay espacio para el terminador; el dispositivo está lleno")
    prev = bytearray(src.read(slot_offset(slot - 1), SECTOR_SIZE))
    prev[0:3] = b"\0\0\0"
    return [SectorWrite(slot_offset(slot), bytes(prev), f"terminador en slot {slot}")]


def plan_set_max_block(src: BlockSource, count: int) -> list[SectorWrite]:
    return [
        SectorWrite(
            meta_offset(0),
            build_max_block(src.read(meta_offset(0), SECTOR_SIZE), count),
            f"MAX BLOCK:{count:03d}",
        )
    ]


def plan_set_label(src: BlockSource, slot: int, label: str) -> list[SectorWrite]:
    """Renombra un disquete cambiando su etiqueta en el BPB y en el directorio raíz."""
    from ..fs.fat import FatVolume
    from ..fs.fatformat import _label_bytes

    base = slot_offset(slot)
    boot = bytearray(src.read(base, SECTOR_SIZE))
    bpb = parse_bpb(bytes(boot))
    if bpb is None:
        raise FormatError(f"El slot {slot} no tiene BPB")
    raw = _label_bytes(label)
    out: list[SectorWrite] = []
    if bpb.ext_signature == 0x29:
        boot[43:54] = raw
        out.append(SectorWrite(base, bytes(boot), f"etiqueta BPB slot {slot}"))
    vol = FatVolume(src.read(base, bpb.total_sectors * bpb.bytes_per_sector), bpb)
    root_off = bpb.first_root_sector * SECTOR_SIZE
    root = bytearray(vol.root_raw())
    free_at = None
    for off in range(0, len(root), 32):
        first = root[off]
        attr = root[off + 11]
        if first == 0:
            free_at = off if free_at is None else free_at
            break
        if first == 0xE5:
            free_at = off if free_at is None else free_at
            continue
        if attr & 0x08 and attr & 0x0F != 0x0F:
            root[off : off + 11] = raw
            sec = off // SECTOR_SIZE
            out.append(
                SectorWrite(
                    base + root_off + sec * SECTOR_SIZE,
                    bytes(root[sec * SECTOR_SIZE : (sec + 1) * SECTOR_SIZE]),
                    f"etiqueta directorio slot {slot}",
                )
            )
            return out
    if free_at is None:
        raise FormatError("El directorio raíz está lleno: no cabe una etiqueta")
    root[free_at : free_at + 32] = raw + b"\x28" + bytes(20)
    sec = free_at // SECTOR_SIZE
    out.append(
        SectorWrite(
            base + root_off + sec * SECTOR_SIZE,
            bytes(root[sec * SECTOR_SIZE : (sec + 1) * SECTOR_SIZE]),
            f"etiqueta directorio slot {slot}",
        )
    )
    return out
