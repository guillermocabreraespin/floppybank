"""Reparación: diagnóstico, plan seleccionable, previsualización, ensayo y aplicación."""
from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...analysis.summary import friendly
from ...core.audit import default_dir
from ...core.errors import FloppyBankError
from ...ops import repair as rp
from ...ops.imaging import check_free_space, copy_to_working_image
from ..session import Session
from ..theme import SEVERITY_COLORS, human_size
from ..widgets import h1, h2, make_table, mono_font, muted, table_item
from ..workers import JobBar


class RepairPage(QWidget):
    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        self.plan: rp.RepairPlan | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(h1("Reparación"))
        lay.addWidget(muted("1 Analizar · 2 Identificar daños · 3 Elegir reparaciones · 4 Previsualizar · 5 Ensayar en copia · 6 Aplicar · 7 Verificar"))

        row = QHBoxLayout()
        self.backup = QLineEdit()
        self.backup.setPlaceholderText("Carpeta con copias FLOPPYnnn (opcional): fuente de recuperación")
        pick = QPushButton("Elegir…")
        pick.clicked.connect(self._pick_backup)
        self.analyze = QPushButton("Analizar y proponer")
        self.analyze.setObjectName("primary")
        self.analyze.clicked.connect(self._analyze)
        report = QPushButton("Guardar informe…")
        report.clicked.connect(self._report)
        row.addWidget(self.backup, 1)
        row.addWidget(pick)
        row.addWidget(self.analyze)
        row.addWidget(report)
        lay.addLayout(row)

        split = QSplitter(Qt.Orientation.Vertical)
        top = QWidget()
        t = QVBoxLayout(top)
        t.setContentsMargins(0, 0, 0, 0)
        t.addWidget(h2("Hallazgos"))
        self.findings = make_table(["Gravedad", "Posición", "Código", "Descripción"])
        t.addWidget(self.findings)
        split.addWidget(top)

        mid = QWidget()
        m = QVBoxLayout(mid)
        m.setContentsMargins(0, 0, 0, 0)
        m.addWidget(h2("Reparaciones posibles"))
        m.addWidget(muted("Solo se preseleccionan las que no pierden información. Lo que sustituye contenido debe marcarse a mano."))
        self.actions_table = make_table(["", "Acción", "Posición", "Afecta a", "Justificación", "Atención"])
        self.actions_table.itemSelectionChanged.connect(self._action_selected)
        m.addWidget(self.actions_table)
        split.addWidget(mid)

        bottom = QWidget()
        b = QVBoxLayout(bottom)
        b.setContentsMargins(0, 0, 0, 0)
        b.addWidget(h2("Previsualización y resultados"))
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(mono_font(10))
        b.addWidget(self.output)
        split.addWidget(bottom)
        split.setSizes([230, 230, 220])
        lay.addWidget(split, 1)

        buttons = QHBoxLayout()
        self.preview_btn = QPushButton("Previsualizar cambios")
        self.preview_btn.clicked.connect(self._preview)
        self.trial_btn = QPushButton("Ensayar en una copia")
        self.trial_btn.clicked.connect(self._trial)
        self.apply_btn = QPushButton("Aplicar al objetivo…")
        self.apply_btn.setObjectName("danger")
        self.apply_btn.clicked.connect(self._apply)
        buttons.addWidget(self.preview_btn)
        buttons.addWidget(self.trial_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.apply_btn)
        lay.addLayout(buttons)
        self.job = JobBar()
        self.job.error.connect(lambda m: QMessageBox.warning(self, "Reparación", m))
        lay.addWidget(self.job)

        session.analysisChanged.connect(self._show_findings)
        session.readOnlyChanged.connect(self._read_only_changed)
        self._read_only_changed(session.read_only)

    def _read_only_changed(self, value: bool) -> None:
        self.apply_btn.setEnabled(not value)
        self.apply_btn.setToolTip("Desactive el modo de solo lectura para aplicar" if value else "")

    def _pick_backup(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Carpeta de copias", self.backup.text())
        if d:
            self.backup.setText(d)

    def _analyze(self) -> None:
        s = self.session
        if s.source is None:
            QMessageBox.information(self, "Reparación", "Abra primero un dispositivo o una imagen")
            return
        text = self.backup.text().strip()
        try:
            s.load_backups(Path(text) if text else None)
        except OSError as exc:
            QMessageBox.critical(self, "Copias", str(exc))
            return
        self.job.start(
            "Analizando…",
            lambda c, p: s.run_analysis(cancel=c, progress=p),
            self._analysis_done,
        )

    def _analysis_done(self, result: tuple) -> None:
        self.session.set_analysis(result)
        self._build_plan()

    def _show_findings(self) -> None:
        d = self.session.diagnosis
        if not d:
            return
        rows = sorted(d.findings, key=lambda f: ["crítico", "error", "aviso", "info"].index(f.severity.value))
        self.findings.setRowCount(len(rows))
        for r, f in enumerate(rows):
            self.findings.setItem(r, 0, table_item(f.severity.value, SEVERITY_COLORS[f.severity]))
            self.findings.setItem(r, 1, table_item("" if f.slot is None else f.slot))
            self.findings.setItem(r, 2, table_item(f.code))
            self.findings.setItem(r, 3, table_item(friendly(f.message) + (" (hipótesis)" if f.hypothesis else "")))
        self.findings.resizeColumnsToContents()
        self.findings.horizontalHeader().setStretchLastSection(True)

    def _build_plan(self) -> None:
        s = self.session
        if not (s.source and s.diagnosis):
            return
        self.plan = rp.propose(s.source, s.diagnosis, s.backups)
        self.actions_table.setRowCount(len(self.plan.actions))
        for r, a in enumerate(self.plan.actions):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            check.setCheckState(Qt.CheckState.Checked if a.selected else Qt.CheckState.Unchecked)
            self.actions_table.setItem(r, 0, check)
            self.actions_table.setItem(r, 1, table_item(friendly(a.title)))
            self.actions_table.setItem(r, 2, table_item("" if a.slot is None else a.slot))
            self.actions_table.setItem(r, 3, table_item(human_size(a.bytes_affected), align_right=True))
            self.actions_table.setItem(r, 4, table_item(friendly(a.rationale)))
            self.actions_table.setItem(r, 5, table_item(friendly(a.destructive_note), "#e5534b"))
        self.actions_table.resizeColumnsToContents()
        self.actions_table.setColumnWidth(4, 340)
        lines = [f"{len(self.plan.actions)} reparaciones posibles."]
        lines += [f"Aviso: {w}" for w in self.plan.warnings]
        self.output.setPlainText("\n".join(lines))

    def _sync_selection(self) -> rp.RepairPlan:
        if self.plan is None:
            raise FloppyBankError("Analice primero el objetivo")
        for r, a in enumerate(self.plan.actions):
            a.selected = self.actions_table.item(r, 0).checkState() == Qt.CheckState.Checked
        return self.plan

    def _action_selected(self) -> None:
        r = self.actions_table.currentRow()
        if self.plan and 0 <= r < len(self.plan.actions):
            a = self.plan.actions[r]
            self.output.setPlainText(f"{a.title}\n\n{a.rationale}\n{a.destructive_note}\n\n{len(a.writes)} escrituras")

    def _preview(self) -> None:
        try:
            plan = self._sync_selection()
            assert self.session.source is not None
            entries = rp.preview(self.session.source, plan)
        except FloppyBankError as exc:
            QMessageBox.warning(self, "Previsualizar", str(exc))
            return
        lines = []
        total = 0
        for p in entries:
            total += p.changed_sectors
            lines.append(
                f"{p.offset:#012x}  {p.length:8d} B  cambian {p.changed_bytes:8d} B en {p.changed_sectors:5d} sectores"
                f"{'  [sobrescribe datos]' if p.overwrites_nonblank else ''}  {p.description}"
            )
            lines += [f"    {off:#012x}: {a:02x} -> {b:02x}" for off, a, b in p.first_changes[:8]]
        lines.append(f"\nTotal: {total} sectores cambiarían. No se ha escrito nada.")
        self.output.setPlainText("\n".join(lines) if entries else "No hay acciones seleccionadas.")

    def _trial(self) -> None:
        """Copia el objetivo a un fichero temporal, aplica allí el plan y compara el resultado."""
        s = self.session
        if s.source is None or s.target is None:
            return
        try:
            plan = self._sync_selection()
            plan.selected_writes()
        except FloppyBankError as exc:
            QMessageBox.warning(self, "Ensayo", str(exc))
            return
        source_path = s.target.backup_image or (None if s.target.is_device else Path(s.target.path))
        if source_path is None:
            QMessageBox.information(
                self, "Ensayo",
                "Para ensayar con un dispositivo, cree primero una copia en Clonación y ábrala como imagen.",
            )
            return
        work_dir = default_dir() / "trials"
        work_dir.mkdir(parents=True, exist_ok=True)

        def work(cancel, progress):  # type: ignore[no-untyped-def]
            check_free_space(work_dir, source_path.stat().st_blocks * 512)
            with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
                copy = copy_to_working_image(source_path, Path(tmp) / "ensayo.img")
                return rp.trial_on_copy(copy, plan, Path(tmp) / "journal", s.backups)

        self.job.start("Ensayando en una copia…", work, self._trial_done)

    def _trial_done(self, res: rp.VerificationResult) -> None:
        lines = [
            "Ensayo sobre copia temporal, ya eliminada.",
            f"Hallazgos antes: {res.before_counts}",
            f"Hallazgos después: {res.after_counts}",
            f"Fuera de lo planificado no ha cambiado nada: {'sí' if res.untouched_ok else 'NO'}",
        ]
        if res.remaining:
            lines.append("Quedarían sin resolver:")
            lines += [f"  · {m}" for m in res.remaining]
        lines.append("Estructura coherente tras el ensayo." if res.ok else "El ensayo deja problemas pendientes.")
        self.output.setPlainText("\n".join(lines))

    def _apply(self) -> None:
        try:
            plan = self._sync_selection()
            journal = self.session.apply_plan_guarded(plan, self)
        except (FloppyBankError, OSError) as exc:
            QMessageBox.critical(self, "Aplicar", str(exc))
            return
        if journal is None:
            return
        self.output.setPlainText(f"Aplicado y verificado por relectura.\nDiario de deshacer: {journal}\nVolviendo a analizar…")
        self._analyze()

    def _report(self) -> None:
        d = self.session.diagnosis
        if not d:
            QMessageBox.information(self, "Informe", "Analice primero el objetivo")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Guardar informe", "diagnostico.json", "JSON (*.json)")
        if path:
            rp.write_report(d, self.plan, Path(path))
            self.session.audit.record("informe", self.session.target.path if self.session.target else "", salida=path)
            self.session.logChanged.emit()
