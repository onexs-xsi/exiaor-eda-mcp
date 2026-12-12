"""Point-to-point signal routing parameters in the PCB workbench."""
from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout,
)


class SignalRoutingDialog(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.setWindowTitle('高级布线')
        self.resize(440,550)
        self.groups=page._header.get('signal_groups') or {}
        self.choices=page._header.get('nets') or []
        self.initial=page.network_combo.currentData()
        self.params={}
        vertical=QVBoxLayout(self)
        form=QFormLayout()
        vertical.addLayout(form)
        self.mode=QComboBox()
        self.mode.addItem('差分对布线','differential')
        self.mode.addItem('等长组调谐','match_length')
        form.addRow('操作',self.mode)
        self.group=QComboBox()
        form.addRow('工程约束组',self.group)
        self.nets=QListWidget()
        self.nets.setAccessibleName('成员网络，支持多选')
        self.nets.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        for name in self.choices:
            item=QListWidgetItem(name,self.nets)
            item.setData(Qt.ItemDataRole.UserRole,name)
        form.addRow('成员网络',self.nets)
        self.layer=QComboBox()
        self.layer.addItem('工程允许的铜层',None)
        for l in page._header.get('layers',[]):
            if l.get('copper_index') is not None:
                self.layer.addItem(l['name'],l['id'])
        form.addRow('工作铜层',self.layer)
        self.fields={}
        for key,title,hint in [('gap_mm','铜边间距 mm','取工程差分规则'),('tolerance_mm','长度容差 mm','取工程差分规则'),
                ('max_uncoupled_mm','每根未耦合长度上限 mm','可选'),('target_mm','目标长度 mm','匹配组内最长路径'),
                ('amplitude_mm','调谐最大振幅 mm','可选'),('timeout_s','搜索时限 s','30')]:
            field=QLineEdit()
            field.setAccessibleName(title)
            field.setPlaceholderText(hint)
            caption=QLabel(title)
            caption.setBuddy(field)
            form.addRow(caption,field)
            self.fields[key]=(caption,field)
        self.vias=QCheckBox('允许成对换层')
        self.vias.setChecked(page.sandbox.vias.isChecked())
        form.addRow(self.vias)
        self.description=QLabel()
        self.description.setWordWrap(True)
        vertical.addWidget(self.description)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('计算候选')
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        vertical.addWidget(buttons)
        self.mode.currentIndexChanged.connect(self._mode)
        self.group.currentIndexChanged.connect(self._members)
        self._mode()

    def _mode(self,*_):
        pair=self.mode.currentData()=='differential'
        self.group.blockSignals(True)
        self.group.clear()
        self.group.addItem('手动选择成员',None)
        groups=self.groups.get('differential_pairs' if pair else 'equal_length_groups',{})
        chosen=0
        for group,nets in sorted(groups.items()):
            self.group.addItem(group,list(nets))
            if self.initial in nets:
                chosen=self.group.count()-1
        self.group.setCurrentIndex(chosen)
        self.group.blockSignals(False)
        self._members()
        for key,(caption,field) in self.fields.items():
            visible=key in ('tolerance_mm','timeout_s') or (key in ('gap_mm','max_uncoupled_mm'))==pair
            caption.setVisible(visible)
            field.setVisible(visible)
        self.vias.setVisible(pair)
        self.fields['tolerance_mm'][1].setPlaceholderText('取工程差分规则' if pair else '输入本组最大长度差')
        self.description.setText('按两端焊盘中心成对扇出，核验干线间距、未耦合长度及长度差。' if pair else
                                 '从焊盘到焊盘核算直线、圆弧及已知过孔层跨。在较短路径上增加蛇形补偿。')

    def _members(self,*_):
        official=self.group.currentData()
        members=set(official or [self.initial])
        for i in range(self.nets.count()):
            item=self.nets.item(i)
            item.setSelected(item.text() in members)
        self.nets.setEnabled(official is None)

    def _submit(self):
        action=self.mode.currentData()
        nets=self.group.currentData() or [i.text() for i in self.nets.selectedItems()]
        if len(nets)<2 or action=='differential' and len(nets)!=2:
            QMessageBox.information(self,'成员网络','差分对需要选两个网络，等长组至少需要两个网络。')
            return
        values={}
        for key,(caption,field) in self.fields.items():
            if field.isHidden() or not field.text().strip():
                continue
            try:
                value=float(field.text())
                if not isfinite(value):
                    raise ValueError
            except ValueError:
                QMessageBox.information(self,'输入值',f'请在“{caption.text()}”中填写有限数值。')
                return
            values[key]=value
        if action=='match_length' and 'tolerance_mm' not in values:
            QMessageBox.information(self,'长度容差','请填写组内允许的最大长度差（mm）。')
            return
        self.params=dict(action=action,nets=nets,timeout_s=30)
        self.params.update(values)
        if self.group.currentData():
            self.params['group']=self.group.currentText()
        if self.layer.currentData():
            self.params['layers']=[self.layer.currentData()]
        if action=='differential':
            self.params['allow_vias']=self.vias.isChecked()
        self.accept()
