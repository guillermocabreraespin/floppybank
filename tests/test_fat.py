"""Parser FAT y constructor de imágenes. ``fsck.fat`` actúa de verificador independiente."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import G1440, keba_image, pseudo_random
from floppybank.core.errors import FormatError
from floppybank.core.layout import GEOMETRIES, GEOMETRY_BY_KEY, SECTOR_SIZE
from floppybank.fs.fat import FatKind, FatVolume, parse_bpb
from floppybank.fs.fatformat import Fat12Builder, TreeNode, format_image, short_name


@pytest.mark.parametrize("geo", GEOMETRIES, ids=lambda g: g.key)
def test_formato_coherente_en_cada_geometria(geo):
    img = format_image(geo, "PRUEBA")
    assert len(img) == geo.size_bytes
    bpb = parse_bpb(img[:SECTOR_SIZE])
    assert bpb is not None
    assert bpb.kind is FatKind.FAT12
    assert bpb.total_sectors == geo.total_sectors
    assert bpb.cylinders == geo.cylinders
    rep = FatVolume(img).check()
    assert rep.ok and rep.label == "PRUEBA"
    assert rep.free_clusters == geo.clusters


def test_valores_del_gestor_original():
    """Valores leídos en el código del gestor (0x4085c0)."""
    img = format_image(G1440, "FLPPY7")
    assert img[0:3] == b"\xeb\x3c\x90"
    assert img[3:11] == b"MSDOS5.0"
    assert img[43:54] == b"FLPPY7     "
    assert img[54:62] == b"FAT12   "
    assert img[-1] == 0xF6
    assert img[SECTOR_SIZE:SECTOR_SIZE + 3] == b"\xf0\xff\xff"


@pytest.mark.skipif(not shutil.which("fsck.fat"), reason="fsck.fat no instalado")
def test_fsck_acepta_lo_que_construimos(tmp_path: Path):
    img = format_image(G1440, "PRUEBA")
    b = Fat12Builder(G1440, img[:SECTOR_SIZE])
    b.add_volume_label(b"PRUEBA")
    b.add_node(TreeNode(name="A.BIN", data=pseudo_random("x", 40000), attr=0x20))
    b.add_node(
        TreeNode(
            name="DIR",
            is_dir=True,
            attr=0x10,
            children=[TreeNode(name="B.TXT", data=b"hola", attr=0x20)],
        )
    )
    p = tmp_path / "a.img"
    p.write_bytes(b.finish())
    r = subprocess.run(["fsck.fat", "-n", str(p)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_leer_ficheros_y_subdirectorios():
    data = pseudo_random("f", 5000)
    b = Fat12Builder(G1440)
    b.add_node(TreeNode(name="SUB", is_dir=True, attr=0x10, children=[
        TreeNode(name="X.BIN", data=data),
    ]))
    vol = FatVolume(b.finish())
    e = next(x for x in vol.walk() if x.path == "SUB/X.BIN")
    assert vol.read_file(e) == data


def test_clusters_impares_y_pares_fat12():
    b = Fat12Builder(G1440)
    for i in range(6):
        b.add_node(TreeNode(name=f"F{i}.BIN", data=pseudo_random(str(i), 512 * 3 + 7)))
    vol = FatVolume(b.finish())
    rep = vol.check()
    assert rep.ok, rep.issues
    for e in rep.entries:
        assert len(vol.read_file(e)) == e.size


def test_etiqueta_con_nul_se_conserva_en_crudo():
    vol = FatVolume(keba_image())
    label = next(e for e in vol.walk() if e.is_volume)
    assert label.raw_name == b"KEBA\x00.BIN\x00\x00"


def test_info_oculto_de_solo_lectura():
    vol = FatVolume(keba_image())
    info = next(e for e in vol.walk() if e.name == "INFO")
    assert info.attr == 0x03


def corrupt(img: bytes, offset: int, data: bytes) -> bytes:
    b = bytearray(img)
    b[offset : offset + len(data)] = data
    return bytes(b)


def codes(img: bytes) -> set[str]:
    return {i.code for i in FatVolume(img).check().issues}


def test_detecta_fat_distintas():
    img = keba_image()
    assert "FAT_MISMATCH" in codes(corrupt(img, (1 + 9) * 512 + 8, b"\xaa\xbb"))


def test_detecta_cadena_rota():
    img = keba_image()
    # Corta la cadena de FILE1 en las dos FAT poniendo un clúster intermedio a libre.
    vol = FatVolume(img)
    f = next(e for e in vol.walk() if e.name == "FILE1.BIN")
    chain, _ = vol.chain(f.first_cluster)
    c = chain[1]
    off = c + c // 2
    bad = bytearray(img)
    for fat in (1, 10):
        pos = fat * 512 + off
        if c & 1:
            bad[pos] &= 0x0F
            bad[pos + 1] = 0
        else:
            bad[pos] = 0
            bad[pos + 1] &= 0xF0
    rep = FatVolume(bytes(bad)).check()
    assert any(i.code == "BAD_CHAIN" for i in rep.issues)
    assert not rep.ok


def test_detecta_bucle():
    b = Fat12Builder(G1440)
    b.add_node(TreeNode(name="A.BIN", data=pseudo_random("a", 1500)))
    img = bytearray(b.finish())
    # 2 -> 3 -> 2
    for fat in (1, 10):
        img[fat * 512 + 3] = 0x03
        img[fat * 512 + 4] = (img[fat * 512 + 4] & 0xF0)
        img[fat * 512 + 4] = 0x20 | (img[fat * 512 + 4] & 0x0F)
        img[fat * 512 + 5] = 0x00
    vol = FatVolume(bytes(img))
    chain, why = vol.chain(2)
    assert "bucle" in why
    assert not vol.check().ok


def test_detecta_tamano_incoherente():
    img = keba_image()
    root = 19 * 512
    # Entrada 2 (FILE0): tamaño enorme en la cabecera
    assert "SIZE_MISMATCH" in codes(corrupt(img, root + 2 * 32 + 28, (900000).to_bytes(4, "little")))


def test_detecta_clusteres_perdidos():
    img = bytearray(keba_image())
    # Marca un clúster libre alto como fin de cadena en ambas FAT.
    c = 2000
    off = c + c // 2
    for fat in (1, 10):
        img[fat * 512 + off] = 0xFF
        img[fat * 512 + off + 1] = 0x0F
    assert "LOST_CLUSTERS" in codes(bytes(img))


def test_detecta_imagen_truncada():
    img = keba_image()
    with pytest.raises(ValueError):
        FatVolume(b"")
    assert "TRUNCATED" in codes(img[:100 * 512])


def test_bit_sucio_es_informativo():
    img = format_image(G1440, "X")
    rep = FatVolume(corrupt(img, 0x25, b"\x01")).check()
    assert rep.ok
    assert any(i.code == "DIRTY" for i in rep.issues)


def test_bpb_imposible_es_none():
    assert parse_bpb(bytes(512)) is None
    assert parse_bpb(b"\xff" * 512) is None


def test_fat16_y_fat32_por_numero_de_clusteres():
    import struct

    def boot(total: int, spf16: int, spf32: int = 0) -> bytes:
        s = bytearray(512)
        s[0:3] = b"\xeb\x58\x90"
        struct.pack_into("<HBHBHHBHHHII", s, 11, 512, 1, 32, 2, 0 if spf32 else 512, 0, 0xF8, spf16, 63, 255, 0, total)
        if spf32:
            struct.pack_into("<I", s, 36, spf32)
            struct.pack_into("<I", s, 44, 2)
        s[510:512] = b"\x55\xaa"
        return bytes(s)

    assert parse_bpb(boot(40000, 200)).kind is FatKind.FAT16
    assert parse_bpb(boot(2_000_000, 0, 16000)).kind is FatKind.FAT32


@pytest.mark.parametrize("name", ["LARGONOMBRE.BIN", "A.LARGO", "A B.TXT", "A.B.C", ""])
def test_nombres_que_no_son_8_3_se_rechazan(name):
    with pytest.raises(FormatError):
        short_name(name)


def test_no_cabe_se_rechaza():
    b = Fat12Builder(GEOMETRY_BY_KEY["160"])
    with pytest.raises(FormatError):
        b.add_node(TreeNode(name="G.BIN", data=bytes(500_000)))
