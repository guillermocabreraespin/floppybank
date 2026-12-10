"""Verificación cruzada del programa sencillo con comprobadores independientes."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from fbsimple.bank import SLOT_BYTES, Bank, ImageDisk
from fbsimple.fat12 import GEOMETRY, Volume, format_image
from fbsimple.repair import repair_image
from floppybank.analysis.bank import SlotState, scan_bank
from floppybank.analysis.diagnostics import Severity, diagnose
from floppybank.core.blockio import BlockSource
from floppybank.fs.fat import FatVolume

SAMPLE = Path(__file__).parent.parent / "samples" / "forensic" / "FLPPY0_muestra.img"
BLOCK = bytes(range(256)) * 40


def fsck(path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["fsck.fat", "-n", str(path)], capture_output=True, text=True)


@pytest.mark.skipif(not shutil.which("fsck.fat"), reason="sin fsck.fat")
@pytest.mark.parametrize("key", ["1440", "1200", "720"])
def test_fsck_acepta_lo_creado(tmp_path, key):
    v = Volume(format_image(GEOMETRY[key], "PRUEBA"))
    v.mkdir("", "SGM")
    for i in range(25):
        v.add_file("SGM", f"F{i:02d}.BIN", BLOCK[: 300 * (i + 1)])
    v.add_file("", "A.BIN", BLOCK)
    v.move("A.BIN", "SGM")
    v.delete("SGM/F03.BIN")
    v.rename("SGM/F04.BIN", "NUEVO.TXT")
    p = tmp_path / "a.img"
    p.write_bytes(v.to_bytes())
    r = fsck(p)
    assert r.returncode == 0, r.stdout


def test_el_analizador_anterior_reconoce_el_banco(tmp_path):
    p = tmp_path / "usb.img"
    with open(p, "wb") as f:
        f.truncate(SLOT_BYTES * 110)
    disk = ImageDisk(str(p))
    bank = Bank(disk)
    bank.format_all(quick=True)
    v = bank.volume(7)
    v.add_file("", "A.BIN", BLOCK)
    bank.save_volume(7, v)
    disk.close()
    with BlockSource(p) as src:
        report = scan_bank(src)
        diag = diagnose(src, report)
    assert report.is_bank and report.confidence == "alta"
    assert report.declared_max_block == 100 and report.terminator_slot == 100
    assert report.slots[7].state is SlotState.USED and report.slots[7].report.ok
    assert not diag.by_severity(Severity.CRITICAL, Severity.ERROR)
    vol = FatVolume(src_bytes(p, 7))
    assert vol.read_file(next(e for e in vol.walk() if e.name == "A.BIN")) == BLOCK


def src_bytes(path: Path, slot: int) -> bytes:
    with open(path, "rb") as f:
        f.seek(slot * SLOT_BYTES)
        return f.read(2880 * 512)


@pytest.mark.skipif(not SAMPLE.exists(), reason="sin la muestra real")
def test_repara_el_slot_0_real():
    """Disco dañado de verdad: conserva sus ficheros y pierde lo añadido por Windows."""
    data = src_bytes(SAMPLE, 0)
    before = Volume(data)
    files = {e.name: before.read_file(e) for e in before.entries("") if not e.is_dir and e.size}
    fixed, rep = repair_image(data)
    assert fixed is not None
    after = Volume(fixed)
    names = {e.name for e in after.entries("")}
    assert names == {"EBIAS.BIN", "KALIB.BIN", "KONST.BIN"}
    for name, content in files.items():
        assert after.read_file(after.find(name)) == content
    assert after.label == "KEBA"
    assert bytes(after.img[37:38]) == b"\0"
    assert any("INFO" in p for p in rep.problems)
    assert FatVolume(fixed).check().ok


@pytest.mark.skipif(not SAMPLE.exists(), reason="sin la muestra real")
@pytest.mark.parametrize("slot", [1, 300])
def test_discos_originales_reales_no_se_alteran(slot):
    data = src_bytes(SAMPLE, slot)
    fixed, rep = repair_image(data)
    assert fixed == data
    assert not rep.fixed and not rep.problems
