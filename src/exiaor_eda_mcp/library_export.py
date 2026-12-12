"""Inspect independent library exports without trusting the active editor or save ACK.

Archives are read in memory, never extracted.  Only native formats supported by
observed exports are accepted; an unrecognised format cannot certify persistence.
"""
import base64
import binascii
from collections import Counter
import hashlib
import io
import json
import math
from pathlib import PurePosixPath
import re
import stat
import zipfile


MAX_ARCHIVE_BYTES = 12 * 1024 * 1024
# A normal V3 project export can contain one ~12 MiB .epru member even when
# the compressed archive is below 3 MiB. Keep a finite per-member bound while
# allowing those project manifests through the independent instance inspector.
MAX_MEMBER_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
# Whole-project exports include all revisions and page thumbnails. Their caller
# may opt into this separate finite budget; single-library inspections retain
# the smaller defaults above. No caller can request an unbounded expansion.
MAX_PROJECT_TOTAL_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 128
MAX_ROWS = 100_000
MAX_CONTACTS = 2000
_IDENTITY = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_GRAPHICS = {'RECT', 'CIRCLE', 'ARC', 'POLY', 'POLYLINE', 'POLYGON', 'LINE', 'TEXT', 'IMAGE', 'BEZIER'}


class LibraryExportError(ValueError):
    """The exported archive does not establish the requested saved asset."""


class UnsupportedLibraryExport(LibraryExportError):
    """The export format is not supported; do not report it as verified."""


def _identity(value, label):
    if not isinstance(value, str) or not _IDENTITY.fullmatch(value):
        raise LibraryExportError(f'An explicit bounded {label} is required')
    return value


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise LibraryExportError('Duplicate JSON field in library export')
        result[key] = value
    return result


def _invalid_constant(_value):
    raise LibraryExportError('Non-finite JSON value')


def _json(text):
    try:
        return json.loads(text, object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (json.JSONDecodeError, RecursionError) as error:
        raise LibraryExportError('Invalid bounded JSON in library export') from error


def _raw(value):
    if isinstance(value, bytes):
        raw = value
    elif isinstance(value, dict) and value.get('kind') == 'file':
        encoded = value.get('base64')
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_ARCHIVE_BYTES + 2) // 3):
            raise LibraryExportError('Library archive exceeds the encoded size limit')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise LibraryExportError('Invalid library archive base64') from error
        if 'size' in value and value['size'] != len(raw):
            raise LibraryExportError('Library archive size differs from its file descriptor')
    else:
        raise LibraryExportError('An independent native library file export is required')
    if not raw or len(raw) > MAX_ARCHIVE_BYTES:
        raise LibraryExportError('Library archive exceeds the inspection size limit or is empty')
    return raw


def _members(raw, *, max_member_bytes=None, max_total_bytes=None):
    total_limit = MAX_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
    if isinstance(total_limit, bool) or not isinstance(total_limit, int) or not 1 <= total_limit <= MAX_PROJECT_TOTAL_BYTES:
        raise LibraryExportError('Invalid bounded archive total budget')
    member_limit=min(MAX_MEMBER_BYTES,total_limit) if max_member_bytes is None else max_member_bytes
    if isinstance(member_limit,bool) or not isinstance(member_limit,int) or not 1<=member_limit<=total_limit:
        raise LibraryExportError('Invalid bounded archive member budget')
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_MEMBERS:
                raise LibraryExportError('Library archive has an invalid member count')
            names, total, result = set(), 0, {}
            for entry in entries:
                name = entry.filename
                if entry.orig_filename != name:
                    raise LibraryExportError('Unsafe archive member path normalization')
                parts = name.rstrip('/').split('/')
                if (not name or len(name) > 240 or '\\' in name or ':' in name or '\x00' in name
                        or name.startswith('/') or any(part in ('', '.', '..') for part in parts)):
                    raise LibraryExportError('Unsafe archive member path')
                folded = name.rstrip('/').casefold()
                if folded in names:
                    raise LibraryExportError('Duplicate archive member path')
                names.add(folded)
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
                    raise LibraryExportError('Unsupported archive member type')
                if entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise UnsupportedLibraryExport('Encrypted or unsupported compressed library archive')
                total += entry.file_size
                if entry.file_size > member_limit or total > total_limit:
                    raise LibraryExportError(
                        f'Expanded library archive exceeds the inspection size limit: '
                        f'member={name!r}, member_bytes={entry.file_size}, '
                        f'member_limit={member_limit}, total_bytes={total}, total_limit={total_limit}')
            # Validate the entire directory before inflating any member. An
            # unsafe or oversized late entry cannot cause partial expansion.
            for entry in entries:
                name = entry.filename
                if not entry.is_dir():
                    with archive.open(entry) as stream:
                        data = stream.read(member_limit + 1)
                    if len(data) != entry.file_size or len(data) > member_limit:
                        raise LibraryExportError('Library member size mismatch')
                    result[name] = data
            return result
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError) as error:
        raise LibraryExportError('Invalid native library ZIP archive') from error


def _text(data):
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        raise UnsupportedLibraryExport('Library source is not supported UTF-8 text') from error


def _metadata(members, kind, uuid, library):
    name = f'{kind}.json'
    if name not in members:
        raise UnsupportedLibraryExport(f'Missing native {name} metadata; unsupported export format')
    metadata = _json(_text(members[name]))
    return _asset_metadata(metadata, kind, uuid, library), metadata


def _asset_metadata(metadata, kind, uuid, library):
    collection = metadata.get(kind + 's') if isinstance(metadata, dict) else None
    asset = collection.get(uuid) if isinstance(collection, dict) else None
    if not isinstance(asset, dict) or asset.get('uuid') != uuid:
        raise LibraryExportError(f'Exported {kind} identity differs from the requested UUID')
    if library is not None and asset.get('path') != library:
        raise LibraryExportError(f'Exported {kind} library identity differs from the requested library UUID')
    return asset


def _source(members, kind, uuid):
    extension = {'symbol': '.esym', 'footprint': '.efoo'}[kind]
    matches = [name for name in members if PurePosixPath(name).suffix.casefold() == extension
               and PurePosixPath(name).stem == uuid]
    if len(matches) != 1:
        raise LibraryExportError(f'Expected exactly one exported {kind} source matching the requested UUID')
    source = _text(members[matches[0]])
    rows = []
    for line in source.splitlines():
        if not line.strip():
            continue
        if len(line) > 256 * 1024 or len(rows) >= MAX_ROWS:
            raise LibraryExportError('Library source exceeds the bounded record limit')
        row = _json(line)
        if not isinstance(row, list) or not row or not isinstance(row[0], str):
            raise UnsupportedLibraryExport('Unsupported native library record format')
        rows.append(row)
    expected = 'SYMBOL' if kind == 'symbol' else 'FOOTPRINT'
    if not rows or rows[0][:2] != ['DOCTYPE', expected]:
        raise UnsupportedLibraryExport(f'Unsupported {kind} source header')
    if sum(row[0] == 'DOCTYPE' for row in rows) != 1:
        raise LibraryExportError('Ambiguous native library source header')
    return source, rows


def _finite(values):
    return all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values)


def _symbol(members, uuid):
    source, rows = _source(members, 'symbol', uuid)
    if rows[0] != ['DOCTYPE', 'SYMBOL', '1.1']:
        raise UnsupportedLibraryExport('Unsupported symbol source version')
    parts, current, pins, attributes = [], None, {}, []
    line_styles = {row[1]: row for row in rows if row[0] == 'LINESTYLE' and len(row) >= 7}
    rectangles = []
    counts = Counter(row[0] for row in rows)
    for row in rows:
        if row[0] == 'PART':
            # Legacy single-part symbols (including the inspected C4 capacitor)
            # legitimately use an empty name. Preserve it; never infer a name
            # or accept unnamed parts where multipart selection is ambiguous.
            if (len(row) < 3 or not isinstance(row[1], str)
                    or (not row[1] and counts['PART'] != 1)
                    or any(p['name'] == row[1] for p in parts)):
                raise LibraryExportError('Invalid or duplicate symbol subpart')
            if not isinstance(row[2], dict):
                raise UnsupportedLibraryExport('Unsupported symbol subpart record')
            current = {'name': row[1], 'bbox': row[2].get('BBOX'), 'pins': [], 'graphics_count': 0}
            parts.append(current)
        elif row[0] == 'PIN':
            if current is None or len(row) < 8 or not isinstance(row[1], str) or not row[1] or not _finite(row[4:8]):
                raise LibraryExportError('Invalid or unmeasurable native symbol pin')
            key = (current['name'], row[1])
            if key in pins or len(pins) >= MAX_CONTACTS:
                raise LibraryExportError('Duplicate or oversized native symbol pin set')
            pin = {'id': row[1], 'x': row[4], 'y': row[5], 'length': row[6], 'rotation': row[7]}
            current['pins'].append(pin)
            pins[key] = pin
        elif row[0] == 'ATTR' and len(row) > 4 and current is not None:
            if not isinstance(row[2], str) or not isinstance(row[3], str):
                raise LibraryExportError('Invalid native pin attribute identity')
            attributes.append((current['name'], row[2], row[3], row[4]))
        elif row[0] in _GRAPHICS:
            if current is None:
                raise LibraryExportError('Symbol graphic is outside a subpart')
            current['graphics_count'] += 1
            if row[0] == 'RECT' and len(row) >= 10:
                style = line_styles.get(row[9], [])
                rectangles.append({'id': row[1], 'part': current['name'],
                                   'fill_color': style[4] if style else None,
                                   'fill_style': style[6] if style else None})
    for part, primitive, name, value in attributes:
        pin = pins.get((part, primitive))
        field = {'NUMBER': 'number', 'NAME': 'name', 'Pin Type': 'type'}.get(name)
        if pin is not None and field:
            if field in pin:
                raise LibraryExportError('Duplicate native pin attribute')
            if not isinstance(value, (str, int)) or isinstance(value, bool):
                raise LibraryExportError('Invalid native pin attribute')
            pin[field] = str(value)
    if not pins and (len(parts)!=1 or parts[0]['graphics_count']==0):
        raise LibraryExportError('Persisted symbol is blank or has no electrical pins')
    for part in parts:
        numbers = [p.get('number', '') for p in part['pins']]
        if (not numbers and not (len(parts)==1 and part['graphics_count']>0)) or any(not n.strip() for n in numbers) or len(set(numbers)) != len(numbers):
            raise LibraryExportError('Incomplete or ambiguous saved symbol pin numbers')
        part['pin_numbers'] = numbers
    return {'kind': 'symbol', 'uuid': uuid, 'format': 'esym-1.1', 'parts': parts,
            'pin_numbers': sorted({p['number'] for p in pins.values()}), 'pin_count': len(pins),
            'graphics_count': sum(p['graphics_count'] for p in parts), 'record_counts': dict(counts),
            'rectangles': rectangles,
            'source_sha256': hashlib.sha256(source.encode('utf-8')).hexdigest()}


def _footprint(members, uuid):
    source, rows = _source(members, 'footprint', uuid)
    if rows[0] != ['DOCTYPE', 'FOOTPRINT', '1.8']:
        raise UnsupportedLibraryExport('Unsupported footprint source version')
    # Field positions checked against SMD, DIP-8 and M2.5 official exports,
    # plus installed 3.2.149 decodeWorker.parsePad/onPad (plated is row[15]).
    pads, graphics, ids, counts = [], [], set(), Counter(row[0] for row in rows)
    for row in rows:
        if row[0] == 'HEAD':
            if len(row) != 2 or not isinstance(row[1], dict):
                raise UnsupportedLibraryExport('Unsupported footprint HEAD record')
            if row[1].get('uuid') not in (None, '', uuid):
                raise LibraryExportError('Footprint source HEAD identity differs from the requested UUID')
        if row[0] not in _GRAPHICS | {'PAD', 'FILL', 'STRING', 'REGION', 'OBJ'}:
            continue
        if len(row) < 5 or not isinstance(row[1], str) or not row[1] or row[1] in ids:
            raise LibraryExportError('Invalid or duplicate native footprint primitive identity')
        ids.add(row[1])
        layer = row[3] if row[0]=='REGION' else row[4]
        if not isinstance(layer, int) or isinstance(layer, bool) or layer <= 0:
            raise LibraryExportError('Invalid native footprint primitive layer')
        if row[0] != 'PAD':
            graphics.append(_footprint_graphic(row))
            continue
        if len(row) not in range(22, 28) or len(pads) >= MAX_CONTACTS:
            raise UnsupportedLibraryExport('Unsupported or oversized footprint PAD record layout')
        if (not isinstance(row[5], str) or len(row[5]) > 128
                or not _finite(row[6:9] + row[12:15]) or row[15] not in (0, 1)
                or isinstance(row[15], bool) or row[16] not in (0, 1, 2)):
            raise LibraryExportError('Invalid native footprint pad coordinates, number, or plating flag')
        hole, pad = _footprint_hole(row[9]), _footprint_pad_shape(row[10])
        # Current-host SMD getters/source report Hole=null, while efoo-1.8
        # export serializes this exact 0.001 mm round placeholder. It is not a
        # drill. Keep its raw tuple visible; do not generalize to tiny holes,
        # multilayer pads, offsets/rotation, or other unobserved pad settings.
        hole_is_placeholder = (layer in (1, 2) and pad is not None and bool(row[5].strip())
                               and hole == ['ROUND', .03937, .03937]
                               and row[12:15] == [0, 0, 0] and row[15:17] == [1, 0])
        has_hole = hole is not None and hole[1] > 0 and hole[2] > 0 and not hole_is_placeholder
        if pad is None and (not has_hole or row[15]):
            raise LibraryExportError('A saved electrical pad has no copper shape')
        if not row[5].strip() and not (has_hole and row[15] == 0):
            raise LibraryExportError('Unnumbered pad is not a non-plated mechanical hole')
        special = row[11]
        if not isinstance(special, list):
            raise UnsupportedLibraryExport('Unsupported special footprint pad structure')
        for value in special:
            if not isinstance(value, list) or len(value) != 3 or not _finite(value[:2]):
                raise UnsupportedLibraryExport('Unsupported special footprint pad layer range')
            _footprint_pad_shape(value[2])
        # Current installed decoder parsePad/onPad maps these four positions
        # to top/bottom solder, then top/bottom paste expansion (native mil).
        # None means use the native rule; numeric zero is an explicit override.
        mask_expansion = dict(zip(('topSolderMask','bottomSolderMask','topPasteMask','bottomPasteMask'),row[17:21]))
        if not _finite([v for v in mask_expansion.values() if v is not None]):
            raise LibraryExportError('Invalid native footprint mask expansion')
        from .library_pad_geometry import native_corner_radius
        pads.append({'id': row[1], 'layer': row[4], 'number': row[5], 'x': row[6], 'y': row[7],
                     'rotation': row[8], 'hole': hole, 'pad': pad, 'special_pad': special,
                      **({'corner_radius_mm':native_corner_radius(pad)*.0254} if pad and pad[0]=='RECT' else {}),
                     'mask_expansion': mask_expansion,
                     'hole_offset_x': row[12], 'hole_offset_y': row[13], 'hole_rotation': row[14],
                     'plated': bool(row[15]), 'pad_type': row[16], 'has_hole': has_hole,
                     'hole_is_placeholder': hole_is_placeholder})
    numbers = [pad['number'] for pad in pads if pad['number'].strip()]
    # Native footprints legitimately repeat a number for electrically common
    # shell/exposed pads. Preserve every physical pad and report the grouping;
    # never collapse geometry into a dictionary keyed only by that number.
    shared={n:[p['id'] for p in pads if p['number']==n] for n in set(numbers) if numbers.count(n)>1}
    if not pads and not graphics:
        raise LibraryExportError('Persisted footprint is blank')
    holes = [pad for pad in pads if pad['has_hole']]
    mechanical = [pad for pad in holes if not pad['plated']]
    return {'kind': 'footprint', 'uuid': uuid, 'format': 'efoo-1.8', 'units': 'mil',
            'unit_exceptions':{'pad.RECT[3]':'percent_of_half_shorter_side'},
            'pads': pads, 'pad_numbers': sorted(set(numbers)), 'pad_count': len(pads),
            'shared_pad_numbers':shared,
            'electrical_pad_count': len(numbers), 'holes': holes, 'hole_count': len(holes),
            'mechanical_holes': mechanical, 'npth_count': len(mechanical),
            'graphics': graphics, 'graphics_count': len(graphics), 'record_counts': dict(counts),
            'source_sha256': hashlib.sha256(source.encode('utf-8')).hexdigest()}


def _footprint_hole(value):
    if value is None:
        return None
    if (not isinstance(value, list) or len(value) != 3 or value[0] not in ('ROUND', 'RECT', 'SLOT')
            or not _finite(value[1:]) or min(value[1:]) < 0):
        raise UnsupportedLibraryExport('Unsupported native footprint hole shape')
    if (value[1] == 0) != (value[2] == 0):
        raise LibraryExportError('Invalid zero-sized footprint hole dimension')
    return value


def _footprint_pad_shape(value):
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        raise UnsupportedLibraryExport('Unsupported native footprint copper shape')
    if value[0] in ('RECT', 'ELLIPSE', 'OVAL'):
        expected = (3, 4) if value[0] == 'RECT' else (3,)
        if len(value) not in expected or not _finite(value[1:]) or min(value[1:3]) <= 0:
            raise LibraryExportError('Invalid native footprint copper dimensions')
        if value[0]=='RECT':
            from .library_pad_geometry import native_corner_radius
            try:native_corner_radius(value)
            except ValueError as error:raise LibraryExportError(str(error)) from error
    elif value[0] in ('POLY', 'POLYGON') and len(value) == 2:
        _footprint_path(value[1])
    else:
        raise UnsupportedLibraryExport('Unsupported native footprint copper shape')
    return value


def _footprint_path(path):
    # Retain the exact supported native path; do not convert arcs to guessed lines.
    if not isinstance(path, list) or not path or len(path) > 20_000:
        raise UnsupportedLibraryExport('Unsupported or oversized footprint path')
    if path[0] == 'CIRCLE':
        if len(path) != 4 or not _finite(path[1:]) or path[3] <= 0:
            raise LibraryExportError('Invalid native footprint circle path')
        return
    if path[0] == 'R':
        if len(path)!=7 or not _finite(path[1:]) or min(path[3:5])<=0 or path[6]<0:
            raise LibraryExportError('Invalid native footprint rectangle path')
        return
    if len(path) < 5 or not _finite(path[:2]):
        raise UnsupportedLibraryExport('Unsupported footprint path origin')
    offset = 2
    while offset < len(path):
        command = path[offset]
        if command == 'L':
            offset += 1
            start = offset
            while offset < len(path) and not isinstance(path[offset], str):
                offset += 1
            values = path[start:offset]
            if not values or len(values) % 2 or not _finite(values):
                raise LibraryExportError('Invalid native footprint line path')
        elif command == 'ARC':
            if offset + 3 >= len(path) or not _finite(path[offset + 1:offset + 4]):
                raise LibraryExportError('Invalid native footprint arc path')
            offset += 4
        else:
            raise UnsupportedLibraryExport('Unsupported footprint path command')


def _footprint_graphic(row):
    base = {'id': row[1], 'kind': row[0], 'layer': row[4], 'source_row': row}
    if row[0] == 'REGION':
        if len(row) not in (8,9) or (len(row)==9 and not isinstance(row[8],str)) or not _finite([row[4]]) or row[4]<0 or not isinstance(row[5],list) or not row[5] or any(type(v)!=int or v not in {2,3,5,6,7,8,9} for v in row[5]) or len(set(row[5]))!=len(row[5]) or not isinstance(row[6],list) or not row[6]:
            raise LibraryExportError('Invalid native footprint REGION record')
        for path in row[6]:_footprint_path(path)
        return {**base,'layer':row[3],'width':row[4],'rules':sorted(row[5]),'paths':row[6]}
    if row[0] == 'POLY':
        if len(row) != 8 or not _finite([row[5]]) or row[5] < 0:
            raise LibraryExportError('Invalid native footprint POLY record')
        _footprint_path(row[6])
        return {**base, 'width': row[5], 'path': row[6]}
    if row[0] == 'FILL':
        if len(row) != 9 or not _finite([row[5]]) or not isinstance(row[7], list) or not row[7]:
            raise LibraryExportError('Invalid native footprint FILL record')
        for path in row[7]:
            _footprint_path(path)
        return {**base, 'width': row[5], 'paths': row[7], 'fill_mode':row[6]}
    if row[0] == 'LINE':
        if len(row) != 11 or not _finite(row[5:10]) or row[9] <= 0:
            raise LibraryExportError('Invalid native footprint LINE record')
        return {**base, 'start_x': row[5], 'start_y': row[6], 'end_x': row[7], 'end_y': row[8], 'width': row[9]}
    raise UnsupportedLibraryExport(f'Footprint graphic {row[0]} has not been validated')


def inspect_library_export(file_value, kind, expected_uuid, expected_library_uuid=None):
    """Return a verified persisted-geometry summary, or fail closed.

    ``expected_uuid`` is mandatory. Library metadata is also checked when the
    library UUID is supplied. The source hash uses decoded UTF-8 (without BOM),
    matching component_inspection.symbol_parts. A device is verified only when
    its associated symbol and any associated footprint also pass inspection.
    """
    if kind not in {'symbol', 'footprint', 'device'}:
        raise LibraryExportError('Expected symbol, footprint, or device kind')
    uuid = _identity(expected_uuid, 'asset UUID')
    library = _identity(expected_library_uuid, 'library UUID') if expected_library_uuid is not None else None
    raw = _raw(file_value)
    members = _members(raw)
    asset, metadata = _metadata(members, kind, uuid, library)
    if kind in {'symbol', 'footprint'}:
        result = (_symbol if kind == 'symbol' else _footprint)(members, uuid)
    else:
        attributes = asset.get('attributes')
        if not isinstance(attributes, dict) or not attributes.get('Symbol'):
            raise LibraryExportError('Exported device has no saved symbol association')
        associations = {}
        for associated, field in [('symbol', 'Symbol'), ('footprint', 'Footprint')]:
            target = attributes.get(field)
            if not target:
                continue
            target = _identity(target, f'associated {associated} UUID')
            _asset_metadata(metadata, associated, target, library)
            associations[associated] = (_symbol if associated == 'symbol' else _footprint)(members, target)
        result = {'kind': 'device', 'uuid': uuid, 'format': 'elibz-device', 'associations': associations,
                  'pin_numbers': associations['symbol']['pin_numbers'],
                  'pin_count': associations['symbol']['pin_count'],
                  'pad_numbers': associations.get('footprint', {}).get('pad_numbers', []),
                  'pad_count': associations.get('footprint', {}).get('pad_count', 0),
                  'source_sha256': hashlib.sha256(members['device.json']).hexdigest()}
    return {**result, 'libraryUuid': asset.get('path'), 'archive_sha256': hashlib.sha256(raw).hexdigest(),
            'verified': True, 'verification_scope': 'Independent exported library metadata and native geometry'}
