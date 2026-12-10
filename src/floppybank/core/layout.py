"""Constantes del formato de almacenamiento del emulador.

Cada valor indica su procedencia. «RE» significa que se dedujo por descompilación
de ``USB_Floppy_Manager_v140i.exe`` (dirección entre paréntesis). Ver
``docs/INFORME_INGENIERIA_INVERSA.md`` para la evidencia completa.
"""
from __future__ import annotations

from dataclasses import dataclass

SECTOR_SIZE = 512

#: RE (0x4030a0/0x403130): offset = (slot * 0xC00 + sector) * 0x200
SLOT_SECTORS = 0xC00
SLOT_BYTES = SLOT_SECTORS * SECTOR_SIZE  # 1 572 864 B = 1,5 MiB

#: RE (0x409ea0): último sector del slot; contiene ``UPDATE TIME:``.
META_SECTOR = 0xBFF
META_OFFSET_BYTES = META_SECTOR * SECTOR_SIZE

#: RE (0x40bee0): el gestor nunca lista más de 100 slots.
VENDOR_MAX_SLOTS = 100

#: RE (0x409e..): cadenas del sector de metadatos.
UPDATE_TIME_TAG = b"UPDATE TIME:"
#: RE (0x409fd0/0x409d60): ``MAX BLOCK:%03d`` a offset 0x50 del sector meta del slot 0.
MAX_BLOCK_TAG = b"MAX BLOCK:"
MAX_BLOCK_OFFSET = 0x50

#: RE (0x4085c0): relleno de una imagen en un formateo completo.
FORMAT_FILL = 0xF6
#: RE (0x4085c0): OEM y patrón de etiqueta.
VENDOR_OEM = b"MSDOS5.0"
LABEL_PREFIX = "FLPPY"


@dataclass(frozen=True)
class FloppyGeometry:
    """Geometría de un formato de disquete con su BPB estándar."""

    key: str
    name: str
    total_sectors: int
    sectors_per_track: int
    heads: int
    media: int
    sectors_per_cluster: int
    root_entries: int
    sectors_per_fat: int
    vendor_type: int | None = None  # Valor interno del gestor (1, 2, 3)

    @property
    def size_bytes(self) -> int:
        return self.total_sectors * SECTOR_SIZE

    @property
    def cylinders(self) -> int:
        return self.total_sectors // (self.sectors_per_track * self.heads)

    @property
    def root_sectors(self) -> int:
        return (self.root_entries * 32 + SECTOR_SIZE - 1) // SECTOR_SIZE

    @property
    def data_start(self) -> int:
        return 1 + 2 * self.sectors_per_fat + self.root_sectors

    @property
    def clusters(self) -> int:
        return (self.total_sectors - self.data_start) // self.sectors_per_cluster


#: Los tres primeros son los únicos que formatea el gestor original (RE 0x4085c0).
#: Los restantes son estándares de PC, reconocibles y convertibles; el firmware no
#: tiene por qué servirlos correctamente (ver limitaciones en la documentación).
GEOMETRIES: tuple[FloppyGeometry, ...] = (
    FloppyGeometry("1440", "3,5\" HD 1,44 MB", 2880, 18, 2, 0xF0, 1, 224, 9, 1),
    FloppyGeometry("1200", "5,25\" HD 1,2 MB", 2400, 15, 2, 0xF9, 1, 224, 7, 2),
    FloppyGeometry("720", "3,5\" DD 720 KB", 1440, 9, 2, 0xF9, 2, 112, 3, 3),
    FloppyGeometry("360", "5,25\" DD 360 KB", 720, 9, 2, 0xFD, 2, 112, 2),
    FloppyGeometry("320", "5,25\" DD 320 KB", 640, 8, 2, 0xFF, 2, 112, 1),
    FloppyGeometry("180", "5,25\" SD 180 KB", 360, 9, 1, 0xFC, 1, 64, 2),
    FloppyGeometry("160", "5,25\" SD 160 KB", 320, 8, 1, 0xFE, 1, 64, 1),
    FloppyGeometry("1680", "3,5\" DMF 1,68 MB", 3360, 21, 2, 0xF0, 2, 16, 5),
)

GEOMETRY_BY_KEY = {g.key: g for g in GEOMETRIES}
GEOMETRY_BY_SIZE = {g.size_bytes: g for g in GEOMETRIES}
VENDOR_GEOMETRIES = tuple(g for g in GEOMETRIES if g.vendor_type is not None)

#: RE (0x409ce0): el gestor clasifica por número de clústeres libres+usados que
#: devuelve su librería FAT, no por tamaño del BPB.
VENDOR_CLUSTERS_TO_TYPE = {0xB1F: 1, 0x942: 2, 0x592: 3}


def slot_offset(slot: int) -> int:
    """Offset en bytes del primer sector de ``slot``."""
    if slot < 0:
        raise ValueError(f"slot negativo: {slot}")
    return slot * SLOT_BYTES


def slot_capacity(device_bytes: int) -> int:
    """Número de slots completos que caben en un dispositivo."""
    return device_bytes // SLOT_BYTES


def vendor_slot_limit(device_bytes: int) -> int:
    """Límite del gestor original: mínimo entre capacidad y 100 (RE 0x40bee0)."""
    return min(slot_capacity(device_bytes), VENDOR_MAX_SLOTS)
