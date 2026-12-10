"""Diagnóstico: convierte el análisis del banco en hallazgos concretos y justificados."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from ..core.blockio import BlockSource
from ..core.layout import SECTOR_SIZE, VENDOR_MAX_SLOTS
from ..fs.fat import FatVolume
from .backup import BackupDisk, compare_slot
from .bank import BankReport, SlotInfo, SlotState, vendor_mount_status
from .profiles import check_keba, looks_like_keba, parse_info


class Severity(str, Enum):
    INFO = "info"
    WARNING = "aviso"
    ERROR = "error"
    CRITICAL = "crítico"


@dataclass
class Finding:
    code: str
    severity: Severity
    message: str
    slot: int | None = None
    offset: int | None = None
    #: True si la conclusión aún no puede demostrarse sin el hardware original.
    hypothesis: bool = False
    #: Identificadores de reparación aplicables (:mod:`floppybank.ops.repair`).
    repairs: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Diagnosis:
    bank: BankReport
    findings: list[Finding]

    def by_severity(self, *sev: Severity) -> list[Finding]:
        return [f for f in self.findings if f.severity in sev]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.bank.path,
            "size": self.bank.size,
            "is_bank": self.bank.is_bank,
            "confidence": self.bank.confidence,
            "evidence": self.bank.evidence,
            "effective_limit": self.bank.effective_limit,
            "capacity_slots": self.bank.capacity_slots,
            "declared_max_block": self.bank.declared_max_block,
            "terminator_slot": self.bank.terminator_slot,
            "findings": [
                {**asdict(f), "severity": f.severity.value} for f in self.findings
            ],
        }


def _read_volume(src: BlockSource, slot: SlotInfo) -> FatVolume | None:
    if slot.bpb is None:
        return None
    size = slot.bpb.total_sectors * slot.bpb.bytes_per_sector
    data, _ = src.read_tolerant(slot.offset, min(size, src.size - slot.offset))
    try:
        return FatVolume(data, slot.bpb)
    except ValueError:
        return None


def diagnose(
    src: BlockSource,
    bank: BankReport,
    backups: dict[int, BackupDisk] | None = None,
) -> Diagnosis:
    """Evalúa el banco. No modifica nada."""
    f: list[Finding] = []

    def add(code: str, sev: Severity, msg: str, **kw: Any) -> None:
        f.append(Finding(code, sev, msg, **kw))

    if not bank.is_bank:
        add(
            "NOT_A_BANK",
            Severity.CRITICAL,
            "No se reconoce la estructura de emulador: " + ("; ".join(bank.evidence) or "ninguna evidencia"),
            repairs=[],
        )
    if bank.bad_reads:
        total = sum(n for _, n in bank.bad_reads)
        add(
            "READ_ERRORS",
            Severity.ERROR,
            f"{len(bank.bad_reads)} regiones ilegibles ({total} B); se han tratado como ceros",
            data={"regions": bank.bad_reads[:100]},
        )

    # Tabla / estructura del propio dispositivo
    if bank.slots and bank.slots[0].state not in (SlotState.USED, SlotState.EMPTY, SlotState.DAMAGED):
        add(
            "SLOT0_NOT_FAT",
            Severity.CRITICAL,
            f"El sector 0 no contiene un FAT12 (estado: {bank.slots[0].state.value}). Si es un MBR, "
            "el emulador y el gestor verán un dispositivo incompatible.",
            slot=0,
            offset=0,
        )

    if bank.declared_max_block is None:
        add(
            "NO_MAX_BLOCK",
            Severity.WARNING,
            "No hay MAX BLOCK en el slot 0"
            + (": el gestor supone 100 porque hay UPDATE TIME" if bank.has_update_tag else ": el gestor no listará ningún disco"),
            slot=0,
            repairs=["set_max_block"],
        )
    elif bank.declared_max_block > VENDOR_MAX_SLOTS:
        add(
            "MAX_BLOCK_RANGE",
            Severity.ERROR,
            f"MAX BLOCK vale {bank.declared_max_block}; el gestor no pasa de {VENDOR_MAX_SLOTS}",
            slot=0,
            repairs=["set_max_block"],
        )
    if bank.declared_max_block and bank.declared_max_block > bank.capacity_slots:
        add(
            "MAX_BLOCK_CAPACITY",
            Severity.ERROR,
            f"MAX BLOCK ({bank.declared_max_block}) supera la capacidad ({bank.capacity_slots} slots)",
            slot=0,
            repairs=["set_max_block"],
        )

    expected_end = bank.declared_max_block
    if expected_end is not None and expected_end < bank.capacity_slots:
        if bank.terminator_slot is None:
            add(
                "NO_TERMINATOR",
                Severity.WARNING,
                f"No existe terminador tras el último slot ({expected_end})",
                slot=expected_end,
                repairs=["write_terminator"],
            )
        elif bank.terminator_slot != expected_end:
            add(
                "TERMINATOR_MISMATCH",
                Severity.ERROR,
                f"El terminador está en {bank.terminator_slot} y MAX BLOCK indica {expected_end}",
                slot=bank.terminator_slot,
                repairs=["write_terminator", "set_max_block"],
            )

    for slot in bank.slots:
        _diagnose_slot(src, bank, slot, add)

    _check_machines(src, bank, backups, add)

    # Generación anterior de datos
    orphans = bank.orphans()
    if orphans:
        names = ", ".join(str(s.index) for s in orphans[:12])
        add(
            "ORPHANS",
            Severity.WARNING,
            f"{len(orphans)} slots con ficheros fuera del alcance del gestor: {names}"
            + (" …" if len(orphans) > 12 else ""),
            repairs=["restore_from_orphan"],
            data={"slots": [s.index for s in orphans]},
        )
    residual = [s.index for s in bank.slots if s.residual_tail and s.in_range]
    if residual:
        add(
            "RESIDUAL_TAIL",
            Severity.INFO,
            f"{len(residual)} slots conservan datos antiguos entre el fin de la imagen y el sector "
            "0xBFF; no afectan al funcionamiento porque el gestor no los usa",
            data={"slots": residual},
        )

    # Comparación con copias
    if backups:
        for idx, disk in sorted(backups.items()):
            if idx >= len(bank.slots):
                add(
                    "BACKUP_OUT_OF_DEVICE",
                    Severity.ERROR,
                    f"El respaldo FLOPPY{idx:03d} queda fuera de la capacidad del dispositivo",
                    slot=idx,
                )
                continue
            slot = bank.slots[idx]
            vol = _read_volume(src, slot) if slot.bpb and slot.state is not SlotState.TERMINATOR else None
            cmp = compare_slot(slot, vol, disk)
            if disk.is_empty:
                continue
            if cmp.missing_on_device or cmp.different:
                add(
                    "BACKUP_DIFFERS",
                    Severity.ERROR if cmp.missing_on_device else Severity.WARNING,
                    f"Slot {idx} frente a su respaldo: ausentes {len(cmp.missing_on_device)}, "
                    f"distintos {len(cmp.different)}, idénticos {len(cmp.identical)}",
                    slot=idx,
                    repairs=["restore_from_backup"],
                    data={
                        "missing": cmp.missing_on_device,
                        "different": cmp.different,
                        "extra": cmp.extra_on_device,
                    },
                )
    return Diagnosis(bank, f)


def _check_machines(
    src: BlockSource, bank: BankReport, backups: dict[int, BackupDisk] | None, add: Any
) -> None:
    """Discos de distintas máquinas en un mismo banco, según su fichero INFO."""
    seen: dict[tuple[str, str], list[str]] = {}
    for slot in bank.slots:
        if slot.report is None or slot.bpb is None:
            continue
        entry = next((e for e in slot.report.entries if e.name.upper() == "INFO" and not e.deleted), None)
        vol = _read_volume(src, slot)
        if entry is None or vol is None:
            continue
        info = parse_info(vol.read_file(entry))
        if info:
            seen.setdefault((info[1], info[2]), []).append(f"slot {slot.index}")
    for idx, disk in (backups or {}).items():
        path = disk.path / "INFO"
        if path.is_file():
            info = parse_info(path.read_bytes())
            if info:
                seen.setdefault((info[1], info[2]), []).append(f"respaldo {idx:03d}")
    if len(seen) > 1:
        detail = "; ".join(f"{c}/{m}: {', '.join(w[:6])}{' …' if len(w) > 6 else ''}" for (c, m), w in seen.items())
        add(
            "MIXED_MACHINES",
            Severity.WARNING,
            f"Hay discos de distintas máquinas (control/número): {detail}",
            data={"machines": {f"{c}/{m}": w for (c, m), w in seen.items()}},
        )


def _diagnose_slot(src: BlockSource, bank: BankReport, slot: SlotInfo, add: Any) -> None:
    idx = slot.index
    if slot.state is SlotState.TERMINATOR:
        if slot.in_range:
            add(
                "TERMINATOR_IN_RANGE",
                Severity.ERROR,
                f"El slot {idx} tiene el terminador pero está dentro del rango declarado",
                slot=idx,
                offset=slot.offset,
                repairs=["format_slot"],
            )
        return

    if not slot.in_range:
        return

    if slot.state is SlotState.BLANK:
        add(
            "BLANK_IN_RANGE",
            Severity.WARNING,
            f"El slot {idx} está dentro del rango y no tiene imagen (solo ceros o relleno)",
            slot=idx,
            offset=slot.offset,
            repairs=["format_slot"],
        )
        return

    if slot.state is SlotState.UNKNOWN:
        add(
            "UNKNOWN_SLOT",
            Severity.ERROR,
            f"El slot {idx} contiene datos sin BPB reconocible (código del gestor {slot.vendor_status:#x})",
            slot=idx,
            offset=slot.offset,
            repairs=["restore_from_backup", "carve_files"],
        )
        return

    if slot.bpb is not None and slot.geometry is None:
        add(
            "NONSTANDARD_GEOMETRY",
            Severity.ERROR,
            f"Slot {idx}: la geometría ({slot.bpb.total_sectors} sectores) no es de disquete estándar",
            slot=idx,
            offset=slot.offset,
        )
    elif slot.geometry is not None and slot.geometry.vendor_type is None:
        add(
            "UNSUPPORTED_BY_VENDOR",
            Severity.WARNING,
            f"Slot {idx}: {slot.geometry.name} no es uno de los tres formatos del gestor original",
            slot=idx,
            offset=slot.offset,
        )

    if slot.state is SlotState.DAMAGED:
        add(
            "FAT_DAMAGED",
            Severity.ERROR,
            f"Slot {idx}: {slot.fat_errors} errores de sistema de ficheros: " + "; ".join(slot.fat_issues[:4]),
            slot=idx,
            offset=slot.offset,
            repairs=_fat_repairs(slot),
            data={"issues": slot.fat_issues},
        )
    elif slot.fat_issues:
        for issue in slot.fat_issues:
            code = issue.split(":", 1)[0]
            if code == "DIRTY":
                add(
                    "DIRTY_FLAG",
                    Severity.INFO,
                    f"Slot {idx}: bit de volumen sucio activo; lo pone Linux al montar en lectura/escritura",
                    slot=idx,
                    offset=slot.offset + 0x25,
                    repairs=["clear_dirty"],
                )
            else:
                add(
                    f"FAT_{code}",
                    Severity.WARNING,
                    f"Slot {idx}: {issue}",
                    slot=idx,
                    offset=slot.offset,
                    repairs=_fat_repairs(slot),
                )

    if slot.report is not None:
        for pf in check_keba(slot.report):
            add(
                pf.code,
                Severity.WARNING,
                f"Slot {idx}: {pf.message}",
                slot=idx,
                offset=slot.offset,
                hypothesis=pf.hypothesis,
                repairs=["restore_from_orphan", "restore_from_backup"],
            )

    # Etiqueta incoherente con la posición: el gestor siempre escribe FLPPY<slot>.
    is_keba = slot.report is not None and looks_like_keba(slot.report)
    if not is_keba and slot.label.startswith("FLPPY") and not slot.is_vendor_label:
        add(
            "LABEL_MISMATCH",
            Severity.WARNING,
            f"Slot {idx}: su etiqueta es {slot.label}; posible imagen desplazada o copiada de otra posición",
            slot=idx,
            offset=slot.offset,
            repairs=["relabel"],
        )

    boot_status = vendor_mount_status(
        src.read_sectors(slot.offset // SECTOR_SIZE)
    )
    if boot_status:
        add(
            "VENDOR_REJECTS",
            Severity.ERROR,
            f"Slot {idx}: el gestor original rechazaría el volumen (código {boot_status:#x})",
            slot=idx,
            offset=slot.offset,
            repairs=["rebuild_boot"],
        )


def _fat_repairs(slot: SlotInfo) -> list[str]:
    out: list[str] = []
    codes = {i.split(":", 1)[0] for i in slot.fat_issues}
    if "FAT_MISMATCH" in codes:
        out.append("sync_fat")
    if codes & {"NO_BOOT_SIG", "NO_JUMP", "MEDIA_MISMATCH"}:
        out.append("rebuild_boot")
    if "LOST_CLUSTERS" in codes:
        out.append("free_lost")
    if codes & {"BAD_CHAIN", "CROSSLINK", "SIZE_MISMATCH", "TRUNCATED"}:
        out.extend(["extract_salvage", "restore_from_backup"])
    return out
