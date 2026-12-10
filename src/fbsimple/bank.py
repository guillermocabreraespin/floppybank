"""USB formateado para el emulador: rejilla de 100 disquetes compatible con Gotek.

Cada disquete ocupa una posición fija de 1,5 MiB; no hay tabla ni índice. El último
sector de cada posición lleva la fecha de actualización, y el de la posición 0 además
el número de posiciones.
"""
import os
import re
import time

from .fat12 import BY_SIZE, GEOMETRY, SECTOR, FatError, Volume, format_image
from .repair import check_image, repair_image

SLOT_BYTES = 0xC00 * SECTOR
META_SECTOR = 0xBFF
META_OFFSET = META_SECTOR * SECTOR
MAX_SLOTS = 100
UPDATE_TAG = b"UPDATE TIME:"
MAX_TAG = b"MAX BLOCK:"
MAX_OFFSET = 0x50

USED, EMPTY, DAMAGED, BLANK = "con datos", "vacío", "dañado", "sin formato"


class ImageDisk(object):
    """Fichero normal: copia de un USB o imagen para ensayar."""

    is_physical = False

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.serial = ""
        self._f = open(path, "r+b" if os.access(path, os.W_OK) else "rb")
        self._f.seek(0, 2)
        self.size = self._f.tell()
        self.writable = os.access(path, os.W_OK)

    def read(self, offset, length):
        self._f.seek(offset)
        return self._f.read(length)

    def write(self, offset, data):
        if not self.writable:
            raise FatError("Este fichero está protegido contra escritura")
        self._f.seek(offset)
        self._f.write(data)

    def flush(self):
        if self.writable:
            self._f.flush()
            os.fsync(self._f.fileno())

    def close(self):
        self._f.close()


class SlotInfo(object):
    def __init__(self, index):
        self.index = index
        self.state = BLANK
        self.label = ""
        self.files = 0
        self.used = 0
        self.updated = ""
        self.geometry = ""
        self.issues = []


def parse_meta(sector):
    updated = ""
    if sector.startswith(UPDATE_TAG):
        updated = sector[len(UPDATE_TAG):48].split(b"\0")[0].decode("ascii", "replace")
    tail = sector[MAX_OFFSET:]
    count = None
    if tail.startswith(MAX_TAG):
        m = re.match(br"\s*(\d+)", tail[len(MAX_TAG):])
        if m:
            count = int(m.group(1))
    return updated, count


def build_update_time(previous=None, when=None):
    """Sector de fecha. En la posición 0 conserva el número de posiciones."""
    sec = bytearray(previous if previous else bytes(SECTOR))
    t = time.localtime(time.time() if when is None else when)
    text = UPDATE_TAG + ("%4d-%02d-%02d %02d-%02d-%02d" % t[:6]).encode("ascii")
    sec[0:MAX_OFFSET] = text.ljust(MAX_OFFSET, b"\0")
    return bytes(sec)


def build_max_block(previous, count):
    sec = bytearray(previous)
    sec[MAX_OFFSET:] = (MAX_TAG + ("%03d" % count).encode("ascii")).ljust(SECTOR - MAX_OFFSET, b"\0")
    return bytes(sec)


class Bank(object):
    """Operaciones sobre las posiciones de un disco."""

    def __init__(self, disk, backup_dir=None):
        self.disk = disk
        self.backup_dir = backup_dir
        self._saved = set()

    @property
    def capacity(self):
        return self.disk.size // SLOT_BYTES

    @property
    def count(self):
        """Posiciones del banco, con la misma regla que el gestor original."""
        if self.capacity == 0:
            return 0
        updated, declared = parse_meta(self.disk.read(META_OFFSET, SECTOR))
        if declared is not None:
            return min(declared, self.capacity, MAX_SLOTS)
        return min(MAX_SLOTS, self.capacity) if updated else 0

    def is_bank(self):
        if self.count:
            return True
        return self.capacity > 1 and self._fat_at(0) and self._fat_at(1)

    def _fat_at(self, slot):
        try:
            Volume(self.disk.read(slot * SLOT_BYTES, SECTOR))
            return True
        except FatError:
            return False

    def visible_count(self):
        """Posiciones que mostrar. Si se ha perdido el contador, se deduce de lo que hay."""
        updated, declared = parse_meta(self.disk.read(META_OFFSET, SECTOR)) if self.capacity else ("", None)
        if declared is not None:
            return self.count
        limit = min(MAX_SLOTS + 1, self.capacity)
        last = 0
        for slot in range(limit):
            head = self.disk.read(slot * SLOT_BYTES, SECTOR)
            if head[:3] == b"\0\0\0" and head[510:512] == b"\x55\xaa" and self._fat_at(slot):
                return slot
            if self._fat_at(slot):
                last = slot + 1
        if last:
            return min(last, MAX_SLOTS)
        # Sin contador ni disquetes: es un USB normal, no un banco. No se muestran posiciones.
        return min(MAX_SLOTS, self.capacity) if updated else 0

    # --- Lectura -----------------------------------------------------------

    def read_slot(self, slot):
        """Imagen del disquete de una posición."""
        self._check_slot(slot)
        head = self.disk.read(slot * SLOT_BYTES, SECTOR)
        try:
            size = Volume(head).total * SECTOR
        except FatError:
            size = GEOMETRY["1440"].size
        if size > META_OFFSET:
            size = GEOMETRY["1440"].size
        return self.disk.read(slot * SLOT_BYTES, size)

    def volume(self, slot):
        return Volume(self.read_slot(slot))

    def _check_slot(self, slot):
        if slot < 0 or slot >= self.capacity:
            raise FatError("La posición %d no existe en este USB" % slot)

    def info(self, slot):
        out = SlotInfo(slot)
        data = self.read_slot(slot)
        out.updated = parse_meta(self.disk.read(slot * SLOT_BYTES + META_OFFSET, SECTOR))[0]
        boot = data[:SECTOR]
        if not boot.strip(b"\0") or not boot.strip(b"\xf6") or not boot.strip(b"\xff"):
            return out
        try:
            vol = Volume(data)
        except FatError:
            out.state = DAMAGED
            out.issues = ["Sin sector de arranque válido"]
            return out
        out.label = vol.label
        geo = BY_SIZE.get(vol.total * SECTOR)
        out.geometry = geo.name if geo else "%d sectores" % vol.total
        report = check_image(data)
        out.issues = list(report.fixed) + list(report.problems)
        serious = [t for t in out.issues if "marca de volumen" not in t]
        try:
            files = [e for e in vol.walk() if not e.is_dir]
        except (FatError, IndexError):
            files = []
            out.state = DAMAGED
        out.files = len(files)
        out.used = sum(e.size for e in files)
        if out.state == DAMAGED:
            return out
        if serious:
            out.state = DAMAGED
        else:
            out.state = USED if files else EMPTY
        return out

    def list_slots(self, progress=None, cancelled=None):
        out = []
        total = self.visible_count()
        for i in range(total):
            if cancelled and cancelled():
                break
            out.append(self.info(i))
            if progress:
                progress(i + 1, total)
        return out

    # --- Escritura ---------------------------------------------------------

    def _write_changed(self, offset, old, new):
        """Escribe solo los sectores que cambian: menos desgaste y menos riesgo."""
        pos = 0
        run_start = None
        length = max(len(old), len(new))
        old = old.ljust(length, b"\0")
        new = new.ljust(length, b"\0")
        while pos <= length:
            same = pos == length or old[pos:pos + SECTOR] == new[pos:pos + SECTOR]
            if same and run_start is not None:
                self.disk.write(offset + run_start, new[run_start:pos])
                run_start = None
            elif not same and run_start is None:
                run_start = pos
            pos += SECTOR

    def _save_before(self, slot):
        """Antes de la primera modificación de una posición, guarda cómo estaba."""
        if self.backup_dir is None or slot in self._saved:
            return
        if not os.path.isdir(self.backup_dir):
            os.makedirs(self.backup_dir)
        data = self.disk.read(slot * SLOT_BYTES, META_OFFSET + SECTOR)
        name = "posicion%03d-%s.img" % (slot, time.strftime("%Y%m%d-%H%M%S"))
        with open(os.path.join(self.backup_dir, name), "wb") as f:
            f.write(data)
        self._saved.add(slot)

    def write_image(self, slot, image, verify=True):
        """Coloca un disquete en una posición y actualiza su fecha."""
        self._check_slot(slot)
        if len(image) % SECTOR:
            raise FatError("El tamaño de la imagen no es múltiplo de 512")
        if len(image) > META_OFFSET:
            raise FatError("La imagen es demasiado grande para una posición")
        Volume(image[:SECTOR])
        self._save_before(slot)
        base = slot * SLOT_BYTES
        old = self.disk.read(base, len(image))
        self._write_changed(base, old, image)
        meta_at = base + META_OFFSET
        previous = self.disk.read(meta_at, SECTOR) if slot == 0 else None
        self.disk.write(meta_at, build_update_time(previous))
        self.disk.flush()
        if verify and self.disk.read(base, len(image)) != image:
            raise FatError("La comprobación tras escribir ha fallado en la posición %d" % slot)

    def save_volume(self, slot, vol):
        self.write_image(slot, vol.to_bytes())

    def format_slot(self, slot, geometry="1440", quick=False):
        geo = GEOMETRY[geometry]
        image = format_image(geo, "FLPPY%d" % slot)
        if quick:
            image = image[:geo.data_start * SECTOR]
        self.write_image(slot, image, verify=False)

    def write_terminator(self, slot):
        """Tras el último disquete: copia del anterior con el salto a cero, como el original."""
        if slot <= 0 or slot >= self.capacity:
            return
        boot = bytearray(self.disk.read((slot - 1) * SLOT_BYTES, SECTOR))
        boot[0:3] = b"\0\0\0"
        self.disk.write(slot * SLOT_BYTES, bytes(boot))

    def write_count(self, count):
        at = META_OFFSET
        self.disk.write(at, build_max_block(self.disk.read(at, SECTOR), count))

    def format_all(self, count=MAX_SLOTS, geometry="1440", quick=False, progress=None, cancelled=None):
        """Prepara el USB para el emulador. Borra lo que haya en esas posiciones."""
        if self.capacity < 1:
            raise FatError("El USB es demasiado pequeño")
        count = min(count, self.capacity, MAX_SLOTS)
        self._saved = set(range(self.capacity))  # La copia de la zona la hace quien llama.
        done = 0
        try:
            for slot in range(count):
                if cancelled and cancelled():
                    raise FatError(
                        "Cancelado tras formatear %d posiciones. Vuelva a formatear para dejar el USB coherente." % done
                    )
                self.format_slot(slot, geometry, quick)
                done += 1
                if progress:
                    progress(done, count)
            if count < self.capacity:
                self.write_terminator(count)
            self.write_count(count)
            self.disk.flush()
        finally:
            self._saved = set()
        return count

    def backup_region(self, path, length=None, progress=None):
        """Copia el principio del USB a un fichero. Por defecto, lo que sobrescribe formatear."""
        if length is None:
            length = min((MAX_SLOTS + 1) * SLOT_BYTES, self.disk.size)
        length -= length % SECTOR
        pos = 0
        with open(path + ".part", "wb") as f:
            while pos < length:
                n = min(1024 * 1024, length - pos)
                f.write(self.disk.read(pos, n))
                pos += n
                if progress:
                    progress(pos, length)
        if os.path.exists(path):
            os.remove(path)
        os.rename(path + ".part", path)
        return path

    # --- Estructura y reparación --------------------------------------------

    def structure_problems(self):
        """Daños del USB en conjunto: lo que un formateo o una inicialización de Windows deja."""
        out = []
        if self.capacity == 0:
            return ["El USB es demasiado pequeño"]
        head = self.disk.read(0, SECTOR)
        try:
            vol = Volume(head)
            if vol.total * SECTOR > SLOT_BYTES:
                out.append("Windows u otro programa ha formateado el USB completo: la primera posición ya no es un disquete")
        except FatError as exc:
            if isinstance(exc, FatError) and head[510:512] == b"\x55\xaa" and head[0x1BE] in (0, 0x80) and head[0x1C2]:
                out.append("El USB tiene una tabla de particiones: Windows lo ha inicializado como un disco normal")
            elif self.capacity > 1 and self._fat_at(1):
                out.append("La primera posición no tiene un disquete válido")
        return out

    def plan_repair(self, progress=None, cancelled=None):
        """Comprueba todas las posiciones. Devuelve ``{posición: Report}``. No escribe."""
        result = {}
        total = self.visible_count()
        for slot in range(total):
            if cancelled and cancelled():
                break
            data = self.read_slot(slot)
            boot = data[:SECTOR]
            if boot.strip(b"\0") and boot.strip(b"\xf6") and boot.strip(b"\xff"):
                _, rep = repair_image(data)
                check = check_image(data)
                if not check.clean:
                    result[slot] = check
            if progress:
                progress(slot + 1, total)
        return result

    def repair_slot(self, slot):
        """Repara una posición. Devuelve el informe; guarda antes cómo estaba."""
        data = self.read_slot(slot)
        fixed, rep = repair_image(data)
        if fixed is None:
            return rep
        if fixed != data[:len(fixed)]:
            self.write_image(slot, fixed)
        return rep

    def repair_structure(self):
        """Restaura el número de posiciones y el terminador, sin tocar los disquetes."""
        done = []
        count = self.visible_count()
        if self._fat_at(0) and parse_meta(self.disk.read(META_OFFSET, SECTOR))[1] is None:
            self.write_count(count)
            done.append("Restaurado el número de posiciones (%d)" % count)
        if count < self.capacity:
            head = self.disk.read(count * SLOT_BYTES, SECTOR)
            present = head[:3] == b"\0\0\0" and head[510:512] == b"\x55\xaa"
            if not present and self._fat_at(count - 1):
                self.write_terminator(count)
                done.append("Restaurada la marca de fin tras la posición %d" % (count - 1))
        self.disk.flush()
        return done
