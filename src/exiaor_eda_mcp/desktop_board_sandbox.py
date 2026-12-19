"""Qt controls for local candidate edits and board analysis."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .desktop import button, label
from .desktop_interaction import action_state
from .board_lab.history import MAX_CANDIDATE_NAME
from .board_lab.manufacturing import PROFILE
from .board_lab.routing_options import ROUTING_MODES, routing_mode

_ACTIONS = {'rule_place':'规则摆放','rule_route':'规则布线','key_layout':'键盘布局','move':'移动','flip':'翻面','align':'对齐','distribute':'等距','lock':'锁定',
            'ripup':'拆线','route':'布线','via':'放置通孔','repour':'重新铺铜',
            'differential':'差分成对布线','match_length':'等长调谐','clean_routes':'整理走线',
            'explore':'探索','merge':'合并','route-iteration':'布线迭代','fabrication-repair':'制板净空修复',
            'pad-contact-repair':'焊盘居中修复'}
_DRC_LABELS = {
    'short':'短路','open':'未连通','copper_clearance':'铜皮净空','track_width_min':'线宽偏小',
    'via_in_pad_connectivity':'焊盘与盘中过孔间隙','poured_island_connectivity':'实填覆铜分岛间隙',
    'board_outline_slot_clearance':'板框到槽区间距',
    'poured_board_edge':'实填覆铜越过板框',
    'track_width_max':'线宽偏大','copper_board_edge':'铜到板边','annular_ring':'过孔环宽',
    'drill_clearance':'钻孔间距','copper_keepout':'禁布区','component_overlap':'器件重叠',
    'component_envelope_overlap':'器件包络交叠','component_envelope_board_edge':'器件包络越板边',
    'component_envelope_drill_overlap':'器件包络与孔交叠','component_envelope_keepout':'器件包络与禁区交叠',
    'unassigned_copper_contact':'无网铜皮接触','silkscreen_pad':'丝印压焊盘','silkscreen_edge':'丝印越板边',
    'differential_length':'差分长度','differential_gap':'差分间距','length_mismatch':'等长组长度',
    'fab_annular_ring':'制板环宽','fab_routed_edge':'铣边铜距','fab_track_width':'制板线宽',
    'fab_copper_clearance':'制板铜距','fab_via_drill':'过孔孔径','fab_via_diameter':'过孔外径',
    'fab_hole_pitch':'制板孔距','fab_hole_to_copper':'钻孔到异网铜','fab_via_in_pad':'贴片焊盘内过孔',
    'fab_npth_width':'非镀孔或槽宽',
}
_LEVELS={'fatal':'致命','error':'错误','warning':'提示','info':'信息'}
_MEASURED_GAPS={'board_outline_slot_clearance','via_in_pad_connectivity','poured_island_connectivity'}


def _combo(name, values):
    out=QComboBox()
    out.setAccessibleName(name)
    out.setMinimumContentsLength(7)
    out.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    for title,value in values:
        out.addItem(title,value)
    out.currentIndexChanged.connect(lambda: out.setToolTip(out.currentText()))
    return out


def _value(name, low, high, step, default=0):
    out=QDoubleSpinBox()
    out.setAccessibleName(name)
    out.setRange(low,high)
    out.setDecimals(2)
    out.setSingleStep(step)
    out.setValue(default)
    return out


def _buttons(*items):
    row=QHBoxLayout()
    row.setSpacing(4)
    for widget in items:
        row.addWidget(widget)
    return row


class BoardSandbox:
    def __init__(self, page, tabs):
        self.page=page
        self.waypoints=[]
        self.guide_net=''
        self.picked_track={}
        self._branches={}
        self._branch_view=None
        self.retention_dialog=None
        edits=QWidget()
        edit_column=QVBoxLayout(edits)
        edit_column.setContentsMargins(6,8,6,8)
        self.branch_list=_combo('本地候选',[('原板基准','')])
        self.open_branch=button('打开',lambda:page._open_branch(self.branch_list.currentData() or None))
        self.undo=button('上一步',lambda:page._open_branch((page._header.get('candidate') or {}).get('parent_id')))
        self.retention=button('保留设置…',self._edit_retention)
        edit_column.addWidget(label('本地候选','cardTitle'))
        edit_column.addWidget(self.branch_list)
        edit_column.addLayout(_buttons(self.open_branch,self.undo))
        edit_column.addWidget(self.retention)
        self.components=QListWidget()
        self.components.setAccessibleName('布局器件，可多选')
        self.components.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.components.setFixedHeight(92)
        self.components.itemSelectionChanged.connect(page._actions)
        edit_column.addWidget(label('布局器件','tiny'))
        edit_column.addWidget(self.components)
        self.drag_mode=button('拖动器件',lambda:None)
        self.drag_mode.setCheckable(True)
        self.drag_mode.toggled.connect(lambda on:self._mode('move',on))
        edit_column.addWidget(self.drag_mode)
        self.x=_value('水平位移毫米',-500,500,.1)
        self.y=_value('垂直位移毫米',-500,500,.1)
        self.turn=_value('逆时针旋转角度',-360,360,15,90)
        self.grid=_value('吸附网格毫米',0,5,.05,.05)
        measure_fields=QWidget()
        measure_fields.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        measures=QFormLayout(measure_fields)
        measures.setContentsMargins(0,0,0,0)
        for name,field in (('ΔX mm',self.x),('ΔY mm',self.y),('旋转 °',self.turn),('网格 mm',self.grid)):
            measures.addRow(name,field)
        edit_column.addWidget(measure_fields)
        self.move=button('平移',lambda:self.place('move',dx_mm=self.x.value(),dy_mm=self.y.value()))
        self.rotate=button('旋转',lambda:self.place('move',rotation_deg=self.turn.value()))
        self.flip=button('翻面',lambda:self.place('flip'))
        self.lock=button('锁定',lambda:self.place('lock',locked=True))
        self.unlock=button('解锁',lambda:self.place('lock',locked=False))
        self.align=button('对齐',lambda:self.place('align',alignment=self.axis.currentData()))
        self.distribute=button('等距',lambda:self.place('distribute',alignment=self.axis.currentData()))
        self.axis=_combo('对齐方向',[('X 轴','center_x'),('Y 轴','center_y')])
        edit_column.addLayout(_buttons(self.move,self.rotate,self.flip))
        edit_column.addLayout(_buttons(self.lock,self.unlock))
        edit_column.addWidget(self.axis)
        edit_column.addLayout(_buttons(self.align,self.distribute))
        edit_column.addWidget(label('布线','cardTitle'))
        self.net_status=label('从上方选择一个网络','tiny',True)
        edit_column.addWidget(self.net_status)
        self.vias=QCheckBox('允许换层')
        self.vias.setChecked(True)
        self.route_options=button('布线与过孔设置…',lambda:page.routing.settings.click())
        self.route_summary=label('线条 45° · 过孔取网络规则','tiny',True)
        edit_column.addWidget(self.route_options)
        edit_column.addWidget(self.route_summary)
        edit_column.addWidget(self.vias)
        self.rebuild=QCheckBox('布线或放通孔后重铺')
        self.rebuild.setToolTip('按可用的实心定义重新铺铜，同时核对已有平面连通。')
        edit_column.addWidget(self.rebuild)
        self.via_mode=button('放置通孔',lambda:None)
        self.via_mode.setCheckable(True)
        self.via_mode.toggled.connect(lambda on:self._mode('via',on))
        self.repour=button('重新铺铜',lambda:page._local('repour',{}))
        edit_column.addLayout(_buttons(self.via_mode,self.repour))
        self.guide=button('画走廊',lambda:None)
        self.guide.setCheckable(True)
        self.guide.toggled.connect(lambda on:self._mode('guide',on))
        self.clear_guide=button('清除',self._clear_guide)
        edit_column.addLayout(_buttons(self.guide,self.clear_guide))
        self.guide_width=_value('走廊宽度毫米',.1,20,.1,1)
        widths=QFormLayout()
        widths.addRow('走廊 mm',self.guide_width)
        edit_column.addLayout(widths)
        self.route=button('布通网络',lambda:self._route(False),True)
        self.ripup=button('拆选中线',lambda:self._route(True))
        edit_column.addLayout(_buttons(self.route,self.ripup))
        self.high_speed=button('高级布线…',self._signal_dialog)
        self.clean=button('整理走线',self._clean_routes)
        edit_column.addLayout(_buttons(self.high_speed,self.clean))
        self.signal_receipt=label('', 'tiny', True)
        edit_column.addWidget(self.signal_receipt)
        edit_column.addStretch()
        scroller=QScrollArea()
        scroller.setWidgetResizable(True)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroller.setFrameStyle(0)
        scroller.setWidget(edits)
        tabs.addTab(scroller,'实验')

        analysis=QWidget()
        results=QVBoxLayout(analysis)
        results.setContentsMargins(6,8,6,6)
        self.drc=button('运行 DRC',lambda:self._analyze('drc'),True)
        self.fabrication=button('制板校核',lambda:page._local('drc',{'manufacturing_profile':PROFILE}))
        results.addLayout(_buttons(self.drc,self.fabrication))
        self.return_net=_combo('参考网络',[])
        self.return_path=button('参考铜检查',self._check_reference)
        self.return_net.currentIndexChanged.connect(page._actions)
        results.addLayout(_buttons(self.return_net,self.return_path))
        self.contacts=button('接点检查',lambda:page._local('drc',{'pad_contacts':True}))
        results.addWidget(self.contacts)
        self.preset=_combo('评分场景',[('通用','general'),('功率','power'),('高速','highspeed'),('紧凑','compact')])
        results.addWidget(self.preset)
        self.score=button('评分',lambda:self._analyze('score'))
        self.compare=button('对比',lambda:self._analyze('compare'))
        results.addLayout(_buttons(self.score,self.compare))
        self.pours=button('铺铜检查',lambda:self._analyze('pours'))
        self.plan=button('离线提议',lambda:page._local('apply_plan',{'source_fingerprint':page._header.get('source_fingerprint')}))
        results.addLayout(_buttons(self.pours,self.plan))
        self.report=QListWidget()
        self.report.setWordWrap(True)
        self.report.setAccessibleName('本地 PCB 核验结果')
        self.report.itemActivated.connect(self._jump)
        self.report.addItem('打开设计后可运行本地核验。')
        results.addWidget(self.report,1)
        tabs.addTab(analysis,'核验')
        self.branch_list.currentIndexChanged.connect(page._actions)
        page.canvas.moved_component.connect(self._moved)
        page.canvas.guide_point.connect(self._guide_point)
        page.canvas.via_point.connect(self._via_point)
        page.measure_button.toggled.connect(self._measuring)

    def _mode(self, mode, on):
        if on:
            for name, control in (('move',self.drag_mode),('guide',self.guide),('via',self.via_mode)):
                if name != mode:
                    control.setChecked(False)
            self.page.measure_button.setChecked(False)
            if mode=='guide':
                net=self.page.network_combo.currentData()
                if self.guide_net!=net:
                    self.waypoints.clear()
                    self.page.canvas.set_guide(())
                self.guide_net=net
            if mode=='via':
                self.page.feedback.setText('在画布单击通孔位置。'+self.route_summary.text())
        self.page.canvas.set_editing_mode(mode if on else '')

    def _measuring(self, on):
        if on:
            self.drag_mode.setChecked(False)
            self.guide.setChecked(False)
            self.via_mode.setChecked(False)

    def _clear_guide(self):
        self.guide.setChecked(False)
        self.waypoints.clear()
        self.page.canvas.set_guide(())
        self.page._actions()

    def _guide_point(self, point):
        if len(self.waypoints)<256:
            self.waypoints.append(point)
            self.page.canvas.set_guide(self.waypoints)
        self.page._actions()

    def _via_point(self, point):
        self.via_mode.setChecked(False)
        self.page._local('route',{'action':'via','nets':[self.page.network_combo.currentData()],
                                  'at_mm':point,'rebuild_pours':self.rebuild.isChecked()})

    def _moved(self, item, dx, dy):
        self.select_item(item)
        self.place('move',dx_mm=dx,dy_mm=dy)

    def select_item(self, data):
        self.picked_track=data if data.get('kind') in ('track','via') else {}
        uid=data.get('id') if data.get('kind')=='component' else data.get('owner_id')
        if uid:
            for i in range(self.components.count()):
                row=self.components.item(i)
                if row.data(Qt.ItemDataRole.UserRole)==uid:
                    if not row.isSelected():
                        self.components.setCurrentItem(row)
                    break
        self.page._actions()

    def selected(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.components.selectedItems()]

    def place(self, action, **params):
        self.page._local('place',{'action':action,'component_ids':self.selected(),'grid_mm':self.grid.value(),**params})

    def _route(self, remove):
        if remove:
            self.page._local('route',{'action':'ripup','feature_ids':[self.picked_track['id']]})
            return
        net=self.page.network_combo.currentData()
        self.guide.setChecked(False)
        params={'nets':[net],'allow_vias':self.vias.isChecked(),
                'rebuild_pours':self.rebuild.isChecked()}
        if self.guide_net==net and len(self.waypoints)>1:
            params.update(guide=self.waypoints[:],guide_width_mm=self.guide_width.value())
        self.page._local('route',params)

    def _signal_dialog(self):
        from .desktop_signal_routing import SignalRoutingDialog
        dialog=SignalRoutingDialog(self.page)
        if dialog.exec():
            self.page._local('route',dialog.params)

    def _clean_routes(self):
        net=self.page.network_combo.currentData()
        self.page._local('route',{'action':'clean_routes','nets':[net] if net else [],'timeout_s':30})

    def routing_settings(self, profile, enabled):
        profile=profile or {}
        mode=ROUTING_MODES[routing_mode(profile.get('routing_mode'),profile.get('corners',45))]
        diameter,hole=profile.get('via_diameter_mm'),profile.get('via_hole_mm')
        dimensions='过孔取网络规则' if diameter is None else f'过孔 {diameter:.3f} / {hole:.3f} mm'
        self.route_summary.setText(f'{mode} · {dimensions}')
        action_state(self.route_options,available=enabled,reason='先打开设计或等待当前迭代完成。')

    def _analyze(self, kind):
        params={'preset':self.preset.currentData()} if kind in ('compare','score') else {}
        self.page._local(kind,params)

    def _check_reference(self):
        self.page._local('drc',{'return_paths':{'reference_net':self.return_net.currentData(),
                                                'signal_nets':[self.page.network_combo.currentData()]}})

    def state(self, ready, busy, branch):
        count=len(self.selected())
        net=self.page.network_combo.currentData()
        self.net_status.setText(net or '从上方选择一个网络')
        self.net_status.setToolTip(net or '')
        self.components.setEnabled(ready and not busy)
        self.branch_list.setEnabled(ready and not busy)
        self.rebuild.setEnabled(ready and not busy)
        self.return_net.setEnabled(ready and not busy)
        reference=self.return_net.currentData()
        for button_,allowed,reason in (
            (self.open_branch,(self.branch_list.currentData() or None)!=branch,'选择另一个候选。'),
            (self.undo,bool(branch),'当前是原板基准。'),
            (self.retention,bool(self.branch_list.currentData()),'先选择一个本地候选。'),
            (self.move,count>0,'先选择器件。'),(self.rotate,count>0,'先选择器件。'),
            (self.flip,count>0,'先选择器件。'),(self.lock,count>0,'先选择器件。'),
            (self.unlock,count>0,'先选择器件。'),(self.align,count>=2,'请选择至少两个器件。'),
            (self.distribute,count>=3,'请选择至少三个器件。'),(self.drag_mode,True,''),
            (self.guide,bool(net),'请选择网络。'),(self.clear_guide,bool(self.waypoints),'还没有走廊。'),
            (self.via_mode,bool(net),'先选择通孔所属网络。'),
            (self.repour,bool((self.page._header.get('copper_pours') or {}).get('defined')),'没有铺铜定义。'),
            (self.route,bool(net),'请选择网络。'), (self.high_speed,True,''), (self.clean,True,''),
            (self.ripup,bool(self.picked_track and not self.picked_track.get('locked')),'从画布选择一条未锁定走线或过孔。'),
            (self.drc,True,''),(self.fabrication,True,''),(self.contacts,True,''),
            (self.return_path,bool(net and reference and net!=reference),'从上方选择信号网络，并选择不同的参考网络。'),
            (self.score,True,''),(self.compare,bool(branch),'先打开本地候选。'),
            (self.pours,True,''),(self.plan,bool(branch),'先打开本地候选。'),
        ):
            action_state(button_,available=bool(ready and allowed),busy=busy,reason=reason or '先打开 PCB 设计。')
        if not ready:
            self.drag_mode.setChecked(False)
            self.guide.setChecked(False)
        if not ready or not net or busy:
            self.via_mode.setChecked(False)

    def load(self, features, branch, preserve):
        receipt=(self.page._header.get('candidate') or {}).get('result') or {}
        paths=receipt.get('paths',{})
        detail=' · '.join(f"{net} {p['length_mm']:.4f} mm" for net,p in paths.items())
        if paths:
            detail+=f"\\n长度差 {receipt['spread_mm']:.4f} / {receipt['tolerance_mm']:.4f} mm"
            if receipt.get('gap_mm') is not None:
                detail+=f" · 干线铜距 {receipt['trunk_gap_mm']:.4f} mm"
        if receipt.get('operation')=='clean_routes':
            detail=f"未居中接点 {receipt['weak_before']} → {receipt['weak_after']} · 台阶 {receipt['style_before']['stair_steps']} → {receipt['style_after']['stair_steps']}"
        self.signal_receipt.setText(detail)
        self.signal_receipt.setVisible(bool(detail))
        selected=set(self.selected()) if preserve else set()
        self.picked_track={}
        if not preserve:
            self._clear_guide()
        self.report.clear()
        self.report.addItem('运行 DRC 或评分以核验当前候选。' if branch else '运行 DRC 或评分以建立基线。')
        reference=self.return_net.currentData() if preserve else None
        blocked=self.return_net.blockSignals(True)
        self.return_net.clear()
        self.return_net.addItem('参考网络','')
        for name in self.page._header.get('nets',()):
            self.return_net.addItem(name,name)
        self.return_net.setCurrentIndex(max(0,self.return_net.findData(reference or 'GND')))
        self.return_net.blockSignals(blocked)
        self.return_net.setToolTip(self.return_net.currentText())
        blocked=self.components.blockSignals(True)
        self.components.clear()
        rows=sorted((f for f in features if f['kind']=='component'),key=lambda f:f['ref'])
        for f in rows:
            item=QListWidgetItem(f['ref']+(' · 锁定' if f['locked'] else ''),self.components)
            item.setData(Qt.ItemDataRole.UserRole,f['id'])
            item.setSelected(f['id'] in selected)
        self.components.blockSignals(blocked)

    def branches(self, listing, current):
        scope=listing['mirror_id'],current
        selected=self.branch_list.currentData() if scope==self._branch_view else current
        self._branch_view=scope
        self._branches={row['branch_id']:row for row in listing['items']}
        if row:=listing.get('current'):
            self._branches[row['branch_id']]=row
        self.branch_list.blockSignals(True)
        self.branch_list.clear()
        self.branch_list.addItem('原板基准','')
        for uid,row in self._branches.items():
            name=_ACTIONS.get(row['operation'],row['operation'])
            if retained:=row.get('retained_name'):
                text=f'已保留 · {retained}'
            else:
                text=f'{name} · {uid[:7]}'
                if row.get('archived'):
                    text=f'已归档 · {text}'
            self.branch_list.addItem(text,uid)
            self.branch_list.setItemData(self.branch_list.count()-1,f'{text}\n候选 {uid}',Qt.ItemDataRole.ToolTipRole)
        index=self.branch_list.findData(selected or '')
        self.branch_list.setCurrentIndex(index if index>=0 else max(0,self.branch_list.findData(current or '')))
        self.branch_list.blockSignals(False)
        self.branch_list.setToolTip(self.branch_list.currentText())

    def _edit_retention(self):
        row=self._branches.get(self.branch_list.currentData())
        if not row or self.retention_dialog:
            return
        branch=row['branch_id']
        dialog=QDialog(self.page)
        self.retention_dialog=dialog
        dialog.setWindowTitle(f'候选保留设置 · {branch[:7]}')
        dialog.setMinimumWidth(350)
        layout=QVBoxLayout(dialog)
        keep=QCheckBox('清理历史时保留此候选')
        keep.setChecked(True)
        layout.addWidget(keep)
        name=QLineEdit(row.get('retained_name') or f"{_ACTIONS.get(row['operation'],row['operation'])} {branch[:7]}")
        name.setMaxLength(MAX_CANDIDATE_NAME)
        name.setAccessibleName('候选名称')
        fields=QFormLayout()
        fields.addRow('候选名称',name)
        layout.addLayout(fields)
        status=label('','muted',True)
        status.setMinimumHeight(22)
        layout.addWidget(status)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        save=buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText('保存设置')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        layout.addWidget(buttons)

        def update():
            name.setEnabled(keep.isChecked())
            save.setEnabled(not keep.isChecked() or bool(name.text().strip()))

        def submit():
            action='retain' if keep.isChecked() else 'release'
            save.setEnabled(False)
            name.setReadOnly(True)
            keep.setEnabled(False)
            status.setText('正在保存…')
            if not self.page._local('candidate_history',{'action':action,'target_branch_id':branch,'name':name.text()}):
                failed('等待画布加载或恢复连接后再保存。')

        def finish(_):
            self.retention_dialog=None
            dialog.deleteLater()

        def failed(message):
            keep.setEnabled(True)
            name.setReadOnly(False)
            status.setText(message)
            update()

        dialog.show_error=failed
        keep.toggled.connect(update)
        name.textChanged.connect(update)
        buttons.accepted.connect(submit)
        buttons.rejected.connect(dialog.reject)
        dialog.finished.connect(finish)
        name.selectAll()
        name.setFocus()
        dialog.open()

    def show_history(self, info):
        box=QMessageBox(self.page)
        box.setWindowTitle('管理迭代历史')
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"当前设计 · {info['retained_count']} 个已保留候选")
        detail=(f"清理会归档 {info['candidate_count']} 个普通候选和 {info['run_count']} 次迭代，并回到原板基准。"
                f"\n可恢复的历史有 {info['archived_candidate_count']} 个候选、{info['archived_run_count']} 次迭代。")
        if info['active_run']:
            detail+='\n当前迭代结束后可以清理。'
        box.setInformativeText(detail)
        archive=box.addButton('清理并回到原板基准',QMessageBox.ButtonRole.DestructiveRole)
        archive.setEnabled(not info['active_run'] and bool(info['candidate_count'] or info['run_count']))
        restore=box.addButton('恢复历史',QMessageBox.ButtonRole.ActionRole)
        restore.setEnabled(bool(info['archived_candidate_count'] or info['archived_run_count']))
        cancel=box.addButton('取消',QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)

        def finish(_):
            clicked=box.clickedButton()
            box.deleteLater()
            if clicked is archive:
                values={'action':'archive','preview_token':info['preview_token']}
            elif clicked is restore:
                values={'action':'restore'}
            else:
                return
            if not self.page._local('candidate_history',values):
                self.page.feedback.setText('等待画布加载或恢复连接后，再打开历史管理。')

        box.finished.connect(finish)
        box.open()

    def retention_result(self, error=None):
        if self.retention_dialog:
            if error:
                self.retention_dialog.show_error(error)
            else:
                self.retention_dialog.accept()

    def show_drc(self, result):
        self.report.clear()
        if contacts:=result.get('pad_contacts'):
            self.report.addItem(f"焊盘未居中 {contacts['weak_contacts']} 处 · 居中 {contacts['centered_pads']} 个焊盘")
            self.report.addItem(contacts['scope'])
            for row in contacts['items']:
                ref='.'.join(value for value in (row['ref'],row['number']) if value)
                text=(f"{ref or row['pad_id']} · {row['net']}\n"
                      f"中心线入铜 {row['inside_mm']:.3f} mm · 铜交叠 {row['overlap_mm2']:.6f} mm²")
                item=QListWidgetItem(text,self.report)
                item.setData(Qt.ItemDataRole.UserRole,row)
            if contacts['next_offset'] is not None:
                self.report.addItem(f"其余 {contacts['weak_contacts']-len(contacts['items'])} 处可分页查看。")
            return
        if fabrication:=result.get('manufacturing'):
            self.report.addItem(fabrication['title'])
            self.report.addItem(f"本地改动 {fabrication['routing_findings']} 项 · 源几何 {fabrication['fixed_findings']} 项")
            self._show_findings(fabrication)
            return
        if paths:=result.get('return_paths'):
            self._show_return_paths(paths)
            return
        counts=result['checks']
        self.report.addItem(f"{counts['fatal']} 致命 · {counts['error']} 错误 · {counts['warning']} 提示")
        self._show_findings(result)

    def _show_findings(self, result):
        if not result['total']:
            self.report.addItem('本地几何检查未发现问题。')
        layers={layer['id']:layer['name'] for layer in self.page._header.get('layers',())}
        for row in result['violations']:
            name=_DRC_LABELS.get(row['code'],row['code'])
            origin={'local':'本地改动','source':'源几何'}.get(row.get('origin'),_LEVELS[row['severity']])
            title=f"{origin} · {name}"
            details=[*row.get('refs',()),*row['nets']]
            if row.get('origin') and row.get('layer') in layers:
                details.append(layers[row['layer']])
            if (row.get('origin') or row['code'] in _MEASURED_GAPS) and row.get('measured') is not None:
                gap=f"{row['measured']:.3f} mm"
                if row.get('required') is not None:
                    gap+=f" / 要求 ≥ {row['required']:.3f} mm"
                details.append(gap)
            suffix=' · '.join(details)
            item=QListWidgetItem(f'{title}\n{suffix}' if suffix else title,self.report)
            item.setData(Qt.ItemDataRole.UserRole,row)
            item.setToolTip(title if not row.get('at_mm') else f"{title}  ({row['at_mm'][0]:.3f}, {row['at_mm'][1]:.3f}) mm")
        if result['next_offset'] is not None:
            self.report.addItem(f"显示前 {len(result['violations'])} 项，其余 {result['total']-len(result['violations'])} 项可分页查看。")
        for text in result['limitations']:
            self.report.addItem(text)

    def _show_return_paths(self, paths):
        layers={layer['id']:layer['name'] for layer in self.page._header.get('layers',())}
        for signal in paths['signals']:
            self.report.addItem(f"{signal['net']} · 参考 {paths['reference_net']} · {signal['via_count']} 个过孔")
            if not signal['layers']:
                self.report.addItem('当前网络没有可量测的走线。')
            for row in signal['layers']:
                layer=layers.get(row['layer'],row['layer'])
                self.report.addItem(f"{layer} · 线长 {row['route_mm']:.3f} mm")
                for reference in row['references']:
                    name=layers.get(reference['layer'],reference['layer'])
                    content=(f"{name} · 覆盖 {reference['covered_mm']:.3f} mm · 无覆盖 {reference['uncovered_mm']:.3f} mm"
                             f"\n同一铜岛 {reference['single_island_mm']:.3f} mm · 连参考焊盘 {reference['pad_tied_mm']:.3f} mm"
                             f" · 实填未知 {reference['unavailable_mm']:.3f} mm")
                    item=QListWidgetItem(content,self.report)
                    item.setData(Qt.ItemDataRole.UserRole,reference)
        for text in paths['limitations']:
            self.report.addItem(text)

    def _jump(self, item):
        row=item.data(Qt.ItemDataRole.UserRole) or {}
        if row.get('at_mm'):
            self.page.canvas.focus_point(row['at_mm'])

    def show_pours(self, rows):
        self.report.clear()
        if not rows:
            self.report.addItem('当前设计没有铺铜定义。')
        layers = {layer['id']: layer['name'] for layer in self.page._header['layers']}
        for row in rows:
            self.report.addItem(f"{row['name'] or row['net']} · {layers[row['layer']]}")
            if row['fill_state'] in ('captured','preview','rebuilt','rebuilt_empty'):
                mode = {'captured':'原板实填','preview':'本地让线','rebuilt':'本地重铺',
                        'rebuilt_empty':'本地重铺无铜岛'}[row['fill_state']]
                self.report.addItem(f"{mode} {row['filled_mm2']:.3f} mm² · {len(row['island_areas_mm2'])} 个铜岛")
                if row['filled_outside_board_mm2'] > .000001:
                    self.report.addItem(f"实填越板框 {row['filled_outside_board_mm2']:.3f} mm²")
            else:
                self.report.addItem('缺少实填数据')
            if row['definition_outside_board_mm2']:
                self.report.addItem(f"定义边界伸出板框 {row['definition_outside_board_mm2']:.3f} mm²")

    def show_plan(self, result):
        self.report.clear()
        title = '可离线审阅' if result['ready_for_review'] else '离线提议受阻'
        self.report.addItem(f"{title} · {result['edit_count']} 个图元有变更")
        self.report.addItem(f"新增或加重的错误 {len(result['regressions'])} · 缺失实填保护区 {len(result['unavailable_fill_guards'])}")
        if result['changed_pours']:
            self.report.addItem('候选含铺铜图形变更，仅供本地核验。')
        for row in result['pour_impacts']:
            self.report.addItem(f"受影响铺铜 · {row['net']} · {row['layer']}")
        self.report.addItem(f"离线提议编号 {result['plan_id']}")

    def show_score(self, score, delta=None):
        self.report.clear()
        value=score['score']
        state='触发硬否决' if score['vetoed'] else '评分'
        self.report.addItem(f'{state} · {value:g} / 100' if value is not None else '暂无可加权的指标')
        self.report.addItem(f"完整指标 {score['complete_metrics']} / {score['total_metrics']}")
        if delta:
            self.report.addItem(f"线长 {delta['track_length_delta_mm']:+.3f} mm · 过孔 {delta['via_delta']:+d}")
            if delta['uncapped_delta'] is not None:
                self.report.addItem(f"封顶前分差 {delta['uncapped_delta']:+.2f}")
        for row in score['dimensions']:
            text=f"{row['score']:g} / 100" if row['score'] is not None else '缺测'
            self.report.addItem(f"{row['label']} · {text}")
            for metric in row['metrics']:
                summary=f"{metric['score']:g}" if metric['score'] is not None else '缺测'
                item=QListWidgetItem(f"  {metric['label']} · {summary}",self.report)
                item.setToolTip(metric.get('reason') or '')
