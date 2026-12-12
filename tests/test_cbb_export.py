import base64
from copy import deepcopy
import hashlib
import importlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from exiaor_eda_mcp.store import Store


def module():
    spec = importlib.util.find_spec('exiaor_eda_mcp.cbb_export')
    assert spec is not None, 'canonical independent CBB export inspection is missing'
    return importlib.import_module(spec.name)


def item():
    return {'uuid': 'cbb', 'libraryUuid': 'library', 'name': 'Module', 'boards': [
        {'name': 'board', 'schematic': {'uuid': 'schematic', 'page': [{'uuid': 'page', 'name': 'P1'}],
                                     'cbbSymbol': {'uuid': 'symbol', 'name': 'Module'}}}]}


def rows():
    return [
        ({'type': 'DOCHEAD'}, {'uuid': 'symbol', 'docType': 'SYMBOL', 'version': '1', 'updateTime': 10}),
        ({'type': 'META', 'id': 'META', 'ticket': 1}, {'title': 'Module'}),
        ({'type': 'PIN', 'id': 'pin', 'ticket': 2, 'firstTicket': 2}, {'x': 0, 'y': 0, 'number': '1'}),
        ({'type': 'DOCHEAD'}, {'uuid': 'page', 'docType': 'SCH_PAGE', 'version': '1', 'updateTime': 10}),
        ({'type': 'META', 'id': 'META', 'ticket': 1}, {'title': 'P1', 'schematic': 'schematic'}),
        ({'type': 'COMPONENT', 'id': 'c1', 'ticket': 2}, {'x': 100, 'y': 100, 'rotation': 0}),
        ({'type': 'ATTR', 'id': 'a1', 'ticket': 3}, {'parentId': 'c1', 'key': 'Value', 'value': '10k'}),
    ]


def file_value(source_rows=None, metadata=None, extra=None, year=2020):
    raw = io.BytesIO()
    members = {'project2.json': json.dumps(metadata or {'title': 'Module', 'cbb_project': True}),
               'Module.epru': '\n'.join(json.dumps(h) + '||' + (json.dumps(p) if p is not None else '') + '|'
                                       for h, p in (source_rows or rows()))}
    members.update(extra or {})
    with zipfile.ZipFile(raw, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, date_time=(year, 1, 1, 0, 0, 0))
            archive.writestr(info, data)
    data = raw.getvalue()
    return {'kind': 'file', 'name': 'Module.epro2', 'size': len(data), 'base64': base64.b64encode(data).decode()}


def inspect(value, metadata=None, **kwargs):
    return module().inspect_cbb_export(value, metadata or item(), 'page', 'page', **kwargs)


def test_native_source_digest_ignores_archive_clocks_dochead_update_time_and_replay_tickets():
    initial = inspect(file_value())
    changed = deepcopy(rows())
    for head, properties in changed:
        if head['type'] == 'DOCHEAD': properties['updateTime'] = 99999
        else:
            head['ticket'] += 100
            if 'firstTicket' in head: head['firstTicket'] += 100
    second = inspect(file_value(changed, year=2026))
    assert initial['content_fingerprint'] == second['content_fingerprint']
    assert initial['archive_sha256'] != second['archive_sha256']
    assert initial['selected_asset']['uuid'] == 'page'


@pytest.mark.parametrize('change', ['geometry', 'value', 'source', 'unknown_dochead', 'other_clock', 'binary'])
def test_semantic_or_unknown_source_fields_are_never_stripped_from_digest(change):
    source = deepcopy(rows()); extra = {}
    if change == 'geometry': source[5][1]['x'] = 200
    if change == 'value': source[6][1]['value'] = '100k'
    if change == 'source': source[4][1]['source'] = 'different-source'
    if change == 'unknown_dochead': source[3][1]['unknown'] = 'preserve'
    if change == 'other_clock': source[5][1]['updateTime'] = 123
    if change == 'binary': extra['IMAGE/bitmap.png'] = b'Changed embedded bitmap'
    assert inspect(file_value())['content_fingerprint'] != inspect(file_value(source, extra=extra))['content_fingerprint']


def test_ticket_order_is_replayed_and_conflicting_equal_tickets_are_rejected():
    initial = inspect(file_value())
    source = deepcopy(rows())
    source.insert(5, ({'type': 'COMPONENT', 'id': 'c1', 'ticket': 1}, {'x': 1, 'y': 1}))
    assert initial['content_fingerprint'] == inspect(file_value(source))['content_fingerprint']
    source[5][0]['ticket'] = 2
    with pytest.raises(ValueError, match='ticket'):
        inspect(file_value(source))


@pytest.mark.parametrize('failure', ['base64', 'size', 'name', 'scope', 'missing_asset', 'duplicate_json', 'unsafe_zip', 'missing_source', 'blank_asset'])
def test_malformed_ambiguous_or_wrong_scope_files_cannot_prove_cbb_freshness(failure):
    value = file_value()
    if failure == 'base64': value['base64'] = '%%%'
    if failure == 'size': value['size'] += 1
    if failure == 'name': value['name'] = '../Module.epro2'
    if failure == 'scope': value = file_value(metadata={'title': 'Other', 'cbb_project': True})
    if failure == 'missing_asset':
        source = deepcopy(rows()); source[3][1]['uuid'] = 'different-page'; value = file_value(source)
    if failure == 'duplicate_json': value = file_value(extra={'project2.json': '{"title":"Module","title":"Other","cbb_project":true}'})
    if failure == 'unsafe_zip': value = file_value(extra={'../escape': 'bad'})
    if failure == 'missing_source': value = file_value(extra={'Module.epru': ''})
    if failure == 'blank_asset': value = file_value(rows()[:5])
    with pytest.raises(ValueError): inspect(value)


@pytest.mark.asyncio
async def test_capture_calls_non_destructive_native_export_and_returns_only_artifact_evidence(tmp_path):
    store = Store(tmp_path); calls = []
    async def api(p, path, args=None):
        calls.append((path, args))
        if path == 'lib_Cbb.get': return item()
        assert path == 'sys_FileManager.getCbbFileByCbbUuid'
        assert args == ['cbb', 'library', {'fileType': 'epro2'}]
        return file_value()
    workflow = SimpleNamespace(api=api, store=store)
    try:
        result = await module().capture_cbb(workflow, {'cbb_uuid': 'cbb', 'library_uuid': 'library', 'asset_uuid': 'page', 'mode': 'page'})
        assert result['content_fingerprint'] and result['artifact_id']
        assert 'base64' not in json.dumps(result)
        assert Path(result['path']).is_file()
        assert hashlib.sha256(Path(result['path']).read_bytes()).hexdigest() == result['archive_sha256']
        assert [name for name, _ in calls] == ['lib_Cbb.get', 'sys_FileManager.getCbbFileByCbbUuid', 'lib_Cbb.get']
    finally:
        store.db.close()


@pytest.mark.asyncio
async def test_metadata_changed_during_capture_fails_without_artifact_delivery(tmp_path):
    store = Store(tmp_path); reads = 0
    async def api(p, path, args=None):
        nonlocal reads
        if path == 'lib_Cbb.get':
            reads += 1
            value = item()
            if reads > 1: value['name'] = 'Changed'
            return value
        return file_value()
    try:
        with pytest.raises(ValueError, match='changed'):
            await module().capture_cbb(SimpleNamespace(api=api, store=store),
                {'cbb_uuid': 'cbb', 'library_uuid': 'library', 'asset_uuid': 'page', 'mode': 'page'})
        assert not list(tmp_path.rglob('*.epro2'))
    finally:
        store.db.close()
