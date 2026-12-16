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


def _page_ids(boards):
    return [p.get('uuid') for b in boards for p in (b.get('schematic') or {}).get('page', [])]


def _identified_addition(before, after, old_detail, detail, schematic):
    """Correlate two independent inventories without attributing a concurrent edit."""
    previous, current = _page_ids(before), _page_ids(after)
    added = set(current) - set(previous)
    if len(added) != 1 or len(set(current)) != len(current):
        raise ValueError('A single new page identity could not be established')
    page_id = added.pop()
    if not isinstance(page_id, str) or not page_id:
        raise ValueError('Invalid new page identity')
    item = verify_added_page(before, after, schematic, page_id)
    entry = verify_added_page([{'schematic': old_detail}], [{'schematic': detail}], schematic, page_id)
    if item != entry or item.get('parentSchematicUuid') != schematic:
        raise ValueError('New page differs between schematic inventories')
    return page_id


async def _create_once(w, p, management, before, old_detail, detailed, result):
    try:
        key = await management('dmt_Schematic.createSchematicPage', [p['schematic_id']])
        if not isinstance(key, str) or not key:
            raise ValueError('Host returned no page identity; inspect the project before retry')
        if key in _page_ids(before):
            raise ValueError('Host returned a pre-existing page identity')
        return key
    except Exception as error:
        # V4 can persist P1 and then throw during activation. Never repeat the
        # call, and never name a candidate on timeout or ambiguous ownership.
        try:
            after = await schematic_inventory(w, p, management)
            detail = await detailed()
            result['observed_metadata_id'] = w.store.save('page-create-observed', {'boards': after, 'detail': detail})
            key = _identified_addition(before, after, old_detail, detail, p['schematic_id'])
            result['observed_document_id'] = key
            if (p.get('exclusive_editor_control') is True
                    and str(error).endswith("TypeError: Cannot read properties of undefined (reading 'sheet')")
                    and any(b.get('standalone') is True and b['schematic']['uuid'] == p['schematic_id'] for b in before)
                    and after == await schematic_inventory(w, p, management) and detail == await detailed()):
                result.update(identity_recovered=True, native_create_error=str(error))
                return key
        except Exception as read_error:
            result['readback_error'] = str(read_error)
        raise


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
        if p.get('_job_id') and path in ('dmt_Schematic.createSchematicPage', 'dmt_Schematic.modifySchematicPageName'):
            workflows.service.jobs.checkpoint(p['_job_id'])
        result = await workflows.service.call(p['session'], 'api.call', {'path': path, 'args': args or [], 'document_id': '', 'project_id': p['project_id']})
        await project()
        return result
    before = await schematic_inventory(workflows, p)
    schematic = selected_schematic(before, p.get('project_id'), p.get('schematic_id'), p.get('document_id'))
    if any(page.get('name') == name for page in schematic.get('page', [])):
        raise ValueError('This page name already exists; inspect/reuse it instead of creating a duplicate')
    async def detailed():
        info = await management('dmt_Schematic.getSchematicInfo', [p['schematic_id']])
        if not isinstance(info, dict) or info.get('uuid') != p['schematic_id'] or info.get('parentProjectUuid') != p['project_id']:
            raise ValueError('Detailed schematic identity does not match the selected target')
        if not isinstance(info.get('page'), list):
            raise ValueError('Missing detailed page inventory')
        return info
    old_detail = await detailed()
    if [v['uuid'] for v in old_detail['page']] != [v['uuid'] for v in schematic['page']]:
        raise ValueError('Page inventories do not agree')
    if any(display_page_name(page) == name for page in old_detail['page']):
        raise ValueError('This displayed page name already exists; inspect/reuse it instead of creating a duplicate')
    metadata_id = workflows.store.save('page-create-before', before)
    backup = await workflows.backup(p)
    result = {'state': 'failed', 'project_id': p['project_id'], 'schematic_id': p['schematic_id'],
              'before_metadata_id': metadata_id, **backup}
    mutation_attempted = False
    try:
        await workflows.check_target(p)
        if await schematic_inventory(workflows, p) != before or await detailed() != old_detail:
            raise ValueError('Project changed before page creation')
        # Only this single documented page operation is exposed; raw management writes remain prohibited.
        mutation_attempted = True
        new_id = await _create_once(workflows, p, management, before, old_detail, detailed, result)
        result.update(state='partial', created_document_id=new_id)

        async def created_detail():
            return verify_added_page([{'schematic': old_detail}], [{'schematic': await detailed()}],
                                     p['schematic_id'], new_id)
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
        detail = await created_detail()
        if result.get('identity_recovered'):
            # The failing native path leaves the old tab active. A V4 local
            # page must be opened before it can be named. Verify the actual
            # newly loaded source before doing anything to this inferred ID.
            await workflows.service.activate_target(p['session'], p['project_id'], new_id, explicit=True)
            new_target = {**p, 'document_id': new_id, 'kind': 'sch'}
            await workflows.check_target(new_target)
            blank = await workflows.capture(new_target)
            if ([r['type'] for r in blank['records']] != ['DOCHEAD', 'CANVAS']
                    or blank['records'][0]['properties'].get('docType') != 'SCH_PAGE'
                    or blank['records'][0]['properties'].get('uuid') != new_id
                    or observed != await schematic_inventory(workflows, p, management)
                    or detail != await created_detail()):
                raise ValueError('Recovered page identity or empty canvas could not be verified')
            result['blank_fingerprint'] = blank['fingerprint']
        if display_page_name(detail) != name:
            accepted = await management('dmt_Schematic.modifySchematicPageName', [new_id, name])
            if accepted is not True:
                raise ValueError('Host did not confirm naming the created page')
            for attempt in range(31):
                observed = await schematic_inventory(workflows, p, management)
                page = verify_added_page(before, observed, p['schematic_id'], new_id)
                detail = await created_detail()
                if display_page_name(detail) == name:
                    break
                if attempt == 30:
                    raise ValueError('New page name did not survive read-back')
                await asyncio.sleep(.2)
        if result.get('identity_recovered'):
            await workflows.check_target(new_target)
            if (await workflows.capture(new_target))['fingerprint'] != result['blank_fingerprint']:
                raise ValueError('New page content changed while naming the recovered page')
        result.update(state='created', current_state_verified=True, name=name, internal_name=page.get('name'), display_name=display_page_name(detail), after_metadata_id=workflows.store.save('page-create-after', observed),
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
