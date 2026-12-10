"""Mapa de particiones: MBR, GPT, disco sin tabla y sobre todo no confundirlos."""
from __future__ import annotations

import json
import os
import struct
import uuid
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from conftest import G1440, build_bank, keba_image, put_image
from floppybank.analysis.bank import scan_bank
from floppybank.analysis.diagnostics import diagnose
from floppybank.analysis.summary import (
    bank_segments,
    describe_device,
    friendly,
    looks_like_bank,
    summarize,
)
from floppybank.core.blockio import BlockSource
from floppybank.core.devices import DeviceInfo, PartEntry, device_layout, list_devices, unmount_device
from floppybank.core.errors import SafetyError
from floppybank.core.layout import SLOT_BYTES
from floppybank.core.partitions import (
    SegmentKind,
    fill_gaps,
    layout_from_source,
    parse_mbr_entries,
    segment_widths,
)
from floppybank.fs.fatformat import format_image

MB = 1024 * 1024


def mbr(entries: list[tuple[int, int, int, int]]) -> bytes:
    s = bytearray(512)
    for i, (status, ptype, lba, count) in enumerate(entries):
        off = 0x1BE + i * 16
        s[off] = status
        s[off + 4] = ptype
        struct.pack_into("<II", s, off + 8, lba, count)
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def write(path: Path, size: int, chunks: dict[int, bytes]) -> Path:
    with open(path, "wb") as f:
        f.truncate(size)
        for off, data in chunks.items():
            f.seek(off)
            f.write(data)
    return path


def layout(path: Path):
    with BlockSource(path) as src:
        return layout_from_source(src)


def test_mbr_con_dos_particiones_y_hueco(tmp_path):
    table = mbr([(0x80, 0x0C, 2048, 2048 * 10), (0x00, 0x83, 2048 * 20, 2048 * 10)])
    p = write(tmp_path / "a.img", 64 * MB, {0: table})
    out = layout(p)
    assert out.table == "MBR"
    assert [s.kind for s in out.segments] == [
        SegmentKind.PARTITION, SegmentKind.FREE, SegmentKind.PARTITION, SegmentKind.FREE,
    ]
    assert out.partitions[0].type_name == "FAT32 (LBA)"
    assert out.partitions[0].bootable and not out.partitions[1].bootable
    assert out.partitions[1].start == 2048 * 20 * 512


def test_particion_detecta_su_sistema_de_ficheros(tmp_path):
    table = mbr([(0x00, 0x01, 2048, 2880)])
    p = write(tmp_path / "a.img", 8 * MB, {0: table, 2048 * 512: format_image(G1440, "X")})
    assert layout(p).partitions[0].fstype == "FAT12"


def test_particiones_logicas(tmp_path):
    ext_lba = 2048
    table = mbr([(0x00, 0x83, 64, 1000), (0x00, 0x0F, ext_lba, 8192)])
    ebr1 = mbr([(0x00, 0x83, 64, 1000), (0x00, 0x05, 2048, 2048)])
    ebr2 = mbr([(0x00, 0x0C, 64, 500)])
    p = write(tmp_path / "a.img", 16 * MB, {0: table, ext_lba * 512: ebr1, (ext_lba + 2048) * 512: ebr2})
    parts = layout(p).partitions
    assert [x.name for x in parts] == ["Partición 1", "Partición 5", "Partición 6"]
    assert parts[1].start == (ext_lba + 64) * 512
    assert parts[2].start == (ext_lba + 2048 + 64) * 512


def test_cadena_ebr_en_bucle_termina(tmp_path):
    ext_lba = 2048
    table = mbr([(0x00, 0x0F, ext_lba, 8192)])
    first = mbr([(0x00, 0x83, 64, 100), (0x00, 0x05, 2048, 2048)])
    selfloop = mbr([(0x00, 0x83, 64, 100), (0x00, 0x05, 2048, 2048)])  # se enlaza a sí mismo
    p = write(tmp_path / "a.img", 16 * MB, {0: table, ext_lba * 512: first, (ext_lba + 2048) * 512: selfloop})
    assert len(layout(p).partitions) == 2


def gpt_image(path: Path) -> Path:
    protective = mbr([(0x00, 0xEE, 1, 40000)])
    header = bytearray(512)
    header[:8] = b"EFI PART"
    struct.pack_into("<QII", header, 72, 2, 128, 128)
    entry = bytearray(128)
    entry[:16] = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le
    struct.pack_into("<QQ", entry, 32, 2048, 4095)
    entry[56:56 + 12] = "datos".encode("utf-16-le") + b"\0\0"
    return write(path, 64 * MB, {0: protective, 512: bytes(header), 1024: bytes(entry)})


def test_gpt(tmp_path):
    out = layout(gpt_image(tmp_path / "g.img"))
    assert out.table == "GPT"
    part = out.partitions[0]
    assert part.type_name == "Datos de Linux"
    assert part.label == "datos"
    assert part.length == 2048 * 512


def test_gpt_danada_lo_indica(tmp_path):
    p = write(tmp_path / "g.img", 8 * MB, {0: mbr([(0x00, 0xEE, 1, 2000)])})
    out = layout(p)
    assert out.table == "GPT" and not out.segments and "dañada" in out.notes[0]


def test_banco_no_se_confunde_con_mbr(tmp_path):
    """Caso real: el boot FAT12 lleva 55AA y código o texto donde iría la tabla."""
    p = build_bank(tmp_path / "b.img")
    out = layout(p)
    assert out.table == "ninguna"
    assert out.segments[0].kind is SegmentKind.FILESYSTEM
    assert out.segments[0].fstype == "FAT12"
    assert out.segments[1].kind is SegmentKind.HIDDEN


def test_boot_con_texto_en_la_tabla_no_es_mbr():
    boot = bytearray(format_image(G1440, "X")[:512])
    boot[0x1BE:0x1FE] = b"and then press any key\r\n\0\0IO      SYSMSDOS   SYS\x7f\x01\0A"[:64].ljust(64, b"\0")
    assert parse_mbr_entries(bytes(boot), 8 * MB) is None


@pytest.mark.parametrize(
    "entries",
    [
        [(0x7F, 0x0C, 2048, 100)],  # estado imposible
        [(0x00, 0x0C, 2048, 10**8)],  # se sale del disco
        [(0x00, 0x0C, 2048, 4096), (0x00, 0x83, 3000, 100)],  # se solapan
        [(0x00, 0x0C, 0, 100)],  # empieza en el propio MBR
    ],
)
def test_entradas_incoherentes_no_son_mbr(entries):
    assert parse_mbr_entries(mbr(entries), 8 * MB) is None


def test_disco_vacio(tmp_path):
    p = write(tmp_path / "v.img", 4 * MB, {})
    out = layout(p)
    assert out.table == "ninguna" and out.segments[0].kind is SegmentKind.UNKNOWN


def test_alineacion_no_cuenta_como_hueco():
    from floppybank.core.partitions import Segment

    segs = fill_gaps([Segment(671744, 8 * MB, SegmentKind.PARTITION)], 671744 + 8 * MB)
    assert len(segs) == 1


def test_anchos_visibles_y_exactos():
    widths = segment_widths([150 * MB, 8000 * MB], 800, 42)
    assert sum(widths) == 800
    assert widths[0] >= 42 and widths[1] > widths[0]
    assert segment_widths([], 800) == []
    many = segment_widths([1] * 50, 500, 42)
    assert sum(many) == 500 and min(many) >= 10


def device(**kw) -> DeviceInfo:
    base = {
        "path": "/dev/sdz", "size": 8 * 1024 * MB, "model": "M", "vendor": "V", "serial": "S",
        "transport": "usb", "removable": True, "read_only": False, "fstype": "", "label": "",
        "uuid": "", "table_type": "",
    }
    base.update(kw)
    return DeviceInfo(**base)


def test_layout_de_usb_normal():
    d = device(table_type="dos", part_entries=[
        PartEntry("/dev/sdz1", MB, 4 * 1024 * MB, fstype="vfat", label="DATOS", type_name="W95 FAT32",
                  mountpoints=["/mnt"], fs_used=MB, fs_avail=2 * MB),
    ])
    out = device_layout(d)
    assert out.table == "MBR"
    assert out.segments[0].fstype == "FAT" and out.segments[0].label == "DATOS"
    assert out.segments[1].kind is SegmentKind.FREE
    assert "1 partición" in describe_device(d)


def test_layout_de_banco_sin_leer_el_usb():
    d = device(fstype="vfat", label="FLPPY0", fs_size=1474560)
    assert looks_like_bank(d)
    out = device_layout(d)
    assert out.segments[0].length == 1474560
    assert out.segments[1].kind is SegmentKind.HIDDEN
    assert "emulador" in describe_device(d)


def test_usb_normal_sin_tabla_no_parece_banco():
    assert not looks_like_bank(device(fstype="vfat", label="DATOS", fs_size=7 * 1024 * MB))
    assert not looks_like_bank(device(fstype="vfat", table_type="dos", label="FLPPY0"))


def test_disquete_pequeno_con_otra_etiqueta_parece_banco():
    assert looks_like_bank(device(fstype="vfat", label="KEBA", fs_size=1474560))


def test_lee_salida_de_lsblk_sin_tocar_el_disco():
    snap = json.dumps({"blockdevices": [
        {"name": "sdq", "path": "/dev/sdq", "type": "disk", "size": 8242855936, "tran": "usb", "serial": "A", "pttype": "dos",
         "log-sec": 512, "rm": True, "ro": False, "mountpoints": [None], "children": [
             {"name": "sdq1", "path": "/dev/sdq1", "type": "part", "start": 1312, "size": 8242184192,
              "fstype": "vfat", "parttypename": "W95 FAT32", "fsused": "100", "fsavail": "200",
              "mountpoints": ["/m"]},
         ]},
        {"name": "nvme0n1", "path": "/dev/nvme0n1", "type": "disk", "size": 1, "tran": "nvme", "mountpoints": []},
    ]})
    devs = list_devices(snapshot=snap)
    assert [d.path for d in devs] == ["/dev/sdq"]
    part = devs[0].part_entries[0]
    assert part.start == 1312 * 512 and part.fs_used == 100 and part.mountpoints == ["/m"]


def test_no_desmonta_lo_que_no_es_usb():
    with pytest.raises(SafetyError):
        unmount_device(device(transport="nvme", mountpoints=["/"]))


def test_desmonta_cada_volumen(monkeypatch):
    calls = []

    class R:
        returncode = 0
        stderr = ""

    monkeypatch.setattr("subprocess.run", lambda cmd, **k: calls.append(cmd) or R())
    d = device(table_type="dos", mountpoints=["/m"], part_entries=[
        PartEntry("/dev/sdz1", 0, 1, mountpoints=["/m"]), PartEntry("/dev/sdz2", 1, 1),
    ])
    assert unmount_device(d) == ["/dev/sdz1"]
    assert calls == [["udisksctl", "unmount", "-b", "/dev/sdz1"]]


def analyze(path: Path):
    with BlockSource(path) as src:
        bank = scan_bank(src)
        return bank, diagnose(src, bank)


def test_resumen_de_banco_sano(tmp_path):
    p = build_bank(tmp_path / "b.img")
    s = summarize(*analyze(p))
    assert s.level == "ok" and "5 posiciones" in s.points[0]


def test_resumen_con_danos_propone_reparar(tmp_path):
    p = build_bank(tmp_path / "b.img")
    put_image(p, 1, keba_image())
    with open(p, "r+b") as f:
        f.seek(SLOT_BYTES + 10 * 512 + 8)
        f.write(b"\xaa\xbb")
    s = summarize(*analyze(p))
    assert s.level == "bad"
    assert s.next_steps[0].page == 4


def test_resumen_de_usb_normal(tmp_path):
    p = write(tmp_path / "n.img", SLOT_BYTES * 2, {})
    s = summarize(*analyze(p))
    assert "No es un USB" in s.title


def test_zonas_reales_muestran_disco_oculto(tmp_path):
    p = build_bank(tmp_path / "b.img", count=3, capacity_slots=10)
    put_image(p, 7, keba_image())
    bank, diag = analyze(p)
    kinds = [s.kind for s in bank_segments(bank)]
    assert kinds == [SegmentKind.BANK, SegmentKind.REST, SegmentKind.ORPHAN, SegmentKind.REST]
    assert "disco oculto" in " ".join(summarize(bank, diag).points)


def test_lenguaje_claro():
    assert friendly("Slot 3 y slots") == "Posición 3 y posiciones"
    assert friendly("Copiar el slot 300 sobre el slot 0") == "Copiar la posición 300 sobre la posición 0"
    assert friendly("Formatear del slot 2, en ese slot") == "Formatear de la posición 2, en esa posición"
    assert friendly("El slot 1 y los slots 2") == "La posición 1 y las posiciones 2"


def test_pagina_muestra_particiones_de_imagen(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from floppybank.gui.app import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    w.show()
    table = mbr([(0x80, 0x0C, 2048, 2048)])
    p = write(tmp_path / "usb.img", 16 * MB, {0: table})
    w.open_target(str(p))
    qtbot.waitUntil(lambda: not w.job.busy and w.session.bank is not None, timeout=20000)
    page = w.devices
    assert page.selected_key == "__imagen__"
    assert page.layout_now.table == "MBR"
    assert page.table.item(0, 1).text() == "FAT32 (LBA)"
    assert len(page.bar.segments) == 2
    page.bar.segmentClicked.emit(1)
    assert page.table.currentRow() == 1
    assert w.stack.currentIndex() == 1
    w.session.close_target()


def test_usb_conectado_aparece_solo_y_al_quitarlo_se_cierra(qtbot, tmp_path, monkeypatch):
    """Simula conectar y desconectar sin ningún USB real."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    import floppybank.gui.pages.devices as pg
    from floppybank.gui.app import MainWindow

    snap = {"value": json.dumps({"blockdevices": []})}
    monkeypatch.setattr(pg, "lsblk_snapshot", lambda: snap["value"])
    w = MainWindow()
    qtbot.addWidget(w)
    page = w.devices
    page.timer.stop()
    page.refresh()
    assert page.list.count() == 0
    snap["value"] = json.dumps({"blockdevices": [
        {"name": "sdq", "path": "/dev/sdq", "type": "disk", "size": 8 * MB, "tran": "usb", "serial": "A",
         "pttype": "dos", "log-sec": 512, "mountpoints": [], "children": []},
    ]})
    page.poll()
    assert page.list.count() == 1
    assert page.current.path == "/dev/sdq"
    snap["value"] = json.dumps({"blockdevices": []})
    page.poll()
    assert page.list.count() == 0
    assert page.title.text() == "Ningún USB conectado"
