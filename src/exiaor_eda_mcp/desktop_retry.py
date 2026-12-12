"""One visible, user-initiated retry bound to the failed read and its original scope."""
from PySide6.QtCore import QSize

from .desktop_interaction import BACKEND_ACTIONS, STATE_READS, action_state
from .desktop_widgets import ACTION_NAMES, button, first, native_icon, rows


def online_sessions(window):
    return tuple(str(first(row, 'id', 'session', 'session_id', default=''))
                 for row in rows(window.state.get('sessions')) if row.get('connected', True))


class BannerRetry:
    def __init__(self, window):
        self.window = window
        self.button = button('重试', self.run, name='retryError')
        self.button.setIcon(native_icon('refresh', '#ffffff'))
        self.button.setIconSize(QSize(15, 15))
        self.clear()

    def clear(self):
        self.operation = ''
        self.sessions = ()
        self.job_id = None
        self.button.hide()
        self.button.setEnabled(False)

    def offer(self, operation, *, sessions=(), job_id=None, load_more=False):
        self.load_more = load_more
        if operation == 'documents.list':
            if not isinstance(sessions, (tuple, list)) or not sessions or not all(isinstance(s, str) and s.strip() for s in sessions):
                return
            self.sessions = tuple(dict.fromkeys(sessions))
        elif operation == 'job.status':
            if not isinstance(job_id, str) or not job_id:
                return
            self.job_id = job_id
        elif operation not in STATE_READS:
            return
        self.operation = operation
        self.button.show()
        self.sync()

    def sync(self):
        op, w = self.operation, self.window
        if not op:
            return
        reason = ''
        busy = bool(w._busy & BACKEND_ACTIONS or op in w._busy)
        if op in STATE_READS:
            busy |= bool(w._busy & STATE_READS)
            hint = '重新读取本机服务状态'
        elif op == 'job.status':
            hint = '重新读取原任务详情 · ' + self.job_id
        else:
            hint = f'仅刷新上次读取失败的 {len(self.sessions)} 个 EDA 实例'
            if not set(self.sessions).issubset(online_sessions(w)):
                reason = '原 EDA 实例已断开。请重新连接后，在「工程与图纸」重新发现工程。'
        if op not in STATE_READS and not w.loaded:
            reason = '请先启动并连接本机服务。'
        action_state(self.button, available=not reason, busy=busy, reason=reason)
        self.button.setText('读取中…' if op in w._busy else '重试')
        self.button.setAccessibleName('重试 · ' + hint)
        if self.button.isEnabled():
            self.button.setToolTip(hint)

    def run(self):
        self.sync()
        if not self.operation or not self.button.isEnabled() or self.window._closed:
            return
        if self.operation in STATE_READS:
            params = {'read_only': True}
        elif self.operation == 'job.status':
            params = {'job_id': self.job_id}
        elif self.operation == 'documents.list':
            params = {'refresh': True}
            if self.load_more:
                params['load_more'] = True
            if len(self.sessions) == 1:
                params['session'] = self.sessions[0]
            else:
                params['retry_sessions'] = list(self.sessions)
        else:
            return
        self.window._submit(self.operation, params)

    def failure(self, operation, message, worker):
        w = self.window
        original = message
        params = getattr(worker, 'parameters', {})
        targets = ()
        if operation == 'documents.list':
            targets = ((params['session'],) if params.get('session') else
                       params.get('retry_sessions') or getattr(worker, 'inventory_targets', ()))
            if w._auto_discovering_session:
                targets = (*self.sessions, *targets)
            if '超过 25 秒仍未返回' in message:
                message = '读取超时（25 秒）。请确认 EDA 窗口响应后重试。'
        text = f'{ACTION_NAMES.get(operation, "读取主程序状态")}失败：{message}'
        if len(set(targets)) > 1:
            text = f'有 {len(set(targets))} 个 EDA 实例未能刷新。{message}'
        from .incident_diagnostics import diagnose
        if diagnose(operation, original).code != 'unknown' and message == original and len(set(targets)) <= 1:
            text = f'{ACTION_NAMES.get(operation, "操作")}失败'
        w._show_banner(text, error=True, operation=operation, raw=original)
        w._banner_error_operation = operation
        if operation == 'backend.connect':
            w._connection_banner = w._connection_error = True
            self.offer('backend.status')
        else:
            self.offer(operation, sessions=targets, job_id=params.get('job_id'), load_more=params.get('load_more'))
