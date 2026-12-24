import copy
import json

import pytest

from exiaor_eda_mcp.pcb_native_reads import component_references, select_scoped_netlist, scoped_netlist

P = 'a' * 32
D = 'b' * 16
F = 'c' * 16


def source(extra_via=False):
    records = [
        ('COMPONENT', D, {'attrs': {'Unique ID': 'uid', 'Name': 'R'}}),
        ('ATTR', 'device', {'parentId': D, 'key': 'Device', 'value': D}),
        ('ATTR', 'footprint', {'parentId': D, 'key': 'Footprint', 'value': F}),
        ('ATTR', 'ref', {'parentId': D, 'key': 'Designator', 'value': 'R1'}),
        ('PAD_NET', json.dumps(['PAD_NET', D, '1', 'pad1'], separators=(',', ':')), {'padNet': 'GND'}),
    ]
    if extra_via:
        records.append(('PAD_NET', json.dumps(['PAD_NET', D, 'via1', 'via1']), {'padNet': 'GND'}))
    return '\n'.join(json.dumps({'type': t, 'ticket': i, 'id': ident}) + '||' + json.dumps(props)
                     for i, (t, ident, props) in enumerate(records))


def netlist(uid='uid'):
    return json.dumps({'projectId': P, 'components': {uid: {
        'props': {'Designator': 'R1', 'Device': D, 'Footprint': F},
        'pinInfoMap': {'1': {'net': 'GND'}},
    }}})


def pads():
    return {D: [{'PrimitiveId': D + 'pad1', 'ParentComponentPrimitiveId': D, 'PadNumber': '1', 'Net': 'GND'}]}


def test_reference_cache_keeps_project_scope_and_handle():
    value = {'$handle': 'native', 'Component': {'uuid': {'uuid': D, 'name': 'R0402', 'source': ''}, 'libraryUuid': P, 'name': None},
             'Model3D': {'uuid': F + '|' + P, 'libraryUuid': P}}
    before = copy.deepcopy(value)
    result = component_references(value)
    assert value == before
    assert result['Component'] == {'uuid': D, 'libraryUuid': P, 'name': 'R0402'}
    assert result['Model3D'] == {'uuid': F, 'libraryUuid': P}
    assert result['$handle'] == 'native'


@pytest.mark.parametrize('instance', ['e1', F])
def test_exact_board_local_footprint_preserves_native_identity(instance):
    row = {'PrimitiveId': instance, '$handle': 'native', 'Footprint': {'uuid': D + '_' + instance, 'libraryUuid': P, 'name': 'Module'}}
    shared = {'PrimitiveId': 'e5', 'Footprint': {'uuid': F, 'libraryUuid': 'd' * 32}}
    assert component_references(row, document_id=D, project_id=P) == row
    assert component_references([shared, row], document_id=D, project_id=P) == [shared, row]


@pytest.mark.parametrize('fault', ['document', 'project', 'library', 'instance', 'missing_instance', 'missing_scope', 'other_field', 'embedded_suffix'])
def test_board_local_reference_requires_exact_board_component_and_project(fault):
    row = {'PrimitiveId': 'e1', 'Footprint': {'uuid': D + '_e1', 'libraryUuid': P}}
    scope = {'document_id': D, 'project_id': P}
    if fault == 'document': scope['document_id'] = F
    if fault == 'project': scope['project_id'] = 'd' * 32
    if fault == 'library': row['Footprint']['libraryUuid'] = 'd' * 32
    if fault == 'instance': row['PrimitiveId'] = 'e5'
    if fault == 'missing_instance': row.pop('PrimitiveId')
    if fault == 'missing_scope': scope.clear()
    if fault == 'other_field': row['Model3D'] = row.pop('Footprint')
    if fault == 'embedded_suffix': row['Footprint']['uuid'] += '|' + P
    with pytest.raises(ValueError, match='PCB (Footprint|Model3D)'):
        component_references(row, **scope)


def test_footprint_only_component_cache_is_recognized_only_in_exact_scope():
    cache = {'name': '', 'uuid': '', 'source': '', 'isCurrent': True, 'isPureText': True}
    row = {'PrimitiveId': 'e9', 'Component': {'libraryUuid': P, 'uuid': cache},
           'Footprint': {'uuid': D + '_e9', 'libraryUuid': P}}
    value = component_references(row, document_id=D, project_id=P)
    assert value == {**row, 'Component': None}
    assert row['Component']['uuid'] == cache
    for diff in [{'isPureText': False}, {'isCurrent': 1}, {'uuid': F}, {'name': 'Unexpected'}, {'source': 'other'}]:
        other = {**row, 'Component': {'libraryUuid': P, 'uuid': {**cache, **diff}}}
        with pytest.raises(ValueError, match='Unknown PCB Component UUID cache shape'):
            component_references(other, document_id=D, project_id=P)
    with pytest.raises(ValueError, match='Unknown PCB Component UUID cache shape'):
        component_references(row)


@pytest.mark.parametrize('ref', [
    {'uuid': {'uuid': D, 'name': 'R', 'source': 'foreign'}, 'libraryUuid': P},
    {'uuid': {'uuid': D, 'name': 'R', 'source': '', 'unknown': 1}, 'libraryUuid': P},
    {'uuid': {'uuid': D, 'name': 'R', 'source': ''}, 'libraryUuid': P, 'name': 'different'},
    {'uuid': D + '|' + P, 'libraryUuid': 'd' * 32},
    {'uuid': {'uuid': D, 'name': 'R', 'source': ''}},
])
def test_ambiguous_reference_shapes_fail(ref):
    with pytest.raises(ValueError):
        component_references({'Component': ref})


@pytest.mark.parametrize('model_name', [{}, {'name': None}])
def test_batch_keeps_footprint_and_marks_an_unbound_model_absent(model_name):
    raw = {'Component': {'uuid': D, 'libraryUuid': P},
           'Footprint': {'uuid': F, 'libraryUuid': P},
           'Model3D': {'libraryUuid': P, 'uuid': None, **model_name}}
    with_model = {'Model3D': {'libraryUuid': P, 'uuid': F}}
    decoded = component_references([raw, with_model])
    assert decoded == [{**raw, 'Model3D': None}, with_model]
    assert raw['Model3D'] == {'libraryUuid': P, 'uuid': None, **model_name}


@pytest.mark.parametrize(('field', 'reference'), [
    ('Component', {'libraryUuid': P, 'uuid': None}),
    ('Footprint', {'libraryUuid': P, 'uuid': None}),
    ('Model3D', {'libraryUuid': 'invalid', 'uuid': None}),
    ('Model3D', {'libraryUuid': P, 'uuid': ''}),
    ('Model3D', {'libraryUuid': P}),
    ('Model3D', {'libraryUuid': P, 'uuid': None, 'name': 'expected model'}),
    ('Model3D', {'libraryUuid': P, 'uuid': None, 'name': ''}),
    ('Model3D', {'libraryUuid': P, 'uuid': None, 'extra': None}),
])
def test_partial_or_malformed_reference_is_not_an_absent_model(field, reference):
    with pytest.raises(ValueError):
        component_references({field: reference})


def test_empty_model_pair_needs_a_scoped_project_footprint_and_device():
    row = dict(PrimitiveId='part', Component=dict(libraryUuid=P, uuid=F),
               Footprint=dict(libraryUuid=P, uuid=D+'_part'),
               Model3D=dict(libraryUuid=F, uuid='', name=''))
    scope = dict(document_id=D, project_id=P)
    assert component_references([row], **scope)[0] == dict(row, Model3D=None)
    assert row['Model3D']['name'] == ''
    for bad in (dict(row, Component=None), dict(row, Footprint=dict(libraryUuid=P, uuid=F)),
                dict(row, Model3D=dict(libraryUuid=F, uuid='')),
                *(dict(row, Model3D=dict(row['Model3D'], **k)) for k in
                  [dict(name='expected'), dict(libraryUuid='invalid'), dict(extra=False)])):
        with pytest.raises(ValueError):
            component_references(bad, **scope)
    with pytest.raises(ValueError):
        component_references(row)


def test_complete_target_selection_is_independent_of_array_order():
    target, other = netlist(), netlist('foreign-uid')
    for value in [target, [target, other], [other, target]]:
        assert select_scoped_netlist(value, source(), P, pads()) == target
    # Thermal-via PAD_NET entries are excluded only by independent native pads.
    assert select_scoped_netlist([other, target], source(True), P, pads()) == target


def mounting_hole_fixture():
    # The host groups multiple physical pads under one logical number. Its
    # empty key groups unconnected mounting holes on this component only.
    rows = [source(extra_via=True)]
    inventory = pads()
    for suffix, number, net in [('pad2', '1', 'GND'), ('hole1', '', ''), ('hole2', '', '')]:
        ident = json.dumps(['PAD_NET', D, number, suffix])
        rows.append(json.dumps({'type': 'PAD_NET', 'id': ident}) + '||' + json.dumps({'padNet': net}))
        inventory[D].append(dict(PrimitiveType='ComponentPad', ParentComponentPrimitiveId=D,
                                 PrimitiveId=D + suffix, PadNumber=number, Net=net, Layer=12,
                                 Metallization=bool(number), Hole=['ROUND', 50]))
    value = json.loads(netlist())
    value['components']['uid']['pinInfoMap'][''] = dict(number='', name='', net='', pinClass='',
                                                       pinDifferentialPairClass='')
    return rows, inventory, value


@pytest.mark.asyncio
@pytest.mark.parametrize('args', [[], ['JLCEDA']])
async def test_netlist_verifies_each_hole_and_keeps_the_native_blank_placeholder(args):
    rows, inventory, value = mounting_hole_fixture()
    text = json.dumps(value, indent=2)
    calls = []

    async def invoke(path, params):
        calls.append(path)
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            return dict(uuid=D, parentProjectUuid=P, documentType=3)
        if path == 'sys_FileManager.getDocumentSource':
            return '\n'.join(rows)
        if path == 'pcb_PrimitiveComponent.getAllPinsByPrimitiveId':
            assert params == [D]
            return inventory[D]
        assert path == 'pcb_Net.getNetlist' and params == args
        return [netlist(), text]

    assert await scoped_netlist(invoke, dict(document_id=D, project_id=P), args) == text
    assert calls.count('pcb_Net.getNetlist') == 1
    with pytest.raises(ValueError, match='not unique'):
        select_scoped_netlist([text, text], '\n'.join(rows), P, inventory)
    with pytest.raises(ValueError, match='independent native pad'):
        select_scoped_netlist(text, '\n'.join(rows), P)


@pytest.mark.parametrize('change', [
    dict(Metallization=True), dict(Metallization=0), dict(Net='GND'), dict(Net=None),
    dict(Layer=1), dict(Hole=None), dict(Hole=['ROUND', False]), dict(Hole=['ROUND', 0]),
    dict(Hole=['ROUND', float('nan')]), dict(Hole=['SLOT', 50, 80]), dict(PrimitiveType='Via'),
    dict(PadNumber=None), dict(PadNumber=' '), dict(ParentComponentPrimitiveId=F),
    dict(PrimitiveId=D), dict(PrimitiveId=F+'hole2'), dict(PrimitiveId=D+'hole1'),
    dict(PrimitiveId=D+'pad1'),
])
def test_blank_pad_number_is_not_a_general_ownership_exemption(change):
    rows, inventory, value = mounting_hole_fixture()
    inventory[D][-1].update(change)
    with pytest.raises(ValueError):
        select_scoped_netlist(json.dumps(value), '\n'.join(rows), P, inventory)


@pytest.mark.parametrize('failure', [
    'missing_source', 'missing_native', 'duplicate_source', 'source_net', 'alias', 'pin_number',
    'placeholder_net', 'missing_placeholder', 'bad_placeholder', 'conflicting_repeat', 'only_holes',
])
def test_mounting_holes_cannot_hide_missing_or_conflicting_electrical_evidence(failure):
    rows, inventory, value = mounting_hole_fixture()
    pins = value['components']['uid']['pinInfoMap']
    if failure == 'missing_source': rows.pop()
    if failure == 'missing_native': inventory[D].pop()
    if failure == 'duplicate_source': rows.append(rows[-1])
    if failure == 'source_net': rows[-1] = rows[-1].replace('"padNet": ""', '"padNet": "GND"')
    if failure == 'alias': rows.append(rows[-1].replace('hole2', 'unobserved'))
    if failure == 'pin_number': pins['']['number'] = '2'
    if failure == 'placeholder_net': pins['']['net'] = 'GND'
    if failure == 'missing_placeholder': del pins['']
    if failure == 'bad_placeholder': pins[''] = None
    if failure == 'conflicting_repeat':
        rows[1] = rows[1].replace('GND', '3V3')
        inventory[D][1]['Net'] = '3V3'
    if failure == 'only_holes':
        rows = [source().rsplit('\n', 1)[0], *rows[2:]]
        inventory[D] = inventory[D][2:]
        del pins['1']
    with pytest.raises(ValueError):
        select_scoped_netlist(json.dumps(value), '\n'.join(rows), P, inventory)


@pytest.mark.parametrize('change', ['uid', 'project', 'footprint', 'net', 'extra-pin', 'duplicate'])
def test_scope_mismatch_is_never_selected(change):
    value = json.loads(netlist())
    if change == 'uid': value['components']['other'] = value['components'].pop('uid')
    if change == 'project': value['projectId'] = 'foreign'
    if change == 'footprint': value['components']['uid']['props']['Footprint'] = 'foreign'
    if change == 'net': value['components']['uid']['pinInfoMap']['1']['net'] = '3V3'
    if change == 'extra-pin': value['components']['uid']['pinInfoMap']['2'] = {'net': 'GND'}
    candidate = json.dumps(value)
    if change == 'duplicate': candidate = [candidate, candidate]
    with pytest.raises(ValueError, match='not unique'):
        select_scoped_netlist(candidate, source(), P, pads())


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['', 'target', 'source', 'pads'])
async def test_guarded_native_read_no_mutations_or_retries(drift):
    calls = []; source_reads = 0; target_reads = 0
    async def invoke(path, args):
        nonlocal source_reads, target_reads
        calls.append(path)
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            target_reads += 1
            return {'uuid': 'other' if drift == 'target' and target_reads > 1 else D, 'parentProjectUuid': P}
        if path == 'sys_FileManager.getDocumentSource':
            source_reads += 1
            return source().replace('GND', '3V3') if drift == 'source' and source_reads > 1 else source()
        if path == 'pcb_PrimitiveComponent.getAllPinsByPrimitiveId':
            result = pads()[D]
            if drift == 'pads': result[0]['Net'] = '3V3'
            return result
        assert path == 'pcb_Net.getNetlist'
        return [netlist('other'), netlist()]
    if drift:
        with pytest.raises(ValueError): await scoped_netlist(invoke, {'document_id': D, 'project_id': P}, ['JLCEDA'])
    else:
        assert await scoped_netlist(invoke, {'document_id': D, 'project_id': P}, ['JLCEDA']) == netlist()
    assert calls.count('pcb_Net.getNetlist') == 1


@pytest.mark.asyncio
async def test_public_api_dispatch_uses_scoped_adapter(tmp_path, monkeypatch):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    from exiaor_eda_mcp import catalog
    service = Service(Settings(tmp_path, 18768, 'fixture'))
    service.extensions['host'] = {'document': {'id': D, 'project_id': P, 'type': 3}}
    monkeypatch.setattr(catalog, 'allowed', lambda path: True)
    calls = []
    async def invoke(session, action, parameters, **kwargs):
        path = parameters['path']; calls.append(path)
        if path == 'dmt_SelectControl.getCurrentDocumentInfo': return {'uuid': D, 'parentProjectUuid': P}
        if path == 'sys_FileManager.getDocumentSource': return source()
        if path == 'pcb_PrimitiveComponent.getAllPinsByPrimitiveId': return pads()[D]
        if path == 'pcb_Net.getNetlist': return [netlist('other'), netlist()]
        return {'Component': {'uuid': {'uuid': D, 'name': 'R', 'source': ''}, 'name': None, 'libraryUuid': P}}
    service.call = invoke
    try:
        assert await service._dispatch('api.call', {'session': 'host', 'document_id': D, 'path': 'pcb_Net.getNetlist', 'args': ['JLCEDA']}) == netlist()
        for method in ['get', 'create']:
            value = await service._dispatch('api.call', {'session': 'host', 'document_id': D, 'path': 'pcb_PrimitiveComponent.' + method, 'args': [], 'allow_write': True})
            assert value['Component']['uuid'] == D
            assert value['Component']['libraryUuid'] == P
        assert calls.count('pcb_Net.getNetlist') == 1
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_public_pcb_component_calls_carry_the_exact_board_scope(tmp_path, monkeypatch):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    from exiaor_eda_mcp import catalog

    service = Service(Settings(tmp_path, 18768, 'fixture'))
    service.extensions['host'] = {'document': {'id': D, 'project_id': P, 'type': 3}}
    monkeypatch.setattr(catalog, 'allowed', lambda path: True)
    local = {'PrimitiveId': 'e1', 'Footprint': {'uuid': D + '_e1', 'libraryUuid': P}}
    observed = []

    async def invoke(session, action, parameters, **kwargs):
        observed.append((parameters['path'], parameters['document_id']))
        assert session == 'host' and action == 'api.call'
        return [local] if parameters['path'].endswith('getAll') else local

    service.call = invoke
    try:
        base = {'session': 'host', 'document_id': D}
        assert await service._dispatch('api.call', {**base, 'path': 'pcb_PrimitiveComponent.get', 'args': ['e1']}) == local
        assert await service._dispatch('api.call', {**base, 'document_id': '', 'path': 'pcb_PrimitiveComponent.getAll'}) == [local]
        assert await service._dispatch('api.call', {**base, 'path': 'pcb_PrimitiveComponent.modify', 'args': ['e1', {}], 'allow_write': True}) == local
        assert observed == [('pcb_PrimitiveComponent.get', D), ('pcb_PrimitiveComponent.getAll', D), ('pcb_PrimitiveComponent.modify', D)]
        with pytest.raises(ValueError, match='Invalid PCB Footprint UUID'):
            await service._dispatch('api.call', {**base, 'document_id': F, 'path': 'pcb_PrimitiveComponent.get', 'args': ['e1']})
    finally:
        service.store.db.close()
