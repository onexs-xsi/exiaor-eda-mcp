"""Create a named blank folder project and manage explicitly reviewed sheet layouts."""
import hashlib
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Annotated

from pydantic import Field

from . import eprj3, jlc_hidden as host, jlc_review, project_edit
from .mcp_models import Contract, Identifier
from .project_edit_session import CopyError
from .store import fingerprint
from .usage_reporting import identity

Title = Annotated[str, Field(min_length=1, max_length=80)]


class Sheet(Contract):
    name: Title
    document_id: Identifier | None = None


class Layout(Contract):
    schematic_id: Identifier
    pages: list[Sheet] = Field(min_length=1, max_length=16)
    remove_ids: list[Identifier] = Field(default_factory=list, max_length=16)
    default_page: Title | None = None


def title(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 80 or value != value.strip(' .')
            or re.search(r'[\x00-\x1f<>:"/\\|?*]', value)
            or re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])',
                            value.split('.')[0].rstrip())
            or os.name == 'nt' and os.path.isreserved(value)):
        raise CopyError('Choose a simple local title without paths, reserved names or trailing dots')
    return value


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def blank(uid, group, name, order, client):
    records = [('DOCHEAD', dict(docType='SCH_PAGE', uuid=uid, client=client)),
               ('CANVAS', dict(originX=0, originY=0, yAxisDirection='up')),
               ('META', dict(title=name, schematic=group, source='', zIndex=order))]
    lines = []
    for ticket, (kind, value) in enumerate(records, 1):
        head = dict(type=kind, ticket=ticket)
        if ticket > 1:
            head['id'] = kind
        lines.append(encode(head)+b'||'+encode(value)+b'|\n')
    return b''.join(lines)


def _rename(data, uid, group, name, order):
    # Only rewrite the unique live page META. All other records including embedded libraries stay verbatim.
    lines = data.splitlines(keepends=True)
    page, found = False, []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        head, _, raw = line.partition(b'||')
        record = eprj3._object(head, 'record')
        kind = record.get('type')
        if kind in ('DOCHEAD', 'DOCTYPE'):
            doc = eprj3._object(raw.strip().removesuffix(b'|'), 'document')
            page = doc.get('docType') == 'SCH_PAGE' and doc.get('uuid') == uid
        elif page and kind == 'META' and record.get('id') == 'META':
            found.append((i, head, eprj3._object(raw.strip().removesuffix(b'|'), 'page')))
    if len(found) != 1 or found[0][2].get('schematic') != group:
        raise CopyError('Page layout requires one unambiguous META record per sheet')
    i, head, meta = found[0]
    if meta.get('title') != name or meta.get('zIndex') != order:
        meta.update(title=name, zIndex=order)
        lines[i] = head+b'||'+encode(meta)+b'|'+lines[i][len(lines[i].rstrip(b'\r\n')):]
    return b''.join(lines)


def layout(data, files, change, seed):
    """Apply one group layout to an in-memory snapshot, never a client directory."""
    profile = data['profile']
    group = change['schematic_id']
    if group not in profile['schematics']:
        raise CopyError('Unknown schematic ID')
    folder = title(profile['schematics'][group]['name'])
    sheets = profile['sheets']
    active = {k:v for k,v in sheets.items() if v['schematic_uuid'] == group}
    old = [p['document_id'] for p in change['pages'] if 'document_id' in p]+change.get('remove_ids', [])
    names = [title(p['name']) for p in change['pages']]
    if (len(set(old)) != len(old) or set(old) != set(active)
            or len({n.casefold() for n in names}) != len(names)
            or not 1 <= len(names) <= 16 or len(sheets)-len(active)+len(names) > 16):
        raise CopyError('List every existing page ID exactly once, including removals, and use distinct titles')
    default = change.get('default_page')
    if default and default not in names:
        raise CopyError('Default page must be a title in the resulting layout')
    previous = {}
    for uid, row in active.items():
        path = f"sch/{folder}/{title(row['title'])}.esch2"
        previous[uid] = files.pop(path)
        del sheets[uid]
    occupied = {p.casefold() for p in files}
    result = []
    for order, page in enumerate(change['pages'], 1):
        name = page['name']
        uid = page.get('document_id')
        path = f'sch/{folder}/{name}.esch2'
        if path.casefold() in occupied:
            raise CopyError('Page path conflicts with an existing project asset')
        if uid:
            content = _rename(previous[uid], uid, group, name, order)
            row = active[uid]
        else:
            code = fingerprint([seed, group, name, order])
            uid = code[:16]
            if uid in active or uid in sheets:
                raise CopyError('Generated page ID conflict')
            content = blank(uid, group, name, order, code[16:32])
            row = dict(uuid=uid, schematic_uuid=group)
        row.update(title=name, zIndex=order)
        if 'name' in row:
            row['name'] = name
        sheets[uid] = row
        files[path] = content
        if name == default:
            data['config']['defaultSheet'] = uid
        result.append(dict(document_id=uid, name=name, order=order, added=uid not in active))
    if data['config'].get('defaultSheet') not in sheets:
        raise CopyError('Choose a surviving default page')
    return result


def describe(data):
    profile = data['profile']
    return [dict(schematic_id=uid, name=group['name'], pages=sorted(
        [dict(document_id=k, name=v['title'], order=v['zIndex'])
         for k,v in profile['sheets'].items() if v['schematic_uuid'] == uid], key=lambda row:row['order']))
        for uid,group in profile['schematics'].items()]


def check_tree(tree, data):
    actual = {s['id']:(s['name'], [(p['id'],p['name']) for p in s['pages']]) for s in tree['schematics']}
    expected = {s['schematic_id']:(s['name'], [(p['document_id'], p['name']) for p in s['pages']])
                for s in describe(data)}
    if actual != expected or len(actual) != len(tree['schematics']):
        raise CopyError('Native schematic names, page identities or order differ from the saved index')


def create(profile, output, name, schematic, pages, *, cancel=None):
    deadline = monotonic()+300
    grant = identity(profile)
    def check():
        host.checkpoint(cancel, deadline)
        if not grant or identity(profile) != grant:
            raise PermissionError('Authorization required to create a project')
    check()
    dest = eprj3._local_path(output)
    eprj3._check_path(dest.parent)
    if os.path.lexists(dest):
        raise CopyError('Choose a new output folder')
    board, group = token_hex(8), token_hex(8)
    data = dict(format='folder', name=title(name), config=dict(settings={}), profile=dict(
        boards={board: dict(uuid=board, title=title(schematic), zIndex=1)},
        schematics={group: dict(uuid=group, name=schematic, board=board)}, sheets={}, pcbs={}, panels={}))
    if not isinstance(pages, list) or not 1 <= len(pages) <= 16:
        raise CopyError('Supply 1..16 page titles in order')
    files = {}
    layout(data, files, dict(schematic_id=group, pages=[dict(name=n) for n in pages], default_page=pages[0]),
           token_hex(16))
    files[name+'.eprj3'] = encode(data)
    with TemporaryDirectory(dir=dest.parent, prefix='exiaor-create-') as tmp:
        staged = Path(tmp)/'project'
        native = Path(tmp)/'native'
        for root in (staged, native):
            for relative, raw in files.items():
                path = root/relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as stream:
                    stream.write(raw)
        index = native/(name+'.eprj3')
        report = project_edit._inspect(index)
        report['exports'] = []
        check()
        with host.renderer(index, cancel, deadline) as (version, invoke):
            check_tree(invoke(host._TREE), data)
            jlc_review._inspect(invoke, report, (), {}, None)
        check()
        if (project_edit._inspect(staged)['fingerprint'] != report['fingerprint']
                or any(hashlib.sha256(eprj3.read_sheet(native/p['file'])).hexdigest() != p['sha256']
                       for p in report['pages']) or os.path.lexists(dest)):
            raise CopyError('New project changed during native verification')
        check()
        staged.rename(dest)
    return dict(state='created', output=str(dest/index.name), output_fingerprint=report['fingerprint'],
                default_page_id=data['config']['defaultSheet'], schematics=describe(data),
                eda_version=version, native_pages_verified=len(pages), private_window_closed=True)
