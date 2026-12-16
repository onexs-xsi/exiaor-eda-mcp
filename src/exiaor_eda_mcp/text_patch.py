"""Apply a bounded TEXT-only patch through the native transactional source API."""
from copy import deepcopy
import json
import math
import re

from .document_source import parse_source, content_fingerprint
from .store import now
from .schematic_fonts import font_units


_MAX_SOURCE = 4 * 1024 * 1024
_MAX_TARGETS = 500
_STYLES = {'bold': 'fontWeight', 'italic': 'italic', 'underline': 'underline'}


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate source JSON fields cannot be patched safely')
        value[key] = item
    return value


def _constant(value):
    raise ValueError('Non-finite source JSON cannot be patched safely')


def source_records(source):
    """Preserve each record's original bytes, excluding its native separator."""
    if not isinstance(source, str) or not source or len(source) > _MAX_SOURCE:
        raise ValueError('A bounded current native document source is required')
    decoder = json.JSONDecoder(object_pairs_hook=_object, parse_constant=_constant)
    result = []
    identities = set()
    for line in source.split('\n'):
        raw = line.removesuffix('\r')
        if not raw.strip():
            continue
        raw = raw.removesuffix('|')
        if len(raw) > 256 * 1024 or len(result) >= 100_000:
            raise ValueError('Native source exceeds the bounded record limit')
        try:
            start = len(raw) - len(raw.lstrip())
            header, end = decoder.raw_decode(raw, start)
            while end < len(raw) and raw[end].isspace():
                end += 1
            if raw[end:end + 2] != '||':
                raise ValueError('Unsupported native record boundary')
            payload_start = end + 2
            while payload_start < len(raw) and raw[payload_start].isspace():
                payload_start += 1
            props, tail = decoder.raw_decode(raw, payload_start)
            if raw[tail:].strip():
                raise ValueError('Unexpected content after a native source record')
        except (json.JSONDecodeError, RecursionError) as error:
            raise ValueError('Unsupported native source JSON') from error
        if not isinstance(header, dict) or not isinstance(header.get('type'), str) or not isinstance(props, dict):
            raise ValueError('Only complete native object records can be patched')
        key = (header['type'], header.get('id'))
        if not isinstance(key[1], (str, type(None))) or key in identities:
            raise ValueError('Duplicate or ambiguous native source identities')
        identities.add(key)
        result.append({'key': key, 'header': header, 'properties': props, 'raw': raw, 'header_text': raw[:end]})
    if not result:
        raise ValueError('Current native source is empty')
    return result


def prepare_text_patch(source, document_id, updates, delete_ids):
    if (not isinstance(updates, list) or not isinstance(delete_ids, list)
            or not 1 <= len(updates) + len(delete_ids) <= _MAX_TARGETS):
        raise ValueError('Provide 1..500 explicit TEXT updates/deletions')
    records = source_records(source)
    heads = [row for row in records if row['key'][0] == 'DOCHEAD']
    if (len(heads) != 1 or heads[0]['properties'].get('uuid') != document_id
            or heads[0]['properties'].get('docType') not in ('SCH_PAGE', 'SCH')):
        raise ValueError('TEXT patch requires the exact schematic page source')
    by_id = {}
    for row in records:
        identity = row['key'][1]
        if identity is not None:
            if identity in by_id:
                raise ValueError('A source ID belongs to multiple record types')
            by_id[identity] = row
    targets, changes, deleted = set(), {}, []
    def select(identity):
        if not isinstance(identity, str) or not identity or len(identity) > 128:
            raise ValueError('Each TEXT target requires an explicit bounded primitive_id')
        if identity in targets:
            raise ValueError('TEXT targets must be unique and cannot be both updated and deleted')
        if identity not in by_id or by_id[identity]['key'][0] != 'TEXT':
            raise ValueError('Targets must be existing TEXT records, never attributes or components')
        targets.add(identity)
    for change in updates:
        if (not isinstance(change, dict) or set(change) - {'primitive_id', 'content', 'x', 'y', 'fontSize', *_STYLES}
                or len(change) < 2):
            raise ValueError('TEXT updates support only primitive_id with content/x/y/fontSize/bold/italic/underline')
        identity = change.get('primitive_id')
        select(identity)
        props = deepcopy(by_id[identity]['properties'])
        for field, key in _STYLES.items():
            if field in change:
                if type(change[field]) is not bool:
                    raise ValueError(f'TEXT {field} must be a boolean')
                props[key] = change[field]
        if 'fontSize' in change:
            size = font_units(change['fontSize'])
            # Native source writes 12.0 as 12, just like integral coordinates.
            props['fontSize'] = int(size) if size.is_integer() else size
        if 'content' in change:
            value = change['content']
            if not isinstance(value, str) or len(value) > 32_768:
                raise ValueError('TEXT content must be a string of at most 32768 characters')
            try:
                value.encode('utf-8')
            except UnicodeError as error:
                raise ValueError('TEXT content contains an unpaired Unicode surrogate') from error
            props['value'] = value
        for field in ('x', 'y'):
            if field not in change:
                continue
            value = change[field]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError('TEXT coordinates must be finite numbers, not booleans')
            # Current source loader emits exact integral coordinates as JSON
            # integers. Preserve precision; canonicalize 170.0 to 170 only.
            if isinstance(value,float) and value.is_integer():value=int(value)
            props[field] = value if field == 'x' else -value
        changes[identity] = props
    for identity in delete_ids:
        select(identity)
        deleted.append(identity)
    result = []
    for row in records:
        identity = row['key'][1]
        if identity in deleted:
            continue
        result.append(row['header_text'] + '||' + json.dumps(changes[identity], ensure_ascii=False, separators=(',', ':'), allow_nan=False)
                      if identity in changes else row['raw'])
    patched = '|\n'.join(result)
    if len(patched) > _MAX_SOURCE:
        raise ValueError('Patched source exceeds the bounded native source limit')
    return patched, {'updated_ids': list(changes), 'deleted_ids': deleted}


async def apply_text_patch(workflows, p):
    expected = p.get('expected_fingerprint')
    if not isinstance(expected, str) or not re.fullmatch('[a-f0-9]{64}', expected):
        raise ValueError('A current schematic snapshot fingerprint is required')
    target = {**p, 'kind': 'sch'}
    document = await workflows.check_target(target)
    if document.get('documentType') != 1:
        raise ValueError('TEXT patch is restricted to schematic pages')
    before = await workflows.capture(target)
    if before['fingerprint'] != expected:
        raise ValueError('Current document differs from expected_fingerprint; no TEXT write was made')
    from . import schematic_project_evidence, source_handoff
    verification = schematic_project_evidence.mode(p)
    embedded = None
    recovery=p.get('reconcile_artifact_id')
    if recovery:
        if p.get('updates') or p.get('delete_ids'):raise ValueError('Partial source reconciliation cannot repeat TEXT edits')
        prior=workflows.store.get(recovery)
        if (prior.get('state')!='partial' or prior.get('native_accepted') is not True or prior.get('write_attempted') is not True
                or prior.get('document')!=before['document'] or prior.get('fingerprint')!=expected
                or prior.get('verification', 'folder') != verification
                or not prior.get('requested_source_artifact_id') or not prior.get('readback_artifact_id')):
            raise ValueError('Reconcile requires the exact observed partial TEXT handoff')
        observed=workflows.store.get(prior['readback_artifact_id'])
        if observed.get('fingerprint')!=expected:raise ValueError('Partial source evidence differs')
        requested=workflows.store.get(prior['requested_source_artifact_id'])
        requested_source=requested['source']
        # Reconcile an already-observed integral TEXT serializer change without
        # writing source or repeating the original edit.
        if prior.get('updated_ids'):
            rows=source_records(requested_source)
            for row in rows:
                if row['key'][0]=='TEXT' and row['key'][1] in prior['updated_ids']:
                    for field in ('x','y'):
                        value=row['properties'].get(field)
                        if isinstance(value,float) and value.is_integer():row['properties'][field]=int(value)
                    source_handoff._replace(row)
            requested_source=source_handoff._text(rows)
        patched,hydrations=source_handoff.reconcile_candidate(requested_source,before['source'],await workflows.api(target,'sch_PrimitiveComponent.getAll'))
        details={'updated_ids':[],'deleted_ids':[],'reconciled_artifact_id':recovery,'device_cache_hydrations':hydrations}
    else:
        patched, details = prepare_text_patch(before['source'], p['document_id'], p.get('updates', []), p.get('delete_ids', []))
        patched,hydrations,embedded=await source_handoff.prepare(workflows,target,patched)
        if embedded:
            details['embedded_devices'] = embedded
        details['device_cache_hydrations']=hydrations
    planned = parse_source(patched, before['document'], 'sch')
    wanted = content_fingerprint(planned)
    backup_id = workflows.store.save('document-backup', before)
    result = {'state': 'partial', 'document': before['document'], 'backup_id': backup_id,
              'expected_fingerprint': expected, 'target_fingerprint': wanted, 'verification': verification, **details,
              'write_attempted': False, 'current_state_verified': False, 'persistence_verified': False,
              'requires_save_reopen': True, 'started_at': now(),
              'verification_scope': 'Current editor source; save/reopen validation is a separate required check',
              'recovery': 'No automatic replay or rollback. Backup is evidence; do not restore over newer component/network changes.'}
    try:
        await workflows.check_target(target)
        latest = await workflows.capture(target)
        if latest['fingerprint'] != expected:
            raise ValueError('Document changed during TEXT preflight; no write was made')
        if embedded:
            from . import embedded_devices
            await embedded_devices.recheck(workflows, target, latest['source'], embedded)
            final = await workflows.capture(target)
            # The shared fingerprint may omit redundant device caches. Refuse
            # even a cache-only change during the independent native reads.
            if final['fingerprint'] != expected or source_handoff.display_repairs(before['source'], final['source']):
                raise ValueError('Source changed during embedded identity checks')
        await workflows.check_target(target)
        if wanted == expected:
            result.update(state='unchanged', fingerprint=expected, current_state_verified=True, requires_save_reopen=False)
        elif recovery:
            # The prior source writer has already run. Reconcile only its
            # independently proven representations/display flags; never reload
            # source or repeat TEXT edits merely to get another acknowledgement.
            result.update(write_attempted=True,source_write_attempted=False)
            result['attempt_artifact_id']=workflows.store.save('document-text-reconcile-attempt',result)
            after,proof,effective=await source_handoff.finish(workflows,target,patched,before,references=hydrations)
            result.update(state='reconciled',source_handoff=proof,current_state_verified=True,fingerprint=after['fingerprint'],
                effective_target_fingerprint=content_fingerprint(parse_source(effective,before['document'],'sch')),
                readback_artifact_id=workflows.store.save('document-text-patch-readback',after))
            if result['effective_target_fingerprint']!=after['fingerprint']:raise ValueError('Reconciled source fingerprint differs')
        else:
            request_artifact = workflows.store.save('document-text-patch-source', {'source': patched, 'document': before['document'], **details})
            result.update(write_attempted=True, requested_source_artifact_id=request_artifact)
            # Persist the write boundary before calling the native source writer.
            result['attempt_artifact_id'] = workflows.store.save('document-text-patch-attempt', result)
            write_error = None
            try:
                accepted = await workflows.api(target, 'sys_FileManager.setDocumentSource', [patched])
                result['native_accepted'] = accepted is True
                if accepted is not True:
                    write_error = 'Native source update was not acknowledged; no write retry was made'
            except Exception as error:
                result['native_accepted'] = False
                write_error = f'{type(error).__name__}: {error}'
            if write_error:
                result['native_error'] = write_error
            await workflows.check_target(target)
            after = await workflows.capture(target)
            result['readback_artifact_id'] = workflows.store.save('document-text-patch-readback', after)
            result['fingerprint'] = after['fingerprint']
            if not write_error:
                try:
                    after,proof,effective=await source_handoff.finish(
                        workflows,target,patched,after,references=hydrations,embedded=embedded)
                except ValueError as error:raise ValueError('Full source readback differs from the TEXT-only patch: '+str(error)) from error
                result['source_handoff']=proof
            result['readback_artifact_id'] = workflows.store.save('document-text-patch-readback', after)
            result['fingerprint'] = after['fingerprint']
            # This compares the entire record set and every property, ignoring
            # only export clocks/tickets through the shared snapshot fingerprint.
            # Thus unrelated components, pins, wires, attributes and TEXT remain
            # checked even if the native serializer reorders records/JSON keys.
            effective_wanted=content_fingerprint(parse_source(effective,before['document'],'sch')) if not write_error else wanted
            result['effective_target_fingerprint']=effective_wanted
            result['current_state_verified'] = after['fingerprint'] == effective_wanted
            if write_error:
                raise RuntimeError(write_error)
            if not result['current_state_verified']:
                raise ValueError('Full source readback differs from the TEXT-only patch; no rollback or retry was made')
            result['state'] = 'patched'
    except Exception as error:
        result['error'] = f'{type(error).__name__}: {error}'
    result['finished_at'] = now()
    return {**result, 'artifact_id': workflows.store.save('document-text-patch-result', result)}
