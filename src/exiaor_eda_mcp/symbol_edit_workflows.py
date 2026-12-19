"""Explicit existing-symbol edits with source backups and independent readback.

The native source format and its Y axis are exposed explicitly. This workflow
does not propagate library changes to placed schematic instances or pad maps.
"""
from collections import Counter
from copy import deepcopy
import json
import math
import re
from typing import Literal

from pydantic import Field, model_validator

from .library_identity import matches_schema
from .jobs import JobCancelled
from .library_export import inspect_library_export
from .selection_models import Model
from .store import fingerprint, now
from .text_patch import source_records
from .editor_previews import is_read_only_preview


SCHEMA = 'exiaor-eda-mcp-symbol-edit-plan-v1'
ELECTRICAL = ('IN', 'OUT', 'BI', 'Passive', 'Open Collector', 'Open Emitter',
              'Power', 'Ground', 'HIZ', 'Terminator', 'Undefined')
# Official native PIN format documents only these four numeric codes. Never
# infer additional codes from the public enum's declaration order.
ELECTRIC_CODES = {0: 'Undefined', 1: 'IN', 2: 'OUT', 3: 'BI'}
LIMITATIONS = [
    'Edits the explicit personal-library symbol only; existing placed instances and pin/pad maps are not updated.',
    'Geometry edits translate existing pins and their attached labels in native source coordinates; rotation, length, body reshaping and new/deleted pins are unsupported.',
    'Native electric fields support only documented Undefined/IN/OUT/BI codes; other types require an existing unambiguous Pin Type attribute.',
]


class SymbolPinEdit(Model):
    primitive_id: str = Field(min_length=1, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    number: str | None = Field(default=None, min_length=1, max_length=128)
    electrical_type: Literal['IN', 'OUT', 'BI', 'Passive', 'Open Collector', 'Open Emitter',
                             'Power', 'Ground', 'HIZ', 'Terminator', 'Undefined'] | None = None
    position_x: float | None = Field(default=None, ge=-100000, le=100000,
                                     description='Absolute native source X, in the same coordinates returned by symbol inspection.')
    position_y: float | None = Field(default=None, ge=-100000, le=100000,
                                     description='Absolute native source Y; do not substitute public API Y without converting its axis.')

    @model_validator(mode='after')
    def explicit_change(self):
        if not any(getattr(self, key) is not None for key in self.model_fields_set if key != 'primitive_id'):
            raise ValueError('Each pin edit requires an explicit changed field')
        return self


def _identity(p):
    for key in ('uuid', 'library_uuid'):
        if not isinstance(p.get(key), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', p[key]):
            raise ValueError('An explicit bounded symbol UUID and library_uuid are required')
    return {'kind': 'symbol', 'uuid': p['uuid'], 'libraryUuid': p['library_uuid']}


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _coordinate_keys(props):
    pairs = [pair for pair in (('positionX', 'positionY'), ('x', 'y')) if any(key in props for key in pair)]
    if len(pairs) != 1 or not all(key in props for key in pairs[0]):
        raise ValueError('Pin/label geometry has ambiguous or unsupported source coordinates')
    return pairs[0]


def source_identity(source, uuid):
    rows = source_records(source)
    heads = [row for row in rows if row['key'][0] == 'DOCHEAD']
    if (len(heads) != 1 or heads[0]['properties'].get('uuid') != uuid
            or heads[0]['properties'].get('docType') != 'SYMBOL'):
        raise ValueError('Source does not match the exact symbol document identity')
    ids = [row['key'][1] for row in rows if row['key'][1] is not None]
    if len(ids) != len(set(ids)):
        raise ValueError('Symbol source repeats a primitive identity across record types')
    return rows


def source_fingerprint(source, uuid):
    # Logical tickets and export clocks can change on read/save. Retain every
    # other native record property, including styles and future opaque fields.
    values = []
    for row in source_identity(source, uuid):
        props = row['properties']
        if row['key'][0] == 'DOCHEAD':
            props = {key: props.get(key) for key in ('uuid', 'docType')}
        values.append({'header': {key: value for key, value in row['header'].items() if key != 'ticket'}, 'properties': props})
    def numbers(value):
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, list):
            return [numbers(item) for item in value]
        if isinstance(value, dict):
            return {key: numbers(item) for key, item in value.items()}
        return value
    return fingerprint(numbers(values))


def inspect_pins(source, uuid):
    rows = source_identity(source, uuid)
    parts = {row['key'][1] for row in rows if row['key'][0] == 'PART'}
    pins, indexes = [], {}
    for row in rows:
        if row['key'][0] != 'PIN':
            continue
        identity, props = row['key'][1], row['properties']
        if not identity or props.get('partId') not in parts or len(pins) >= 2000:
            raise ValueError('Pin requires a bounded, unambiguous source part identity')
        attributes = [r for r in rows if r['key'][0] == 'ATTR' and r['properties'].get('parentId') == identity]
        targets = {}
        values = {}
        for field, keys in {'name': ('NAME', 'Pin Name'), 'number': ('NUMBER', 'Pin Number'),
                            'electrical_type': ('Pin Type',)}.items():
            matches = [r for r in attributes if r['properties'].get('key') in keys]
            if len(matches) > 1 or not matches and field != 'electrical_type':
                raise ValueError('Pin name/number/type attributes are missing or ambiguous')
            if matches:
                value = matches[0]['properties'].get('value')
                if not isinstance(value, str) or not value.strip() or len(value) > 128:
                    raise ValueError('Pin attribute is not a bounded nonempty string')
                targets[field] = matches[0]
                values[field] = value
        if 'electric' in props:
            code = props['electric']
            native_type = ELECTRIC_CODES.get(code) if isinstance(code, int) and not isinstance(code, bool) else None
            if native_type is not None:
                if 'electrical_type' in values and values['electrical_type'] != native_type:
                    raise ValueError('Conflicting native electrical type evidence')
                values['electrical_type'] = native_type
        if 'electrical_type' in values and values['electrical_type'] not in ELECTRICAL:
            raise ValueError('Unrecognized pin electrical type attribute')
        values.setdefault('electrical_type', None)
        xkey, ykey = _coordinate_keys(props)
        if not all(_finite(props.get(key)) for key in (xkey, ykey, 'length', 'rotation')):
            raise ValueError('Pin source geometry must contain finite coordinates, length and rotation')
        item = {'primitive_id': identity, 'part_id': props['partId'], **values,
                'position_x': props[xkey], 'position_y': props[ykey], 'length': props['length'],
                'rotation': props['rotation'], 'coordinate_fields': [xkey, ykey]}
        pins.append(item)
        indexes[identity] = {'pin': row, 'attributes': attributes, 'targets': targets, 'summary': item}
    if not pins:
        raise ValueError('Symbol contains no inspectable pins')
    numbers = [(pin['part_id'], pin['number']) for pin in pins]
    if len(numbers) != len(set(numbers)):
        raise ValueError('Symbol repeats a pin number within the same part')
    return pins, indexes


def prepare_patch(source, uuid, updates):
    if not isinstance(updates, list) or not 1 <= len(updates) <= 32:
        raise ValueError('Provide 1..32 explicit existing-pin updates')
    changes = [SymbolPinEdit.model_validate(row).model_dump(exclude_none=True) for row in updates]
    if len({row['primitive_id'] for row in changes}) != len(changes):
        raise ValueError('Pin edit targets must be unique')
    pins, index = inspect_pins(source, uuid)
    locked_parts = {row['key'][1] for row in source_identity(source, uuid)
                    if row['key'][0] == 'PART' and row['properties'].get('locked')}
    replacements, evidence = {}, []
    for change in changes:
        identity = change['primitive_id']
        if identity not in index:
            raise ValueError('Each edit must target an existing PIN primitive_id')
        original = index[identity]
        props = deepcopy(original['pin']['properties'])
        if props.get('locked') or props.get('partId') in locked_parts:
            raise ValueError('Locked pins or parent parts cannot be edited by this workflow')
        xkey, ykey = original['summary']['coordinate_fields']
        deltas = {xkey: change.get('position_x', props[xkey]) - props[xkey],
                  ykey: change.get('position_y', props[ykey]) - props[ykey]}
        for key, delta in deltas.items():
            props[key] += delta
        if any(deltas.values()):
            # Every attached label is part of this explicitly requested pin
            # translation, including unknown user-defined pin attributes.
            for attr in original['attributes']:
                label = deepcopy(attr['properties'])
                if not any(key in label for key in ('positionX', 'positionY', 'x', 'y')):
                    if label.get('valueVisible') or label.get('keyVisible'):
                        raise ValueError('Visible pin label lacks translatable source coordinates')
                    continue
                ax, ay = _coordinate_keys(label)
                for key, delta in ((ax, deltas[xkey]), (ay, deltas[ykey])):
                    if label[key] is not None:
                        if not _finite(label[key]):
                            raise ValueError('Pin label coordinates are not finite')
                        label[key] += delta
                replacements[attr['key']] = label
        for field in ('name', 'number', 'electrical_type'):
            if field not in change:
                continue
            if field == 'electrical_type' and 'electric' in props:
                if not isinstance(props['electric'], int) or isinstance(props['electric'], bool) or props['electric'] not in ELECTRIC_CODES:
                    raise ValueError('Current native electrical code is unsupported; no type mapping was inferred')
                code = next((key for key, value in ELECTRIC_CODES.items() if value == change[field]), None)
                if code is None:
                    raise ValueError('This native electrical field has no documented code for the requested type')
                props['electric'] = code
            target = original['targets'].get(field)
            if field == 'electrical_type' and not target and 'electric' not in props:
                raise ValueError('Pin has no existing source electrical field to modify')
            if target:
                value = deepcopy(replacements.get(target['key'], target['properties']))
                value['value'] = change[field]
                replacements[target['key']] = value
        replacements[original['pin']['key']] = props
        evidence.append({'primitive_id': identity, 'part_id': original['summary']['part_id'],
                         'before': {key: original['summary'][key] for key in change if key != 'primitive_id'},
                         'after': {key: value for key, value in change.items() if key != 'primitive_id'}})
    patched = []
    changed_ids = []
    for row in source_identity(source, uuid):
        replacement = replacements.get(row['key'])
        if replacement is not None and replacement != row['properties']:
            if row['properties'].get('locked'):
                raise ValueError('Changed locked pin attributes cannot be renamed or translated')
            patched.append(row['header_text'] + '||' + json.dumps(replacement, ensure_ascii=False, separators=(',', ':'), allow_nan=False))
            changed_ids.append(row['key'][1])
        else:
            patched.append(row['raw'])
    if not changed_ids:
        raise ValueError('Pin edits do not change the current symbol')
    result = '|\n'.join(patched)
    inspect_pins(result, uuid)  # Detect duplicate numbers and invalid resulting identities.
    return result, {'changes': evidence, 'changed_record_ids': changed_ids,
                    'pin_count': len(pins), 'coordinate_system': 'native source units and axes'}


def _metadata(meta, identity):
    if not isinstance(meta, dict) or any(meta.get(key) != identity[key] for key in ('uuid', 'libraryUuid')):
        raise ValueError('Symbol metadata identity differs from the explicit library reference')
    # Metadata timestamps may be refreshed by saving, but user-facing identity
    # and associations must not change as a side effect of source modification.
    return {key: meta.get(key) for key in ('uuid', 'libraryUuid', 'name', 'description', 'classification',
                                          'symbolType', 'type', 'property', 'otherProperty')}


async def _read(w, p, identity):
    metadata = await w.library_api(p, 'get', **identity)
    _metadata(metadata, identity)
    editor = await w.library_api(p, 'inspect', **identity)
    current = editor.get('current') if isinstance(editor, dict) else None
    if (not isinstance(current, dict) or current.get('uuid') != identity['uuid'] or current.get('documentType') != 2
            or not current.get('tabId') or current.get('parentLibraryUuid', identity['libraryUuid']) != identity['libraryUuid']):
        raise ValueError('Symbol editor identity changed during inspection')
    pins, _ = inspect_pins(editor.get('source'), identity['uuid'])
    runtime = editor.get('items')
    if not isinstance(runtime, list) or len(runtime) != len(pins):
        raise ValueError('Native source pin count differs from public pin inspection')
    by_id = {pin.get('PrimitiveId'): pin for pin in runtime if isinstance(pin, dict)}
    if len(by_id) != len(pins):
        raise ValueError('Public pin inspection has ambiguous identities')
    for pin in pins:
        actual = by_id.get(pin['primitive_id'], {})
        actual_type = actual.get('pinType', actual.get('PinType'))
        if (actual.get('PinNumber') != pin['number'] or actual.get('PinName') != pin['name']
                or actual_type not in ELECTRICAL
                or pin['electrical_type'] is not None and actual_type != pin['electrical_type']):
            raise ValueError('Public pin identity/electrical type differs from native source')
        expected={'X':pin['position_x'],'Y':-pin['position_y'],'PinLength':pin['length'],
                  'Rotation':(pin['rotation']+180)%360}
        if any(not _finite(actual.get(key)) or not math.isclose(actual[key],value,rel_tol=0,abs_tol=1e-6)
               for key,value in expected.items()):
            raise ValueError('Public pin geometry differs from current native source axes')
        pin['source_electrical_type'] = pin['electrical_type']
        pin['electrical_type'] = actual_type
    return {'metadata': metadata, 'editor': editor, 'pins': pins,
            'source_fingerprint': source_fingerprint(editor['source'], identity['uuid'])}


async def _clean_tabs(w, p, tab_id, *, allow_target_dirty=False):
    tree = await w.api(p, 'dmt_EditorControl.getSplitScreenTree')
    tabs = []
    def visit(node):
        if not isinstance(node, dict):
            raise ValueError('Cannot inspect native editor tabs')
        for tab in node.get('tabs', []):
            if not isinstance(tab, dict) or not isinstance(tab.get('tabId'), str):
                raise ValueError('Unknown editor tab identity')
            tabs.append(tab)
        for child in node.get('children', []):
            visit(child)
    visit(tree)
    if len(tabs)>200 or len({tab['tabId'] for tab in tabs})!=len(tabs):
        raise ValueError('Symbol save scope has too many or ambiguous tabs')
    if sum(tab['tabId'] == tab_id for tab in tabs) != 1:
        raise ValueError('Target symbol tab is missing or ambiguous')
    scope=[]
    for tab in tabs:
        data=tab.get('data') or {};doctype=data.get('doctype')
        if isinstance(doctype, (int, float)) and doctype < 0:
            continue
        dirty = tab.get('isUnSaved', False)  # Current V4 omits this field for clean tabs.
        if not isinstance(dirty, (bool, int)) or dirty not in (True, False, 0, 1):
            raise ValueError('Unknown unsaved state prevents safe symbol saving')
        if dirty and not (allow_target_dirty and tab['tabId'] == tab_id):
            raise ValueError('An editor has unsaved changes; no save-all or source replacement is permitted')
        if is_read_only_preview(tab):
            scope.append({'tab_id':tab['tabId'],'read_only_view':True});continue
        if tab['tabId']==tab_id:
            uuid,library=tab_id.split('@',1)
            if doctype!=2 or data.get('data-model-sheet-uuid') not in (None,uuid):
                raise ValueError('Symbol save tab identity does not match its exact library pair')
            scope.append({'tab_id':tab_id,'document_id':uuid,'library_uuid':library,'owned_symbol':True})
        elif (doctype==1 and isinstance(data.get('pid'),str) and data['pid']
              and isinstance(data.get('data-schematic-uuid'),str) and data['data-schematic-uuid']
              and isinstance(data.get('data-model-sheet-uuid'),str) and data['data-model-sheet-uuid']
              and tab['tabId']==f'{data["data-model-sheet-uuid"]}@{data["pid"]}'):
            scope.append({'tab_id':tab['tabId'],'document_id':data['data-model-sheet-uuid'],
                          'project_id':data['pid'],'schematic_id':data['data-schematic-uuid']})
        else:
            raise ValueError('Symbol Save All would affect an unsupported or unrelated editable tab')
    if len({row['project_id'] for row in scope if row.get('project_id')})>1:
        raise ValueError('Symbol save scope contains more than one schematic project')
    return sorted(scope,key=lambda row:row['tab_id'])


def _scope_source_fingerprint(source, row):
    if row.get('owned_symbol'):
        return source_fingerprint(source,row['document_id'])
    records=source_records(source)
    heads=[item for item in records if item['key'][0]=='DOCHEAD']
    if (len(heads)!=1 or heads[0]['properties'].get('uuid')!=row['document_id']
            or heads[0]['properties'].get('docType')!='SCH_PAGE'):
        raise ValueError('Scoped schematic source identity is not confirmed')
    def numbers(value):
        if isinstance(value,float) and value.is_integer():return int(value)
        if isinstance(value,list):return [numbers(v) for v in value]
        if isinstance(value,dict):return {k:numbers(v) for k,v in value.items()}
        return value
    return fingerprint(numbers([{'header':{k:v for k,v in item['header'].items() if k!='ticket'},
                                 'properties':item['properties']}
                                for item in records if item['key'][0]!='DOCHEAD']))


async def _capture_save_scope(w,p,scope,target_source):
    target=next(row for row in scope if row.get('owned_symbol'));documents={}
    try:
        for row in scope:
            if row.get('read_only_view'):continue
            if row.get('owned_symbol'):source=target_source
            else:
                restored=await w.library_api(p,'restore',tab_id=row['tab_id'])
                if not isinstance(restored,dict) or restored.get('accepted') is not True:
                    raise ValueError('Scoped schematic activation was not confirmed')
                current=await w.library_api(p,'current')
                if current.get('uuid')!=row['document_id'] or current.get('tabId')!=row['tab_id']:
                    raise ValueError('Scoped schematic editor identity changed')
                source=await w.api({**p,'document_id':row['document_id'],'project_id':row['project_id']},
                                   'sys_FileManager.getDocumentSource')
            documents[row['tab_id']]={'source':source,'fingerprint':_scope_source_fingerprint(source,row)}
    finally:
        restored=await w.library_api(p,'restore',tab_id=target['tab_id'])
        if not isinstance(restored,dict) or restored.get('accepted') is not True:
            raise ValueError('Symbol focus restoration after scope capture was not confirmed')
    return {'scope':scope,'documents':documents}


def _scope_signature(captured):
    if not isinstance(captured,dict) or not isinstance(captured.get('scope'),list) or not isinstance(captured.get('documents'),dict):
        raise ValueError('Symbol edit plan has no verified save scope; create a fresh plan')
    return {'scope':captured['scope'],
            'fingerprints':{key:row['fingerprint'] for key,row in captured['documents'].items()}}


async def _edit_support(w, p, identity):
    libraries = await w.library_api(p, 'libraries')
    if not isinstance(libraries, dict) or libraries.get('personal_library') != identity['libraryUuid']:
        raise ValueError('Existing symbol edits require the current personal library')
    host = await w.api(p, 'sys_Environment.getEditorCurrentVersion')
    if not isinstance(host, str) or not re.match(r'^4\.1\.78(?:\.|$)', host):
        raise ValueError('Existing symbol source editing requires the current verified host 4.1.78')
    return host


def _source_edit_evidence(captured, identity, host):
    """Bind write support to the current V4 source, not a version check alone."""
    rows=source_identity(captured['editor']['source'],identity['uuid'])
    head=next(row['properties'] for row in rows if row['key'][0]=='DOCHEAD')
    if head.get('editVersion')!='4.1.78':
        raise ValueError('Current symbol source editVersion is not the verified 4.1.78 format')
    if any(pin['coordinate_fields']!=['x','y'] for pin in captured['pins']):
        raise ValueError('Current symbol source does not use the verified V4 x/y pin coordinates')
    return {'host_version':host,'source_edit_version':head['editVersion'],
            'source_type':'SYMBOL','coordinate_fields':['x','y'],
            'pin_count':len(captured['pins']),
            'public_geometry':'source X, negative source Y, source rotation plus 180 degrees'}


async def _restore(w, p, current, warnings):
    if current and current.get('tabId'):
        try:
            restored = await w.library_api({key: value for key, value in p.items() if key != '_job_id'},
                                           'restore', tab_id=current['tabId'])
            if not isinstance(restored, dict) or restored.get('accepted') is not True:
                raise ValueError('Host did not confirm focus restoration')
        except Exception as error:
            warnings.append(f'Could not restore previous editor focus: {error}')


async def _preview(w, p, identity, warnings):
    try:
        picture = await w.library_api(p, 'render', **identity)
        if not isinstance(picture, dict) or picture.get('kind') not in ('file', 'blob') or not picture.get('base64'):
            raise ValueError('Native symbol image unavailable')
        return w.store.save('symbol-native-preview', picture)
    except (ValueError, RuntimeError, TimeoutError) as error:
        warnings.append(str(error))
        return None


async def inspect(w, p):
    identity = _identity(p)
    offset, limit = p.get('offset', 0), p.get('limit', 50)
    if (isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
            or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100):
        raise ValueError('Pin inspection requires offset >= 0 and limit 1..100')
    current = await w.library_api(p, 'current')
    warnings = []
    try:
        await w.library_api(p, 'open', **identity)
        captured = await _read(w, p, identity)
        key = w.store.save('symbol-inspection', captured)
        image = await _preview(w, p, identity, warnings)
        return {'uuid': identity['uuid'], 'library_uuid': identity['libraryUuid'], 'artifact_id': key,
                'source_fingerprint': captured['source_fingerprint'], 'pin_count': len(captured['pins']),
                'pins': captured['pins'][offset:offset + limit], 'offset': offset,
                'next_offset': offset + limit if offset + limit < len(captured['pins']) else None,
                'image_artifact_id': image, 'warnings': warnings, 'limitations': LIMITATIONS}
    finally:
        await _restore(w, p, current, warnings)


async def plan(w, p):
    identity = _identity(p)
    host=await _edit_support(w, p, identity)
    current = await w.library_api(p, 'current')
    warnings = []
    try:
        await w.library_api(p, 'open', **identity)
        captured = await _read(w, p, identity)
        host_evidence=_source_edit_evidence(captured,identity,host)
        scope=await _clean_tabs(w, p, captured['editor']['current']['tabId'])
        save_scope=await _capture_save_scope(w,p,scope,captured['editor']['source'])
        if await _clean_tabs(w,p,captured['editor']['current']['tabId'])!=scope:
            raise ValueError('Symbol save scope changed during planning')
        patched, details = prepare_patch(captured['editor']['source'], identity['uuid'], p.get('updates'))
        record = {'schema': SCHEMA, 'session': p['session'], 'library_uuid': identity['libraryUuid'],
                  'uuid': identity['uuid'], 'created_at': now(), 'captured': captured,
                  'updates': deepcopy(p['updates']), 'patched_source': patched, 'details': details,
                  'source_fingerprint': captured['source_fingerprint'],
                  'host_evidence':host_evidence,
                  'save_scope':save_scope,
                  'expected_fingerprint': source_fingerprint(patched, identity['uuid'])}
        record['plan_hash'] = fingerprint(record)
        key = w.store.save('symbol-edit-plan', record)
        return {'state': 'planned', 'plan_id': key, 'uuid': identity['uuid'],
                'library_uuid': identity['libraryUuid'], 'source_fingerprint': record['source_fingerprint'],
                'expected_fingerprint': record['expected_fingerprint'], **details,
                'host_evidence':host_evidence,
                'image_artifact_id': await _preview(w, p, identity, warnings),
                'image_scope': 'Current native symbol before edits; review the explicit before/after changes for the proposed edit.',
                'warnings': warnings, 'limitations': LIMITATIONS}
    finally:
        await _restore(w, p, current, warnings)


def saved(w, key):
    record = w.store.get(key)
    if not matches_schema(record.get('schema'), SCHEMA) or record.get('plan_hash') != fingerprint({k: v for k, v in record.items() if k != 'plan_hash'}):
        raise ValueError('Invalid saved symbol edit plan')
    return record


async def apply(w, p):
    key = p['plan_id']
    record = saved(w, key)
    previous = w.store.library_run(key)
    if previous:
        return {**previous, 'replayed': False, 'current_state_verified': False}
    if p['session'] != record['session']:
        raise ValueError('Symbol edit plan belongs to another EDA session')
    identity = _identity(record)
    # Generic API calls carry the symbol's exact document identity for the
    # extension postcondition. Library APIs independently check the full pair.
    p = {**p, 'library_uuid': record['library_uuid']}
    host=await _edit_support(w, p, identity)
    if record.get('host_evidence',{}).get('host_version')!=host:
        raise ValueError('Symbol edit plan has no matching current-host evidence; create a fresh plan')
    current = await w.library_api(p, 'current')
    warnings = []
    receipt = None
    try:
        await w.library_api(p, 'open', **identity)
        p = {**p, 'document_id': record['uuid']}
        before = await _read(w, p, identity)
        if _source_edit_evidence(before,identity,host)!=record['host_evidence']:
            raise ValueError('Symbol source support evidence changed since the plan; no write was made')
        if (before['source_fingerprint'] != record['source_fingerprint']
                or _metadata(before['metadata'], identity) != _metadata(record['captured']['metadata'], identity)):
            raise ValueError('Symbol source or metadata changed since the plan; no write was made')
        scope=await _clean_tabs(w, p, before['editor']['current']['tabId'])
        save_scope=await _capture_save_scope(w,p,scope,before['editor']['source'])
        if _scope_signature(save_scope)!=_scope_signature(record.get('save_scope',{})):
            raise ValueError('Symbol save scope or schematic source changed since the plan; no write was made')
        exported = await w.library_api(p, 'export', **identity)
        export_check = inspect_library_export(exported, 'symbol', identity['uuid'], identity['libraryUuid'])
        backup = w.store.save('symbol-edit-backup', before)
        export_backup = w.store.save('symbol-edit-backup-export', exported)
        scope_backup=w.store.save('symbol-edit-save-scope-backup',save_scope)
        # Read again after export/backup so an edit during preflight cannot be
        # silently replaced. There are no automatic source-write retries.
        fresh = await _read(w, p, identity)
        if (_source_edit_evidence(fresh,identity,host)!=record['host_evidence']
                or fresh['source_fingerprint'] != record['source_fingerprint']
                or _metadata(fresh['metadata'], identity) != _metadata(before['metadata'], identity)):
            raise ValueError('Symbol source changed during backup; no write was made')
        if (await _clean_tabs(w,p,fresh['editor']['current']['tabId'])!=scope
                or _scope_signature(await _capture_save_scope(w,p,scope,fresh['editor']['source']))!=_scope_signature(save_scope)
                or await _clean_tabs(w,p,fresh['editor']['current']['tabId'])!=scope):
            raise ValueError('Symbol save scope changed during backup; no write was made')
        dispatch_before=await _read(w,p,identity)
        if (dispatch_before['source_fingerprint']!=record['source_fingerprint']
                or _metadata(dispatch_before['metadata'],identity)!=_metadata(before['metadata'],identity)):
            raise ValueError('Symbol changed during save-scope capture; no write was made')
        receipt = {'state': 'applying', 'plan_id': key, 'uuid': identity['uuid'],
                   'library_uuid': identity['libraryUuid'], 'backup_artifact_id': backup,
                   'backup_export_artifact_id': export_backup, 'backup_export_verification': export_check,
                   'warnings': warnings, 'current_state_verified': False, 'stage': 'source_write_intent',
                   'changes': record['details']['changes'], 'limitations': LIMITATIONS}
        receipt['host_evidence']=record['host_evidence']
        receipt['save_scope_backup_artifact_id']=scope_backup
        w.store.library_run(key, receipt)
        try:
            accepted = await w.api(p, 'lib_Symbol.updateDocumentSource',
                                   [identity['uuid'], identity['libraryUuid'], record['patched_source']])
            if accepted is not True:
                raise ValueError('Host did not confirm symbol source replacement')
            changed = await _read(w, p, identity)
            if (_source_edit_evidence(changed,identity,host)!=record['host_evidence']
                    or changed['source_fingerprint'] != record['expected_fingerprint']):
                raise ValueError('Changed symbol source differs from explicit edits or unmodified remainder')
            expected_scope=deepcopy(save_scope)
            expected_scope['documents'][changed['editor']['current']['tabId']]={
                'source':record['patched_source'],'fingerprint':record['expected_fingerprint']}
            if (await _clean_tabs(w,p,changed['editor']['current']['tabId'],allow_target_dirty=True)!=scope
                    or _scope_signature(await _capture_save_scope(w,p,scope,changed['editor']['source']))!=_scope_signature(expected_scope)
                    or await _clean_tabs(w,p,changed['editor']['current']['tabId'],allow_target_dirty=True)!=scope):
                raise ValueError('Symbol save scope changed before Save All; no save was made')
            save_before=await _read(w,p,identity)
            if (save_before['source_fingerprint']!=record['expected_fingerprint']
                    or _metadata(save_before['metadata'],identity)!=_metadata(before['metadata'],identity)):
                raise ValueError('Symbol changed during save-scope capture; no save was made')
            receipt['stage'] = 'save_intent'
            w.store.library_run(key, receipt)
            if await w.api(p, 'sch_Document.save') is not True:
                raise ValueError('Host did not confirm symbol persistence')
            saved_editor=await _read(w,p,identity)
            if (await _clean_tabs(w,p,saved_editor['editor']['current']['tabId'])!=scope
                    or _scope_signature(await _capture_save_scope(w,p,scope,saved_editor['editor']['source']))!=_scope_signature(expected_scope)
                    or await _clean_tabs(w,p,saved_editor['editor']['current']['tabId'])!=scope):
                raise ValueError('Scoped source changed during Save All; close was not attempted')
            receipt['save_scope_verified']=True
            persisted = await w.library_api(p, 'export', **identity)
            persisted_check = inspect_library_export(persisted, 'symbol', identity['uuid'], identity['libraryUuid'])
            planned_pins, _ = inspect_pins(record['patched_source'], identity['uuid'])
            wanted = Counter((pin['number'], pin['name']) for pin in planned_pins)
            actual = Counter((pin['number'], pin.get('name')) for part in persisted_check['parts'] for pin in part['pins'])
            if actual != wanted:
                raise ValueError('Independent export does not contain the planned saved pins')
            receipt['saved_export_artifact_id'] = w.store.save('symbol-edit-saved-export', persisted)
            await _clean_tabs(w, p, changed['editor']['current']['tabId'])
            if (await w.library_api(p, 'close', **identity)).get('accepted') is not True:
                raise ValueError('Host did not close the saved symbol editor')
            await w.library_api(p, 'open', **identity)
            reopened = await _read(w, p, identity)
            if (_source_edit_evidence(reopened,identity,host)!=record['host_evidence']
                    or reopened['source_fingerprint'] != record['expected_fingerprint']
                    or _metadata(reopened['metadata'], identity) != _metadata(before['metadata'], identity)):
                raise ValueError('Reopened symbol identity, metadata or full source differs from the plan')
            receipt.update(state='applied', stage='verified', current_state_verified=True,
                           source_fingerprint=reopened['source_fingerprint'],
                           after_artifact_id=w.store.save('symbol-edit-readback', reopened),
                           image_artifact_id=await _preview(w, p, identity, warnings),
                           verification={'saved_export_pins': True, 'reopened_source': True,
                                         'identity_preserved': True, 'unmodified_remainder': True})
        except BaseException as error:
            receipt.update(state='partial', error=f'{type(error).__name__}: {error}', current_state_verified=False)
            if isinstance(error, (JobCancelled, KeyboardInterrupt, SystemExit)) or not isinstance(error, Exception):
                raise
        finally:
            receipt['finished_at'] = now()
            w.store.library_run(key, receipt)
        return receipt
    finally:
        await _restore(w, p, current, warnings)
        if receipt is not None:
            w.store.library_run(key, receipt)
