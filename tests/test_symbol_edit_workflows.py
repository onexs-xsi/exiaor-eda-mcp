"""Exercise library mutations with a stateful native source/persistence boundary."""
from copy import deepcopy
import base64
import io
import json
from types import SimpleNamespace
import zipfile

import pytest

from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


def module():
    from exiaor_eda_mcp import symbol_edit_workflows
    return symbol_edit_workflows


def source():
    records = [
        ({'type': 'DOCHEAD'}, {'uuid': 'symbol-1', 'docType': 'SYMBOL', 'version': '1','editVersion':'4.1.78'}),
        ({'type': 'PART', 'id': 'unit-A'}, {'title': 'Example.A'}),
        ({'type': 'RECT', 'id': 'body'}, {'partId': 'unit-A', 'dotX1': -10, 'dotX2': 10,
                                       'dotY1': -10, 'dotY2': 10, 'fillColor': '#ffffff'}),
        ({'type': 'PIN', 'id': 'pin-1'}, {'partId': 'unit-A', 'x': -30, 'y': 0,
            'length': 20, 'rotation': 0, 'pinShape': 'NONE', 'locked': False}),
        ({'type': 'ATTR', 'id': 'pin-name'}, {'parentId': 'pin-1', 'key': 'Pin Name', 'value': 'IN',
            'x': -8, 'y': 0, 'fontSize': None, 'valueVisible': True}),
        ({'type': 'ATTR', 'id': 'pin-number'}, {'parentId': 'pin-1', 'key': 'Pin Number', 'value': '1',
            'x': -20, 'y': -3, 'valueVisible': True}),
        ({'type': 'ATTR', 'id': 'pin-type'}, {'parentId': 'pin-1', 'key': 'Pin Type', 'value': 'IN',
            'x': -18, 'y': 10, 'valueVisible': False}),
        ({'type': 'TEXT', 'id': 'note'}, {'value': 'Keep all unknown properties', 'x': 8, 'y': 18,
                                        'future_style': {'nested': [1, 2, 3]}}),
    ]
    return '|\n'.join(json.dumps(head) + '||' + json.dumps(props) for head, props in records)


def read_rows(text):
    return [(json.loads(raw.split('||', 1)[0]), json.loads(raw.split('||', 1)[1]))
            for raw in text.split('|\n')]


def exported(text):
    attrs = {props['key']: props['value'] for head, props in read_rows(text) if head['type'] == 'ATTR'}
    pin = next(props for head, props in read_rows(text) if head['type'] == 'PIN')
    rows = [['DOCTYPE', 'SYMBOL', '1.1'], ['HEAD', {'uuid': 'symbol-1'}], ['PART', 'Example.A', {}],
            ['PIN', 'pin-1', 0, None, pin['x'], -pin['y'], pin['length'], pin['rotation']],
            ['ATTR', 'pin-name', 'pin-1', 'NAME', attrs['Pin Name']],
            ['ATTR', 'pin-number', 'pin-1', 'NUMBER', attrs['Pin Number']],
            ['ATTR', 'pin-type', 'pin-1', 'Pin Type', attrs['Pin Type']]]
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('symbol.json', json.dumps({'symbols': {'symbol-1': {
            'uuid': 'symbol-1', 'path': 'personal', 'title': 'Example'}}}))
        archive.writestr('SYMBOL/symbol-1.esym', '\n'.join(json.dumps(row) for row in rows))
    return {'kind': 'file', 'base64': base64.b64encode(data.getvalue()).decode()}


class Native:
    def __init__(self):
        self.source = self.saved_source = source()
        self.identity = {'uuid': 'symbol-1', 'libraryUuid': 'personal', 'name': 'Example', 'description': 'Preserve',
                         'classification':['exiaor-eda-mcp']}
        self.calls = []
        self.current = {'uuid': 'page', 'tabId': 'page@project', 'documentType': 1, 'parentProjectUuid': 'project'}
        self.page_source=json.dumps({'type':'DOCHEAD'})+'||'+json.dumps({'uuid':'page','docType':'SCH_PAGE'})+'|\n'+json.dumps({'type':'TEXT','id':'page-note'})+'||'+json.dumps({'value':'Unchanged schematic'})
        self.other_dirty = False
        self.target_dirty = False
        self.fail_update = False
        self.save_persists = True
        self.collateral = False
        self.dirty_after_write = False
        self.host_version = '4.1.78'
        self.geometry_drift = False
        self.category_cleared_on_save = False
        self.page_drift_on_write=False
        self.page_drift_on_save=False
        self.unrelated_library=False

    async def library(self, p, mode, **args):
        self.calls.append((mode, deepcopy(args)))
        if mode == 'current':
            return deepcopy(self.current)
        if mode == 'libraries':
            return {'personal_library': 'personal'}
        if mode == 'get':
            return deepcopy(self.identity)
        if mode == 'open':
            self.current = {'uuid': 'symbol-1', 'tabId': 'symbol-1@personal', 'documentType': 2,
                            'parentLibraryUuid': 'personal'}
            return {'tab_id': self.current['tabId'], 'current': deepcopy(self.current)}
        if mode == 'inspect':
            pins = []
            attrs = {props['key']: props['value'] for head, props in read_rows(self.source) if head['type'] == 'ATTR'}
            for head, props in read_rows(self.source):
                if head['type'] == 'PIN':
                    pins.append({'PrimitiveId': head['id'], 'PinNumber': attrs['Pin Number'], 'PinName': attrs['Pin Name'],
                                 'X': props['x']+(1 if self.geometry_drift else 0), 'Y': -props['y'], 'PinLength': props['length'],
                                 'Rotation': (props['rotation']+180)%360, 'pinType': attrs['Pin Type']})
            return {'source': self.source, 'items': pins, 'graphics': [], 'current': deepcopy(self.current)}
        if mode == 'export':
            return exported(self.saved_source)
        if mode == 'render':
            return {'kind': 'blob', 'base64': 'cG5n', 'mime': 'image/png'}
        if mode == 'close':
            self.source = self.saved_source
            return {'accepted': True, 'tab_absent': True}
        if mode == 'restore':
            if args['tab_id']=='symbol-1@personal':
                self.current={'uuid':'symbol-1','tabId':args['tab_id'],'documentType':2,'parentLibraryUuid':'personal'}
            else:self.current={'uuid':'page','tabId':args['tab_id'],'documentType':1,'parentProjectUuid':'project'}
            return {'accepted': True}
        raise AssertionError(mode)

    async def api(self, p, path, args=None):
        self.calls.append((path, deepcopy(args)))
        if path == 'sys_Environment.getEditorCurrentVersion':
            if p.get('document_id'):
                assert self.current['uuid'] == p['document_id'], 'Generic API read has a document postcondition'
            return self.host_version
        if path == 'dmt_EditorControl.getSplitScreenTree':
            tabs=[
                {'tabId': 'symbol-1@personal', 'isUnSaved': self.target_dirty, 'data': {'doctype': 2}},
                {'tabId':'page@project','isUnSaved':self.other_dirty,
                 'data':{'doctype':1,'pid':'project','data-schematic-uuid':'schematic','data-model-sheet-uuid':'page'}}]
            if self.unrelated_library:tabs.append({'tabId':'other@personal','data':{'doctype':2}})
            return {'id':'root','tabs':tabs}
        if path=='sys_FileManager.getDocumentSource':
            assert p['document_id']==self.current['uuid']=='page'
            return self.page_source
        if path == 'lib_Symbol.updateDocumentSource':
            assert args[:2] == ['symbol-1', 'personal']
            self.source = args[2]
            self.target_dirty = True
            if self.fail_update:
                raise TimeoutError('Lost source acknowledgement')
            if self.collateral:
                self.source = self.source.replace('Keep all unknown properties', 'Host changed note')
            if self.dirty_after_write:
                self.other_dirty = True
            if self.page_drift_on_write:self.page_source=self.page_source.replace('Unchanged schematic','Changed before save')
            return True
        if path == 'sch_Document.save':
            if self.save_persists:
                self.saved_source = self.source
            self.target_dirty = False
            if self.category_cleared_on_save:self.identity['classification']=[]
            if self.page_drift_on_save:self.page_source=self.page_source.replace('Unchanged schematic','Changed during save')
            return True
        raise AssertionError(path)


@pytest.fixture
def symbol(tmp_path):
    store = Store(tmp_path)
    w = Workflows(SimpleNamespace(store=store, settings=SimpleNamespace(directory=tmp_path),
                                  extensions={'s': {'version': '0.1.81'}}))
    native = Native()
    w.api, w.library_api = native.api, native.library
    yield w, native
    store.db.close()


def parameters(**extra):
    return {'session': 's', 'library_uuid': 'personal', 'uuid': 'symbol-1', **extra}


@pytest.mark.asyncio
async def test_plan_has_pin_diff_and_application_preserves_all_other_source_records(symbol):
    w, host = symbol
    before = host.source
    plan = await module().plan(w, parameters(updates=[{'primitive_id': 'pin-1', 'name': 'SENSE',
        'number': '2', 'electrical_type': 'OUT', 'position_x': -40, 'position_y': 10}]))
    assert plan['state'] == 'planned' and plan['source_fingerprint']
    assert host.source == before
    receipt = await module().apply(w, {'session': 's', 'plan_id': plan['plan_id']})
    assert receipt['state'] == 'applied' and receipt['current_state_verified']
    assert receipt['backup_artifact_id'] and receipt['backup_export_artifact_id']
    rows = {head.get('id'): props for head, props in read_rows(host.source)}
    assert rows['pin-name']['value'] == 'SENSE' and rows['pin-name']['x'] == -18
    assert rows['pin-number']['value'] == '2' and rows['pin-number']['y'] == 7
    assert rows['pin-type']['value'] == 'OUT' and rows['pin-1']['y'] == 10
    assert receipt['host_evidence']['host_version']=='4.1.78'
    for raw in before.split('|\n'):
        if json.loads(raw.split('||')[0]).get('id') in ('body', 'note', 'unit-A'):
            assert raw in host.source
    assert host.identity['name'] == 'Example' and host.current['tabId'] == 'page@project'
    assert receipt['save_scope_verified'] and receipt['save_scope_backup_artifact_id']
    backup=w.store.get(receipt['save_scope_backup_artifact_id'])
    assert backup['documents']['page@project']['source']==host.page_source
    count = sum(path == 'lib_Symbol.updateDocumentSource' for path, _ in host.calls)
    replay = await module().apply(w, {'session': 's', 'plan_id': plan['plan_id']})
    assert replay['replayed'] is False and replay['current_state_verified'] is False
    assert count == sum(path == 'lib_Symbol.updateDocumentSource' for path, _ in host.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['source', 'identity', 'other_dirty', 'target_dirty'])
async def test_stale_plan_and_unsaved_documents_are_rejected_before_source_write(symbol, change):
    w, host = symbol
    plan = await module().plan(w, parameters(updates=[{'primitive_id': 'pin-1', 'name': 'SENSE'}]))
    if change == 'source':
        host.source = host.source.replace('Keep all unknown properties', 'Edited by user')
    elif change == 'identity':
        host.identity['uuid'] = 'different'
    else:
        setattr(host, change, True)
    with pytest.raises(ValueError):
        await module().apply(w, {'session': 's', 'plan_id': plan['plan_id']})
    assert not any(path == 'lib_Symbol.updateDocumentSource' for path, _ in host.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['fail_update', 'collateral', 'save_persists'])
async def test_unconfirmed_writes_and_collateral_changes_never_report_success_or_retry(symbol, fault):
    w, host = symbol
    plan = await module().plan(w, parameters(updates=[{'primitive_id': 'pin-1', 'name': 'SENSE'}]))
    setattr(host, fault, fault != 'save_persists')
    result = await module().apply(w, {'session': 's', 'plan_id': plan['plan_id']})
    assert result['state'] == 'partial' and not result['current_state_verified']
    assert result['backup_artifact_id']
    await module().apply(w, {'session': 's', 'plan_id': plan['plan_id']})
    assert sum(path == 'lib_Symbol.updateDocumentSource' for path, _ in host.calls) == 1


@pytest.mark.asyncio
async def test_inspect_returns_source_pin_identity_and_native_preview(symbol):
    w, host = symbol
    result = await module().inspect(w, parameters())
    assert result['pins'][0]['primitive_id'] == 'pin-1'
    assert result['pins'][0]['part_id'] == 'unit-A'
    assert result['pins'][0]['number'] == '1' and result['pins'][0]['electrical_type'] == 'IN'
    assert result['image_artifact_id'] and result['source_fingerprint']
    assert host.current['tabId'] == 'page@project'


@pytest.mark.parametrize('updates', [[], [{'primitive_id': 'pin-1', 'rotation': 90}],
    [{'primitive_id': 'pin-1', 'number': ''}], [{'primitive_id': 'body', 'name': 'wrong'}],
    [{'primitive_id': 'pin-1', 'position_x': float('inf')}],
    [{'primitive_id': 'pin-1', 'name': 'A'}, {'primitive_id': 'pin-1', 'name': 'B'}]])
def test_unsupported_or_ambiguous_pin_edits_are_rejected(updates):
    with pytest.raises(ValueError):
        module().prepare_patch(source(), 'symbol-1', updates)


def test_no_fabricated_electrical_mapping_for_native_electric_field():
    with pytest.raises(ValueError, match='electrical'):
        module().prepare_patch(electric_source(), 'symbol-1', [{'primitive_id': 'pin-1', 'electrical_type': 'Power'}])


def test_source_comparison_accepts_native_integer_normalization_but_not_changed_values():
    before = source()
    normalized = before.replace('"x": -30', '"x": -30.0')
    assert module().source_fingerprint(before, 'symbol-1') == module().source_fingerprint(normalized, 'symbol-1')
    assert module().source_fingerprint(before, 'symbol-1') != module().source_fingerprint(before.replace('-30', '-31'), 'symbol-1')


@pytest.mark.asyncio
async def test_document_becoming_dirty_after_symbol_write_prevents_save_all(symbol):
    w, host = symbol
    plan = await module().plan(w, parameters(updates=[{'primitive_id': 'pin-1', 'name': 'SENSE'}]))
    host.dirty_after_write = True
    result = await module().apply(w, {'session': 's', 'plan_id': plan['plan_id']})
    assert result['state'] == 'partial'
    assert not any(path == 'sch_Document.save' for path, _ in host.calls)


def test_name_changes_preserve_unmapped_electrical_codes_but_type_edits_reject_them():
    text = electric_source().replace('"electric": 1', '"electric": 27')
    patched, _ = module().prepare_patch(text, 'symbol-1', [{'primitive_id': 'pin-1', 'name': 'SENSE'}])
    assert '"electric": 27' in patched
    with pytest.raises(ValueError, match='electrical'):
        module().prepare_patch(text, 'symbol-1', [{'primitive_id': 'pin-1', 'electrical_type': 'OUT'}])


def electric_source():
    rows=read_rows(source())
    rows=[(head,props) for head,props in rows if props.get('key')!='Pin Type']
    next(props for head,props in rows if head['type']=='PIN')['electric']=1
    return '|\n'.join(json.dumps(head)+'||'+json.dumps(props) for head,props in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['host','source_version','geometry'])
async def test_current_host_source_evidence_and_public_geometry_are_required_before_write(symbol,change):
    w,host=symbol
    if change=='host':host.host_version='4.1.79'
    elif change=='source_version':host.source=host.source.replace('4.1.78','4.1.77')
    else:host.geometry_drift=True
    with pytest.raises(ValueError):
        await module().plan(w,parameters(updates=[{'primitive_id':'pin-1','name':'SENSE'}]))
    assert not any(path=='lib_Symbol.updateDocumentSource' for path,_ in host.calls)


@pytest.mark.asyncio
async def test_apply_rechecks_current_host_before_reusing_saved_plan(symbol):
    w,host=symbol
    planned=await module().plan(w,parameters(updates=[{'primitive_id':'pin-1','name':'SENSE'}]))
    host.host_version='4.1.79'
    with pytest.raises(ValueError):await module().apply(w,{'session':'s','plan_id':planned['plan_id']})
    assert not any(path=='lib_Symbol.updateDocumentSource' for path,_ in host.calls)


@pytest.mark.asyncio
async def test_current_host_save_category_side_effect_cannot_pass_full_metadata_verification(symbol):
    w,host=symbol
    planned=await module().plan(w,parameters(updates=[{'primitive_id':'pin-1','name':'SENSE'}]))
    host.category_cleared_on_save=True
    receipt=await module().apply(w,{'session':'s','plan_id':planned['plan_id']})
    assert receipt['state']=='partial' and receipt['current_state_verified'] is False
    assert 'metadata' in receipt['error']
    assert receipt['backup_artifact_id'] and receipt['saved_export_artifact_id']


@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['after_plan','before_save','during_save'])
async def test_current_host_save_scope_source_drift_never_closes_or_reports_success(symbol,phase):
    w,host=symbol
    planned=await module().plan(w,parameters(updates=[{'primitive_id':'pin-1','name':'SENSE'}]))
    if phase=='after_plan':
        host.page_source=host.page_source.replace('Unchanged schematic','User edit')
        with pytest.raises(ValueError,match='scope'):
            await module().apply(w,{'session':'s','plan_id':planned['plan_id']})
        assert not any(path=='lib_Symbol.updateDocumentSource' for path,_ in host.calls)
    else:
        setattr(host,'page_drift_on_write' if phase=='before_save' else 'page_drift_on_save',True)
        receipt=await module().apply(w,{'session':'s','plan_id':planned['plan_id']})
        assert receipt['state']=='partial' and not receipt['current_state_verified']
        assert 'scope' in receipt['error'].lower() or 'scoped' in receipt['error'].lower()
        assert receipt['save_scope_backup_artifact_id']
        assert not any(path=='close' for path,_ in host.calls)
        assert sum(path=='sch_Document.save' for path,_ in host.calls)==(0 if phase=='before_save' else 1)


@pytest.mark.asyncio
async def test_save_scope_refuses_even_clean_unrelated_library_tabs(symbol):
    w,host=symbol;host.unrelated_library=True
    with pytest.raises(ValueError,match='unrelated'):
        await module().plan(w,parameters(updates=[{'primitive_id':'pin-1','name':'SENSE'}]))
    assert not any(path=='lib_Symbol.updateDocumentSource' for path,_ in host.calls)


def lock_record(text, identity):
    rows = read_rows(text)
    next(props for head, props in rows if head.get('id') == identity)['locked'] = True
    return '|\n'.join(json.dumps(head) + '||' + json.dumps(props) for head, props in rows)


@pytest.mark.parametrize('locked,change', [('pin-name', {'name': 'SENSE'}),
    ('pin-number', {'number': '2'}), ('pin-name', {'position_y': 20}), ('unit-A', {'name': 'SENSE'})])
def test_changed_locked_pin_attributes_and_locked_parent_part_are_rejected(locked, change):
    text = lock_record(source(), locked)
    with pytest.raises(ValueError, match='locked|Locked'):
        module().prepare_patch(text, 'symbol-1', [{'primitive_id': 'pin-1', **change}])


def test_unchanged_locked_attribute_does_not_block_an_unrelated_pin_field():
    text = lock_record(source(), 'pin-name')
    patched, _ = module().prepare_patch(text, 'symbol-1', [{'primitive_id': 'pin-1', 'number': '2'}])
    before = next(raw for raw in text.split('|\n') if json.loads(raw.split('||')[0]).get('id') == 'pin-name')
    assert before in patched
