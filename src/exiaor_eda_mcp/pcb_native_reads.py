"""Strict adapters for native PCB reference and netlist reads."""
from copy import deepcopy
import json
import math
import re

from .document_source import parse_source, content_fingerprint

IDENTITY = re.compile(r'(?:[a-f0-9]{16}|[a-f0-9]{32})\Z')
INSTANCE = re.compile(r'[A-Za-z0-9-]{1,128}\Z')
PCB_COMPONENT_APIS = frozenset('pcb_PrimitiveComponent.' + name for name in ('get', 'getAll', 'create', 'modify'))


def component_references(value, *, document_id=None, project_id=None):
    """Decode exact native cache shapes; retain the explicit reference scope."""
    if isinstance(value, list):
        return [component_references(item, document_id=document_id, project_id=project_id) for item in value]
    if not isinstance(value, dict):
        raise ValueError('PCB component read returned no component object')
    result = deepcopy(value)
    instance = result.get('PrimitiveId')
    scoped_instance = (isinstance(document_id, str) and IDENTITY.fullmatch(document_id)
                       and isinstance(project_id, str) and IDENTITY.fullmatch(project_id)
                       and isinstance(instance, str) and INSTANCE.fullmatch(instance))
    for field in ('Component', 'Footprint', 'Model3D'):
        ref = result.get(field)
        if ref is None:
            continue
        if not isinstance(ref, dict):
            raise ValueError(f'Invalid PCB {field} reference')
        uid = ref.get('uuid')
        # A footprint placed without a device has this exact, empty project cache.
        if (field == 'Component' and scoped_instance and ref.get('libraryUuid') == project_id
                and ref.keys() <= {'libraryUuid', 'uuid', 'name'} and ref.get('name') in (None, '')
                and isinstance(uid, dict) and uid == {'name': '', 'uuid': '', 'source': '', 'isCurrent': True, 'isPureText': True}
                and uid['isCurrent'] is True and uid['isPureText'] is True):
            result[field] = None
            continue
        # 4.1.128 also returns a pair of empty strings for an unbound
        # model on a project device with an instance-local footprint.
        if (field == 'Model3D' and scoped_instance and set(ref) == {'libraryUuid', 'uuid', 'name'}
                and uid == '' and ref['name'] == '' and isinstance(ref['libraryUuid'], str)
                and IDENTITY.fullmatch(ref['libraryUuid'])
                and (result.get('Component') or {}).get('libraryUuid') == project_id
                and (result.get('Footprint') or {}).get('libraryUuid') == project_id
                and result['Footprint']['uuid'] == f'{document_id}_{instance}'):
            result[field] = None
            continue
        # An unbound optional model keeps its library scope on host 4.1.105.
        if (field == 'Model3D' and {'libraryUuid', 'uuid'} <= ref.keys() <= {'libraryUuid', 'uuid', 'name'}
                and ref.get('name') is None
                and uid is None and isinstance(ref['libraryUuid'], str)
                and IDENTITY.fullmatch(ref['libraryUuid'])):
            result[field] = None
            continue
        if isinstance(uid, dict):
            if (set(uid) != {'name', 'source', 'uuid'} or uid['source'] != ''
                    or not isinstance(uid['name'], str)
                    or not isinstance(uid['uuid'], str) or not IDENTITY.fullmatch(uid['uuid'])):
                raise ValueError(f'Unknown PCB {field} UUID cache shape')
            if ref.get('name') not in (None, uid['name']):
                raise ValueError(f'Conflicting PCB {field} cache name')
            ref['name'], ref['uuid'] = uid['name'], uid['uuid']
            uid = ref['uuid']
        if isinstance(uid, str) and '|' in uid:
            pieces = uid.split('|')
            if (len(pieces) != 2 or not all(IDENTITY.fullmatch(x) for x in pieces)
                    or ref.get('libraryUuid') != pieces[1]):
                raise ValueError(f'Conflicting PCB {field} embedded library scope')
            uid = ref['uuid'] = pieces[0]
        local_footprint = (field == 'Footprint' and scoped_instance and ref.get('libraryUuid') == project_id
                           and uid == f'{document_id}_{instance}')
        if not isinstance(uid, str) or not (IDENTITY.fullmatch(uid) or local_footprint):
            raise ValueError(f'Invalid PCB {field} UUID')
        if not isinstance(ref.get('libraryUuid'), str) or not IDENTITY.fullmatch(ref['libraryUuid']):
            raise ValueError(f'PCB {field} reference has no explicit valid library scope')
    return result


def _unassigned_mounting_hole(pad):
    """Only a non-electrical round drill may contribute a blank pin key."""
    hole = pad.get('Hole')
    return (pad.get('PrimitiveType') == 'ComponentPad' and pad.get('Layer') == 12
            and pad.get('Metallization') is False and pad.get('PadNumber') == '' and pad.get('Net') == ''
            and isinstance(hole, list) and len(hole) == 2 and hole[0] == 'ROUND'
            and type(hole[1]) in (int, float) and math.isfinite(hole[1]) and hole[1] > 0)


def source_netlist_identity(source, native_pads=None):
    snapshot = parse_source(source, {}, 'pcb')
    if snapshot['warnings']:
        raise ValueError('PCB source cannot be completely interpreted for netlist scope')
    parts = {}
    by_id = {}
    for row in snapshot['records']:
        if row['type'] != 'COMPONENT':
            continue
        if not isinstance(row.get('id'), str) or not row['id'] or row['id'] in by_id:
            raise ValueError('PCB source has absent or duplicate component primitive ID')
        props = row['properties']; attrs = {**props.get('attrs', {}), **row.get('attributes', {})}
        uid = attrs.get('Unique ID')
        if not isinstance(uid, str) or not uid or uid in parts:
            raise ValueError('PCB source has absent or duplicate component UID')
        identity = {key: attrs.get(key) for key in ('Designator', 'Device', 'Footprint')}
        if not all(isinstance(v, str) and v for v in identity.values()):
            raise ValueError('PCB source lacks component manufacturing identity')
        parts[uid] = {'props': identity, 'pins': {}}
        by_id[row['id']] = parts[uid]
    if not parts:
        raise ValueError('Cannot identify an empty PCB netlist scope')
    pad_inventory = {}
    physical_ids = set()
    if native_pads is not None:
        if native_pads.keys() != by_id.keys():
            raise ValueError('Native PCB pad inventory has incomplete component coverage')
        for component_id, pads in native_pads.items():
            if not isinstance(pads, list) or not pads:
                raise ValueError('Native PCB pad inventory is empty')
            for pad in pads:
                if not isinstance(pad, dict):
                    raise ValueError('Invalid native PCB pad')
                pid = pad.get('PrimitiveId'); number = pad.get('PadNumber')
                if (pad.get('ParentComponentPrimitiveId') != component_id or not isinstance(pid, str)
                        or not pid.startswith(component_id) or not pid[len(component_id):].strip()
                        or not isinstance(number, str)):
                    raise ValueError('Native PCB pad ownership is incomplete')
                if not number.strip() and not _unassigned_mounting_hole(pad):
                    raise ValueError('An unnumbered PCB pad must be an unconnected non-plated mounting hole')
                key = (component_id, number, pid[len(component_id):])
                if pid in physical_ids:
                    raise ValueError('Native PCB pad inventory contains duplicate physical IDs')
                physical_ids.add(pid)
                pad_inventory[key] = pad.get('Net')
    observed_pads = set()
    for row in snapshot['records']:
        if row['type'] != 'PAD_NET':
            continue
        header = json.loads(row['id']) if isinstance(row.get('id'), str) else None
        if (not isinstance(header, list) or len(header) != 4 or header[0] != 'PAD_NET'
                or not all(isinstance(item, str) for item in header[1:])
                or header[1] not in by_id or not header[3].strip()):
            raise ValueError('Unknown PCB pad ownership')
        pad_key = tuple(header[1:])
        owner, number, suffix = pad_key
        # Thermal vias repeat their child ID as a nonempty pad number.
        # An unmatched hole or a renumbered native pad is never a via.
        if native_pads is not None and pad_key not in pad_inventory:
            if number != suffix or owner + suffix in physical_ids:
                raise ValueError('PCB source has an unmatched physical pad')
            continue
        if pad_key in observed_pads:
            raise ValueError('Duplicate PCB source pad assignment')
        pins = by_id[owner]['pins']; net = row['properties'].get('padNet')
        if not isinstance(net, str) or number in pins and pins[number] != net:
            raise ValueError('PCB physical pads have conflicting logical net assignments')
        if native_pads is not None and pad_inventory[pad_key] != net:
            raise ValueError('Native PCB pad network differs from independent source')
        # Keep the physical ID for coverage. JLCEDA combines all verified
        # unnumbered holes on one component into a single empty pinInfoMap key.
        observed_pads.add(pad_key)
        pins[number] = net
    if native_pads is not None and observed_pads != pad_inventory.keys():
        raise ValueError('PCB source does not cover every native physical pad')
    if any(not (part['pins'].keys() - {''}) for part in parts.values()):
        raise ValueError('PCB component has no independently captured logical pads')
    return parts, content_fingerprint(snapshot)


def select_scoped_netlist(value, source, project_id, native_pads=None):
    """Select exactly one candidate by all native UIDs, refs and pad networks."""
    expected, _ = source_netlist_identity(source, native_pads)
    if native_pads is None and any('' in part['pins'] for part in expected.values()):
        raise ValueError('Unnumbered PCB holes require independent native pad evidence')
    candidates = value if isinstance(value, list) else [value]
    matches = []
    for candidate in candidates:
        if not isinstance(candidate, str):
            raise ValueError('Native PCB netlist candidate is not JSON text')
        data = json.loads(candidate)
        if not isinstance(data, dict) or data.get('projectId') != project_id or not isinstance(data.get('components'), dict):
            continue
        components = data['components']
        if components.keys() != expected.keys():
            continue
        valid = True
        for uid, intent in expected.items():
            part = components[uid]
            if not isinstance(part, dict) or not isinstance(part.get('props'), dict) or not isinstance(part.get('pinInfoMap'), dict):
                valid = False; break
            if any(part['props'].get(k) != v for k, v in intent['props'].items()):
                valid = False; break
            pins = part['pinInfoMap']
            if pins.keys() != intent['pins'].keys() or any(
                    not isinstance(pins[n], dict) or pins[n].get('net') != net
                    for n, net in intent['pins'].items()):
                valid = False; break
            if '' in pins and any(pins[''].get(k, '') != '' for k in
                                  ('number', 'name', 'pinClass', 'pinDifferentialPairClass')):
                valid = False; break
        if valid:
            matches.append(candidate)
    if len(matches) != 1:
        raise ValueError(f'Native PCB netlist scope is not unique: {len(matches)} exact matches among {len(candidates)} candidates; no title/order selection')
    return matches[0]


async def scoped_netlist(invoke, parameters, args):
    if not parameters.get('document_id') or not parameters.get('project_id'):
        raise ValueError('PCB netlist requires explicit document and project')
    async def target():
        info = await invoke('dmt_SelectControl.getCurrentDocumentInfo', [])
        if (not isinstance(info, dict) or info.get('uuid') != parameters['document_id']
                or info.get('parentProjectUuid') != parameters['project_id']):
            raise ValueError('PCB netlist active document/project changed')
        return info
    before_target = await target()
    source = await invoke('sys_FileManager.getDocumentSource', [])
    _, fingerprint = source_netlist_identity(source)
    snapshot = parse_source(source, {}, 'pcb')
    pads = {}
    for row in snapshot['records']:
        if row['type'] == 'COMPONENT':
            pads[row['id']] = await invoke('pcb_PrimitiveComponent.getAllPinsByPrimitiveId', [row['id']])
    value = await invoke('pcb_Net.getNetlist', args)
    if await target() != before_target:
        raise ValueError('PCB netlist target changed during native read')
    after = await invoke('sys_FileManager.getDocumentSource', [])
    if source_netlist_identity(after)[1] != fingerprint:
        raise ValueError('PCB source changed during native netlist read')
    return select_scoped_netlist(value, source, parameters['project_id'], pads)
