"""Read-only project inspection, independent of extension pairing."""
from datetime import datetime
from pathlib import Path
import re
from threading import Thread

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLineEdit, QPlainTextEdit,
)

from . import jlc_cli
from .desktop_dialog_widgets import label, page, panel, role
from .desktop_widgets import button
from .project_check import analyze_project, export_report, STATES
from .usage_reporting import identity


def _summary(data):
    rows = []
    for item in data['checks']:
        detail = str(item['expected'])
        if item['rule'] == '最少原理图页数':
            detail += f"　·　实际 {item['actual']} 页"
        elif not item['passed']:
            detail += f"　·　{item['actual']}"
        rows.append(f"{'✓' if item['passed'] else '×'}  {item['rule']}　{detail}")
    rows.extend(data['warnings'])
    for result in data['formats']:
        levels = {'info': '提示', 'error': '错误', 'warning': '警告'}
        rows.extend(f"{levels.get(p['severity'], p['severity'])}　{p['message']}" for p in result['problems'])
    for item in data['pages'][:100]:
        refs = '、'.join(c['ref'] or '未标注' for c in item['components'][:40])
        nets = '、'.join(item['net_labels'][:40])
        rows.append(f"\n{item['name']}　·　{item['file']}\n位号　{refs or '—'}\n网络标签　{nets or '—'}")
    rows.append('\n预览最多 100 页，每页各 40 项。导出报告可查看完整清单。')
    return '\n'.join(rows)


class ProjectCheckDialog(QDialog):
    completed = Signal(str, object, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle('EXIAOR EDA MCP · 工程检查')
        self.profile = parent.settings.directory
        self.grant = identity(self.profile)
        self.report = None
        self.completed.connect(self._finish)
        body = page(self, 780, 770)
        body.addWidget(label('工程检查', 'dialogTitle'))
        body.addWidget(label('只读检查，无需配对插件。网络标签不能证明引脚连通，请另行执行电气检查。'))
        local = panel(body)
        local.addWidget(label('本地工程  /  .eprj3', 'dialogHeading'))
        files = QHBoxLayout()
        self.source = QLineEdit()
        self.source.setPlaceholderText('选择 .eprj3 文件或输入工程目录')
        self.source.setClearButtonEnabled(True)
        files.addWidget(self.source, 1)
        self.browse = button('选择工程', self._browse)
        files.addWidget(self.browse)
        local.addLayout(files)
        criteria = QHBoxLayout()
        self.refs = QLineEdit()
        self.refs.setPlaceholderText('必需位号（可选）　TP1, TP2')
        self.nets = QLineEdit()
        self.nets.setPlaceholderText('网络标签（可选）　DEMO_SIGNAL')
        for title, field in (('位号', self.refs), ('网络标签', self.nets)):
            criteria.addWidget(label(title, wrap=False))
            field.setAccessibleName(title)
            field.setToolTip('多个名称用逗号分隔，区分大小写')
            criteria.addWidget(field)
        local.addLayout(criteria)
        actions = QHBoxLayout()
        self.validate = QCheckBox('同时用官方 CLI 校验文件格式')
        actions.addWidget(self.validate, 1)
        self.check = button('开始检查', self._check, primary=True)
        actions.addWidget(self.check)
        local.addLayout(actions)

        live = panel(body)
        live.addWidget(label('已打开的工程  /  官方 CLI', 'dialogHeading'))
        controls = QHBoxLayout()
        self.refresh = button('查询会话', lambda: self._run('list', jlc_cli.list_sessions))
        self.sessions = QComboBox()
        self.sessions.setStyleSheet('QComboBox::drop-down { border: none; width: 24px; }')
        self.sessions.setMinimumContentsLength(8)
        self.sessions.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sessions.setPlaceholderText('选择要读取的会话')
        self.sessions.setAccessibleName('官方 CLI 会话')
        self.inspect = button('查看图页', self._inspect)
        self.inspect.setEnabled(False)
        self.sessions.currentIndexChanged.connect(self._select)
        controls.addWidget(self.refresh)
        controls.addWidget(self.sessions, 1)
        controls.addWidget(self.inspect)
        live.addLayout(controls)
        self.status = label('选择本地工程开始检查，或查询官方 CLI 会话。')
        body.addWidget(self.status)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText('检查结果与图页清单')
        self.preview.setMinimumHeight(138)
        body.addWidget(self.preview, 1)
        footer = QHBoxLayout()
        self.export = button('导出 HTML 和 JSON', self._save)
        self.export.setEnabled(False)
        footer.addWidget(self.export)
        footer.addStretch()
        footer.addWidget(button('关闭', self.reject))
        body.addLayout(footer)
        self.inputs = (self.source, self.browse, self.validate, self.check, self.refs, self.nets,
                       self.sessions, self.refresh, self.inspect)
        for field in (self.source, self.refs, self.nets):
            field.textChanged.connect(self._reset)
        self.validate.toggled.connect(self._reset)
        self.check.setDefault(True)
        for action in self.findChildren(type(self.check)):
            action.setAutoDefault(False)

    def _select(self):
        self.inspect.setEnabled(bool(self.sessions.currentData()))
        self._reset()

    def _reset(self):
        self.report = None
        self.export.setEnabled(False)
        self.preview.clear()
        self._message('选择本地工程开始检查，或查询官方 CLI 会话。')

    def _message(self, text, style='dialogNote'):
        role(self.status, style)
        self.status.setText(text)

    def _browse(self):
        name, _ = QFileDialog.getOpenFileName(self, '选择本地工程', '', '嘉立创 EDA 工程 (*.eprj3)')
        if name:
            self.source.setText(name)

    def _check(self):
        def terms(field):
            return [x.strip() for x in re.split('[,，]', field.text()) if x.strip()]
        if not self.source.text().strip():
            self._message('请先选择 .eprj3 文件或填写工程目录。', 'dialogError')
            return
        self._run('local', analyze_project, self.source.text().strip(), validate=self.validate.isChecked(),
                  required_refs=terms(self.refs), required_nets=terms(self.nets))

    def _inspect(self):
        self._run('live', jlc_cli.inspect_session, self.sessions.currentData())

    def _run(self, mode, function, *args, **kwargs):
        if not self.grant or identity(self.profile) != self.grant:
            self.reject()
            return
        if mode == 'list':
            self.sessions.clear()
        self._reset()
        for control in self.inputs:
            control.setEnabled(False)
        self._message('正在读取，请稍候…')

        def worker():
            try:
                data = function(*args, **kwargs)
                error = ''
            except Exception as exc:
                data, error = None, str(exc) or type(exc).__name__
            try:
                self.completed.emit(mode, data, error)
            except RuntimeError:
                pass  # The dialog was closed during a read.

        Thread(target=worker, daemon=True).start()

    @Slot(str, object, str)
    def _finish(self, mode, data, error):
        if not self.grant or identity(self.profile) != self.grant:
            self.reject()
            return
        for control in self.inputs:
            control.setEnabled(True)
        self.inspect.setEnabled(bool(self.sessions.currentData()))
        if error:
            self._message(f'{error}　请确认输入后重试。', 'dialogError')
            return
        if mode == 'list':
            for item in data['sessions']:
                if item['status'] == 'alive':
                    self.sessions.addItem(f"{item['title'] or '未命名'} · {item['session_id']}", item['session_id'])
            self.sessions.setCurrentIndex(-1)
            self._message(f"官方 CLI {data['version']}　·　{self.sessions.count()} 个会话　·　" +
                          ('选择会话后查看图页。' if self.sessions.count() else '请在 EDA 中打开工程后重新查询。'))
        elif mode == 'live':
            name = (data['project'] or {}).get('name') or '无活动工程'
            self._message(f"{name}　·　{len(data['schematics'])} 张原理图", 'dialogActive')
            lines = [f"会话　{data['session_id']}"]
            for sch in data['schematics']:
                lines.append(f"\n{sch['name']}　·　{sch['id']}")
                lines.extend(f"　{p['name']}　·　{p['id']}" for p in sch['pages'])
            self.preview.setPlainText('\n'.join(lines))
        else:
            self.report = data
            counts = data['counts']
            self._message(f"{STATES[data['state']]}　·　{data['project']}　·　{counts['pages']} 页　"
                          f"{counts['components']} 个器件　{counts['wires']} 条导线",
                          'dialogActive' if data['state'] == 'passed' else 'dialogError')
            self.preview.setPlainText(_summary(data))
            self.export.setEnabled(True)

    def _save(self):
        root = QFileDialog.getExistingDirectory(self, '选择存放报告的上级目录')
        if root and self.report and self.grant and identity(self.profile) == self.grant:
            target = Path(root) / datetime.now().strftime('EXIAOR-%Y%m%d-%H%M%S-%f')
            try:
                export_report(self.report, target)
            except (OSError, ValueError) as exc:
                self._message(f'导出失败，可重新选择目录。{exc}', 'dialogError')
            else:
                self._message(f'报告已保存至 {target}', 'dialogActive')
