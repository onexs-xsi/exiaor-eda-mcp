"""Decode official native document records in Python, keeping unknown data intact."""
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import re


def parse_source(source: str, document: dict, kind: str) -> dict:
    decoder = json.JSONDecoder()
    cursor = 0
    records = []
    warnings = []
    while cursor < len(source):
        while cursor < len(source) and source[cursor] in '\ufeff \t\r\n|':
            cursor += 1
        if cursor == len(source):
            break
        try:
            header, end = decoder.raw_decode(source, cursor)
        except json.JSONDecodeError as error:
            raise ValueError(f'Unsupported native document syntax at character {cursor}: {error.msg}') from error
        cursor = end
        if isinstance(header, dict) and isinstance(header.get('type'), str):
            while cursor < len(source) and source[cursor].isspace():
                cursor += 1
            if source.startswith('||', cursor):
                cursor += 2
                while cursor < len(source) and source[cursor].isspace():
                    cursor += 1
                payload, cursor = decoder.raw_decode(source, cursor)
                records.append({'type': header['type'], 'id': header.get('id'), 'header': header, 'properties': payload})
            else:
                records.append({'type': header['type'], 'id': header.get('id'), 'header': header, 'properties': header})
        elif isinstance(header, list):
            records.append({'type': str(header[0]) if header else 'EMPTY', 'legacy': header})
        else:
            records.append({'type': 'UNRECOGNIZED', 'raw': header})
    sections = defaultdict(list)
    wire_ids = {r.get('id') for r in records if r['type'] == 'WIRE' and isinstance(r.get('id'), str)}
    attributes = defaultdict(dict)
    for record in records:
        if record['type'] == 'ATTR' and isinstance(record.get('properties'), dict):
            props = record['properties']
            if props.get('parentId') and props.get('key'):
                fields = attributes[props['parentId']]
                # Keep secondary empty ATTR records without hiding the primary wire name.
                if not (props['key'] == 'NET' and props.get('value') == ''
                        and props['parentId'] in wire_ids and fields.get('NET')):
                    fields[props['key']] = props.get('value')
        sections[record['type'].lower()].append(record)
    for record in records:
        if record.get('id') in attributes:
            record['attributes'] = attributes[record['id']]
    if any('legacy' in record or 'raw' in record for record in records):
        warnings.append('Some records are preserved without semantic interpretation; do not use them for automatic modifications.')
    return {'document': document, 'kind': kind, 'units': 'eda-native', 'source_format': 'native-records',
            'record_counts': dict(Counter(record['type'] for record in records)), 'warnings': warnings,
            'source': source, 'records': records, **sections}


def component_content(properties,attributes=None):
    """Retain real footprint identity; ignore its V4 editor-only label cache.

    Reopening clears FootprintName.name while exports repopulate it. Its UUID,
    source pair, actual Footprint attribute and all geometry remain authoritative.
    Only the exact observed cache shape is normalized; unknown fields are kept.
    """
    if not isinstance(properties,dict):return properties
    attrs=properties.get('attrs')
    if not isinstance(attrs,dict):return properties
    result=deepcopy(properties)
    for key in ('Footprints','Devices','Symbols'):
        if result['attrs'].get(key) in ('[]',[]):result['attrs'].pop(key,None)
    for key in ('pinClass','differentialPairClass'):
        if result['attrs'].get(key)=={}:result['attrs'].pop(key)
    if result['attrs'].get('isSwitchClose') is False:result['attrs'].pop('isSwitchClose')
    for key,identity in (('DeviceName','Device'),('FootprintName','Footprint')):
        raw=attrs.get(key)
        if raw is None:
            result['attrs'].pop(key,None)
            continue
        if not isinstance(raw,str):continue
        try:meta=json.loads(raw)
        except ValueError:continue
        if (not isinstance(meta,dict) or not {'name','uuid'}<=set(meta)<= {'name','source','uuid'}
                or not isinstance(meta['name'],str) or not isinstance(meta.get('source',''),str)
                or not isinstance(meta['uuid'],str) or not re.fullmatch(r'(?:[a-f0-9]{16}|[a-f0-9]{32})',meta['uuid'])):
            continue
        if attributes and meta.get('source','')=='' and attributes.get(identity)==meta['uuid']:
            # Export omits this cache. Its UUID is independently retained in ATTR.
            result['attrs'].pop(key)
        elif key=='FootprintName':
            result['attrs'][key]=json.dumps(dict(source=meta.get('source',''),uuid=meta['uuid']),sort_keys=True,separators=(',',':'))
    if not result['attrs']:result.pop('attrs')
    return result


def content_fingerprint(snapshot: dict) -> str:
    """Ignore export clocks, retain document identity, geometry, attributes and canvas origin."""
    rows = []
    attributes=defaultdict(dict)
    for record in snapshot['records']:
        if record['type']=='ATTR':
            props=record.get('properties') or {}
            attributes[props.get('parentId')][props.get('key')]=props.get('value')
    for record in snapshot['records']:
        if record['type'] == 'DOCHEAD':
            props = record.get('properties', {})
            rows.append({'type': 'DOCHEAD', 'uuid': props.get('uuid'), 'docType': props.get('docType')})
        else:
            properties=component_content(record.get('properties'),attributes.get(record.get('id'))) if record['type']=='COMPONENT' else record.get('properties')
            rows.append({'type': record['type'], 'id': record.get('id'), 'properties': properties,
                         'legacy': record.get('legacy'), 'raw': record.get('raw')})
    rows.sort(key=lambda row: (row['type'], str(row.get('id', ''))))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
