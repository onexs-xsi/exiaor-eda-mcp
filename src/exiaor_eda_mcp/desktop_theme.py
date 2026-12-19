"""Shared colors, native control palette and user preference for the workbench."""
from pathlib import Path
from string import Template

from PySide6.QtCore import QIODevice, QSaveFile, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QPalette, QSyntaxHighlighter
from PySide6.QtWidgets import QApplication, QLabel, QTableWidget, QTreeWidget, QTreeWidgetItemIterator, QWidget


# Each role has a regular and a night variant. Keep schematic, PCB and screenshot
# colors independent: only workbench chrome and status indicators change.
_COLORS = {
    'canvas': ('#f4f7fa', '#0b1621'),
    'rail': ('#112438', '#0e2030'),
    'panel': ('#ffffff', '#132332'),
    'raised': ('#ffffff', '#1b3042'),
    'entry': ('#ffffff', '#0e1c29'),
    'inset': ('#f6f9fc', '#10202e'),
    'alternate': ('#fafcfe', '#162939'),
    'header': ('#f2f6fa', '#1b3041'),
    'hover': ('#eff7fb', '#203b50'),
    'line': ('#dce5ed', '#2a4153'),
    'row': ('#ecf1f6', '#203648'),
    'border': ('#cedbe6', '#3d566b'),
    'edge': ('#8cb6bd', '#548b9d'),
    'heading': ('#17283e', '#f0f6fc'),
    'body': ('#25384f', '#d4e3ee'),
    'value': ('#324c64', '#c1d7e7'),
    'muted': ('#566b80', '#a3b9cc'),
    'quiet': ('#697e93', '#91a9bf'),
    'disabled': ('#8391a0', '#778fa4'),
    'inactive': ('#edf1f5', '#1b2c3b'),
    'scroll': ('#b3c3d3', '#38536b'),
    'scrollHover': ('#899fb4', '#53738b'),
    'scrollPressed': ('#627f97', '#7794a9'),
    'accent': ('#096b5f', '#63e1cb'),
    'accentHover': ('#1f4f3f', '#8deddb'),
    'accentSoft': ('#e2f7ef', '#123c39'),
    'accentTile': ('#f3faf6', '#112f30'),
    'accentText': ('#214942', '#b8e5d9'),
    'accentLine': ('#c7e2cf', '#26524f'),
    'focus': ('#0b9386', '#49cbb4'),
    'action': ('#087f72', '#51dbc1'),
    'actionHover': ('#066b60', '#73e9d1'),
    'actionDown': ('#07564f', '#3dc3ac'),
    'onAction': ('#ffffff', '#092622'),
    'actionMuted': ('#8eaaa9', '#263f4a'),
    'onMuted': ('#f5fbfa', '#89a9b2'),
    'selection': ('#ddf3f1', '#1b4b52'),
    'onSelection': ('#0a574f', '#d4fff6'),
    'softButton': ('#f3f8fa', '#1c3444'),
    'softLine': ('#d7e4ee', '#315262'),
    'info': ('#36597c', '#98ceff'),
    'infoSoft': ('#eef5fb', '#152f47'),
    'infoLine': ('#d5e5f3', '#294963'),
    'warning': ('#895311', '#ffd18c'),
    'warnSoft': ('#fff6e6', '#382e20'),
    'warnLine': ('#eedbb8', '#68522c'),
    'error': ('#923f37', '#ffa69c'),
    'errorSoft': ('#fbeae6', '#3f282d'),
    'errorLine': ('#eccbc4', '#6a4245'),
    'errorMuted': ('#845a54', '#d69891'),
    'icon': ('#466782', '#95bbd9'),
    'iconBlue': ('#466fa1', '#84bdf6'),
    'iconGreen': ('#078474', '#59dec1'),
    'iconPurple': ('#7555b6', '#c5aeff'),
    'iconOrange': ('#b16a18', '#f7be6e'),
    'metricGreen': ('#e2f7f1', '#153d39'),
    'metricBlue': ('#e8f0fe', '#193856'),
    'metricPurple': ('#f1edfc', '#332c50'),
    'metricOrange': ('#fff2df', '#413120'),
    'metricMuted': ('#eff5fa', '#223749'),
}
_THEMES = [{key: pair[i] for key, pair in _COLORS.items()} for i in (0, 1)]


def saved_dark(directory: Path) -> bool:
    try:
        with (directory / 'workbench-theme').open('rb') as file:
            return file.read(16).strip() == b'dark'
    except OSError:
        return False


def save_dark(directory: Path, dark: bool):
    directory.mkdir(exist_ok=True, parents=True)
    file = QSaveFile(str(directory / 'workbench-theme'))
    data = b'dark' if dark else b'light'
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
        raise OSError(file.errorString())


def is_dark():
    return bool(QApplication.instance().property('exiaorDark'))


def color(role):
    return _THEMES[is_dark()][role]


def initialize_theme(directory, window=None):
    dark = saved_dark(directory)
    if QApplication.instance().property('exiaorDark') != dark:
        apply_palette(dark)
    if window is not None:
        window.dark_mode = dark
        window.setStyleSheet(WORKBENCH_STYLES[dark])


def apply_palette(dark):
    app = QApplication.instance()
    app.setProperty('exiaorDark', dark)
    hints = app.styleHints()
    if hasattr(hints, 'setColorScheme'):
        hints.setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    palette = app.style().standardPalette()
    roles = dict(Window='canvas', WindowText='body', Base='entry', AlternateBase='alternate',
                 Text='body', Button='raised', ButtonText='value', PlaceholderText='quiet',
                 ToolTipBase='panel', ToolTipText='body', Link='accent', LinkVisited='iconPurple',
                 Highlight='selection', HighlightedText='onSelection', Accent='focus',
                 Light='border', Midlight='line', Mid='edge', Dark='scroll', Shadow='canvas')
    for key, name in roles.items():
        palette.setColor(QPalette.ColorRole[key], QColor(color(name)))
    for key in ('WindowText', 'ButtonText', 'Text'):
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole[key], QColor(color('disabled')))
    app.setPalette(palette)


def local_style(widget, source):
    widget.setProperty('themeStyle', source)
    widget.setStyleSheet(Template(source).substitute(_THEMES[is_dark()]))


def rich_label(widget, source):
    # Only for application-authored markup, never for user text or feedback.
    widget.setProperty('themeMarkup', source)
    widget.setText(Template(source).substitute(_THEMES[is_dark()]))


def glyph(widget, kind, role, size=18):
    from .desktop_widgets import native_icon
    widget.setProperty('themeGlyph', (kind, role, size))
    icon = native_icon(kind, color(role))
    if isinstance(widget, QLabel):
        widget.setPixmap(icon.pixmap(QSize(size, size), widget.devicePixelRatioF()))
    else:
        widget.setIcon(icon)


_INK = Qt.ItemDataRole.UserRole + 90


def ink(item, role, column=None):
    args = () if column is None else (column,)
    item.setData(*args, _INK, role)
    item.setForeground(*args, QColor(color(role)))


def refresh_theme(window):
    # Repaint already open dialogs and cached models in place. Never refresh
    # the underlying project, restart an operation or replace editor contents.
    window.setStyleSheet(WORKBENCH_STYLES[is_dark()])
    for widget in window.findChildren(QWidget):
        if source := widget.property('themeStyle'):
            local_style(widget, source)
        if source := widget.property('themeMarkup'):
            rich_label(widget, source)
        if spec := widget.property('themeGlyph'):
            glyph(widget, *spec)
    for view in window.findChildren(QTableWidget):
        with QSignalBlocker(view):
            for row in range(view.rowCount()):
                for col in range(view.columnCount()):
                    item = view.item(row, col)
                    if item and (role := item.data(_INK)):
                        item.setForeground(QColor(color(role)))
    for view in window.findChildren(QTreeWidget):
        with QSignalBlocker(view):
            it = QTreeWidgetItemIterator(view)
            while item := it.value():
                for col in range(item.columnCount()):
                    if role := item.data(col, _INK):
                        item.setForeground(col, QColor(color(role)))
                it += 1
    for highlighter in window.findChildren(QSyntaxHighlighter):
        highlighter.rehighlight()


_WORKBENCH = Template("""
QWidget { font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 13px; color: $body; }
QMainWindow, QWidget#canvas, QDialog, QWidget#pageSurface, QScrollArea > QWidget > QWidget#pageSurface { background: $canvas; }
QFrame#sidebar { background: $rail; border: none; }
QLabel#brandPrefix { color: #81b6e3; }
QLabel#brandSuffix { color: #e19984; }
QWidget#fullBrand QLabel { font-family: 'Segoe UI', 'Arial'; font-size: 33px; font-weight: 700; letter-spacing: -1px; }
QWidget#compactBrand QLabel { font-family: 'Segoe UI', 'Arial'; font-size: 12px; font-weight: 700; }
QLabel#productName { color: #d4e3f2; font-size: 13px; font-weight: 600; letter-spacing: 1px; padding-left: 2px; }
QLabel#sidebarLabel { color: #859db6; font-size: 11px; font-weight: 600; }
QLabel#sidebarNote { color: #a4b9ce; font-size: 12px; }
QPushButton#nav { background: transparent; color: #b6c9dc; border: none; border-left: 3px solid transparent; border-radius: 8px; text-align: left; padding: 11px 8px 11px 13px; font-size: 14px; outline: none; }
QPushButton#nav[collapsed="true"] { text-align: center; padding: 11px 0px; }
QPushButton#nav:hover { background: #1d364d; color: #ffffff; }
QPushButton#nav:checked { background: #184749; border-left: 3px solid #58e3bd; border-top-left-radius: 3px; border-bottom-left-radius: 3px; border-top-right-radius: 8px; border-bottom-right-radius: 8px; color: #e5fff8; font-weight: 600; }
QPushButton#nav:focus { border: 1px solid #5fb99a; border-left: 3px solid #58e3bd; }
QPushButton#sidebarToggle { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px; color: #9ebad0; min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px; outline: none; }
QPushButton#sidebarToggle:hover { background: #1a354c; border-color: #344f66; color: #ffffff; }
QPushButton#sidebarAction { background: #1b344a; border: 1px solid #344f66; border-radius: 8px; padding: 8px 12px; color: #d7e6f3; font-size: 12px; font-weight: 500; outline: none; }
QPushButton#sidebarAction[collapsed="true"] { padding: 8px 0px; }
QPushButton#sidebarAction:hover { background: #25435c; border-color: #476784; color: #ffffff; }
QPushButton#sidebarAction:pressed { background: #122a41; }
QPushButton#sidebarAction[updateAvailable="true"] { background: #087f72; border: 1px solid #48a482; color: #ffffff; font-weight: 600; }
QPushButton#sidebarAction[updateAvailable="true"]:hover { background: #368a6b; }
QPushButton#sidebarAction[experimentalActive="true"] { background: #224644; border: 1px solid #4d8f7d; color: #e5fff8; font-weight: 600; }
QPushButton#sidebarAction[experimentalActive="true"]:hover { background: #295653; border-color: #58e3bd; color: #ffffff; }
QPushButton#sidebarAction[pending="true"] { background: #244442; border: 1px dashed #58e3bd; color: #e5fff8; }
QPushButton#featureToggle { background: $inset; border: 1px solid $border; border-radius: 10px; min-height: 22px; padding: 4px 12px; color: $value; font-size: 12px; font-weight: 600; }
QPushButton#featureToggle:hover { background: $softButton; border-color: $edge; }
QPushButton#featureToggle:checked { background: $action; border: 1px solid $action; color: $onAction; }
QPushButton#featureToggle:checked:hover { background: $actionHover; border-color: $actionHover; }
QLabel#pageTitle { color: $heading; font-size: 24px; font-weight: 700; }
QLabel#subtitle, QLabel#muted { color: $muted; font-size: 12px; }
QLabel#syncStatus { color: $muted; font-size: 12px; }
QLabel#tiny { color: $quiet; font-size: 12px; }
QFrame#card { background: $panel; border: 1px solid $line; border-radius: 12px; }
QLabel#cardTitle { color: $heading; font-size: 15px; font-weight: 600; }
QLabel#metricValue { color: $heading; font-family: "Segoe UI"; font-size: 29px; font-weight: 600; }
QLabel#metricLabel { color: $muted; font-size: 12px; font-weight: 500; }
QLabel#pill { color: $accent; background: $accentSoft; border-radius: 12px; padding: 6px 11px; font-size: 12px; font-weight: 500; }
QLabel#pillOffline { color: $warning; background: $warnSoft; border-radius: 12px; padding: 6px 11px; font-size: 12px; font-weight: 500; }
QLabel#pillBlocked { color: $error; background: $errorSoft; border-radius: 12px; padding: 6px 11px; font-size: 12px; font-weight: 600; }
QLabel#statusTagOk { color: $accent; background: $accentSoft; border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600; }
QLabel#statusTagWarn { color: $warning; background: $warnSoft; border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600; }
QLabel#statusTagMuted { color: $muted; background: $header; border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 500; }
QFrame#blockNotice { background: $errorSoft; border: 1px solid $errorLine; border-radius: 9px; }
QLabel#blockNoticeText { color: $error; font-weight: 600; }
QPushButton#blockAction { color: $error; background: $raised; border-color: $errorLine; }
QLabel#infoMessage { color: $info; background: $infoSoft; border: 1px solid $infoLine; border-radius: 8px; padding: 8px 12px; font-size: 12px; }
QFrame#bannerWarning, QLabel#warningMessage { background: $warnSoft; border: 1px solid $warnLine; border-radius: 8px; color: $warning; }
QLabel#warningMessage { padding: 8px 12px; font-size: 12px; }
QLabel#bannerWarningText { color: $warning; background: transparent; }
QLabel#bannerGlyphWarn { background: #ab6718; border-radius: 9px; min-width: 18px; max-width: 18px; min-height: 18px; max-height: 18px; }
QFrame#bannerNotice { background: $accentSoft; border: 1px solid $accentLine; border-radius: 9px; }
QFrame#bannerError { background: $errorSoft; border: 1px solid $errorLine; border-radius: 9px; }
QLabel#notice { color: $accent; background: transparent; border: none; padding: 0; font-size: 13px; }
QLabel#error { color: $error; background: $errorSoft; border: 1px solid $errorLine; border-radius: 8px; padding: 9px 12px; font-size: 12px; }
QFrame#bannerError QLabel#error { background: transparent; border: none; padding: 0; font-size: 13px; }
QPushButton#retryError { background: #a74035; color: #ffffff; border: 1px solid #a74035; padding: 5px 12px; font-size: 12px; font-weight: 600; }
QPushButton#retryError:hover, QPushButton#retryError:focus { background: #913529; border-color: #78281d; }
QPushButton#retryError:disabled { background: $errorSoft; color: $errorMuted; border-color: $errorLine; }
QPushButton#reportError { background: $errorSoft; color: $error; border: 1px solid $errorLine; padding: 5px 10px; font-size: 12px; }
QPushButton#reportError:hover, QPushButton#reportError:focus { background: $raised; border-color: #b55949; }
QLabel#bannerGlyphOk { color: #ffffff; background: #087f72; border-radius: 9px; min-width: 18px; max-width: 18px; min-height: 18px; max-height: 18px; font-size: 11px; font-weight: 700; }
QLabel#bannerGlyphErr { color: #ffffff; background: #b54d42; border-radius: 9px; min-width: 18px; max-width: 18px; min-height: 18px; max-height: 18px; font-size: 11px; font-weight: 700; }
QPushButton#bannerClose { background: transparent; border: none; border-radius: 5px; padding: 2px 6px; color: $accentText; font-size: 14px; font-weight: 600; outline: none; }
QPushButton#bannerClose:hover { background: rgba(24, 47, 50, 0.08); color: $heading; }
QPushButton { background: $raised; border: 1px solid $border; border-radius: 7px; padding: 7px 13px; color: $value; font-weight: 500; outline: none; }
QPushButton:hover { background: $hover; border-color: $edge; }
QPushButton:pressed { background: $hover; }
QPushButton:focus { border: 1px solid $focus; }
QPushButton:disabled { color: $disabled; background: $inset; border-color: $line; }
QPushButton#primary { color: $onAction; background: $action; border: 1px solid $action; }
QPushButton#primary:hover { background: $actionHover; border-color: $actionHover; }
QPushButton#primary:pressed { background: $actionDown; }
QPushButton#primary:disabled { color: $onMuted; background: $actionMuted; border-color: $actionMuted; }
QPushButton[pending="true"] { color: $accentText; background: $accentSoft; border: 1px dashed $scrollHover; }
QPushButton#primary[pending="true"] { color: $accentText; background: $accentSoft; border: 1px dashed $scrollHover; }
QPushButton#danger { color: $error; border-color: $errorLine; }
QPushButton#danger:hover { background: $errorSoft; border-color: $errorLine; color: $error; }
QPushButton#danger:disabled { color: $disabled; border-color: $line; }
QPushButton#inlineAction { background: $softButton; border: 1px solid $softLine; border-radius: 6px; padding: 4px 10px; color: $accent; font-size: 12px; font-weight: 500; }
QPushButton#inlineAction:hover { background: $softButton; border-color: $edge; }
QPushButton#stepToggle { background: transparent; border: none; padding: 2px 4px; color: $accent; font-size: 12px; font-weight: 600; text-align: left; }
QPushButton#stepToggle:hover { color: $accentHover; background: transparent; }
QFrame#pairCodeBox { background: $accentTile; border: 1px dashed $accentLine; border-radius: 10px; }
QFrame#pairCodeBox[active="true"] { background: $accentTile; border: 1px solid $focus; }
QLabel#pairCode { color: $accent; font-family: 'Cascadia Code', Consolas; font-size: 34px; font-weight: 600; letter-spacing: 6px; padding: 4px 0; }
QLabel#pairCountdown { color: $accent; background: $accentSoft; border-radius: 7px; padding: 6px 10px; font-family: 'Cascadia Code', Consolas; font-size: 13px; font-weight: 600; }
QLabel#pairCountdown[expired="true"] { color: $warning; background: $warnSoft; }
QFrame#connectedBox { background: $accentTile; border: 1px solid $accentLine; border-radius: 9px; }
QFrame#connectedBox[empty="true"] { background: $inset; border: 1px dashed $accentLine; }
QPushButton#boardMetric { background: $accentSoft; color: $accent; border: 1px solid $accentLine; border-radius: 5px; font-size: 12px; font-weight: 600; padding: 4px 9px; min-height: 19px; }
QPushButton#boardMetric:hover, QPushButton#boardMetric:focus { color: $accentHover; background: $softButton; border-color: $focus; }
QWidget#boardLabPage QToolButton { color: $value; border: 1px solid $border; background: $alternate; border-radius: 5px; padding: 5px 14px 5px 7px; min-height: 18px; }
QWidget#boardLabPage QToolButton:hover, QWidget#boardLabPage QToolButton:focus { background: $accentSoft; border-color: $focus; }
QLabel#connectedTitle { color: $accent; font-size: 13px; font-weight: 600; }
QLabel#connectedMeta { color: $accentText; font-size: 12px; }
QFrame#infoTile { background: $inset; border: 1px solid $line; border-radius: 9px; }
QLabel#infoKey { color: $muted; font-size: 12px; font-weight: 500; }
QLabel#infoValue { color: $heading; font-size: 13px; font-weight: 600; }
QLabel#stepTitle { color: $heading; font-size: 13px; font-weight: 600; }
QLineEdit, QComboBox { background: $entry; border: 1px solid $border; border-radius: 7px; min-height: 20px; padding: 7px 10px; selection-background-color: $selection; }
QLineEdit:focus, QComboBox:focus { border-color: $focus; }
ModePicker::drop-down { border: none; width: 24px; }
QComboBox#collabMode::drop-down { border: none; width: 24px; }
QComboBox#collabMode { background: $raised; border: 1px solid $border; border-radius: 7px; min-height: 18px; padding: 6px 24px 6px 10px; font-size: 12px; font-weight: 600; color: $accent; }
QComboBox#collabMode[mode="manual_lock"] { background: $warnSoft; border-color: $warnLine; color: $warning; }
QComboBox#collabMode[mode="follow"] { background: $accentSoft; border-color: $edge; color: $accent; }
QFrame#collabNotice { background: $infoSoft; border: 1px solid $infoLine; border-radius: 9px; }
QLabel#collabNoticeText { color: $info; font-size: 12px; font-weight: 500; }
QFrame#proposalBar { background: $panel; border: 1px solid $edge; border-left: 4px solid $accent; border-radius: 9px; }
QLabel#proposalTitle { color: $accentText; font-size: 13px; font-weight: 700; }
QLabel#proposalMeta { color: $muted; font-size: 12px; }
QTreeWidget, QTableWidget { background: $panel; alternate-background-color: $alternate; border: none; selection-background-color: $selection; selection-color: $onSelection; gridline-color: $row; outline: none; }
QTreeWidget::item, QTableWidget::item { padding: 7px 8px; border-bottom: 1px solid $row; }
QTreeWidget::item:selected, QTableWidget::item:selected { background: $selection; color: $onSelection; }
QHeaderView::section { background: $header; color: $muted; border: none; border-bottom: 1px solid $line; padding: 8px 9px; text-align: left; font-size: 12px; font-weight: 500; }
QScrollBar:vertical { background: $canvas; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 4px; min-height: 25px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: $scrollHover; }
QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed { background: $scrollPressed; }
QScrollBar:horizontal { background: $canvas; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 4px; min-width: 25px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: none; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
QScrollArea { border: none; background: transparent; }
QTextEdit, QPlainTextEdit { background: $inset; border: 1px solid $border; border-radius: 8px; padding: 12px; color: $value; font-family: 'Cascadia Code', Consolas, 'Microsoft YaHei UI'; font-size: 12px; }
QLabel#stepNumber { color: $accent; background: $accentSoft; border-radius: 13px; min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; font-size: 12px; font-weight: 700; }
QFrame#divider { background: $line; min-height: 1px; max-height: 1px; border: none; }
QWidget#boardLabPage QListWidget { border: 1px solid $line; border-radius: 7px; background: $panel; }
QWidget#boardLabPage QListWidget::item { padding: 4px 6px; }
QWidget#boardLabPage QListWidget::item:selected { background: $accentSoft; color: $body; }
QTabWidget::pane { border: none; }
QTabBar::tab { color: $muted; padding: 6px 12px; border-bottom: 2px solid $line; }
QTabBar::tab:hover { background: $inset; }
QTabBar::tab:selected { color: $body; background: $accentSoft; border-bottom-color: $accent; }
QWidget#boardLabPage QDoubleSpinBox, QWidget#boardLabPage QSpinBox { min-height: 25px; }
QWidget#boardLabPage QPushButton:checked { background: $accentSoft; border-color: $focus; }
QFrame#boardBar, QFrame#boardStatus { background: #11293c; }
QFrame#boardBar { border-top-left-radius: 10px; border-top-right-radius: 10px; border-bottom: 1px solid #254357; }
QFrame#boardStatus { border-bottom-left-radius: 10px; border-bottom-right-radius: 10px; border-top: 1px solid #254357; }
QFrame#boardBar QLabel, QFrame#boardStatus QLabel { color: #abcbda; background: transparent; font-size: 12px; }
QFrame#boardBar QLabel#boardIdentity { color: #ccdfeb; padding-left: 8px; }
QWidget#boardLabPage QPushButton#boardAction, QWidget#boardLabPage QFrame#boardBar QToolButton {
    background: transparent; border: 1px solid transparent; color: #d8eafa; font-size: 13px;
    padding: 5px 9px; min-height: 19px; border-radius: 6px;
}
QWidget#boardLabPage QFrame#boardBar QToolButton { padding-right: 16px; }
QWidget#boardLabPage QFrame#boardBar QToolButton::menu-indicator { subcontrol-position: right center; subcontrol-origin: padding; right: 4px; }
QWidget#boardLabPage QFrame#boardStatus QPushButton#boardAction { padding: 3px 7px; font-size: 12px; }
QWidget#boardLabPage QPushButton#boardAction:hover, QWidget#boardLabPage QFrame#boardBar QToolButton:hover,
QWidget#boardLabPage QPushButton#boardAction:focus, QWidget#boardLabPage QFrame#boardBar QToolButton:focus {
    background: #203f55; border-color: #45657b; color: white;
}
QWidget#boardLabPage QPushButton#boardAction:checked { background: #17494a; border-color: #368477; color: #8bf3d3; }
QFrame#boardBar QLineEdit { border: 1px solid #365468; background: #0e2233; border-radius: 6px; color: #e5f4ff; placeholder-text-color: #90adbd; padding: 5px 10px; }
QFrame#boardBar QLineEdit:focus { border-color: #64ccbc; }
QLabel#boardWelcome { background: transparent; color: #f1f9ff; font-size: 24px; font-weight: 600; }
QLabel#boardHint { background: transparent; color: #a5c2d4; font-size: 13px; }
QPushButton#boardPrimary, QPushButton#boardSecondary, QPushButton#boardExit {
    color: #dceefa; background: #1b384d; border: 1px solid #45667c; padding: 6px 12px; font-size: 14px;
}
QPushButton#boardPrimary { background: #6ce4c1; color: #0b3440; border-color: #83efd0; font-weight: 600; }
QPushButton#boardPrimary:hover, QPushButton#boardPrimary:focus { background: #9ef3d6; border-color: white; }
QPushButton#boardSecondary:hover, QPushButton#boardSecondary:focus, QPushButton#boardExit:hover { background: #274a62; border-color: #77c2d8; }
QPushButton#boardPrimary:disabled, QPushButton#boardSecondary:disabled { color: #9cb9c9; border-color: #344e63; background: #21394c; }
QPushButton#boardRecent { background: transparent; border: 1px solid transparent; color: #a4cbd8; font-size: 12px; padding: 4px; }
QPushButton#boardRecent:hover, QPushButton#boardRecent:focus { color: #8af2d2; border-color: #346071; }
QPushButton#boardClose { background: transparent; border: none; color: $muted; font-size: 18px; padding: 0; }
QPushButton#boardClose:hover, QPushButton#boardClose:focus { background: $inset; color: $accent; }
QToolTip { background: #193047; color: #ffffff; border: none; padding: 6px; }
QStatusBar { color: $quiet; background: $canvas; border-top: 1px solid $line; font-size: 12px; }

QScrollArea#pageScroll, QScrollArea#pageScroll > QWidget#qt_scrollarea_viewport { background: $canvas; }
QLabel#sidebarLabel { padding-left: 5px; }
QLabel#cardTitle { font-weight: 700; }
QLabel { background: transparent; }
QLabel#sidebarLabel { letter-spacing: 1px; }
QLabel#versionText { color: #b0c7db; font-size: 12px; font-weight: 600; }
QFrame#navSeparator { background: #294258; border: none; max-height: 1px; min-height: 1px; }
QComboBox QAbstractItemView, QMenu { background: $panel; color: $body; selection-background-color: $selection; selection-color: $onSelection; border: 1px solid $border; padding: 3px; }
QMenu::item { padding: 7px 22px; }
QMenu::item:selected { background: $selection; color: $onSelection; border-radius: 4px; }
QMenu::separator { height: 1px; background: $line; }
QTabWidget::pane { margin-top: 7px; }
QTabBar::tab { font-size: 13px; font-weight: 600; padding: 9px 17px; }
QWidget#boardLabPage QTabBar::tab { font-size: 12px; padding: 6px 9px; }
QTableWidget::item:hover:!selected, QTreeWidget::item:hover:!selected { background: $hover; }
QTableWidget::item:selected, QTreeWidget::item:selected { font-weight: 600; }
QTextEdit:focus, QPlainTextEdit:focus { border-color: $focus; }
QPushButton#primary:focus { border: 1px solid $focus; }
QPushButton#linkAction { background: transparent; border: 1px solid transparent; color: $accent; font-size: 12px; font-weight: 600; padding: 4px 7px; }
QPushButton#linkAction:hover, QPushButton#linkAction:focus { background: $softButton; border-color: $accentLine; }
QLabel#heroTitle { color: #ffffff; font-size: 26px; font-weight: 700; }
QLabel#heroText { color: #c1dbdf; font-size: 13px; }
QLabel#heroKicker { color: #78ead0; font-size: 12px; font-weight: 600; letter-spacing: 1px; }
QPushButton#heroAction { color: #0a3940; background: #6ce4c1; border: 1px solid #7eefce; padding: 8px 16px; font-weight: 600; }
QPushButton#heroAction:hover { background: #a0f2da; }
QPushButton#heroAction:pressed { background: #4dc9af; }
QPushButton#heroAlt { color: #ecfbff; background: rgba(255,255,255,0.07); border: 1px solid rgba(191,230,244,0.4); padding: 8px 16px; }
QPushButton#heroAlt:hover, QPushButton#heroAlt:focus { background: rgba(255,255,255,0.2); }
QPushButton#heroAction:focus { border: 1px solid white; }
QLabel#metricLabel { font-size: 13px; font-weight: 600; }
QLabel#metricValue { font-weight: 700; }
QLabel#emptyTitle { color: $value; font-size: 14px; font-weight: 600; }
QLabel#activityTitle { color: $heading; font-weight: 600; }
QLabel#statusTagError { color: $error; background: $errorSoft; border-radius: 8px; padding: 3px 9px; font-size: 12px; }
QFrame#incidentFooter { background: $panel; border: none; border-top: 1px solid $line; }
QFrame#incidentContext { background: $accentSoft; border: 1px solid $accentLine; border-radius: 9px; }
QFrame#incidentLog { background: $warnSoft; border: 1px solid $warnLine; border-radius: 9px; }
QFrame#incidentLog:disabled { background: $inactive; border-color: $inactive; }
QLabel#incidentLogHint, QFrame#incidentLog QCheckBox { color: $warning; }
QFrame#incidentLog QCheckBox { font-weight: 600; padding: 4px 0; }
QLabel#incidentLogHint:disabled, QFrame#incidentLog QCheckBox:disabled { color: $quiet; }
QLabel#incidentSummary { color: $accent; font-weight: 600; }
QLabel#incidentField { color: $muted; font-size: 12px; font-weight: 600; }
QDialog#incidentDialog QComboBox { padding: 7px 24px 7px 10px; }
QListWidget#incidentSteps { background: $inset; border: 1px solid $line; border-radius: 8px; outline: none; padding: 4px; }
QListWidget#incidentSteps::item { padding: 6px; border-radius: 5px; color: $body; }
QListWidget#incidentSteps::item:selected { background: $selection; color: $accent; }
QListWidget#incidentSteps:focus { border-color: $accent; }
QPlainTextEdit#incidentPayload { background: #12273d; border: 1px solid #203d57; color: #e3f4fc; selection-background-color: #286457; font-family: 'Consolas', monospace; font-size: 13px; }
QPushButton#incidentLink { background: $softButton; color: $accent; border: 1px solid $softLine; padding: 5px 10px; font-size: 12px; }
QPushButton#incidentLink:hover, QPushButton#incidentLink:focus { background: $softButton; border-color: $edge; }
QPushButton#incidentLink:disabled { color: $disabled; border-color: $line; }

QPushButton#themeToggle { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 0; outline: none; }
QPushButton#themeToggle:hover { background: #1f4056; }
QPushButton#themeToggle:focus { border-color: #63d8c0; }
QPushButton#themeToggle:pressed { background: #285367; }
QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QAbstractSpinBox { selection-color: $onSelection; selection-background-color: $selection; }
QAbstractSpinBox { background: $entry; border: 1px solid $border; border-radius: 6px; padding: 4px; }
QAbstractSpinBox:focus { border-color: $focus; }
QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled { background: $inactive; color: $disabled; }
QCheckBox::indicator:unchecked { width: 12px; height: 12px; border: 1px solid $quiet; border-radius: 3px; background: $entry; }
QCheckBox::indicator:unchecked:hover { border-color: $focus; background: $hover; }
QCheckBox::indicator:unchecked:disabled { border-color: $border; background: $inactive; }
QCheckBox:disabled, QRadioButton:disabled, QMenu::item:disabled, QPushButton#inlineAction:disabled { color: $disabled; }
QAbstractItemView { outline: none; selection-color: $onSelection; selection-background-color: $selection; }
QHeaderView, QTableCornerButton::section { background: $header; border: none; }
QSplitter::handle { background: $line; }
QFrame#bannerWarning QPushButton#bannerClose { color: $warning; }
QFrame#bannerError QPushButton#bannerClose { color: $error; }
""")
WORKBENCH_STYLES = [_WORKBENCH.substitute(values) for values in _THEMES]
STYLE = WORKBENCH_STYLES[0]
