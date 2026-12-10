"""Operaciones largas en hilos, con progreso y cancelación."""
from __future__ import annotations

import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from ..core.blockio import CancelToken
from ..core.errors import Cancelled


class _Runner(QObject):
    progress = Signal(object, object)
    finished = Signal(object)
    failed = Signal(str, str)
    cancelled = Signal()

    def __init__(self, fn: Callable[[CancelToken, Callable[[int, int], None]], Any], token: CancelToken) -> None:
        super().__init__()
        self.fn = fn
        self.token = token

    def run(self) -> None:
        try:
            result = self.fn(self.token, lambda d, t: self.progress.emit(d, t))
        except Cancelled:
            self.cancelled.emit()
        except Exception as exc:  # noqa: BLE001 - se muestra al usuario, no se oculta
            self.failed.emit(str(exc), traceback.format_exc())
        else:
            self.finished.emit(result)


class JobBar(QWidget):
    """Barra de operación: estado, progreso y botón de cancelar."""

    done = Signal(object)
    error = Signal(str)
    wasCancelled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel("")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.clicked.connect(self._cancel)
        lay.addWidget(self.label)
        lay.addWidget(self.bar, 1)
        lay.addWidget(self.cancel_btn)
        self.setVisible(False)
        self._thread: QThread | None = None
        self._runner: _Runner | None = None
        self._token: CancelToken | None = None
        self._on_done: Callable[[Any], None] | None = None
        self._on_error: Callable[[str], None] | None = None

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def start(
        self,
        title: str,
        fn: Callable[[CancelToken, Callable[[int, int], None]], Any],
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> bool:
        if self.busy:
            return False
        self.label.setText(title)
        self.bar.setValue(0)
        self.setVisible(True)
        self.cancel_btn.setEnabled(True)
        self._token = CancelToken()
        self._on_done = on_done
        self._on_error = on_error
        thread = QThread(self)
        runner = _Runner(fn, self._token)
        runner.moveToThread(thread)
        thread.started.connect(runner.run)
        runner.progress.connect(self._progress)
        runner.finished.connect(self._finished)
        runner.failed.connect(self._failed)
        runner.cancelled.connect(self._cancelled)
        self._thread, self._runner = thread, runner
        thread.start()
        return True

    def _cancel(self) -> None:
        if self._token:
            self._token.cancel()
            self.label.setText("Cancelando…")
            self.cancel_btn.setEnabled(False)

    def _progress(self, done: int, total: int) -> None:
        if total:
            self.bar.setValue(int(1000 * done / total))

    def _cleanup(self) -> None:
        if self._thread:
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
        self._thread = self._runner = None
        self.setVisible(False)

    def _finished(self, result: Any) -> None:
        cb = self._on_done
        self._cleanup()
        if cb:
            cb(result)

    def _failed(self, message: str, tb: str) -> None:
        import logging

        logging.getLogger("floppybank").error("%s\n%s", message, tb)
        cb = self._on_error
        self._cleanup()
        if cb:
            cb(message)
        else:
            self.error.emit(message)

    def _cancelled(self) -> None:
        self._cleanup()
        self.wasCancelled.emit()
