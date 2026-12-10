"""Detección de unidades y apertura privilegiada mediante UDisks2.

La aplicación no necesita ejecutarse como root: pide a UDisks2 un descriptor del
dispositivo (``Block.OpenDevice``), y polkit solicita autorización al usuario.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .errors import FloppyBankError, SafetyError
from .partitions import DiskLayout, Segment, SegmentKind, _whole_disk, fill_gaps, human_fstype


@dataclass
class PartEntry:
    """Una partición, según el sistema."""

    path: str
    start: int
    size: int
    fstype: str = ""
    label: str = ""
    type_name: str = ""
    part_label: str = ""
    mountpoints: list[str] = field(default_factory=list)
    fs_used: int | None = None
    fs_avail: int | None = None


@dataclass
class DeviceInfo:
    path: str
    size: int
    model: str
    vendor: str
    serial: str
    transport: str
    removable: bool
    read_only: bool
    fstype: str
    label: str
    uuid: str
    table_type: str
    mountpoints: list[str] = field(default_factory=list)
    partitions: list[str] = field(default_factory=list)
    sector_size: int = 512
    readable: bool = False
    part_entries: list[PartEntry] = field(default_factory=list)
    fs_size: int | None = None
    fs_used: int | None = None
    fs_avail: int | None = None

    @property
    def is_usb(self) -> bool:
        return self.transport == "usb"

    @property
    def is_mounted(self) -> bool:
        return bool(self.mountpoints)

    @property
    def display(self) -> str:
        gb = self.size / 1e9
        name = f"{self.vendor} {self.model}".strip()
        return f"{self.path} — {name} — {gb:.2f} GB — serie {self.serial or '?'}"


COLUMNS = (
    "NAME,PATH,SIZE,MODEL,VENDOR,SERIAL,TRAN,RM,RO,FSTYPE,LABEL,UUID,PTTYPE,MOUNTPOINTS,TYPE,LOG-SEC,"
    "START,PARTTYPENAME,PARTLABEL,FSSIZE,FSUSED,FSAVAIL"
)


def lsblk_snapshot() -> str:
    """Estado de los discos según el sistema. Ni abre ni lee los dispositivos."""
    try:
        return subprocess.run(
            ["lsblk", "-J", "-b", "-o", COLUMNS], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FloppyBankError(f"No se pudo ejecutar lsblk: {exc}") from exc


def list_devices(include_non_usb: bool = False, snapshot: str | None = None) -> list[DeviceInfo]:
    """Lista discos. Por defecto solo USB: los discos internos no son objetivo."""
    raw = snapshot if snapshot is not None else lsblk_snapshot()
    out: list[DeviceInfo] = []
    for dev in json.loads(raw).get("blockdevices", []):
        if dev.get("type") != "disk":
            continue
        info = _from_lsblk(dev)
        if info.is_usb or include_non_usb:
            out.append(info)
    return out


def _from_lsblk(dev: dict) -> DeviceInfo:  # type: ignore[type-arg]
    children = dev.get("children") or []
    mounts = [m for m in (dev.get("mountpoints") or []) if m]
    for c in children:
        mounts.extend(m for m in (c.get("mountpoints") or []) if m)
    path = dev.get("path") or f"/dev/{dev['name']}"
    parts = [
        PartEntry(
            path=c.get("path") or f"/dev/{c['name']}",
            start=int(c.get("start") or 0) * int(dev.get("log-sec") or 512),
            size=int(c.get("size") or 0),
            fstype=c.get("fstype") or "",
            label=c.get("label") or "",
            type_name=c.get("parttypename") or "",
            part_label=c.get("partlabel") or "",
            mountpoints=[m for m in (c.get("mountpoints") or []) if m],
            fs_used=_opt_int(c.get("fsused")),
            fs_avail=_opt_int(c.get("fsavail")),
        )
        for c in children
        if c.get("type") == "part"
    ]
    return DeviceInfo(
        path=path,
        size=int(dev.get("size") or 0),
        model=(dev.get("model") or "").strip(),
        vendor=(dev.get("vendor") or "").strip(),
        serial=(dev.get("serial") or "").strip(),
        transport=dev.get("tran") or "",
        removable=bool(dev.get("rm")),
        read_only=bool(dev.get("ro")),
        fstype=dev.get("fstype") or "",
        label=dev.get("label") or "",
        uuid=dev.get("uuid") or "",
        table_type=dev.get("pttype") or "",
        mountpoints=mounts,
        partitions=[c.get("path") or c["name"] for c in children],
        sector_size=int(dev.get("log-sec") or 512),
        readable=os.access(path, os.R_OK),
        part_entries=sorted(parts, key=lambda p: p.start),
        fs_size=_whole_disk_fs_size(path, dev) if dev.get("fstype") and not dev.get("pttype") else None,
        fs_used=_opt_int(dev.get("fsused")),
        fs_avail=_opt_int(dev.get("fsavail")),
    )


def _opt_int(value: object) -> int | None:
    return int(str(value)) if value is not None else None


def _whole_disk_fs_size(path: str, dev: dict) -> int | None:  # type: ignore[type-arg]
    """Tamaño del volumen de un disco sin tabla, aunque no esté montado (base de datos udev)."""
    try:
        out = subprocess.run(
            ["udevadm", "info", "--query=property", path], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return _opt_int(dev.get("fssize"))
    for line in out.splitlines():
        if line.startswith("ID_FS_SIZE="):
            return int(line.split("=", 1)[1])
    return _opt_int(dev.get("fssize"))


def device_layout(dev: DeviceInfo) -> DiskLayout:
    """Distribución de un disco a partir de los datos del sistema, sin leerlo."""
    if dev.part_entries or dev.table_type:
        segments = [
            Segment(
                p.start,
                p.size,
                SegmentKind.PARTITION,
                p.path,
                fstype=human_fstype(p.fstype),
                label=p.label or p.part_label,
                type_name=p.type_name,
                mountpoints=p.mountpoints,
                fs_used=p.fs_used,
                fs_avail=p.fs_avail,
            )
            for p in dev.part_entries
        ]
        table = {"dos": "MBR", "gpt": "GPT"}.get(dev.table_type, dev.table_type or "desconocida")
        return DiskLayout(dev.size, table, fill_gaps(segments, dev.size))
    if dev.fstype:
        return _whole_disk(
            dev.size,
            human_fstype(dev.fstype),
            min(dev.fs_size or dev.size, dev.size),
            dev.label,
            dev.mountpoints,
            dev.fs_used,
            dev.fs_avail,
        )
    return DiskLayout(dev.size, "ninguna", [Segment(0, dev.size, SegmentKind.UNKNOWN, "Todo el disco")])


def unmount_device(dev: DeviceInfo) -> list[str]:
    """Desmonta los volúmenes de un USB con UDisks2. Devuelve lo desmontado."""
    if not dev.is_usb:
        raise SafetyError(f"{dev.path} no es un USB: no se desmonta desde aquí")
    nodes = [p.path for p in dev.part_entries if p.mountpoints]
    if dev.mountpoints and not dev.part_entries:
        nodes = [dev.path]
    for node in nodes:
        result = subprocess.run(["udisksctl", "unmount", "-b", node], capture_output=True, text=True)
        if result.returncode:
            raise FloppyBankError(f"No se pudo desmontar {node}: {result.stderr.strip()}")
    return nodes


def get_device(path: str) -> DeviceInfo:
    for d in list_devices(include_non_usb=True):
        if d.path == path:
            return d
    raise FloppyBankError(f"Dispositivo no encontrado: {path}")


def system_disks() -> set[str]:
    """Discos que alojan el sistema en ejecución: nunca pueden ser destino."""
    out: set[str] = set()
    critical = ("/", "/boot", "/boot/efi", "/usr", "/var", "/home")
    for d in list_devices(include_non_usb=True):
        if any(m in critical for m in d.mountpoints):
            out.add(d.path)
    return out


def assert_writable_target(dev: DeviceInfo, expected_serial: str, expected_size: int) -> None:
    """Identificación inequívoca del destino antes de escribir."""
    problems: list[str] = []
    if dev.path in system_disks():
        problems.append("aloja el sistema en ejecución")
    if not dev.is_usb:
        problems.append("no es un dispositivo USB")
    if dev.read_only:
        problems.append("está protegido contra escritura")
    if dev.is_mounted:
        problems.append(f"está montado en {', '.join(dev.mountpoints)}")
    if not dev.serial:
        problems.append("no tiene número de serie para identificarlo")
    elif dev.serial != expected_serial:
        problems.append(f"su serie es {dev.serial}, se esperaba {expected_serial}")
    if dev.size != expected_size:
        problems.append(f"su tamaño es {dev.size} B, se esperaba {expected_size} B")
    if problems:
        raise SafetyError(f"Escritura rechazada en {dev.path}: " + "; ".join(problems))


def open_device(path: str, write: bool = False) -> int:
    """Devuelve un descriptor del dispositivo.

    Primero intenta la apertura directa (permisos de grupo o root). Si no se permite,
    solicita el acceso a UDisks2, que mostrará el diálogo de autorización.
    """
    flags = (os.O_RDWR | os.O_EXCL) if write else os.O_RDONLY
    try:
        return os.open(path, flags | os.O_CLOEXEC)
    except PermissionError:
        pass
    return _udisks_open(path, write)


def _udisks_open(path: str, write: bool) -> int:
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection
    except ImportError as exc:
        raise FloppyBankError("Falta jeepney para hablar con UDisks2") from exc

    dev_name = Path(path).name
    obj = f"/org/freedesktop/UDisks2/block_devices/{dev_name}"
    addr = DBusAddress(obj, bus_name="org.freedesktop.UDisks2", interface="org.freedesktop.UDisks2.Block")
    options: dict[str, tuple[str, object]] = {"auth.no_user_interaction": ("b", False)}
    if write:
        options["flags"] = ("i", os.O_EXCL)
    msg = new_method_call(addr, "OpenDevice", "sa{sv}", ("rw" if write else "r", options))
    try:
        with open_dbus_connection(bus="SYSTEM", enable_fds=True) as conn:
            reply = conn.send_and_get_reply(msg, timeout=120)
    except OSError as exc:
        raise FloppyBankError(f"UDisks2 no está disponible: {exc}") from exc
    if reply.header.message_type.name == "error":
        raise FloppyBankError(f"UDisks2 denegó el acceso a {path}: {reply.body}")
    handle = reply.body[0]
    fd: int = handle.to_raw_fd()
    return fd
