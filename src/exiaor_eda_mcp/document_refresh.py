"""Verify a saved test page was actually closed, reopened and read back.

EDA 4.1.99 exposes project/document readiness. Require those native states,
exact public identity and two stable source/component reads. A ready model
alone does not establish persistence. Never replay close/open after failure.
"""
import asyncio
from copy import deepcopy

from .document_source import parse_source, content_fingerprint
from .lab_workflows import verify_saved_view
from .native_attribute_position import collect_attribute_position_proof, AttributePositionEvidenceError
from .store import fingerprint, now


WAIT_SECONDS = 8
POLL_INTERVAL = .1
MAX_POLLS = 60


def _plain(value):
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items() if key != '$handle'}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _tabs(tree):
    """Read only the documented recursive children/tabs shape and V3 type field."""
    if not isinstance(tree, dict):
        raise ValueError('Native tab inventory is unavailable')
    found, nodes = {}, 0

    def visit(node, depth=0):
        nonlocal nodes
        nodes += 1
        if depth > 30 or nodes > 500 or not isinstance(node, dict):
            raise ValueError('Native tab tree is invalid or exceeds its bound')
        children = node.get('children')
        entries = node.get('tabs')
        if children is not None:
            if not isinstance(children, list):
                raise ValueError('Native split-screen children are invalid')
            for child in children:
                visit(child, depth + 1)
        if entries is not None:
            if not isinstance(entries, list) or len(entries) > 500:
                raise ValueError('Native tab entries are invalid')
            for tab in entries:
                if not isinstance(tab, dict) or not isinstance(tab.get('tabId'), str) or not tab['tabId']:
                    raise ValueError('Native tab lacks its explicit tabId')
                if tab['tabId'] in found:
                    raise ValueError('Native tab identity is ambiguous')
                data = tab.get('data') or {}
                if not isinstance(data, dict):
                    raise ValueError('Native tab metadata is invalid')
                typ = tab.get('documentType', data.get('doctype'))
                if tab.get('documentType') is not None and data.get('doctype') is not None and typ != data['doctype']:
                    raise ValueError('Native tab document types disagree')
                found[tab['tabId']] = {'tab_id': tab['tabId'], 'type': typ,
                                       'project_id': tab.get('parentProjectUuid', data.get('pid'))}
        if entries is None and children is None:
            raise ValueError('Native tab tree has neither tabs nor children')

    visit(tree)
    return found


def _identity(info, p, document_type, *, transitional=False):
    if not info and transitional:
        return None
    if (not isinstance(info, dict) or info.get('uuid') != p['document_id']
            or info.get('parentProjectUuid') != p['project_id']
            or info.get('documentType') != document_type or not isinstance(info.get('tabId'), str)
            or not info['tabId']):
        raise ValueError('Active document/project/type differs from the requested saved view')
    return info['tabId']


def _source_snapshot(source, p, kind, tab):
    if not isinstance(source, str) or not source:
        return None
    document = {'id': p['document_id'], 'project_id': p['project_id'], 'tab_id': tab, 'type': 1 if kind == 'sch' else 3}
    snapshot = parse_source(source, document, kind)
    heads = snapshot.get('dochead', [])
    expected = 'SCH_PAGE' if kind == 'sch' else 'PCB'
    if (len(heads) != 1 or heads[0].get('properties', {}).get('uuid') != p['document_id']
            or heads[0].get('properties', {}).get('docType') != expected):
        raise ValueError('Reopened source DOCHEAD differs from the requested document')
    if snapshot['warnings']:
        raise ValueError('Unsupported source records cannot establish saved-view readiness')
    keys = [(row['type'], row.get('id')) for row in snapshot['records']]
    if len(keys) != len(set(keys)):
        raise ValueError('Ambiguous source records cannot establish saved-view readiness')
    snapshot['fingerprint'] = content_fingerprint(snapshot)
    return snapshot


async def refresh_saved_view(workflows, p):
    """Refresh one authorized test view; return refreshed or needs_review receipt.

    This helper performs no progress-mask recovery. Each save, close and
    activation is attempted at most once. Failed/uncertain writes are not retried.
    """
    kind = p.get('kind')
    if kind not in ('sch', 'pcb'):
        raise ValueError('Test view refresh requires sch or pcb')
    await workflows._lab_info(p)
    current = await workflows.check_target(p)
    document_type = 1 if kind == 'sch' else 3
    tab = _identity(current, p, document_type)
    result = {'state': 'refreshing', 'project_id': p['project_id'], 'document_id': p['document_id'],
              'kind': kind, 'tab_id': tab, 'started_at': now(), 'reopened': False, 'needs_review': False,
              'save': {'attempted': False, 'confirmed': False},
              'close': {'attempted': False, 'confirmed': False},
              'open': {'attempted': False, 'confirmed': False}, 'audit_artifact_ids': []}

    def journal(stage):
        result['stage'] = stage
        key = workflows.store.save('lab-view-refresh-stage', deepcopy(result))
        result['audit_artifact_ids'].append(key)

    async def tabs():
        return _tabs(await workflows._lab_management(p, 'dmt_EditorControl.getSplitScreenTree'))

    def check_tab(values, identity):
        found = values.get(identity)
        if found and (found['type'] != document_type
                      or found['project_id'] not in (None, p['project_id'])):
            raise ValueError('Target tab type/project differs from the requested saved view')
        return found

    try:
        initial_tabs = await tabs()
        if not check_tab(initial_tabs, tab):
            raise ValueError('Active target is absent from native tab inventory')
        backup = await workflows.backup(p)
        result['backup_id'] = backup['backup_id']
        result['backup_fingerprint'] = backup.get('fingerprint')
        journal('save_preflight')
        await workflows.check_target(p)
        result['save']['attempted'] = True
        journal('saving')
        if await workflows.api(p, f'{kind}_Document.save') is not True:
            raise ValueError('Host did not confirm saving the test document; no close was attempted')
        result['save']['confirmed'] = True
        before = await workflows.capture(p)
        before_doc = before.get('document', {})
        if (before_doc.get('tab_id') != tab or before_doc.get('id') != p['document_id']
                or before_doc.get('project_id') != p['project_id'] or before_doc.get('type') != document_type):
            raise ValueError('Saved capture no longer belongs to the original tab')
        if _source_snapshot(before.get('source'), p, kind, tab) is None:
            raise ValueError('Saved capture has no readable source; no close was attempted')
        result['before_snapshot_id'] = workflows.store.save('lab-view-before', before)
        async def read_api(path, args):
            return await workflows.api(p, path, args)
        async def position_proof(snapshot):
            try:
                return await collect_attribute_position_proof(snapshot, read_api)
            except AttributePositionEvidenceError as error:
                result['failed_attribute_position_id'] = workflows.store.save('lab-view-attribute-position-failed', error.evidence)
                raise
        position_before = None
        if kind == 'sch':
            position_before = await position_proof(before)
            result['before_attribute_position_id'] = workflows.store.save('lab-view-attribute-position-before', position_before)
        journal('saved')
        result['close']['attempted'] = True
        journal('closing')
        if await workflows._lab_management(p, 'dmt_EditorControl.closeDocument', [tab]) is not True:
            raise ValueError('Host did not acknowledge the close; no reopen was attempted')
        result['close']['acknowledged'] = True
        async with asyncio.timeout(WAIT_SECONDS):
            for attempt in range(MAX_POLLS):
                values = await tabs()
                result['close']['polls'] = attempt + 1
                if tab not in values:
                    result['close']['confirmed'] = True
                    break
                await asyncio.sleep(POLL_INTERVAL)
            else:
                raise TimeoutError('Old tab did not disappear; close was not replayed')
        journal('closed')
        await workflows._lab_info(p)
        result['open']['attempted'] = True
        journal('opening')
        opened = await workflows.service.activate_target(p['session'], p['project_id'], p['document_id'], explicit=True)
        if (not isinstance(opened, dict) or opened.get('id') != p['document_id']
                or opened.get('project_id') != p['project_id'] or opened.get('type') != document_type
                or not isinstance(opened.get('tab_id'), str) or not opened['tab_id']):
            raise ValueError('Host did not confirm activating the exact requested reopened document')
        new_tab = opened['tab_id']
        result['open']['tab_id'] = new_tab
        prior = ready = None
        async with asyncio.timeout(WAIT_SECONDS):
            for attempt in range(MAX_POLLS):
                result['open']['polls'] = attempt + 1
                values = await tabs()
                if not check_tab(values, new_tab):
                    prior = None
                    await asyncio.sleep(POLL_INTERVAL)
                    continue
                info = await workflows.api(p, 'dmt_SelectControl.getCurrentDocumentInfo')
                selected = _identity(info, p, document_type, transitional=True)
                if selected is None:
                    prior = None
                    await asyncio.sleep(POLL_INTERVAL)
                    continue
                if selected != new_tab:
                    raise ValueError('The active tab differs from the reopened tab')
                project_state = await workflows._lab_management(p, 'dmt_Project.getReadyState', [p['project_id']])
                document_state = await workflows._lab_management(p, 'dmt_EditorControl.getDocumentReadyState', [new_tab])
                result['native_readiness'] = {'project_state': project_state, 'document_state': document_state}
                if any(state not in ('notLoaded', 'loading', 'ready', 'failed') for state in (project_state, document_state)):
                    raise ValueError('Native project/document readiness state is unknown')
                if 'failed' in (project_state, document_state):
                    raise ValueError('Native project/document loading failed; no reopen was retried')
                if (project_state, document_state) != ('ready', 'ready'):
                    prior = None
                    await asyncio.sleep(POLL_INTERVAL)
                    continue
                source = await workflows.api(p, 'sys_FileManager.getDocumentSource')
                sample = _source_snapshot(source, p, kind, new_tab)
                if sample is None:
                    prior = None
                    await asyncio.sleep(POLL_INTERVAL)
                    continue
                components = await workflows.api(p, f'{kind}_PrimitiveComponent.getAll')
                if not isinstance(components, list) or len(components) > 10000 or any(not isinstance(v, dict) for v in components):
                    raise ValueError('Native component read cannot establish document readiness')
                _identity(await workflows.check_target(p), p, document_type)
                stable = {'source_fingerprint': sample['fingerprint'],
                          'components_fingerprint': fingerprint(sorted((_plain(v) for v in components), key=lambda v: str(v.get('PrimitiveId', ''))))}
                if stable == prior:
                    ready = stable
                    result['open']['confirmed'] = True
                    break
                prior = stable
                await asyncio.sleep(POLL_INTERVAL)
            else:
                raise TimeoutError('Reopened document did not produce two stable native reads')
        result['readiness'] = {**ready, **result['native_readiness'],
                               'method': 'native_ready_identity_source_and_components', 'stable_reads': 2,
                               'official_loaded_flag_available': True, 'ui_overlay_visibility_verified': False}
        journal('model_ready')
        after = await workflows.capture(p)
        result['after_snapshot_id'] = workflows.store.save('lab-view-after', after)
        if after.get('document', {}).get('tab_id') != new_tab or after.get('fingerprint') != ready['source_fingerprint']:
            raise ValueError('Document changed after the stable readiness probes')
        position_pair = None
        if kind == 'sch':
            position_after = await position_proof(after)
            result['after_attribute_position_id'] = workflows.store.save('lab-view-attribute-position-after', position_after)
            position_pair = (position_before, position_after)
        defaults = verify_saved_view(before, after, attribute_position_proofs=position_pair)
        result.update(state='refreshed', reopened=True, fingerprint=after['fingerprint'], document=after['document'],
                      metadata_defaults=defaults, finished_at=now())
        journal('verified')
    except Exception as error:
        result.update(state='needs_review', needs_review=True, error=f'{type(error).__name__}: {error}', finished_at=now(),
                      note='No save, close, reopen or rollback was retried; inspect the audit and captured artifacts.')
        journal('failed')
    result['artifact_id'] = workflows.store.save('lab-view-refresh-result', result)
    return result
