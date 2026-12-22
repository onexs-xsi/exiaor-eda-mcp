"""Bounded native schematic files and verified, non-replayed page management.

The caller owns the normal session/project workflow lock. BOM scope is checked
against every selected page's native AddIntoBom flag and designator. Netlists
prove native component identity and Save All scope for the selected schematic.
"""
import asyncio
import base64
import binascii
from copy import deepcopy
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import struct
from uuid import uuid4
import xml.etree.ElementTree as ET
import zipfile
import zlib

from .page_workflows import display_page_name, schematic_inventory, selected_schematic, verify_added_page
from .document_source import content_fingerprint
from .store import fingerprint


MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_PAGES = 100
FORMATS = {'bom': ('csv', 'xlsx'), 'netlist': ('JLCEDA',),
           'pdf': ('pdf',), 'svg': ('svg',), 'png': ('png',)}
SUFFIXES = {'csv': ('.csv',), 'xlsx': ('.xlsx',), 'JLCEDA': ('.enet', '.json', '.net'),
            'pdf': ('.pdf',), 'svg': ('.svg',), 'png': ('.png',)}


def _file_name(value):
    if (not isinstance(value, str) or not value or len(value) > 160
            or value != value.strip() or value.endswith('.')
            or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in value)
            or value in ('.', '..')
            or re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', value)):
        raise ValueError('Export file name must be a safe, bounded basename')
    return value


def _zip_entries(raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > 1000:
                raise ValueError('Invalid export archive member count')
            result, size = {}, 0
            for entry in entries:
                path = entry.filename
                parts = path.rstrip('/').split('/')
                if (not path or len(path) > 240 or '\\' in path or ':' in path or '\x00' in path
                        or path.startswith('/') or any(v in ('', '.', '..') for v in parts)
                        or entry.orig_filename != path or path.casefold() in result
                        or entry.flag_bits & 1 or ((entry.external_attr >> 16) & 0o170000) == 0o120000):
                    raise ValueError('Unsafe or duplicate export archive member')
                size += entry.file_size
                if size > MAX_FILE_BYTES or entry.file_size > MAX_FILE_BYTES:
                    raise ValueError('Expanded export archive exceeds the size limit')
                if not entry.is_dir():
                    data = archive.read(entry)
                    if not data or len(data) != entry.file_size:
                        raise ValueError('Empty or damaged export archive member')
                    result[path.casefold()] = (path, data)
            return result
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, NotImplementedError) as error:
        raise ValueError('Invalid export ZIP archive') from error


def _netlist_json(raw):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate native netlist JSON key')
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError('Non-finite native netlist JSON value')
    try:
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except (UnicodeError, ValueError) as error:
        raise ValueError(f'Invalid native JLCEDA netlist JSON: {error}') from error


def _validate_content(raw, format):
    if format == 'pdf':
        if not raw.startswith(b'%PDF-') or b'%%EOF' not in raw[-2048:]:
            raise ValueError('Export is not a complete PDF file')
    elif format == 'png':
        if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('Export is not a PNG file')
        cursor, chunks = 8, []
        while cursor + 12 <= len(raw):
            size = struct.unpack('>I', raw[cursor:cursor + 4])[0]
            end = cursor + 12 + size
            if end > len(raw):
                raise ValueError('Truncated PNG export')
            kind, data = raw[cursor + 4:cursor + 8], raw[cursor + 8:end - 4]
            if zlib.crc32(kind + data) & 0xffffffff != struct.unpack('>I', raw[end - 4:end])[0]:
                raise ValueError('PNG export checksum mismatch')
            chunks.append(kind)
            if kind == b'IHDR' and (size != 13 or 0 in struct.unpack('>II', data[:8])):
                raise ValueError('Invalid PNG dimensions')
            cursor = end
            if kind == b'IEND':
                break
        if not chunks or chunks[0] != b'IHDR' or chunks[-1] != b'IEND' or b'IDAT' not in chunks or cursor != len(raw):
            raise ValueError('Incomplete PNG export')
    elif format == 'svg':
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('Unsupported SVG document declarations')
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as error:
            raise ValueError('Invalid SVG export') from error
        if root.tag not in ('svg', '{http://www.w3.org/2000/svg}svg'):
            raise ValueError('Export root is not SVG')
    elif format == 'csv':
        try:
            text = raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=',\t;')
            rows = csv.reader(io.StringIO(text), dialect, strict=True)
            header = next(rows)
            if len(header) < 2 or not any(any(cell.strip() for cell in row) for row in rows):
                raise ValueError('BOM CSV has no component rows')
        except (UnicodeError, csv.Error, StopIteration) as error:
            raise ValueError('Invalid native BOM CSV export') from error
    elif format == 'xlsx':
        entries = _zip_entries(raw)
        if not {'[content_types].xml', 'xl/workbook.xml'} <= entries.keys() or not any(
                name.startswith('xl/worksheets/') and name.endswith('.xml') for name in entries):
            raise ValueError('Export is not an XLSX workbook')
        for name, data in entries.values():
            if name.endswith('.xml'):
                if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
                    raise ValueError('Unsupported XLSX XML declaration')
                try:
                    ET.fromstring(data)
                except ET.ParseError as error:
                    raise ValueError('Invalid XLSX XML') from error
    elif format == 'JLCEDA':
        data = _netlist_json(raw)
        if not isinstance(data, dict) or not isinstance(data.get('components'), dict):
            raise ValueError('Native netlist has no component dictionary')


def _decode_file(value, format, scope, page_count):
    if not isinstance(value, dict) or value.get('kind') != 'file':
        raise ValueError('Host returned no native export File')
    name = _file_name(value.get('name'))
    encoded = value.get('base64')
    if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_FILE_BYTES + 2) // 3):
        raise ValueError('Export exceeds the encoded file size limit')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError('Invalid export File base64') from error
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise ValueError('Export File is empty or exceeds its size limit')
    if type(value.get('size')) is not int or value['size'] != len(raw):
        raise ValueError('Export File size differs from its descriptor')
    suffix = PurePosixPath(name).suffix.lower()
    container = format
    if suffix == '.zip' and format in ('svg', 'png') and scope == 'schematic':
        entries = _zip_entries(raw)
        if len(entries) != page_count:
            raise ValueError('Graphics archive file count differs from the explicit schematic page scope')
        for member, data in entries.values():
            if PurePosixPath(member).suffix.lower() not in SUFFIXES[format]:
                raise ValueError('Export archive contains an unexpected file format')
            _validate_content(data, format)
        container = 'zip'
    else:
        if suffix not in SUFFIXES[format]:
            raise ValueError('Export filename extension differs from the requested format')
        if format in ('svg', 'png') and scope == 'schematic' and page_count > 1:
            raise ValueError('Multi-page graphics export did not return a page archive')
        _validate_content(raw, format)
    return name, raw, container


async def _metadata(w, p, api=None):
    api = api or (lambda path, args=None: w.api(p, path, args))
    boards = await schematic_inventory(w, p, api)
    brief = selected_schematic(boards, p.get('project_id'), p.get('schematic_id'), p.get('document_id'))
    detail = await api('dmt_Schematic.getSchematicInfo', [p['schematic_id']])
    if (not isinstance(detail, dict) or detail.get('uuid') != p['schematic_id']
            or detail.get('parentProjectUuid') != p['project_id']):
        raise ValueError('Detailed schematic belongs to a different project or schematic')
    pages = detail.get('page')
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError('Schematic must have 1..100 explicit pages')
    ids = [page.get('uuid') for page in pages]
    if (any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids)
            or p['document_id'] not in ids or ids != [v.get('uuid') for v in brief.get('page', [])]
            or any(v.get('parentSchematicUuid') not in (None, p['schematic_id']) for v in pages)):
        raise ValueError('Schematic page identity or scope metadata is inconsistent')
    return {'boards': boards, 'detail': detail}


async def _sources(w, p, page_ids):
    pages = {}
    try:
        for identifier in page_ids:
            target = {**p, 'document_id': identifier, 'kind': 'sch'}
            if identifier != p['document_id'] or len(page_ids) > 1:
                await w.service.activate_target(p['session'], p['project_id'], identifier)
            await w.check_target(target)
            pages[identifier] = (await w.capture(target))['fingerprint']
    finally:
        if len(page_ids) > 1:
            await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    return {'fingerprint': next(iter(pages.values())) if len(pages) == 1 else fingerprint(pages), 'pages': pages}


async def _expected_bom(w, p, page_ids):
    expected = {}
    excluded = set()
    try:
        for identifier in page_ids:
            await w.service.activate_target(p['session'], p['project_id'], identifier)
            target = {**p, 'document_id': identifier}
            await w.check_target(target)
            parts = await w.api(target, 'sch_PrimitiveComponent.getAll')
            if not isinstance(parts, list):
                raise ValueError('Native BOM components are unavailable')
            for part in parts:
                if not isinstance(part, dict) or part.get('ComponentType') != 'part':
                    continue
                ref, uid, included = part.get('Designator'), part.get('UniqueId'), part.get('AddIntoBom')
                if not isinstance(ref, str) or not ref or not isinstance(uid, str) or not uid or type(included) is not bool:
                    raise ValueError('Native BOM identity or inclusion flag is unresolved')
                if included:
                    if ref in excluded or ref in expected and expected[ref] != uid:
                        raise ValueError('Conflicting native BOM designator identity')
                    expected[ref] = uid
                else:
                    if ref in expected:
                        raise ValueError('Conflicting native BOM inclusion flag')
                    excluded.add(ref)
    finally:
        await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    return expected


def _verify_bom_scope(raw, format, expected):
    from .lcsc_bom import ALIASES, header_key, quantity
    if format == 'csv':
        text = raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
        rows = csv.reader(io.StringIO(text), csv.Sniffer().sniff(text[:8192], delimiters=',\t;'), strict=True)
        book = None
    else:
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        if len(book.sheetnames) != 1:
            book.close()
            raise ValueError('Native BOM must have one explicit data sheet')
        rows = (list(row) for row in book.active.iter_rows(values_only=True))
    try:
        headers = [header_key(v) for v in next(rows)]
        columns = {}
        for field in ('designators', 'quantity'):
            matches = [i for i, key in enumerate(headers) if key in ALIASES[field]]
            if len(matches) != 1:
                raise ValueError('Native BOM lacks unambiguous designator/quantity columns')
            columns[field] = matches[0]
        observed = set()
        row_count = 0
        for row in rows:
            if not any(v not in (None, '') for v in row):
                continue
            row_count += 1
            if row_count > 10000 or len(row) <= max(columns.values()):
                raise ValueError('Native BOM row structure exceeds its bounded scope')
            refs = [v.strip() for v in re.split('[,;，；]', str(row[columns['designators']] or '')) if v.strip()]
            count = quantity(row[columns['quantity']])
            if not refs or len(refs) != len(set(refs)) or count != len(refs) or observed.intersection(refs):
                raise ValueError('Native BOM quantities or designators are inconsistent')
            observed.update(refs)
        if observed != set(expected):
            raise ValueError('Native BOM scope differs from the selected schematic components')
        return {'included_components': len(expected), 'exported_rows': row_count, 'designators_match': True}
    finally:
        if book:
            book.close()


async def _netlist_save_scope(w, p, page_ids):
    # The current native generator finally invokes saveAllFiles. V4 provides
    # no reliable dirty flag; reuse the strict save workflow's editor proof.
    from .document_persistence import save_scope
    from .editor_inventory import native_editor_tabs
    await w.check_target(p)
    current = await w.api(p, 'dmt_Schematic.getCurrentSchematicInfo')
    if (not isinstance(current, dict) or current.get('uuid') != p['schematic_id']
            or current.get('parentProjectUuid') != p['project_id']
            or [v.get('uuid') for v in current.get('page', [])] != page_ids):
        raise ValueError('Active native netlist schematic scope is inconsistent')
    tree = await native_editor_tabs(w, p)
    if p.get('allow_project_save_all') is True:
        from .project_save_all import project_editor_scope
        return [(v['document_id'], v['tab_id']) for v in
                project_editor_scope(tree, p['project_id'], p['document_id'])]
    return save_scope(tree, p['project_id'], p['schematic_id'], set(page_ids), p['document_id'])


async def _netlist_components(w, p, page_ids, *, backup=False, allow_activation=True):
    """Prove all ordinary part identities from complete native page reads.

    Keep every part for annotation, even when V4 excludes it from the
    manufacturing file. Non-electrical parts depend on host settings,
    hierarchy expands other schematics, and multipart IDs require grouping;
    these are deliberately refused until their exact scope can be proved.
    """
    if not allow_activation and page_ids != [p['document_id']]:
        raise ValueError('Non-activating native netlist proof requires exactly the already-active page')
    expected, sources, backups, refs = {}, {}, {}, set()
    skipped = {'sheet', 'netflag', 'netport', 'short_symbol', 'offPageConnector', 'diffPairsFlag'}
    try:
        for identifier in page_ids:
            target = {**p, 'document_id': identifier, 'kind': 'sch'}
            if allow_activation:
                await w.service.activate_target(p['session'], p['project_id'], identifier)
            await w.check_target(target)
            snapshot = await w.capture(target)
            sources[identifier] = snapshot['fingerprint']
            if snapshot.get('warnings') or any('MASK' in row['type'].upper() for row in snapshot['records']):
                raise ValueError('Native netlist source has unresolved records or masked component scope')
            rows = snapshot.get('component', [])
            source_ids = [row.get('id') for row in rows]
            if (len(rows) > 10000 or any(not isinstance(v, str) or not v for v in source_ids)
                    or len(set(source_ids)) != len(source_ids)):
                raise ValueError('Native netlist source component identities are incomplete or duplicate')
            attributes = {row['id']: row.get('attributes', {}) for row in rows}
            parts = await w.api(target, 'sch_PrimitiveComponent.getAll')
            if not isinstance(parts, list) or len(parts) > 10000:
                raise ValueError('Native netlist components are unavailable or exceed their bound')
            primitive_ids = set()
            for part in parts:
                if not isinstance(part, dict):
                    raise ValueError('Native netlist component structure is unreadable')
                primitive, kind = part.get('PrimitiveId'), part.get('ComponentType')
                if not isinstance(primitive, str) or not primitive or primitive in primitive_ids:
                    raise ValueError('Native netlist component primitive identity is missing or duplicate')
                primitive_ids.add(primitive)
                if kind in skipped:
                    continue
                if kind != 'part':
                    raise ValueError('Native netlist component class has unverified inclusion or hierarchical scope')
                uid, ref = part.get('UniqueId'), part.get('Designator')
                if (not isinstance(uid, str) or not uid or uid != uid.strip()
                        or not isinstance(ref, str) or not ref or ref != ref.strip()
                        or '?' in ref or '？' in ref):
                    raise ValueError('Native netlist identity needs annotation; generation was refused before writing')
                if uid in expected or ref in refs:
                    raise ValueError('Duplicate or multipart native netlist component identity is unverified')
                attrs = attributes.get(primitive, {})
                if (not isinstance(attrs, dict) or attrs.get('Designator') not in (None, '', ref)
                        or attrs.get('Unique ID') not in (None, '', uid)):
                    raise ValueError('Native netlist component identity differs from the page source')
                refs.add(ref)
                expected[uid] = {'document_id': identifier, 'primitive_id': primitive, 'designator': ref}
                if part.get('AddIntoPcb') is False and attrs.get('Convert to PCB') == 'no':
                    expected[uid]['excluded_from_pcb'] = True
            if primitive_ids != set(source_ids):
                raise ValueError('Native netlist API component identities differ from the complete page source')
            if backup:
                saved = await w.backup(target)
                if saved['fingerprint'] != sources[identifier]:
                    raise ValueError('Native netlist source changed while backing up components')
                backups[identifier] = saved['backup_id']
    finally:
        if allow_activation:
            await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    return {'components': expected, 'sources': sources, 'backup_ids': backups}


def _verify_netlist_scope(raw, project, expected):
    data = _netlist_json(raw)
    if (not isinstance(data, dict) or data.get('version') != '2.0.0'
            or data.get('projectId') != project or not isinstance(data.get('components'), dict)):
        raise ValueError('Native netlist format or project scope is inconsistent')
    components = data['components']
    # Accept only a complete inventory or the exact PCB projection. Never
    # infer an exclusion from a missing UID, a BOM flag or a partial subset.
    excluded = {uid for uid, part in expected.items() if part.get('excluded_from_pcb') is True}
    if set(components) not in (set(expected), set(expected) - excluded):
        raise ValueError('Native netlist component scope differs from the selected schematic')
    pins = 0
    for uid, part in components.items():
        identity = expected[uid]
        if not isinstance(part, dict) or not isinstance(part.get('props'), dict):
            raise ValueError('Native netlist component properties are unreadable')
        props = part['props']
        if props.get('Unique ID') != uid or props.get('Designator') != identity['designator']:
            raise ValueError('Native netlist component Unique ID or designator differs from the selected schematic')
        pin_map = part.get('pinInfoMap')
        if not isinstance(pin_map, dict) or len(pin_map) > 10000:
            raise ValueError('Native netlist pin map is missing or exceeds its bound')
        for number, pin in pin_map.items():
            if (not number or not isinstance(pin, dict) or pin.get('number') != number
                    or any(not isinstance(pin.get(field), str) for field in
                           ('name', 'net', 'pinClass', 'pinDifferentialPairClass'))
                    or not isinstance(pin.get('props'), dict)):
                raise ValueError('Native netlist pin identity or structure is inconsistent')
            pins += 1
    return {'included_components': len(components), 'exported_pins': pins, 'component_identities_match': True,
            'components': {uid: expected[uid] for uid in components},
            'omitted_non_pcb': {uid: expected[uid] for uid in expected if uid not in components},
            'native_version': data['version'], 'native_project_id': project}


async def export_schematic(w, p, *, allow_activation=True, netlist_call=None, observe_dispatch=None):
    """Export a native file, proving bounded scope and stable sources before saving."""
    kind, scope, format = p.get('artifact_type'), p.get('scope'), p.get('format')
    if kind not in FORMATS or format not in FORMATS[kind] or scope not in ('page', 'schematic'):
        raise ValueError('Explicit supported artifact_type, format and page/schematic scope are required')
    if kind in ('bom', 'netlist') and scope != 'schematic':
        raise ValueError('BOM/netlist APIs require schematic scope; they cannot select one page')
    name = _file_name(p.get('file_name') or f'{kind}{SUFFIXES[format][0]}')
    if PurePosixPath(name).suffix.lower() not in SUFFIXES[format]:
        raise ValueError('Requested filename extension differs from the selected format')
    target = await w.check_target(p)
    if target.get('documentType') not in (None, 1):
        raise ValueError('A schematic page is required for schematic export')
    before = await _metadata(w, p)
    all_schematics = None
    if kind in ('bom', 'netlist'):
        all_schematics = await w.api(p, 'dmt_Schematic.getAllSchematicsInfo')
        if (not isinstance(all_schematics, list) or not all_schematics
                or any(not isinstance(v, dict) or v.get('parentProjectUuid') != p['project_id']
                       or not isinstance(v.get('uuid'), str) or not v['uuid'] for v in all_schematics)
                or len({v['uuid'] for v in all_schematics}) != len(all_schematics)
                or sum(v['uuid'] == p['schematic_id'] for v in all_schematics) != 1):
            raise ValueError('Manufacturing export project/schematic identity is inconsistent')
        # jY/lR selects by startsWith(schematicId), not strict equality.
        if kind == 'netlist' and any(v['uuid'] != p['schematic_id'] and v['uuid'].startswith(p['schematic_id'])
                                     for v in all_schematics):
            raise ValueError('Native netlist generator schematic prefix scope is ambiguous')
    ids = [v['uuid'] for v in before['detail']['page']] if scope == 'schematic' else [p['document_id']]
    if not allow_activation and (kind != 'netlist' or ids != [p['document_id']]):
        raise ValueError('Non-activating netlist recovery requires one already-active schematic page')
    if kind == 'netlist':
        await _netlist_save_scope(w, p, ids)
    source_before = await _sources(w, p, ids)
    expected_netlist = await _netlist_components(w, p, ids, backup=True, allow_activation=allow_activation) if kind == 'netlist' else None
    if expected_netlist and expected_netlist['sources'] != source_before['pages']:
        raise ValueError('Native netlist source changed while proving component identity')
    expected_bom = await _expected_bom(w, p, ids) if kind == 'bom' else None
    if p.get('expected_fingerprint') and p['expected_fingerprint'] != source_before['fingerprint']:
        raise ValueError('Source fingerprint is stale; capture the current selected scope')
    await w.check_target(p)
    if await _metadata(w, p) != before:
        raise ValueError('Schematic scope changed before export')
    netlist_save_scope = None
    project_save_proof = None
    if kind == 'netlist':
        netlist_save_scope = await _netlist_save_scope(w, p, ids)
        if p.get('allow_project_save_all') is True:
            from .project_save_all import prepare as prepare_project_save_all
            project_save_proof = await prepare_project_save_all(w, p)
        if await _sources(w, p, ids) != source_before:
            raise ValueError('Native netlist source changed before export')
        fresh = await _netlist_components(w, p, ids, allow_activation=allow_activation)
        if fresh['components'] != expected_netlist['components'] or fresh['sources'] != source_before['pages']:
            raise ValueError('Native netlist component identity changed before export')
        if await _netlist_save_scope(w, p, ids) != netlist_save_scope:
            raise ValueError('Native netlist Save All scope changed before export')
    requested = 'Current Schematic Page' if scope == 'page' else 'Current Schematic'
    if kind == 'bom':
        path, args = 'sch_ManufactureData.getBomFile', [name, format]
    elif kind == 'netlist':
        path, args = 'sch_ManufactureData.getNetlistFile', [name, format]
    else:
        path = 'sch_ManufactureData.getExportDocumentFile'
        args = [PurePosixPath(name).stem, format.upper(), {}, requested,
                {'range': 'All', 'outputMethod': 'Merged sheet' if kind == 'pdf' else 'Separated sheet'}]
    if project_save_proof is not None:
        from .project_save_all import verify as verify_project_save_all
        await verify_project_save_all(w, p, project_save_proof)
    if kind == 'netlist' and observe_dispatch is not None:
        observe_dispatch({'path': path, 'schematic_id': p['schematic_id'], 'backup_ids': expected_netlist['backup_ids'],
                          'source_before': source_before['pages']})
    value = await (netlist_call(p, path, args) if kind == 'netlist' and netlist_call else w.api(p, path, args))
    host_scope = value.get('export_scope') if isinstance(value, dict) else None
    if host_scope is not None:
        allowed = [requested] + (['Current Page'] if scope == 'page' else [])
        if (not isinstance(host_scope, dict) or host_scope.get('requested') != requested
                or host_scope.get('effective') not in allowed):
            raise ValueError('Host export scope differs from the explicit requested scope')
    actual_name, raw, container = _decode_file(value, format, scope, len(ids))
    bom_scope = _verify_bom_scope(raw, format, expected_bom) if kind == 'bom' else None
    netlist_scope = None
    if kind == 'netlist':
        netlist_scope = _verify_netlist_scope(raw, p['project_id'], expected_netlist['components'])
        after_components = await _netlist_components(w, p, ids, allow_activation=allow_activation)
        if after_components['components'] != expected_netlist['components']:
            raise ValueError('Native netlist component identity or source changed during export')
        if after_components['sources'] != source_before['pages']:
            doc = p['document_id']
            if (observe_dispatch is None or netlist_call is None or ids != [doc]
                    or project_save_proof is not None or len(netlist_save_scope) != 1):
                raise ValueError('Native netlist component identity or source changed during export')
            from .schematic_semantic_layers import measure
            netlist_scope['verified_layer_defaults'] = await measure(
                w, p, expected_netlist['backup_ids'][doc], source_before['pages'][doc],
                after_components['sources'][doc], _netlist_json(raw))
        if await _netlist_save_scope(w, p, ids) != netlist_save_scope:
            raise ValueError('Native netlist Save All scope changed during export')
        netlist_scope['backup_ids'] = expected_netlist['backup_ids']
        netlist_scope['save_scope_document_ids'] = [doc for doc, _ in netlist_save_scope]
        if project_save_proof is not None:
            project_verified = await verify_project_save_all(w, p, project_save_proof)
            netlist_scope['project_save_all'] = project_verified
            netlist_scope['backup_ids'] = {**netlist_scope['backup_ids'], **project_verified['backup_ids']}
    source_after = await _sources(w, p, ids)
    defaults = (netlist_scope or {}).get('verified_layer_defaults')
    expected_after = ({'pages': {defaults['document_id']: defaults['after_fingerprint']},
                       'fingerprint': defaults['after_fingerprint']} if defaults else source_before)
    if source_after != expected_after:
        raise ValueError('Schematic source changed during export; no file was delivered')
    if await _metadata(w, p) != before:
        raise ValueError('Schematic metadata or page scope changed during export')
    if all_schematics is not None and await w.api(p, 'dmt_Schematic.getAllSchematicsInfo') != all_schematics:
        raise ValueError('Project schematic scope changed during manufacturing export')
    folder = (Path(w.store.directory) / 'exports' / uuid4().hex).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    output = folder / actual_name
    if output.resolve().parent != folder:
        raise ValueError('Export file path escaped its artifact directory')
    output.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if output.stat().st_size != len(raw) or hashlib.sha256(output.read_bytes()).hexdigest() != digest:
        raise ValueError('Saved export file failed length/hash verification')
    result = {'state': 'exported', 'current_state_verified': True, 'artifact_type': kind, 'format': format, 'container': container,
              'path': str(output), 'name': actual_name, 'bytes': len(raw), 'sha256': digest,
              'project_id': p['project_id'], 'schematic_id': p['schematic_id'],
              'scope': {'requested': scope, 'document_ids': ids,
                        'native_api': path, 'native_scope': requested,
                        'host': host_scope, 'bom_verification': bom_scope, 'netlist_verification': netlist_scope},
              'source_before': source_before, 'source_after': source_after,
              'metadata_id': w.store.save('schematic-export-metadata', before),
              'verification': ('Netlist scope, measured layer defaults and saved file length/hash verified' if defaults else
                               'Native file structure, explicit scope, stable page sources and saved file length/hash verified')}
    return {**result, 'artifact_id': w.store.save('schematic-export', result)}


def _title_patch(p, original):
    fields = p.get('title_block_data') or {}
    show = p.get('show_title_block')
    if show is not None and type(show) is not bool:
        raise ValueError('show_title_block must be boolean')
    if not isinstance(fields, dict) or len(fields) > 40 or not fields and show is None:
        raise ValueError('Title-block operation needs bounded fields or a visibility change')
    existing = original.get('titleBlockData') or {}
    for key, patch in fields.items():
        if key not in existing or key == '@Page Name':
            raise ValueError('Unknown title-block field; use rename for @Page Name')
        if (not isinstance(patch, dict) or not patch or set(patch) - {'showTitle', 'showValue', 'value'}
                or any(type(patch[k]) is not bool for k in ('showTitle', 'showValue') if k in patch)):
            raise ValueError('Invalid title-block field patch')
        value = patch.get('value', '')
        if not isinstance(value, (str, int, float, bool)) or len(str(value)) > 1000:
            raise ValueError('Title-block value must be a bounded scalar')
        try:
            json.dumps(value, allow_nan=False)
        except ValueError as error:
            raise ValueError('Title-block value must be finite') from error
    return deepcopy(fields), show


def _native_title_fields(fields, original):
    """V4.1.105 requires both visibility flags even for value-only patches."""
    result = deepcopy(fields)
    for name, patch in result.items():
        existing = (original.get('titleBlockData') or {}).get(name, {})
        for flag in ('showTitle', 'showValue'):
            if flag not in patch:
                if type(existing.get(flag)) is not bool:
                    raise ValueError('Native title-block visibility baseline is unknown')
                patch[flag] = existing[flag]
    return result


def _verify_page_change(before, after, p, created=None):
    if p['action'] == 'copy':
        verify_added_page(before['boards'], after['boards'], p['schematic_id'], created)
        old_ids = [v['uuid'] for v in before['detail']['page']]
        if created in old_ids:
            raise ValueError('Host returned an existing page UUID for copy')
        stripped = deepcopy(after['detail'])
        hits = [v for v in stripped['page'] if v['uuid'] == created]
        stripped['page'] = [v for v in stripped['page'] if v['uuid'] != created]
        if len(hits) != 1 or stripped != before['detail']:
            raise ValueError('Page copy changed metadata outside the new page')
        return
    normalized = deepcopy(after)
    for key in ('boards', 'detail'):
        old_sch = before['detail'] if key == 'detail' else selected_schematic(before['boards'], p['project_id'], p['schematic_id'], p['document_id'])
        new_sch = normalized['detail'] if key == 'detail' else selected_schematic(normalized['boards'], p['project_id'], p['schematic_id'], p['document_id'])
        old = next(v for v in old_sch['page'] if v['uuid'] == p['document_id'])
        new = next(v for v in new_sch['page'] if v['uuid'] == p['document_id'])
        if p['action'] == 'rename':
            if key == 'detail' and display_page_name(new) != p['name']:
                raise ValueError('Requested page name did not survive read-back')
            # Internal names may be lowercased by the host. Only these two name
            # locations are allowed to change; all other metadata stays exact.
            for field in ('name',):
                if field in old: new[field] = old[field]
                else: new.pop(field, None)
            old_title = old.get('titleBlockData') or {}
            new_title = new.get('titleBlockData') or {}
            if '@Page Name' in new_title:
                original = old_title.get('@Page Name', {})
                actual = new_title['@Page Name']
                if not isinstance(actual, dict): raise ValueError('Invalid page name title-block metadata')
                if 'value' in original: actual['value'] = original['value']
                else: actual.pop('value', None)
        else:
            fields, show = _title_patch(p, next(v for v in before['detail']['page'] if v['uuid'] == p['document_id']))
            if show is not None:
                if key == 'detail' and new.get('showTitleBlock') != show:
                    raise ValueError('Title-block visibility did not survive read-back')
                if 'showTitleBlock' in old: new['showTitleBlock'] = old['showTitleBlock']
                else: new.pop('showTitleBlock', None)
            for name, patch in fields.items():
                old_field = (old.get('titleBlockData') or {}).get(name, {})
                new_field = (new.get('titleBlockData') or {}).get(name, {})
                for field, value in patch.items():
                    if key == 'detail' and new_field.get(field) != value:
                        raise ValueError('Title-block field was ignored or differs from the requested value')
                    if field in old_field: new_field[field] = old_field[field]
                    else: new_field.pop(field, None)
    if normalized != before:
        raise ValueError('Page mutation changed unexpected project or page metadata')


async def manage_page(w, p):
    """Apply one copy, rename or title-block action once, then poll read-only proof."""
    action = p.get('action')
    if action not in ('copy', 'rename', 'title_block'):
        raise ValueError('Page action must be copy, rename or title_block')
    await w.check_target(p)
    before = await _metadata(w, p)
    original = next(v for v in before['detail']['page'] if v['uuid'] == p['document_id'])
    snapshot = await w.capture({**p, 'kind': 'sch'})
    if p.get('expected_fingerprint') and p['expected_fingerprint'] != snapshot['fingerprint']:
        raise ValueError('Source fingerprint is stale before page management')
    if action == 'rename':
        name = p.get('name')
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError('Page name must contain 1..80 printable characters')
        if display_page_name(original) == name:
            return {'state': 'no_change', 'current_state_verified': True, 'document_id': p['document_id']}
        if any(display_page_name(v) == name or v.get('name') == name for v in before['detail']['page'] if v['uuid'] != p['document_id']):
            raise ValueError('This page name already exists')
        path, args = 'dmt_Schematic.modifySchematicPageName', [p['document_id'], name]
    elif action == 'title_block':
        fields, show = _title_patch(p, original)
        if ((show is None or show == original.get('showTitleBlock'))
                and all(all(original['titleBlockData'][k].get(f) == v for f, v in patch.items()) for k, patch in fields.items())):
            return {'state': 'no_change', 'current_state_verified': True, 'document_id': p['document_id']}
        path, args = 'dmt_Schematic.modifySchematicPageTitleBlock', [show if show is not None else {'$undefined': True}, _native_title_fields(fields, original)]
    else:
        if p.get('name') is not None:
            raise ValueError('Copy uses the native generated name; rename the verified new page separately')
        path, args = 'dmt_Schematic.copySchematicPage', [p['document_id'], p['schematic_id']]
    result = {'state': 'failed', 'current_state_verified': False, 'action': action, 'project_id': p['project_id'], 'schematic_id': p['schematic_id'],
              'document_id': p['document_id'], 'source_before': snapshot['fingerprint'],
              'before_metadata_id': w.store.save('page-manage-before', before)}
    result.update(await w.backup(p))
    attempted = False

    async def management(path, args=None):
        async def check_project():
            info = await w.service.call(p['session'], 'api.call', {
                'path': 'dmt_Project.getCurrentProjectInfo', 'args': [], 'document_id': ''})
            if not isinstance(info, dict) or info.get('uuid') != p['project_id']:
                raise ValueError('Active project changed during page management')
        await check_project()
        if p.get('_job_id'):
            w.service.jobs.checkpoint(p['_job_id'])
        value = await w.service.call(p['session'], 'api.call', {
            'path': path, 'args': args or [], 'document_id': p['document_id'] if path.endswith('TitleBlock') else '',
            'project_id': p['project_id']})
        await check_project()
        return value

    try:
        await w.check_target(p)
        if await _metadata(w, p) != before or (await w.capture(p))['fingerprint'] != snapshot['fingerprint']:
            raise ValueError('Page metadata or source changed before mutation')
        attempted = True
        accepted = await management(path, args)
        result['host_accepted'] = accepted
        created = None
        if action == 'copy':
            if not isinstance(accepted, str) or not accepted:
                raise ValueError('Host returned no copied page identity')
            created = accepted
            result['created_document_id'] = created
        elif accepted is not True:
            raise ValueError('Host did not confirm the page mutation')
        for attempt in range(21):
            try:
                after = await _metadata(w, p, management)
                _verify_page_change(before, after, p, created)
                break
            except ValueError:
                if attempt == 20: raise
                await asyncio.sleep(.1)
        if action == 'copy':
            result['copy_content_verified'] = False
            try:
                await w.service.activate_target(p['session'], p['project_id'], created)
                copied = await w.capture({**p, 'document_id': created, 'kind': 'sch'})
                result['copied_source_fingerprint'] = copied['fingerprint']
                # A copy necessarily has a new page UUID. All other source
                # records must survive; unexpected host ID rewrites remain
                # explicitly partial rather than being mistaken for a copy.
                before_content = {'records': [v for v in snapshot['records'] if v['type'] != 'DOCHEAD']}
                copied_content = {'records': [v for v in copied['records'] if v['type'] != 'DOCHEAD']}
                if content_fingerprint(before_content) != content_fingerprint(copied_content):
                    raise ValueError('Copied page content differs from the source; inspect the new page before continuing')
                result['copy_content_verified'] = True
            finally:
                await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
        await w.check_target(p)
        after_source = await w.capture(p)
        if after_source['fingerprint'] != snapshot['fingerprint']:
            raise ValueError('Schematic content changed during a page metadata operation')
        result.update(state={'copy': 'copied', 'rename': 'renamed', 'title_block': 'updated'}[action],
                      current_state_verified=True,
                      after_metadata_id=w.store.save('page-manage-after', after), source_after=after_source['fingerprint'],
                      verification='Exact requested page metadata change read back; unrelated project metadata preserved')
    except Exception as error:
        result.update(state='partial' if attempted else 'failed', error=str(error),
                      recovery='No mutation or rollback was retried; inspect observed metadata and backup before continuing')
        if attempted:
            try:
                result['observed_metadata_id'] = w.store.save('page-manage-observed', await _metadata(w, p, management))
            except Exception as read_error:
                result['readback_error'] = str(read_error)
    finally:
        if attempted:
            peer = getattr(w.service, 'extensions', {}).get(p['session'])
            if peer is not None:
                peer['force_activation'] = True
                try:
                    active = await management('dmt_SelectControl.getCurrentDocumentInfo')
                    peer['document'] = {'id': active.get('uuid'), 'project_id': active.get('parentProjectUuid'),
                                        'tab_id': active.get('tabId'), 'type': active.get('documentType')}
                except Exception as error:
                    peer['document'] = {'project_id': p['project_id']}
                    result['active_document_refresh_error'] = str(error)
    return {**result, 'artifact_id': w.store.save('page-manage-result', result)}
