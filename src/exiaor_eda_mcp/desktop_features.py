"""Dialog for managing experimental features and their affiliated MCP tools."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QWidget

from .desktop_dialog_widgets import divider, icon, label, message_text, page, panel, role
from .features import FEATURES


class ExperimentalFeaturesDialog(QDialog):
    """Show the scope of each switch and keep it in sync with the backend."""

    feature_toggled = Signal(str, bool)

    def __init__(self, flags: dict[str, bool], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle('实验性功能')
        self._toggles: dict[str, QPushButton] = {}
        self._badges: dict[str, QLabel] = {}

        body = page(self, 568, 398)
        body.addWidget(label('实验性功能', 'dialogTitle'))
        body.addWidget(label('默认关闭。关闭时，工作台隐藏对应入口，'
                             '后台会停用相关接口和 MCP 工具。'))

        for key, spec in FEATURES.items():
            card = panel(body)
            header = QHBoxLayout()
            header.setSpacing(12)
            header.addWidget(icon("flask"))
            header.addWidget(label(spec.title, 'dialogHeading'))
            state = self._badges[key] = label('', wrap=False)
            header.addWidget(state)
            header.addStretch()
            toggle = self._toggles[key] = QPushButton()
            toggle.setCheckable(True)
            toggle.setCursor(Qt.CursorShape.PointingHandCursor)
            toggle.setMinimumWidth(86)
            toggle.setAutoDefault(False)
            toggle.setAccessibleName(f'{spec.title}实验性功能开关')
            toggle.clicked.connect(lambda checked, k=key: self.feature_toggled.emit(k, bool(checked)))
            header.addWidget(toggle)
            card.addLayout(header)
            card.addWidget(label(spec.summary))
            card.addWidget(divider())
            scope = QGridLayout()
            scope.setHorizontalSpacing(20)
            scope.setVerticalSpacing(6)
            scope.setColumnStretch(1, 1)
            values = [('工作台页面', ', '.join(spec.ui_pages)),
                      ('MCP 工具', f'{spec.mcp_tool_count_hint} 项' if spec.mcp_tool_count_hint else ''),
                      ('后台接口', ', '.join(p + '*' for p in spec.rpc_prefixes))]
            for i, (title, value) in enumerate(values):
                if value:
                    scope.addWidget(label(title, wrap=False), i, 0)
                    scope.addWidget(label(value, 'dialogName'), i, 1)
            card.addLayout(scope)
        body.addWidget(label('更改立即生效。已连接的 MCP 客户端可能需要刷新或重新连接。', 'dialogTip'))

        self.status_label = label()
        self.status_label.hide()
        body.addWidget(self.status_label)
        self.close_button = QPushButton('完成')
        self.close_button.setObjectName('primary')
        self.close_button.setMinimumWidth(96)
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.clicked.connect(self.accept)
        body.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignRight)
        body.addStretch()
        self.sync_flags(flags)

    def sync_flags(self, flags: dict[str, bool], *, busy: bool = False):
        for key, spec in FEATURES.items():
            enabled = bool(flags.get(key, spec.default_enabled))
            toggle = self._toggles[key]
            blocked = toggle.blockSignals(True)
            toggle.setChecked(enabled)
            toggle.setText('关闭' if enabled else '开启')
            toggle.setEnabled(not busy)
            toggle.blockSignals(blocked)
            badge = self._badges[key]
            badge.setText('正在切换…' if busy else '已开启' if enabled else '已关闭')
            role(badge, 'statusTagOk' if enabled and not busy else 'statusTagMuted')

    def set_status(self, text: str, *, error: bool = False):
        self.status_label.setText(message_text(text))
        role(self.status_label, 'dialogError' if error else 'dialogNote')
        self.status_label.setVisible(bool(text))
