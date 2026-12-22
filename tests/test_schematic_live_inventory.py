import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import schematic_live_inventory as live
from exiaor_eda_mcp import schematic_wires, schematic_removal, schematic_pose
from test_schematic_pose import sheet, snapshot, MOVE, PROOF

DEVICE = 'a'*16
SYMBOL = 'b'*16


def data():
    parts = [
        dict(PrimitiveId='r', ComponentType='part', Designator='R1', UniqueId='instance',
             Component=dict(uuid=DEVICE), Symbol=dict(uuid=SYMBOL),
             X=10, Y=10, Rotation=0, Mirror=False, SubPartName='resistor'),
        dict(PrimitiveId='f', ComponentType='sheet', Component=dict(libraryUuid='lib', name='Sheet-Symbol_A3', uuid='c'*16),
             Symbol=dict(uuid='d'*16), X=0, Y=0, Rotation=0, Mirror=False, SubPartName='frame')]
    pins = {'r':[dict(PrimitiveId='r-1', PinNumber='1', X=10, Y=10, Rotation=0, NoConnected=False)], 'f':[]}
    wires = [dict(PrimitiveId='w', Net='SDA', Line=[10,10,30,10])]
    props = dict(r=dict(x=10, y=-10, partId='resistor'),
                 f=dict(x=0, y=0, partId='frame', attrs=dict(DeviceName=json.dumps(
                        dict(uuid='c'*16, name='Sheet-Symbol_A3', source='')))))
    attrs = dict(d=('r','Device', DEVICE), s=('r','Symbol', SYMBOL), u=('r','Unique ID','instance'),
                 n=('r','Designator','R1'), b=('f','Device','c'*16), x=('f','Symbol','d'*16),
                 net=('w','NET','SDA'), extra=('w','NET',''))
    return parts, pins, wires, props, attrs


def source(props, attrs):
    rows = [('DOCHEAD',None,dict(docType='SCH_PAGE',uuid='page'))]
    rows.extend(('COMPONENT', key, body) for key, body in props.items())
    rows.extend(('ATTR', key, dict(parentId=owner,key=field,value=value)) for key,(owner,field,value) in attrs.items())
    rows.extend([('WIRE','w',{}),('LINE','line',dict(lineGroup='w', startX=10,startY=-10,endX=30,endY=-10))])
    return '|\n'.join(json.dumps(dict(id=k,type=t)) + '||' + json.dumps(v) for t,k,v in rows)


@pytest.mark.parametrize('fault', [None, 'doc','uid','pose','frame','pin','unknown_pin','missing_pin','device',
                                   'nc','empty','conflict','absent','stray','type','frame_cache','part_id'])
def test_native_sheet_and_all_contact_identities(fault):
    parts, pins, wires, props, attrs = data()
    if fault == 'uid': attrs['u'] = ('r','Unique ID','wrong')
    if fault == 'pose': props['r']['x'] = 30
    if fault == 'frame': pins['f'] = pins['r']
    if fault == 'pin': pins['r'][0]['PrimitiveId'] = 'q-1'
    if fault == 'unknown_pin': pins['unknown'] = []
    if fault == 'missing_pin': pins.pop('r')
    if fault == 'device': attrs['d'] = ('r','Device','')
    if fault == 'nc': pins['r'][0]['NoConnected'] = 1
    if fault == 'empty': attrs.pop('net')
    if fault == 'conflict': attrs['extra'] = ('w','NET','SCL')
    if fault == 'absent': wires.clear()
    if fault == 'stray': attrs['extra'] = ('u','NET','SDA')
    if fault == 'type': parts[0]['ComponentType'] = 'unknown'
    if fault == 'frame_cache': props['f']['attrs']['DeviceName'] = None
    if fault == 'part_id': parts[0]['SubPartName'] = 'other'
    args = (source(props,attrs), 'other' if fault == 'doc' else 'page',parts,pins,wires)
    if fault is None:
        result = live.verify(*args)
        assert result == dict(frame_ids=['f'], empty_secondary_labels=1, pin_count=1, wire_count=1)
        terms = schematic_wires.terminals(parts,pins)
        assert list(terms) == ['r-1']
        assert schematic_wires.contacts(snapshot(args[0]),terms)['pins'] == {'w':['r-1']}
        with pytest.raises(ValueError, match='frame'):
            schematic_removal.build(snapshot(args[0]),parts,pins,wires, dict(embedded_ids=[]),['f'])
    else:
        with pytest.raises(ValueError):
            live.verify(*args)


@pytest.mark.asyncio
@pytest.mark.parametrize('folder', [False, True, None, 0, 'yes'])
async def test_read_only_path_is_selected_by_editor_and_never_falls_back(monkeypatch, folder):
    parts, pins, wires, props, attrs = data()
    state = dict(ok=True,value={'isFolder':folder})
    reader = AsyncMock(side_effect=ValueError('Identity mismatch on disk'))
    monkeypatch.setattr(live.embedded_devices,'measure',reader)
    w = SimpleNamespace(api=AsyncMock(side_effect=[state,wires]),api_reads=AsyncMock(return_value=list(pins.values())))
    call = live.measure(w,dict(document_id='page', project_id='p'),source(props,attrs),parts)
    if folder is False:
        proof, result, native = await call
        assert proof['disk_identity_verified'] is False and pins == result and native == wires
        reader.assert_not_awaited()
    elif folder is True:
        with pytest.raises(ValueError, match='mismatch on disk'):
            await call
        w.api_reads.assert_not_awaited()
    else:
        with pytest.raises(ValueError, match='storage'):
            await call
        reader.assert_not_awaited()


def test_frame_is_an_invariant_during_a_pose_change():
    page, components, pins, wires = sheet()
    items, _, _, props, attrs = data()
    frame = items[1]
    frame['PrimitiveId'] = 'frame'
    props['f'].pop('attrs')
    raw = page['source'] + '|\n' + json.dumps(dict(type='COMPONENT', id='frame')) + '||' + json.dumps(props['f'])
    components.append(frame)
    pins['frame'] = []
    proof = dict(PROOF, frame_ids=['frame'])
    updated, *_ = schematic_pose.build(snapshot(raw), components, pins, wires, proof, [MOVE], 'chains')
    assert next(row for row in snapshot(updated)['component'] if row['id']=='frame')['properties'] == props['f']
    with pytest.raises(ValueError):
        schematic_pose.build(snapshot(raw), components, pins, wires, proof, [dict(MOVE, primitive_id='frame')], 'chains')
    with pytest.raises(ValueError):
        schematic_pose.build(snapshot(raw), components, pins, wires, PROOF, [MOVE], 'chains')


def test_standalone_point_wire_requires_independent_geometry_and_stays_read_only():
    parts, pins, wires, props, attrs = data()
    page = snapshot(source(props, attrs).replace('"endX": 30', '"endX": 10'))
    terms = schematic_wires.terminals(parts, pins)
    assert schematic_wires.contacts(page, terms, allow_points=True)['pins'] == {'w': ['r-1']}
    with pytest.raises(ValueError, match='disagrees'):
        schematic_pose._wire_model(page, wires, allow_points=True)
    wires[0]['Line'][2] = 10
    assert schematic_pose._wire_model(page, wires, allow_points=True)
    with pytest.raises(ValueError, match='nonzero'):
        schematic_wires.contacts(page, terms)
    with pytest.raises(ValueError, match='nonzero'):
        schematic_pose._wire_model(page, wires)


@pytest.mark.asyncio
async def test_marker_model_preserves_point_owner_and_native_geometry():
    from exiaor_eda_mcp import marker_contacts
    from exiaor_eda_mcp.text_patch import source_records
    parts, pins, wires, props, attrs = data()
    raw = source(props, attrs).replace('"endX": 30', '"endX": 10')
    host = SimpleNamespace(api=AsyncMock(return_value=wires), api_reads=AsyncMock(return_value=list(pins.values())))
    with pytest.raises(ValueError, match='disagrees'):
        await marker_contacts.read(host, {}, raw, source_records(raw), parts)
    wires[0]['Line'][2] = 10
    result = await marker_contacts.read(host, {}, raw, source_records(raw), parts)
    point, = result['segments']
    assert point['shape'].geom_type == 'Point' and point['wire'] == 'w'
