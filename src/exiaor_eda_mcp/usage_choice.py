"""First-run notice. Decline, Escape and window close do not start a workbench."""
import asyncio
import json
import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QMessageBox, QPushButton

from .desktop_dialog_widgets import divider, label, page, panel
from .usage_reporting import consent, identity, CONSENT

_DATA = ('为区分设备、重装和升级，授权后将向 onexs.xyz 发送应用专用机器码、安装实例标识、'
         '日期、操作系统类别、组件版本和使用、下载、升级结果。')
_RETENTION = ('机器码由系统标识在本机单向计算，同一系统重新安装或再次授权后仍可关联。'
              '服务器按 90 天窗口保留。')
_EXCLUDED = '不发送原始系统标识、账号、工程内容、路径或日志。'
NOTICE = _DATA + _RETENTION + _EXCLUDED


class UsageChoice(QDialog):
    def __init__(self, *, first=True):
        super().__init__()
        self.setWindowTitle('EXIAOR EDA · 使用统计授权')
        body = page(self, 568, 432)
        body.addWidget(label('启用工作台与 EDA 连接', 'dialogTitle'))
        body.addWidget(label('工作台、后台、MCP 和插件服务需要授权后才能启动。'
                             '不授权或关闭此窗口会退出本程序，嘉立创 EDA 将保持打开。'))
        details = panel(body)
        details.addWidget(label('设备识别与使用统计', 'dialogHeading'))
        details.addWidget(label(_DATA))
        details.addWidget(label(_RETENTION))
        details.addWidget(divider())
        details.addWidget(label(_EXCLUDED, 'dialogName'))

        self.agree = QCheckBox('我同意上述设备识别和使用统计')
        self.agree.setChecked(first)
        body.addWidget(self.agree)
        body.addWidget(label('可在更新中心撤回授权。撤回后将停止上报并退出程序。', 'dialogTip'))
        row = QHBoxLayout()
        row.setSpacing(12)
        self.decline = QPushButton('不授权并退出')
        self.confirm = QPushButton('授权并启动' if first else '退出程序')
        self.confirm.setObjectName('primary')
        self.confirm.setDefault(False)
        self.decline.clicked.connect(self.reject)
        self.confirm.clicked.connect(lambda: self.accept() if self.agree.isChecked() else self.reject())
        self.agree.toggled.connect(lambda enabled: self.confirm.setText('授权并启动' if enabled else '退出程序'))
        for button in (self.decline, self.confirm):
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(button)
        body.addLayout(row)
        body.addStretch()
        self.agree.setFocus(Qt.FocusReason.OtherFocusReason)


def authorize(settings, upgrade_receipt=None):
    directory = settings.directory
    if identity(directory):
        return True
    dialog = UsageChoice(first=not (directory / CONSENT).exists())
    allowed = dialog.exec() == QDialog.DialogCode.Accepted and dialog.agree.isChecked()
    try:
        consent(directory, allowed)
    except (ValueError, OSError):
        QMessageBox.warning(None, '无法保存授权选择', '请检查用户目录权限。本次将退出程序。')
        allowed = False
    if not allowed and upgrade_receipt:
        from .desktop_update import write_handoff
        write_handoff(upgrade_receipt, error='未授权，新版已退出。')
    return allowed


def capture_upgrade(settings):
    """Use only the authenticated running backend as a baseline, never guess a version."""
    from . import __version__
    from websockets.exceptions import WebSocketException
    from .transport import request
    from .updates import version

    async def previous():
        return await asyncio.wait_for(request(settings, 'status', {}, autostart=False), 4)

    try:
        state = asyncio.run(previous())
        backend = state['version']
        if version(backend) >= version(__version__):
            return
        # Pre-v2 updaters do not pass their version. Use their paired backend as the baseline.
        desktop = os.environ.pop('EXIAOR_HANDOFF_FROM', backend)
        versions = {'backend': backend}
        if version(desktop) < version(__version__):
            versions['desktop'] = desktop
        for peer in state.get('sessions', []):
            if peer.get('version') and version(peer['version']) < version(__version__):
                versions['plugin'] = peer['version']
                break
        record = {'owner':identity(settings.directory), 'target':__version__, 'versions':versions}
        file = settings.directory / 'usage-upgrade.json'
        file.write_text(json.dumps(record), encoding='ascii')
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, WebSocketException):
        return  # An unavailable baseline is a first observation, not an inferred upgrade.


def authorized_window(factory, settings, receipt):
    if not authorize(settings, receipt):
        return None
    if receipt:
        capture_upgrade(settings)
        if not Path(receipt).parent.is_dir():
            QMessageBox.information(None, '更新已超时', '先前的工作台已停止等待，请返回原窗口重新升级。')
            return None
    grant = identity(settings.directory)
    if not grant:
        return None
    window = factory(settings, upgrade_receipt=receipt)
    guard = QTimer(window)
    guard.timeout.connect(lambda: window.close() if identity(settings.directory) != grant else None)
    guard.start(1000)
    return window
