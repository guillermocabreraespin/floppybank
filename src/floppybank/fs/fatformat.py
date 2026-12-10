"""Creación de imágenes FAT12: en blanco o a partir de un árbol de ficheros."""
from __future__ import annotations

import os
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..core.errors import FormatError
from ..core.layout import (
    FORMAT_FILL,
    LABEL_PREFIX,
    SECTOR_SIZE,
    VENDOR_OEM,
    FloppyGeometry,
)

_MESSAGE = b"Disco no arrancable. Pulse una tecla para reiniciar.\r\n\0"
# xor ax,ax / mov ss,ax / mov sp,7C00 / mov ds,ax / mov si,msg / bucle teletipo / int 16 / int 19
_BOOT_CODE = bytes.fromhex("33C08ED0BC007C8ED8BE5E7CAC0AC07409B40EBB0700CD10EBF232E4CD16CD19")


def dos_datetime(epoch: float | None = None) -> tuple[int, int]:
    """Devuelve ``(hora, fecha)`` en formato FAT."""
    t = time.localtime(epoch if epoch is not None else time.time())
    year = max(t.tm_year, 1980)
    date = ((year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday
    tm = (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2)
    return tm, date


def _volume_id(seed: int = 0) -> int:
    tm, date = dos_datetime()
    return ((date << 16) | tm) ^ seed


def _label_bytes(label: str | bytes) -> bytes:
    raw = label if isinstance(label, bytes) else label.upper().encode("cp850", "replace")
    if len(raw) > 11:
        raise FormatError(f"Etiqueta demasiado larga: {label!r}")
    return raw.ljust(11, b" ")


def build_boot_sector(geo: FloppyGeometry, label: str | bytes, oem: bytes = VENDOR_OEM) -> bytes:
    """Sector de arranque con la disposición de campos del gestor original."""
    s = bytearray(SECTOR_SIZE)
    s[0:3] = b"\xeb\x3c\x90"
    s[3:11] = oem.ljust(8, b" ")[:8]
    struct.pack_into(
        "<HBHBHHBHHHII",
        s,
        11,
        SECTOR_SIZE,
        geo.sectors_per_cluster,
        1,
        2,
        geo.root_entries,
        geo.total_sectors,
        geo.media,
        geo.sectors_per_fat,
        geo.sectors_per_track,
        geo.heads,
        0,
        0,
    )
    s[38] = 0x29
    struct.pack_into("<I", s, 39, _volume_id(geo.total_sectors))
    s[43:54] = _label_bytes(label)
    s[54:62] = b"FAT12   "
    s[62 : 62 + len(_BOOT_CODE)] = _BOOT_CODE
    s[0x5E - 0 + 0 : 0x5E + len(_MESSAGE)] = _MESSAGE  # justo tras el código (0x3E + 32)
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def format_image(
    geo: FloppyGeometry,
    label: str | bytes = "",
    fill: int = FORMAT_FILL,
    oem: bytes = VENDOR_OEM,
) -> bytes:
    """Imagen en blanco. Por defecto usa el relleno 0xF6 que usa el gestor."""
    img = bytearray(bytes([fill]) * geo.size_bytes)
    img[: SECTOR_SIZE] = build_boot_sector(geo, label or "NO NAME", oem)
    fat = bytearray(geo.sectors_per_fat * SECTOR_SIZE)
    fat[0:3] = bytes([geo.media, 0xFF, 0xFF])
    for i in range(2):
        start = (1 + i * geo.sectors_per_fat) * SECTOR_SIZE
        img[start : start + len(fat)] = fat
    root_start = (1 + 2 * geo.sectors_per_fat) * SECTOR_SIZE
    root_len = geo.root_sectors * SECTOR_SIZE
    img[root_start : root_start + root_len] = bytes(root_len)
    if label:
        tm, date = dos_datetime()
        entry = _dir_entry(_label_bytes(label), 0x08, 0, 0, tm, date)
        img[root_start : root_start + 32] = entry
    return bytes(img)


def vendor_label(slot: int) -> str:
    """Etiqueta del gestor: FLPPY<slot> (verificado en el slot 2..99 de la muestra)."""
    return f"{LABEL_PREFIX}{slot}"


def _dir_entry(
    name: bytes, attr: int, cluster: int, size: int, tm: int, date: int
) -> bytes:
    e = bytearray(32)
    e[0:11] = name
    e[11] = attr
    struct.pack_into("<H", e, 14, tm)
    struct.pack_into("<H", e, 16, date)
    struct.pack_into("<H", e, 18, date)
    struct.pack_into("<H", e, 22, tm)
    struct.pack_into("<H", e, 24, date)
    struct.pack_into("<H", e, 26, cluster)
    struct.pack_into("<I", e, 28, size)
    return bytes(e)


def short_name(name: str) -> bytes:
    """Convierte a 8.3; falla si el nombre no cabe, porque renombrar sería una alteración."""
    upper = name.upper()
    base, _, ext = upper.partition(".")
    if not base or len(base) > 8 or len(ext) > 3 or "." in ext:
        raise FormatError(f"El nombre no es 8.3: {name!r}")
    allowed = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")
    for ch in (base + ext).encode("cp850", "replace"):
        if ch < 0x80 and ch not in allowed:
            raise FormatError(f"Carácter no válido en {name!r}")
    return base.encode("cp850").ljust(8, b" ") + ext.encode("cp850").ljust(3, b" ")


@dataclass
class TreeNode:
    """Fichero o directorio a escribir en una imagen."""

    name: str
    data: bytes = b""
    attr: int = 0x20
    mtime: float | None = None
    children: list[TreeNode] = field(default_factory=list)
    is_dir: bool = False


class Fat12Builder:
    """Construye una imagen FAT12 colocando los ficheros de forma contigua."""

    def __init__(
        self,
        geo: FloppyGeometry,
        boot_sector: bytes | None = None,
        fill: int = 0x00,
    ) -> None:
        self.geo = geo
        self.img = bytearray(bytes([fill]) * geo.size_bytes)
        self.img[: SECTOR_SIZE] = boot_sector or build_boot_sector(geo, "")
        self.next_cluster = 2
        self.fat = bytearray(geo.sectors_per_fat * SECTOR_SIZE)
        self.fat[0:3] = bytes([geo.media, 0xFF, 0xFF])
        self.root = bytearray(geo.root_sectors * SECTOR_SIZE)
        self.root_used = 0
        self._cluster_bytes = geo.sectors_per_cluster * SECTOR_SIZE

    def _set_fat(self, cluster: int, value: int) -> None:
        off = cluster + cluster // 2
        if cluster & 1:
            self.fat[off] = (self.fat[off] & 0x0F) | ((value & 0x0F) << 4)
            self.fat[off + 1] = (value >> 4) & 0xFF
        else:
            self.fat[off] = value & 0xFF
            self.fat[off + 1] = (self.fat[off + 1] & 0xF0) | ((value >> 8) & 0x0F)

    def _alloc(self, data: bytes) -> int:
        """Reserva clústeres contiguos, copia ``data`` y devuelve el primero."""
        if not data:
            return 0
        count = (len(data) + self._cluster_bytes - 1) // self._cluster_bytes
        if self.next_cluster + count - 1 > self.geo.clusters + 1:
            raise FormatError("Los ficheros no caben en la imagen")
        first = self.next_cluster
        for i in range(count):
            c = first + i
            self._set_fat(c, 0xFFF if i == count - 1 else c + 1)
            off = (self.geo.data_start + (c - 2) * self.geo.sectors_per_cluster) * SECTOR_SIZE
            chunk = data[i * self._cluster_bytes : (i + 1) * self._cluster_bytes]
            # El resto del clúster se pone a cero: no filtra relleno como contenido.
            self.img[off : off + self._cluster_bytes] = chunk.ljust(self._cluster_bytes, b"\0")
        self.next_cluster += count
        return first

    def add_root_raw(self, entry: bytes) -> None:
        if self.root_used + 32 > len(self.root):
            raise FormatError("Directorio raíz lleno")
        self.root[self.root_used : self.root_used + 32] = entry
        self.root_used += 32

    def add_volume_label(self, raw_label: bytes) -> None:
        """Añade la etiqueta tal cual, incluidos bytes no imprimibles del original."""
        tm, date = dos_datetime()
        self.add_root_raw(_dir_entry(raw_label.ljust(11, b" ")[:11], 0x28, 0, 0, tm, date))

    def add_node(self, node: TreeNode) -> None:
        self._add(node, self._root_sink, 0)

    def _root_sink(self, entry: bytes) -> None:
        self.add_root_raw(entry)

    def _add(self, node: TreeNode, sink: object, parent_cluster: int) -> None:
        tm, date = dos_datetime(node.mtime)
        if not node.is_dir:
            first = self._alloc(node.data)
            sink(_dir_entry(short_name(node.name), node.attr, first, len(node.data), tm, date))  # type: ignore[operator]
            return
        # Directorio: se reserva primero para fijar «.» y conocer su primer clúster.
        need = 32 * (2 + len(node.children))
        need = max(need, 1)
        raw = bytearray((need + self._cluster_bytes - 1) // self._cluster_bytes * self._cluster_bytes)
        first = self._alloc(bytes(raw))
        entries = bytearray()
        entries += _dir_entry(b".          ", 0x10, first, 0, tm, date)
        entries += _dir_entry(b"..         ", 0x10, parent_cluster, 0, tm, date)
        for child in node.children:
            self._add(child, entries.extend, first)
        off = (self.geo.data_start + (first - 2) * self.geo.sectors_per_cluster) * SECTOR_SIZE
        self.img[off : off + len(entries)] = entries
        sink(_dir_entry(short_name(node.name), 0x10, first, 0, tm, date))  # type: ignore[operator]

    def finish(self) -> bytes:
        for i in range(2):
            start = (1 + i * self.geo.sectors_per_fat) * SECTOR_SIZE
            self.img[start : start + len(self.fat)] = self.fat
        start = (1 + 2 * self.geo.sectors_per_fat) * SECTOR_SIZE
        self.img[start : start + len(self.root)] = self.root
        return bytes(self.img)


def node_from_path(path: Path, order: list[str] | None = None) -> TreeNode:
    """Crea un árbol a partir de un directorio local."""
    st = path.stat()
    if path.is_dir():
        names = sorted(os.listdir(path), key=_order_key(order))
        return TreeNode(
            name=path.name,
            is_dir=True,
            attr=0x10,
            mtime=st.st_mtime,
            children=[node_from_path(path / n, order) for n in names],
        )
    return TreeNode(name=path.name, data=path.read_bytes(), mtime=st.st_mtime)


def _order_key(order: list[str] | None):  # type: ignore[no-untyped-def]
    pos = {n.upper(): i for i, n in enumerate(order or [])}
    return lambda n: (pos.get(n.upper(), len(pos)), n.upper())
