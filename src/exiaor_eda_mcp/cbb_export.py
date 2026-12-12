"""Content evidence from official CBB epro2 exports, without opening a project.

ZIP bookkeeping is not content. Ticketed native records are replayed before
hashing; only DOCHEAD.updateTime and record ticket/firstTicket are omitted.
Every other source property (including unfamiliar clocks) remains significant.
"""
from copy import deepcopy
import hashlib
from pathlib import Path, PurePosixPath
from uuid import uuid4

from .library_export import _raw, _members, _text, _json, _identity
from .schematic_documents import _file_name
from .store import fingerprint


MAX_ROWS = 100_000
MAX_BLOCKS = 5000


def _canonical_source(source):
    lines = source.splitlines()
    if not lines or len(lines) > MAX_ROWS:
        raise ValueError('CBB source is empty or exceeds the bounded record limit')
    blocks, current = {}, None
    for line in lines:
        if not line.strip():
            continue
        if len(line) > 1024 * 1024 or '||' not in line:
            raise ValueError('Unsupported CBB native record boundary')
        head_text, value_text = line.split('||', 1)
        header = _json(head_text)
        value_text = value_text.removesuffix('|')
        value = _json(value_text) if value_text else None
        if (not isinstance(header, dict) or not isinstance(header.get('type'), str)
                or not header['type'] or len(header['type']) > 64):
            raise ValueError('Invalid CBB native record header')
        kind = header['type']
        if kind == 'DOCHEAD':
            if not isinstance(value, dict) or not isinstance(value.get('docType'), str) or not value['docType']:
                raise ValueError('CBB has an invalid or deleted document header')
            identifier = _identity(value.get('uuid'), 'CBB document UUID')
            key = (value['docType'], identifier)
            if key in blocks or len(blocks) >= MAX_BLOCKS:
                raise ValueError('CBB contains duplicate or too many document headers')
            properties = {k: v for k, v in value.items() if k != 'updateTime'}
            current = {'header': {k: v for k, v in header.items() if k not in ('ticket', 'firstTicket')},
                       'properties': properties, 'rows': {}}
            blocks[key] = current
            continue
        if current is None:
            raise ValueError('CBB source records precede their document header')
        identifier = header.get('id')
        if not isinstance(identifier, str) or not identifier or len(identifier) > 512:
            raise ValueError('CBB source record has no unambiguous identity')
        ticket = header.get('ticket', 0)
        if type(ticket) is not int or ticket < 0:
            raise ValueError('CBB source has an invalid replay ticket')
        if value is not None and not isinstance(value, dict):
            raise ValueError('Unsupported CBB native property record')
        row = {'header': {k: v for k, v in header.items() if k not in ('ticket', 'firstTicket')}, 'properties': value}
        key = (kind, identifier)
        previous = current['rows'].get(key)
        if previous is not None:
            if ticket < previous['ticket']:
                continue
            if ticket == previous['ticket'] and row != previous['row']:
                raise ValueError('Conflicting CBB records share the same replay ticket')
        current['rows'][key] = {'ticket': ticket, 'row': row}
    if not blocks:
        raise ValueError('CBB export contains no native document headers')
    canonical = {}
    for key, block in sorted(blocks.items()):
        canonical[key] = {'header': block['header'], 'properties': block['properties'],
                          'rows': [entry['row'] for _, entry in sorted(block['rows'].items())
                                   if entry['row']['properties'] is not None]}
    return canonical


def _expected_assets(item):
    pages, symbols = set(), set()
    if not isinstance(item, dict) or not isinstance(item.get('boards'), list):
        raise ValueError('CBB metadata does not expose its board/asset identities')
    for board in item['boards']:
        schematic = board.get('schematic') or {}
        for page in schematic.get('page', []):
            identifier = _identity(page.get('uuid'), 'CBB page UUID')
            if identifier in pages:
                raise ValueError('Duplicate CBB page identity in library metadata')
            pages.add(identifier)
        symbol = schematic.get('cbbSymbol') or {}
        if symbol.get('uuid'):
            identifier = _identity(symbol['uuid'], 'CBB symbol UUID')
            if identifier in symbols:
                raise ValueError('Duplicate CBB symbol identity in library metadata')
            symbols.add(identifier)
    return pages, symbols


def inspect_cbb_export(value, item, asset_uuid, mode):
    """Return bounded canonical evidence; source/file payload never leaves this function."""
    if mode not in ('page', 'symbol'):
        raise ValueError('CBB source mode must be page or symbol')
    identifier = _identity(asset_uuid, 'selected CBB asset UUID')
    pages, symbols = _expected_assets(item)
    expected = pages if mode == 'page' else symbols
    if identifier not in expected:
        raise ValueError('Selected source asset is outside the requested CBB metadata')
    if not isinstance(value, dict) or value.get('kind') != 'file':
        raise ValueError('CBB content verification needs an official native File export')
    name = _file_name(value.get('name'))
    if PurePosixPath(name).suffix.casefold() != '.epro2':
        raise ValueError('CBB export must use the inspectable epro2 format')
    raw = _raw(value)
    if type(value.get('size')) is not int or value['size'] != len(raw):
        raise ValueError('CBB native File descriptor has an invalid size')
    members = _members(raw)
    sources = [key for key in members if PurePosixPath(key).suffix.casefold() == '.epru']
    if len(sources) != 1 or 'project2.json' not in members:
        raise ValueError('CBB epro2 must contain one native source and project2.json')
    metadata = _json(_text(members['project2.json']))
    if (not isinstance(metadata, dict) or metadata.get('cbb_project') is not True
            or not isinstance(item.get('name'), str) or not item['name']
            or metadata.get('title') != item['name']):
        raise ValueError('Exported CBB title/type differs from the requested library scope')
    blocks = _canonical_source(_text(members[sources[0]]))
    actual_pages = {uid for kind, uid in blocks if kind == 'SCH_PAGE'}
    if actual_pages != pages or any(('SYMBOL', uid) not in blocks for uid in symbols):
        raise ValueError('Exported CBB page/symbol manifest differs from library metadata')
    selected = blocks.get(('SCH_PAGE' if mode == 'page' else 'SYMBOL', identifier))
    if selected is None or not any(row['header']['type'] not in ('META', 'META_MODIFY', 'CANVAS') for row in selected['rows']):
        raise ValueError('Selected CBB source asset is missing or blank')
    canonical_members = {}
    for member, data in sorted(members.items()):
        if member == sources[0]:
            canonical_members[member] = fingerprint([{'doc_type': kind, 'uuid': uid, **block}
                                                     for (kind, uid), block in sorted(blocks.items())])
        elif PurePosixPath(member).suffix.casefold() == '.json':
            canonical_members[member] = fingerprint(_json(_text(data)))
        else:
            canonical_members[member] = hashlib.sha256(data).hexdigest()
    return {'format': 'epro2', 'name': name, 'bytes': len(raw), 'archive_sha256': hashlib.sha256(raw).hexdigest(),
            'content_fingerprint': fingerprint(canonical_members), 'document_count': len(blocks),
            'member_count': len(members), 'page_count': len(actual_pages),
            'selected_asset': {'uuid': identifier, 'mode': mode, 'source_fingerprint': fingerprint(selected),
                               'record_count': len(selected['rows'])},
            'canonicalization': 'ZIP metadata ignored; replay tickets applied; only DOCHEAD.updateTime and header ticket/firstTicket omitted',
            'identity_evidence': 'Exact native page and symbol UUIDs plus CBB title/type match metadata from the requested library UUID'}


async def capture_cbb(w, p):
    """Capture one independently exported CBB version without changing editor context."""
    cbb = _identity(p.get('cbb_uuid'), 'CBB UUID')
    library = _identity(p.get('library_uuid'), 'CBB library UUID')
    before = await w.api(p, 'lib_Cbb.get', [cbb, library])
    if not isinstance(before, dict) or before.get('uuid') != cbb or before.get('libraryUuid') != library:
        raise ValueError('CBB library metadata identity differs from the requested source')
    # Freeze metadata: host adapters or fakes may reuse object instances.
    before = deepcopy(before)
    value = await w.api(p, 'sys_FileManager.getCbbFileByCbbUuid', [cbb, library, {'fileType': 'epro2'}])
    evidence = inspect_cbb_export(value, before, p.get('asset_uuid'), p.get('mode', 'symbol'))
    if await w.api(p, 'lib_Cbb.get', [cbb, library]) != before:
        raise ValueError('CBB metadata changed during its independent source capture')
    folder = (Path(w.store.directory) / 'exports' / uuid4().hex).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / evidence['name']
    if target.resolve().parent != folder:
        raise ValueError('CBB evidence path escaped its artifact directory')
    target.write_bytes(_raw(value))
    if (target.stat().st_size != evidence['bytes']
            or hashlib.sha256(target.read_bytes()).hexdigest() != evidence['archive_sha256']):
        raise ValueError('Saved CBB evidence failed length/hash verification')
    evidence.update(path=str(target), cbb_uuid=cbb, library_uuid=library, metadata_fingerprint=fingerprint(before),
                    freshness='independent library export captured at this call; not an atomic host/library transaction')
    return {**evidence, 'artifact_id': w.store.save('cbb-native-source-evidence', evidence)}
