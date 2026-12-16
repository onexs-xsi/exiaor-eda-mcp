import json

import pytest

from exiaor_eda_mcp import embedded_devices as devices, schematic_pose, schematic_wires
from exiaor_eda_mcp.text_patch import source_records
from test_schematic_pose import sheet, snapshot, PROOF


def marker_page(kind='netport'):
    page, parts, pins, wires = sheet()
    fields = dict(Device='device', Symbol='symbol', Name='one')
    if kind == 'netflag':
        fields['Global Net Name'] = 'one'
    parts.append(dict(PrimitiveId='m', ComponentType=kind, Component={'uuid':'device'}, Symbol={'uuid':'symbol'},
                      X=280, Y=100, Rotation=0, Mirror=False, Net='one', Name='one', SubPartName='a'))
    pins['m'] = [dict(PrimitiveId='m-1', X=280, Y=100, PinNumber='1', PinName='OUT', pinType='OUT',
                      Rotation=180, PinLength=10, NoConnected=False)]
    records = [page['source'], '{"type":"COMPONENT","id":"m"}||{"partId":"a","x":280,"y":-100,"rotation":0,"isMirror":false}']
    for key, value in fields.items():
        props = dict(key=key, value=value, parentId='m')
        if key == 'Name':
            props.update(x=330, y=-100)
        records.append(json.dumps(dict(type='ATTR', id='field-'+key)) + '||' + json.dumps(props))
    return snapshot('|\n'.join(records)), parts, pins, wires


@pytest.mark.parametrize('kind', ['netport', 'netflag'])
def test_network_marker_pin_must_stay_on_the_wire(kind):
    page, parts, pins, wires = marker_page(kind)
    native = {c['PrimitiveId']: c for c in parts}
    assert devices.marker_pins(source_records(page['source']), native, pins) == {'m'}
    ids = schematic_wires.terminals(parts, pins)
    assert schematic_wires.contacts(page, ids)['pins']['one'] == ['a1', 'b1', 'm-1']
    with pytest.raises(ValueError, match='contact'):
        schematic_wires.build(page, parts, pins, wires, PROOF, [
            dict(action='reroute', primitive_id='one', points=[[200,100],[200,120],[360,120],[360,100]])])
    with pytest.raises(ValueError, match='rotation only'):
        schematic_pose.build(page, parts, pins, wires, PROOF, [dict(primitive_id='m', mirror=True)], 'chains')


@pytest.mark.parametrize('bad', ['type', 'anchor', 'global', 'net', 'symbol', 'direction', 'count'])
def test_marker_identity_and_electrical_direction(bad):
    page, parts, pins, _ = marker_page('netflag' if bad == 'global' else 'netport')
    records = source_records(page['source'])
    if bad == 'type':
        pins['m'][0]['NoConnected'] = True
    if bad == 'anchor':
        pins['m'][0]['Y'] += 5
    if bad == 'global':
        records[-1]['properties']['value'] = 'other'
    if bad == 'net':
        parts[-1]['Net'] = 'other'
    if bad == 'symbol':
        parts[-1]['Symbol'] = {'uuid':'other'}
    if bad == 'direction':
        pins['m'][0]['pinType'] = 'IN'
    if bad == 'count':
        pins['m'] = []
    with pytest.raises(ValueError):
        devices.marker_pins(records, {c['PrimitiveId']: c for c in parts}, pins)


def test_blank_device_requires_identical_cache_and_independent_native_library_ref():
    page, parts, pins, _ = marker_page()
    native = {row['PrimitiveId']: row for row in parts}
    records = source_records(page['source'])
    component = next(row for row in records if row['key'] == ('COMPONENT', 'm'))
    attr = next(row for row in records if row['key'] == ('ATTR', 'field-Device'))
    attr['properties']['value'] = ''
    native['m']['Component'] = dict(uuid='a'*16, name='Netport-OUT', libraryUuid='b'*32)
    with pytest.raises(ValueError):
        devices.marker_pins(records, native, pins)
    component['properties']['attrs'] = {'DeviceName': json.dumps(dict(uuid='a'*16, name='Netport-OUT', source=''))}
    devices.marker_pins(records, native, pins)
    native['m']['Component']['uuid'] = 'c'*16
    with pytest.raises(ValueError):
        devices.marker_pins(records, native, pins)


def test_marker_label_can_move_but_cannot_reassign_the_net():
    from exiaor_eda_mcp.schematic_annotations import plan
    page, parts, pins, _ = marker_page()
    change = dict(primitive_id='field-Name', parent_id='m', key='Name', x=230, y=90)
    steps, renames, _ = plan(page, parts, [change])
    assert steps[0]['after']['y'] == -90 and not renames
    for fields in [dict(value='two'), dict(valueVisible=False)]:
        with pytest.raises(ValueError, match='position only'):
            plan(page, parts, [dict(change, **fields)])
