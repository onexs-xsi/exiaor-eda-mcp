"""Native merged wires and single-page semantic capture side effects."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import schematic_live_inventory as live, schematic_semantic_layers as layers
from exiaor_eda_mcp import schematic_snapshot_jobs as jobs
from exiaor_eda_mcp.text_patch import source_records
from exiaor_eda_mcp.workflows import Workflows
from test_schematic_markers import marker_page
from test_schematic_pose import snapshot


def encode(rows):
    return '|\n'.join(json.dumps(r['header']) + '||' + json.dumps(r['properties']) for r in rows)


@pytest.mark.parametrize('case', [None, 'two_blanks', 'wrong_owner', 'wrong_marker', 'wrong_native',
                                  'no_blank', 'key_visible', 'secondary_visible', 'single', 'no_contact',
                                  'nc', 'second_name', 'null', 'other_geometry', 'two_markers'])
def test_blank_primary_requires_one_corroborated_hidden_name(case):
    page, parts, pins, wires = marker_page()
    rows = source_records(page['source'])
    label = next(r for r in rows if r['key'] == ('ATTR', 'one-net'))
    label['properties'].update(keyVisible=False, valueVisible=False)
    blank = deepcopy(label)
    blank['header']['id'] = 'blank'
    blank['properties']['value'] = ''
    wires[0]['Net'] = ''
    if case != 'single': rows.append(blank)
    if case == 'two_blanks': rows.append(dict(blank, header=dict(blank['header'], id='blank2')))
    if case == 'wrong_owner': blank['properties']['parentId'] = 'two'
    if case == 'wrong_marker': parts[-1]['Net'] = 'other'
    if case == 'wrong_native': wires[0]['Net'] = 'other'
    if case == 'no_blank': blank['properties']['value'] = 'one'
    if case == 'key_visible': label['properties']['keyVisible'] = True
    if case == 'secondary_visible': blank['properties']['valueVisible'] = True
    if case == 'no_contact': pins['m'][0]['X'] += 300
    if case == 'nc': pins['m'][0]['NoConnected'] = True
    if case == 'second_name': blank['properties']['value'] = 'other'
    if case == 'null': blank['properties']['value'] = None
    if case == 'other_geometry': wires[0]['Line'][0] += 1
    if case == 'two_markers':
        parts.append(dict(parts[-1], PrimitiveId='m2'))
        pins['m2'] = [dict(pins['m'][0], PrimitiveId='m2-1')]
    raw = encode(rows)
    args = raw, source_records(raw), parts, pins, wires
    if case not in (None, 'two_blanks'):
        with pytest.raises(ValueError):
            live.measured_names(*args)
        return
    original = deepcopy(args)
    assert live.measured_names(*args) == (2 if case else 1, {'one':'one'})
    assert args == original


def layer_example():
    from test_schematic_live_inventory import data, source
    parts, pins, wires, props, attrs = data()
    del attrs['extra']
    rows = source_records(source(props, attrs))
    field = next(r for r in rows if r['key'] == ('ATTR','net'))
    field['properties'].update(zIndex=None, x=15, y=-10, keyVisible=False, valueVisible=False)
    rows.append(dict(header=dict(type='ATTR',id='rel'), properties=dict(parentId='w', key='Relevance', value='[]',
                     x=None, y=None, rotation=None, keyVisible=None, valueVisible=None, zIndex=None)))
    pins['r'].append(dict(pins['r'][0], PrimitiveId='r-2', PinNumber='2', X=30))
    before = snapshot(encode(rows))
    field['properties']['zIndex'] = 2
    rows[-1]['properties']['zIndex'] = 0
    netlist = dict(components={'instance':dict(pinInfoMap={'1':dict(net='SDA'),'2':dict(net='SDA')})})
    return before, rows, parts, pins, wires, netlist


@pytest.mark.parametrize('fault', [None, 'renamed', 'layer', 'unpaired', 'linked', 'visible', 'pin', 'nc',
                                   'shape', 'reference', 'added', 'header', 'foreign_page', 'metadata', 'moved'])
def test_semantic_netlist_only_allows_proven_layer_initialization(fault):
    before, rows, parts, pins, wires, netlist = layer_example()
    net = next(r['properties'] for r in rows if r.get('key') == ('ATTR','net'))
    if fault == 'renamed': net['value'] = 'GND'
    if fault == 'layer': net['zIndex'] = 3
    if fault == 'unpaired': rows[-1]['properties']['zIndex'] = None
    if fault == 'linked': rows[-1]['properties']['value'] = '[1]'
    if fault == 'visible': net['valueVisible'] = True
    if fault == 'pin': netlist['components']['instance']['pinInfoMap']['2']['net'] = 'other'
    if fault == 'nc': pins['r'][0]['NoConnected'] = True
    if fault == 'shape': wires[0]['Line'][2] = 25
    if fault == 'reference': parts[0]['Designator'] = 'X1'
    if fault == 'added': rows.append(dict(header=dict(type='TEXT',id='added'),properties={}))
    if fault == 'header': rows[-1]['header']['ticket'] = 42
    if fault == 'metadata': rows[0]['properties']['uuid'] = 'other'
    if fault == 'moved': net['x'] = 123
    after = snapshot(encode(rows))
    if fault == 'foreign_page': after['document'] = dict(after['document'], id='other')
    args = before, after, parts, pins, wires, netlist
    if fault:
        with pytest.raises(ValueError):
            layers.verify(*args)
        return
    proof = layers.verify(*args)
    assert proof['attributes'] == 2 and proof['wire_pairs'] == 1 and proof['ground_links'] == 0


@pytest.mark.parametrize('case', ['ok', 'renamed', 'not_ground', 'off_wire', 'wrong_type', 'malformed'])
def test_ground_layer_requires_measured_ground_contact(case):
    before, rows, parts, pins, wires, netlist = layer_example()
    rows = source_records(before['source'])
    wires[0]['Net'] = 'GND'
    next(r['properties'] for r in rows if r['key']==('ATTR','net'))['value'] = 'GND'
    x = 40 if case == 'off_wire' else 15
    parts.append(dict(PrimitiveId='g', ComponentType='netflag', Net='GND', Name='GND', SubPartName='ground',
                      Component=dict(uuid='gg', name='Ground-GND'), Symbol=dict(uuid='ss'),
                      X=x, Y=10, Rotation=0, Mirror=False))
    pins['g'] = [dict(PrimitiveId='g-1', PinNumber='1', NoConnected=False, X=x, Y=10)]
    rows.append(dict(header=dict(type='COMPONENT',id='g'), properties=dict(x=x,y=-10,partId='ground')))
    for key, value in [('Name','GND'),('Global Net Name','GND'),('Device','gg'),('Symbol','ss')]:
        rows.append(dict(header=dict(type='ATTR',id='g-'+key), properties=dict(key=key,value=value,parentId='g')))
    rows.append(dict(header=dict(type='ATTR',id='g-rel'),properties=dict(key='Relevance',value='[]',parentId='g',
                     x=None, y=None, rotation=None, keyVisible=None, valueVisible=None,zIndex=None)))
    before = snapshot(encode(rows))
    rows[-1]['properties']['zIndex'] = 0
    if case == 'renamed': parts[-1]['Name'] = 'different'
    if case == 'not_ground': parts[-1]['Component']['name'] = 'Power'
    if case == 'wrong_type': rows[-1]['properties']['zIndex'] = False
    if case == 'malformed': rows[-1]['properties']['x'] = 0
    args = before, snapshot(encode(rows)), parts, pins, wires, netlist
    if case == 'ok':
        assert layers.verify(*args)['ground_links'] == 1
    else:
        with pytest.raises(ValueError):
            layers.verify(*args)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'unverified', 'other_page', 'flag', 'uid', 'ref', 'id'])
async def test_semantic_missing_board_device_needs_matching_native_exclusion(fault):
    page, _, parts, *_ = layer_example()
    parts[0]['AddIntoPcb'] = fault == 'flag'
    omitted = dict(excluded_from_pcb=True, document_id='page', designator='R1', primitive_id='r')
    if fault == 'other_page': omitted['document_id'] = 'other'
    if fault == 'ref': omitted['designator'] = 'other'
    if fault == 'id': omitted['primitive_id'] = 'other'
    if fault == 'unverified': omitted['excluded_from_pcb'] = False
    audit = dict(omitted_non_pcb={'other' if fault == 'uid' else 'instance':omitted})
    w = Workflows(SimpleNamespace(store=None))
    w.capture = AsyncMock(return_value=page)
    w.api = AsyncMock(return_value=parts)
    result = await w.semantic_snapshot(dict(semantic=True), netlist_reader=AsyncMock(return_value={'components':{}}),
                                       layer_audit=audit)
    assert bool(result['warnings']) == bool(fault)
    assert result['devices'][0].get('netlist_excluded_from_pcb', False) == (fault is None)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['ok', 'extra_change', 'no_proof', 'stale', 'drift'])
async def test_semantic_job_emits_latest_geometry_and_preserves_original_evidence(monkeypatch, case):
    before, rows, parts, pins, wires, netlist = layer_example()
    after = snapshot(encode(rows))
    proof = layers.verify(before, after, parts, pins, wires, netlist)
    if case == 'stale': proof['before_fingerprint'] = 'wrong'
    artifacts = {'before':before}
    def save(kind, obj):
        artifacts[kind] = deepcopy(obj)
        return kind
    store = SimpleNamespace(get=lambda k,**kw: artifacts[k], save=save)
    w = Workflows(SimpleNamespace(store=store, jobs=SimpleNamespace(checkpoint=lambda *args,**kw:None),
                                  activate_target=AsyncMock()))
    w.check_target = AsyncMock()
    third = after
    if case == 'extra_change':
        rows[-1]['properties']['value'] = '[1]'
        third = snapshot(encode(rows))
    if case == 'drift': third = before
    w.capture = AsyncMock(side_effect=[before, after, third])
    w.api = AsyncMock(return_value=deepcopy(parts))
    async def generate(w, p, *, netlist_call, observe_dispatch):
        observe_dispatch(dict(backup_ids={'page':'before'}, source_before={'page':before['fingerprint']}))
        await netlist_call(p, jobs.NATIVE_NETLIST, [])
        grants = {} if case == 'no_proof' else dict(verified_layer_defaults=proof)
        return netlist, dict(artifact_id='enet', scope=dict(netlist_verification=grants))
    monkeypatch.setattr(jobs, 'guarded_schematic_netlist', generate)
    netlist['components']['instance']['props'] = {'Designator':'R1'}
    result = await jobs.run_semantic_snapshot(w, dict(session='s', project_id='project', document_id='page',
                                                     _job_id='j', semantic=True))
    assert w.api.await_count == 2 and result['request_replayed'] is False
    if case == 'ok':
        assert result['state'] == 'captured' and result['source_effects']['state'] == 'verified_layer_defaults'
        assert result['fingerprint'] == after['fingerprint'] != before['fingerprint']
        assert artifacts['snapshot']['source'] == after['source']
        assert artifacts['snapshot']['project_netlist'] == netlist
    else:
        assert result['state'] == 'needs_review' and 'snapshot_id' not in result
