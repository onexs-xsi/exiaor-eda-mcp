"""Explicitly authorized Save All across opened documents of one exact project.

Default schematic-only save contracts remain unchanged. This opt-in requires a
complete stable editor inventory, backs up every writable SCH/PCB, rejects all
foreign/library editors, and compares every source before/after the native save.
It provides no UI lock and never retries an uncertain save or close.
"""
import asyncio

from .editor_inventory import native_editor_tabs, compact_editor_tabs
from .editor_previews import is_read_only_preview


def project_editor_scope(tree, project, target):
    if not isinstance(tree, dict) or not isinstance(tree.get('tabs'), list):
        raise ValueError('Project Save All requires a complete native editor inventory')
    tabs = tree['tabs']
    if not 1 <= len(tabs) <= 200 or not isinstance(project, str) or not project:
        raise ValueError('Project Save All scope is empty or exceeds its bound')
    opened = []
    for tab in tabs:
        if not isinstance(tab, dict) or not isinstance(tab.get('data'), dict):
            raise ValueError('Unreadable project Save All editor identity')
        data = tab['data']; typ = data.get('doctype')
        if type(typ) is int and typ < 0:
            continue
        if is_read_only_preview(tab):
            continue
        tab_id = tab.get('tabId')
        if typ not in (1, 3) or data.get('pid') != project or not isinstance(tab_id, str):
            raise ValueError(f'Project Save All refuses foreign or unsupported editor {tab_id!r}')
        suffix = '@' + project
        if not tab_id.endswith(suffix):
            raise ValueError('Project Save All tab/project identity differs')
        document = tab_id[:-len(suffix)]
        if not document or '@' in document or data.get('data-model-sheet-uuid') not in (None, document):
            raise ValueError('Project Save All document/tab identity differs')
        if typ == 1 and (data.get('data-model-sheet-uuid') != document
                         or not isinstance(data.get('data-schematic-uuid'), str)
                         or not data['data-schematic-uuid']):
            raise ValueError('Project Save All schematic identity is unavailable')
        opened.append({'document_id': document, 'tab_id': tab_id,
                       'kind': 'sch' if typ == 1 else 'pcb'})
    if (not opened or len({v['document_id'] for v in opened}) != len(opened)
            or len({v['tab_id'] for v in opened}) != len(opened)
            or sum(v['document_id'] == target for v in opened) != 1):
        raise ValueError('Project Save All target is absent or editor identities are ambiguous')
    return sorted(opened, key=lambda v: v['tab_id'])


def _authorized(p):
    if p.get('allow_project_save_all') is not True:
        raise ValueError('Cross-schematic Save All requires explicit allow_project_save_all=True')


async def opened_scope(w, p):
    _authorized(p)
    await w.check_target(p)
    return project_editor_scope(await native_editor_tabs(w, p), p['project_id'], p['document_id'])


async def _activate(w, p, entry):
    await w.service.activate_target(p['session'], p['project_id'], entry['document_id'], tab_id=entry['tab_id'])
    q = {**p, 'document_id': entry['document_id'], 'kind': entry['kind']}
    # An auxiliary page belongs to its own schematic, not the target schematic.
    q.pop('schematic_id', None)
    info = await w.check_target(q)
    if (not isinstance(info, dict) or info.get('uuid') != entry['document_id']
            or info.get('parentProjectUuid') != p['project_id']
            or info.get('documentType') != (1 if entry['kind'] == 'sch' else 3)
            or info.get('tabId') != entry['tab_id']):
        raise ValueError('Project Save All active auxiliary identity differs')
    return q


async def prepare(w, p):
    opened = await opened_scope(w, p)
    backups = {}; fingerprints = {}
    try:
        for entry in opened:
            q = await _activate(w, p, entry)
            saved = await w.backup(q)
            if (not isinstance(saved, dict) or not saved.get('backup_id')
                    or not isinstance(saved.get('fingerprint'), str) or not saved['fingerprint']):
                raise ValueError('Project Save All lacks a complete source backup')
            backups[entry['document_id']] = saved['backup_id']
            fingerprints[entry['document_id']] = saved['fingerprint']
    finally:
        await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    if await opened_scope(w, p) != opened:
        raise ValueError('Project Save All editor scope changed while backing up')
    proof = {'project_id': p['project_id'], 'document_id': p['document_id'],
             'opened': opened, 'backup_ids': backups, 'source_fingerprints': fingerprints,
             'authorization': 'explicit allow_project_save_all=True; no UI lock'}
    return {**proof, 'artifact_id': w.store.save('project-save-all-prepared', proof)}


async def verify(w, p, proof):
    _authorized(p)
    if proof.get('project_id') != p['project_id'] or proof.get('document_id') != p['document_id']:
        raise ValueError('Project Save All proof belongs to another target')
    opened = proof.get('opened')
    expected = proof.get('source_fingerprints', {})
    if (await opened_scope(w, p) != opened or not isinstance(opened, list)
            or set(expected) != {v['document_id'] for v in opened}
            or set(proof.get('backup_ids', {})) != set(expected)):
        raise ValueError('Project Save All source/scope proof is incomplete or changed')
    try:
        for entry in opened:
            q = await _activate(w, p, entry)
            if (await w.capture(q))['fingerprint'] != expected[entry['document_id']]:
                raise ValueError(f'Project Save All source drift: {entry["document_id"]}')
    finally:
        await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    if await opened_scope(w, p) != opened:
        raise ValueError('Project Save All editor scope changed during source verification')
    return {'verified': True, 'prepared_artifact_id': proof['artifact_id'],
            'save_scope_document_ids': sorted(expected), 'backup_ids': proof['backup_ids']}


async def close_schematic(service, p):
    from . import document_persistence as D
    w = service.workflows
    if p.get('save_before_close', True) is not True:
        raise ValueError('Project Save All close requires an explicit native save')
    proof = await prepare(w, p)
    target = next(v for v in proof['opened'] if v['document_id'] == p['document_id'])
    if target['kind'] != 'sch':
        raise ValueError('Project Save All schematic close requires a schematic target')
    await verify(w, p, proof)
    if await w.api(p, 'sch_Document.save') is not True:
        raise ValueError('Project Save All was not confirmed; close was not attempted')
    native_persistence = await D.wait_saved_scope(w, p, proof['source_fingerprints'])
    verified = await verify(w, p, proof)
    accepted = await service.call(p['session'], 'api.call', {
        'project_id': p['project_id'], 'document_id': '',
        'path': 'dmt_EditorControl.closeDocument', 'args': [target['tab_id']]})
    if accepted is not True:
        raise ValueError('Saved project target close was not confirmed; no retry performed')
    async with asyncio.timeout(D.CLOSE_WAIT_SECONDS):
        for attempt in range(D.CLOSE_MAX_POLLS):
            try:
                if target['tab_id'] not in await compact_editor_tabs(service, p):
                    break
            except RuntimeError as error:
                if str(error).removeprefix('Error: ') != 'EDA 焦点在读取文档列表期间发生变化，请刷新列表。':
                    raise
            if attempt + 1 < D.CLOSE_MAX_POLLS:
                await asyncio.sleep(D.CLOSE_POLL_INTERVAL)
        else:
            raise TimeoutError('Saved target remains in editor tree; close was not replayed')
    result = {'closed': True, 'saved': True, 'project_id': p['project_id'],
              'document_id': p['document_id'], 'tab_id': target['tab_id'],
              'allow_project_save_all': True, 'scope': 'All opened writable SCH/PCB in the exact authorized project',
              **verified, 'source_fingerprints': proof['source_fingerprints'],
              'native_persistence': native_persistence, 'persistence': 'saved and closed; reopen/readback still required'}
    return {**result, 'artifact_id': w.store.save('project-save-all-close', result)}
