"""Bind an explicit verification choice to a folder or a native project export."""
import asyncio
import re
from collections import defaultdict

from . import eprj3
from .library_project_cleanup import project_manifest
from .store import fingerprint
from .text_patch import source_records


def mode(p):
    selected = p.get('verification', 'folder')
    if selected not in ('folder', 'project_export'):
        raise ValueError('Choose folder or project_export verification')
    return selected


def from_export(p):
    return mode(p) == 'project_export'


async def location(w, p):
    if not from_export(p):
        return await w.service.cli_host.active_index(p)
    from .schematic_save_scope import storage
    if await storage(w, p) != 'non_folder':
        raise ValueError('Project export verification cannot replace folder verification')
    info = await w.check_target(p)
    project = await w.api(p, 'dmt_Project.getCurrentProjectInfo')
    if (info.get('documentType') != 1 or info.get('tabId') != f"{p['document_id']}@{p['project_id']}"
            or not isinstance(project, dict) or project.get('uuid') != p['project_id']
            or not isinstance(project.get('friendlyName'), str) or not project['friendlyName'].strip()):
        raise ValueError('Active project or schematic identity changed before project export')
    return ('project_export', p['project_id'], project['friendlyName'])


def _unpack(raw, project_id, title):
    """Only retain the parsed records in memory. Never extract the archive."""
    blocks = project_manifest(raw, project_id, title)['blocks']
    docs = defaultdict(dict)
    for (kind, uid), block in blocks.items():
        if kind not in ('DEVICE', 'SYMBOL', 'SCH_PAGE'):
            continue
        rows = defaultdict(dict)
        for (record, key), entry in block['rows'].items():
            if record == 'DELETE_DOC':
                raise ValueError('Project export has an unresolved document deletion')
            rows[record][key] = entry['properties']
        if len(rows.get('META', {})) != 1 or not eprj3._meta(rows):
            raise ValueError('Project export has ambiguous document metadata')
        docs[kind][uid] = rows
    return docs


async def documents(w, p, index, group):
    from .embedded_devices import _saved
    doc = p['document_id']
    if not from_export(p):
        return await asyncio.to_thread(_saved, index, group, doc, p.get('_page_cache'))
    raw = await w.api(p, 'sys_FileManager.getProjectFileByProjectUuid',
                      [p['project_id'], 'exiaor_eda_mcp_schematic_check', {'$undefined': True}, 'epro2'])
    docs = await asyncio.to_thread(_unpack, raw, p['project_id'], index[2])
    if (doc not in docs['SCH_PAGE'] or eprj3._meta(docs['SCH_PAGE'][doc]).get('schematic') != group
            or index != await location(w, p)):
        raise ValueError('Project export does not establish the exact active schematic page')
    return docs


async def page(w, p, group):
    index = await location(w, p)
    docs = await documents(w, p, index, group)
    if not from_export(p) and index != await location(w, p):
        raise ValueError('Local project changed during inspection')
    return docs['SCH_PAGE'][p['document_id']]


def _placeholder(key, row):
    return (key[0] == 'ELE_PLACEHOLDER' and re.fullmatch(r'placeholder[1-9][0-9]*', key[1])
            and set(row) == {'dataType', 'max'} and row['dataType'] in ('ATTR', 'COMPONENT', 'WIRE')
            and type(row['max']) is int and row['max'] > 0)


def _description_loss(left, right, native):
    """Only a hidden description with one damaged UTF-8 triplet and two intact witnesses."""
    if (left.get('key') != 'Description' or any(left.get(f) is not None for f in
            ('x', 'y', 'keyVisible', 'valueVisible'))):
        return False
    part = native.get(left.get('parentId'), {})
    raw, exact = left.get('value'), right.get('value')
    if (part.get('ComponentType') != 'part' or not isinstance(exact, str) or not isinstance(raw, str)
            or (part.get('OtherProperty') or {}).get('Description') != exact
            or '\ufffd' in exact or raw.count('\ufffd') != 3 or '\ufffd' * 3 not in raw):
        return False
    i = raw.index('\ufffd')
    return (i < len(exact) and len(exact[i].encode('utf-8')) == 3
            and raw == exact[:i] + '\ufffd' * 3 + exact[i + 1:])


def projection(source, stored, components=()):
    """Compare object identities, geometry and values independently of renderer caches.

    A project archive and a live editor can have different presentation defaults.
    Exact visible state is checked separately by the live source round trip.
    """
    live = {r['key']: r['properties'] for r in source_records(source) if r['key'][0] not in ('DOCHEAD', 'META')}
    archive = {(kind, key): props for kind, rows in stored.items() if kind != 'META' for key, props in rows.items()}
    # The editor supplies a default origin, the archive carries allocation
    # counters. Keep the original archive (including counters) in the digest.
    canvas = ('CANVAS', 'CANVAS')
    if canvas not in archive and fingerprint(live.get(canvas)) == fingerprint(dict(originX=0, originY=0)):
        live.pop(canvas)
    for key in archive.keys() - live.keys():
        if _placeholder(key, archive[key]):
            del archive[key]
    if archive.keys() != live.keys():
        raise ValueError('Project export has different schematic objects')
    native = {c['PrimitiveId']: c for c in components}
    labels, descriptions = [], []
    for key, raw in archive.items():
        left, right = dict(live[key]), dict(raw)
        if key[0] == 'COMPONENT':
            # Device, symbol, instance and pin evidence is checked by verify_bindings.
            for item in (left, right):
                item.pop('attrs', None)
        if key[0] == 'ATTR':
            if _description_loss(left, right, native):
                descriptions.append(key[1])
                left['value'] = right['value']
            for item in (left, right):
                item.pop('zIndex', None)
                if item.get('strikeout') is False:
                    item.pop('strikeout')
            if (left.get('key') == 'NET' and left.get('valueVisible') is True
                    and right.get('valueVisible') is False):
                labels.append(key[1])
                right['valueVisible'] = True
        if fingerprint(left) != fingerprint(right):
            raise ValueError(f'Project export differs from the active {key[0]} record {key[1]}')
    return dict(objects=len(live), exported_page_digest=fingerprint(dict(stored)),
                **({'verified_description_differences': sorted(descriptions)} if descriptions else {}),
                net_visibility_differences=sorted(labels))


async def compare_export(w, p, group, source, components=()):
    stored = await page(w, p, group)
    return await asyncio.to_thread(projection, source, stored, components)
