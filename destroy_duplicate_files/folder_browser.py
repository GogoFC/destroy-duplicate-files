"""Read-only, side-by-side browsing of matching trees."""

from pathlib import Path

from PySide6.QtCore import QDir, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QFileSystemModel, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QSplitter, QTreeView, QVBoxLayout, QWidget,
)


def open_local_path(path: Path, parent: QWidget) -> None:
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        QMessageBox.warning(parent, "Could not open path", str(path))


class FolderPairBrowser(QWidget):
    finished = Signal()

    def __init__(self):
        super().__init__()
        self.roots: tuple[Path, ...] = ()
        self.relative = Path()
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        back = QPushButton("Back to folder pairs")
        back.clicked.connect(self.finished)
        self.up = QPushButton("Up one level")
        self.up.clicked.connect(self._up)
        actions.addWidget(back)
        actions.addWidget(self.up)
        actions.addStretch()
        layout.addLayout(actions)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        self.labels = []
        self.views = []
        self.models = []
        for _ in range(2):
            pane = QWidget()
            columns = QVBoxLayout(pane)
            columns.setContentsMargins(0, 0, 0, 0)
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            columns.addWidget(label)
            view = QTreeView()
            self.models.append(QFileSystemModel(view))
            model = self.models[-1]
            model.setFilter(QDir.Filter.Dirs | QDir.Filter.Files | QDir.Filter.Hidden
                            | QDir.Filter.NoDotAndDotDot | QDir.Filter.NoSymLinks)
            view.setModel(model)
            view.setRootIsDecorated(False)
            view.setItemsExpandable(False)
            view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            view.setAlternatingRowColors(True)
            view.activated.connect(self._activated)
            view.setColumnHidden(2, True)
            view.setColumnWidth(0, 250)
            columns.addWidget(view)
            self.labels.append(label)
            self.views.append(view)
            splitter.addWidget(pane)
        splitter.setSizes([1, 1])
        layout.addWidget(splitter)

    def open_pair(self, first: Path, second: Path) -> None:
        self.roots = (first, second)
        self._open_level(Path())

    def _open_level(self, relative: Path) -> None:
        self.relative = relative
        self.up.setEnabled(bool(relative.parts))
        for root, model, view, label in zip(self.roots, self.models, self.views, self.labels):
            path = root / relative
            label.setText(str(path))
            label.setToolTip(str(path))
            index = model.setRootPath(str(path))
            # A missing side must not fall back to the model's previous directory.
            available = index.isValid() and Path(model.rootPath()) == path
            view.setVisible(available)
            if available:
                view.setRootIndex(index)
            else:
                label.setText(f"{path}\nFolder unavailable")

    def _up(self) -> None:
        self._open_level(self.relative.parent)

    def _activated(self, index) -> None:
        if index.isValid():
            model = index.model()
            info = model.fileInfo(index)
            if info.isSymLink() or info.isJunction():
                return
            if info.isDir():
                self._open_level(self.relative / info.fileName())
            elif info.isFile():
                open_local_path(Path(info.absoluteFilePath()), self)
