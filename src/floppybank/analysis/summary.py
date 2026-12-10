"""Resúmenes en lenguaje claro de lo que muestran el sistema y los análisis."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..core.devices import DeviceInfo
from ..core.layout import LABEL_PREFIX, SLOT_BYTES
from ..core.partitions import DiskLayout, Segment, SegmentKind
from .bank import BankReport, SlotState
from .diagnostics import Diagnosis, Severity

#: Índices de las páginas a las que puede llevar una sugerencia.
PAGE_FLOPPIES, PAGE_REPAIR, PAGE_CLONE = 2, 4, 5


@dataclass
class NextStep:
    text: str
    page: int


@dataclass
class Summary:
    """``level`` es ``ok``, ``warn`` o ``bad``. Describe la estructura; no garantiza que funcione en la máquina."""

    level: str
    title: str
    points: list[str] = field(default_factory=list)
    next_steps: list[NextStep] = field(default_factory=list)


_FRIENDLY = (
    (r"\b[Dd]el slot\b", "de la posición"), (r"\bal slot\b", "a la posición"),
    (r"\bEl slot\b", "La posición"), (r"\bel slot\b", "la posición"),
    (r"\bLos slots\b", "Las posiciones"), (r"\blos slots\b", "las posiciones"),
    (r"\bUn slot\b", "Una posición"), (r"\bun slot\b", "una posición"),
    (r"\bese slot\b", "esa posición"), (r"\bmismo slot\b", "misma posición"),
    (r"\bslots\b", "posiciones"), (r"\bSlots\b", "Posiciones"),
    (r"\bslot\b", "posición"), (r"\bSlot\b", "Posición"),
)


def friendly(message: str) -> str:
    """Sustituye la jerga interna «slot» por «posición», la palabra de la pantalla del emulador."""
    for pattern, replacement in _FRIENDLY:
        message = re.sub(pattern, replacement, message)
    return message


def plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def looks_like_bank(dev: DeviceInfo) -> bool:
    """Indicio sin leer el USB: sin tabla, y un volumen de disquete en un disco mucho mayor."""
    if dev.table_type or not dev.fstype:
        return False
    if dev.label.upper().startswith(LABEL_PREFIX):
        return True
    fs_size = dev.fs_size or 0
    return 0 < fs_size <= 2 * SLOT_BYTES and dev.size > 8 * SLOT_BYTES


def describe_device(dev: DeviceInfo) -> str:
    """Una frase que explica cómo está organizado un USB."""
    if looks_like_bank(dev):
        return (
            "Parece un USB de emulador de disquetes. El ordenador solo ve el primer disquete; "
            "los demás están guardados detrás, donde no se pueden ver sin analizarlo."
        )
    if dev.table_type:
        n = len(dev.part_entries)
        table = {"dos": "MBR", "gpt": "GPT"}.get(dev.table_type, dev.table_type)
        if n == 0:
            return f"Tiene una tabla de particiones {table} sin ninguna partición."
        return f"USB normal con {plural(n, 'partición', 'particiones')} (tabla {table})."
    if dev.fstype:
        return "No tiene tabla de particiones: el sistema de ficheros ocupa directamente el disco."
    return "No se reconoce ninguna tabla de particiones ni sistema de ficheros. Puede estar vacío o dañado."


def describe_layout(layout: DiskLayout) -> str:
    """Frase equivalente para una imagen, a partir de lo que contiene."""
    if layout.partitions:
        n = len(layout.partitions)
        return f"Imagen de disco con {plural(n, 'partición', 'particiones')} (tabla {layout.table})."
    if layout.segments and layout.segments[0].kind is SegmentKind.FILESYSTEM:
        if any(s.kind is SegmentKind.HIDDEN for s in layout.segments):
            return "Sin tabla de particiones: el ordenador solo vería el volumen del principio."
        return "Imagen de un único volumen, sin tabla de particiones."
    return "No se reconoce ninguna tabla de particiones ni sistema de ficheros."


def bank_segments(bank: BankReport) -> list[Segment]:
    """Lo que hay realmente en el USB, por zonas."""
    end = bank.effective_limit * SLOT_BYTES
    used = sum(1 for s in bank.in_range() if s.state is SlotState.USED)
    segs: list[Segment] = []
    if end:
        segs.append(
            Segment(0, end, SegmentKind.BANK, f"Banco: {bank.effective_limit} posiciones",
                    label=plural(used, "con datos", "con datos"))
        )
    pos = end
    for o in bank.orphans():
        if o.offset > pos:
            segs.append(Segment(pos, o.offset - pos, SegmentKind.REST, "Sin usar"))
        segs.append(Segment(o.offset, SLOT_BYTES, SegmentKind.ORPHAN, f"Disco oculto {o.index}", label=o.label))
        pos = o.offset + SLOT_BYTES
    if bank.size > pos:
        segs.append(Segment(pos, bank.size - pos, SegmentKind.REST, "Sin usar"))
    return segs


def summarize(bank: BankReport, diag: Diagnosis) -> Summary:
    """Qué ha encontrado el análisis y qué conviene hacer a continuación."""
    if not bank.is_bank:
        return Summary(
            "warn",
            "No es un USB de emulador de disquetes",
            ["No tiene la estructura que usa el emulador. Sus particiones se ven arriba."],
            [NextStep("Hacer una copia de seguridad", PAGE_CLONE)],
        )
    in_range = bank.in_range()
    used = sum(1 for s in in_range if s.state is SlotState.USED)
    empty = sum(1 for s in in_range if s.state is SlotState.EMPTY)
    damaged = sum(1 for s in in_range if s.state in (SlotState.DAMAGED, SlotState.UNKNOWN))
    serious = diag.by_severity(Severity.CRITICAL, Severity.ERROR)
    warnings = diag.by_severity(Severity.WARNING)

    points = [f"{bank.effective_limit} posiciones: {used} con datos, {empty} vacías"
              + (f", {damaged} dañadas." if damaged else ".")]
    orphans = bank.orphans()
    if orphans:
        names = ", ".join(str(s.index) for s in orphans[:6])
        points.append(
            f"{plural(len(orphans), 'disco oculto', 'discos ocultos')} con datos que el emulador no puede "
            f"seleccionar (posición {names})."
        )
    if serious:
        points.append(f"{plural(len(serious), 'problema grave', 'problemas graves')} por revisar.")
    if warnings:
        points.append(f"{plural(len(warnings), 'aviso', 'avisos')}.")

    steps = [NextStep("Ver los disquetes", PAGE_FLOPPIES)]
    if serious or warnings:
        steps.insert(0, NextStep("Revisar y reparar", PAGE_REPAIR))
    steps.append(NextStep("Hacer una copia de seguridad", PAGE_CLONE))

    if serious:
        return Summary("bad", "Se han encontrado problemas", points, steps)
    if warnings:
        return Summary("warn", "Se han encontrado avisos", points, steps)
    return Summary("ok", "La estructura es correcta", points, steps)
