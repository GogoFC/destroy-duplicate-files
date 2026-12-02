import os
import tempfile
import unittest
from pathlib import Path

try:
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError:
    QApplication = None
else:
    from destroy_duplicate_files.appearance import Appearance
    from destroy_duplicate_files.desktop import DuplicateWindow


@unittest.skipIf(QApplication is None, "Install the desktop extra to test appearance")
class AppearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        cls.app = QApplication.instance() or QApplication([])

    def test_theme_menu_applies_and_remembers_the_selected_mode(self):
        palette = self.app.palette()
        stylesheet = self.app.styleSheet()
        style = self.app.style().objectName()
        self.addCleanup(self.app.setPalette, palette)
        self.addCleanup(self.app.setStyleSheet, stylesheet)
        self.addCleanup(self.app.setStyle, style)

        with tempfile.TemporaryDirectory() as temporary:
            filename = str(Path(temporary) / "settings.ini")
            settings = QSettings(filename, QSettings.Format.IniFormat)
            theme = Appearance(self.app, settings)
            self.addCleanup(self.app.styleHints().colorSchemeChanged.disconnect, theme._apply)
            window = DuplicateWindow(appearance=theme)
            self.addCleanup(window.close)
            window.show()
            menu = window.appearance_menu
            actions = {action.text(): action for action in menu.actions()}

            self.assertTrue(actions["System"].isChecked())
            scheme_changed = self.app.styleHints().colorSchemeChanged
            scheme_changed.emit(Qt.ColorScheme.Dark)
            self.assertEqual(self.app.palette().color(QPalette.ColorRole.Window).name(), "#2d333b")
            actions["Light"].trigger()
            self.assertTrue(actions["Light"].isChecked())
            scheme_changed.emit(Qt.ColorScheme.Dark)
            self.assertEqual(self.app.palette().color(QPalette.ColorRole.Window).name(), "#f6f8fa")
            self.assertEqual(window.files.palette().color(QPalette.ColorRole.Highlight).name(), "#0969da")
            actions["Dark"].trigger()
            self.assertTrue(actions["Dark"].isChecked())
            self.assertEqual(window.files.palette().color(QPalette.ColorRole.Base).name(), "#22272e")
            self.assertEqual(window.files.palette().color(QPalette.ColorRole.Highlight).name(), "#316dca")
            self.assertEqual(window.start.property("actionTone"), "primary")
            self.assertEqual(window.delete_selected.property("actionTone"), "delete")
            settings.sync()
            saved = QSettings(filename, QSettings.Format.IniFormat)
            self.assertEqual(saved.value("appearance/theme"), "dark")
