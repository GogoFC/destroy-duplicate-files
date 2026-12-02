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
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#768390" if dark else "#6e7781"))
        self.app.setPalette(palette)
        # Qt caches palettes on widgets governed by an application stylesheet.
        self.app.setStyleSheet(_ACTION_STYLES + (_DARK_STYLES if dark else ""))


_ROLE = QPalette.ColorRole
# Colors from GitHub Primer Primitives 7.10.0, Light and Dark Dimmed.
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
_DARK = {
    _ROLE.Window: "#2d333b",
    _ROLE.Base: "#22272e",
    _ROLE.AlternateBase: "#2d333b",
    _ROLE.Button: "#373e47",
    _ROLE.WindowText: "#adbac7",
    _ROLE.Text: "#adbac7",
    _ROLE.ButtonText: "#adbac7",
    _ROLE.PlaceholderText: "#909dab",
    _ROLE.ToolTipBase: "#373e47",
    _ROLE.ToolTipText: "#cdd9e5",
    _ROLE.Highlight: "#316dca",
    _ROLE.HighlightedText: "#ffffff",
    _ROLE.Accent: "#539bf5",
    _ROLE.Link: "#539bf5",
    _ROLE.LinkVisited: "#dcbdfb",
    _ROLE.Light: "#545d68",
    _ROLE.Midlight: "#444c56",
    _ROLE.Mid: "#444c56",
    _ROLE.Dark: "#1c2128",
    _ROLE.Shadow: "#1c2128",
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
QPushButton[actionTone="primary"]:enabled { background-color: #316dca; border-color: #316dca; }
QPushButton[actionTone="primary"]:hover:enabled { background-color: #255ab2; }
QPushButton[actionTone="primary"]:pressed:enabled { background-color: #1b4b91; }
QPushButton[actionTone="primary"]:focus:enabled { border-color: #96d0ff; }
QPushButton[actionTone="delete"]:enabled { background-color: #ad2e2c; border-color: #ad2e2c; }
QPushButton[actionTone="delete"]:hover:enabled { background-color: #c93c37; }
QPushButton[actionTone="delete"]:pressed:enabled { background-color: #922323; }
QPushButton[actionTone="delete"]:focus:enabled { border-color: #ffb8b0; }
QCheckBox::indicator:unchecked, QAbstractItemView::indicator:unchecked {
    background-color: #22272e;
    border: 1px solid #768390;
    border-radius: 2px;
}
QCheckBox::indicator:unchecked:disabled, QAbstractItemView::indicator:unchecked:disabled {
    border-color: #545d68;
}
"""
