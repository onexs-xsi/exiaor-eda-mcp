"""Single-page project-export saves with existing user wiring and no supplier number."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import embedded_devices as devices, schematic_export_reload as reload
from exiaor_eda_mcp import schematic_persistence_job as job
from exiaor_eda_mcp.circuit_workflows import _protect_existing_wires, _check_existing_records
from exiaor_eda_mcp.schematic_persistence_review import _export_review_allowed
from test_schematic_export_reload import source
from test_schematic_fonts import wiring_host


def fixture():
    data = dict(COMPONENT={'u':dict(partId='old')}, ATTR={'old':dict(parentId='u', key='Unique ID', value='keep')})
    native = []
    for i in range(3):
        pid, uid = f'j{i}', 'exiaor_eda_mcp_' + str(i)*32
        data['COMPONENT'][pid] = dict(partId='custom')
        data['ATTR'][pid] = dict(parentId=pid, key='Unique ID', value=uid, zIndex=None,
                                 x=None, y=None, rotation=None, keyVisible=None, valueVisible=None)
        native.append(dict(PrimitiveId=pid, UniqueId=uid, ComponentType='part', Component=dict(libraryUuid='personal'),
                           AddIntoBom=False, AddIntoPcb=True, SupplierId=None))
    after = deepcopy(data)
    ids = [c['PrimitiveId'] for c in native]
    for pid in ids:
        after['ATTR'][pid]['zIndex'] = 1
    return data, after, native, ids


@pytest.mark.parametrize('fault', [None, 'old', 'partial', 'uid', 'native', 'number', 'bool', 'visible', 'export',
                                   'export_old', 'missing', 'duplicate', 'foreign', 'style', 'moved'])
def test_exact_new_hidden_ids_only(fault):
    data, after, native, ids = fixture()
    page = deepcopy(data)
    field = after['ATTR']['j1']
    if fault == 'old': after['ATTR']['old']['value'] = 'new'
    if fault == 'partial': field['zIndex'] = None
    if fault == 'uid': field['value'] = native[0]['UniqueId']
    if fault == 'native': native[1]['UniqueId'] = 'different'
    if fault == 'number': field['zIndex'] = 2
    if fault == 'bool': field['zIndex'] = True
    if fault == 'visible': field['valueVisible'] = True
    if fault == 'export': page['ATTR']['j1']['zIndex'] = 1
    if fault == 'export_old': page['ATTR']['old']['value'] = 'new'
    if fault == 'missing': ids.pop()
    if fault == 'duplicate': ids.append('j1')
    if fault == 'foreign': ids.append('x')
    if fault == 'style': field['strikeout'] = False
    if fault == 'moved': after['COMPONENT']['j1']['x'] = 1
    args = source(data), source(after), page, native, ids
    original = deepcopy(args)
    if fault:
        with pytest.raises(ValueError):
            reload.verify_saved_placement(*args)
    else:
        result = reload.verify_saved_placement(*args)
        assert result['verified_placements'] == ids and len(result['attributes']) == 3
    assert args == original


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'stable', 'changed', 'oscillates', 'binding', 'late'])
async def test_save_only_rereads_complete_native_evidence(monkeypatch, fault):
    data, after, native, ids = fixture()
    prior, saved = source(data), source(after)
    reads = [prior, saved, saved, saved] if fault != 'stable' else [saved, saved]
    if fault == 'oscillates': reads[2] = prior
    capture = AsyncMock(side_effect=reads)
    expected = dict(pin_digest='original', all_parts_verified=True)
    changed = dict(expected, pin_digest='different')
    proofs = [changed, expected, expected]
    if fault == 'stable': proofs = [expected]
    if fault == 'changed': proofs[1] = changed
    if fault == 'late': proofs[2] = changed
    if fault == 'binding': proofs[0] = ValueError('binding')
    reader = AsyncMock(side_effect=proofs)
    monkeypatch.setattr(devices, 'capture', reader)
    monkeypatch.setattr(job.schematic_project_evidence, 'page', AsyncMock(return_value=data))
    w = AsyncMock()
    args = w, {}, 'group', prior, native, ids, expected, capture
    if fault in ('changed', 'late', 'binding', 'oscillates'):
        with pytest.raises(ValueError, match='binding|pin_digest|Unstable'):
            await job._read_saved_placement(*args)
        if fault == 'binding': assert reader.await_count == 1
    else:
        result, defaults = await job._read_saved_placement(*args)
        assert result == saved and defaults['verified_placements'] == ids
        assert reader.await_count == len(proofs)
    assert all(c.args[1] == 'sch_PrimitiveComponent.getAll' for c in w.api.await_args_list)


def test_review_requires_all_confirmations_before_close():
    target = dict(session='s', project_id='p', document_id='d')
    params = dict(target, verification='project_export', exclusive_editor_control=True, placement_job_id='place')
    progress = dict(stage='checking_saved_source', backup_id='b', save_acknowledged=True, placement_job_id='place',
                    placement_ids=['c'], placement_receipt_verified=True, placement_layout_review_required=True,
                    placement_uid_layers_reconciled=False, edit_backup_id='prior')
    failed = dict(target, operation='schematic.save_reopen_verify', state='failed', progress=progress, backup_id='b')
    assert _export_review_allowed(failed, params)
    for field in progress:
        assert not _export_review_allowed(dict(failed, progress={k:v for k,v in progress.items() if k!=field}), params)
    assert not _export_review_allowed(failed, dict(params, placement_job_id='wrong'))
    assert not _export_review_allowed(dict(failed, progress=dict(progress, closed=True)), params)


def test_existing_wires_protected_in_api_coordinates():
    records = [dict(type='WIRE', id='old'),
               dict(type='LINE', properties=dict(lineGroup='old', startX=10, endX=40, startY=-50, endY=-50))]
    for path in [[[10,50],[30,50]], [[20,35],[20,55]], [[40,50],[70,50]]]:
        with pytest.raises(ValueError, match='previous wire'):
            _protect_existing_wires(records, [dict(points=path)], [])
    with pytest.raises(ValueError, match='previous wire'):
        _protect_existing_wires(records, [], [dict(x=35, y=50)])
    assert _protect_existing_wires(records, [dict(points=[[10,60],[50,60]])], []) == {'old'}


def test_old_identity_and_network_preserved_during_incremental_wiring():
    data, _, _, _ = fixture()
    data['WIRE'] = {'oldwire':dict(zIndex=22)}
    after = deepcopy(data)
    after['WIRE']['newwire'] = dict(zIndex=25)
    _check_existing_records(source(data), source(after))
    changed = deepcopy(after)
    changed['ATTR']['old']['value'] = 'changed'
    with pytest.raises(ValueError, match='Existing part'):
        _check_existing_records(source(data), source(changed))
    del after['WIRE']['oldwire']
    with pytest.raises(ValueError, match='Existing part'):
        _check_existing_records(source(data), source(after))


@pytest.mark.parametrize('fault', [None, 'device', 'mixed', 'wrong_layer', 'stored', 'bom', 'pcb', 'subpart',
                                   'missing', 'wrong_uid', 'new_identity', 'duplicate', 'unrelated'])
def test_library_hidden_id_requires_its_exact_template_and_export(fault):
    data, _, native, ids = fixture()
    for part in native:
        pid = part['PrimitiveId']
        part.update(AddIntoBom=True, AddIntoPcb=True, SubPartName='custom', SupplierId='C1')
        part['Component']['uuid'] = 'a'*16
        if fault == 'mixed' and pid == 'j0':
            continue
        for key, layer, value in [('Add into BOM', -4, 'yes'), ('Convert to PCB', -3, 'yes'),
                                  ('Device', -2, 'a'*16), ('Footprint', -1, None)]:
            data['ATTR'][pid+key] = dict(parentId=pid, key=key, value=value, zIndex=layer)
    if fault == 'device': native[0]['Component']['uuid'] = 'b'*16
    if fault == 'bom': native[0]['AddIntoBom'] = False
    if fault == 'pcb': native[1]['AddIntoPcb'] = False
    if fault == 'missing': del data['ATTR']['j1Footprint']
    if fault == 'subpart': native[2]['SubPartName'] = 'different'
    if fault == 'duplicate': data['ATTR']['duplicate'] = deepcopy(data['ATTR']['j1Device'])
    saved, page = deepcopy(data), deepcopy(data)
    for pid in ids:
        saved['ATTR'][pid]['zIndex'] = 1 if fault == 'mixed' and pid == 'j0' else -5
    if fault == 'wrong_layer': saved['ATTR']['j0']['zIndex'] = -4
    if fault == 'stored': page['ATTR']['j0Device']['zIndex'] = -1
    if fault == 'new_identity': saved['ATTR']['j1']['value'] = native[0]['UniqueId']
    if fault == 'wrong_uid': native[1]['UniqueId'] = native[0]['UniqueId']
    if fault == 'unrelated': saved['ATTR']['old']['zIndex'] = -5
    args = source(data), source(saved), page, native, ids
    if fault not in (None, 'mixed'):
        with pytest.raises(ValueError):
            reload.verify_saved_placement(*args)
    else:
        proof = reload.verify_saved_placement(*args)
        assert sum(a['new_z'] == -5 for a in proof['attributes']) == (2 if fault else 3)


@pytest.mark.parametrize('fault', [None, 'unverified', 'wrong_id', 'renamed', 'visibility', 'geometry'])
def test_hidden_net_layer_requires_measured_marker_on_both_reads(fault):
    net = dict(parentId='w', key='NET', value='KEY', x=10, y=-10, zIndex=None, keyVisible=False, valueVisible=False)
    link = dict(parentId='w', key='Relevance', value='[]', zIndex=None, x=None, y=None, rotation=None,
                keyVisible=None, valueVisible=None)
    prior = dict(WIRE={'w':{}}, ATTR={'n':net, 'r':link},
                 LINE={'l':dict(lineGroup='w', startX=10, startY=-10, endX=20, endY=-10)})
    saved = deepcopy(prior)
    saved['ATTR']['n']['zIndex'] = 2
    saved['ATTR']['r']['zIndex'] = 0
    wires = [dict(PrimitiveId='w', Net='KEY', Line=[10,10,20,10])]
    anchored = [] if fault == 'unverified' else ['other'] if fault == 'wrong_id' else ['n']
    if fault == 'renamed': wires[0]['Net'] = 'other'
    if fault == 'geometry': wires[0]['Line'][2] = 25
    if fault == 'visibility': saved['ATTR']['n']['valueVisible'] = True
    args = source(prior), source(saved), prior, [], wires
    if fault:
        with pytest.raises(ValueError):
            reload.verify_saved_layers(*args, anchored=anchored)
        return
    assert len(reload.verify_saved_layers(*args, anchored=anchored)['attributes']) == 2
    reopened = deepcopy(saved)
    reopened['ATTR']['n']['zIndex'] = 1
    assert reload.verify(source(saved), source(reopened), prior, [], anchored=anchored)['objects'] == 4
    with pytest.raises(ValueError):
        reload.verify(source(saved), source(reopened), prior, [])


@pytest.mark.asyncio
@pytest.mark.parametrize('uid', ['keep-me', '', None])
async def test_existing_part_never_rewrites_identity(uid):
    w = wiring_host()
    w.store.assembly.update(spec={'parts':[dict(ref='U1', existing_id='u', pins={'1':'KEY'})]})
    async def preflight(p, spec):
        spec['parts'][0]['supplierId'] = None
    w.preflight_spec = preflight
    calls = []
    async def api(p, path, args=None):
        calls.append(path)
        if path == 'sch_PrimitiveComponent.get':
            return dict(PrimitiveId='u', Designator='U1', UniqueId=uid, X=0, Y=0, Rotation=0)
        if path == 'sch_PrimitiveComponent.getAllPinsByPrimitiveId': return [dict(PinNumber='1')]
        if path == 'sch_Primitive.getPrimitivesBBox': return dict(minX=0, maxX=10, minY=0, maxY=10)
        if path == 'sch_PrimitiveAttribute.getAll': return []
        raise AssertionError(path)
    w.api = api
    result = await w.circuit_apply({'plan_id':'plan'})
    assert result['state'] == ('parts_ready' if uid else 'partial'), result
    assert all('.get' in path for path in calls)
    w.schematic_component_fonts.assert_not_awaited()
