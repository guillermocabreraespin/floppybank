"""Conversión: identificar por contenido y convertir solo lo que es fiable."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...core.errors import FloppyBankError, SafetyError
from ...core.layout import GEOMETRIES, GEOMETRY_BY_KEY
from ...formats.imagefile import (
    compare_bytes,
    inspect_image,
    load_raw,
    pad_to_geometry,
    raw_to_imd,
    raw_to_vhd,
)
from ..session import Session
from ..widgets import h1, mono_font, muted
from .floppies import IMAGE_FILTER, describe_image

OUTPUTS = [
    ("Crudo .dsk", ".dsk"),
    ("Crudo .img", ".img"),
    ("Crudo .ima", ".ima"),
    ("Crudo .flp", ".flp"),
    ("Crudo .vfd", ".vfd"),
    ("ImageDisk .imd", ".imd"),
    ("VHD fijo .vhd", ".vhd"),
]


class ConvertPage(QWidget):
    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(h1("Conversión"))
        lay.addWidget(muted(
            ".dsk, .img, .ima, .flp y .vfd son el mismo volcado sector a sector: convertir entre ellos no cambia los datos. "
            "IMD y VHD fijo se leen y escriben sin pérdida. CPC DSK/EDSK, Teledisk, CopyQM, SCP y HFE se identifican pero "
            "no se convierten, porque no hay garantía de un resultado correcto."
        ))
        box = QGroupBox("Convertir")
        form = QFormLayout(box)
        self.input = QLineEdit()
        pick = QPushButton("Elegir…")
        pick.clicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(self.input, 1)
        row.addWidget(pick)
        form.addRow("Origen", row)
        self.format = QComboBox()
        for name, ext in OUTPUTS:
            self.format.addItem(name, ext)
        form.addRow("Formato de salida", self.format)
        self.geometry = QComboBox()
        self.geometry.addItem("Deducir del origen", None)
        for g in GEOMETRIES:
            self.geometry.addItem(g.name, g.key)
        form.addRow("Geometría", self.geometry)
        go = QPushButton("Convertir y verificar…")
        go.setObjectName("primary")
        go.clicked.connect(self._convert)
        form.addRow(go)
        lay.addWidget(box)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(mono_font(10))
        lay.addWidget(self.output, 1)

    def _pick(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, "Origen", "", IMAGE_FILTER)
        if p:
            self.input.setText(p)
            try:
                self.output.setPlainText(describe_image(Path(p)))
            except FloppyBankError as exc:
                self.output.setPlainText(str(exc))

    def _convert(self) -> None:
        try:
            src = Path(self.input.text().strip())
            info = inspect_image(src)
            if not info.convertible:
                raise FloppyBankError(f"{info.kind.value}: {'; '.join(info.notes)}")
            key = self.geometry.currentData()
            geo = GEOMETRY_BY_KEY[key] if key else info.geometry
            ext = self.format.currentData()
            dst, _ = QFileDialog.getSaveFileName(self, "Destino", str(src.with_suffix(ext)))
            if not dst:
                return
            out = Path(dst)
            if out.exists():
                raise SafetyError(f"{out} ya existe")
            raw = load_raw(src, info.kind)
            if ext == ".imd":
                if geo is None:
                    raise FloppyBankError("IMD requiere una geometría conocida: elija una")
                padded = pad_to_geometry(raw, geo)
                out.write_bytes(raw_to_imd(padded, geo))
                reference = padded
            elif ext == ".vhd":
                out.write_bytes(raw_to_vhd(raw, geo))
                reference = raw
            else:
                reference = pad_to_geometry(raw, geo) if geo else raw
                out.write_bytes(reference)
            diffs, _ = compare_bytes(reference, load_raw(out))
            if diffs:
                out.unlink()
                raise FloppyBankError(f"La verificación ha encontrado {diffs} bytes distintos: se descarta")
            note = ""
            if len(reference) != len(raw):
                note = f"\nSe ha completado con ceros hasta {len(reference)} B."
            self.output.setPlainText(f"Convertido y verificado sin diferencias: {out}{note}\n\n" + describe_image(out))
            self.session.audit.record("convertir", str(src), salida=str(out))
            self.session.logChanged.emit()
        except (FloppyBankError, OSError) as exc:
            QMessageBox.critical(self, "Conversión", str(exc))
