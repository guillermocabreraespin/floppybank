"""Ventana principal."""
from __future__ import annotations

import sys

from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.audit import setup_logging
from ..core.errors import FloppyBankError
from . import theme
from .pages.clone import ClonePage
from .pages.convert import ConvertPage
from .pages.devices import DevicesPage
from .pages.floppies import FloppiesPage
from .pages.home import HomePage
from .pages.log import LogPage
from .pages.repair import RepairPage
from .pages.reverse import ReversePage
from .session import Session
from .workers import JobBar

NAV = ["Inicio", "Dispositivos", "Disquetes", "Ingeniería inversa", "Reparación", "Clonación", "Conversión", "Registro"]


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"FloppyBank {__version__}")
        self.resize(1280, 820)
        self.session = Session()

        root = QWidget()
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        nav = QWidget()
        nav.setObjectName("nav")
        nav.setFixedWidth(190)
        nav_lay = QVBoxLayout(nav)
        nav_lay.setContentsMargins(0, 0, 0, 0)
        nav_lay.setSpacing(0)
        title = QLabel("FloppyBank")
        title.setObjectName("appTitle")
        sub = QLabel("Emuladores USB de disquete")
        sub.setObjectName("appSub")
        nav_lay.addWidget(title)
        nav_lay.addWidget(sub)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for i, name in enumerate(NAV):
            b = QPushButton(name)
            b.setObjectName("navButton")
            b.setCheckable(True)
            self.group.addButton(b, i)
            nav_lay.addWidget(b)
        nav_lay.addStretch(1)
        self.ro_check = QCheckBox("Solo lectura")
        self.ro_check.setChecked(True)
        self.ro_check.setStyleSheet("padding: 12px 16px;")
        self.ro_check.setToolTip("Mientras esté marcado, el programa no puede modificar ningún USB ni imagen.")
        self.ro_check.clicked.connect(self._toggle_read_only)
        nav_lay.addWidget(self.ro_check)
        outer.addWidget(nav)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.banner = QFrame()
        self.banner.setObjectName("bannerDanger")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(16, 8, 16, 8)
        bl.addWidget(QLabel("Escritura habilitada. Cada operación sigue exigiendo previsualización y confirmación."))
        self.banner.setVisible(False)
        rl.addWidget(self.banner)

        self.stack = QStackedWidget()
        self.home = HomePage(self.session)
        self.devices = DevicesPage(self.session)
        self.floppies = FloppiesPage(self.session)
        self.reverse = ReversePage(self.session)
        self.repair = RepairPage(self.session)
        self.clone = ClonePage(self.session)
        self.convert = ConvertPage(self.session)
        self.log = LogPage(self.session)
        for page in (self.home, self.devices, self.floppies, self.reverse, self.repair, self.clone, self.convert, self.log):
            self.stack.addWidget(page)
        rl.addWidget(self.stack, 1)
        self.job = JobBar()
        self.job.setContentsMargins(16, 6, 16, 6)
        self.job.error.connect(lambda m: QMessageBox.warning(self, "Operación", m))
        rl.addWidget(self.job)
        outer.addWidget(right, 1)
        self.setCentralWidget(root)

        self.group.idClicked.connect(self.go)
        self.home.navigate.connect(self.go)
        self.home.openImage.connect(self.open_image_dialog)
        self.home.showDevice.connect(self._show_device)
        self.devices.navigate.connect(self.go)
        self.devices.targetLost.connect(self._target_lost)
        self.devices.openPath.connect(self.open_target)
        self.devices.slotChosen.connect(self._slot_chosen)
        self.session.targetChanged.connect(self._update_status)
        self.session.analysisChanged.connect(self._update_status)
        self.go(0)
        self._update_status()

    def go(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        btn = self.group.button(index)
        if btn:
            btn.setChecked(True)

    def _show_device(self, path: str) -> None:
        self.devices.select_path(path)
        self.go(1)

    def _target_lost(self) -> None:
        """El USB abierto se ha desconectado: no quedan lecturas válidas sobre él."""
        if self.job.busy:
            return
        self.session.close_target()
        self.session.targetChanged.emit()
        self.session.analysisChanged.emit()
        self.statusBar().showMessage("El USB que se estaba analizando se ha desconectado", 8000)

    def _update_status(self) -> None:
        t = self.session.target
        mode = "solo lectura" if self.session.read_only else "ESCRITURA HABILITADA"
        self.statusBar().showMessage(f"{t.display if t else 'Nada abierto'} · {mode}")

    def open_image_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Imagen del dispositivo", "", "Imágenes (*.img *.bin *.raw);;Todos (*)"
        )
        if path:
            self.open_target(path)

    def open_target(self, path: str) -> None:
        try:
            self.session.open_target(path)
        except (FloppyBankError, OSError) as exc:
            QMessageBox.critical(self, "Abrir", str(exc))
            return
        self.go(1)
        self.job.start(
            f"Analizando {path}…",
            lambda c, p: self.session.run_analysis(cancel=c, progress=p),
            self.session.set_analysis,
        )

    def _slot_chosen(self, index: int) -> None:
        self.floppies.select_slot(index)
        self.reverse.show_slot(index)

    def _toggle_read_only(self, checked: bool) -> None:
        if not checked:
            answer = QMessageBox.warning(
                self,
                "Habilitar escritura",
                "Hasta ahora nada puede modificar el objetivo.\n\n"
                "Al habilitar la escritura, las operaciones podrán modificar imágenes y dispositivos. "
                "Cada una seguirá pidiendo previsualización y confirmación.\n\n¿Continuar?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.ro_check.setChecked(True)
                return
        self.session.set_read_only(checked)
        self.banner.setVisible(not checked)
        self._update_status()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.session.close_target()
        super().closeEvent(event)


def main() -> int:
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName("FloppyBank")
    app.setStyle("Fusion")
    app.setStyleSheet(theme.STYLESHEET)
    win = MainWindow()
    win.show()
    if len(sys.argv) > 1:
        win.open_target(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
