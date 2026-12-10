"""Sistema de ficheros FAT12 de un disquete: lectura, escritura y comprobación.

Trabaja sobre la imagen en memoria; quien lo usa decide cuándo guardar. Este paquete
debe funcionar con Python 3.4, el último que admite Windows XP: sin f-strings, sin
dataclasses y sin anotaciones de variables.
"""
import struct
import time

SECTOR = 512
ATTR_RO, ATTR_HIDDEN, ATTR_SYSTEM, ATTR_LABEL, ATTR_DIR, ATTR_ARCHIVE = 1, 2, 4, 8, 16, 32
ATTR_LFN = 0x0F
END = 0xFFF
_FORBIDDEN = set(b'"*+,./:;<=>?[\\]|')


class FatError(Exception):
    """Error comprensible para el usuario."""


def dos_time(epoch=None):
    t = time.localtime(time.time() if epoch is None else epoch)
    year = max(t.tm_year, 1980)
    return (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2), ((year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday


def format_stamp(wdate, wtime):
    if not wdate:
        return ""
    return "%04d-%02d-%02d %02d:%02d" % (
        1980 + (wdate >> 9), (wdate >> 5) & 15, wdate & 31, wtime >> 11, (wtime >> 5) & 63,
    )


def valid_83(name):
    base, dot, ext = name.partition(".")
    if not base or len(base) > 8 or len(ext) > 3 or "." in ext or (dot and not ext):
        return False
    raw = name.upper().encode("cp850", "replace").replace(b".", b"")
    return all(c >= 0x20 and c != 0x20 and c not in _FORBIDDEN for c in raw) and b"?" not in raw


def to_83(name):
    """Nombre de 11 bytes con relleno de espacios."""
    upper = name.upper()
    base, _, ext = upper.partition(".")
    return base.encode("cp850", "replace").ljust(8, b" ") + ext.encode("cp850", "replace").ljust(3, b" ")


def from_83(raw):
    if raw[0] == 0x05:
        raw = b"\xe5" + raw[1:]
    base = raw[:8].decode("cp850", "replace").rstrip(" ")
    ext = raw[8:11].decode("cp850", "replace").rstrip(" ")
    return base + "." + ext if ext else base


def shorten(name, taken):
    """Convierte un nombre largo a 8.3 sin chocar con los existentes (``taken`` en mayúsculas)."""
    if valid_83(name) and name.upper() not in taken:
        return name.upper()
    base, dot, ext = name.upper().rpartition(".")
    if not dot:
        base, ext = name.upper(), ""
    clean = lambda s: "".join(c for c in s if c.isalnum() or c in "_-$~!#%&'()@^{}`")
    base, ext = clean(base) or "FICHERO", clean(ext)[:3]
    for n in range(1, 100000):
        tail = "~%d" % n
        candidate = base[: 8 - len(tail)] + tail + ("." + ext if ext else "")
        if candidate not in taken:
            return candidate
    raise FatError("No se ha podido crear un nombre corto para %s" % name)


class Entry(object):
    """Una entrada de directorio ya interpretada."""

    def __init__(self, parent, name, raw_name, attr, cluster, size, wtime, wdate, offset, lfn_offsets):
        self.parent = parent  # Ruta del directorio padre, "" en la raíz.
        self.name = name
        self.raw_name = raw_name
        self.attr = attr
        self.cluster = cluster
        self.size = size
        self.wtime = wtime
        self.wdate = wdate
        self.offset = offset
        self.lfn_offsets = lfn_offsets

    @property
    def path(self):
        return self.parent + "/" + self.name if self.parent else self.name

    @property
    def is_dir(self):
        return bool(self.attr & ATTR_DIR)

    @property
    def is_label(self):
        return bool(self.attr & ATTR_LABEL) and not self.attr & ATTR_DIR

    @property
    def stamp(self):
        return format_stamp(self.wdate, self.wtime)


class Node(object):
    """Fichero o carpeta desligado de un disco, para copiar entre posiciones."""

    def __init__(self, name, data=b"", attr=ATTR_ARCHIVE, stamp=None, children=None):
        self.name = name
        self.data = data
        self.attr = attr
        self.stamp = stamp
        self.children = children
        self.is_dir = children is not None

    def total_size(self):
        if self.is_dir:
            return sum(c.total_size() for c in self.children)
        return len(self.data)


class Geometry(object):
    def __init__(self, key, name, sectors, spt, media, spc, root, spf, heads=2):
        self.key, self.name, self.sectors, self.spt, self.media = key, name, sectors, spt, media
        self.spc, self.root, self.spf, self.heads = spc, root, spf, heads

    @property
    def size(self):
        return self.sectors * SECTOR

    @property
    def data_start(self):
        return 1 + 2 * self.spf + (self.root * 32 + SECTOR - 1) // SECTOR


#: Únicos formatos del gestor original (leído en su código).
GEOMETRIES = [
    Geometry("1440", "1,44 MB", 2880, 18, 0xF0, 1, 224, 9),
    Geometry("1200", "1,2 MB", 2400, 15, 0xF9, 1, 224, 7),
    Geometry("720", "720 KB", 1440, 9, 0xF9, 2, 112, 3),
]
GEOMETRY = dict((g.key, g) for g in GEOMETRIES)
BY_SIZE = dict((g.size, g) for g in GEOMETRIES)

_MESSAGE = b"Disco no arrancable. Pulse una tecla para reiniciar.\r\n\0"
_BOOT_CODE = bytes(bytearray.fromhex("33C08ED0BC007C8ED8BE5E7CAC0AC07409B40EBB0700CD10EBF232E4CD16CD19"))


def build_boot(geo, label):
    tm, date = dos_time()
    s = bytearray(SECTOR)
    s[0:3] = b"\xeb\x3c\x90"
    s[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHH", s, 11, SECTOR, geo.spc, 1, 2, geo.root, geo.sectors, geo.media, geo.spf, geo.spt, geo.heads)
    s[38] = 0x29
    struct.pack_into("<I", s, 39, ((date << 16) | tm) ^ geo.sectors)
    s[43:54] = label.upper().encode("cp850", "replace")[:11].ljust(11, b" ")
    s[54:62] = b"FAT12   "
    s[62:62 + len(_BOOT_CODE)] = _BOOT_CODE
    s[0x5E:0x5E + len(_MESSAGE)] = _MESSAGE
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def format_image(geo, label="", fill=0xF6):
    """Disquete vacío con el mismo resultado que el gestor original."""
    img = bytearray(bytes(bytearray([fill])) * geo.size)
    img[:SECTOR] = build_boot(geo, label or "NO NAME")
    fat = bytearray(geo.spf * SECTOR)
    fat[0:3] = bytes(bytearray([geo.media, 0xFF, 0xFF]))
    for i in range(2):
        start = (1 + i * geo.spf) * SECTOR
        img[start:start + len(fat)] = fat
    root_start = (1 + 2 * geo.spf) * SECTOR
    root_len = (geo.data_start - (1 + 2 * geo.spf)) * SECTOR
    img[root_start:root_start + root_len] = bytes(root_len)
    if label:
        tm, date = dos_time()
        img[root_start:root_start + 32] = make_entry(to_label(label), ATTR_LABEL, 0, 0, tm, date)
    return bytes(img)


def to_label(label):
    return label.upper().encode("cp850", "replace")[:11].ljust(11, b" ")


def make_entry(raw_name, attr, cluster, size, wtime, wdate, ctime=None, cdate=None):
    e = bytearray(32)
    e[0:11] = raw_name
    e[11] = attr
    struct.pack_into("<HH", e, 14, ctime if ctime is not None else wtime, cdate if cdate is not None else wdate)
    struct.pack_into("<H", e, 18, wdate)
    struct.pack_into("<HHHI", e, 22, wtime, wdate, cluster, size)
    return bytes(e)


class Volume(object):
    """Disquete en memoria."""

    def __init__(self, data):
        self.img = bytearray(data)
        if len(self.img) < SECTOR:
            raise FatError("La imagen está vacía")
        fields = struct.unpack_from("<HBHBHHBHHH", self.img, 11)
        self.bps, self.spc, self.reserved, self.nfats, self.root_entries, total, self.media, self.spf, self.spt, self.heads = fields
        if self.bps != SECTOR or self.spc not in (1, 2, 4, 8) or self.reserved < 1 or self.nfats not in (1, 2) or not self.spf or not total:
            raise FatError("No tiene un sector de arranque de disquete válido")
        self.total = total
        self.root_start = self.reserved + self.nfats * self.spf
        self.root_sectors = (self.root_entries * 32 + SECTOR - 1) // SECTOR
        self.data_start = self.root_start + self.root_sectors
        self.clusters = (self.total - self.data_start) // self.spc
        if self.clusters <= 0 or self.clusters >= 4085:
            raise FatError("No es un disquete FAT12")
        if self.total * SECTOR > len(self.img):
            self.img.extend(bytes(self.total * SECTOR - len(self.img)))
            self.truncated = True
        else:
            self.truncated = False
        self.fat = bytearray(self._fat_copy(0))

    # --- FAT ---------------------------------------------------------------

    def _fat_copy(self, i):
        start = (self.reserved + i * self.spf) * SECTOR
        return bytes(self.img[start:start + self.spf * SECTOR])

    @property
    def max_cluster(self):
        return self.clusters + 1

    def get(self, c, fat=None):
        fat = self.fat if fat is None else fat
        off = c + c // 2
        if off + 1 >= len(fat):
            return END
        v = fat[off] | fat[off + 1] << 8
        return v >> 4 if c & 1 else v & 0xFFF

    def set(self, c, value):
        off = c + c // 2
        if c & 1:
            self.fat[off] = (self.fat[off] & 0x0F) | ((value & 0x0F) << 4)
            self.fat[off + 1] = (value >> 4) & 0xFF
        else:
            self.fat[off] = value & 0xFF
            self.fat[off + 1] = (self.fat[off + 1] & 0xF0) | ((value >> 8) & 0x0F)

    def chain(self, start, fat=None):
        """Devuelve ``(clusters, problema)``. No entra en bucles."""
        out, seen, cur = [], set(), start
        while True:
            if cur < 2 or cur > self.max_cluster:
                return out, "fuera de rango"
            if cur in seen:
                return out, "bucle"
            seen.add(cur)
            out.append(cur)
            nxt = self.get(cur, fat)
            if nxt >= 0xFF8:
                return out, ""
            if nxt == 0:
                return out, "interrumpida"
            if nxt == 0xFF7:
                return out, "clúster defectuoso"
            cur = nxt

    def cluster_offset(self, c):
        return (self.data_start + (c - 2) * self.spc) * SECTOR

    @property
    def cluster_bytes(self):
        return self.spc * SECTOR

    def free_clusters(self):
        return [c for c in range(2, self.max_cluster + 1) if self.get(c) == 0]

    @property
    def free_bytes(self):
        return len(self.free_clusters()) * self.cluster_bytes

    def _alloc(self, count, free=None):
        free = self.free_clusters() if free is None else free
        if len(free) < count:
            raise FatError("No cabe: quedan %d KB libres" % (len(free) * self.cluster_bytes // 1024))
        chosen = free[:count]
        for a, b in zip(chosen, chosen[1:]):
            self.set(a, b)
        if chosen:
            self.set(chosen[-1], END)
        return chosen

    def _free_chain(self, start):
        if start < 2:
            return
        for c in self.chain(start)[0]:
            self.set(c, 0)

    def _store(self, clusters, data):
        size = self.cluster_bytes
        for i, c in enumerate(clusters):
            off = self.cluster_offset(c)
            # El resto del último clúster se pone a cero para no arrastrar datos anteriores.
            self.img[off:off + size] = data[i * size:(i + 1) * size].ljust(size, b"\0")

    # --- Directorios -------------------------------------------------------

    def _dir_offsets(self, cluster):
        """Offsets de cada entrada de un directorio (``cluster`` 0 es la raíz)."""
        if not cluster:
            base = self.root_start * SECTOR
            return list(range(base, base + self.root_entries * 32, 32))
        out = []
        for c in self.chain(cluster)[0]:
            base = self.cluster_offset(c)
            out.extend(range(base, base + self.cluster_bytes, 32))
        return out

    def _scan(self, cluster, parent):
        out, lfn, lfn_offsets = [], {}, []
        for off in self._dir_offsets(cluster):
            e = bytes(self.img[off:off + 32])
            first = bytearray(e)[0]
            if first == 0:
                break
            attr = bytearray(e)[11]
            if first == 0xE5:
                lfn, lfn_offsets = {}, []
                continue
            if attr & 0x3F == ATTR_LFN:
                chunk = e[1:11] + e[14:26] + e[28:32]
                lfn[first & 0x1F] = chunk.decode("utf-16-le", "replace").split("\0")[0].replace("￿", "")
                lfn_offsets.append(off)
                continue
            name = "".join(lfn[k] for k in sorted(lfn)) if lfn else from_83(e[:11])
            size = struct.unpack_from("<I", e, 28)[0]
            wtime, wdate, start = struct.unpack_from("<HHH", e, 22)
            out.append(Entry(parent, name, e[:11], attr, start, size, wtime, wdate, off, lfn_offsets))
            lfn, lfn_offsets = {}, []
        return out

    def entries(self, path=""):
        """Contenido de una carpeta, sin «.», «..» ni la etiqueta de volumen."""
        return [
            e for e in self._scan(self._dir_cluster(path), path)
            if not e.is_label and e.name not in (".", "..")
        ]

    def walk(self, path=""):
        """Todas las entradas por debajo de una carpeta. No sigue ciclos."""
        out, seen = [], set()

        def rec(cluster, parent):
            for e in self._scan(cluster, parent):
                if e.is_label or e.name in (".", ".."):
                    continue
                out.append(e)
                if e.is_dir and e.cluster >= 2 and e.cluster not in seen:
                    seen.add(e.cluster)
                    rec(e.cluster, e.path)

        rec(self._dir_cluster(path), path)
        return out

    def _dir_cluster(self, path):
        cluster = 0
        for part in [p for p in path.split("/") if p]:
            found = None
            for e in self._scan(cluster, ""):
                if e.is_dir and not e.is_label and e.name.upper() == part.upper():
                    found = e
                    break
            if found is None:
                raise FatError("No existe la carpeta %s" % path)
            cluster = found.cluster
        return cluster

    def find(self, path):
        parent, _, name = path.rpartition("/")
        for e in self.entries(parent):
            if e.name.upper() == name.upper():
                return e
        raise FatError("No existe %s" % path)

    def exists(self, path):
        try:
            self.find(path)
            return True
        except FatError:
            return False

    def _taken(self, path):
        out = set()
        for e in self.entries(path):
            out.add(e.name.upper())
            out.add(from_83(e.raw_name).upper())
        return out

    def _free_slot(self, cluster, free=None):
        """Offset de una entrada libre; amplía la carpeta si hace falta."""
        offsets = self._dir_offsets(cluster)
        for i, off in enumerate(offsets):
            first = self.img[off]
            if first == 0xE5:
                return off
            if first == 0:
                # Lo que sigue a la marca de fin debe seguir señalando el final.
                if i + 1 < len(offsets) and self.img[offsets[i + 1]] != 0:
                    self.img[offsets[i + 1]] = 0
                return off
        if not cluster:
            raise FatError("La carpeta raíz está llena (%d entradas)" % self.root_entries)
        new = self._alloc(1)
        last = self.chain(cluster)[0][-1]
        self.set(last, new[0])
        self._store(new, b"")
        return self.cluster_offset(new[0])

    def _read_chain(self, start, size):
        if size == 0 or start < 2:
            return b""
        clusters, _ = self.chain(start)
        step = self.cluster_bytes
        return b"".join(bytes(self.img[self.cluster_offset(c):self.cluster_offset(c) + step]) for c in clusters)[:size]

    def read_file(self, entry):
        if entry.is_dir:
            raise FatError("%s es una carpeta" % entry.name)
        return self._read_chain(entry.cluster, entry.size)

    # --- Modificación ------------------------------------------------------

    def add_file(self, folder, name, data, attr=ATTR_ARCHIVE, stamp=None, overwrite=False):
        """Añade un fichero. Devuelve el nombre con el que queda guardado."""
        cluster = self._dir_cluster(folder)
        target = (folder + "/" + name) if folder else name
        if self.exists(target):
            if not overwrite:
                raise FatError("Ya existe %s" % name)
            old = self.find(target)
            if old.is_dir:
                raise FatError("Ya existe una carpeta llamada %s" % name)
            # Comprueba que cabe antes de borrar nada.
            have = len(self.free_clusters()) + len(self.chain(old.cluster)[0] if old.cluster >= 2 else [])
            if self._clusters_for(len(data)) > have:
                raise FatError("No cabe: %s necesita %d KB" % (name, len(data) // 1024))
            self.delete(target)
        short = shorten(name, self._taken(folder))
        needed = self._clusters_for(len(data))
        offset = self._free_slot(cluster)
        clusters = self._alloc(needed)
        self._store(clusters, data)
        tm, date = stamp if stamp else dos_time()
        self.img[offset:offset + 32] = make_entry(
            to_83(short), attr, clusters[0] if clusters else 0, len(data), tm, date
        )
        return short

    def _clusters_for(self, size):
        return (size + self.cluster_bytes - 1) // self.cluster_bytes

    def mkdir(self, folder, name, stamp=None):
        parent = self._dir_cluster(folder)
        short = shorten(name, self._taken(folder))
        offset = self._free_slot(parent)
        clusters = self._alloc(1)
        self._store(clusters, b"")
        tm, date = stamp if stamp else dos_time()
        base = self.cluster_offset(clusters[0])
        self.img[base:base + 32] = make_entry(b".          ", ATTR_DIR, clusters[0], 0, tm, date)
        self.img[base + 32:base + 64] = make_entry(b"..         ", ATTR_DIR, parent, 0, tm, date)
        self.img[offset:offset + 32] = make_entry(to_83(short), ATTR_DIR, clusters[0], 0, tm, date)
        return short

    def delete(self, path):
        entry = self.find(path)
        self._delete_entry(entry)

    def _delete_entry(self, entry):
        if entry.is_dir and entry.cluster >= 2:
            for child in self.entries(entry.path):
                self._delete_entry(child)
        self._free_chain(entry.cluster)
        for off in list(entry.lfn_offsets) + [entry.offset]:
            self.img[off] = 0xE5

    def rename(self, path, new_name):
        entry = self.find(path)
        if new_name.upper() == entry.name.upper():
            return entry.name
        if not valid_83(new_name):
            raise FatError("El nombre debe tener hasta 8 letras y 3 de extensión, como %s" % "PARAM.BIN")
        if new_name.upper() in self._taken(entry.parent):
            raise FatError("Ya existe %s" % new_name)
        self.img[entry.offset:entry.offset + 11] = to_83(new_name)
        for off in entry.lfn_offsets:
            self.img[off] = 0xE5
        return new_name.upper()

    def set_attr(self, path, attr):
        entry = self.find(path)
        keep = entry.attr & (ATTR_DIR | ATTR_LABEL)
        self.img[entry.offset + 11] = keep | (attr & (ATTR_RO | ATTR_HIDDEN | ATTR_SYSTEM | ATTR_ARCHIVE))

    def move(self, path, folder):
        """Mueve dentro del mismo disquete, sin tocar los datos."""
        entry = self.find(path)
        target = self._dir_cluster(folder)
        if entry.is_dir and (folder.upper() + "/").startswith(entry.path.upper() + "/"):
            raise FatError("No se puede mover una carpeta dentro de sí misma")
        if entry.parent.upper() == folder.upper():
            return entry.name
        if entry.name.upper() in self._taken(folder):
            raise FatError("Ya existe %s en el destino" % entry.name)
        offset = self._free_slot(target)
        # _free_slot puede haber ampliado la carpeta, pero la entrada original sigue en su sitio.
        self.img[offset:offset + 32] = self.img[entry.offset:entry.offset + 32]
        for off in list(entry.lfn_offsets) + [entry.offset]:
            self.img[off] = 0xE5
        if entry.is_dir and entry.cluster >= 2:
            base = self.cluster_offset(entry.cluster)
            struct.pack_into("<H", self.img, base + 32 + 26, target)
        return entry.name

    def get_node(self, path):
        """Copia desligada de un fichero o carpeta, con atributos y fecha."""
        e = self.find(path)
        if e.is_dir:
            return Node(e.name, attr=e.attr, stamp=(e.wtime, e.wdate), children=[self.get_node(c.path) for c in self.entries(e.path)])
        return Node(e.name, self.read_file(e), e.attr, (e.wtime, e.wdate))

    def put_node(self, folder, node, overwrite=False):
        if node.is_dir:
            target = (folder + "/" + node.name) if folder else node.name
            if self.exists(target):
                if not self.find(target).is_dir:
                    raise FatError("Ya existe un fichero llamado %s" % node.name)
                short = self.find(target).name
            else:
                short = self.mkdir(folder, node.name, node.stamp)
            path = (folder + "/" + short) if folder else short
            for child in node.children:
                self.put_node(path, child, overwrite)
            return short
        return self.add_file(folder, node.name, node.data, node.attr, node.stamp, overwrite)

    # --- Etiqueta ----------------------------------------------------------

    def label_entry(self):
        for e in self._scan(0, ""):
            if e.is_label:
                return e
        return None

    @property
    def label(self):
        e = self.label_entry()
        raw = e.raw_name if e else (bytes(self.img[43:54]) if self.img[38] in (0x28, 0x29) else b"")
        text = raw.split(b"\0")[0].decode("cp850", "replace")
        return "".join(c for c in text if c.isprintable()).strip()

    def set_label(self, label, raw=None):
        value = raw if raw is not None else to_label(label)
        if self.img[38] == 0x29:
            self.img[43:54] = value
        e = self.label_entry()
        if e:
            self.img[e.offset:e.offset + 11] = value
            return
        offset = self._free_slot(0)
        tm, date = dos_time()
        self.img[offset:offset + 32] = make_entry(value, ATTR_LABEL, 0, 0, tm, date)

    # --- Guardar -----------------------------------------------------------

    def to_bytes(self):
        """Imagen final con todas las copias de la FAT iguales."""
        out = bytearray(self.img)
        for i in range(self.nfats):
            start = (self.reserved + i * self.spf) * SECTOR
            out[start:start + len(self.fat)] = self.fat
        return bytes(out[:self.total * SECTOR])

    def tree_text(self):
        return "\n".join(e.path for e in self.walk())
