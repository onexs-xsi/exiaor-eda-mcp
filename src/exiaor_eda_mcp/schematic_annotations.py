"""Guarded native updates of existing part annotations and wire labels."""
import asyncio
from collections import Counter
from copy import deepcopy
import math
import re

from . import eprj3, schematic_project_evidence as evidence
from .document_source import content_fingerprint
from .schematic_reopen import component_digest
from .schematic_save_scope import approved_tabs
from .text_patch import source_records


def validate(changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 32:
        raise ValueError('Provide 1..32 explicit annotation changes')
    seen = set()
    for change in changes:
        if (not isinstance(change, dict) or change.get('key') not in ('Designator', 'Name', 'NET')
                or any(not isinstance(change.get(k), str) or not 1 <= len(change[k]) <= 128
                       for k in ('primitive_id', 'parent_id')) or change['primitive_id'] in seen):
            raise ValueError('Use unique ATTR primitive_id, exact parent_id and Designator/Name/NET key')
        seen.add(change['primitive_id'])
        fields = change.keys() - {'key', 'primitive_id', 'parent_id'}
        if not fields or fields - {'value', 'x', 'y', 'valueVisible', 'keyVisible'}:
            raise ValueError('Only value, x, y, keyVisible and valueVisible are supported')
        if change['key'] == 'NET' and fields - {'x', 'y'}:
            raise ValueError('Only NET label movement is supported. The host can reveal hidden wire names on reopen')
        for field in fields:
            value = change[field]
            if field == 'value':
                if (not isinstance(value, str) or not 1 <= len(value) <= 128
                        or value.strip() != value or not value.isprintable()):
                    raise ValueError('Use a single printable annotation value')
                if change['key'] == 'Designator' and not re.fullmatch('[A-Za-z]{1,12}[1-9][0-9]{0,8}', value):
                    raise ValueError('Use a concrete designator such as R12')
            elif field in ('x', 'y'):
                if type(value) not in (int, float) or abs(value) > 1_000_000 or not math.isfinite(value):
                    raise ValueError('Use finite, bounded API coordinates')
            elif type(value) is not bool:
                raise ValueError('Use strict boolean visibility flags')


def plan(snapshot, native, changes):
    """Compute each exact intermediate fingerprint before issuing the first write."""
    validate(changes)
    records = source_records(snapshot['source'])
    ids = [r['key'][1] for r in records if r['key'][1] is not None]
    if len(set(ids)) != len(ids):
        raise ValueError('Ambiguous source identity')
    model = deepcopy(snapshot)
    parts = {part['PrimitiveId']: part for part in deepcopy(native)}
    attrs = {r['id']: r['properties'] for r in model['records'] if r['type'] == 'ATTR'}
    occurrences = Counter((a.get('parentId'), a.get('key')) for a in attrs.values())
    wires = {r['id'] for r in model['records'] if r['type'] == 'WIRE'}
    steps, renames = [], {}
    for change in changes:
        aid, parent, key = (change[k] for k in ('primitive_id', 'parent_id', 'key'))
        row = attrs.get(aid, {})
        if (row.get('parentId') != parent or row.get('key') != key or occurrences[parent, key] != 1
                or not isinstance(row.get('value'), str) or not row['value']):
            raise ValueError('Missing or ambiguous annotation ownership, value or key')
        reveal = False
        if key == 'NET':
            if parent not in wires:
                raise ValueError('Only wire NET display is supported')
        else:
            part = parts.get(parent, {})
            if part.get('ComponentType') in ('netflag', 'netport'):
                extra = change.keys() - {'primitive_id', 'parent_id', 'key', 'x', 'y'}
                null_flags = all(k in row and row[k] is None for k in ('valueVisible', 'keyVisible'))
                reveal = (part.get('ComponentType') == 'netport' and extra == {'valueVisible'}
                          and change['valueVisible'] is True
                          and (null_flags or row.get('valueVisible') is False)
                          and all(type(row.get(k)) in (int, float) and math.isfinite(row[k]) for k in ('x', 'y')))
                if (key != 'Name' or row['value'] != part.get('Net') or row['value'] != part.get('Name')
                        or (extra and not reveal)):
                    raise ValueError('Network marker Name supports position only or showing a positioned port label')
            elif part.get('ComponentType') != 'part' or part.get(key) != row['value']:
                raise ValueError('Expected an exact native part attribute')
        before = dict(row)
        fields = {}
        for k in change.keys() - {'key', 'primitive_id', 'parent_id'}:
            value = change[k]
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            stored = -value if k == 'y' else value
            if row.get(k) != stored:
                row[k] = stored
                fields[k] = value
        if not fields:
            raise ValueError('Each annotation must request an actual change')
        if 'value' in fields:
            parts[parent][key] = fields['value']
            if key == 'Designator':
                renames[parent] = (before['value'], fields['value'])
        steps.append(dict(id=aid, fields=fields, before=before, after=dict(row), reveal_port=reveal,
                          fingerprint=content_fingerprint(model)))
    return steps, renames, component_digest(list(parts.values()))


def _check_refs(index, group, doc, native, renames, cache=None):
    report = eprj3.inspect_eprj3(index, cache=cache, allow_empty=True)
    if report['state'] != 'complete' or sum((p['schematic'], p['id']) == (group, doc)
                                           for p in report['pages']) != 1:
        raise ValueError('Cannot establish complete local designator coverage')
    _check_conflicts(_saved_refs(report), doc, native, renames)


def _saved_refs(report):
    return [(page['id'], c['id'], c['ref'].casefold())
            for page in report['pages'] for c in page['components']]


def check_saved_designators(report, doc, changes):
    """Preflight copy renames before opening EDA. Repeat with native evidence during the job."""
    requested = [c for c in changes if c['key'] == 'Designator' and 'value' in c]
    if not requested:
        return
    existing = _saved_refs(report)
    local = {owner: ref for page, owner, ref in existing if page == doc}
    renames = {}
    for change in requested:
        owner = change['parent_id']
        if owner not in local or owner in renames:
            raise ValueError('Expected one saved component per designator change')
        renames[owner] = (local[owner], change['value'])
    _check_conflicts(existing, doc, [], renames)


def _check_conflicts(existing, doc, native, renames, *, updated=False):
    live = [(doc, c['PrimitiveId'], (c.get('Designator') or '').casefold()) for c in native]
    reserved = set()
    for pid, (old, new) in renames.items():
        if (((doc, pid, old.casefold()) not in existing and
             not (updated and (doc, pid, new.casefold()) in existing))
                or new.casefold() in reserved or any((page, owner) != (doc, pid)
                    and ref in (old.casefold(), new.casefold()) for page, owner, ref in existing + live)):
            raise ValueError('Conflicting or shared designator in the project')
        reserved.add(new.casefold())


async def _coverage(w, p, index, group, native, renames, *, updated=False):
    doc = p['document_id']
    if not evidence.from_export(p):
        return await asyncio.to_thread(_check_refs, index, group, doc, native, renames, p.get('_page_cache'))
    docs = await evidence.documents(w, p, index, group)
    tree = await w.api(p, 'dmt_Schematic.getAllSchematicsInfo')
    if not isinstance(tree, list) or not tree:
        raise ValueError('Missing project schematic inventory for designator review')
    opened = {}
    for item in tree:
        if (not isinstance(item, dict) or item.get('parentProjectUuid') != p['project_id']
                or not item.get('uuid') or not isinstance(item.get('page'), list)):
            raise ValueError('Invalid project schematic inventory')
        for sheet in item['page']:
            key = sheet.get('uuid') if isinstance(sheet, dict) else None
            if not key or key in opened or sheet.get('parentSchematicUuid') != item['uuid']:
                raise ValueError('Invalid page ownership in schematic inventory')
            opened[key] = item['uuid']
    if opened != {key: eprj3._meta(rows).get('schematic') for key, rows in docs['SCH_PAGE'].items()}:
        raise ValueError('Incomplete designator coverage in project export')
    existing = []
    for key, rows in docs['SCH_PAGE'].items():
        for owner, attrs in eprj3._attrs(rows, {'Designator'}).items():
            if 'Designator' in attrs:
                if owner not in rows['COMPONENT']:
                    raise ValueError('Unresolved designator in project export')
                existing.append((key, owner, attrs['Designator'].casefold()))
    _check_conflicts(existing, doc, native, renames, updated=updated)


def _native_row(step, phase):
    row = step[phase]
    # On a positioned port Name with both visibility flags explicitly null,
    # V4 exposes false in the Attribute API. Keep exact source fingerprints.
    if (step.get('reveal_port') and step['before']['valueVisible'] is None
            and step['before']['keyVisible'] is None):
        return dict(row, keyVisible=False, valueVisible=phase == 'after')
    return row


def _match(attr, aid, row):
    # V4 exposes wire NET attributes as Name. Only the source proves wire ownership.
    if (not isinstance(attr, dict) or attr.get('PrimitiveType') != 'Attribute'
            or attr.get('PrimitiveId') != aid or attr.get('ParentPrimitiveId') != row['parentId']
            or attr.get('Key') not in (('NET', 'Name') if row['key'] == 'NET' else (row['key'],))
            or attr.get('Value') != row['value'] or attr.get('KeyVisible') is not row.get('keyVisible')
            or attr.get('ValueVisible') is not row.get('valueVisible')
            or attr.get('X') != row.get('x') or attr.get('Y') != (-row['y'] if row.get('y') is not None else None)):
        raise ValueError('Native annotation does not match the exact source target')


def _view(row):
    """Return API coordinates for review, retaining exact nullable display flags."""
    return dict(value=row['value'], x=row.get('x'), y=-row['y'] if row.get('y') is not None else None,
                keyVisible=row.get('keyVisible'), valueVisible=row.get('valueVisible'))


async def preview(service, params):
    """Review the same native owner/value sequence used by annotation_apply."""
    from . import schematic_source_job as common
    w = service.workflows
    p, identity, group, opened, snapshot, parts, proof, _, _ = await common.inspect(w,params)
    steps, renames, _ = plan(snapshot, parts, p['changes'])
    if renames:
        index = await evidence.location(w,p)
        await _coverage(w,p,index,group,parts,renames)
    operations = []
    for step in steps:
        _match(await w.api(p, 'sch_PrimitiveAttribute.get', [step['id']]), step['id'], _native_row(step, 'before'))
        operations.append(dict(primitive_id=step['id'],parent_id=step['before']['parentId'],
                               key=step['before']['key'],before=_view(step['before']),after=_view(step['after'])))
    await common.check_preview(w,p,identity,group,opened,snapshot)
    return dict(state='planned', **common.preview_scope(p,opened,proof),
                fingerprint=snapshot['fingerprint'], schematic_id=group,
                target_fingerprint=steps[-1]['fingerprint'], changes=operations,
                component_count=len(parts), pin_count=proof['pin_count'], wire_count=proof['wire_count'],
                units='10mil', scope='Current page. No PCB synchronization. Apply using the same changes and fingerprint.')


async def apply(w, p, snapshot, native, group, checkpoint, exact_scope, progress):
    """Persist the write boundary before every call. Abort on any unplanned change."""
    steps, renames, wanted_parts = plan(snapshot, native, p['changes'])
    job = p['_job_id']
    index = await evidence.location(w, p)
    if renames:
        await _coverage(w, p, index, group, native, renames)
    for step in steps:
        _match(await w.api(p, 'sch_PrimitiveAttribute.get', [step['id']]), step['id'], _native_row(step, 'before'))
    original = await w.backup(p)
    expected = snapshot['fingerprint']
    if original['fingerprint'] != expected:
        raise ValueError('Page changed before annotation backup')
    progress.update(edit_backup_id=original['backup_id'], annotations_verified=0)
    w.service.jobs.update(job, edit_backup_id=original['backup_id'])
    for step in steps:
        aid = step['id']
        if (await exact_scope() != (group, approved_tabs(p))
                or await evidence.location(w, p) != index
                or (await w.capture(p))['fingerprint'] != expected):
            raise ValueError('Source, project or tab changed before annotation update')
        _match(await w.api(p, 'sch_PrimitiveAttribute.get', [aid]), aid, _native_row(step, 'before'))
        await w.check_target(p)
        progress.update(annotation_id=aid, next_fingerprint=step['fingerprint'])
        checkpoint('updating_annotation')
        result = await w.api(p, 'sch_PrimitiveAttribute.modify', [aid, step['fields']])
        _match(result, aid, _native_row(step, 'after'))
        _match(await w.api(p, 'sch_PrimitiveAttribute.get', [aid]), aid, _native_row(step, 'after'))
        observed = await w.capture(p)
        expected = step['fingerprint']
        if observed['fingerprint'] != expected:
            raise ValueError('Unexpected source change during annotation update. Inspect the backup before continuing')
        progress['annotations_verified'] += 1
        checkpoint('checking_annotation')
    actual = await w.api(p, 'sch_PrimitiveComponent.getAll')
    if component_digest(actual) != wanted_parts or await evidence.location(w, p) != index:
        raise ValueError('Unexpected component or project change after annotation update')
    if renames:
        await _coverage(w, p, index, group, actual, renames, updated=True)
    progress.pop('annotation_id')
    progress.pop('next_fingerprint')
    return observed, actual, renames, steps


async def readback(w, p, steps):
    for step in steps:
        _match(await w.api(p, 'sch_PrimitiveAttribute.get', [step['id']]), step['id'], _native_row(step, 'after'))
