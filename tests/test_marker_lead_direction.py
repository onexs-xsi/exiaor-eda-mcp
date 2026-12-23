"""Outward pin placement and single-leaf correction in native API coordinates."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import marker_contacts, schematic_pose
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.netlabel_workflows import NetlabelWorkflows
from exiaor_eda_mcp.text_patch import source_records


BOUNDS = dict(minX=-9, maxX=9, minY=-9, maxY=9)


@pytest.mark.parametrize('rotation,x,y', [(0, 10, 0), (90, 0, 10), (180, -10, 0), (270, 0, -10), (-90, 0, -10)])
def test_leads_follow_native_outward_pin(rotation, x, y):
    pin = dict(X=x, Y=y, Rotation=rotation)
    lead = marker_contacts.outward_lead(pin, 20, BOUNDS)
    assert lead == [x, y, 3*x, 3*y]
    terminal = dict(point=[x, y], component_id='ic', pin_number='2', component_type='part', no_connect=False)
    model = dict(terms={'t':terminal}, pins={'ic':[dict(pin, PinNumber='2')]}, segments=[])
    prepared = [('SIG', 'signal', 'boundary', *lead[2:], 0, lead, 'port', 'OUT')]
    items = [dict(component_id='ic', pin_number='2')]
    assert marker_contacts.check(model, prepared, items)[0]['pin_ids'] == ['t']
    model['pins']['ic'][0]['Rotation'] += 180
    with pytest.raises(ValueError, match='direction changed'):
        marker_contacts.check(model, prepared, items)


@pytest.mark.asyncio
@pytest.mark.parametrize('rotation,bounds', [(90, BOUNDS), (45, BOUNDS), (270, None)])
async def test_invalid_direction_fails_without_writing(rotation, bounds):
    pin = dict(PinNumber='2', X=0, Y=-10, Rotation=rotation)
    host = SimpleNamespace(api=AsyncMock(side_effect=[[pin], bounds]), backup=AsyncMock())
    with pytest.raises(ValueError, match='bounds|rotation'):
        await NetlabelWorkflows.netlabel_place(host, {'placements': [
            dict(net='SIG', scope='boundary', component_id='ic', pin_number='2')]})
    host.backup.assert_not_awaited()
    assert [c.args[1] for c in host.api.await_args_list] == [
        'sch_PrimitiveComponent.getAllPinsByPrimitiveId', 'sch_Primitive.getPrimitivesBBox']


def circuit(*, point=(60, 0), direction=270, nc=False, label='', locked=False):
    rows = []
    def add(kind, ident, **props):
        header = dict(type=kind, id=ident, ticket=len(rows)+1)
        rows.append(json.dumps(header) + '||' + json.dumps(props))
    add('DOCHEAD', None, docType='SCH_PAGE', uuid='page')
    components, pins = [], {}
    for pid, y, kind in [('u', 0, 'part'), ('port', 40, 'netport')]:
        add('COMPONENT', pid, x=0, y=-y, rotation=0, isMirror=False)
        components.append(dict(PrimitiveId=pid, ComponentType=kind, X=0, Y=y, Rotation=0,
                               Mirror=False, Net='SIG' if pid == 'port' else None))
        pins[pid] = [dict(PrimitiveId=pid+'-pin', PinNumber='1', X=0, Y=y,
                          Rotation=direction if pid == 'u' else 180, PinLength=10, NoConnected=nc)]
    add('ATTR', 'name', parentId='port', key='Name', x=30, y=-40, value='SIG')
    add('WIRE', 'tail')
    add('LINE', 'edge', lineGroup='tail', startX=0, startY=-40, endX=0, endY=0, locked=locked)
    add('ATTR', 'net', parentId='tail', key='NET', value=label, keyVisible=False, x=0, y=-20)
    add('WIRE', 'dot')
    x, y = point
    add('LINE', 'fixed', lineGroup='dot', startX=x, startY=-y, endX=x, endY=-y)
    wires = [dict(PrimitiveId='tail', Line=[0, 40, 0, 0], Net=''),
             dict(PrimitiveId='dot', Line=[x, y, x, y], Net='')]
    page = parse_source('|\n'.join(rows), dict(id='page'), 'sch')
    page['fingerprint'] = content_fingerprint(page)
    return page, components, pins, wires, dict(embedded_ids=['u']), [dict(primitive_id='port', x=0, y=-40)], 'tails'


def test_inverted_marker_tail_follows_only_one_fixed_pin():
    args = circuit()
    source, geometry, wanted, _ = schematic_pose.build(*args)
    assert geometry['reversed_leads'] == [dict(marker_id='port', wire_id='tail', fixed_pin_id='u-pin',
                                               before=[0, 40], fixed=[0, 0], after=[0, -40])]
    assert geometry['wires'] == [dict(primitive_id='tail', line=[[0,-40,0,0]])]
    assert geometry['added_line_ids'] == geometry['removed_line_ids'] == []
    assert wanted['terminals'] == schematic_pose._contacts(args[0], args[2])
    old = {r['key']: r['properties'] for r in source_records(args[0]['source'])}
    new = {r['key']: r['properties'] for r in source_records(source)}
    assert old.keys() == new.keys()
    assert {k for k in old if old[k] != new[k]} == {
        ('COMPONENT','port'), ('ATTR','name'), ('ATTR','net'), ('LINE','edge')}
    assert new['ATTR','net']['y'] == 20
    assert new['ATTR','name']['y'] == new['COMPONENT','port']['y'] == 40


@pytest.mark.parametrize('options,match', [
    (dict(point=(0, -40)), 'standalone'), (dict(point=(0, -10)), 'standalone'),
    (dict(point=(0, 20)), 'standalone'), (dict(point=(0, 40)), 'standalone'),
    (dict(direction=90), 'outward'), (dict(nc=True), 'enabled'),
    (dict(label='OTHER'), 'independent'), (dict(locked=True), 'locked')])
def test_reversal_does_not_authorize_other_changes(options, match):
    with pytest.raises(ValueError, match=match):
        schematic_pose.build(*circuit(**options))


def test_unrelated_native_wire_point_requires_exact_source_geometry():
    args = circuit()
    args[3][1]['Line'] = [61, 0, 61, 0]
    with pytest.raises(ValueError, match='disagrees'):
        schematic_pose.build(*args)
