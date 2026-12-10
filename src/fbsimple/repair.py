"""Comprobación y reparación de un disquete, sobre todo tras pasar por Windows.

``repair_image`` nunca modifica el original: devuelve una imagen nueva y la lista de lo
que ha hecho. Qué ocurre al conectar un USB a Windows (verificado en la muestra real):
crea System Volume Information en el primer disquete. Linux marca el volumen como sucio.
Copiar con el gestor convierte la etiqueta KEBA en un fichero vacío.
"""
import struct

from .fat12 import (
    ATTR_LABEL,
    BY_SIZE,
    SECTOR,
    FatError,
    Volume,
    dos_time,
    make_entry,
)

#: Carpetas que crea Windows y que no pertenecen a la máquina (en mayúsculas).
JUNK_DIRS = ("SYSTEM VOLUME INFORMATION", "SYSTEM~1", "$RECYCLE.BIN", "RECYCLER", "RECYCLED")
JUNK_FILES = ("THUMBS.DB", "DESKTOP.INI")
#: Etiqueta original de los discos KEBA, tal como la guarda la máquina.
KEBA_LABEL = b"KEBA\x00.BIN\x00\x00"


class Report(object):
    """Resultado de comprobar o reparar."""

    def __init__(self):
        self.fixed = []
        self.problems = []  # No resueltos: requieren un respaldo.
        self.lost_data = []  # Ficheros que quedan incompletos.

    @property
    def clean(self):
        return not self.fixed and not self.problems


def infer_geometry(img):
    """Deduce el formato sin BPB: el descriptor de la FAT y dónde empieza la segunda."""
    head = bytes(img[SECTOR:SECTOR + 3])
    found = []
    for g in BY_SIZE.values():
        if bytearray(head)[0] != g.media or head[1:3] != b"\xff\xff":
            continue
        if bytes(img[(1 + g.spf) * SECTOR:(1 + g.spf) * SECTOR + 3]) == head and len(img) >= g.data_start * SECTOR:
            found.append(g)
    return found[0] if len(found) == 1 else None


def _repair_boot(img, rep):
    try:
        vol = Volume(bytes(img))
    except FatError:
        geo = infer_geometry(img)
        if geo is None:
            rep.problems.append("Sector de arranque destruido y no se puede deducir el formato")
            return None
        struct.pack_into(
            "<HBHBHHBHHH", img, 11, SECTOR, geo.spc, 1, 2, geo.root, geo.sectors, geo.media, geo.spf, geo.spt, geo.heads
        )
        img[0:3] = b"\xeb\x3c\x90"
        img[510:512] = b"\x55\xaa"
        rep.fixed.append("Sector de arranque reconstruido (%s)" % geo.name)
        try:
            vol = Volume(bytes(img))
        except FatError as exc:
            rep.problems.append(str(exc))
            return None
    if vol.total * SECTOR > SECTOR * 0xBFF:
        rep.problems.append("El formato declarado no cabe en una posición")
        return None
    if img[510:512] != b"\x55\xaa":
        img[510:512] = b"\x55\xaa"
        rep.fixed.append("Firma del sector de arranque restaurada")
    if img[0] not in (0xEB, 0xE9):
        img[0:3] = b"\xeb\x3c\x90"
        rep.fixed.append("Instrucción de salto restaurada")
    if img[38] in (0x28, 0x29) and img[37] & 1:
        img[37] &= 0xFE
        rep.fixed.append("Quitada la marca de volumen en uso")
    if vol.truncated:
        rep.problems.append("Imagen incompleta: faltan datos al final")
    return vol


def _score(vol, fat):
    """Cuántos ficheros quedan incoherentes con esta FAT. Menos es mejor."""
    bad = 0
    per = vol.cluster_bytes
    for e in vol.walk():
        if e.cluster < 2:
            continue
        chain, why = vol.chain(e.cluster, fat)
        if why or (not e.is_dir and (e.size + per - 1) // per != len(chain)):
            bad += 1
    return bad


def _repair_fats(vol, rep):
    copies = [vol._fat_copy(i) for i in range(vol.nfats)]
    if len(set(copies)) == 1:
        return
    scores = [_score(vol, c) for c in copies]
    best = scores.index(min(scores))
    vol.fat = bytearray(copies[best])
    rep.fixed.append("Las copias de la tabla de ficheros no coincidían: se ha usado la %d (la más coherente)" % (best + 1))


def _is_junk(e):
    upper = e.name.upper()
    if e.is_dir:
        return upper in JUNK_DIRS or bytes(e.raw_name).startswith(b"SYSTEM~1")
    return upper in JUNK_FILES and e.attr & 0x02


def _remove_junk(vol, rep):
    for e in vol.entries(""):
        if _is_junk(e):
            try:
                vol._delete_entry(e)
            except FatError:
                vol.img[e.offset] = 0xE5
            rep.fixed.append("Eliminado %s, creado por Windows" % e.name)


def _repair_chains(vol, rep):
    """Recorta cadenas rotas y soluciona clústeres compartidos. Nunca inventa contenido."""
    per = vol.cluster_bytes
    owner = {}
    for e in vol.walk():
        if e.cluster == 0:
            if e.size and not e.is_dir:
                vol.img[e.offset + 28:e.offset + 32] = b"\0\0\0\0"
                rep.fixed.append("%s: declaraba %d B sin datos; queda vacío" % (e.path, e.size))
                rep.lost_data.append(e.path)
            continue
        chain, why = vol.chain(e.cluster)
        keep = []
        for c in chain:
            if c in owner:
                rep.fixed.append("%s comparte datos con %s: recortado" % (e.path, owner[c]))
                rep.lost_data.append(e.path)
                break
            keep.append(c)
        else:
            if why:
                rep.fixed.append("%s: cadena de datos rota (%s); recortado" % (e.path, why))
                rep.lost_data.append(e.path)
        for c in keep:
            owner[c] = e.path
        if not keep:
            # Sin ningún clúster propio: la entrada no conserva datos.
            struct.pack_into("<H", vol.img, e.offset + 26, 0)
            if not e.is_dir:
                struct.pack_into("<I", vol.img, e.offset + 28, 0)
            continue
        if len(keep) != len(chain) or why:
            vol.set(keep[-1], 0xFFF)
        if e.is_dir:
            continue
        needed = (e.size + per - 1) // per
        if needed > len(keep):
            new_size = len(keep) * per
            struct.pack_into("<I", vol.img, e.offset + 28, new_size)
            if not why and len(keep) == len(chain):
                rep.fixed.append("%s: tamaño incoherente, corregido a %d B" % (e.path, new_size))
                rep.lost_data.append(e.path)
        elif needed < len(keep):
            # Cadena más larga que el fichero: lo sobrante queda libre.
            for c in keep[needed:] if needed else keep:
                owner.pop(c, None)
            if needed:
                vol.set(keep[needed - 1], 0xFFF)
                for c in keep[needed:]:
                    vol.set(c, 0)
            else:
                for c in keep:
                    vol.set(c, 0)
                struct.pack_into("<H", vol.img, e.offset + 26, 0)
            rep.fixed.append("%s: liberados clústeres sobrantes" % e.path)
    return owner


def _free_lost(vol, owner, rep):
    lost = 0
    for c in range(2, vol.max_cluster + 1):
        v = vol.get(c)
        if v not in (0, 0xFF7) and c not in owner:
            vol.set(c, 0)
            lost += 1
    if lost:
        rep.fixed.append("Liberados %d clústeres sin fichero (%d KB)" % (lost, lost * vol.cluster_bytes // 1024))


def _repair_fat_head(vol, rep):
    fat = vol.fat
    want = bytes(bytearray([vol.media, 0xFF, 0xFF]))
    if bytes(fat[:3]) != want:
        fat[:3] = want
        rep.fixed.append("Cabecera de la tabla de ficheros restaurada")


def _repair_keba(vol, rep):
    """Rasgos propios de los discos de la máquina que se pierden al pasar por el PC."""
    root = vol.entries("")
    names = dict((e.name.upper(), e) for e in root)
    keba = names.get("KEBA")
    if keba is not None and not keba.is_dir and keba.size == 0:
        vol.img[keba.offset] = 0xE5
        current = vol.label_entry()
        if current is not None:
            vol.img[current.offset:current.offset + 11] = KEBA_LABEL
            vol.img[current.offset + 11] = ATTR_LABEL | 0x20
        else:
            tm, date = dos_time()
            offset = vol._free_slot(0)
            vol.img[offset:offset + 32] = make_entry(KEBA_LABEL, ATTR_LABEL | 0x20, 0, 0, tm, date)
        rep.fixed.append("Recuperada la etiqueta KEBA, que estaba convertida en un fichero vacío")
    info = names.get("INFO")
    label = vol.label_entry()
    is_keba = "EBIAS.BIN" in names or (label is not None and label.raw_name.startswith(b"KEBA\0"))
    if is_keba and info is None:
        rep.problems.append("Falta el fichero INFO de la máquina: solo se puede recuperar de una copia")
    if info is not None and not info.is_dir and info.size == 82 and info.attr & 0x03 != 0x03:
        vol.img[info.offset + 11] = 0x03
        rep.fixed.append("INFO vuelve a ser oculto y de solo lectura")


def repair_image(data):
    """Devuelve ``(imagen nueva o None, Report)``. Una copia corregida, nunca el original."""
    rep = Report()
    img = bytearray(data)
    vol = _repair_boot(img, rep)
    if vol is None:
        return None, rep
    if vol.truncated:
        img.extend(bytes(vol.total * SECTOR - len(img)))
    vol.img = img
    _repair_fats(vol, rep)
    _repair_fat_head(vol, rep)
    try:
        _remove_junk(vol, rep)
        owner = _repair_chains(vol, rep)
        _free_lost(vol, owner, rep)
        _repair_keba(vol, rep)
    except (FatError, IndexError, struct.error) as exc:
        rep.problems.append("Directorio demasiado dañado: %s" % exc)
        return None, rep
    return vol.to_bytes(), rep


def check_image(data):
    """Solo comprueba: lista lo que ``repair_image`` haría, sin devolver nada que escribir."""
    fixed, rep = repair_image(data)
    if fixed is not None and fixed == bytes(data)[:len(fixed)]:
        rep.fixed = []
    return rep
