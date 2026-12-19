"""Board identity, actionable quality figures, history and instrumentation."""
import json
from collections import Counter, deque
from datetime import datetime
from time import monotonic

from PySide6.QtCore import QObject, QPointF, Qt, QSettings, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDialog,QDialogButtonBox,QDoubleSpinBox,
    QFormLayout,QHBoxLayout,QInputDialog,QLabel,QLineEdit,QListWidget,QListWidgetItem,QMenu,QMessageBox,QPushButton,
    QScrollArea,QSizePolicy,QTabWidget,QToolButton,QVBoxLayout,QWidget)

from .desktop_theme import color as theme_color
from .desktop import button, label
from .desktop_board_canvas import BoardCanvas
from .desktop_board_library import MirrorLibrary
from .desktop_logs import local_time
from .board_lab.resources import percentile


def control(title,callback):
    widget=QPushButton(title)
    widget.clicked.connect(lambda _=False:callback())
    return widget


def menu_button(title):
    widget=QToolButton()
    widget.setText(title)
    widget.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    widget.setMenu(QMenu(widget))
    return widget


def item_row(view,title,data=None):
    row=QListWidgetItem(title,view)
    row.setData(Qt.ItemDataRole.UserRole,data)
    row.setToolTip(title)
    return row


def number(value,unit='',precision=0):
    return '—' if value is None else f'{value:,.{precision}f}{unit}'


class Trend(QWidget):
    def __init__(self):
        super().__init__()
        self.samples=[]
        self.setMinimumHeight(45)
        self.setAccessibleName('CPU 与 GPU 利用率，最近十五分钟')
    def paintEvent(self,event):
        painter=QPainter(self)
        box=self.rect().adjusted(5,4,-5,-4)
        painter.fillRect(box,QColor(theme_color('inset')))
        if len(self.samples)<2: return
        lo,hi=self.samples[0]['time'],self.samples[-1]['time']
        for key,color in [('cpu_percent',theme_color('accent')),('gpu_percent',theme_color('iconBlue'))]:
            points=[]
            painter.setPen(QPen(QColor(color),1.7))
            for s in self.samples:
                if s.get(key) is None:
                    if len(points)>1: painter.drawPolyline(QPolygonF(points))
                    points=[]
                    continue
                points.append(QPointF(box.left()+(s['time']-lo)/max(.01,hi-lo)*box.width(),
                                      box.bottom()-s[key]*box.height()/100))
            if len(points)>1: painter.drawPolyline(QPolygonF(points))


class BoardStudio(QObject):
    def __init__(self,page,splitter,tabs,source,inspector):
        super().__init__(page)
        self.page=page
        from .desktop_board_export import ReviewExport
        self.exporter=ReviewExport(self)
        self.canvas=page.canvas
        self.splitter=splitter
        self.source=source
        self.inspector=inspector
        self.old_tabs=tabs
        self.settings=QSettings('exiaor-eda-mcp','BoardLabWorkspace')
        self.library=None
        self.metrics={}
        self.quality_mode='metrics'
        self.layer_request=0
        self.analysis=None
        self.write_status={}
        self.raw=[]
        self.branch_rows={}
        self.history_next=None
        self.external_base=None
        self.redo_stack=[]
        self.issue_mode='contact'
        self.issue_rows=[]
        self.issue_total=None
        self.issue_next=None
        self.issue_generation=0
        self.diff_generation=0
        self.diff_rows=[]
        self.last_resources={}
        self.samples=deque(maxlen=901)
        self.resource_pending=False
        self.resource_history_due=True
        self.t0=0
        self.review=None
        self.review_generation=0
        self.watched_plan=None
        self.submitting=False
        self.geometry_request=None
        self.focused=False
        self.persist_timer=QTimer(page)
        self.persist_timer.setInterval(350)
        self.persist_timer.setSingleShot(True)
        self.persist_timer.timeout.connect(self.persist_view)
        self.canvas.view_changed.connect(self.persist_timer.start)
        self.splitter.splitterMoved.connect(self.persist_timer.start)
        self.identity=label('', 'boardIdentity')
        self.identity.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.tiles={}
        for key,title,slot in [('net','布通',lambda:self.show_info()),('open','待接',lambda:self.issues('open')),
                ('weak','擦边',lambda:self.issues('contact')),('drc','DRC',lambda:self.issues('drc')),
                ('rules','规则合规',self.show_rules)]:
            tile=control(title+'　—',slot)
            tile.setObjectName('boardMetric')
            tile.setAccessibleName(title)
            self.tiles[key]=tile
        self.panel=QTabWidget()
        self.panel.setAccessibleName('绘板实验室工作面板')
        self.panel.setMinimumHeight(140)
        self.panel.setMaximumHeight(245)
        self.panel.hide()
        self.panel.currentChanged.connect(lambda _:self.refresh_resource_timer())
        self.more=menu_button('更多')
        menu=self.more.menu()
        menu.addAction('管理设计…',self.open_library)
        menu.addAction('继续上次设计',self.last_board)
        menu.addSeparator()
        self.versions=menu.addMenu('版本与比较')
        self.versions.addAction('版本与分支',self.open_history)
        self.versions.addAction('对比候选',self.compare)
        self.review_menu=menu.addMenu('审阅与导出')
        self.review_menu.addAction('审阅写回…',self.write_review)
        self.review_menu.addAction('导出画布快照…',lambda:self.exporter.start(False))
        self.review_menu.addAction('导出完整审阅包…',lambda:self.exporter.start(True))
        menu.addSeparator()
        menu.addAction(page.design_button)
        menu.addAction(page.report_button)
        self.layer=QComboBox()
        self.layer.setAccessibleName('活动铜层')
        self.layer.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.layer.setMinimumContentsLength(4)
        self.layer.currentIndexChanged.connect(self.layer_changed)
        self.tool=menu_button('选择')
        for name,mode in [('选择',''),('框选','box'),('编辑走线端点','vertex'),('移动线段或过孔','translate'),
                          ('绘制走线','draw'),('拖动器件','move'),('画布线走廊','guide'),('放置通孔','via')]:
            self.tool.menu().addAction(name,lambda checked=False,m=mode,n=name:self.mode(m,n))
        self.tool.menu().addAction('完成走线（Enter）',self.canvas.finish_trace)
        self.tool.menu().addAction('精确编辑坐标…',self.numeric_edit)
        self.tool.menu().addAction('撤销到父候选',self.undo)
        self.tool.menu().addAction('重做',self.redo)
        for standard,slot in [(QKeySequence.StandardKey.Undo,self.undo),(QKeySequence.StandardKey.Redo,self.redo)]:
            shortcut=QShortcut(QKeySequence(standard),self.canvas)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(slot)
        self.view=menu_button('视图')
        for name,slot in [('聚焦选区（F）',self.canvas.zoom_selection),('专注画布',self.focus_canvas),
                ('选区属性',self.properties),('仅突出活动层',self.toggle_solo),('从另一面观察',self.flip_view),('网格与吸附…',self.grid_dialog),
                ('保存视图书签',self.bookmark),('回到视图书签',self.recall),('显示或收起工作面板',self.toggle_panel)]:
            self.view.menu().addAction(name,slot)
        self.search=QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText('位号 / 焊盘 / 网络 / X,Y')
        self.search.setAccessibleName('搜索并定位板上对象')
        self.search.returnPressed.connect(self.locate)
        self.analysis_menu=menu_button('图层分析')
        for text,kind in [('走线与过孔密度','density'),('临界间距','clearance'),('参考铜与回流','reference')]:
            self.analysis_menu.menu().addAction(text,lambda checked=False,k=kind:self.layer_analysis(k))
        self.analysis_menu.menu().addAction('清除分析叠图',self.clear_overlay)
        self.canvas.edit_requested.connect(self.preview_edit)
        self.canvas.coordinates.connect(self.cursor)
        self.canvas.selection_count.connect(lambda n:page.measurement.setText(f'选中 {n} 个图元') if n>1 else None)
        self.canvas.picked.connect(self.describe)
        self.readout=label('资源采样待连接','tiny')
        self.readout.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self._panels()
        from .desktop_board_review import ReviewTools
        self.ext=ReviewTools(self)
        self.restore_attempted=False
        self.run_comparison_request=None
        self.run_comparison_result=None
        self.timer=QTimer(page)
        self.timer.timeout.connect(self.poll_resources)
        self.timer.start(5000)


    def _new_page(self,name):
        body=QWidget()
        v=QVBoxLayout(body)
        v.setContentsMargins(5,3,5,3)
        v.setSpacing(3)
        self.panel.addTab(body,name)
        return body,v

    def _panels(self):
        self.history_tab,v=self._new_page('版本与迭代')
        bar=QHBoxLayout()
        self.base=QComboBox()
        self.base.setAccessibleName('比较基线')
        bar.addWidget(label('比较基线','tiny'))
        bar.addWidget(self.base,1)
        for title,fn in [('打开所选',self.open_node),('图形对比',self.compare),('并排查看',self.side_by_side),
                         ('更多候选',self.more_branches),('迭代控制',lambda:self.page.workspace.open_drawer('runs'))]:
            bar.addWidget(control(title,fn))
        v.addLayout(bar)
        self.history=QListWidget()
        self.history.itemActivated.connect(lambda _:self.open_node())
        v.addWidget(self.history)
        self.issue_tab,v=self._new_page('问题定位')
        bar=QHBoxLayout()
        for title,kind in [('擦边接点','contact'),('DRC','drc'),('未连通','open'),('制板','fab')]:
            bar.addWidget(control(title,lambda k=kind:self.issues(k)))
        self.issue_filter=QLineEdit()
        self.issue_filter.setPlaceholderText('筛选网络、规则、层或位号')
        self.issue_filter.setClearButtonEnabled(True)
        self.issue_filter.textChanged.connect(self.filter_issues)
        bar.addWidget(self.issue_filter,1)
        self.issue_more=control('下一批',self.more_issues)
        bar.addWidget(self.issue_more)
        v.addLayout(bar)
        self.issue_list=QListWidget()
        self.issue_list.itemClicked.connect(self.jump_issue)
        self.issue_list.itemActivated.connect(self.jump_issue)
        v.addWidget(self.issue_list)
        self.quality_tab,v=self._new_page('质量与差异')
        h=QHBoxLayout()
        for title,slot in [('五维评分',self.full_metrics),('比较基线',self.compare),
                           ('差异叠加',self.overlay),('筛选差异',self.filter_diff),('清除叠图',self.clear_overlay),('导出…',self.export)]:
            h.addWidget(control(title,slot))
        v.addLayout(h)
        self.quality=QListWidget()
        self.quality.itemActivated.connect(self.jump_diff)
        v.addWidget(self.quality)
        self.property_tab,v=self._new_page('选区属性')
        self.property_rows=QListWidget()
        v.addWidget(self.property_rows)
        self.resource_tab,v=self._new_page('性能与资源')
        v.addWidget(self.readout)
        self.trend=Trend()
        v.addWidget(self.trend)
        self.resource_details=QListWidget()
        self.resource_details.itemActivated.connect(self.inspect_peak)
        v.addWidget(self.resource_details)
        self.review_tab,v=self._new_page('原生写回审阅')
        actions=QHBoxLayout()
        actions.addWidget(control('生成审阅清单',self.write_review))
        self.commit_write=control('提交工作台审批…',self.confirm_write)
        self.commit_write.setEnabled(False)
        actions.addWidget(self.commit_write)
        actions.addStretch()
        v.addLayout(actions)
        actions.addWidget(control('历史回执',lambda:self.send('writeback.history','write_history')))
        self.restore_button=control('核对并恢复备份…',self.recover_board)
        self.restore_button.setEnabled(False)
        actions.addWidget(self.restore_button)
        self.review_progress=label('选择候选后可以审阅目标、图元和所需重铺。','tiny')
        v.addWidget(self.review_progress)
        self.review_list=QListWidget()
        self.review_list.itemClicked.connect(self.select_receipt)
        from .desktop_board_changes import WriteReview
        self.write_view=WriteReview(self)
        v.addWidget(self.write_view,1)

    def show(self,tab):
        self.page.workspace.show_panel(tab)

    def toggle_panel(self):
        if self.panel.isHidden():
            self.show(self.panel.currentWidget())
        else:
            self.page.workspace.close_panel()

    def focus_canvas(self):
        self.page.workspace.toggle_focus()

    def toggle_solo(self):
        self.canvas.solo=not self.canvas.solo
        self.canvas.layer_style()

    def flip_view(self):
        self.canvas._view_bottom=not self.canvas._view_bottom
        self.canvas.apply_side()

    def mode(self,mode,name):
        self.page.measure_button.setChecked(False)
        for w in (self.page.sandbox.drag_mode,self.page.sandbox.guide,self.page.sandbox.via_mode):
            w.setChecked(False)
        if mode in ('guide','via','move'):
            {'guide':self.page.sandbox.guide,'via':self.page.sandbox.via_mode,'move':self.page.sandbox.drag_mode}[mode].setChecked(True)
        self.canvas.set_editing_mode(mode)
        self.tool.setText(name or '选择')
        self.canvas.setFocus()

    def grid_dialog(self):
        dlg=QDialog(self.page)
        dlg.setWindowTitle('板面显示与吸附')
        form=QFormLayout(dlg)
        snap=QCheckBox('吸附焊盘、走线端点与网格')
        snap.setChecked(self.canvas.snap)
        grid=QDoubleSpinBox()
        grid.setRange(0,10)
        grid.setDecimals(3)
        grid.setValue(self.canvas.grid_mm)
        opacity=QDoubleSpinBox()
        opacity.setRange(0,100)
        opacity.setSuffix(' %')
        opacity.setValue(100*self.canvas.fill_opacity)
        form.addRow(snap)
        form.addRow('网格 mm',grid)
        form.addRow('实填覆铜透明度（100% 为原色）',opacity)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec():
            self.canvas.snap=snap.isChecked()
            self.canvas.grid_mm=grid.value()
            self.canvas.fill_opacity=opacity.value()/100
            self.canvas.layer_style()
            self.persist_view()

    def cursor(self,x,y):
        if monotonic()-getattr(self,'cursor_time',0)>.10:
            self.cursor_time=monotonic()
            self.page.measurement.setText(f'{x:.3f}, {y:.3f} mm   {self.tool.text()}   {self.canvas._snap_label}   {self.canvas.preview_text}')

    def properties(self):
        self.show(self.property_tab)
        self.describe(self.canvas._selected or {})

    def describe(self,data):
        self.property_rows.clear()
        f=self.canvas.raw.get(data.get('id'),{})
        if not f:
            item_row(self.property_rows,'点击画布上的焊盘、过孔、线段或器件查看属性。')
            if self.page._header:
                self.page.board_size.setText(self.page.board_size.property('boardSummary') or '')
            return
        if f.get('net') and f['net'] not in self.canvas.rules_by_net:
            self.send('rules','edit_rules',net=f['net'])
        names={'pad':'焊盘','component':'器件','track':'走线','via':'过孔','poured':'实填铜','pour':'铺铜定义','keepout':'禁布区'}
        kind=names.get(f['kind'],f['kind'])
        layers=', '.join(f.get('layers',()))
        title=f"{kind}  {f.get('ref') or ''} {f.get('number') or ''}   {f.get('net') or ''}   {layers}"
        if not self.page.board_size.property('boardSummary'):
            self.page.board_size.setProperty('boardSummary',self.page.board_size.text())
        self.page.board_size.setText(title)
        self.page.board_size.setToolTip(title+'  ·  视图 → 选区属性')
        item_row(self.property_rows,title)
        item_row(self.property_rows,('已锁定' if f.get('locked') else '未锁定')+'   '+str(f.get('provenance') or '原板基准'))
        item_row(self.property_rows,'图元 ID   '+f['id'])
        if f.get('anchor_mm'):
            x,y=f['anchor_mm']
            item_row(self.property_rows,f'位置   X {x:.4f}   Y {y:.4f} mm')
        for g in f['geometry']:
            if g.get('width_mm'): item_row(self.property_rows,f"线宽   {g['width_mm']:.4f} mm")
            if g.get('oval'): item_row(self.property_rows,f"外形   {g['oval']['width_mm']:.4f} × {g['oval']['height_mm']:.4f} mm")
        hole=(f.get('hole') or {}).get('oval')
        if hole: item_row(self.property_rows,f"孔径   {hole['width_mm']:.4f} × {hole['height_mm']:.4f} mm")

    def layer_changed(self,*_):
        self.canvas.active_layer=self.layer.currentData() or ''
        self.canvas.layer_style()
        if self.analysis and self.analysis['layer']!=self.canvas.active_layer:
            self.clear_overlay()
            self.analysis=None
            if self.quality_mode=='overlay':
                self.quality.clear()
                item_row(self.quality,'活动层已切换，请选择要查看的图层分析。')

    def locate(self):
        term=self.search.text().strip().casefold()
        if not term: return
        if term.startswith('#'):
            self.ext.find.setText(term)
            if not self.ext.changes: self.ext.load_changes()
            else: self.show(self.ext.issue_tab)
            return
        try:
            values=[float(v) for v in term.replace('，',',').split(',')]
            if len(values)==2:
                self.canvas.focus_point(values)
                return
        except ValueError: pass
        parts=lambda f:((f.get('ref') or '')+'.'+(str(f.get('number') or ''))).strip('.').casefold()
        rows=[f for f in self.canvas.raw.values() if term in (f['id'].casefold(),parts(f))]
        if rows:
            self.canvas.select_feature(rows[0]['id'],focus=True)
        else:
            combo=self.page.network_combo
            index=next((i for i in range(combo.count()) if combo.itemText(i).casefold()==term),-1)
            if index>=0: combo.setCurrentIndex(index)
            else: self.page.feedback.setText('未找到该位号、焊盘、网络或坐标。')

    def scope(self):
        mirror,branch=self.page._snapshot_key()
        return dict(mirror_id=mirror,branch_id=branch)

    def send(self,op,tag,**params):
        if self.page.connected and self.page._header:
            if tag.startswith('write_'):
                params.update(review_generation=self.review_generation)
            if tag=='run_compare':
                self.run_comparison_request=(self.scope()['mirror_id'],params['base_run_id'],params['run_id'])
            self.page.request.emit('board_lab.'+op,{**self.scope(),**params,'studio_action':tag})

    def open_library(self):
        if self.library is None:
            self.library=MirrorLibrary(self.page)
        self.library.show()
        self.library.raise_()
        self.library.reset(preferred=self.page.saved_list.selected())

    def set_board(self,header,features):
        self.persist_timer.stop()
        same_run_mirror = self.run_comparison_request and self.run_comparison_request[0] == header.get('mirror_id')
        retain_runs = same_run_mirror and self.quality_mode == 'runs' and self.run_comparison_result
        if not same_run_mirror:
            self.run_comparison_request = self.run_comparison_result = None
        self.metrics={}
        self.quality_mode='metrics'
        self.layer_request+=1
        self.analysis=None
        self.write_status={}
        self.review_generation += 1
        self.watched_plan=None
        self.submitting=False
        self.review_progress.setText('选择候选后可以审阅目标、图元和所需重铺。')
        self.restore_button.setEnabled(False)
        self.review=None
        self.commit_write.setEnabled(False)
        self.write_view.reset()
        self.diff_rows=[]
        self.diff_generation+=1
        self.issue_generation+=1
        self.diff_summary={}
        self.diff_filter={}
        self.issue_list.clear()
        self.issue_rows=[]
        self.issue_total=None
        self.issue_next=None
        self.quality.clear()
        self.issue_more.setEnabled(False)
        self.branch_rows={}
        self.history_next=None
        self.history.clear()
        self.raw=features
        self.ext.reset()
        if retain_runs:
            self.ext.present_runs(self.run_comparison_result)
        self.property_rows.clear()
        self.page.board_size.setProperty('boardSummary',self.page.board_size.text())
        self.layer.blockSignals(True)
        self.layer.clear()
        for l in header.get('layers', ()):
            if l.get('copper_index') is not None: self.layer.addItem(l['name'],l['id'])
        self.layer.setCurrentIndex(max(0,self.layer.findData(self.canvas.active_layer)))
        self.layer.blockSignals(False)
        self.layer_changed()
        mirror,branch=self.page._snapshot_key()
        self.update_design_identity(header)
        if getattr(self,'prior_mirror',None)!=mirror:
            self.redo_stack.clear()
            self.external_base=None
            self.base.clear()
            self.base.addItem('原板基准',None)
        self.prior_mirror=mirror
        saved_metrics=((header.get('candidate') or {}).get('result') or {}).get('metrics') or {}
        self.render_tiles(saved_metrics if 'electrically_connected_nets' in saved_metrics else {})
        self.send('metrics','metrics')

    def update_design_identity(self, header):
        if not header.get('mirror_id'):
            self.identity.clear()
            self.identity.setToolTip('')
            return
        name = header.get('design_name') or header['board_name']
        branch = header.get('branch_id')
        version = '方案 ' + branch[:7] if branch else '原板基准 · 只读'
        self.identity.setToolTip(f"{name}   ›   {version}\n来源 PCB · {header['board_name']}\n{header['source_fingerprint']}")

    def render_tiles(self,m):
        counts=Counter(f['kind'] for f in self.raw)
        checks=m.get('drc') or {}
        self.tiles['net'].setText('布通 '+(f"{m['connected_nets']}/{m['target_nets']}" if m.get('target_nets') else '—'))
        self.tiles['open'].setText('待接 '+number(m.get('open_connections')))
        self.tiles['weak'].setText('未居中 '+number(m.get('weak_pad_contacts')))
        self.tiles['drc'].setText('DRC '+(f"{checks.get('fatal',0)+checks.get('error',0)} 错 · {checks.get('warning',0)} 警" if checks else '—'))
        if m.get('target_nets'):
            self.tiles['net'].setText(f"规范布通 {m['connected_nets']}/{m['target_nets']} · {100*m['connected_nets']/m['target_nets']:.0f}%")
        r=self.metrics.get('rule_summary',{})
        self.tiles['rules'].setText('合规 '+number((r.get('compliance') or {}).get('percent'),'%',1))
        if r:
            self.tiles['rules'].setToolTip(f"{r['scope']} · 已测 {r['coverage']['numerator']}/{r['coverage']['denominator']} 个适用项")
        self.tiles['net'].setToolTip(f"电气连通 {m.get('electrically_connected_nets','—')} · 中心接入合格 {m.get('connected_nets','—')}/{m.get('target_nets','—')} 个多焊盘网络 · 当前版本 · {counts['track']:,} 条走线 · {counts['via']:,} 个过孔")

    def persist_view(self):
        if not self.canvas.loaded or not self.page._header or self.page._pending: return
        key=self.page._header['mirror_id']
        state=self.canvas.ui_state()
        state.update(net=self.page.network_combo.currentData(),filter=self.issue_filter.text(),fitted=self.canvas.fitted(),grid=self.canvas.grid_mm,snap=self.canvas.snap,
                     opacity=self.canvas.fill_opacity,solo=self.canvas.solo)
        self.settings.setValue('view/'+key,json.dumps(state))

    def restore_view(self,d=None):
        if not self.canvas.loaded: return
        if d is None:
            raw=self.settings.value('view/'+self.page._header['mirror_id'])
            try: d=json.loads(raw) if raw else {}
            except (ValueError,TypeError): return
        if d.get('fitted'): self.canvas.fit_board()
        elif d.get('viewport_mm'): self.canvas.focus_viewport(d['viewport_mm'])
        if d.get('active_layer'): self.layer.setCurrentIndex(max(0,self.layer.findData(d['active_layer'])))
        if 'visible_layers' in d:
            layers=self.page.layer_list
            layers.blockSignals(True)
            for i in range(layers.count()):
                it=layers.item(i)
                it.setCheckState(Qt.CheckState.Checked if it.data(Qt.ItemDataRole.UserRole) in d['visible_layers'] else Qt.CheckState.Unchecked)
            layers.blockSignals(False)
            self.page._change_layers()
        self.canvas.grid_mm=d.get('grid',self.canvas.grid_mm)
        self.canvas.snap=d.get('snap',self.canvas.snap)
        self.canvas.solo=d.get('solo',False)
        self.canvas.fill_opacity=d.get('opacity',1.)
        self.canvas._view_bottom=d.get('bottom_view',False)
        self.canvas.apply_side()
        self.canvas.layer_style()
        self.restore_selection(d)
        if d.get('filter'): self.issue_filter.setText(d['filter'])

    def restore_selection(self,d):
        if 'net' in d:
            idx=self.page.network_combo.findData(d['net'])
            if idx>=0: self.page.network_combo.setCurrentIndex(idx)
        ids=[uid for uid in d.get('selected_ids',[]) if uid in self.canvas.raw]
        if ids:
            self.canvas.select_feature(ids[0])
            self.canvas.selected_ids.update(ids)
            self.canvas.selection_count.emit(len(ids))
            self.canvas.viewport().update()

    def last_board(self):
        try: keys=json.loads(self.settings.value('lastBoard','[]'))
        except (TypeError,ValueError): return
        if keys and self.page.connected and not self.page._pending: self.page._open(*keys)
    def resume_workspace(self):
        if self.restore_attempted or self.page._header or self.page._pending: return
        self.restore_attempted=True
        self.last_board()

    def bookmark(self):
        if self.page._header:
            self.persist_view()
            key=self.page._header['mirror_id']
            self.settings.setValue('bookmark/'+key,self.settings.value('view/'+key))
    def recall(self):
        if self.page._header:
            raw=self.settings.value('bookmark/'+self.page._header['mirror_id'])
            if raw: self.restore_view(json.loads(raw))

    def undo(self):
        mirror,branch=self.page._snapshot_key()
        if branch and self.page.connected and not (self.page._pending or self.page._local_pending):
            parent=self.page._header['candidate'].get('parent_id')
            self.redo_stack.append((mirror,parent,branch))
            self.page._open_branch(parent)
    def redo(self):
        mirror,branch=self.page._snapshot_key()
        if self.redo_stack and self.redo_stack[-1][:2]==(mirror,branch) and not (self.page._pending or self.page._local_pending):
            self.page._open_branch(self.redo_stack.pop()[2])

    def numeric_edit(self):
        uid=(self.canvas._selected or {}).get('id')
        f=self.canvas.raw.get(uid)
        if not f or f['kind'] not in ('track','via'):
            self.page.feedback.setText('先点选需要编辑的走线或通孔。')
            return
        from .desktop_board_tools import vertices
        points=vertices(f) if f['kind']=='track' else [f['anchor_mm']]
        if not points: return
        dlg=QDialog(self.page)
        dlg.setWindowTitle('精确编辑铜图元')
        layout=QFormLayout(dlg)
        v=QComboBox()
        for i,_ in enumerate(points): v.addItem(f'点 {i+1}',i)
        layout.addRow('编辑点',v)
        x,y=QDoubleSpinBox(),QDoubleSpinBox()
        for title,w in [('X mm',x),('Y mm',y)]:
            w.setRange(-100000,100000); w.setDecimals(6); layout.addRow(title,w)
        def show_point(i):
            x.setValue(points[i][0]); y.setValue(points[i][1])
        v.currentIndexChanged.connect(show_point)
        show_point(0)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject); layout.addRow(buttons)
        if dlg.exec():
            self.preview_edit(dict(action='vertex' if f['kind']=='track' else 'move',feature_id=uid,
                                   vertex=v.currentIndex(),from_mm=points[v.currentIndex()],at_mm=[x.value(),y.value()]))

    def preview_edit(self,req):
        if self.page._pending or self.page._local_pending: return
        self.geometry_request=dict(req)
        self.page._local('geometry',{**req,'preview':True})

    def open_history(self):
        self.show(self.history_tab)
        if self.page._header: self.page._refresh_branches()

    def branches(self,data):
        if not data.get('offset'): self.branch_rows.clear()
        for row in data['items']: self.branch_rows[row['branch_id']]=row
        if data.get('current'):
            self.branch_rows[data['current']['branch_id']]=data['current']
        self.history_next=data.get('next_offset')
        previous=self.base.currentData()
        self.base.clear()
        self.base.addItem('原板基准',None)
        self.history.clear()
        item_row(self.history,'原板基准 · '+self.page._header['mirror_id'][:7],{})
        for uid,row in self.branch_rows.items():
            parent=row.get('parent_id') or self.page._header['mirror_id']
            title=row.get('retained_name') or row.get('operation') or '本地候选'
            merge=row.get('merge_parent_id')
            text=f"{title}  {uid[:7]}   ←   {parent[:7]}"+(' + '+merge[:7] if merge else '')
            if row.get('round'): text+=f"  ·  第 {row['round']} 轮"
            self.base.addItem(text,uid)
            item_row(self.history,text+'   '+local_time(row.get('created_at')),row)
        if self.external_base:
            self.base.addItem(self.external_base['title'],'external-source')
        self.base.setCurrentIndex(max(0,self.base.findData(previous)))

    def more_branches(self):
        if self.history_next is not None: self.send('branches','branches',offset=self.history_next)
    def open_node(self):
        it=self.history.currentItem()
        if it: self.page._open_branch((it.data(Qt.ItemDataRole.UserRole) or {}).get('branch_id'))

    def issues(self,kind):
        self.issue_mode=kind
        self.issue_rows=[]
        self.issue_total=None
        self.issue_list.clear()
        self.issue_generation+=1
        self.issue_next=0
        self.show(self.issue_tab)
        self.more_issues()

    def more_issues(self):
        if self.issue_next is None: return
        opts={'pad_contacts':True} if self.issue_mode=='contact' else {}
        if self.issue_mode=='fab':
            from .board_lab.manufacturing import PROFILE
            opts['manufacturing_profile']=PROFILE
        self.send('drc','issues',issue_mode=self.issue_mode,generation=self.issue_generation,offset=self.issue_next,limit=150,**opts)
        self.issue_more.setEnabled(False)

    def present_issues(self,data,p):
        if p['generation']!=self.issue_generation: return
        mode=p['issue_mode']
        if mode=='contact':
            sub=data['pad_contacts']; rows=sub['items']
        elif mode=='fab':
            sub=data['manufacturing']; rows=sub['violations']
        else:
            sub=data; rows=data['violations']
            if mode=='open': rows=[r for r in rows if r['code']=='open' or 'island' in r['code']]
        self.issue_total=sub.get('weak_contacts' if mode=='contact' else 'total')
        self.issue_rows.extend(rows)
        self.issue_next=sub.get('next_offset')
        self.issue_more.setEnabled(self.issue_next is not None)
        for r in rows:
            if mode=='contact':
                text=f"{r['ref']}.{r['number']}  ·  {r['net']}  ·  {r['layer']}  ·  入铜 {r['inside_mm']:.4f} mm"
            else:
                text=' · '.join(str(x) for x in [r.get('severity'),r.get('code'),','.join(r.get('nets') or ()),r.get('layer')] if x)
                if r.get('measured') is not None: text+=f"   实测 {r['measured']:.4g} / 要求 {r.get('required')}"
            item_row(self.issue_list,text,r)
        if not self.issue_rows: self.page.feedback.setText('当前页无匹配问题'+('，可继续读取。' if self.issue_next else '。'))
        self.filter_issues()

    def filter_issues(self,*_):
        query=self.issue_filter.text().strip().casefold()
        for i in range(self.issue_list.count()):
            it=self.issue_list.item(i)
            it.setHidden(query not in it.text().casefold())

    def jump_issue(self,item):
        row=item.data(Qt.ItemDataRole.UserRole) or {}
        layer=row.get('layer')
        idx=self.layer.findData(layer)
        if idx>=0:
            self.layer.setCurrentIndex(idx)
            for i in range(self.page.layer_list.count()):
                it=self.page.layer_list.item(i)
                if it.data(Qt.ItemDataRole.UserRole)==layer: it.setCheckState(Qt.CheckState.Checked)
        uid=row.get('pad_id') or row.get('feature_id') or next(iter(row.get('feature_ids') or ()),None)
        if uid: self.canvas.select_feature(uid,focus=True)
        if row.get('at_mm'): self.canvas.focus_point(row['at_mm'])
        self.canvas.heat_marks=[(row['at_mm'],'#d85d46')] if row.get('at_mm') else []
        self.canvas.viewport().update()

    def show_info(self):
        self.quality_mode='metrics'
        self.show(self.quality_tab)
        self.render_quality()
    def full_metrics(self):
        self.quality_mode='metrics'
        self.send('metrics','quality',quality=True)
    def show_rules(self):
        self.show(self.quality_tab)
        self.quality_mode='rules'
        self.quality.clear()
        rules=self.metrics.get('rule_summary') or {}
        names={'track_width':'线宽','track_to_edge':'走线到板边','via_to_edge':'过孔到板边','via_bounds':'过孔尺寸上下限'}
        for key,counts in rules.get('by_rule',{}).items():
            item_row(self.quality,f"{names[key]}   通过 {counts.get('passed',0)}   失败 {counts.get('failed',0)}   未测 {counts.get('unmeasured',0)}")
        for row in sorted(rules.get('units',[]),key=lambda r:('failed','unmeasured','passed').index(r['state'])):
            state={'failed':'失败','unmeasured':'未测','passed':'通过'}[row['state']]
            item_row(self.quality,f"{state}   {names[row['rule']]}   {row['net']}   {row['layer'] or '全栈'}",{'rule_scope':row})
        if not rules:
            item_row(self.quality,'等待当前版本的规则量测。')

    def render_quality(self):
        self.quality.clear()
        if not self.metrics:
            item_row(self.quality,'正在读取当前候选的几何与核验结果')
            return
        for title,key in [('原板基准','source'),('当前版本','current')]:
            s=self.metrics[key]
            item_row(self.quality,f"{title}   走线 {s['tracks']:,}   过孔 {s['vias']}   实填 {s['fills']}/{s['pours']}")
        r=self.metrics.get('rule_summary') or self.metrics['rules']; c=r['compliance']; v=r['coverage']
        item_row(self.quality,f"{r['scope']}   合规 {number(c['percent'],'%',1)}（{c['numerator']}/{c['denominator']}）  覆盖 {number(v['percent'],'%',1)}（{v['numerator']}/{v['denominator']}）")
        for name,length in self.metrics['length_by_layer_mm'].items():
            item_row(self.quality,f'{name} 走线 {length:.3f} mm')
        if score:=self.metrics.get('score'):
            item_row(self.quality,f"质量 {score['score']}  ·  实测 {score['complete_metrics']}/{score['total_metrics']}  ·  {score['state']}")
            for dim in score['dimensions']:
                item_row(self.quality,f"{dim['label']}  {number(dim['score'],precision=1)}   有评分 {dim['measured']}/{len(dim['metrics'])}")
                for metric in dim['metrics']:
                    state={'measured':'实测','missing':'缺数据','partial':'部分测量'}.get(metric['state'],metric['state'])
                    detail=metric.get('reason') or ''
                    item_row(self.quality,f"    {metric['label']}  {number(metric['score'],precision=1)}   {state}  {detail}")
        for reason in self.metrics.get('coverage_limits',[]): item_row(self.quality,reason)

    def use_baseline(self,row):
        self.external_base=dict(mirror_id=row['mirror_id'],title=f"采集 {local_time(row['captured_at'])} · {row['mirror_id'][:7]}")
        index=self.base.findData('external-source')
        if index<0:
            self.base.addItem(self.external_base['title'],'external-source')
            index=self.base.count()-1
        else:
            self.base.setItemText(index,self.external_base['title'])
        self.base.setCurrentIndex(index)
        self.compare()

    def comparison_scope(self):
        branch=self.base.currentData()
        if branch=='external-source' and self.external_base: return self.external_base['mirror_id'],None
        return self.page._header.get('mirror_id'),branch

    def compare(self):
        self.show(self.quality_tab)
        self.quality_mode='diff'
        self.diff_generation+=1
        self.diff_rows=[]
        self.diff_summary={}
        self.quality.clear()
        base_mirror,base_branch=self.comparison_scope()
        self.diff_filter={}
        self.send('diff','diff',base_mirror_id=base_mirror,base_branch_id=base_branch,include_metrics=True,offset=0,limit=200,generation=self.diff_generation)

    def present_diff(self,d,p):
        if self.quality_mode!='diff' or p['generation']!=self.diff_generation: return
        self.diff_rows.extend(d['items'])
        self.diff_summary.update({k:v for k,v in d.items() if k!='items'})
        self.diff_summary['loaded']=len(self.diff_rows)
        if d['next_offset'] is not None:
            self.send('diff','diff',base_mirror_id=p.get('base_mirror_id'),base_branch_id=p.get('base_branch_id'),offset=d['next_offset'],limit=200,generation=self.diff_generation)
            return
        self.render_diff()

    def filter_diff(self):
        if not self.diff_rows: return
        dlg=QDialog(self.page)
        dlg.setWindowTitle('筛选当前 A/B 差异')
        form=QFormLayout(dlg)
        net=QLineEdit(self.diff_filter.get('net',''))
        form.addRow('网络名（可输入部分名称）',net)
        layer=QCheckBox('仅限活动铜层')
        layer.setChecked(bool(self.diff_filter.get('layer')))
        region=QCheckBox('仅限当前视口区域')
        region.setChecked(bool(self.diff_filter.get('rect')))
        form.addRow(layer); form.addRow(region)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject); form.addRow(buttons)
        if dlg.exec():
            self.diff_filter=dict(net=net.text().strip(),layer=self.canvas.active_layer if layer.isChecked() else None,
                                  rect=self.canvas.ui_state()['viewport_mm'] if region.isChecked() else None)
            self.quality_mode='diff'
            self.show(self.quality_tab)
            self.render_diff()

    def diff_visible(self,row):
        from PySide6.QtCore import QRectF
        from .desktop_board_canvas import paint_path
        rect=self.diff_filter.get('rect')
        for f in (row.get('after'),row.get('before')):
            if not f or self.diff_filter.get('net','').casefold() not in f['net'].casefold(): continue
            if self.diff_filter.get('layer') and self.diff_filter['layer'] not in f['layers']: continue
            if rect:
                x0,y0,x1,y1=rect
                area=QRectF(x0,-y1,x1-x0,y1-y0)
                if not any(paint_path(g).boundingRect().adjusted(-.001,-.001,.001,.001).intersects(area) for g in f['geometry']): continue
            return True
        return False

    def render_diff(self):
        d=self.diff_summary
        self.quality.clear()
        a,b=d['baseline'],d['current']
        rows=[r for r in self.diff_rows if self.diff_visible(r)]
        item_row(self.quality,f"显示 {len(rows)} / {d['total']} 处差异 · 走线 {a['tracks']} → {b['tracks']} · 过孔 {a['vias']} → {b['vias']}")
        if measured:=d.get('measured'):
            before,after=measured['before'],measured['after']
            for key,title in [('open_connections','待接'),('weak_pad_contacts','未居中'),('track_length_mm','线长 mm'),('via_count','过孔')]:
                item_row(self.quality,f"{title}　{before.get(key,'—')} → {after.get(key,'—')}")
            item_row(self.quality,'本地 DRC   '+'   '.join(f"{name} {before['drc'].get(key,0)} → {after['drc'].get(key,0)}" for key,name in [('fatal','致命'),('error','错误'),('warning','警告')]))
        for row in rows:
            f=row['after'] or row['before']
            item_row(self.quality,f"{dict(added='新增',removed='移除',changed='修改')[row['state']]}  {f['kind']}  {f['net']}  {', '.join(f['layers'])}  {f['id'][:12]}",row)
        self.canvas.set_differences(rows)
    def overlay(self):
        self.canvas.set_differences([r for r in self.diff_rows if self.diff_visible(r)])
    def clear_overlay(self):
        self.canvas.set_differences([])
        self.canvas.heat_marks.clear()
        self.canvas.heat_cells.clear()
        self.canvas.viewport().update()
    def jump_diff(self,it):
        row=it.data(Qt.ItemDataRole.UserRole)
        if row and 'rule_scope' in row:
            scope=row['rule_scope']
            idx=self.layer.findData(scope['layer'])
            if idx>=0: self.layer.setCurrentIndex(idx)
            idx=self.page.network_combo.findData(scope['net'])
            if idx>=0: self.page.network_combo.setCurrentIndex(idx)
            return
        if row and 'analysis_at' in row:
            if row['analysis_at']: self.canvas.focus_point(row['analysis_at'])
            return
        if row and 'id' in row:
            if row['id'] in self.canvas.raw: self.canvas.select_feature(row['id'],focus=True)
            else:
                self.canvas.set_differences([row])
                path=self.canvas.diff_paths[0][2].boundingRect().adjusted(-.5,-.5,.5,.5) if self.canvas.diff_paths else None
                if path: self.canvas.focus_viewport((path.left(),-path.bottom(),path.right(),-path.top()))

    def layer_analysis(self,mode):
        layer=self.layer.currentData()
        if not layer or not self.page._header: return
        params={}
        if mode=='reference':
            nets=[self.page.network_combo.itemData(i) for i in range(self.page.network_combo.count()) if self.page.network_combo.itemData(i)]
            if len(nets)<2: return
            signal,ok=QInputDialog.getItem(self.page,'参考铜投影','信号网络',nets,max(0,nets.index(self.canvas.net) if self.canvas.net in nets else 0),False)
            if not ok: return
            refs=[n for n in nets if n!=signal]
            ref,ok=QInputDialog.getItem(self.page,'参考铜投影','参考网络',refs,refs.index('GND') if 'GND' in refs else 0,False)
            if not ok: return
            params=dict(signal=signal,reference=ref)
        self.quality_mode='overlay'
        self.layer_request+=1
        self.show(self.quality_tab)
        self.quality.clear()
        item_row(self.quality,'正在计算 '+self.layer.currentText()+' 的实测几何…')
        self.send('overlay','layer_analysis',mode=mode,layer=layer,generation=self.layer_request,**params)

    def present_layer(self,d):
        self.clear_overlay()
        self.analysis=d
        self.quality.clear()
        item_row(self.quality,d['label']+'  ·  '+d['layer'])
        for row in d['items']:
            pos=row.get('at_mm')
            if d['mode']=='density':
                self.canvas.heat_cells.append((row['rect_mm'],row['value']))
                title=f"占铜 {row['value']:.1f}%   ({pos[0]:.2f}, {pos[1]:.2f}) mm"
            elif d['mode']=='clearance':
                title=f"{row['rule']}   {row['value']:.3f} ×   {' / '.join(row['feature_ids'])}"
                self.canvas.heat_marks.append((pos,'#ef7863' if row['value']<1 else '#efbe63'))
            else:
                title=f"{row['layer']}   已覆盖 {row['covered_mm']:.2f} mm   缺口 {row['uncovered_mm']:.2f} mm   填充未知 {row['unavailable_mm']:.2f} mm"
                if pos: self.canvas.heat_marks.append((pos,'#ef7863'))
            item_row(self.quality,title,{'analysis_at':pos})
        if not d['items']: item_row(self.quality,'本层没有与该分析匹配的走线或样本。')
        for limitation in d.get('limitations',[]): item_row(self.quality,limitation)
        self.canvas.viewport().update()

    def side_by_side(self):
        mirror,branch=self.comparison_scope()
        self.send('open','side',mirror_id=mirror,branch_id=branch,for_mirror=self.page._header.get('mirror_id'),
                  compared_branch=self.page._header.get('branch_id'))
    def side_result(self,d):
        dialog=QDialog(self.page)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle('同步视口 · 基线 / 当前版本')
        dialog.resize(1120,670)
        layout=QHBoxLayout(dialog)
        views=[BoardCanvas(dialog),BoardCanvas(dialog)]
        sync=[False]
        def align(src,dst):
            if not sync[0] and src.loaded and dst.loaded:
                sync[0]=True
                try: dst.focus_viewport(src.ui_state()['viewport_mm'])
                finally: sync[0]=False
        for i,(h,items) in enumerate([(d['header'],d['features']),(self.page._header,self.raw)]):
            layout.addWidget(views[i])
            views[i].set_mirror(h,items,self.canvas._layers)
            views[i].view_changed.connect(lambda i=i:align(views[i],views[1-i]))
        dialog.show()

    def resources(self):
        self.resource_history_due=True
        self.show(self.resource_tab)
        self.poll_resources()
    def refresh_resource_timer(self):
        if hasattr(self,'timer'):
            self.timer.setInterval(1000 if self.page.routing.active or self.panel.isVisible() and self.panel.currentWidget() is self.resource_tab else 5000)
    def poll_resources(self):
        if not self.page.isVisible() or not self.page.connected or self.resource_pending: return
        self.resource_pending=True
        self.t0=monotonic()
        run=self.page.routing.displayed_run
        self.page.request.emit('board_lab.resources',{**self.scope(),'run_id':run if self.panel.isVisible() else None,'history':self.resource_history_due,
            'studio_action':'resources',**self.page._submit_scope()})
    def resource_result(self,d):
        self.resource_pending=False
        self.last_resources=d
        s=d['sample']
        if d.get('history'):
            self.samples.clear()
            self.samples.extend(d['history'])
            self.resource_history_due=False
        if not self.samples or s['time']>self.samples[-1]['time']: self.samples.append(s)
        while self.samples and self.samples[0]['time']<s['time']-900: self.samples.popleft()
        self.trend.samples=list(self.samples)
        self.trend.update()
        gb=lambda v:number(None if v is None else v/(1024**3),' GiB',1)
        self.readout.setText(f"CPU {number(s.get('cpu_percent'),'%')}   内存 {gb(s.get('ram_used'))} / {gb(s.get('ram_total'))}   GPU {number(s.get('gpu_percent'),'%')}   显存 {gb(s.get('vram_used'))}   {datetime.fromtimestamp(s['time']).strftime('%H:%M:%S')}")
        self.refresh_resource_timer()
        current=self.resource_details.currentItem()
        selected=current.data(Qt.ItemDataRole.UserRole) if current else None
        position=self.resource_details.verticalScrollBar().value()
        self.resource_details.clear()
        for line in [f"CPU 绿 / GPU 蓝   ·   显存 {gb(s.get('vram_used'))} / {gb(s.get('vram_total'))}   温度 {number(s.get('gpu_celsius'),' °C')}   功耗 {number(s.get('gpu_watts'),' W',1)}",
                     f"后台 CPU {number(s.get('backend_cpu_percent'),'% ',1)}  工作集 {gb(s.get('backend_rss'))}   工作台 CPU {number(s.get('desktop_cpu_percent'),'% ',1)}  工作集 {gb(s.get('desktop_rss'))}",
                     f"后台读 / 写 {number(s.get('read_bytes_per_s'),' B/s')} / {number(s.get('write_bytes_per_s'),' B/s')}    磁盘可用 {gb(s.get('disk_free'))}   活动任务 {d['jobs_active']}",
                     f"后台查询往返 {1000*(monotonic()-self.t0):.0f} ms   画布绘制 P95 {number(percentile(self.canvas.frames,.95),' ms',1)}"]:
            item_row(self.resource_details,line)
        if host:=d.get('last_host_call'):
            item_row(self.resource_details,f"最近 EDA 调用 {host.get('operation','')}   {number(host.get('elapsed_ms'),' ms',1)}   {str(host.get('started') or '')}")
        item_row(self.resource_details,f"工作台 I/O   读 {number(s.get('desktop_read_bytes_per_s'),' B/s')}   写 {number(s.get('desktop_write_bytes_per_s'),' B/s')}")
        if s.get('ram_total') and s.get('ram_used',0)>.9*s['ram_total']: item_row(self.resource_details,'提示 · 系统内存占用超过 90%')
        if s.get('vram_total') and s.get('vram_used',0)>.9*s['vram_total']: item_row(self.resource_details,'提示 · 设备显存占用超过 90%')
        for row in d.get('rounds',[]):
            stats=row['counters']
            peak=stats.get('gpu_percent') or stats.get('cpu_percent') or {}
            phase={'route':'布线','plan':'选网','check':'复核'}.get(peak.get('phase'),'')
            context=' · '.join(v for v in (phase,peak.get('network')) if v)
            item_row(self.resource_details,f"第 {row['round']} 轮 · {row['samples']} 次采样   CPU P95 {number(stats.get('cpu_percent',{}).get('p95'),'%')}   GPU 峰值 {number(stats.get('gpu_percent',{}).get('peak'),'%')}   {context}",
                     {'round':row['round'],'net':peak.get('network'),'run_id':self.page.routing.displayed_run})
        if selected:
            for i in range(self.resource_details.count()):
                item=self.resource_details.item(i)
                if item.data(Qt.ItemDataRole.UserRole)==selected: self.resource_details.setCurrentItem(item); break
        self.resource_details.verticalScrollBar().setValue(position)
        perf=getattr(self.page.routing,'performance',{})
        if perf:
            names={'plan':'选网','route':'布线','repour':'重铺','check':'复核','save':'保存'}
            if stages:=perf.get('stages_s'): item_row(self.resource_details,'累计阶段耗时   '+'   '.join(f"{names.get(k,k)} {v:.2f} s" for k,v in stages.items()))
            engines=perf.get('engines',{})
            engine_names={'native_cpu':'本机 CPU 搜索','python_cpu':'Python CPU 搜索','python_cpu_fallback':'原生搜索不可用，转 Python'}
            env=((getattr(self.page.routing,'run_snapshot',None) or {}).get('parameters') or {}).get('environment') or {}
            item_row(self.resource_details,'引擎 '+str(env.get('engine_version') or '历史未记录')+'   '+('   '.join(f"{engine_names.get(k,k)} {v} 次" for k,v in engines.items()) or '无已记录的网格搜索'))
            if perf.get('queue_s') is not None: item_row(self.resource_details,f"排队 {perf['queue_s']:.3f} s")
        if perf: item_row(self.resource_details,f"轮耗时 P50 / P95  {number(perf.get('p50_s'),' s',2)} / {number(perf.get('p95_s'),' s',2)}   接受 {perf['accepted']}/{perf['rounds']}   尝试 {number(perf.get('attempted_nets_per_s'),' 网/s',2)}")

    def inspect_peak(self,item):
        info=item.data(Qt.ItemDataRole.UserRole)
        if not info: return
        panel=self.page.routing
        self.page.workspace.open_drawer('runs')
        panel._select_run(info['run_id'])
        for i in range(panel.history.count()):
            it=panel.history.item(i)
            if (it.data(Qt.ItemDataRole.UserRole) or {}).get('round')==info['round']:
                panel.history.setCurrentItem(it)
                panel.history.scrollToItem(it)
                break
        idx=self.page.network_combo.findData(info.get('net'))
        if info.get('net') and idx>=0: self.page.network_combo.setCurrentIndex(idx)

    def write_review(self):
        self.show(self.review_tab)
        if self.page._header.get('branch_id'):
            if self.submitting or self.write_status.get('state') in ('awaiting_approval','queued','writing'):
                self.page.feedback.setText('当前提议仍在等待，先核对历史回执。')
                return
            self.review_generation += 1
            self.review = None
            self.watched_plan = None
            self.write_status = {}
            self.page.sync_availability()
            self.send('writeback.plan','write_plan')
        else: self.page.feedback.setText('先打开需要写回的本地候选。')

    def confirm_write(self):
        self.page.sync_availability()
        if not self.review or not self.page.availability['can_submit']: return
        target=self.page.target_list.selected() or {}
        h=self.page._header
        bound = self.review.get('capture_target') or {}
        if (not bound or any(target.get(k) != bound.get(k) for k in ('session','project_id','document_id'))
                or (target.get('project_id'),target.get('document_id'))!=(h.get('project_id'),h.get('document_id'))):
            self.page.feedback.setText('请在来源 PCB 列表选中与此设计一致的工程和板。')
            return
        self.submitting=True
        self.page.sync_availability()
        self.send('writeback.submit','write_submit',plan_id=self.review['plan_id'],**target,**self.page._submit_scope())

    def export(self):
        choice,ok=QInputDialog.getItem(self.page,'本地导出','选择导出范围',
                                        ['画布快照 · 仅已载入内容','完整审阅包 · 核对全部分页'],0,False)
        if ok:
            self.exporter.start(choice.startswith('完整'))

    def response(self,op,d,p):
        tag=p.get('studio_action')
        if not tag: return False
        if tag=='export_page':
            self.exporter.response(d,p)
            return True
        if tag in ('library', 'mirror_mutation'):
            if self.library:
                if tag == 'library':
                    self.library.response(d, p)
                else:
                    self.library.mutation_result(op, d, p)
            return True
        if d.get('accepted') is False:
            if tag.startswith('write_'):
                self.submitting=False
                self.review=None
                self.page.sync_availability()
            if tag=='map_notes': self.ext.note_pending=False
            self.page.feedback.setText('工作台未接受操作 · '+str(d.get('reason') or d.get('state')))
            return True
        if tag=='resources':
            self.resource_result(d)
        elif tag=='side':
            if p.get('for_mirror')==self.scope()['mirror_id'] and p.get('compared_branch')==self.scope()['branch_id']: self.side_result(d)
        elif tag=='run_compare':
            request=(p.get('mirror_id'),p.get('base_run_id'),p.get('run_id'))
            if request==self.run_comparison_request and request[0]==self.scope()['mirror_id']:
                self.run_comparison_result=d
                self.ext.present_runs(d)
        elif any(p.get(k)!=v for k,v in self.scope().items()): return True
        elif tag in ('metrics','quality'):
            self.metrics={**self.metrics,**d}
            self.render_tiles(d['metrics'])
            if self.quality_mode=='rules' and self.panel.isVisible() and self.panel.currentWidget() is self.quality_tab: self.show_rules()
            elif self.quality_mode=='metrics' and (self.panel.currentWidget() is self.quality_tab or tag=='quality'): self.render_quality()
        elif tag=='layer_analysis':
            if self.quality_mode=='overlay' and p.get('generation')==self.layer_request and d['layer']==self.layer.currentData(): self.present_layer(d)
        elif tag=='edit_rules':
            net=p['net']
            self.canvas.rules_by_net[net]=(d.get('net_rules') or {}).get(net,{})
        elif tag=='map_notes': self.ext.present_notes(d,p)
        elif tag.startswith('event_'): self.ext.event_result(tag,d)
        elif tag=='change_list': self.ext.present_changes(d,p)
        elif tag=='issues': self.present_issues(d,p)
        elif tag=='branches': self.branches(d)
        elif tag=='diff': self.present_diff(d,p)
        elif tag=='write_focus':
            self.write_view.overlay(d,p)
        elif tag=='write_plan':
            self.review=d
            self.write_view.present(d)
            self.review_progress.setText(f"候选 {d['branch_id'][:7]} · {d.get('change_count',len(d.get('changes',[])))} 个差异图元 · {d['edit_count']} 次铜操作 · 重铺 {len(d['native_pours'])} 处 · 阻断 {len(d['blockers'])} 项")
            bound = d.get('capture_target') or {}
            if bound:
                item_row(self.review_list, f"窗口 {bound['instance_id'][:8]} · 标签 {bound['tab_id']} · 仅限原活动板")
            for text in d.get('blockers',[]): item_row(self.review_list,'阻断 · '+text)
            item_row(self.review_list,f"目标 {self.page._header['board_name']} · {d['edit_count']} 项 · 源指纹 {d['source_fingerprint'][:12]}")
            item_row(self.review_list,'在「按网络审阅」中选择图元，可查看原位置和候选变化。')
            self.page.sync_availability()
        elif tag=='write_submit':
            self.submitting=False
            self.write_status=d
            self.write_view.setCurrentWidget(self.review_list)
            self.page.sync_availability()
            if delta := d.get('restore_delta'):
                item_row(self.review_list, f"整板恢复 · 将移除或改写 {delta['removed_or_modified']} 条，恢复或改写 {delta['restored_or_modified']} 条")
            if d.get('state') == 'awaiting_approval':
                item_row(self.review_list,'已提交审阅 · 请在工作台提议条核对目标并决定。')
            self.watch_write(d.get('plan_id'))
        elif tag=='write_status':
            self.present_receipt(d)
            if d.get('state') in ('awaiting_approval','queued','writing'): self.watch_write(p['plan_id'])
        elif tag=='write_history':
            self.write_view.setCurrentWidget(self.review_list)
            self.review_list.clear()
            if not d['items']: item_row(self.review_list,'这个候选尚无已提交的写回。')
            for r in d['items']:
                self.present_receipt(r,history=True)
        return True

    def select_receipt(self,it):
        receipt=it.data(Qt.ItemDataRole.UserRole)
        if receipt and receipt.get('plan_id'):
            self.write_view.show_native(receipt)
            if self.submitting or (self.write_status.get('state') in ('awaiting_approval','queued','writing')
                                   and self.write_status.get('plan_id') != receipt['plan_id']):
                return
            if self.review and self.review.get('plan_id') != receipt['plan_id']:
                self.review=None
            self.write_status=receipt
            self.page.sync_availability()
    def recover_board(self):
        receipt=self.write_status
        self.page.sync_availability()
        if not receipt.get('backup_id') or not self.restore_button.isEnabled(): return
        text=f"将审阅整板恢复。候选 {receipt['branch_id'][:8]}，写前备份 {receipt['backup_id']}。当前工程内容会再次备份。"
        if QMessageBox.question(self.page,'核对恢复目标',text)==QMessageBox.StandardButton.Yes:
            self.submitting=True
            self.page.sync_availability()
            self.send('writeback.recovery','write_submit',plan_id=receipt['plan_id'],**self.page._submit_scope())

    def present_receipt(self,r,history=False):
        names={'invalidated':'原目标变化，审批失效','awaiting_approval':'等待人工审批','queued':'排队','writing':'写入中','verified':'读回已核验',
               'restored':'已恢复并核验当前页','written_needs_review':'已写回 · 原生结果需审阅','needs_review':'部分操作待复核',
               'failed':'写回失败','cancelled':'已停止','rejected':'已拒绝','interrupted':'已中断'}
        state=r.get('state')
        title=f"{names.get(state,state)}   {r.get('applied_count',0)}/{r.get('edit_count','—')} 项"
        if not history:
            self.write_status=r
            self.write_view.show_native(r)
            self.page.sync_availability()
            self.review_progress.setText(title)
            if state in ('awaiting_approval','queued','writing'):
                self.restore_button.setEnabled(False)
                return
        it=item_row(self.review_list,title+'   '+r.get('plan_id','')[:12],r)
        if not history: self.select_receipt(it)
        if r.get('error'): item_row(self.review_list,str(r['error']))
        if counts := r.get('operation_counts'):
            item_row(self.review_list, f"已确认 {counts['confirmed']} · 待核对 {counts['unconfirmed']} · 未派发 {counts['not_dispatched']}")
            if counts.get('request_id'):
                item_row(self.review_list, f"原请求 {counts['request_id']} · {counts['receipt_state']} · 不重复派发")
        for phase, label in [('drc_before','写前 DRC'),('repour','重铺'),('save','保存'),('drc_after','写后 DRC'),('restore','整板恢复')]:
            if rid := (r.get('requests') or {}).get(phase):
                item_row(self.review_list, label+' · '+rid)
        if r.get('save_confirmed'):
            item_row(self.review_list, '宿主已确认保存 · 未验证重新打开后的持久化')
        if (r.get('pending') or {}).get('action') in ('drc_before','drc_after'):
            item_row(self.review_list, '原生检查尚待核实，刷新历史回执可核对原请求。')
        for field,name in [('backup_id','写前备份'),('before_restore_backup','恢复前备份'),('artifact_id','写回回执'),('after_fingerprint','保存后指纹')]:
            if r.get(field): item_row(self.review_list,name+'   '+r[field])
        for pour in (r.get('pour_readback') or {}).get('items',[]):
            names={'matched':'有对应读回','definition_changed':'定义变化','missing_native_fill':'缺少宿主实填',
                   'native_fill_present':'宿主产生了实填','candidate_fill_unmeasured':'候选缺少实填依据'}
            item_row(self.review_list,f"铺铜 {pour['boundary_id']}   {names[pour['state']]}   候选 {pour['candidate_islands']} / 宿主 {pour['native_islands']} 条实填记录")
        drc=r.get('native_drc') or {}
        if drc: item_row(self.review_list,f"原生 DRC   错误 {drc.get('errors','—')}   警告 {drc.get('warnings','—')}   证据 {drc.get('artifact_id','—')}")
        if r.get('native_delta'):
            delta=r['native_delta']
            item_row(self.review_list,f"相对写前   错误 {delta.get('errors',0):+d}   警告 {delta.get('warnings',0):+d}")

    def watch_write(self,key):
        self.watched_plan=key
        epoch=self.page.epoch
        if key:
            QTimer.singleShot(750,self.page,lambda:self.send('writeback.status','write_status',plan_id=key)
                              if self.page.epoch==epoch and self.watched_plan==key else None)

    def failure(self,op,message,p=None):
        if (p or {}).get('studio_action')=='export_page':
            if self.exporter.token==p.get('export_id'):
                self.exporter.cancel('未导出 · '+message[:120])
            return True
        if (p or {}).get('studio_action') in ('write_plan','write_submit','write_status'):
            self.submitting=False
            self.review=None
            self.page.sync_availability()
        if (p or {}).get('studio_action') in ('library', 'mirror_mutation'):
            if self.library:
                self.library.failure(op, message, p)
            return True
        if (op or '').startswith('board_lab.map_notes'): self.ext.note_pending=False
        if op=='board_lab.resources':
            self.resource_pending=False
            self.resource_history_due=True
            self.readout.setText('资源读数已过期 · '+message[:90])
        if op=='board_lab.drc' and self.issue_next is not None:
            self.issue_more.setEnabled(True)
        if (p or {}).get('studio_action') or op in ('board_lab.resources','board_lab.metrics','board_lab.diff','board_lab.label','board_lab.writeback.plan','board_lab.writeback.submit'):
            self.page.feedback.setText(message[:140]); self.page.feedback.setToolTip(message)
            return True
        return False
