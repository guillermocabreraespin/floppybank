"""Reparación estructurada: plan → previsualización → copia → aplicación → verificación.

Cada reparación genera escrituras puras (:class:`SectorWrite`). Nada toca el destino
hasta :func:`apply_plan`, que aplica las protecciones de :class:`WriteSession`. El flujo
recomendado siempre actúa primero sobre una copia binaria (:func:`trial_on_copy`).
"""
from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path

from ..analysis.backup import BackupDisk, slot_files
from ..analysis.bank import BankReport, SlotState, scan_bank
from ..analysis.diagnostics import Diagnosis, diagnose
from ..analysis.profiles import KEBA_LABEL_PREFIX, SGM_ORDER
from ..core.audit import AuditLog
from ..core.blockio import (
    BlockSource,
    Fingerprint,
    WritePolicy,
    WriteRegion,
    WriteSession,
)
from ..core.errors import FormatError, SafetyError
from ..core.layout import (
    GEOMETRY_BY_SIZE,
    SECTOR_SIZE,
    SLOT_BYTES,
    VENDOR_MAX_SLOTS,
    slot_offset,
)
from ..fs.fat import FatVolume, parse_bpb
from ..fs.fatformat import Fat12Builder, TreeNode, node_from_path
from ..ops import slots as slotops
from ..ops.slots import SectorWrite


@dataclass
class RepairAction:
    """Una reparación concreta y su justificación."""

    kind: str
    title: str
    rationale: str
    writes: list[SectorWrite]
    slot: int | None = None
    destructive_note: str = ""
    selected: bool = True

    @property
    def bytes_affected(self) -> int:
        return sum(len(w.data) for w in self.writes)


@dataclass
class RepairPlan:
    target: str
    actions: list[RepairAction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def selected_writes(self) -> list[SectorWrite]:
        """Escrituras finales. Una contenida en otra posterior se descarta por redundante.

        Cualquier otro solape se rechaza: escribir datos calculados sobre un estado
        previo que otra acción ha cambiado podría dejar sectores incoherentes.
        """
        replacing = ("restore_from_orphan", "restore_from_backup", "write_image", "format_slot")
        targets: dict[int, str] = {}
        for action in self.actions:
            if action.selected and action.kind in replacing and action.slot is not None:
                if action.slot in targets:
                    raise SafetyError(
                        f"Dos acciones sustituyen el slot {action.slot}: "
                        f"'{targets[action.slot]}' y '{action.title}'. Elija solo una."
                    )
                targets[action.slot] = action.title
        writes = [w for a in self.actions if a.selected for w in a.writes]
        kept: list[SectorWrite] = []
        for i, w in enumerate(writes):
            covering = next(
                (
                    o
                    for o in writes[i + 1 :]
                    if o.offset <= w.offset and w.offset + len(w.data) <= o.offset + len(o.data)
                ),
                None,
            )
            if covering is not None:
                if "MAX BLOCK" in w.description:
                    raise SafetyError(
                        f"'{w.description}' quedaría anulada por '{covering.description}': "
                        "aplique estas reparaciones por separado"
                    )
                continue
            kept.append(w)
        ordered = sorted(kept, key=lambda w: w.offset)
        for a, b in zip(ordered, ordered[1:]):
            if a.offset + len(a.data) > b.offset:
                raise SafetyError(
                    f"Reparaciones solapadas: '{a.description}' y '{b.description}'"
                )
        return kept

    def regions(self) -> list[WriteRegion]:
        return [
            WriteRegion(w.offset, w.offset + len(w.data), w.description)
            for w in self.selected_writes()
        ]


@dataclass
class PreviewEntry:
    offset: int
    length: int
    description: str
    changed_bytes: int
    changed_sectors: int
    first_changes: list[tuple[int, int, int]]
    overwrites_nonblank: bool


def preview(src: BlockSource, plan: RepairPlan) -> list[PreviewEntry]:
    """Muestra exactamente qué cambiaría, sin escribir."""
    out: list[PreviewEntry] = []
    for w in plan.selected_writes():
        before = src.read(w.offset, len(w.data))
        changes = 0
        sample: list[tuple[int, int, int]] = []
        sectors = 0
        for s in range(0, len(before), SECTOR_SIZE):
            a, b = before[s : s + SECTOR_SIZE], w.data[s : s + SECTOR_SIZE]
            if a != b:
                sectors += 1
                for i, (x, y) in enumerate(zip(a, b)):
                    if x != y:
                        changes += 1
                        if len(sample) < 32:
                            sample.append((w.offset + s + i, x, y))
        out.append(
            PreviewEntry(
                w.offset,
                len(w.data),
                w.description,
                changes,
                sectors,
                sample,
                bool(before.strip(b"\0").strip(b"\xf6")) and changes > 0,
            )
        )
    return out


def apply_plan(
    plan: RepairPlan,
    target: str,
    fingerprint: Fingerprint,
    journal_dir: Path,
    backup_sha256: str | None = None,
    allow_block_device: bool = False,
    fd: int | None = None,
    audit: AuditLog | None = None,
) -> Path:
    """Aplica lo seleccionado. Si la verificación falla, revierte con el diario."""
    writes = plan.selected_writes()
    if not writes:
        raise SafetyError("El plan no tiene acciones seleccionadas")
    policy = WritePolicy(
        regions=plan.regions(),
        fingerprint=fingerprint,
        journal_dir=journal_dir,
        backup_sha256=backup_sha256,
        allow_block_device=allow_block_device,
        reason="; ".join(a.title for a in plan.actions if a.selected),
    )
    with WriteSession(target, policy, fd=fd) as ws:
        for w in writes:
            ws.write(w.offset, w.data)
        bad = ws.verify()
        if bad:
            ws.rollback()
            raise SafetyError(f"Verificación fallida a {bad[:5]}: cambios revertidos")
        journal = ws.journal_path
    assert journal is not None
    if audit:
        audit.record(
            "repair",
            target,
            actions=[a.title for a in plan.actions if a.selected],
            writes=[
                {
                    "offset": w.offset,
                    "length": len(w.data),
                    "sha256": hashlib.sha256(w.data).hexdigest(),
                    "desc": w.description,
                }
                for w in writes
            ],
            journal=str(journal),
            backup_sha256=backup_sha256,
        )
    return journal


# --- Generadores de acciones -------------------------------------------------


def action_sync_fat(src: BlockSource, slot: int) -> RepairAction:
    """Copia la FAT coherente con los directorios sobre la otra."""
    base = slot_offset(slot)
    boot = src.read(base, SECTOR_SIZE)
    bpb = parse_bpb(boot)
    if bpb is None:
        raise FormatError("Sin BPB")
    data = src.read(base, bpb.total_sectors * SECTOR_SIZE)
    vol = FatVolume(data, bpb)
    scores: list[tuple[int, int]] = []
    for i in range(bpb.num_fats):
        scores.append((_fat_score(vol, vol.fat_copy(i)), i))
    best_score, best = min(scores)
    other = [i for i in range(bpb.num_fats) if i != best]
    if scores[0][0] == scores[1][0] and vol.fat_copy(0) != vol.fat_copy(1):
        raise FormatError(
            "Las dos FAT son igual de coherentes con los directorios: no se puede elegir con "
            "garantías; restaure desde un respaldo"
        )
    fat = vol.fat_copy(best)
    writes = [
        SectorWrite(
            base + (bpb.first_fat_sector + i * bpb.sectors_per_fat) * SECTOR_SIZE,
            fat,
            f"FAT {i + 1} desde FAT {best + 1} (slot {slot})",
        )
        for i in other
    ]
    return RepairAction(
        "sync_fat",
        f"Sincronizar las FAT del slot {slot}",
        f"La FAT {best + 1} tiene {best_score} inconsistencias con los directorios y es la mejor.",
        writes,
        slot,
    )


def _fat_score(vol: FatVolume, fat: bytes) -> int:
    bad = 0
    for e in vol.walk():
        if e.deleted or e.is_volume or e.first_cluster < 2 or e.name in (".", ".."):
            continue
        chain, why = vol.chain(e.first_cluster, fat)
        if why:
            bad += 1
        elif not e.is_dir:
            per = vol.bpb.sectors_per_cluster * vol.bpb.bytes_per_sector
            if (e.size + per - 1) // per != len(chain):
                bad += 1
    return bad


def action_clear_dirty(src: BlockSource, slot: int) -> RepairAction:
    base = slot_offset(slot)
    boot = bytearray(src.read(base, SECTOR_SIZE))
    boot[0x25] &= 0xFE
    return RepairAction(
        "clear_dirty",
        f"Quitar la marca de volumen sucio del slot {slot}",
        "Linux la pone al montar en lectura/escritura; el volumen está limpio según la comprobación.",
        [SectorWrite(base, bytes(boot), f"bit sucio slot {slot}")],
        slot,
    )


def action_max_block(src: BlockSource, count: int) -> RepairAction:
    return RepairAction(
        "set_max_block",
        f"Fijar MAX BLOCK a {count}",
        "El gestor usa este valor para decidir cuántos slots listar.",
        slotops.plan_set_max_block(src, count),
        0,
    )


def action_terminator(src: BlockSource, slot: int) -> RepairAction:
    return RepairAction(
        "write_terminator",
        f"Escribir terminador en el slot {slot}",
        "El gestor lo escribe tras el último disquete. Solo altera un sector, y los demás datos "
        "de ese slot siguen intactos.",
        slotops.plan_terminator(src, slot),
        slot,
    )


def action_rebuild_boot(src: BlockSource, slot: int) -> RepairAction:
    """Reconstruye el BPB a partir del tamaño deducido de la FAT y el directorio."""
    base = slot_offset(slot)
    boot = bytearray(src.read(base, SECTOR_SIZE))
    # Deducción: la FAT 1 empieza en el sector 1 y su primer byte es el descriptor de medio.
    fat_head = src.read(base + SECTOR_SIZE, 3)
    media = fat_head[0]
    # El descriptor es ambiguo (0xF0: 1,44 MB y DMF; 0xF9: 1,2 MB y 720 KB). Lo que los
    # distingue es dónde empieza la segunda FAT, porque depende de los sectores por FAT.
    candidates = [
        g
        for g in GEOMETRY_BY_SIZE.values()
        if g.media == media
        and fat_head[1:3] == b"\xff\xff"
        and src.read(base + (1 + g.sectors_per_fat) * SECTOR_SIZE, 3) == fat_head
    ]
    if len(candidates) != 1:
        raise FormatError(
            f"No se puede deducir la geometría del slot {slot}: {len(candidates)} candidatas "
            f"para el descriptor {media:#x}"
        )
    g = candidates[0]
    struct.pack_into(
        "<HBHBHHBHHH",
        boot,
        11,
        SECTOR_SIZE,
        g.sectors_per_cluster,
        1,
        2,
        g.root_entries,
        g.total_sectors,
        g.media,
        g.sectors_per_fat,
        g.sectors_per_track,
        g.heads,
    )
    boot[0:3] = b"\xeb\x3c\x90"
    boot[510:512] = b"\x55\xaa"
    return RepairAction(
        "rebuild_boot",
        f"Reconstruir el sector de arranque del slot {slot} ({g.name})",
        f"La FAT indica el descriptor {media:#x}, propio de {g.name}. Se conservan código y etiqueta.",
        [SectorWrite(base, bytes(boot), f"BPB slot {slot}")],
        slot,
    )


def action_restore_from_slot(
    src: BlockSource, source_slot: int, target_slot: int, size_bytes: int
) -> RepairAction:
    """Copia una imagen de un slot a otro; el origen no se modifica."""
    image = src.read(slot_offset(source_slot), size_bytes)
    return RepairAction(
        "restore_from_orphan",
        f"Copiar el slot {source_slot} sobre el slot {target_slot}",
        f"El contenido del slot {source_slot} está íntegro. La copia lo deja accesible en una posición que el "
        "emulador puede seleccionar.",
        slotops.plan_write_image(src, target_slot, image),
        target_slot,
        destructive_note=f"Se sustituye el contenido actual del slot {target_slot}",
    )


def build_image_from_backup(
    disk: BackupDisk,
    template_boot: bytes,
    raw_label: bytes | None,
) -> bytes:
    """Crea una imagen desde una copia en árbol, con la forma de un disco original.

    Resultado lógicamente equivalente, pero no idéntico byte a byte: la copia en árbol
    no conserva la colocación física ni las fechas exactas del original.
    """
    bpb = parse_bpb(template_boot)
    if bpb is None:
        raise FormatError("La plantilla no tiene un BPB válido")
    geo = GEOMETRY_BY_SIZE.get(bpb.total_sectors * bpb.bytes_per_sector)
    if geo is None:
        raise FormatError("La plantilla no tiene geometría de disquete")
    b = Fat12Builder(geo, template_boot, fill=0)
    if raw_label:
        b.add_volume_label(raw_label)

    root = disk.path
    names = sorted(p.name for p in root.iterdir())
    if "INFO" in names:
        info = node_from_path(root / "INFO")
        info.attr = 0x03
        b.add_node(info)
    for n in names:
        if n == "INFO":
            continue
        path = root / n
        # El fichero KEBA de 0 bytes es la etiqueta exportada como fichero: no se copia.
        if n == "KEBA" and path.is_file() and path.stat().st_size == 0:
            continue
        node = node_from_path(path, SGM_ORDER)
        _clear_archive(node)
        b.add_node(node)
    return b.finish()


def _clear_archive(node: TreeNode) -> None:
    """Los originales de la máquina no marcan el bit de archivo."""
    if node.is_dir:
        for c in node.children:
            _clear_archive(c)
    else:
        node.attr = 0x00


def action_restore_from_backup(
    src: BlockSource,
    disk: BackupDisk,
    template_boot: bytes,
    raw_label: bytes | None,
) -> RepairAction:
    image = build_image_from_backup(disk, template_boot, raw_label)
    return RepairAction(
        "restore_from_backup",
        f"Reconstruir el slot {disk.slot} desde {disk.path.name}",
        "Equivalencia lógica: mismos nombres, contenido y atributos del perfil. "
        "No es idéntico byte a byte, porque la copia en árbol no guarda posiciones ni todos los metadatos.",
        slotops.plan_write_image(src, disk.slot, image),
        disk.slot,
        destructive_note=f"Se sustituye el contenido actual del slot {disk.slot}",
    )


def action_import_image(src: BlockSource, slot: int, image: bytes, name: str) -> RepairAction:
    return RepairAction(
        "write_image",
        f"Escribir {name} en el slot {slot}",
        "Copia sector a sector de la imagen indicada.",
        slotops.plan_write_image(src, slot, image, f"{name} en slot {slot}"),
        slot,
        destructive_note=f"Se sustituye el contenido actual del slot {slot}",
    )


def action_format(src: BlockSource, slot: int, geometry: str = "1440") -> RepairAction:
    return RepairAction(
        "format_slot",
        f"Formatear el slot {slot}",
        "Crea un disquete vacío con la etiqueta y el formato del gestor original.",
        slotops.plan_format_slot(src, slot, geometry),
        slot,
        destructive_note=f"Se pierde el contenido actual del slot {slot}",
    )


def action_relabel(src: BlockSource, slot: int, label: str) -> RepairAction:
    return RepairAction(
        "relabel",
        f"Renombrar el slot {slot} como {label}",
        "Cambia la etiqueta de volumen en el BPB y en el directorio raíz.",
        slotops.plan_set_label(src, slot, label),
        slot,
    )


def propose(
    src: BlockSource,
    diagnosis: Diagnosis,
    backups: dict[int, BackupDisk] | None = None,
) -> RepairPlan:
    """Propone reparaciones.

    Solo marca como seleccionadas las que no pierden información. Todo lo que
    sustituya contenido queda sin marcar y debe elegirse de forma expresa.
    """
    bank = diagnosis.bank
    plan = RepairPlan(src.path)
    seen: set[tuple[str, int | None]] = set()

    def add(action: RepairAction, selected: bool) -> None:
        key = (action.kind, action.slot)
        if key in seen:
            return
        seen.add(key)
        action.selected = selected
        plan.actions.append(action)

    for f in diagnosis.findings:
        try:
            if "sync_fat" in f.repairs and f.slot is not None:
                add(action_sync_fat(src, f.slot), True)
            if "clear_dirty" in f.repairs and f.slot is not None:
                add(action_clear_dirty(src, f.slot), True)
            if "set_max_block" in f.repairs:
                add(action_max_block(src, _proposed_max_block(bank)), True)
            if "write_terminator" in f.repairs:
                end = _proposed_max_block(bank)
                if end < bank.capacity_slots:
                    add(action_terminator(src, end), True)
            if "rebuild_boot" in f.repairs and f.slot is not None:
                add(action_rebuild_boot(src, f.slot), False)
            if "format_slot" in f.repairs and f.slot is not None:
                add(action_format(src, f.slot), False)
        except FormatError as exc:
            plan.warnings.append(f"{f.code}: {exc}")

    # Restauraciones: nunca automáticas.
    template, raw_label = _keba_template(src, bank)
    for f in diagnosis.findings:
        if f.code not in ("KEBA_NO_INFO", "KEBA_LABEL_AS_FILE") or f.slot is None:
            continue
        for candidate in find_pristine_candidates(src, bank, f.slot):
            orphan = bank.slots[candidate]
            assert orphan.bpb is not None
            size = orphan.bpb.total_sectors * orphan.bpb.bytes_per_sector
            try:
                add(action_restore_from_slot(src, candidate, f.slot, size), False)
            except FormatError as exc:
                plan.warnings.append(f"Slot {candidate}: {exc}")
    if backups:
        for disk in backups.values():
            if disk.is_empty or disk.slot >= bank.capacity_slots:
                continue
            slot = bank.slots[disk.slot]
            needs = slot.state in (SlotState.EMPTY, SlotState.BLANK, SlotState.DAMAGED, SlotState.UNKNOWN)
            if not needs and not any(
                x.code in ("BACKUP_DIFFERS",) and x.slot == disk.slot for x in diagnosis.findings
            ):
                continue
            if template is None:
                plan.warnings.append(
                    f"Sin disco de referencia para reconstruir el slot {disk.slot}"
                )
                continue
            try:
                add(action_restore_from_backup(src, disk, template, raw_label), False)
            except FormatError as exc:
                plan.warnings.append(f"FLOPPY{disk.slot:03d}: {exc}")
    return plan


def _proposed_max_block(bank: BankReport) -> int:
    """Cuenta de slots: conserva lo declarado si es válido; si no, hasta el último con datos."""
    if bank.declared_max_block is not None and 0 < bank.declared_max_block <= min(
        VENDOR_MAX_SLOTS, bank.capacity_slots
    ):
        return bank.declared_max_block
    if bank.terminator_slot is not None and bank.terminator_slot <= VENDOR_MAX_SLOTS:
        return bank.terminator_slot
    last = 0
    for s in bank.slots[: VENDOR_MAX_SLOTS]:
        if s.state in (SlotState.USED, SlotState.EMPTY, SlotState.DAMAGED):
            last = s.index + 1
    return last or min(VENDOR_MAX_SLOTS, bank.capacity_slots)


def _keba_template(src: BlockSource, bank: BankReport) -> tuple[bytes | None, bytes | None]:
    """Busca un disco original en el propio banco y toma su boot y su etiqueta."""
    for s in bank.slots:
        if s.report is None or s.bpb is None:
            continue
        for e in s.report.entries:
            if e.is_volume and e.raw_name.startswith(KEBA_LABEL_PREFIX):
                return src.read(s.offset, SECTOR_SIZE), e.raw_name
    return None, None


def find_pristine_candidates(src: BlockSource, bank: BankReport, slot: int) -> list[int]:
    """Slots fuera de rango con etiqueta original que contienen todos los ficheros de ``slot``.

    Se exige coincidencia por contenido: compartir nombre o etiqueta no basta. Se ignoran
    los añadidos del anfitrión y el fichero KEBA vacío.
    """
    current = bank.slots[slot]
    if current.bpb is None:
        return []
    cur_vol = FatVolume(
        src.read(current.offset, current.bpb.total_sectors * current.bpb.bytes_per_sector),
        current.bpb,
    )
    wanted = {
        k.upper(): v for k, v in slot_files(cur_vol).items() if not (k.upper() == "KEBA" and v[0] == 0)
    }
    out = []
    for s in bank.orphans():
        if not s.report or s.bpb is None:
            continue
        if not any(e.is_volume and e.raw_name.startswith(KEBA_LABEL_PREFIX) for e in s.report.entries):
            continue
        vol = FatVolume(src.read(s.offset, s.bpb.total_sectors * s.bpb.bytes_per_sector), s.bpb)
        files = {k.upper(): v for k, v in slot_files(vol).items()}
        if wanted and all(files.get(k) == v for k, v in wanted.items()):
            out.append(s.index)
    return out


@dataclass
class VerificationResult:
    ok: bool
    before_counts: dict[str, int]
    after_counts: dict[str, int]
    remaining: list[str]
    untouched_ok: bool
    report_path: Path | None = None


def trial_on_copy(
    work_image: Path,
    plan: RepairPlan,
    journal_dir: Path,
    backups: dict[int, BackupDisk] | None = None,
    audit: AuditLog | None = None,
) -> VerificationResult:
    """Aplica el plan a una copia y verifica que el resto no ha cambiado."""
    with BlockSource(work_image) as src:
        bank_before = scan_bank(src)
        before = diagnose(src, bank_before, backups)
        fp = Fingerprint.take(src)
        hashes = _sample_outside(src, plan)
    apply_plan(plan, str(work_image), fp, journal_dir, audit=audit)
    with BlockSource(work_image) as src:
        bank_after = scan_bank(src)
        after = diagnose(src, bank_after, backups)
        untouched = _sample_outside(src, plan) == hashes
    remaining = [
        f.message for f in after.findings if f.severity.value in ("error", "crítico")
    ]
    return VerificationResult(
        ok=not remaining and untouched,
        before_counts=_counts(before),
        after_counts=_counts(after),
        remaining=remaining,
        untouched_ok=untouched,
    )


def _counts(d: Diagnosis) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in d.findings:
        out[f.severity.value] = out.get(f.severity.value, 0) + 1
    return out


def _sample_outside(src: BlockSource, plan: RepairPlan) -> str:
    """Hash de todo lo que queda fuera de lo escrito. Los huecos cuentan como ceros."""
    regions = sorted((r.start, r.end) for r in plan.regions())
    h = hashlib.sha256()
    pos = 0
    for start, end in regions:
        if pos < start:
            h.update(src.sha256(pos, start - pos).encode())
        pos = max(pos, end)
    if pos < src.size:
        h.update(src.sha256(pos, src.size - pos).encode())
    return h.hexdigest()


def write_report(diagnosis: Diagnosis, plan: RepairPlan | None, path: Path) -> Path:
    """Informe de diagnóstico en JSON legible."""
    doc = diagnosis.to_dict()
    if plan:
        doc["plan"] = [
            {
                "title": a.title,
                "kind": a.kind,
                "slot": a.slot,
                "selected": a.selected,
                "rationale": a.rationale,
                "note": a.destructive_note,
                "bytes": a.bytes_affected,
            }
            for a in plan.actions
        ]
        doc["warnings"] = plan.warnings
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


__all__ = [
    "SLOT_BYTES",
    "RepairAction",
    "RepairPlan",
    "apply_plan",
    "preview",
    "propose",
    "trial_on_copy",
    "write_report",
]
