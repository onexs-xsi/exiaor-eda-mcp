"""Explicit, read-only native position evidence for schematic ATTR ordering.

Source-null positions alone prove nothing. Only fully bound source ATTR rows
with explicit null source coordinates and effective native X=None are eligible.
Inherited native values are retained, but never provide an exclusion.
"""
from copy import deepcopy
import hashlib
import json
import math

from .check_recovery import _strict_source_comparison

METHOD = 'native-attribute-x-absence-v1'


class AttributePositionEvidenceError(ValueError):
    """A failed read bracket, with all completed raw reads for audit storage."""

    def __init__(self, message, evidence):
        super().__init__(message)
        self.evidence = deepcopy(evidence)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _bound_source(snapshot):
    document = snapshot.get('document', {})
    if (snapshot.get('kind') != 'sch' or type(document.get('type')) is not int or document['type'] != 1
            or not isinstance(document.get('id'), str) or not document['id']
            or not isinstance(document.get('project_id'), str) or not document['project_id']):
        raise ValueError('Native attribute proof requires an exact schematic project/document')
    canonical = _strict_source_comparison(snapshot.get('source'), document['id'])
    rows = json.loads(canonical)
    keys = [(r['header']['type'], _json(r['header'].get('id'))) for r in rows]
    ids = [_json(r['header']['id']) for r in rows if r['header'].get('id') is not None]
    if len(keys) != len(set(keys)) or len(ids) != len(set(ids)):
        raise ValueError('Native attribute proof has ambiguous source identities')
    # The verifier consumes snapshot.records; bind those to the entire source,
    # including headers, order and fields, not merely a content fingerprint.
    projected = [{'header': deepcopy(r['header']), 'properties': deepcopy(r['properties'])}
                 for r in snapshot.get('records', [])]
    for row in projected:
        if row['header'].get('type') == 'DOCHEAD':
            for key in ('client', 'updateTime', 'version'):
                row['properties'].pop(key, None)
    if _json(projected) != canonical:
        raise ValueError('Native attribute proof snapshot records differ from full source')
    for original, row in zip(snapshot['records'], rows):
        if original.get('type') != row['header']['type'] or original.get('id') != row['header'].get('id'):
            raise ValueError('Native attribute proof snapshot record identity differs from header')
    return document, canonical, rows


def _pin_no_connect_coverage(records, native_pin_no_connects):
    """Bind source NO_CONNECT markers to actual pins; never exclude their marks."""
    if not isinstance(native_pin_no_connects, dict):
        raise ValueError('Missing source NO_CONNECT attributes require complete native pin reads')
    components = {r['header']['id'] for r in records if r['header']['type'] == 'COMPONENT'}
    if set(native_pin_no_connects) != components:
        raise ValueError('Native NO_CONNECT pin reads lack complete component coverage')
    pins = {}
    for parent, items in native_pin_no_connects.items():
        if not isinstance(items, list):
            raise ValueError('Native NO_CONNECT pin lists are malformed')
        for pin in items:
            identity = pin.get('PrimitiveId') if isinstance(pin, dict) else None
            if (not isinstance(identity, str) or not identity or identity in pins
                    or pin.get('PrimitiveType') != 'ComponentPin'
                    or not identity.startswith(parent + '-') or not isinstance(pin.get('NoConnected'), bool)):
                raise ValueError('Native NO_CONNECT pin ownership/identity is ambiguous')
            pins[identity] = pin
    _json(native_pin_no_connects)
    return pins


def attribute_position_proof(snapshot, native_attributes, source_before, source_after, *, native_pin_no_connects=None):
    """Build a reproducible proof; preserve all raw reads, including virtual ATTRs."""
    document, canonical, records = _bound_source(snapshot)
    for source in (source_before, source_after):
        if _strict_source_comparison(source, document['id']) != canonical:
            raise ValueError('Document changed during native attribute position reads')
    if not isinstance(native_attributes, list) or len(native_attributes) > 100000:
        raise ValueError('Complete native attribute rows are required')
    native = {}
    for row in native_attributes:
        if (not isinstance(row, dict) or row.get('PrimitiveType') != 'Attribute'
                or not isinstance(row.get('PrimitiveId'), str) or not row['PrimitiveId']
                or row['PrimitiveId'] in native):
            raise ValueError('Native attribute identities are malformed or ambiguous')
        native[row['PrimitiveId']] = row
    # Reject non-finite payloads rather than letting a NaN compare oddly.
    _json(native_attributes)
    attrs = [r for r in records if r['header']['type'] == 'ATTR']
    wire_ids = {r['header']['id'] for r in records
                if r['header']['type'] == 'WIRE' and isinstance(r['header'].get('id'), str)}
    eligible = []
    missing = [r for r in attrs if r['header'].get('id') not in native]
    pin_coverage = _pin_no_connect_coverage(records, native_pin_no_connects) if missing else {}
    pin_attributes = []
    for row in attrs:
        identity, properties = row['header'].get('id'), row['properties']
        if not isinstance(identity, str) or not identity:
            raise ValueError('Native attribute proof lacks complete source ATTR coverage')
        if identity not in native:
            pin = pin_coverage.get(properties.get('parentId'))
            finite = lambda v: type(v) in (int, float) and math.isfinite(v)
            if (properties.get('key') != 'NO_CONNECT' or properties.get('value') != 'yes'
                    or not pin or pin['NoConnected'] is not True
                    or not all(finite(v) for v in (properties.get('x'), properties.get('y'), pin.get('X'), pin.get('Y')))
                    or abs(properties['x'] - pin['X']) > 1e-6 or abs(properties['y'] + pin['Y']) > 1e-6):
                raise ValueError('Native attribute proof lacks complete source ATTR/NO_CONNECT coverage')
            pin_attributes.append(identity)
            continue
        actual = native[identity]
        if (not isinstance(properties.get('parentId'), str) or not properties['parentId']
                or not isinstance(properties.get('key'), str)
                or actual.get('ParentPrimitiveId') != properties['parentId']):
            raise ValueError('Native attribute source ownership/key differs')
        # Host NetName serializes NET under a WIRE but exposes Name natively.
        # This establishes coverage only; it never proves non-rendering.
        wire_net_alias = (properties['parentId'] in wire_ids and properties['key'] == 'NET'
                          and actual.get('Key') == 'Name')
        if actual.get('Key') != properties['key'] and not wire_net_alias:
            raise ValueError('Native attribute source ownership/key differs')
        if (not wire_net_alias and 'value' in properties and 'Value' in actual
                and _json(properties['value']) == _json(actual['Value'])
                and 'x' in properties and properties['x'] is None
                and 'y' in properties and properties['y'] is None
                and 'X' in actual and actual['X'] is None):
            eligible.append(identity)
    result = {'method': METHOD, 'project_id': document['project_id'], 'document_id': document['id'],
            'source_sha256': _digest(snapshot['source']), 'ordered_source_sha256': _digest(canonical),
            'source_before': source_before, 'source_after': source_after,
            'native_attributes': deepcopy(native_attributes), 'source_attribute_count': len(attrs),
            'unpositioned_ids': sorted(eligible)}
    if missing:
        result.update(native_pin_no_connects=deepcopy(native_pin_no_connects),
            native_pin_no_connect_attribute_ids=sorted(pin_attributes))
    return result


def paired_unpositioned_ids(before, after, proofs):
    """Revalidate both complete proofs; never trust a caller-supplied ID list."""
    if not isinstance(proofs, (tuple, list)) or len(proofs) != 2:
        raise ValueError('Native attribute position evidence requires both sides')
    left_document, _, left_records = _bound_source(before)
    right_document, _, right_records = _bound_source(after)
    if ((left_document['id'], left_document['project_id']) != (right_document['id'], right_document['project_id'])
            or _json([r['header'] for r in left_records]) != _json([r['header'] for r in right_records])
            or _json([r['properties'] for r in left_records if r['header']['type'] == 'DOCHEAD'])
            != _json([r['properties'] for r in right_records if r['header']['type'] == 'DOCHEAD'])):
        raise ValueError('Native attribute position pair changed source headers/order/target')
    candidates = []
    for snapshot, proof in zip((before, after), proofs):
        if not isinstance(proof, dict):
            raise ValueError('Native attribute position proof is missing')
        rebuilt = attribute_position_proof(snapshot, proof.get('native_attributes'),
                                          proof.get('source_before'), proof.get('source_after'),
                                          native_pin_no_connects=proof.get('native_pin_no_connects'))
        if _json(rebuilt) != _json(proof):
            raise ValueError('Native attribute position proof is stale or malformed')
        candidates.append(set(rebuilt['unpositioned_ids']))
    common = candidates[0] & candidates[1]
    left_attrs = {r['header']['id']: r['properties'] for r in left_records if r['header']['type'] == 'ATTR'}
    right_attrs = {r['header']['id']: r['properties'] for r in right_records if r['header']['type'] == 'ATTR'}
    return {identity for identity in common if
            _json({key: left_attrs[identity][key] for key in ('parentId', 'key', 'value')})
            == _json({key: right_attrs[identity][key] for key in ('parentId', 'key', 'value')})}


async def collect_attribute_position_proof(snapshot, read_api):
    """Only three reads; caller provides its guarded exact-target API callback."""
    _bound_source(snapshot)
    evidence = {'method': METHOD, 'project_id': snapshot['document']['project_id'],
                'document_id': snapshot['document']['id']}
    try:
        evidence['source_before'] = await read_api('sys_FileManager.getDocumentSource', [])
        evidence['native_attributes'] = await read_api('sch_PrimitiveAttribute.getAll', [])
        source_attrs = [r for r in snapshot['records'] if r['type'] == 'ATTR']
        returned = {r.get('PrimitiveId') for r in evidence['native_attributes'] if isinstance(r, dict)}
        if any(r['id'] not in returned for r in source_attrs):
            evidence['native_pin_no_connects'] = {
                r['id']: await read_api('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [r['id']])
                for r in snapshot['records'] if r['type'] == 'COMPONENT'}
        evidence['source_after'] = await read_api('sys_FileManager.getDocumentSource', [])
        return attribute_position_proof(snapshot, evidence['native_attributes'],
                                        evidence['source_before'], evidence['source_after'],
                                        native_pin_no_connects=evidence.get('native_pin_no_connects'))
    except Exception as error:
        raise AttributePositionEvidenceError(f'{type(error).__name__}: {error}', evidence) from error
