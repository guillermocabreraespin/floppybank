"""Registro: historial de operaciones y comprobación de la cadena de auditoría."""
from __future__ import annotations

import json

from PySide6.QtWidgets import (
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt

from ...core.audit import default_dir
from ..session import Session
from ..theme import DANGER, OK
from ..widgets import h1, make_table, mono_font, muted, table_item


class LogPage(QWidget):
    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(h1("Registro"))
        lay.addWidget(muted(f"Auditoría encadenada por hash en {session.audit.path}. Diarios de deshacer en {default_dir() / 'journals'}."))
        row = QHBoxLayout()
        refresh = QPushButton("Actualizar")
        refresh.clicked.connect(self.refresh)
        check = QPushButton("Comprobar integridad del registro")
        check.clicked.connect(self._verify)
        self.status = muted("")
        row.addWidget(refresh)
        row.addWidget(check)
        row.addWidget(self.status, 1)
        lay.addLayout(row)
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = make_table(["Fecha", "Usuario", "Acción", "Objetivo", "Resultado"])
        self.table.itemSelectionChanged.connect(self._selected)
        split.addWidget(self.table)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(mono_font(10))
        split.addWidget(self.detail)
        split.setSizes([420, 200])
        lay.addWidget(split, 1)
        self.entries: list[dict] = []  # type: ignore[type-arg]
        session.logChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self.entries = list(reversed(self.session.audit.entries()))
        self.table.setRowCount(len(self.entries))
        for r, e in enumerate(self.entries):
            for c, key in enumerate(("ts", "user", "action", "target", "result")):
                self.table.setItem(r, c, table_item(e.get(key, "")))
        self.table.resizeColumnsToContents()

    def _selected(self) -> None:
        r = self.table.currentRow()
        if 0 <= r < len(self.entries):
            self.detail.setPlainText(json.dumps(self.entries[r], indent=2, ensure_ascii=False))

    def _verify(self) -> None:
        ok, n = self.session.audit.verify_chain()
        if ok:
            self.status.setText(f"Cadena íntegra: {n} entradas")
            self.status.setStyleSheet(f"color: {OK};")
        else:
            self.status.setText(f"Registro alterado en la línea {n}")
            self.status.setStyleSheet(f"color: {DANGER};")
            QMessageBox.warning(self, "Registro", f"La cadena se rompe en la línea {n}: alguien ha modificado el fichero.")
