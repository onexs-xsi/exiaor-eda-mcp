"""Remove only journaled test library assets, preserving backups and uncertain writes.

This is intentionally not a generic library-delete API.  The creation receipt and
native plan marker establish ownership; library searches only check references.
"""
import asyncio
import base64
import binascii
from copy import deepcopy

from .library_identity import matches_schema, has_marker
from .store import now


_KINDS = ('device', 'symbol', 'footprint')
_MAX_PAGES = 10
_READ_DELAYS = (0, .15, .35)
_MAX_EXPORT_BYTES = 12 * 1024 * 1024


def _key(identity):
    return ':'.join(identity[k] for k in ('kind', 'libraryUuid', 'uuid'))


def _identities(plan, receipt):
    spec = plan['spec']
    groups = [(plan['library_uuid'], receipt.get('assets', {}))]
    copies = receipt.get('project_copies', [])
    if not isinstance(copies, list) or len(copies) > 10:
        raise ValueError('Invalid bounded project-copy receipt')
    for copy in copies:
        if not isinstance(copy, dict):
            raise ValueError('Invalid project-copy receipt')
        groups.append((copy.get('libraryUuid'), copy.get('assets')))
    identities = {}
    for library, assets in groups:
        if not isinstance(library, str) or not library or not isinstance(assets, dict):
            raise ValueError('Cleanup requires explicit recorded library identities')
        for kind, asset in assets.items():
            if kind not in _KINDS or not isinstance(asset, dict):
                raise ValueError('Cleanup receipt contains an unknown asset kind')
            generated=spec.get('kind') == 'device' if kind == 'device' else kind in spec
            if not generated and kind in ('symbol','footprint') and library==plan['library_uuid']:
                # A reference is never owned merely because it was selected.
                # Device.create can, however, produce a distinct personal copy.
                # Require both the native creation candidate and the completed
                # Python geometry/marker journal before admitting that copy.
                entry=(receipt.get('association_localization') or {}).get(kind)
                device=(receipt.get('assets') or {}).get('device') or {}
                candidate=(device.get('localization_candidates') or {}).get(kind)
                local={'uuid':asset.get('uuid'),'libraryUuid':asset.get('libraryUuid')}
                source=spec.get(kind+'_ref')
                generated=(spec.get('kind')=='device' and isinstance(source,dict) and source!=local
                    and isinstance(entry,dict) and entry.get('newly_created') is True
                    and entry.get('source_ref')==source and entry.get('local_ref')==local
                    and isinstance(entry.get('verification'),dict) and entry['verification'].get('verified') is True
                    and isinstance(entry.get('mark_confirmed_at'),str) and bool(entry['mark_confirmed_at'])
                    and isinstance(candidate,dict) and candidate.get('newly_created') is True
                    and candidate.get('kind')==kind and candidate.get('source_ref')==source
                    and candidate.get('uuid')==local['uuid'] and candidate.get('libraryUuid')==library
                    and asset.get('source_ref')==source and asset.get('origin')=='native-device-localization')
            if not generated:
                raise ValueError('Referenced library assets are never cleanup candidates')
            if (asset.get('kind') != kind or asset.get('libraryUuid') != library
                    or not isinstance(asset.get('uuid'), str) or not asset['uuid']):
                raise ValueError('Cleanup asset identity differs from its creation receipt')
            identity = {k: asset[k] for k in ('kind', 'libraryUuid', 'uuid')}
            key = _key(identity)
            if key in identities:
                raise ValueError('Cleanup receipt repeats an asset identity')
            identities[key] = identity
    return identities


def _metadata(value, identity):
    if (not isinstance(value, dict) or value.get('uuid') != identity['uuid']
            or value.get('libraryUuid') != identity['libraryUuid']):
        raise ValueError('Native cleanup metadata identity differs')
    return value


def _backup_file(value):
    if not isinstance(value, dict) or value.get('kind') != 'file':
        raise ValueError('Cleanup requires an independent native file backup')
    encoded = value.get('base64')
    if not isinstance(encoded, str) or len(encoded) > 4 * ((_MAX_EXPORT_BYTES + 2) // 3):
        raise ValueError('Cleanup export is missing or exceeds the backup limit')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError('Cleanup export has invalid base64') from error
    if (not raw or len(raw) > _MAX_EXPORT_BYTES
            or 'size' in value and value['size'] != len(raw)):
        raise ValueError('Cleanup export is empty or its size differs')


def _association(meta, kind, library):
    association = meta.get('association')
    if not isinstance(association, dict):
        raise ValueError('Cannot inspect another device\'s library associations')
    value = association.get(kind)
    if value is not None:
        if not isinstance(value, dict) or 'uuid' not in value:
            raise ValueError('Another device has an unrecognized library association')
        ref_library = value.get('libraryUuid', library)
        if not isinstance(ref_library, str) or not ref_library:
            raise ValueError('Another device has an ambiguous association library')
        uuid = value['uuid']
        flat_key = kind + 'Uuid'
        # Native lib_Device.get represents no footprint in two observed forms:
        # both UUID fields are "", or both are null.  Empty nested objects alone
        # do not prove absence, and a conflicting nonempty flat UUID must block.
        if uuid in ('', None):
            if flat_key in association and association[flat_key] == uuid:
                return None
            raise ValueError('Another device has an ambiguous empty library association')
        if not isinstance(uuid, str):
            raise ValueError('Another device has an unrecognized library association')
        if flat_key in association and association[flat_key] != uuid:
            raise ValueError('Another device has conflicting library association UUIDs')
        if kind + 'LibraryUuid' in association and association[kind + 'LibraryUuid'] != ref_library:
            raise ValueError('Another device has conflicting association libraries')
        return ref_library, uuid
    uuid = association.get(kind + 'Uuid')
    if uuid in (None, ''):
        return None
    if not isinstance(uuid, str):
        raise ValueError('Another device has an ambiguous association UUID')
    ref_library = association.get(kind + 'LibraryUuid', library)
    if not isinstance(ref_library, str) or not ref_library:
        raise ValueError('Another device has an ambiguous association library')
    return ref_library, uuid


async def remove_test_assets(workflows, p):
    """Delete a test plan's owned assets once, verifying absence on every rerun.

    ``project_copies`` is an optional explicit receipt of imported test-project
    assets.  The caller must establish those copies' provenance before recording
    them.  No names or search results are ever used to select deletion targets.
    """
    key = p['plan_id']
    plan = workflows.library_saved_plan(key)
    if not isinstance(plan.get('spec', {}).get('name'), str) or not plan['spec']['name'].casefold().startswith(('exiaor-eda-mcp_test_', 'otool_test_')):
        raise ValueError('Cleanup is restricted to exiaor-eda-mcp_Test_ creation plans')
    original = workflows.store.library_run(key)
    if (not isinstance(original, dict) or original.get('plan_id') != key
            or original.get('library_uuid') != plan['library_uuid']
            or original.get('spec_hash') != plan['spec_hash']):
        raise ValueError('Cleanup requires the matching persisted creation receipt')
    receipt = deepcopy(original)
    identities = _identities(plan, receipt)
    attempted_creates = receipt.get('attempted_creates', [])
    if (not isinstance(attempted_creates, list)
            or any(kind not in _KINDS for kind in attempted_creates)):
        raise ValueError('Invalid recorded creation attempts; cleanup cannot prove completeness')
    pending_creates = set(attempted_creates)
    stage = receipt.get('stage', '')
    if isinstance(stage, str) and stage.startswith('creating_'):
        pending_creates.add(stage.removeprefix('creating_'))
    if pending_creates - set(receipt.get('assets', {})):
        # Do not retire the creation plan: explicit creation recovery may still
        # reconcile an already-created tagged object with its missing UUID.
        raise ValueError('A previous create outcome has no recorded asset UUID; recover or inspect its identity before cleanup')
    cleanup = receipt.setdefault('cleanup', {'schema': 'exiaor-eda-mcp-library-cleanup-v1', 'assets': {}, 'started_at': now()})
    if not matches_schema(cleanup.get('schema'), 'exiaor-eda-mcp-library-cleanup-v1') or not isinstance(cleanup.get('assets'), dict):
        raise ValueError('Invalid cleanup journal')
    if set(cleanup['assets']) - set(identities):
        raise ValueError('Cleanup targets changed after the journal was recorded')
    for identity_key, identity in identities.items():
        record = cleanup['assets'].setdefault(identity_key, {'identity': identity})
        if not isinstance(record, dict) or record.get('identity') != identity:
            raise ValueError('Cleanup journal identity differs from the receipt')

    def journal(stage):
        receipt['stage'] = stage
        workflows.store.library_run(key, receipt)

    async def exists(identity):
        value = await workflows.library_api(p, 'exists', **identity)
        if not isinstance(value, dict) or type(value.get('exists')) is not bool:
            raise ValueError('Native asset absence was not established')
        return value['exists']

    async def confirm_absent(identity):
        last_error = None
        for delay in _READ_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            try:
                if not await exists(identity):
                    return True
                last_error = None
            except Exception as error:
                last_error = error
        if last_error:
            raise RuntimeError('Could not verify asset absence; no deletion retry was made') from last_error
        return False

    def confirmed(identity, status):
        record = cleanup['assets'][_key(identity)]
        record.update(status=status, deleted_confirmed_at=now())
        journal('cleanup_confirmed_' + identity['kind'])

    async def references(library, present):
        dependencies = {(i['kind'], i['uuid']) for i in present if i['libraryUuid'] == library and i['kind'] != 'device'}
        if not dependencies:
            return
        owned_devices = {i['uuid'] for i in identities.values() if i['libraryUuid'] == library and i['kind'] == 'device'}
        seen = set()
        for page in range(1, _MAX_PAGES + 1):
            rows = await workflows.library_api(p, 'search', kind='device', libraryUuid=library,
                                               classification=[], query='', page=page)
            if not isinstance(rows, list) or len(rows) > 100:
                raise ValueError('Cannot enumerate device references before cleanup')
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get('uuid'), str) or not row['uuid']
                        or row.get('libraryUuid', library) != library or row['uuid'] in seen):
                    raise ValueError('Device enumeration is ambiguous; cleanup was stopped')
                seen.add(row['uuid'])
                if row['uuid'] in owned_devices:
                    continue
                identity = {'kind': 'device', 'libraryUuid': library, 'uuid': row['uuid']}
                meta = _metadata(await workflows.library_api(p, 'get', **identity), identity)
                for kind in ('symbol', 'footprint'):
                    associated = _association(meta, kind, library)
                    if associated and associated[0] == library and (kind, associated[1]) in dependencies:
                        raise ValueError(f'{kind} {associated[1]} is referenced by another device {row["uuid"]}; cleanup refused')
            if len(rows) < 100:
                return
        raise ValueError('Device library exceeds the bounded cleanup reference check')

    receipt.update(state='deleting', current_state_verified=False)
    receipt.pop('error', None)
    journal('cleanup_preflight')
    try:
        present = []
        for identity in identities.values():
            record = cleanup['assets'][_key(identity)]
            if record.get('delete_attempted_at') or record.get('deleted_confirmed_at'):
                if not await confirm_absent(identity):
                    raise ValueError('A previously attempted or confirmed asset is present; no deletion retry was made')
                confirmed(identity, 'deleted' if record.get('delete_attempted_at') else 'already_absent')
                continue
            if not await exists(identity):
                confirmed(identity, 'already_absent')
                continue
            meta = _metadata(await workflows.library_api(p, 'get', **identity), identity)
            if not has_marker(meta.get('description'), key, plan):
                raise ValueError('Recorded asset no longer has this creation plan\'s ownership marker')
            # Native adoption independently verifies the marker and binds the exact
            # identity to the current extension runtime's owned-asset set.
            await workflows.library_api(p, 'adopt', **identity, plan_id=key)
            exported = await workflows.library_api(p, 'export', **identity)
            _backup_file(exported)
            artifact = workflows.store.save('library-cleanup-backup',
                {'identity': identity, 'metadata': meta, 'export': exported, 'created_at': now()})
            record.update(backup_artifact_id=artifact, status='backed_up')
            journal('cleanup_backed_up_' + identity['kind'])
            present.append(identity)
        for library in sorted({i['libraryUuid'] for i in present}):
            await references(library, present)
        for kind in _KINDS:
            for identity in (i for i in present if i['kind'] == kind):
                record = cleanup['assets'][_key(identity)]
                # Commit the attempt before crossing the native write boundary.
                record.update(delete_attempted_at=now(), status='delete_attempted')
                journal('cleanup_deleting_' + kind)
                try:
                    accepted = await workflows.library_api(p, 'delete', **identity)
                    if not isinstance(accepted, dict) or accepted.get('accepted') is not True:
                        raise RuntimeError('Native delete did not acknowledge acceptance')
                    record['accepted'] = True
                except Exception as error:
                    record['delete_error'] = f'{type(error).__name__}: {error}'
                journal('cleanup_verifying_' + kind)
                if not await confirm_absent(identity):
                    raise RuntimeError('Deleted asset is still present; outcome is uncertain and no deletion retry was made')
                confirmed(identity, 'deleted')
        receipt.update(state='deleted', finished_at=now(), current_state_verified=True,
                       usage='Deleted test assets: identities and component references are historical audit records and cannot be placed.')
        cleanup['finished_at'] = now()
        journal('cleanup_complete')
    except BaseException as error:
        receipt.update(state='delete_partial', error=f'{type(error).__name__}: {error}', finished_at=now())
        journal('cleanup_incomplete')
        if not isinstance(error, Exception):
            raise
        from .jobs import JobCancelled
        if isinstance(error, JobCancelled):
            raise
    return receipt
