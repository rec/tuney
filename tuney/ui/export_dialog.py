from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from ..app.export_job import ExportJob
from ..app.platform_info import report_error

if TYPE_CHECKING:
    from .main_window import MainWindow


class ExportDialog(QProgressDialog):
    def __init__(
        self,
        window: MainWindow,
        path: Path,
        title: str,
        presets: list[str] | None = None,
    ) -> None:
        super().__init__('Preparing export', 'Cancel', 0, 100, window)
        self.main_window = window
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAutoClose(False)
        self.setAutoReset(False)
        self.setMinimumDuration(0)
        self.job = ExportJob(path, window.app, presets)
        self.polling = False
        window.export_dialog = self
        window._is_saving = True
        self.canceled.connect(self.job.cancel)
        window.qt_app.aboutToQuit.connect(self.shutdown)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(50)
        self.show()

    def poll(self) -> None:
        if self.polling:
            return
        self.polling = True
        try:
            try:
                finished = self.job.poll()
            except TimeoutError as error:
                self.hide()
                self.main_window._is_saving = False
                self.main_window.export_dialog = None
                self.timer.setInterval(1000)
                self.timer.timeout.disconnect(self.poll)
                self.timer.timeout.connect(self.reap)
                QMessageBox.critical(self.main_window, self.windowTitle(), str(error))
                return
            if not finished:
                self.setLabelText(self.job.update.message)
                self.setValue(self.job.update.percent)
                return
            self.timer.stop()
            self.main_window._is_saving = False
            self.main_window._has_focus = False
            self.main_window.export_dialog = None
            self.hide()
            if self.job.update.error:
                QMessageBox.critical(
                    self.main_window, self.windowTitle(), self.job.update.error
                )
            self.deleteLater()
        finally:
            self.polling = False

    def reap(self) -> None:
        if self.job.poll():
            self.timer.stop()
            self.deleteLater()

    def shutdown(self) -> None:
        self.timer.stop()
        was_finished = self.job.finished
        self.job.close()
        if not was_finished and self.job.update.error:
            report_error(f'Export incomplete: {self.job.update.error}')
