"""Desktop color palettes and the saved appearance preference."""

from PySide6.QtCore import QObject, QSettings, Qt
from PySide6.QtGui import QActionGroup, QColor, QPalette
from PySide6.QtWidgets import QMenu


class Appearance(QObject):
    def __init__(self, app, settings: QSettings | None = None):
        super().__init__(app)
        self.app = app
        self.settings = settings if settings is not None else QSettings("GogoFC", "Destroy Duplicate Files")
        value = self.settings.value("appearance/theme", "system")
        self.mode = value if value in ("system", "light", "dark") else "system"
        self._native_dark = app.palette().window().color().lightness() < 128
        self.app.setStyle("Fusion")
        hints = self.app.styleHints()
        hints.colorSchemeChanged.connect(self._apply)
        self._apply(hints.colorScheme())

    def add_menu(self, menu_bar) -> QMenu:
        menu = QMenu("&Appearance", menu_bar)
        menu_bar.addMenu(menu)
        group = QActionGroup(menu)
        group.setExclusive(True)
        for label, mode in (("System", "system"), ("Light", "light"), ("Dark", "dark")):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setData(mode)
            action.setChecked(mode == self.mode)
            group.addAction(action)
        group.triggered.connect(self._select)
        return menu

    def _select(self, action) -> None:
        self.mode = action.data()
        self.settings.setValue("appearance/theme", self.mode)
        self._apply(self.app.styleHints().colorScheme())

    def _apply(self, system_scheme: Qt.ColorScheme) -> None:
        dark = self.mode == "dark"
        if self.mode == "system":
            dark = system_scheme == Qt.ColorScheme.Dark or (
                system_scheme == Qt.ColorScheme.Unknown and self._native_dark
            )
        colors = _DARK if dark else _LIGHT
        palette = self.app.style().standardPalette()
        for role, color in colors.items():
            palette.setColor(role, QColor(color))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText,
                     QPalette.ColorRole.PlaceholderText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#9a9996" if dark else "#6e7781"))
        self.app.setPalette(palette)
        # Qt caches palettes on widgets governed by an application stylesheet.
        self.app.setStyleSheet(_ACTION_STYLES + (_DARK_STYLES if dark else ""))


_ROLE = QPalette.ColorRole
# GitHub Primer Primitives 7.10.0 Light.
_LIGHT = {
    _ROLE.Window: "#f6f8fa",
    _ROLE.Base: "#ffffff",
    _ROLE.AlternateBase: "#f6f8fa",
    _ROLE.Button: "#f6f8fa",
    _ROLE.WindowText: "#24292f",
    _ROLE.Text: "#24292f",
    _ROLE.ButtonText: "#24292f",
    _ROLE.PlaceholderText: "#57606a",
    _ROLE.ToolTipBase: "#ddf4ff",
    _ROLE.ToolTipText: "#24292f",
    _ROLE.Highlight: "#0969da",
    _ROLE.HighlightedText: "#ffffff",
    _ROLE.Accent: "#0969da",
    _ROLE.Link: "#0969da",
    _ROLE.LinkVisited: "#6639ba",
    _ROLE.Light: "#ffffff",
    _ROLE.Midlight: "#eaeef2",
    _ROLE.Mid: "#d0d7de",
    _ROLE.Dark: "#8c959f",
    _ROLE.Shadow: "#57606a",
}
# GNOME Libadwaita dark surfaces and Adwaita accent colors.
_DARK = {
    _ROLE.Window: "#2e2e32",
    _ROLE.Base: "#222226",
    _ROLE.AlternateBase: "#28282c",
    _ROLE.Button: "#36363a",
    _ROLE.WindowText: "#ffffff",
    _ROLE.Text: "#ffffff",
    _ROLE.ButtonText: "#ffffff",
    _ROLE.PlaceholderText: "#c0bfbc",
    _ROLE.ToolTipBase: "#36363a",
    _ROLE.ToolTipText: "#ffffff",
    _ROLE.Highlight: "#1c71d8",
    _ROLE.HighlightedText: "#ffffff",
    _ROLE.Accent: "#3584e4",
    _ROLE.Link: "#81d0ff",
    _ROLE.LinkVisited: "#dc8add",
    _ROLE.Light: "#5e5c64",
    _ROLE.Midlight: "#39393d",
    _ROLE.Mid: "#36363a",
    _ROLE.Dark: "#1d1d20",
    _ROLE.Shadow: "#1d1d20",
}

_ACTION_STYLES = """
QPushButton[actionTone="primary"]:enabled {
    color: #ffffff;
    background-color: #0969da;
    border: 1px solid #0969da;
    border-radius: 4px;
    padding: 3px 9px;
}
QPushButton[actionTone="primary"]:hover:enabled { background-color: #0550ae; }
QPushButton[actionTone="primary"]:pressed:enabled { background-color: #033d8b; }
QPushButton[actionTone="primary"]:focus:enabled { border: 1px solid #80ccff; }
QPushButton[actionTone="delete"]:enabled {
    color: #ffffff;
    background-color: #cf222e;
    border: 1px solid #cf222e;
    border-radius: 4px;
    padding: 3px 9px;
}
QPushButton[actionTone="delete"]:hover:enabled { background-color: #a40e26; }
QPushButton[actionTone="delete"]:pressed:enabled { background-color: #82071e; }
QPushButton[actionTone="delete"]:focus:enabled { border: 1px solid #ffaba8; }
"""

_DARK_STYLES = """
QPushButton[actionTone="primary"]:enabled { background-color: #1c71d8; border-color: #1c71d8; }
QPushButton[actionTone="primary"]:hover:enabled { background-color: #0461be; }
QPushButton[actionTone="primary"]:pressed:enabled { background-color: #1a5fb4; }
QPushButton[actionTone="primary"]:focus:enabled { border-color: #99c1f1; }
QPushButton[actionTone="delete"]:enabled { background-color: #c01c28; border-color: #c01c28; }
QPushButton[actionTone="delete"]:hover:enabled { background-color: #e01b24; }
QPushButton[actionTone="delete"]:pressed:enabled { background-color: #a51d2d; }
QPushButton[actionTone="delete"]:focus:enabled { border-color: #ff888c; }
QCheckBox::indicator:unchecked, QAbstractItemView::indicator:unchecked {
    background-color: #222226;
    border: 1px solid #9a9996;
    border-radius: 2px;
}
QCheckBox::indicator:unchecked:disabled, QAbstractItemView::indicator:unchecked:disabled {
    border-color: #77767b;
}
"""
