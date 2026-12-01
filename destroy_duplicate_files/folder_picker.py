"""Scan root entry and subfolder selection dialog."""

from pathlib import Path

from PySide6.QtCore import QDir, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFileSystemModel, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from .scanner import normalized_path


class FolderPicker(QWidget):
    exclusions_changed = Signal()

    def __init__(self, label: str, initial_path: Path | None):
        super().__init__()
        self.excluded: set[Path] = set()
        self.manual: set[Path] = set()
        self.include_hidden = False
        self.label = QLabel(label)
        self.path = QLineEdit(str(initial_path) if initial_path is not None else "")
        self.path.setPlaceholderText("Choose a folder to scan")
        self.label.setBuddy(self.path)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        self.recursive = QCheckBox("Include subfolders")
        self.recursive.setChecked(True)
        self.scope = QPushButton("Choose subfolders…")

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        for widget in (self.label, self.path, browse, self.recursive, self.scope):
            row.addWidget(widget, 1 if widget is self.path else 0)
        self.dialog = QDialog(self)
        self.dialog.setWindowTitle("Choose subfolders")
        dialog_layout = QVBoxLayout(self.dialog)
        self.root_label = QLabel()
        self.root_label.setTextFormat(Qt.TextFormat.PlainText)
        self.root_label.setWordWrap(True)
        dialog_layout.addWidget(self.root_label)
        bulk_actions = QHBoxLayout()
        self.select_all = QPushButton("Select all")
        self.deselect_all = QPushButton("Deselect all")
        for button in (self.select_all, self.deselect_all):
            button.setAutoDefault(False)
            button.setEnabled(False)
            button.clicked.connect(self._change_all)
            bulk_actions.addWidget(button)
        bulk_actions.addStretch()
        dialog_layout.addLayout(bulk_actions)
        self.folders = QListWidget()
        self.folders.setAccessibleName("Folders included in the scan")
        self.folders.itemChanged.connect(self._changed_item)
        dialog_layout.addWidget(self.folders, 1)
        actions = QHBoxLayout()
        exclude = QPushButton("Exclude nested folder…")
        exclude.setAutoDefault(False)
        exclude.clicked.connect(self._choose_exclusion)
        actions.addWidget(exclude)
        actions.addStretch()
        done = QPushButton("Done")
        done.setDefault(True)
        done.clicked.connect(self.dialog.accept)
        actions.addWidget(done)
        dialog_layout.addLayout(actions)

        self.model = QFileSystemModel(self)
        self.model.setFilter(QDir.Filter.Dirs | QDir.Filter.NoDotAndDotDot | QDir.Filter.Hidden | QDir.Filter.NoSymLinks)
        self.model.directoryLoaded.connect(self._directory_loaded)
        self.model.rowsInserted.connect(self._model_changed)
        self.model.rowsRemoved.connect(self._model_changed)
        self.scope.clicked.connect(self._open_dialog)
        self.path.textChanged.connect(self._path_changed)
        self.recursive.toggled.connect(self._path_changed)
        self._path_changed()

    def _root(self) -> Path | None:
        try:
            return normalized_path(self.path.text()) if self.path.text() else None
        except (OSError, RuntimeError):
            return None

    def active_exclusions(self) -> tuple[Path, ...]:
        root = self._root()
        return tuple(sorted(path for path in self.excluded if root is not None and path.is_relative_to(root)))

    def clear(self) -> None:
        self.path.clear()
        self.excluded.clear()
        self.manual.clear()
        self.folders.clear()
        self.root_label.clear()
        self.model.setRootPath("")

    def set_include_hidden(self, include: bool) -> None:
        self.include_hidden = include
        if self.dialog.isVisible():
            self._render()

    def _path_changed(self) -> None:
        enabled = bool(self.path.text()) and self.recursive.isChecked()
        self.scope.setEnabled(enabled)
        self.dialog.close()

    def _open_dialog(self) -> None:
        root = self._root()
        if root is None:
            return
        self.root_label.setText(f"Uncheck folders to exclude them from {root}")
        screen = self.window().screen().availableGeometry()
        self.dialog.setFixedSize(min(840, screen.width() * 9 // 10), min(680, screen.height() * 4 // 5))
        self.dialog.open()
        if Path(self.model.rootPath()) != root:
            self.folders.clear()
            self.model.setRootPath(str(root))
        self._render()

    def _directory_loaded(self, path: str) -> None:
        if self.dialog.isVisible() and self._root() == Path(path):
            self._render()

    def _model_changed(self, index, _first, _last) -> None:
        if index.isValid() and self.dialog.isVisible() and self._root() == Path(self.model.filePath(index)):
            self._render()

    def _render(self) -> None:
        root = self._root()
        if root is None:
            return
        paths = {path for path in self.manual | self.excluded if path != root and path.is_relative_to(root)}
        if Path(self.model.rootPath()) == root:
            index = self.model.index(str(root))
            if index.isValid():
                paths.update(Path(self.model.filePath(self.model.index(row, 0, index)))
                             for row in range(self.model.rowCount(index)))
        self.folders.blockSignals(True)
        scroll = self.folders.verticalScrollBar().value()
        self.folders.clear()
        can_select = can_deselect = False
        for path in sorted(paths, key=lambda item: str(item.relative_to(root)).casefold()):
            relative = path.relative_to(root)
            excluded_parent = any(parent in self.excluded for parent in path.parents if parent != path)
            hidden = self._is_hidden(relative)
            item = QListWidgetItem(str(relative))
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            if hidden or excluded_parent:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setToolTip(f"{path}\n{'Hidden folders are skipped.' if hidden else 'Parent folder is excluded.'}")
            checked = not (hidden or excluded_parent or path in self.excluded)
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            can_select |= not hidden and not checked
            can_deselect |= checked
            self.folders.addItem(item)
        self.folders.verticalScrollBar().setValue(scroll)
        self.folders.blockSignals(False)
        self.select_all.setEnabled(can_select)
        self.deselect_all.setEnabled(can_deselect)

    def _is_hidden(self, relative: Path) -> bool:
        return not self.include_hidden and any(part.startswith(".") for part in relative.parts)

    def _change_all(self) -> None:
        root = self._root()
        if root is None:
            return
        paths = {Path(self.folders.item(row).data(Qt.ItemDataRole.UserRole)) for row in range(self.folders.count())}
        paths = {path for path in paths if not self._is_hidden(path.relative_to(root))}
        if self.sender() is self.select_all:
            self.excluded.difference_update(paths)
        else:
            # Excluding a parent already covers its children. Keep any existing manual exclusions.
            self.excluded.update(path for path in paths if paths.isdisjoint(path.parents))
        self.exclusions_changed.emit()
        self._render()

    def _changed_item(self, item: QListWidgetItem) -> None:
        path = Path(item.data(Qt.ItemDataRole.UserRole))
        if item.checkState() == Qt.CheckState.Checked:
            self.excluded.discard(path)
        else:
            self.excluded.add(path)
        self.exclusions_changed.emit()
        QTimer.singleShot(0, self._render)

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a folder to scan", self.path.text())
        if path:
            self.path.setText(path)

    def _choose_exclusion(self) -> None:
        root = self._root()
        if root is None:
            return
        chosen = QFileDialog.getExistingDirectory(self.dialog, "Exclude a subfolder from this scan", str(root))
        if not chosen:
            return
        path = normalized_path(chosen)
        if path == root or not path.is_relative_to(root):
            QMessageBox.warning(self.dialog, "Exclude folder", "Choose a subfolder inside this scan root.")
            return
        self.manual.add(path)
        self.excluded.add(path)
        self.exclusions_changed.emit()
        self._render()
