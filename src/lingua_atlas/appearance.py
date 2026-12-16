"""Desktop appearance shared by widgets, plots and offline rich text."""

import re

from PySide6.QtGui import QColor, QPalette

LIGHT = {
    "canvas": "#f5f5f5", "surface": "#ffffff", "alternate": "#f0f0f0", "border": "#cccccc",
    "text": "#1d1d1d", "muted": "#545454", "quiet": "#696969", "hover": "#e8e8e8",
    "nav": "#222222", "nav_text": "#fafafa", "nav_hover": "#373737", "nav_active": "#484848",
    "button": "#262626", "button_text": "#ffffff", "selection": "#dddddd",
    "focus": "#606060", "nav_focus": "#dddddd",
}
DARK = {
    "canvas": "#222222", "surface": "#2b2b2b", "alternate": "#323232", "border": "#5a5a5a",
    "text": "#f1f1f1", "muted": "#cccccc", "quiet": "#b9b9b9", "hover": "#3c3c3c",
    "nav": "#171717", "nav_text": "#f1f1f1", "nav_hover": "#303030", "nav_active": "#494949",
    "button": "#e5e5e5", "button_text": "#1c1c1c", "selection": "#505050",
    "focus": "#cccccc", "nav_focus": "#dddddd",
}
THEMES = {"light": LIGHT, "dark": DARK}

_TEMPLATE = """
QWidget { background: @canvas; color: @text; font-size: 14px; }
QFrame#topbar { background: @surface; border-bottom: 1px solid @border; }
QFrame#sidebar, QFrame#sidebar QWidget { background: @nav; color: @nav_text; }
QFrame#sidebar QPushButton { padding: 6px 11px; text-align: left; border: 1px solid transparent; }
QFrame#sidebar QPushButton:hover { background: @nav_hover; }
QFrame#sidebar QPushButton:checked { background: @nav_active; font-weight: 700; }
QFrame#sidebar QPushButton:focus { border: 1px solid @nav_focus; }
QFrame#inspector { background: @surface; border-left: 1px solid @border; }
QFrame#paper, QWidget#paper, QFrame#targetCard { background: @surface; border: 1px solid @border; border-radius: 3px; }
QFrame#hero, QFrame#sourceBox { background: @alternate; border: 1px solid @border; border-radius: 3px; }
QLabel { background: transparent; }
QLabel#brand { font-size: 21px; font-weight: 700; }
QLabel#pageTitle { font-size: 24px; font-weight: 700; }
QLabel#feature { font-size: 27px; font-weight: 700; }
QLabel#section, QLabel#sectionHeader { font-size: 17px; font-weight: 700; }
QLabel#caption { font-size: 13px; color: @muted; }
QLabel#subtle { color: @muted; }
QLabel#bigNumber { font-size: 25px; font-weight: 700; }
QLineEdit, QComboBox, QPlainTextEdit, QSpinBox, QToolButton {
    border: 1px solid @border; border-radius: 3px; padding: 6px 8px; background: @surface;
}
QLineEdit#globalSearch { padding: 7px 10px; }
QPushButton { padding: 6px 9px; border: 1px solid @border; border-radius: 3px; background: @surface; }
QPushButton:hover, QToolButton:hover, QComboBox:hover { background: @hover; }
QPushButton:pressed { background: @selection; }
QPushButton:disabled, QToolButton:disabled { color: @quiet; background: @alternate; }
QPushButton#primary { background: @button; color: @button_text; border-color: @button; font-weight: 700; }
QPushButton#primary:hover { border-color: @focus; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QPushButton:focus,
QCheckBox:focus, QToolButton:focus, QSpinBox:focus, QAbstractItemView:focus { border: 1px solid @focus; }
QTableWidget, QListWidget, QTreeWidget, QTextBrowser {
    background: @surface; alternate-background-color: @alternate; border: 1px solid @border;
    selection-background-color: @selection; selection-color: @text;
}
QTableWidget::item, QListWidget::item, QTreeWidget::item { padding: 4px 6px; }
QHeaderView::section { background: @alternate; color: @text; font-weight: 700; border: 0; padding: 6px; }
QTabWidget::pane { border: 1px solid @border; }
QTabBar::tab { background: @alternate; border: 1px solid @border; padding: 5px 9px; }
QTabBar::tab:selected { background: @surface; font-weight: 700; }
QTabBar::tab:focus { border-color: @focus; }
QScrollArea { border: none; }
QSplitter::handle { background: @border; }
"""


def sheet(theme):
    colors = THEMES[theme]
    return re.sub(r"@([a-z_]+)", lambda match: colors[match[1]], _TEMPLATE)


def apply_theme(app, theme):
    colors = THEMES[theme]
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, "canvas"), (QPalette.ColorRole.WindowText, "text"),
        (QPalette.ColorRole.Base, "surface"), (QPalette.ColorRole.AlternateBase, "alternate"),
        (QPalette.ColorRole.Text, "text"), (QPalette.ColorRole.Button, "surface"),
        (QPalette.ColorRole.ButtonText, "text"), (QPalette.ColorRole.Highlight, "selection"),
        (QPalette.ColorRole.HighlightedText, "text"), (QPalette.ColorRole.Link, "text"),
        (QPalette.ColorRole.ToolTipBase, "surface"), (QPalette.ColorRole.ToolTipText, "text"),
        (QPalette.ColorRole.PlaceholderText, "muted"),
    ):
        palette.setColor(role, QColor(colors[color]))
    app.setPalette(palette)
    app.setStyleSheet(sheet(theme))
