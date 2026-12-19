"""User-reviewed keyboard placement, bound to the current candidate or a local physical sample."""
import json
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Qt
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QSpinBox, QVBoxLayout,
)

from .board_lab.ir import Layer, _feature
from .board_lab.keyboard import KeyBoard, fingerprint
from .desktop_key_canvas import KeyCanvas, mesh_image
from .desktop_key_fixture import read_fixture, match_sample
from .desktop_key_mapping import SwitchMesh
from .desktop_key_plan import KeyPlan

STYLE = """
QDialog { background: #152536; color:#e6f0fa; }
QLabel { color:#d4e5f3; background:transparent; font-size:13px }
QLabel#section { color:#73e2d0; font-weight:600; font-size:15px }
QLabel#message { color:#ffbb88 }
QFrame#side { background:#1c3145; border-radius:10px }
QPushButton { background:#27445e; color:#edf6ff; border:1px solid #355974; border-radius:6px;
              padding:5px 10px; min-height:20px; font-size:13px }
QPushButton:hover {background:#305976}
QPushButton#primary {background:#65dcca; color:#0d3337; font-weight:600}
QPushButton#primary:hover {background:#95efdb}
QPushButton#primary:disabled, QPushButton:disabled {background:#233749; color:#8095aa; border-color:#334456}
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox, QTableWidget { background:#112234; color:#e8f5ff;
  border:1px solid #43617a; padding:4px; border-radius:4px; min-height:21px; font-size:13px }
QComboBox QAbstractItemView, QMenu, QHeaderView::section {background:#1c3145; color:#e8f5ff}
QDoubleSpinBox:disabled, QLineEdit:disabled {color:#8095aa}
QPushButton:focus, QLineEdit:focus, QDoubleSpinBox:focus {border:1px solid #86eddd}
"""


def button(title, slot=None, primary=False):
    b = QPushButton(title)
    b.setAutoDefault(False)
    if slot:
        b.clicked.connect(slot)
    if primary:
        b.setObjectName('primary')
    return b


def text(value, style=''):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(style)
    return label


def number(title, minimum, maximum, step, value=0):
    box = QDoubleSpinBox()
    box.setAccessibleName(title)
    box.setDecimals(3)
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setValue(value)
    box.setKeyboardTracking(False)
    return box


def save_file(path, draft):
    stream = QSaveFile(str(path))
    data = draft.encode()
    if (not stream.open(QIODevice.OpenModeFlag.WriteOnly) or stream.write(data) != len(data)
            or not stream.commit()):
        raise OSError(stream.errorString())


def row(layout, *widgets):
    line = QHBoxLayout()
    for widget in widgets:
        if widget is None:
            line.addStretch()
        else:
            line.addWidget(widget)
    layout.addLayout(line)


def choose_parts(page, board):
    dialog = QDialog(page)
    dialog.setWindowTitle('从设计选取按键')
    dialog.setStyleSheet(STYLE)
    layout = QVBoxLayout(dialog)
    layout.addWidget(text('勾选按键位号，未选器件将作为固定参照。阵列按列表顺序排布。'))
    items = QListWidget()
    items.setStyleSheet('QListWidget{background:#112234;color:#dcf2fa} QListWidget::item{padding:5px}')
    for uid in board.switches:
        f = board.parts[uid]
        title = '    '.join(filter(None, [board.name(uid), f.label, f.footprint_ref,
                                          f'{len(board.pads[uid])} 焊盘', '已锁定' if uid in board.locked else '']))
        item = QListWidgetItem(title, items)
        item.setCheckState(Qt.CheckState.Unchecked)
    layout.addWidget(items)
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel|QDialogButtonBox.StandardButton.Ok)
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    def same():
        if items.currentRow() >= 0:
            first = board.parts[board.switches[items.currentRow()]]
            for i, uid in enumerate(board.switches):
                f = board.parts[uid]
                if first.footprint_ref and first.footprint_ref == f.footprint_ref and first.label == f.label:
                    items.item(i).setCheckState(Qt.CheckState.Checked)
    row(layout, button('勾选同名称、同封装', same), None, actions)
    dialog.resize(640,440)
    if dialog.exec():
        return [u for i,u in enumerate(board.switches) if items.item(i).checkState()==Qt.CheckState.Checked]


def open_keyboard(page):
    try:
        if page.canvas.loaded:
            header = page._header
            board = KeyBoard(tuple(_feature(f) for f in page.studio.raw),
                             [Layer(**layer) for layer in header['layers']])
            selected = choose_parts(page, board)
            if not selected:
                return
            if len(selected) > 250:
                raise ValueError('一次最多核对 250 个键位')
            source = fingerprint([page._snapshot_key(), header['source_fingerprint']])
            dialog = KeyboardDialog(page, board, {}, selected, source)
        else:
            name, _ = QFileDialog.getOpenFileName(page, '打开机械样板', '', '机械样板 (*.keypcb.json)')
            if not name:
                return
            dialog = KeyboardDialog(page, *read_fixture(name), fixture=name)
        dialog.exec()
    except (OSError, ValueError) as exc:
        QMessageBox.warning(page, '键盘布局', str(exc))


class KeyboardDialog(QDialog):
    def __init__(self, page, board, meshes, selection, source, fixture=''):
        super().__init__(page)
        self.page, self.epoch, self.fixture = page, page.epoch, fixture
        self.board, self.meshes = board, meshes
        self.plan = KeyPlan(board, selection, source)
        self.setWindowTitle('绘板实验室 · 键盘布局')
        self.setStyleSheet(STYLE)
        self.resize(1110, 712)
        root = QVBoxLayout(self)
        root.setContentsMargins(18,14,18,14)
        root.setSpacing(10)
        title = '机械样板 · 仅本地' if fixture else page._header['board_name']
        row(root, text('键盘布局', 'section'), text(title[:42]), None,
            button('核对样板…', self.open_sample) if not fixture else text('无工程写入'),
            button('复制协作单', self.copy), button('粘贴建议', self.paste))
        layout = QHBoxLayout()
        root.addLayout(layout, 1)
        left = QVBoxLayout()
        layout.addLayout(left, 1)
        self.undo = button('撤销', self.back)
        self.redo = button('重做', self.forward)
        self.canvas = KeyCanvas(self.plan, meshes)
        self.canvas.selected.connect(self.select)
        self.canvas.moved.connect(lambda u, pos: self.change({u:pos}))
        self.canvas.hovered.connect(self.check_drag)
        self.model_toggle = button('仅看封装', self.toggle)
        self.grid = number('吸附间距', .01, 10, .05, .25)
        self.grid.setSuffix(' mm')
        self.grid.valueChanged.connect(lambda v: setattr(self.canvas,'step',v))
        row(left, self.undo, self.redo, None, text('吸附'), self.grid,
            self.model_toggle, button('适屏', self.canvas.fit))
        left.addWidget(self.canvas, 1)
        self.summary = text('')
        self.status = text('', 'message')
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(38)
        left.addWidget(self.summary)
        left.addWidget(self.status)
        pane = QFrame()
        pane.setObjectName('side')
        pane.setFixedWidth(310)
        layout.addWidget(pane)
        side = QVBoxLayout(pane)
        side.setContentsMargins(15,12,15,12)
        side.setSpacing(8)
        self.selector = QComboBox()
        self.selector.setMinimumWidth(115)
        self.selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for uid in selection:
            self.selector.addItem(self.plan.alias[uid],uid)
        self.selector.currentIndexChanged.connect(lambda: self.select(self.selector.currentData()))
        self.pin = button('固定', self.pin_key)
        row(side, text('键位', 'section'), self.selector, None, self.pin)
        self.thumb = text('')
        self.thumb.setFixedSize(84,67)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.model = text('')
        self.model.setWordWrap(True)
        row(side, self.thumb, self.model)
        self.footprint = text('')
        self.footprint.setWordWrap(True)
        side.addWidget(self.footprint)
        if not fixture:
            row(side, button('绑定模型…', self.attach), button('应用到同款…', self.attach_group))
        self.x, self.y = [number(label, -200000, 200000, .25) for label in ('X', 'Y')]
        for box in (self.x, self.y):
            box.valueChanged.connect(self.place)
        row(side, text('X'), self.x, text('Y'), self.y)
        self.diff = text('')
        side.addWidget(self.diff)
        self.resolve = button('预览就近避让', self.suggest)
        self.resolve.setToolTip('仅移动所选按键，按吸附间距在周边最多 32 格、12 mm 内搜索。可撤销。')
        side.addWidget(self.resolve)
        side.addSpacing(4)
        side.addWidget(text('阵列  /  mm', 'section'))
        self.columns = QSpinBox()
        self.columns.setRange(1,len(selection))
        self.columns.setValue(min(4,len(selection)))
        self.px, self.py = [number(label,.01,1000,.25,8) for label in ('列距', '行距')]
        row(side, text('列数'), self.columns, None, text('最小间隙'), self.make_gap())
        row(side, text('列距'), self.px, text('行距'), self.py)
        self.align = button('从首键向右、向下预排', self.arrange)
        side.addWidget(self.align)
        side.addWidget(text('固定键保留原位  ·  阵列按位号顺序'))
        side.addStretch()
        self.fixed = text('')
        self.fixed.setWordWrap(True)
        side.addWidget(self.fixed)
        self.submit = button('另存样板…' if fixture else '生成本地候选', self.apply, True)
        row(root, text('拖动调位   ·   滚轮缩放   ·   中键平移   ·   虚线表示原位'), None,
            button('关闭', self.reject), self.submit)
        for k, slot in [('Ctrl+Z', self.back), ('Ctrl+Y', self.forward)]:
            shortcut = QShortcut(QKeySequence(k), self)
            shortcut.activated.connect(slot)
        self.refresh()

    def make_gap(self):
        self.gap = number('最小间隙',0,20,.1,self.plan.gap)
        self.gap.valueChanged.connect(self.set_gap)
        return self.gap

    def set_gap(self, value):
        self.plan.gap = value
        self.refresh()

    def select(self, uid):
        self.canvas.active = uid
        self.refresh()

    def toggle(self):
        self.canvas.show_mesh = not self.canvas.show_mesh
        self.model_toggle.setText('仅看封装' if self.canvas.show_mesh else '显示模型')
        self.canvas.update()

    def change(self, positions):
        try:
            self.plan.change(positions)
            self.refresh()
        except ValueError as exc:
            self.status.setText(str(exc))

    def place(self):
        self.change({self.canvas.active: (self.x.value(), self.y.value())})

    def pin_key(self):
        self.plan.pin(self.canvas.active)
        self.refresh()

    def back(self):
        self.plan.history()
        self.refresh()

    def forward(self):
        self.plan.history(True)
        self.refresh()

    def arrange(self):
        try:
            self.plan.align(self.columns.value(), self.px.value(), self.py.value())
            self.refresh()
        except ValueError as exc:
            self.status.setText(str(exc))

    def suggest(self):
        uid = self.canvas.active
        try:
            at = self.board.nearby(uid, self.plan.targets, self.plan.gap, self.canvas.step)
            self.change({uid: at})
        except ValueError as exc:
            self.status.setText(str(exc))

    def check_drag(self, uid, pos):
        self.feedback({**self.plan.targets, uid:pos})
    def feedback(self, targets):
        plan, b = self.plan, self.board
        errors = self.canvas.errors = b.check(targets, plan.gap)
        self.submit.setEnabled(not errors and bool(plan.changed()))
        uid = self.canvas.active
        self.resolve.setEnabled(uid in errors and uid in self.meshes and uid not in plan.pinned)
        changes = len(plan.changed())
        self.summary.setText(f'{len(targets)} 个按键    /    固定 {len(plan.pinned)}    /    移动 {changes}    /    待处理 {len(errors)}')
        if errors:
            ids = sorted(errors, key=lambda u:u!=self.canvas.active)
            def description(u):
                what = errors[u][0]
                if what.startswith(('未核对', '板边', '器件或')):
                    return f'{b.name(u)} · {what}'
                return f'{b.name(u)} 与 {what} 重叠或间隙不足 {plan.gap:g} mm'
            msg = '    '.join(description(u) for u in ids[:3])
            self.status.setText(msg[:128])
        else:
            self.status.setText('键位投影与焊盘间隙通过。尚未检查竖向装配、电气与走线。')
        self.canvas.update()

    def refresh(self):
        uid = self.canvas.active
        plan, b = self.plan, self.board
        frozen = uid in plan.pinned
        self.selector.blockSignals(True)
        self.selector.setCurrentIndex(self.selector.findData(uid))
        self.selector.blockSignals(False)
        self.pin.setText('解锁' if frozen else '固定')
        self.pin.setEnabled(uid not in b.locked)
        self.pin.setToolTip('改变固定状态会清空撤销历史')
        for box, v in zip((self.x,self.y),plan.targets[uid]):
            box.blockSignals(True)
            box.setValue(v)
            box.setEnabled(not frozen)
            box.blockSignals(False)
        dx, dy = (a-b0 for a,b0 in zip(plan.targets[uid],plan.initial[uid]))
        self.diff.setText(f'相对原位    ΔX {dx:+.3f}     ΔY {dy:+.3f} mm')
        self.undo.setEnabled(bool(plan.undo_stack))
        self.redo.setEnabled(bool(plan.redo_stack))
        part = b.parts[uid]
        mesh = self.meshes.get(uid)
        self.thumb.clear()
        if mesh:
            image,_ = mesh_image(mesh, True)
            self.thumb.setPixmap(QPixmap.fromImage(image).scaled(self.thumb.size(),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            a, c = [max(axis)-min(axis) for axis in zip(*mesh.hull)]
            self.model.setText(f'{(part.device_ref if self.fixture else mesh.name)[:21]}\n{a:.2f} × {c:.2f} mm\n高度 {mesh.z[1]-mesh.z[0]:.2f} mm')
            self.model.setToolTip(mesh.name+'\nSHA-256 '+mesh.digest)
        else:
            self.model.setText('请选择以封装原点对齐的毫米 OBJ / STL')
        self.footprint.setText(f'{len(b.pads[uid])} 焊盘  ·  {(part.footprint_ref or part.label or "封装未命名")[:32]}')
        others = [u for u in b.parts if u not in plan.targets]
        info = f'固定参照 {len(others)} 个  ·  孔与禁区 {len(b.obstacles)} 处'
        if others:
            u = others[0]
            info += f'\n{b.name(u)}  {b.parts[u].label}'[:36]
            if u in self.meshes:
                mesh = self.meshes[u]
                a, c = [max(axis)-min(axis) for axis in zip(*mesh.hull)]
                info += f'\n{a:.2f} × {c:.2f} × {mesh.z[1]-mesh.z[0]:.2f} mm  ·  {len(b.pads[u])} 焊盘'
        if any(u not in self.meshes for u in others):
            info += '\n未绑定模型的参照仅按已有外框与焊盘检查'
        if any(b.envelopes[u].is_empty for u in others):
            info += '\n存在缺失占位几何的参照，请在 EDA 复核'
        self.fixed.setText(info)
        self.feedback(plan.targets)

    def attach(self):
        self.load_mesh(False)

    def attach_group(self):
        self.load_mesh(True)

    def load_mesh(self, group):
        uid = self.canvas.active
        first = self.board.parts[uid]
        ids = [uid]
        if group:
            if not first.footprint_ref:
                self.status.setText('封装标识缺失，请逐个绑定')
                return
            ids = [u for u in self.plan.targets if self.board.parts[u].footprint_ref == first.footprint_ref
                   and self.board.parts[u].label == first.label]
        name,_ = QFileDialog.getOpenFileName(self,'选择器件的毫米模型','','三维模型 (*.obj *.stl)')
        if not name:
            return
        try:
            mesh = SwitchMesh.load(name)
            info = f'{mesh.name} · {len(ids)} 个键位\n请确认模型以毫米计，XY 原点与封装一致，未附加偏移或旋转。'
            if QMessageBox.question(self,'核对模型',info) != QMessageBox.StandardButton.Yes:
                return
            self.board.attach({u:mesh.evidence() for u in ids})
            self.meshes.update({u:mesh for u in ids})
            self.refresh()
        except (ValueError,OSError) as exc:
            self.status.setText(str(exc))

    def copy(self):
        QApplication.clipboard().setText(self.plan.exchange())
        self.status.setText('已复制板框、障碍与键位。请让协作者仅修改 proposal.targets_mm 并返回 proposal。')

    def paste(self):
        try:
            self.plan.accept(QApplication.clipboard().text())
            self.refresh()
        except (ValueError, RecursionError) as exc:
            self.status.setText('未采纳建议 · '+str(exc)[:90])

    def open_sample(self):
        name,_ = QFileDialog.getOpenFileName(self,'打开机械样板','','机械样板 (*.keypcb.json)')
        if name:
            try:
                sample, meshes, keys, _ = read_fixture(name)
                matched, edits = match_sample(self.board, self.plan.targets, sample, meshes, keys)
                targets = {u:edits.get(u, at) for u,at in self.plan.initial.items()}
                if any(targets[u] != self.plan.targets[u] for u in self.plan.pinned):
                    raise ValueError('样板会改变已固定键位，未套用')
                info = (f'板框、安装孔与 {len(matched)} 个封装的焊盘已匹配。\n'
                        f'模型文件 {", ".join(sorted({m.name for m in matched.values()}))[:100]}\n'
                        '请核对型号与原点。确认后将预览样板键位，现有固定键与间隙保留。')
                if QMessageBox.question(self, '核对样板', info) != QMessageBox.StandardButton.Yes:
                    return
                self.board.attach({u:m.evidence() for u,m in matched.items()})
                self.meshes.update(matched)
                self.change(targets)
            except (OSError,ValueError) as exc:
                self.status.setText(str(exc))

    def apply(self):
        try:
            payload = self.plan.payload()
            if self.fixture:
                name,_ = QFileDialog.getSaveFileName(self,'另存机械样板','','机械样板 (*.keypcb.json)')
                if name:
                    self.save_sample(name)
                    self.status.setText('已保存到 '+name)
                return
            if self.page.epoch != self.epoch:
                raise ValueError('当前设计已变化，请重新核对按键')
            if not self.page._local('place', payload):
                raise ValueError('工作台正忙或已断开，请稍后重试')
            self.accept()
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))

    def save_sample(self, name):
        path = Path(name if name.lower().endswith('.keypcb.json') else name+'.keypcb.json')
        if path.resolve() == Path(self.fixture).resolve():
            raise ValueError('请另选文件，保留基准样板')
        with Path(self.fixture).open('rb') as stream:
            doc = json.loads(stream.read(16*1024*1024+1))
        if fingerprint(doc) != self.plan.source:
            raise ValueError('基准样板已变更，请重新打开')
        doc.update(pinned=sorted(self.plan.pinned), gap_mm=self.plan.gap)
        for part in doc['parts']:
            if part['ref'] in self.plan.targets:
                part['at'] = self.plan.targets[part['ref']]
        save_file(path, json.dumps(doc, ensure_ascii=False, allow_nan=False))
