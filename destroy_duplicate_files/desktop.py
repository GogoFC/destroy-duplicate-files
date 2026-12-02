"""Native duplicate review for Linux desktops."""

import argparse
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import zip_longest
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QStandardPaths, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyleOptionProgressBar,
    QStyledItemDelegate,
    QTableView,
    QTabWidget,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .appearance import Appearance
from .deletion import (
    Batch, DeletionError, DeletionPlan, estimate_group_savings, estimate_reclaimable_bytes,
    plan_deletion, preserves_copies, run_deletion,
)
from .directories import DuplicateDirectory
from .folder_browser import FolderPairBrowser, open_local_path
from .folder_picker import FolderPicker
from .scanner import (
    DuplicateFile, DuplicateGroup, FolderComparison, ScanCancelled, ScanFilters, ScanProgress, ScanResult,
    compare_folders, normalized_path, scan,
)


def _display(value: object) -> str:
    return str(value).encode("utf-8", "backslashreplace").decode("utf-8").replace("\n", "\\n")


def _format_size(size: int) -> str:
    for power, unit in ((40, "TiB"), (30, "GiB"), (20, "MiB"), (10, "KiB")):
        if size >= 1 << power:
            return f"{size / (1 << power):,.1f} {unit}"
    return f"{size:,} B"


class ResultModel(QAbstractTableModel):
    def __init__(self, headings: tuple[str, ...], parent: QWidget):
        super().__init__(parent)
        self.headings = headings
        self.rows: list[tuple[object, ...]] = []

    def set_rows(self, rows: list[tuple[object, ...]]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        value = self.rows[index.row()][index.column()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return f"{value:,}" if isinstance(value, int) else _display(value)
        if role == Qt.ItemDataRole.TextAlignmentRole and isinstance(value, int):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headings[section]
        return None


class FolderPairModel(ResultModel):
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role == Qt.ItemDataRole.DisplayRole:
            first, second = self.rows[index.row()]
            folder = self.rows[index.row()][index.column()]
            try:
                shared = Path(os.path.commonpath((first, second)))
            except ValueError:  # Folder pairs can be on different Windows drives.
                return f"{_display(folder.name)}\n{_display(folder)}"
            return f"{_display(folder.relative_to(shared))}\n{_display(folder)}"
        return super().data(index, role)


class ScanThread(QThread):
    progress_reported = Signal(object)

    def __init__(
        self, left: Path, right: Path | None, parent: QWidget, *,
        recursive_left: bool, recursive_right: bool, filters: ScanFilters, algorithm: str, exact_filename: bool,
        checksum: bool, match_size: bool,
    ):
        super().__init__(parent)
        self.left = left
        self.right = right
        self.recursive_left = recursive_left
        self.recursive_right = recursive_right
        self.filters = filters
        self.algorithm = algorithm
        self.exact_filename = exact_filename
        self.checksum = checksum
        self.match_size = match_size
        self.result: ScanResult | None = None
        self.error: str | None = None

    def run(self) -> None:
        try:
            self.result = scan(
                self.left,
                self.right,
                recursive_left=self.recursive_left,
                recursive_right=self.recursive_right,
                cancelled=self.isInterruptionRequested,
                progress=self.progress_reported.emit,
                filters=self.filters,
                algorithm=self.algorithm,
                exact_filename=self.exact_filename,
                checksum=self.checksum,
                match_size=self.match_size,
            )
        except ScanCancelled:
            return
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = str(exc)


class DeletionThread(QThread):
    def __init__(self, plan: DeletionPlan, approved: Batch | None, parent: QWidget):
        super().__init__(parent)
        self.plan = plan
        self.approved = approved
        self.batch: Batch | None = None
        self.error: str | None = None

    def run(self) -> None:
        try:
            self.batch = run_deletion(self.plan, approved=self.approved, cancelled=self.isInterruptionRequested)
        except ScanCancelled:
            return
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = str(exc)


def _result_table(headings: tuple[str, ...], model_type=ResultModel) -> tuple[QTableView, ResultModel]:
    view = QTableView()
    model = model_type(headings, view)
    view.setModel(model)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.verticalHeader().hide()
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    view.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    return view, model


class FolderShareDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index) -> None:
        percent = index.data(Qt.ItemDataRole.UserRole)
        if percent is None:
            super().paint(painter, option, index)
            return
        bar = QStyleOptionProgressBar()
        bar.rect = option.rect.adjusted(6, 4, -6, -4)
        bar.palette = option.palette
        bar.state = option.state | QStyle.StateFlag.State_Horizontal
        bar.minimum = 0
        bar.maximum = 100
        bar.progress = percent
        bar.text = f"{bar.progress}%"
        bar.textVisible = True
        bar.textAlignment = Qt.AlignmentFlag.AlignCenter
        option.widget.style().drawControl(QStyle.ControlElement.CE_ProgressBar, bar, painter, option.widget)


class FolderStatisticsPage(QWidget):
    show_matches = Signal(object)

    def __init__(self):
        super().__init__()
        self.roots: dict[str, Path] = {}
        self.counts: Counter[tuple[str, Path]] = Counter()
        self.sizes: Counter[tuple[str, Path]] = Counter()
        self.children: dict[tuple[str, Path], set[tuple[str, Path]]] = {}
        self.current: tuple[str, Path] | None = None
        self.expanded_folders: set[tuple[str, Path]] = set()
        self.ranked = self.counts
        self.denominator = 0
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.up = QPushButton("Up")
        self.up.clicked.connect(self._go_up)
        self.open_subfolders = QPushButton("Open subfolders")
        self.open_subfolders.clicked.connect(self._drill_down)
        self.match_button = QPushButton("Show matching files")
        self.match_button.clicked.connect(self._show_matches)
        self.metric = QComboBox()
        self.metric.addItems(["Duplicate-file count", "Duplicate file data"])
        self.metric.currentIndexChanged.connect(self._render)
        for control in (self.up, self.open_subfolders, self.match_button):
            actions.addWidget(control)
        actions.addStretch()
        actions.addWidget(QLabel("Rank by"))
        actions.addWidget(self.metric)
        layout.addLayout(actions)

        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTreeView()
        self.model = QStandardItemModel(self.table)
        self.model.setHorizontalHeaderLabels(["Folder", "Duplicate files", "File data", "Share of total"])
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setUniformRowHeights(True)
        self.table.setItemDelegateForColumn(3, FolderShareDelegate(self.table))
        header = self.table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.expanded.connect(self._expand_folder)
        self.table.collapsed.connect(self._collapse_folder)
        self.table.selectionModel().currentChanged.connect(self._update_actions)
        layout.addWidget(self.table, 1)
        self._render()

    def set_result(self, result: ScanResult | None) -> None:
        names_only = result is not None and not result.checksum
        self.model.setHorizontalHeaderLabels([
            "Folder", "Filename matches" if names_only else "Duplicate files", "File data", "Share of total",
        ])
        self.metric.setItemText(0, "Filename-match count" if names_only else "Duplicate-file count")
        self.metric.setItemText(1, "Matching file data" if names_only else "Duplicate file data")
        sides = ("left", "right") if result and result.mode == "cross-directory" else ("folder",)
        self.roots = {side: root.path for side, root in zip(sides, result.roots)} if result else {}
        self.counts.clear()
        self.sizes.clear()
        children = defaultdict(set)
        groups = result.groups if result else ()
        for group in groups:
            for file in group.files:
                side, folder = file.side, file.path.parent
                root = self.roots[side]
                size = group.size_of(file)
                while True:
                    key = (side, folder)
                    self.counts[key] += 1
                    self.sizes[key] += size
                    if folder == root:
                        break
                    children[(side, folder.parent)].add(key)
                    folder = folder.parent
        self.children = children
        self.expanded_folders.intersection_update(children)
        if self.current not in self.counts:
            self.current = next(iter(self.roots.items())) if len(self.roots) == 1 else None
        self._render()

    def _render(self) -> None:
        scope = [self.current] if self.current else list(self.roots.items())
        self.ranked = self.sizes if self.metric.currentIndex() == 1 else self.counts
        self.denominator = sum(self.ranked[key] for key in scope)
        folders = self.children.get(self.current, ()) if self.current else scope
        root_item = self.model.invisibleRootItem()
        root_item.removeRows(0, root_item.rowCount())
        pending = self._append_folders(root_item, folders)
        while pending:
            item = pending.pop()
            if item.data(Qt.ItemDataRole.UserRole) in self.expanded_folders:
                self.table.expand(item.index())
                pending.extend(item.child(row) for row in range(item.rowCount()))
        count = sum(self.counts[key] for key in scope)
        size = sum(self.sizes[key] for key in scope)
        path = _display(self.current[1]) if self.current else "All scan folders"
        file_label = self.model.horizontalHeaderItem(1).text().lower()
        summary = f"{path}  ·  {count:,} {file_label}  ·  {_format_size(size)} of file data"
        if self.current is not None:
            direct = count - sum(self.counts[key] for key in folders)
            if direct:
                summary += f"  ·  {direct:,} files directly in this folder"
        self.summary.setText(summary)
        self._update_actions()

    def _append_folders(self, parent: QStandardItem, folders) -> list[QStandardItem]:
        items = []
        for key in sorted(folders, key=lambda key: (-self.ranked[key], key)):
            if not self.counts[key]:
                continue
            _, path = key
            label = path if parent is self.model.invisibleRootItem() else path.name
            folder = QStandardItem(_display(label))
            folder.setData(key, Qt.ItemDataRole.UserRole)
            folder.setToolTip(_display(path))
            if self.children.get(key):
                folder.appendRow(QStandardItem())
            percent = round(100 * self.ranked[key] / self.denominator)
            share = QStandardItem(f"{percent}%")
            share.setData(percent, Qt.ItemDataRole.UserRole)
            parent.appendRow([
                folder, QStandardItem(f"{self.counts[key]:,}"), QStandardItem(_format_size(self.sizes[key])), share,
            ])
            items.append(folder)
        return items

    def _expand_folder(self, index: QModelIndex) -> None:
        item = self.model.itemFromIndex(index)
        key = item.data(Qt.ItemDataRole.UserRole)
        if self.children.get(key):
            self.expanded_folders.add(key)
            if item.child(0).data(Qt.ItemDataRole.UserRole) is None:
                self._append_folders(item, self.children[key])
                item.removeRow(0)

    def _collapse_folder(self, index: QModelIndex) -> None:
        self.expanded_folders.discard(index.data(Qt.ItemDataRole.UserRole))

    def _selected(self) -> tuple[str, Path] | None:
        index = self.table.currentIndex()
        return index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)

    def _update_actions(self) -> None:
        selected = self._selected()
        self.up.setEnabled(self.current is not None and (
            len(self.roots) > 1 or self.current[1] != self.roots[self.current[0]]
        ))
        self.open_subfolders.setEnabled(bool(self.children.get(selected)))
        self.match_button.setEnabled(bool(self.counts[selected or self.current]))

    def _drill_down(self) -> None:
        selected = self._selected()
        if self.children.get(selected):
            self.current = selected
            self._render()

    def _go_up(self) -> None:
        if self.current is not None:
            side, path = self.current
            self.current = None if path == self.roots[side] else (side, path.parent)
            self._render()

    def _show_matches(self) -> None:
        key = self._selected() or self.current
        if key is not None:
            self.show_matches.emit(key[1])


class FolderCheckThread(QThread):
    progress_reported = Signal(str, object, object)

    def __init__(self, first: str, second: str, parent: QWidget):
        super().__init__(parent)
        self.first = first
        self.second = second
        self.result: FolderComparison | None = None
        self.error = ""

    def run(self) -> None:
        try:
            self.result = compare_folders(self.first, self.second, cancelled=self.isInterruptionRequested,
                                          progress=self.progress_reported.emit)
        except ScanCancelled:
            return
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = str(exc)


class FolderCheckDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Check identical folders")
        self.resize(840, 540)
        self.worker: FolderCheckThread | None = None
        self.close_when_finished = False
        layout = QVBoxLayout(self)
        self.first = FolderPicker("&First folder", None)
        self.second = FolderPicker("&Second folder", None)
        for picker in (self.first, self.second):
            picker.recursive.hide()
            picker.scope.hide()
            layout.addWidget(picker)
            picker.path.returnPressed.connect(self._start)
            picker.path.textChanged.connect(self._clear_result)
        criteria = QLabel("Compares relative paths, empty folders, file contents and symlink targets. "
                          "Includes hidden entries and zero-byte files.")
        criteria.setWordWrap(True)
        layout.addWidget(criteria)
        self.status = QLabel("Choose both folders to check.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        table, self.details = _result_table(("Path", "Difference or issue"))
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        layout.addWidget(table, 1)
        self.counts = QLabel()
        self.counts.setWordWrap(True)
        self.counts.hide()
        layout.addWidget(self.counts)
        actions = QHBoxLayout()
        self.start = QPushButton("Check folders")
        self.start.clicked.connect(self._start)
        self.cancel = QPushButton("Cancel check")
        self.cancel.clicked.connect(self._cancel)
        self.cancel.setEnabled(False)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for button in (self.start, self.cancel, close):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)

    def _clear_result(self) -> None:
        self.details.set_rows([])
        self.counts.hide()
        self.status.setText("Choose both folders to check.")

    def _start(self) -> None:
        if self.worker is not None:
            return
        first, second = self.first.path.text(), self.second.path.text()
        if not first or not second:
            picker = self.first if not first else self.second
            picker.path.setFocus()
            return
        self._clear_result()
        self.close_when_finished = False
        self._show_progress("Opening folders…", 0, 0)
        self.progress.show()
        self._set_running(True)
        self.worker = FolderCheckThread(first, second, self)
        self.worker.progress_reported.connect(self._show_progress)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _show_progress(self, stage: str, read: int, total: int) -> None:
        if not self.cancel.isEnabled() and self.worker is not None:
            return
        self.status.setText(stage)
        self.progress.setRange(0, 1000 if total else 0)
        if total:
            self.progress.setValue(min(1000, read * 1000 // total))

    def _set_running(self, running: bool) -> None:
        for widget in (self.first, self.second, self.start):
            widget.setEnabled(not running)
        self.cancel.setEnabled(running)

    def _cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()
            self.status.setText("Cancelling check…")
            self.cancel.setEnabled(False)

    def _finished(self) -> None:
        worker, self.worker = self.worker, None
        result = worker.result
        cancelled = worker.isInterruptionRequested()
        worker.deleteLater()
        self.progress.hide()
        self._set_running(False)
        if self.close_when_finished:
            self.reject()
        elif cancelled or (result is None and not worker.error):
            self.status.setText("Check cancelled.")
        elif result is None:
            self.status.setText(worker.error)
        else:
            if result.errors:
                self.status.setText("Could not verify both folders completely.")
            elif result.identical:
                self.status.setText("Folders are identical by path and content.")
            else:
                self.status.setText("Folders differ.")
            self.details.set_rows(list(result.differences) + [(issue.path, issue.message) for issue in result.errors])
            first, second = result.file_counts
            shared = result.shared_file_paths
            self.counts.setText(
                f"Files found · First folder {first:,} · Second folder {second:,} · Total {first + second:,}\n"
                f"Shared file paths {shared:,} · Matching SHA-256 {result.matching_files:,} · "
                f"First folder only {first - shared:,} · Second folder only {second - shared:,}"
            )
            self.counts.show()

    def done(self, result: int) -> None:
        if self.worker is not None:
            self.close_when_finished = True
            self._cancel()
            return
        super().done(result)


@dataclass(frozen=True, slots=True)
class ComparisonRow:
    group: DuplicateGroup
    files: tuple[DuplicateFile, ...]
    estimated_savings: int


@dataclass(frozen=True, slots=True)
class FileTableRow:
    group_index: int
    cells: tuple[DuplicateFile | None, ...]


class FileComparisonModel(QAbstractTableModel):
    checks_changed = Signal()
    check_refused = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.rows: list[ComparisonRow] = []
        self.display_rows: list[FileTableRow] = []
        self.columns: list[tuple[Path, ...]] = []
        self.root_headings: tuple[Path, ...] = ()
        self.file_count = 0
        self.initial_columns = 2
        self.algorithm = ""
        self.checksum = False
        self.checked: set[Path] = set()

    def set_results(
        self, result: ScanResult | None, review_folder: Path | None,
        left_location: Path | None, right_location: Path | None, copies: int | None,
        order: str = "copies",
    ) -> None:
        cross_directory = result is not None and result.mode == "cross-directory"
        scopes = {"left": left_location, "right": right_location} if cross_directory else {"folder": left_location}
        if review_folder is not None and result is not None:
            scopes[result.side_of(review_folder)] = review_folder

        def file_order(file: DuplicateFile):
            scope = scopes[file.side]
            return (file.side, scope is not None and file.path.parent != scope,
                    scope is not None and not file.path.is_relative_to(scope), file.path.parent, file.path.name)

        rows = []
        groups = result.groups if result else ()
        for group in groups:
            if copies == -1 and group.independent_copies < 3:
                continue
            if copies is not None and copies > 0 and group.independent_copies != copies:
                continue
            if any(scope is not None and not any(
                file.side == side and file.path.is_relative_to(scope) for file in group.files
            ) for side, scope in scopes.items()):
                continue
            files = tuple(sorted(group.files, key=file_order))
            rows.append(ComparisonRow(group, files, estimate_group_savings(group)))
        sort_value = {
            "copies": lambda row: -row.group.independent_copies,
            "largest": lambda row: -(row.group.size or max(row.group.size_of(file) for file in row.files)),
            "smallest": lambda row: row.group.size or min(row.group.size_of(file) for file in row.files),
            "savings": lambda row: -row.estimated_savings,
        }[order]
        rows.sort(key=lambda row: (
            sort_value(row), tuple(file.path.parent for file in row.files), row.files[0].path.name,
        ))
        root_headings = tuple(root.path for root in result.roots) if result and result.mode == "cross-directory" else ()
        display_rows = []
        for group_index, row in enumerate(rows):
            if root_headings:
                left = (file for file in row.files if file.side == "left")
                right = (file for file in row.files if file.side == "right")
                display_rows.extend(FileTableRow(group_index, pair) for pair in zip_longest(left, right))
            else:
                display_rows.append(FileTableRow(group_index, row.files))
        widest = len(root_headings) or max((len(row.cells) for row in display_rows), default=0)
        column_folders = [set() for _ in range(widest)]
        for row in display_rows:
            for column, file in enumerate(row.cells):
                if file is not None:
                    column_folders[column].add(file.path.parent)
        self.beginResetModel()
        self.rows = rows
        self.display_rows = display_rows
        self.root_headings = root_headings
        self.columns = [tuple(sorted(folders)) for folders in column_folders]
        self.initial_columns = min(3, min((len(row.files) for row in rows), default=2))
        self.file_count = sum(len(row.files) for row in rows)
        self.algorithm = result.algorithm.upper() if result is not None else ""
        self.checksum = result is not None and result.checksum
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.display_rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.CheckStateRole):
            return None
        file = self.file_at(index)
        if file is None:
            return None
        if role == Qt.ItemDataRole.CheckStateRole:
            if not self.checksum:
                return None
            return Qt.CheckState.Checked if file.path in self.checked else Qt.CheckState.Unchecked
        group = self.group_at(index.row())
        if role == Qt.ItemDataRole.DisplayRole:
            suffix = " [hardlink]" if file.link_count > 1 else ""
            if group.size is None:
                suffix += f"  ·  {_format_size(group.size_of(file))}"
            folder = file.path.parent
            return f"{_display(file.path.name)}{suffix}\n{_display(folder)}"
        modified = datetime.fromtimestamp(file.modified_ns // 1_000_000_000)
        identity = f"\nHardlink {file.device}:{file.inode}" if file.link_count > 1 else ""
        match = f"{self.algorithm} {group.digest}" if self.checksum else "Filename match"
        return (
            f"{_display(file.path)}\n{group.size_of(file):,} bytes\nModified {modified.isoformat(sep=' ')}"
            f"\n{match}{identity}"
        )

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Vertical and 0 <= section < self.rowCount():
            group_index = self.display_rows[section].group_index
            if section == 0 or self.display_rows[section - 1].group_index != group_index:
                row = self.rows[group_index]
                size = row.group.size
                if role == Qt.ItemDataRole.DisplayRole:
                    label = "copies" if self.checksum else "matches"
                    size_label = f"{_format_size(size)} each" if size is not None else "Mixed sizes"
                    return f"{row.group.independent_copies} {label}\n{size_label}"
                if role == Qt.ItemDataRole.ToolTipRole:
                    size_label = f"{size:,} bytes per file" if size is not None else "Files have different sizes"
                    if self.checksum:
                        return f"{size_label}\nPotential space savings {_format_size(row.estimated_savings)}"
                    return size_label
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.columns):
            folders = self.columns[section]
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
                if self.root_headings:
                    return _display(self.root_headings[section])
                if len(folders) == 1:
                    return _display(folders[0])
                return "File and folder" if role == Qt.ItemDataRole.DisplayRole else None
        return None

    def file_at(self, index: QModelIndex) -> DuplicateFile | None:
        if index.isValid() and 0 <= index.row() < self.rowCount():
            cells = self.display_rows[index.row()].cells
            if 0 <= index.column() < len(cells):
                return cells[index.column()]
        return None

    def group_at(self, row: int) -> DuplicateGroup:
        return self.rows[self.display_rows[row].group_index].group

    def flags(self, index):
        flags = super().flags(index)
        if self.checksum and self.file_at(index) is not None:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        file = self.file_at(index)
        if not self.checksum or file is None or role != Qt.ItemDataRole.CheckStateRole:
            return False
        if value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value):
            self.checked.add(file.path)
            if not preserves_copies(self.group_at(index.row()), self.checked):
                self.checked.discard(file.path)
                self.check_refused.emit()
                return False
        else:
            self.checked.discard(file.path)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.checks_changed.emit()
        return True

    def set_checked(self, paths: set[Path]) -> None:
        self.checked = paths if self.checksum else set()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1),
                                  [Qt.ItemDataRole.CheckStateRole])
        self.checks_changed.emit()

    def select_all(self, folder: Path | None = None, *, side: str | None = None, column: int | None = None) -> None:
        if not self.checksum:
            return
        paths = set()
        for row in self.rows:
            candidates = row.files if column is None else row.files[column:column + 1]
            targets = {file.path for file in candidates
                       if (side is None or file.side == side) and (folder is None or file.path.is_relative_to(folder))}
            kept = {file.file_id for file in row.files if file.path not in targets}
            if not kept:
                kept.add(row.files[0].file_id)
            paths.update(file.path for file in row.files
                         if file.path in targets and (len(kept) > 1 or file.file_id not in kept))
        self.set_checked(paths)


class FileComparisonDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        view = self.parent()
        model = view.comparison
        if not model.root_headings:
            return
        group_index = model.display_rows[index.row()].group_index
        option.backgroundBrush = option.palette.alternateBase() if group_index % 2 else option.palette.base()
        active = view.currentIndex()
        if (active.isValid() and view.selectionModel().hasSelection()
                and model.display_rows[active.row()].group_index == group_index):
            option.state |= QStyle.StateFlag.State_Selected


class FileComparisonView(QTableView):
    def __init__(self):
        super().__init__()
        self.comparison = FileComparisonModel(self)
        self.setModel(self.comparison)
        self.setItemDelegate(FileComparisonDelegate(self))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() * 2 + 14)
        self.horizontalHeader().setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.horizontalHeader().setSectionsClickable(False)
        self.comparison.modelReset.connect(self._fit_columns)
        self.selectionModel().currentChanged.connect(self.viewport().update)
        self.selectionModel().selectionChanged.connect(self.viewport().update)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_columns()

    def _fit_columns(self) -> None:
        header = self.horizontalHeader()
        comparing = bool(self.comparison.root_headings)
        self.setAlternatingRowColors(not comparing)
        mode = QHeaderView.ResizeMode.Stretch if comparing else QHeaderView.ResizeMode.Interactive
        if header.sectionResizeMode(0) != mode:
            header.setSectionResizeMode(mode)
        width = max(220, self.viewport().width() // self.comparison.initial_columns)
        header.setDefaultSectionSize(width)


class DuplicateWindow(QMainWindow):
    def __init__(
        self, initial_path: Path | None = None, initial_right: Path | None = None,
        *, appearance: Appearance | None = None,
    ):
        super().__init__()
        self.setWindowTitle("Destroy Duplicate Files")
        if appearance is not None:
            self.appearance_menu = appearance.add_menu(self.menuBar())
        self.web_menu = None
        if sys.platform.startswith("linux"):
            from .web_desktop import WebMenu

            self.web_menu = WebMenu(self)
            self.menuBar().addMenu(self.web_menu)
        self.resize(1080, 700)
        self.worker: ScanThread | DeletionThread | None = None
        self.last_scan: ScanResult | None = None
        self.requested_filters = ScanFilters()
        self.result: ScanResult | None = None
        self.review_folder: Path | None = None
        self.folder_pairs: list[tuple[Path, Path]] = []
        self.folder_details: dict[Path, DuplicateDirectory] = {}
        self.close_after_scan = False
        self.show_log_after_scan = False

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        controls = QHBoxLayout()
        self.compare = QCheckBox("Compare two folders")
        self.compare.setChecked(initial_right is not None)
        self.hidden = QCheckBox("Include hidden files and folders")
        self.start = QPushButton("Scan")
        self.start.setProperty("actionTone", "primary")
        self.clear_scan = QPushButton("Clear scan")
        self.clear_scan.setToolTip("Clear results, folder paths and subfolder selections.")
        self.cancel = QPushButton("Cancel")
        self.cancel.setEnabled(False)
        controls.addWidget(self.compare)
        controls.addWidget(self.hidden)
        self._add_match_criteria(controls)
        controls.addStretch()
        controls.addWidget(self.start)
        controls.addWidget(self.clear_scan)
        controls.addWidget(self.cancel)
        layout.addLayout(controls)
        self.left_input = FolderPicker("&Folder", initial_path)
        self.right_input = FolderPicker("&Second folder", initial_right)
        layout.addWidget(self.left_input)
        layout.addWidget(self.right_input)
        self.compare.toggled.connect(self._show_right_input)
        self.hidden.toggled.connect(self.left_input.set_include_hidden)
        self.hidden.toggled.connect(self.right_input.set_include_hidden)
        self._show_right_input(self.compare.isChecked())

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._add_files_tab()
        self._add_folders_tab()
        errors, self.errors_model = _result_table(("Path", "Stage", "Error"))
        self.errors_model.modelReset.connect(self._update_clear_scan)
        self.errors_tab = self.tabs.addTab(errors, "Errors")
        log, self.log_model = _result_table(("Path", "Outcome", "Details"))
        log_page = QWidget()
        log_layout = QVBoxLayout(log_page)
        self.deletion_totals = QLabel()
        self.deletion_totals.setWordWrap(True)
        self.deletion_totals.hide()
        log_layout.addWidget(log, 1)
        log_layout.addWidget(self.deletion_totals)
        self.log_tab = self.tabs.addTab(log_page, "Operation log")
        self.folder_statistics = FolderStatisticsPage()
        self.folder_statistics.show_matches.connect(self._show_folder_matches)
        self.tabs.addTab(self.folder_statistics, "Duplicates by folder")
        self.scan_totals = QLabel()
        self.scan_totals.setWordWrap(True)
        self.scan_totals.hide()
        layout.addWidget(self.scan_totals)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.statusBar().addPermanentWidget(self.progress)
        self.progress.hide()

        self.start.setShortcut("F5")
        self.start.clicked.connect(self._start_scan)
        self.clear_scan.clicked.connect(self._clear_scan)
        self.left_input.path.returnPressed.connect(self._start_scan)
        self.right_input.path.returnPressed.connect(self._start_scan)
        self.left_input.path.textChanged.connect(self._update_clear_scan)
        self.right_input.path.textChanged.connect(self._update_clear_scan)
        self.cancel.clicked.connect(self._cancel_scan)
        self.left_input.exclusions_changed.connect(self._change_exclusions)
        self.right_input.exclusions_changed.connect(self._change_exclusions)
        self._update_clear_scan()

    def _add_match_criteria(self, controls: QHBoxLayout) -> None:
        self.criteria_button = QPushButton("Match criteria…")
        self.next_criteria = QLabel()
        controls.addWidget(self.criteria_button)
        controls.addWidget(self.next_criteria)
        self.criteria_dialog = QDialog(self)
        self.criteria_dialog.setWindowTitle("Match criteria")
        criteria = QVBoxLayout(self.criteria_dialog)
        criteria.addWidget(QLabel("Files must meet all checked criteria. Empty files are skipped."))

        content = QGroupBox("File contents")
        content_layout = QVBoxLayout(content)
        self.checksum = QCheckBox("Match full-file checksum")
        self.checksum.setChecked(True)
        content_layout.addWidget(self.checksum)
        hash_row = QHBoxLayout()
        label = QLabel("Checksum algorithm")
        self.algorithm = QComboBox()
        label.setBuddy(self.algorithm)
        self.algorithm.addItem("BLAKE3", "blake3")
        self.algorithm.addItem("SHA-256", "sha256")
        hash_row.addWidget(label)
        hash_row.addWidget(self.algorithm, 1)
        content_layout.addLayout(hash_row)
        criteria.addWidget(content)

        metadata = QGroupBox("Filename and size")
        metadata_layout = QVBoxLayout(metadata)
        self.exact_filename = QCheckBox("Require identical filenames")
        self.exact_filename.setToolTip("Match the full filename, including case and extension.")
        self.same_size = QCheckBox()
        self.same_size.setChecked(True)
        self._size_without_checksum = False
        self.same_size.setEnabled(False)
        metadata_layout.addWidget(self.exact_filename)
        metadata_layout.addWidget(self.same_size)
        criteria.addWidget(metadata)

        explanation = QLabel(
            "Filename scans read file metadata only. Deletion and duplicate folder detection require checksums."
        )
        explanation.setWordWrap(True)
        criteria.addWidget(explanation)
        self.scanned_criteria = QLabel()
        self.scanned_criteria.setWordWrap(True)
        self.scanned_criteria.hide()
        criteria.addWidget(self.scanned_criteria)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.criteria_dialog.close)
        criteria.addWidget(buttons)
        self.criteria_button.clicked.connect(self.criteria_dialog.open)
        self.exact_filename.toggled.connect(self._update_next_criteria)
        self.same_size.toggled.connect(self._update_next_criteria)
        self.algorithm.currentIndexChanged.connect(self._update_next_criteria)
        self._update_checksum_options(True)
        self.checksum.toggled.connect(self._update_checksum_options)

    def _update_checksum_options(self, enabled: bool) -> None:
        if enabled and self.same_size.isEnabled():
            self._size_without_checksum = self.same_size.isChecked()
        self.algorithm.setEnabled(enabled)
        self.same_size.setEnabled(not enabled)
        self.same_size.setText("Require same size (included with checksum)" if enabled else "Require same size")
        self.same_size.setChecked(enabled or self._size_without_checksum)
        if not enabled:
            self.exact_filename.setChecked(True)
        self.exact_filename.setEnabled(enabled)
        self._update_next_criteria()

    def _update_next_criteria(self) -> None:
        if self.checksum.isChecked():
            mode = f"{self.algorithm.currentText()} checksum"
            if self.exact_filename.isChecked():
                mode += " + filename"
        else:
            mode = "Filename + size" if self.same_size.isChecked() else "Filename only"
        self.next_criteria.setText(f"Next scan · {mode}")

    def _add_files_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        actions = QHBoxLayout()
        self.location_label = QLabel("Folder filter")
        self.location_filter = QComboBox()
        self.right_location_label = QLabel("Second side filter")
        self.right_location_filter = QComboBox()
        for combo in (self.location_filter, self.right_location_filter):
            combo.addItem("All folders")
            combo.currentIndexChanged.connect(self._filter_results)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setToolTip("Show groups with a copy in this folder or its subfolders.")
            combo.setMinimumContentsLength(16)
            combo.setMaximumWidth(340)
        self.copy_filter = QComboBox()
        self.copy_filter.addItem("Any copy count")
        self.copy_filter.setAccessibleName("Filter groups by number of copies")
        self.copy_filter.currentIndexChanged.connect(self._filter_results)
        self.sort_files = QComboBox()
        for label, order in (
            ("Most copies", "copies"), ("Largest files", "largest"),
            ("Smallest files", "smallest"), ("Most space to free", "savings"),
        ):
            self.sort_files.addItem(label, order)
        self.sort_files.setAccessibleName("Sort duplicate groups")
        self.sort_files.currentIndexChanged.connect(self._update_matches)
        self.select_all = QPushButton("Select all")
        self.select_all.setToolTip("Select duplicates in this view and leave an independent copy of every file.")
        self.select_all.clicked.connect(self._select_all)
        self.clear_selection = QPushButton("Clear selection")
        self.clear_selection.clicked.connect(self._clear_selection)
        self.delete_selected = QPushButton("Delete selected…")
        self.delete_selected.setProperty("actionTone", "delete")
        self.delete_selected.clicked.connect(self._delete_selected)
        self.open_file = QPushButton("Open file")
        self.open_file.setEnabled(False)
        self.open_file.clicked.connect(self._open_current_file)
        actions.addWidget(self.location_label)
        actions.addWidget(self.location_filter)
        actions.addStretch()
        actions.addWidget(self.copy_filter)
        actions.addWidget(QLabel("Sort by"))
        actions.addWidget(self.sort_files)
        actions.addStretch()
        actions.addWidget(self.right_location_label)
        actions.addWidget(self.right_location_filter)
        self.right_location_label.hide()
        self.right_location_filter.hide()
        layout.addLayout(actions)
        review = QHBoxLayout()
        self.review_label = QLabel()
        self.review_label.setTextFormat(Qt.TextFormat.PlainText)
        self.review_label.setWordWrap(True)
        self.clear_review = QPushButton("Show all matches")
        self.clear_review.clicked.connect(self._clear_review)
        self.review_label.hide()
        self.clear_review.hide()
        review.addWidget(self.review_label, 1)
        review.addWidget(self.clear_review)
        layout.addLayout(review)

        self.select_sides = (QPushButton("Select all"), QPushButton("Select all"))
        for button in self.select_sides:
            button.clicked.connect(self._select_side)
            button.hide()
        self.selection_actions = QHBoxLayout()
        self.selection_actions.addWidget(self.select_sides[0])
        self.selection_actions.addWidget(self.select_all)
        self.selection_actions.addStretch(0)
        self.selection_actions.addWidget(self.open_file)
        self.selection_actions.addWidget(self.delete_selected)
        self.selection_actions.addWidget(self.clear_selection)
        self.selection_actions.addStretch(1)
        self.selection_actions.addWidget(self.select_sides[1])
        layout.addLayout(self.selection_actions)

        self.files = FileComparisonView()
        self.files.selectionModel().currentChanged.connect(self._show_check)
        self.files.activated.connect(self._open_result_file)
        self.files.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self._file_context_menu)
        self.file_menu = QMenu(self.files)
        self.file_menu.addAction("Open file", self._open_current_file)
        self.file_menu.addAction("Open containing folder", self._open_current_folder)
        self.files.comparison.checks_changed.connect(self._update_delete_actions)
        self.files.comparison.check_refused.connect(self._preserve_copy_message)
        layout.addWidget(self.files)
        self.space_totals = QLabel()
        self.space_totals.setWordWrap(True)
        self.space_totals.setToolTip("Estimates use allocated disk blocks and count a file only when its last hardlink is removed.")
        self.space_totals.hide()
        layout.addWidget(self.space_totals)
        self.tabs.addTab(page, "All locations")
        self.select_all.setEnabled(False)
        self.clear_selection.setEnabled(False)
        self.delete_selected.setEnabled(False)

    def _add_folders_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.folder_guidance = QLabel(
            "Select a path to delete that folder. Double-click a path to browse the pair."
        )
        self.folder_guidance.setWordWrap(True)
        layout.addWidget(self.folder_guidance)
        self.folders, self.folders_model = _result_table(("Folder", "Identical folder"), FolderPairModel)
        self.folders.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.folders.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.folders.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.folders.setWordWrap(False)
        self.folders.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() * 2 + 14)
        self.folders.activated.connect(self._browse_folders)
        self.open_pair = QPushButton("Open folders")
        self.open_pair.setEnabled(False)
        self.open_pair.clicked.connect(self._browse_folders)
        self.review = QPushButton("Show matching files")
        self.review.setEnabled(False)
        self.folders.selectionModel().currentRowChanged.connect(self._update_folder_actions)
        self.review.clicked.connect(self._review_selected_folder)
        self.folders.selectionModel().currentColumnChanged.connect(self._update_folder_actions)
        self.delete_folder = QPushButton("Delete selected folder…")
        self.delete_folder.setProperty("actionTone", "delete")
        self.delete_folder.setEnabled(False)
        self.delete_folder.clicked.connect(self._delete_folder)
        actions = QHBoxLayout()
        actions.addWidget(self.open_pair)
        actions.addWidget(self.review)
        actions.addWidget(self.delete_folder)
        actions.addStretch()
        self.check_folders = QPushButton("Check identical folders…")
        self.check_folders.clicked.connect(self._open_folder_check)
        actions.addWidget(self.check_folders)
        layout.addLayout(actions)
        layout.addWidget(self.folders)
        self.folder_pages = QStackedWidget()
        self.folder_pages.addWidget(page)
        self.browser = FolderPairBrowser()
        self.browser.finished.connect(self._close_folder_browser)
        self.folder_pages.addWidget(self.browser)
        self.tabs.addTab(self.folder_pages, "Duplicate folders")

    def _open_folder_check(self) -> None:
        dialog = self.findChild(FolderCheckDialog)
        if dialog is None:
            dialog = FolderCheckDialog(self)
            dialog.first.path.setText(self.left_input.path.text())
            dialog.second.path.setText(self.right_input.path.text())
        dialog.open()

    def _browse_folders(self) -> None:
        index = self.folders.currentIndex()
        if index.isValid():
            self.browser.open_pair(*self.folder_pairs[index.row()])
            self.folder_pages.setCurrentIndex(1)

    def _close_folder_browser(self) -> None:
        self.folder_pages.setCurrentIndex(0)

    def _filter_results(self) -> None:
        self._clear_selection()
        self._clear_review()

    def _set_result_filters(self, result: ScanResult | None, *, preserve: bool) -> None:
        comparing = result is not None and result.mode == "cross-directory"
        self.location_label.setText("First side filter" if comparing else "Folder filter")
        self.right_location_label.setVisible(comparing)
        self.right_location_filter.setVisible(comparing)
        locations = {"left": set(), "right": set(), "folder": set()}
        if result:
            for group in result.groups:
                for file in group.files:
                    locations[file.side].add(file.path.parent)
            sides = ("left", "right") if comparing else ("folder",)
            for side, root in zip(sides, result.roots):
                folders = locations[side]
                for folder in tuple(folders):
                    while folder != root.path and folder != folder.parent:
                        folder = folder.parent
                        if folder in folders:
                            break
                        folders.add(folder)
        for combo, side in ((self.location_filter, "left" if comparing else "folder"),
                            (self.right_location_filter, "right")):
            selected = combo.currentData() if preserve else None
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("All folders")
            for folder in sorted(locations[side]):
                combo.addItem(_display(folder), folder)
                combo.setItemData(combo.count() - 1, _display(folder), Qt.ItemDataRole.ToolTipRole)
            combo.setCurrentIndex(next((index for index in range(combo.count()) if combo.itemData(index) == selected), 0))
            combo.blockSignals(False)

        selected = self.copy_filter.currentData() if preserve else None
        noun = "matches" if result is not None and not result.checksum else "copies"
        self.copy_filter.blockSignals(True)
        self.copy_filter.clear()
        self.copy_filter.addItem("Any copy count" if noun == "copies" else "Any match count")
        counts = sorted({group.independent_copies for group in result.groups}) if result else []
        for count in counts:
            self.copy_filter.addItem(f"Exactly {count} {noun}", count)
        if counts and counts[-1] >= 3:
            self.copy_filter.addItem(f"3 or more {noun}", -1)
        self.copy_filter.setCurrentIndex(max(0, self.copy_filter.findData(selected)))
        self.copy_filter.blockSignals(False)

    def _show_right_input(self, compare: bool) -> None:
        self.left_input.label.setText("&First folder" if compare else "&Folder")
        self.right_input.setVisible(compare)

    def _start_scan(self) -> None:
        if self.worker is not None:
            return
        left = self.left_input.path.text()
        if not left:
            self.statusBar().showMessage("Choose a folder to scan.")
            self.left_input.path.setFocus()
            return
        right = None
        if self.compare.isChecked():
            right = self.right_input.path.text()
            if not right:
                self.statusBar().showMessage("Choose the second folder to compare.")
                self.right_input.path.setFocus()
                return
        self._begin_scan(
            Path(left), Path(right) if right is not None else None,
            self.left_input.recursive.isChecked(), self.right_input.recursive.isChecked(),
            ScanFilters(self.hidden.isChecked(), self.left_input.active_exclusions(),
                        self.right_input.active_exclusions() if right is not None else None),
            self.algorithm.currentData(), self.exact_filename.isChecked(),
            self.checksum.isChecked(), self.same_size.isChecked(),
        )

    def _begin_scan(
        self, left: Path, right: Path | None, recursive_left: bool, recursive_right: bool, filters: ScanFilters,
        algorithm: str, exact_filename: bool, checksum: bool, match_size: bool,
    ) -> None:
        self._display_result(None)
        self.statusBar().showMessage("Opening folders…")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.worker = ScanThread(
            left, right, self, recursive_left=recursive_left, recursive_right=recursive_right, filters=filters,
            algorithm=algorithm, exact_filename=exact_filename, checksum=checksum, match_size=match_size,
        )
        self._set_scanning(True)
        self.worker.finished.connect(self._scan_finished)
        self.worker.progress_reported.connect(self._show_scan_progress)
        self.worker.start()

    def _show_scan_progress(self, status: ScanProgress) -> None:
        if not isinstance(self.worker, ScanThread) or not self.cancel.isEnabled():
            return
        if status.total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, status.completed * 1000 // status.total))
            self.progress.setTextVisible(True)
            if status.unit == "bytes read":
                amount = f"{status.completed / 2**20:,.1f} / {status.total / 2**20:,.1f} MiB read"
            else:
                amount = f"{status.completed:,} / {status.total:,} {status.unit}"
        else:
            self.progress.setRange(0, 0)
            self.progress.setTextVisible(False)
            amount = f"{status.completed:,} {status.unit}" if status.total is None and status.completed else ""
        details = [status.stage, amount, f"{timedelta(seconds=int(status.elapsed))} elapsed"]
        if status.remaining is not None:
            details.append(f"~{timedelta(seconds=round(status.remaining))} left in this stage")
        if status.path is not None:
            details.append(_display(status.path))
        self.statusBar().showMessage("  ·  ".join(detail for detail in details if detail))

    def _set_scanning(self, scanning: bool) -> None:
        for widget in (self.start, self.compare, self.hidden, self.criteria_button, self.left_input,
                       self.right_input, self.files, self.folders, self.check_folders, self.folder_statistics):
            widget.setEnabled(not scanning)
        self.cancel.setEnabled(scanning)
        self._update_clear_scan()
        self._update_delete_actions()
        self._update_folder_actions()

    def _cancel_scan(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()
            self.cancel.setEnabled(False)
            self.statusBar().showMessage("Cancelling…")

    def _scan_finished(self) -> None:
        worker, self.worker = self.worker, None
        show_log, self.show_log_after_scan = self.show_log_after_scan, False
        self._set_scanning(False)
        self.progress.hide()
        worker.deleteLater()
        if self.close_after_scan:
            self.close()
        elif worker.result is not None:
            self._display_result(worker.result)
            if show_log:
                self.tabs.setCurrentIndex(self.log_tab)
        elif worker.error is not None:
            paths = worker.left if worker.right is None else f"{worker.left} ↔ {worker.right}"
            self.errors_model.set_rows([(paths, "Scan", worker.error)])
            self.tabs.setCurrentIndex(self.errors_tab)
            self.statusBar().showMessage("Scan failed.")
        else:
            self.statusBar().showMessage("Scan cancelled.")

    def _change_exclusions(self) -> None:
        scan = self.last_scan
        if self.worker is not None or scan is None:
            return
        picker = self.sender()
        right = picker is self.right_input
        if right and len(scan.roots) != 2:
            return
        if scan.roots[int(right)].path != normalized_path(picker.path.text()):
            return
        previous = self.requested_filters
        if right:
            side = "right"
            self.requested_filters = replace(self.requested_filters, right_excluded_directories=picker.active_exclusions())
        else:
            side = "left"
            self.requested_filters = replace(self.requested_filters, excluded_directories=picker.active_exclusions())
        self._display_result(scan.with_exclusions(self.requested_filters), scope_changed=True)
        enabled = set(previous.exclusions_for(side)).difference(self.requested_filters.exclusions_for(side))
        if enabled.intersection(scan.filters.exclusions_for(side)):
            self.statusBar().showMessage("Click Rescan to include subfolders that were skipped in the last scan.")

    def _display_result(self, result: ScanResult | None, *, scope_changed: bool = False) -> None:
        checked = set()
        if scope_changed:
            selected = self.files.comparison.checked
            if selected:
                for group in result.groups:
                    if preserves_copies(group, selected):
                        checked.update(file.path for file in group.files if file.path in selected)
        else:
            self.last_scan = result
            self.requested_filters = result.filters if result else ScanFilters()
        self.result = result
        self.folder_statistics.set_result(result)
        self.start.setText("Rescan" if result else "Scan")
        self.start.setShortcut("F5")
        names_only = result is not None and not result.checksum
        if names_only:
            mode = "Filename + size" if result.match_size else "Filename only"
            self.scanned_criteria.setText(f"Displayed results · {mode}")
        elif result:
            algorithm = self.algorithm.itemText(self.algorithm.findData(result.algorithm))
            names = "identical filenames required" if result.exact_filename else "filenames may differ"
            self.scanned_criteria.setText(f"Displayed results · {algorithm} · {names}")
        self.scanned_criteria.setVisible(result is not None)
        self.folder_guidance.setText(
            "Enable full-checksum matching and rescan to find duplicate folders." if names_only else
            "Select a path to delete that folder. Double-click a path to browse the pair."
        )
        self.sort_files.blockSignals(True)
        self.sort_files.setItemText(0, "Most matches" if names_only else "Most copies")
        savings_index = self.sort_files.findData("savings")
        self.sort_files.model().item(savings_index).setEnabled(not names_only)
        if names_only and self.sort_files.currentIndex() == savings_index:
            self.sort_files.setCurrentIndex(0)
        self.sort_files.blockSignals(False)
        self.files.comparison.set_checked(checked)
        self._set_result_filters(result, preserve=scope_changed)
        if not scope_changed and not self.show_log_after_scan:
            self.tabs.setCurrentIndex(0)
        pairs = set()
        self.folder_details = {entry.path: entry for entry in result.directories} if result is not None else {}
        if result is not None:
            for directory in result.directories:
                first, second = sorted((directory.path, directory.counterpart), key=lambda path: (
                    result.side_of(path), path,
                ))
                pairs.add((first, second))
        self.folder_pairs = sorted(pairs)
        self.folders_model.set_rows(self.folder_pairs)
        self._close_folder_browser()
        self._update_folder_actions()
        self.errors_model.set_rows([
            (issue.path, issue.stage, issue.message) for issue in result.errors
        ] if result else [])
        if scope_changed and (self.review_folder is None or any(
            combo.itemData(index) == self.review_folder
            for combo in (self.location_filter, self.right_location_filter)
            for index in range(combo.count())
        )):
            self._update_matches()
        else:
            self._clear_review()

    def _review_selected_folder(self) -> None:
        index = self.folders.currentIndex()
        if self.result is None or not index.isValid():
            return
        self._show_folder_matches(self.folder_pairs[index.row()][index.column()])

    def _show_folder_matches(self, folder: Path) -> None:
        self.tabs.setCurrentIndex(0)
        for combo in (self.location_filter, self.right_location_filter, self.copy_filter):
            combo.setCurrentIndex(0)
        self._clear_selection()
        self.review_folder = folder
        other_files = "copies" if self.result.checksum else "filename matches"
        self.review_label.setText(f"Comparing {_display(self.review_folder)} with {other_files} elsewhere")
        self.review_label.show()
        self.clear_review.show()
        self._update_matches()

    def _clear_review(self) -> None:
        self.review_folder = None
        self.review_label.hide()
        self.clear_review.hide()
        self._update_matches()

    def _update_matches(self) -> None:
        self.files.comparison.set_results(self.result, self.review_folder, self.location_filter.currentData(),
                                          self.right_location_filter.currentData(), self.copy_filter.currentData(),
                                          self.sort_files.currentData())
        self.files.scrollToTop()
        self.files.horizontalScrollBar().setValue(0)
        self._update_delete_actions()
        self._show_summary()

    def _update_delete_actions(self) -> None:
        available = self.worker is None and self.result is not None
        can_delete = available and self.result.checksum
        model = self.files.comparison
        count = len(model.checked)
        comparing = bool(model.root_headings)
        can_select = can_delete and bool(model.rows)
        self.select_all.setVisible(not comparing)
        self.select_all.setEnabled(can_select)
        show_sides = comparing or model.columnCount() >= 2
        self.selection_actions.setStretch(2, int(show_sides))
        for side, button in enumerate(self.select_sides):
            button.setVisible(show_sides)
            button.setEnabled(can_select)
            if comparing:
                root = _display(model.root_headings[side])
                button.setText("Select all")
                button.setAccessibleName(f"Select all duplicates in {root}")
                button.setToolTip(f"Select duplicates under {root} in the current view.")
            else:
                label = ("Select all in first column", "Select all in second column")[side]
                button.setText(label)
                button.setAccessibleName(label)
                button.setToolTip(f"{label} within the current folder and copy-count filters.")
        self.select_all.setText("Select extra copies" if show_sides else "Select all")
        self.clear_selection.setEnabled(can_delete and count > 0)
        self.delete_selected.setEnabled(can_delete and count > 0)
        self.delete_selected.setText(f"Delete selected ({count:,})…" if count else "Delete selected…")
        self._update_open_file(self.files.currentIndex())
        self._show_space_totals()

    def _update_folder_actions(self) -> None:
        index = self.folders.currentIndex()
        can_use = self.worker is None and index.isValid() and index.row() < len(self.folder_pairs)
        self.review.setEnabled(can_use)
        self.open_pair.setEnabled(can_use)
        self.delete_folder.setEnabled(can_use)
        path = self.folder_pairs[index.row()][index.column()] if can_use else None
        self.delete_folder.setToolTip(_display(path) if path is not None else "")
        if path is not None:
            details = self.folder_details[path]
            self.statusBar().showMessage(
                f"{_display(path)}  ·  {details.file_count:,} files  ·  {details.subfolder_count:,} subfolders  ·  "
                f"SHA-256 tree hash  {details.digest}"
            )

    def _show_space_totals(self) -> None:
        model = self.files.comparison
        show = model.checksum and bool(model.rows)
        self.space_totals.setVisible(show)
        if not show:
            return
        savings = sum(row.estimated_savings for row in model.rows)
        text = f"Potential savings in shown groups {_format_size(savings)}"
        if model.checked:
            selected_files = [file for row in model.rows for file in row.files if file.path in model.checked]
            selected_size = sum(row.group.size_of(file) for row in model.rows
                                for file in row.files if file.path in model.checked)
            estimated = estimate_reclaimable_bytes(selected_files)
            text += f" · Selected file data {_format_size(selected_size)} · Estimated space to free {_format_size(estimated)}"
        self.space_totals.setText(text)

    def _select_all(self) -> None:
        self.files.comparison.select_all(self.review_folder or self.location_filter.currentData())

    def _select_side(self) -> None:
        model = self.files.comparison
        side = self.select_sides.index(self.sender())
        if not model.root_headings:
            model.select_all(self.review_folder or self.location_filter.currentData(), column=side)
        else:
            combo = (self.location_filter, self.right_location_filter)[side]
            folder = combo.currentData()
            if self.review_folder is not None and self.result.side_of(self.review_folder) == ("left", "right")[side]:
                folder = self.review_folder
            model.select_all(folder, side=("left", "right")[side])

    def _clear_selection(self) -> None:
        self.files.comparison.set_checked(set())

    def _preserve_copy_message(self) -> None:
        self.statusBar().showMessage("An independent copy must stay unchecked.")

    def _delete_selected(self) -> None:
        self._plan_delete()

    def _delete_folder(self) -> None:
        index = self.folders.currentIndex()
        if self.result is not None and index.isValid():
            pair = self.folder_pairs[index.row()]
            self._plan_delete(pair[index.column()], pair[1 - index.column()])

    def _plan_delete(self, folder: Path | None = None, counterpart: Path | None = None) -> None:
        if self.worker is not None or self.result is None:
            return
        try:
            plan = plan_deletion(self.result, self.files.comparison.checked, folder=folder, counterpart=counterpart)
        except DeletionError as exc:
            QMessageBox.warning(self, "Deletion selection", str(exc))
            return
        self._begin_deletion(plan)

    def _begin_deletion(self, plan: DeletionPlan, approved: Batch | None = None) -> None:
        self.worker = DeletionThread(plan, approved, self)
        self._set_scanning(True)
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.show()
        self.statusBar().showMessage("Verifying and deleting…" if approved else "Verifying selected files…")
        self.worker.finished.connect(self._deletion_finished)
        self.worker.start()

    def _confirm_deletion(self, plan: DeletionPlan, batch: Batch) -> bool:
        folder = plan.folder
        verified = [entry for entry in batch.outcomes if entry.status == "verified"]
        ready = bool(verified) and (folder is None or len(verified) == len(plan.entries))
        dialog = QDialog(self)
        dialog.setWindowTitle("Review folder deletion" if folder is not None else "Review permanent deletion")
        dialog.resize(980, 540)
        layout = QVBoxLayout(dialog)
        if folder is not None:
            for heading, path in (("Delete this folder and its contents", folder), ("Keep this folder", plan.counterpart)):
                label = QLabel(heading)
                font = label.font()
                font.setBold(True)
                label.setFont(font)
                layout.addWidget(label)
                path_label = QLabel(_display(path))
                path_label.setTextFormat(Qt.TextFormat.PlainText)
                path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                path_label.setWordWrap(True)
                layout.addWidget(path_label)
        size = sum(item.logical_bytes for item in verified)
        verified_paths = {item.path for item in verified}
        estimated = estimate_reclaimable_bytes(entry.file for entry in plan.entries if entry.file.path in verified_paths)
        summary = QLabel(
            f"{len(verified):,} verified files · {_format_size(size)} of file data · "
            f"{len(batch.outcomes) - len(verified):,} could not be verified\n"
            f"Estimated space to free {_format_size(estimated)}\n"
            "Deletion is permanent. Shared storage and snapshots can affect actual space freed."
        )
        summary.setTextFormat(Qt.TextFormat.PlainText)
        if folder is None:
            model = self.files.comparison
            visible = {file.path for row in model.rows for file in row.files}
            hidden = sum(entry.file.path not in visible for entry in plan.entries)
            if hidden:
                summary.setText(summary.text() + f"\n{hidden:,} selected files are outside the current view.")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        if folder is not None:
            table, model = _result_table(("File inside folder being deleted", "Verification"))
            model.set_rows([
                (item.path.relative_to(folder), item.detail or item.status.capitalize())
                for item in batch.outcomes
            ])
        else:
            table, model = _result_table(("Path", "Preserved copy", "Verification"))
            model.set_rows([
                (item.path, item.keeper or "", item.detail or item.status.capitalize())
                for item in batch.outcomes
            ])
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        verification_column = model.columnCount() - 1
        table.horizontalHeader().setSectionResizeMode(verification_column, QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(verification_column, 230)
        table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(dialog.reject)
        label = "Permanently delete folder" if folder is not None else f"Permanently delete {len(verified):,} files"
        confirm = buttons.addButton(label, QDialogButtonBox.ButtonRole.DestructiveRole)
        confirm.setProperty("actionTone", "delete")
        confirm.setEnabled(ready)
        confirm.clicked.connect(dialog.accept)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        layout.addWidget(buttons)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _deletion_finished(self) -> None:
        worker, self.worker = self.worker, None
        self._set_scanning(False)
        self.progress.hide()
        worker.deleteLater()
        if self.close_after_scan:
            self.close()
            return
        if worker.error is not None:
            self.statusBar().showMessage("Deletion could not proceed.")
            QMessageBox.warning(self, "Deletion stopped", worker.error)
            return
        if worker.batch is None:
            self.statusBar().showMessage("Deletion cancelled.")
            return
        if worker.approved is None:
            if any(item.status == "cancelled" for item in worker.batch.outcomes):
                self.statusBar().showMessage("Verification cancelled.")
                return
            self._show_summary()
            if self._confirm_deletion(worker.plan, worker.batch):
                self._begin_deletion(worker.plan, worker.batch)
            return

        excluded = [item for item in worker.approved.outcomes if item.status != "verified"]
        self.log_model.set_rows([
            (item.path, item.status.capitalize(), item.detail) for item in (*worker.batch.outcomes, *excluded)
        ])
        removed_files = [item for item in worker.batch.outcomes if item.status == "deleted" and item.keeper is not None]
        size = _format_size(sum(item.logical_bytes for item in removed_files))
        estimated = _format_size(sum(item.estimated_freed_bytes for item in removed_files))
        self.deletion_totals.setText(
            f"{len(removed_files):,} files deleted · File data removed {size} · Estimated space freed {estimated}"
        )
        self.deletion_totals.show()
        self.tabs.setCurrentIndex(self.log_tab)
        deleted = {item.path for item in worker.batch.outcomes if item.status == "deleted"}
        roots = [root for root in worker.plan.roots if root.path not in deleted]
        first = roots[0]
        second = roots[1] if len(roots) > 1 else None
        filters = self.requested_filters
        if second is None:
            side = "left" if first == worker.plan.roots[0] else "right"
            filters = ScanFilters(filters.include_hidden, filters.exclusions_for(side))
            if side == "right":
                self.left_input.manual = self.right_input.manual.copy()
        self.hidden.setChecked(filters.include_hidden)
        self.left_input.path.setText(str(first.path))
        self.left_input.excluded = set(filters.excluded_directories)
        self.left_input.recursive.setChecked(first.recursive)
        self.compare.setChecked(second is not None)
        self.right_input.path.setText(str(second.path) if second is not None else "")
        if second is not None:
            self.right_input.excluded = set(filters.exclusions_for("right"))
        self.right_input.recursive.setChecked(second.recursive if second is not None else True)
        self.show_log_after_scan = True
        self._begin_scan(first.path, second.path if second is not None else None, first.recursive,
                         second.recursive if second is not None else True, filters,
                         self.result.algorithm, self.result.exact_filename, self.result.checksum,
                         self.result.match_size)

    def _show_summary(self) -> None:
        result = self.result
        self.scan_totals.setVisible(result is not None)
        if result is None:
            return
        model = self.files.comparison
        shown, total = len(model.rows), len(result.groups)
        pairs = sum(row.group.independent_copies == 2 for row in model.rows)
        group_count = f"{shown:,} of {total:,}" if shown != total else f"{total:,}"
        pair_label = "pair" if pairs == 1 else "pairs"
        larger = shown - pairs
        larger_label = "group" if larger == 1 else "groups"
        folder_pairs = len(self.folder_pairs)
        folder_pair_label = "folder pair" if folder_pairs == 1 else "folder pairs"
        if result.checksum:
            summary = (f"{group_count} duplicate groups · {pairs:,} {pair_label} · "
                       f"{larger:,} {larger_label} with 3+ copies · {folder_pairs:,} {folder_pair_label}")
        else:
            mode = "Filename + size" if result.match_size else "Filename only"
            summary = (f"{group_count} match groups · {pairs:,} {pair_label} · "
                       f"{larger:,} {larger_label} with 3+ matches · {mode}")
        summary += f" · {len(result.errors):,} errors"
        if not result.checksum:
            summary += "\nEnable full-checksum matching and rescan to delete files."
        scanned = sum(result.file_counts)
        counts = f"{scanned:,} files scanned"
        if len(result.file_counts) == 2:
            first, second = result.file_counts
            left_matches = sum(file.side == "left" for row in model.rows for file in row.files)
            counts += (f" · First folder {first:,} ({left_matches:,} matches)"
                       f" · Second folder {second:,} ({model.file_count - left_matches:,} matches)")
        self.scan_totals.setText(f"{counts}\n{summary}")
        self.statusBar().clearMessage()

    def _show_check(self, index: QModelIndex) -> None:
        self._update_open_file(index)
        model = self.files.comparison
        file = model.file_at(index)
        if file is not None:
            group = model.group_at(index.row())
            size = group.size_of(file)
            if model.checksum:
                self.statusBar().showMessage(f"{model.algorithm} full-content match  ·  {size:,} bytes  ·  {group.digest}")
            else:
                match = "Filename and size match" if self.result.match_size else "Filename match"
                self.statusBar().showMessage(f"{match}  ·  {size:,} bytes")

    def _update_open_file(self, index: QModelIndex) -> None:
        file = self.files.comparison.file_at(index)
        self.open_file.setEnabled(self.worker is None and file is not None)
        self.open_file.setToolTip(_display(file.path) if file else "Choose a file to open it.")

    def _open_current_file(self) -> None:
        self._open_result_file(self.files.currentIndex())

    def _open_result_file(self, index: QModelIndex) -> None:
        file = self.files.comparison.file_at(index)
        if self.worker is None and file is not None:
            open_local_path(file.path, self)

    def _open_current_folder(self) -> None:
        file = self.files.comparison.file_at(self.files.currentIndex())
        if self.worker is None and file is not None:
            open_local_path(file.path.parent, self)

    def _file_context_menu(self, position) -> None:
        index = self.files.indexAt(position)
        file = self.files.comparison.file_at(index)
        if file is None or self.worker is not None:
            return
        self.files.setCurrentIndex(index)
        self.file_menu.popup(self.files.viewport().mapToGlobal(position))

    def _update_clear_scan(self) -> None:
        has_scan_state = self.result is not None or bool(
            self.errors_model.rows or self.left_input.path.text() or self.right_input.path.text()
        )
        self.clear_scan.setEnabled(self.worker is None and has_scan_state)

    def _clear_scan(self) -> None:
        if self.worker is not None:
            return
        self._display_result(None)
        self.left_input.clear()
        self.right_input.clear()
        self.left_input.path.setFocus()
        self.statusBar().showMessage("Scan cleared.")

    def closeEvent(self, event) -> None:
        if self.worker is not None:
            self.close_after_scan = True
            self._cancel_scan()
            event.ignore()
        else:
            if self.web_menu is not None:
                self.web_menu.stop()
            super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review duplicate files and folders side by side.",
                                     epilog="On Linux, use --web to start the browser interface.")
    parser.add_argument("folder", type=Path, nargs="?", help="first folder to prefill")
    parser.add_argument("right", type=Path, nargs="?", help="second folder to prefill for comparison")
    args = parser.parse_args(argv)
    if os.name != "nt" and not any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        print("A desktop session is required. Use --web or destroy-duplicate-files-scan FOLDER.", file=sys.stderr)
        return 2
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName("local.destroyduplicatefiles.DestroyDuplicateFiles")
    icon = QIcon()
    bundled_icon = Path(__file__).with_name("destroy-duplicate-files.png")
    if bundled_icon.is_file():
        icon.addFile(str(bundled_icon))
    for size in (48, 512):
        path = QStandardPaths.locate(
            QStandardPaths.StandardLocation.GenericDataLocation,
            f"icons/hicolor/{size}x{size}/apps/destroy-duplicate-files.png",
        )
        if path:
            icon.addFile(path)
    app.setWindowIcon(QIcon.fromTheme("destroy-duplicate-files", icon))
    window = DuplicateWindow(args.folder, args.right, appearance=Appearance(app))
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
