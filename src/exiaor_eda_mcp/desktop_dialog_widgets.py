"""Shared, scrollable surfaces for desktop settings dialogs."""
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from .desktop_theme import WORKBENCH_STYLES, glyph, is_dark, local_style


_DIALOG_STYLE = """
QDialog, QWidget#dialogPage, QScrollArea#dialogScroll { background: $canvas; border: none; }
QFrame#dialogPanel { background: $panel; border: 1px solid $line; border-radius: 12px; }
QFrame#dialogLine { background: $line; border: none; }
QLabel#dialogName, QLabel#dialogTitle, QLabel#dialogHeading, QLabel#dialogCode { color: $heading; }
QLabel#dialogTitle { font-size: 21px; font-weight: 600; }
QLabel#dialogHeading { font-size: 16px; font-weight: 600; }
QLabel#dialogName { font-weight: 600; }
QLabel#dialogNote { color: $muted; }
QLabel#dialogTip { color: $muted; font-size: 12px; }
QLabel#dialogActive { color: $accent; font-weight: 600; }
QLabel#dialogError { color: $error; }
QLabel#statusTagOk, QLabel#statusTagWarn, QLabel#statusTagError, QLabel#statusTagMuted {
    font-size: 12px; padding: 3px 8px; border-radius: 6px;
}
QLabel#dialogCode { font-family: 'Consolas', monospace; font-size: 15px; font-weight: 600; }
QCheckBox { color: $heading; spacing: 8px; }
QPushButton#dialogCopy { padding: 4px 10px; font-size: 12px; color: $accent; }
QPushButton#dialogCopy:disabled { color: $quiet; }
"""


def page(dialog, width, height):
    """Keep long notices and runtime messages reachable on small displays."""
    # First-run consent appears before the main window installs the desktop theme.
    local_style(dialog, ('' if dialog.parentWidget() else WORKBENCH_STYLES[is_dark()]) + _DIALOG_STYLE)
    available = dialog.screen().availableGeometry()
    dialog.resize(min(width, available.width() - 32), min(height, available.height() - 64))
    dialog.setMinimumSize(360, 230)

    root = QVBoxLayout(dialog)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    scroll = QScrollArea()
    scroll.setObjectName('dialogScroll')
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content = QWidget()
    content.setObjectName('dialogPage')
    body = QVBoxLayout(content)
    body.setContentsMargins(22, 18, 22, 18)
    body.setSpacing(14)
    scroll.setWidget(content)
    root.addWidget(scroll)
    return body


def label(text='', role='dialogNote', *, wrap=True):
    value = QLabel()
    value.setObjectName(role)
    value.setTextFormat(Qt.TextFormat.PlainText)
    value.setWordWrap(wrap)
    value.setText(text)
    return value


def panel(body):
    card = QFrame()
    card.setObjectName('dialogPanel')
    layout = QVBoxLayout(card)
    layout.setContentsMargins(18, 15, 18, 15)
    layout.setSpacing(10)
    body.addWidget(card)
    return layout


def divider():
    line = QFrame()
    line.setObjectName('dialogLine')
    line.setFixedHeight(1)
    return line


def role(widget, name):
    if widget.objectName() != name:
        widget.setObjectName(name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def icon(kind):
    mark = QLabel()
    glyph(mark, kind, 'icon')
    mark.setFixedSize(18, 18)
    return mark


def message_text(text):
    """Allow long file names, URLs and error codes to wrap in narrow dialogs."""
    return re.sub(r'([!-~]{10})(?=[!-~])', r'\1' + '\u200b', text)
