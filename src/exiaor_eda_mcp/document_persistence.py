"""Current-host schematic save/close with explicit Save All scope and backups.

V4 omits the legacy dirty flag. Do not infer cleanliness from its absence:
save only when every editable tab belongs to the same selected schematic,
then prove all scoped sources unchanged before closing the exact saved tab.
"""
import asyncio

from .editor_previews import is_read_only_preview
from .editor_inventory import compact_editor_tabs, native_editor_tabs


CLOSE_WAIT_SECONDS = 8
CLOSE_MAX_POLLS = 60
CLOSE_POLL_INTERVAL = .1


def save_scope(tree, project, schematic, pages, target, *, conflicts=None):
    tabs=[]
    def visit(node):
        if not isinstance(node,dict):raise ValueError('Unreadable native editor tree')
        for child in node.get('children',[]):visit(child)
        tabs.extend(node.get('tabs',[]))
    visit(tree)
    if len(tabs)>200:raise ValueError('Editor save scope exceeds its bound')
    selected = []
    blocked = []
    for tab in tabs:
        data=tab.get('data') or {}
        kind=data.get('doctype')
        if isinstance(kind,int) and kind<0:continue
        if is_read_only_preview(tab):continue
        doc=data.get('data-model-sheet-uuid')
        if (kind!=1 or data.get('pid')!=project or data.get('data-schematic-uuid')!=schematic
                or doc not in pages or tab.get('tabId')!=f'{doc}@{project}'):
            reason=('unverified writable or preview identity' if kind!=1 else
                    'different project' if data.get('pid')!=project else
                    'different schematic' if data.get('data-schematic-uuid')!=schematic else
                    'page or tab identity mismatch')
            blocked.append(f"{tab.get('title') or tab.get('tabId')!r} "
                             f"(tab_id={tab.get('tabId')!r}, type={kind!r}, project={data.get('pid')!r}, "
                             f"unsaved={tab.get('isUnSaved')!r}): {reason}")
            continue
        selected.append((doc,tab['tabId']))
    if conflicts is not None:
        conflicts.extend(blocked)
    elif blocked:
        raise ValueError('Save All would affect documents outside the selected schematic: '
                         + '; '.join(blocked) + '; close was not attempted')
    if not selected or len({v[0] for v in selected})!=len(selected) or target not in {v[0] for v in selected}:
        raise ValueError('Target is not a unique opened schematic page')
    return sorted(selected)


async def _current_save_scope(w,p, *, conflicts=None):
    await w.check_target(p)
    info=await w.api(p,'dmt_Schematic.getCurrentSchematicInfo')
    if (not isinstance(info,dict) or info.get('parentProjectUuid')!=p['project_id']
            or not isinstance(info.get('uuid'),str) or not isinstance(info.get('page'),list)
            or not 1<=len(info['page'])<=100):
        raise ValueError('Current schematic save identity is unavailable')
    ids={page.get('uuid') for page in info['page']}
    if len(ids)!=len(info['page']) or any(not isinstance(doc,str) or not doc for doc in ids):
        raise ValueError('Current schematic page identities are inconsistent')
    opened=save_scope(await native_editor_tabs(w,p),p['project_id'],info['uuid'],ids,p['document_id'], conflicts=conflicts)
    return info['uuid'],opened


async def prepare_schematic_save(w,p):
    """Back up every actual Save All page before the selected-page mutation."""
    schematic,opened=await _current_save_scope(w,p)
    backups={}
    try:
        for doc,_ in opened:
            target={**p,'document_id':doc,'kind':'sch'}
            await w.service.activate_target(p['session'],p['project_id'],doc)
            await w.check_target(target)
            backups[doc]=await w.backup(target)
    finally:
        await w.service.activate_target(p['session'],p['project_id'],p['document_id'])
    if await _current_save_scope(w,p)!=(schematic,opened):
        raise ValueError('Native save scope changed while backing up')
    result=dict(schematic_id=schematic,opened=opened,project_id=p['project_id'],document_id=p['document_id'],
                source_fingerprints={doc:b['fingerprint'] for doc,b in backups.items()},
                backup_ids={doc:b['backup_id'] for doc,b in backups.items()})
    return {**result,'artifact_id':w.store.save('schematic-save-scope-prepared',result)}


async def wait_saved_scope(w, p, doc_ids):
    native = await w.schematic_native(p, 'persist', doc_ids=doc_ids)
    persistence = native['persistence']
    if persistence['state'] not in {'persisted', 'not_applicable'}:
        raise ValueError('已请求保存，宿主未确认磁盘落盘；没有重复保存或关闭图页。')
    return persistence


async def save_prepared_schematic(w,p,proof,expected_target_fingerprint):
    """Refuse source/scope drift, save once, then verify every scoped source."""
    if proof.get('project_id')!=p['project_id'] or proof.get('document_id')!=p['document_id']:
        raise ValueError('Prepared save scope belongs to another target')
    opened=[tuple(v) for v in proof['opened']]
    expected={**proof['source_fingerprints'],p['document_id']:expected_target_fingerprint}
    if set(expected)!={doc for doc,_ in opened}:
        raise ValueError('Prepared save scope lacks complete source fingerprints')
    async def verify_scope():
        if await _current_save_scope(w,p)!=(proof['schematic_id'],opened):
            raise ValueError('Native save scope changed; no further save attempted')
    async def verify_sources():
        try:
            for doc,_ in opened:
                target={**p,'document_id':doc,'kind':'sch'}
                await w.service.activate_target(p['session'],p['project_id'],doc)
                await w.check_target(target)
                if (await w.capture(target))['fingerprint']!=expected[doc]:
                    raise ValueError('Schematic source drift detected in prepared save scope')
        finally:
            await w.service.activate_target(p['session'],p['project_id'],p['document_id'])
    await verify_scope();await verify_sources();await verify_scope()
    if await w.api(p,'sch_Document.save') is not True:
        raise ValueError('Host did not confirm schematic saving; no retry performed')
    persistence = await wait_saved_scope(w, p, expected)
    await verify_sources();await verify_scope()
    result=dict(saved=True,schematic_id=proof['schematic_id'],save_scope_document_ids=[doc for doc,_ in opened],
                source_fingerprints=expected,backup_ids=proof['backup_ids'],prepared_artifact_id=proof['artifact_id'],
                persistence=persistence,
                scope='All editable tabs belong to the selected schematic; all sources backed up and verified before and after Save All')
    return {**result,'artifact_id':w.store.save('schematic-save-scope-verified',result)}


async def close_schematic(service,p):
    if p.get('allow_project_save_all') is True:
        from .project_save_all import close_schematic as project_close
        return await project_close(service,p)
    w=service.workflows
    await w.check_target(p)
    info=await w.api(p,'dmt_Schematic.getCurrentSchematicInfo')
    if (not isinstance(info,dict) or info.get('parentProjectUuid')!=p['project_id']
            or not isinstance(info.get('uuid'),str) or not isinstance(info.get('page'),list)
            or not 1<=len(info['page'])<=100):
        raise ValueError('Current schematic save identity is unavailable')
    ids={page.get('uuid') for page in info['page']}
    if len(ids)!=len(info['page']) or any(not isinstance(doc,str) or not doc for doc in ids):
        raise ValueError('Current schematic page identities are inconsistent')
    async def scope():
        return save_scope(await native_editor_tabs(w,p),p['project_id'],info['uuid'],ids,p['document_id'])
    opened=await scope()
    target_tab=next(tab for doc,tab in opened if doc==p['document_id'])
    if p.get('save_before_close',True) is not True:
        raise ValueError('Current host requires an explicit save before closing; legacy dirty flags are unavailable')
    backups={}
    try:
        for doc,tab_id in opened:
            target={**p,'document_id':doc,'kind':'sch'}
            await service.activate_target(p['session'],p['project_id'],doc,tab_id=tab_id)
            backups[doc]=await w.backup(target)
    finally:
        await service.activate_target(p['session'],p['project_id'],p['document_id'],tab_id=target_tab)
    if await scope()!=opened:raise ValueError('Native save scope changed before saving')
    if await w.api(p,'sch_Document.save') is not True:
        raise ValueError('Host did not confirm schematic saving; close was not attempted')
    native_persistence = await wait_saved_scope(w, p, backups)
    try:
        for doc,tab_id in opened:
            target={**p,'document_id':doc,'kind':'sch'}
            await service.activate_target(p['session'],p['project_id'],doc,tab_id=tab_id)
            if (await w.capture(target))['fingerprint']!=backups[doc]['fingerprint']:
                raise ValueError('Schematic source changed while saving; close was not attempted')
    finally:
        await service.activate_target(p['session'],p['project_id'],p['document_id'],tab_id=target_tab)
    if await scope()!=opened:raise ValueError('Native save scope changed after saving')
    if (await w.capture(p))['fingerprint']!=backups[p['document_id']]['fingerprint']:
        raise ValueError('Target changed before closing')
    tab=target_tab
    # Closing changes the active document. The runtime checks the explicit
    # project around this management call; the exact tab was verified above.
    accepted=await service.call(p['session'],'api.call',dict(project_id=p['project_id'],document_id='',
                                                          path='dmt_EditorControl.closeDocument',args=[tab]))
    if accepted is not True:raise ValueError('Host did not confirm closing the saved target; no retry performed')
    await wait_tab_closed(service, p, tab)
    result=dict(closed=True,saved=True,document_id=p['document_id'],project_id=p['project_id'],tab_id=tab,
                scope='Every editable tab belongs to the same selected schematic; all sources backed up and unchanged by saving',
                save_scope_document_ids=[doc for doc,_ in opened],source_fingerprints={doc:b['fingerprint'] for doc,b in backups.items()},
                backup_ids={doc:b['backup_id'] for doc,b in backups.items()},native_persistence=native_persistence,
                persistence='saved and closed; reopen/readback still required')
    return {**result,'artifact_id':w.store.save('document-saved-close',result)}


async def wait_tab_closed(service, p, tab):
    # The native acknowledgement may precede removal from the editor tree.
    # Only observe again; an accepted close is never dispatched a second time.
    async with asyncio.timeout(CLOSE_WAIT_SECONDS):
        for attempt in range(CLOSE_MAX_POLLS):
            try:
                tabs = await compact_editor_tabs(service, p)
                if tab not in tabs:
                    if any(t.get('project_id') == p['project_id'] and t.get('document_id') == p['document_id']
                           for t in tabs.values()):
                        raise ValueError('Target is still open under another tab identity')
                    return
            except RuntimeError as error:
                # Closing the active tab can move focus during the inventory
                # read. The runtime identifies this specific read-side race.
                if str(error).removeprefix('Error: ')!='EDA 焦点在读取文档列表期间发生变化，请刷新列表。':
                    raise
            if attempt+1<CLOSE_MAX_POLLS:await asyncio.sleep(CLOSE_POLL_INTERVAL)
        else:
            raise TimeoutError('Closed target remains in the native editor tree; close was not retried')
