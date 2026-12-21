"""A native, asynchronous Qt workbench shell for the local EXIAOR EDA service.

Qt never performs service I/O on its GUI thread.  The injectable request function
and disabled polling option also let the real interface be exercised offscreen.
Core pages live in dedicated desktop_page_* modules; optional pages load via
DesktopPagePlugin manifests from modules.py.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import os
import sys
import time
from typing import Any, Callable
from uuid import uuid4

from PySide6.QtCore import QSize, Qt, QThreadPool, QTimer, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QFont, QIcon
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from .usage_reporting import observe
from . import BRAND, WORKBENCH_CAPTION, WORKBENCH_TITLE, __version__ as DESKTOP_VERSION
from .config import ProfileMigrationRequired, Settings, settings as load_settings
from .desktop_collab_host import (
    decide_current_proposal, handle_bridge_command, on_proposal_received,
    render_proposals, snapshot_ui_state,
)
from .desktop_connection import desktop_request
from .desktop_interaction import (
    BACKEND_ACTIONS, DOCUMENT_ACTIONS, RECOVERY_ACTIONS, STATE_READS,
    action_state, conflicts, is_read,
)
from .desktop_page_connection import (
    EditorStatus, apply_steps_visibility, build_connection_page, copy_endpoint,
    render_connection, toggle_steps,
)
from .desktop_page_documents import (
    build_documents_page, discover_next_session, document_action, document_selected,
    enqueue_session_discovery, render_documents, selected_document, submit_native_check,
    submit_review, sync_session_filter,
)
from .desktop_page_overview import build_overview_page, render_overview
from .desktop_page_tasks import (
    activity_time, block_action, block_selected, block_target, block_time,
    build_tasks_page, cancel_job, job_details, job_selected, render_collaboration,
    resolve_block, show_job_result,
)
from .desktop_retry import BannerRetry, online_sessions
from .desktop_theme import initialize_theme
from .desktop_chrome import build_chrome, fit_header
from .desktop_widgets import (
    ACTION_NAMES, ACTIVE_STATES, HOST_ACTIONS, HOST_STAGES, STATUS,
    CircuitMark, RequestSignals, ServiceRequest, button, card, default_workbench_size,
    document_kind, document_parameters, document_rows, duration, first, label,
    native_icon, page_container, polish_widget, populate_table, rows, safe_text, table,
)
from .features import FEATURES, disabled_error, feature_for_page, load_flags, save_flags
from .modules import desktop_plugins
from .updates import version as parse_version

_default_workbench_size = default_workbench_size
CORE_PAGE_KEYS = ('overview', 'documents', 'tasks', 'connection', 'logs', 'mcp')
PAGE_KEYS = CORE_PAGE_KEYS + tuple(plugin.page_key for plugin in desktop_plugins())


class DesktopWindow(QMainWindow):
    def __init__(self, settings: Settings | None = None, *, request_fn: Callable = desktop_request,
                 autorefresh: bool = True, upgrade_receipt=None, workbench_bridge: bool | None = None):
        super().__init__()
        from .build_info import runtime_build_info
        self._build_id = runtime_build_info()['build_id']
        self.settings = settings or load_settings()
        self.request_fn = request_fn
        self.client = {'id': 'desktop-' + uuid4().hex, 'name': '桌面用户', 'pid': os.getpid()}
        self.workbench_id = 'wb-' + uuid4().hex[:10]
        self.state: dict = {}
        self.loaded = False
        self.upgrade_receipt = upgrade_receipt
        self._available_update = {}
        self._github = {}
        self._update_center = None
        self._incident_dialog = None
        self._closed = False
        self._window_screen_connected = False
        self._busy: set[str] = set()
        self._state_revision = 0
        self._ui_revision = 0
        self._collab_mode = 'silent'
        self._pending_proposals: list[dict] = []
        self._suggested_page: int | None = None
        self._bridge_connected = False
        self._refresh_pending = False
        self._last_sync = ''
        self._workers: dict[str, ServiceRequest] = {}
        self._queued_plugin_reads = {}
        self._local_logs = deque(maxlen=120)
        self._connection_error = False
        self._connection_banner = False
        self._banner_error_operation = ''
        self._backend_probe_only = False
        self._steps_manual_toggle: bool | None = None
        self._sidebar_collapsed = False
        self._page_plugins = desktop_plugins()
        self._plugins_by_page = {plugin.page_key: plugin for plugin in self._page_plugins}
        self._plugin_widgets: dict[str, QWidget] = {}
        self._nav_labels = ['工作概览', '工程与图纸', '协作与任务', '连接设置', '运行日志', 'MCP 配置',
                            *(plugin.title for plugin in self._page_plugins)]
        self._page_titles = list(self._nav_labels)
        self._page_subtitles = [
            '当前工程、连接状态与协作动态',
            '查找图纸，管理占用与检查',
            '查看调用程序、操作队列与后台任务',
            '管理本机服务与官方 CLI 窗口',
            '检索调用记录和连接消息',
            '配置客户端与本机 stdio 服务',
            *(plugin.subtitle for plugin in self._page_plugins),
        ]
        self._feature_flags: dict[str, bool] = load_flags(self.settings.directory)
        self._experimental_dialog = None
        self._documents: list[dict] = []
        self._discovered_sessions: set[str] = set()
        self._discovery_queue: deque[str] = deque()
        self._auto_discovering_session: str | None = None
        self._discovery_warnings: list[str] = []
        self._result_dialogs: list[QDialog] = []
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        # A slow read must never queue a service-control click behind it.
        self.control_pool = QThreadPool(self)
        self.control_pool.setMaxThreadCount(1)
        self.setWindowTitle(WORKBENCH_CAPTION)
        self.setWindowIcon(_application_icon())
        default_size = default_workbench_size(QApplication.primaryScreen())
        self._update_minimum_size(QApplication.primaryScreen())
        self.resize(default_size)
        initialize_theme(self.settings.directory, self)
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self._hide_banner)
        self._ui_resize_timer = QTimer(self)
        self._ui_resize_timer.setSingleShot(True)
        self._ui_resize_timer.setInterval(130)
        self._ui_resize_timer.timeout.connect(self._bump_ui_state)
        self._build_ui()
        for field in self.findChildren(QLineEdit):
            if not field.isReadOnly():
                field.setClearButtonEnabled(True)
            if not field.accessibleName():
                field.setAccessibleName(field.placeholderText() or '输入')
        for control in self.findChildren(QPushButton):
            control.setCursor(Qt.CursorShape.PointingHandCursor)
            control.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._update_busy()
        self.timer = QTimer(self)
        self.timer.setInterval(2500)
        self.timer.timeout.connect(self.refresh)
        if autorefresh:
            self.timer.start()
            QTimer.singleShot(0, lambda: self._submit('backend.switch' if self.upgrade_receipt else 'backend.connect', {}))
            QTimer.singleShot(1000, self._check_update)
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(30000)
        self.update_timer.timeout.connect(self._check_update)
        if autorefresh:
            self.update_timer.start()
        if autorefresh and not self.upgrade_receipt:
            observe(self.settings.directory, 'desktop')
        self.github_timer = QTimer(self)
        self.github_timer.setInterval(6 * 3600_000)
        self.github_timer.timeout.connect(lambda: observe(self.settings.directory, 'desktop'))
        self.github_timer.timeout.connect(lambda: self._submit('github.check', {}))
        if autorefresh and os.environ.get('EXIAOR_UPDATE_CHECK') != '0':
            self.github_timer.start()
            QTimer.singleShot(3500, self, lambda: self._submit('github.check', {}))
        from .desktop_bridge import WorkbenchBridge
        self.bridge = WorkbenchBridge(self.settings, self.workbench_id, self.snapshot_ui_state, parent=self)
        self.bridge.command_received.connect(self._handle_bridge_command)
        self.bridge.proposal_received.connect(self._on_proposal_received)
        self.bridge.proposals_synced.connect(self._render_proposals)
        self.bridge.features_synced.connect(self._on_features_synced)
        self.bridge.connection_changed.connect(self._on_bridge_connection)
        self._bridge_enabled = autorefresh if workbench_bridge is None else bool(workbench_bridge)
        if self._bridge_enabled:
            self.bridge.start()

    def _build_ui(self):
        root = QWidget()
        root.setObjectName('canvas')
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(root)

        body, content = build_chrome(self, layout)
        self.banner_frame = QFrame()
        self.banner_frame.setObjectName('bannerNotice')
        banner_row = QHBoxLayout(self.banner_frame)
        banner_row.setContentsMargins(12, 9, 10, 9)
        banner_row.setSpacing(10)
        self.banner_glyph = QLabel()
        self.banner_glyph.setObjectName('bannerGlyphOk')
        self.banner_glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner_glyph.setPixmap(native_icon('check', '#ffffff').pixmap(12, 12))
        banner_row.addWidget(self.banner_glyph, 0, Qt.AlignmentFlag.AlignVCenter)
        self.banner = label('', 'notice', True)
        banner_row.addWidget(self.banner, 1, Qt.AlignmentFlag.AlignVCenter)
        self._retry = BannerRetry(self)
        self.retry_button = self._retry.button
        banner_row.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.feedback_error_button = button('反馈此问题', lambda: self._open_incident(from_error=True), name='reportError')
        self.feedback_error_button.setToolTip('先核对反馈内容，确认后发送')
        banner_row.addWidget(self.feedback_error_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.banner_close = button('×', self._hide_banner, name='bannerClose')
        self.banner_close.setToolTip('关闭提示')
        self.banner_close.setAccessibleName('关闭提示')
        banner_row.addWidget(self.banner_close, 0, Qt.AlignmentFlag.AlignTop)
        self.banner_frame.hide()
        body.addWidget(self.banner_frame)

        self.block_notice = QFrame()
        self.block_notice.setObjectName('blockNotice')
        notice_row = QHBoxLayout(self.block_notice)
        notice_row.setContentsMargins(15, 10, 15, 10)
        self.block_notice_text = label('', 'blockNoticeText', True)
        notice_row.addWidget(self.block_notice_text, 1)
        self.block_notice_button = button('查看并处理  →', self._open_blocks, name='blockAction')
        notice_row.addWidget(self.block_notice_button)
        self.block_notice.hide()
        body.addWidget(self.block_notice)

        self.collab_notice_frame = QFrame()
        self.collab_notice_frame.setObjectName('collabNotice')
        collab_row = QHBoxLayout(self.collab_notice_frame)
        collab_row.setContentsMargins(14, 8, 10, 8)
        collab_row.setSpacing(8)
        self.collab_notice_text = label('', 'collabNoticeText', True)
        collab_row.addWidget(self.collab_notice_text, 1)
        self.collab_jump_button = button('切换查看', self._jump_to_suggested_page, name='inlineAction')
        self.collab_jump_button.hide()
        collab_row.addWidget(self.collab_jump_button)
        self.collab_notice_close = button('×', self._hide_collab_notice, name='bannerClose')
        self.collab_notice_close.setToolTip('关闭协同提示')
        collab_row.addWidget(self.collab_notice_close)
        self.collab_notice_frame.hide()
        body.addWidget(self.collab_notice_frame)

        self.proposal_frame = QFrame()
        self.proposal_frame.setObjectName('proposalBar')
        prop_row = QHBoxLayout(self.proposal_frame)
        prop_row.setContentsMargins(14, 9, 12, 9)
        prop_row.setSpacing(10)
        prop_text_col = QVBoxLayout()
        prop_text_col.setSpacing(2)
        self.proposal_title = label('', 'proposalTitle', True)
        self.proposal_meta = label('', 'proposalMeta', True)
        prop_text_col.addWidget(self.proposal_title)
        prop_text_col.addWidget(self.proposal_meta)
        prop_row.addLayout(prop_text_col, 1)
        self.proposal_approve_button = button('批准', lambda _=False: self._decide_current_proposal('approved'), True)
        self.proposal_reject_button = button('驳回', lambda _=False: self._decide_current_proposal('rejected'), name='danger')
        prop_row.addWidget(self.proposal_reject_button)
        prop_row.addWidget(self.proposal_approve_button)
        self.proposal_frame.hide()
        body.addWidget(self.proposal_frame)

        self.pages = QStackedWidget()
        for build in (
            lambda: build_overview_page(self),
            lambda: build_documents_page(self),
            lambda: build_tasks_page(self),
            lambda: build_connection_page(self),
            self._logs_page,
            self._mcp_page,
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setObjectName('pageScroll')
            child = build()
            child.setObjectName('pageSurface')
            scroll.setWidget(child)
            self.pages.addWidget(scroll)
        for plugin in self._page_plugins:
            if plugin.feature_key is None or self.is_feature_enabled(plugin.feature_key):
                self.pages.addWidget(self._mount_plugin_widget(plugin))
            else:
                self.pages.addWidget(QWidget())
        body.addWidget(self.pages, 1)

        footer = QHBoxLayout()
        self.footer_status = label('服务连接中 · 正在读取真实运行状态', 'tiny')
        footer.addWidget(self.footer_status)
        footer.addStretch()
        footer.addWidget(label('嘉立创 EDA 专业版', 'tiny'))
        body.addLayout(footer)
        layout.addWidget(content, 1)
        self._apply_feature_flags(self._feature_flags)
        self.navigate(0)

    def _page(self):
        return page_container()

    def _logs_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        from PySide6.QtWidgets import QTabWidget
        from .desktop_logs import LogPanel
        tabs = QTabWidget()
        self.log_panel = LogPanel(self)
        self.log_panel.request.connect(self._submit)
        self.log_panel.report_requested.connect(self._report_log)
        tabs.addTab(self.log_panel, '调用记录')
        frame, inside = card('运行日志与诊断', '查看连接、操作和故障详情。新日志自动更新。')
        tools = QHBoxLayout()
        self.log_filter = QLineEdit()
        self.log_filter.setPlaceholderText('筛选关键字、操作名或错误…')
        self.log_filter.textChanged.connect(self._render_logs)
        tools.addWidget(self.log_filter, 1)
        tools.addWidget(button('复制可见日志', lambda: QApplication.clipboard().setText(self.log_view.toPlainText())))
        inside.addLayout(tools)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText('暂无服务日志。')
        inside.addWidget(self.log_view, 1)
        tabs.addTab(frame, '本机连接消息')
        layout.addWidget(tabs, 1)
        return page

    def _mcp_page(self):
        from pathlib import Path
        from .desktop_mcp import McpConfigPage

        def current_settings():
            service = self.state.get('service', {})
            directory = self.state.get('paths', {}).get('data_directory')
            return Settings(Path(directory) if directory else self.settings.directory,
                            service.get('port', self.settings.port), self.settings.token)

        self.mcp_config_page = McpConfigPage(current_settings)
        return self.mcp_config_page

    # --- Plugin & experimental feature host ---

    def is_feature_enabled(self, key: str) -> bool:
        spec = FEATURES.get(key)
        if spec is None:
            return True
        return bool(self._feature_flags.get(key, spec.default_enabled))

    @property
    def board_lab_page(self):
        return self._plugin_widgets.get('board_lab')

    def _plugin_for_operation(self, operation: str):
        for plugin in self._page_plugins:
            if plugin.owns_operation(operation):
                return plugin
        return None

    def _mount_plugin_widget(self, plugin):
        widget = plugin.create_widget(self)
        self._plugin_widgets[plugin.page_key] = widget
        if plugin.use_scroll_area:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(widget)
            return scroll
        return widget

    def ensure_plugin_page(self, page_key: str):
        if page_key in self._plugin_widgets:
            return self._plugin_widgets[page_key]
        plugin = self._plugins_by_page[page_key]
        idx = PAGE_KEYS.index(page_key)
        old_widget = self.pages.widget(idx)
        container = self._mount_plugin_widget(plugin)
        self.pages.insertWidget(idx, container)
        if old_widget is not None:
            self.pages.removeWidget(old_widget)
            old_widget.deleteLater()
        widget = self._plugin_widgets[page_key]
        stopped = (self.state.get('service') or {}).get('state') == 'stopped'
        available = self.loaded and not stopped and not self._backend_mismatch()
        if plugin.on_context_update is not None:
            plugin.on_context_update(widget, available, self._documents)
        return widget

    def _open_experimental_features(self):
        from .desktop_features import ExperimentalFeaturesDialog
        if self._experimental_dialog is None:
            dialog = ExperimentalFeaturesDialog(self._feature_flags, self)
            dialog.feature_toggled.connect(self.set_feature_enabled)
            self._experimental_dialog = dialog
        self._experimental_dialog.sync_flags(self._feature_flags, busy='features.set' in self._busy)
        self._experimental_dialog.set_status('')
        self._experimental_dialog.show()
        self._experimental_dialog.raise_()
        self._experimental_dialog.activateWindow()

    def set_feature_enabled(self, key: str, enabled: bool):
        if key not in FEATURES:
            return
        enabled = bool(enabled)
        if not self.loaded:
            try:
                flags = save_flags(self.settings.directory, {key: enabled})
            except Exception as error:
                if self._experimental_dialog is not None:
                    self._experimental_dialog.sync_flags(self._feature_flags)
                    self._experimental_dialog.set_status(str(error), error=True)
                self._show_banner(f'切换实验性功能失败：{error}', error=True)
                return
            self._apply_feature_flags(flags)
            title = FEATURES[key].title
            msg = f'已{"开启" if enabled else "关闭"}实验性功能「{title}」（含附属 MCP 工具；已连接的 MCP 客户端请刷新或重连）。'
            if self._experimental_dialog is not None:
                self._experimental_dialog.set_status(msg)
            self._show_banner(msg)
            return
        if self._experimental_dialog is not None:
            self._experimental_dialog.sync_flags(self._feature_flags, busy=True)
        self._submit('features.set', {'feature': key, 'enabled': enabled})

    @Slot(dict)
    def _on_features_synced(self, flags: dict):
        if isinstance(flags, dict):
            self._apply_feature_flags(flags)

    def _apply_feature_flags(self, flags: dict[str, bool]):
        merged = {key: bool(flags.get(key, spec.default_enabled)) for key, spec in FEATURES.items()}
        previous = dict(self._feature_flags)
        self._feature_flags = merged
        for idx, page_key in enumerate(PAGE_KEYS):
            spec = feature_for_page(page_key)
            if spec is not None and idx < len(self.navigation):
                self.navigation[idx].setVisible(bool(merged.get(spec.key, spec.default_enabled)))
        for plugin in self._page_plugins:
            if plugin.feature_key is None:
                continue
            enabled = bool(merged.get(plugin.feature_key, FEATURES[plugin.feature_key].default_enabled))
            idx = PAGE_KEYS.index(plugin.page_key)
            if enabled:
                self.ensure_plugin_page(plugin.page_key)
            else:
                for op in list(self._queued_plugin_reads):
                    if plugin.owns_operation(op):
                        self._queued_plugin_reads.pop(op, None)
                if self._suggested_page == idx:
                    self._hide_collab_notice()
                if hasattr(self, 'pages') and self.pages.currentIndex() == idx:
                    self.navigate(0)
        self._render_proposals(self._pending_proposals)
        self._sync_experimental_button_label()
        if self._experimental_dialog is not None:
            self._experimental_dialog.sync_flags(self._feature_flags, busy='features.set' in self._busy)
        if merged != previous:
            self._bump_ui_state()

    def _sync_experimental_button_label(self):
        if not hasattr(self, 'experimental_button'):
            return
        active_count = sum(1 for key, spec in FEATURES.items() if self._feature_flags.get(key, spec.default_enabled))
        self.experimental_button.setProperty('experimentalActive', active_count > 0)
        self.experimental_button.setProperty('collapsed', self._sidebar_collapsed)
        full_text = f'实验性功能 ({active_count})' if active_count else '实验性功能'
        if self._sidebar_collapsed:
            self.experimental_button.setText('')
            self.experimental_button.setIcon(native_icon('flask', '#6ee7b7' if active_count else '#cfe3df'))
            self.experimental_button.setIconSize(QSize(16, 16))
        else:
            self.experimental_button.setIcon(native_icon('flask', '#80e4c6' if active_count else '#bdd3e8'))
            self.experimental_button.setText(full_text)
        self.experimental_button.setToolTip(
            f'实验性功能（已开启 {active_count} 项）\n管理默认关闭的功能及其附属 MCP 接口。'
            if active_count else '实验性功能（全部关闭）\n管理默认关闭的功能及其附属 MCP 接口。'
        )
        polish_widget(self.experimental_button)

    def _open_doc_file(self, path, title: str):
        if not path or not path.is_file():
            self._show_banner(f'未找到{title}，请确认对应 HTML 文档已生成。', error=True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_banner(f'无法通过系统浏览器打开{title}，请手动打开文档路径。', error=True)

    # --- Sidebar & navigation ---

    def toggle_sidebar(self, collapsed: bool | None = None):
        self._sidebar_collapsed = collapsed if isinstance(collapsed, bool) else not self._sidebar_collapsed
        is_collapsed = self._sidebar_collapsed
        self.sidebar.setFixedWidth(64 if is_collapsed else 196)
        self._sidebar_layout.setContentsMargins(8, 18, 8, 16) if is_collapsed else self._sidebar_layout.setContentsMargins(14, 20, 14, 16)
        self._brand_row.setAlignment(Qt.AlignmentFlag.AlignHCenter if is_collapsed else Qt.AlignmentFlag.AlignVCenter)
        for widget in (self.brand_icon, self.brand_title, self.brand_sub, self.sidebar_section_label,
                       self.sidebar_footer_label, self.sidebar_footer_note, self.sidebar_version):
            widget.setVisible(not is_collapsed)
        self.sidebar_toggle_button.setIcon(native_icon('sidebar_expand' if is_collapsed else 'sidebar_collapse', '#a9bfbc'))
        self.sidebar_toggle_button.setToolTip('展开左侧导航栏' if is_collapsed else '折叠左侧导航栏')
        for index, nav in enumerate(self.navigation):
            label_text = self._nav_labels[index]
            nav.setText('' if is_collapsed else label_text)
            nav.setToolTip(label_text)
            nav.setProperty('collapsed', is_collapsed)
            polish_widget(nav)
        self.update_button.setProperty('collapsed', is_collapsed)
        self._sync_update_button_label()
        polish_widget(self.update_button)
        self.feedback_button.setProperty('collapsed', is_collapsed)
        self.feedback_button.setText('' if is_collapsed else '问题反馈')
        polish_widget(self.feedback_button)
        self._sync_experimental_button_label()
        fit_header(self)
        self._bump_ui_state()

    def _sync_update_button_label(self):
        full_text = ('正在更新工作台…' if 'desktop.update' in self._busy
                     else f'更新至 v{self._available_update["version"]}' if self._available_update.get('available')
                     else f'GitHub 新版 v{self._github["version"]}' if self._github.get('available')
                     else '更新中心')
        if self._sidebar_collapsed:
            self.update_button.setText('')
            self.update_button.setIcon(native_icon('refresh', '#ffffff' if self._available_update.get('available') else '#cfe3df'))
            self.update_button.setIconSize(QSize(16, 16))
        else:
            self.update_button.setIcon(native_icon('refresh', '#ffffff' if self._available_update.get('available') else '#bdd3e8'))
            self.update_button.setText(full_text)

    def navigate(self, index: int):
        spec = feature_for_page(PAGE_KEYS[index]) if 0 <= index < len(PAGE_KEYS) else None
        if spec is not None and not self.is_feature_enabled(spec.key):
            self._show_banner(disabled_error(spec), error=True)
            if self.pages.currentIndex() == index:
                index = 0
            else:
                return
        page_key = PAGE_KEYS[index]
        plugin = self._plugins_by_page.get(page_key)
        if plugin is not None:
            self.ensure_plugin_page(page_key)
        self.pages.setCurrentIndex(index)
        self.page_title.setText(self._page_titles[index])
        self.page_subtitle.setText(self._page_subtitles[index])
        for number, nav in enumerate(self.navigation):
            nav.setChecked(number == index)
            nav.setIcon(native_icon(nav.property('glyph'), '#71ecc9' if number == index else '#abc1d4'))
        if index == 4 and not getattr(self.log_panel, '_opened', False):
            self.log_panel._opened = True
            self.log_panel.reset()
        if page_key == 'mcp':
            self.mcp_config_page.refresh_info()
        if plugin is not None and plugin.on_enter is not None:
            widget = self._plugin_widgets.get(page_key)
            if widget is not None:
                plugin.on_enter(widget)
        self._bump_ui_state()

    # --- Collaboration bridge delegation ---

    def snapshot_ui_state(self) -> dict:
        return snapshot_ui_state(self, PAGE_KEYS)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'sync_status'):
            fit_header(self)
        if hasattr(self, '_ui_resize_timer'):
            self._ui_resize_timer.start()

    def _bump_ui_state(self):
        if not hasattr(self, 'pages'):
            return
        self._ui_revision += 1
        if getattr(self, '_bridge_enabled', False) and hasattr(self, 'bridge'):
            self.bridge.publish_state(self.snapshot_ui_state())

    def _on_collab_mode_changed(self):
        mode = str(self.collab_mode_combo.currentData() or 'silent')
        self._collab_mode = mode
        self.collab_mode_combo.setProperty('mode', mode)
        polish_widget(self.collab_mode_combo)
        self._bump_ui_state()

    def _on_bridge_connection(self, connected: bool):
        self._bridge_connected = bool(connected)
        if connected and getattr(self, '_bridge_enabled', False):
            self.bridge.publish_state(self.snapshot_ui_state())

    def _hide_collab_notice(self):
        self._suggested_page = None
        self.collab_jump_button.hide()
        self.collab_notice_frame.hide()

    def _jump_to_suggested_page(self):
        target = self._suggested_page
        self._hide_collab_notice()
        if isinstance(target, int) and 0 <= target < len(PAGE_KEYS):
            self.navigate(target)

    def _show_collab_notice(self, text: str, *, suggested_page: int | None = None):
        self._suggested_page = suggested_page
        self.collab_notice_text.setText(text)
        self.collab_jump_button.setVisible(suggested_page is not None and suggested_page != self.pages.currentIndex())
        self.collab_notice_frame.show()

    @Slot(str, str, dict, dict)
    def _handle_bridge_command(self, request_id: str, action: str, params: dict, caller: dict):
        handle_bridge_command(self, PAGE_KEYS, request_id, action, params, caller)

    @Slot(dict)
    def _on_proposal_received(self, proposal: dict):
        on_proposal_received(self, proposal)

    @Slot(list)
    def _render_proposals(self, items: list):
        render_proposals(self, items)

    def _decide_current_proposal(self, decision: str):
        decide_current_proposal(self, decision)

    def _open_blocks(self):
        self.navigate(2)
        if self.blocks_table.rowCount() and self.blocks_table.currentRow() < 0:
            self.blocks_table.selectRow(0)

    # --- Request orchestration & service control ---

    def refresh(self):
        if self._busy & BACKEND_ACTIONS:
            self._refresh_pending = True
            return
        self._submit('backend.status' if self._backend_probe_only else 'dashboard.state', {'read_only': True})

    def _check_update(self):
        self._submit('desktop.check_update', {})

    def _update_workbench(self):
        from .update_center import UpdateCenter
        if self._update_center is None:
            self._update_center = UpdateCenter(self)
        self._update_center.show()
        self._update_center.raise_()
        self._update_center.refresh()

    def perform(self, operation: str, parameters: dict | None = None):
        if not self.loaded and not operation.startswith('backend.'):
            plugin = self._plugin_for_operation(operation)
            if plugin is not None:
                widget = self._plugin_widgets.get(plugin.page_key)
                if widget is not None and plugin.handle_error is not None:
                    plugin.handle_error(widget, operation, '请先连接本机后台。', parameters)
                return
            self._show_banner('主程序尚未连接，请先重新读取服务状态。', error=True)
            self._connection_banner = self._connection_error = True
            self._retry.offer('backend.status')
            return
        self._submit(operation, parameters or {})

    def _stop_backend(self):
        self.perform('backend.stop')

    def _restart_backend(self):
        self.perform('backend.restart')

    def _switch_backend(self):
        if not self.loaded:
            return
        self.switch_backend_button.setEnabled(False)
        self.perform('backend.switch')

    def _start_backend(self):
        self.perform('backend.start')

    def _submit(self, operation: str, parameters: dict):
        if self._closed:
            return False
        if operation in self._busy:
            plugin = self._plugin_for_operation(operation)
            if plugin is not None and plugin.coalesce_busy is not None:
                plugin.coalesce_busy(self, operation, parameters)
            return False
        if conflicts(operation, self._busy):
            self._request_error(operation, '相关操作正在执行，请完成后重试。')
            self.log_panel.finished(operation)
            return False
        if not is_read(operation):
            self._state_revision += 1
        if operation in BACKEND_ACTIONS:
            self._backend_probe_only = True
        self._busy.add(operation)
        worker = ServiceRequest(self.settings, operation, parameters, self.request_fn, self.client)
        if operation == 'documents.list':
            worker.inventory_targets = online_sessions(self)
        self._workers[operation] = worker
        worker.revision = self._state_revision
        worker.signals.result.connect(self._deliver_result)
        worker.signals.error.connect(self._deliver_error)
        worker.signals.finished.connect(self._request_finished)
        self._update_busy()
        (self.control_pool if operation in BACKEND_ACTIONS else self.pool).start(worker)
        return True

    def _stale_state(self, operation):
        worker = self._workers.get(operation)
        return operation in STATE_READS and worker and (worker.revision != self._state_revision
                or any(not is_read(item) for item in self._busy))

    @Slot(str, object, object)
    def _deliver_result(self, operation, result, parameters):
        if self._stale_state(operation):
            self._refresh_pending = True
            return
        self._request_result(operation, result, parameters)

    @Slot(str, str)
    def _deliver_error(self, operation, message):
        if self._stale_state(operation):
            self._refresh_pending = True
            return
        worker = self._workers.get(operation)
        plugin = self._plugin_for_operation(operation)
        if plugin is not None and worker:
            widget = self._plugin_widgets.get(plugin.page_key)
            if widget is not None and plugin.handle_error is not None:
                plugin.handle_error(widget, operation, message, worker.parameters)
            return
        self._request_error(operation, message)

    @Slot(str, object, object)
    def _request_result(self, operation: str, result: Any, parameters: dict):
        if self._closed:
            return
        if operation == 'desktop.update_all' and result.get('handoff'):
            self.close()
            return
        if operation == 'github.download':
            observe(self.settings.directory, 'desktop', activity='download')
        if operation == 'github.check':
            if isinstance(result, dict) and result.get('state') == 'unavailable':
                from .incident_hooks import record
                record(self.settings.directory, 'updater', 'update', operation='check', code='unavailable')
            self._github = result
            self._sync_update_button_label()
        if operation in {'github.check', 'github.download', 'update.status', 'desktop.update_all'}:
            if self._update_center:
                self._update_center.result(operation, result)
            return
        if operation == 'desktop.check_update':
            self._available_update = result
            if self._update_center:
                self._update_center.result(operation, result)
            available = bool(result.get('available'))
            self.update_button.setProperty('updateAvailable', available)
            self._sync_update_button_label()
            polish_widget(self.update_button)
            self.update_button.setToolTip(result.get('message', '') + '\n更新成功后自动关闭旧窗口；失败时保留旧窗口。')
            return
        if operation == 'desktop.update':
            self.close()
            return
        if operation == 'schematic.native_check':
            self._native_schematic_result = (parameters, result)
            self._document_selected()
            return
        if operation == 'features.set' and isinstance(result, dict):
            flags = result.get('flags')
            if isinstance(flags, dict):
                self._apply_feature_flags(flags)
            key = str(result.get('feature') or '')
            enabled = bool(result.get('enabled'))
            title = FEATURES[key].title if key in FEATURES else key
            note = result.get('mcp_note') or ''
            msg = f'已{"开启" if enabled else "关闭"}实验性功能「{title}」。{note}'.strip()
            if self._experimental_dialog is not None:
                self._experimental_dialog.set_status(msg)
            self._show_banner(msg)
            self._append_log('INFO', f'{ACTION_NAMES[operation]} · {key}={enabled}')
            return
        plugin = self._plugin_for_operation(operation)
        if plugin is not None:
            widget = self._plugin_widgets.get(plugin.page_key)
            enabled = plugin.feature_key is None or self.is_feature_enabled(plugin.feature_key)
            if widget is not None and enabled and plugin.handle_result is not None:
                plugin.handle_result(widget, operation, result, parameters)
            return
        if operation.startswith('observability.') or operation in ('artifact.slice', 'artifact.export'):
            self.log_panel.accept(operation, result, parameters)
            return
        if operation == 'dashboard.state' or operation.startswith('backend.'):
            if not isinstance(result, dict) or not isinstance(result.get('service'), dict):
                self._request_error(operation, '主程序返回了无法识别的状态。')
                return
            self.loaded = result['service'].get('state') != 'stopped'
            if not self.loaded:
                self._backend_probe_only = True
            self.state = result
            if operation == 'backend.switch' and self._update_center:
                self._update_center.result(operation, result)
            self._last_sync = datetime.now().strftime('%H:%M:%S')
            self._render_state()
            if self._connection_error:
                if self._connection_banner:
                    self._hide_banner()
                self._connection_banner = False
                self._connection_error = False
            self.timer.setInterval(2500)
            if self.upgrade_receipt and operation == 'backend.switch':
                from .desktop_update import write_handoff
                self.show()
                self.raise_()
                self.activateWindow()
                write_handoff(self.upgrade_receipt)
                observe(self.settings.directory, 'desktop')
                self.upgrade_receipt = None
                if os.environ.pop('EXIAOR_SHOW_UPDATE_CENTER', '') == '1':
                    QTimer.singleShot(0, self, self.update_button.click)
            if operation in BACKEND_ACTIONS - {'backend.connect'}:
                self._show_banner('后台已停止。点击「启动后台」可恢复服务。' if not self.loaded
                                  else f'{ACTION_NAMES[operation]}成功，当前后台 v{result["service"].get("version", "未知")}。')
        else:
            if operation == 'job.status' and isinstance(result, dict):
                if self._retry.operation == operation and self._retry.job_id == parameters.get('job_id'):
                    self._hide_banner()
                self._show_job_result(result)
                return
            name = ACTION_NAMES.get(operation, operation)
            partial_discovery = operation == 'documents.list' and isinstance(result, dict) and result.get('state') == 'partial'
            if operation == 'documents.list' and isinstance(result, dict):
                if self._auto_discovering_session and self._retry.sessions and parameters.get('session') not in self._retry.sessions:
                    self._refresh_pending = True
                    return
                warnings = result.get('warnings') or []
                self._discovery_warnings = [safe_text(item) for item in (warnings if isinstance(warnings, list) else [warnings])]
                if result.get('inventory_scope') == 'active_page':
                    # This warning already follows the live workspace and expires with it.
                    self._discovery_warnings = []
                if partial_discovery:
                    details = '\n'.join(self._discovery_warnings[:5]) or '部分 EDA 实例未能读取，请稍后重新发现工程。'
                    self._connection_error = False
                    self._show_banner('工程目录仅部分更新：\n' + details, warning=True)
                    self._banner_error_operation = operation
                    self._retry.offer(operation, sessions=result.get('failed_sessions'), load_more=parameters.get('load_more'))
                    self._append_log('WARN', '工程目录部分更新 · ' + ' · '.join(self._discovery_warnings))
            if operation == 'status' and parameters.get('refresh_cli') and isinstance(result, dict):
                info = EditorStatus(result if 'editor' in result else self.state)
                message = info.summary if info.visible else '未发现可用的 EDA 窗口，请查看下方检测结果。'
                self._show_banner('检测结果 · ' + message, warning=info.limited or not info.connected)
                self._banner_timer.start(6000)
            elif not partial_discovery and not (operation == 'documents.list' and self._auto_discovering_session):
                self._show_banner(f'{name}：请求已完成。')
            elif not partial_discovery and self._banner_error_operation == operation:
                self._hide_banner()
            if operation == 'job.submit':
                self._show_banner('任务已提交。完成后可在任务详情中查看结果和验证记录。')
                self.navigate(2)
            self._append_log('INFO', f'{name} · {safe_text(parameters)}')
            self._refresh_pending = True
            if operation not in self._busy:
                self._refresh_pending = False
                self.refresh()

    @Slot(str, str)
    def _request_error(self, operation: str, message: str):
        if self._closed:
            return
        if not getattr(self._workers.get(operation), 'backend_failure', False):
            from .incident_hooks import failure
            failure(self.settings.directory, 'desktop', operation)
        if operation in {'github.download', 'desktop.update', 'backend.switch', 'desktop.update_all'} and not self.upgrade_receipt:
            observe(self.settings.directory, 'desktop', activity='failure')
        if self._update_center and operation in {'github.download', 'github.check', 'update.status', 'desktop.update_all', 'desktop.update', 'backend.switch'}:
            self._update_center.failed(operation, message)
            if operation not in {'desktop.update', 'backend.switch'}:
                return
        if self.upgrade_receipt and operation == 'backend.switch':
            from .desktop_update import write_handoff
            write_handoff(self.upgrade_receipt, error=message)
            self.upgrade_receipt = None
            self.close()
            QApplication.instance().quit()
            return
        if operation == 'desktop.check_update':
            if self._update_center:
                self._update_center.failed(operation, message)
            self.update_button.setToolTip('检查失败，可再次点击重试：' + message)
            return
        if operation == 'features.set':
            if self._experimental_dialog is not None:
                self._experimental_dialog.sync_flags(self._feature_flags, busy=False)
                self._experimental_dialog.set_status(message, error=True)
            self._show_banner(f'切换实验性功能失败：{message}', error=True, operation=operation, raw=message)
            return
        plugin = self._plugin_for_operation(operation)
        if plugin is not None:
            widget = self._plugin_widgets.get(plugin.page_key)
            if widget is not None and plugin.handle_error is not None:
                plugin.handle_error(widget, operation, message, None)
            return
        if operation.startswith('observability.') or operation in ('artifact.slice', 'artifact.export'):
            self.log_panel.fail(operation, message, getattr(self._workers.get(operation), 'parameters', None))
            return
        import logging
        logging.getLogger(__name__).warning('%s: %s', operation, message)
        if operation in {'dashboard.state', 'backend.status'}:
            self._connection_error = True
            for plugin in self._page_plugins:
                widget = self._plugin_widgets.get(plugin.page_key)
                if widget is not None and plugin.on_context_update:
                    plugin.on_context_update(widget, False, [])
            self.connection_badge.setText('●  连接待重试')
            self._badge_style(False)
            self.footer_status.setText('连接失败 · 将自动重试，当前数据为上次读取结果')
            self.timer.setInterval(min(30000, self.timer.interval() * 2))
            if self.banner_frame.isHidden() or self._connection_banner:
                self._show_banner('状态同步失败，保留上次读取的内容。', error=True, operation=operation, raw=message)
                self._connection_banner = True
                self._retry.offer(operation)
        else:
            self._retry.failure(operation, message, self._workers.get(operation))
        entry = f'{operation} · {message}'
        if not self._local_logs or self._local_logs[-1].get('message') != entry:
            self._append_log('ERROR', entry)

    @Slot(str)
    def _request_finished(self, operation: str):
        self._busy.discard(operation)
        self._workers.pop(operation, None)
        pending = self._queued_plugin_reads.get(operation)
        if pending:
            key = next(iter(pending))
            request = pending.pop(key)
            if not pending:
                self._queued_plugin_reads.pop(operation, None)
            QTimer.singleShot(0, self, lambda: self._submit(operation, request))
        if not is_read(operation):
            self._state_revision += 1
            self._refresh_pending = True
        if operation == 'documents.list':
            self._auto_discovering_session = None
        if operation == 'features.set' and self._experimental_dialog is not None:
            self._experimental_dialog.sync_flags(self._feature_flags, busy=False)
        if not self._closed:
            self._update_busy()
            if self._update_center and self._update_center.isVisible():
                if operation == 'backend.switch':
                    self._update_center.refresh()
                self._update_center.render()
            self.log_panel.finished(operation)
            self._discover_next_session()
            if self._refresh_pending and not self._busy & (STATE_READS | BACKEND_ACTIONS) and not any(not is_read(item) for item in self._busy):
                self._refresh_pending = False
                self.refresh()

    def _update_busy(self):
        self._retry.sync()
        self.refresh_button.setEnabled(True)
        active_control = next(iter(self._busy & BACKEND_ACTIONS), None)
        action_state(self.update_button, available=True, busy=conflicts('desktop.update', self._busy))
        if self.update_button.isEnabled():
            self.update_button.setToolTip(self._available_update.get('message', '检测相邻版本目录中的完整发布。')
                                          + '\n更新成功后自动关闭旧窗口；失败时保留旧窗口。')
        self.update_button.setProperty('updateAvailable', bool(self._available_update.get('available') or self._github.get('available')))
        self._sync_update_button_label()
        polish_widget(self.update_button)
        self.sync_status.setText('服务操作中' if active_control else '正在同步…' if self._busy & STATE_READS
                                 else '同步失败 · 可重试' if self._connection_error else f'更新于 {self._last_sync}' if self._last_sync else '尚未同步')
        connected = self.loaded and not active_control
        action_state(self.workspace_more, available=connected, busy='documents.list' in self._busy)
        action_state(self.workspace_refresh, available=connected, busy='documents.list' in self._busy, reason='请先启动并连接本机服务。')
        action_state(self.cli_refresh, available=connected, busy='status' in self._busy, reason='请先启动并连接本机服务。')
        self._document_selected()
        self._job_selected()
        self._block_selected()
        running = self.loaded
        mismatch = running and (self._backend_mismatch() or self.state.get('backend_legacy', False))
        for widget, operation, available, visible, reason in (
            (self.start_backend_button, 'backend.start', not running, not running or 'backend.start' in self._busy, '服务已运行。'),
            (self.switch_backend_button, 'backend.switch', running and mismatch, (running and mismatch) or 'backend.switch' in self._busy, '服务未运行，或已是当前工作台版本。'),
            (self.restart_backend_button, 'backend.restart', running and not mismatch, (running and not mismatch) or 'backend.restart' in self._busy, '服务未运行，或需使用「切换到当前版本并重启」。'),
            (self.stop_backend_button, 'backend.stop', running, running or 'backend.stop' in self._busy, '服务尚未运行。'),
        ):
            action_state(widget, available=available, busy=conflicts(operation, self._busy), reason=reason)
            widget.setVisible(visible)

    def _backend_mismatch(self):
        try:
            service = self.state.get('service', {})
            return (parse_version(service.get('version')) != parse_version(DESKTOP_VERSION)
                    or bool(service.get('build_id') and service['build_id'] != self._build_id))
        except (ValueError, TypeError):
            return True

    @staticmethod
    def _polish(widget: QWidget):
        polish_widget(widget)

    def _badge_style(self, connected: bool, blocked: bool = False):
        self.connection_badge.setObjectName('pillBlocked' if blocked else 'pill' if connected else 'pillOffline')
        polish_widget(self.connection_badge)

    def _hide_banner(self):
        self._banner_error_operation = ''
        self._retry.clear()
        self._banner_timer.stop()
        self.banner_frame.hide()

    def _report_log(self, record):
        from .incident_diagnostics import snapshot
        event = snapshot(record['operation'], record['error'], self.state,
                         row=record['row'], diagnostics=record['diagnostics'])
        self._open_incident(event=event)

    def _open_incident(self, *, from_error=False, event=None):
        from .incident_dialog import IncidentDialog
        if self._incident_dialog is None:
            if from_error:
                event = getattr(self, '_banner_event', None)
            self._incident_dialog = IncidentDialog(self, operation=event['operation'] if event else None, event=event)
            self._incident_dialog.finished.connect(self._incident_closed)
        self._incident_dialog.show()
        self._incident_dialog.raise_()
        self._incident_dialog.activateWindow()

    @Slot(int)
    def _incident_closed(self, _result):
        self._incident_dialog = None

    def _show_banner(self, message: str, error: bool = False, *, warning=False, operation='', raw=''):
        self._connection_banner = False
        self._banner_error_operation = ''
        self._retry.clear()
        self._banner_timer.stop()
        self._banner_error_operation = operation
        self._banner_event = None
        if error:
            from .incident_diagnostics import snapshot
            worker = self._workers.get(operation)
            event = snapshot(operation, raw or message, self.state,
                             session=(getattr(worker, 'parameters', None) or {}).get('session'),
                             trace_id=getattr(worker, 'error_trace', None),
                             parameters=getattr(worker, 'parameters', None))
            self._banner_event = event
            issue = event['issue']
            self.banner.setToolTip(raw or message)
            message = message + '\n' + issue.reason + issue.action
        else:
            self.banner.setToolTip('')
        self.banner_frame.setObjectName('bannerError' if error else 'bannerWarning' if warning else 'bannerNotice')
        self.banner_glyph.setObjectName('bannerGlyphErr' if error else 'bannerGlyphWarn' if warning else 'bannerGlyphOk')
        self.banner_glyph.setPixmap(native_icon('alert' if error or warning else 'check', '#ffffff').pixmap(12, 12))
        self.banner.setObjectName('error' if error else 'bannerWarningText' if warning else 'notice')
        for widget in (self.banner_frame, self.banner_glyph, self.banner):
            polish_widget(widget)
        self.banner.setText(message)
        self.feedback_error_button.setVisible(error)
        if error:
            self.feedback_error_button.setText('反馈此问题' if issue.code == 'unknown' else '仍有问题？反馈')
        self.banner_frame.show()
        if not error and not warning:
            self._banner_timer.start(6000)

    # --- State rendering coordinator ---

    def _render_state(self):
        service = self.state.get('service') or {}
        stopped = service.get('state') == 'stopped'
        sessions = rows(self.state.get('sessions'))
        self.mcp_config_page.refresh_info()
        clients = rows(self.state.get('clients'))
        operations = rows(self.state.get('operations'))
        jobs = rows(self.state.get('jobs'))
        blocks = rows(self.state.get('blocks'))
        self._documents = document_rows(self.state)
        if isinstance(self.state.get('feature_flags'), dict):
            self._apply_feature_flags(self.state['feature_flags'])
        for plugin in self._page_plugins:
            enabled = plugin.feature_key is None or self.is_feature_enabled(plugin.feature_key)
            widget = self._plugin_widgets.get(plugin.page_key)
            if not (enabled and widget is not None and plugin.on_context_update is not None):
                continue
            was_connected = getattr(widget, 'connected', False)
            available = not stopped and not self._backend_mismatch()
            plugin.on_context_update(widget, available, self._documents)
            if (available and not was_connected and plugin.on_enter is not None
                    and self.pages.currentIndex() == PAGE_KEYS.index(plugin.page_key)):
                plugin.on_enter(widget)

        warnings = list(dict.fromkeys([safe_text(item) for item in (self.state.get('warnings') or [])] + self._discovery_warnings))
        self.workspace_warning.setVisible(bool(warnings))
        if warnings:
            limited = all(item.startswith('仅列出前 ') for item in warnings)
            role = 'infoMessage' if limited else 'warningMessage'
            if self.workspace_warning.objectName() != role:
                self.workspace_warning.setObjectName(role)
                polish_widget(self.workspace_warning)
            self.workspace_warning.setTextFormat(Qt.TextFormat.PlainText)
            self.workspace_warning.setText(('提示 · ' if limited else '注意 · ') + '\n'.join(
                item.split('；')[0] + '。' if item.startswith('仅列出前 ') and '；' in item else item for item in warnings[:5]
            ))

        online = [session for session in sessions if session.get('connected', True)]
        editor_status = EditorStatus(self.state)
        self.connection_badge.setText('●  本机服务已停止' if stopped else f'●  {len(blocks)} 项写入待核对' if blocks else '●  本机服务已连接')
        self._badge_style(not stopped, bool(blocks) and not stopped)
        self.eda_badge.setVisible(not stopped)
        if not stopped:
            self.eda_badge.setText(editor_status.badge)
            self.eda_badge.setToolTip(editor_status.summary)
            self.eda_badge.setObjectName('pill' if online and not editor_status.limited else 'pillOffline')
            polish_widget(self.eda_badge)

        self._nav_labels[2] = f'协作与任务 · 阻塞 {len(blocks)}' if blocks else '协作与任务'
        self.navigation[2].setToolTip(self._nav_labels[2])
        if not self._sidebar_collapsed:
            self.navigation[2].setText(self._nav_labels[2])
        self.block_notice.setVisible(bool(blocks))
        if blocks:
            project, document = self._block_target(blocks[0])
            suffix = f'；另有 {len(blocks) - 1} 项' if len(blocks) > 1 else ''
            self.block_notice_text.setText(
                f'{len(blocks)} 项写入结果待核对：{project} / {document}，'
                f'{self._block_action(blocks[0])}未收到确认{suffix}。请核对 EDA 图纸后再决定是否解除阻塞。'
            )

        version = str(first(service, 'version', default=first(self.state, 'version')))
        extra = '后台已停止' if stopped else f'后台 v{version}' if self._backend_mismatch() else ''
        self.sidebar_version.setText(self.sidebar_credit + ('\n' + extra if extra else ''))

        render_overview(self, stopped=stopped, sessions=sessions, online=online, clients=clients, operations=operations)
        sync_session_filter(self, sessions)
        render_documents(self)
        render_collaboration(self, clients, operations, jobs)
        render_connection(self, service=service, stopped=stopped, online=online, version=version)

        self.footer_status.setText(
            '后台已停止 · 自动启动已暂停' if stopped
            else f'每 2.5 秒同步 · 最近读取 {datetime.now():%H:%M:%S} · {editor_status.summary}'
        )
        self._render_logs()
        if isinstance(self.state.get('proposals'), list) and not self._bridge_connected:
            self._render_proposals(self.state['proposals'])
        self._bump_ui_state()
        enqueue_session_discovery(self, sessions)

    # --- Thin page-module delegates preserving public/test method signatures ---

    def _toggle_steps(self):
        toggle_steps(self)

    def _apply_steps_visibility(self, has_online: bool):
        apply_steps_visibility(self, has_online)

    def _copy_endpoint(self):
        copy_endpoint(self)

    def _discover_next_session(self):
        discover_next_session(self)

    def _render_documents(self, *_):
        render_documents(self)

    def _selected_document(self) -> dict | None:
        return selected_document(self)

    def _document_selected(self):
        document_selected(self)

    def _document_action(self, operation: str):
        document_action(self, operation)

    def _submit_review(self):
        submit_review(self)

    def _submit_native_check(self):
        submit_native_check(self)

    def _render_collaboration(self, clients, operations, jobs):
        render_collaboration(self, clients, operations, jobs)

    def _job_selected(self):
        job_selected(self)

    def _cancel_job(self):
        cancel_job(self)

    def _job_details(self):
        job_details(self)

    def _show_job_result(self, result: dict):
        show_job_result(self, result)

    @staticmethod
    def _activity_time(value):
        return activity_time(value)

    @staticmethod
    def _block_time(value):
        return block_time(value)

    def _block_target(self, block: dict) -> tuple[str, str]:
        return block_target(self, block)

    @staticmethod
    def _block_action(block: dict) -> str:
        return block_action(block)

    def _block_selected(self):
        block_selected(self)

    def _resolve_block(self):
        resolve_block(self)

    def _append_log(self, level: str, message: str):
        from .log_records import message as safe_message
        message = safe_message(message, (self.settings.token,))
        self._local_logs.append({'time': datetime.now().strftime('%H:%M:%S'), 'level': level, 'message': message})
        self._render_logs()
        if isinstance(self.state.get('proposals'), list) and not self._bridge_connected:
            self._render_proposals(self.state['proposals'])
        self._bump_ui_state()

    def _render_logs(self, *_):
        query = self.log_filter.text().strip().lower()
        entries = rows(self.state.get('logs')) + list(self._local_logs)
        output = []
        for item in entries[-300:]:
            text = f'{first(item, "time", "timestamp", "created_at", default="")}  {first(item, "level", default="INFO")}  {safe_text(first(item, "message", "event", "operation", default=item))}'
            if not query or query in text.lower():
                output.append(text)
        text = '\n'.join(output)
        if text != self.log_view.toPlainText():
            bar = self.log_view.verticalScrollBar()
            at_end = bar.value() >= bar.maximum() - 5
            old = bar.value()
            self.log_view.setPlainText(text)
            bar.setValue(bar.maximum() if at_end else old)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._window_screen_connected and (handle := self.windowHandle()) is not None:
            handle.screenChanged.connect(self._update_minimum_size)
            self._window_screen_connected = True
            self._update_minimum_size(handle.screen())

    def _update_minimum_size(self, screen):
        available = screen.availableGeometry().height() if screen else 800
        self.setMinimumSize(QSize(1040, min(720, max(610, available - 40))))

    def closeEvent(self, event: QCloseEvent):
        self._closed = True
        if self._incident_dialog:
            self._incident_dialog.close()
        self.timer.stop()
        self.update_timer.stop()
        self.github_timer.stop()
        self._banner_timer.stop()
        if hasattr(self, 'bridge'):
            self.bridge.stop()
        self.log_panel.stop()
        event.accept()


def _application_icon():
    from pathlib import Path
    return QIcon(str(Path(__file__).parent / 'data' / 'exiaor.png'))


def run_desktop(settings: Settings | None = None, *, upgrade_receipt=None) -> int:
    """Start the native Windows workbench; no browser or HTTP page is involved."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setWindowIcon(_application_icon())
    app.setApplicationName(WORKBENCH_TITLE)
    app.setApplicationDisplayName(WORKBENCH_CAPTION)
    app.setOrganizationName(BRAND)
    app.setStyle('Fusion')
    app.setFont(QFont('Microsoft YaHei UI', 10))
    from .incident_hooks import process_hooks
    from .usage_choice import authorized_window
    try:
        settings = settings or load_settings()
    except ProfileMigrationRequired as required:
        from .desktop_profile import MigrationDialog
        if MigrationDialog(required).exec() != QDialog.DialogCode.Accepted:
            if upgrade_receipt:
                from .desktop_update import write_handoff
                write_handoff(upgrade_receipt, error='旧版数据尚未迁移，新版已退出。')
            return 1
        settings = load_settings()
    with process_hooks(settings.directory, 'desktop'):
        initialize_theme(settings.directory)
        window = authorized_window(DesktopWindow, settings, upgrade_receipt)
        if window is None:
            return 1
        if not upgrade_receipt:
            window.show()
        return app.exec()
