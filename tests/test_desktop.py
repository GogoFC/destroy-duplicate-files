import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QStyle, QStyleOptionViewItem, QTableView
except ModuleNotFoundError:
    QApplication = None
else:
    from destroy_duplicate_files.desktop import DuplicateWindow, FolderCheckDialog


@unittest.skipIf(QApplication is None, "Install the desktop extra to test the window")
class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.window = DuplicateWindow(self.root)
        self.addCleanup(self.window.close)
        self.window.show()

    def make_file(self, relative, contents):
        file = self.root / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(contents)

    def scan(self):
        self.window.start.click()
        self.wait_for_worker()
        self.assertIsNotNone(self.window.result, self.window.statusBar().currentMessage())

    def wait_for_worker(self):
        deadline = monotonic() + 5
        while self.window.worker is not None and monotonic() < deadline:
            self._process_events()
        self.assertIsNone(self.window.worker, "Desktop scan did not finish")

    def _process_events(self):
        self.app.processEvents()
        sleep(0.01)

    def displayed_paths(self, row):
        model = self.window.files.model()
        return [
            model.index(row, column).data(Qt.ItemDataRole.ToolTipRole).splitlines()[0]
            for column in range(model.columnCount())
            if model.index(row, column).data() is not None
        ]

    def test_all_matches_show_directly_and_whole_folder_review_filters_them(self):
        self.make_file("Library/track.ogg", b"music")
        self.make_file("Old backup/renamed.ogg", b"music")
        self.make_file("Old backup/favorite.ogg", b"music")
        self.make_file("Other copy/listen.ogg", b"music")
        self.make_file("Other copy/doc.txt", b"document")
        self.make_file("Somewhere/doc.txt", b"document")
        self.make_file("Somewhere/listen.ogg", b"music")
        self.scan()

        self.assertEqual(self.window.tabs.tabText(1), "Duplicate folders")
        model = self.window.files.model()
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.columnCount(), 5)
        self.assertEqual(model.initial_columns, 2)
        self.assertEqual(self.displayed_paths(1), [str(self.root / path) for path in (
            "Other copy/doc.txt", "Somewhere/doc.txt",
        )])
        self.assertEqual(model.headerData(0, Qt.Orientation.Vertical), "5 copies\n5 B each")
        self.assertEqual(self.displayed_paths(0), [str(self.root / path) for path in (
            "Library/track.ogg", "Old backup/favorite.ogg", "Old backup/renamed.ogg", "Other copy/listen.ogg",
            "Somewhere/listen.ogg",
        )])

        self.window.tabs.setCurrentIndex(1)
        self.window.folders.setCurrentIndex(self.window.folders_model.index(0, 0))
        self.window.review.click()
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.assertEqual(model.rowCount(), 2)
        self.assertTrue(all(self.displayed_paths(row)[0].startswith(str(self.root / "Other copy")) for row in range(2)))

    def test_empty_files_are_skipped_and_all_nonempty_copies_are_shown(self):
        self.make_file("Documents/blue angel sinful dogg.txt", b"")
        for index in range(11):
            self.make_file(f"Locks/{index}.lock", b"")
        for index in range(12):
            self.make_file(f"Copies/{index}.bin", b"twelve copies")
        self.make_file("A/report.txt", b"alpha")
        self.make_file("B/report.txt", b"alpha")
        self.make_file("C/report.txt", b"bravo")
        self.make_file("D/REPORT.txt", b"alpha")
        self.scan()
        w = self.window
        model = w.files.model()
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(w.location_filter.findText(str(self.root / "Locks")), -1)
        self.assertEqual(w.location_filter.findText(str(self.root / "Documents")), -1)
        row = next(i for i, r in enumerate(model.rows) if len(r.files) == 12)
        self.assertEqual(model.headerData(row, Qt.Orientation.Vertical), "12 copies\n13 B each")
        self.assertEqual(len(self.displayed_paths(row)), 12)
        self.assertEqual(model.initial_columns, 3)
        w.files.horizontalScrollBar().setValue(w.files.horizontalScrollBar().maximum())
        self.assertTrue(w.files.viewport().rect().intersects(w.files.visualRect(model.index(row, 11))))
        w.criteria_button.click()
        self.assertTrue(w.criteria_dialog.isVisible())
        w.algorithm.setCurrentText("SHA-256")
        self.assertIn("filenames may differ", w.scanned_criteria.text())
        self.assertTrue(w.exact_filename.isVisibleTo(w.criteria_dialog))
        QTest.mouseClick(w.exact_filename, Qt.MouseButton.LeftButton)
        w.criteria_dialog.close()
        self.scan()
        group, = w.result.groups
        self.assertEqual({file.path for file in group.files}, {self.root / "A/report.txt", self.root / "B/report.txt"})
        self.assertEqual(group.digest, hashlib.sha256(b"alpha").hexdigest())
        self.assertIn("SHA-256", w.scanned_criteria.text())
        self.assertIn("identical filenames required", w.scanned_criteria.text())

    def test_match_criteria_switches_between_checksum_and_filename_scans(self):
        self.make_file("A/report.txt", b"alpha")
        self.make_file("B/report.txt", b"beta")
        self.make_file("C/report.txt", b"gamma")
        self.make_file("D/copy.txt", b"alpha")
        w = self.window
        self.assertEqual(w.next_criteria.text(), "Next scan · BLAKE3 checksum")
        self.scan()
        self.assertTrue(w.result.checksum)
        self.assertTrue(w.select_all.isEnabled())
        w.criteria_button.click()
        w.checksum.click()
        self.assertTrue(w.exact_filename.isChecked())
        self.assertFalse(w.same_size.isChecked())
        self.assertFalse(w.algorithm.isEnabled())
        self.assertEqual(w.next_criteria.text(), "Next scan · Filename only")
        self.assertIn("BLAKE3", w.scanned_criteria.text())
        self.assertTrue(w.select_all.isEnabled())
        w.criteria_dialog.close()
        self.scan()

        model = w.files.comparison
        group, = w.result.groups
        self.assertFalse(w.result.checksum)
        self.assertIsNone(group.digest)
        self.assertEqual(group.independent_copies, 3)
        self.assertEqual(model.headerData(0, Qt.Orientation.Vertical), "3 matches\nMixed sizes")
        w.files.setCurrentIndex(model.index(0, 0))
        self.assertTrue(w.open_file.isEnabled())
        self.assertFalse(w.select_all.isEnabled())
        self.assertFalse(w.delete_selected.isEnabled())
        self.assertTrue(w.space_totals.isHidden())
        self.assertIn("Filename match", w.statusBar().currentMessage())

        w.criteria_button.click()
        w.same_size.click()
        self.assertEqual(w.next_criteria.text(), "Next scan · Filename + size")
        w.criteria_dialog.close()
        self.scan()
        group, = w.result.groups
        self.assertEqual(group.size, 5)
        self.assertEqual(group.independent_copies, 2)

        w.criteria_button.click()
        w.checksum.click()
        self.assertTrue(w.same_size.isChecked())
        self.assertFalse(w.same_size.isEnabled())
        self.assertTrue(w.algorithm.isEnabled())
        w.exact_filename.click()
        w.criteria_dialog.close()
        self.scan()
        self.assertTrue(w.result.checksum)
        self.assertTrue(w.select_all.isEnabled())

    def test_nested_documents_matches_stay_visible_with_hidden_entries_excluded(self):
        self.make_file("Apps/licence", b"licence")
        self.make_file("Tools/licence", b"licence")
        self.make_file("Documents/work/report", b"report")
        self.make_file("Documents/archive/renamed", b"report")
        self.make_file("Documents/.hidden/report", b"report")
        self.make_file("Downloads/copy", b"report")
        self.scan()
        model = self.window.files.model()
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.columnCount(), 3)
        for row in range(2):
            self.assertTrue(model.index(row, 0).data())
            self.assertTrue(model.index(row, 1).data())
        self.assertFalse(self.window.files.horizontalHeader().sectionsClickable())
        self.window.location_filter.setCurrentText(str(self.root / "Documents"))
        self.assertEqual(model.rowCount(), 1)
        self.assertCountEqual(self.displayed_paths(0), [
            str(self.root / "Documents/work/report"), str(self.root / "Documents/archive/renamed"),
            str(self.root / "Downloads/copy"),
        ])
        self.window.select_all.click()
        self.assertEqual(model.checked, {self.root / "Documents/archive/renamed", self.root / "Documents/work/report"})
        self.window.location_filter.setCurrentText(str(self.root / "Documents/archive"))
        self.window.select_all.click()
        self.assertEqual(model.checked, {self.root / "Documents/archive/renamed"})

    def test_folder_pairs_show_the_differing_path_components_first(self):
        prefix = "Documents/edk/release"
        suffix = "Library/SmmRelocationLib/Ia32"
        first = self.root / prefix / "OvmfPkg" / suffix
        second = self.root / prefix / "UefiCpuPkg" / suffix
        for folder in (first, second):
            self.make_file(folder / "same", b"data")
        self.scan()
        index = self.window.folder_pairs.index((first, second))
        a, b = (self.window.folders_model.index(index, column) for column in (0, 1))
        self.assertEqual(a.data().splitlines(), [f"OvmfPkg/{suffix}", str(first)])
        self.assertEqual(b.data().splitlines(), [f"UefiCpuPkg/{suffix}", str(second)])
        self.assertEqual(a.data(Qt.ItemDataRole.ToolTipRole), str(first))
        self.assertEqual(b.data(Qt.ItemDataRole.ToolTipRole), str(second))
        self.assertTrue(all(a != b for a, b in self.window.folder_pairs))

    def test_same_folder_duplicates_appear_in_both_panes(self):
        self.make_file("folder/file 1", b"same-folder contents")
        self.make_file("folder/file 2", b"same-folder contents")
        self.scan()

        model = self.window.files.model()
        self.assertEqual(model.columnCount(), 2)
        self.assertEqual(self.displayed_paths(0), [str(self.root / path) for path in ("folder/file 1", "folder/file 2")])
        self.assertEqual(self.window.folders_model.rowCount(), 0)
        left, right = self.window.select_sides
        self.assertTrue(left.isVisible() and right.isVisible())
        QTest.mouseClick(left, Qt.MouseButton.LeftButton)
        self.assertEqual(model.checked, {self.root / "folder/file 1"})
        QTest.mouseClick(right, Qt.MouseButton.LeftButton)
        self.assertEqual(model.checked, {self.root / "folder/file 2"})
        self.assertTrue(self.window.delete_selected.isEnabled())

    def test_folder_filter_and_click_in_third_pane_highlight_every_copy(self):
        self.make_file("Library/photo.jpg", b"photo content")
        self.make_file("Backup/copy.jpg", b"photo content")
        self.make_file("Old photos/old.jpg", b"photo content")
        self.make_file("Backup/manual.pdf", b"manual content")
        self.make_file("Archive/manual.pdf", b"manual content")
        self.scan()

        combo = self.window.location_filter
        index = combo.findText(str(self.root / "Library"))
        self.assertGreater(index, 0)
        self.assertEqual(combo.itemData(index, Qt.ItemDataRole.ToolTipRole), str(self.root / "Library"))
        self.assertNotIn("Library", [self.window.tabs.tabText(tab) for tab in range(self.window.tabs.count())])
        combo.setCurrentIndex(index)
        model = self.window.files.model()
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(self.displayed_paths(0)[0], str(self.root / "Library/photo.jpg"))
        for column in (1, 2):
            with self.subTest(column=column):
                cell = model.index(0, column)
                self.window.files.scrollTo(cell)
                QTest.mouseClick(self.window.files.viewport(), Qt.MouseButton.LeftButton,
                                 pos=self.window.files.visualRect(cell).center())
                selected = self.window.files.selectionModel().selectedIndexes()
                self.assertEqual({index.column() for index in selected}, {0, 1, 2})
                self.assertIn("BLAKE3 full-content match", self.window.statusBar().currentMessage())
                self.assertIn(self.window.result.groups[0].digest, self.window.statusBar().currentMessage())

    def test_file_open_actions_use_clicked_copy_without_marking_it_for_deletion(self):
        self.make_file("First/screenshot 1.png", b"matching content")
        self.make_file("Second/screenshot #2.png", b"matching content")
        self.scan()
        w = self.window
        table = w.files
        model = table.comparison
        left = table.visualRect(model.index(0, 0)).center()
        right = table.visualRect(model.index(0, 1)).center()
        with patch("destroy_duplicate_files.folder_browser.QDesktopServices.openUrl", return_value=True) as opened:
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=right)
            self.assertTrue(w.open_file.isEnabled())
            w.open_file.click()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), self.root / "Second/screenshot #2.png")
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=left)
            QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=left)
            self.assertEqual(opened.call_count, 2)
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), self.root / "First/screenshot 1.png")
            w._file_context_menu(right)
            w.file_menu.actions()[1].trigger()
            w.file_menu.close()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), self.root / "Second")
        self.assertFalse(model.checked)
        self.assertFalse(w.delete_selected.isEnabled())

    def test_two_folder_scan_keeps_each_selected_root_on_its_side(self):
        self.make_file("Left/alpha/original", b"shared content")
        self.make_file("Left/beta/duplicate", b"shared content")
        self.make_file("Right/nested/copy", b"shared content")
        self.make_file("Left/gamma/another", b"another match")
        self.make_file("Right/archive/another", b"another match")
        self.make_file("Right/backup/another", b"another match")
        self.make_file("Left/one-side-1", b"only on the left")
        self.make_file("Left/one-side-2", b"only on the left")
        self.window.left_input.path.setText(str(self.root / "Left"))
        self.assertFalse(self.window.right_input.isVisible())

        self.window.compare.click()
        self.assertTrue(self.window.right_input.isVisible())
        self.window.start.click()
        self.assertIsNone(self.window.worker)
        self.assertIn("second folder", self.window.statusBar().currentMessage())

        self.window.right_input.path.setText(str(self.root / "Right"))
        self.scan()
        w = self.window
        self.assertEqual(w.result.mode, "cross-directory")
        model = w.files.model()
        self.assertEqual(model.columnCount(), 2)
        self.assertEqual(model.rowCount(), 4)
        self.assertIn("2 duplicate groups · 0 pairs · 2 groups with 3+ copies", w.scan_totals.text())
        self.assertIn("First folder 5 (3 matches) · Second folder 3 (3 matches)", w.scan_totals.text())
        self.assertEqual([model.headerData(column, Qt.Orientation.Horizontal) for column in range(2)],
                         [str(self.root / "Left"), str(self.root / "Right")])
        paths = [[model.file_at(model.index(row, column)) for column in range(2)] for row in range(4)]
        self.assertEqual([[file.path.relative_to(self.root).as_posix() if file else None for file in pair]
                          for pair in paths], [
            ["Left/alpha/original", "Right/nested/copy"],
            ["Left/beta/duplicate", None],
            ["Left/gamma/another", "Right/archive/another"],
            [None, "Right/backup/another"],
        ])
        left, right = w.select_sides
        self.assertFalse(w.select_all.isVisible())
        self.assertTrue(left.isVisible())
        self.assertTrue(right.isVisible())
        self.assertLess(left.geometry().bottom(), w.files.geometry().top())
        self.assertLess(left.geometry().right(), w.delete_selected.geometry().left())
        self.assertLess(w.delete_selected.geometry().right(), right.geometry().left())
        QTest.mouseClick(left, Qt.MouseButton.LeftButton)
        self.assertEqual(model.checked, {self.root / "Left" / path for path in (
            "alpha/original", "beta/duplicate", "gamma/another",
        )})
        QTest.mouseClick(right, Qt.MouseButton.LeftButton)
        self.assertEqual(model.checked, {self.root / "Right" / path for path in (
            "nested/copy", "archive/another", "backup/another",
        )})
        self.assertEqual(model.rowCount(), 4)
        with patch.object(w, "_begin_deletion") as begin:
            w.delete_selected.click()
        entries = begin.call_args.args[0].entries
        self.assertEqual({entry.file.path for entry in entries}, model.checked)
        self.assertTrue(all(entry.keeper.path.is_relative_to(self.root / "Left") for entry in entries))

        backup = model.index(3, 1)
        QTest.mouseClick(w.files.viewport(), Qt.MouseButton.LeftButton, pos=w.files.visualRect(backup).center())
        style = QStyleOptionViewItem()
        w.files.itemDelegate().initStyleOption(style, model.index(2, 0))
        self.assertTrue(style.state & QStyle.StateFlag.State_Selected)
        self.assertIn(model.rows[1].group.digest, w.statusBar().currentMessage())
        self.assertEqual(w.location_filter.findText(str(self.root / "Right/backup")), -1)
        self.assertEqual(w.right_location_filter.findText(str(self.root / "Left/gamma")), -1)
        w.right_location_filter.setCurrentText(str(self.root / "Right/backup"))
        right.click()
        self.assertEqual(model.checked, {self.root / "Right/backup/another"})
        left.click()
        self.assertEqual(model.checked, {self.root / "Left/gamma/another"})
        self.assertEqual(model.rowCount(), 2)
        w.location_filter.setCurrentText(str(self.root / "Left/alpha"))
        self.assertEqual(model.rowCount(), 0)
        self.assertIn("0 of 2 duplicate groups", w.scan_totals.text())
        w.right_location_filter.setCurrentIndex(0)
        self.assertEqual(model.rowCount(), 2)
        self.assertTrue(all(row.group.independent_copies == 3 for row in model.rows))

        self.window.right_input.recursive.setChecked(False)
        self.scan()
        self.assertTrue(self.window.left_input.recursive.isChecked())
        self.assertEqual(self.window.files.model().rowCount(), 0)
        self.assertEqual(model.columnCount(), 2)

    def test_bulk_selection_keeps_a_copy_without_ticking_individual_boxes(self):
        self.make_file("Original/a", b"first content")
        self.make_file("Copies/a", b"first content")
        self.make_file("Original/b", b"second content")
        self.make_file("Copies/b", b"second content")
        self.make_file("Third/a", b"first content")
        self.scan()
        model = self.window.files.model()
        self.assertTrue(self.window.select_all.isEnabled())
        self.window.select_all.click()
        self.assertEqual(model.checked, {self.root / path for path in ("Original/a", "Original/b", "Third/a")})
        self.assertEqual(model.headerData(0, Qt.Orientation.Horizontal), str(self.root / "Copies"))
        self.window.location_filter.setCurrentText(str(self.root / "Copies"))
        self.window.select_all.click()
        self.assertEqual(model.checked, {self.root / "Copies/a", self.root / "Copies/b"})
        self.assertEqual(model.index(0, 0).data(Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        pair_row = next(index for index, row in enumerate(model.rows) if len(row.files) == 2)
        self.assertFalse(model.setData(model.index(pair_row, 1), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        self.assertIn("(2)", self.window.delete_selected.text())
        self.window.location_filter.setCurrentText(str(self.root / "Third"))
        self.assertFalse(model.checked)
        self.window.select_all.click()
        self.assertEqual(model.checked, {self.root / "Third/a"})

    def test_all_folders_shows_larger_groups_first_and_copy_count_filter_limits_selection(self):
        w = self.window
        for number, folder in ((2, "A"), (3, "B"), (8, "media")):
            self.make_file(f"First/{folder}/copy0", str(number).encode())
            for index in range(1, number):
                self.make_file(f"Second/{folder}/copy{index}", str(number).encode())
        w.left_input.path.setText(str(self.root / "First"))
        w.compare.click()
        w.right_input.path.setText(str(self.root / "Second"))
        self.scan()
        model = w.files.comparison
        self.assertEqual([row.group.independent_copies for row in model.rows], [8, 3, 2])
        self.assertEqual(model.headerData(0, Qt.Orientation.Vertical), "8 copies\n1 B each")
        self.assertIn("3 duplicate groups · 1 pair · 2 groups with 3+ copies", w.scan_totals.text())

        w.copy_filter.setCurrentIndex(w.copy_filter.findData(3))
        self.assertEqual([row.group.independent_copies for row in model.rows], [3])
        w.select_sides[1].click()
        self.assertEqual(model.checked, {self.root / "Second/B/copy1", self.root / "Second/B/copy2"})
        w.copy_filter.setCurrentIndex(w.copy_filter.findData(-1))
        self.assertFalse(model.checked)
        self.assertEqual([row.group.independent_copies for row in model.rows], [8, 3])
        w.copy_filter.setCurrentIndex(0)
        self.assertEqual([row.group.independent_copies for row in model.rows], [8, 3, 2])

    def test_folder_chart_ranks_by_count_or_size_and_opens_matching_groups(self):
        w = self.window
        deepest = self.root / "A/Small/Year/Month"
        for index in range(4):
            self.make_file(deepest / str(index), b"abc")
        self.make_file("Other/small", b"abc")
        for path in ("Large/one", "Other/one", "Other/two"):
            self.make_file(path, b"b" * 65536)
        self.scan()
        page = w.folder_statistics
        w.tabs.setCurrentWidget(page)
        model = page.model

        def top_folders():
            return [model.index(row, 0).data(Qt.ItemDataRole.UserRole)[1].name for row in range(model.rowCount())]

        def click_triangle(index):
            rectangle = page.table.visualRect(index)
            position = QPoint(rectangle.left() - page.table.indentation() // 2, rectangle.center().y())
            QTest.mouseClick(page.table.viewport(), Qt.MouseButton.LeftButton, pos=position)

        self.assertEqual(top_folders(), ["A", "Other", "Large"])
        self.assertEqual([model.index(0, column).data() for column in (1, 2, 3)], ["4", "12 B", "50%"])
        parent = model.index(0, 0)
        for segment in ("Small", "Year", "Month"):
            self.assertFalse(page.table.isExpanded(parent))
            click_triangle(parent)
            self.assertTrue(page.table.isExpanded(parent))
            parent = model.index(0, 0, parent)
            self.assertEqual(parent.data(), segment)
        self.assertFalse(model.hasChildren(parent))
        page.metric.setCurrentIndex(1)
        self.assertEqual(top_folders(), ["Other", "Large", "A"])
        self.assertTrue(page.table.isExpanded(model.index(2, 0)))
        page.metric.setCurrentIndex(0)
        root = model.index(0, 0)
        click_triangle(root)
        self.assertFalse(page.table.isExpanded(root))
        page.table.setCurrentIndex(root)
        page.open_subfolders.click()
        self.assertEqual(top_folders(), ["Small"])
        self.assertEqual(model.index(0, 3).data(), "100%")
        page.table.setCurrentIndex(model.index(0, 0))
        page.match_button.click()
        self.assertEqual(w.tabs.currentIndex(), 0)
        self.assertEqual(w.review_folder, self.root / "A/Small")
        model = w.files.comparison
        self.assertEqual([row.group.size for row in model.rows], [3])
        w.select_all.click()
        self.assertEqual(model.checked, {deepest / str(index) for index in range(4)})

    def test_file_size_and_savings_sort_keep_selected_paths(self):
        w = self.window
        for folder in ("A", "B", "C"):
            self.make_file(f"{folder}/small", b"a" * 4096)
        for folder in ("A", "B"):
            self.make_file(f"{folder}/large", b"b" * 65536)
        self.scan()
        model = w.files.comparison
        self.assertEqual([r.group.size for r in model.rows], [4096, 65536])
        w.location_filter.setCurrentText(str(self.root / "B"))
        w.select_all.click()
        checked = {self.root / "B/small", self.root / "B/large"}
        self.assertEqual(model.checked, checked)
        self.assertIn("Selected file data 68.0 KiB", w.space_totals.text())
        self.assertIn("Estimated space to free", w.space_totals.text())
        w.sort_files.setCurrentText("Largest files")
        self.assertEqual([r.group.size for r in model.rows], [65536, 4096])
        self.assertEqual(model.checked, checked)
        w.sort_files.setCurrentText("Smallest files")
        self.assertEqual([r.group.size for r in model.rows], [4096, 65536])
        w.sort_files.setCurrentText("Most space to free")
        savings = [r.estimated_savings for r in model.rows]
        self.assertEqual(savings, sorted(savings, reverse=True))
        self.assertEqual(model.checked, checked)

    def test_nested_scan_uses_each_pickers_exclusions_and_preserves_them_after_deletion(self):
        w = self.window
        self.make_file("Documents/report", b"shared")
        self.make_file("Downloads/report", b"shared")
        self.make_file("Other/report", b"shared")
        w.left_input.excluded.update({self.root / "Documents", self.root / "Other"})
        w.compare.click()
        w.right_input.path.setText(str(self.root / "Documents"))
        self.scan()
        self.assertEqual(self.displayed_paths(0), [str(self.root / "Downloads/report"),
                                                  str(self.root / "Documents/report")])
        self.assertEqual(w.folder_pairs, [(self.root / "Downloads", self.root / "Documents")])
        w.select_sides[0].click()
        self.assertEqual(w.files.comparison.checked, {self.root / "Downloads/report"})
        with tempfile.TemporaryDirectory() as state, patch.dict(os.environ, {"XDG_STATE_HOME": state}), patch.object(
            w, "_confirm_deletion", return_value=True,
        ):
            w.delete_selected.click()
            self.wait_for_worker()
        self.assertIsNotNone(w.result)
        self.assertEqual(w.result.mode, "cross-directory")
        self.assertFalse(w.result.groups)
        self.assertEqual(w.result.filters.excluded_directories, (self.root / "Documents", self.root / "Other"))
        self.assertEqual(w.result.filters.right_excluded_directories, ())
        self.assertTrue((self.root / "Documents/report").is_file())
        self.assertTrue((self.root / "Other/report").is_file())
        self.assertFalse((self.root / "Downloads/report").exists())
        self.assertIn("File data removed 6 B", w.deletion_totals.text())
        self.assertIn("Estimated space freed", w.deletion_totals.text())

    def test_single_folder_select_all_follows_filter_instead_of_focused_cell(self):
        for folder in ("A", "B"):
            self.make_file(f"{folder}/one", b"one")
        for folder in ("B", "C"):
            self.make_file(f"{folder}/two", b"two")
        self.scan()
        w = self.window
        w.location_filter.setCurrentText(str(self.root / "A"))
        model = w.files.comparison
        table = w.files
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualRect(model.index(0, 1)).center())
        self.assertEqual(w.select_all.text(), "Select extra copies")
        w.select_all.click()
        self.assertEqual(model.checked, {self.root / "A/one"})
        self.assertEqual(w.location_filter.currentData(), self.root / "A")

    def test_rescan_and_clear_scan_reset_both_folder_pickers(self):
        w = self.window
        w.exact_filename.setChecked(True)
        self.make_file("Skip/Nested/one", b"ignored")
        self.make_file("Other/Second/one", b"another folder")
        w.left_input.excluded.add(self.root / "Skip")
        w.left_input.manual.add(self.root / "Skip/Nested")
        w.right_input.path.setText(str(self.root / "Other"))
        w.right_input.excluded.add(self.root / "Other/Second")
        self.make_file("A/match", b"same")
        self.scan()
        self.assertEqual(w.start.text(), "Rescan")
        self.assertTrue(w.start.isVisible())
        self.make_file("B/match", b"same")
        QTest.mouseClick(w.start, Qt.MouseButton.LeftButton)
        self.wait_for_worker()
        self.assertEqual(len(w.result.groups), 1)
        self.make_file("C/match", b"same")
        previous = w.result
        QTest.keyClick(w, Qt.Key.Key_F5)
        deadline = monotonic() + 2
        while w.result is previous and monotonic() < deadline:
            self._process_events()
        self.assertIsNot(w.result, previous)
        self.wait_for_worker()
        self.assertEqual(len(w.result.groups[0].files), 3)
        w.location_filter.setCurrentText(str(self.root / "B"))
        w.select_all.click()
        self.assertTrue(w.delete_selected.isEnabled())
        w.left_input.scope.click()
        nested, = self._wait_for_items(w.left_input, "Skip/Nested")
        self.assertEqual(nested.checkState(), Qt.CheckState.Unchecked)
        w.left_input.dialog.accept()
        self.assertTrue(w.clear_scan.isVisible())
        QTest.mouseClick(w.clear_scan, Qt.MouseButton.LeftButton)
        self.assertTrue(w.isVisible())
        self.assertIsNone(w.result)
        self.assertIsNone(w.last_scan)
        self.assertTrue(w.exact_filename.isChecked())
        for picker in (w.left_input, w.right_input):
            self.assertEqual(picker.path.text(), "")
            self.assertFalse(picker.scope.isEnabled())
            self.assertFalse(picker.excluded)
            self.assertFalse(picker.manual)
            self.assertEqual(picker.folders.count(), 0)
            self.assertEqual(picker.root_label.text(), "")
        self.assertEqual(w.files.model().rowCount(), 0)
        self.assertEqual(w.folders_model.rowCount(), 0)
        self.assertFalse(w.delete_selected.isEnabled())
        self.assertFalse(w.clear_scan.isEnabled())
        self.assertEqual(w.start.text(), "Scan")
        w.left_input.path.setText(str(self.root / "Other"))
        w.left_input.scope.click()
        second, = self._wait_for_items(w.left_input, "Second")
        self.assertEqual(second.checkState(), Qt.CheckState.Checked)
        self.assertEqual(w.left_input.folders.count(), 1)
        w.left_input.dialog.accept()
        w.left_input.path.setText(str(self.root))
        w.left_input.scope.click()
        skip, = self._wait_for_items(w.left_input, "Skip")
        self.assertEqual(skip.checkState(), Qt.CheckState.Checked)
        w.left_input.dialog.accept()

    def test_clear_scan_clears_a_failed_scan(self):
        w = self.window
        w.left_input.path.setText(str(self.root / "missing"))
        w.start.click()
        self.assertFalse(w.clear_scan.isEnabled())
        self.wait_for_worker()
        self.assertEqual(w.errors_model.rowCount(), 1)
        self.assertTrue(w.clear_scan.isEnabled())
        w.clear_scan.click()
        self.assertEqual(w.errors_model.rowCount(), 0)
        self.assertEqual(w.tabs.currentIndex(), 0)
        self.assertEqual(w.left_input.path.text(), "")

    def test_delete_folder_button_requires_review_and_rescans_after_confirmation(self):
        self.make_file("Copies/nested/a", b"first content")
        self.make_file("Original/nested/a", b"first content")
        self.make_file("Ignored/nested/a", b"first content")
        self.window.left_input.excluded.add(self.root / "Ignored")
        self.scan()
        self.window.tabs.setCurrentIndex(1)
        table = self.window.folders
        self.assertLess(self.window.delete_folder.geometry().bottom(), table.geometry().top())

        def click_delete(column):
            cell = table.visualRect(self.window.folders_model.index(0, column))
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
            self.window.delete_folder.click()

        reviewed = []

        def cancel_review(dialog):
            labels = [label.text() for label in dialog.findChildren(QLabel)]
            model = dialog.findChild(QTableView).model()
            reviewed.append((dialog.windowTitle(), labels[:4], model.headings, model.rows))
            return QDialog.DialogCode.Rejected

        with patch.object(QDialog, "exec", new=cancel_review):
            click_delete(0)
            self.wait_for_worker()
        self.assertEqual(reviewed, [(
            "Review folder deletion",
            ["Delete this folder and its contents", str(self.root / "Copies"),
             "Keep this folder", str(self.root / "Original")],
            ("File inside folder being deleted", "Verification"),
            [(Path("nested/a"), "Verified")],
        )])
        self.assertTrue((self.root / "Copies/nested/a").exists())
        self.assertTrue((self.root / "Original/nested/a").exists())
        with tempfile.TemporaryDirectory() as state:
            with patch.dict(os.environ, {"XDG_STATE_HOME": state}), patch.object(
                self.window, "_confirm_deletion", return_value=True,
            ) as confirm:
                click_delete(1)
                self.wait_for_worker()
                confirm.assert_called_once()
                self.assertEqual(confirm.call_args.args[0].folder, self.root / "Original")
        self.assertFalse((self.root / "Original").exists())
        self.assertTrue((self.root / "Copies/nested/a").exists())
        self.assertTrue((self.root / "Ignored/nested/a").exists())
        self.assertEqual(self.window.result.groups, ())
        self.assertEqual(self.window.tabs.currentIndex(), self.window.log_tab)
        self.assertEqual(self.window.log_model.rowCount(), 3)

    def test_exact_folder_dialog_shows_counts_without_replacing_duplicate_results(self):
        self.make_file("A/shared", b"same content")
        self.make_file("B/shared", b"same content")
        self.make_file("B/extra", b"another file")
        self.scan()
        result = self.window.result
        self.window.tabs.setCurrentIndex(1)
        self.window.check_folders.click()
        dialog = self.window.findChild(FolderCheckDialog)
        self.assertTrue(dialog.isVisible())
        dialog.first.path.setText(str(self.root / "A"))
        dialog.second.path.setText(str(self.root / "B"))
        dialog.start.click()
        deadline = monotonic() + 5
        while dialog.worker is not None and monotonic() < deadline:
            self._process_events()
        self.assertIsNone(dialog.worker)
        self.assertEqual(dialog.status.text(), "Folders differ.")
        self.assertIn("First folder 1 · Second folder 2 · Total 3", dialog.counts.text())
        self.assertIn("Shared file paths 1 · Matching SHA-256 1", dialog.counts.text())
        self.assertEqual(dialog.details.rows, [(Path("extra"), "Only in second folder")])
        dialog.reject()
        self.assertIs(self.window.result, result)

    def test_folder_pairs_can_be_opened_and_browsed_side_by_side(self):
        for folder in ("Backup", "Primary"):
            self.make_file(f"{folder}/nested/same.txt", b"matched contents")
        self.scan()
        self.window.tabs.setCurrentIndex(1)
        self.assertEqual(self.window.folder_pairs[0], (self.root / "Backup", self.root / "Primary"))
        self.window.folders.setCurrentIndex(self.window.folders_model.index(0, 0))
        self.window.open_pair.click()
        browser = self.window.browser
        self.assertEqual(self.window.folder_pages.currentIndex(), 1)
        deadline = monotonic() + 2
        model = browser.models[1]
        root = browser.views[1].rootIndex()
        while not model.rowCount(root) and monotonic() < deadline:
            self._process_events()
        browser._activated(model.index(0, 0, root))
        self.assertEqual([label.text() for label in browser.labels],
                         [str(self.root / folder / "nested") for folder in ("Backup", "Primary")])
        browser.up.click()
        self.assertEqual(browser.relative, Path())

    def test_subfolder_popup_keeps_selections_when_closed_and_reopened(self):
        self.make_file("Documents/one", b"same")
        self.make_file("Backup/two", b"same")
        self.make_file(".local/three", b"same")
        picker = self.window.left_input
        self.assertFalse(picker.dialog.isVisible())
        picker.scope.click()
        self.assertIs(self.app.activeModalWidget(), picker.dialog)
        self.assertIs(picker.folders.window(), picker.dialog)
        self.assertGreater(picker.folders.height(), picker.dialog.height() // 2)
        deadline = monotonic() + 2
        while picker.folders.count() < 3 and monotonic() < deadline:
            self._process_events()
        items = {picker.folders.item(i).text(): picker.folders.item(i) for i in range(picker.folders.count())}
        self.assertEqual(set(items), {"Documents", "Backup", ".local"})
        self.assertEqual(items[".local"].checkState(), Qt.CheckState.Unchecked)
        items["Backup"].setCheckState(Qt.CheckState.Unchecked)
        done = next(button for button in picker.dialog.findChildren(QPushButton) if button.text() == "Done")
        done.click()
        self.assertFalse(picker.dialog.isVisible())
        picker.scope.click()
        backup, = self._wait_for_items(picker, "Backup")
        self.assertEqual(backup.checkState(), Qt.CheckState.Unchecked)
        QTest.keyClick(picker.dialog, Qt.Key.Key_Escape)
        self.assertFalse(picker.dialog.isVisible())
        self.scan()
        self.assertEqual(self.window.result.filters.excluded_directories, (self.root / "Backup",))
        self.assertFalse(self.window.result.groups)

    def test_unchecking_after_scan_updates_both_tabs_and_safe_selections(self):
        for folder in ("A", "B", "C"):
            self.make_file(f"{folder}/same", b"three copies")
        self.make_file("A/two", b"two copies")
        self.make_file("Other/two", b"two copies")
        self.scan()
        w = self.window
        w.location_filter.setCurrentText(str(self.root / "Other"))
        w.select_all.click()
        self.assertTrue(w.delete_selected.isEnabled())
        w.tabs.setCurrentIndex(1)
        w.left_input.scope.click()
        item, = self._wait_for_items(w.left_input, "A")
        with patch("destroy_duplicate_files.desktop.scan", side_effect=AssertionError("Unexpected rescan")):
            item.setCheckState(Qt.CheckState.Unchecked)
            self.assertEqual(w.tabs.currentIndex(), 1)
            self.assertEqual(w.result.groups[0].independent_copies, 2)
            self.assertEqual(len(w.result.groups), 1)
            self.assertEqual(w.folder_pairs, [(self.root / "B", self.root / "C")])
            self.assertEqual(w.location_filter.findText(str(self.root / "A")), -1)
            self.assertFalse(w.delete_selected.isEnabled())
            self.assertEqual(set(self.displayed_paths(0)), {str(self.root / folder / "same") for folder in ("B", "C")})
            item.setCheckState(Qt.CheckState.Checked)
            self.assertEqual(len(w.result.groups), 2)
            self.assertNotEqual(w.location_filter.findText(str(self.root / "A")), -1)

    def _wait_for_items(self, picker, name):
        name = str(Path(name))
        deadline = monotonic() + 2
        while monotonic() < deadline:
            items = picker.folders.findItems(name, Qt.MatchFlag.MatchExactly)
            if items:
                return items
            self._process_events()
        self.fail(f"Folder checklist did not show {name}")

    def test_subfolder_bulk_buttons_keep_hidden_folders_and_other_side_exclusions(self):
        self.make_file("Left/top", b"top-level match")
        self.make_file("Right/top", b"top-level match")
        self.make_file("Left/Docs/report", b"nested match")
        self.make_file("Right/Backup/report", b"nested match")
        self.make_file("Left/Docs/nested/report", b"manual exclusion")
        self.make_file("Left/.local/item", b"hidden file")
        self.make_file("Right/Skip/item", b"excluded on the right")
        w = self.window
        left, right = w.left_input, w.right_input
        left.path.setText(str(self.root / "Left"))
        w.compare.click()
        right.path.setText(str(self.root / "Right"))
        right.excluded.add(self.root / "Right/Skip")
        nested = self.root / "Left/Docs/nested"
        left.manual.add(nested)
        left.excluded.add(nested)
        self.scan()
        self.assertEqual(len(w.result.groups), 2)

        left.scope.click()
        self._wait_for_items(left, "Docs")
        self._wait_for_items(left, ".local")
        self.assertTrue(left.deselect_all.isVisible())
        with patch.object(w, "_display_result", wraps=w._display_result) as display:
            QTest.mouseClick(left.deselect_all, Qt.MouseButton.LeftButton)
            display.assert_called_once()
            self.assertEqual(left.active_exclusions(), (self.root / "Left/Docs", nested))
            self.assertEqual(len(w.result.groups), 1)
            self.assertFalse(left.deselect_all.isEnabled())
            display.reset_mock()
            QTest.mouseClick(left.select_all, Qt.MouseButton.LeftButton)
            display.assert_called_once()
        self.assertFalse(left.active_exclusions())
        self.assertEqual(right.active_exclusions(), (self.root / "Right/Skip",))
        self.assertEqual(len(w.result.groups), 2)
        self.assertIn("Click Rescan", w.statusBar().currentMessage())
        hidden, = self._wait_for_items(left, ".local")
        self.assertEqual(hidden.checkState(), Qt.CheckState.Unchecked)
        self.assertFalse(hidden.flags() & Qt.ItemFlag.ItemIsEnabled)
        restored, = self._wait_for_items(left, "Docs/nested")
        self.assertEqual(restored.checkState(), Qt.CheckState.Checked)
        left.dialog.accept()

    def test_manual_exclusion_after_scan_replaces_excluded_folder_counterparts(self):
        for directory in ("A", "B", "C"):
            self.make_file(f"{directory}/nested/file", b"same")
        self.scan()
        w = self.window
        with patch("destroy_duplicate_files.folder_picker.QFileDialog.getExistingDirectory",
                   return_value=str(self.root / "A/nested")):
            w.left_input._choose_exclusion()
        self.assertEqual(w.folder_pairs, [(self.root / "B", self.root / "C"),
                                          (self.root / "B/nested", self.root / "C/nested")])
        self.assertEqual(w.result.filters.excluded_directories, (self.root / "A/nested",))
        self.assertEqual(w.result.groups[0].independent_copies, 2)

    def test_manual_nested_exclusion_appears_in_the_popup_checklist(self):
        self.make_file("Work/browser/profile", b"browser cache")
        self.make_file("Archive/profile", b"browser cache")
        picker = self.window.left_input
        picker.scope.click()
        with patch("destroy_duplicate_files.folder_picker.QFileDialog.getExistingDirectory",
                   return_value=str(self.root / "Work/browser")):
            picker._choose_exclusion()
        item, = picker.folders.findItems(str(Path("Work/browser")), Qt.MatchFlag.MatchExactly)
        self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)
        picker.dialog.accept()
        self.scan()
        self.assertFalse(self.window.result.groups)
