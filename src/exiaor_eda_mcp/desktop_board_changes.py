"""Navigation for a single reviewed candidate. Never dispatches edits."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem, QListWidget, QTabWidget, QHeaderView

from .desktop_board_canvas import POUR_LAYERS

_ROLE = Qt.ItemDataRole.UserRole


def _emphasize(item):
    font = item.font()
    font.setBold(True)
    item.setFont(font)
    item.setForeground(QColor('#e97b39'))


class WriteReview(QTabWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.sequence = 0
        self.setAccessibleName('候选写回差异和核验依据')
        self.setUsesScrollButtons(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['网络与图元', '图层', '图元', '铜操作', '变化与阻断原因'])
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnWidth(0,220)
        self.tree.setColumnWidth(1,110)
        for col in (2,3):
            self.tree.header().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemClicked.connect(self.jump)
        self.tree.itemActivated.connect(self.jump)
        self.addTab(self.tree,'按网络审阅')
        self.local, self.contacts, self.native = (QListWidget() for _ in range(3))
        for view,title in ((self.local,'本地 DRC'),(self.contacts,'未居中接点'),(self.native,'原生 DRC')):
            self.addTab(view,title)
            view.setAccessibleName(title)
            if view != self.native:
                view.itemClicked.connect(self.jump_issue)
                view.itemActivated.connect(self.jump_issue)
        self.addTab(studio.review_list, '审批与回执')
        self.reset()

    def reset(self):
        self.sequence += 1
        for i in range(self.count()):
            self.widget(i).clear()
        self.native.addItem('尚无当前候选的原生检查回执。')
        self.setCurrentIndex(0)

    def present(self, plan):
        self.reset()
        groups = {}
        for group in plan.get('network_changes', ()):
            net = group['net']
            details = (f"新增 {group['added']} · 修改 {group['modified']} · 删除 {group['removed']} · "
                       f"重铺 {group['rebuild']} · 不可写 {group['blocked']}")
            item = QTreeWidgetItem(self.tree,[net or '无网络','',str(group['objects']),str(group['operations']),details])
            item.setData(0,_ROLE,dict(net=net))
            item.setToolTip(4,details)
            groups[net] = item
        for row in [*plan.get('changes',()),*plan.get('rebuilds',())]:
            reason = row.get('reason')
            text = ('不可写 · '+reason if reason else '由宿主重铺生成' if row.get('via_rebuild') else
                    '按边界批量重铺' if row.get('state') == 'rebuild' else row['kind'])
            item = QTreeWidgetItem(groups.get(row['net'], self.tree), [
                row['action']+'  '+row['id'], row['layer'], '—' if row.get('state')=='rebuild' else '1',
                str(row.get('operations',0)), text])
            item.setData(0,_ROLE,row)
            item.setToolTip(0,row['id'])
            item.setToolTip(4,text)
            if reason:
                item.setForeground(4,QColor('#e97b39'))
        for item in groups.values():
            item.setExpanded(len(groups) <= 4)
        checks = plan.get('review_checks') or {}
        for key, view in [('local',self.local),('contacts',self.contacts)]:
            for row in checks.get(key, ()):
                change = row['change']
                title = {'new':'新增','worsened':'加重','existing':'已有'}[change]
                name = row['code'] if key=='local' else f"{row.get('ref') or row['pad_id']} / {row['track_id']}"
                view.addItem(f"{title} · {name} · {', '.join(row['nets'])} · {row.get('layer') or '跨层'}")
                item = view.item(view.count()-1)
                item.setData(_ROLE,row)
                item.setToolTip(str(row.get('rule') or name))
                if change != 'existing':
                    _emphasize(item)
            if not view.count():
                view.addItem('本次本地计算未发现此类问题。' if key in checks else '未计算')
        if plan.get('blockers'):
            self.setCurrentWidget(self.studio.review_list)

    def show_native(self, receipt):
        self.native.clear()
        for field, label in (('native_before','写前'), ('native_drc','写后')):
            value = receipt.get(field) or {}
            if value.get('complete') is not True or any(type(value.get(k)) is not int for k in ('errors','warnings')):
                self.native.addItem(label+' · 未取得完整原生 DRC，数量未知')
            else:
                self.native.addItem(f"{label} · 错误 {value['errors']} · 警告 {value['warnings']} · {value.get('artifact_id','')}")
        for key,title in [('fatal_errors','致命'),('errors','错误'),('warnings','警告')]:
            diff = (receipt.get('native_delta') or {}).get(key)
            if isinstance(diff,int):
                self.native.addItem(f"{title}数量变化  {diff:+d}")
                if diff > 0:
                    _emphasize(self.native.item(self.native.count()-1))

    def select_net(self, net):
        combo = self.studio.page.network_combo
        combo.setCurrentIndex(max(0, combo.findData(net or '')))

    def jump_issue(self, item):
        if row := item.data(_ROLE):
            self.sequence += 1
            self.select_net(next(iter(row.get('nets') or ()), ''))
            self.studio.jump_issue(item)

    def jump(self, item, column=0):
        row = item.data(0,_ROLE)
        if not row:
            return
        self.sequence += 1
        studio = self.studio
        canvas = studio.canvas
        self.select_net(row['net'])
        canvas.set_differences([])
        if 'id' not in row:
            canvas.select_feature(None)
            return
        layers = row.get('layers') or ()
        physical = next((k for k in layers if studio.layer.findData(k)>=0), None)
        if physical:
            studio.layer.setCurrentIndex(studio.layer.findData(physical))
        visible = set(layers) | {POUR_LAYERS.get(row['kind'])}
        if row['kind'] in ('pad','via','npth'):
            visible.add('through')
        view = studio.page.layer_list
        for i in range(view.count()):
            layer = view.item(i)
            if layer.data(_ROLE) in visible:
                layer.setCheckState(Qt.CheckState.Checked)
        uid = row['id']
        canvas.select_feature(uid,focus=True)
        if uid not in canvas.raw or not canvas.graphics.get(uid):
            if box := row.get('bounds_mm'):
                a,b,c,d = box
                canvas.focus_viewport((a-.65,b-.65,c+.65,d+.65))
            elif row.get('at_mm'):
                canvas.focus_point(row['at_mm'])
        if 'diff_offset' in row:
            studio.send('diff','write_focus',offset=row['diff_offset'],limit=1,
                        feature_id=uid,sequence=self.sequence)

    def overlay(self, data, params):
        if params.get('sequence') != self.sequence:
            return
        items = data.get('items') or []
        if len(items) == 1 and items[0]['id'] == params['feature_id']:
            self.studio.canvas.set_differences(items)
