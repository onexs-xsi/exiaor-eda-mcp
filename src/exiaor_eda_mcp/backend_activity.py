"""Minimal counts for an idle backend handoff. Never transfer work between services."""
from dataclasses import replace


class SwitchError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def activity(service):
    scope = service.coordinator.snapshot()
    return dict(operations=len(service.active_operations), queued=len(scope['queued']),
                jobs=len(service.jobs.tasks), executions=len(service.python_executions.tasks),
                requests=len(service.pending), leases=len(scope['leases']),
                writes=len(service.unsettled_writes), blocks=len(service.store.host_blocks()),
                recovery=len(service.recovery_tasks))


def _counts(values):
    if not isinstance(values, dict) or not values or any(type(x) is not int or x < 0 for x in values.values()):
        raise SwitchError('unknown_activity', '无法核对后台任务。未切换后台。')
    return dict(counts=values, idle=not any(values.values()))


async def review(settings, status, request):
    """On older services use only the ID-bound, read-only workbench snapshot."""
    if not status.get('service_id') or not status.get('pid'):
        raise SwitchError('unknown_backend', '无法确认后台身份。未切换后台。')
    if 'activity' in status:
        values = status['activity']
        if not isinstance(values, dict) or not set(
                ('operations','queued','jobs','executions','requests','leases','writes','blocks','recovery')) <= values.keys():
            raise SwitchError('unknown_activity', '后台任务统计不完整。未切换后台。')
        return _counts(values)
    bound = replace(settings, service_id=status['service_id'])
    data = await request(bound, 'dashboard.state', autostart=False)
    if ((data.get('service') or {}).get('pid') != status['pid']
            or any(not isinstance(data.get(k), list) for k in ('operations', 'jobs', 'leases', 'blocks'))
            or not isinstance(status.get('sessions'), list)):
        raise SwitchError('unknown_activity', '无法从现有工作台确认空闲状态。未切换后台。')
    counts = dict(operations=len(data['operations']), leases=len(data['leases']), blocks=len(data['blocks']),
                  requests=status.get('pending_requests'),
                  jobs=sum(row.get('state') in ('queued', 'running', 'cancelling') for row in data['jobs']),
                  writes=sum(bool(row.get('unsettled_write')) for row in status['sessions']))
    return dict(**_counts(counts), source='dashboard', scope='Recent jobs and active editor work. The backend rechecks stop safety.')


async def bind_idle(settings, expected_id, request):
    try:
        status = await request(settings, 'status', autostart=False)
    except ConnectionRefusedError:
        if expected_id:
            raise SwitchError('backend_changed', '已核对的后台已退出。请重新诊断。') from None
        return settings
    if expected_id and status.get('service_id') != expected_id:
        raise SwitchError('backend_changed', '后台身份已改变。请重新诊断。')
    result = await review(settings, status, request)
    if not result['idle']:
        busy = ', '.join(f'{k}={v}' for k, v in result['counts'].items() if v)
        raise SwitchError('backend_busy', f'后台仍有任务、租约或待核对记录（{busy}）。未停止，请先完成或核对相应操作。')
    return replace(settings, service_id=status['service_id'])
