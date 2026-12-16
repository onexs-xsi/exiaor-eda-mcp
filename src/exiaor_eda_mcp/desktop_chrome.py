"""Navigation rail and common workbench header."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from . import BRAND, BYLINE, WORKBENCH_CAPTION, __version__ as DESKTOP_VERSION
from .desktop_theme import apply_palette, color, glyph, refresh_theme, save_dark
from .desktop_widgets import button, label, native_icon


def separator():
    line = QFrame()
    line.setObjectName('navSeparator')
    return line


def _wordmark(*, compact=False):
    mark = QWidget()
    mark.setObjectName('compactBrand' if compact else 'fullBrand')
    mark.setAccessibleName(BRAND)
    mark.setToolTip(WORKBENCH_CAPTION)
    letters = QHBoxLayout(mark)
    letters.setContentsMargins(0, 0, 0, 0)
    letters.setSpacing(0)
    letters.setAlignment(Qt.AlignmentFlag.AlignCenter if compact else Qt.AlignmentFlag.AlignLeft)
    letters.addWidget(label('EXIA', 'brandPrefix'))
    letters.addWidget(label('OR', 'brandSuffix'))
    return mark


class ModePicker(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            native_icon('chevron_down', color('accent')).paint(painter, self.width() - 23, (self.height() - 16) // 2, 16, 16)


def fit_header(window):
    # Last sync is always available in the status bar.
    window.sync_status.setVisible(window.width() - window.sidebar.width() >= 965)
    if hasattr(window, 'inventory_card'):
        window.inventory_card.setVisible(bool(window._documents) and window.height() >= 840)
    tight = window.height() < 680
    window._sidebar_layout.setSpacing(3 if tight else 6)
    window.brand_sub.setVisible(window._sidebar_collapsed)
    window.sidebar_section_label.setVisible(not tight and not window._sidebar_collapsed)
    compact = window.height() <= 765
    for hint in (window.sidebar_footer_label, window.sidebar_footer_note):
        hint.setVisible(not compact and not window._sidebar_collapsed)


def _sync_theme_button(self):
    caption = '切换到普通模式' if self.dark_mode else '切换到黑夜模式'
    self.theme_button.setToolTip(caption)
    self.theme_button.setAccessibleName(caption)
    self.theme_button.setIcon(native_icon('sun', '#ffd48b') if self.dark_mode else native_icon('moon', '#b9d1e6'))


def toggle_theme(self):
    self.dark_mode = not self.dark_mode
    self.setUpdatesEnabled(False)
    try:
        apply_palette(self.dark_mode)
        refresh_theme(self)
        _sync_theme_button(self)
    finally:
        self.setUpdatesEnabled(True)
    try:
        save_dark(self.settings.directory, self.dark_mode)
    except OSError:
        self._show_banner('配色已切换，但未能保存。请检查本机数据目录的写入权限。', warning=True)


def build_chrome(self, layout):
    self.sidebar = QFrame()
    self.sidebar.setObjectName('sidebar')
    self.sidebar.setFixedWidth(196)
    self._sidebar_layout = QVBoxLayout(self.sidebar)
    self._sidebar_layout.setContentsMargins(14, 20, 14, 16)
    self._sidebar_layout.setSpacing(6)
    self.brand_sub = _wordmark(compact=True)
    self._sidebar_layout.addWidget(self.brand_sub)
    self._brand_row = QHBoxLayout()
    self._brand_row.setSpacing(4)
    self.brand_icon = _wordmark()
    self._brand_row.addWidget(self.brand_icon, 1)
    self.sidebar_toggle_button = button('', lambda _=False: self.toggle_sidebar(), name='sidebarToggle')
    self.sidebar_toggle_button.setIcon(native_icon('sidebar_collapse', '#a9bfbc'))
    self.sidebar_toggle_button.setIconSize(QSize(17, 17))
    self.sidebar_toggle_button.setToolTip('折叠左侧导航栏')
    self.sidebar_toggle_button.setAccessibleName('折叠或展开左侧导航栏')
    self._brand_row.addWidget(self.sidebar_toggle_button)
    self._sidebar_layout.addLayout(self._brand_row)
    self.brand_title = label('EDA 工作台', 'productName')
    title_row = QHBoxLayout()
    title_row.setContentsMargins(0, 0, 0, 0)
    title_row.addWidget(self.brand_title, 1)
    self.theme_button = button('', lambda _=False: toggle_theme(self), name='themeToggle')
    self.theme_button.setFixedSize(38, 28)
    self.theme_button.setIconSize(QSize(18, 18))
    _sync_theme_button(self)
    title_row.addWidget(self.theme_button, 0, Qt.AlignmentFlag.AlignCenter)
    self._sidebar_layout.addLayout(title_row)
    self._sidebar_layout.addWidget(separator())
    self._sidebar_layout.addSpacing(8)
    self.sidebar_section_label = label('工作空间', 'sidebarLabel')
    self._sidebar_layout.addWidget(self.sidebar_section_label)
    self._sidebar_layout.addSpacing(4)
    self.navigation = []
    nav_icons = ['home', 'schematic', 'collaboration', 'link', 'logs', 'sliders',
                 *(plugin.icon for plugin in self._page_plugins)]
    for index, text in enumerate(self._nav_labels):
        nav = button(text, lambda _=False, i=index: self.navigate(i), name='nav')
        nav.setIcon(native_icon(nav_icons[index]))
        nav.setIconSize(QSize(20, 20))
        nav.setProperty('glyph', nav_icons[index])
        nav.setAccessibleName(text)
        nav.setToolTip(text)
        nav.setProperty('collapsed', False)
        nav.setCheckable(True)
        self.navigation.append(nav)
        self._sidebar_layout.addWidget(nav)
    self._sidebar_layout.addStretch()
    self._sidebar_layout.addWidget(separator())
    self.sidebar_footer_label = label('本机运行', 'sidebarLabel')
    self._sidebar_layout.addWidget(self.sidebar_footer_label)
    self._sidebar_layout.addSpacing(4)
    self.sidebar_footer_note = label('关闭工作台后，后台继续运行', 'sidebarNote', True)
    self._sidebar_layout.addWidget(self.sidebar_footer_note)
    self.sidebar_credit = f'工作台 v{DESKTOP_VERSION}  ·  {BYLINE}'
    self.sidebar_version = label(self.sidebar_credit, 'versionText')
    self.sidebar_version.setWordWrap(True)
    self._sidebar_layout.addWidget(self.sidebar_version)
    self._sidebar_layout.addSpacing(4)
    self.update_button = button('检查工作台更新', self._update_workbench, name='sidebarAction')
    self.update_button.setProperty('updateAvailable', False)
    self.update_button.setProperty('collapsed', False)
    self.update_button.setToolTip('检查 GitHub 和本机版本，管理工作台与后台更新。')
    self._sidebar_layout.addWidget(self.update_button)
    self.experimental_button = button('实验性功能', self._open_experimental_features, name='sidebarAction')
    self.experimental_button.setProperty('experimentalActive', False)
    self.experimental_button.setProperty('collapsed', False)
    self.experimental_button.setToolTip('管理默认关闭的实验性功能及其附属 MCP 接口。')
    self.experimental_button.setAccessibleName('实验性功能开关')
    self._sidebar_layout.addWidget(self.experimental_button)
    self.feedback_button = button('问题反馈', self._open_incident, name='sidebarAction')
    self.feedback_button.setProperty('collapsed', False)
    self.feedback_button.setIcon(native_icon('pulse', '#bdd3e8'))
    self.feedback_button.setIconSize(QSize(16, 16))
    self.feedback_button.setAccessibleName('问题反馈')
    self.feedback_button.setToolTip('填写问题反馈，管理自动错误报告与待发记录')
    self._sidebar_layout.addWidget(self.feedback_button)
    layout.addWidget(self.sidebar)

    content = QWidget()
    body = QVBoxLayout(content)
    body.setContentsMargins(22, 18, 22, 10)
    body.setSpacing(12)
    header = QHBoxLayout()
    header.setSpacing(10)
    title_column = QVBoxLayout()
    title_column.setSpacing(4)
    self.page_title = label('工作概览', 'pageTitle')
    title_column.addWidget(self.page_title)
    self.page_subtitle = label('', 'subtitle')
    title_column.addWidget(self.page_subtitle)
    header.addLayout(title_column, 1)
    self.page_subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    self.collab_mode_combo = ModePicker()
    self.collab_mode_combo.setObjectName('collabMode')
    self.collab_mode_combo.setFixedWidth(112)
    self.collab_mode_combo.addItem('静默后台', 'silent')
    self.collab_mode_combo.addItem('协同跟随', 'follow')
    self.collab_mode_combo.addItem('人工独占', 'manual_lock')
    self.collab_mode_combo.setProperty('mode', 'silent')
    self.collab_mode_combo.setToolTip('工具协同模式：静默后台仅提示不抢切页面；协同跟随允许切换高亮；人工独占屏蔽一切工具界面操作。')
    self.collab_mode_combo.setAccessibleName('人机协同模式')
    self.collab_mode_combo.currentIndexChanged.connect(self._on_collab_mode_changed)
    header.addWidget(self.collab_mode_combo, 0, Qt.AlignmentFlag.AlignVCenter)
    self.connection_badge = label('●  正在连接', 'pillOffline')
    header.addWidget(self.connection_badge, 0, Qt.AlignmentFlag.AlignVCenter)
    self.eda_badge = label('○  EDA 未连接', 'pillOffline')
    self.eda_badge.hide()
    header.addWidget(self.eda_badge, 0, Qt.AlignmentFlag.AlignVCenter)
    self.sync_status = label('尚未同步', 'syncStatus')
    self.sync_status.setFixedWidth(105)
    self.sync_status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    self.sync_status.setAccessibleName('数据同步状态')
    header.addWidget(self.sync_status, 0, Qt.AlignmentFlag.AlignVCenter)
    self.refresh_button = button('刷新', self.refresh)
    self.refresh_button.setToolTip('后台同步最新状态；不影响其他操作。')
    glyph(self.refresh_button, 'refresh', 'accent')
    self.refresh_button.setIconSize(QSize(16, 16))
    header.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignVCenter)
    body.addLayout(header)
    fit_header(self)
    return body, content
