"""Reconcile an abandoned schematic check using fresh native evidence.

This is deliberately not a general write-barrier override. Only sch_Drc.check
can enter; the failed check is never repeated and its result remains unknown.
"""
import asyncio
import hashlib
import json
import math
import time
from decimal import Decimal
from types import SimpleNamespace

from .document_source import parse_source, content_fingerprint
from .store import fingerprint

CHECK_PATH = 'sch_Drc.check'
READ_PATHS = frozenset({'dmt_SelectControl.getCurrentDocumentInfo',
                       'sys_FileManager.getDocumentSource'})
PROOF_READ_PATHS = frozenset({'dmt_Schematic.getCurrentSchematicInfo',
    'dmt_Schematic.getAllSchematicsInfo', 'dmt_Board.getAllBoardsInfo', 'sch_PrimitiveComponent.getAll'})
NETLIST_PATH = 'sch_ManufactureData.getNetlistFile'
SOURCE_METADATA = ('client', 'updateTime', 'version')


def _strict_source_comparison(source, document_id, document_type='SCH_PAGE'):
    """Retain ordered complete records; omit only three DOCHEAD export clocks.

    This private decoder rejects duplicate keys/non-finite numbers before they
    can be discarded by the general source parser. Header and payload must be
    separate JSON objects: a header-only DOCHEAD is ambiguous, never normalized.
    """
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate native recovery source JSON key')
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError('Non-finite native recovery source JSON value')
    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('Non-finite native recovery source JSON number')
        if Decimal(value) != Decimal(repr(number)):
            raise ValueError('Native recovery source JSON number loses precision')
        return number
    if not isinstance(source, str) or not source:
        raise ValueError('No native source for recovery')
    decoder = json.JSONDecoder(object_pairs_hook=unique_object,
                               parse_constant=invalid_constant, parse_float=finite_float)
    cursor, records, heads = 0, [], []
    while cursor < len(source):
        while cursor < len(source) and source[cursor] in '\ufeff \t\r\n|':
            cursor += 1
        if cursor == len(source):
            break
        header, cursor = decoder.raw_decode(source, cursor)
        if not isinstance(header, dict) or not isinstance(header.get('type'), str) or not header['type']:
            raise ValueError('Unsupported native recovery source record header')
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if not source.startswith('||', cursor):
            raise ValueError('Native recovery source requires separate header and properties')
        cursor += 2
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        properties, cursor = decoder.raw_decode(source, cursor)
        if not isinstance(properties, dict):
            raise ValueError('Native recovery source properties must be an object')
        records.append({'header': header, 'properties': properties})
        if header['type'] == 'DOCHEAD':
            heads.append(properties)
    if (len(heads) != 1 or heads[0].get('uuid') != document_id
            or heads[0].get('docType') != document_type):
        raise ValueError('Native recovery source DOCHEAD identity or format is incomplete')
    for key in SOURCE_METADATA:
        heads[0].pop(key, None)
    return json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def recovery_call_allowed(service, session, action, parameters, request_id):
    block = next((b for b in service.store.host_blocks()
                  if b['request_id'] == request_id), None)
    if not (block and block.get('path') == CHECK_PATH
            and parameters.get('project_id') == block.get('project_id')
            and parameters.get('document_id') == block.get('document_id')):
        return False
    args, path = parameters.get('args', []), parameters.get('path')
    if action == 'ui.recover_progress':
        return not args
    if action == 'api.call' and path in READ_PATHS and not args:
        return True
    scope = getattr(service, '_check_recovery_scopes', {}).get(request_id)
    if not scope or scope['session'] != session:
        return False
    if action == 'documents.list':
        return parameters.get('include_projects') is False and not args
    if action != 'api.call':
        return False
    if path in PROOF_READ_PATHS:
        return not args
    if path == 'sch_PrimitiveComponent.getAllPrimitiveId':
        return args == [None, False]
    if path == 'sch_PrimitiveComponent.get':
        return (isinstance(args, list) and len(args) == 1 and isinstance(args[0], list)
                and 0 < len(args[0]) <= 20
                and all(isinstance(item, str) and 0 < len(item) <= 128 for item in args[0])
                and len(set(args[0])) == len(args[0]))
    if path == 'dmt_Schematic.getSchematicInfo':
        return bool(scope.get('schematic_id') and args == [scope['schematic_id']])
    if path == 'dmt_EditorControl.getTabsBySplitScreenId':
        return (isinstance(args, list) and len(args) == 1
                and isinstance(args[0], str) and 0 < len(args[0]) <= 128)
    # A grant exists only around the exporter's final dispatch, after all fresh
    # scope/source/identity/backup checks. Empty args cannot bypass that proof.
    return bool(path == NETLIST_PATH and scope.get('netlist_args')
                and args == scope['netlist_args'])


def candidate(service, block):
    """Only already-active targets; recovery never opens or activates a page."""
    peers = [(s, p) for s, p in service.extensions.items()
             if (p.get('document') or {}).get('id') == block.get('document_id')
             and (p.get('document') or {}).get('project_id') == block.get('project_id')
             and time.time() - p.get('last_seen', 0) < 180
             and not p.get('updating')]
    from .updates import version
    return max(peers, key=lambda row: version(row[1].get('version', '0.0.0')),
               default=(None, None))[0]


async def reconcile(service, p):
    request_id = p.get('request_id')
    block = next((b for b in service.store.host_blocks()
                  if b['request_id'] == request_id), None)
    if block is None:
        return {'state': 'already_resolved', 'resolved': 0, 'request_id': request_id}
    if block.get('path') != CHECK_PATH or not block.get('project_id') or not block.get('document_id'):
        raise ValueError('Automatic recovery is limited to an explicitly scoped sch_Drc.check')
    session = p.get('session') or candidate(service, block)
    project, document = block['project_id'], block['document_id']
    if p.get('project_id', project) != project or p.get('document_id', document) != document:
        raise ValueError('Recovery target differs from the blocked request')
    peer = service.extensions.get(session)
    if not peer or peer.get('updating') or time.time() - peer.get('last_seen', 0) >= 180:
        raise ValueError('Recovery needs a fresh connected runtime')
    current = peer.get('document') or {}
    if current.get('id') != document or current.get('project_id') != project:
        raise ValueError('Recovery target must already be active')
    original = service.extensions.get(block['session'])
    expected_instance = block.get('instance_id') or (original or {}).get('instance_id')
    if not expected_instance or peer.get('instance_id') != expected_instance:
        # A different window cannot prove that an abandoned native operation in
        # the original process finished, even after its old session disappears.
        raise ValueError('Original connected host differs from the recovery host')
    if any(b.get('project_id') == project and b.get('path') in
           {NETLIST_PATH, 'sch_Netlist.getNetlist'} for b in service.store.host_blocks()):
        raise ValueError('A native netlist side effect remains unknown; check recovery cannot replay or clear it')
    if service.active_operations or service.pending:
        raise ValueError('Native requests/workflows remain active; recovery deferred')
    async with service.coordinator.operation(session, project, document, p.get('_client'),
                                             'coordination.reconcile_check', wait_timeout=0,
                                             host_id=peer.get('instance_id', session)):
        service.active_operations[session] = 1
        scopes = getattr(service, '_check_recovery_scopes', None)
        if scopes is None:
            scopes = service._check_recovery_scopes = {}
        scope = scopes[request_id] = {'session': session}
        try:
            target = {'document_id': document, 'project_id': project}
            async def call(action, extra=None):
                return await service._call_host(session, action, {**target, **(extra or {})},
                                                timeout=30, recovery_request_id=request_id)
            async def idle():
                result = await call('ui.recover_progress')
                if not isinstance(result, dict) or result.get('state') != 'cleared' or result.get('content_write') is not False:
                    raise ValueError('Native runtime did not confirm idleness; block retained')
                return result
            async def read(path):
                return await call('api.call', {'path': path, 'args': []})
            async def proof_call(selected_session, action, parameters, **kwargs):
                if selected_session != session:
                    raise ValueError('Recovery netlist proof belongs to another session')
                value = await call(action, parameters)
                if action == 'api.call' and parameters.get('path') == 'dmt_Schematic.getCurrentSchematicInfo':
                    if (not isinstance(value, dict) or value.get('parentProjectUuid') != project
                            or not isinstance(value.get('uuid'), str) or not value['uuid']
                            or not isinstance(value.get('page'), list)
                            or [page.get('uuid') for page in value['page']] != [document]):
                        raise ValueError('Non-activating check recovery requires one already-active schematic page')
                    scope['schematic_id'] = value['uuid']
                return value
            # Facade cannot activate/open/close documents. Its only transport is
            # the scoped allowlist above, under this already held workflow lock.
            from .workflows import Workflows
            proof = Workflows(SimpleNamespace(store=service.store, settings=service.settings,
                              extensions=service.extensions, call=proof_call))
            async def netlist_call(target, path, args):
                service.store.save('check-recovery-netlist-attempted', {
                    'request_id': request_id, 'session': session, 'project_id': project,
                    'document_id': document, 'schematic_id': scope['schematic_id'],
                    'path': path, 'native_side_effect': 'annotation and Save All', 'replayed': False})
                scope['netlist_args'] = args
                try:
                    return await call('api.call', {'path': path, 'args': args})
                finally:
                    scope.pop('netlist_args', None)
            netlist_proofs = []
            async def sample():
                before = await read('dmt_SelectControl.getCurrentDocumentInfo')
                if not isinstance(before, dict) or before.get('uuid') != document or before.get('parentProjectUuid') != project:
                    raise ValueError('Fresh native project/document does not match the block')
                source = await read('sys_FileManager.getDocumentSource')
                if not isinstance(source, str) or not source:
                    raise ValueError('No native source for recovery')
                stable_source = _strict_source_comparison(source, document)
                snapshot = parse_source(source, current, 'sch')
                head = snapshot.get('dochead', [])
                if not head or head[0].get('properties', {}).get('uuid') != document:
                    raise ValueError('Source identity differs from the blocked page')
                from .schematic_netlist import guarded_schematic_netlist
                netlist, netlist_proof = await guarded_schematic_netlist(proof, {
                    'session': session, 'project_id': project, 'document_id': document, 'kind': 'sch'},
                    allow_activation=False, netlist_call=netlist_call)
                netlist_proofs.append(netlist_proof)
                after_source = await read('sys_FileManager.getDocumentSource')
                after = await read('dmt_SelectControl.getCurrentDocumentInfo')
                if before != after or stable_source != _strict_source_comparison(after_source, document):
                    raise ValueError('Document changed during native recovery reads')
                return {'source': source, 'source_after': after_source, 'netlist': netlist,
                        'source_sha256': hashlib.sha256(source.encode('utf-8')).hexdigest(),
                        'source_after_sha256': hashlib.sha256(after_source.encode('utf-8')).hexdigest(),
                        'source_stability_sha256': hashlib.sha256(stable_source.encode('utf-8')).hexdigest(),
                        'source_fingerprint': content_fingerprint(snapshot),
                        'netlist_fingerprint': fingerprint(netlist), 'document': before}, stable_source
            initial_idle = await idle()
            first, first_source = await sample()
            await asyncio.sleep(.2)
            second, second_source = await sample()
            final_idle = await idle()
            if (first_source != second_source or first['document'] != second['document']
                    or first['netlist'] != second['netlist']
                    or first['netlist_fingerprint'] != second['netlist_fingerprint']):
                raise ValueError('Native source or netlist is unstable; block retained')
            evidence = {'block': block, 'session': session, 'instance_id': peer.get('instance_id'),
                        'samples': [first, second], 'idle': [initial_idle, final_idle],
                        'source_comparison': {'method': 'native-records-dochead-metadata-v1',
                            'ignored_dochead_properties': list(SOURCE_METADATA), 'record_order_preserved': True},
                        'netlist_proofs': netlist_proofs,
                        'netlist_side_effects': 'Guarded annotation/Save All with fresh scope, identity and source backups',
                        'request_replayed': False, 'old_check_result': 'unknown',
                        'scope': 'native source and guarded manufacturing-netlist stability; not a DRC pass'}
            evidence_id = service.store.save('check-recovery-evidence', evidence)
            service.store.resolve_host_block(request_id, {'method': 'native-check-reconciled',
                      'evidence_id': evidence_id, 'client': p.get('_client'),
                      'source_fingerprint': first['source_fingerprint'],
                      'source_stability_sha256': first['source_stability_sha256'],
                      'netlist_fingerprint': first['netlist_fingerprint'],
                      'request_replayed': False, 'old_check_result': 'unknown'})
            stale = service.unsettled_writes.get(block['session'])
            if stale and stale.get('request_id') == request_id:
                service.unsettled_writes.pop(block['session'], None)
            service.store.log('check.reconciled', request_id=request_id, evidence_id=evidence_id)
            return {'state': 'reconciled', 'resolved': 1, 'request_id': request_id,
                    'evidence_id': evidence_id, 'request_replayed': False, 'old_check_result': 'unknown'}
        finally:
            scopes.pop(request_id, None)
            service.active_operations.pop(session, None)


def schedule(service):
    """Heartbeat-driven recovery, bounded to one attempt per block per minute."""
    now = time.monotonic()
    for block in service.store.host_blocks():
        key = block['request_id']
        if block.get('path') != CHECK_PATH or key in service.recovery_tasks:
            continue
        if now - service.recovery_attempts.get(key, -60) < 60 or not candidate(service, block):
            continue
        if service.pending or service.active_operations:
            continue
        service.recovery_attempts[key] = now
        async def attempt(item=block):
            try:
                await reconcile(service, {'request_id': item['request_id'],
                    '_client': {'id': 'automatic-check-recovery', 'name': '自动检查恢复'}})
            except (ValueError, RuntimeError, TimeoutError) as error:
                service.store.log('check.recovery_deferred', request_id=item['request_id'], error=str(error))
            finally:
                service.recovery_tasks.pop(item['request_id'], None)
        service.recovery_tasks[key] = asyncio.create_task(attempt())
