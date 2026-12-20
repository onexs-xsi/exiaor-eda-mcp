"""Official editor detection, first-use steps and local service control."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from .desktop_theme import glyph
from . import __version__ as DESKTOP_VERSION
from .desktop_widgets import button, card, duration, first, label, page_container, polish_widget, rows


class EditorStatus:
    """Distinguish window discovery from the sessions available for commands."""

    def __init__(self, state):
        editor = state.get('editor') or {}
        online = [s for s in rows(state.get('sessions')) if s.get('connected', True)]
        self.connected = len(online)
        self.pending = int(editor.get('unconfirmed_windows') or 0)
        self.readonly = max(int(editor.get('read_only_windows') or 0),
                            sum(bool(s.get('document_read_only')) for s in online))
        self.partial = bool(editor.get('active_page_only_windows') or any(s.get('active_page_only') for s in online))
        self.visible = int(editor.get('visible_windows', self.connected + self.pending))
        self.limited = bool(self.pending or self.readonly)
        self.summary = f'{self.visible} 个 EDA 窗口'
        if self.readonly:
            self.summary += f' · {self.readonly} 个只读'
        if self.pending:
            self.summary += f' · {self.pending} 个待确认'
        if self.pending and not self.connected:
            self.badge = '○  EDA 待确认'
        elif self.readonly and self.readonly == self.connected and not self.pending:
            self.badge = f'●  EDA 已连接 · 只读 ({self.connected})'
        elif self.limited:
            self.badge = f'●  EDA 部分受限 ({self.visible})'
        elif self.connected:
            self.badge = f'●  EDA 已连接 ({self.connected})'
        else:
            self.badge = '○  EDA 未连接'


def build_connection_page(window):
    page, layout = page_container()
    top = QHBoxLayout()
    top.setSpacing(12)

    cli_card, cli = card()
    cli.addWidget(label('嘉立创 EDA 专业版', 'cardTitle'))
    window.cli_state = label('正在检查官方 CLI…', 'connectedTitle', True)
    window.cli_detail = label('', 'muted', True)
    window.cli_detail.setMinimumHeight(window.cli_detail.fontMetrics().lineSpacing() * 3 + 4)
    window.cli_detail.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    window.cli_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    cli.addWidget(window.cli_state)
    cli.addWidget(window.cli_detail)
    cli.addStretch(1)
    window.cli_refresh = button('重新检测窗口', lambda: window.perform('status', {'refresh_cli': True}), True)
    cli.addWidget(window.cli_refresh, 0, Qt.AlignmentFlag.AlignLeft)
    top.addWidget(cli_card, 1)

    steps_card, steps = card()
    step_header = QHBoxLayout()
    step_header.addWidget(label('EDA 连接', 'cardTitle'))
    step_header.addStretch()
    steps.addLayout(step_header)
    window.connected_eda_box = QFrame()
    window.connected_eda_box.setObjectName('connectedBox')
    window.connected_eda_box.setProperty('empty', True)
    connected_layout = QVBoxLayout(window.connected_eda_box)
    connected_layout.setContentsMargins(14, 10, 14, 10)
    connected_layout.setSpacing(6)
    connected_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
    connected_head = QHBoxLayout()
    window.connected_eda_title = label('尚未检测到已连接的 EDA', 'connectedTitle')
    connected_head.addWidget(window.connected_eda_title, 1)
    window.connected_eda_tag = label('未连接', 'statusTagMuted')
    connected_head.addWidget(window.connected_eda_tag, 0, Qt.AlignmentFlag.AlignVCenter)
    connected_layout.addLayout(connected_head)
    window.connected_eda_detail = label('请打开工程，后台会自动检测可见窗口。', 'connectedMeta', True)
    window.connected_eda_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    connected_layout.addWidget(window.connected_eda_detail)
    steps.addWidget(window.connected_eda_box)

    window.steps_toggle_button = button('展开连接步骤', window._toggle_steps, name='stepToggle')
    glyph(window.steps_toggle_button, 'chevron_down', 'accent')
    window.steps_toggle_button.setIconSize(QSize(14, 14))
    window.steps_toggle_button.hide()
    step_header.addWidget(window.steps_toggle_button)

    window.steps_container = QWidget()
    steps_list = QVBoxLayout(window.steps_container)
    steps_list.setContentsMargins(0, 2, 0, 0)
    steps_list.setSpacing(8)
    for number, title, description in [
        ('1', '启动嘉立创 EDA 专业版', '使用支持官方 CLI 的桌面客户端，按客户端提示启用本机服务。'),
        ('2', '打开工程和图页', '保持目标图纸可见，点击左侧「重新检测窗口」。'),
        ('3', '核对工程与图纸', '在「工程与图纸」中选择目标窗口和图页。'),
    ]:
        line = QHBoxLayout()
        line.setSpacing(10)
        number_label = label(number, 'stepNumber')
        number_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        line.addWidget(number_label, 0, Qt.AlignmentFlag.AlignTop)
        copy = QVBoxLayout()
        copy.setSpacing(2)
        copy.setAlignment(Qt.AlignmentFlag.AlignTop)
        copy.addWidget(label(title, 'stepTitle', True))
        copy.addWidget(label(description, 'muted', True))
        line.addLayout(copy, 1)
        steps_list.addLayout(line)
    steps.addWidget(window.steps_container)
    window.connected_tip = label('多个窗口同时打开时，请按窗口编号核对目标。', 'muted', True)
    window.connected_tip.hide()
    steps.addWidget(window.connected_tip)
    steps.addStretch(1)
    top.addWidget(steps_card, 1)
    layout.addLayout(top)

    service_card, service = card()
    service_head = QHBoxLayout()
    service_head.setSpacing(12)
    service_title_col = QVBoxLayout()
    service_title_col.setSpacing(3)
    service_title_col.addWidget(label('本机服务', 'cardTitle'))
    window.service_details = label('正在读取服务信息…', 'muted', True)
    window.service_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    service_title_col.addWidget(window.service_details)
    service_head.addLayout(service_title_col, 1)
    service_actions = QHBoxLayout()
    service_actions.setSpacing(8)
    window.start_backend_button = button('启动后台', window._start_backend, True)
    window.switch_backend_button = button('切换到当前版本并重启', window._switch_backend, True)
    window.restart_backend_button = button('重启后台', window._restart_backend)
    window.stop_backend_button = button('停止后台', window._stop_backend, name='danger')
    for action_button in (window.start_backend_button, window.switch_backend_button,
                          window.restart_backend_button, window.stop_backend_button):
        action_button.setEnabled(False)
        service_actions.addWidget(action_button)
    service_head.addLayout(service_actions, 0)
    service.addLayout(service_head)

    window.backend_warning = label('', 'error', True)
    window.backend_warning.hide()
    service.addWidget(window.backend_warning)

    divider = QFrame()
    divider.setObjectName('divider')
    service.addWidget(divider)

    grid = QGridLayout()
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(10)
    grid.setColumnStretch(0, 1)
    grid.setColumnStretch(1, 1)

    def tile(title_text: str):
        box = QFrame()
        box.setObjectName('infoTile')
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(14, 11, 14, 11)
        box_layout.setSpacing(6)
        box_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        box_layout.addWidget(label(title_text, 'infoKey'))
        row_layout = QHBoxLayout()
        row_layout.setSpacing(8)
        box_layout.addLayout(row_layout)
        return box, row_layout

    state_tile, state_row = tile('运行状态')
    window.service_state_value = label('正在读取…', 'infoValue', True)
    window.service_state_value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    state_row.addWidget(window.service_state_value, 1)
    grid.addWidget(state_tile, 0, 0)

    endpoint_tile, endpoint_row = tile('监听地址与进程')
    window.service_endpoint_value = label(f'127.0.0.1:{window.settings.port}', 'infoValue', True)
    window.service_endpoint_value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    endpoint_row.addWidget(window.service_endpoint_value, 1)
    window.copy_endpoint_button = button('复制地址', window._copy_endpoint, name='inlineAction')
    window.copy_endpoint_button.setToolTip('复制本机服务监听地址')
    endpoint_row.addWidget(window.copy_endpoint_button)
    grid.addWidget(endpoint_tile, 0, 1)

    version_tile, version_row = tile('后台与工作台版本')
    window.service_version_value = label(f'工作台 v{DESKTOP_VERSION}', 'infoValue', True)
    window.service_version_value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    version_row.addWidget(window.service_version_value, 1)
    window.version_align_tag = label('检测中', 'statusTagMuted')
    version_row.addWidget(window.version_align_tag, 0, Qt.AlignmentFlag.AlignVCenter)
    grid.addWidget(version_tile, 1, 0)

    client_tile, client_row = tile('嘉立创 EDA 客户端')
    window.cli_version = label('尚未检测', 'infoValue', True)
    client_row.addWidget(window.cli_version, 1)
    grid.addWidget(client_tile, 1, 1)

    service.addLayout(grid)
    layout.addWidget(service_card)
    layout.addStretch(1)
    return page


def toggle_steps(window) -> None:
    visible = not window.steps_container.isVisible()
    window._steps_manual_toggle = visible
    apply_steps_visibility(window, bool(EditorStatus(window.state).visible))


def apply_steps_visibility(window, has_online: bool) -> None:
    show_tip = has_online and EditorStatus(window.state).visible > 1 and not window._steps_manual_toggle and not window.connected_eda_box.property('empty')
    window.connected_tip.setVisible(show_tip)
    if has_online:
        expanded = bool(window._steps_manual_toggle)
        window.steps_toggle_button.show()
        window.steps_toggle_button.setText('收起连接步骤' if expanded else '展开连接步骤')
        glyph(window.steps_toggle_button, 'chevron_up' if expanded else 'chevron_down', 'accent')
        window.steps_container.setVisible(expanded)
    else:
        window.steps_toggle_button.hide()
        window.steps_container.setVisible(True)


def render_connection(window, *, service: dict, stopped: bool, online: list[dict], version: str) -> None:
    connected_online = [] if stopped else online
    status_info = EditorStatus(window.state)
    window.connected_eda_box.setProperty('empty', stopped or not status_info.visible)
    polish_widget(window.connected_eda_box)
    if stopped:
        window.connected_eda_title.setText('本机服务已停止')
        window.connected_eda_tag.setText('已停止')
        window.connected_eda_tag.setObjectName('statusTagWarn')
        polish_widget(window.connected_eda_tag)
        window.connected_eda_detail.setText('点击下方「启动后台」恢复窗口检测。')
    elif connected_online:
        window.connected_eda_title.setText(status_info.summary if status_info.limited else f'已连接 {len(connected_online)} 个 EDA 实例')
        tag = '只读' if status_info.readonly == len(connected_online) and not status_info.pending else '部分受限'
        window.connected_eda_tag.setText(tag if status_info.limited else '已就绪')
        window.connected_eda_tag.setObjectName('statusTagWarn' if status_info.limited else 'statusTagOk')
        polish_widget(window.connected_eda_tag)
        summary_lines = []
        for item in connected_online[:2]:
            inst_name = str(first(item, 'name', 'label', 'id', 'session'))
            target = ' / '.join(str(v) for v in (item.get('project_name'), first(item, 'document_name', default=None)) if v) or '尚未读取图纸'
            eda_version = item.get('eda_version') or '版本未知'
            suffix = ' · 只读' if item.get('document_read_only') else ''
            summary_lines.append(f'{inst_name}    EDA {eda_version}{suffix}\n{target}')
        if len(connected_online) > 2:
            summary_lines.append(f'另有 {len(connected_online) - 2} 个已连接实例，可在「工作概览」查看全部。')
        window.connected_eda_detail.setText('\n\n'.join(summary_lines))
    elif status_info.pending:
        window.connected_eda_title.setText(f'已发现 {status_info.visible} 个 EDA 窗口')
        window.connected_eda_tag.setText('图页待确认')
        window.connected_eda_tag.setObjectName('statusTagWarn')
        polish_widget(window.connected_eda_tag)
        window.connected_eda_detail.setText('官方 CLI 已连接。暂时无法核对当前图页，后台将自动重试。')
    else:
        window.connected_eda_title.setText('尚未检测到已连接的 EDA')
        window.connected_eda_tag.setText('待检测')
        window.connected_eda_tag.setObjectName('statusTagMuted')
        polish_widget(window.connected_eda_tag)
        window.connected_eda_detail.setText('请打开工程，后台会自动检测可见窗口。')
    apply_steps_visibility(window, bool(status_info.visible) or stopped)

    editor = window.state.get('editor') or {}
    status = 'stopped' if stopped else editor.get('state')
    title, detail = {
        'ready': ('官方 CLI 已就绪', '可以读取图纸、检查选择集和执行已确认的编辑。隐藏窗口不会列为编辑目标。'),
        'no_windows': ('等待工程窗口', '官方 CLI 已连接。请在可见窗口中打开工程。'),
        'unavailable': ('官方 CLI 不可用', '请检查客户端安装和本机服务。诊断代码 ' + str(editor.get('reason') or 'unknown')),
        'offline': ('已停用编辑器访问', '当前后台以离线模式启动。请检查 EXIAOR_CLI_OFFLINE 设置。'),
        'stopped': ('检测已暂停', '启动后台后可重新检测窗口。'),
    }.get(status, ('等待官方 CLI 状态', '请刷新检测结果，并确认工作台和后台来自同一构建。'))
    if status == 'ready' and status_info.limited:
        title = '官方 CLI 已连接 · 只读' if status_info.readonly == len(connected_online) and not status_info.pending else '官方 CLI 已连接 · 部分受限'
        parts = []
        if status_info.readonly:
            parts.append('部分接口超时。仅显示已核验的当前原理图页，暂不可编辑。'
                         if status_info.partial else '焦点查询或上次请求尚未恢复。只读窗口暂不可编辑。')
        if status_info.pending:
            parts.append(f'{status_info.pending} 个窗口的当前图页尚未确认。')
        detail = ''.join(parts) + '后台将自动复查。'
    elif status == 'unavailable' and editor.get('reason') == 'document_unconfirmed':
        title, detail = '已发现窗口 · 图页待确认', 'EDA 未返回完整的图页信息。请保持目标图页打开，确认前不会执行编辑。'
    window.cli_state.setText(title)
    window.cli_detail.setText(detail)
    window.cli_version.setText('未连接' if stopped else editor.get('version') or '尚未核实')
    window.service_details.setText('启动和重启使用随附版本，保留本机数据。')
    port = service.get('port', window.settings.port)
    window.service_state_value.setText('●  已停止' if stopped else f'●  运行中 · {duration(first(service, "uptime_seconds", "uptime", default=None))}')
    pid = first(service, 'pid')
    window.service_endpoint_value.setText(f'127.0.0.1:{port}' if stopped else f'127.0.0.1:{port}  ·  PID {pid}')
    window.service_version_value.setText(f'工作台 v{DESKTOP_VERSION}' if stopped else f'后台 v{version}  ·  工作台 v{DESKTOP_VERSION}')
    mismatch = not stopped and (window._backend_mismatch() or window.state.get('backend_legacy', False))
    window.version_align_tag.setText('已停止' if stopped else '需切换' if mismatch else '版本一致')
    window.version_align_tag.setObjectName('statusTagMuted' if stopped else 'statusTagWarn' if mismatch else 'statusTagOk')
    polish_widget(window.version_align_tag)
    observed = [] if stopped else service.get('recent_mcp_versions', [])
    stale = [v for v in observed if v != version]
    if observed:
        window.service_details.setText('近 5 分钟已检测的 MCP 版本 · ' + '、'.join(observed))
    if stale and not mismatch:
        window.version_align_tag.setText('检查 MCP')
        window.version_align_tag.setObjectName('statusTagWarn')
        polish_widget(window.version_align_tag)
    window.backend_warning.setVisible(mismatch or bool(stale))
    if mismatch and window.state.get('backend_legacy'):
        window.backend_warning.setText('当前后台未提供官方 CLI 直连。请在本机服务中点击「切换到当前版本并重启」。')
    elif mismatch and version == DESKTOP_VERSION:
        window.backend_warning.setText('版本号相同，但后台和工作台来自不同构建。请在本机服务中点击「切换到当前版本并重启」。')
    elif mismatch:
        window.backend_warning.setText(f'后台版本 v{version} 与工作台 v{DESKTOP_VERSION} 不匹配。请点击右上角「切换到当前版本并重启」。')
    elif stale:
        window.backend_warning.setText('检测到其他版本的 MCP。请核对客户端启动路径，重新连接后运行 eda_sessions。')


def copy_endpoint(window) -> None:
    port = (window.state.get('service') or {}).get('port', window.settings.port)
    endpoint = f'127.0.0.1:{port}'
    QApplication.clipboard().setText(endpoint)
    window._show_banner(f'本机服务地址 {endpoint} 已复制到剪贴板。')
