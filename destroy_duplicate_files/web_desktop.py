"""Start and stop the optional browser interface from the desktop app."""

import json
import sys

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QMenu, QMessageBox


class WebMenu(QMenu):
    def __init__(self, window):
        super().__init__("&Web UI", window.menuBar())
        self.owner = window
        self.connection = None
        self.enable_action = self.addAction("Enable Web UI")
        self.enable_action.setCheckable(True)
        self.enable_action.triggered.connect(self._toggle)
        self.details_action = self.addAction("Connection details")
        self.details_action.setEnabled(False)
        self.details_action.triggered.connect(self._show_connection)
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self._read_connection)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)

    def _toggle(self, enabled: bool) -> None:
        if enabled:
            self.process.start(sys.executable, ["-m", "destroy_duplicate_files.web", "--connection-json"])
        else:
            self.stop()

    def _read_connection(self) -> None:
        if self.process.canReadLine():
            self.connection = json.loads(bytes(self.process.readLine()))
            self.details_action.setEnabled(True)
            self._show_connection()

    def _show_connection(self) -> None:
        if self.connection is None:
            return
        info = self.connection
        dialog = QMessageBox(self.owner)
        dialog.setWindowTitle("Web UI")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"{info['url']}\n\nUsername: {info['username']}\nPassword: {info['password']}")
        dialog.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dialog.exec()

    def _process_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._finished()

    def _finished(self) -> None:
        was_enabled = self.enable_action.isChecked()
        self.enable_action.setChecked(False)
        self.details_action.setEnabled(False)
        self.connection = None
        if was_enabled:
            error = bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace").strip()
            QMessageBox.warning(self.owner, "Web UI stopped", error or self.process.errorString())

    def stop(self) -> None:
        self.enable_action.setChecked(False)
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(1000):
                self.process.kill()
                self.process.waitForFinished(1000)
