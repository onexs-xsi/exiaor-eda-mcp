"""Native routing iteration controls and stable local-history presentation."""
from datetime import datetime
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .board_lab.manufacturing import PROFILE, TITLE
from .board_lab.route_experiment import LAYER_ROLES, QUALITY_GOALS
from .board_lab.routing_options import ROUTING_MODES, routing_mode
from .desktop import button, label
from .desktop_interaction import action_state

PREFIX = 'board_lab.experiment.'
_ACTIVE = {'queued','running','cancelling'}
_STATES = {'queued':'等待','running':'运行中','cancelling':'停止中','finished':'完成',
           'cancelled':'已停止','failed':'失败','interrupted':'已中断'}
_MODES = {'short_simple':'优先短网','untried':'试未覆盖网络','pad_escape':'扩大焊盘逃逸',
          'large_window':'扩大绕行区域','partial_links':'接通部分焊盘组','fine_grid':'细网格',
          'cross_layer':'核对跨层通孔','hard_nets':'复查难走网络','shorten':'尝试缩短走线','final_pass':'最终细化',
          'center_contacts':'重接焊盘中心'}
_REASONS = {'pad_layer_disabled':'焊盘所在层不可布线','layer_transition_required':'需要跨层','no_route_layer':'缺少可布层',
            'pair_required':'需成对布线','clearance_or_copper':'净空或铜皮阻塞','pad_escape':'焊盘逃逸受阻',
            'time_budget':'用完时限','via_clearance':'通孔净空不足','grid_capacity':'网格容量不足',
            'input_coverage_or_policy':'覆盖或规则不可用','connectivity':'连接未闭合','no_legal_path':'无合规路径',
            'pour_area_guard':'实填面积受保护','pour_connectivity_guard':'参考平面连通受保护',
            'weak_pad_contact':'走线擦边'}


def failure_text(failure):
    def location(xy):
        return f"({xy[0]:.3f}, {xy[1]:.3f})" if xy else '位置未知'
    point=location(failure['at_mm'])
    if failure.get('end_mm'):
        point+=' → '+location(failure['end_mm'])
    reason=_REASONS.get(failure['reason'],'试验未留存')
    layer=', '.join(failure.get('layers') or ()) or '层未知'
    return f"{failure['net']} · {reason} · {layer} · {point} mm · {failure['suggestion']} ({failure['parameter']})"


def _select(name, options, selected=None):
    control = QComboBox()
    control.setAccessibleName(name)
    control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    control.setMinimumContentsLength(8)
    for key,text in options.items():
        control.addItem(text,key)
    control.setCurrentIndex(max(0,control.findData(selected)))
    return control


class RoutingSettings(QDialog):
    def __init__(self, panel, settings, layers):
        super().__init__(panel)
        self.setWindowTitle('布线与过孔设置')
        self.resize(460, min(620, self.screen().availableGeometry().height()-100))
        column = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameStyle(0)
        body = QWidget()
        options = QVBoxLayout(body)
        options.setContentsMargins(0,0,8,0)
        scroll.setWidget(body)
        column.addWidget(scroll,1)
        form = QFormLayout()
        self.mode = _select('布线模式', ROUTING_MODES, routing_mode(settings.get('routing_mode'),settings['corners']))
        self.mode.setToolTip('圆弧模式按净空选择半径，空间不足时保留折角。')
        form.addRow('布线模式', self.mode)
        self.custom_via = QCheckBox('自定义')
        self.custom_via.setAccessibleName('自定义过孔尺寸')
        self.custom_via.setChecked(settings.get('via_diameter_mm') is not None)
        form.addRow('过孔尺寸', self.custom_via)
        rules = ((panel.page._header.get('rules') or {}).get('sample') or {}).get('via') or {}
        self.diameter = QDoubleSpinBox()
        self.hole = QDoubleSpinBox()
        for widget, text, saved, native, default in (
            (self.diameter,'过孔外径','via_diameter_mm','preferred_diameter_mm',.405),
            (self.hole,'过孔孔径','via_hole_mm','preferred_hole_mm',.305),
        ):
            widget.setAccessibleName(text)
            widget.setDecimals(3)
            widget.setRange(.001, 999.)
            widget.setSingleStep(.005)
            widget.setSuffix(' mm')
            widget.setValue(settings.get(saved) or rules.get(native) or default)
            widget.setEnabled(self.custom_via.isChecked())
            self.custom_via.toggled.connect(widget.setEnabled)
            form.addRow(text, widget)
        self.roles = {}
        for layer in layers:
            uid, name = layer['id'],layer['name']
            if uid in settings['roles']:
                self.roles[uid] = _select(name+'用途',LAYER_ROLES,settings['roles'][uid])
                form.addRow(name,self.roles[uid])
        self.nets = {}
        for key, text in (('reference_nets','参考网络'),('power_nets','供电网络'),('nets','目标网络')):
            edit = QLineEdit(', '.join(settings[key]))
            edit.setAccessibleName(text)
            edit.setPlaceholderText('留空处理全部多焊盘网络' if key=='nets' else '以逗号分隔网络名')
            form.addRow(text,edit)
            self.nets[key] = edit
        self.rounds = QSpinBox()
        self.rounds.setRange(1, 2_147_483_647)
        self.rounds.setValue(settings['iterations'])
        self.rounds.setAccessibleName('迭代轮数')
        form.addRow('迭代轮数',self.rounds)
        self.seconds = QSpinBox()
        self.seconds.setRange(1, 2_147_483_647)
        self.seconds.setSuffix(' 秒')
        self.seconds.setValue(settings['seconds'])
        self.seconds.setAccessibleName('每轮布线时限')
        form.addRow('每轮布线时限',self.seconds)
        self.quality = _select('同布通率时的优化目标',QUALITY_GOALS,settings['quality'])
        form.addRow('质量优先项',self.quality)
        self.fabrication = _select('制板规则',{None:'仅使用原板规则', PROFILE:TITLE},settings.get('manufacturing_profile'))
        form.addRow('制板规则',self.fabrication)
        options.addLayout(form)
        self.vias = QCheckBox('允许满足全部铜层净空要求的通孔')
        self.vias.setChecked(settings['allow_vias'])
        options.addWidget(self.vias)
        self.preview = QCheckBox('第 4 轮起尝试本地铺铜让线')
        self.preview.setChecked(settings['pour_preview'])
        options.addWidget(self.preview)
        self.rebuild = QCheckBox('每轮允许重新铺铜')
        self.rebuild.setChecked(settings.get('rebuild_pours', False))
        self.preview.setEnabled(not self.rebuild.isChecked())
        self.rebuild.toggled.connect(lambda on: self.preview.setEnabled(not on))
        options.addWidget(self.rebuild)
        options.addWidget(label('重铺使用实心直连，并检查已有平面的焊盘连通。','muted',True))
        self.error = label('','muted',True)
        column.addWidget(self.error)
        self.actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        self.actions.button(QDialogButtonBox.StandardButton.Save).setText('保存设置')
        self.actions.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        self.actions.accepted.connect(lambda:panel.save(self))
        self.actions.rejected.connect(self.reject)
        column.addWidget(self.actions)

    def values(self):
        nets = {key:[item.strip() for item in re.split('[,，]',edit.text()) if item.strip()]
                for key,edit in self.nets.items()}
        return {**nets,'roles':{uid:control.currentData() for uid,control in self.roles.items()},
                'iterations':self.rounds.value(),'seconds':self.seconds.value(),'routing_mode':self.mode.currentData(),
                'via_diameter_mm':self.diameter.value() if self.custom_via.isChecked() else None,
                'via_hole_mm':self.hole.value() if self.custom_via.isChecked() else None,
                'allow_vias':self.vias.isChecked(),'quality':self.quality.currentData(),'pour_preview':self.preview.isChecked(),
                'rebuild_pours':self.rebuild.isChecked(),'manufacturing_profile':self.fabrication.currentData()}


class RoutingPanel(QWidget):
    def __init__(self,page,tabs):
        super().__init__(tabs)
        self.page = page
        self.mirror = None
        self.layers = []
        self.profile = None
        self.dialog = None
        self.active = None
        self.connected = False
        self.available = False
        self.pending = set()
        self.follow_run = None
        self.displayed_run = None
        self.round_keys = ()
        self.run_keys = ()
        self.paused_run = None
        self.performance = {}
        self._history_revision = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)
        contents = QVBoxLayout(self)
        contents.setContentsMargins(6,8,6,6)
        contents.setSpacing(5)
        self.settings = button('布线与过孔设置…',self._edit_settings)
        contents.addWidget(self.settings)
        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.start = button('开始迭代',self._start,True)
        self.stop = button('停止',self._stop)
        actions.addWidget(self.start)
        actions.addWidget(self.stop)
        self.pause = button('暂停',lambda:self._send('pause',run_id=self.active) if self.active else self._send('resume',run_id=self.paused_run))
        actions.addWidget(self.pause)
        contents.addLayout(actions)
        self.status = label('打开设计查看布线迭代。','muted',True)
        contents.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setAccessibleName('迭代轮次进度')
        self.progress.setFormat('%v / %m')
        self.progress.hide()
        contents.addWidget(self.progress)
        self.metrics = label('','tiny',True)
        contents.addWidget(self.metrics)
        self.runs = _select('布线运行历史',{})
        self.runs.currentIndexChanged.connect(self.refresh)
        contents.addWidget(self.runs)
        self.follow = QCheckBox('跟随最佳候选')
        self.follow.toggled.connect(self._follow)
        contents.addWidget(self.follow)
        self.history = QListWidget()
        self.history.setWordWrap(True)
        self.history.setAccessibleName('逐轮布线记录')
        self.history.itemActivated.connect(lambda _:self._open_round())
        self.history.currentItemChanged.connect(self._actions)
        contents.addWidget(self.history,1)
        self.open_round = button('打开本轮候选',self._open_round)
        contents.addWidget(self.open_round)
        self.manage_history = button('管理历史…',lambda: page._local('candidate_history',{'action':'preview'}))
        contents.addWidget(self.manage_history)
        tabs.addTab(self,'迭代')
        tabs.currentChanged.connect(lambda index:self.refresh() if tabs.widget(index) is self else None)
        self._actions()

    def set_board(self, header):
        if self.mirror == header.get('mirror_id'):
            # A new view invalidates outstanding reads, even for a sibling branch.
            self.refresh()
            return
        self.mirror = header.get('mirror_id')
        self.layers = header.get('layers', ())
        self.timer.stop()
        self.profile = None
        self.active = None
        self.pending.clear()
        self.follow_run = None
        self.displayed_run = None
        self.round_keys = self.run_keys = ()
        self.follow.setChecked(False)
        blocked = self.runs.blockSignals(True)
        self.runs.clear()
        self.runs.addItem('最近运行',None)
        self.runs.blockSignals(blocked)
        self.history.clear()
        self.metrics.clear()
        self.progress.hide()
        self.paused_run = None
        self.performance = {}
        self.status.setText('正在读取迭代记录…' if self.mirror else '尚未打开设计')
        self.refresh()

    def availability(self, connected, available):
        previous = self.connected
        self.connected = connected
        self.available = available
        if not connected:
            self.timer.stop()
            self.pending.clear()
        elif not previous:
            self.refresh()
        self._actions()

    def _actions(self,*_):
        pending = any(action!='view' for action in self.pending)
        ready = self.connected and self.available and self.profile is not None
        action_state(self.settings,available=ready and not self.active,busy=pending,reason='先打开设计或等待当前迭代完成。')
        self.page.sandbox.routing_settings(self.profile, self.settings.isEnabled())
        action_state(self.start,available=ready and not self.active,busy=pending,reason='先打开设计或等待当前迭代完成。')
        action_state(self.stop,available=self.connected and bool(self.active),busy='cancel' in self.pending,reason='暂无正在运行的迭代。')
        self.pause.setText('暂停' if self.active or not self.paused_run else '继续')
        self.pause.setEnabled(self.connected and bool(self.active or self.paused_run) and not pending)
        item = self.history.currentItem()
        row = item.data(Qt.ItemDataRole.UserRole) if item else None
        if row:
            self.open_round.setText('打开本轮候选' if row.get('state')=='accepted' else '打开当时最佳')
        action_state(self.open_round,available=self.connected and self.available and row is not None,
                     reason='选择一条迭代记录。')
        action_state(self.manage_history,available=self.connected and self.available and bool(self.mirror),
                     busy=pending,reason='先打开 PCB 设计。')

    def _send(self,action,**params):
        if not self.connected or not self.mirror or action in self.pending:
            return
        self.pending.add(action)
        scope = self.page._submit_scope() if action!='view' else {}
        self.page.request.emit(PREFIX+action,{'mirror_id':self.mirror,**params,**scope})
        self._actions()

    def refresh(self,*_):
        self._send('view',run_id=self.runs.currentData(),include_profile=self.profile is None,
                   history_revision=self._history_revision)

    def history_changed(self, *, archived=False):
        self._history_revision += 1
        if archived:
            self.follow.setChecked(False)
            self._select_run(None)
            self._clear_run()
        self.refresh()

    def _clear_run(self):
        self.displayed_run = None
        self.run_snapshot = None
        self.performance = {}
        self.paused_run = None
        self.round_keys = ()
        self.history.clear()
        self.metrics.clear()
        self.progress.hide()
        self.status.setToolTip('')

    def _start(self):
        self.status.setText('正在排队…')
        self._send('start',branch_id=self.page._snapshot_key()[1])

    def _stop(self):
        if self.active:
            self._send('cancel',run_id=self.active)

    def _edit_settings(self):
        if self.dialog:
            return
        self.dialog = RoutingSettings(self,self.profile,self.layers)
        self.dialog.finished.connect(self._close_settings)
        self.dialog.open()

    def _close_settings(self,*_):
        dialog,self.dialog = self.dialog,None
        if dialog:
            dialog.deleteLater()

    def save(self,dialog):
        dialog.actions.setEnabled(False)
        dialog.error.setText('正在保存…')
        self._send('configure',profile=dialog.values())

    def _follow(self,on):
        self.follow_run = self.displayed_run if on else None
        if on:
            self.refresh()

    def _open_round(self):
        item = self.history.currentItem()
        row = item.data(Qt.ItemDataRole.UserRole) if item else None
        if row is not None:
            self.follow.setChecked(False)
            self.page._open_branch(row['branch_id'])

    def response(self,operation,result,params):
        action = operation.removeprefix(PREFIX)
        if params.get('mirror_id')!=self.mirror:
            return
        self.pending.discard(action)
        if action == 'view' and params.get('history_revision', 0) != self._history_revision:
            self.refresh()
            return
        if result.get('state')=='rejected':
            self.fail(operation,'当前协同模式限制布线操作。')
            return
        if action=='configure':
            self.profile = result['profile']
            if self.dialog:
                self.dialog.accept()
            self.status.setText('布线设置已保存。')
        elif action in ('start','resume'):
            self.active = result['job_id']
            self._select_run(None)
            self.follow.setChecked(True)
            self.follow_run = self.active
            self.refresh()
        elif action in ('cancel','pause'):
            self.refresh()
        else:
            self._display(result,params.get('run_id'))
        self._actions()

    def fail(self,operation,message):
        action = operation.removeprefix(PREFIX)
        self.pending.discard(action)
        self.status.setText(message)
        if action=='configure' and self.dialog:
            self.dialog.actions.setEnabled(True)
            self.dialog.error.setText(message)
        if self.active and self.connected:
            self.timer.start(3000)
        self._actions()

    def _select_run(self,key):
        blocked = self.runs.blockSignals(True)
        self.runs.setCurrentIndex(max(0,self.runs.findData(key)))
        self.runs.blockSignals(blocked)

    def _display(self,data,requested):
        self.profile = data.get('profile',self.profile)
        if self.active and self.follow_run==self.active and not any(row['id']==self.active for row in data['runs']):
            self.timer.start(150)
            return
        self.active = data['active_run_id']
        key = self.runs.currentData()
        keys = tuple((row['id'],row['state'],row.get('result_state')) for row in data['runs'])
        if keys!=self.run_keys:
            blocked = self.runs.blockSignals(True)
            self.runs.clear()
            self.runs.addItem('最近运行',None)
            for row in data['runs']:
                when = datetime.fromtimestamp(row['submitted_at']).strftime('%m-%d %H:%M')
                caption='已暂停' if row.get('result_state')=='paused' else _STATES[row['state']]
                self.runs.addItem(f"{when} · {caption}",row['id'])
            self.runs.setCurrentIndex(max(0,self.runs.findData(key)))
            self.runs.blockSignals(blocked)
            self.run_keys = keys
        if requested!=key or (key is not None and self.runs.findData(key)<0):
            self.timer.start(75)
            return
        run = data.get('run')
        if not run:
            self._clear_run()
            self.status.setText('暂无布线迭代。')
            if self.isVisible():
                self.timer.start(2500)
            return
        self.displayed_run = run['id']
        self.run_snapshot = run
        self.performance = run.get('performance') or {}
        self.paused_run = run['id'] if (run.get('result') or {}).get('state')=='paused' else None
        progress = run.get('progress') or {}
        job_state = run['state']
        metrics = progress.get('best') or (run.get('result') or {}).get('best')
        stage = {'baseline':'测量源板','plan':'选择目标网络','route':'正在布线','check':'复核本轮 DRC','checked':'本轮复核结束'}
        phase = stage.get(progress.get('phase'),'') if job_state=='running' else ''
        network = progress.get('network') if progress.get('phase')=='route' and job_state=='running' else ''
        state_label='已暂停' if self.paused_run else '等待本轮结束后暂停' if run.get('pause_requested') else _STATES[job_state]
        origin=run['parameters'].get('resume_from')
        self.status.setText(' · '.join(part for part in (state_label,phase,network,'续自 '+origin[:7] if origin else None,run.get('error')) if part))
        if self.paused_run: self.status.setText('已暂停 · 可从本轮最佳候选继续')
        elif run.get('pause_requested'): self.status.setText('正在完成本轮，随后暂停')
        actual_profile = run['parameters']['profile']
        mode = ROUTING_MODES[routing_mode(actual_profile.get('routing_mode'),actual_profile['corners'])]
        diameter, hole = actual_profile.get('via_diameter_mm'), actual_profile.get('via_hole_mm')
        self.status.setToolTip(f"{actual_profile['iterations']} 轮 · 每轮 {actual_profile['seconds']} 秒 · {mode}"
                               + (f' · 过孔 {diameter:.3f} / {hole:.3f} mm' if diameter is not None else '')
                               + (' · 含本地重铺' if actual_profile.get('rebuild_pours') else
                                  ' · 含本地让线预览' if actual_profile['pour_preview'] else '')
                               + (f' · {TITLE}' if actual_profile.get('manufacturing_profile') == PROFILE else ''))
        self.progress.show()
        self.progress.setRange(0,progress.get('total') or run['parameters']['profile']['iterations'])
        self.progress.setValue(progress.get('finished_rounds',0))
        if metrics:
            strict = 'electrically_connected_nets' in metrics
            completion_label = '规范布通' if strict else '历史电气连通'
            contact_label = '焊盘未居中' if strict else '历史擦边'
            self.metrics.setText(f"{completion_label} {metrics['connected_nets']}/{metrics['target_nets']} · {metrics['net_percent']:.1f}%\n"
                                 f"待接 {metrics['open_connections']} · {metrics['track_length_mm']:.2f} mm · 过孔 {metrics['via_count']}\n"
                                 f"DRC 致命 {metrics['drc']['fatal']} · 错误 {metrics['drc']['error']}"
                                 + (f"\n{contact_label} {metrics['weak_pad_contacts']} · 居中 {metrics['centered_pads']}"
                                    if 'weak_pad_contacts' in metrics else ''))
        self._history(run)
        if self.follow.isChecked() and run['id']==self.follow_run and self.available:
            branch = progress.get('best_branch_id')
            if branch and branch!=self.page._snapshot_key()[1]:
                self.page._open_branch(branch)
        if self.active:
            self.timer.start(850)
        elif self.isVisible():
            self.timer.start(2500)

    def _history(self,run):
        rows = run['rounds']
        keys = (run['id'],*((row['round'],row['state'],row['best_branch_id']) for row in rows))
        if keys==self.round_keys:
            return
        selected = self.history.currentItem()
        selection = (selected.data(Qt.ItemDataRole.UserRole) or {}).get('round') if selected and self.round_keys and self.round_keys[0]==run['id'] else None
        self.history.clear()
        self.round_keys = keys
        for row in rows:
            state = {'accepted':'接受','rejected':'拦截','unchanged':'保持'}[row['state']]
            mode = _MODES[row['strategy']['mode']]
            metrics = row['best']
            before,trial = row.get('before') or {}, row.get('trial') or {}
            elapsed = row.get('elapsed_s')
            time_text = f'   {elapsed:.1f} s' if elapsed is not None else ''
            sequence = ' → '.join(str(m.get('open_connections','—')) for m in (before,trial,metrics))
            item = QListWidgetItem(f"第 {row['round']} 轮 · {state}{time_text}   {mode}\n待接（轮前 → 试验 → 留存）  {sequence}",self.history)
            findings = '、'.join(f'{_REASONS.get(key,key)} {count}' for key,count in row['findings'].items())
            manufacture = row.get('new_manufacturing_errors',0)
            contact = ' → '.join(str(m.get('weak_pad_contacts','—')) for m in (before,trial,metrics))
            item.setToolTip(' · '.join(v for v in (mode,'焊盘未居中 '+contact,f"尝试 {row.get('attempted_nets','—')} 个网络",
                                                  f"新增 DRC 错误 {row.get('new_drc_errors',0)}",findings,'、'.join(row['problem_nets']),
                                                  f'新增制板问题 {manufacture} 项' if manufacture else '') if v))
            if row.get('network_failures'):
                item.setToolTip(item.toolTip()+'\n'+'\n'.join(failure_text(r) for r in row['network_failures']))
            item.setData(Qt.ItemDataRole.UserRole,{'round':row['round'],'branch_id':row['best_branch_id'],'state':row['state']})
            if selection==row['round']:
                self.history.setCurrentItem(item)
