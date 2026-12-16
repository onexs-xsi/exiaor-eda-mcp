import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from exiaor_eda_mcp import schematic_removal as removal
from test_schematic_pose import sheet, snapshot, PROOF


def isolated(kind='part', *, change=None, extra=None):
    before, parts, pins, wires = sheet()
    parts.append(dict(PrimitiveId='c', ComponentType=kind, Designator='R1' if kind == 'part' else None,
                      UniqueId='C', X=500, Y=100, Name='NEW', Net='VDD'))
    pins['c'] = [dict(PrimitiveId='cp', PinNumber='1', NoConnected=False, X=500, Y=100, Rotation=0)]
    text = before['source']
    rows = [('COMPONENT', 'c', dict(x=500, y=-100, **(change or {}))),
            ('ATTR', 'cname', dict(parentId='c', key='Name', value='NEW'))]
    if extra:
        rows.append(('ATTR', 'dep', extra))
    for kind, key, data in rows:
        text += '|\n' + json.dumps(dict(type=kind, id=key)) + '||' + json.dumps(data)
    return snapshot(text), parts, pins, wires


@pytest.mark.parametrize('kind', ['part', 'netport', 'netflag'])
def test_only_selected_instance_and_its_own_attributes_are_removed(kind):
    page = isolated(kind)
    source, changes, wanted, target = removal.build(*page, PROOF, ['c'])
    assert target == sheet()[0]['fingerprint'] == snapshot(source)['fingerprint']
    assert changes[0]['component_type'] == kind and changes[0]['terminal_ids'] == ['cp']
    assert changes[0]['marker_net'] == (None if kind == 'part' else 'VDD')
    assert wanted == removal._model(page[1][:2], sheet()[2], sheet()[0], page[3])
    assert page[0]['fingerprint'] != target and len(page[1]) == 3


@pytest.mark.parametrize('ids', [['a'], ['a', 'c'], ['c', 'c'], ['none'], [1], [], None, ['c'] * 33])
def test_connected_or_ambiguous_requests_stop_at_preview(ids):
    with pytest.raises(ValueError):
        removal.build(*isolated(), PROOF, ids)


@pytest.mark.parametrize('change,extra', [
    ({'locked':True}, {}), ({'groupId':'one'}, {}), ({'parentId':'dep'}, {}),
    ({}, {'parentId':'cname'}), ({}, {'parentId':'cp'}), ({}, {'componentId':'c'}),
    ({}, {'parentId':'c','key':'Relevance','value':'[1]'}),
])
def test_indirect_dependencies_are_not_silently_discarded(change, extra):
    with pytest.raises(ValueError):
        removal.build(*isolated(change=change, extra=extra), PROOF, ['c'])


@pytest.mark.parametrize('incident', ['midpoint', 'coincident', 'nc', 'no_pins', 'lock', 'multiunit'])
def test_actual_pin_locations_and_unique_instance_are_required(incident):
    page, parts, pins, wires = isolated()
    pin = pins['c'][0]
    if incident == 'midpoint':
        pin['X'] = 252
    if incident == 'coincident':
        pin.update(X=200, Y=160)
        pins['a'][0]['Y'] = 160
    if incident == 'nc':
        pin['NoConnected'] = True
    if incident == 'no_pins':
        pins['c'].clear()
    if incident == 'lock':
        parts[-1]['Locked'] = True
    if incident == 'multiunit':
        parts[-1]['Designator'] = 'a'
    with pytest.raises(ValueError):
        removal.build(page, parts, pins, wires, PROOF, ['c'])


@pytest.mark.parametrize('args', [{}, {'allow_remove':1}, {'allow_remove':'true'}, {'allow_remove':False},
                                  {'allow_remove':True, 'primitive_ids':['another']}])
def test_explicit_removal_approval_with_no_overrides(args):
    with pytest.raises(ValueError, match='allow_remove'):
        removal.prepare(None, args)


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['none', 'still_present', 'attributes', 'missing'])
async def test_disk_must_contain_exact_survivors_and_no_orphans(monkeypatch, drift):
    disk = dict(COMPONENT={'a': {}, 'b': {}}, ATTR={})
    if drift == 'still_present':
        disk['COMPONENT']['c'] = {}
    if drift == 'attributes':
        disk['ATTR']['name'] = {'parentId':'c'}
    if drift == 'missing':
        disk['COMPONENT'].pop('a')
    monkeypatch.setattr(removal.embedded_devices, '_saved', lambda *args: {'SCH_PAGE': {'d': disk}})
    host = SimpleNamespace(active_index=AsyncMock(return_value='index'))
    w = SimpleNamespace(service=SimpleNamespace(cli_host=host))
    details = dict(removed=[{'primitive_id':'c'}])
    check = removal.check_disk(w, {'document_id':'d'}, 'g', sheet()[1], details)
    if drift == 'none':
        await check
        assert details['removal_on_disk_verified']
    else:
        with pytest.raises(ValueError, match='Saved component'):
            await check
        assert 'removal_on_disk_verified' not in details
