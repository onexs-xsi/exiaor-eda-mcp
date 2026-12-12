"""Verify the current tab after a lost activation receipt, without reopening it."""
import hashlib
import time

from .check_recovery import _strict_source_comparison
from .document_source import content_fingerprint, parse_source


def read_allowed(service, session, action, parameters, request_id):
    scope = service.navigation_reads.get(request_id)
    if not scope or scope[0] != session:
        return False
    target = {'project_id': scope[1], 'document_id': scope[2]}
    if action == 'documents.ready':
        return parameters == target
    return action == 'api.call' and parameters == {
        **target, 'path': 'sys_FileManager.getDocumentSource', 'args': []}


def _target_peer(service, block, session, original_closed):
    peer = service.extensions.get(session) or {}
    current = peer.get('document') or {}
    if (peer.get('updating') or not peer.get('instance_id')
            or not 0 <= time.time() - peer.get('native_document_heartbeat', 0) < 180
            or current.get('project_id') != block['project_id'] or current.get('id') != block['document_id']
            or type(current.get('type')) is not int or current['type'] not in (1, 3) or not current.get('tab_id')):
        raise ValueError('请在 EDA 中选中原请求的图纸，等待该窗口的原生心跳。')
    if session != block['session'] and block['session'] in service.extensions:
        raise ValueError('原窗口仍在线，请在原窗口核对图纸。')
    if peer['instance_id'] != block['instance_id'] and (original_closed is not True
            or any(p.get('instance_id') == block['instance_id'] for p in service.extensions.values())):
        raise ValueError('使用新窗口核对前，需要确认原 EDA 客户端已正常退出。')
    return peer


async def reconcile(service, p):
    request_id = p.get('request_id')
    blocks = service.store.host_blocks()
    block = next((b for b in blocks if b['request_id'] == request_id), None)
    if not block:
        return {'state': 'already_resolved', 'resolved': 0, 'request_id': request_id}
    if block.get('path') or service.host_receipts.block_action(block) != 'documents.activate':
        raise ValueError('原始派发记录未确认这是切换图纸操作。')
    project, document = block['project_id'], block['document_id']
    if p.get('project_id', project) != project or p.get('document_id', document) != document:
        raise ValueError('核对目标与原请求的工程或图纸不一致。')
    session = p.get('session') or block['session']
    original_closed = p.get('original_client_closed', False)
    peer = _target_peer(service, block, session, original_closed)
    current = dict(peer['document'])
    kind, doc_type = ('pcb', 'PCB') if current['type'] == 3 else ('sch', 'SCH_PAGE')

    def check_other_blocks(blocks):
        for other in blocks:
            if other['request_id'] != request_id and (
                    other.get('project_id') == project or other.get('document_id') == document
                    or other.get('instance_id') in (block['instance_id'], peer['instance_id'])
                    or other.get('session') in (session, block['session'])):
                raise ValueError('同一工程或窗口还有其他未决操作，请先核对。')

    check_other_blocks(blocks)
    if service.pending or service.active_operations or service.shell_updater.busy:
        raise ValueError('后台正在执行 EDA 操作，完成后再核对。')
    async with service.coordinator.operation(session, project, document, p.get('_client'),
            'coordination.reconcile_navigation', wait_timeout=0, host_id=peer['instance_id']):
        service.navigation_reads[request_id] = (session, project, document)
        service.active_operations[session] = service.active_operations.get(session, 0) + 1
        try:
            target = {'project_id': project, 'document_id': document}
            async def ready():
                result = await service._call_host(session, 'documents.ready', target, timeout=30,
                                                  recovery_request_id=request_id)
                native = result.get('current', {}) if isinstance(result, dict) else {}
                state = result.get('readiness', {}) if isinstance(result, dict) else {}
                if (not isinstance(native, dict) or not isinstance(state, dict)
                        or any(native.get(k) != current[k] for k in ('project_id', 'id', 'tab_id', 'type'))
                        or state.get('method') != 'native_project_and_document_ready'
                        or state.get('project_tree_ready') is not True
                        or state.get('project_state') != 'ready' or state.get('document_state') != 'ready'):
                    raise ValueError('原生图纸身份或就绪状态不一致，保留阻塞。')

            samples = []
            await ready()
            for _ in range(2):
                source = await service._call_host(session, 'api.call', {
                    **target, 'path': 'sys_FileManager.getDocumentSource', 'args': []},
                    timeout=30, recovery_request_id=request_id)
                ordered = _strict_source_comparison(source, document, doc_type)
                samples.append({'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
                    'ordered_records_sha256': hashlib.sha256(ordered.encode()).hexdigest(),
                    'content_fingerprint': content_fingerprint(parse_source(source, current, kind))})
                await ready()
            if (samples[0]['ordered_records_sha256'] != samples[1]['ordered_records_sha256']
                    or samples[0]['content_fingerprint'] != samples[1]['content_fingerprint']
                    or p.get('expected_fingerprint') not in (None, samples[0]['content_fingerprint'])):
                raise ValueError('两次读回或指定基线的图纸内容不一致，保留阻塞。')
            if _target_peer(service, block, session, original_closed) is not peer:
                raise ValueError('核对期间 EDA 连接已变更，请重新核对。')
            blocks = service.store.host_blocks()
            latest = next((item for item in blocks if item['request_id'] == request_id), None)
            if latest is None:
                return {'state': 'already_resolved', 'resolved': 0, 'request_id': request_id}
            if latest != block:
                raise ValueError('核对期间原请求状态已变更，请重新核对。')
            check_other_blocks(blocks)
            proof = {'method': 'native-navigation-reconciled', 'request_id': request_id,
                     'session': session, 'instance_id': peer['instance_id'], 'document': current,
                     'source_fingerprint': samples[0]['content_fingerprint'],
                     'old_request_result': 'unknown', 'request_replayed': False}
            evidence = service.store.save('navigation-recovery-evidence', {**proof, 'samples': samples,
                    'block': block, 'original_client_closed': original_closed is True,
                    'expected_fingerprint': p.get('expected_fingerprint')})
            service.store.resolve_host_block(request_id, {**proof, 'evidence_id': evidence, 'client': p.get('_client')})
            if service.unsettled_writes.get(block['session'], {}).get('request_id') == request_id:
                del service.unsettled_writes[block['session']]
            service.store.log('navigation.reconciled', request_id=request_id, evidence_id=evidence)
            return {**proof, 'state': 'reconciled', 'resolved': 1, 'evidence_id': evidence}
        finally:
            service.navigation_reads.pop(request_id, None)
            service.active_operations[session] -= 1
            if not service.active_operations[session]:
                del service.active_operations[session]
