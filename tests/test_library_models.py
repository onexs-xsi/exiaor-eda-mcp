import base64
from copy import deepcopy
import io
import json
from types import SimpleNamespace
import zipfile

import pytest

from exiaor_eda_mcp import library_models as models
from exiaor_eda_mcp.store import Store


class Host:
    def __init__(self, path):
        self.store = Store(path)
        self.service = SimpleNamespace(extensions={'s': {'version': '0.1.55'}})
        self.meta = {'uuid': 'device', 'libraryUuid': 'personal', 'name': 'Display',
                     'classification': {'primaryClassificationUuid': 'group'}, 'description': 'original',
                     'association': {'symbolUuid': 'symbol', 'footprintUuid': 'footprint'},
                     'property': {'otherProperty': {'Symbol': 'symbol', 'Footprint': 'footprint', 'Name': '', 'Designator': 'J?'}}}
        self.models = {('system', 'model'): {'uuid': 'model', 'libraryUuid': 'system', 'name': 'Source'}}
        self.writes = []
        self.fail_copy = False
        self.fail_update = False
        self.drop_export = False
        self.change_geometry = False
        self.change_target_during_copy = False

    async def library_api(self, p, mode, **v):
        if mode == 'libraries':
            return {'personal_library': 'personal'}
        if mode == 'get':
            return deepcopy(self.models[(v['libraryUuid'], v['uuid'])] if v['kind'] == 'model3d' else self.meta)
        if mode == 'export':
            stream = io.BytesIO()
            attrs = deepcopy(self.meta['property']['otherProperty'])
            if self.drop_export and self.writes:
                attrs.pop('3D Model', None)
            with zipfile.ZipFile(stream, 'w') as archive:
                archive.writestr('device.json', json.dumps({'devices': {'device': {'uuid': 'device', 'attributes': attrs}}}))
                archive.writestr('SYMBOL/symbol.esym', 'changed' if self.change_geometry and self.writes else 'original-symbol')
                archive.writestr('FOOTPRINT/footprint.efoo', 'original-footprint')
            return {'kind': 'file', 'base64': base64.b64encode(stream.getvalue()).decode()}
        if mode == 'model_copy':
            self.writes.append(mode)
            self.models[('personal', 'copied')] = {'uuid': 'copied', 'libraryUuid': 'personal', 'name': v['name']}
            if self.change_target_during_copy:
                self.meta['name'] = 'user edit'
            if self.fail_copy:
                raise TimeoutError('unknown copy result')
            return {'uuid': 'copied', 'libraryUuid': 'personal'}
        if mode == 'device_update':
            assert self.meta == v['expected']
            self.writes.append(mode)
            self.meta['property']['otherProperty'].update(v['properties'])
            if self.fail_update:
                raise TimeoutError('unknown update result')
            return {'accepted': True}
        raise AssertionError(mode)


P = {'session': 's', 'library_uuid': 'personal', 'uuid': 'device', 'source': 'Manufacturer drawing and verified footprint',
     'model_ref': {'uuid': 'model', 'libraryUuid': 'system'}, 'transform': [732.282, 137.795, 0, 0, 0, 0, 0, -8.976, 0],
     'properties': {'manufacturerId': 'FH26W-57S-0.3SHW(60)', 'supplierId': 'C6040362'},
     'classification': ['exiaor-eda-mcp', 'Display'], 'model_name': 'Display_FPC_3D'}


@pytest.mark.asyncio
async def test_copy_bind_export_verify_and_no_replay(tmp_path):
    h = Host(tmp_path)
    p = await models.plan(h, P)
    assert h.writes == []
    result = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert result['state'] == 'updated'
    assert result['verification']['mesh_verified'] is False
    assert result['properties']['3D Model'] == 'copied'
    assert h.writes == ['model_copy', 'device_update']
    again = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert again['replayed'] is False and again['current_state_verified'] is False
    assert h.writes == ['model_copy', 'device_update']


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['device', 'model'])
async def test_stale_plan_rejects_before_writes(tmp_path, target):
    h = Host(tmp_path)
    p = await models.plan(h, P)
    (h.meta if target == 'device' else h.models[('system', 'model')])['name'] = 'changed'
    with pytest.raises(ValueError, match='changed since preview'):
        await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert h.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize('flag', ['fail_copy', 'fail_update', 'drop_export', 'change_geometry', 'change_target_during_copy'])
async def test_unknown_or_incorrect_effect_is_partial_and_never_replayed(tmp_path, flag):
    h = Host(tmp_path)
    p = await models.plan(h, P)
    setattr(h, flag, True)
    result = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert result['state'] == 'partial' and result['warnings']
    writes = h.writes[:]
    await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert h.writes == writes
    if flag in {'fail_copy', 'change_target_during_copy'}:
        assert h.writes == ['model_copy']


@pytest.mark.asyncio
async def test_reuse_local_model_and_properties_only(tmp_path):
    h = Host(tmp_path)
    h.models[('personal', 'model')] = {'uuid': 'model', 'libraryUuid': 'personal', 'name': 'Local'}
    p = await models.plan(h, {**P, 'model_ref': {'uuid': 'model', 'libraryUuid': 'personal'}})
    result = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert result['state'] == 'updated' and h.writes == ['device_update']
    p = await models.plan(h, {k:v for k,v in P.items() if k not in {'model_ref', 'transform', 'model_name'}})
    result = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert result['state'] == 'updated'
    assert h.meta['property']['otherProperty']['3D Model'] == 'model'


@pytest.mark.asyncio
async def test_wrong_library_and_old_runtime(tmp_path):
    h = Host(tmp_path)
    with pytest.raises(ValueError, match='personal library'):
        await models.plan(h, {**P, 'library_uuid': 'foreign'})
    h.service.extensions['s']['version'] = '0.1.52'
    with pytest.raises(ValueError, match='0.1.53'):
        await models.plan(h, P)
    assert h.writes == []


@pytest.mark.parametrize('patch', [
    {'properties': {'Symbol': 'wrong'}}, {'transform': [1, 2]}, {'transform': [1, 2, float('nan'), 0, 0, 0, 0, 0, 0]},
    {'transform': [0, 2, 0, 0, 0, 0, 0, 0, 0]}, {'transform': [True, 2, 0, 0, 0, 0, 0, 0, 0]},
    {'model_ref': {'uuid': 'm'}}, {'source': ''}, {'properties': {'supplierId': 'C\n123'}},
])
def test_reject_malformed_and_unscoped_inputs(patch):
    with pytest.raises(ValueError):
        models.validate({**P, **patch})


@pytest.mark.asyncio
async def test_tampered_plan_has_no_writes(tmp_path):
    h = Host(tmp_path)
    p = await models.plan(h, P)
    original_get = h.store.get
    def tampered(key):
        value = original_get(key)
        if key == p['plan_id']:
            value['values']['uuid'] = 'other'
        return value
    h.store.get = tampered
    with pytest.raises(ValueError, match='Invalid saved'):
        await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert not h.writes


@pytest.mark.asyncio
async def test_explicit_foreign_reference_avoids_copy(tmp_path):
    h = Host(tmp_path)
    plan = await models.plan(h, {**P, 'copy_model': False})
    assert plan['copy_model'] is False
    result = await models.apply(h, {'session': 's', 'plan_id': plan['plan_id']})
    assert result['state'] == 'updated'
    assert result['model_ref'] == P['model_ref']
    assert result['properties']['3D Model'] == 'model|system'
    assert h.meta['property']['otherProperty']['3D Model'] == 'model|system'
    assert result['properties']['3D Model Title'] == 'Source'
    assert h.writes == ['device_update']


@pytest.mark.asyncio
async def test_cross_library_reference_rejects_old_host_before_write(tmp_path):
    h = Host(tmp_path)
    h.service.extensions['s']['version'] = '0.1.54'
    with pytest.raises(ValueError, match='0.1.55'):
        await models.plan(h, {**P, 'copy_model': False})
    assert not h.writes


def cache_refresh_states():
    identity = 'a' * 32
    cache = {'name': 'UQFN-16_L2.6-W1.8-P0.40-BL', 'uuid': identity, 'source': ''}
    before = {'attributes': {'Footprint': identity, 'FootprintName': json.dumps(cache), 'Name': ''},
              'geometry': {'SYMBOL/symbol.esym': 'symbol-hash', 'FOOTPRINT/footprint.efoo': 'pad-hash'}}
    after = deepcopy(before)
    after['attributes']['FootprintName'] = json.dumps({**cache, 'name': cache['name'].lower()})
    after['attributes']['Manufacturer Part'] = 'PI4IOE5V6408ZTAEX'
    return before, after, {'Manufacturer Part': 'PI4IOE5V6408ZTAEX'}


def test_current_v4_localized_footprint_display_case_refresh_retains_raw_evidence():
    before, after, patch = cache_refresh_states()
    untouched = deepcopy((before, after, patch))
    evidence = models.verify_export_update(before, after, patch)
    assert evidence == [{'attribute': 'FootprintName', 'uuid': 'a' * 32,
                         'before_name': 'UQFN-16_L2.6-W1.8-P0.40-BL',
                         'after_name': 'uqfn-16_l2.6-w1.8-p0.40-bl'}]
    assert (before, after, patch) == untouched


@pytest.mark.parametrize('change', [
    'different_name', 'different_cache_uuid', 'foreign_source', 'unknown_cache_field',
    'malformed_cache', 'missing_cache', 'cache_object', 'different_actual_footprint',
    'changed_symbol', 'changed_pads', 'unrequested_attribute', 'missing_patch',
])
def test_display_case_refresh_does_not_hide_identity_geometry_or_other_attribute_changes(change):
    before, after, patch = cache_refresh_states()
    attrs = after['attributes']
    cache = json.loads(attrs['FootprintName'])
    if change == 'different_name': cache['name'] = 'another-package'
    elif change == 'different_cache_uuid': cache['uuid'] = 'b' * 32
    elif change == 'foreign_source': cache['source'] = 'foreign-library'
    elif change == 'unknown_cache_field': cache['new-field'] = 'unknown'
    elif change == 'malformed_cache': attrs['FootprintName'] = '{invalid'
    elif change == 'missing_cache': attrs.pop('FootprintName')
    elif change == 'cache_object': attrs['FootprintName'] = cache
    elif change == 'different_actual_footprint': attrs['Footprint'] = 'b' * 32
    elif change == 'changed_symbol': after['geometry']['SYMBOL/symbol.esym'] = 'changed'
    elif change == 'changed_pads': after['geometry']['FOOTPRINT/footprint.efoo'] = 'changed'
    elif change == 'unrequested_attribute': attrs['Name'] = 'unexpected'
    elif change == 'missing_patch': attrs.pop('Manufacturer Part')
    if change in {'different_name', 'different_cache_uuid', 'foreign_source', 'unknown_cache_field'}:
        attrs['FootprintName'] = json.dumps(cache)
    with pytest.raises(ValueError, match='outside the requested attributes'):
        models.verify_export_update(before, after, patch)


@pytest.mark.asyncio
async def test_property_update_accepts_proven_current_host_cache_refresh_without_replay(tmp_path):
    h = Host(tmp_path)
    before, _, _ = cache_refresh_states()
    h.meta['property']['otherProperty'].update(before['attributes'])
    h.meta['association']['footprintUuid'] = 'a' * 32
    native = h.library_api

    async def current_host(p, mode, **values):
        result = await native(p, mode, **values)
        if mode == 'device_update':
            attrs = h.meta['property']['otherProperty']
            cache = json.loads(attrs['FootprintName'])
            attrs['FootprintName'] = json.dumps({**cache, 'name': cache['name'].lower()})
        return result

    h.library_api = current_host
    p = await models.plan(h, P)
    result = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert result['state'] == 'updated'
    assert len(result['verification']['display_cache_refreshes']) == 1
    writes = h.writes[:]
    again = await models.apply(h, {'session': 's', 'plan_id': p['plan_id']})
    assert again['replayed'] is False and h.writes == writes
