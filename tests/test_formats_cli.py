"""Formatos de imagen y línea de órdenes."""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import G1440, build_bank, keba_image
from floppybank.cli import main
from floppybank.core.errors import FormatError, NotConvertible
from floppybank.core.layout import GEOMETRY_BY_KEY
from floppybank.formats.imagefile import (
    ImageKind,
    compare_bytes,
    detect_kind,
    imd_to_raw,
    inspect_image,
    load_raw,
    pad_to_geometry,
    raw_to_imd,
    raw_to_vhd,
)
from floppybank.fs.fatformat import format_image


@pytest.mark.parametrize("ext", [".dsk", ".img", ".ima", ".flp", ".vfd"])
def test_extensiones_crudas(tmp_path: Path, ext: str):
    img = keba_image()
    p = tmp_path / f"a{ext}"
    p.write_bytes(img)
    info = inspect_image(p)
    assert info.kind is ImageKind.RAW
    assert info.geometry is G1440
    assert info.fs_type == "FAT12"
    assert info.convertible
    assert load_raw(p) == img


@pytest.mark.parametrize("key", ["1440", "1200", "720", "360", "320", "180", "160", "1680"])
def test_dsk_no_supone_geometria(tmp_path: Path, key: str):
    geo = GEOMETRY_BY_KEY[key]
    p = tmp_path / "a.dsk"
    p.write_bytes(format_image(geo, "X"))
    assert inspect_image(p).geometry is geo


def test_dsk_de_amstrad_no_se_trata_como_crudo(tmp_path: Path):
    p = tmp_path / "juego.dsk"
    p.write_bytes(b"MV - CPCEMU Disk-File\r\nDisk-Info\r\n" + bytes(600))
    info = inspect_image(p)
    assert info.kind is ImageKind.CPC_DSK
    assert not info.convertible
    with pytest.raises(NotConvertible):
        load_raw(p)


def test_edsk_identificado(tmp_path: Path):
    p = tmp_path / "juego.dsk"
    p.write_bytes(b"EXTENDED CPC DSK File\r\n" + bytes(600))
    assert inspect_image(p).kind is ImageKind.CPC_EDSK


@pytest.mark.parametrize(
    "head,kind",
    [(b"TD\0" + bytes(600), ImageKind.TELEDISK), (b"HXCPICFE" + bytes(600), ImageKind.HFE), (b"SCP\x19" + bytes(600), ImageKind.SCP)],
)
def test_formatos_no_convertibles(tmp_path: Path, head: bytes, kind: ImageKind):
    p = tmp_path / "x.bin"
    p.write_bytes(head)
    info = inspect_image(p)
    assert info.kind is kind
    assert not info.convertible


def test_imagen_incompleta_avisa(tmp_path: Path):
    p = tmp_path / "corta.img"
    p.write_bytes(keba_image()[:1024 * 100])
    info = inspect_image(p)
    assert any("incompleta" in n for n in info.notes)


def test_sin_bpb_avisa(tmp_path: Path):
    p = tmp_path / "sin.img"
    p.write_bytes(bytes(G1440.size_bytes))
    info = inspect_image(p)
    assert info.bpb is None and info.geometry is G1440


@pytest.mark.parametrize("key", ["1440", "720", "1200", "360"])
def test_imd_ida_y_vuelta_sin_perdida(key: str):
    geo = GEOMETRY_BY_KEY[key]
    raw = bytearray(format_image(geo, "A"))
    raw[5000:5010] = b"0123456789"
    assert imd_to_raw(raw_to_imd(bytes(raw), geo)) == bytes(raw)


def test_imd_con_sector_ilegible_no_se_inventa():
    data = b"IMD 1.18\x1a" + bytes([3, 0, 0, 1, 2]) + b"\x01" + b"\x00"
    with pytest.raises(NotConvertible, match="ilegible"):
        imd_to_raw(data)


def test_imd_con_otro_tamano_de_sector():
    data = b"IMD\x1a" + bytes([3, 0, 0, 1, 1]) + b"\x01" + b"\x01" + bytes(256)
    with pytest.raises(NotConvertible):
        imd_to_raw(data)


def test_vhd_ida_y_vuelta(tmp_path: Path):
    raw = keba_image()
    p = tmp_path / "a.vhd"
    p.write_bytes(raw_to_vhd(raw, G1440))
    assert inspect_image(p).kind is ImageKind.VHD_FIXED
    assert load_raw(p) == raw


def test_recortar_con_datos_se_rechaza():
    with pytest.raises(FormatError):
        pad_to_geometry(bytes(G1440.size_bytes) + b"\x01", G1440)


def test_relleno_y_recorte_de_ceros():
    assert len(pad_to_geometry(b"a", G1440)) == G1440.size_bytes
    assert len(pad_to_geometry(bytes(G1440.size_bytes + 512), G1440)) == G1440.size_bytes


def test_comparacion_byte_a_byte():
    assert compare_bytes(b"abc", b"abc") == (0, [])
    n, sample = compare_bytes(b"abc", b"axc")
    assert n == 1 and sample == [(1, ord("b"), ord("x"))]
    assert compare_bytes(b"abc", b"ab")[0] == 1


def test_detect_desconocido():
    assert detect_kind(b"xyz", b"xyz", 3) is ImageKind.UNKNOWN


@pytest.fixture(autouse=True)
def _aislar_estado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def test_cli_analiza_banco(tmp_path: Path, capsys):
    p = build_bank(tmp_path / "b.img")
    assert main(["analyze", str(p)]) == 0
    out = capsys.readouterr().out
    assert "Banco reconocido: sí" in out
    assert "MAX BLOCK: 5" in out


def test_cli_codigo_de_error_con_danos(tmp_path: Path):
    p = build_bank(tmp_path / "b.img")
    with open(p, "r+b") as f:
        f.seek(0xC00 * 512 + 10 * 512 + 8)
        f.write(b"\xaa\xbb")
    assert main(["analyze", str(p)]) == 1


def test_cli_exporta_y_escribe_slot(tmp_path: Path):
    p = build_bank(tmp_path / "b.img")
    src = tmp_path / "in.dsk"
    data = keba_image()
    src.write_bytes(data)
    assert main(["write-slot", str(p), "2", "--image", str(src)]) == 0
    out = tmp_path / "out.dsk"
    assert main(["export", str(p), "2", str(out)]) == 0
    assert out.read_bytes() == data


def test_cli_simulacion_no_escribe(tmp_path: Path):
    p = build_bank(tmp_path / "b.img")
    before = p.read_bytes()
    src = tmp_path / "in.dsk"
    src.write_bytes(keba_image())
    assert main(["write-slot", str(p), "2", "--image", str(src), "--dry-run"]) == 0
    assert p.read_bytes() == before


def test_cli_write_slot_rechaza_dispositivo(tmp_path: Path, capsys):
    assert main(["write-slot", "/dev/sdz", "0", "--from-slot", "1"]) == 2
    assert "imágenes" in capsys.readouterr().err


def test_cli_no_sobrescribe_exportacion(tmp_path: Path):
    p = build_bank(tmp_path / "b.img")
    out = tmp_path / "o.dsk"
    out.write_bytes(b"x")
    assert main(["export", str(p), "1", str(out)]) == 2
    assert out.read_bytes() == b"x"


def test_cli_crea_y_convierte(tmp_path: Path):
    a = tmp_path / "a.img"
    assert main(["create", str(a), "--geometry", "720", "--label", "X"]) == 0
    assert a.stat().st_size == 737280
    imd = tmp_path / "a.imd"
    assert main(["convert", str(a), str(imd)]) == 0
    back = tmp_path / "b.img"
    assert main(["convert", str(imd), str(back)]) == 0
    assert back.read_bytes() == a.read_bytes()


def test_cli_compara(tmp_path: Path):
    a = tmp_path / "a.img"
    b = tmp_path / "b.img"
    data = keba_image()
    a.write_bytes(data)
    b.write_bytes(data)
    assert main(["compare", str(a), str(b)]) == 0
    b.write_bytes(data[:100] + b"\x01" + data[101:])
    assert main(["compare", str(a), str(b)]) == 1
