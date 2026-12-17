"""Read-only project inspection, independent of extension pairing."""
from datetime import datetime
from pathlib import Path
import re
from threading import Event, Thread

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLineEdit, QPlainTextEdit,
)

from . import jlc_cli
from .desktop_dialog_widgets import label, page, panel, role
from .desktop_widgets import button
from .project_check import analyze_project, coverage_text, export_report, STATES
from .local_project_access import NOTICE, run_native
from .jlc_review import FORMATS, review_project
from .usage_reporting import identity


def _summary(data):
    rows = [coverage_text(data)]
    if data.get('review'):
        rows.append(f"已核对位号、引脚和导线，已关闭隐藏窗口。共导出 {len(data['exports'])} 个原生文件。")
        rows.append('网表只含转入 PCB 的器件，工程标识属于副本。')
        rows.extend(f"{x['file']}　{x['bytes']} 字节" for x in data['exports'])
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
    progress = Signal(int, int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle('EXIAOR EDA MCP · 工程检查')
        self.profile = parent.settings.directory
        self.settings = parent.settings
        self.grant = identity(self.profile)
        self.report = None
        self.completed.connect(self._finish)
        self.cancel = Event()
        self.finished.connect(lambda _, event=self.cancel: event.set())
        self.progress.connect(self._progress)
        body = page(self, 780, 770)
        body.addWidget(label('工程检查', 'dialogTitle'))
        body.addWidget(label('只读检查已保存的工程。网络标签不能证明引脚连通，请另行执行电气检查。'))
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
        self.cancel_check = button('取消校验', self._cancel)
        self.cancel_check.hide()
        actions.addWidget(self.cancel_check)
        self.check = button('开始检查', self._check, primary=True)
        actions.addWidget(self.check)
        local.addLayout(actions)
        review = QHBoxLayout()
        self.hidden_review = QCheckBox('打开本地副本复核（可能切换到半离线）')
        self.hidden_review.setToolTip(NOTICE + '在官方隐藏窗口中逐页检查临时副本，最多 16 页。勾选导出项后选择输出位置。')
        review.addWidget(self.hidden_review)
        self.formats = {}
        for key, title in zip(FORMATS, ('PDF', 'SVG', 'PNG', 'BOM', '网表')):
            option = QCheckBox(title)
            option.setEnabled(False)
            option.toggled.connect(self._reset)
            self.formats[key] = option
            review.addWidget(option)
        review.addStretch()
        self.hidden_review.toggled.connect(self._review_options)
        self.source.textChanged.connect(lambda _: self.hidden_review.setChecked(False))
        local.addLayout(review)

        live = panel(body)
        live.addWidget(label('已打开的工程  /  官方 CLI', 'dialogHeading'))
        controls = QHBoxLayout()
        self.refresh = button('诊断并查询会话', lambda: self._run('list', jlc_cli.session_report))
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
        self.health = label('按窗口 ID 选择需要检查的工程。', 'dialogTip')
        live.addWidget(self.health)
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
                       self.sessions, self.refresh, self.inspect, self.hidden_review, *self.formats.values())
        for field in (self.source, self.refs, self.nets):
            field.textChanged.connect(self._reset)
        self.validate.toggled.connect(self._reset)
        self.check.setDefault(True)
        for action in self.findChildren(type(self.check)):
            action.setAutoDefault(False)

    def _select(self):
        self.inspect.setEnabled(bool(self.sessions.currentData()))
        self._reset()

    def _review_options(self, enabled):
        for option in self.formats.values():
            option.setEnabled(enabled)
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
        options = dict(validate=self.validate.isChecked(), required_refs=terms(self.refs), required_nets=terms(self.nets))
        source = self.source.text().strip()
        if self.hidden_review.isChecked():
            formats = [key for key, option in self.formats.items() if option.isChecked()]
            self.review_dir = None
            if formats:
                folder = QFileDialog.getExistingDirectory(self, '选择工程外的目录，自动新建报告和导出文件夹')
                if not folder:
                    return
                self.review_dir = Path(folder) / datetime.now().strftime('EXIAOR-%Y%m%d-%H%M%S-%f')
            self._run('review', review_project, source, formats=formats, report_dir=self.review_dir, **options)
        else:
            self._run('local', analyze_project, source, **options)

    def _inspect(self):
        self._run('live', jlc_cli.inspect_session, self.sessions.currentData())

    def _cancel(self):
        self.cancel.set()
        self.cancel_check.setEnabled(False)
        self._message('正在结束操作，等待宿主返回并清理本次窗口…' if self.hidden_review.isChecked()
                      else '正在结束校验并核对已读取的文件…')

    @Slot(int, int)
    def _progress(self, checked, total):
        if not self.cancel.is_set():
            self._message(f'隐藏窗口 · 已核对 {checked}/{total} 页，正在完成复核…' if self.hidden_review.isChecked()
                          else f'磁盘清单 · 官方格式校验 {checked}/{total} 份')

    def _run(self, mode, function, *args, **kwargs):
        if not self.grant or identity(self.profile) != self.grant:
            self.reject()
            return
        if mode == 'list':
            self.sessions.clear()
            self.health.setText('正在核验客户端签名和桥接状态…')
        self.cancel.clear()
        if mode == 'review' or (mode == 'local' and kwargs.get('validate')):
            self.cancel_check.setEnabled(True)
            self.cancel_check.show()
            kwargs.update(cancel=self.cancel, progress=self.progress.emit)
        self._reset()
        for control in self.inputs:
            control.setEnabled(False)
        self._message(NOTICE if mode == 'review' else '正在读取，请稍候…')

        def worker():
            try:
                if mode == 'review':
                    data = run_native('user_requested', function, *args, **kwargs)
                else:
                    data = function(*args, **kwargs)
                error = ''
            except Exception as exc:
                data, error = None, str(exc) or type(exc).__name__
            try:
                self.completed.emit(mode, data, error)
            except RuntimeError:
                pass  # The dialog was closed during a read.

        Thread(target=worker, daemon=mode != 'review').start()

    @Slot(str, object, str)
    def _finish(self, mode, data, error):
        self.cancel_check.hide()
        if not self.grant or identity(self.profile) != self.grant:
            self.reject()
            return
        if mode == 'review':
            self.hidden_review.setChecked(False)
        for control in self.inputs:
            control.setEnabled(True)
        for option in self.formats.values():
            option.setEnabled(self.hidden_review.isChecked())
        self.inspect.setEnabled(bool(self.sessions.currentData()))
        if error:
            self._message(f'{error}　请确认输入后重试。', 'dialogError')
            return
        if mode == 'list':
            visible = sum(x['status'] == 'alive' and not x['headless'] for x in data['sessions'])
            self.health.setText(f"官方 CLI {data['version'] or '未核实'}　·　{visible} 个可见窗口")
            for item in data['sessions']:
                if item['status'] == 'alive':
                    origin = '隐藏' if item['headless'] else '可见'
                    self.sessions.addItem(f"{item['session_id']} · {origin} · {item['title'] or '未命名'}", item['session_id'])
            self.sessions.setCurrentIndex(-1)
            self._message(data['message'], 'dialogActive' if data['state'] == 'ready' else 'dialogError')
        elif mode == 'live':
            name = (data['project'] or {}).get('name') or '无活动工程'
            self._message(f"编辑器 · {name}　·　{len(data['schematics'])} 张原理图　·　{data['message']}",
                          'dialogActive' if data['state'] == 'ready' else 'dialogNote')
            lines = [f"会话　{data['session_id']}"]
            for sch in data['schematics']:
                lines.append(f"\n{sch['name']}　·　{sch['id']}")
                for p in sch['pages']:
                    marker = '【活动页】' if p['id'] == data['active_document_id'] else ''
                    lines.append(f"　{marker}{p['name']}　·　{p['id']}")
            self.preview.setPlainText('\n'.join(lines))
        else:
            self.report = data
            counts = data['counts']
            self._message(f"{STATES[data['state']]}　·　{data['project']}　·　{counts['pages']} 页　"
                          f"{counts['components']} 个器件　{counts['wires']} 条导线",
                          'dialogActive' if data['state'] == 'passed' else 'dialogError')
            saved = mode == 'review' and self.review_dir
            self.preview.setPlainText((f'报告和原生文件已保存至 {saved}\n' if saved else '') + _summary(data))
            self.export.setEnabled(not saved)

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
