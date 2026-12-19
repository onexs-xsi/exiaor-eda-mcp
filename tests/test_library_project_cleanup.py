import base64
from copy import deepcopy
import io
import json
import zipfile

import pytest

from exiaor_eda_mcp.library_project_cleanup import ProjectCleanupAdapter, project_manifest, project_references
from exiaor_eda_mcp.store import Store


PROJECT = 'test-project'
PLAN = 'a' * 32
TITLE = 'exiaor-eda-mcp_PyTool_验证'
IDS = {'device': 'dev-copy', 'symbol': 'sym-copy', 'footprint': 'fp-copy'}


def archive(members):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, value in members.items():
            z.writestr(name, value)
    raw = data.getvalue()
    return {'kind': 'file', 'base64': base64.b64encode(raw).decode(), 'size': len(raw)}


def row(kind, identity=None, properties=None, *, ticket=1):
    header = {'type': kind, 'ticket': ticket}
    if identity is not None:
        header['id'] = identity
    return json.dumps(header) + '||' + (json.dumps(properties) if properties is not None else '') + '|'


def head(kind, identity):
    return row('DOCHEAD', properties={'docType': kind, 'uuid': identity})


def native_file(lines, *, title=TITLE, extra=None):
    return archive({'project2.json': json.dumps({'title': title}), 'fixture.epru': '\n'.join(lines), **(extra or {})})


def asset_metadata(kind):
    meta = {'uuid': IDS[kind], 'path': PROJECT, 'title': 'exiaor-eda-mcp_Test_fixture',
            'description': f'exiaor-eda-mcp plan {PLAN}; source: fixture',
            'owner': {'uuid': 'personal-owner'}, 'source': f'{kind}-original|personal-owner'}
    if kind == 'device':
        meta['attributes'] = {'Symbol': IDS['symbol'], 'Footprint': IDS['footprint'], 'Description': meta['description']}
    return meta


class Workflows:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path)
        self.calls = []
        self.active = PROJECT
        self.authorized = True
        self.alive = set(IDS)
        self.properties = []
        self.file_override = None
        self.metadata = {kind: asset_metadata(kind) for kind in IDS}
        self.delete_error = False
        self.plan = {'spec': {'name': 'exiaor-eda-mcp_Test_fixture'}, 'spec_hash': 'hash'}
        self.store.library_run(PLAN, {'plan_id': PLAN, 'spec_hash': 'hash', 'project_copies': [
            {'libraryUuid': PROJECT, 'assets': {k: {'kind': k, 'uuid': uuid, 'libraryUuid': PROJECT} for k, uuid in IDS.items()}}]})

    def library_saved_plan(self, key):
        assert key == PLAN
        return self.plan

    async def _lab_info(self, p):
        self.calls.append(('scope', p['project_id']))
        if not self.authorized:
            raise ValueError('Outside authorized test scope')
        return {'uuid': self.active, 'friendlyName': TITLE}

    def project_file(self):
        lines = []
        for kind in IDS:
            if kind in self.alive:
                meta = deepcopy(self.metadata[kind])
                # Native DEVICE META stores its description inside attributes.
                if kind == 'device':
                    meta.pop('description', None)
                lines.extend([head(kind.upper(), IDS[kind]), row('META', 'META', meta)])
        lines.append(head('SCH_PAGE', 'test-page'))
        lines.extend(self.properties)
        return native_file(lines)

    async def api(self, p, path, args=None):
        self.calls.append((path, deepcopy(args)))
        assert p['project_id'] == PROJECT
        if path == 'sys_FileManager.getProjectFileByProjectUuid':
            assert args == [PROJECT, 'exiaor_eda_mcp_cleanup_audit', {'$undefined': True}, 'epro2']
            if isinstance(self.file_override, Exception):
                raise self.file_override
            return self.file_override if self.file_override is not None else self.project_file()
        for kind in IDS:
            title = kind.capitalize()
            if path == f'sys_FileManager.get{title}FileBy{title}Uuid':
                assert args == [IDS[kind], PROJECT, 'elibz']
                return archive({f'{kind}.json': json.dumps({kind + 's': {IDS[kind]: self.metadata[kind]}})})
        raise AssertionError(path)

    async def library_api(self, p, mode, **args):
        self.calls.append((mode, deepcopy(args)))
        if mode == 'delete_project':
            assert args['plan_id'] == PLAN and args['libraryUuid'] == PROJECT
            self.alive.remove(args['kind'])
            if self.delete_error:
                raise TimeoutError('Lost deletion acknowledgement')
            return {'accepted': True}
        return {'forwarded': mode, 'args': args}


@pytest.fixture
def w(tmp_path):
    workflows = Workflows(tmp_path)
    yield workflows
    workflows.store.db.close()


async def call(adapter, mode, kind='device', **extra):
    return await adapter.library_api({'session': 's', 'plan_id': PLAN}, mode,
        kind=kind, libraryUuid=PROJECT, uuid=IDS[kind], **extra)


def project_export_count(w):
    return sum(path == 'sys_FileManager.getProjectFileByProjectUuid' for path, _ in w.calls)


def test_project_rows_replay_tombstones_and_ignore_non_geometry_documents():
    lines = [head('SYMBOL', IDS['symbol']), row('META', 'META', {'title': 'symbol'}),
        head('SCH_PAGE', 'page'), row('ATTR', 'gone', {'value': IDS['symbol']}, ticket=10),
        row('ATTR', 'gone', None, ticket=11),
        row('ATTR', 'gone', {'value': IDS['symbol']}, ticket=9),
        row('ATTR', 'live', {'nested': [{'value': IDS['device']}]}, ticket=12),
        head('CONFIG', 'CONFIG'), row('META', 'META', {'value': IDS['symbol']})]
    value = project_manifest(native_file(lines), PROJECT, TITLE)
    assert project_references(value, IDS['symbol']) == []
    assert project_references(value, IDS['device']) == [
        {'document_type': 'SCH_PAGE', 'document_uuid': 'page', 'row_type': 'ATTR', 'row_id': 'live'}]
    assert ('SYMBOL', IDS['symbol']) in value['blocks']
    assert ('CONFIG', 'CONFIG') not in value['blocks']


def test_project_record_budget_is_checked_before_replay(monkeypatch):
    from exiaor_eda_mcp import library_project_cleanup as module
    monkeypatch.setattr(module, '_MAX_ROWS', 2)
    lines = [head('SCH_PAGE', 'page'), row('ATTR', 'a', {'value': 'x'}),
             row('ATTR', 'b', {'value': 'y'})]
    with pytest.raises(ValueError, match='rows=3, limit=2'):
        project_manifest(native_file(lines), PROJECT, TITLE)


def test_project_reference_matches_full_identifier_values_and_pipe_pairs():
    lines = [head('PCB', 'board'), row('ATTR', 'a', {'value': IDS['device'] + '|owner'}),
        row('ATTR', 'b', {'value': 'prefix' + IDS['symbol'] + 'suffix'}),
        row('ATTR', 'c', {IDS['footprint']: 'id appears as a property key only'})]
    value = project_manifest(native_file(lines), PROJECT, TITLE)
    assert len(project_references(value, IDS['device'])) == 1
    assert not project_references(value, IDS['symbol'])
    assert not project_references(value, IDS['footprint'])


@pytest.mark.parametrize('lines', [
    [head('DEVICE', 'd'), head('DEVICE', 'd')],
    [row('META', 'META', {})],
    [head('DEVICE', 'd'), row('META', properties={})],
    [head('DEVICE', 'd'), row('META', 'META', {}, ticket=-1)],
    [head('DEVICE', 'd'), row('META', 'META', {}, ticket=True)],
    [head('DEVICE', 'd'), row('META', 'META', [], ticket=1)],
    [head('DEVICE', 'd'), row('META', 'META', {'a': 1}), row('META', 'META', {'a': 2})],
    [row('DOCHEAD')],
    ['unrecognized'],
])
def test_ambiguous_project_format_fails_closed(lines):
    with pytest.raises(ValueError):
        project_manifest(native_file(lines), PROJECT, TITLE)


def test_project_archive_requires_one_source_and_expected_active_title():
    source = [head('SCH_PAGE', 'page')]
    for value in (native_file(source, title='Another project'),
                  native_file(source, extra={'other.epru': '\n'.join(source)}),
                  archive({'fixture.epru': '\n'.join(source)})):
        with pytest.raises(ValueError):
            project_manifest(value, PROJECT, TITLE)


@pytest.mark.asyncio
async def test_non_project_calls_and_workflow_attributes_forward_unchanged(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    assert adapter.store is w.store and adapter.library_saved_plan(PLAN) is w.plan
    value = await adapter.library_api({'session': 's'}, 'get', kind='device', uuid='own-device', libraryUuid='personal')
    assert value['forwarded'] == 'get'
    assert w.calls == [('get', {'kind': 'device', 'uuid': 'own-device', 'libraryUuid': 'personal'})]


@pytest.mark.asyncio
async def test_device_metadata_and_search_use_project_meta_instead_of_broken_getter(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    value = await call(adapter, 'get')
    assert value['libraryUuid'] == PROJECT and value['uuid'] == IDS['device']
    assert value['description'] == f'exiaor-eda-mcp plan {PLAN}; source: fixture'
    assert value['association']['symbol'] == {'uuid': IDS['symbol'], 'libraryUuid': PROJECT}
    rows = await adapter.library_api({'session': 's'}, 'search', kind='device', libraryUuid=PROJECT,
                                    query='', classification=[], page=1)
    assert rows == [value] and project_export_count(w) == 1
    assert not any(path in ('get', 'search') for path, _ in w.calls)


@pytest.mark.asyncio
async def test_symbol_and_footprint_get_validate_storage_path_ignoring_owner(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    for kind in ('symbol', 'footprint'):
        value = await call(adapter, 'get', kind)
        assert value['libraryUuid'] == PROJECT
        assert value['source'] == kind + '-original|personal-owner'
    assert len(adapter.export_artifacts) == 3
    for artifact in adapter.export_artifacts:
        assert w.store.get(artifact)['file']['base64']
    w.metadata['symbol']['path'] = 'personal-owner'
    with pytest.raises(ValueError, match='library identity'):
        await call(adapter, 'export', 'symbol')


@pytest.mark.asyncio
async def test_exists_always_refreshes_full_export_and_never_swallows_read_errors(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    assert await call(adapter, 'exists') == {'exists': True}
    w.alive.remove('device')
    assert await call(adapter, 'exists') == {'exists': False}
    assert project_export_count(w) == 2
    w.file_override = TimeoutError('Export failed')
    with pytest.raises(TimeoutError):
        await call(adapter, 'exists')
    w.file_override = {'kind': 'file', 'base64': 'bad!'}
    with pytest.raises(ValueError):
        await call(adapter, 'exists')


@pytest.mark.asyncio
async def test_project_scope_checked_even_when_metadata_is_cached(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    await call(adapter, 'get')
    w.active = 'production-project'
    with pytest.raises(ValueError, match='Active project'):
        await call(adapter, 'get')
    w.active = PROJECT
    w.authorized = False
    with pytest.raises(ValueError, match='authorized'):
        await call(adapter, 'exists')


@pytest.mark.asyncio
async def test_adopt_requires_recorded_exact_copy_and_independent_marker(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    receipt = w.store.library_run(PLAN)
    receipt['project_copies'][0]['assets']['device']['uuid'] = 'other'
    w.store.library_run(PLAN, receipt)
    with pytest.raises(ValueError, match='explicitly recorded'):
        await call(adapter, 'adopt', plan_id=PLAN)
    receipt['project_copies'][0]['assets']['device']['uuid'] = IDS['device']
    w.store.library_run(PLAN, receipt)
    w.metadata['device']['description'] = 'No ownership marker'
    with pytest.raises(ValueError, match='ownership marker'):
        await call(adapter, 'adopt', plan_id=PLAN)
    assert not any(mode == 'delete_project' for mode, _ in w.calls)


@pytest.mark.asyncio
async def test_delete_requires_adoption_refreshes_references_and_invalidates_cache(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    with pytest.raises(ValueError, match='adopted'):
        await call(adapter, 'delete')
    await call(adapter, 'adopt', plan_id=PLAN)
    await call(adapter, 'get')
    assert project_export_count(w) == 1
    assert await call(adapter, 'delete') == {'accepted': True}
    assert project_export_count(w) == 2
    assert await call(adapter, 'exists') == {'exists': False}
    assert project_export_count(w) == 3
    with pytest.raises(ValueError):
        await call(adapter, 'delete')
    assert sum(mode == 'delete_project' for mode, _ in w.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', list(IDS))
async def test_live_property_reference_blocks_project_copy_deletion(w, kind):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    await call(adapter, 'adopt', kind, plan_id=PLAN)
    w.properties = [row('ATTR', 'a', {'value': IDS[kind]})]
    with pytest.raises(ValueError, match='still referenced'):
        await call(adapter, 'delete', kind)
    assert not any(mode == 'delete_project' for mode, _ in w.calls)
    # Tombstoning that same row removes the reference; stale historic values are
    # not counted as current placements.
    w.properties += [row('ATTR', 'a', None, ticket=2)]
    assert await call(adapter, 'delete', kind) == {'accepted': True}


@pytest.mark.asyncio
async def test_delete_does_not_repeat_uncertain_native_write(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    await call(adapter, 'adopt', plan_id=PLAN)
    w.delete_error = True
    with pytest.raises(TimeoutError):
        await call(adapter, 'delete')
    assert await call(adapter, 'exists') == {'exists': False}
    # Re-adoption cannot bypass the native-write attempt guard.
    w.alive.add('device')
    await call(adapter, 'adopt', plan_id=PLAN)
    with pytest.raises(ValueError, match='already attempted'):
        await call(adapter, 'delete')
    assert sum(mode == 'delete_project' for mode, _ in w.calls) == 1


@pytest.mark.asyncio
async def test_marker_changes_after_adoption_prevent_delete(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    await call(adapter, 'adopt', plan_id=PLAN)
    w.metadata['device']['description'] = 'Changed ownership'
    with pytest.raises(ValueError, match='marker changed'):
        await call(adapter, 'delete')
    assert not any(mode == 'delete_project' for mode, _ in w.calls)


@pytest.mark.asyncio
async def test_adapter_rejects_unbounded_or_general_mutations(w):
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    for mode in ('create', 'modify', 'classify', 'delete_project'):
        with pytest.raises(ValueError, match='Only bounded'):
            await call(adapter, mode)
    for page in (0, 11, True):
        with pytest.raises(ValueError, match='bounded pages'):
            await adapter.library_api({}, 'search', kind='device', libraryUuid=PROJECT, query='', classification=[], page=page)
    with pytest.raises(ValueError):
        ProjectCleanupAdapter(w, ['../unsafe'])


@pytest.mark.asyncio
async def test_project_adapter_composes_with_durable_cleanup_and_rerun(w):
    from exiaor_eda_mcp.library_cleanup import remove_test_assets
    w.plan.update(library_uuid='personal')
    w.plan['spec'].update(kind='device', symbol={}, footprint={})
    receipt = w.store.library_run(PLAN)
    receipt.update(library_uuid='personal', assets={}, state='created')
    w.store.library_run(PLAN, receipt)
    adapter = ProjectCleanupAdapter(w, [PROJECT])
    result = await remove_test_assets(adapter, {'session': 's', 'plan_id': PLAN})
    assert result['state'] == 'deleted'
    assert [args['kind'] for mode, args in w.calls if mode == 'delete_project'] == ['device', 'symbol', 'footprint']
    assert all(value['deleted_confirmed_at'] for value in result['cleanup']['assets'].values())
    # A new adapter has no cached runtime adoption; the durable cleanup receipt
    # still reconciles absence without trying to adopt or delete again.
    before = len(w.calls)
    rerun = await remove_test_assets(ProjectCleanupAdapter(w, [PROJECT]), {'session': 's', 'plan_id': PLAN})
    assert rerun['state'] == 'deleted'
    assert not any(mode == 'delete_project' for mode, _ in w.calls[before:])
