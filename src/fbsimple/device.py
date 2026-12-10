"""Acceso a las unidades USB en Linux y en Windows XP/7/8/10/11.

Solo se ofrecen discos conectados por USB, y nunca el que aloja el sistema. Compatible
con Python 3.4. La parte de Windows usa la API nativa mediante ctypes.
"""
import os
import sys

from .fat12 import SECTOR, FatError


class Device(object):
    def __init__(self, path, title, size, serial="", volumes=None):
        self.path = path
        self.title = title
        self.size = size
        self.serial = serial
        self.volumes = volumes or []

    @property
    def display(self):
        extra = " (%s)" % ", ".join(self.volumes) if self.volumes else ""
        return "%s — %.1f GB%s" % (self.title, self.size / 1e9, extra)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
    FILE_SHARE_RW = 3
    OPEN_EXISTING = 3
    INVALID = wintypes.HANDLE(-1).value
    IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400
    IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x2D1080
    IOCTL_DISK_GET_LENGTH_INFO = 0x7405C
    FSCTL_LOCK_VOLUME = 0x90018
    FSCTL_DISMOUNT_VOLUME = 0x90020
    BUS_USB = 7

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    _k32.SetFilePointerEx.argtypes = [
        wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD,
    ]
    _k32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    _k32.WriteFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    _k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]

    def _open(path, access):
        handle = _k32.CreateFileW(path, access, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        return None if handle == INVALID or handle is None else handle

    def _ioctl(handle, code, out_size, in_data=None):
        out = ctypes.create_string_buffer(out_size)
        got = wintypes.DWORD(0)
        in_buf = ctypes.create_string_buffer(in_data, len(in_data)) if in_data else None
        ok = _k32.DeviceIoControl(handle, code, in_buf, len(in_data) if in_data else 0, out, out_size, ctypes.byref(got), None)
        return out.raw[:got.value] if ok else None

    def _text_at(raw, offset):
        if not offset or offset >= len(raw):
            return ""
        return raw[offset:].split(b"\0")[0].decode("ascii", "replace").strip()

    def _disk_of_letter(letter):
        handle = _open("\\\\.\\%s:" % letter, 0)
        if handle is None:
            return None
        try:
            raw = _ioctl(handle, IOCTL_STORAGE_GET_DEVICE_NUMBER, 12)
            return int.from_bytes(raw[4:8], "little") if raw and len(raw) >= 8 else None
        finally:
            _k32.CloseHandle(handle)

    def _letters():
        mask = _k32.GetLogicalDrives()
        return [chr(65 + i) for i in range(26) if mask & (1 << i)]

    def _system_disk():
        buf = ctypes.create_unicode_buffer(260)
        _k32.GetSystemDirectoryW(buf, 260)
        return _disk_of_letter(buf.value[0]) if buf.value else None

    def is_admin():
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except OSError:
            return False

    def relaunch_as_admin():
        """Vuelve a abrir el programa con permisos; sin ellos, Windows no deja leer el USB."""
        args = " ".join('"%s"' % a for a in sys.argv)
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, args, None, 1)
        return result > 32

    def list_devices():
        out = []
        by_disk = {}
        for letter in _letters():
            n = _disk_of_letter(letter)
            if n is not None:
                by_disk.setdefault(n, []).append(letter + ":")
        system = _system_disk()
        query = (0).to_bytes(4, "little") + (0).to_bytes(4, "little") + bytes(4)  # Dispositivo, estándar
        for n in range(32):
            if n == system:
                continue
            path = "\\\\.\\PhysicalDrive%d" % n
            handle = _open(path, GENERIC_READ)
            if handle is None:
                continue
            try:
                raw = _ioctl(handle, IOCTL_STORAGE_QUERY_PROPERTY, 1024, query)
                if not raw or len(raw) < 32 or int.from_bytes(raw[28:32], "little") != BUS_USB:
                    continue
                size_raw = _ioctl(handle, IOCTL_DISK_GET_LENGTH_INFO, 8)
                if not size_raw:
                    continue
                offs = [int.from_bytes(raw[i:i + 4], "little") for i in (12, 16, 24)]
                vendor, product, serial = _text_at(raw, offs[0]), _text_at(raw, offs[1]), _text_at(raw, offs[2])
                title = (vendor + " " + product).strip() or "USB %d" % n
                out.append(Device(path, title, int.from_bytes(size_raw, "little"), serial, by_disk.get(n, [])))
            finally:
                _k32.CloseHandle(handle)
        return out

    class PhysicalDisk(object):
        is_physical = True

        def __init__(self, device):
            self.device = device
            self.name = device.title
            self.serial = device.serial
            self.size = device.size
            self.writable = True
            self._handle = _open(device.path, GENERIC_READ)
            self._write = None
            self._locks = []
            if self._handle is None:
                raise FatError("No se puede abrir el USB. Ejecute el programa como administrador.")

        def _seek(self, handle, offset):
            if not _k32.SetFilePointerEx(handle, offset, None, 0):
                raise OSError("No se puede situar en el byte %d" % offset)

        def read(self, offset, length):
            # Windows exige leer sectores completos.
            start = offset - offset % SECTOR
            end = offset + length
            end += (SECTOR - end % SECTOR) % SECTOR
            handle = self._write or self._handle
            self._seek(handle, start)
            buf = ctypes.create_string_buffer(end - start)
            got = wintypes.DWORD(0)
            if not _k32.ReadFile(handle, buf, end - start, ctypes.byref(got), None):
                raise OSError("Error de lectura en el USB (%d)" % ctypes.get_last_error())
            return buf.raw[offset - start:offset - start + length]

        def prepare_write(self):
            """Bloquea y desmonta las unidades del USB, como hace el gestor original."""
            if self._write is not None:
                return
            for vol in self.device.volumes:
                handle = _open("\\\\.\\%s" % vol, GENERIC_READ | GENERIC_WRITE)
                if handle is None:
                    raise FatError("No se puede acceder a la unidad %s" % vol)
                self._locks.append(handle)
                if _ioctl(handle, FSCTL_LOCK_VOLUME, 0) is None:
                    self._release()
                    raise FatError("La unidad %s está en uso. Cierre las ventanas que la tengan abierta." % vol)
                _ioctl(handle, FSCTL_DISMOUNT_VOLUME, 0)
            self._write = _open(self.device.path, GENERIC_READ | GENERIC_WRITE)
            if self._write is None:
                self._release()
                raise FatError("Windows no permite escribir en el USB (%d)" % ctypes.get_last_error())

        def write(self, offset, data):
            self.prepare_write()
            if offset % SECTOR or len(data) % SECTOR:
                raise FatError("Escritura no alineada a sector")
            if offset + len(data) > self.size:
                raise FatError("Escritura fuera del USB")
            self._seek(self._write, offset)
            buf = ctypes.create_string_buffer(data, len(data))
            done = wintypes.DWORD(0)
            if not _k32.WriteFile(self._write, buf, len(data), ctypes.byref(done), None) or done.value != len(data):
                raise OSError("Error de escritura en el USB (%d)" % ctypes.get_last_error())

        def flush(self):
            if self._write is not None:
                _k32.FlushFileBuffers(self._write)

        def _release(self):
            for handle in self._locks:
                _k32.CloseHandle(handle)
            self._locks = []

        def close(self):
            for attr in ("_write", "_handle"):
                handle = getattr(self, attr)
                if handle is not None:
                    _k32.CloseHandle(handle)
                    setattr(self, attr, None)
            self._release()

else:

    def is_admin():
        return True

    def relaunch_as_admin():
        return False

    def list_devices():
        from floppybank.core.devices import list_devices as lsblk_devices
        from floppybank.core.devices import system_disks

        system = system_disks()
        out = []
        for d in lsblk_devices():
            if d.path in system:
                continue
            title = ("%s %s" % (d.vendor, d.model)).strip() or d.path
            out.append(Device(d.path, title, d.size, d.serial, d.mountpoints))
        return out

    class PhysicalDisk(object):
        is_physical = True

        def __init__(self, device):
            from floppybank.core.devices import open_device

            self.device = device
            self.name = device.title
            self.serial = device.serial
            self.size = device.size
            self.writable = True
            self._read_fd = open_device(device.path, write=False)
            self._write_fd = None

        def read(self, offset, length):
            fd = self._write_fd if self._write_fd is not None else self._read_fd
            out = bytearray()
            while len(out) < length:
                chunk = os.pread(fd, length - len(out), offset + len(out))
                if not chunk:
                    break
                out += chunk
            return bytes(out)

        def prepare_write(self):
            """Comprueba que es el mismo USB, lo desmonta y lo abre en exclusiva."""
            from floppybank.core.devices import get_device, open_device, system_disks, unmount_device

            if self._write_fd is not None:
                return
            current = get_device(self.device.path)
            if current.serial != self.device.serial or current.size != self.device.size:
                raise FatError("El USB ha cambiado desde que se seleccionó")
            if not current.is_usb or current.path in system_disks():
                raise FatError("%s no es un USB válido" % current.path)
            if current.read_only:
                raise FatError("El USB está protegido contra escritura")
            if current.is_mounted:
                unmount_device(current)
            self._write_fd = open_device(self.device.path, write=True)

        def write(self, offset, data):
            self.prepare_write()
            if offset % SECTOR or len(data) % SECTOR:
                raise FatError("Escritura no alineada a sector")
            if offset + len(data) > self.size:
                raise FatError("Escritura fuera del USB")
            done = 0
            while done < len(data):
                done += os.pwrite(self._write_fd, data[done:], offset + done)

        def flush(self):
            if self._write_fd is not None:
                os.fsync(self._write_fd)
                # Sin esto, la comprobación leería la memoria y no el USB.
                os.posix_fadvise(self._write_fd, 0, 0, os.POSIX_FADV_DONTNEED)

        def close(self):
            for attr in ("_write_fd", "_read_fd"):
                fd = getattr(self, attr)
                if fd is not None:
                    os.close(fd)
                    setattr(self, attr, None)
