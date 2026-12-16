"""Verified tab transition and stable native readback of a saved schematic."""
import asyncio

from .document_persistence import _current_save_scope, wait_tab_closed
from .document_refresh import _plain
from .editor_inventory import compact_editor_tabs
from .store import fingerprint


def component_digest(parts):
    """Ignore live object handles and enumeration order, preserving native properties."""
    if not isinstance(parts, list) or any(
            not isinstance(row, dict) or not isinstance(row.get('PrimitiveId'), str)
            or not row['PrimitiveId'] for row in parts):
        raise ValueError('Native schematic components are unreadable')
    if len({row['PrimitiveId'] for row in parts}) != len(parts):
        raise ValueError('Duplicate native schematic components')
    return fingerprint(sorted(_plain(parts), key=lambda row: row['PrimitiveId']))


async def reopen_saved(w, p, proof, expected, step, *, verify_defaults=None):
    """Close one already-open saved tab once, observe disappearance, open once.

    Saving happens outside this helper. Exact original scope and every page
    fingerprint are rechecked immediately before close. Acknowledgement alone
    does not establish closing or model readiness.
    """
    scope = (proof['schematic_id'], [tuple(v) for v in proof['opened']])
    if await _current_save_scope(w,p) != scope:
        raise ValueError('Saved editor scope changed before close/reopen')
    tab = next(tab for doc, tab in scope[1] if doc == p['document_id'])
    siblings = [(doc, other) for doc, other in scope[1] if doc != p['document_id']]
    if siblings:
        try:
            for doc, other in siblings:
                await w.service.activate_target(p['session'], p['project_id'], doc, tab_id=other)
                source = await w.capture({**p, 'document_id':doc})
                if source['fingerprint'] != proof['source_fingerprints'][doc]:
                    raise ValueError('Saved source changed before close/reopen')
        finally:
            await w.service.activate_target(p['session'], p['project_id'], p['document_id'], tab_id=tab)
    if await _current_save_scope(w,p) != scope or (await w.capture(p))['fingerprint'] != expected:
        raise ValueError('Saved target or editor scope changed before closing')

    async def close():
        return await w.service.call(p['session'], 'api.call', {
            'project_id': p['project_id'], 'document_id': '',
            'path': 'dmt_EditorControl.closeDocument', 'args': [tab]})

    # The native split tree can contain bridge handles/deep editor state. Use
    # its validated compact projection, which refuses empty/partial inventories.
    tabs = await compact_editor_tabs(w.service,p)
    if (tabs.get(tab,{}).get('type') != 1 or tabs[tab].get('project_id') != p['project_id']
            or tabs[tab].get('document_id') != p['document_id']):
        raise ValueError('The exact saved target tab is no longer open')
    info=await w.check_target(p)
    if info.get('tabId') != tab or info.get('documentType') != 1:
        raise ValueError('The active editor differs from the exact saved target tab')
    accepted = await step('dmt_EditorControl.closeDocument', [tab], close)
    if accepted is not True:
        raise ValueError('Host did not confirm closing; no open was attempted')
    await wait_tab_closed(w.service, p, tab)
    opened = await step('document.reopen',[p['document_id']],lambda:w.service.activate_target(
        p['session'],p['project_id'],p['document_id'],explicit=True))
    if (not isinstance(opened,dict) or opened.get('id') != p['document_id']
            or opened.get('project_id') != p['project_id'] or opened.get('type') != 1
            or opened.get('tab_id') != tab):
        raise ValueError('Host did not confirm the exact reopened schematic')
    readiness = await w.schematic_native(p, 'canvas')
    if readiness['canvas']['state'] != 'ready':
        raise ValueError('Reopened schematic canvas is not ready')
    if await _current_save_scope(w, p) != scope:
        raise ValueError('Reopened schematic identity or save scope changed')
    prior, defaults, observed_source = None, None, None
    async with asyncio.timeout(30):
        for _ in range(60):
            info = await w.check_target(p)
            values = await compact_editor_tabs(w.service,p)
            if (info.get('tabId') != opened['tab_id'] or opened['tab_id'] not in values
                    or values[opened['tab_id']].get('type') != 1
                    or values[opened['tab_id']].get('project_id') != p['project_id']
                    or values[opened['tab_id']].get('document_id') != p['document_id']
                    or info.get('documentType') != 1):
                raise ValueError('Reopened target has a different tab/project/type')
            current = await w.capture(p)
            if observed_source is None:
                observed_source = current['fingerprint']
                if observed_source != expected and verify_defaults:
                    defaults = await verify_defaults(current)
            if (current['fingerprint'] != observed_source
                    or (observed_source != expected and not defaults)):
                raise ValueError('Reopened source differs from the saved source')
            parts = await w.api(p,'sch_PrimitiveComponent.getAll')
            observed = component_digest(parts)
            if observed == prior:
                return {'saved':True, 'reopened':True, 'tab_id':opened['tab_id'],
                        'stable_reads':2, 'fingerprint':current['fingerprint'], 'canvas':'ready',
                        'component_count':len(parts), 'component_digest':observed,
                        **({'reopen_defaults': defaults} if defaults else {})}
            prior = observed
            await asyncio.sleep(.1)
        raise TimeoutError('Reopened model did not yield two stable reads')
