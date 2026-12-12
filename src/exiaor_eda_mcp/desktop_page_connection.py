"""Connection settings, pairing clock, guide steps and local service control page."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from .desktop_theme import glyph
from . import __version__ as DESKTOP_VERSION
from .desktop_interaction import BACKEND_ACTIONS, PAIRING_ACTIONS
from .desktop_widgets import button, card, duration, first, label, page_container, polish_widget, rows


def build_connection_page(window):
    page, layout = page_container()
    top = QHBoxLayout()
    top.setSpacing(12)

    pair_card, pairing = card()
    code_header = QHBoxLayout()
    code_header.addWidget(label('临时配对码', 'cardTitle'))
    code_header.addStretch()
    window.pair_status_tag = label('待生成', 'statusTagMuted')
    window.pair_countdown = label('--:--', 'pairCountdown')
    window.pair_countdown.setProperty('expired', False)
    window.pair_countdown.setToolTip('配对码剩余有效时间')
    window.pair_countdown.hide()
    code_header.addWidget(window.pair_countdown, 0, Qt.AlignmentFlag.AlignVCenter)
    code_header.addWidget(window.pair_status_tag, 0, Qt.AlignmentFlag.AlignVCenter)
    pairing.addLayout(code_header)
    pairing.addWidget(label('首次连接或添加 EDA 实例时使用，短码 2 分钟内有效。', 'muted', True))

    window.pair_code_box = QFrame()
    window.pair_code_box.setObjectName('pairCodeBox')
    window.pair_code_box.setProperty('active', False)
    code_box_layout = QHBoxLayout(window.pair_code_box)
    code_box_layout.setContentsMargins(14, 12, 14, 12)
    window.pair_code_box.setMinimumHeight(74)
    window.pair_code = label('······', 'pairCode')
    window.pair_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
    window.pair_code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    code_box_layout.addWidget(window.pair_code, 1)
    pairing.addWidget(window.pair_code_box)

    window.pair_description = label('开启后自动复制短码，请在本机 EDA 插件中使用。', 'muted', True)
    pairing.addWidget(window.pair_description)

    buttons = QHBoxLayout()
    buttons.setSpacing(8)
    window.pair_open_button = button('开启配对并复制', lambda: window.perform('pairing.open', {'ttl_seconds': 120}), True)
    window.pair_copy_button = button('重新复制', window._copy_pairing)
    window.pair_copy_button.setToolTip('再次复制当前有效的临时配对码')
    window.pair_copy_button.hide()
    window.pair_close_button = button('结束配对', lambda: window.perform('pairing.close'), name='danger')
    window.pair_close_button.setEnabled(False)
    window.pair_close_button.hide()
    buttons.addWidget(window.pair_open_button)
    buttons.addWidget(window.pair_copy_button)
    buttons.addWidget(window.pair_close_button)
    buttons.addStretch()
    pairing.addLayout(buttons)
    pairing.addStretch(1)
    top.addWidget(pair_card, 1)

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
    window.connected_eda_detail = label('按下方步骤连接，已配对的实例将自动重连。', 'connectedMeta', True)
    window.connected_eda_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    connected_layout.addWidget(window.connected_eda_detail)
    steps.addWidget(window.connected_eda_box)

    window.steps_toggle_button = button('展开首次配对步骤', window._toggle_steps, name='stepToggle')
    glyph(window.steps_toggle_button, 'chevron_down', 'accent')
    window.steps_toggle_button.setIconSize(QSize(14, 14))
    window.steps_toggle_button.hide()
    step_header.addWidget(window.steps_toggle_button)

    window.steps_container = QWidget()
    steps_list = QVBoxLayout(window.steps_container)
    steps_list.setContentsMargins(0, 2, 0, 0)
    steps_list.setSpacing(8)
    for number, title, description in [
        ('1', '打开嘉立创 EDA 专业版', '在扩展管理器导入 .eext，启用 EXIAOR EDA Link。'),
        ('2', '打开 EXIAOR → 连接设置', '在插件「配置」中允许外部交互、显示在顶部菜单，再打开工程图纸。'),
        ('3', '粘贴左侧生成的短码并连接', '配对配置会自动保存。'),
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
    window.connected_tip = label('添加其他实例时，请在新窗口的插件中使用新的短码。', 'muted', True)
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

    dist_tile, dist_row = tile('插件分发')
    window.update_details = label('插件更新状态将在 EDA 连接后显示。', 'infoValue', True)
    dist_row.addWidget(window.update_details, 1)
    window.open_distribution = button('查看安装包', window._open_distribution, name='inlineAction')
    window.open_distribution.setToolTip('打开插件安装包所在目录')
    window.open_distribution.setEnabled(False)
    dist_row.addWidget(window.open_distribution)
    grid.addWidget(dist_tile, 1, 1)

    service.addLayout(grid)
    layout.addWidget(service_card)
    layout.addStretch(1)
    return page


def toggle_steps(window) -> None:
    visible = not window.steps_container.isVisible()
    window._steps_manual_toggle = visible
    apply_steps_visibility(window, bool([s for s in rows(window.state.get('sessions')) if s.get('connected', True)]))


def apply_steps_visibility(window, has_online: bool) -> None:
    show_tip = has_online and not window._steps_manual_toggle and not window.connected_eda_box.property('empty')
    window.connected_tip.setVisible(show_tip)
    if has_online:
        expanded = bool(window._steps_manual_toggle)
        window.steps_toggle_button.show()
        window.steps_toggle_button.setText('收起首次配对步骤' if expanded else '展开首次配对步骤')
        glyph(window.steps_toggle_button, 'chevron_up' if expanded else 'chevron_down', 'accent')
        window.steps_container.setVisible(expanded)
    else:
        window.steps_toggle_button.hide()
        window.steps_container.setVisible(True)


def render_connection(window, *, service: dict, stopped: bool, online: list[dict], version: str, monotonic=None) -> None:
    connected_online = [] if stopped else online
    window.connected_eda_box.setProperty('empty', not bool(connected_online))
    polish_widget(window.connected_eda_box)
    if stopped:
        window.connected_eda_title.setText('本机服务已停止')
        window.connected_eda_tag.setText('已停止')
        window.connected_eda_tag.setObjectName('statusTagWarn')
        polish_widget(window.connected_eda_tag)
        window.connected_eda_detail.setText('点击下方「启动后台」恢复与 EDA 插件的连接。')
    elif connected_online:
        window.connected_eda_title.setText(f'已连接 {len(connected_online)} 个 EDA 实例')
        window.connected_eda_tag.setText('已就绪')
        window.connected_eda_tag.setObjectName('statusTagOk')
        polish_widget(window.connected_eda_tag)
        summary_lines = []
        for item in connected_online[:2]:
            inst_name = str(first(item, 'name', 'label', 'id', 'session'))
            target = ' / '.join(str(v) for v in (item.get('project_name'), first(item, 'document_name', default=None)) if v) or '尚未读取图纸'
            run_ver = str(first(item, 'runtime_version', 'version', default='—'))
            shell_ver = item.get('shell_version')
            ver_text = f'v{run_ver}（外壳 v{shell_ver}）' if shell_ver and shell_ver != run_ver else f'v{run_ver}'
            summary_lines.append(f'{inst_name}    插件 {ver_text}\n{target}')
        if len(connected_online) > 2:
            summary_lines.append(f'另有 {len(connected_online) - 2} 个已连接实例，可在「工作概览」查看全部。')
        window.connected_eda_detail.setText('\n\n'.join(summary_lines))
    else:
        window.connected_eda_title.setText('尚未检测到已连接的 EDA')
        window.connected_eda_tag.setText('待配对')
        window.connected_eda_tag.setObjectName('statusTagMuted')
        polish_widget(window.connected_eda_tag)
        window.connected_eda_detail.setText('按下方步骤连接，已配对的实例将自动重连。')
    apply_steps_visibility(window, bool(connected_online) or stopped)

    render_pairing(window, window.state.get('pairing') or {}, monotonic=monotonic)

    window.service_details.setText('启动和重启使用随附版本，保留本机数据与配对配置。')
    port = service.get('port', window.settings.port)
    window.service_state_value.setText('●  已停止' if stopped else f'●  运行中 · {duration(first(service, "uptime_seconds", "uptime", default=None))}')
    pid = first(service, 'pid')
    window.service_endpoint_value.setText(f'127.0.0.1:{port}' if stopped else f'127.0.0.1:{port}  ·  PID {pid}')
    window.service_version_value.setText(f'工作台 v{DESKTOP_VERSION}' if stopped else f'后台 v{version}  ·  工作台 v{DESKTOP_VERSION}')
    mismatch = not stopped and (window._backend_mismatch() or window.state.get('backend_legacy', False))
    window.version_align_tag.setText('已停止' if stopped else '需切换' if mismatch else '版本一致')
    window.version_align_tag.setObjectName('statusTagMuted' if stopped else 'statusTagWarn' if mismatch else 'statusTagOk')
    polish_widget(window.version_align_tag)
    window.backend_warning.setVisible(mismatch)
    if mismatch:
        window.backend_warning.setText(f'后台版本 v{version} 与工作台 v{DESKTOP_VERSION} 不匹配。请点击右上角「切换到当前版本并重启」。')

    updates = window.state.get('updates') or {}
    published = updates.get('published') or {}
    if updates.get('error'):
        window.update_details.setText(str(updates['error']))
    elif published.get('version'):
        pub_ver = str(published['version'])
        note = ' · 已同步' if online and all(
            str(first(s, 'runtime_version', 'version', default='')) == pub_ver
            and s.get('shell_version') == pub_ver and s.get('update_status') == 'current'
            and not s.get('update_error') for s in online) else ''
        window.update_details.setText(f'已发布插件 v{pub_ver}{note}')
    else:
        window.update_details.setText('暂无插件更新信息')
    window.open_distribution.setEnabled(bool((window.state.get('paths') or {}).get('dist_directory')))


def render_pairing(window, pairing: dict, *, monotonic=None) -> None:
    now_mono = monotonic or time.monotonic
    enabled = bool(pairing.get('enabled', False))
    code = str(pairing.get('code') or '') if enabled else ''
    try:
        remaining = float(pairing.get('expires_in', 0))
    except (ValueError, TypeError):
        remaining = 0
    window._pairing_code = code
    window._pairing_expired = False
    window._pairing_deadline = now_mono() + remaining if remaining else 0
    window.pair_code.setText(code or '······')
    window.pair_close_button.setEnabled(enabled and window.loaded and not window._busy & (PAIRING_ACTIONS | BACKEND_ACTIONS))
    update_pairing_clock(window, monotonic=now_mono)


def update_pairing_clock(window, *, monotonic=None) -> None:
    now_mono = monotonic or time.monotonic
    if not window._pairing_code:
        window.pair_countdown.setText('00:00' if window._pairing_expired else '--:--')
        window.pair_countdown.setProperty('expired', window._pairing_expired)
        polish_widget(window.pair_countdown)
        window.pair_countdown.setVisible(window._pairing_expired)
        window.pair_copy_button.setVisible(False)
        window.pair_copy_button.setEnabled(False)
        window.pair_close_button.setVisible(False)
        window.pair_code_box.setProperty('active', False)
        polish_widget(window.pair_code_box)
        window.pair_status_tag.setText('已过期' if window._pairing_expired else '待生成')
        window.pair_status_tag.setObjectName('statusTagWarn' if window._pairing_expired else 'statusTagMuted')
        polish_widget(window.pair_status_tag)
        window.pair_description.setText(
            '配对码已过期，请重新生成。' if window._pairing_expired else '开启后自动复制短码，请在本机 EDA 插件中使用。'
        )
        return
    remaining = max(0, math.ceil(window._pairing_deadline - now_mono())) if window._pairing_deadline else 0
    window.pair_countdown.setText(f'{remaining // 60:02d}:{remaining % 60:02d}')
    if remaining == 0:
        window._pairing_code = ''
        window._pairing_expired = True
        window.pair_code.setText('······')
        window.pair_close_button.setEnabled(False)
        update_pairing_clock(window, monotonic=now_mono)
    else:
        window.pair_countdown.setProperty('expired', False)
        polish_widget(window.pair_countdown)
        window.pair_countdown.setVisible(True)
        window.pair_copy_button.setVisible(True)
        window.pair_copy_button.setEnabled(True)
        window.pair_close_button.setVisible(True)
        window.pair_code_box.setProperty('active', True)
        polish_widget(window.pair_code_box)
        window.pair_status_tag.setText('有效中')
        window.pair_status_tag.setObjectName('statusTagOk')
        polish_widget(window.pair_status_tag)
        window.pair_description.setText('请在 EDA 插件的连接设置中粘贴短码并连接。')


def copy_pairing(window) -> None:
    if window._pairing_code:
        value = window._pairing_code if window.settings.port == 18767 else f'{window.settings.port}:{window._pairing_code}'
        QApplication.clipboard().setText(value)
        window._show_banner('配对短码已复制。请在 EDA 插件的连接设置中粘贴。')


def copy_endpoint(window) -> None:
    port = (window.state.get('service') or {}).get('port', window.settings.port)
    endpoint = f'127.0.0.1:{port}'
    QApplication.clipboard().setText(endpoint)
    window._show_banner(f'本机服务地址 {endpoint} 已复制到剪贴板。')


def open_distribution(window) -> None:
    path = (window.state.get('paths') or {}).get('dist_directory')
    if path and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        window._show_banner('无法打开插件安装包目录，请检查安装是否完整。', error=True)
