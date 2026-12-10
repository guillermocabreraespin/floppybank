"""Interfaz: arranque y, sobre todo, barreras de escritura. Se ejecuta sin pantalla."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QDialog, QPushButton  # noqa: E402

from conftest import build_bank, keba_image  # noqa: E402
from floppybank.analysis.bank import SlotState  # noqa: E402
from floppybank.core.errors import DeviceChangedError, SafetyError  # noqa: E402
from floppybank.core.layout import slot_offset  # noqa: E402
from floppybank.gui.app import NAV, MainWindow  # noqa: E402
from floppybank.gui.pages.floppies import describe_image  # noqa: E402
from floppybank.gui.session import ConfirmDialog  # noqa: E402
from floppybank.gui.widgets import hexdump  # noqa: E402
from floppybank.ops import repair as rp  # noqa: E402


@pytest.fixture(autouse=True)
def _estado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.fixture
def window(qtbot):
    w = MainWindow()
    qtbot.addWidget(w)
    w.show()
    yield w
    w.session.close_target()


def open_and_wait(window, qtbot, path: Path) -> None:
    window.open_target(str(path))
    qtbot.waitUntil(lambda: not window.job.busy and window.session.bank is not None, timeout=20000)


def test_arranca_en_solo_lectura_con_todas_las_paginas(window):
    assert window.session.read_only
    assert window.stack.count() == len(NAV) == 8
    assert not window.repair.apply_btn.isEnabled()
    assert not window.clone.restore_btn.isEnabled()


def test_abre_y_muestra_banco(window, qtbot, tmp_path):
    path = build_bank(tmp_path / "b.img")
    open_and_wait(window, qtbot, path)
    assert window.session.bank.is_bank
    assert window.floppies.table.rowCount() == 5
    assert window.devices.grid.limit >= 5
    for i in range(window.stack.count()):
        window.go(i)
        qtbot.wait(10)


def test_abrir_no_modifica_el_objetivo(window, qtbot, tmp_path):
    path = build_bank(tmp_path / "b.img")
    before = path.read_bytes()
    open_and_wait(window, qtbot, path)
    assert path.read_bytes() == before


def test_modo_lectura_bloquea_escritura(window, qtbot, tmp_path):
    path = build_bank(tmp_path / "b.img")
    open_and_wait(window, qtbot, path)
    plan = rp.RepairPlan(str(path), [rp.action_format(window.session.source, 1)])
    with pytest.raises(SafetyError, match="solo lectura"):
        window.session.apply_plan_guarded(plan, window)


def test_cancelar_confirmacion_no_escribe(window, qtbot, tmp_path, monkeypatch):
    path = build_bank(tmp_path / "b.img")
    open_and_wait(window, qtbot, path)
    window.session.set_read_only(False)
    before = path.read_bytes()
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    plan = rp.RepairPlan(str(path), [rp.action_import_image(window.session.source, 1, keba_image(), "a")])
    assert window.session.apply_plan_guarded(plan, window) is None
    assert path.read_bytes() == before


def test_confirmar_escribe_y_reanaliza(window, qtbot, tmp_path, monkeypatch):
    path = build_bank(tmp_path / "b.img")
    open_and_wait(window, qtbot, path)
    window.session.set_read_only(False)
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    image = keba_image()
    plan = rp.RepairPlan(str(path), [rp.action_import_image(window.session.source, 1, image, "a")])
    journal = window.session.apply_plan_guarded(plan, window)
    assert journal is not None
    data = path.read_bytes()
    assert data[slot_offset(1):slot_offset(1) + len(image)] == image
    actions = [e["action"] for e in window.session.audit.entries()]
    assert "repair" in actions


def test_destino_cambiado_desde_la_seleccion(window, qtbot, tmp_path, monkeypatch):
    path = build_bank(tmp_path / "b.img")
    open_and_wait(window, qtbot, path)
    window.session.set_read_only(False)
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    plan = rp.RepairPlan(str(path), [rp.action_format(window.session.source, 1)])
    # El fichero cambia después de seleccionarlo.
    with open(path, "r+b") as f:
        f.seek(5000)
        f.write(b"cambio externo")
    with pytest.raises(DeviceChangedError):
        window.session.apply_plan_guarded(plan, window)


def test_confirmacion_exige_escribir_el_nombre(window, qtbot, tmp_path):
    path = build_bank(tmp_path / "b.img")
    open_and_wait(window, qtbot, path)
    src = window.session.source
    plan = rp.RepairPlan(str(path), [rp.action_format(src, 1)])
    dlg = ConfirmDialog(window.session.target, plan, rp.preview(src, plan), window)
    qtbot.addWidget(dlg)
    assert not dlg.ok.isEnabled()
    dlg.field.setText("otra cosa")
    assert not dlg.ok.isEnabled()
    dlg.field.setText(path.name)
    assert dlg.ok.isEnabled()


def test_imagen_de_solo_lectura_no_se_puede_reparar(window, qtbot, tmp_path, monkeypatch):
    """Una muestra forense protegida no puede alterarse aunque se confirme."""
    if os.geteuid() == 0:
        pytest.skip("root ignora los permisos de fichero")
    path = build_bank(tmp_path / "b.img")
    path.chmod(0o444)
    open_and_wait(window, qtbot, path)
    window.session.set_read_only(False)
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    plan = rp.RepairPlan(str(path), [rp.action_format(window.session.source, 1)])
    before = path.read_bytes()
    with pytest.raises(SafetyError, match="No se puede abrir"):
        window.session.apply_plan_guarded(plan, window)
    assert path.read_bytes() == before


def test_flujo_reparacion_de_la_pagina(window, qtbot, tmp_path):
    path = build_bank(tmp_path / "b.img")
    with open(path, "r+b") as f:
        f.seek(slot_offset(5))
        f.write(bytes(512))  # pierde el terminador
    open_and_wait(window, qtbot, path)
    window.repair._analyze()
    qtbot.waitUntil(lambda: not window.repair.job.busy, timeout=20000)
    assert any(a.kind == "write_terminator" for a in window.repair.plan.actions)
    window.repair._preview()
    assert "No se ha escrito nada" in window.repair.output.toPlainText()
    window.repair._trial()
    qtbot.waitUntil(lambda: not window.repair.job.busy, timeout=30000)
    text = window.repair.output.toPlainText()
    assert "copia temporal" in text and "no ha cambiado nada: sí" in text
    assert window.session.bank.slots[5].state is not SlotState.TERMINATOR


def test_cancelar_trabajo_largo(window, qtbot, tmp_path):
    path = build_bank(tmp_path / "b.img", capacity_slots=40)
    open_and_wait(window, qtbot, path)
    window.reverse._carve()
    window.reverse.job._cancel()
    qtbot.waitUntil(lambda: not window.reverse.job.busy, timeout=20000)


def test_extraccion_no_sale_de_la_carpeta(window, qtbot, tmp_path, monkeypatch):
    """Un directorio corrupto con «..» no debe escribir fuera del destino."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from conftest import put_image

    path = build_bank(tmp_path / "b.img")
    img = bytearray(keba_image())
    # Nombre de directorio «..» en una entrada que no es la estándar: se renombra FILE0 a '..'
    root = 19 * 512
    img[root + 64:root + 75] = b"..         "
    img[root + 64 + 11] = 0x20
    put_image(path, 1, bytes(img))
    open_and_wait(window, qtbot, path)
    dest = tmp_path / "salida"
    dest.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(dest))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    window.floppies.select_slot(1)
    window.floppies._guard(window.floppies._extract)()
    outside = {p for p in tmp_path.iterdir()} - {dest, path, tmp_path / "state"}
    assert not outside


def test_describe_imagen(tmp_path):
    p = tmp_path / "a.dsk"
    p.write_bytes(keba_image())
    text = describe_image(p)
    assert "Pistas (cilindros): 80" in text
    assert "Cabezales: 2" in text
    assert "Sectores/pista: 18" in text
    assert "FAT12" in text


def test_hexdump():
    line = hexdump(b"AB\x00" + bytes(13), 0x10).splitlines()[0]
    assert line.startswith("000000000010")
    assert "41 42 00" in line
    assert line.endswith("AB..............")


def test_botones_de_navegacion(window):
    buttons = window.findChildren(QPushButton, "navButton")
    assert [b.text() for b in buttons] == NAV
