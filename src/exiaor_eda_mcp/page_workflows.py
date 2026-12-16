"""Create one page in an explicitly selected schematic, with metadata read-back."""
import asyncio
from copy import deepcopy


async def schematic_inventory(w, p, api=None):
    """Preserve native boards and explicitly mark standalone schematic entries.

    V4 returns [] for a schematic-only project. A missing board link is not
    evidence of page ownership. Require the full project schematic inventory
    and its native parent links before considering a standalone entry.
    """
    api = api or (lambda path: w.api(p, path))
    boards = await api('dmt_Board.getAllBoardsInfo')
    if not isinstance(boards, list) or any(
            not isinstance(row, dict) or (row.get('schematic') is not None
            and not isinstance(row['schematic'], dict)) for row in boards):
        raise ValueError('Invalid board inventory')
    bound = [row['schematic'] for row in boards if row.get('schematic')]
    ids = [sch.get('uuid') for sch in bound]
    if any(not isinstance(key, str) or not key for key in ids) or len(set(ids)) != len(ids):
        raise ValueError('Ambiguous board schematic inventory')
    selected = p.get('schematic_id')
    if not selected or selected in ids:
        return boards
    project = p.get('project_id')
    rows = await api('dmt_Schematic.getAllSchematicsInfo')
    if (not project or not isinstance(rows, list) or not rows
            or any(not isinstance(sch, dict) or not isinstance(sch.get('uuid'), str)
                   or not sch['uuid'] or sch.get('parentProjectUuid') != project for sch in rows)
            or len({sch['uuid'] for sch in rows}) != len(rows)):
        raise ValueError('Ambiguous standalone schematic ownership')
    by_id = {sch['uuid']: sch for sch in rows}
    result = list(boards)
    if (selected not in by_id or not set(ids) <= by_id.keys()
            or any(sch.get('parentProjectUuid') != project for sch in bound)):
        raise ValueError('Schematic does not belong to the selected project')
    seen = set()
    for key, row in by_id.items():
        pages = row.get('page')
        if not isinstance(pages, list):
            raise ValueError('Incomplete standalone page inventory')
        for page in pages:
            if (not isinstance(page, dict) or not isinstance(page.get('uuid'), str)
                    or not page['uuid'] or page['uuid'] in seen
                    or page.get('parentSchematicUuid') != key):
                raise ValueError('Ambiguous standalone page ownership')
            seen.add(page['uuid'])
        if key not in ids:
            if 'parentBoardName' not in row or row['parentBoardName'] not in (None, ''):
                raise ValueError('Missing expected schematic board link')
            result.append({'standalone': True, 'schematic': row})
    return result


def selected_schematic(boards, project, schematic, reference):
    if not project or not schematic or not reference or not isinstance(boards, list):
        raise ValueError('Explicit project, schematic and reference document are required')
    hits = [b.get('schematic') for b in boards if (b.get('schematic') or {}).get('uuid') == schematic]
    if len(hits) != 1 or hits[0].get('parentProjectUuid') != project:
        raise ValueError('Schematic does not belong to the selected project')
    if sum(p.get('uuid') == reference for p in hits[0].get('page', [])) != 1:
        raise ValueError('Reference page does not belong to the selected schematic')
    return hits[0]


def verify_added_page(before, after, schematic, page_id):
    expected = deepcopy(after)
    hits = []
    for board in expected:
        sch = board.get('schematic') or {}
        if sch.get('uuid') == schematic:
            hits = [p for p in sch.get('page', []) if p.get('uuid') == page_id]
            sch['page'] = [p for p in sch.get('page', []) if p.get('uuid') != page_id]
    if len(hits) != 1 or expected != before:
        raise ValueError('Page creation changed unexpected project metadata; inspect before retry')
    return hits[0]


def display_page_name(page):
    title = (page.get('titleBlockData') or {}).get('@Page Name')
    if isinstance(title, dict) and isinstance(title.get('value'), str) and title['value']:
        return title['value']
    return page.get('name')


def ordered_page_items(schematic, page_ids):
    pages=schematic.get('page',[])
    ids=[p.get('uuid') for p in pages]
    if (not isinstance(page_ids,list) or not page_ids or any(not isinstance(i,str) or not i for i in page_ids)
            or len(ids)!=len(set(ids)) or len(page_ids)!=len(set(page_ids)) or set(page_ids)!=set(ids)):
        raise ValueError('Page order must contain every existing page UUID exactly once')
    by_id={p['uuid']:p for p in pages}
    return [deepcopy(by_id[i]) for i in page_ids]


async def reorder_pages(workflows,p):
    """Reorder existing pages only, from fresh host metadata; never replay writes."""
    await workflows.check_target(p)
    before_boards=await schematic_inventory(workflows, p)
    selected_schematic(before_boards,p.get('project_id'),p.get('schematic_id'),p.get('document_id'))
    before=await workflows.api(p,'dmt_Schematic.getSchematicInfo',[p['schematic_id']])
    if not isinstance(before,dict) or before.get('uuid')!=p['schematic_id'] or before.get('parentProjectUuid')!=p['project_id']:
        raise ValueError('Detailed schematic is outside the explicit project')
    ordered=ordered_page_items(before,p.get('page_ids'))
    if ordered==before['page']:return {'state':'no_change','page_ids':p['page_ids']}
    expected={**deepcopy(before),'page':ordered}
    expected_boards=deepcopy(before_boards)
    selected=next(b['schematic'] for b in expected_boards if (b.get('schematic') or {}).get('uuid')==p['schematic_id'])
    selected['page']=ordered_page_items(selected,p['page_ids'])
    result={'state':'failed','project_id':p['project_id'],'schematic_id':p['schematic_id'],'page_ids':p['page_ids'],
            'before_metadata_id':workflows.store.save('page-reorder-before',{'detail':before,'boards':before_boards})}
    result.update(await workflows.backup(p))
    attempted=False
    try:
        await workflows.check_target(p)
        if await workflows.api(p,'dmt_Schematic.getSchematicInfo',[p['schematic_id']])!=before or await schematic_inventory(workflows, p)!=before_boards:
            raise ValueError('Project metadata changed before page reorder')
        attempted=True
        accepted=await workflows.api(p,'dmt_Schematic.reorderSchematicPages',[p['schematic_id'],ordered])
        result['host_accepted']=accepted
        for attempt in range(21):
            after=await workflows.api(p,'dmt_Schematic.getSchematicInfo',[p['schematic_id']])
            after_boards=await schematic_inventory(workflows, p)
            if after==expected and after_boards==expected_boards:break
            if attempt==20:raise ValueError('Page reorder metadata differs from the exact expected permutation')
            await asyncio.sleep(.1)
        result.update(state='reordered',after_metadata_id=workflows.store.save('page-reorder-after',{'detail':after,'boards':after_boards}),
                      verification='Only the page array order changed; every page identity and metadata value is preserved')
    except Exception as error:
        result.update(state='partial' if attempted else 'failed',error=str(error),recovery='No reorder, rollback or rename was retried; inspect actual page order')
        if attempted:
            try:result['observed_metadata_id']=workflows.store.save('page-reorder-failure',await workflows.api(p,'dmt_Schematic.getSchematicInfo',[p['schematic_id']]))
            except Exception as read_error:result['readback_error']=str(read_error)
    return {**result,'artifact_id':workflows.store.save('page-reorder-result',result)}


async def create_page(workflows, p):
    name = p.get('name', '')
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError('Page name must contain 1..80 printable characters')
    await workflows.check_target(p)
    async def management(path, args=None):
        # Creating a page activates it on V3. Guard the project rather than
        # applying the old page's before/after activation contract to this call.
        async def project():
            info = await workflows.service.call(p['session'], 'api.call', {'path': 'dmt_Project.getCurrentProjectInfo', 'args': [], 'document_id': ''})
            if not info or info.get('uuid') != p['project_id']:
                raise ValueError('Active project changed during page creation')
        await project()
        result = await workflows.service.call(p['session'], 'api.call', {'path': path, 'args': args or [], 'document_id': '', 'project_id': p['project_id']})
        await project()
        return result
    before = await schematic_inventory(workflows, p)
    schematic = selected_schematic(before, p.get('project_id'), p.get('schematic_id'), p.get('document_id'))
    if any(page.get('name') == name for page in schematic.get('page', [])):
        raise ValueError('This page name already exists; inspect/reuse it instead of creating a duplicate')
    async def detailed_pages():
        info = await management('dmt_Schematic.getSchematicInfo', [p['schematic_id']])
        if not isinstance(info, dict) or info.get('uuid') != p['schematic_id'] or info.get('parentProjectUuid') != p['project_id']:
            raise ValueError('Detailed schematic identity does not match the selected target')
        return info.get('page', [])
    if any(display_page_name(page) == name for page in await detailed_pages()):
        raise ValueError('This displayed page name already exists; inspect/reuse it instead of creating a duplicate')
    metadata_id = workflows.store.save('page-create-before', before)
    backup = await workflows.backup(p)
    result = {'state': 'failed', 'project_id': p['project_id'], 'schematic_id': p['schematic_id'],
              'before_metadata_id': metadata_id, **backup}
    mutation_attempted = False
    try:
        await workflows.check_target(p)
        if await schematic_inventory(workflows, p) != before:
            raise ValueError('Project changed before page creation')
        # Only this single documented page operation is exposed; raw management writes remain prohibited.
        mutation_attempted = True
        new_id = await management('dmt_Schematic.createSchematicPage', [p['schematic_id']])
        if not isinstance(new_id, str) or not new_id:
            raise ValueError('Host returned no page identity; inspect the project before retry')
        result.update(state='partial', created_document_id=new_id)
        observed = None
        for attempt in range(31):
            observed = await schematic_inventory(workflows, p, management)
            try:
                page = verify_added_page(before, observed, p['schematic_id'], new_id)
                break
            except ValueError:
                if attempt == 30:
                    raise
                await asyncio.sleep(.2)
        detail = next((v for v in await detailed_pages() if v.get('uuid') == new_id), None)
        if detail is None:raise ValueError('Created page is absent from detailed schematic metadata')
        if display_page_name(detail) != name:
            accepted = await management('dmt_Schematic.modifySchematicPageName', [new_id, name])
            if accepted is not True:
                raise ValueError('Host did not confirm naming the created page')
            for attempt in range(31):
                observed = await schematic_inventory(workflows, p, management)
                page = verify_added_page(before, observed, p['schematic_id'], new_id)
                detail = next((v for v in await detailed_pages() if v.get('uuid') == new_id), None)
                if detail is not None and display_page_name(detail) == name:
                    break
                if attempt == 30:
                    raise ValueError('New page name did not survive read-back')
                await asyncio.sleep(.2)
        result.update(state='created', name=name, internal_name=page.get('name'), display_name=display_page_name(detail), after_metadata_id=workflows.store.save('page-create-after', observed),
                      verification='Only one page was added to the specified schematic; existing board/page metadata is unchanged.')
    except Exception as error:
        if mutation_attempted:
            result['state'] = 'partial'
        result.update(error=str(error), recovery='No write was retried; inspect the recorded created page before continuing.')
    finally:
        if mutation_attempted:
            peer = getattr(workflows.service, 'extensions', {}).get(p['session'])
            if peer is not None:
                # Page creation may change the active tab without a heartbeat.
                # Refresh the public document identity and force the next routed
                # workflow to activate its explicit target even if a late cached
                # heartbeat still carries the previous tab.
                peer['force_activation'] = True
                try:
                    active = await workflows.service.call(p['session'], 'api.call', {'path':'dmt_SelectControl.getCurrentDocumentInfo','args':[],'document_id':''})
                    peer['document'] = {'id':active.get('uuid'),'tab_id':active.get('tabId'),'type':active.get('documentType'),'project_id':active.get('parentProjectUuid')}
                except Exception as refresh_error:
                    peer['document'] = {'project_id':p['project_id']}
                    result['active_document_refresh_error'] = str(refresh_error)
    return {**result, 'artifact_id': workflows.store.save('page-create-result', result)}
