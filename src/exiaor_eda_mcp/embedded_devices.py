"""Prove project-local device bindings against the active CLI window and its saved sheet."""
import hashlib
import json
import re

from . import eprj3
from .document_refresh import _plain
from .schematic_reopen import component_digest
from .store import fingerprint
from .text_patch import _object, source_records


def candidates(components):
    return [c for c in components if isinstance(c.get('Component'), dict)
            and c['Component'].get('libraryUuid') == '' and c['Component'].get('uuid')
            and c.get('ComponentType') == 'part']


def _require(condition, label):
    if not condition:
        raise ValueError(f'Embedded device verification failed: {label}')


def _attributes(rows, owners):
    result = {key: {} for key in owners}
    for attr in rows:
        key, owner = attr.get('key'), attr.get('parentId')
        if owner in result and key in ('Device', 'Symbol', 'Unique ID', 'Designator'):
            _require(key not in result[owner], 'duplicate identity attribute')
            result[owner][key] = attr.get('value')
    return result


def _saved(index, group, doc, cache=None):
    report = eprj3.inspect_eprj3(index, cache=cache, allow_empty=True)
    pages = [page for page in report['pages'] if (page['id'], page['schematic']) == (doc, group)]
    _require(report['state'] == 'complete' and len(pages) == 1, 'ambiguous or incomplete local project')
    page = pages[0]
    data = eprj3.read_sheet(index.parent / page['file'])
    _require(hashlib.sha256(data).hexdigest() == page['sha256'], 'sheet changed during inspection')
    return eprj3._documents(data)


def _unique(rows, field, label):
    _require(isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get(field), str)
                                         and row[field] for row in rows), label)
    result = {row[field]: row for row in rows}
    _require(len(result) == len(rows), label)
    return result


MARKERS = {'netport', 'netflag'}


def _device_cache(row, reference):
    raw = (row.get('attrs') or {}).get('DeviceName')
    return (isinstance(reference, dict) and isinstance(reference.get('libraryUuid'), str)
            and bool(reference['libraryUuid'].strip()) and bool(reference.get('name'))
            and bool(re.fullmatch('(?:[a-f0-9]{16}|[a-f0-9]{32})', str(reference.get('uuid'))))
            and isinstance(raw, str) and json.loads(raw, object_pairs_hook=_object)
            == dict(uuid=reference['uuid'], source='', name=reference['name']))


def _library_cache(row, part, attributes):
    """V4 can stage a C2826937 with an exact UUID but an empty display name."""
    device = part.get('Component') or {}
    if _device_cache(row, device):
        return True
    from .switch_replacement import TARGET
    symbol = part.get('Symbol') or {}
    raw = (row.get('attrs') or {}).get('DeviceName')
    if (part.get('ComponentType') != 'part' or part.get('SupplierId') != 'C2826937'
            or part.get('ManufacturerId') != TARGET or device.get('name') != TARGET
            or part.get('SubPartName') != TARGET + '.1' or row.get('partId') != part['SubPartName']
            or not device.get('libraryUuid') or symbol.get('libraryUuid') != device['libraryUuid']
            or symbol.get('name') != TARGET or not symbol.get('uuid')
            or not re.fullmatch('[a-f0-9]{16}', str(device.get('uuid')))
            or not isinstance(raw, str) or json.loads(raw, object_pairs_hook=_object) !=
                dict(uuid=device['uuid'], source='', name='')):
        return False
    expected = {'Supplier Part': 'C2826937', 'Manufacturer Part': TARGET, 'Symbol': symbol['uuid'],
                'Designator': part.get('Designator'), 'Unique ID': part.get('UniqueId'), 'Device': ''}
    seen = {}
    for field in attributes:
        key = field.get('key')
        if field.get('parentId') == part['PrimitiveId'] and key in expected:
            if key in seen:
                return False
            seen[key] = field.get('value')
    return seen == expected


def _ground_default(fields, source, marker):
    """V4's Ground-GND template can inherit its label and global name."""
    device, symbol = marker.get('Component') or {}, marker.get('Symbol') or {}
    return (marker.get('ComponentType') == 'netflag' and marker.get('Net') == marker.get('Name') == 'GND'
            and (marker.get('OtherProperty') or {}).get('Global Net Name') == 'GND'
            and device.get('name') == symbol.get('name') == 'Ground-GND'
            and device.get('libraryUuid') == symbol.get('libraryUuid')
            and fields.get('Device') == '' and _device_cache(source, device)
            and fields.get('Symbol') == symbol.get('uuid') and 'Global Net Name' not in fields
            and 'Name' in fields and fields['Name'] in (None, 'GND'))


def marker_pins(records, native, pin_rows, *, exported=None):
    """Check V4 one-pin network anchors against the independent source and native model."""
    from .engineering_values import close_coordinate, close_angle
    markers = {key: item for key, item in native.items() if item.get('ComponentType') in MARKERS}
    if not markers:
        return set()
    parts = {row['key'][1]: row['properties'] for row in records if row['key'][0] == 'COMPONENT'}
    attrs = {key: {} for key in markers}
    for row in records:
        props = row['properties']
        owner, key = props.get('parentId'), props.get('key')
        if (row['key'][0] == 'ATTR' and owner in attrs
                and key in ('Device', 'Symbol', 'Name', 'Global Net Name')):
            _require(key not in attrs[owner], 'duplicate network marker identity')
            attrs[owner][key] = props.get('value')
    for pid, marker in markers.items():
        fields, source = attrs[pid], parts[pid]
        net = marker.get('Net')
        if _ground_default(fields, source, marker):
            if exported is not None:
                saved = [a for a in exported['ATTR'].values() if a.get('parentId') == pid
                         and a.get('key') in ('Device', 'Symbol', 'Name', 'Global Net Name')]
                stored = exported['COMPONENT'].get(pid, {})
                _require(len(saved) == len(fields) and {a['key']: a.get('value') for a in saved} == fields
                         and stored.get('partId') == source.get('partId')
                         and _device_cache(stored, marker['Component']), 'exported ground template')
        else:
            _require(isinstance(net, str) and net.strip() and net == fields.get('Name') == marker.get('Name'),
                     'marker network name')
            if marker['ComponentType'] == 'netflag':
                _require(fields.get('Global Net Name') == net, 'power or ground network')
        for field, key in (('Component', 'Device'), ('Symbol', 'Symbol')):
            ref = marker.get(field)
            if key == 'Device' and fields.get(key) == '' and _device_cache(source, ref):
                continue
            _require(isinstance(ref, dict) and ref.get('uuid') and ref['uuid'] == fields.get(key),
                     'network marker device or symbol')
        _require(marker.get('SubPartName') and marker['SubPartName'] == source.get('partId')
                 and close_coordinate(marker['X'], source.get('x')) and close_coordinate(-marker['Y'], source.get('y'))
                 and close_angle(marker['Rotation'], source.get('rotation', 0))
                 and marker.get('Mirror') is source.get('isMirror', False), 'network marker placement')
        rows = _unique(pin_rows.get(pid), 'PrimitiveId', 'marker pins')
        _require(len(rows) == 1, 'network marker needs one native pin')
        pin = next(iter(rows.values()))
        _require(pin['PrimitiveId'].startswith(pid + '-') and pin.get('PinNumber')
                 and pin.get('NoConnected') is False and close_coordinate(pin.get('X'), marker['X'])
                 and close_coordinate(pin.get('Y'), marker['Y']), 'marker pin anchor')
        if marker['ComponentType'] == 'netport':
            _require(pin.get('PinName') in ('IN', 'OUT', 'BI') and pin['PinName'] == pin.get('pinType'),
                     'network port direction')
    return set(markers)


def verify_bindings(docs, doc, source, components, pin_rows, wires, *, renames=None, track_all=False, placed=(), replaced=None, export=False):
    """Use IDs as keys. A name match or a missing library ID alone proves nothing."""
    records = source_records(source)
    heads = [r['properties'] for r in records if r['key'][0] == 'DOCHEAD']
    _require(len(heads) == 1 and heads[0].get('uuid') == doc and heads[0].get('docType') == 'SCH_PAGE',
             'unexpected live page')
    live = {r['key'][1]: r['properties'] for r in records if r['key'][0] == 'COMPONENT'}
    native = _unique(components, 'PrimitiveId', 'native component identities')
    device_rows = candidates(components)
    ids = {c['PrimitiveId'] for c in device_rows}
    _require((ids or track_all) and live.keys() == native.keys(), 'component coverage')
    disk = docs['SCH_PAGE'][doc]
    tracked = {k for k, c in native.items() if c.get('ComponentType') == 'part'}
    pending = set(placed)
    _require(pending <= tracked - ids and (not pending or track_all), 'unverified new library part')
    replaced = replaced or {}
    _require(not replaced or (track_all and not pending and not renames and replaced.keys() <= tracked - ids),
             'unverified library replacements')
    originals = {item['original_id'] for item in replaced.values()}
    _require(len(originals) == len(replaced) and not (originals - replaced.keys()) & native.keys(),
             'ambiguous replaced identities')
    saved = _attributes(disk['ATTR'].values(), tracked | originals)
    attrs = _attributes((r['properties'] for r in records if r['key'][0] == 'ATTR'), tracked)
    templates = eprj3._pin_templates(docs['SYMBOL'])
    seen_uids, bindings = set(), {}
    for pid in sorted(tracked):
        c = native[pid]
        device, symbol = c.get('Component'), c.get('Symbol')
        _require(isinstance(device, dict) and isinstance(symbol, dict), f'missing component reference on {pid}')
        if pid in ids:
            _require(symbol.get('libraryUuid') == '', 'symbol provenance')
        else:
            _require(all(isinstance(ref.get('libraryUuid'), str) and ref['libraryUuid'].strip()
                         for ref in (device, symbol)), f'unknown library provenance on {pid}')
        for ref in (device, symbol):
            _require(isinstance(ref.get('uuid'), str) and re.fullmatch('(?:[a-f0-9]{16}|[a-f0-9]{32})', ref['uuid'])
                     and isinstance(ref.get('name'), str) and ref['name'].strip(), 'native UUID or title')
        part, uid, ref = c.get('SubPartName'), c.get('UniqueId'), c.get('Designator')
        _require(all(isinstance(v, str) and v.strip() for v in (part, uid, ref))
                 and uid not in seen_uids, 'missing or duplicate instance identity')
        seen_uids.add(uid)
        identity = {'Device': device['uuid'], 'Symbol': symbol['uuid'], 'Unique ID': uid, 'Designator': ref}
        original = identity
        if renames and pid in renames:
            # Only the internal annotation job may bridge the interval before Save.
            # Both ends are fixed from the reviewed source and requested change.
            old, new = renames[pid]
            _require(ref == new, 'unexpected live designator')
            original = {**identity, 'Designator': old}
            if export and saved[pid] == identity:
                # A fresh editor export can already contain the reviewed change.
                original = identity
        # A non-folder project export can retain the same blank Device field
        # as the editor. Require independent, exact caches on both sides.
        cache_ok = pid not in ids and _library_cache(live[pid], c, (
            r['properties'] for r in records if r['key'][0] == 'ATTR'))
        if (export and pid not in ids and saved[pid].get('Device') == ''
                and device['libraryUuid'] == symbol['libraryUuid']
                and attrs[pid].get('Device') == '' and cache_ok
                and _library_cache(disk['COMPONENT'].get(pid, {}), c, disk['ATTR'].values())):
            saved[pid]['Device'] = device['uuid']
        if (pid not in ids and attrs[pid].get('Device') == '' and (saved[pid] == original
                or pid in replaced and 'switch' in replaced[pid] and device['libraryUuid'] == symbol['libraryUuid'])
                and cache_ok):
            # V4 source replacement can update the folder before Save, with
            # the live Device UUID represented only in the verified cache.
            attrs[pid]['Device'] = device['uuid']
        _require(attrs[pid] == identity, 'source and native attributes disagree')
        _require(live[pid].get('partId') == part, 'component subpart mismatch')
        if pid in replaced and not (saved[pid] == identity and disk['COMPONENT'].get(pid, {}).get('partId') == part):
            # The only pre-save exception is the original identity recovered
            # from this client's verified replacement and pre-write backup.
            prior = replaced[pid]
            old = prior['original_id']
            if (export and 'source_device' in prior and saved[old].get('Device') == ''
                    and _device_cache(disk['COMPONENT'].get(old, {}), prior['source_device'])):
                saved[old]['Device'] = prior['source_device']['uuid']
            _require(saved[old] == prior['attributes']
                     and saved[old].get('Designator') == ref and saved[old].get('Unique ID') == uid
                     and disk['COMPONENT'].get(old, {}).get('partId') == prior['part_id']
                     and (old == pid or pid not in disk['COMPONENT'] and not saved[pid]),
                     'original replacement identity does not match disk')
        elif pid in pending and pid not in disk['COMPONENT']:
            # Only a backend-verified placement can bridge the interval before its
            # first save. recheck never receives this exception after saving.
            _require(not saved[pid] and not renames, 'unexpected pending instance attributes')
        else:
            _require(saved[pid] == original, 'disk, source and native attributes disagree')
            _require(disk['COMPONENT'].get(pid, {}).get('partId') == part, 'component subpart mismatch')
        if pid not in ids:
            if (live[pid].get('attrs') or {}).get('DeviceName') is not None:
                _require(cache_ok, 'conflicting library device cache')
            # Library parts still require full disk/source/native instance agreement.
            pins = _unique(pin_rows.get(pid), 'PrimitiveId', f'native pins on {pid}')
            _require(pins and all(pin.get('PinNumber') for pin in pins.values()), f'missing library pins on {pid}')
            bindings[pid] = dict(identity=identity, part=part, pins=sorted(pins))
            continue
        definition = eprj3._meta(docs['DEVICE'].get(device['uuid'], {}))
        shape = eprj3._meta(docs['SYMBOL'].get(symbol['uuid'], {}))
        _require(definition.get('title') == device['name'] and shape.get('title') == symbol['name']
                 and definition.get('source') == shape.get('source') == '' and shape.get('docType') == 2
                 and isinstance(definition.get('attributes'), dict)
                 and definition['attributes'].get('Symbol') == symbol['uuid'], 'device to symbol link')
        cache = live[pid].get('attrs')
        _require(isinstance(cache, dict) and 'DeviceName' in cache, 'missing device cache field')
        symbol_cache = cache.get('SymbolName')
        if symbol_cache is not None:
            _require(isinstance(symbol_cache, str) and json.loads(symbol_cache, object_pairs_hook=_object)
                     == dict(uuid=symbol['uuid'], name=symbol['name'], source=''), 'conflicting symbol cache')
        if cache['DeviceName'] is not None:
            _require(isinstance(cache['DeviceName'], str) and json.loads(cache['DeviceName'], object_pairs_hook=_object)
                     == dict(uuid=device['uuid'], name=device['name'], source=''), 'conflicting device cache')
        pins = _unique(pin_rows.get(pid), 'PrimitiveId', 'native pins')
        template = templates.get((symbol['uuid'], part))
        _require(template and len(pins) == len(template), 'pin coverage')
        for pin in template:
            actual = pins.get(pid + '-' + pin['id'])
            _require(actual and pin['number'] and (actual.get('PinNumber'), actual.get('PinName'))
                     == (pin['number'], pin['name']), 'independent pin identity')
        bindings[pid] = dict(identity=identity, part=part, pins=sorted(pins))
    from .schematic_live_inventory import frames, measured_names
    frame_ids = frames(records, native, pin_rows, doc)
    for key in frame_ids:
        fields = _attributes(disk['ATTR'].values(), [key])[key]
        _require(disk['COMPONENT'].get(key, {}).get('partId') == native[key]['SubPartName']
                 and fields.get('Symbol') == native[key]['Symbol']['uuid']
                 and fields.get('Device') == native[key]['Component']['uuid'], 'sheet frame differs from disk')
    marker_ids = marker_pins(records, native, pin_rows, exported=disk if export else None)
    _require(set(pin_rows) == tracked | marker_ids | set(frame_ids),
             'incomplete native pin reads')
    native_wires = _unique(wires, 'PrimitiveId', 'wire identities')
    empty, resolved = measured_names(source, records, components, pin_rows, wires)
    return dict(embedded_ids=sorted(ids), binding_digest=fingerprint(bindings),
                **({'frame_ids': frame_ids} if frame_ids else {}),
                **({'empty_secondary_labels': empty} if empty else {}),
                **({'resolved_wire_names': resolved} if resolved else {}),
                component_digest=component_digest(components), wire_count=len(wires),
                wire_digest=fingerprint(_plain(native_wires)),
                pin_count=sum(len(row) for row in pin_rows.values()),
                pin_digest=fingerprint({k: _plain(_unique(v, 'PrimitiveId', 'native pins'))
                                        for k, v in pin_rows.items()}))


async def capture(w, p, source, components, *, renames=None, track_all=False, placed=(), replaced=None):
    """Cross-check saved DEVICE/SYMBOL and actual native pin and wire objects."""
    if not track_all and not candidates(components):
        return None
    proof, _, _ = await measure(w, p, source, components, renames=renames, track_all=track_all, placed=placed, replaced=replaced)
    return proof


async def measure(w, p, source, components, *, renames=None, track_all=True, placed=(), replaced=None, display=None):
    """Return the very same native pin and wire samples used for verification."""
    from . import schematic_project_evidence as evidence
    index = await evidence.location(w, p)
    group = await w.api(p, 'dmt_Schematic.getCurrentSchematicInfo')
    doc = p['document_id']
    _require(isinstance(group, dict) and group.get('parentProjectUuid') == p['project_id']
             and group.get('uuid') and isinstance(group.get('page'), list)
             and sum(row.get('uuid') == doc for row in group['page']) == 1, 'active schematic ownership')
    docs = await evidence.documents(w, p, index, group['uuid'])
    parts = [c['PrimitiveId'] for c in components if c.get('ComponentType') in MARKERS | {'part', 'sheet'}]
    pins = await w.api_reads(p, [('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [pid]) for pid in parts])
    wires = await w.api(p, 'sch_PrimitiveWire.getAll')
    pin_rows = dict(zip(parts, pins, strict=True))
    proof = verify_bindings(docs, doc, source, components, pin_rows, wires,
                            renames=renames, track_all=track_all, placed=placed, replaced=replaced,
                            export=evidence.from_export(p))
    _require(index == await evidence.location(w, p), 'local project changed')
    if track_all:
        proof['all_parts_verified'] = True
        from . import schematic_net_display
        if display is not None:
            display.extend(schematic_net_display.differences(source, docs['SCH_PAGE'][doc]))
        if any(c['ComponentType'] in MARKERS for c in components):
            confirmed = schematic_net_display.anchored(source, components, pin_rows, wires)
            if confirmed:
                proof['anchored_hidden_net_ids'] = confirmed
    if evidence.from_export(p):
        proof['project_export_identity_verified'] = True
    return {**proof, 'project_digest': fingerprint([str(index), group['uuid'], doc])}, pin_rows, wires


class ProofMismatch(ValueError):
    """A complete native read disagreed with the original verified evidence."""


async def recheck(w, p, source, expected, components=None, *, previous_source=None):
    if components is None:
        components = await w.api(p, 'sch_PrimitiveComponent.getAll')
    full = expected.get('all_parts_verified') is True
    compare_order = previous_source is not None and full and 'wire_digest' in expected
    if compare_order:
        actual, _, wires = await measure(w, p, source, components, track_all=True)
    else:
        actual = await capture(w, p, source, components, track_all=full)
    if actual != expected:
        changed = sorted(k for k in expected.keys() | (actual or {}).keys()
                         if not actual or k not in actual or k not in expected or actual[k] != expected[k])
        if compare_order and changed == ['wire_digest']:
            from .schematic_wire_order import prior_order
            try:
                groups, digest = prior_order(previous_source, source, wires)
            except (KeyError, TypeError, ValueError) as exc:
                raise ProofMismatch('Reopened wire change is not a verified permutation') from exc
            if digest == expected['wire_digest']:
                return groups
        raise ProofMismatch('Embedded device verification failed: component, pin, wire or project changed'
                            f' ({", ".join(changed)})')
