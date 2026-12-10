"""Inicio: qué quiere hacer el usuario y cómo está lo que tiene abierto."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...analysis.summary import describe_device, friendly, summarize
from ...core.devices import list_devices, lsblk_snapshot
from ...core.errors import FloppyBankError
from ..session import Session
from ..theme import LEVEL_FRAMES, human_size
from ..widgets import h1, h2, muted

TASKS = [
    ("Ver mis USB y sus particiones", "Cómo está organizado cada USB conectado", 1),
    ("Ver y gestionar los disquetes", "Exportar, importar, renombrar o formatear", 2),
    ("Comprobar y reparar", "Buscar problemas y solucionarlos con seguridad", 4),
    ("Copia de seguridad", "Guardar un USB completo o restaurarlo", 5),
    ("Convertir una imagen", "Cambiar entre .dsk, .img, .ima, .imd y otros", 6),
]


class HomePage(QWidget):
    navigate = Signal(int)
    openImage = Signal()
    showDevice = Signal(str)

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.setObjectName("page")
        self.session = session
        self._snapshot = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        lay.addWidget(h1("¿Qué quiere hacer?"))

        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (title, sub, page) in enumerate(TASKS):
            b = QPushButton(f"{title}\n{sub}")
            b.setObjectName("taskButton")
            b.setMinimumHeight(72)
            b.clicked.connect(lambda _=False, p=page: self.navigate.emit(p))
            grid.addWidget(b, i // 3, i % 3)
        image = QPushButton("Abrir una imagen guardada\nTrabajar sin el USB conectado")
        image.setObjectName("taskButton")
        image.setMinimumHeight(72)
        image.clicked.connect(self.openImage)
        grid.addWidget(image, 1, 2)
        lay.addLayout(grid)

        self.status_frame = QFrame()
        sf = QVBoxLayout(self.status_frame)
        sf.setContentsMargins(14, 10, 14, 10)
        self.status_title = QLabel("")
        self.status_title.setObjectName("h2")
        self.status_points = QLabel("")
        self.status_points.setWordWrap(True)
        self.steps_row = QHBoxLayout()
        sf.addWidget(self.status_title)
        sf.addWidget(self.status_points)
        sf.addLayout(self.steps_row)
        self.status_frame.setVisible(False)
        lay.addWidget(self.status_frame)

        lay.addWidget(h2("USB conectados"))
        self.devices = QListWidget()
        self.devices.setObjectName("deviceList")
        self.devices.itemClicked.connect(self._device_clicked)
        lay.addWidget(self.devices, 1)
        self.no_devices = muted("No hay ningún USB conectado. Aparecerá aquí en cuanto lo conecte.")
        lay.addWidget(self.no_devices)

        session.analysisChanged.connect(self.refresh)
        session.targetChanged.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.setInterval(2500)
        self.timer.timeout.connect(self.refresh_devices)
        self.timer.start()
        self.refresh_devices()

    def refresh_devices(self) -> None:
        try:
            snapshot = lsblk_snapshot()
            if snapshot == self._snapshot:
                return
            devs = list_devices(snapshot=snapshot)
        except FloppyBankError as exc:
            self.no_devices.setText(str(exc))
            return
        self._snapshot = snapshot
        self.devices.clear()
        for d in devs:
            name = f"{d.vendor} {d.model}".strip() or d.path
            item = QListWidgetItem(f"{name} · {human_size(d.size)} · {d.path}\n{describe_device(d)}")
            item.setData(Qt.ItemDataRole.UserRole, d.path)
            self.devices.addItem(item)
        self.no_devices.setVisible(not devs)

    def _device_clicked(self, item: QListWidgetItem) -> None:
        self.showDevice.emit(item.data(Qt.ItemDataRole.UserRole))

    def refresh(self) -> None:
        s = self.session
        if not (s.target and s.bank and s.diagnosis):
            self.status_frame.setVisible(False)
            return
        summary = summarize(s.bank, s.diagnosis)
        self.status_frame.setObjectName(LEVEL_FRAMES[summary.level])
        self.status_frame.style().unpolish(self.status_frame)
        self.status_frame.style().polish(self.status_frame)
        self.status_title.setText(summary.title)
        self.status_points.setText(f"{s.target.display}\n" + "\n".join(friendly(p) for p in summary.points))
        while self.steps_row.count():
            child = self.steps_row.takeAt(0)
            widget = child.widget()
            if widget:
                widget.deleteLater()
        for step in summary.next_steps:
            b = QPushButton(step.text)
            page = step.page
            b.clicked.connect(lambda _=False, p=page: self.navigate.emit(p))
            self.steps_row.addWidget(b)
        self.steps_row.addStretch(1)
        self.status_frame.setVisible(True)
