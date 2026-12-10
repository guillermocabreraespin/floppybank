"""Parser y verificador FAT12/16/32 sobre un búfer en memoria, propio y de solo lectura.

Se implementa aquí porque hay que tolerar estructuras dañadas y además informar con
detalle de cada inconsistencia; las bibliotecas habituales se limitan a fallar. La
creación de sistemas de ficheros está en :mod:`floppybank.fs.fatformat`.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import Enum

from ..core.layout import SECTOR_SIZE


class FatKind(str, Enum):
    FAT12 = "FAT12"
    FAT16 = "FAT16"
    FAT32 = "FAT32"


@dataclass(frozen=True)
class Bpb:
    """BIOS Parameter Block."""

    jump: bytes
    oem: bytes
    bytes_per_sector: int
    sectors_per_cluster: int
    reserved_sectors: int
    num_fats: int
    root_entries: int
    total_sectors: int
    media: int
    sectors_per_fat: int
    sectors_per_track: int
    heads: int
    hidden_sectors: int
    ext_signature: int
    volume_id: int
    volume_label: bytes
    fs_type_label: bytes
    state_flags: int
    boot_signature: bytes
    root_cluster: int = 0

    @property
    def root_dir_sectors(self) -> int:
        if self.bytes_per_sector == 0:
            return 0
        return (self.root_entries * 32 + self.bytes_per_sector - 1) // self.bytes_per_sector

    @property
    def first_fat_sector(self) -> int:
        return self.reserved_sectors

    @property
    def first_root_sector(self) -> int:
        return self.reserved_sectors + self.num_fats * self.sectors_per_fat

    @property
    def first_data_sector(self) -> int:
        return self.first_root_sector + self.root_dir_sectors

    @property
    def cluster_count(self) -> int:
        if self.sectors_per_cluster == 0:
            return 0
        data = self.total_sectors - self.first_data_sector
        return max(data, 0) // self.sectors_per_cluster

    @property
    def kind(self) -> FatKind:
        """Tipo FAT según la regla oficial de Microsoft (nº de clústeres)."""
        if self.cluster_count < 4085:
            return FatKind.FAT12
        if self.cluster_count < 65525:
            return FatKind.FAT16
        return FatKind.FAT32

    @property
    def cylinders(self) -> int:
        div = self.sectors_per_track * self.heads
        return self.total_sectors // div if div else 0


def parse_bpb(sector: bytes) -> Bpb | None:
    """Interpreta un sector de arranque. Devuelve ``None`` si el BPB es imposible."""
    if len(sector) < 62:
        return None
    (bps, spc, res, nfats, root, tot16, media, spf16, spt, heads, hidden, tot32) = struct.unpack(
        "<HBHBHHBHHHII", sector[11:36]
    )
    if bps not in (512, 1024, 2048, 4096):
        return None
    if spc == 0 or spc & (spc - 1):
        return None
    if res == 0 or nfats == 0 or nfats > 4:
        return None
    if media < 0xE5 and media != 0:
        return None
    total = tot16 or tot32
    if total == 0:
        return None
    spf = spf16
    root_cluster = 0
    ext_offset = 36
    if spf16 == 0 and len(sector) >= 90:  # FAT32
        spf = struct.unpack("<I", sector[36:40])[0]
        root_cluster = struct.unpack("<I", sector[44:48])[0]
        ext_offset = 64
    if spf == 0:
        return None
    state = sector[ext_offset + 1]
    ext_sig = sector[ext_offset + 2]
    has_ext = ext_sig in (0x28, 0x29)
    return Bpb(
        jump=sector[0:3],
        oem=sector[3:11],
        bytes_per_sector=bps,
        sectors_per_cluster=spc,
        reserved_sectors=res,
        num_fats=nfats,
        root_entries=root,
        total_sectors=total,
        media=media,
        sectors_per_fat=spf,
        sectors_per_track=spt,
        heads=heads,
        hidden_sectors=hidden,
        ext_signature=ext_sig,
        volume_id=struct.unpack("<I", sector[ext_offset + 3:ext_offset + 7])[0] if has_ext else 0,
        volume_label=sector[ext_offset + 7:ext_offset + 18] if has_ext else b"",
        fs_type_label=sector[ext_offset + 18:ext_offset + 26] if ext_sig == 0x29 else b"",
        state_flags=state,
        boot_signature=sector[510:512],
        root_cluster=root_cluster,
    )


@dataclass
class DirEntry:
    """Entrada de directorio ya decodificada."""

    path: str
    name: str
    attr: int
    first_cluster: int
    size: int
    wtime: int
    wdate: int
    deleted: bool = False
    raw_name: bytes = b""
    long_name: str = ""

    @property
    def is_dir(self) -> bool:
        return bool(self.attr & 0x10)

    @property
    def is_volume(self) -> bool:
        return bool(self.attr & 0x08) and self.attr & 0x0F != 0x0F

    @property
    def timestamp(self) -> str:
        if not self.wdate:
            return ""
        y, m, d = 1980 + (self.wdate >> 9), (self.wdate >> 5) & 15, self.wdate & 31
        hh, mm, ss = self.wtime >> 11, (self.wtime >> 5) & 63, (self.wtime & 31) * 2
        return f"{y:04d}-{m:02d}-{d:02d} {hh:02d}:{mm:02d}:{ss:02d}"


@dataclass
class FatIssue:
    code: str
    severity: str  # "info" | "warning" | "error"
    message: str
    sector: int | None = None


@dataclass
class FatReport:
    """Resultado de comprobar un volumen."""

    bpb: Bpb | None
    issues: list[FatIssue] = field(default_factory=list)
    entries: list[DirEntry] = field(default_factory=list)
    used_clusters: int = 0
    free_clusters: int = 0
    bad_clusters: int = 0
    lost_clusters: int = 0
    label: str = ""
    deleted_entries: int = 0

    @property
    def ok(self) -> bool:
        return self.bpb is not None and not any(i.severity == "error" for i in self.issues)


def _decode(raw: bytes) -> str:
    return raw.decode("cp850", "replace")


def _short_name(raw: bytes) -> str:
    base = _decode(raw[:8]).rstrip(" ")
    ext = _decode(raw[8:11]).rstrip(" ")
    return f"{base}.{ext}" if ext else base


class FatVolume:
    """Vista de un volumen FAT contenido en un búfer."""

    def __init__(self, data: bytes, bpb: Bpb | None = None) -> None:
        self.data = data
        parsed = bpb or parse_bpb(data[:SECTOR_SIZE])
        if parsed is None:
            raise ValueError("Sector de arranque sin BPB válido")
        self.bpb = parsed
        self.kind = parsed.kind
        self._bps = parsed.bytes_per_sector

    def sector(self, n: int, count: int = 1) -> bytes:
        return self.data[n * self._bps : (n + count) * self._bps]

    def fat_copy(self, index: int = 0) -> bytes:
        return self.sector(
            self.bpb.first_fat_sector + index * self.bpb.sectors_per_fat,
            self.bpb.sectors_per_fat,
        )

    @property
    def max_cluster(self) -> int:
        return self.bpb.cluster_count + 1

    def fat_entry(self, cluster: int, fat: bytes | None = None) -> int:
        fat = fat if fat is not None else self.fat_copy(0)
        if self.kind is FatKind.FAT12:
            off = cluster + cluster // 2
            if off + 1 >= len(fat):
                return 0xFFF
            v = fat[off] | fat[off + 1] << 8
            return v >> 4 if cluster & 1 else v & 0xFFF
        if self.kind is FatKind.FAT16:
            off = cluster * 2
            if off + 1 >= len(fat):
                return 0xFFFF
            return int(struct.unpack_from("<H", fat, off)[0])
        off = cluster * 4
        if off + 3 >= len(fat):
            return 0x0FFFFFFF
        return int(struct.unpack_from("<I", fat, off)[0]) & 0x0FFFFFFF

    @property
    def _eoc(self) -> int:
        return {FatKind.FAT12: 0xFF8, FatKind.FAT16: 0xFFF8, FatKind.FAT32: 0x0FFFFFF8}[self.kind]

    @property
    def _bad(self) -> int:
        return {FatKind.FAT12: 0xFF7, FatKind.FAT16: 0xFFF7, FatKind.FAT32: 0x0FFFFFF7}[self.kind]

    def chain(self, start: int, fat: bytes | None = None) -> tuple[list[int], str]:
        """Sigue una cadena. Devuelve clústeres y un motivo de error o ``""``."""
        fat = fat if fat is not None else self.fat_copy(0)
        out: list[int] = []
        seen: set[int] = set()
        cur = start
        while True:
            if cur < 2 or cur > self.max_cluster:
                return out, f"clúster fuera de rango {cur}"
            if cur in seen:
                return out, f"bucle en el clúster {cur}"
            seen.add(cur)
            out.append(cur)
            nxt = self.fat_entry(cur, fat)
            if nxt >= self._eoc:
                return out, ""
            if nxt == 0:
                return out, f"cadena interrumpida en {cur} (clúster libre)"
            if nxt == self._bad:
                return out, f"cadena apunta a clúster defectuoso en {cur}"
            cur = nxt

    def cluster_offset(self, cluster: int) -> int:
        return (self.bpb.first_data_sector + (cluster - 2) * self.bpb.sectors_per_cluster) * self._bps

    def read_clusters(self, clusters: list[int]) -> bytes:
        size = self.bpb.sectors_per_cluster * self._bps
        return b"".join(
            self.data[self.cluster_offset(c) : self.cluster_offset(c) + size] for c in clusters
        )

    def _parse_dir(self, raw: bytes, parent: str) -> list[DirEntry]:
        out: list[DirEntry] = []
        lfn: dict[int, str] = {}
        for off in range(0, len(raw) - 31, 32):
            e = raw[off : off + 32]
            first = e[0]
            if first == 0:
                break
            attr = e[11]
            if attr & 0x3F == 0x0F:
                seq = e[0] & 0x1F
                chunk = e[1:11] + e[14:26] + e[28:32]
                lfn[seq] = chunk.decode("utf-16-le", "replace").split("\0")[0].rstrip("￿")
                continue
            deleted = first == 0xE5
            name_raw = (b"\xe5" + e[1:11]) if first == 0x05 else e[:11]
            short = _short_name(name_raw)
            if deleted:
                short = "?" + short[1:]
            longname = "".join(lfn[k] for k in sorted(lfn)) if lfn else ""
            lfn = {}
            cluster = struct.unpack_from("<H", e, 26)[0]
            if self.kind is FatKind.FAT32:
                cluster |= struct.unpack_from("<H", e, 20)[0] << 16
            size = struct.unpack_from("<I", e, 28)[0]
            shown = longname or short
            out.append(
                DirEntry(
                    path=f"{parent}/{shown}" if parent else shown,
                    name=shown,
                    attr=attr,
                    first_cluster=cluster,
                    size=size,
                    wtime=struct.unpack_from("<H", e, 22)[0],
                    wdate=struct.unpack_from("<H", e, 24)[0],
                    deleted=deleted,
                    raw_name=e[:11],
                    long_name=longname,
                )
            )
        return out

    def root_raw(self) -> bytes:
        if self.kind is FatKind.FAT32:
            chain, _ = self.chain(self.bpb.root_cluster)
            return self.read_clusters(chain)
        return self.sector(self.bpb.first_root_sector, self.bpb.root_dir_sectors)

    def walk(self) -> list[DirEntry]:
        """Devuelve todas las entradas, incluidas las borradas, sin seguir bucles."""
        out: list[DirEntry] = []
        visited: set[int] = set()

        def recurse(raw: bytes, parent: str) -> None:
            for e in self._parse_dir(raw, parent):
                out.append(e)
                if e.is_dir and not e.deleted and e.name not in (".", ".."):
                    if e.first_cluster in visited or e.first_cluster < 2:
                        continue
                    visited.add(e.first_cluster)
                    chain, _ = self.chain(e.first_cluster)
                    recurse(self.read_clusters(chain), e.path)

        recurse(self.root_raw(), "")
        return out

    def read_file(self, entry: DirEntry) -> bytes:
        if entry.size == 0 or entry.first_cluster < 2:
            return b""
        chain, _ = self.chain(entry.first_cluster)
        return self.read_clusters(chain)[: entry.size]

    def check(self) -> FatReport:
        return check_volume(self)


def check_volume(vol: FatVolume) -> FatReport:
    """Comprobación lógica, equivalente a ``fsck -n``. No modifica nada."""
    bpb = vol.bpb
    rep = FatReport(bpb=bpb)

    def issue(code: str, sev: str, msg: str, sector: int | None = None) -> None:
        rep.issues.append(FatIssue(code, sev, msg, sector))

    expected = bpb.total_sectors * bpb.bytes_per_sector
    if len(vol.data) < expected:
        issue(
            "TRUNCATED",
            "error",
            f"El volumen declara {expected} B y solo hay {len(vol.data)} B",
        )
    if bpb.boot_signature != b"\x55\xaa":
        issue("NO_BOOT_SIG", "warning", "Falta la firma 55AA del sector de arranque", 0)
    if bpb.jump[0] not in (0xEB, 0xE9):
        issue("NO_JUMP", "warning", f"Instrucción de salto inusual: {bpb.jump.hex()}", 0)
    if bpb.state_flags & 1:
        issue("DIRTY", "info", "Volumen marcado como sucio (no se desmontó limpiamente)", 0)

    # Copias de la FAT
    fat0 = vol.fat_copy(0)
    if len(fat0) < bpb.sectors_per_fat * bpb.bytes_per_sector:
        issue("FAT_SHORT", "error", "La FAT queda fuera del volumen")
        return rep
    if fat0[0] != bpb.media:
        issue(
            "MEDIA_MISMATCH",
            "warning",
            f"Descriptor de medio de la FAT {fat0[0]:#x} y del BPB {bpb.media:#x} difieren",
            bpb.first_fat_sector,
        )
    for i in range(1, bpb.num_fats):
        other = vol.fat_copy(i)
        if other != fat0:
            diffs = sum(a != b for a, b in zip(fat0, other))
            issue(
                "FAT_MISMATCH",
                "error",
                f"La FAT {i + 1} difiere de la FAT 1 en {diffs} bytes",
                bpb.first_fat_sector + i * bpb.sectors_per_fat,
            )

    # Recorrido de directorios y reconstrucción de la ocupación
    try:
        entries = vol.walk()
    except (struct.error, IndexError) as exc:
        issue("DIR_UNREADABLE", "error", f"Directorio ilegible: {exc}")
        return rep
    rep.entries = entries
    owner: dict[int, str] = {}
    bps_cluster = bpb.sectors_per_cluster * bpb.bytes_per_sector
    for e in entries:
        if e.deleted:
            rep.deleted_entries += 1
            continue
        if e.is_volume:
            rep.label = _decode(e.raw_name).rstrip()
            continue
        if e.name in (".", ".."):
            continue
        if not _name_ok(e.raw_name):
            issue("BAD_NAME", "warning", f"Nombre con caracteres no válidos: {e.raw_name!r}")
        if e.first_cluster == 0:
            if e.size:
                issue("ZERO_START", "error", f"{e.path}: {e.size} B y sin clúster inicial")
            continue
        chain, why = vol.chain(e.first_cluster, fat0)
        if why:
            issue("BAD_CHAIN", "error", f"{e.path}: {why}")
        for c in chain:
            if c in owner:
                issue("CROSSLINK", "error", f"Clúster {c} compartido: {e.path} y {owner[c]}")
            owner[c] = e.path
        if not e.is_dir:
            needed = (e.size + bps_cluster - 1) // bps_cluster
            if not why and needed != len(chain):
                issue(
                    "SIZE_MISMATCH",
                    "error",
                    f"{e.path}: tamaño {e.size} B exige {needed} clústeres y la cadena tiene "
                    f"{len(chain)}",
                )

    # Clústeres no referenciados
    for c in range(2, vol.max_cluster + 1):
        v = vol.fat_entry(c, fat0)
        if v == 0:
            rep.free_clusters += 1
        elif v == vol._bad:
            rep.bad_clusters += 1
        else:
            rep.used_clusters += 1
            if c not in owner:
                rep.lost_clusters += 1
    if rep.lost_clusters:
        issue(
            "LOST_CLUSTERS",
            "warning",
            f"{rep.lost_clusters} clústeres marcados como usados sin ningún fichero que los use",
        )
    return rep


def _name_ok(raw: bytes) -> bool:
    forbidden = set(b'"*+,./:;<=>?[\\]|')
    return all(c >= 0x20 and c not in forbidden for c in raw[:11] if c != 0x05)
