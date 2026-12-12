"""Read official symbol pins before any placement; preserve library identifiers."""
import base64
from copy import deepcopy
import hashlib
import io
import json
import math
from pathlib import PurePosixPath
import zipfile


def symbol_parts(file_value, expected_uuid=None):
    if not isinstance(file_value, dict) or file_value.get('kind') != 'file':
        raise ValueError('Official symbol export is unavailable; no placement is allowed')
    raw = base64.b64decode(file_value.get('base64', ''), validate=True)
    if len(raw) > 12 * 1024 * 1024:
        raise ValueError('Symbol archive exceeds the inspection limit')
    parts = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = [f for f in archive.infolist() if f.filename.lower().endswith('.esym')]
        if len(files) != 1 or files[0].file_size > 8 * 1024 * 1024:
            raise ValueError('Expected one bounded native symbol source')
        if expected_uuid and PurePosixPath(files[0].filename).stem != expected_uuid:
            raise ValueError('Exported symbol identity differs from the requested association')
        source = archive.read(files[0]).decode('utf-8-sig')
        current = None
        pins = {}
        for line in source.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, list) or not row:
                raise ValueError('Unsupported symbol record format')
            if row[0] == 'PART':
                if row[1] in parts:
                    raise ValueError('Duplicate symbol subpart')
                current = {'name': row[1], 'bbox': (row[2] or {}).get('BBOX'), 'pins': []}
                parts[row[1]] = current
                pins = {}
            elif row[0] == 'PIN':
                if current is None or len(row) < 8 or len(current['pins']) >= 2000:
                    raise ValueError('Invalid or oversized symbol pin set')
                if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in row[4:8]):
                    raise ValueError('Unmeasurable symbol pin')
                pin = {'id': row[1], 'x': row[4], 'y': row[5], 'length': row[6], 'rotation': row[7]}
                current['pins'].append(pin); pins[row[1]] = pin
            elif row[0] == 'ATTR' and len(row) > 4 and row[2] in pins:
                field = {'NUMBER': 'number', 'NAME': 'name', 'Pin Type': 'type'}.get(row[3])
                if field:
                    pins[row[2]][field] = str(row[4])
        for part in parts.values():
            numbers = [p.get('number') for p in part['pins']]
            if not numbers or any(n in (None, '') for n in numbers) or len(set(numbers)) != len(numbers):
                raise ValueError('Incomplete or ambiguous symbol pin numbers')
            part['pin_numbers'] = numbers
    return {'parts': parts, 'source_sha256': hashlib.sha256(source.encode()).hexdigest()}


class ComponentInspection:
    async def inspect_device(self, p, item):
        uuid, library = item.get('uuid'), item.get('libraryUuid')
        if not all(isinstance(v, str) and v for v in [uuid, library]):
            raise ValueError('An official device UUID and libraryUuid are required')
        device = await self.api(p, 'lib_Device.get', [uuid, library])
        if not isinstance(device, dict) or device.get('uuid') != uuid or device.get('libraryUuid') != library:
            raise ValueError('Device identity does not resolve in the selected official library')
        association = device.get('association') or {}
        symbol = association.get('symbol') or {'uuid': association.get('symbolUuid'), 'libraryUuid': library}
        if not symbol.get('uuid') or not symbol.get('libraryUuid'):
            raise ValueError('Device has no inspectable symbol association')
        prop = device.get('property') or {}
        supplier = prop.get('supplierId') or (prop.get('otherProperty') or {}).get('Supplier Part')
        if item.get('supplierId') and supplier != item['supplierId']:
            raise ValueError(f'Supplier identity differs before placement: expected {item["supplierId"]}, actual {supplier}')
        # Device association is freshly checked. Cache only the immutable exported
        # source within this service session; explicit refresh invalidates it.
        key = (p['session'], library, uuid, symbol['libraryUuid'], symbol['uuid'])
        cache = getattr(self, '_inspection_cache', None)
        if cache is None:
            self._inspection_cache = cache = {}
        if p.get('refresh'):
            cache.pop(key, None)
        cached = key in cache
        if not cached:
            exported = await self.api(p, 'sys_FileManager.getSymbolFileBySymbolUuid', [symbol['uuid'], symbol['libraryUuid'], 'elibz'])
            parsed = symbol_parts(exported, symbol['uuid'])
            if len(cache) >= 128:
                cache.pop(next(iter(cache)))
            cache[key] = parsed
        parsed = deepcopy(cache[key])
        return {'uuid': uuid, 'libraryUuid': library, 'name': device.get('name'), 'supplierId': supplier,
                'symbol': symbol, 'footprint': association.get('footprint'), 'property': prop,
                'subparts': list(parsed['parts'].values()), 'source_sha256': parsed['source_sha256'],
                'cache_hit': cached, 'cache_scope': 'Current EDA session; refresh forces a new official symbol export'}

    async def component_inspect(self, p):
        result = await self.inspect_device(p, p)
        return {**result, 'artifact_id': self.store.save('component-inspection', result)}

    async def preflight_spec(self, p, spec):
        inspections = {}
        result = []
        for item in spec['parts']:
            if item.get('existing_id'):
                obj = await self.api(p, 'sch_PrimitiveComponent.get', [item['existing_id']])
                if not obj or obj.get('ComponentType') != 'part' or obj.get('Designator') != item['ref']:
                    raise ValueError(f'Existing part identity is invalid: {item["ref"]}')
                if 'supplierId' in item and obj.get('SupplierId') != item['supplierId']:
                    raise ValueError(f'Existing supplier identity differs before writes: {item["ref"]}')
                # Existing/custom parts need no fabricated supplier number. Bind
                # their actual identity (including None) into the saved plan.
                item.setdefault('supplierId', obj.get('SupplierId'))
                pins = await self.api(p, 'sch_PrimitiveComponent.getAllPinsByPrimitiveId', [item['existing_id']])
                numbers = [str(pin['PinNumber']) for pin in pins or []]
                subpart = obj.get('SubPartName')
                source_hash = None
            else:
                key = (item['uuid'], item['libraryUuid'])
                if key not in inspections:
                    inspections[key] = await self.inspect_device(p, item)
                inspected = inspections[key]
                if item.get('origin') == 'custom-library' and item.get('source_sha256') != inspected['source_sha256']:
                    raise ValueError(f'Custom symbol source changed before placement: {item["ref"]}')
                if item['supplierId'] != inspected['supplierId']:
                    raise ValueError(f'Supplier identity differs before writes: {item["ref"]}')
                subparts = inspected['subparts']
                requested = item.get('sub_part')
                selected = [part for part in subparts if part['name'] == requested] if requested else subparts if len(subparts) == 1 else []
                if len(selected) != 1:
                    raise ValueError(f'{item["ref"]} requires an explicit valid sub_part; choices: {[v["name"] for v in subparts]}')
                subpart = selected[0]['name']; numbers = selected[0]['pin_numbers']; source_hash = inspected['source_sha256']
            missing = sorted(set(item.get('pins', {})) - set(numbers))
            if missing or not numbers or len(set(numbers)) != len(numbers):
                raise ValueError(f'{item["ref"]} pin preflight failed before writes: unknown={missing}, actual={numbers}')
            result.append({'ref': item['ref'], 'pin_numbers': numbers, 'sub_part': subpart,
                           'symbol_source_sha256': source_hash, 'scope': 'Official symbol or existing native part; no circuit design inference'})
        return result
