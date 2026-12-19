"""Design controls for a local placement or routing preview."""
from collections import Counter
import re

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout,
    QLineEdit, QListWidget, QListWidgetItem, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)
from .desktop_widgets import button, label

_ID = Qt.ItemDataRole.UserRole


def _natural(text):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r'([0-9]+)', text)]


class DesignRules(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.kind, self.plan, self.overlay = None, None, None
        self.allowed = False
        self.parts, self.nets, self.features = {}, {}, {}
        self.disabled = set()
        self.expiry = QTimer(self, singleShot=True, interval=300000)
        self.expiry.timeout.connect(lambda: self.clear('预览已过期，请重新预览。'))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title = label('', 'connectedTitle')
        layout.addWidget(self.title)
        scroll = QScrollArea()
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        self.form = content
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 2, 5, 2)
        body.setSpacing(6)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.info = label('', 'tiny', True)
        body.addWidget(self.info)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        scroll.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        self.search.textChanged.connect(self.filter_rows)
        body.addWidget(self.search)
        self.items = QListWidget()
        self.items.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.items.setMinimumHeight(96)
        self.items.setMaximumHeight(196)
        self.items.itemSelectionChanged.connect(self.changed)
        body.addWidget(self.items, 1)
        self.actions = QWidget()
        controls = QHBoxLayout(self.actions)
        controls.setContentsMargins(0, 0, 0, 0)
        self.similar = button('同封装', self.select_family, name='linkAction')
        self.similar.setToolTip('按首个已选器件的封装选中全部未锁定同类器件')
        controls.addWidget(button('取画板选区', self.from_canvas, name='linkAction'))
        controls.addWidget(self.similar)
        controls.addWidget(button('清空', self.items.clearSelection, name='linkAction'))
        body.addWidget(self.actions)
        self.place_box = QWidget()
        grid = QGridLayout(self.place_box)
        grid.setContentsMargins(0, 0, 0, 0)

        def field(row, col, name, default=0, maximum=200000):
            spin = QDoubleSpinBox()
            spin.setDecimals(3)
            spin.setRange(-200000 if row == 1 else 0, maximum)
            spin.setSingleStep(.1 if row == 3 else .5)
            spin.setValue(default)
            spin.setMinimumWidth(65)
            spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            spin.setAccessibleName(name + '（毫米）')
            spin.valueChanged.connect(self.changed)
            if row == 2:
                spin.setSpecialValueText('自动')
            grid.addWidget(label(name, 'tiny'), 2*row, col)
            grid.addWidget(spin, 2*row+1, col)
            return spin

        self.columns = QSpinBox()
        self.columns.setRange(1, 250)
        self.columns.setValue(4)
        self.columns.setPrefix('每行 ')
        self.columns.setSuffix(' 个')
        self.columns.valueChanged.connect(self.changed)
        self.manual = QCheckBox('指定起点')
        grid.addWidget(self.columns, 0, 0)
        grid.addWidget(self.manual, 0, 1)
        self.x = field(1, 0, '起点 X')
        self.y = field(1, 1, '起点 Y')
        self.x.setEnabled(False)
        self.y.setEnabled(False)
        self.manual.toggled.connect(self.changed)
        self.px = field(2, 0, '水平中心距')
        self.py = field(2, 1, '垂直中心距')
        self.gap = field(3, 0, '器件最小间隙', .5, 20)
        self.edge = field(3, 1, '最小板边距离', .5, 20)
        body.addWidget(self.place_box)
        self.route_box = QWidget()
        row = QHBoxLayout(self.route_box)
        row.setContentsMargins(0, 2, 0, 2)
        self.layer = QComboBox()
        self.layer.setAccessibleName('规则布线铜层')
        self.layer.currentIndexChanged.connect(self.changed)
        self.vias = QCheckBox('允许换层')
        self.vias.toggled.connect(self.changed)
        row.addWidget(self.layer, 1)
        row.addWidget(self.vias)
        body.addWidget(self.route_box)
        self.summary = label('', 'tiny', True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.summary)
        body.addStretch(1)
        self.preview = button('预览', lambda: self.submit(False), True)
        self.save = button('保存为方案', lambda: self.submit(True))
        self.save.setToolTip('保存已核对的预览到本地方案，不写回 EDA')
        self.reset = button('撤回预览', lambda: self.clear(), name='linkAction')
        layout.addWidget(self.preview)
        actions = QHBoxLayout()
        actions.addWidget(self.reset)
        actions.addWidget(self.save, 1)
        layout.addLayout(actions)
        self.hide()

    def load(self, header, features):
        self.clear()
        self.features = {r['id']:r for r in features}
        top = next((l['id'] for l in header['layers'] if l.get('copper_index') == 0), None)
        pins = {f.get('owner_id') for f in features if f['kind']=='pad' and top in f['layers']}
        self.parts = {u:r for u,r in self.features.items() if r['kind']=='component' and top in r['layers']
                      and u in pins and r.get('anchor_mm')}
        self.disabled = {f.get('owner_id') or f['id'] for f in features if f.get('locked')}
        counts = Counter(f.get('net') for f in features if f['kind']=='pad' and (f.get('net') or '').strip())
        self.nets = {n:v for n,v in counts.items() if v >= 2}
        self.layer.blockSignals(True)
        self.layer.clear()
        self.layer.addItem('全部可用铜层', None)
        for l in header['layers']:
            if l.get('copper_index') is not None:
                self.layer.addItem(l['name'], l['id'])
        self.layer.blockSignals(False)
        if self.kind:
            self.open_mode(self.kind)

    def open_mode(self, kind):
        self.clear()
        self.kind = kind
        self.page.feedback.setText('选择器件，设置摆放规则。' if kind == 'place' else '选择网络，核对布线规则。')
        place = kind == 'place'
        self.similar.setVisible(place)
        self.search.clear()
        self.search.setPlaceholderText('筛选位号或器件名' if place else '筛选网络名')
        self.info.setText('顶层器件按位号向右、向下排列。单位 mm，自动中心距按外形和焊盘计算。' if place else
                          '选择 1–8 个普通网络。按工程线宽、净空和板边规则连接焊盘，保留已有走线。')
        self.items.blockSignals(True)
        self.items.clear()
        if place:
            for u in sorted(self.parts, key=lambda u:_natural(self.parts[u].get('ref') or u)):
                r = self.parts[u]
                text = (r.get('ref') or u) + '    ' + (r.get('label') or '')
                it = QListWidgetItem(text + ('  · 已锁定' if u in self.disabled else ''), self.items)
                it.setData(_ID, u)
                if u in self.disabled:
                    it.setFlags(Qt.ItemFlag.NoItemFlags)
        else:
            for n in sorted(self.nets, key=_natural):
                QListWidgetItem(f'{n}    ·    {self.nets[n]} 个焊盘', self.items).setData(_ID, n)
        self.items.blockSignals(False)
        populated = bool(self.items.count())
        self.actions.setVisible(populated)
        self.search.setVisible(populated)
        self.items.setVisible(populated)
        self.place_box.setVisible(place and populated)
        self.route_box.setVisible(not place and populated)
        if not populated:
            self.info.clear()
        self.from_canvas()

    def filter_rows(self, text):
        for i in range(self.items.count()):
            it = self.items.item(i)
            it.setHidden(text.casefold() not in it.text().casefold())

    def selected(self):
        return [r.data(_ID) for r in sorted(self.items.selectedItems(), key=self.items.row)]

    def select(self, keys):
        self.items.blockSignals(True)
        for i in range(self.items.count()):
            it = self.items.item(i)
            it.setSelected(it.data(_ID) in keys and bool(it.flags() & Qt.ItemFlag.ItemIsEnabled))
        self.items.blockSignals(False)
        self.changed()

    def from_canvas(self):
        rows = (self.features[u] for u in self.page.canvas.selected_ids if u in self.features)
        self.select({(r.get('owner_id') or r['id']) if self.kind == 'place' else r.get('net') for r in rows})

    def select_family(self):
        selected = self.selected()
        if selected and (foot := self.parts[selected[0]].get('footprint_ref')):
            self.search.clear()
            self.select({u for u,r in self.parts.items() if r.get('footprint_ref') == foot})

    def changed(self):
        if not self.kind:
            return
        keys = self.selected()
        place = self.kind == 'place'
        self.title.setText(('规则摆放' if place else '规则布线') + f'    ·    已选 {len(keys)} / {self.items.count()}')
        if place:
            self.similar.setEnabled(bool(keys and self.parts[keys[0]].get('footprint_ref')))
            for i,w in enumerate((self.x, self.y)):
                w.setEnabled(self.manual.isChecked())
                if keys and not self.manual.isChecked():
                    w.blockSignals(True)
                    w.setValue(self.parts[keys[0]]['anchor_mm'][i])
                    w.blockSignals(False)
        self.vias.setEnabled(self.layer.currentData() is None and self.layer.count() > 2)
        self.clear()

    def clear(self, message=''):
        self.plan = None
        self.expiry.stop()
        if self.overlay is not None and self.overlay is self.page.canvas.diff_paths:
            self.page.canvas.set_differences([])
        self.overlay = None
        if not message and self.kind:
            if self.kind == 'place':
                message = ('按二维占位核对器件、孔、禁放区和板框。3D 模型请在键盘布局中核对。'
                           if self.parts else '没有可摆放的顶层器件，请核对原点和焊盘。')
            else:
                message = ('仅在所选网络全部连通且未增加检查错误时可保存。'
                           if self.nets else '没有至少连接两个焊盘的网络，请先在 EDA 分配网络并重新读取 PCB。')
        self.summary.setText(message)
        self.update_actions(self.allowed)

    def update_actions(self, allowed):
        self.allowed = allowed
        self.form.setEnabled(allowed)
        count = len(self.items.selectedItems())
        self.preview.setEnabled(allowed and 0 < count <= (250 if self.kind == 'place' else 8))
        self.preview.setText('预览摆放' if self.kind == 'place' else '预览布线')
        self.save.setEnabled(allowed and self.plan is not None and self.overlay is self.page.canvas.diff_paths)
        self.reset.setEnabled(allowed and self.overlay is not None)

    def params(self):
        if self.kind == 'route':
            layer = self.layer.currentData()
            return dict(action='rule_route', nets=self.selected(), layers=[layer] if layer else None,
                        allow_vias=not layer and self.layer.count() > 2 and self.vias.isChecked())
        rules = dict(columns=self.columns.value(), pitch_x_mm=self.px.value(), pitch_y_mm=self.py.value(),
                     gap_mm=self.gap.value(), edge_mm=self.edge.value())
        if self.manual.isChecked():
            rules['origin_mm'] = [self.x.value(), self.y.value()]
        return dict(action='rule_place', component_ids=self.selected(), placement_rules=rules)

    def submit(self, save):
        params = self.params()
        if save:
            if not self.plan or self.overlay is not self.page.canvas.diff_paths:
                self.clear('画板标注已变化，请重新预览。')
                return
            params['plan_token'] = self.plan
        else:
            self.clear('正在本地检查规则和几何…')
        self.page._local(self.kind, params)

    def response(self, result, params):
        if not self.kind or any(params.get(k) != v for k,v in self.params().items()):
            self.clear('选区或规则已变化，请重新预览。')
            return
        details = result.get('result', {})
        state = result.get('state')
        lines = []
        if state == 'preview':
            self.plan = result['plan_token']
            self.expiry.start()
            lines.append('可保存 · 黄线为方案，粉色虚线为原位' if self.kind == 'place' else '可保存 · 黄线为新增走线')
        elif state == 'no_change':
            lines.append('当前设计无需调整')
        else:
            lines.append('无法保存 · 请检查以下条件')
        if state == 'rejected':
            lines.append('协作状态已变化，请刷新后重新预览。')
        lines.extend(details.get('messages') or [])
        if spec := details.get('placement_rules'):
            lines.append(f"移动 {len(details['component_deltas'])} 个器件 · 中心距 {spec['pitch_x_mm']:g} × {spec['pitch_y_mm']:g} mm")
        if details.get('nets'):
            lines.append(f"新增 {details['added_length_mm']:.2f} mm · {details['new_tracks']} 段 · {details['new_vias']} 个过孔")
            lines.extend(f"{r['net']} · 连通组 {r['initial_islands']} → {r['remaining_islands']}" for r in details['nets'])
        if widths := details.get('actual_widths_mm'):
            lines.append('实际线宽 ' + ' / '.join(f'{w:g}' for w in widths) + ' mm')
        if skipped := details.get('skipped_connected'):
            lines.append('已连通，跳过 ' + '、'.join(skipped))
        for r in details.get('rule_evidence', []):
            layer = self.layer.itemText(self.layer.findData(r['layer']))
            lines.append(f"{r['net']} · {layer} · 首选线宽 {r['preferred_mm']:g} mm\n"
                         f"线间 {r['track_mm']:g} · 焊盘 {r['pad_mm']:g} · 板边 {r['edge_mm']:g} mm")
            if via := r.get('via_mm'):
                lines.append(f'过孔外径 {via[0]:g} · 孔径 {via[1]:g} mm')
        if details.get('geometry'):
            self.page.studio.clear_overlay()
            self.page.canvas.set_differences(details['geometry'])
            self.overlay = self.page.canvas.diff_paths
        self.summary.setText('\n'.join(lines))
        self.page.feedback.setText(lines[0] if state == 'preview' else ' · '.join(lines[:2])[:110])
        self.update_actions(self.allowed)
