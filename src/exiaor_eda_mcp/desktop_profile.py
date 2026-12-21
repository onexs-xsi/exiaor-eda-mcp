"""Explicit offline migration before authorization or service startup."""
from PySide6.QtCore import QThread, Slot
from PySide6.QtWidgets import QDialog, QHBoxLayout, QProgressBar, QPushButton

from .config import ProfileMigrationRequired
from .desktop_dialog_widgets import label, message_text, page, panel, role
from .profile_migration import migrate_profile, migration_error_message


def confirm_migration(required: ProfileMigrationRequired, upgrade_receipt=None) -> bool:
    """Continue only after the operator completes migration in the dialog."""
    if MigrationDialog(required).exec() == QDialog.DialogCode.Accepted:
        return True
    if upgrade_receipt:
        from .desktop_update import write_handoff
        write_handoff(upgrade_receipt, error='旧版数据尚未迁移，新版已退出。')
    return False


class _Migration(QThread):
    def __init__(self, required, parent):
        super().__init__(parent)
        self.source = required.source
        self.target = required.target
        self.error = None

    def run(self):
        self.error = None
        try:
            migrate_profile(self.source, self.target)
        except Exception as error:
            # Never show tracebacks or raw copied file contents in the dialog.
            self.error = migration_error_message(error)


class MigrationDialog(QDialog):
    def __init__(self, required: ProfileMigrationRequired):
        super().__init__()
        self.setWindowTitle('EXIAOR EDA · 迁移旧版数据')
        body = page(self, 580, 440)
        body.addWidget(label('检测到旧版工作台数据', 'dialogTitle'))
        body.addWidget(label('请先等待任务结束，退出旧工作台并停止旧后台。'
                             '确认后将备份数据、校验数据库，并保留原目录、连接凭据和授权选择。'))
        details = panel(body)
        for title, path in [('原目录', required.source), ('新目录', required.target)]:
            details.addWidget(label(title, 'dialogName'))
            details.addWidget(label(message_text(str(path))))
        self.status = label('迁移完成后将继续启动。取消会退出程序，不会迁移数据。')
        body.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        body.addWidget(self.progress)
        body.addStretch()
        row = QHBoxLayout()
        self.cancel = QPushButton('取消并退出')
        self.cancel.setDefault(True)
        self.cancel.clicked.connect(self.reject)
        self.confirm = QPushButton('备份并迁移')
        self.confirm.setObjectName('primary')
        self.confirm.setAutoDefault(False)
        self.confirm.clicked.connect(self._start)
        row.addWidget(self.cancel)
        row.addWidget(self.confirm)
        body.addLayout(row)
        self.worker = _Migration(required, self)
        self.worker.finished.connect(self._complete)

    def _start(self):
        self.cancel.setEnabled(False)
        self.confirm.setEnabled(False)
        role(self.status, 'dialogActive')
        self.status.setText('正在备份并校验数据。数据较多时可能需要几分钟，请勿启动旧后台。')
        self.progress.show()
        self.worker.start()

    @Slot()
    def _complete(self):
        if not self.worker.error:
            self.accept()
            return
        self.progress.hide()
        self.cancel.setEnabled(True)
        self.confirm.setEnabled(True)
        self.confirm.setText('重试迁移')
        role(self.status, 'dialogError')
        self.status.setText(self.worker.error)

    def reject(self):
        # Escape and window close must not tear down an active SQLite backup.
        if self.cancel.isEnabled():
            super().reject()
