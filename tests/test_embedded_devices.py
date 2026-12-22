import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import embedded_devices as devices, eprj3
from exiaor_eda_mcp.source_handoff import _replace, _text
from exiaor_eda_mcp.text_patch import source_records


@pytest.fixture
def sheet(tmp_path):
    script = Path(__file__).resolve().parents[1] / 'examples' / 'create_demo_project.py'
    index = runpy.run_path(str(script))['create_demo_project'](tmp_path / 'sample')
    page, = eprj3.inspect_eprj3(index)['pages']
    docs = devices._saved(index, page['schematic'], page['id'])
    raw = (index.parent / page['file']).read_text(encoding='utf-8').splitlines()
    start = next(i for i, line in enumerate(raw) if '"docType":"SCH_PAGE"' in line)
    rows = source_records('\n'.join(raw[start:]))
    parts, pins = [], {}
    for c in page['components']:
        obj = docs['SCH_PAGE'][page['id']]['COMPONENT'][c['id']]
        parts.append(dict(PrimitiveId=c['id'], ComponentType='part', UniqueId=c['id'],
                          Designator=c['ref'], SubPartName=obj['partId'],
                          Component=dict(uuid=c['device'], name=c['name'], libraryUuid=''),
                          Symbol=dict(uuid=c['symbol'], name=c['name'], libraryUuid='')))
        pin, = c['pins']
        pins[c['id']] = [dict(PrimitiveId=c['id'] + '-' + pin['id'], PinNumber=pin['number'],
                              PinName=pin['name'], X=obj['x'], Y=obj['y'], NoConnected=False)]
    wire, = page['wires']
    wires = [dict(PrimitiveId=wire['id'], Net=wire['net'], Line=[200, 100, 360, 100])]
    return SimpleNamespace(index=index, page=page, docs=docs, rows=rows, parts=parts, pins=pins, wires=wires)


def verify(s):
    for row in s.rows:
        _replace(row)
    return devices.verify_bindings(s.docs, s.page['id'], _text(s.rows), s.parts, s.pins, s.wires)


def test_pending_designator_requires_both_verified_endpoints_and_expires_after_save(sheet):
    before = verify(sheet)
    c = sheet.parts[0]
    pid, old = c['PrimitiveId'], c['Designator']
    row, = [r for r in sheet.rows if r['properties'].get('parentId') == pid
            and r['properties'].get('key') == 'Designator']
    row['properties']['value'] = c['Designator'] = 'TP91'
    _replace(row)

    def pending(old, new):
        return devices.verify_bindings(sheet.docs, sheet.page['id'], _text(sheet.rows), sheet.parts,
                                       sheet.pins, sheet.wires, renames={pid: (old, new)})
    with pytest.raises(ValueError):
        verify(sheet)
    with pytest.raises(ValueError):
        pending('TP77', 'TP91')
    with pytest.raises(ValueError):
        pending(old, 'TP99')
    after = pending(old, 'TP91')
    assert before['pin_digest'] == after['pin_digest'] and before['binding_digest'] != after['binding_digest']
    sheet.docs['SCH_PAGE'][sheet.page['id']]['ATTR'][row['key'][1]]['value'] = 'TP91'
    assert verify(sheet) == after
    with pytest.raises(ValueError):
        pending(old, 'TP91')


def test_local_definition_and_independent_native_pins_identify_same_named_devices(sheet):
    proof = verify(sheet)
    assert proof['embedded_ids'] == sorted(sheet.pins)
    assert proof['pin_count'] == 2 and proof['wire_count'] == 1
    assert str(sheet.index) not in json.dumps(proof)
    sheet.parts.reverse()
    sheet.parts[0]['$handle'] = 'another object'
    assert verify(sheet) == proof
    sheet.pins[sheet.parts[0]['PrimitiveId']][0]['NoConnected'] = True
    assert verify(sheet)['pin_digest'] != proof['pin_digest']


@pytest.mark.parametrize('case', [
    'library', 'device', 'symbol', 'part', 'uid', 'binding', 'external', 'pin', 'number',
    'net', 'incomplete', 'cache', 'symbol_cache', 'empty', 'conflict', 'attribute', 'title', 'missing', 'ambiguous',
])
def test_refuse_incomplete_or_contradictory_embedded_identity(sheet, case):
    c = sheet.parts[0]
    dev = sheet.docs['DEVICE'][c['Component']['uuid']]['META']['META']
    pin = sheet.pins[c['PrimitiveId']][0]
    comp = next(r['properties'] for r in sheet.rows if r['key'] == ('COMPONENT', c['PrimitiveId']))
    attr = next(r['properties'] for r in sheet.rows if r['properties'].get('key') == 'Device')
    if case == 'library': c['Symbol']['libraryUuid'] = 'external'
    if case == 'device': c['Component']['uuid'] = 'f'*16
    if case == 'symbol': c['Symbol']['uuid'] = 'e'*16
    if case == 'part': c['SubPartName'] = 'wrong-part'
    if case == 'uid': c['UniqueId'] = sheet.parts[1]['UniqueId']
    if case == 'binding': dev['attributes']['Symbol'] = 'different'
    if case == 'external': dev['source'] = 'external'
    if case == 'pin': pin['PrimitiveId'] = 'other-pin'
    if case == 'number': pin['PinNumber'] = '2'
    if case == 'net': sheet.wires[0]['Net'] = 'other'
    if case == 'incomplete': sheet.wires.clear()
    if case == 'cache': comp['attrs']['DeviceName'] = '{"name":"Demo test point"}'
    if case == 'symbol_cache': comp['attrs']['SymbolName'] = '{"name":"Demo test point"}'
    if case == 'empty': attr['value'] = ''
    if case == 'conflict': attr['value'] = 'f'*16
    if case == 'attribute': sheet.rows.append({'key':('ATTR','extra'), 'header_text':'{"type":"ATTR","id":"extra"}', 'properties':attr})
    if case == 'title': dev['title'] = 'namesake'
    if case == 'missing': sheet.docs['DEVICE'].clear()
    if case == 'ambiguous': sheet.parts.append(c)
    with pytest.raises(ValueError):
        verify(sheet)


async def test_project_path_is_bound_across_the_independent_reads(sheet):
    lookup = AsyncMock(side_effect=[sheet.index, sheet.index.with_name('other.eprj3')])
    w = SimpleNamespace(service=SimpleNamespace(cli_host=SimpleNamespace(active_index=lookup)),
                        api_reads=AsyncMock(return_value=list(sheet.pins.values())),
                        api=AsyncMock(side_effect=[dict(parentProjectUuid='p', uuid=sheet.page['schematic'],
                                                        page=[dict(uuid=sheet.page['id'])]), sheet.wires]))
    with pytest.raises(ValueError, match='project changed'):
        await devices.capture(w, dict(project_id='p', document_id=sheet.page['id']), _text(sheet.rows), sheet.parts)


def test_saved_sheet_must_belong_to_active_schematic(sheet):
    with pytest.raises(ValueError, match='incomplete local project'):
        devices._saved(sheet.index, 'wrong', sheet.page['id'])


def new_attr(parent, identity='derived', **change):
    props = dict.fromkeys(('x', 'y', 'rotation', 'color', 'fontFamily', 'fontSize', 'fontWeight',
                           'italic', 'underline', 'align', 'keyVisible', 'valueVisible', 'fillColor'))
    props.update(parentId=parent, key='Relevance', value='[]', zIndex=0)
    props.update(change)
    return json.dumps(dict(type='ATTR', id=identity)) + '||' + json.dumps(props) + '|\n'


@pytest.mark.parametrize('change', [
    {'parentId': 'foreign'}, {'key': 'NET'}, {'value': ''}, {'value': '["external"]'},
    {'zIndex': False}, {'zIndex': 1}, {'valueVisible': True}, {'x': 10}, {'unknown': True},
])
def test_wire_materialization_rejects_unrelated_changes(sheet, change):
    from exiaor_eda_mcp.source_handoff import _wire_defaults
    source = _text(sheet.rows)
    wire = sheet.wires[0]['PrimitiveId']
    with pytest.raises(ValueError, match='extra record'):
        _wire_defaults(source, source + new_attr(wire, **change))


def test_only_one_new_empty_relevance_on_a_wire_without_one(sheet):
    from exiaor_eda_mcp.source_handoff import _wire_defaults
    source = _text(sheet.rows)
    wire = sheet.wires[0]['PrimitiveId']
    first = source + new_attr(wire)
    assert _wire_defaults(source, first) == (first, ['derived'])
    for old in (source, first):
        with pytest.raises(ValueError, match='extra record'):
            _wire_defaults(old, first + new_attr(wire, 'second'))


@pytest.mark.parametrize('failure', [None, 'pin', 'wire', 'component', 'device', 'extra', 'unknown_source'])
async def test_text_write_verifies_complete_embedded_readback_without_retry(sheet, tmp_path, failure):
    from copy import deepcopy
    from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
    from exiaor_eda_mcp.store import Store
    from exiaor_eda_mcp.text_patch import apply_text_patch

    sources = [_text(sheet.rows) + '{"type":"TEXT","id":"note"}||{"value":"before","x":2,"y":-3}|\n']
    p = dict(session='s', project_id='p', document_id=sheet.page['id'])
    document = dict(id=p['document_id'], project_id='p', type=1)
    writes = []

    async def capture(target):
        snapshot = parse_source(sources[-1], document, 'sch')
        return {**snapshot, 'fingerprint': content_fingerprint(snapshot)}

    async def api(target, path, args=None):
        if path == 'sch_PrimitiveComponent.getAll':
            return deepcopy(sheet.parts)
        if path == 'dmt_Schematic.getCurrentSchematicInfo':
            return dict(parentProjectUuid='p', uuid=sheet.page['schematic'], page=[dict(uuid=p['document_id'])])
        if path == 'sch_PrimitiveWire.getAll':
            return deepcopy(sheet.wires)
        assert path == 'sys_FileManager.setDocumentSource'
        writes.append(path)
        value = args[0]
        wire = sheet.wires[0]
        value += new_attr(wire['PrimitiveId'])
        if failure == 'wire': wire['Line'][0] += 10
        if failure == 'component': sheet.parts[0]['X'] = 10
        if failure == 'device': sheet.parts[0]['Component']['uuid'] = '0'*16
        if failure == 'pin': next(iter(sheet.pins.values()))[0]['NoConnected'] = True
        if failure == 'extra': value += new_attr(wire['PrimitiveId'], 'extra')
        if failure == 'unknown_source': value = value.replace('"DEMO_SIGNAL"', '"other"')
        sources.append(value)
        return True

    async def reads(target, calls):
        return [deepcopy(sheet.pins[args[0]]) for _, args in calls]

    store = Store(tmp_path)
    try:
        host = SimpleNamespace(capture=capture, api=api, api_reads=reads, store=store,
                               check_target=AsyncMock(return_value={'documentType':1}),
                               service=SimpleNamespace(cli_host=SimpleNamespace(
                                   active_index=AsyncMock(return_value=sheet.index))))
        result = await apply_text_patch(host, dict(**p, expected_fingerprint=(await capture(p))['fingerprint'],
                                                   updates=[dict(primitive_id='note', content='after')]))
        assert writes == ['sys_FileManager.setDocumentSource']
        assert store.get(result['backup_id'])['source'] == sources[0]
        if failure:
            assert result['state'] == 'partial' and not result['current_state_verified'] and result['error']
        else:
            assert result['state'] == 'patched' and result['current_state_verified'], result.get('error')
            assert not result['persistence_verified']
            assert result['embedded_devices'] == result['source_handoff']['embedded_devices']
            assert result['source_handoff']['empty_wire_attributes'] == ['derived']
            assert result['effective_target_fingerprint'] == result['fingerprint']
    finally:
        store.db.close()


@pytest.mark.parametrize('fault', [None, 'device', 'library', 'symbol', 'part', 'uid', 'pin'])
def test_mixed_library_parts_cannot_bypass_instance_checks(sheet, fault):
    c = sheet.parts[1]
    c['Component']['libraryUuid'] = 'library'
    c['Symbol']['libraryUuid'] = 'library'
    def evidence():
        return devices.verify_bindings(sheet.docs, sheet.page['id'], _text(sheet.rows), sheet.parts,
                                       sheet.pins, sheet.wires, track_all=True)
    expected = evidence()
    assert expected['embedded_ids'] == [sheet.parts[0]['PrimitiveId']] and expected['pin_count'] == 2
    if fault == 'device':
        c['Component']['uuid'] = 'f'*16
    elif fault == 'library':
        c['Component'].pop('libraryUuid')
    elif fault == 'symbol':
        c['Symbol']['uuid'] = 'c'*16
    elif fault == 'uid':
        c['UniqueId'] = sheet.parts[0]['UniqueId']
    elif fault == 'part':
        c['SubPartName'] = 'other-unit'
    elif fault == 'pin':
        sheet.pins[c['PrimitiveId']].clear()
    else:
        sheet.pins[c['PrimitiveId']][0]['PinNumber'] = '22'
        assert evidence()['pin_digest'] != expected['pin_digest']
        return
    with pytest.raises(ValueError):
        evidence()


def test_pending_library_part_requires_an_exact_receipt_and_saves_to_disk(sheet):
    placed = sheet.parts[0]
    key = placed['PrimitiveId']
    for f in ('Component', 'Symbol'):
        placed[f]['libraryUuid'] = 'official'
    stored = sheet.docs['SCH_PAGE'][sheet.page['id']]
    expected = verify(sheet)
    part = stored['COMPONENT'].pop(key)
    attrs = {k: v for k, v in stored['ATTR'].items() if v.get('parentId') == key}
    for aid in attrs:
        stored['ATTR'].pop(aid)

    def check(**kwargs):
        return devices.verify_bindings(sheet.docs, sheet.page['id'], _text(sheet.rows), sheet.parts,
                                       sheet.pins, sheet.wires, track_all=True, **kwargs)

    with pytest.raises(ValueError):
        check()
    with pytest.raises(ValueError):
        check(placed=[sheet.parts[1]['PrimitiveId']])
    with pytest.raises(ValueError):
        check(placed=['absent'])
    assert check(placed=[key]) == expected
    stored['ATTR'].update(attrs)
    with pytest.raises(ValueError, match='pending'):
        check(placed=[key])
    stored['COMPONENT'][key] = part
    assert check() == expected
    placed['UniqueId'] = 'unexpected'
    with pytest.raises(ValueError):
        check(placed=[key])


@pytest.mark.parametrize('fault', [None, 'folder', 'live_cache', 'export_cache', 'other_library',
                                    'subpart', 'symbol', 'ref', 'missing_field', 'duplicate'])
def test_project_export_blank_device_needs_both_caches_and_complete_identity(sheet, fault):
    from copy import deepcopy
    part = sheet.parts[0]
    pid = part['PrimitiveId']
    part['Component']['libraryUuid'] = part['Symbol']['libraryUuid'] = 'library'
    expected = verify(sheet)
    stored = sheet.docs['SCH_PAGE'][sheet.page['id']]
    live = next(r['properties'] for r in sheet.rows if r['key'] == ('COMPONENT',pid))
    saved = stored['COMPONENT'][pid]
    saved['attrs'] = deepcopy(live['attrs'])
    for r in sheet.rows:
        prop = r['properties']
        if prop.get('parentId') == pid and prop.get('key') == 'Device':
            prop['value'] = ''
            _replace(r)
    fields = {r['key']: r for r in stored['ATTR'].values() if r.get('parentId') == pid}
    fields['Device']['value'] = ''
    if fault == 'live_cache':
        live['attrs']['DeviceName'] = None
        _replace(next(r for r in sheet.rows if r['key'] == ('COMPONENT', pid)))
    if fault == 'export_cache': saved['attrs']['DeviceName'] = None
    if fault == 'other_library': part['Symbol']['libraryUuid'] = 'other'
    if fault == 'subpart': saved['partId'] = 'other'
    if fault == 'symbol': fields['Symbol']['value'] = 'other'
    if fault == 'ref': fields['Designator']['value'] = 'other'
    if fault == 'missing_field': fields['Device']['key'] = 'unknown'
    if fault == 'duplicate': stored['ATTR']['copy'] = dict(fields['Device'])

    def check():
        return devices.verify_bindings(sheet.docs, sheet.page['id'], _text(sheet.rows), sheet.parts,
                                       sheet.pins, sheet.wires, track_all=True, export=fault != 'folder')
    if fault:
        with pytest.raises(ValueError):
            check()
    else:
        assert check() == expected
        assert fields['Device']['value'] == ''


@pytest.mark.parametrize('remapped', [False, True])
def test_only_the_exact_old_library_identity_is_accepted_before_replacement_save(sheet, remapped):
    part = sheet.parts[0]
    for field in ('Component', 'Symbol'):
        part[field]['libraryUuid'] = 'official'
    key = part['PrimitiveId']
    stored = sheet.docs['SCH_PAGE'][sheet.page['id']]
    prior = devices._attributes(stored['ATTR'].values(), {key})[key]
    old = 'original' if remapped else key
    instance = stored['COMPONENT'].pop(key)
    stored['COMPONENT'][old] = dict(instance, partId='prior-unit')
    for attr in stored['ATTR'].values():
        if attr.get('parentId') == key:
            attr['parentId'] = old
            if attr['key'] == 'Device':
                attr['value'] = 'old-device'
    prior['Device'] = 'old-device'
    pairs = {key: dict(original_id=old, attributes=prior, part_id='prior-unit')}
    def check(**kwargs):
        return devices.verify_bindings(sheet.docs, sheet.page['id'], _text(sheet.rows), sheet.parts,
                                       sheet.pins, sheet.wires, track_all=True, **kwargs)
    with pytest.raises(ValueError):
        check()
    assert check(replaced=pairs)['pin_count'] == 2
    with pytest.raises(ValueError):
        check(replaced=pairs, placed=[key])
    with pytest.raises(ValueError):
        check(replaced=pairs, renames={key:('R1','R2')})
    stored['COMPONENT'][old]['partId'] = 'wrong'
    with pytest.raises(ValueError):
        check(replaced=pairs)


@pytest.mark.parametrize('edge', ['valid','missing_cache','wrong_source','wrong_name','wrong_native','wrong_disk',
                                  'embedded','duplicate','wrong_ref','wrong_part','wrong_symbol','wrong_device'])
def test_native_library_device_blank_requires_verified_cache_and_complete_disk_identity(sheet, edge):
    part = sheet.parts[0]
    for key in ('Symbol', 'Component'):
        part[key]['libraryUuid'] = '' if edge == 'embedded' else 'lib'
    pid = part['PrimitiveId']
    stored = sheet.docs['SCH_PAGE'][sheet.page['id']]
    baseline = verify(sheet)
    row = next(r['properties'] for r in sheet.rows if r['key'] == ('COMPONENT',pid))
    attrs = {r['properties']['key']: r['properties'] for r in sheet.rows if r['properties'].get('parentId') == pid}
    attrs['Device']['value'] = ''
    cache = json.loads(row['attrs']['DeviceName'])
    if edge == 'wrong_source': cache['source'] = 'other'
    if edge == 'wrong_name': cache['name'] = 'new'
    row['attrs']['DeviceName'] = json.dumps(cache)
    if edge == 'duplicate': row['attrs']['DeviceName'] = '{"uuid":"same",' + row['attrs']['DeviceName'][1:]
    if edge == 'missing_cache': row['attrs']['DeviceName'] = None
    if edge == 'wrong_native': part['Component']['uuid'] = 'f' * 16
    if edge == 'wrong_disk':
        for value in stored['ATTR'].values():
            if value.get('key') == 'Device' and value.get('parentId') == pid:
                value['value'] = ''
    if edge == 'wrong_ref': attrs['Unique ID']['value'] = 'different'
    if edge == 'wrong_part': row['partId'] = 'other'
    if edge == 'wrong_symbol': attrs['Symbol']['value'] = 'invalid'
    if edge == 'wrong_device': attrs['Device']['value'] = 'a'*16
    if edge == 'valid':
        assert verify(sheet) == baseline
    else:
        with pytest.raises(ValueError):
            verify(sheet)
