"""Lectura, identificación y conversión de ficheros de imagen de disquete.

La extensión no decide el formato: ``.dsk`` puede ser un volcado crudo de PC o un
contenedor de Amstrad CPC con otra geometría, y ``.img`` puede ser un volcado de
disco duro. Por eso se identifica por contenido.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ..core.errors import FormatError, NotConvertible
from ..core.layout import GEOMETRY_BY_SIZE, SECTOR_SIZE, FloppyGeometry
from ..fs.fat import Bpb, parse_bpb

RAW_EXTENSIONS = {".dsk", ".img", ".ima", ".flp", ".vfd", ".bin", ".144", ".360", ".720"}


class ImageKind(str, Enum):
    RAW = "crudo sector a sector"
    IMD = "ImageDisk (.imd)"
    VHD_FIXED = "VHD fijo"
    CPC_DSK = "Amstrad CPC DSK"
    CPC_EDSK = "Amstrad CPC EDSK"
    TELEDISK = "Teledisk (.td0)"
    CQM = "CopyQM (.cqm)"
    DMK = "DMK"
    SCP = "SuperCard Pro (.scp)"
    HFE = "HxC (.hfe)"
    KF = "KryoFlux"
    UNKNOWN = "desconocido"


#: Formatos que se identifican pero no se convierten: contienen datos de flujo
#: magnético, compresión o geometría que no tienen equivalente sector a sector
#: garantizado. Convertirlos a ciegas produciría imágenes engañosas.
NON_CONVERTIBLE = {
    ImageKind.CPC_DSK: "Geometría y sectores de CP/M, no un volumen FAT de PC",
    ImageKind.CPC_EDSK: "Geometría y sectores de CP/M con protección, no un volumen FAT de PC",
    ImageKind.TELEDISK: "Compresión LZSS propietaria sin especificación oficial",
    ImageKind.CQM: "Compresión propietaria sin especificación oficial",
    ImageKind.DMK: "Volcado de pista con marcas de direcciones; requiere decodificar FM/MFM",
    ImageKind.SCP: "Flujo magnético; requiere decodificar MFM",
    ImageKind.HFE: "Pista codificada MFM; requiere decodificar MFM",
    ImageKind.KF: "Flujo magnético; requiere decodificar MFM",
}


@dataclass
class ImageInfo:
    """Resultado de examinar una imagen."""

    path: str
    kind: ImageKind
    file_size: int
    logical_size: int
    geometry: FloppyGeometry | None
    bpb: Bpb | None
    notes: list[str] = field(default_factory=list)

    @property
    def convertible(self) -> bool:
        return self.kind not in NON_CONVERTIBLE and self.kind is not ImageKind.UNKNOWN

    @property
    def fs_type(self) -> str:
        return self.bpb.kind.value if self.bpb else "ninguno"


def detect_kind(head: bytes, tail: bytes, file_size: int) -> ImageKind:
    if head.startswith(b"IMD "):
        return ImageKind.IMD
    if head.startswith(b"MV - CPC"):
        return ImageKind.CPC_DSK
    if head.startswith(b"EXTENDED"):
        return ImageKind.CPC_EDSK
    if head[:2] in (b"TD", b"td") and len(head) > 4 and head[2] == 0:
        return ImageKind.TELEDISK
    if head.startswith(b"CQ\x14"):
        return ImageKind.CQM
    if head.startswith(b"SCP"):
        return ImageKind.SCP
    if head.startswith(b"HXCPICFE"):
        return ImageKind.HFE
    if len(tail) >= 512 and tail[-512:-504] == b"conectix":
        return ImageKind.VHD_FIXED
    if file_size in GEOMETRY_BY_SIZE or parse_bpb(head[:SECTOR_SIZE]) is not None:
        return ImageKind.RAW
    if file_size % SECTOR_SIZE == 0 and file_size > 0:
        return ImageKind.RAW
    return ImageKind.UNKNOWN


def inspect_image(path: str | Path) -> ImageInfo:
    p = Path(path)
    size = p.stat().st_size
    with open(p, "rb") as f:
        head = f.read(SECTOR_SIZE)
        f.seek(max(size - SECTOR_SIZE, 0))
        tail = f.read(SECTOR_SIZE)
    kind = detect_kind(head, tail, size)
    notes: list[str] = []
    bpb: Bpb | None = None
    logical = size
    geo: FloppyGeometry | None = None

    if kind in NON_CONVERTIBLE:
        notes.append(NON_CONVERTIBLE[kind])
    elif kind is ImageKind.UNKNOWN:
        notes.append("No se reconoce el formato")
    else:
        raw = load_raw(p, kind)
        logical = len(raw)
        geo = GEOMETRY_BY_SIZE.get(logical)
        bpb = parse_bpb(raw[:SECTOR_SIZE])
        if bpb is None:
            notes.append("El primer sector no contiene un BPB válido: sin sistema FAT reconocible")
        else:
            declared = bpb.total_sectors * bpb.bytes_per_sector
            if declared != logical:
                notes.append(
                    f"El BPB declara {declared} B y el fichero tiene {logical} B"
                    + (": imagen incompleta" if declared > logical else ": hay datos sobrantes")
                )
            if geo is None and declared in GEOMETRY_BY_SIZE:
                geo = GEOMETRY_BY_SIZE[declared]
        if geo is None:
            notes.append("El tamaño no corresponde a ninguna geometría estándar de disquete")
    return ImageInfo(str(p), kind, size, logical, geo, bpb, notes)


def load_raw(path: str | Path, kind: ImageKind | None = None) -> bytes:
    """Devuelve el contenido sector a sector, sea cual sea el contenedor admitido."""
    data = Path(path).read_bytes()
    if kind is None:
        kind = detect_kind(data[:SECTOR_SIZE], data[-SECTOR_SIZE:], len(data))
    if kind is ImageKind.RAW:
        return data
    if kind is ImageKind.VHD_FIXED:
        return data[:-512]
    if kind is ImageKind.IMD:
        return imd_to_raw(data)
    if kind in NON_CONVERTIBLE:
        raise NotConvertible(f"{kind.value}: {NON_CONVERTIBLE[kind]}")
    raise FormatError(f"Formato no reconocido en {path}")


def imd_to_raw(data: bytes) -> bytes:
    """Decodifica ImageDisk. Falla si la pista no es uniforme, porque habría que inventar datos."""
    end = data.find(0x1A)
    if end < 0:
        raise FormatError("IMD sin fin de cabecera")
    pos = end + 1
    tracks: dict[tuple[int, int], bytes] = {}
    spt_seen: set[int] = set()
    while pos < len(data):
        if pos + 5 > len(data):
            raise FormatError("IMD truncado en cabecera de pista")
        mode, cyl, head_raw, nsec, size_code = data[pos : pos + 5]
        pos += 5
        head = head_raw & 0x01
        has_cyl_map = bool(head_raw & 0x80)
        has_head_map = bool(head_raw & 0x40)
        if size_code > 6:
            raise FormatError(f"Tamaño de sector IMD no válido: {size_code}")
        size = 128 << size_code
        if size != SECTOR_SIZE:
            raise NotConvertible(f"Sectores de {size} B en cilindro {cyl}: no es un disco de PC")
        secmap = data[pos : pos + nsec]
        pos += nsec
        if has_cyl_map:
            pos += nsec
        if has_head_map:
            pos += nsec
        sectors: dict[int, bytes] = {}
        for i in range(nsec):
            rec = data[pos]
            pos += 1
            if rec == 0:
                raise NotConvertible(
                    f"Sector ilegible en origen (C{cyl} H{head} S{secmap[i]}): "
                    "no se rellenará con datos inventados"
                )
            if rec in (1, 3, 5, 7):
                sectors[secmap[i]] = data[pos : pos + size]
                pos += size
            elif rec in (2, 4, 6, 8):
                sectors[secmap[i]] = bytes([data[pos]]) * size
                pos += 1
            else:
                raise FormatError(f"Registro IMD desconocido: {rec}")
        if nsec:
            if sorted(sectors) != list(range(1, nsec + 1)):
                raise NotConvertible(f"Numeración de sectores no estándar en C{cyl} H{head}")
            spt_seen.add(nsec)
            tracks[(cyl, head)] = b"".join(sectors[i] for i in range(1, nsec + 1))
        _ = mode
    if len(spt_seen) > 1:
        raise NotConvertible(f"Pistas con distinto número de sectores: {sorted(spt_seen)}")
    return b"".join(tracks[k] for k in sorted(tracks))


def raw_to_imd(raw: bytes, geo: FloppyGeometry, comment: str = "FloppyBank") -> bytes:
    """Codifica un volcado crudo como ImageDisk, sin pérdida."""
    mode = 3 if geo.sectors_per_track >= 15 else 4  # 500 kbps HD / 300 kbps DD (MFM)
    out = bytearray(f"IMD 1.18: {comment}\r\n".encode("ascii") + b"\x1a")
    pos = 0
    spt = geo.sectors_per_track
    for cyl in range(geo.cylinders):
        for head in range(geo.heads):
            out += bytes([mode, cyl, head, spt, 2])
            out += bytes(range(1, spt + 1))
            for _ in range(spt):
                sector = raw[pos : pos + SECTOR_SIZE]
                pos += SECTOR_SIZE
                if sector == bytes([sector[0]]) * SECTOR_SIZE:
                    out += bytes([2, sector[0]])
                else:
                    out += b"\x01" + sector
    return bytes(out)


def raw_to_vhd(raw: bytes, geo: FloppyGeometry | None = None) -> bytes:
    """Añade un pie VHD fijo. El contenido crudo no cambia."""
    size = len(raw)
    if size % SECTOR_SIZE:
        raise FormatError("El tamaño no es múltiplo de 512")
    sectors = size // SECTOR_SIZE
    if geo is not None:
        cyl, heads, spt = geo.cylinders, geo.heads, geo.sectors_per_track
    else:
        spt, heads = 17, 4
        cyl = max(sectors // (spt * heads), 1)
    footer = bytearray(512)
    footer[0:8] = b"conectix"
    struct.pack_into(">II", footer, 8, 2, 0x00010000)
    struct.pack_into(">Q", footer, 16, 0xFFFFFFFFFFFFFFFF)
    footer[28:32] = b"fbnk"
    struct.pack_into(">I", footer, 32, 0x00010000)
    footer[36:40] = b"Wi2k"
    struct.pack_into(">QQ", footer, 40, size, size)
    struct.pack_into(">HBB", footer, 56, cyl, heads, spt)
    struct.pack_into(">I", footer, 60, 2)
    checksum = (~sum(footer)) & 0xFFFFFFFF
    struct.pack_into(">I", footer, 64, checksum)
    return raw + bytes(footer)


def pad_to_geometry(raw: bytes, geo: FloppyGeometry) -> bytes:
    """Completa con ceros una imagen corta. Rechaza recortar para no perder datos."""
    if len(raw) > geo.size_bytes:
        extra = raw[geo.size_bytes :]
        if extra.strip(b"\0"):
            raise FormatError(
                f"La imagen tiene {len(extra)} B con datos tras el fin de {geo.name}: no se recorta"
            )
        return raw[: geo.size_bytes]
    return raw.ljust(geo.size_bytes, b"\0")


def compare_bytes(a: bytes, b: bytes, limit: int = 2000) -> tuple[int, list[tuple[int, int, int]]]:
    """Compara byte a byte. Devuelve total de diferencias y una muestra ``(offset, a, b)``."""
    n = min(len(a), len(b))
    diffs = 0
    sample: list[tuple[int, int, int]] = []
    if a[:n] != b[:n]:
        for i in range(n):
            if a[i] != b[i]:
                diffs += 1
                if len(sample) < limit:
                    sample.append((i, a[i], b[i]))
    diffs += abs(len(a) - len(b))
    return diffs, sample
