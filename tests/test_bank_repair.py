"""Integración: banco → daño → diagnóstico → reparación → verificación."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from conftest import G1440, build_bank, keba_image, poke, pseudo_random, put_image
from floppybank.analysis.backup import compare_slot, load_backup_tree
from floppybank.analysis.bank import (
    SlotState,
    find_offgrid_boot_sectors,
    parse_meta_sector,
    scan_bank,
    vendor_mount_status,
)
from floppybank.analysis.diagnostics import Severity, diagnose
from floppybank.analysis.structure import RegionKind, carve, device_map, looks_like_directory
from floppybank.core.blockio import BlockSource, Fingerprint
from floppybank.core.errors import FormatError, SafetyError
from floppybank.core.layout import META_SECTOR, SECTOR_SIZE, SLOT_BYTES, slot_offset
from floppybank.fs.fat import FatVolume
from floppybank.fs.fatformat import format_image
from floppybank.ops import repair as rp
from floppybank.ops import slots as so
from floppybank.ops.imaging import (
    BackupManifest,
    compare_sources,
    copy_to_working_image,
    create_backup,
    restore_image,
    verify_backup,
)


def analyze(path: Path, backups=None):
    with BlockSource(path) as src:
        bank = scan_bank(src)
        return bank, diagnose(src, bank, backups)


def codes(diag) -> set[str]:
    return {f.code for f in diag.findings}


def apply_actions(path: Path, tmp: Path, *builders):
    with BlockSource(path) as src:
        fp = Fingerprint.take(src)
        plan = rp.RepairPlan(str(path), [b(src) for b in builders])
    rp.apply_plan(plan, str(path), fp, tmp / "journal")


def test_banco_sano(bank_path):
    bank, diag = analyze(bank_path)
    assert bank.is_bank and bank.confidence == "alta"
    assert bank.declared_max_block == 5
    assert bank.terminator_slot == 5
    assert bank.effective_limit == 5
    assert [s.state for s in bank.slots[:5]] == [SlotState.EMPTY] * 5
    assert bank.slots[0].label == "FLPPY0"
    assert not diag.by_severity(Severity.CRITICAL, Severity.ERROR)


def test_imagen_binaria_cualquiera_no_es_banco(tmp_path):
    p = tmp_path / "x.img"
    p.write_bytes(bytes(SLOT_BYTES * 2))
    bank, diag = analyze(p)
    assert not bank.is_bank
    assert "NOT_A_BANK" in codes(diag)


def test_un_disquete_simple_no_es_un_banco(tmp_path):
    """Una imagen FAT12 de 1,44 MB no debe confundirse con la estructura del dispositivo."""
    p = tmp_path / "f.img"
    p.write_bytes(format_image(G1440, "X"))
    with BlockSource(p) as src:
        bank = scan_bank(src)
    assert bank.capacity_slots == 0
    assert not bank.is_bank


def test_exportar_e_importar_sin_alterar(bank_path, tmp_path):
    image = keba_image()
    with BlockSource(bank_path) as src:
        fp = Fingerprint.take(src)
        plan = rp.RepairPlan(str(bank_path), [rp.action_import_image(src, 2, image, "a.dsk")])
    rp.apply_plan(plan, str(bank_path), fp, tmp_path / "j")
    with BlockSource(bank_path) as src:
        assert src.read(slot_offset(2), len(image)) == image
        bank = scan_bank(src)
    assert bank.slots[2].state is SlotState.USED
    assert bank.slots[2].file_count == 3


def test_importar_escribe_solo_su_slot(bank_path, tmp_path):
    before = bank_path.read_bytes()
    apply_actions(
        bank_path, tmp_path, lambda s: rp.action_import_image(s, 2, keba_image(), "a")
    )
    after = bank_path.read_bytes()
    assert before[: slot_offset(2)] == after[: slot_offset(2)]
    assert before[slot_offset(3) :] == after[slot_offset(3) :]


def test_metadatos_de_slot_cero_conservan_max_block(bank_path, tmp_path):
    apply_actions(bank_path, tmp_path, lambda s: rp.action_import_image(s, 0, keba_image(), "a"))
    bank, _ = analyze(bank_path)
    assert bank.declared_max_block == 5


def test_meta_sector_formato_exacto():
    m = so.build_max_block(so.build_meta_sector(0, when=1_700_000_000), 100)
    when, maxb, tag = parse_meta_sector(m)
    assert tag and maxb == 100
    assert m.startswith(b"UPDATE TIME:")
    assert m[0x50:0x5D] == b"MAX BLOCK:100"
    assert len(when) == len("2026-10-21 12-12-36")


def test_imagen_no_invade_sector_meta(bank_path):
    with BlockSource(bank_path) as src, pytest.raises(FormatError):
        so.plan_write_image(src, 1, keba_image()[:512] + bytes(META_SECTOR * 512))


def test_slot_fuera_de_dispositivo(bank_path):
    with BlockSource(bank_path) as src, pytest.raises(FormatError):
        so.plan_write_image(src, 9999, keba_image())


def test_escritura_de_imagen_sin_bpb_rechazada(bank_path):
    with BlockSource(bank_path) as src, pytest.raises(FormatError):
        so.plan_write_image(src, 1, bytes(1024))


def test_detecta_fat_danada_y_la_repara(bank_path, tmp_path):
    put_image(bank_path, 1, keba_image("b"))
    poke(bank_path, slot_offset(1) + 10 * 512 + 3, b"\xaa\xbb\xcc")  # FAT 2
    bank, diag = analyze(bank_path)
    assert bank.slots[1].state is SlotState.DAMAGED
    finding = next(f for f in diag.findings if f.code == "FAT_DAMAGED")
    assert "sync_fat" in finding.repairs

    with BlockSource(bank_path) as src:
        action = rp.action_sync_fat(src, 1)
    assert "FAT 1" in action.rationale

    apply_actions(bank_path, tmp_path, lambda s: rp.action_sync_fat(s, 1))
    bank, _ = analyze(bank_path)
    assert bank.slots[1].state is SlotState.USED
    assert bank.slots[1].report.ok


def test_elige_la_fat_correcta_aunque_la_danada_sea_la_primera(bank_path, tmp_path):
    img = keba_image("c")
    put_image(bank_path, 1, img)
    poke(bank_path, slot_offset(1) + 1 * 512 + 3, b"\xaa\xbb\xcc")  # FAT 1 dañada
    apply_actions(bank_path, tmp_path, lambda s: rp.action_sync_fat(s, 1))
    with BlockSource(bank_path) as src:
        assert src.read(slot_offset(1), len(img)) == img


def test_no_elige_fat_si_no_hay_evidencia(bank_path):
    """Dos FAT distintas e igual de coherentes: no se adivina."""
    img = bytearray(keba_image("d"))
    img[1 * 512 + 2000] = 0x11  # zona libre en la FAT 1
    img[10 * 512 + 2000] = 0x22
    put_image(bank_path, 1, bytes(img))
    with BlockSource(bank_path) as src, pytest.raises(FormatError, match="igual de coherentes"):
        rp.action_sync_fat(src, 1)


def test_sin_max_block_propuesta_conservadora(bank_path, tmp_path):
    poke(bank_path, slot_offset(0) + META_SECTOR * 512 + 0x50, bytes(16))
    bank, diag = analyze(bank_path)
    assert bank.declared_max_block is None
    assert "NO_MAX_BLOCK" in codes(diag)
    with BlockSource(bank_path) as src:
        plan = rp.propose(src, diag)
        fp = Fingerprint.take(src)
    selected = [a for a in plan.actions if a.selected]
    assert [a.kind for a in selected] == ["set_max_block"]
    rp.apply_plan(plan, str(bank_path), fp, tmp_path / "j")
    bank, _ = analyze(bank_path)
    assert bank.declared_max_block == 5


def test_terminador_perdido(bank_path, tmp_path):
    poke(bank_path, slot_offset(5), bytes(512))
    bank, diag = analyze(bank_path)
    assert bank.terminator_slot is None and "NO_TERMINATOR" in codes(diag)
    with BlockSource(bank_path) as src:
        plan = rp.propose(src, diag)
        fp = Fingerprint.take(src)
    rp.apply_plan(plan, str(bank_path), fp, tmp_path / "j")
    bank, _ = analyze(bank_path)
    assert bank.terminator_slot == 5


def test_terminador_escribe_un_solo_sector(bank_path):
    with BlockSource(bank_path) as src:
        w = so.plan_terminator(src, 5)
    assert len(w) == 1 and len(w[0].data) == 512 and w[0].data[:3] == b"\0\0\0"


def test_terminador_incoherente_con_max_block(bank_path):
    poke(bank_path, slot_offset(5), bytes(512))
    with BlockSource(bank_path) as src:
        w = so.plan_terminator(src, 3)[0]
    poke(bank_path, w.offset, w.data)
    _, diag = analyze(bank_path)
    assert "TERMINATOR_IN_RANGE" in codes(diag)
    assert "TERMINATOR_MISMATCH" in codes(diag)


def test_slot_en_blanco_dentro_de_rango(bank_path):
    poke(bank_path, slot_offset(2), bytes(G1440.size_bytes))
    bank, diag = analyze(bank_path)
    assert bank.slots[2].state is SlotState.BLANK
    f = next(x for x in diag.findings if x.code == "BLANK_IN_RANGE")
    assert f.slot == 2


def test_propuestas_destructivas_nunca_seleccionadas(bank_path):
    poke(bank_path, slot_offset(2), bytes(G1440.size_bytes))
    with BlockSource(bank_path) as src:
        bank = scan_bank(src)
        plan = rp.propose(src, diagnose(src, bank))
    fmt = [a for a in plan.actions if a.kind == "format_slot"]
    assert fmt and not any(a.selected for a in fmt)


def test_datos_desconocidos_en_rango_no_se_formatean_solos(bank_path):
    poke(bank_path, slot_offset(2), b"\x12\x34" * 256)
    bank, diag = analyze(bank_path)
    assert bank.slots[2].state is SlotState.UNKNOWN
    assert "UNKNOWN_SLOT" in codes(diag)


def test_slot_sobrescrito_parcialmente(bank_path):
    img = keba_image("e", sizes=(40000,))
    put_image(bank_path, 1, img)
    poke(bank_path, slot_offset(1) + 19 * 512, b"\xff" * 1024)  # directorio raíz
    bank, diag = analyze(bank_path)
    assert bank.slots[1].state is not SlotState.USED or bank.slots[1].report.lost_clusters
    assert diag.findings


def test_rebuild_boot_desde_fat(bank_path, tmp_path):
    img = keba_image("f")
    put_image(bank_path, 1, img)
    poke(bank_path, slot_offset(1), b"\x00" * 64)  # destruye salto y BPB
    with BlockSource(bank_path) as src:
        action = rp.action_rebuild_boot(src, 1)
    assert "1,44" in action.title
    apply_actions(bank_path, tmp_path, lambda s: rp.action_rebuild_boot(s, 1))
    bank, _ = analyze(bank_path)
    assert bank.slots[1].state is SlotState.USED
    assert bank.slots[1].file_count == 3


def test_copia_desde_huerfano_fuera_de_rango(tmp_path):
    p = build_bank(tmp_path / "b.img", count=3, capacity_slots=10)
    image = keba_image("orig")
    put_image(p, 8, image)
    bank, diag = analyze(p)
    assert [s.index for s in bank.orphans()] == [8]
    assert "ORPHANS" in codes(diag)
    with BlockSource(p) as src:
        fp = Fingerprint.take(src)
        plan = rp.RepairPlan(str(p), [rp.action_restore_from_slot(src, 8, 1, len(image))])
    rp.apply_plan(plan, str(p), fp, tmp_path / "j")
    with BlockSource(p) as src:
        assert src.read(slot_offset(1), len(image)) == image
        assert src.read(slot_offset(8), len(image)) == image


def make_backup_tree(root: Path, slot: int, info: bytes = b" 2" + b" " * 80) -> Path:
    d = root / f"FLOPPY{slot:03d}"
    (d / "1" / "SGM").mkdir(parents=True)
    (d / "INFO").write_bytes(info)
    (d / "1" / "SGM" / "PARAM.BIN").write_bytes(b"P" * 4788)
    (d / "1" / "SGM" / "TEXT.BIN").write_bytes(b"T" * 5533)
    (d / "KEBA").write_bytes(b"")
    return d


def test_respaldo_detecta_y_reconstruye(tmp_path):
    p = build_bank(tmp_path / "b.img", count=5, capacity_slots=10)
    put_image(p, 0, keba_image("sys"))
    root = tmp_path / "copias"
    root.mkdir()
    make_backup_tree(root, 3)
    disks = load_backup_tree(root)
    bank, diag = analyze(p, disks)
    assert any(f.code == "BACKUP_DIFFERS" and f.slot == 3 for f in diag.findings)

    with BlockSource(p) as src:
        plan = rp.propose(src, diag, disks)
        fp = Fingerprint.take(src)
    action = next(a for a in plan.actions if a.kind == "restore_from_backup" and a.slot == 3)
    assert not action.selected, "una sustitución nunca se selecciona sola"
    for a in plan.actions:
        a.selected = a is action
    rp.apply_plan(plan, str(p), fp, tmp_path / "j")

    with BlockSource(p) as src:
        bank = scan_bank(src)
        vol = FatVolume(src.read(slot_offset(3), G1440.size_bytes))
        cmp = compare_slot(bank.slots[3], vol, disks[3])
    assert cmp.matches, cmp
    rep = vol.check()
    assert rep.ok, rep.issues
    entries = {e.path: e for e in rep.entries}
    assert entries["INFO"].attr == 0x03
    assert "KEBA" not in entries, "el KEBA vacío no se copia como fichero"
    label = next(e for e in rep.entries if e.is_volume)
    assert label.raw_name.startswith(b"KEBA\0")
    assert entries["1/SGM/PARAM.BIN"].attr == 0


def test_perfil_keba_detecta_rasgos_de_reconstruccion(tmp_path, bank_path):
    from floppybank.fs.fatformat import Fat12Builder, TreeNode

    b = Fat12Builder(G1440)
    b.add_volume_label(b"FLPPY1")
    b.add_node(TreeNode(name="KEBA", data=b""))
    b.add_node(TreeNode(name="EBIAS.BIN", data=b"x" * 100))
    put_image(bank_path, 1, b.finish())
    _, diag = analyze(bank_path)
    found = {f.code for f in diag.findings if f.slot == 1}
    assert {"KEBA_NO_INFO", "KEBA_LABEL_AS_FILE", "KEBA_NO_LABEL"} <= found
    no_info = next(f for f in diag.findings if f.code == "KEBA_NO_INFO")
    assert no_info.hypothesis, "lo que exige la máquina es una hipótesis hasta probarlo"


def test_conflicto_dos_sustituciones_mismo_slot(bank_path):
    with BlockSource(bank_path) as src:
        plan = rp.RepairPlan(
            str(bank_path),
            [
                rp.action_import_image(src, 1, keba_image("a"), "a"),
                rp.action_format(src, 1),
            ],
        )
    with pytest.raises(SafetyError, match="Elija solo una"):
        plan.selected_writes()


def test_plan_vacio_no_escribe(bank_path, tmp_path):
    with BlockSource(bank_path) as src:
        fp = Fingerprint.take(src)
    with pytest.raises(SafetyError):
        rp.apply_plan(rp.RepairPlan(str(bank_path)), str(bank_path), fp, tmp_path / "j")


def test_previsualizacion_no_escribe_y_cuantifica(bank_path):
    before = hashlib.sha256(bank_path.read_bytes()).hexdigest()
    with BlockSource(bank_path) as src:
        plan = rp.RepairPlan(str(bank_path), [rp.action_clear_dirty(src, 0)])
        poke(bank_path, 0x25, b"\x01")
        with BlockSource(bank_path) as s2:
            plan = rp.RepairPlan(str(bank_path), [rp.action_clear_dirty(s2, 0)])
            pv = rp.preview(s2, plan)
    assert pv[0].changed_bytes == 1
    assert pv[0].changed_sectors == 1
    assert pv[0].first_changes[0][0] == 0x25
    poke(bank_path, 0x25, b"\x00")
    assert hashlib.sha256(bank_path.read_bytes()).hexdigest() == before


def test_ensayo_en_copia_no_toca_el_original(bank_path, tmp_path):
    before = hashlib.sha256(bank_path.read_bytes()).hexdigest()
    work = copy_to_working_image(bank_path, tmp_path / "w.img")
    with BlockSource(work) as src:
        plan = rp.RepairPlan(str(work), [rp.action_import_image(src, 2, keba_image(), "a")])
    res = rp.trial_on_copy(work, plan, tmp_path / "j")
    assert res.untouched_ok
    assert res.ok
    assert hashlib.sha256(bank_path.read_bytes()).hexdigest() == before


def test_copia_y_restauracion_exactas(bank_path, tmp_path):
    copy = tmp_path / "copia.img"
    with BlockSource(bank_path) as src:
        m = create_backup(src, copy)
    assert m.sha256 == hashlib.sha256(bank_path.read_bytes()).hexdigest()
    assert verify_backup(copy)
    # Copia dispersa: ocupa menos que su tamaño lógico.
    assert copy.stat().st_blocks * 512 < copy.stat().st_size

    original = bank_path.read_bytes()
    poke(bank_path, slot_offset(1), b"\xab" * 512)
    with BlockSource(bank_path) as src:
        fp = Fingerprint.take(src)
    restore_image(copy, str(bank_path), fp, m.sha256, tmp_path / "j")
    assert bank_path.read_bytes() == original


def test_copia_manipulada_se_detecta(bank_path, tmp_path):
    copy = tmp_path / "c.img"
    with BlockSource(bank_path) as src:
        create_backup(src, copy)
    poke(copy, 1000, b"\x99")
    assert not verify_backup(copy)


def test_copia_nunca_sobrescribe(bank_path, tmp_path):
    copy = tmp_path / "c.img"
    copy.write_bytes(b"x")
    with BlockSource(bank_path) as src, pytest.raises(SafetyError):
        create_backup(src, copy)
    assert copy.read_bytes() == b"x"


def test_restauracion_que_no_cabe(bank_path, tmp_path):
    big = tmp_path / "big.img"
    big.write_bytes(bytes(bank_path.stat().st_size + 512))
    with BlockSource(bank_path) as src:
        fp = Fingerprint.take(src)
    with pytest.raises(SafetyError):
        restore_image(big, str(bank_path), fp, None, tmp_path / "j")


def test_manifiesto_ida_y_vuelta(tmp_path):
    p = tmp_path / "a.img"
    p.write_bytes(b"x")
    BackupManifest("o", 1, "abc", "t").save(p)
    assert BackupManifest.load(p).sha256 == "abc"


def test_comparar_detecta_slot(bank_path, tmp_path):
    other = tmp_path / "o.img"
    other.write_bytes(bank_path.read_bytes())
    poke(other, slot_offset(3) + 777, b"\x77")
    with BlockSource(bank_path) as a, BlockSource(other) as b:
        d = compare_sources(a, b)
    assert not d.identical
    assert d.differing_slots == [3]
    assert d.differing_bytes_estimate == 1


def test_detecta_imagen_desplazada(bank_path):
    boot = format_image(G1440, "X")[:512]
    lba = 12345
    poke(bank_path, lba * 512, boot)
    with BlockSource(bank_path) as src:
        hits = find_offgrid_boot_sectors(src)
    assert (lba, lba % 0xC00) in hits


def test_mapa_cubre_slot_sin_solapes(bank_path):
    with BlockSource(bank_path) as src:
        bank = scan_bank(src)
    regions = [r for r in device_map(bank) if r.slot == 1]
    kinds = {r.kind for r in regions}
    assert {RegionKind.BOOT, RegionKind.FAT, RegionKind.ROOT, RegionKind.META} <= kinds
    regions.sort(key=lambda r: r.start)
    for a, b in zip(regions, regions[1:]):
        assert a.end <= b.start
    assert regions[-1].start == slot_offset(1) + 0xBFF * 512


def test_carve_encuentra_boot_y_directorio(bank_path):
    img = keba_image("z")
    put_image(bank_path, 1, img)
    with BlockSource(bank_path) as src:
        hits = carve(src, slot_offset(1), SLOT_BYTES)
    assert any(h.kind == "Boot FAT" and h.offset == slot_offset(1) for h in hits)
    assert looks_like_directory(img[19 * 512 + 32 : 19 * 512 + 32 + 512])


def test_vendor_status_replica_gestor():
    img = format_image(G1440, "X")
    assert vendor_mount_status(img[:512]) == 0
    zero = bytearray(img[:512])
    zero[0x0D] = 0
    assert vendor_mount_status(bytes(zero)) == 0x11
    mbr = bytearray(512)
    mbr[0x1BE] = 0x7F
    assert vendor_mount_status(bytes(mbr)) == 0x14


def test_renombrar_cambia_bpb_y_directorio(bank_path, tmp_path):
    apply_actions(bank_path, tmp_path, lambda s: rp.action_relabel(s, 1, "PIEZA7"))
    bank, _ = analyze(bank_path)
    assert bank.slots[1].label == "PIEZA7"
    assert bank.slots[1].bpb.volume_label == b"PIEZA7     "


def test_cola_del_dispositivo_sin_slot_completo(tmp_path):
    p = build_bank(tmp_path / "b.img", count=3, capacity_slots=6)
    with open(p, "ab") as f:
        f.write(bytes(4096))
    with BlockSource(p) as src:
        bank = scan_bank(src)
    assert bank.capacity_slots == 6
    assert any(r.kind is RegionKind.OUTSIDE for r in device_map(bank))


def test_escaneo_cancelable(bank_path):
    from floppybank.core.blockio import CancelToken
    from floppybank.core.errors import Cancelled

    token = CancelToken()
    token.cancel()
    with BlockSource(bank_path) as src, pytest.raises(Cancelled):
        scan_bank(src, cancel=token)


def test_sector_constante():
    assert SECTOR_SIZE == 512 and SLOT_BYTES == 0xC00 * 512


def test_restauracion_cancelada_revierte_todo(bank_path, tmp_path):
    """Cancelar a medias no debe dejar el destino mezclado con la imagen."""
    from floppybank.core.blockio import CancelToken
    from floppybank.core.errors import Cancelled

    other = tmp_path / "otra.img"
    other.write_bytes(pseudo_random("r", bank_path.stat().st_size))
    original = bank_path.read_bytes()
    token = CancelToken()

    def progress(done, total):
        if done >= 3 * 1024 * 1024:
            token.cancel()

    with BlockSource(bank_path) as src:
        fp = Fingerprint.take(src)
    with pytest.raises(Cancelled):
        restore_image(other, str(bank_path), fp, None, tmp_path / "j", cancel=token, progress=progress)
    assert bank_path.read_bytes() == original


def test_detecta_discos_de_otra_maquina(bank_path):
    from floppybank.fs.fatformat import Fat12Builder, TreeNode

    def disk(control: bytes, machine: bytes) -> bytes:
        info = b" 1".ljust(42) + control.ljust(20) + machine.rjust(20)
        b = Fat12Builder(G1440)
        b.add_node(TreeNode(name="INFO", data=info, attr=0x03))
        return b.finish()

    put_image(bank_path, 1, disk(b"CC90", b"24449"))
    put_image(bank_path, 2, disk(b"EC88", b"28055"))
    _, diag = analyze(bank_path)
    f = next(x for x in diag.findings if x.code == "MIXED_MACHINES")
    assert "CC90/24449" in f.message and "EC88/28055" in f.message


def test_manifiesto_de_adquisicion_forense(tmp_path):
    import json

    p = tmp_path / "a.img"
    p.write_bytes(b"x")
    (tmp_path / "a.img.json").write_text(json.dumps({
        "device": "/dev/sdb", "serial": "S", "size_bytes": 1, "sha256": hashlib.sha256(b"x").hexdigest(),
        "bad_regions": [{"offset": 0, "length": 512, "error": "e"}], "acquired_at": "t", "vendor": "V",
    }))
    m = BackupManifest.load(p)
    assert (m.size, m.source, m.serial) == (1, "/dev/sdb", "S")
    assert m.bad_regions == [(0, 512)]
    assert verify_backup(p)
