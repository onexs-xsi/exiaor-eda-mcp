import asyncio
from copy import deepcopy
import io
from types import SimpleNamespace
import zipfile

import pytest

from exiaor_eda_mcp import library_merge as merge
from exiaor_eda_mcp.store import Store


class Host:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path)
        self.service = SimpleNamespace(extensions={'s': {'version': '0.1.50'}})
        self.data = {}
        self.writes = []
        self.fail_move = False
        self.fail_export = False
        self.fail_name = False
        self.gets = 0
        for kind, typ in merge.KINDS.items():
            roots = [{'uuid': 'a', 'name': 'Parts', 'children': [{'uuid': 'ac', 'name': 'Same'}]},
                     {'uuid': 'b', 'name': 'parts', 'children': [{'uuid': 'bc', 'name': 'Same'}, {'uuid': 'empty', 'name': 'Empty'}]},
                     {'uuid': 't', 'name': 'exiaor-eda-mcp', 'children': [{'uuid': 'tc', 'name': 'Same'}]}]
            assets = []
            for uuid, primary, secondary in [('1', 'a', 'ac'), ('2', 'b', 'bc'), ('3', 'a', None), ('4', 't', 'tc')]:
                index = {'libraryUuid': 'personal', 'libraryType': typ, 'primaryClassificationUuid': primary}
                if secondary:
                    index['secondaryClassificationUuid'] = secondary
                assets.append({'uuid': uuid, 'libraryUuid': 'personal', 'classification': index,
                               'name': 'AssetCase' + uuid, 'otherProperty': {'Symbol': 'sym', 'Footprint': 'fp'}})
            self.data[kind] = {'tree': roots, 'assets': assets}

    async def library_api(self, p, mode, **v):
        group = self.data[v['kind']]
        asset = next((a for a in group['assets'] if a['uuid'] == v.get('uuid')), None)
        if mode == 'merge_snapshot':
            return deepcopy(group)
        if mode == 'get':
            return deepcopy(asset)
        if mode == 'export':
            if self.fail_export and self.writes:
                payload = b'changed geometry'
            else:
                payload = b'fixed geometry'
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as z:
                if v['kind'] == 'symbol':
                    import json
                    rows = [['DOCTYPE', 'SYMBOL', '1.1'], ['ATTR', 'name', '', 'Symbol', asset['name']], ['PIN', payload.decode()]]
                    z.writestr('SYMBOL/' + asset['uuid'] + '.esym', '\n'.join(json.dumps(r) for r in rows))
                else:
                    z.writestr('source.esym', payload)
            import base64
            return {'kind': 'file', 'base64': base64.b64encode(stream.getvalue()).decode()}
        self.writes.append((mode, deepcopy(v)))
        if mode == 'merge_create':
            node = {'uuid': 'new-' + v['name'], 'name': v['name'], 'children': []}
            parent = next((r for r in group['tree'] if r['uuid'] == v.get('parent')), None)
            (parent['children'] if parent else group['tree']).append(node)
            return deepcopy(node)
        if mode == 'merge_classify':
            assert asset == v['expected']
            asset['classification'] = deepcopy(v['classification'])
            asset['classification'].setdefault('secondaryClassificationUuid', None)
            if self.fail_name and v['kind'] == 'footprint':
                asset['name'] = asset['name'].lower()
            if self.fail_move:
                raise TimeoutError('unknown outcome')
            return deepcopy(asset)
        if mode == 'merge_restore_name':
            assert asset == v['expected']
            asset['name'] = v['restored_name']
            return deepcopy(asset)
        if mode == 'merge_delete_empty':
            parent = next((r for r in group['tree'] if r['uuid'] == v.get('parent')), None)
            assert not any(a['classification'].get('secondaryClassificationUuid' if parent else 'primaryClassificationUuid') == v['uuid'] for a in group['assets'])
            nodes = parent['children'] if parent else group['tree']
            nodes[:] = [r for r in nodes if r['uuid'] != v['uuid']]
            return {'deleted': True}
        raise AssertionError(mode)


P = {'session': 's', 'library_uuid': 'personal', 'source_names': ['Parts', 'parts'], 'target_name': 'exiaor-eda-mcp'}


def run(host):
    async def workflow():
        plan = await merge.plan(host, P)
        return await merge.apply(host, {'session': 's', 'plan_id': plan['plan_id']})
    return asyncio.run(workflow())


def test_union_preserves_identity_associations_and_empty_children(tmp_path):
    h = Host(tmp_path)
    result = run(h)
    assert result['state'] == 'merged'
    assert result['counts'] == {'device': 3, 'symbol': 3, 'footprint': 3}
    assert len(result['backups']) == 12
    for group in h.data.values():
        assert len(group['tree']) == 1
        assert {c['name'] for c in group['tree'][0]['children']} == {'Same', 'Empty'}
        assert {a['uuid'] for a in group['assets']} == {'1', '2', '3', '4'}
        assert all(a['otherProperty'] == {'Symbol': 'sym', 'Footprint': 'fp'} for a in group['assets'])


def test_stale_plan_makes_no_writes(tmp_path):
    h = Host(tmp_path)
    planned = asyncio.run(merge.plan(h, P))
    h.data['device']['assets'][0]['name'] = 'edited'
    with pytest.raises(ValueError, match='changed since preview'):
        asyncio.run(merge.apply(h, {'session': 's', 'plan_id': planned['plan_id']}))
    assert not h.writes


@pytest.mark.parametrize('failure', ['fail_move', 'fail_export'])
def test_partial_does_not_delete_sources_or_replay(tmp_path, failure):
    h = Host(tmp_path)
    setattr(h, failure, True)
    result = run(h)
    assert result['state'] == 'partial'
    assert not any(mode == 'merge_delete_empty' for mode, _ in h.writes)
    count = len(h.writes)
    again = asyncio.run(merge.apply(h, {'session': 's', 'plan_id': result['plan_id']}))
    assert len(h.writes) == count
    assert again['replayed'] is False


def test_exact_case_names_and_validation():
    assert merge.names(P)[0] == ['Parts', 'parts']
    for changes in [{'source_names': ['Parts', 'Parts']}, {'target_name': 'Parts'}, {'source_names': []}]:
        with pytest.raises(ValueError):
            merge.names({**P, **changes})


def test_missing_target_created(tmp_path):
    h = Host(tmp_path)
    for group in h.data.values():
        group['tree'].pop()
        group['assets'].pop()
    result = run(h)
    assert result['state'] == 'merged'
    assert sum(mode == 'merge_create' and not v.get('parent') for mode, v in h.writes) == 3


def test_case_only_host_side_effect_repair_is_scoped_verified_and_not_replayed(tmp_path):
    h = Host(tmp_path)
    h.fail_name = True
    result = run(h)
    assert result['state'] == 'partial'
    p = {'session': 's', 'plan_id': result['plan_id'], 'kind': 'footprint', 'uuid': '1'}
    repaired = asyncio.run(merge.repair_name(h, p))
    assert repaired['state'] == 'transformed'
    assert h.data['footprint']['assets'][0]['name'] == 'AssetCase1'
    count = len(h.writes)
    again = asyncio.run(merge.repair_name(h, p))
    assert again['replayed'] is False and len(h.writes) == count


def test_name_repair_rejects_unrecorded_asset_or_other_metadata_change(tmp_path):
    h = Host(tmp_path)
    h.fail_name = True
    result = run(h)
    p = {'session': 's', 'plan_id': result['plan_id'], 'kind': 'footprint', 'uuid': '1'}
    h.data['footprint']['assets'][0]['otherProperty']['Symbol'] = 'changed'
    count = len(h.writes)
    with pytest.raises(ValueError, match='beyond'):
        asyncio.run(merge.repair_name(h, p))
    with pytest.raises(ValueError, match='acknowledged'):
        asyncio.run(merge.repair_name(h, {**p, 'uuid': 'missing'}))
    assert len(h.writes) == count


def test_case_only_native_head_title_change_never_masks_geometry_or_identity():
    import json
    def archive(title, pad=1, uuid='abc', extra=None):
        stream = io.BytesIO()
        rows = [['DOCTYPE', 'FOOTPRINT', '1.8'], ['HEAD', {'uuid': uuid, 'title': title}], ['PAD', pad]]
        with zipfile.ZipFile(stream, 'w') as z:
            z.writestr('FOOTPRINT/abc.efoo', '\n'.join(json.dumps(r) for r in rows))
            z.writestr('footprint.json', '{}')
            if extra:
                z.writestr('extra.bin', extra)
        return stream.getvalue()
    original = archive('Original')
    assert merge.case_only_source_change(original, archive('original'), 'abc', 'Original', 'original')
    for after in [archive('original', pad=2), archive('original', uuid='changed'), archive('original', extra='new')]:
        assert not merge.case_only_source_change(original, after, 'abc', 'Original', 'original')


def test_symbol_hidden_name_recovery_without_metadata_name_change(tmp_path):
    import json
    h = Host(tmp_path)
    native = h.library_api
    h.data['symbol']['assets'][0]['name'] = 'assetcase1'
    changed = False

    async def api(p, mode, **v):
        nonlocal changed
        if mode == 'export' and v['kind'] == 'symbol' and v['uuid'] == '1':
            rows = [['DOCTYPE', 'SYMBOL', '1.1'], ['PIN', 'pin', 10, 20],
                    ['ATTR', 'name', '', 'Symbol', 'assetcase1' if changed else 'AssetCase1', 0, 0]]
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as z:
                z.writestr('SYMBOL/1.esym', '\n'.join(json.dumps(r) for r in rows))
                z.writestr('symbol.json', '{}')
            import base64
            return {'kind': 'file', 'base64': base64.b64encode(stream.getvalue()).decode()}
        result = await native(p, mode, **v)
        if v['kind'] == 'symbol' and v.get('uuid') == '1':
            if mode == 'merge_classify':
                changed = True
            elif mode == 'merge_restore_name':
                changed = False
        if v['kind'] == 'symbol' and v.get('uuid') == '1' and isinstance(result, dict) and 'name' in result:
            result['name'] = result['name'].lower()
        return result

    h.library_api = api
    result = run(h)
    assert result['state'] == 'partial'
    assert h.data['symbol']['assets'][0]['name'] == 'assetcase1'
    repaired = asyncio.run(merge.repair_name(h, {'session': 's', 'plan_id': result['plan_id'], 'kind': 'symbol', 'uuid': '1'}))
    assert repaired['state'] == 'transformed' and not changed
    assert repaired['verification_artifact_id']
