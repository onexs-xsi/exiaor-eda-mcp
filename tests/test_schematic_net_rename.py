import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import schematic_wire_job, schematic_wires
from exiaor_eda_mcp.schematic_reopen import component_digest
from test_schematic_pose import sheet, snapshot, PROOF

RENAME = dict(action='rename', primitive_id='one', net='one', new_net='scl_main', terminal_ids=['b1', 'a1'])


def anchor(kind='netport', net='one', *, y=100, lock=False, global_value=None):
    page, parts, pins, wires = sheet()
    fields = {'Name': net}
    if kind == 'netflag':
        fields['Global Net Name'] = global_value or net
    source = page['source']
    for t, key, body in [('COMPONENT', 'c', dict(x=280, y=-y, locked=lock)),
                         *[('ATTR', 'c'+field, dict(parentId='c', key=field, value=value))
                           for field, value in fields.items()]]:
        source += '|\n' + json.dumps(dict(type=t, id=key)) + '||' + json.dumps(body)
    parts.append(dict(ComponentType=kind, PrimitiveId='c', Name=net, Net=net, X=280, Y=y,
                      OtherProperty={'Global Net Name':net} if kind == 'netflag' else {}))
    pins['c'] = [dict(PrimitiveId='m', PinNumber='1', X=280, Y=y, Rotation=0, NoConnected=False)]
    return snapshot(source), parts, pins, wires


def test_rename_keeps_native_group_lines_terminals_and_styles():
    page = sheet()
    source, ops, wanted, target = schematic_wires.build(*page, PROOF, [RENAME])
    parsed = snapshot(source)
    assert target == parsed['fingerprint'] != page[0]['fingerprint']
    assert ops[0]['terminal_ids'] == ['a1', 'b1'] and ops[0]['new_net'] == 'SCL_MAIN'
    assert wanted['connectivity_changed'] and wanted['component_digest'] == component_digest(page[1])
    wire, untouched = page[0]['wire']
    assert parsed['line'] == page[0]['line']
    assert parsed['wire'] == [dict(wire, attributes={'NET':'SCL_MAIN'}), untouched]


@pytest.mark.parametrize('kind', ['netport', 'netflag'])
def test_rename_updates_only_matched_network_anchors(kind):
    page = anchor(kind)
    source, ops, wanted, _ = schematic_wires.build(*page, PROOF, [
        dict(RENAME, terminal_ids=['b1', 'm', 'a1'])])
    assert ops[0]['marker_ids'] == wanted['marker_ids'] == ['c']
    assert page[1][-1]['Name'] == 'one'
    assert wanted['component_digest'] != component_digest(page[1])
    attrs = {r['id']:r['properties']['value'] for r in snapshot(source)['attr']}
    assert attrs['one-net'] == attrs['cName'] == 'SCL_MAIN' and attrs['two-net'] == 'two'
    if kind == 'netflag':
        assert attrs['cGlobal Net Name'] == 'SCL_MAIN'


@pytest.mark.parametrize('edit', [
    {'new_net':'two'}, {'new_net':'ONE'}, {'new_net':' bad'}, {'new_net':''}, {'net':'bad'},
    {'net':''}, {'primitive_id':'two'}, {'terminal_ids':['a1']}, {'terminal_ids':['a1','a1']},
    {'points':[[0,0],[1,0]]}, {'action':'connect'}, {'action':'delete'}, {'action':'reroute'},
])
def test_no_unreviewed_merge_stale_name_or_fields(edit):
    with pytest.raises(ValueError):
        schematic_wires.build(*sheet(), PROOF, [dict(RENAME, **edit)])


@pytest.mark.parametrize('options', [
    dict(net='two'), dict(lock=True), dict(kind='netflag', global_value='other'),
    dict(net='SCL_MAIN'), dict(y=125),
])
def test_ambiguous_marker_or_foreign_name_refused(options):
    ids = RENAME['terminal_ids'] + ([] if options.get('y') else ['m'])
    with pytest.raises(ValueError):
        schematic_wires.build(*anchor(**options), PROOF, [dict(RENAME, terminal_ids=ids)])


def test_all_wire_groups_of_the_same_net_must_participate():
    before, parts, pins, wires = sheet()
    wires[1]['Net'] = 'one'
    page = snapshot(before['source'].replace('"value": "two"', '"value": "one"'))
    other = dict(RENAME, primitive_id='two', terminal_ids=['a2', 'b2'])
    for changes in ([RENAME], [RENAME, RENAME], [RENAME, dict(other, new_net='x')]):
        with pytest.raises(ValueError):
            schematic_wires.build(page, parts, pins, wires, PROOF, changes)
    source, ops, _, _ = schematic_wires.build(page, parts, pins, wires, PROOF, [RENAME, other])
    assert len(ops) == 2 and source.count('SCL_MAIN') == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['none', 'wrong', 'absent', 'duplicate', 'missing_wire'])
async def test_independent_disk_proof_for_wire_and_global_marker(monkeypatch, fault):
    attrs = {'w':dict(key='NET', parentId='one', value='X'), 'n':dict(key='Name', parentId='f', value='X'),
             'g':dict(key='Global Net Name', parentId='f', value='X')}
    page = {'COMPONENT':{'f':{}}, 'WIRE':{'one':{}}, 'ATTR':attrs}
    details = dict(renamed_marker_ids=['f'], wire_edits=[dict(action='rename', primitive_id='one', new_net='X')])
    if fault == 'wrong':
        attrs['g']['value'] = 'Y'
    if fault == 'absent':
        del attrs['w']
    if fault == 'duplicate':
        attrs['second'] = attrs['g']
    if fault == 'missing_wire':
        page['WIRE'].clear()
    monkeypatch.setattr(schematic_wire_job.embedded_devices, '_saved', lambda *args: {'SCH_PAGE':{'d':page}})
    host = SimpleNamespace(active_index=AsyncMock(return_value='index'))
    w = SimpleNamespace(service=SimpleNamespace(cli_host=host))
    check = schematic_wire_job.check_disk(w, {'document_id':'d'}, 'g',
                                          [dict(PrimitiveId='f', Net='X', ComponentType='netflag')], details)
    if fault == 'none':
        await check
        assert details['network_names_on_disk_verified']
    else:
        with pytest.raises(ValueError, match='disk'):
            await check


def test_empty_secondary_label_is_kept_but_does_not_hide_or_rename_the_wire():
    page, parts, pins, wires = sheet()
    extra = '{"type":"ATTR","id":"spare"}||{"parentId":"one","key":"NET","value":"","valueVisible":true}'
    before = snapshot(page['source'] + '|\n' + extra)
    assert before['wire'][0]['attributes']['NET'] == 'one'
    source, _, _, _ = schematic_wires.build(before, parts, pins, wires, PROOF, [RENAME])
    assert extra in source and snapshot(source)['wire'][0]['attributes']['NET'] == 'SCL_MAIN'
    conflicting = snapshot(before['source'].replace('"value":""', '"value":"conflict"'))
    with pytest.raises(ValueError, match='exactly one'):
        schematic_wires.build(conflicting, parts, pins, wires, PROOF, [RENAME])
