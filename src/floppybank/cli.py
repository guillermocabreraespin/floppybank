"""Interfaz de línea de órdenes. Por defecto todo es de solo lectura."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .analysis.backup import load_backup_tree
from .analysis.bank import BankReport, SlotState, scan_bank
from .analysis.diagnostics import Severity, diagnose
from .analysis.structure import carve, device_map
from .core.audit import AuditLog, default_dir, setup_logging
from .core.blockio import BlockSource, Fingerprint
from .core.devices import assert_writable_target, get_device, list_devices, open_device
from .core.errors import FloppyBankError, SafetyError
from .core.layout import GEOMETRY_BY_KEY, SECTOR_SIZE, slot_offset
from .formats.imagefile import (
    ImageKind,
    compare_bytes,
    inspect_image,
    load_raw,
    pad_to_geometry,
    raw_to_imd,
    raw_to_vhd,
)
from .fs.fat import FatVolume, parse_bpb
from .fs.fatformat import format_image
from .ops import repair as rp
from .ops.imaging import compare_sources, copy_to_working_image, create_backup, verify_backup


def _open_source(path: str) -> BlockSource:
    if path.startswith("/dev/"):
        return BlockSource(path, fd=open_device(path, write=False))
    return BlockSource(path)


def cmd_devices(a: argparse.Namespace) -> int:
    devs = list_devices(include_non_usb=a.all)
    for d in devs:
        print(d.display)
        print(f"   FS {d.fstype or '-'} etiqueta {d.label or '-'} tabla {d.table_type or 'ninguna'} "
              f"montado {d.mountpoints or 'no'} legible {'sí' if d.readable else 'no (UDisks2)'}")
        if d.readable:
            with BlockSource(d.path) as src:
                bank = scan_bank(src, deep=False, max_slots=3)
                print(f"   Banco: {'sí' if bank.is_bank else 'no'} (confianza {bank.confidence})")
    if not devs:
        print("No se han encontrado unidades USB")
    return 0


def _print_slots(bank: BankReport, all_slots: bool) -> None:
    print(f"{'Slot':>5} {'Estado':11} {'Rango':5} {'Etiqueta':12} {'Fich.':>5} {'Bytes':>9} {'Geometría':18} Actualizado")
    for s in bank.slots:
        interesting = s.in_range or s.state in (SlotState.USED, SlotState.DAMAGED, SlotState.TERMINATOR)
        if not all_slots and not interesting:
            continue
        print(f"{s.index:5d} {s.state.value:11} {'sí' if s.in_range else 'no':5} {s.label[:12]:12} "
              f"{s.file_count:5d} {s.bytes_used:9d} {(s.geometry.name if s.geometry else '-'):18} {s.update_time}")


def cmd_analyze(a: argparse.Namespace) -> int:
    with _open_source(a.target) as src:
        bank = scan_bank(src, max_slots=a.max_slots)
        backups = load_backup_tree(Path(a.backup)) if a.backup else None
        diag = diagnose(src, bank, backups)
        if a.json:
            print(json.dumps(diag.to_dict(), indent=2, ensure_ascii=False, default=str))
            return 0
        print(f"Origen: {src.path}  {src.size} B  capacidad {bank.capacity_slots} slots")
        print(f"Banco reconocido: {'sí' if bank.is_bank else 'no'} (confianza {bank.confidence})")
        for e in bank.evidence:
            print(f"  · {e}")
        print(f"MAX BLOCK: {bank.declared_max_block}  límite efectivo: {bank.effective_limit}  "
              f"terminador: {bank.terminator_slot}")
        _print_slots(bank, a.all_slots)
        print("\nHallazgos:")
        order = [Severity.CRITICAL, Severity.ERROR, Severity.WARNING, Severity.INFO]
        for sev in order:
            for f in diag.findings:
                if f.severity is sev:
                    tag = " [hipótesis]" if f.hypothesis else ""
                    print(f"  [{f.severity.value}]{tag} {f.message}")
        return 1 if diag.by_severity(Severity.CRITICAL, Severity.ERROR) else 0


def cmd_files(a: argparse.Namespace) -> int:
    with _open_source(a.target) as src:
        base = slot_offset(a.slot)
        bpb = parse_bpb(src.read(base, SECTOR_SIZE))
        if bpb is None:
            raise FloppyBankError(f"El slot {a.slot} no tiene BPB")
        vol = FatVolume(src.read(base, bpb.total_sectors * bpb.bytes_per_sector), bpb)
        for e in vol.walk():
            flag = "D" if e.deleted else " "
            print(f"{flag} {e.attr:02x} {e.size:8d} {e.timestamp:19} {e.path}")
    return 0


def cmd_export(a: argparse.Namespace) -> int:
    out = Path(a.output)
    if out.exists():
        raise SafetyError(f"{out} ya existe")
    with _open_source(a.target) as src:
        base = slot_offset(a.slot)
        bpb = parse_bpb(src.read(base, SECTOR_SIZE))
        if bpb is None:
            raise FloppyBankError(f"El slot {a.slot} no tiene BPB; use --raw para volcarlo")
        size = bpb.total_sectors * bpb.bytes_per_sector
        out.write_bytes(src.read(base, size))
        print(f"Exportados {size} B a {out}")
    AuditLog().record("export", a.target, slot=a.slot, output=str(out))
    return 0


def cmd_inspect(a: argparse.Namespace) -> int:
    info = inspect_image(a.image)
    print(f"Formato: {info.kind.value}\nTamaño: {info.file_size} B (lógico {info.logical_size} B)")
    if info.geometry:
        g = info.geometry
        print(f"Geometría: {g.name}: {g.cylinders} cil. × {g.heads} cab. × {g.sectors_per_track} sec.")
    print(f"Sistema de ficheros: {info.fs_type}")
    if info.bpb:
        print(f"OEM: {info.bpb.oem!r}  etiqueta BPB: {info.bpb.volume_label!r}")
        if info.logical_size >= info.bpb.total_sectors * info.bpb.bytes_per_sector:
            rep = FatVolume(load_raw(a.image)).check()
            print(f"Comprobación FAT: {'correcta' if rep.ok else 'con errores'}; "
                  f"usados {rep.used_clusters}, libres {rep.free_clusters}, perdidos {rep.lost_clusters}")
            for i in rep.issues:
                print(f"  [{i.severity}] {i.message}")
    for n in info.notes:
        print(f"Nota: {n}")
    return 0


def cmd_convert(a: argparse.Namespace) -> int:
    raw = load_raw(a.input)
    out = Path(a.output)
    if out.exists():
        raise SafetyError(f"{out} ya existe")
    geo = GEOMETRY_BY_KEY.get(a.geometry) if a.geometry else inspect_image(a.input).geometry
    suffix = out.suffix.lower()
    if suffix == ".imd":
        if geo is None:
            raise FloppyBankError("IMD necesita una geometría conocida; indíquela con --geometry")
        out.write_bytes(raw_to_imd(pad_to_geometry(raw, geo), geo))
    elif suffix == ".vhd":
        out.write_bytes(raw_to_vhd(raw, geo))
    else:
        out.write_bytes(pad_to_geometry(raw, geo) if geo else raw)
    print(f"Escrito {out}")
    return 0


def cmd_create(a: argparse.Namespace) -> int:
    out = Path(a.output)
    if out.exists():
        raise SafetyError(f"{out} ya existe")
    out.write_bytes(format_image(GEOMETRY_BY_KEY[a.geometry], a.label or "", fill=0xF6))
    print(f"Creado {out}")
    return 0


def cmd_compare(a: argparse.Namespace) -> int:
    with _open_source(a.a) as sa, _open_source(a.b) as sb:
        if sa.size <= 4 * 1024 * 1024 and sb.size <= 4 * 1024 * 1024:
            diffs, sample = compare_bytes(sa.read(0, sa.size), sb.read(0, sb.size))
            print(f"{diffs} bytes distintos")
            for off, x, y in sample[: a.show]:
                print(f"  {off:#010x}: {x:02x} != {y:02x}")
            return 0 if not diffs else 1
        d = compare_sources(sa, sb)
        print(f"Tamaños {d.size_a} / {d.size_b}; ~{d.differing_bytes_estimate} bytes distintos")
        print(f"Slots con diferencias: {d.differing_slots[:60]}")
        for start, end in d.differing_regions[: a.show]:
            print(f"  {start:#012x} - {end:#012x}")
        return 0 if d.identical else 1


def cmd_backup(a: argparse.Namespace) -> int:
    with _open_source(a.source) as src:
        serial = ""
        if src.is_block_device:
            serial = get_device(a.source).serial
        m = create_backup(src, Path(a.output), serial=serial, audit=AuditLog(),
                          progress=lambda d, t: _bar(d, t))
    print(f"\nSHA-256: {m.sha256}\nRegiones ilegibles: {len(m.bad_regions)}")
    return 0


def _bar(done: int, total: int) -> None:
    if done == total or done % (64 * 1024 * 1024) == 0:
        print(f"\r{100 * done / total:6.2f}%", end="", flush=True)


def cmd_verify_backup(a: argparse.Namespace) -> int:
    ok = verify_backup(Path(a.image))
    print("Copia correcta" if ok else "LA COPIA NO COINCIDE CON SU MANIFIESTO")
    return 0 if ok else 1


def cmd_workcopy(a: argparse.Namespace) -> int:
    copy_to_working_image(Path(a.image), Path(a.output))
    print(f"Copia de trabajo: {a.output}")
    return 0


def cmd_carve(a: argparse.Namespace) -> int:
    with _open_source(a.target) as src:
        hits = carve(src, include_signatures=a.signatures)
    for h in hits[: a.limit]:
        print(f"{h.offset:#012x}  slot {h.slot:5d}  {h.kind:24} {h.detail}")
    print(f"{len(hits)} coincidencias")
    return 0


def cmd_map(a: argparse.Namespace) -> int:
    with _open_source(a.target) as src:
        bank = scan_bank(src, max_slots=a.max_slots)
        for r in device_map(bank):
            print(f"{r.start:#012x} {r.length:9d} slot {r.slot!s:>5} {r.kind.value:18} {r.label}")
    return 0


def cmd_repair_plan(a: argparse.Namespace) -> int:
    """Muestra el plan propuesto sobre el objetivo. No escribe nada."""
    with _open_source(a.target) as src:
        bank = scan_bank(src)
        backups = load_backup_tree(Path(a.backup)) if a.backup else None
        diag = diagnose(src, bank, backups)
        plan = rp.propose(src, diag, backups)
        for i, act in enumerate(plan.actions):
            mark = "x" if act.selected else " "
            print(f"[{mark}] {i:3d} {act.title}  ({act.bytes_affected} B)")
            print(f"       {act.rationale}")
            if act.destructive_note:
                print(f"       ATENCIÓN: {act.destructive_note}")
        for w in plan.warnings:
            print(f"Aviso: {w}")
        if a.report:
            rp.write_report(diag, plan, Path(a.report))
            print(f"Informe: {a.report}")
    return 0


def cmd_restore_slot(a: argparse.Namespace) -> int:
    """Aplica en una imagen la copia de un slot sobre otro, o una imagen sobre un slot."""
    target = Path(a.target)
    if str(a.target).startswith("/dev/"):
        raise SafetyError("Esta orden solo trabaja con imágenes; use --device-apply para el USB")
    with BlockSource(target) as src:
        fp = Fingerprint.take(src)
        bank = scan_bank(src, deep=False, max_slots=max(a.slot, a.from_slot or 0) + 1)
        if a.from_slot is not None:
            bpb = bank.slots[a.from_slot].bpb
            if bpb is None:
                raise FloppyBankError(f"El slot {a.from_slot} no tiene BPB")
            action = rp.action_restore_from_slot(
                src, a.from_slot, a.slot, bpb.total_sectors * bpb.bytes_per_sector
            )
        else:
            action = rp.action_import_image(src, a.slot, load_raw(a.image), Path(a.image).name)
        plan = rp.RepairPlan(str(target), [action])
        prev = rp.preview(src, plan)
    for p in prev:
        print(f"{p.offset:#012x} {p.length:8d} B  cambian {p.changed_bytes} B en "
              f"{p.changed_sectors} sectores — {p.description}")
    if a.dry_run:
        print("Simulación: no se ha escrito nada")
        return 0
    journal = rp.apply_plan(plan, str(target), fp, default_dir() / "journals", audit=AuditLog())
    print(f"Aplicado. Diario de deshacer: {journal}")
    return 0


def cmd_repair(a: argparse.Namespace) -> int:
    """Aplica en una imagen las reparaciones elegidas por número de `plan`."""
    target = Path(a.target)
    if str(a.target).startswith("/dev/"):
        raise SafetyError("Esta orden solo trabaja con imágenes; prepare la imagen y use device-apply")
    backups = load_backup_tree(Path(a.backup)) if a.backup else None
    with BlockSource(target) as src:
        fp = Fingerprint.take(src)
        bank = scan_bank(src)
        diag = diagnose(src, bank, backups)
        plan = rp.propose(src, diag, backups)
        chosen = {int(x) for x in a.select.split(",")} if a.select else None
        for i, act in enumerate(plan.actions):
            if chosen is not None:
                act.selected = i in chosen
        for act in plan.actions:
            if act.selected:
                print(f"· {act.title}")
        for p in rp.preview(src, plan):
            print(f"  {p.offset:#012x} {p.length:8d} B  cambian {p.changed_sectors} sectores — {p.description}")
    if a.dry_run:
        print("Simulación: no se ha escrito nada")
        return 0
    journal = rp.apply_plan(plan, str(target), fp, default_dir() / "journals", audit=AuditLog())
    print(f"Aplicado y verificado. Diario de deshacer: {journal}")
    return 0


def cmd_device_apply(a: argparse.Namespace) -> int:
    """Escribe una imagen preparada en un USB, tras verificar todas las protecciones."""
    dev = get_device(a.device)
    assert_writable_target(dev, a.serial, a.size)
    with _open_source(a.device) as src:
        fp = Fingerprint.take(src, dev.serial)
    if not verify_backup(Path(a.backup)):
        raise SafetyError("La copia de seguridad no coincide con su manifiesto")
    backup_sha = json.loads(Path(a.backup + ".json").read_text())["sha256"]
    answer = input(f"Se va a escribir {a.image} en {dev.display}.\nEscriba la serie para confirmar: ")
    if answer.strip() != dev.serial:
        print("Cancelado")
        return 2
    from .ops.imaging import restore_image

    fd = open_device(a.device, write=True)
    written = restore_image(
        Path(a.image), a.device, fp, backup_sha, default_dir() / "journals",
        allow_block_device=True, fd=fd, audit=AuditLog(), progress=_bar,
    )
    print(f"\nEscritos {written} B y verificados")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="floppybank", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("devices", help="Lista unidades USB")
    s.add_argument("--all", action="store_true", help="Incluye discos no USB")
    s.set_defaults(fn=cmd_devices)

    s = sub.add_parser("analyze", help="Analiza un dispositivo o imagen")
    s.add_argument("target")
    s.add_argument("--backup", help="Directorio con copias FLOPPYnnn")
    s.add_argument("--json", action="store_true")
    s.add_argument("--all-slots", action="store_true")
    s.add_argument("--max-slots", type=int)
    s.set_defaults(fn=cmd_analyze)

    s = sub.add_parser("files", help="Lista los ficheros de un slot")
    s.add_argument("target")
    s.add_argument("slot", type=int)
    s.set_defaults(fn=cmd_files)

    s = sub.add_parser("export", help="Exporta un slot como imagen")
    s.add_argument("target")
    s.add_argument("slot", type=int)
    s.add_argument("output")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("inspect", help="Identifica un fichero de imagen")
    s.add_argument("image")
    s.set_defaults(fn=cmd_inspect)

    s = sub.add_parser("convert", help="Convierte entre formatos fiables")
    s.add_argument("input")
    s.add_argument("output")
    s.add_argument("--geometry", choices=sorted(GEOMETRY_BY_KEY))
    s.set_defaults(fn=cmd_convert)

    s = sub.add_parser("create", help="Crea una imagen vacía")
    s.add_argument("output")
    s.add_argument("--geometry", default="1440", choices=sorted(GEOMETRY_BY_KEY))
    s.add_argument("--label", default="")
    s.set_defaults(fn=cmd_create)

    s = sub.add_parser("compare", help="Compara dos imágenes o dispositivos")
    s.add_argument("a")
    s.add_argument("b")
    s.add_argument("--show", type=int, default=40)
    s.set_defaults(fn=cmd_compare)

    s = sub.add_parser("backup", help="Copia completa verificada")
    s.add_argument("source")
    s.add_argument("output")
    s.set_defaults(fn=cmd_backup)

    s = sub.add_parser("verify-backup", help="Comprueba una copia con su manifiesto")
    s.add_argument("image")
    s.set_defaults(fn=cmd_verify_backup)

    s = sub.add_parser("workcopy", help="Crea una copia de trabajo escribible")
    s.add_argument("image")
    s.add_argument("output")
    s.set_defaults(fn=cmd_workcopy)

    s = sub.add_parser("carve", help="Busca estructuras en los sectores")
    s.add_argument("target")
    s.add_argument("--signatures", action="store_true")
    s.add_argument("--limit", type=int, default=200)
    s.set_defaults(fn=cmd_carve)

    s = sub.add_parser("map", help="Muestra el mapa de regiones")
    s.add_argument("target")
    s.add_argument("--max-slots", type=int, default=110)
    s.set_defaults(fn=cmd_map)

    s = sub.add_parser("plan", help="Diagnóstico y plan de reparación, sin escribir")
    s.add_argument("target")
    s.add_argument("--backup")
    s.add_argument("--report")
    s.set_defaults(fn=cmd_repair_plan)

    s = sub.add_parser("repair", help="Aplica reparaciones de `plan` a una imagen binaria")
    s.add_argument("target")
    s.add_argument("--backup")
    s.add_argument("--select", help="Números de acción separados por comas; por defecto, las preseleccionadas")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_repair)

    s = sub.add_parser("write-slot", help="Escribe en un slot de una imagen binaria")
    s.add_argument("target")
    s.add_argument("slot", type=int)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--from-slot", type=int)
    g.add_argument("--image")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_restore_slot)

    s = sub.add_parser("device-apply", help="Vuelca una imagen preparada a un USB (protegido)")
    s.add_argument("device")
    s.add_argument("image")
    s.add_argument("--serial", required=True)
    s.add_argument("--size", required=True, type=int)
    s.add_argument("--backup", required=True, help="Copia verificada del USB")
    s.set_defaults(fn=cmd_device_apply)
    return p


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args))
    except (FloppyBankError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nCancelado", file=sys.stderr)
        return 130


__all__ = ["ImageKind", "main"]

if __name__ == "__main__":
    sys.exit(main())
