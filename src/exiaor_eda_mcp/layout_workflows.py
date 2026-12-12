"""Measured layout plans, backed-up application and full source translation checks."""
from copy import deepcopy
import math

from .layout import pack
from .visual import conflicts
from .source_verify import materialization_overrides, effective_component_values


INHERITED_IDENTITY = {'Manufacturer':'Manufacturer','ManufacturerId':'Manufacturer Part','Supplier':'Supplier','SupplierId':'Supplier Part'}


def resolved_identity(component, reference_properties):
    result=deepcopy(component)
    for field,name in INHERITED_IDENTITY.items():
        if result.get(field) is None and reference_properties.get(name) is not None:
            result[field]=reference_properties[name]
    return result


def resolved_values(component, reference_properties):
    values=effective_component_values(component)
    return {**reference_properties,**{k:v for k,v in values.items() if v is not None or k not in reference_properties}}


def translation_values(component, reference_properties, expected, observed):
    """Keep captured absent metadata absent when native commit serializes null.

    Effective identity is checked separately against manufacturing properties;
    this only describes newly materialized, hidden source slots.
    """
    values=resolved_values(component,reference_properties)
    absent={name for field,name in INHERITED_IDENTITY.items() if component.get(field) is None}
    for (kind,key),props in observed.items():
        if (kind=='ATTR' and (kind,key) not in expected and props.get('parentId')==component['PrimitiveId']
                and props.get('key') in absent and props.get('value') is None):
            values[props['key']]=None
    return values


def translated_properties(snapshot, moves):
    rows = {(r['type'], r['id']): deepcopy(r['properties']) for r in snapshot['records'] if r['type'] != 'DOCHEAD'}
    for (kind, key), props in rows.items():
        parent = str(props.get('parentId') or '')
        move = next((m for m in moves if kind == 'COMPONENT' and key == m['primitive_id']
                     or kind == 'ATTR' and parent.startswith(m['primitive_id'])), None)
        if move:
            dx, dy = move['delta']
            if isinstance(props.get('x'), (float, int)): props['x'] += dx
            if isinstance(props.get('y'), (float, int)): props['y'] -= dy
    return rows


def normalize_translation_readback(expected, observed, moves):
    """Only planned X/Y coordinates may absorb current-host numeric residue."""
    selected={m['primitive_id'] for m in moves}
    for (kind,key),props in expected.items():
        actual=observed.get((kind,key),{})
        parent=str(props.get('parentId') or '')
        if not (kind=='COMPONENT' and key in selected or kind=='ATTR' and any(parent==s or parent.startswith(s+'-') for s in selected)):continue
        for field in ('x','y'):
            a,b=props.get(field),actual.get(field)
            if (isinstance(a,(int,float)) and not isinstance(a,bool) and isinstance(b,(int,float)) and not isinstance(b,bool)
                    and math.isclose(a,b,rel_tol=0,abs_tol=1e-6)):
                actual[field]=a


def normalize_wire_attribute_order(expected, observed, wire_ids):
    """Accept only native reindexing of unchanged attributes on planned wires.

    Current V4 reorders NET/Relevance siblings when a connected symbol commits.
    Whole-project connectivity is verified by connected_apply after rerouting.
    """
    for owner in wire_ids:
        old={key:props for key,props in expected.items() if key[0]=='ATTR' and props.get('parentId')==owner}
        new={key:props for key,props in observed.items() if key[0]=='ATTR' and props.get('parentId')==owner}
        if old.keys()!=new.keys():continue
        if any({k:v for k,v in old[key].items() if k!='zIndex'}!={k:v for k,v in new[key].items() if k!='zIndex'} for key in old):continue
        # Native ordering includes wire segments, so slots may shift as well as
        # permute. All attributes/content are still exact, unique and bounded.
        indices=[p.get('zIndex') for p in new.values()]
        if any(type(i)!=int or not 0<=i<=1000 for i in indices) or len(indices)!=len(set(indices)):continue
        for key,props in old.items():observed[key]['zIndex']=props.get('zIndex')


class LayoutWorkflows:
    async def move_component(self, p, key, x, y, *, wire_ids=(), reference_properties=None):
        original = await self.api(p, 'sch_PrimitiveComponent.get', [key])
        if not original or original.get('ComponentType') != 'part':
            raise ValueError('Only ordinary components support verified translation')
        custom = original.get('OtherProperty') or {}
        if any(not value and not isinstance(value, str) for value in custom.values()):
            raise ValueError('Safe preservation of falsy non-string device metadata is unsupported')
        # The extension applies individual setters and verifies unrequested metadata.
        props = {'x': x, 'y': y}
        before = await self.capture(p)
        attributes = await self.api(p, 'sch_PrimitiveAttribute.getAll', [key])
        attr_values = {a['PrimitiveId']: a for a in attributes}
        source_part=next(r['properties'] for r in before['records'] if r['type']=='COMPONENT' and r['id']==key)
        dx, dy = x-source_part['x'], y+source_part['y']
        expected = translated_properties(before, [{'primitive_id': key, 'delta': [dx, dy]}])
        await self.check_target(p)
        result = await self.api(p, 'sch_PrimitiveComponent.modify', [key, props])
        if not result or not math.isclose(result.get('X',math.inf),x,rel_tol=0,abs_tol=1e-6) or not math.isclose(result.get('Y',math.inf),y,rel_tol=0,abs_tol=1e-6):
            raise ValueError('Component translation did not return the requested position')
        after = await self.capture(p)
        actual = {(r['type'], r['id']): r['properties'] for r in after['records'] if r['type'] != 'DOCHEAD'}
        # The host may keep explicitly placed attribute positions absolute. Move them by the same delta.
        for (kind, aid), desired in expected.items():
            if kind != 'ATTR' or not str(desired.get('parentId') or '').startswith(key):
                continue
            existing = actual.get((kind, aid), {})
            xy = {f: -desired[f] if f == 'y' else desired[f] for f in ('x', 'y')
                  if isinstance(desired.get(f), (int, float)) and existing.get(f) != desired[f]}
            if existing.get('rotation') != desired.get('rotation'):
                xy['rotation'] = desired.get('rotation')
            if xy:
                await self.api(p, 'sch_PrimitiveAttribute.modify', [aid, xy])
        final = await self.capture(p)
        observed = {(r['type'], r['id']): r['properties'] for r in final['records'] if r['type'] != 'DOCHEAD'}
        runtime_after = await self.api(p, 'sch_PrimitiveComponent.get', [key])
        reference_properties=reference_properties or {}
        normalized_after=resolved_identity(runtime_after,reference_properties)
        normalized_before=resolved_identity(original,reference_properties)
        if {k:v for k,v in normalized_after.items() if k not in ('$handle','X','Y')} != {k:v for k,v in normalized_before.items() if k not in ('$handle','X','Y')}:
            raise ValueError('Effective component metadata changed during translation')
        try:
            normalize_translation_readback(expected,observed,[{'primitive_id':key}])
            normalize_wire_attribute_order(expected,observed,wire_ids)
            overrides = materialization_overrides(expected, observed, {key: translation_values(original,reference_properties,expected,observed)}, attr_values)
        except ValueError as error:
            diff = [{'type': k[0], 'id': k[1], 'expected': expected.get(k), 'observed': observed.get(k)}
                    for k in expected.keys() | observed.keys() if expected.get(k) != observed.get(k)]
            artifact = self.store.save('translation-diff', {'differences': diff})
            raise ValueError(f'{error}; difference artifact: {artifact}') from error
        final['materialized_records'] = [{'type': k[0], 'id': k[1], 'properties': v} for k,v in overrides.items()]
        return final

    async def layout_plan(self, p):
        scene = await self.visual_scene({**p, 'primitive_ids': []})
        if scene['warnings']:
            raise ValueError('Layout requires complete supported geometry: ' + '; '.join(scene['warnings'][:5]))
        components = await self.api(p, 'sch_PrimitiveComponent.getAll')
        snapshot = await self.capture(p)
        if snapshot['fingerprint'] != scene['fingerprint']:
            raise ValueError('Document changed while building the layout plan')
        locked = [r for r in snapshot['records'] if (r.get('properties') or {}).get('locked')]
        for c in components:
            c['LayoutLocked'] = any(r.get('id') == c['PrimitiveId'] or str(r['properties'].get('parentId') or '').startswith(c['PrimitiveId']) for r in locked)
        plan = pack(scene, components, p.get('region'), p.get('primitive_ids'),
                    gap=p.get('gap', 20), escape=p.get('escape', 20), grid=p.get('grid', 5), columns=p.get('columns', 5))
        plan.update(document=scene['document'], fingerprint=scene['fingerprint'])
        key = self.store.save('schematic-layout-plan', plan)
        preview = self.save_visual({**scene, 'objects': plan['objects'], 'conflicts': conflicts(plan['objects'])})
        return {k: v for k, v in plan.items() if k != 'objects'} | {'plan_id': key, 'preview': preview}

    async def layout_apply(self, p):
        await self.check_target(p)
        plan = self.store.get(p['plan_id'])
        if plan.get('state') != 'planned' or plan.get('unresolved'):
            raise ValueError('Partial layout is preview-only; resolve fixed/unsupported objects or select fewer devices')
        if plan['document'].get('id') != p['document_id'] or plan['document'].get('project_id') != p['project_id']:
            raise ValueError('Layout plan belongs to another document/project')
        before = await self.capture(p)
        if before['fingerprint'] != plan['fingerprint']:
            raise ValueError('Layout plan is stale; regenerate before applying')
        backup = await self.backup(p)
        completed = []
        materialized = {}
        try:
            for change in plan['changes']:
                if change['delta'] != [0, 0]:
                    moved = await self.move_component(p, change['primitive_id'], **change['after'])
                    materialized.update({(r['type'],r['id']):r['properties'] for r in moved['materialized_records']})
                completed.append(change['primitive_id'])
            after = await self.capture(p)
            rows = {(r['type'], r['id']): r['properties'] for r in after['records'] if r['type'] != 'DOCHEAD'}
            if rows != translated_properties(before, plan['changes']) | materialized:
                raise ValueError('Layout source verification failed')
            review = await self.visual_review(p)
            return {'state': 'completed' if review['state'] == 'clear' else 'needs_layout', **backup,
                    'moved_ids': completed, 'visual_review': review, 'after_fingerprint': after['fingerprint'],
                    'materialized_defaults': len(materialized),
                    'verification': 'Selected unconnected device/attribute positions changed; materialized defaults equal original effective metadata'}
        except Exception as error:
            current = await self.capture(p)
            recovery = await self.restore({**p, 'backup_id': backup['backup_id'], 'expected_fingerprint': current['fingerprint']})
            return {'state': 'failed_restored' if recovery['state'] == 'completed' else 'recovery_failed',
                    **backup, 'moved_ids': completed, 'error': str(error), 'recovery': recovery}
