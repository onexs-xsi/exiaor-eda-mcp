"""Version-bound map annotations, run comparisons and issue provenance."""
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QComboBox,QDialog,QDialogButtonBox,QFormLayout,QHBoxLayout,QInputDialog,QLineEdit,QListWidget,QMessageBox

from .desktop_board_studio import control,item_row,number


class ReviewTools:
    def __init__(self,studio):
        self.s=studio
        self.notes=[]
        self.changes=[]
        self.next=None
        self.generation=0
        self.note_tab,v=studio._new_page('板面批注')
        bar=QHBoxLayout()
        for text,slot in [('在选区或光标处批注',self.add_note),('删除所选批注',self.remove_note)]:
            bar.addWidget(control(text,slot))
        bar.addStretch()
        v.addLayout(bar)
        self.note_list=QListWidget()
        self.note_list.itemClicked.connect(self.locate_note)
        self.note_list.itemActivated.connect(self.locate_note)
        v.addWidget(self.note_list)
        self.issue_tab,v=studio._new_page('问题变化')
        bar=QHBoxLayout()
        self.kind=QComboBox()
        self.change=QComboBox()
        self.severity=QComboBox()
        self.find=QLineEdit()
        self.find.setPlaceholderText('问题编号 / 网络 / 层 / 规则')
        for w,opts in [(self.kind,[('本地 DRC','drc'),('擦边','contact'),('制板','fab')]),
                       (self.change,[('全部变化',None),('新增','new'),('加重','worsened'),('已消除','resolved'),('已有','existing')]),
                       (self.severity,[('全部级别',None),('致命','fatal'),('错误','error'),('警告','warning'),('提示','info')])]:
            for title,value in opts: w.addItem(title,value)
            w.currentIndexChanged.connect(self.load_changes)
            bar.addWidget(w)
        self.search_timer=QTimer(studio.page)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(240)
        self.search_timer.timeout.connect(self.load_changes)
        self.find.textChanged.connect(lambda _:self.search_timer.start())
        bar.addWidget(self.find,1)
        self.more=control('更多',self.more_changes)
        bar.addWidget(self.more)
        v.addLayout(bar)
        self.list=QListWidget()
        self.list.itemActivated.connect(self.locate_issue)
        self.list.itemClicked.connect(self.locate_issue)
        v.addWidget(self.list)
        self.event_tab,v=studio._new_page('事件记录')
        self.event_list=QListWidget()
        self.event_list.itemActivated.connect(self.open_event)
        v.addWidget(self.event_list)
        self.events={}
        studio.review_menu.addAction('板面批注',self.open_notes)
        studio.versions.addAction('查看版本事件',lambda:studio.show(self.event_tab))
        studio.tool.menu().addAction('在当前位置批注…',self.add_note)
        studio.versions.addAction('与基线的问题变化',self.load_changes)
        studio.versions.addAction('对照两次运行的参数和结果…',self.compare_runs)
        studio.panel.currentChanged.connect(self.tab_changed)
        self.note_pending=False
        self.note_generation=0
        self.notes_loaded=False
        self.change_scope=None

    def reset(self):
        self.generation+=1
        self.next=None
        self.changes.clear()
        self.notes_loaded=False
        self.change_scope=None
        self.list.clear()
        self.note_list.clear()
        self.events.clear()
        self.event_list.clear()
        self.notes=[]
        self.search_timer.stop()
        self.note_pending=False
        self.note_generation+=1

    def tab_changed(self,*_):
        current=self.s.panel.currentWidget()
        if current is self.event_tab:
            self.s.send('branches','event_branches',limit=128)
            self.s.send('experiment.view','event_run',include_profile=False)
            self.s.send('writeback.history','event_receipts')
        elif current is self.note_tab: self.request_notes()
        elif current is self.issue_tab and not self.changes and self.next is None: self.load_changes()

    def open_notes(self):
        self.s.show(self.note_tab)
        self.request_notes()

    def request_notes(self):
        if not self.note_pending:
            self.s.send('map_notes.view','map_notes',action='list',generation=self.note_generation)

    def add_note(self):
        s=self.s
        if not s.canvas.loaded: return
        data=s.canvas._selected or {}
        f=s.canvas.raw.get(data.get('id')) or {}
        xy=f.get('anchor_mm') or s.canvas.cursor_mm
        if not xy:
            viewport=s.canvas.ui_state()['viewport_mm']
            xy=((viewport[0]+viewport[2])/2,(viewport[1]+viewport[3])/2)
        message,ok=QInputDialog.getMultiLineText(s.page,'板面批注',f'({xy[0]:.3f}, {xy[1]:.3f}) mm   {s.layer.currentText()}')
        if ok and message.strip():
            self.note_pending=True
            self.note_generation+=1
            s.show(self.note_tab)
            s.send('map_notes','map_notes',action='add',generation=self.note_generation,layer=s.layer.currentData(),at_mm=xy,
                   text=message.strip(),feature_id=f.get('id'),**s.page._submit_scope())

    def remove_note(self):
        it=self.note_list.currentItem()
        if not it: return
        note=it.data(Qt.ItemDataRole.UserRole)
        if note and QMessageBox.question(self.s.page,'删除板面批注','删除所选版本上的这条批注？')==QMessageBox.StandardButton.Yes:
            self.note_pending=True
            self.note_generation+=1
            self.s.send('map_notes','map_notes',action='remove',generation=self.note_generation,note_id=note['id'],**self.s.page._submit_scope())

    def present_notes(self,data,params):
        if params.get('generation')!=self.note_generation: return
        self.note_pending=False
        self.notes=data['items']
        self.notes_loaded=True
        self.note_list.clear()
        for note in self.notes:
            x,y=note['at_mm']
            item_row(self.note_list,f"{note['layer']}   ({x:.3f}, {y:.3f}) mm   {note['text']}",note)
        if not self.notes: item_row(self.note_list,'当前版本还没有板面批注。')
        self.s.canvas.notes=self.notes
        self.s.canvas.viewport().update()

    def locate_note(self,it):
        note=it.data(Qt.ItemDataRole.UserRole)
        if note: self.s.jump_issue(it)

    def load_changes(self,*_):
        if not self.s.page._header: return
        self.generation+=1
        self.next=0
        self.change_scope=None
        self.changes=[]
        self.list.clear()
        self.s.show(self.issue_tab)
        self.more_changes()

    def more_changes(self):
        if self.next is None: return
        mirror,branch=self.s.comparison_scope()
        self.more.setEnabled(False)
        self.s.send('issue_changes','change_list',base_mirror_id=mirror,base_branch_id=branch,
                    kind=self.kind.currentData(),state=self.change.currentData(),severity=self.severity.currentData(),
                    generation=self.generation,offset=self.next,limit=150,query=self.find.text())

    def present_changes(self,data,params):
        if params.get('generation')!=self.generation: return
        if params['offset']==0:
            self.change_scope={k:params.get(k) for k in ('base_mirror_id','base_branch_id','state','kind','severity','query')}
            self.change_scope['total']=data.get('total')
            item_row(self.list,f"基线 {data['before_count']} → 当前 {data['after_count']}   新增 {data['new_count']} · 加重 {data.get('worsened_count',0)} · 消除 {data['resolved_count']}")
        names={'new':'新增','worsened':'加重','resolved':'已消除','existing':'已有'}
        for row in data['items']:
            self.changes.append(row)
            item_row(self.list,f"#{row['finding_id']}   {names[row['change']]}   {row.get('severity','')}   {row['code']}   {', '.join(row.get('nets') or ())}   {row.get('layer') or ''}",row)
        self.next=data['next_offset']
        self.more.setEnabled(self.next is not None)

    def filter_rows(self,*_):
        term=self.find.text().strip().casefold()
        for i in range(1,self.list.count()):
            it=self.list.item(i)
            it.setHidden(term not in it.text().casefold())

    def locate_issue(self,it):
        if it.data(Qt.ItemDataRole.UserRole): self.s.jump_issue(it)

    def event_result(self,tag,data):
        from .desktop_logs import local_time
        events=[]
        if tag=='event_branches':
            for r in data.get('items',[]):
                events.append((local_time(r.get('created_at'))+'   保存候选  '+(r.get('retained_name') or r['operation'])+'  '+r['branch_id'][:8],r['branch_id']))
        elif tag=='event_run':
            run=data.get('run') or {}
            for r in run.get('rounds',[]):
                state={'accepted':'接受','rejected':'拦截','unchanged':'保持'}.get(r['state'],r['state'])
                events.append((f"运行 {run['id'][:7]}   第 {r['round']} 轮   {state}   {r.get('elapsed_s','—')} s",r.get('best_branch_id')))
        else:
            for r in data['items']:
                events.append((f"原生回执   {r['plan_id'][:8]}   {r['state']}   {r.get('applied_count',0)} 项",r.get('branch_id')))
        self.events[tag]=events
        self.event_list.clear()
        for group in ('event_receipts','event_run','event_branches'):
            for title,branch in self.events.get(group,[]): item_row(self.event_list,title,branch)
        if not self.event_list.count(): item_row(self.event_list,'这个镜像尚无可显示的版本事件。')

    def open_event(self,item):
        branch=item.data(Qt.ItemDataRole.UserRole)
        if branch and not self.s.page._pending: self.s.page._open_branch(branch)

    def compare_runs(self):
        panel=self.s.page.routing
        rows=[(panel.runs.itemText(i),panel.runs.itemData(i)) for i in range(panel.runs.count()) if panel.runs.itemData(i)]
        if len(rows)<2:
            self.s.page.feedback.setText('同一镜像至少需要两次布线运行，才可以比较参数和结果。')
            panel.refresh()
            return
        dialog=QDialog(self.s.page)
        dialog.setWindowTitle('对照运行参数与结果')
        form=QFormLayout(dialog)
        controls=[]
        for title,index in [('基线运行',1),('比较运行',0)]:
            combo=QComboBox()
            for text,key in rows: combo.addItem(text+' · '+key[:7],key)
            combo.setCurrentIndex(index)
            controls.append(combo)
            form.addRow(title,combo)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); form.addRow(buttons)
        if dialog.exec() and controls[0].currentData()!=controls[1].currentData():
            self.s.send('experiment.compare','run_compare',base_run_id=controls[0].currentData(),run_id=controls[1].currentData())

    def present_runs(self,d):
        s=self.s
        s.quality_mode='runs'
        s.show(s.quality_tab)
        s.quality.clear()
        a,b=d['baseline'],d['current']
        item_row(s.quality,f"基线 {a['id'][:7]}   →   运行 {b['id'][:7]}")
        for field,caption in [('elapsed_s','记录轮时（秒）'),('accepted','接受轮数')]:
            item_row(s.quality,f"{caption}   {a[field]} → {b[field]}")
        def completion(run):
            metrics=run['metrics']
            strict='electrically_connected_nets' in metrics
            title='规范布通' if strict else '历史电气连通'
            contact='未居中' if strict else '历史擦边'
            return f"{title} {metrics.get('connected_nets','—')}/{metrics.get('target_nets','—')} · {contact} {metrics.get('weak_pad_contacts','—')}"
        item_row(s.quality,'基线   '+completion(a))
        item_row(s.quality,'运行   '+completion(b))
        for key,caption in [('open_connections','待接'),('track_length_mm','线长 mm'),('via_count','过孔')]:
            item_row(s.quality,f"{caption}   {a['metrics'].get(key,'—')} → {b['metrics'].get(key,'—')}")
        for k,(left,right) in d['profile_changes'].items(): item_row(s.quality,f"参数 {k}   {left} → {right}")
        if d['comparable'] and d['speed_ratio'] is not None:
            item_row(s.quality,'同条件相对速度   '+number(d['speed_ratio'],' ×',2))
        else:
            item_row(s.quality,'不显示倍速 · '+('、'.join(d.get('differences',())) or '有效计时不足'))
        for title,run in [('基线',a),('运行',b)]:
            evidence=run.get('evidence') or {}
            values=evidence.get('coverage',{}).get('measurements',{})
            if evidence:
                item_row(s.quality,f"{title} · 几何 {values.get('confirmed')}/{values.get('total')} · "
                         f"规则 {evidence.get('rule_source') or '未知'} {(evidence.get('rule_digest') or '')[:10]} · "
                         f"适配器 {(evidence.get('adapter_sha256') or '未知')[:10]}")
            from .desktop_board_iterations import failure_text
            for failure in run.get('network_failures',()):
                item_row(s.quality,f"{title} · 第 {failure['round']} 轮 · "+failure_text(failure))
