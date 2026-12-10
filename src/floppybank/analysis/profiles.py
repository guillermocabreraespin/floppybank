"""Perfiles de máquina: expectativas específicas sobre el contenido de los disquetes.

El perfil KEBA procede de comparar discos formateados por el propio control
(slots 1 y 300 de la muestra, ``ec88_28055.dsk``) con los reconstruidos en Windows.
Que la máquina *exija* estos rasgos es una hipótesis: solo puede confirmarse en el
hardware real. Por eso los hallazgos se emiten como advertencias, no como errores.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..fs.fat import DirEntry, FatReport

KEBA_OEM = b"BMK  3.3"
#: Orden observado en las copias originales (discos.zip) para los discos de datos.
SGM_ORDER = ["GRAFIK.BIN", "CMPTXT.CFG", "SPC.CFG", "PDGRAF.CFG", "PDPROT.CFG", "TEXT.BIN", "PARAM.BIN"]
#: Etiqueta original con sus bytes reales: ``KEBA\0`` y resto indefinido.
KEBA_LABEL_PREFIX = b"KEBA\x00"


@dataclass
class ProfileFinding:
    code: str
    message: str
    hypothesis: bool = True


def parse_info(data: bytes) -> tuple[str, str, str] | None:
    """Campos de INFO: (tipo de disco, control, nº de máquina).

    Posiciones observadas en todas las muestras: 0-20, 42-61 y 62-82, relleno con espacios.
    """
    if len(data) != 82:
        return None
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        return None
    return text[:42].split("*", 1)[0].strip(), text[42:62].strip(), text[62:].strip()


def _root_entries(report: FatReport) -> list[DirEntry]:
    return [e for e in report.entries if "/" not in e.path and not e.deleted]


def looks_like_keba(report: FatReport) -> bool:
    """Un disco parece KEBA si tiene su etiqueta, su INFO o sus ficheros característicos."""
    names = {e.name.upper() for e in _root_entries(report)}
    if report.bpb is not None and report.bpb.oem == KEBA_OEM:
        return True
    if "EBIAS.BIN" in names or "KEBA" in names:
        return True
    return any(e.raw_name.startswith(KEBA_LABEL_PREFIX) for e in report.entries)


def check_keba(report: FatReport) -> list[ProfileFinding]:
    """Diferencias con un disco escrito por el control original."""
    out: list[ProfileFinding] = []
    if not looks_like_keba(report):
        return out
    root = _root_entries(report)
    by_name = {e.name.upper(): e for e in root}

    info = by_name.get("INFO")
    if info is None:
        out.append(
            ProfileFinding(
                "KEBA_NO_INFO",
                "Falta el fichero INFO (oculto y de solo lectura) con el tipo de disco, "
                "la versión de control y el número de máquina",
            )
        )
    elif info.attr & 0x03 != 0x03:
        out.append(
            ProfileFinding(
                "KEBA_INFO_ATTR",
                f"INFO tiene atributos {info.attr:#04x}; en los originales es 0x03",
            )
        )
    keba = by_name.get("KEBA")
    if keba is not None and not keba.is_volume:
        out.append(
            ProfileFinding(
                "KEBA_LABEL_AS_FILE",
                "KEBA es un fichero de 0 bytes y no una etiqueta de volumen; lo más probable es "
                "que la etiqueta original se convirtiera en fichero al exportar e importar",
            )
        )
    if not any(e.is_volume and e.raw_name.startswith(KEBA_LABEL_PREFIX) for e in root):
        out.append(ProfileFinding("KEBA_NO_LABEL", "La etiqueta de volumen no es la original KEBA"))
    if any(e.name.lower().startswith("system volume") or e.raw_name.startswith(b"SYSTEM~1") for e in root):
        out.append(
            ProfileFinding(
                "HOST_ARTIFACTS",
                "Hay una carpeta System Volume Information creada por Windows al montar la unidad",
                hypothesis=False,
            )
        )
    if report.bpb is not None and report.bpb.oem != KEBA_OEM:
        out.append(
            ProfileFinding(
                "KEBA_OEM",
                f"OEM {report.bpb.oem!r}; los discos del control usan {KEBA_OEM!r}",
            )
        )
    return out
