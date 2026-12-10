"""Las protecciones de escritura son obligatorias: cada una tiene su prueba."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from floppybank.core.audit import AuditLog
from floppybank.core.blockio import (
    BlockSource,
    CancelToken,
    Fingerprint,
    WritePolicy,
    WriteRegion,
    WriteSession,
    undo_from_journal,
)
from floppybank.core.devices import DeviceInfo, assert_writable_target
from floppybank.core.errors import (
    BoundsError,
    Cancelled,
    DeviceChangedError,
    SafetyError,
)


@pytest.fixture
def target(tmp_path: Path) -> Path:
    p = tmp_path / "t.img"
    p.write_bytes(os.urandom(512 * 64))
    return p


def policy(target: Path, tmp_path: Path, regions=None, **kw) -> WritePolicy:
    with BlockSource(target) as src:
        fp = Fingerprint.take(src)
    return WritePolicy(
        regions=regions if regions is not None else [WriteRegion(1024, 2048)],
        fingerprint=fp,
        journal_dir=tmp_path / "j",
        **kw,
    )


def test_blocksource_no_tiene_metodos_de_escritura():
    forbidden = {"write", "pwrite", "truncate", "writelines"}
    assert not forbidden & set(dir(BlockSource))


def test_blocksource_abre_en_solo_lectura(target: Path):
    with BlockSource(target) as src, pytest.raises(OSError):
        os.write(src._fd, b"x")


def test_lectura_fuera_de_limites(target: Path):
    with BlockSource(target) as src:
        with pytest.raises(BoundsError):
            src.read(src.size - 10, 11)
        with pytest.raises(BoundsError):
            src.read(-1, 1)


def test_escritura_dentro_de_region(target: Path, tmp_path: Path):
    with WriteSession(str(target), policy(target, tmp_path)) as ws:
        ws.write(1024, b"\xaa" * 512)
        assert ws.verify() == []
    assert target.read_bytes()[1024:1536] == b"\xaa" * 512


@pytest.mark.parametrize(
    "offset,length",
    [(0, 512), (512, 1024), (1536, 1024), (2048, 512), (512 * 64, 512)],
)
def test_escritura_fuera_de_region_rechazada(target: Path, tmp_path: Path, offset, length):
    before = target.read_bytes()
    with WriteSession(str(target), policy(target, tmp_path)) as ws, pytest.raises(BoundsError):
        ws.write(offset, b"\0" * length)
    assert target.read_bytes() == before


@pytest.mark.parametrize("offset,length", [(1025, 512), (1024, 100)])
def test_escritura_no_alineada_rechazada(target: Path, tmp_path: Path, offset, length):
    with WriteSession(str(target), policy(target, tmp_path)) as ws, pytest.raises(BoundsError):
        ws.write(offset, b"\0" * length)


def test_sesion_sin_regiones_rechazada(target: Path, tmp_path: Path):
    with pytest.raises(SafetyError), WriteSession(str(target), policy(target, tmp_path, regions=[])):
        pass


def test_destino_cambiado_entre_seleccion_y_escritura(target: Path, tmp_path: Path):
    p = policy(target, tmp_path)
    with open(target, "r+b") as f:
        f.write(b"cambio")
    before = target.read_bytes()
    with pytest.raises(DeviceChangedError), WriteSession(str(target), p) as ws:
        ws.write(1024, b"\0" * 512)
    assert target.read_bytes() == before


def test_destino_sustituido_por_otro_del_mismo_tamano(target: Path, tmp_path: Path):
    p = policy(target, tmp_path)
    target.write_bytes(os.urandom(target.stat().st_size))
    with pytest.raises(DeviceChangedError):
        WriteSession(str(target), p).__enter__()


def test_rollback_restaura_exactamente(target: Path, tmp_path: Path):
    before = target.read_bytes()
    with WriteSession(str(target), policy(target, tmp_path)) as ws:
        ws.write(1024, b"\x55" * 1024)
        ws.rollback()
    assert target.read_bytes() == before


def test_diario_permite_deshacer_despues(target: Path, tmp_path: Path):
    before = target.read_bytes()
    with WriteSession(str(target), policy(target, tmp_path)) as ws:
        ws.write(1024, b"\x55" * 512)
        journal = ws.journal_path
    assert target.read_bytes() != before
    undo_from_journal(journal.with_suffix(".json"), str(target))
    assert target.read_bytes() == before


def test_cancelacion(target: Path):
    token = CancelToken()
    token.cancel()
    with BlockSource(target) as src, pytest.raises(Cancelled):
        list(src.iter_chunks(cancel=token))


def _device(**kw) -> DeviceInfo:
    base = dict(
        path="/dev/sdz", size=1000, model="M", vendor="V", serial="ABC", transport="usb",
        removable=True, read_only=False, fstype="", label="", uuid="", table_type="",
    )
    base.update(kw)
    return DeviceInfo(**base)


def test_identificacion_correcta_del_destino():
    assert_writable_target(_device(), "ABC", 1000)


@pytest.mark.parametrize(
    "kw,args,text",
    [
        (dict(serial="OTRA"), ("ABC", 1000), "serie"),
        (dict(size=999), ("ABC", 1000), "tamaño"),
        (dict(transport="nvme"), ("ABC", 1000), "USB"),
        (dict(read_only=True), ("ABC", 1000), "protegido"),
        (dict(mountpoints=["/mnt"]), ("ABC", 1000), "montado"),
        (dict(serial=""), ("", 1000), "serie"),
    ],
)
def test_destinos_no_validos(kw, args, text):
    with pytest.raises(SafetyError, match=text):
        assert_writable_target(_device(**kw), *args)


def test_auditoria_encadenada_detecta_manipulacion(tmp_path: Path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.record("uno", "x")
    log.record("dos", "y", valor=1)
    log.record("tres", "z")
    assert log.verify_chain() == (True, 3)
    text = (tmp_path / "a.jsonl").read_text().replace('"dos"', '"DOS"')
    (tmp_path / "a.jsonl").write_text(text)
    ok, line = AuditLog(tmp_path / "a.jsonl").verify_chain()
    assert not ok and line == 3


def test_hash_coincide_con_hashlib(target: Path):
    with BlockSource(target) as src:
        assert src.sha256() == hashlib.sha256(target.read_bytes()).hexdigest()
