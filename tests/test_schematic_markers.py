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


@pytest.mark.parametrize('fault', [None, 'label', 'global', 'device', 'template', 'export', 'pin', 'net'])
def test_ground_default_requires_native_global_and_exact_template(fault):
    from copy import deepcopy
    page, parts, pins, _ = marker_page('netflag')
    records = source_records(page['source'])
    records.pop()  # No explicit Global Net Name on the native Ground-GND template.
    fields = {r['properties']['key']: r['properties'] for r in records if r['properties'].get('parentId') == 'm'}
    marker = parts[-1]
    marker.update(Name='GND', Net='GND', OtherProperty={'Global Net Name': 'GND'})
    for kind, uid in [('Symbol','b'*16), ('Component','a'*16)]:
        marker[kind] = dict(uuid=uid, name='Ground-GND', libraryUuid='library')
    row = next(r['properties'] for r in records if r['key'] == ('COMPONENT', 'm'))
    row['attrs'] = dict(DeviceName=json.dumps(dict(uuid='a'*16, name='Ground-GND', source='')))
    fields['Symbol']['value'] = 'b'*16
    fields['Device']['value'] = ''
    fields['Name']['value'] = None
    saved = deepcopy(dict(COMPONENT={'m': row}, ATTR=fields))
    if fault == 'label': fields['Name']['value'] = 'other'
    if fault == 'global': marker['OtherProperty']['Global Net Name'] = 'other'
    if fault == 'device': marker['Component']['uuid'] = 'e'*16
    if fault == 'template': marker['Symbol']['name'] = 'other'
    if fault == 'export': saved['ATTR']['Name']['value'] = 'other'
    if fault == 'pin': pins['m'][0]['NoConnected'] = True
    if fault == 'net': marker['Net'] = 'other'
    if fault:
        with pytest.raises(ValueError):
            devices.marker_pins(records, {'m': marker}, pins, exported=saved)
    else:
        assert devices.marker_pins(records, {'m': marker}, pins, exported=saved) == {'m'}


def test_marker_label_can_move_but_cannot_reassign_the_net():
    from exiaor_eda_mcp.schematic_annotations import plan
    page, parts, pins, _ = marker_page()
    change = dict(primitive_id='field-Name', parent_id='m', key='Name', x=230, y=90)
    steps, renames, _ = plan(page, parts, [change])
    assert steps[0]['after']['y'] == -90 and not renames
    for fields in [dict(value='two'), dict(valueVisible=False)]:
        with pytest.raises(ValueError, match='position only'):
            plan(page, parts, [dict(change, **fields)])


@pytest.mark.parametrize('kind', ['netflag', 'netport'])
@pytest.mark.parametrize('fault', ['off_wire', 'marked_nc', 'net', 'second', 'visible_key', None])
def test_only_measured_matching_markers_unlock_a_hidden_net(kind, fault):
    from exiaor_eda_mcp import schematic_graphics, schematic_net_display as display
    page, parts, pins, wires = marker_page(kind)
    source = page['source'].replace('"valueVisible": true', '"valueVisible": false, "keyVisible": false', 1)
    if fault == 'net':
        parts[-1]['Net'] = 'unrelated'
    if fault == 'off_wire':
        pins['m'][0]['Y'] += 1
    if fault == 'marked_nc':
        pins['m'][0]['NoConnected'] = True
    if fault == 'second':
        parts.append(dict(parts[-1], PrimitiveId='second'))
        pins['second'] = [dict(pins['m'][0], PrimitiveId='second-1')]
        source += '|\n{"type":"COMPONENT","id":"second"}||{"x":280,"y":-100}'
    if fault == 'visible_key':
        source = source.replace('"keyVisible": false', '"keyVisible": true', 1)
    ids = display.anchored(source, parts, pins, wires)
    approved = dict(PROOF, anchored_hidden_net_ids=ids)
    change = [dict(kind='text', action='create', text='Note', x=450, y=240)]
    if fault:
        assert ids == []
        with pytest.raises(ValueError, match='hidden wire'):
            schematic_graphics.build(snapshot(source), parts, approved, change)
    else:
        assert ids == ['one-net']
        rendered, _, _ = schematic_graphics.build(snapshot(source), parts, approved, change)
        assert display.hidden(source_records(source)) == display.hidden(source_records(rendered))


def test_visibility_preview_reports_saved_and_editor_values_per_matching_wire():
    from exiaor_eda_mcp import schematic_net_display as display
    page, _, _, _ = marker_page()
    label = dict(key='NET', parentId='one', value='one', valueVisible=False)
    assert display.differences(page['source'], {'ATTR': {'one-net': label}}) == [
        dict(attribute_id='one-net', wire_id='one', net='one', editor_visible=True, stored_visible=False)]
    assert not display.differences(page['source'], {'ATTR': {'one-net': dict(label, parentId='other')}})


def test_removing_wire_excludes_only_its_own_display_evidence():
    from exiaor_eda_mcp.schematic_wire_job import _retained
    page, _, _, _ = marker_page()
    source = page['source'] + '|\n{"type":"ATTR","id":"second"}||{"key":"NET","value":"","parentId":"one"}'
    proof = dict(component_digest='same', anchored_hidden_net_ids=['one-net','other'], empty_secondary_labels=1)
    operations = [dict(primitive_id='one', action='delete', net='one')]
    expected = _retained(proof, source, operations, {})
    assert expected == dict(component_digest='same', anchored_hidden_net_ids=['other'])
    assert _retained(proof, source, [], {}) == proof and proof['empty_secondary_labels'] == 1


@pytest.mark.parametrize('fault', [None, 'rename', 'key_visible', 'flag', 'wrong_net', 'unpositioned'])
def test_reveal_only_an_existing_named_network_port(fault):
    from exiaor_eda_mcp.schematic_annotations import plan
    page, parts, _, _ = marker_page('netflag' if fault == 'flag' else 'netport')
    page = snapshot(page['source'].replace('"x": 330', '"keyVisible": null, "valueVisible": null, "x": 330'))
    change = dict(primitive_id='field-Name', parent_id='m', key='Name', valueVisible=True)
    if fault == 'rename':
        change['value'] = 'other'
    if fault == 'key_visible':
        change['keyVisible'] = True
    if fault == 'wrong_net':
        parts[-1]['Net'] = 'other'
    if fault == 'unpositioned':
        page = snapshot(page['source'].replace('"x": 330', '"x": null'))
    if fault:
        with pytest.raises(ValueError, match='position only'):
            plan(page, parts, [change])
    else:
        steps, renames, _ = plan(page, parts, [change])
        assert steps[0]['fields'] == {'valueVisible': True}
        assert steps[0]['after']['value'] == 'one'
        assert not renames


def test_only_the_native_port_api_uses_boolean_defaults_during_reveal():
    from exiaor_eda_mcp.schematic_annotations import _match, _native_row, plan
    page, parts, _, _ = marker_page()
    page = snapshot(page['source'].replace('"x": 330', '"keyVisible": null, "valueVisible": null, "x": 330'))
    change = dict(primitive_id='field-Name', parent_id='m', key='Name', valueVisible=True)
    step = plan(page, parts, [change])[0][0]
    assert step['before']['keyVisible'] is step['before']['valueVisible'] is None
    assert step['after']['keyVisible'] is None and step['after']['valueVisible'] is True
    for phase in ('before', 'after'):
        attr = dict(PrimitiveType='Attribute', PrimitiveId='field-Name', ParentPrimitiveId='m',
                    Key='Name', Value='one', X=330, Y=100, KeyVisible=False, ValueVisible=phase=='after')
        row = _native_row(step, phase)
        _match(attr, step['id'], row)
        assert _native_row(dict(step, reveal_port=False), phase) is step[phase]
        for field in ('KeyVisible', 'ValueVisible'):
            with pytest.raises(ValueError):
                _match({**attr, field: not attr[field]}, step['id'], row)
