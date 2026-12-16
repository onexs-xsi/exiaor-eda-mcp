"""Synthetic V3 fragments exercising folder parsing without a running EDA."""
import hashlib
import json
import os

import pytest

from exiaor_eda_mcp import eprj3


def row(kind, identity=None, ticket=1, **data):
    header = {'type': kind, 'ticket': ticket}
    if identity is not None:
        header['id'] = identity
    return json.dumps(header) + '||' + json.dumps(data) + '|'


def head(kind='SCH_PAGE', uid='sheet', client='b'):
    return row('DOCHEAD', docType=kind, uuid=uid, client=client)


def attr(identity, parent, key, value, ticket=1):
    return row('ATTR', identity, ticket, parentId=parent, key=key, value=value)


@pytest.fixture
def project(tmp_path):
    index = tmp_path / '温度采集.eprj3'
    page = tmp_path / 'sch' / 'Main' / 'ADC.esch2'
    page.parent.mkdir(parents=True)
    profile = {
        'boards': {'b': {'uuid': 'b', 'title': 'Board'}},
        'schematics': {'s': {'name': 'Main', 'board': 'b'}},
        'sheets': {'sheet': {'title': 'ADC', 'schematic_uuid': 's'}},
        'pcbs': {'p': {'title': 'PCB', 'board': 'b'}},
        'owner': {'uuid': 'PRIVATE_OWNER'},
    }
    index.write_text(json.dumps({'format': 'folder', 'profile': profile}), encoding='utf-8-sig')
    lines = [
        head('SYMBOL', 'sym'),
        row('META', 'META', docType=2, title='Sensor'),
        row('PIN', 'pin', partId='a'),
        attr('a1', 'pin', 'Pin Number', '1'),
        attr('a2', 'pin', 'Pin Name', 'TX'),
        row('PIN', 'other', partId='b'),
        head('SYMBOL', 'border'), row('META', 'META', docType=20),
        head('SYMBOL', 'flag'), row('META', 'META', docType=18),
        head('DEVICE', 'dev'),
        row('META', 'META', title='S||A', attributes={'Value': '10K', 'Symbol': 'sym'}),
        head(), row('META', 'META', title='ADC', schematic='s'),
        row('COMPONENT', 'c', partId='a', x=10, y=20),
        attr('a1', 'c', 'Device', 'dev'),
        attr('a2', 'c', 'Designator', 'U1', 5),
        attr('a2', 'c', 'Designator', 'OLD', 3),
        attr('a3', 'c', 'Company', 'PRIVATE_COMPANY'),
        row('COMPONENT', 'c2'), attr('a4', 'c2', 'Symbol', 'border'),
        row('COMPONENT', 'c3'), attr('a5', 'c3', 'Symbol', 'flag'),
        attr('a6', 'c3', 'Name', 'VCC'),
        row('WIRE', 'w'), attr('a7', 'w', 'NET', '~TX'),
        row('LINE', 'segment', lineGroup='w', startX=10, startY=20, endX=50, endY=20),
        attr('a8', '', '_NETLABEL_', 'RX'),
        attr('a9', '', '_NETLABEL_', 'VCC'),
    ]
    page.write_text('\n'.join(lines).removesuffix('|'), encoding='utf-8')
    return index, page


def append(page, *lines):
    with page.open('a', encoding='utf-8') as stream:
        stream.write('\n' + '\n'.join(lines))


def test_inspection_is_read_only_and_filters_non_components(project):
    index, page = project
    before = {p: p.read_bytes() for p in (index, page)}
    result = eprj3.inspect_eprj3(index.parent)
    assert result == eprj3.inspect_eprj3(str(index))
    assert eprj3.resolve_project_file(index.parent) == index
    assert eprj3.read_sheet(page) == before[page]
    assert result['state'] == 'complete' and result['warnings'] == []
    assert result['project'] == index.stem
    assert result['counts'] == dict(boards=1, schematics=1, pages=1, pcbs=1, components=1,
                                    wires=1, segments=1, pins=1, net_labels=3)
    sheet, = result['pages']
    assert sheet['file'] == 'sch/Main/ADC.esch2'
    assert sheet['sha256'] == hashlib.sha256(before[page]).hexdigest()
    assert sheet['net_labels'] == ['RX', 'VCC', '~TX']
    assert sheet['wires'] == [{'id': 'w', 'net': '~TX', 'segments': 1}]
    assert sheet['components'] == [{
        'id': 'c', 'ref': 'U1', 'name': 'S||A', 'value': '10K', 'device': 'dev', 'symbol': 'sym',
        'pins': [{'id': 'pin', 'number': '1', 'name': 'TX', 'type': ''}],
    }]
    assert 'PRIVATE' not in str(result) and str(index.parent) not in str(result)
    assert before == {p: p.read_bytes() for p in before}
    assert {p for p in index.parent.rglob('*') if p.is_file()} == set(before)


def test_log_replay_and_fingerprint(project):
    index, page = project
    first = eprj3.inspect_eprj3(index)
    append(page, head(client='a'), attr('a2', 'c', 'Designator', 'U2', 5),
           attr('value', 'c', 'Value', '100K'),
           '{"type":"ATTR","id":"a7","ticket":6}|||',
           '{"type":"ATTR","id":"a8","ticket":2}||""|',
           row('DELETE_DOC', ticket=10, isDelete=False), row('DELETE_DOC', ticket=9, isDelete=True))
    result = eprj3.inspect_eprj3(index)
    assert first['fingerprint'] != result['fingerprint']
    assert result['pages'][0]['net_labels'] == ['VCC']
    component, = result['pages'][0]['components']
    assert (component['ref'], component['value']) == ('U2', '100K')
    append(page, row('DELETE_DOC', ticket=11, isDelete=True))
    with pytest.raises(ValueError, match='SCH_PAGE'):
        eprj3.inspect_eprj3(index)


def test_simulation_is_not_a_schematic_page(project):
    index, page = project
    page.with_name('sim.esch2').write_text(head('SIMULATION', 'sim'), encoding='utf-8')
    result = eprj3.inspect_eprj3(index)
    assert result['state'] == 'complete' and result['counts']['pages'] == 1


def test_missing_or_mismatched_data_is_not_complete(project):
    index, page = project
    page = page.rename(page.with_name('Other.esch2'))
    assert eprj3.inspect_eprj3(index)['state'] == 'incomplete'
    page.write_text(head() + '\n' + row('META', 'META', title='Other', schematic='s'), encoding='utf-8')
    assert eprj3.inspect_eprj3(index)['state'] == 'incomplete'
    page.unlink()
    result = eprj3.inspect_eprj3(index)
    assert result['state'] == 'incomplete' and result['pages'] == [] and result['warnings']


def test_partial_library_evidence_and_missing_segments(project):
    index, page = project
    append(page, row('COMPONENT', 'unknown'), attr('missing', 'unknown', 'Designator', 'U3'),
           row('WIRE', 'absent'))
    result = eprj3.inspect_eprj3(index)
    assert result['state'] == 'incomplete' and len(result['warnings']) == 2


@pytest.mark.parametrize('bad', [
    'no record', '{"type":"ATTR"}||{', row('COMPONENT', 'invalid', ticket=True),
    row('WIRE', ticket=2), attr('a2', 'c', 'Designator', 'conflict', 5),
    row('LINE', 'segment', ticket=4, lineGroup='missing'),
    '{"type":"ATTR","type":"COMPONENT","id":"dup"}||{}|', row('DELETE_DOC'),
    head('SCH_PAGE', 'other'), '{"type":"ATTR","id":"x"}||{"x":NaN}|',
])
def test_rejects_ambiguous_or_invalid_rows(project, bad):
    index, page = project
    append(page, bad)
    with pytest.raises(ValueError):
        eprj3.inspect_eprj3(index)


@pytest.mark.parametrize('content', [b'', b'{}', b'not JSON', b'\xff', b'{"format":"folder","profile":[]}',
                                     b'{"format":"folder","profile":{"boards":{"b":{"uuid":"c"}}}}'])
def test_rejects_invalid_index(project, content):
    index, _ = project
    index.write_bytes(content)
    with pytest.raises(ValueError):
        eprj3.inspect_eprj3(index)


def test_rejects_ambiguous_directory_and_duplicate_sheet(project):
    index, page = project
    index.with_name('other.eprj3').write_bytes(index.read_bytes())
    with pytest.raises(ValueError, match='一个 .eprj3'):
        eprj3.resolve_project_file(index.parent)
    page.with_name('duplicate.esch2').write_bytes(page.read_bytes())
    with pytest.raises(ValueError, match='重复'):
        eprj3.inspect_eprj3(index)


@pytest.mark.parametrize('name', ['', '//network/share/Project.eprj3', r'\\server\share\Project.eprj3',
                                 'null\x00.eprj3', '../wrong.eprj3', 'wrong.eprj2'])
def test_rejects_nonlocal_or_invalid_path(name):
    with pytest.raises(ValueError):
        eprj3.resolve_project_file(name)


@pytest.mark.parametrize('limit', ['_INDEX_BYTES', '_SHEET_BYTES', '_TOTAL_BYTES', '_MAX_PAGES',
                                   '_MAX_ENTRIES', '_MAX_PINS', '_MAX_OBJECTS'])
def test_enforces_budgets(project, monkeypatch, limit):
    index, _ = project
    monkeypatch.setattr(eprj3, limit, 0)
    with pytest.raises(ValueError, match='上限'):
        eprj3.inspect_eprj3(index)


def test_sheet_snapshots_reject_changed_or_invalid_inputs(project, monkeypatch):
    index, page = project
    with pytest.raises(ValueError, match='esch2'):
        eprj3.read_sheet(index)
    with pytest.raises(ValueError):
        eprj3.read_sheet(page.with_name('missing.esch2'))
    monkeypatch.setattr(os.path, 'samestat', lambda *_: False)
    with pytest.raises(ValueError, match='变更'):
        eprj3.read_sheet(page)


def test_refuses_hardlinked_input(project):
    index, page = project
    page.with_suffix('.txt').hardlink_to(page)
    with pytest.raises(ValueError, match='硬链接'):
        eprj3.inspect_eprj3(index)
    with pytest.raises(ValueError, match='硬链接'):
        eprj3.read_sheet(page)


def test_refuses_linked_ancestors_and_sheet_folders(project):
    index, page = project
    linked = page.parent.with_name('linked')
    if os.name == 'nt':
        # Creating junctions in the test fixture needs no symlink privilege.
        import _winapi
        _winapi.CreateJunction(str(page.parent), str(linked))
    else:
        linked.symlink_to(page.parent, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match='符号链接'):
            eprj3.resolve_project_file(linked / 'index.eprj3')
        with pytest.raises(ValueError, match='符号链接'):
            eprj3.inspect_eprj3(index)
    finally:
        if os.name == 'nt':
            linked.rmdir()
        else:
            linked.unlink()


def test_job_cache_always_reads_bytes_and_index_and_never_trusts_mutable_results(project, monkeypatch):
    index, page = project
    parse, calls = eprj3._page, []
    def track(*args):
        calls.append(args[1])
        return parse(*args)
    monkeypatch.setattr(eprj3, '_page', track)
    cache = eprj3.PageCache()
    first = eprj3.inspect_eprj3(index, cache=cache)
    first['pages'][0]['components'][0]['ref'] = 'tampered'
    second = eprj3.inspect_eprj3(index, cache=cache)
    assert len(calls) == 1 and second['pages'][0]['components'][0]['ref'] == 'U1'
    stat = page.stat()
    page.write_bytes(page.read_bytes().replace(b'U1', b'U2'))
    os.utime(page, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    changed = eprj3.inspect_eprj3(index, cache=cache)
    assert len(calls) == 2 and changed['fingerprint'] != first['fingerprint']
    assert changed['pages'][0]['components'][0]['ref'] == 'U2' and len(cache.pages) == 1
    index.write_bytes(index.read_bytes().replace(b'ADC', b'XXX'))
    assert eprj3.inspect_eprj3(index, cache=cache)['state'] == 'incomplete'
    assert not cache.pages


def test_cached_pages_cannot_bypass_pin_limits(project, monkeypatch):
    index, _ = project
    cache = eprj3.PageCache()
    assert eprj3.inspect_eprj3(index, cache=cache)['state'] == 'complete'
    monkeypatch.setattr(eprj3, '_MAX_PINS', 0)
    with pytest.raises(ValueError, match='pin count'):
        eprj3.inspect_eprj3(index, cache=cache)


def test_empty_indexed_sibling_preserves_editor_bindings_without_passing_review(project):
    from exiaor_eda_mcp import embedded_devices, schematic_annotations
    index, page = project
    sibling = page.with_name('第二页.esch2')
    profile = json.loads(index.read_bytes())
    profile['profile']['sheets']['new'] = dict(title='第二页', schematic_uuid='s')
    index.write_text(json.dumps(profile), encoding='utf-8')
    sibling.write_text(head(uid='new') + '\n' + row('META', 'META', title='第二页', schematic='s'), encoding='utf-8')
    cache = eprj3.PageCache()
    assert 'sheet' in embedded_devices._saved(index, 's', 'sheet', cache)['SCH_PAGE']
    assert 'new' in embedded_devices._saved(index, 's', 'new', cache)['SCH_PAGE']
    schematic_annotations._check_refs(index, 's', 'sheet', [], {'c': ('U1', 'U2')}, cache)
    report = eprj3.inspect_eprj3(index, cache=cache)
    assert report['state'] == 'incomplete' and len(report['warnings']) == 1
    assert '缺少可分析' in report['warnings'][0]
    assert eprj3.inspect_eprj3(index, allow_empty=True, cache=cache)['state'] == 'complete'
    sibling.unlink()
    with pytest.raises(ValueError, match='incomplete local project'):
        embedded_devices._saved(index, 's', 'sheet', cache)


@pytest.mark.parametrize('extra', [
    row('META', 'META', 2, title='wrong', schematic='s'),
    row('META', 'META', 2, title='ADC', schematic='unknown'),
    row('COMPONENT', 'c', partId='x'), row('WIRE', 'w'), row('BUS', 'b'),
    attr('a', 'missing', 'Designator', 'R1'), row('PORT', 'orphan'),
])
def test_editor_blank_exception_never_excuses_incomplete_or_orphaned_records(project, extra):
    index, page = project
    page.write_text('\n'.join([head(), row('META', 'META', title='ADC', schematic='s'), extra]), encoding='utf-8')
    assert eprj3.inspect_eprj3(index, allow_empty=True)['state'] == 'incomplete'


@pytest.mark.parametrize('created_first', [True, False])
def test_empty_secondary_net_labels_never_replace_the_wire_name(project, created_first):
    index, page = project
    first = attr('a7', 'w', 'NET', '~TX')
    second = attr('extra', 'w', 'NET', '')
    rows = [second, first] if created_first else [first, second]
    page.write_text(page.read_text('utf8').replace(first, '\n'.join(rows)),encoding='utf8')
    report = eprj3.inspect_eprj3(index)
    assert report['state'] == 'complete' and report['pages'][0]['wires'][0]['net'] == '~TX'
    append(page, attr('bad', 'w', 'NET', 'RX'))
    with pytest.raises(ValueError, match='冲突'):
        eprj3.inspect_eprj3(index)
