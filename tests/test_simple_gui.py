"""La ventana real, sobre un USB simulado. Requiere pantalla; no se llega a mostrar."""
from __future__ import annotations

import gc
import os
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")

from fbsimple import app as appmod  # noqa: E402
from fbsimple.app import App, FormatDialog, RepairDialog, safe_name  # noqa: E402
from fbsimple.bank import EMPTY, SLOT_BYTES, USED, Bank, ImageDisk  # noqa: E402
from fbsimple.device import Device  # noqa: E402


@pytest.fixture
def window(tmp_path, monkeypatch):
    if not os.environ.get("DISPLAY"):
        pytest.skip("sin pantalla")
    monkeypatch.setattr(appmod, "DATA_DIR", str(tmp_path / "datos"))
    monkeypatch.setattr(appmod, "list_devices", lambda: [])
    answers = {"yes": True}
    box = appmod.messagebox
    monkeypatch.setattr(box, "showinfo", lambda *a, **k: answers.setdefault("info", []).append(a))
    monkeypatch.setattr(box, "showerror", lambda *a, **k: answers.setdefault("errors", []).append(a))
    monkeypatch.setattr(box, "askyesno", lambda *a, **k: answers["yes"])
    # Una ventana anterior debe liberarse aquí: desde el hilo de trabajo se bloquearía.
    gc.collect()
    w = App()
    w.withdraw()
    w.answers = answers
    p = tmp_path / "usb.img"
    with open(p, "wb") as f:
        f.truncate(SLOT_BYTES * 104)
    d = ImageDisk(str(p))
    Bank(d).format_all(5, quick=True)
    d.close()
    w.close_disk()
    w._use_disk(ImageDisk(str(p)))
    settle(w)
    yield w
    w._quit()
    del w
    gc.collect()


def settle(w):
    import time

    limit = time.time() + 20
    while time.time() < limit:
        w.update()
        if not w.busy and w.jobs.empty():
            return
        time.sleep(0.01)
    raise AssertionError("trabajo sin terminar")


def pc_file(tmp_path: Path, name: str, data: bytes = b"datos" * 500) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def go(w, slot):
    w.slot_tree.selection_set(str(slot))
    w.update()
    w._slot_selected()


def test_muestra_las_posiciones(window):
    assert len(window.slot_tree.get_children()) == 5
    assert window.slot_tree.item("3")["values"][1] == "FLPPY3"
    assert window.slots[3].state == EMPTY


def test_formatear_100_desde_la_ventana(window):
    window.start_format(100, "1440", True, True)
    settle(window)
    window.update()
    settle(window)
    assert len(window.slot_tree.get_children()) == 100
    copies = os.listdir(window.bank.backup_dir)
    assert any(c.startswith("antes-de-formatear") for c in copies)


def test_flujo_de_ficheros_completo(window, tmp_path):
    go(window, 1)
    window._add_paths([pc_file(tmp_path, "a.bin"), pc_file(tmp_path, "b.bin", b"x" * 3000)])
    assert sorted(window.file_tree.get_children()) == ["A.BIN", "B.BIN"]
    assert window.slots[1].state == USED

    # Copiar a otra posición
    window.file_tree.selection_set("A.BIN")
    window.copy()
    go(window, 2)
    window.paste()
    assert "A.BIN" in window.file_tree.get_children()
    assert not window.answers.get("errors")
    go(window, 1)
    assert "A.BIN" in window.file_tree.get_children()

    # Mover a otra posición: desaparece del origen
    window.file_tree.selection_set("B.BIN")
    window.cut()
    go(window, 3)
    window.paste()
    assert "B.BIN" in window.file_tree.get_children()
    go(window, 1)
    assert "B.BIN" not in window.file_tree.get_children()

    # Carpeta, mover dentro, entrar y salir
    window._new_folder("SGM")
    window.file_tree.selection_set("A.BIN")
    window.cut()
    window.folder = "SGM"
    window.show_files()
    window.paste()
    assert "A.BIN" in window.file_tree.get_children() and ".." in window.file_tree.get_children()
    window.file_tree.selection_set("..")
    window._open_row()
    assert window.folder == ""

    # Renombrar y borrar
    window._rename("SGM", "PIEZA")
    assert "PIEZA" in window.file_tree.get_children()
    window._delete(["PIEZA"])
    assert window.file_tree.get_children() == ()
    assert not window.answers.get("errors")


def test_copiar_sobre_si_mismo_avisa(window, tmp_path):
    go(window, 1)
    window._add_paths([pc_file(tmp_path, "a.bin")])
    window.file_tree.selection_set("A.BIN")
    window.copy()
    window.paste()
    assert window.answers["errors"]


def test_disquete_danado_no_se_puede_editar(window, tmp_path):
    go(window, 1)
    window._add_paths([pc_file(tmp_path, "a.bin")])
    window.disk.write(SLOT_BYTES + 10 * 512, b"\xaa" * 512)
    window.guarded(window._new_folder, "X")
    assert "Reparar" in str(window.answers["errors"][-1])
    window._repair_slot()
    settle(window)
    go(window, 1)
    window._new_folder("X")
    assert "X" in window.file_tree.get_children()


def test_importar_y_exportar_exacto(window, tmp_path):
    from conftest import keba_image

    image = keba_image("z")
    src = tmp_path / "disco.dsk"
    src.write_bytes(image)
    go(window, 2)
    window._import(str(src))
    settle(window)
    out = tmp_path / "out.img"
    go(window, 2)
    window._export(str(out))
    assert out.read_bytes() == image


def test_importar_algo_que_no_es_disquete(window, tmp_path):
    bad = tmp_path / "cpc.dsk"
    bad.write_bytes(b"MV - CPCEMU" + bytes(2000))
    go(window, 2)
    window.guarded(window._import, str(bad))
    assert window.answers["errors"]


def test_formatear_usb_real_exige_borrar(window, monkeypatch):
    window.disk.is_physical = True
    called = []
    monkeypatch.setattr(window, "start_format", lambda *a: called.append(a))
    dlg = FormatDialog(window)
    dlg._go()
    assert not called
    assert "BORRAR" in str(window.answers["errors"][-1])
    dlg.confirm.set("BORRAR")
    dlg._go()
    assert called[0][:2] == (100, "1440")
    window.disk.is_physical = False


def test_dialogo_reparar_sin_danos(window):
    dlg = RepairDialog(window, [], {})
    dlg.destroy()


def test_reparar_usb(window, tmp_path):
    go(window, 1)
    window._add_paths([pc_file(tmp_path, "a.bin")])
    window.disk.write(SLOT_BYTES + 10 * 512, b"\xaa" * 512)
    window.repair_usb()
    settle(window)
    dialogs = [c for c in window.winfo_children() if isinstance(c, RepairDialog)]
    assert dialogs and list(dialogs[0].reports) == [1]
    dialogs[0]._go()
    settle(window)
    settle(window)
    assert window.bank.plan_repair() == {}


def test_usb_desconectado_se_cierra(window, monkeypatch):
    d = Device("/dev/sdq", "USB", SLOT_BYTES * 104, "S")
    window.disk.is_physical = True
    window.disk.device = d
    window.devices = [d]
    monkeypatch.setattr(appmod, "list_devices", lambda: [])
    window.refresh_devices()
    assert window.disk is None
    assert window.slot_tree.get_children() == ()


def test_nombre_seguro():
    assert safe_name('../..\\x:y') == "_.._x_y"
    assert safe_name("...") == "sin_nombre"
    assert safe_name("PARAM.BIN") == "PARAM.BIN"
