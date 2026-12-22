"""Document workflows against a stateful official-API boundary, with real storage."""
import base64
from copy import deepcopy
import hashlib
import importlib
import json
import io
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from exiaor_eda_mcp.schematic_documents import _native_title_fields


def test_native_title_value_patch_preserves_explicit_visibility():
    original = {'titleBlockData': {'@Title': {'showTitle': False, 'showValue': True, 'value': 'old'}}}
    fields = {'@Title': {'value': 'new'}}
    assert _native_title_fields(fields, original) == {'@Title': {'value': 'new', 'showTitle': False, 'showValue': True}}
    assert fields == {'@Title': {'value': 'new'}}
    with pytest.raises(ValueError, match='baseline'):
        _native_title_fields(fields, {'titleBlockData': {'@Title': {'value': 'old'}}})

from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


TARGET = {'session': 'host', 'project_id': 'project', 'schematic_id': 'sch', 'document_id': 'page'}
PDF = b'%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n'


def documents():
    # Delay the import so the first red run reports missing behavior per case.
    spec = importlib.util.find_spec('exiaor_eda_mcp.schematic_documents')
    assert spec is not None, 'schematic document workflows have not been implemented'
    return importlib.import_module(spec.name)


def page(identifier='page', name='P1'):
    return {'uuid': identifier, 'name': name.lower(), 'parentSchematicUuid': 'sch',
            'showTitleBlock': True, 'titleBlockData': {
                '@Page Name': {'showTitle': True, 'showValue': True, 'value': name},
                '@Title': {'showTitle': True, 'showValue': True, 'value': 'Original'}}}


class Host:
    def __init__(self, directory):
        self.settings = SimpleNamespace(directory=directory)
        self.store = Store(directory)
        self.extensions = {'host': {'version': '0.1.125', 'document': {'id': 'page', 'project_id': 'project'}}}
        self.boards = [{'name': 'board', 'schematic': {'uuid': 'sch', 'parentProjectUuid': 'project',
                                                     'page': [page()]}}]
        self.active = 'page'
        self.sources = {'page': 'R1'}
        self.calls = []
        self.file = self.file_payload('drawing.pdf', PDF)
        self.after_export = None
        self.mutation_outcome = 'success'
        self.cancel_on_project_check = False
        self.cancelled = False
        self.detail_read_lag = 0
        self.parts = {}
        self.foreign_tabs = []

    def components(self):
        return self.parts.get(self.active, [{'ComponentType': 'part', 'PrimitiveId': 'c1',
                                            'Designator': self.sources[self.active], 'UniqueId': 'uid-' + self.active,
                                            'AddIntoBom': True, 'AddIntoPcb': True}])

    def native_tabs(self):
        return [{'tabId': doc + '@project', 'data': {'doctype': 1, 'pid': 'project',
                 'data-schematic-uuid': 'sch', 'data-model-sheet-uuid': doc}} for doc in self.sources
                if doc != 'other'] + self.foreign_tabs

    @staticmethod
    def file_payload(name, raw):
        return {'kind': 'file', 'name': name, 'mime': '', 'size': len(raw),
                'base64': base64.b64encode(raw).decode()}

    async def activate_target(self, session, project, document, **kwargs):
        assert session == 'host' and project == 'project' and document in self.sources
        self.active = document
        self.extensions[session]['document'] = {'id': document, 'project_id': project}

    async def call(self, session, action, p):
        assert session == 'host'
        if action == 'documents.list':
            tabs = self.native_tabs()
            return {'tabs': [{'tab_id': t['tabId'], 'split_screen_id': 'split', 'type': t['data']['doctype'],
                             'document_id': t['data']['data-model-sheet-uuid'], 'project_id': t['data']['pid'],
                             'unsaved': t.get('isUnSaved')} for t in tabs],
                    'current': {'tab_id': self.active + '@project', 'type': 1, 'id': self.active,
                                'project_id': 'project'}, 'warnings': []}
        assert action == 'api.call'
        path, args = p['path'], p.get('args', [])
        self.calls.append((path, deepcopy(args)))
        assert not p.get('document_id') or p['document_id'] == self.active
        if path == 'dmt_EditorControl.getTabsBySplitScreenId':
            assert args == ['split']
            assert p['result_projection'] == 'editor-tab-identity-v1'
            return {'projection':'editor-tab-identity-v1','tabs':deepcopy(self.native_tabs())}
        if path == 'dmt_Project.getCurrentProjectInfo':
            self.cancelled = self.cancel_on_project_check
            return {'uuid': 'project', 'schematic': [deepcopy(b['schematic']) for b in self.boards]}
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            return {'uuid': self.active, 'parentProjectUuid': 'project', 'documentType': 1,
                    'tabId': self.active + '@project'}
        if path == 'dmt_Board.getAllBoardsInfo':
            return deepcopy(self.boards)
        if path in ('dmt_Schematic.getSchematicInfo', 'dmt_Schematic.getCurrentSchematicInfo'):
            value = deepcopy(self.boards[0]['schematic'])
            if self.detail_read_lag:
                self.detail_read_lag -= 1
                value['page'] = [v for v in value['page'] if v['uuid'] != 'copy']
            return value
        if path == 'dmt_Schematic.getAllSchematicsInfo':
            return [deepcopy(b['schematic']) for b in self.boards]
        if path == 'sys_FileManager.getDocumentSource':
            return '\n'.join(json.dumps(row) for row in [
                {'type': 'DOCHEAD', 'uuid': self.active, 'docType': 1},
                *[{'type': 'COMPONENT', 'id': part['PrimitiveId'], 'designator': part.get('Designator')}
                  for part in self.components()],
                *[{'type': 'ATTR', 'parentId': part['PrimitiveId'], 'key': key, 'value': value}
                  for part in self.components() for key, value in part.get('source_attributes', {}).items()]])
        if path == 'sch_PrimitiveComponent.getAll':
            return deepcopy(self.components())
        if path == 'sch_PrimitiveComponent.getAllPrimitiveId':
            assert args == [None, False]
            return [part['PrimitiveId'] for part in self.components()]
        if path == 'sch_PrimitiveComponent.get':
            assert isinstance(args[0], list)
            return [deepcopy(part) for part in self.components() if part['PrimitiveId'] in args[0]]
        if path.startswith('sch_ManufactureData.get'):
            if self.after_export:
                self.after_export(self)
            return deepcopy(self.file)
        if path == 'dmt_Schematic.copySchematicPage':
            assert args == ['page', 'sch']
            self.boards[0]['schematic']['page'].append(page('copy', 'P1 Copy'))
            self.sources['copy'] = self.sources['page']
            if self.mutation_outcome == 'blank_copy':
                self.sources['copy'] = 'Unrelated copied source'
            if self.mutation_outcome == 'delayed':
                self.detail_read_lag = 1
            await self.activate_target('host', 'project', 'copy')
            if self.mutation_outcome == 'timeout':
                raise TimeoutError('write outcome unknown')
            return 'copy'
        if path == 'dmt_Schematic.modifySchematicPageName':
            assert args[0] == 'page'
            self.boards[0]['schematic']['page'][0]['titleBlockData']['@Page Name']['value'] = args[1]
            self.boards[0]['schematic']['page'][0]['name'] = args[1].lower()
            if self.mutation_outcome == 'collateral':
                self.boards[0]['name'] = 'unexpected board rename'
            if self.mutation_outcome == 'timeout':
                raise TimeoutError('write outcome unknown')
            if self.mutation_outcome == 'source':
                self.sources['page'] = 'silently changed component'
            return True
        if path == 'dmt_Schematic.modifySchematicPageTitleBlock':
            assert self.active == 'page'
            target = self.boards[0]['schematic']['page'][0]
            if args[0] != {'$undefined': True}:
                target['showTitleBlock'] = args[0]
            if self.mutation_outcome != 'ignored':
                for key, patch in args[1].items():
                    target['titleBlockData'][key].update(patch)
            return True
        raise AssertionError(path)


@pytest.fixture
def host(tmp_path):
    value = Host(tmp_path)
    yield value
    value.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', [False, True])
async def test_opt_in_netlist_verifies_other_opened_schematic_before_delivering(host, drift):
    host.sources['other'] = 'LCD1'
    host.boards.append({'name': 'aux', 'schematic': {'uuid': 'other-sch', 'parentProjectUuid': 'project',
                        'page': [page('other', 'LCD')]}})
    host.foreign_tabs = [{'tabId': 'other@project', 'data': {'doctype': 1, 'pid': 'project',
                         'data-schematic-uuid': 'other-sch', 'data-model-sheet-uuid': 'other'}}]
    host.file = host.file_payload('netlist.enet', native_netlist())
    if drift:
        host.after_export = lambda h: h.sources.update(other='changed')
    parameters = {**TARGET, 'artifact_type': 'netlist', 'scope': 'schematic', 'format': 'JLCEDA',
                  'allow_project_save_all': True}
    if drift:
        with pytest.raises(ValueError, match='source drift'):
            await documents().export_schematic(Workflows(host), parameters)
    else:
        result = await documents().export_schematic(Workflows(host), parameters)
        proof = result['scope']['netlist_verification']['project_save_all']
        assert proof['verified'] and proof['save_scope_document_ids'] == ['other', 'page']
        assert set(proof['backup_ids']) == {'other', 'page'}


@pytest.mark.asyncio
async def test_pdf_file_is_saved_with_source_and_scope_evidence_without_base64(host):
    host.file['export_scope'] = {'requested': 'Current Schematic Page', 'effective': 'Current Page',
                                 'host_compatibility': '3.2.149'}
    result = await documents().export_schematic(Workflows(host), {
        **TARGET, 'artifact_type': 'pdf', 'scope': 'page', 'format': 'pdf', 'file_name': 'drawing.pdf'})
    assert result['state'] == 'exported'
    assert result['current_state_verified'] is True
    assert Path(result['path']).read_bytes() == PDF
    assert result['sha256'] == hashlib.sha256(PDF).hexdigest()
    assert result['bytes'] == len(PDF)
    assert result['source_before'] == result['source_after']
    assert result['scope']['document_ids'] == ['page']
    assert result['scope']['host']['effective'] == 'Current Page'
    assert 'base64' not in json.dumps(result)
    calls = [args for path, args in host.calls if path == 'sch_ManufactureData.getExportDocumentFile']
    assert calls[0][1] == 'PDF' and calls[0][3] == 'Current Schematic Page'


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['base64', 'empty', 'size', 'name', 'format', 'scope', 'source'])
async def test_invalid_or_changed_exports_never_become_delivered_files(host, failure):
    if failure == 'base64': host.file['base64'] = '%%%'
    if failure == 'empty': host.file = host.file_payload('drawing.pdf', b'')
    if failure == 'size': host.file['size'] += 1
    if failure == 'name': host.file['name'] = '../escaped.pdf'
    if failure == 'format': host.file = host.file_payload('drawing.pdf', b'<html>error</html>')
    if failure == 'scope': host.file['export_scope'] = {'requested': 'All Schematic', 'effective': 'All Schematic'}
    if failure == 'source': host.after_export = lambda h: h.sources.update(page='R2')
    with pytest.raises(ValueError):
        await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'pdf', 'scope': 'page', 'format': 'pdf'})
    assert not list(host.settings.directory.rglob('*.pdf'))


@pytest.mark.asyncio
async def test_stale_expected_export_fingerprint_refuses_before_export(host):
    with pytest.raises(ValueError, match='fingerprint|changed|stale'):
        await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': 'pdf', 'scope': 'page', 'format': 'pdf', 'expected_fingerprint': 'old'})
    assert not any(path.startswith('sch_ManufactureData') for path, _ in host.calls)


@pytest.mark.asyncio
async def test_entire_schematic_export_checks_every_page_and_restores_reference_page(host):
    host.boards[0]['schematic']['page'].append(page('second', 'P2'))
    host.sources['second'] = 'R2'
    result = await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'pdf', 'scope': 'schematic', 'format': 'pdf'})
    assert result['scope']['document_ids'] == ['page', 'second']
    assert set(result['source_before']['pages']) == {'page', 'second'}
    assert host.active == 'page'
    assert result['source_before'] == result['source_after']


@pytest.mark.asyncio
@pytest.mark.parametrize('artifact_type,format', [('bom', 'csv'), ('netlist', 'JLCEDA')])
async def test_manufacturing_exports_enforce_page_scope_and_native_component_coverage(host, artifact_type, format):
    with pytest.raises(ValueError, match='scope|schematic'):
        await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': artifact_type, 'scope': 'page', 'format': format})
    host.boards.append({'name': 'other', 'schematic': {'uuid': 'other', 'parentProjectUuid': 'project', 'page': [page('other')]}})
    if artifact_type == 'netlist':
        host.file = host.file_payload('netlist.enet', native_netlist())
        result = await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': artifact_type, 'scope': 'schematic', 'format': format})
        assert result['scope']['netlist_verification']['component_identities_match'] is True
    else:
        host.file = host.file_payload('bom.csv', 'Designator\tQuantity\tValue\r\nR1\t1\t10k\r\n'.encode('utf-16'))
        result = await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': artifact_type, 'scope': 'schematic', 'format': format})
        assert result['scope']['bom_verification']['designators_match'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('artifact_type,format,name,data', [
    ('bom', 'csv', 'bom.csv', b'Designator,Quantity,Value\r\nR1,1,10k\r\n'),
    ('netlist', 'JLCEDA', 'netlist.enet', b'{"version":"2.0.0","projectId":"project","components":{"uid-page":{"props":{"Unique ID":"uid-page","Designator":"R1"},"pinInfoMap":{}}}}'),
    ('svg', 'svg', 'drawing.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0L1 1"/></svg>'),
    ('png', 'png', 'drawing.png', base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')),
])
async def test_supported_export_formats_have_verified_local_files(host, artifact_type, format, name, data):
    host.file = host.file_payload(name, data)
    result = await documents().export_schematic(Workflows(host), {
        **TARGET, 'artifact_type': artifact_type, 'scope': 'schematic' if artifact_type in ('bom', 'netlist') else 'page', 'format': format})
    assert result['format'] == format and Path(result['path']).read_bytes() == data


@pytest.mark.parametrize('text', [
    'Designator,Quantity\nR9,1\n',
    'Designator,Quantity\nR1,2\n',
    'Designator,Quantity\nR1,1\nR1,1\n',
])
def test_bom_scope_rejects_extra_parts_wrong_quantities_and_duplicates(text):
    with pytest.raises(ValueError):
        documents()._verify_bom_scope(text.encode('utf-8'), 'csv', {'R1': 'uid'})


def test_native_utf16_grouped_bom_scope_counts_physical_parts():
    raw = 'Designator\tQuantity\tValue\r\nR1,R2\t2\t10k\r\n'.encode('utf-16')
    result = documents()._verify_bom_scope(raw, 'csv', {'R1': 'uid1', 'R2': 'uid2'})
    assert result == {'included_components': 2, 'exported_rows': 1, 'designators_match': True}


@pytest.mark.asyncio
@pytest.mark.parametrize('action,patch,state', [
    ('copy', {}, 'copied'), ('rename', {'name': 'Signal Inputs'}, 'renamed'),
    ('title_block', {'show_title_block': False, 'title_block_data': {'@Title': {'value': 'Revision B'}}}, 'updated'),
])
async def test_page_management_backs_up_and_verifies_only_requested_mutation(host, action, patch, state):
    result = await documents().manage_page(Workflows(host), {**TARGET, 'action': action, **patch})
    assert result['state'] == state
    assert result['current_state_verified'] is True
    assert result['before_metadata_id'] and result['after_metadata_id'] and result['backup_id']
    assert host.store.get(result['before_metadata_id']) != host.store.get(result['after_metadata_id'])
    writes = [path for path, _ in host.calls if path.startswith('dmt_Schematic.') and not path.split('.')[-1].startswith('get')]
    assert len(writes) == 1
    if action == 'copy':
        assert result['created_document_id'] == 'copy'
        assert result['copy_content_verified'] is True and result['copied_source_fingerprint']
        assert host.extensions['host']['force_activation']


@pytest.mark.asyncio
@pytest.mark.parametrize('action,outcome,patch', [
    ('copy', 'timeout', {}), ('rename', 'timeout', {'name': 'Renamed'}),
    ('copy', 'blank_copy', {}),
    ('rename', 'collateral', {'name': 'Renamed'}),
    ('rename', 'source', {'name': 'Renamed'}),
    ('title_block', 'ignored', {'title_block_data': {'@Title': {'value': 'New'}}}),
])
async def test_uncertain_or_collateral_page_changes_are_partial_and_never_replayed(host, monkeypatch, action, outcome, patch):
    async def no_delay(_): pass
    module = documents()
    monkeypatch.setattr(module.asyncio, 'sleep', no_delay)
    host.mutation_outcome = outcome
    result = await module.manage_page(Workflows(host), {**TARGET, 'action': action, **patch})
    assert result['state'] == 'partial' and result['error']
    assert result['current_state_verified'] is False
    assert len([path for path, _ in host.calls if path.startswith('dmt_Schematic.') and not path.split('.')[-1].startswith('get')]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('patch', [
    {'action': 'rename', 'name': 'P1'},
    {'action': 'title_block', 'title_block_data': {'@Unknown': {'value': 'ignored'}}},
    {'action': 'rename', 'name': 'New', 'expected_fingerprint': 'stale'},
    {'action': 'copy', 'schematic_id': 'wrong'},
])
async def test_invalid_page_change_cannot_reach_a_write(host, patch):
    try:
        result = await documents().manage_page(Workflows(host), {**TARGET, **patch})
        assert result['state'] == 'no_change'
    except ValueError:
        pass
    assert not any(path.startswith('dmt_Schematic.') and not path.split('.')[-1].startswith('get') for path, _ in host.calls)


@pytest.mark.asyncio
async def test_title_only_update_omits_optional_visibility_instead_of_sending_null(host):
    result = await documents().manage_page(Workflows(host), {
        **TARGET, 'action': 'title_block', 'title_block_data': {'@Title': {'value': 'New title'}}})
    assert result['state'] == 'updated'
    assert host.boards[0]['schematic']['page'][0]['showTitleBlock'] is True
    assert [args for path, args in host.calls if path.endswith('modifySchematicPageTitleBlock')][0][0] == {'$undefined': True}


@pytest.mark.asyncio
async def test_page_export_does_not_include_or_require_sibling_sources(host):
    host.boards[0]['schematic']['page'].append(page('second', 'P2'))
    host.sources['second'] = 'R2'
    result = await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'pdf', 'scope': 'page', 'format': 'pdf'})
    assert set(result['source_before']['pages']) == {'page'}
    assert result['scope']['document_ids'] == ['page']


@pytest.mark.asyncio
async def test_whole_schematic_export_detects_change_on_nonreference_page(host):
    host.boards[0]['schematic']['page'].append(page('second', 'P2'))
    host.sources['second'] = 'R2'
    host.after_export = lambda h: h.sources.update(second='R3')
    with pytest.raises(ValueError, match='source changed'):
        await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'pdf', 'scope': 'schematic', 'format': 'pdf'})
    assert host.active == 'page' and not list(host.settings.directory.rglob('*.pdf'))


@pytest.mark.asyncio
async def test_page_scope_rejects_archive_containing_other_pages(host):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as stream:
        stream.writestr('P1.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        stream.writestr('P2.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
    host.file = host.file_payload('pages.zip', archive.getvalue())
    with pytest.raises(ValueError, match='format'):
        await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'svg', 'scope': 'page', 'format': 'svg'})


@pytest.mark.asyncio
async def test_schematic_svg_requests_separate_sheets_and_checks_archive_page_count(host):
    host.boards[0]['schematic']['page'].append(page('second', 'P2'))
    host.sources['second'] = 'R2'
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as stream:
        stream.writestr('P1.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        stream.writestr('P2.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
    host.file = host.file_payload('pages.zip', archive.getvalue())
    result = await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'svg', 'scope': 'schematic', 'format': 'svg'})
    assert result['container'] == 'zip'
    args = [args for path, args in host.calls if path.endswith('getExportDocumentFile')][0]
    assert args[4] == {'range': 'All', 'outputMethod': 'Separated sheet'}


@pytest.mark.asyncio
async def test_bom_xlsx_checks_required_workbook_parts(host):
    from openpyxl import Workbook
    archive = io.BytesIO()
    book = Workbook()
    book.active.append(['Designator', 'Quantity', 'Value'])
    book.active.append(['R1', 1, '10k'])
    book.save(archive)
    book.close()
    host.file = host.file_payload('bom.xlsx', archive.getvalue())
    result = await documents().export_schematic(Workflows(host), {**TARGET, 'artifact_type': 'bom', 'scope': 'schematic', 'format': 'xlsx'})
    assert Path(result['path']).read_bytes() == archive.getvalue()


@pytest.mark.asyncio
async def test_page_write_checks_job_cancellation_after_project_preflight(host):
    host.cancel_on_project_check = True
    def checkpoint(_):
        if host.cancelled:
            raise RuntimeError('job cancelled')
    host.jobs = SimpleNamespace(checkpoint=checkpoint)
    result = await documents().manage_page(Workflows(host), {**TARGET, 'action': 'rename', 'name': 'Renamed', '_job_id': 'job'})
    assert result['current_state_verified'] is False
    assert not any(path.endswith('modifySchematicPageName') for path, _ in host.calls)


@pytest.mark.asyncio
async def test_source_changed_during_backup_refuses_page_write(host):
    workflow = Workflows(host)
    backup = workflow.backup
    async def concurrent_edit(p):
        result = await backup(p)
        host.sources['page'] = 'R9'
        return result
    workflow.backup = concurrent_edit
    result = await documents().manage_page(workflow, {**TARGET, 'action': 'rename', 'name': 'Renamed'})
    assert result['state'] == 'failed' and result['current_state_verified'] is False
    assert not any(path.endswith('modifySchematicPageName') for path, _ in host.calls)


@pytest.mark.asyncio
async def test_copy_polls_through_transient_board_detail_metadata_disagreement(host, monkeypatch):
    async def no_delay(_): pass
    library = documents()
    monkeypatch.setattr(library.asyncio, 'sleep', no_delay)
    host.mutation_outcome = 'delayed'
    result = await library.manage_page(Workflows(host), {**TARGET, 'action': 'copy'})
    assert result['state'] == 'copied' and result['current_state_verified'] is True
    assert sum(path.endswith('copySchematicPage') for path, _ in host.calls) == 1



def native_netlist(components=None, **patch):
    return json.dumps({'version': '2.0.0', 'projectId': 'project', 'components': components if components is not None else {
        'uid-page': {'props': {'Unique ID': 'uid-page', 'Designator': 'R1'}, 'pinInfoMap': {
            '1': {'name': 'A', 'number': '1', 'net': 'SIGNAL', 'pinClass': '',
                  'pinDifferentialPairClass': '', 'props': {}}}}}, **patch}).encode()


def with_non_pcb_part(host):
    part = dict(ComponentType='part', PrimitiveId='cap', UniqueId='uid-cap', Designator='C3',
                AddIntoPcb=False, AddIntoBom=False,
                source_attributes={'Designator': 'C3', 'Unique ID': 'uid-cap', 'Convert to PCB': 'no'})
    host.parts['page'] = [*host.components(), part]
    host.boards.append({'schematic': {'uuid': 'other', 'parentProjectUuid': 'project', 'page': [page('other')]}})
    return part


@pytest.mark.asyncio
async def test_netlist_accepts_and_audits_exact_non_pcb_omission(host):
    with_non_pcb_part(host)
    host.file = host.file_payload('selected.enet', native_netlist())
    result = await documents().export_schematic(Workflows(host), {
        **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    proof = result['scope']['netlist_verification']
    assert proof['included_components'] == 1 and set(proof['components']) == {'uid-page'}
    assert proof['omitted_non_pcb']['uid-cap']['designator'] == 'C3'


@pytest.mark.asyncio
@pytest.mark.parametrize('defect', ['bom_only', 'source_absent', 'source_yes', 'uid', 'extra', 'partial'])
async def test_netlist_refuses_unproven_or_partial_non_pcb_omissions(host, defect):
    part = with_non_pcb_part(host)
    data = json.loads(native_netlist())['components']
    if defect == 'bom_only': part['AddIntoPcb'] = True
    if defect == 'source_absent': part['source_attributes'].pop('Convert to PCB')
    if defect == 'source_yes': part['source_attributes']['Convert to PCB'] = 'yes'
    if defect == 'uid': part['source_attributes']['Unique ID'] = 'wrong'
    if defect == 'extra': data['foreign'] = deepcopy(data['uid-page'])
    if defect == 'partial':
        host.parts['page'][0].update(AddIntoPcb=False, source_attributes={'Convert to PCB': 'no'})
    host.file = host.file_payload('selected.enet', native_netlist(data))
    with pytest.raises(ValueError, match='component'):
        await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    assert not list(host.settings.directory.rglob('*.enet'))


@pytest.mark.asyncio
async def test_placement_uses_complete_inventory_without_manufacturing_or_tab_changes(host):
    from test_component_placement_flags import descriptor, setup
    from unittest.mock import AsyncMock
    with_non_pcb_part(host)
    host.activate_target = AsyncMock(side_effect=AssertionError('Single-page placement cannot switch tabs'))
    reader = Workflows(host)
    workflow, native = setup({})
    workflow.placement_inventory = reader.placement_inventory
    workflow.backup = reader.backup
    target = {key: value for key, value in TARGET.items() if key != 'schematic_id'}
    with pytest.raises(ValueError, match='already used'):
        await workflow.component_place({**target, 'components': [descriptor(designator='c3')]})
    assert not native.instances
    batch = [descriptor(designator=f'L{i}', x=i * 100) for i in range(1, 16)]
    result = await workflow.component_place({**target, 'components': batch})
    assert result['state'] == 'completed' and len(result['created']) == 15
    assert [row['Designator'] for row in result['created']] == [row['designator'] for row in batch]
    assert not any('ManufactureData' in path or path.endswith('Component.getAll') for path, _ in host.calls)
    workflow.netlist.assert_not_awaited()


@pytest.mark.asyncio
async def test_placement_reads_every_page_in_selected_schematic_and_restores_target(host):
    with_non_pcb_part(host)
    host.boards[0]['schematic']['page'].append(page('second', 'P2'))
    host.sources['second'] = 'R2'
    refs, source = await Workflows(host).placement_inventory(TARGET)
    assert refs == {'R1', 'C3', 'R2'} and source and host.active == 'page'
    host.sources['second'] = 'C3'
    with pytest.raises(ValueError, match='Duplicate'):
        await Workflows(host).placement_inventory(TARGET)
    assert host.active == 'page'


@pytest.mark.asyncio
async def test_netlist_native_parts_include_add_into_pcb_false_and_all_selected_pages(host):
    host.boards[0]['schematic']['page'].append(page('second', 'P2'))
    host.sources['second'] = 'R2'
    host.boards.append({'schematic': {'uuid': 'other', 'parentProjectUuid': 'project', 'page': [page('other')]}})
    host.parts['page'] = [{'ComponentType': 'part', 'PrimitiveId': 'c1', 'UniqueId': 'uid-page',
                           'Designator': 'R1', 'AddIntoPcb': False}]
    host.file = host.file_payload('selected.enet', native_netlist({
        'uid-page': {'props': {'Unique ID': 'uid-page', 'Designator': 'R1', 'Convert to PCB': 'no'}, 'pinInfoMap': {}},
        'uid-second': {'props': {'Unique ID': 'uid-second', 'Designator': 'R2'}, 'pinInfoMap': {}}}))
    result = await documents().export_schematic(Workflows(host), {
        **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    proof = result['scope']['netlist_verification']
    assert proof['included_components'] == 2 and proof['component_identities_match'] is True
    assert set(proof['backup_ids']) == {'page', 'second'}
    assert host.active == 'page'
    assert result['scope']['native_scope'] == 'Current Schematic'
    assert len([path for path, _ in host.calls if path.endswith('getNetlistFile')]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('defect', ['foreign_project', 'foreign_component', 'missing_component', 'wrong_designator',
                                    'wrong_unique_id', 'missing_pins', 'wrong_pin_number', 'duplicate_json_key'])
async def test_netlist_scope_rejects_wrong_native_identity_and_structure(host, defect):
    data = json.loads(native_netlist())
    part = data['components']['uid-page']
    if defect == 'foreign_project': data['projectId'] = 'other'
    if defect == 'foreign_component': data['components']['foreign'] = deepcopy(part)
    if defect == 'missing_component': data['components'] = {}
    if defect == 'wrong_designator': part['props']['Designator'] = 'R99'
    if defect == 'wrong_unique_id': part['props']['Unique ID'] = 'foreign'
    if defect == 'missing_pins': part.pop('pinInfoMap')
    if defect == 'wrong_pin_number': part['pinInfoMap']['1']['number'] = '2'
    raw = json.dumps(data).encode()
    if defect == 'duplicate_json_key': raw = raw.replace(b'"Designator": "R1"', b'"Designator": "R99", "Designator": "R1"')
    host.file = host.file_payload('selected.enet', raw)
    with pytest.raises(ValueError, match='[Nn]etlist|[Pp]in|[Dd]uplicate'):
        await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    assert not list(host.settings.directory.rglob('*.enet'))


@pytest.mark.asyncio
@pytest.mark.parametrize('defect', ['missing_uid', 'missing_ref', 'unannotated_ref', 'duplicate_uid', 'duplicate_ref',
                                    'non_electrical', 'hierarchy', 'unreadable_component', 'foreign_tab'])
async def test_netlist_preflight_refuses_native_annotation_or_unconfirmed_save_scope(host, defect):
    host.file = host.file_payload('selected.enet', native_netlist())
    host.parts['page'] = host.components()
    parts = host.parts['page']
    if defect == 'missing_uid': parts[0]['UniqueId'] = ''
    if defect == 'missing_ref': parts[0]['Designator'] = ''
    if defect == 'unannotated_ref': parts[0]['Designator'] = 'R?'
    if defect in ('duplicate_uid', 'duplicate_ref'):
        parts.append({**parts[0], 'PrimitiveId': 'c2'})
        parts[1]['UniqueId' if defect == 'duplicate_ref' else 'Designator'] = 'other'
    if defect == 'non_electrical': parts[0]['ComponentType'] = 'nonElectrical_symbol'
    if defect == 'hierarchy': parts[0]['ComponentType'] = 'block_symbol'
    if defect == 'unreadable_component': parts[0]['ComponentType'] = 'unknown'
    if defect == 'foreign_tab':
        host.foreign_tabs = [{'tabId': 'other@project', 'data': {'doctype': 1, 'pid': 'project',
            'data-schematic-uuid': 'other-sch', 'data-model-sheet-uuid': 'other'}}]
    with pytest.raises(ValueError):
        await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    assert not any(path.endswith('getNetlistFile') for path, _ in host.calls)
    assert not list(host.settings.directory.rglob('*.enet'))


@pytest.mark.asyncio
async def test_netlist_identity_drift_without_source_change_refuses_delivery(host):
    host.parts['page'] = host.components()
    host.file = host.file_payload('selected.enet', native_netlist())
    host.after_export = lambda h: h.parts['page'][0].update(UniqueId='new-uid')
    with pytest.raises(ValueError, match='[Ii]dentit|[Cc]omponent'):
        await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    assert not list(host.settings.directory.rglob('*.enet'))



@pytest.mark.asyncio
async def test_netlist_prefix_matching_native_generator_cannot_touch_another_schematic(host):
    host.boards.append({'schematic': {'uuid': 'sch-other', 'parentProjectUuid': 'project', 'page': [page('other')]}})
    host.file = host.file_payload('selected.enet', native_netlist())
    with pytest.raises(ValueError, match='[Ss]chematic|scope'):
        await documents().export_schematic(Workflows(host), {
            **TARGET, 'artifact_type': 'netlist', 'format': 'JLCEDA', 'scope': 'schematic'})
    assert not any(path.endswith('getNetlistFile') for path, _ in host.calls)


@pytest.mark.asyncio
async def test_internal_netlist_uses_manufacturing_scope_proof_and_backup(host):
    host.file = host.file_payload('selected.enet', native_netlist())
    data = await Workflows(host).netlist(TARGET)
    assert data['components']['uid-page']['props']['Designator'] == 'R1'
    assert list(host.settings.directory.glob('backups/*.native'))
    assert any(path == 'dmt_EditorControl.getTabsBySplitScreenId' for path, _ in host.calls)


@pytest.mark.asyncio
async def test_internal_netlist_refuses_foreign_dirty_tab_before_native_generation(host):
    host.file = host.file_payload('selected.enet', native_netlist())
    host.foreign_tabs = [{'tabId': 'other@project', 'isUnSaved': True, 'data': {'doctype': 1,
        'pid': 'project', 'data-schematic-uuid': 'other', 'data-model-sheet-uuid': 'other'}}]
    with pytest.raises(ValueError, match='Save All'):
        await Workflows(host).netlist(TARGET)
    assert not any(path.endswith('getNetlistFile') for path, _ in host.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('mixed', [False, True])
async def test_standalone_schematic_export_verifies_all_parent_links(host, mixed):
    host.boards[0]['schematic']['parentBoardName'] = None
    if mixed:
        host.boards.append({'name':'extra', 'schematic': dict(
            uuid='attached', parentProjectUuid='project', parentBoardName='extra',
            page=[dict(page('wired'), parentSchematicUuid='attached')])})
    original = host.call

    async def standalone(session, action, params):
        value = await original(session, action, params)
        return value[1:] if params.get('path') == 'dmt_Board.getAllBoardsInfo' else value

    host.call = standalone
    host.file = host.file_payload('netlist.enet', native_netlist())
    result = await documents().export_schematic(Workflows(host), dict(
        TARGET, artifact_type='netlist', scope='schematic', format='JLCEDA'))
    assert result['scope']['netlist_verification']['component_identities_match']
    assert sum(path == 'dmt_Schematic.getAllSchematicsInfo' for path, _ in host.calls) >= 3


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['other-project','board-link','no-link','orphan','repeated','cloned-page',
                                  'contradiction','missing','invalid'])
async def test_standalone_inventory_does_not_mask_ambiguous_boards_or_page_ids(case):
    from exiaor_eda_mcp.page_workflows import schematic_inventory
    entry = dict(uuid='sch', parentProjectUuid='project', parentBoardName=None, page=[page()])
    boards, rows = [], [entry]
    if case == 'other-project': entry['parentProjectUuid'] = 'other'
    if case == 'board-link': entry['parentBoardName'] = 'board'
    if case == 'no-link': entry.pop('parentBoardName')
    if case == 'orphan': entry['page'][0]['parentSchematicUuid'] = 'other'
    if case == 'repeated': rows.append(deepcopy(entry))
    if case == 'cloned-page': rows.append(dict(entry, uuid='other', page=[dict(page(), parentSchematicUuid='other')]))
    if case == 'contradiction': boards.append({'schematic':dict(entry, uuid='other')})
    if case == 'missing': rows.clear()
    if case == 'invalid': boards.append({'schematic':[]})

    async def api(path):
        return boards if path == 'dmt_Board.getAllBoardsInfo' else rows

    with pytest.raises(ValueError):
        await schematic_inventory(None, TARGET, api)
