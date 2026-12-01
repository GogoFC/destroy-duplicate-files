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
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#8997a5" if dark else "#596c71"))
        self.app.setPalette(palette)
        # Qt caches palettes on widgets governed by an application stylesheet.
        self.app.setStyleSheet(_ACTION_STYLES + (_DARK_CONTROLS if dark else ""))


_ROLE = QPalette.ColorRole
_LIGHT = {
    _ROLE.Window: "#eaf5f3",
    _ROLE.Base: "#fbfefd",
    _ROLE.AlternateBase: "#e5f3ef",
    _ROLE.Button: "#f6fbfa",
    _ROLE.WindowText: "#173039",
    _ROLE.Text: "#173039",
    _ROLE.ButtonText: "#173039",
    _ROLE.PlaceholderText: "#50676d",
    _ROLE.ToolTipBase: "#e4f4ef",
    _ROLE.ToolTipText: "#173039",
    _ROLE.Highlight: "#0f6b67",
    _ROLE.HighlightedText: "#ffffff",
    _ROLE.Accent: "#0f6b67",
    _ROLE.Link: "#0f6b67",
    _ROLE.LinkVisited: "#514681",
    _ROLE.Light: "#ffffff",
    _ROLE.Midlight: "#d9ebe7",
    _ROLE.Mid: "#9dbab4",
    _ROLE.Dark: "#6b8c85",
    _ROLE.Shadow: "#41645f",
}
_DARK = {
    _ROLE.Window: "#101a27",
    _ROLE.Base: "#162333",
    _ROLE.AlternateBase: "#1d3140",
    _ROLE.Button: "#25394a",
    _ROLE.WindowText: "#edf5fa",
    _ROLE.Text: "#edf5fa",
    _ROLE.ButtonText: "#edf5fa",
    _ROLE.PlaceholderText: "#a7bdc8",
    _ROLE.ToolTipBase: "#233b49",
    _ROLE.ToolTipText: "#edf5fa",
    _ROLE.Highlight: "#126e69",
    _ROLE.HighlightedText: "#ffffff",
    _ROLE.Accent: "#61dacf",
    _ROLE.Link: "#8ae4d7",
    _ROLE.LinkVisited: "#c5b9ef",
    _ROLE.Light: "#3d586b",
    _ROLE.Midlight: "#314a5b",
    _ROLE.Mid: "#456272",
    _ROLE.Dark: "#172635",
    _ROLE.Shadow: "#080f19",
}

_ACTION_STYLES = """
QPushButton[actionTone="primary"]:enabled {
    color: #ffffff;
    background-color: #0f6b67;
    border: 1px solid #0f6b67;
    border-radius: 4px;
    padding: 3px 9px;
}
QPushButton[actionTone="primary"]:hover:enabled { background-color: #0c5b58; }
QPushButton[actionTone="primary"]:pressed:enabled { background-color: #094b48; }
QPushButton[actionTone="primary"]:focus:enabled { border: 1px solid #8ae4d7; }
QPushButton[actionTone="delete"]:enabled {
    color: #ffffff;
    background-color: #a12e43;
    border: 1px solid #a12e43;
    border-radius: 4px;
    padding: 3px 9px;
}
QPushButton[actionTone="delete"]:hover:enabled { background-color: #892437; }
QPushButton[actionTone="delete"]:pressed:enabled { background-color: #721a2c; }
QPushButton[actionTone="delete"]:focus:enabled { border: 1px solid #ffc2ce; }
"""

_DARK_CONTROLS = """
QCheckBox::indicator:unchecked, QAbstractItemView::indicator:unchecked {
    background-color: #162333;
    border: 1px solid #7693a2;
    border-radius: 2px;
}
QCheckBox::indicator:unchecked:disabled, QAbstractItemView::indicator:unchecked:disabled {
    border-color: #456272;
}
"""
