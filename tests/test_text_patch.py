from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp.document_source import parse_source, content_fingerprint
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.text_patch import apply_text_patch, prepare_text_patch, source_records


DOCUMENT = {'id': 'page', 'project_id': 'project', 'tab_id': 'page@project', 'type': 1}


def row(kind, identity, props, ticket=1):
    header = {'type': kind, 'id': identity, 'ticket': ticket}
    return json.dumps(header, separators=(',', ':')) + '||' + json.dumps(props, ensure_ascii=False, separators=(',', ':'))


def sample():
    return '|\n'.join([
        row('DOCHEAD', None, {'docType': 'SCH_PAGE', 'uuid': 'page', 'updateTime': 1}),
        row('CANVAS', 'CANVAS', {'originX': 0, 'originY': 0}),
        row('COMPONENT', 'actual-part', {'x': 123, 'y': -456, 'rotation': 90, 'partId': 'native-part'}),
        row('ATTR', 'actual-attribute', {'parentId': 'actual-part', 'key': 'Device', 'value': 'verified-device'}),
        row('WIRE', 'electrical-wire', {'points': [[10, 20], [30, 20]], 'net': 'CLK'}),
        '{ "type": "FUTURE_NATIVE", "id":"opaque", "ticket":4 } || { "a": [1, 2], "bytes": "literal || delimiter |" }',
        row('TEXT', 'first', {'x': 11, 'y': -22, 'value': 'Old text', 'fontSize': 7, 'custom': {'preserve': 'literal || and |'}}),
        row('TEXT', 'second', {'x': 33, 'y': -44, 'value': 'Delete this'}),
        row('TEXT', 'untouched', {'x': 55, 'y': -66, 'value': 'Keep this', 'arbitrary': True}),
    ])


def snapshot(source):
    value = parse_source(source, deepcopy(DOCUMENT), 'sch')
    value['fingerprint'] = content_fingerprint(value)
    return value


def test_batch_styles_are_explicit_and_do_not_modify_other_records():
    patched, receipt = prepare_text_patch(sample(), 'page', [
        dict(primitive_id='first', bold=True, italic=False, content='A', fontSize=12),
        dict(primitive_id='untouched', underline=True, x=0, y=15),
    ], ['second'])
    rows = {row['key']: row for row in source_records(patched)}
    assert receipt == dict(updated_ids=['first', 'untouched'], deleted_ids=['second'])
    assert ('TEXT', 'second') not in rows
    for row in source_records(sample()):
        if row['key'][0] != 'TEXT':
            assert rows[row['key']]['raw'] == row['raw']
    first = rows['TEXT', 'first']['properties']
    assert first['fontWeight'] is True and first['italic'] is False and 'underline' not in first
    assert type(first['fontSize']) is int and first['fontSize'] == 12 and first['value'] == 'A'
    assert rows['TEXT', 'untouched']['properties'] == dict(x=0, y=-15, value='Keep this', arbitrary=True, underline=True)


@pytest.mark.parametrize('k,v', [('bold', 1), ('italic', 'false'), ('underline', None), ('fontWeight', True)])
def test_styles_reject_implicit_conversions(k, v):
    with pytest.raises(ValueError):
        prepare_text_patch(sample(), 'page', [{'primitive_id': 'first', k: v}], [])


class Workflows:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path)
        self.source = sample()
        self.calls = []
        self.capture_count = 0
        self.capture_hook = None
        self.after_write = None
        self.target_ok = True
        self.document_type = 1
        self.accepted = True
        self.write_error = None

    async def check_target(self, p):
        self.calls.append(('check', p))
        assert p['project_id'] == 'project' and p['document_id'] == 'page'
        if not self.target_ok:
            raise ValueError('Active document/project differs')
        return {'uuid': 'page', 'parentProjectUuid': 'project', 'documentType': self.document_type}

    async def capture(self, p):
        self.capture_count += 1
        if self.capture_hook:
            self.capture_hook(self.capture_count)
        return snapshot(self.source)

    async def api(self, p, path, args=None):
        self.calls.append((path, args))
        assert path == 'sys_FileManager.setDocumentSource'
        # A complete backup and durable attempt must precede the single writer.
        assert self.store.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='document-backup'").fetchone()[0] == 1
        assert self.store.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='document-text-patch-attempt'").fetchone()[0] == 1
        if self.accepted:
            self.source = args[0]
        if self.after_write:
            self.after_write()
        if self.write_error:
            raise self.write_error
        return self.accepted


@pytest.fixture
def workflows(tmp_path):
    value = Workflows(tmp_path)
    yield value
    value.store.db.close()


def parameters(w, **extra):
    return {'session': 's', 'project_id': 'project', 'document_id': 'page',
            'expected_fingerprint': snapshot(w.source)['fingerprint'],
            'updates': [{'primitive_id': 'first', 'content': 'Updated', 'x': 0, 'y': 123}], 'delete_ids': ['second'], **extra}


def test_text_source_patch_preserves_every_other_raw_record_and_native_boundaries():
    before = source_records(sample())
    patched, changed = prepare_text_patch(sample(), 'page', [{'primitive_id': 'first', 'content': '', 'x': 0, 'y': 0}], ['second'])
    after = source_records(patched)
    assert not patched.endswith('|')
    assert changed == {'updated_ids': ['first'], 'deleted_ids': ['second']}
    preserved = lambda rows: {r['key']: r['raw'] for r in rows if r['key'][1] not in ('first', 'second')}
    assert preserved(after) == preserved(before)
    target = next(r for r in after if r['key'] == ('TEXT', 'first'))
    assert target['properties'] == {'x': 0, 'y': 0, 'value': '', 'fontSize': 7, 'custom': {'preserve': 'literal || and |'}}
    assert not any(r['key'][1] == 'second' for r in after)
    # Match the independent native grammar: pipe+LF between complete JSON records,
    # and no trailing pipe. Embedded payload pipes must stay inside JSON strings.
    for raw in patched.split('|\n'):
        head, body = raw.split('||', 1)
        assert isinstance(json.loads(head), dict)
        assert isinstance(json.loads(body), dict)


@pytest.mark.parametrize('updates,deleted', [
    ([{'primitive_id': 'missing', 'x': 1}], []),
    ([{'primitive_id': 'actual-part', 'x': 1}], []),
    ([{'primitive_id': 'actual-attribute', 'content': 'fake'}], []),
    ([], ['electrical-wire']),
    ([{'primitive_id': 'first', 'x': 1}, {'primitive_id': 'first', 'y': 1}], []),
    ([{'primitive_id': 'first', 'x': 1}], ['first']),
    ([], ['second', 'second']),
    ([{'primitive_id': 'first'}], []),
    ([{'primitive_id': 'first', 'fontFamily': 'unsupported'}], []),
    ([{'primitive_id': 'first', 'x': True}], []),
    ([{'primitive_id': 'first', 'x': float('inf')}], []),
    ([{'primitive_id': 'first', 'y': float('nan')}], []),
    ([{'primitive_id': 'first', 'content': None}], []),
    ([{'primitive_id': 'first', 'content': 'bad\ud800'}], []),
    ([], []),
    (None, []),
])
def test_text_patch_rejects_non_text_ambiguous_or_invalid_requests(updates, deleted):
    with pytest.raises(ValueError):
        prepare_text_patch(sample(), 'page', updates, deleted)


def test_text_patch_rejects_ambiguous_source_or_wrong_doc_identity():
    for source in [sample() + '|\n' + row('TEXT', 'first', {'value': 'duplicate'}),
                   sample() + '|\n' + row('ATTR', 'first', {'value': 'same ID, different kind'}),
                   sample().replace('"uuid":"page"', '"uuid":"another"'),
                   sample().replace('"docType":"SCH_PAGE"', '"docType":"SYMBOL"'),
                   sample() + '|\n{"type":"TEXT","id":"dup-key"}||{"value":"a","value":"b"}']:
        with pytest.raises(ValueError):
            prepare_text_patch(source, 'page', [{'primitive_id': 'first', 'x': 0}], [])


@pytest.mark.asyncio
async def test_single_native_writer_backup_full_readback_and_save_reopen_limit(workflows):
    w = workflows
    before = w.source
    result = await apply_text_patch(w, parameters(w))
    assert result['state'] == 'patched'
    assert result['current_state_verified'] is True
    assert result['persistence_verified'] is False and result['requires_save_reopen'] is True
    assert w.store.get(result['backup_id'])['source'] == before
    assert w.store.get(result['readback_artifact_id'])['source'] == w.source
    assert result['fingerprint'] == result['target_fingerprint']
    assert sum(path == 'sys_FileManager.setDocumentSource' for path, _ in w.calls) == 1
    props = next(r['properties'] for r in source_records(w.source) if r['key'][1] == 'first')
    assert props['value'] == 'Updated' and props['x'] == 0 and props['y'] == -123
    assert not any('Text.modify' in path or 'Text.delete' in path or path == 'sch_Document.save' for path, _ in w.calls)


@pytest.mark.asyncio
async def test_stale_fingerprint_and_wrong_document_type_never_write(workflows):
    w = workflows
    with pytest.raises(ValueError, match='fingerprint'):
        await apply_text_patch(w, parameters(w, expected_fingerprint='b' * 64))
    w.document_type = 2
    with pytest.raises(ValueError, match='schematic pages'):
        await apply_text_patch(w, parameters(w))
    assert not any(path == 'sys_FileManager.setDocumentSource' for path, _ in w.calls)


@pytest.mark.asyncio
async def test_change_after_backup_stops_without_native_writer(workflows):
    w = workflows
    p = parameters(w)
    w.capture_hook = lambda count: setattr(w, 'source', w.source.replace('"x":123', '"x":999')) if count == 2 else None
    result = await apply_text_patch(w, p)
    assert result['state'] == 'partial' and result['write_attempted'] is False
    assert 'changed during TEXT preflight' in result['error']
    assert w.store.get(result['backup_id'])['source'] == sample()
    assert not any(path == 'sys_FileManager.setDocumentSource' for path, _ in w.calls)


@pytest.mark.asyncio
async def test_readback_detects_unrelated_component_changes_and_does_not_rollback(workflows):
    w = workflows
    w.after_write = lambda: setattr(w, 'source', w.source.replace('"x":123', '"x":999'))
    result = await apply_text_patch(w, parameters(w))
    assert result['state'] == 'partial' and result['current_state_verified'] is False
    assert 'Full source readback differs' in result['error']
    assert '"x":999' in w.source
    assert sum(path == 'sys_FileManager.setDocumentSource' for path, _ in w.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('accepted,error', [(False, None), (True, TimeoutError('Lost native reply'))])
async def test_uncertain_or_rejected_source_update_is_read_back_without_replay(workflows, accepted, error):
    w = workflows
    w.accepted = accepted; w.write_error = error
    result = await apply_text_patch(w, parameters(w))
    assert result['state'] == 'partial'
    assert result['native_accepted'] is False
    assert result['readback_artifact_id']
    assert sum(path == 'sys_FileManager.setDocumentSource' for path, _ in w.calls) == 1
    assert result['current_state_verified'] is accepted


@pytest.mark.asyncio
async def test_empty_content_is_explicit_and_native_rejection_is_honest(workflows):
    w = workflows
    w.accepted = False
    result = await apply_text_patch(w, parameters(w, updates=[{'primitive_id': 'first', 'content': ''}], delete_ids=[]))
    assert result['state'] == 'partial' and result['native_accepted'] is False
    requested = w.store.get(result['requested_source_artifact_id'])['source']
    props = next(r['properties'] for r in source_records(requested) if r['key'][1] == 'first')
    assert props['value'] == ''
    assert any(r['key'][1] == 'first' for r in source_records(requested)), 'Never convert empty content into deletion'


@pytest.mark.asyncio
async def test_noop_has_no_native_write(workflows):
    w = workflows
    result = await apply_text_patch(w, parameters(w, updates=[{'primitive_id': 'first', 'content': 'Old text'}], delete_ids=[]))
    assert result['state'] == 'unchanged' and result['write_attempted'] is False
    assert result['current_state_verified'] is True
    assert not any(path == 'sys_FileManager.setDocumentSource' for path, _ in w.calls)


@pytest.mark.asyncio
async def test_service_routes_text_patch_under_existing_host_and_project_locks(tmp_path, monkeypatch):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    import exiaor_eda_mcp.text_patch as module
    service = Service(Settings(tmp_path, 18799, 'isolated-text-route'))
    service.extensions['s'] = {'version': '0.1.33', 'instance_id': 'host', 'document': DOCUMENT}
    try:
        async def apply(workflows, p):
            assert service.coordinator.current()['project_id'] == 'project'
            assert service.mutation_locks[('project', 'project')].locked()
            assert p['document_id'] == 'page'
            return {'state': 'patched'}
        monkeypatch.setattr(module, 'apply_text_patch', apply)
        assert await service.dispatch('document.text_patch', {'session': 's', 'project_id': 'project', 'document_id': 'page'}) == {'state': 'patched'}
        assert service.coordinator.snapshot()['active'] == []
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_mcp_text_patch_tool_routes_only_explicit_fields(tmp_path, monkeypatch):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp import mcp_server
    monkeypatch.setattr(mcp_server, 'settings', lambda: Settings(tmp_path, 18799, 'isolated-text-mcp'))
    calls = []
    async def request(settings, operation, p):
        calls.append((operation, p))
        return {'job_id':'persisted-text-job','state':'queued'}
    monkeypatch.setattr(mcp_server, 'request', request)
    server = mcp_server.create_server()
    tool = next(t for t in await server.list_tools() if t.name == 'schematic_text_patch')
    exported = tool.model_dump(by_alias=True)
    assert exported['annotations']['destructiveHint'] is True
    assert exported['annotations']['readOnlyHint'] is False
    await server.call_tool('schematic_text_patch', {'session': 's', 'project_id': 'project', 'document_id': 'page',
        'expected_fingerprint': 'a' * 64, 'updates': [{'primitive_id': 'first', 'content': '', 'x': 0}], 'delete_ids': []})
    assert calls == [('job.submit', {'operation':'workflow.run','parameters':{
        'session':'s','project_id':'project','document_id':'page','steps':[{
            'id':'text_patch','operation':'document.text_patch','parameters':{
                'expected_fingerprint':'a'*64,'updates':[{'primitive_id':'first','content':'','x':0}],'delete_ids':[]}}]}})]
