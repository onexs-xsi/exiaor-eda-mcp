import base64
from copy import deepcopy

import pytest

from exiaor_eda_mcp.library_cleanup import remove_test_assets
from exiaor_eda_mcp.store import Store, fingerprint


PLAN = 'a' * 32


class Workflows:
    def __init__(self, tmp_path, *, kind='device'):
        self.store = Store(tmp_path)
        spec = {'name': 'exiaor-eda-mcp_Test_cleanup', 'kind': kind}
        if kind in ('device', 'symbol'):
            spec['symbol'] = {}
        if kind in ('device', 'footprint'):
            spec['footprint'] = {}
        self.plan = {'spec': spec, 'spec_hash': fingerprint(spec), 'library_uuid': 'personal'}
        assets = {k: {'kind': k, 'uuid': k + '-id', 'libraryUuid': 'personal'}
                  for k in ('symbol', 'footprint', 'device') if k in spec or k == kind}
        self.store.library_run(PLAN, {'plan_id': PLAN, 'spec_hash': self.plan['spec_hash'],
            'library_uuid': 'personal', 'state': 'created', 'assets': assets})
        self.objects = {}
        for identity in assets.values():
            self.add(identity, description=f'exiaor-eda-mcp plan {PLAN}; source: fixture')
        self.calls = []
        self.delete_behavior = {}
        self.exists_behavior = {}
        self.search_behavior = None
        self.export_behavior = None

    def add(self, identity, **extra):
        value = {**identity, 'name': 'exiaor-eda-mcp_Test_cleanup', 'association': {}, **extra}
        self.objects[(identity['kind'], identity['libraryUuid'], identity['uuid'])] = value

    def library_saved_plan(self, key):
        assert key == PLAN
        return deepcopy(self.plan)

    async def library_api(self, p, mode, **args):
        self.calls.append((mode, deepcopy(args)))
        key = tuple(args.get(k) for k in ('kind', 'libraryUuid', 'uuid'))
        if mode == 'exists':
            if key in self.exists_behavior:
                behavior = self.exists_behavior[key]
                if isinstance(behavior, list):
                    value = behavior.pop(0)
                    if not behavior:
                        self.exists_behavior.pop(key)
                else:
                    value = behavior
                if isinstance(value, Exception):
                    raise value
                return value
            return {'exists': key in self.objects}
        if mode == 'get':
            return deepcopy(self.objects[key])
        if mode == 'adopt':
            assert f'exiaor-eda-mcp plan {PLAN}; source:' in self.objects[key]['description']
            return {k: args[k] for k in ('kind', 'libraryUuid', 'uuid')}
        if mode == 'export':
            if self.export_behavior is not None:
                return self.export_behavior
            return {'kind': 'file', 'name': 'backup.elibz', 'base64': base64.b64encode(b'fixture-backup').decode(), 'size': 14}
        if mode == 'search':
            assert args['kind'] == 'device' and args['query'] == '' and args['classification'] == []
            if self.search_behavior:
                return self.search_behavior(args)
            values = [v for (k, lib, _), v in self.objects.items() if k == 'device' and lib == args['libraryUuid']]
            return deepcopy(values[(args['page'] - 1) * 100:args['page'] * 100])
        if mode == 'delete':
            receipt = self.store.library_run(PLAN)
            record = receipt['cleanup']['assets'][':'.join(key)]
            assert record['delete_attempted_at']
            assert self.store.get(record['backup_artifact_id'])['export']['base64']
            behavior = self.delete_behavior.get(key, 'delete')
            if behavior == 'timeout':
                raise TimeoutError('Native delete response was lost')
            if behavior == 'rejected':
                return {'accepted': False}
            self.objects.pop(key)
            if behavior == 'delete_then_timeout':
                raise TimeoutError('Deleted but response was lost')
            return {'accepted': True}
        raise AssertionError(mode)


@pytest.fixture
def workflows(tmp_path, monkeypatch):
    import exiaor_eda_mcp.library_cleanup as module
    monkeypatch.setattr(module, '_READ_DELAYS', (0, 0, 0))
    value = Workflows(tmp_path)
    yield value
    value.store.db.close()


async def run(w):
    return await remove_test_assets(w, {'session': 's', 'plan_id': PLAN})


@pytest.mark.asyncio
async def test_cleanup_backs_up_deletes_in_dependency_order_and_is_idempotent(workflows):
    w = workflows
    original = w.store.library_run(PLAN)
    original.update(usage='Use component to place it', component={'uuid': 'device-id', 'libraryUuid': 'personal'})
    w.store.library_run(PLAN, original)
    receipt = await run(w)
    assert receipt['state'] == 'deleted'
    assert receipt['current_state_verified'] is True
    assert 'cannot be placed' in receipt['usage']
    assert receipt['component'] == original['component']
    deleted = [args['kind'] for mode, args in w.calls if mode == 'delete']
    assert deleted == ['device', 'symbol', 'footprint']
    assert all(v['deleted_confirmed_at'] for v in receipt['cleanup']['assets'].values())
    before = len(w.calls)
    again = await run(w)
    assert again['state'] == 'deleted'
    assert all(mode == 'exists' for mode, _ in w.calls[before:])


@pytest.mark.asyncio
@pytest.mark.parametrize('tamper', ['name', 'library', 'ref', 'kind', 'hash'])
async def test_cleanup_rejects_unowned_identity_before_api_calls(workflows, tamper):
    w = workflows
    receipt = w.store.library_run(PLAN)
    if tamper == 'name':
        w.plan['spec']['name'] = 'Production connector'
    elif tamper == 'library':
        receipt['assets']['symbol']['libraryUuid'] = 'unrelated'
    elif tamper == 'kind':
        receipt['assets']['symbol']['kind'] = 'device'
    elif tamper == 'ref':
        w.plan['spec'].pop('symbol')
        w.plan['spec']['symbol_ref'] = {'uuid': 'symbol-id', 'libraryUuid': 'personal'}
    else:
        receipt['spec_hash'] = 'wrong'
    w.store.library_run(PLAN, receipt)
    with pytest.raises(ValueError):
        await run(w)
    assert w.calls == []


@pytest.mark.asyncio
async def test_cleanup_missing_marker_never_deletes(workflows):
    w = workflows
    w.objects[('symbol', 'personal', 'symbol-id')]['description'] = 'User object'
    result = await run(w)
    assert result['state'] == 'delete_partial' and 'ownership marker' in result['error']
    assert not any(mode == 'delete' for mode, _ in w.calls)


def localized_symbol_fixture(w):
    source={'uuid':'system-original-symbol','libraryUuid':'system'}
    local={'uuid':'symbol-id','libraryUuid':'personal'}
    w.plan['spec'].pop('symbol');w.plan['spec']['symbol_ref']=source
    w.plan['spec_hash']=fingerprint(w.plan['spec'])
    receipt=w.store.library_run(PLAN);receipt['spec_hash']=w.plan['spec_hash']
    receipt['assets']['symbol'].update(source_ref=source,origin='native-device-localization')
    receipt['assets']['device']['localization_candidates']={'symbol':{
        'kind':'symbol',**local,'source_ref':source,'newly_created':True}}
    receipt['association_localization']={'symbol':{'source_ref':source,'local_ref':local,
        'newly_created':True,'verification':{'verified':True},'mark_confirmed_at':'confirmed'}}
    w.store.library_run(PLAN,receipt)
    w.add({'kind':'symbol',**source},description='Untouched original system symbol')
    return receipt,source


@pytest.mark.asyncio
async def test_cleanup_accepts_only_proven_owned_localized_copy_and_preserves_source(workflows):
    w=workflows;_,source=localized_symbol_fixture(w)
    result=await run(w)
    assert result['state']=='deleted'
    assert ('symbol',source['libraryUuid'],source['uuid']) in w.objects
    assert all(args.get('uuid')!=source['uuid'] for _,args in w.calls)
    assert [args['kind'] for mode,args in w.calls if mode=='delete']==['device','symbol','footprint']


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['reused','native_reused','unverified','missing_marker_confirmation','source','local','candidate_source','candidate_uuid','asset_origin'])
async def test_cleanup_rejects_unproven_localized_reference_before_any_api(workflows,fault):
    w=workflows;receipt,_=localized_symbol_fixture(w)
    entry=receipt['association_localization']['symbol'];candidate=receipt['assets']['device']['localization_candidates']['symbol']
    if fault=='reused':entry['newly_created']=False
    elif fault=='native_reused':candidate['newly_created']=False
    elif fault=='unverified':entry['verification']['verified']=False
    elif fault=='missing_marker_confirmation':entry.pop('mark_confirmed_at')
    elif fault=='source':entry['source_ref']={'uuid':'other','libraryUuid':'system'}
    elif fault=='local':entry['local_ref']={'uuid':'other','libraryUuid':'personal'}
    elif fault=='candidate_source':candidate['source_ref']={'uuid':'other','libraryUuid':'system'}
    elif fault=='candidate_uuid':candidate['uuid']='other'
    else:receipt['assets']['symbol']['origin']='referenced-user-asset'
    w.store.library_run(PLAN,receipt)
    with pytest.raises(ValueError,match='Referenced library assets'):
        await run(w)
    assert not w.calls


@pytest.mark.asyncio
async def test_cleanup_localized_copy_still_requires_actual_native_plan_marker(workflows):
    w=workflows;localized_symbol_fixture(w)
    w.objects[('symbol','personal','symbol-id')]['description']='Source description, unmarked'
    result=await run(w)
    assert result['state']=='delete_partial' and 'ownership marker' in result['error']
    assert not any(mode=='delete' for mode,_ in w.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('association', [
    {'symbol': {'uuid': 'symbol-id', 'libraryUuid': 'personal'}},
    {'footprintUuid': 'footprint-id'},
])
async def test_cleanup_refuses_dependencies_referenced_by_another_device(workflows, association):
    w = workflows
    w.add({'kind': 'device', 'uuid': 'external', 'libraryUuid': 'personal'}, association=association)
    result = await run(w)
    assert result['state'] == 'delete_partial' and 'referenced by another device' in result['error']
    assert not any(mode == 'delete' for mode, _ in w.calls)


@pytest.mark.asyncio
async def test_cleanup_accepts_other_library_association_without_deleting_it(workflows):
    w = workflows
    w.add({'kind': 'device', 'uuid': 'external', 'libraryUuid': 'personal'},
          association={'symbol': {'uuid': 'symbol-id', 'libraryUuid': 'other-library'}})
    result = await run(w)
    assert result['state'] == 'deleted'
    assert ('device', 'personal', 'external') in w.objects


@pytest.mark.asyncio
@pytest.mark.parametrize('behavior', ['timeout', 'rejected'])
async def test_uncertain_delete_is_never_replayed_even_after_restart(workflows, behavior):
    w = workflows
    w.delete_behavior[('device', 'personal', 'device-id')] = behavior
    first = await run(w)
    assert first['state'] == 'delete_partial'
    assert len([1 for mode, _ in w.calls if mode == 'delete']) == 1
    second = await run(w)
    assert second['state'] == 'delete_partial' and 'no deletion retry' in second['error']
    assert len([1 for mode, _ in w.calls if mode == 'delete']) == 1
    # A later read proving the uncertain device absent allows its dependencies to
    # be removed, without ever repeating the earlier device deletion.
    w.objects.pop(('device', 'personal', 'device-id'))
    third = await run(w)
    assert third['state'] == 'deleted'
    assert [args['kind'] for mode, args in w.calls if mode == 'delete'] == ['device', 'symbol', 'footprint']


@pytest.mark.asyncio
async def test_lost_delete_response_can_be_reconciled_by_absence(workflows):
    w = workflows
    w.delete_behavior[('device', 'personal', 'device-id')] = 'delete_then_timeout'
    result = await run(w)
    assert result['state'] == 'deleted'
    record = result['cleanup']['assets']['device:personal:device-id']
    assert 'TimeoutError' in record['delete_error'] and record['deleted_confirmed_at']


@pytest.mark.asyncio
async def test_missing_assets_are_read_only_and_reappearance_is_not_deleted(workflows):
    w = workflows
    saved = deepcopy(w.objects)
    w.objects.clear()
    assert (await run(w))['state'] == 'deleted'
    assert all(mode == 'exists' for mode, _ in w.calls)
    w.objects.update(saved)
    result = await run(w)
    assert result['state'] == 'delete_partial'
    assert not any(mode == 'delete' for mode, _ in w.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', [None, {'exists': None}, {'exists': 'false'}, TimeoutError('read failed')])
async def test_unavailable_existence_is_never_treated_as_absence(workflows, invalid):
    w = workflows
    w.exists_behavior[('symbol', 'personal', 'symbol-id')] = invalid
    result = await run(w)
    assert result['state'] == 'delete_partial'
    assert not any(mode == 'delete' for mode, _ in w.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('export', [None, {'kind': 'file', 'base64': ''},
                                  {'kind': 'file', 'base64': '!!!!'},
                                  {'kind': 'file', 'base64': 'YQ==', 'size': 2}])
async def test_invalid_backup_prevents_any_deletion(workflows, export):
    w = workflows
    w.export_behavior = export if export is not None else {'accepted': True}
    assert (await run(w))['state'] == 'delete_partial'
    assert not any(mode == 'delete' for mode, _ in w.calls)


@pytest.mark.asyncio
async def test_reference_enumeration_is_bounded_and_complete(workflows):
    w = workflows
    w.objects.pop(('device', 'personal', 'device-id'))
    w.search_behavior = lambda args: [
        {'uuid': f'external-{args["page"]}-{n}', 'libraryUuid': 'personal'} for n in range(100)]
    original = w.library_api
    async def api(p, mode, **args):
        if mode == 'get' and args.get('uuid', '').startswith('external-'):
            return {**args, 'association': {}}
        return await original(p, mode, **args)
    w.library_api = api
    result = await run(w)
    assert result['state'] == 'delete_partial' and 'bounded' in result['error']
    assert len([1 for mode, _ in w.calls if mode == 'search']) == 10
    assert not any(mode == 'delete' for mode, _ in w.calls)


@pytest.mark.asyncio
async def test_recorded_project_copies_are_independently_owned_and_backed_up(workflows):
    w = workflows
    receipt = w.store.library_run(PLAN)
    copied = {kind: {**identity, 'libraryUuid': 'test-project'} for kind, identity in receipt['assets'].items()}
    receipt['project_copies'] = [{'libraryUuid': 'test-project', 'assets': copied}]
    w.store.library_run(PLAN, receipt)
    for identity in copied.values():
        w.add(identity, description=f'exiaor-eda-mcp plan {PLAN}; source: fixture')
    result = await run(w)
    assert result['state'] == 'deleted' and len(result['cleanup']['assets']) == 6
    deletes = [args for mode, args in w.calls if mode == 'delete']
    assert [v['kind'] for v in deletes] == ['device', 'device', 'symbol', 'symbol', 'footprint', 'footprint']
    assert {v['libraryUuid'] for v in deletes} == {'personal', 'test-project'}
    assert all(v['backup_artifact_id'] for v in result['cleanup']['assets'].values())


@pytest.mark.asyncio
async def test_no_shared_classification_or_reused_asset_is_deleted(tmp_path):
    w = Workflows(tmp_path, kind='device')
    try:
        receipt = w.store.library_run(PLAN)
        receipt['assets'].pop('symbol')
        receipt['assets'].pop('footprint')
        w.plan['spec'].pop('symbol')
        w.plan['spec'].pop('footprint')
        w.plan['spec'].update(symbol_ref={'uuid': 'symbol-id', 'libraryUuid': 'personal'},
                             footprint_ref={'uuid': 'footprint-id', 'libraryUuid': 'personal'},
                             classification=['Shared'])
        w.store.library_run(PLAN, receipt)
        result = await run(w)
        assert result['state'] == 'deleted'
        assert [args['kind'] for mode, args in w.calls if mode == 'delete'] == ['device']
        assert not any('classification' in mode for mode, _ in w.calls)
        assert ('symbol', 'personal', 'symbol-id') in w.objects
        assert ('footprint', 'personal', 'footprint-id') in w.objects
    finally:
        w.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('journaled_attempt', [True, False])
async def test_unknown_create_without_uuid_never_reports_deleted_or_retires_plan(workflows, journaled_attempt):
    w = workflows
    receipt = w.store.library_run(PLAN)
    receipt.update(state='partial', stage='creating_device')
    receipt['assets'].pop('device')
    if journaled_attempt:
        receipt['attempted_creates'] = ['symbol', 'footprint', 'device']
    w.store.library_run(PLAN, receipt)
    with pytest.raises(ValueError, match='create outcome has no recorded asset UUID'):
        await run(w)
    assert w.calls == []
    assert w.store.library_run(PLAN) == receipt
    assert 'cleanup' not in w.store.library_run(PLAN)


@pytest.mark.asyncio
async def test_unknown_create_is_not_satisfied_by_a_project_copy_uuid(workflows):
    w = workflows
    receipt = w.store.library_run(PLAN)
    original = receipt['assets'].pop('symbol')
    receipt.update(state='partial', attempted_creates=['symbol'])
    receipt['project_copies'] = [{'libraryUuid': 'test-project', 'assets': {
        'symbol': {**original, 'libraryUuid': 'test-project'}}}]
    w.store.library_run(PLAN, receipt)
    with pytest.raises(ValueError, match='recorded asset UUID'):
        await run(w)
    assert w.calls == []


@pytest.mark.asyncio
async def test_all_recorded_create_uuids_allow_cleanup(workflows):
    w = workflows
    receipt = w.store.library_run(PLAN)
    receipt.update(attempted_creates=['symbol', 'footprint', 'device'])
    w.store.library_run(PLAN, receipt)
    assert (await run(w))['state'] == 'deleted'


@pytest.mark.asyncio
@pytest.mark.parametrize('empty', ['', None])
async def test_native_empty_footprint_association_is_not_an_external_reference(workflows, empty):
    w = workflows
    # Actual lib_Device.get shape for an unrelated personal-library device with
    # no associated footprint, including both duplicated UUID fields.
    w.add({'kind': 'device', 'uuid': 'external', 'libraryUuid': 'personal'}, association={
        'symbolType': 2, 'symbolUuid': 'external-symbol',
        'symbol': {'type': 2, 'uuid': 'external-symbol', 'libraryUuid': 'personal'},
        'footprintUuid': empty, 'footprint': {'uuid': empty, 'libraryUuid': 'personal'}})
    assert (await run(w))['state'] == 'deleted'
    assert ('device', 'personal', 'external') in w.objects


@pytest.mark.asyncio
@pytest.mark.parametrize('association', [
    {'footprintUuid': 'footprint-id', 'footprint': {'uuid': '', 'libraryUuid': 'personal'}},
    {'footprintUuid': 'footprint-id', 'footprint': {'uuid': None, 'libraryUuid': 'personal'}},
    {'footprintUuid': 'footprint-id', 'footprint': {'uuid': 'unrelated', 'libraryUuid': 'personal'}},
    {'footprintUuid': '', 'footprint': {'uuid': 'footprint-id', 'libraryUuid': 'personal'}},
    {'footprint': {'uuid': '', 'libraryUuid': 'personal'}},
    {'footprint': {'uuid': None, 'libraryUuid': 'personal'}},
    {'footprintUuid': False, 'footprint': {'uuid': False, 'libraryUuid': 'personal'}},
    {'footprintUuid': 'footprint-id', 'footprintLibraryUuid': 'personal',
     'footprint': {'uuid': 'footprint-id', 'libraryUuid': 'other'}},
])
async def test_conflicting_or_unproven_empty_associations_still_block_cleanup(workflows, association):
    w = workflows
    w.add({'kind': 'device', 'uuid': 'external', 'libraryUuid': 'personal'}, association=association)
    assert (await run(w))['state'] == 'delete_partial'
    assert not any(mode == 'delete' for mode, _ in w.calls)
