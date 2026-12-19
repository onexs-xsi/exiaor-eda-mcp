"""Task-local, server-owned document identity and native dispatch journal."""
from contextlib import contextmanager
from contextvars import ContextVar

_current = ContextVar('native_scope', default=None)


class TargetChanged(ValueError):
    pass


def check_target(service, target, *, writing=False):
    required = ('instance_id', 'session', 'project_id', 'document_id', 'tab_id', 'document_type')
    if not target or any(not target.get(name) for name in required):
        raise TargetChanged('缺少原窗口及标签证据，请重新采集和审阅')
    peer = service.extensions.get(target['session']) or {}
    doc = peer.get('document') or {}
    if (peer.get('instance_id') != target['instance_id'] or peer.get('retiring') or peer.get('updating')
            or (doc.get('id'), doc.get('project_id'), doc.get('tab_id'), doc.get('type')) !=
            (target['document_id'], target['project_id'], target['tab_id'], target['document_type'])):
        raise TargetChanged('原窗口、工程或活动标签已变化，需重新采集和审阅')
    if writing and peer.get('document_read_only'):
        raise TargetChanged('原窗口当前只读，不能批准或执行写回')


@contextmanager
def pin_target(service, target, *, writing=False, journal=None):
    check_target(service, target, writing=writing)
    parent = _current.get()
    if parent and parent[0] is service:
        if parent[1] != target:
            raise TargetChanged('嵌套请求的目标已变化')
        writing = writing or parent[2]
        journal = journal or parent[3]
    token = _current.set((service, target, writing, journal))
    try:
        yield
    finally:
        _current.reset(token)


def scoped_request(service, session, action, parameters):
    scope = _current.get()
    if not scope or scope[0] is not service:
        return parameters, None
    _, target, writing, journal = scope
    check_target(service, target, writing=writing)
    if (session != target['session'] or action not in ('api.call', 'api.read_batch', 'documents.list', 'documents.ready')
            or parameters.get('path') in ('dmt_EditorControl.activateDocument', 'dmt_EditorControl.openDocument')
            or any(parameters.get(k, target[k]) != target[k] for k in ('project_id', 'document_id'))):
        raise TargetChanged('已绑定的操作不允许导航或改变目标')
    return {**parameters, 'project_id': target['project_id'], 'document_id': target['document_id'],
            'expected_tab_id': target['tab_id'], 'expected_document_type': target['document_type']}, journal
