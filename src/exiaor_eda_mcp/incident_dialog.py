"""Review user-provided text, screenshots and incident fields before submission."""
from __future__ import annotations

import json
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout,
    QHBoxLayout, QListWidget, QMessageBox, QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget,
)

from . import incident_reporting as reports
from .desktop_chrome import ModePicker
from .desktop_dialog_widgets import divider, icon, label, page, panel, role
from .desktop_widgets import button, rows
from .incident_editor import IncidentEditor
from .incident_hooks import classify


_ACTIONS = {
    'unknown': '未确定', 'launch': '启动程序', 'connect': '连接', 'refresh': '刷新', 'open': '打开',
    'read': '读取', 'write': '写入', 'check': '检查', 'export': '导出', 'execute': '执行任务',
    'download': '下载', 'verify': '校验', 'install': '安装', 'sync': '同步', 'switch': '切换',
    'configure': '修改配置', 'search': '搜索', 'render': '渲染', 'close': '关闭',
}
_FIELDS = {
    'component': ('相关组件', {'desktop': '工作台', 'backend': '后台', 'mcp': 'MCP', 'plugin': 'EDA 插件', 'updater': '更新程序'}),
    'area': ('使用场景', {
        'overview': '工作概览', 'startup': '启动', 'documents': '工程与图纸', 'tasks': '协作与任务',
        'connection': '连接设置', 'logs': '运行日志', 'settings': '配置', 'board': '绘板实验',
        'update': '版本升级', 'pairing': '配对', 'schematic': '原理图', 'pcb': 'PCB', 'library': '器件库',
        'automation': '自动化', 'transport': '通信', 'storage': '存储', 'other': '其他',
    }),
    'operation': ('出错时的操作', _ACTIONS),
    'kind': ('问题类型', {
        'unexpected': '结果异常', 'failure': '操作失败', 'timeout': '超时', 'crash': '崩溃',
        'performance': '性能下降', 'suggestion': '改进建议',
    }),
    'impact': ('影响程度', {'normal': '影响使用', 'minor': '轻微影响', 'blocker': '无法继续'}),
    'frequency': ('出现频率', {'once': '仅一次', 'sometimes': '偶尔出现', 'always': '每次都出现'}),
    'code': ('错误类别', {
        'unknown': '不确定', 'timeout': '请求超时', 'network': '网络异常', 'permission': '权限不足',
        'missing': '缺少资源', 'invalid': '输入无效', 'conflict': '发生冲突', 'busy': '忙碌或占用',
        'cancelled': '已取消', 'dependency': '依赖异常', 'unavailable': '服务不可用', 'protocol': '协议异常',
        'integrity': '完整性校验失败', 'memory': '内存不足', 'internal': '内部错误',
    }),
}
_STATES = {
    'idle': '暂无发送记录', 'pending': '已加入本机队列，等待发送', 'sent': '服务器已接收',
    'rejected': '服务器未接收，请检查反馈内容', 'disabled': '当前环境禁止联网发送',
}
_PRIVACY = ('报告发送至 onexs.xyz，设备摘要可关联安装与升级统计。服务器保留 90 天，待发报告在本机最多保留 7 天。'
            '自动报告不含日志或图文。')
_SCREENSHOTS = '截图不会自动脱敏，请先遮盖账号、密钥和工程信息。'


def _button(text, callback, name=''):
    item = button(text, callback, name=name)
    item.setDefault(False)
    item.setAutoDefault(False)
    return item


def _picker(title, choices):
    picker = ModePicker()
    picker.setAccessibleName(title)
    picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    for key, caption in choices.items():
        picker.addItem(caption, key)
    return picker


def _surface(layout=None):
    widget = QWidget()
    inner = QVBoxLayout(widget)
    inner.setContentsMargins(0, 0, 0, 0)
    inner.setSpacing(12)
    if layout is not None:
        layout.addWidget(widget)
    return widget, inner


def _fields_json(payload):
    fields = {key: value for key, value in payload.items() if key not in {'content', 'diagnostic'}}
    prefix = '本次报错日志\n' + payload['diagnostic'] + '\n\n报告字段\n' if 'diagnostic' in payload else ''
    return prefix + json.dumps(fields, indent=2, ensure_ascii=False)


def _environment(state):
    online = [item for item in rows(state.get('sessions')) if item.get('connected', True)]
    context = {'connected': bool(online)}
    if len(online) == 1:
        instance = online[0]
        for name, value in (('runtime', instance.get('runtime_version') or instance.get('version')),
                            ('shell', instance.get('shell_version'))):
            if isinstance(value, str) and re.fullmatch(r'[0-9]{1,6}(\.[0-9]{1,6}){2}', value):
                context[name] = value
    return context


class IncidentDialog(QDialog):
    def __init__(self, window, *, operation=None, event=None):
        super().__init__(window)
        self.setObjectName('incidentDialog')
        self.setWindowTitle('问题反馈 · EXIAOR EDA')
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.directory = window.settings.directory
        self.event = event
        self.context = _environment(window.state) if window.loaded else {}
        self.payload = None
        self.report_id = ''
        self._steps = []
        self._view = ''
        self._compact = None

        body = page(self, 900, 700)
        heading = QHBoxLayout()
        self.heading = label('问题反馈', 'dialogTitle')
        heading.addWidget(self.heading, 1)
        self.manage = _button('发送管理', self._management, 'incidentLink')
        heading.addWidget(self.manage)
        body.addLayout(heading)
        self.edit_screen, edit = _surface(body)
        self.preview_screen, preview = _surface(body)
        self.manage_screen, manage = _surface(body)
        self._build_form(edit, operation)
        self._build_preview(preview)
        self._build_management(manage)
        self._build_footer()
        self.confirm_delay = QTimer(self)
        self.confirm_delay.setSingleShot(True)
        self.confirm_delay.timeout.connect(self._allow_confirmation)
        self.poll = QTimer(self)
        self.poll.setInterval(2000)
        self.poll.timeout.connect(self._sync)
        self._form()
        self._arrange()

    def _build_form(self, body, operation):
        description = panel(body)
        title = QHBoxLayout()
        title.addWidget(label('问题描述', 'dialogHeading'), 1)
        title.addWidget(label('Ctrl+V 粘贴截图', 'dialogTip', wrap=False))
        description.addLayout(title)
        self.editor = IncidentEditor()
        self.editor.edit.setMinimumHeight(205)
        description.addWidget(self.editor, 1)
        description.addWidget(label('确认后才会发送你提供的文字和图片。' + _SCREENSHOTS, 'dialogTip'))

        context = QFrame()
        context.setObjectName('incidentContext')
        header = QHBoxLayout(context)
        header.setContentsMargins(14, 10, 14, 10)
        header.addWidget(icon('pulse'))
        self.summary = label('', 'incidentSummary')
        header.addWidget(self.summary, 1)
        self.details_toggle = _button('补充分类与复现步骤', self._toggle_details, 'incidentLink')
        self.details_toggle.setCheckable(True)
        header.addWidget(self.details_toggle)
        body.addWidget(context)
        self.details_screen, sections = _surface(body)
        self.details_screen.hide()
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(14)
        sections.addLayout(self.columns)
        self._build_fields(operation)
        self._build_steps()
        self.log_bar = QFrame()
        self.log_bar.setObjectName('incidentLog')
        log_options = QHBoxLayout(self.log_bar)
        log_options.setContentsMargins(14, 10, 14, 10)
        log_options.addWidget(icon('logs'))
        self.log_hint = label('', 'incidentLogHint')
        log_options.addWidget(self.log_hint, 1)
        self.include_log = QCheckBox('附带本次报错日志')
        log_options.addWidget(self.include_log)
        body.addWidget(self.log_bar)
        self._reset_log_bar()
        body.addWidget(label('手动反馈不会开启自动上报。' + _PRIVACY, 'dialogTip'))

    def _reset_log_bar(self):
        available = bool(self.event)
        self.log_bar.setEnabled(available)
        self.include_log.setChecked(available)
        self.log_hint.setText('含组件版本、复现参考和失败阶段。发送前请核对脱敏内容。'
                              if available else '未关联报错。可在运行日志中选中失败记录后反馈。')

    def _build_fields(self, operation):
        details = panel(self.columns)
        details.addWidget(label('问题信息', 'dialogHeading'), 0, Qt.AlignmentFlag.AlignTop)
        tip = ('已根据出错时的操作预选类别，请核对。' if operation is not None else '不确定时可保留默认选项。')
        details.addWidget(label(tip, 'dialogTip'))
        self.fields = {}
        grid = QGridLayout()
        grid.setSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        for index, (key, (title, choices)) in enumerate(_FIELDS.items()):
            widget, field = _surface()
            field.setSpacing(4)
            self.fields[key] = _picker(title, choices)
            caption = label(title, 'incidentField')
            caption.setBuddy(self.fields[key])
            field.addWidget(caption)
            field.addWidget(self.fields[key])
            grid.addWidget(widget, index // 2, index % 2, 1, 2 if key == 'code' else 1)
        details.addLayout(grid, 1)
        if operation is not None:
            component, area, action = classify(operation, 'desktop') if operation else ('desktop', 'other', 'unknown')
            selection = dict(component=component, area=area, operation=action, kind='failure')
        else:
            area = {0: 'overview', 1: 'documents', 2: 'tasks', 3: 'connection', 4: 'logs', 5: 'settings'}
            selection = {'area': area.get(self.parentWidget().pages.currentIndex(), 'other')}
        if self.event:
            issue = self.event['issue']
            selection.update(component=issue.component, code=issue.code,
                             kind='timeout' if issue.code == 'timeout' else 'failure')
        for name, value in selection.items():
            picker = self.fields[name]
            picker.setCurrentIndex(max(0, picker.findData(value)))
        for name in ('component', 'area', 'operation', 'kind'):
            self.fields[name].currentIndexChanged.connect(self._update_summary)
        self._update_summary()

    def _build_steps(self):
        steps = panel(self.columns)
        self.columns.setStretch(0, 6)
        self.columns.setStretch(1, 5)
        title = QHBoxLayout()
        title.addWidget(label('复现步骤', 'dialogHeading'), 1)
        self.step_count = label('0 / 8', 'statusTagMuted', wrap=False)
        title.addWidget(self.step_count)
        steps.addLayout(title)
        steps.addWidget(label('可选。按操作先后添加，最多 8 步。', 'dialogTip'))
        toolbar = QHBoxLayout()
        self.step_action = _picker('复现操作', {k: v for k, v in _ACTIONS.items() if k != 'unknown'})
        toolbar.addWidget(self.step_action, 1)
        self.add_step = _button('添加步骤', self._add)
        toolbar.addWidget(self.add_step)
        steps.addLayout(toolbar)
        self.step_list = QListWidget()
        self.step_list.setObjectName('incidentSteps')
        self.step_list.setAccessibleName('已添加的复现步骤')
        self.step_list.setMinimumHeight(120)
        self.step_list.currentRowChanged.connect(self._update_steps)
        self.empty_steps = label('尚未添加步骤', 'dialogTip')
        self.empty_steps.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_steps.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        QVBoxLayout(self.step_list.viewport()).addWidget(self.empty_steps)
        steps.addWidget(self.step_list, 1)
        actions = QHBoxLayout()
        self.up = _button('上移', lambda: self._move(-1), 'incidentLink')
        self.down = _button('下移', lambda: self._move(1), 'incidentLink')
        self.remove = _button('移除', self._remove, 'incidentLink')
        actions.addWidget(self.up)
        actions.addWidget(self.down)
        actions.addStretch()
        actions.addWidget(self.remove)
        steps.addLayout(actions)
        self._update_steps()

    def _update_summary(self):
        self.summary.setText(' · '.join(self.fields[name].currentText()
                                        for name in ('component', 'area', 'operation', 'kind')
                                        if self.fields[name].currentData() != 'unknown'))

    def _toggle_details(self, expanded):
        self.details_screen.setVisible(expanded)
        self.details_toggle.setText('收起分类与复现步骤' if expanded else '补充分类与复现步骤')
        if expanded:
            QTimer.singleShot(0, self, self._scroll_to_details)
        else:
            self.findChild(QScrollArea, 'dialogScroll').verticalScrollBar().setValue(0)

    def _scroll_to_details(self):
        if self.details_screen.isVisible():
            scroll = self.findChild(QScrollArea, 'dialogScroll')
            header = self.details_toggle.parentWidget()
            scroll.verticalScrollBar().setValue(header.mapTo(scroll.widget(), header.rect().topLeft()).y())

    def _build_preview(self, body):
        self.review_notice = label()
        body.addWidget(self.review_notice)
        self.review_columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.review_columns.setSpacing(14)
        body.addLayout(self.review_columns, 1)
        content = panel(self.review_columns)
        self.content_panel = content.parentWidget()
        content.addWidget(label('反馈正文', 'dialogHeading'))
        self.content_preview = IncidentEditor(read_only=True)
        self.content_preview.edit.setMinimumHeight(205)
        content.addWidget(self.content_preview, 1)
        details = panel(self.review_columns)
        self.review_columns.setStretch(0, 3)
        self.review_columns.setStretch(1, 2)
        details.addWidget(label('报告字段', 'dialogHeading'))
        self.preview = QPlainTextEdit()
        self.preview.setObjectName('incidentPayload')
        self.preview.setAccessibleName('报告字段与所附报错日志')
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(205)
        details.addWidget(self.preview, 1)
        body.addWidget(label('确认发送后，若网络不可用，报告会留在本机等待重试。' + _PRIVACY, 'dialogTip'))

    def _build_management(self, body):
        queue = panel(body)
        line = QHBoxLayout()
        line.addWidget(label('发送记录', 'dialogHeading'), 1)
        self.pending = label('', 'statusTagMuted', wrap=False)
        line.addWidget(self.pending)
        queue.addLayout(line)
        self.delivery = label('', 'dialogNote')
        queue.addWidget(self.delivery)
        self.receipt = label('', 'dialogCode')
        self.receipt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        queue.addWidget(self.receipt)
        actions = QHBoxLayout()
        self.copy = _button('复制编号', self._copy, 'incidentLink')
        self.retry = _button('重试', self._retry, 'incidentLink')
        self.clear = _button('清空待发', self._clear, 'incidentLink')
        actions.addWidget(self.copy)
        actions.addStretch()
        actions.addWidget(self.retry)
        actions.addWidget(self.clear)
        queue.addLayout(actions)
        auto = panel(body)
        auto.addWidget(label('自动错误报告', 'dialogHeading'))
        auto.addWidget(label('默认关闭。启用后，发生错误时自动发送设备摘要、版本与运行环境、组件与操作类别、'
                             '错误类型、影响程度、频率、连接状态及耗时区间。报告可能包含产品模块名和行号。'))
        auto.addWidget(label('自动报告不含手动反馈中的文字和截图。' + _PRIVACY, 'dialogTip'))
        auto.addWidget(divider())
        self.auto = QCheckBox('我同意自动发送脱敏错误报告')
        self.auto.clicked.connect(self._consent)
        auto.addWidget(self.auto)
        auto.addWidget(label('关闭将清除尚未发送的自动报告。手动确认的报告会继续重试，可单独清空待发记录。', 'dialogTip'))
        body.addStretch()

    def _build_footer(self):
        footer = QFrame()
        footer.setObjectName('incidentFooter')
        outer = QVBoxLayout(footer)
        outer.setContentsMargins(20, 12, 20, 12)
        self.message = label('', 'dialogError')
        outer.addWidget(self.message)
        row = QHBoxLayout()
        self.back = _button('取消', self._back)
        self.primary = _button('预览本次报告', self._next, 'primary')
        row.addStretch()
        row.addWidget(self.back)
        row.addWidget(self.primary)
        outer.addLayout(row)
        self.layout().addWidget(footer)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'review_columns'):
            self._arrange()

    def _arrange(self):
        compact = self.width() < 715
        if self._compact == compact:
            return
        self._compact = compact
        direction = QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        self.columns.setDirection(direction)
        self.review_columns.setDirection(direction)

    def _add(self):
        if len(self._steps) < 8:
            self._steps.append(self.step_action.currentData())
            self._redraw(len(self._steps) - 1)

    def _move(self, delta):
        index = self.step_list.currentRow()
        if index >= 0 and 0 <= index + delta < len(self._steps):
            self._steps.insert(index + delta, self._steps.pop(index))
            self._redraw(index + delta)

    def _remove(self):
        index = self.step_list.currentRow()
        if index >= 0:
            self._steps.pop(index)
            self._redraw(min(index, len(self._steps) - 1))

    def _redraw(self, selected):
        self.step_list.clear()
        self.step_list.addItems([f'{i:02d}     {_ACTIONS[action]}' for i, action in enumerate(self._steps, 1)])
        self.step_list.setCurrentRow(selected)
        self._update_steps()

    def _update_steps(self):
        index = self.step_list.currentRow()
        count = len(self._steps)
        self.step_count.setText(f'{count} / 8')
        self.empty_steps.setVisible(not count)
        self.up.setEnabled(index > 0)
        self.down.setEnabled(0 <= index < count - 1)
        self.remove.setEnabled(index >= 0)
        self.add_step.setEnabled(count < 8)

    def _notice(self, text='', error=False):
        role(self.message, 'dialogError' if error else 'dialogActive')
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def _show(self, view, title, left, right):
        self._view = view
        self.confirm_delay.stop()
        self._notice()
        self.heading.setText(title)
        self.manage.setVisible(view == 'form')
        self.edit_screen.setVisible(view == 'form')
        self.preview_screen.setVisible(view == 'preview')
        self.manage_screen.setVisible(view == 'management')
        self.back.setText(left)
        self.primary.setText(right)
        self.primary.setEnabled(True)
        self.findChild(QScrollArea, 'dialogScroll').verticalScrollBar().setValue(0)
        self._sync()

    def _clear_preview(self):
        self.payload = None
        self.preview.clear()
        self.content_preview.set_content([])

    def _form(self):
        self._clear_preview()
        self._show('form', '问题反馈', '取消', '预览本次报告')
        self.editor.edit.setFocus()

    def _management(self):
        self._show('management', '发送管理', '填写反馈', '完成')

    def _back(self):
        if self._view == 'form':
            self.reject()
        else:
            self._form()

    def _review(self):
        data = {name: field.currentData() for name, field in self.fields.items()}
        try:
            draft = self.editor.content()
            diagnostic = None
            if self.include_log.isChecked() and self.event:
                from .incident_diagnostics import render_log
                diagnostic = render_log(self.directory, self.event)
            payload = reports.preview(self.directory, **data, steps=list(self._steps), content=draft,
                                      diagnostic=diagnostic, **self.context)
            content = payload.get('content', [])
            self.content_preview.set_content(content)
        except ValueError as error:
            self._notice(str(error), True)
            return
        except OSError:
            self._notice('无法生成预览。请检查使用统计授权和数据目录权限。', True)
            return
        self.payload = payload
        self.content_panel.setVisible(bool(content))
        notice = '请核对正文和报告字段。' if content else '请核对本次发送的全部报告字段。'
        if diagnostic:
            notice = '已附带本次报错日志，请核对。返回修改可取消附带。'
        if content != draft:
            notice += '已在本机遮盖部分敏感文字。'
        if any('image' in part for part in content):
            notice += _SCREENSHOTS
        self.review_notice.setText(notice)
        self.preview.setPlainText(_fields_json(payload))
        self._show('preview', '发送前预览', '返回修改', '确认发送本次报告')
        # The second press of a double-click on Preview must not send a report.
        self.primary.setEnabled(False)
        self.confirm_delay.start(QApplication.doubleClickInterval())

    def _next(self):
        if self._view == 'management':
            self.accept()
        elif self._view == 'form':
            self._review()
        elif self.payload is not None:
            self.primary.setEnabled(False)
            try:
                if (self.preview.toPlainText() != _fields_json(self.payload)
                        or self.content_preview.content() != self.payload.get('content', [])):
                    self._notice('预览内容已变化，请返回修改后重新预览。', True)
                    return
                self.report_id = reports.submit(self.directory, self.payload)
            except (ValueError, OSError):
                self._notice('未能加入待发队列。请检查授权、待发数量和存储空间，返回修改后重新预览。', True)
                return
            self._clear_preview()
            self.editor.set_content([])
            self.event = None
            self._reset_log_bar()
            self.details_toggle.setChecked(False)
            self._toggle_details(False)
            self._steps.clear()
            self._redraw(-1)
            for field in self.fields.values():
                field.setCurrentIndex(0)
            self._management()

    def _allow_confirmation(self):
        if self._view == 'preview':
            self.primary.setEnabled(True)

    def _sync(self):
        try:
            state = reports.status(self.directory, report_id=self.report_id)
        except (ValueError, OSError):
            self._notice('无法读取本机发送记录，请检查数据目录权限。', True)
            return
        pending = state['pending']
        if pending and state['last_state'] != 'disabled':
            self.poll.start()
        else:
            self.poll.stop()
        self.manage.setText(f'发送管理 · {pending} 条待发' if pending else '发送管理')
        self.pending.setText(f'{pending} 条待发')
        role(self.pending, 'statusTagWarn' if pending else 'statusTagMuted')
        self.auto.setChecked(state['auto'])
        self.retry.setEnabled(bool(pending))
        self.clear.setEnabled(bool(pending))
        self.receipt.setText(state['last_id'])
        self.receipt.setVisible(bool(self.receipt.text()))
        self.copy.setEnabled(bool(self.receipt.text()))
        current = self.report_id and self.report_id == state['last_id']
        sent = state['last_state'] == 'sent' and (current or not self.report_id)
        self.copy.setText('复制回执' if sent else '复制编号')
        role(self.delivery, 'dialogActive' if sent else 'dialogNote')
        if self.report_id and not current:
            message = '暂时无法读取本次反馈的发送状态。'
        else:
            message = _STATES.get(state['last_state'], '状态未知')
            if self.receipt.text():
                message = ('本次反馈 · ' if current else '最近报告 · ') + message
        self.delivery.setText(message)

    def _copy(self):
        if self.receipt.text():
            QApplication.clipboard().setText(self.receipt.text())
            self._notice('报告编号已复制。')

    def _consent(self, enabled):
        try:
            reports.set_auto(self.directory, enabled)
        except (ValueError, OSError):
            self.auto.setChecked(not enabled)
            self._notice('无法保存自动上报授权，请检查本机权限。', True)
        else:
            self._notice('自动错误报告已开启。' if enabled else '已关闭自动错误报告。')
        self._sync()

    def _retry(self):
        try:
            reports.retry(self.directory, force=True)
            disabled = reports.status(self.directory)['last_state'] == 'disabled'
        except (ValueError, OSError):
            self._notice('无法重试，请检查网络和本机权限。', True)
        else:
            self._notice('当前环境禁止发送。' if disabled else '已请求重试，请查看发送状态。')
        self._sync()

    def _clear(self):
        prompt = QMessageBox(self)
        prompt.setWindowTitle('清空待发报告')
        prompt.setText('清除尚未发送的手动反馈和自动报告？')
        prompt.setInformativeText('清除后无法恢复。已经发送的报告不受影响。')
        yes = prompt.addButton('清空待发', QMessageBox.ButtonRole.DestructiveRole)
        cancel = prompt.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(cancel)
        prompt.exec()
        if prompt.clickedButton() != yes:
            return
        try:
            reports.clear(self.directory)
        except (ValueError, OSError):
            self._notice('清空失败，请检查数据目录权限。', True)
        else:
            self.report_id = ''
            self._notice('待发报告已清空。')
        self._sync()
