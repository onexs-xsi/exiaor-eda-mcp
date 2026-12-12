"""One update dialog for local bundles, the connected service and EDA sessions."""
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea

from . import __version__
from .desktop_dialog_widgets import divider, icon, label, message_text, page, panel, role
from .desktop_theme import rich_label
from .desktop_interaction import BACKEND_ACTIONS, conflicts
from .incident_diagnostics import diagnose
from .updates import version
from .usage_choice import NOTICE
from .usage_identity import display_code
from .usage_reporting import consent, identity, observe


# Each retry has one fixed target. In particular, it never invokes apply(), which
# can change from downloading to launching a newly discovered local executable.
_RETRIES = {
    'github.check': ('GitHub 版本检查失败', '重试检查'),
    'desktop.check_update': ('本机版本检查失败', '重查本机版本'),
    'update.status': ('插件状态查询失败', '重试查询'),
    'github.download': ('版本下载或校验失败', '重试下载'),
}
_UPDATING = BACKEND_ACTIONS.union(_RETRIES)


_PLUGIN_STATUS = {
    'current': '已同步', 'checking': '正在检查', 'waiting_for_idle': '等待空闲',
    'shell_pending': '等待外壳', 'shell_installing': '正在安装外壳', 'shell_upgrade_required': '需更新外壳',
    'failed_shell_release_blocked': '外壳升级失败，已暂停重试',
    'failed_release_blocked': '运行代码更新失败，已暂停重试',
    'switching': '正在切换', 'failed': '同步失败', 'newer_runtime': '运行版本较新',
    'invalid_runtime_metadata': '版本信息无效', 'version_conflict': '版本冲突',
}


def _plugin_details(sessions):
    if not sessions:
        return '等待 EDA 连接', '未连接', 'Muted'
    lines = []
    tone = 'Ok'
    for session in sessions:
        status = session.get('update_status')
        state = _PLUGIN_STATUS.get(status, '等待状态')
        error = session.get('update_error')
        if error and status is None:
            state = '同步异常'
        if error or status in ('failed', 'version_conflict', 'invalid_runtime_metadata',
                               'failed_release_blocked', 'failed_shell_release_blocked'):
            tone = 'Error'
        elif tone != 'Error' and status != 'current':
            tone = 'Warn'
        details = f"运行 {session.get('version') or '未知'}"
        if not status:
            details += f"  ·  外壳 {session.get('shell_version') or '未知'}"
        if len(sessions) > 1:
            details = (session.get('id') or '')[:8] + '  ' + details
        if len(sessions) > 1 or len(state) > 6:
            details += '  ·  ' + state
        if error:
            details += '\n' + str(error)
        lines.append(details)
    if tone == 'Error':
        state = '同步异常'
    elif len(sessions) > 1:
        state = '已同步' if tone == 'Ok' else '待同步'
    return '\n'.join(lines), state, tone


class UpdateCenter(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.owner = window
        self.setWindowTitle('更新中心')
        body = page(self, 854, 688)
        self._initial_layout = body
        body.addWidget(label('工作台与组件更新', 'dialogTitle'))
        components = panel(body)
        self.rows = {}
        self.badges = {}
        self.check = QPushButton('检查更新')
        self.switch = QPushButton('切换后台')
        self.sync = QPushButton('同步插件')
        self.upgrade = QPushButton('下载并校验')
        self.shell = {}
        self.sync_shell = QPushButton('同步外壳')
        self.sync_shell.clicked.connect(self._install_shell)
        self.update_all = QPushButton('一键更新')
        self.update_all.setObjectName('primary')
        self.update_all.setMinimumWidth(136)
        self.update_all.setAutoDefault(False)
        self.update_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_all.setToolTip('检查正式版、下载并验签、切换工作台和后台，空闲后同步插件外壳与运行代码。')
        self.update_all.clicked.connect(lambda: self.run('desktop.update_all'))
        self._poll = QTimer(self, interval=3000)
        self._poll.timeout.connect(self._poll_status)
        self._table = QGridLayout()
        self._table.setHorizontalSpacing(10)
        self._table.setVerticalSpacing(8)
        components.addLayout(self._table)
        self._items = []
        for key, symbol, action in (('GitHub 正式版', 'refresh', self.check), ('本机工作台', 'monitor', self.upgrade),
                                    ('运行中后台', 'pulse', self.switch), ('EDA 插件', 'grid', self.sync),
                                    ('插件外壳', 'chip', self.sync_shell)):
            action.setCursor(Qt.CursorShape.PointingHandCursor)
            action.setAutoDefault(False)
            action.setMinimumWidth(136)
            name = label(key, 'dialogName')
            value = self.rows[key] = label('正在检查…')
            badge = self.badges[key] = label('检查中', 'statusTagMuted', wrap=False)
            self._items.append((icon(symbol), name, value, badge, action, divider()))
        self._failures = {}
        self._download_version = None
        self.retry_buttons = {}
        self._failure_labels = {}
        for operation, (title, caption) in _RETRIES.items():
            row = QHBoxLayout()
            text = self._failure_labels[operation] = label('', 'dialogError')
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            button = self.retry_buttons[operation] = QPushButton(caption)
            button.setAutoDefault(False)
            button.setAccessibleName(title + '，' + caption)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, op=operation: self.retry(op))
            row.addWidget(text, 1)
            row.addWidget(button)
            components.addLayout(row)
            text.hide()
            button.hide()
        self._manual_failure = None
        self.hint = label()
        bottom = QHBoxLayout()
        bottom.addWidget(self.hint, 1)
        bottom.addWidget(self.update_all)
        components.addLayout(bottom)
        self.check.clicked.connect(self.refresh)
        self.switch.clicked.connect(lambda: self.run('backend.switch'))
        self.sync.clicked.connect(lambda: self.run('update.sync'))
        self.upgrade.clicked.connect(self.apply)
        self.sessions = []
        self.message = ''

        privacy = panel(body)
        privacy.addWidget(label('设备与使用统计', 'dialogHeading'))
        self._code_grid = QGridLayout()
        self._code_grid.setSpacing(8)
        self._code_grid.addWidget(label('设备代码', wrap=False), 0, 0)
        self.device_code = label('', 'dialogCode', wrap=False)
        self.device_code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                                 Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.copy = QPushButton('复制')
        self.copy.setAutoDefault(False)
        self.copy.setObjectName('dialogCopy')
        self.copy.setMinimumWidth(64)
        self.copy.setAccessibleName('复制设备代码')
        self.copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy.clicked.connect(self._copy_code)
        privacy.addLayout(self._code_grid)
        self._compact = None
        self._arrange()
        privacy.addWidget(divider())
        self.metrics = QCheckBox('授权设备识别与使用统计')
        self.metrics.clicked.connect(self.set_metrics)
        self._refresh_consent()
        privacy.addWidget(self.metrics)
        privacy.addWidget(label('取消勾选会停止上报并退出程序。', 'dialogName'))
        privacy.addWidget(label(NOTICE))
        source = QLabel()
        rich_label(source, '<a style="color:$accent" href="https://github.com/onexs-xsi/exiaor-eda-mcp">'
                           'AGPLv3 · 查看源代码</a>')
        source.setOpenExternalLinks(True)
        body.addWidget(source)
        body.addStretch()

    def _arrange(self):
        compact = self.width() < 605
        if compact == self._compact:
            return
        self._compact = compact
        grid = self._table
        while grid.count():
            grid.takeAt(0)
        grid.setColumnStretch(1, int(compact))
        grid.setColumnStretch(2, int(not compact))
        for index, (mark, name, value, badge, action, line) in enumerate(self._items):
            row = index * (3 if compact else 2)
            grid.addWidget(mark, row, 0)
            grid.addWidget(name, row, 1)
            if compact:
                grid.addWidget(action, row, 2)
                grid.addWidget(value, row + 1, 0, 1, 2)
                grid.addWidget(badge, row + 1, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                grid.addWidget(line, row + 2, 0, 1, 3)
            else:
                grid.addWidget(value, row, 2)
                grid.addWidget(badge, row, 3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                grid.addWidget(action, row, 4)
                grid.addWidget(line, row + 1, 0, 1, 5)

        code = self._code_grid
        code.removeWidget(self.device_code)
        code.removeWidget(self.copy)
        code.setColumnStretch(1, int(compact))
        code.setColumnStretch(3, int(not compact))
        if compact:
            code.addWidget(self.copy, 0, 1, Qt.AlignmentFlag.AlignRight)
            code.addWidget(self.device_code, 1, 0, 1, 2)
        else:
            code.addWidget(self.device_code, 0, 1)
            code.addWidget(self.copy, 0, 2)

    def _row(self, key, text, status, tone):
        self.rows[key].setText(message_text(text))
        badge = self.badges[key]
        badge.setText(status)
        role(badge, 'statusTag' + tone)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _refresh_consent(self):
        directory = self.owner.settings.directory
        enabled = bool(identity(directory))
        self.metrics.setChecked(enabled)
        code = display_code(directory) if enabled else ''
        self.device_code.setText(code or ('暂不可用' if enabled else '未授权'))
        self.copy.setEnabled(bool(code))

    def _copy_code(self):
        QApplication.clipboard().setText(self.device_code.text())
        self.copy.setText('已复制')
        QTimer.singleShot(1600, self, lambda: self.copy.setText('复制'))

    def set_metrics(self, enabled):
        path = self.owner.settings.directory
        try:
            consent(path, enabled)
            if enabled:
                observe(path, 'desktop')
            self.message = '使用统计已开启。' if enabled else '已撤回授权。'
            if not enabled:
                self.close()
                self.owner.close()
                return
        except (ValueError, OSError):
            self.message = '无法保存使用统计设置，请检查用户目录权限。'
        self._refresh_consent()
        self.render()

    def showEvent(self, event):
        super().showEvent(event)
        if self._initial_layout is not None:
            # Account for the actual font, wrapping and screen work area once.
            # Afterwards leave user resizing and unusually long errors scrollable.
            screen = self.screen().availableGeometry()
            height = self._initial_layout.totalHeightForWidth(self.width() - 12)
            self.resize(self.width(), min(screen.height() - 64, max(self.height(), height + 10)))
            self._initial_layout = None
        self._poll.start()

    def hideEvent(self, event):
        self._poll.stop()
        super().hideEvent(event)

    def _poll_status(self):
        w = self.owner
        if (w.loaded and not w._busy & _UPDATING and 'update.status' not in self._failures
                and not getattr(w, '_closed', False)):
            w._submit('update.status', {})

    def _shell_row(self, sessions):
        publication = self.shell.get('published') or {}
        target = publication.get('version')
        last = self.shell.get('last') or {}
        if self.shell.get('busy'):
            if last.get('state') in ('uncertain', 'rollback_failed') or self.shell.get('error'):
                return '安装结果待核对，已暂停重试', '需核对', 'Error', []
            return '等待安装、重连及版本核验', '同步中', 'Warn', []
        if not sessions:
            return '等待 EDA 连接', '未连接', 'Muted', []
        installed = '、'.join(dict.fromkeys(s.get('shell_version') or '未知' for s in sessions))
        if not target:
            return f'已安装 {installed}，未找到外壳包', '不可用', 'Muted', []
        text = f'已安装 {installed}  ·  目标 {target}'
        if all(s.get('shell_version') == target for s in sessions):
            return text, '版本一致', 'Ok', []
        if publication.get('sha256') in (self.shell.get('blocked') or {}):
            return text + '，此次安装失败已暂停', '安装失败', 'Error', []
        hosts = {h['instance_id'] for h in self.shell.get('hosts', []) if h.get('installer_protocol') == 1}
        try:
            outdated = [s for s in sessions if version(s.get('shell_version')) < version(target)]
        except ValueError:
            return text, '待核对', 'Warn', []
        if not outdated:
            return text, '版本较新', 'Muted', []
        ready = [s for s in outdated if s.get('instance_id') in hosts and s.get('id')
                 and publication.get('sha256') and not s.get('active_operations')
                 and s.get('update_status') not in ('switching', 'version_conflict', 'newer_runtime',
                                                    'failed_release_blocked', 'waiting_for_idle')]
        if not ready and not any(s.get('instance_id') in hosts for s in outdated):
            return text + '，请连接维护服务或手动导入 .eext', '待连接', 'Warn', []
        return text, '待同步' if ready else '等待空闲', 'Warn', ready

    def _install_shell(self):
        from PySide6.QtWidgets import QInputDialog
        ready = self._shell_row(self.sessions)[3]
        if not ready:
            return
        selected = ready[0]
        if len(ready) > 1:
            ids = [s['id'] for s in ready]
            sid, ok = QInputDialog.getItem(self, '同步外壳', '选择 EDA 实例', ids, 0, False)
            if not ok:
                return
            selected = ready[ids.index(sid)]
        package = self.shell['published']
        choice = QMessageBox.question(self, '同步外壳',
            f"将外壳从 {selected['shell_version']} 更新至 {package['version']}，插件会重新连接。请保存工程后继续。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if choice == QMessageBox.StandardButton.Yes:
            self.run('update.shell.apply', {'session': selected['id'], 'expected_sha256': package['sha256']})

    def run(self, operation, data=None):
        if operation == 'github.download':
            self._download_version = (data or {}).get('version')
        if self._manual_failure and self._manual_failure[0] == operation:
            self._manual_failure = None
        self.message = {'desktop.update_all': '正在检查正式版并校验更新，完成后将自动切换。请勿关闭工作台。',
                        'update.shell.apply': '正在提交外壳更新，请等待插件重连。',
                        'github.download': '正在下载并验证签名与文件摘要，请勿关闭工作台。',
                        'desktop.update': '正在等待新工作台启动和后台接管。',
                        'backend.switch': '正在切换后台…',
                        'update.sync': '等待插件空闲并核验实际运行版本。'}.get(operation, '正在检查…')
        self.owner._submit(operation, data or {})
        self.render()

    def failed(self, operation, message):
        issue = diagnose(operation, message)
        if issue.code != 'unknown':
            message = f'{issue.reason}{issue.action}（{message}）'
        first = not self._failures
        if operation in _RETRIES:
            self._failures[operation] = message or '请检查连接后再试。'
            if operation == 'update.status':
                self.sessions = []
                self.shell = {}
            self.message = ''
        elif operation in ('desktop.update', 'backend.switch', 'update.sync', 'update.shell.apply', 'desktop.update_all'):
            self._manual_failure = (operation, message + ' 请先核对当前版本和运行状态。此操作不会自动重试。')
            self.message = ''
        self.render()
        if first and self.isVisible() and operation in _RETRIES:
            scroll = self.findChild(QScrollArea, 'dialogScroll')
            if scroll and not scroll.verticalScrollBar().value():
                QTimer.singleShot(0, self, lambda: scroll.ensureWidgetVisible(self.retry_buttons[operation], 0, 12))

    def _can_retry(self, operation):
        w = self.owner
        if (operation not in self._failures or getattr(w, '_closed', False)
                or w._busy & _UPDATING or conflicts(operation, w._busy)):
            return False
        if operation == 'github.download':
            return bool(getattr(sys, 'frozen', False) and self._download_version
                        and self._download_version == w._github.get('version')
                        and w._github.get('available') and not w._available_update.get('available')
                        and not self._failures.keys() & {'github.check', 'desktop.check_update'})
        return operation != 'update.status' or w.loaded

    def retry(self, operation):
        if operation not in _RETRIES or not self._can_retry(operation):
            return
        data = {'version': self._download_version} if operation == 'github.download' else {}
        self.run(operation, data)

    def refresh(self):
        self.message = ''
        self.owner._check_update()
        self.owner._submit('github.check', {})
        if self.owner.loaded:
            self.owner._submit('update.status', {})
        self.render()

    def apply(self):
        local, remote = self.owner._available_update, self.owner._github
        if local.get('available'):
            self.run('desktop.update', local)
        elif remote.get('available'):
            self.run('github.download', {'version': remote['version']})

    def result(self, op, value):
        if op in _RETRIES and value.get('state') == 'unavailable':
            self.failed(op, value.get('message'))
            return
        self._failures.pop(op, None)
        if self._manual_failure and op == self._manual_failure[0]:
            self._manual_failure = None
        if op == 'update.shell.apply':
            self.shell = {**self.shell, 'busy': True, 'last': value}
            self.message = '正在安装，等待插件重连和核验。'
        if op in {'update.sync', 'update.status', 'desktop.update_all'}:
            self.shell = value.get('shell') or {}
            if self.shell and not self.shell.get('busy') and not self._manual_failure:
                if (self.shell.get('last') or {}).get('state') in ('rolled_back', 'failed'):
                    self.message = '上次安装未通过核验，请检查外壳状态和运行日志。'
                elif self.message.startswith(('正在安装', '正在核对', '工作台与后台已就绪')):
                    self.message = ''
            self.sessions = value.get('sessions', [])
            self._failures.pop('update.status', None)
        if op == 'github.download':
            self._download_version = None
            self.owner._check_update()
        if op == 'github.check' and value.get('version') != self._download_version:
            self._failures.pop('github.download', None)
        if op == 'desktop.check_update' and value.get('available'):
            self._failures.pop('github.download', None)
        if op in {'github.download', 'update.sync', 'backend.switch', 'desktop.update_all'}:
            self.message = value.get('message') or ('后台已切换，插件将在空闲时自动同步。' if op == 'backend.switch' else '')
        elif self.message == '正在检查…':
            self.message = ''
        self.render()

    def render(self):
        w = self.owner
        local, remote = w._available_update, w._github
        service = w.state.get('service', {})
        backend = service.get('version') if w.loaded else None
        busy = bool(w._busy & _UPDATING)
        self.check.setEnabled(not busy)
        try:
            older = version(backend) < version(__version__)
        except ValueError:
            older = False
        if 'github.check' in w._busy:
            self._row('GitHub 正式版', '正在获取版本信息…', '检查中', 'Muted')
        elif 'github.check' in self._failures or remote.get('state') == 'unavailable':
            self._row('GitHub 正式版', '请检查网络或稍后重试', '检查失败', 'Error')
        elif remote.get('version'):
            newer = remote.get('available')
            self._row('GitHub 正式版', 'v' + remote['version'], '有新版本' if newer else '已检查',
                      'Warn' if newer else 'Ok')
        else:
            self._row('GitHub 正式版', '等待检查', '尚未检查', 'Muted')

        if 'desktop.check_update' in self._failures:
            self._row('本机工作台', 'v' + __version__, '检查失败', 'Error')
        elif local.get('available'):
            self._row('本机工作台', f"v{__version__}  →  v{local['version']}", '可升级', 'Warn')
        else:
            self._row('本机工作台', 'v' + __version__, '运行中', 'Ok')
        if backend:
            self._row('运行中后台', 'v' + backend, '待切换' if older else '已连接', 'Warn' if older else 'Ok')
        else:
            self._row('运行中后台', '等待后台连接', '未连接', 'Muted')
        if 'update.status' in self._failures:
            self._row('EDA 插件', '等待重新查询' if w.loaded else '请先连接后台', '查询失败', 'Error')
        else:
            self._row('EDA 插件', *_plugin_details(self.sessions if w.loaded else []))
        shell_text, shell_state, tone, ready = self._shell_row(self.sessions if w.loaded else [])
        self._row('插件外壳', shell_text, shell_state, tone)
        busy = busy or bool(self.shell.get('busy')) or conflicts('desktop.update_all', w._busy)
        self.sync_shell.setEnabled(not busy and bool(ready))
        self.update_all.setEnabled(not busy)
        self.update_all.setText('更新中…' if 'desktop.update_all' in w._busy else '一键更新')
        self.switch.setEnabled(not busy and older)
        self.sync.setEnabled(not busy and bool(self.sessions) and w.loaded)
        self.upgrade.setText('升级工作台与后台' if local.get('available') else '下载并校验')
        self.upgrade.setEnabled(not busy and 'desktop.check_update' not in self._failures
                                and (bool(local.get('available')) or
                                     bool(remote.get('available') and getattr(sys, 'frozen', False)
                                          and 'github.check' not in self._failures)))
        for operation, button in self.retry_buttons.items():
            error = self._failures.get(operation)
            text = self._failure_labels[operation]
            button.setVisible(bool(error))
            text.setVisible(bool(error))
            if error:
                pending = operation in w._busy
                heading, _ = _RETRIES[operation]
                if operation == 'github.download' and self._download_version:
                    heading = f'v{self._download_version} 下载或校验失败'
                text.setText('正在重试…' if pending else message_text(f'{heading}。{error}'))
                button.setEnabled(self._can_retry(operation))
        hint = '请先保存工程。更新后，插件外壳与运行代码将在空闲时自动同步。'
        if not getattr(sys, 'frozen', False):
            hint = '从源码运行。请核对 GitHub 标签，更新源码并重新构建扩展。'
        role(self.hint, 'dialogError' if self._manual_failure else 'dialogNote')
        self.hint.setText(message_text(self._manual_failure[1] if self._manual_failure else self.message or hint))
