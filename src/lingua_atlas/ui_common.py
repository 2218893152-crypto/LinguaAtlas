"""Shared widgets and background result delivery for the native workbench."""

import logging
import unicodedata

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHeaderView, QLabel, QPushButton, QScrollArea,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from lingua_atlas.appearance import sheet

STYLE = sheet("light")


def rtl(text):
    return next((value for value in map(unicodedata.bidirectional, text) if value in {"L", "R", "AL"}), "L") != "L"


def label(text="", style="", *, wrap=False, direction_text=None):
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    widget.setText(text)
    widget.setWordWrap(wrap)
    widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    widget.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl(direction_text or text) else Qt.LayoutDirection.LeftToRight)
    widget.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return widget


def button(text, action, *, primary=False):
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("primary")
    widget.clicked.connect(lambda _checked=False: action())
    return widget


def panel(widget, margin=(22, 16, 22, 16), spacing=12):
    box = QVBoxLayout(widget)
    box.setContentsMargins(*margin)
    box.setSpacing(spacing)
    return box


def scroll(widget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(widget)
    return area


def clear(layout):
    while layout.count():
        child = layout.takeAt(0)
        if child.widget():
            widget = child.widget()
            widget.hide()
            widget.deleteLater()
        if child.layout():
            clear(child.layout())


def combo(values, name):
    widget = QComboBox()
    widget.setAccessibleName(name)
    for key, text in values:
        widget.addItem(text, key)
    return widget


def choose(widget, data):
    index = widget.findData(data)
    if index >= 0:
        widget.setCurrentIndex(index)


def table(headers, *, stretch=True):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().hide()
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.setWordWrap(True)
    if stretch:
        widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return widget


def cell(text, data=None, *, direction_text=None):
    item = QTableWidgetItem(text or "")
    item.setData(Qt.ItemDataRole.UserRole, data)
    item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter |
                          (Qt.AlignmentFlag.AlignRight if rtl(direction_text or text or "") else Qt.AlignmentFlag.AlignLeft))
    return item


def shortcut(parent, key, callback):
    action = QShortcut(QKeySequence(key), parent)
    action.activated.connect(callback)
    return action


class _TaskSignals(QObject):
    completed = Signal(str, int, object, str)


class _Task(QRunnable):
    def __init__(self, channel, serial, operation):
        super().__init__()
        self.channel, self.serial, self.operation = channel, serial, operation
        self.signals = _TaskSignals()

    @Slot()
    def run(self):
        try:
            result = self.operation()
        except Exception as error:
            logging.getLogger(__name__).exception("%s query failed", self.channel)
            self.signals.completed.emit(self.channel, self.serial, None, str(error))
        else:
            self.signals.completed.emit(self.channel, self.serial, result, "")


class Queries(QObject):
    """Keep one running and one latest pending job per request channel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.closed = False
        self.active = {}
        self.pending = {}
        self.callbacks = {}
        self.serial = 0

    def request(self, channel, operation, callback):
        if self.closed:
            return
        self.serial += 1
        task = _Task(channel, self.serial, operation)
        self.callbacks[channel] = (self.serial, callback)
        if channel in self.active:
            self.pending[channel] = task
        else:
            self._start(task)

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.callbacks.clear()
        self.pending.clear()
        self.pool.clear()
        self.pool.waitForDone()
        self.active.clear()

    def invalidate(self, channel):
        self.pending.pop(channel, None)
        self.callbacks.pop(channel, None)

    def _start(self, task):
        self.active[task.channel] = task
        task.signals.completed.connect(self._complete, Qt.ConnectionType.QueuedConnection)
        self.pool.start(task)

    @Slot(str, int, object, str)
    def _complete(self, channel, serial, result, error):
        self.active.pop(channel, None)
        pending = self.pending.pop(channel, None)
        if pending:
            self._start(pending)
        current = self.callbacks.get(channel)
        if current and current[0] == serial:
            self.callbacks.pop(channel, None)
            current[1](result, error)
