"""Board Lab native page for selecting, reviewing and measuring PCB snapshots."""
from collections import deque
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4
import json

from .board_lab.availability import availability
from math import isfinite

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QFontMetrics
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy,
    QSplitter, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from .desktop import button, card, document_parameters, label
from .desktop_board_canvas import POUR_LAYERS
from .desktop_board_library import BoardChoiceList, mirror_list_entry
from .desktop_board_tools import WorkspaceCanvas as BoardCanvas
from .desktop_board_studio import BoardStudio
from .desktop_board_workspace import BoardWorkspace
from .desktop_board_rules import DesignRules
from .desktop_board_iterations import PREFIX as EXPERIMENT_OPERATION, RoutingPanel
from .desktop_board_sandbox import BoardSandbox
from .desktop_interaction import action_state

_CATEGORIES = {
    "outline": "板框与槽", "components": "器件", "pads": "焊盘", "tracks": "走线与圆弧", "vias": "过孔",
    "copper": "铺铜与填充", "keepouts": "禁布区", "holes": "机械孔", "rules": "规则", "connectivity": "网络与飞线",
}
_REPORT_LIMIT = 200
_HISTORY = 'board_lab.candidate_history'
_LOCAL = {"board_lab.place", "board_lab.route", "board_lab.drc", "board_lab.score", "board_lab.compare",
          "board_lab.pours", "board_lab.repour", "board_lab.apply_plan", "board_lab.geometry", _HISTORY}


def _combo(name):
    combo = QComboBox()
    combo.setAccessibleName(name)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(9)
    combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    combo.currentIndexChanged.connect(lambda: combo.setToolTip(combo.currentText()))
    return combo


def _fill_combo(combo, empty, values):
    current = combo.currentData()
    if values == getattr(combo, "_values", None):
        return
    combo._values = values
    blocked = combo.blockSignals(True)
    combo.clear()
    if not values:
        combo.addItem(empty, None)
    for text, item in values:
        combo.addItem(text, item)
    index = next((i for i, (_, item) in enumerate(values) if item == current), 0)
    combo.setCurrentIndex(index)
    combo.setToolTip(combo.currentText())
    combo.blockSignals(blocked)


@dataclass
class _PendingMirror:
    job_id: str | None = None
    mirror_id: str | None = None
    branch_id: str | None = None
    notice: str | None = None


class BoardLabPage(QWidget):
    request = Signal(str, dict)
    state_changed = Signal()

    def __init__(self, show_design, show_report, submit_scope, parent=None):
        super().__init__(parent)
        self.setObjectName("boardLabPage")
        self._submit_scope = submit_scope
        self.session_state = dict
        self._documents = []
        self.epoch = uuid4().hex
        self.task_history = deque(maxlen=64)
        self.load_timing = {}
        self._open_start = None
        self._preview_net = ''
        self._connected = False
        self._header = {}
        self._rules_request = None
        self._pending = None
        self._local_pending = None
        self._resume_view = None
        self._auto_check = False
        self._list_revision = 0
        self.design_rows = {}
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(400)
        self._status_timer.timeout.connect(self._poll_job)
        self._rule_timer = QTimer(self)
        self._rule_timer.setSingleShot(True)
        self._rule_timer.setInterval(180)
        self._rule_timer.timeout.connect(self._request_rule)
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.setInterval(130)
        self._state_timer.timeout.connect(self.state_changed.emit)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.feedback = label("", "boardFeedback")
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(5)
        source = QStackedWidget()
        source.setMinimumWidth(238)
        source.setMaximumWidth(340)
        mirrors, pane = card("PCB 设计")
        source.addWidget(mirrors)
        pane.setContentsMargins(14, 14, 14, 14)
        self.mirror_tabs = QTabWidget()
        self.mirror_tabs.setAccessibleName("设计来源")
        pane.addWidget(self.mirror_tabs, 1)
        for title in ("我的设计", "新建设计"):
            tab = QWidget()
            QVBoxLayout(tab).setContentsMargins(0, 8, 0, 0)
            self.mirror_tabs.addTab(tab, title)
        saved = self.mirror_tabs.widget(0).layout()
        capture = self.mirror_tabs.widget(1).layout()
        self.design_name = QLineEdit()
        self.design_name.setAccessibleName('设计名称')
        self.design_name.setMaxLength(100)
        self.design_name.setPlaceholderText('设计名称，默认使用 PCB 名称')
        capture.addWidget(self.design_name)
        self.source_kind = QComboBox()
        self.source_kind.setAccessibleName('设计起点')
        self.source_kind.addItems(['嘉立创 EDA 中已打开的 PCB', '已有设计的原板基准'])
        capture.addWidget(self.source_kind)
        self.source_hint = label('读取板框、器件和规则，不改动原板。', 'tiny', True)
        capture.addWidget(self.source_hint)
        self.source_stack = QStackedWidget()
        self.target_list = BoardChoiceList("嘉立创已打开的 PCB")
        self.local_sources = BoardChoiceList('选择已有设计的原板')
        self.source_stack.addWidget(self.target_list)
        self.source_stack.addWidget(self.local_sources)
        capture.addWidget(self.source_stack, 1)
        self.capture_button = button("创建设计", lambda: self._start(), True)
        capture.addWidget(self.capture_button)
        self.saved_list = BoardChoiceList("已保存的 PCB 设计")
        self.saved_list.setMinimumHeight(90)
        saved.addWidget(self.saved_list, 1)
        self.base_button = button('打开原板基准', lambda: self._open_selected(baseline=True))
        self.base_button.setToolTip('查看设计起点，保留所有本地方案')
        mirror_actions = QHBoxLayout()
        mirror_actions.setSpacing(6)
        self.open_button = button("打开设计", lambda: self._open_selected())
        self.manage_button = button("管理…", lambda: self.studio.open_library())
        self.manage_button.setAccessibleName("管理 PCB 设计")
        mirror_actions.addWidget(self.open_button, 1)
        mirror_actions.addWidget(self.manage_button)
        saved.addLayout(mirror_actions)
        saved.addWidget(self.base_button)
        self.local_sources.currentItemChanged.connect(self._actions)
        self.source_kind.currentIndexChanged.connect(self._source_changed)
        self.design_name.textChanged.connect(self._actions)
        self.target_list.currentItemChanged.connect(self._actions)
        self.saved_list.currentItemChanged.connect(self._actions)
        self.saved_list.itemActivated.connect(lambda *_: self._open_selected())
        layers, layer_layout = card("图层与网络")
        source.addWidget(layers)
        layer_layout.setContentsMargins(14, 14, 14, 14)
        layer_layout.addWidget(label("活动铜层", "tiny"))
        self.layer_list = QListWidget()
        self.layer_list.setAccessibleName("可见 PCB 图层")
        self.layer_list.setMinimumHeight(74)
        self.layer_list.itemChanged.connect(self._change_layers)
        self.design_button = QAction("架构看板", self)
        self.report_button = QAction("布线调研", self)
        self.design_button.triggered.connect(show_design)
        self.report_button.triggered.connect(show_report)
        splitter.addWidget(source)
        self.canvas = BoardCanvas()
        self.fit_button = button("适合窗口", self.canvas.fit_board)
        self.in_button = button("放大", lambda: self.canvas.zoom_step(1.2))
        self.out_button = button("缩小", lambda: self.canvas.zoom_step(1 / 1.2))
        self.measure_button = button("测距", lambda: None)
        self.measure_button.setCheckable(True)
        self.measure_button.toggled.connect(self.canvas.set_measuring)
        self.measurement = label("毫米坐标 · 只读", "boardCoordinates")
        self.canvas.ready.connect(self._canvas_ready)
        self.canvas.view_changed.connect(self._state_timer.start)
        self.canvas.measurement_changed.connect(lambda value: self.measurement.setText(
            value or ("毫米坐标 · 本地候选" if self._header.get("branch_id") else "毫米坐标 · 原板基准")))
        self.canvas.picked.connect(self._show_feature)
        splitter.addWidget(self.canvas)

        info, inspector = card()
        info.setMinimumWidth(320)
        info.setMaximumWidth(460)
        inspector.setContentsMargins(12, 10, 12, 10)
        self.board_title = label("尚未打开设计", "connectedTitle")
        self.board_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        inspector.addWidget(self.board_title)
        self.board_size = label("尺寸与源指纹", "tiny", True)
        self.board_size.setMinimumHeight(36)
        inspector.addWidget(self.board_size)
        self.network_combo = _combo("要高亮的网络")
        self.network_combo.currentIndexChanged.connect(self._change_net)
        tabs = QTabWidget()
        tabs.setAccessibleName("设计检查器")
        tabs.setUsesScrollButtons(False)
        tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.coverage = QListWidget()
        self.coverage.setAccessibleName("图元覆盖与警告")
        self.coverage.setWordWrap(True)
        tabs.addTab(self.coverage, "覆盖")
        self.rules = QListWidget()
        self.rules.setAccessibleName("官方 PCB 规则")
        self.rules.setWordWrap(True)
        tabs.addTab(self.rules, "规则")
        self.sandbox = BoardSandbox(self, tabs)
        self.routing = RoutingPanel(self,tabs)
        inspector.addWidget(tabs, 1)
        splitter.addWidget(info)
        splitter.setStretchFactor(1, 1)
        splitter.splitterMoved.connect(self._elide_title)
        self.studio = BoardStudio(self, splitter, tabs, source, info)
        layer_layout.addWidget(self.studio.layer)
        layer_layout.addWidget(label("按网络高亮", "tiny"))
        layer_layout.addWidget(self.network_combo)
        layer_layout.addWidget(label("可见图层", "tiny"))
        layer_layout.addWidget(self.layer_list, 1)
        layer_layout.addWidget(self.studio.analysis_menu)
        self.rule_panel = DesignRules(self)
        inspector.addWidget(self.rule_panel, 1)
        self.workspace = BoardWorkspace(self, outer)

        self.target_list.replace([], "暂无已打开的 PCB")
        self.saved_list.replace([], "暂无保存的设计")
        _fill_combo(self.network_combo, "全部网络", [])
        self._actions()

    def _next_view(self):
        self.rule_panel.clear()
        self.studio.exporter.cancel('画板或连接已切换，导出已停止。')
        self.epoch = uuid4().hex
        self._rules_request = None
        self._rule_timer.stop()
        self.studio.resource_pending = False
        self.routing.pending.clear()
        self.studio.ext.note_pending = False

    def tag_request(self, op, params):
        if op == 'board_lab.summaries' or params.get('studio_action') in ('library','mirror_mutation'):
            return params
        if op == 'board_lab.open' and not params.get('studio_action'):
            params = dict(params, preview_net=self._preview_net)
        return {**params, '_view_epoch':self.epoch}

    def _stale(self, operation, params, result=None):
        if not params or params.get('studio_action') in ('library','mirror_mutation'):
            return False
        stale = params.get('_view_epoch', self.epoch) != self.epoch
        if params.get('studio_action') == 'write_status':
            stale |= params.get('plan_id') != self.studio.watched_plan
        if params.get('studio_action','').startswith('write_'):
            stale |= (params.get('mirror_id'), params.get('branch_id')) != self._snapshot_key()
            stale |= params.get('review_generation', self.studio.review_generation) != self.studio.review_generation
        data = result if isinstance(result, dict) else {}
        if stale and not data.get('preview'):
            self.task_history.append(dict(operation=operation.removeprefix('board_lab.'),
                mirror_id=params.get('mirror_id'),branch_id=params.get('branch_id'),
                id=data.get('job_id') or data.get('plan_id') or params.get('plan_id') or params.get('job_id'),
                state=data.get('result_state') or data.get('state') or '历史响应'))
        return stale

    def sync_availability(self):
        s = self.studio
        self.availability = availability(self.connected, self.session_state(), self._documents,
            self.target_list.selected(), self._header, s.review, s.write_status,
            busy=bool(self._pending or self._local_pending or not self.canvas.loaded), submitting=s.submitting)
        self.workspace.show_status(self.availability)
        s.commit_write.setEnabled(self.availability['can_submit'])
        s.commit_write.setToolTip(self.availability['reason'])
        s.restore_button.setEnabled(bool(self.availability['target_available'] and not s.submitting
            and not self._pending and not self._local_pending and s.write_status.get('backup_id')
            and not s.write_status.get('pending') and not s.write_status.get('recovery_of')
            and s.write_status.get('target') == self._header.get('capture_target')
            and s.write_status.get('state') in ('needs_review','written_needs_review','verified')))

    @property
    def connected(self):
        return self._connected

    def enter(self):
        if self._connected:
            self.refresh_mirrors()
            self.studio.resume_workspace()
            self.routing.refresh()

    def refresh_mirrors(self):
        self._list_revision += 1
        self.request.emit('board_lab.summaries', {'list_revision': self._list_revision, 'design_home': True})

    def update_context(self, connected, documents):
        was_connected = self._connected
        self._connected = connected
        self._documents = documents if connected else []
        choices = []
        for row in self._documents:
            if str(row.get("type")) == "3" and (row.get("opened") or row.get("active")):
                scope = document_parameters(row)
                if all(scope.values()):
                    name = row.get("name") or row.get("title") or scope["document_id"]
                    details = "\n".join(value for value in (name, row.get("project_name"), scope["document_id"]) if value)
                    choices.append((name, scope, details))
        self.target_list.replace(choices, "暂无已打开的 PCB")
        if was_connected and not connected:
            self._next_view()
            self.studio.submitting = False
            self.studio.review = None
            self.studio.watched_plan = None
            self.canvas.preview()
            self.studio.readout.setText('后台已断开 · 资源读数已过期')
            self.studio.resource_pending=False
            self.studio.resource_history_due=True
            if self._pending:
                self.fail("后台连接中断。当前设计仍可查看。")
            if self._local_pending:
                self.fail("后台连接中断。重新连接后可继续核验。", self._local_pending)
        self._actions()

    def _source_changed(self, index):
        self.source_stack.setCurrentIndex(index)
        self.design_name.setPlaceholderText('为新设计命名' if index else '设计名称，默认使用 PCB 名称')
        self.source_hint.setText('只使用原板基准。新设计单独保存，不复制方案和批注。' if index
                                 else '读取板框、器件和规则，不改动原板。')
        self._actions()

    def _actions(self, *_):
        available = self._connected and self._pending is None and self._local_pending is None
        local = self.source_kind.currentIndex() == 1
        ready = self.local_sources.selected() and self.design_name.text().strip() if local else self.target_list.selected()
        self.source_kind.setEnabled(available)
        self.local_sources.setEnabled(available)
        self.design_name.setEnabled(available)
        self.base_button.setVisible(bool(self.design_rows.get(self.saved_list.selected(), {}).get('latest_candidate')))
        self.base_button.setEnabled(available)
        action_state(self.capture_button, available=available and bool(ready),
                     busy=self._local_pending is not None or self._pending is not None and self._pending.mirror_id is None,
                     reason="填写设计名称并选择原板基准。" if local else "在嘉立创打开 PCB，然后刷新工作台的工程列表。")
        action_state(self.open_button, available=available and bool(self.saved_list.selected()),
                     busy=self._local_pending is not None or self._pending is not None and self._pending.mirror_id is not None,
                     reason="先新建或选择一个已有设计。")
        action_state(self.manage_button, available=available, reason="连接后台后可以管理本地设计。")
        self.target_list.setEnabled(available)
        self.saved_list.setEnabled(available)
        if self.studio.library and self.studio.library.isVisible():
            self.studio.library.update_actions()
        for widget in (self.fit_button, self.in_button, self.out_button, self.measure_button,
                       self.network_combo, self.layer_list):
            widget.setEnabled(self.canvas.loaded)
        self.sandbox.state(self._connected and self.canvas.loaded and self._pending is None,
                           self._local_pending is not None, self._header.get("branch_id"))
        self.routing.availability(self._connected,available and self.canvas.loaded)
        self.rule_panel.update_actions(available and self.canvas.loaded)
        self.workspace.sync(available)
        self.sync_availability()

    def _start(self):
        local = self.source_kind.currentIndex() == 1
        name = self.design_name.text().strip()
        target = self.local_sources.selected() if local else self.target_list.selected()
        if (local and not name) or not target or not self._connected or self._pending or self._local_pending:
            return
        self._next_view()
        self._pending = _PendingMirror()
        if local:
            self.feedback.setText('正在从原板基准创建设计…')
            self._actions()
            self.request.emit('board_lab.mirror_lifecycle', dict(mirror_id=target, action='new_design',
                              design_name=name, **self._submit_scope()))
            return
        if name:
            target = dict(target, design_name=name)
        self.feedback.setText("正在读取 PCB 几何与官方规则，创建设计…")
        self._actions()
        self.request.emit("board_lab.submit", {**target, **self._submit_scope()})

    def _open_selected(self, *, baseline=False):
        mirror_id = self.saved_list.selected()
        if mirror_id and self._connected and self._pending is None and self._local_pending is None:
            self.open_design(self.design_rows.get(mirror_id, {'mirror_id': mirror_id}), baseline=baseline)

    def open_design(self, row, *, baseline=False):
        head = {} if baseline else row.get('latest_candidate') or {}
        self._open(row['mirror_id'], head.get('branch_id'))

    def _open_branch(self, branch):
        key = self._header.get("mirror_id")
        if key and self._connected and not self._pending and not self._local_pending:
            self._open(key, branch)

    def _open(self, mirror_id, branch_id=None, *, notice=None):
        if (mirror_id, branch_id) == self._snapshot_key() and self.canvas.loaded:
            self._pending = None
            if notice:
                self.feedback.setText(notice)
                self._refresh_branches()
            self._actions()
            return
        self._next_view()
        self._open_start = perf_counter()
        self.load_timing = {}
        self._preview_net = self.network_combo.currentData() if mirror_id == self._header.get('mirror_id') else ''
        if not self._preview_net:
            try:
                saved = json.loads(self.studio.settings.value('view/'+mirror_id) or '{}')
                self._preview_net = saved.get('net') or ''
            except (TypeError,ValueError,AttributeError):
                self._preview_net = ''
        self._pending = _PendingMirror(mirror_id=mirror_id, branch_id=branch_id, notice=notice)
        self.feedback.setText("正在打开本地候选…" if branch_id else "正在打开设计…")
        self._actions()
        params = {"mirror_id": mirror_id}
        if branch_id is not None:
            params["branch_id"] = branch_id
        self.load_timing['first_feedback_ms'] = round((perf_counter()-self._open_start)*1000, 2)
        self.request.emit("board_lab.open", params)

    def _snapshot_key(self):
        return self._header.get("mirror_id"), self._header.get("branch_id")

    def mirror_changed(self, result, message):
        if 'alias' in result and result['mirror_id'] == self._header.get('mirror_id'):
            title = result['alias'] or self._header['board_name']
            self._header['design_name'] = title
            self.board_title.setAccessibleName(title)
            self.board_title.setToolTip(title)
            self._elide_title()
            self.studio.update_design_identity(self._header)
        if result['state'] == 'trashed' and result['mirror_id'] == self._header.get('mirror_id'):
            self._dismiss_snapshot()
        self.feedback.setText(message)
        self.feedback.setToolTip('')
        self.refresh_mirrors()
        self._actions()

    def _dismiss_snapshot(self):
        self._next_view()
        self.load_timing = {}
        self._header = {}
        self._resume_view = None
        self._rule_timer.stop()
        self._rules_request = None
        self.measure_button.setChecked(False)
        self.canvas.set_mirror({}, [], [])
        self.routing.set_board({})
        self.studio.settings.remove('lastBoard')
        self.board_title.setText("尚未打开设计")
        self.board_title.setAccessibleName("尚未打开设计")
        self.board_title.setToolTip("")
        self.board_size.setText("尺寸与源指纹")
        self.board_size.setToolTip("")
        self.measurement.setText("毫米坐标 · 只读")
        self.layer_list.clear()
        self.coverage.clear()
        self.rules.clear()
        _fill_combo(self.network_combo, "全部网络", [])
        self.sandbox.load([], None, False)
        self.sandbox.branches({'mirror_id': None, 'items': []}, None)
        self.studio.set_board({}, [])
        self._state_timer.start()

    def _local(self, kind, values):
        if not self.canvas.loaded or not self._connected or self._pending or self._local_pending:
            return False
        mirror, branch = self._snapshot_key()
        operation = "board_lab." + kind
        scope = self._submit_scope() if kind in ("place", "route", "repour", "candidate_history", "geometry") else {}
        self._local_pending = operation
        self.feedback.setText({"place":"正在更新布局…", "route":"正在计算布线…", "drc":"正在检查 PCB…",
                               "score":"正在计算评分…", "compare":"正在对比候选…",
                               "pours":"正在核对铺铜…", "repour":"正在重建本地实填…",
                               "geometry":"正在计算编辑后的铜形与净空…", "apply_plan":"正在检查离线提议…", "candidate_history":"正在处理本地候选与迭代历史…"}[kind])
        self._actions()
        self.request.emit(operation, {"mirror_id": mirror, "branch_id": branch, **values, **scope})
        return True

    def _local_result(self, operation, result, params):
        if operation != self._local_pending or (params.get("mirror_id"), params.get("branch_id")) != self._snapshot_key():
            return
        self._local_pending = None
        if params.get('action') in ('rule_place','rule_route') and result.get('state') != 'completed':
            self.rule_panel.response(result, params)
            self._actions()
            return
        if operation == _HISTORY:
            self._history_result(result, params)
        elif operation == 'board_lab.geometry' and result.get('state') in ('preview','blocked'):
            details = result['result']
            self.studio.quality_mode='edit'
            self.studio.show(self.studio.quality_tab)
            self.studio.quality.clear()
            self.studio.clear_overlay()
            self.canvas.set_differences(details.get('geometry',[]))
            self.canvas.heat_marks=[(r['at_mm'],'#ef7863') for r in details.get('regressions',[]) if r.get('at_mm')]
            for row in details.get('regressions', []):
                self.studio.quality.addItem(f"{row['severity']} · {row['code']} · {row.get('layer') or ''} · {row.get('nets')}")
            if details['ready']:
                from PySide6.QtWidgets import QMessageBox
                affected = len(details['affected_ids'])
                response = QMessageBox.question(self,'保存本地候选',f'将修改 {affected} 个铜图元。局部编辑核验通过，保存为新的本地候选？')
                self.studio.clear_overlay()
                if response == QMessageBox.StandardButton.Yes:
                    self._local('geometry',{k:v for k,v in params.items() if k not in ('preview','workbench_id','expected_revision')})
                    return
            else:
                self.feedback.setText(f"编辑预览发现 {len(details['regressions'])} 项新增或加重的违规。")
        elif operation in ("board_lab.place", "board_lab.route", "board_lab.repour", "board_lab.geometry"):
            state = result.get("state")
            if state == "completed":
                self.studio.redo_stack.clear()
                self._auto_check = True
                self._open(result["mirror_id"], result["branch_id"])
                return
            if state == "no_change":
                details = result.get('result', {})
                rows = details.get('nets', ())
                reasons = [f"{row['net']} {row['detail']}" for row in rows]
                reasons.extend(dict.fromkeys(details.get('skipped', {}).values()))
                message = " · ".join(reasons) or "候选几何没有变化。"
            else:
                message = "当前协同模式限制候选编辑，请刷新工作台状态。"
            self.feedback.setText(message[:140])
            self.feedback.setToolTip(message)
        elif operation == "board_lab.drc":
            self.sandbox.show_drc(result)
            if contacts:=result.get('pad_contacts'):
                markers=[{'at_mm': row['at_mm'], 'severity':'warning'} for row in contacts['items']]
                self.canvas.set_local_drc({**result,'violations':markers})
                self.feedback.setText(f"接点检查 · 未居中 {contacts['weak_contacts']} 处 · 居中 {contacts['centered_pads']} 个焊盘")
            elif fabrication:=result.get('manufacturing'):
                self.canvas.set_local_drc({**result,'violations':fabrication['violations']})
                self.feedback.setText(f"制板校核 · 本地改动 {fabrication['routing_findings']} 项 · 源几何 {fabrication['fixed_findings']} 项")
            elif paths:=result.get('return_paths'):
                self.canvas.set_local_drc({**result,'violations':[]})
                self.feedback.setText(f"参考铜 · {paths['reference_net']} · {len(paths['signals'])} 个信号网络")
            else:
                self.canvas.set_local_drc(result)
                counts = result["checks"]
                self.feedback.setText(f"本地 DRC · {counts['fatal']} 致命 · {counts['error']} 错误 · {counts['warning']} 提示")
        elif operation == "board_lab.compare":
            self.sandbox.show_score(result["candidate"], result["delta"])
            self.feedback.setText("候选对比已更新。")
        elif operation == "board_lab.pours":
            self.sandbox.show_pours(result["pours"])
            self.feedback.setText("铺铜检查已更新。")
        elif operation == "board_lab.apply_plan":
            self.sandbox.show_plan(result)
            self.feedback.setText("离线提议已核验。")
        else:
            self.sandbox.show_score(result)
            self.feedback.setText("质量评分已更新。")
        self._actions()

    def _refresh_branches(self):
        mirror, branch = self._snapshot_key()
        self.request.emit('board_lab.branches', {'mirror_id': mirror, 'branch_id': branch})

    def _history_result(self, result, params):
        if result.get('state') == 'rejected':
            message = '当前协同模式限制候选管理。'
            self.sandbox.retention_result(message)
            self.feedback.setText(message)
            return
        action = params['action']
        if action == 'preview':
            self.feedback.setText('已读取本地迭代历史。')
            self.sandbox.show_history(result)
        elif action in ('retain', 'release'):
            self.sandbox.retention_result()
            name = result.get('retained_name')
            self.feedback.setText(f'已保留候选「{name}」' if name else '已取消候选保留。')
            self._refresh_branches()
        elif action == 'archive':
            self.routing.history_changed(archived=True)
            notice = f"已归档 {result['candidate_count']} 个候选、{result['run_count']} 次迭代。已回到原板基准。"
            self._open(params['mirror_id'], notice=notice)
        elif action == 'restore':
            self.routing.history_changed()
            self._refresh_branches()
            self.feedback.setText(f"已恢复 {result['restored_count']} 项本地历史。")

    def _poll_job(self):
        if self._pending and self._pending.job_id:
            self.request.emit("board_lab.job_status", {"job_id": self._pending.job_id})

    def accept(self, operation, result, params):
        if self._stale(operation, params, result):
            return
        if self.studio.response(operation,result,params):
            return
        if operation.startswith(EXPERIMENT_OPERATION):
            self.routing.response(operation,result,params)
            return
        if operation in _LOCAL:
            self._local_result(operation, result, params)
            return
        if operation == "board_lab.branches":
            if (params.get('mirror_id'), params.get('branch_id')) == self._snapshot_key():
                self.sandbox.branches(result, self._header.get("branch_id"))
                self.studio.branches(result)
                self._actions()
            return
        if operation == "board_lab.summaries":
            if params.get('list_revision', self._list_revision) != self._list_revision:
                return
            rows = result["items"]
            self.design_rows = {row['mirror_id']: row for row in rows}
            self.local_sources.replace([mirror_list_entry(row, baseline=True) for row in rows], '暂无可用的原板基准')
            self.saved_list.replace([mirror_list_entry(row) for row in rows], "暂无保存的设计")
            count = result.get('total', len(rows))
            self.manage_button.setToolTip(f"管理全部 {count} 个已保存设计、归档和回收站")
            self._actions()
            return
        if operation == "board_lab.rules":
            current = self._header.get("mirror_id"), self.network_combo.currentData()
            incoming = params.get("mirror_id"), params.get("net")
            self._rules_request = None
            if current == incoming:
                if params.get('net'): self.canvas.rules_by_net[params['net']]=(result.get('net_rules') or {}).get(params['net'],{})
                self._show_rules(params["net"], result.get("net_rules", {}).get(params["net"]), result)
            elif current[1]:
                self._rule_timer.start()
            return
        if self._pending is None:
            return
        if operation == 'board_lab.mirror_lifecycle' and params.get('action') == 'new_design':
            if (result.get('state') != 'created' or result.get('source_id') != params.get('mirror_id')
                    or not result.get('mirror_id') or result.get('mirror_id') == params.get('mirror_id')):
                self.fail('未能创建独立设计，请核对原板或协作状态。')
                return
            self.design_name.clear()
            self.refresh_mirrors()
            self._open(result['mirror_id'])
            return
        if operation == "board_lab.submit":
            key = result.get("job_id")
            if key:
                self._pending.job_id = key
                self._status_timer.start()
            else:
                reasons = dict(rejected_by_human_lock='人工锁定，未开始采集', expected_revision_required='请先同步工作台版本',
                               revision_conflict='工作台版本已改变，请刷新后重新选择')
                self.fail(reasons.get(result.get('reason'), "采集未开始，请核对协同模式或目标 PCB。"))
        elif operation == "board_lab.job_status" and params["job_id"] == self._pending.job_id:
            state = result.get("execution_state") or result.get("state")
            if state in {"queued", "running", "cancelling"}:
                self._status_timer.start()
                return
            board = (result.get("result") or {}).get("mirror_id")
            if state == "finished" and board:
                self.design_name.clear()
                self.refresh_mirrors()
                self._open(board)
            else:
                self.fail(result.get("error") or "采集未完成。")
        elif operation == "board_lab.open" and (
            params.get("mirror_id"), params.get("branch_id")
        ) == (self._pending.mirror_id, self._pending.branch_id):
            if result.get('preview'):
                self.load_timing.setdefault('preview_ms', round((perf_counter()-self._open_start)*1000,2))
                self.canvas.preview(result)
                self.canvas.setEnabled(False)
                self.feedback.setText(f"读取图元 {result['read']:,} / {result['total']:,} · 只读预览")
                return
            if (result['header'].get('mirror_id'),result['header'].get('branch_id')) != (
                    self._pending.mirror_id,self._pending.branch_id):
                self.fail('返回的设计与所选版本不一致。')
                return
            self.load_timing.update(result.get('load_timing', {}))
            self.set_snapshot(result["header"], result["features"])

    def fail(self, message, operation=None, params=None):
        if self._stale(operation, params, {'state':'失败'}):
            return
        if self.studio.failure(operation,message,params):
            return
        if operation and operation.startswith(EXPERIMENT_OPERATION):
            self.routing.fail(operation,message)
            return
        if operation in _LOCAL:
            if self._local_pending == operation:
                self._local_pending = None
                if (params or {}).get('action') in ('rule_place','rule_route'):
                    self.rule_panel.clear(message)
                if operation == _HISTORY:
                    self.sandbox.retention_result(message)
                self.feedback.setText(message[:140])
                self.feedback.setToolTip(message)
                self._actions()
            return
        if operation == "board_lab.branches":
            return
        if operation == "board_lab.rules":
            requested, self._rules_request = self._rules_request, None
            current = self._header.get("mirror_id"), self.network_combo.currentData()
            if current == requested:
                self.rules.clear()
                self.rules.addItem("该网络的规则暂不可用。")
            elif current[1]:
                self._rule_timer.start()
            return
        if operation == "board_lab.summaries":
            if not self._pending:
                self.feedback.setText(message[:140])
                self.feedback.setToolTip(message)
            return
        self._status_timer.stop()
        self._open_start = None
        self.canvas.preview()
        self.canvas.setEnabled(True)
        self._pending = None
        self._auto_check = False
        self.feedback.setText(message[:140])
        self.feedback.setToolTip(message)
        self._actions()

    def set_snapshot(self, header, features):
        self._next_view()
        self.canvas.setEnabled(True)
        if self._open_start is None:
            self.load_timing = {}
            self._preview_net = ''
        preserve = bool(self.canvas.loaded and self._header.get("mirror_id") == header["mirror_id"])
        self._resume_view = dict(self.canvas.ui_state(), fitted=self.canvas.fitted()) if preserve else None
        keep_net = self.network_combo.currentData() if preserve else ""
        previous_layers = set(self._resume_view["visible_layers"]) if self._resume_view else None
        self._header = header
        self.routing.set_board(header)
        name = header.get("design_name") or header["board_name"]
        self.board_title.setAccessibleName(name)
        self.board_title.setToolTip(name)
        self._elide_title()
        bounds = header.get("outline_bounds_mm")
        dims = f"{bounds[2]-bounds[0]:.2f} × {bounds[3]-bounds[1]:.2f} mm" if bounds else "板框尺寸未知"
        copper = sum(layer.get("copper_index") is not None for layer in header["layers"])
        self.board_size.setText(f"{dims} · {copper} 层铜\n源指纹 {header['source_fingerprint'][:12]}")
        self.board_size.setToolTip(header["source_fingerprint"])
        _fill_combo(self.network_combo, "全部网络", [("全部网络", ""), *((n, n) for n in header["nets"])])
        self.network_combo.setCurrentIndex(max(0, self.network_combo.findData(keep_net)))
        used = {key for item in features for key in self.canvas.layer_keys(item)}
        used.update(POUR_LAYERS[item["kind"]] for item in features if item["kind"] in POUR_LAYERS)
        used.update(layer["id"] for layer in header["layers"] if layer.get("copper_index") is not None)
        blocked = self.layer_list.blockSignals(True)
        self.layer_list.clear()
        enabled = []
        local_layers = [{"id":POUR_LAYERS["poured"],"name":"实填覆铜","visible":True,"role":"local"},
                        {"id":POUR_LAYERS["pour"],"name":"铺铜边界","visible":False,"role":"local"},
                        {"id":"local-fly","name":"本地飞线","visible":True,"role":"local"},
                        {"id":"drc","name":"本地 DRC","visible":True,"role":"local"}]
        used.update(("local-fly", "drc"))
        for layer in [*header["layers"], *local_layers]:
            if layer["id"] not in used:
                continue
            key = layer["id"]
            item = QListWidgetItem("文档（辅助）" if key == "document" else layer["name"], self.layer_list)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = key in previous_layers if previous_layers is not None else (
                layer["visible"] or layer["role"] in {"copper", "outline", "through", "protection"})
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            if checked:
                enabled.append(key)
        self.layer_list.blockSignals(blocked)
        if self.workspace.drawer == "mirrors":
            self.workspace.open_drawer(None)
        self.studio.set_board(header,features)
        self._show_coverage()
        sample = header["rules"]
        self._show_rules(sample.get("sample_net"), sample.get("sample"), sample)
        self.measure_button.setChecked(False)
        self.canvas.set_mirror({**header, 'preview_net':keep_net or self._preview_net}, features, enabled)
        self.sandbox.load(features, header.get("branch_id"), preserve)
        self.rule_panel.load(header, features)
        self.feedback.setText("正在绘制候选…" if header.get("branch_id") else "正在绘制设计…")
        self.feedback.setToolTip("")
        self._actions()

    def _canvas_ready(self):
        if self._open_start is not None:
            self.load_timing['total_ms'] = round((perf_counter()-self._open_start)*1000, 2)
            self._open_start = None
        notice = self._pending.notice if self._pending else None
        self._pending = None
        warnings = self._header["coverage_warning_count"]
        detail = f" · {warnings} 项覆盖提示" if warnings else ""
        missing = (self._header.get('capture_health') or {}).get('warnings') or []
        self.feedback.setToolTip('\n'.join(missing))
        if missing:
            detail += f" · {len(missing)} 项采集缺失，请查看检查面板"
        self.saved_list.select_id(self._header.get("mirror_id"))
        branch = self._header.get("branch_id")
        self.feedback.setText(notice or (f"已打开本地候选 {branch[:7]}{detail}" if branch else f"已打开设计 · 原板基准只读{detail}"))
        self.measurement.setText("毫米坐标 · 本地候选" if branch else "毫米坐标 · 原板基准")
        if self._resume_view and self._resume_view.get("viewport_mm") and not self._resume_view.get("fitted"):
            self.canvas.focus_viewport(self._resume_view["viewport_mm"])
        if not self._resume_view:
            self.studio.restore_view()
        else:
            self.studio.restore_selection(self._resume_view)
        import json
        self.studio.settings.setValue('lastBoard',json.dumps(self._snapshot_key()))
        self.studio.ext.request_notes()
        self._resume_view = None
        self.canvas.set_guide(self.sandbox.waypoints)
        self.canvas.highlight(self.network_combo.currentData() or "")
        if self._connected:
            self._refresh_branches()
        if self._auto_check:
            self._auto_check = False
            self._local('drc', {})
        self._actions()
        self._state_timer.start()

    def _change_layers(self, *_):
        enabled = [self.layer_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.layer_list.count())
                   if self.layer_list.item(i).checkState() == Qt.CheckState.Checked]
        self.canvas.set_layers(enabled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'board_title'):
            self._elide_title()

    def _elide_title(self):
        name = self.board_title.toolTip()
        if name:
            self.board_title.setText(QFontMetrics(self.board_title.font()).elidedText(
                name, Qt.TextElideMode.ElideMiddle, self.board_title.contentsRect().width()))

    def _change_net(self, *_):
        name = self.network_combo.currentData() or ""
        self.canvas.net = name
        self.canvas.highlight(name)
        sample = self._header.get("rules") or {}
        if name and self._connected and self.canvas.loaded:
            self.rules.clear()
            self.rules.addItem("正在读取该网络的规则")
            self._rule_timer.start()
        elif not name and sample:
            self._rule_timer.stop()
            self._show_rules(sample.get("sample_net"), sample.get("sample"), sample)
        self._actions()

    def _request_rule(self):
        net = self.network_combo.currentData()
        mirror = self._header.get("mirror_id")
        if self._connected and mirror and net and self._rules_request is None:
            self._rules_request = mirror, net
            self.request.emit("board_lab.rules", {"mirror_id": mirror, "net": net})

    def _show_coverage(self):
        self.coverage.clear()
        from collections import Counter
        counts = Counter(f['kind'] for f in self.studio.raw)
        identity = '当前候选' if self._header.get('branch_id') else '原板基准'
        self.coverage.addItem(f"{identity} · 走线 {counts['track']} · 过孔 {counts['via']}")
        detail = (self._header.get('candidate') or {}).get('result') or {}
        if detail.get('split_pad_groups'):
            self.coverage.addItem('重铺拆分了已有平面连通 · ' + '、'.join(sorted(detail['split_pad_groups'])))
        for reason in dict.fromkeys(detail.get('skipped', {}).values()):
            self.coverage.addItem(reason)
        copper = self._header.get("copper_pours") or {}
        if copper.get("defined"):
            self.coverage.addItem(f"铺铜 · {copper['filled']} / {copper['defined']} 处有实填数据")
            if copper.get('preview_count'):
                self.coverage.addItem(f"{copper['preview_count']} 处采用本地让线预览")
            names = {layer["id"]: layer["name"] for layer in self._header["layers"]}
            for layer, counts in copper["layers"].items():
                name = names.get(layer, layer)
                empty = counts.get('rebuilt_empty', 0)
                missing = counts['defined'] - counts['filled'] - empty
                if missing:
                    self.coverage.addItem(f"{name} · {missing} 处缺少实填")
                if counts.get('rebuilt'):
                    self.coverage.addItem(f"{name} · {counts['rebuilt']} 处本地重铺 · {empty} 处无铜岛")
        health = self._header.get('capture_health') or {}
        states = dict(verified='已核验', alternate='替代来源', missing='缺失', not_attempted='未尝试')
        for section in health.get('sections', {}).values():
            self.coverage.addItem(f"{section['label']} · {states[section['state']]} · {section['detail']}")
        scope = self._header.get('measurement_scope') or {}
        for key, label in [('missing','未确认'), ('not_attempted','未尝试')]:
            if rows := scope.get(key):
                item = QListWidgetItem(f"几何{label} {len(rows)} 项 · 悬停查看对象", self.coverage)
                item.setToolTip('\n'.join(f"{r['id']} · {r['field']}" for r in rows[:100]))
        self.coverage.addItem("原板数据覆盖检查")
        for label_key, counts in self._header["coverage_audit"].items():
            name = _CATEGORIES.get(label_key, label_key)
            extra = "  ·  ".join(f"{counts[k]} {text}" for k, text in (("protected", "保护"), ("missing", "缺口")) if counts[k])
            self.coverage.addItem(f"{name}  {counts['decoded']}" + (f"  ·  {extra}" if extra else ""))
        warnings = self._header.get("coverage_warnings", ())
        groups = {}
        for warning in warnings:
            groups.setdefault(warning.get('code') or warning['message'], []).append(warning)
        for rows in list(groups.values())[:_REPORT_LIMIT]:
            item = QListWidgetItem(f"{len(rows)} 项 · {rows[0]['message']}", self.coverage)
            item.setToolTip('\n'.join(f"{w['message']} · {w.get('source_ref') or ''}" for w in rows))
        if len(warnings) > _REPORT_LIMIT:
            self.coverage.addItem(f"其余 {len(warnings) - _REPORT_LIMIT} 项见设计审计记录")

    def _show_rules(self, net, rule, evidence):
        self.rules.clear()
        source = evidence.get("source_api")
        if source:
            item = QListWidgetItem("嘉立创官方自动布线导出", self.rules)
            item.setToolTip(source)
        if not rule:
            self.rules.addItem("该设计暂无已核验的规则。")
            return
        self.rules.addItem(f"网络 {net}")
        names = {layer["id"]: layer["name"] for layer in self._header["layers"]}
        for layer, data in rule["layers"].items():
            track = data["track_width"]
            spaces = data["clearances_mm"]
            self.rules.addItem(f"{names.get(layer, layer)} · 线宽 {track['preferred_mm']:g} mm")
            self.rules.addItem(f"线宽范围 {track['minimum_mm']:g}–{track['maximum_mm']:g} mm")
            self.rules.addItem(f"线到线 {spaces['trackToTrack']:g} mm · 板边 {data['edge_clearance_mm']:g} mm")
        hole = rule["via"]
        self.rules.addItem(f"过孔首选 {hole['preferred_diameter_mm']:g} / {hole['preferred_hole_mm']:g} mm")
        if not (hole["minimums_known"] and hole["maximums_known"]):
            self.rules.addItem("过孔上下限未知")
        if rule.get("differential_pair"):
            self.rules.addItem(f"差分对 {rule['differential_pair']}")

    def _show_feature(self, item):
        self.sandbox.select_item(item)
        pour = {"pour": "铺铜边界", "poured": "实填覆铜"}.get(item.get("kind"))
        layers = {row['id']:row['name'] for row in self._header.get('layers',())}
        ref = '.'.join(str(value) for value in (item.get('ref'),item.get('number')) if value)
        via = item.get('via_mm')
        size = f'过孔外径 {via[0]:.3f} / 孔径 {via[1]:.3f} mm' if via else None
        items = (pour, ref, item.get("net"), layers.get(item.get('layer')), size, item.get("label"))
        self.measurement.setText(" · ".join(str(i) for i in items if i)[:100] or "毫米坐标 · 只读")

    def navigate(self, params):
        if not self.canvas.loaded:
            raise ValueError("请先打开 PCB 设计")
        net = params.get("board_net")
        if net is not None:
            index = self.network_combo.findData(net)
            if index < 0:
                raise ValueError("当前设计没有该网络")
            self.network_combo.setCurrentIndex(index)
        if params.get("board_ref"):
            self.canvas.focus_ref(params["board_ref"])
        area = params.get("board_viewport_mm")
        if area is not None:
            if (not isinstance(area, (list, tuple)) or len(area) != 4
                    or any(type(v) not in (int, float) or not isfinite(v) for v in area)
                    or area[2] <= area[0] or area[3] <= area[1]):
                raise ValueError("PCB 视口须为有效的毫米矩形")
            self.canvas.focus_viewport(area)

    def ui_state(self):
        key = self._header.get("mirror_id")
        return {"availability": dict(self.availability),
                "load_timing":{**self._header.get('timing',{}),**self.load_timing,**self.canvas.load_stats},
                "active_mirror_id": key, "active_branch_id": self._header.get("branch_id") or key,
                "routing_run_id":self.routing.active, **self.canvas.ui_state()}
