"""Guarded schematic network port/flag placement and rename workflow mixin."""
from __future__ import annotations

import math

from . import marker_contacts, marker_preflight
from .workflow_helpers import finite, plain


class NetlabelWorkflows:
    async def netlabel_place(self, p):
        marker_preflight.policy(p)
        placements = p.get('placements', [])
        if not placements or len(placements) > 100:
            raise ValueError('Provide 1–100 net label placements')
        prepared = []
        for item in placements:
            name = item.get('net')
            if not isinstance(name, str) or not name.strip() or name != name.strip() or any(ord(c) < 32 for c in name):
                raise ValueError('Every marker requires a net name')
            kind = item.get('kind', 'ground' if name.upper() in ['GND', 'AGND', 'DGND'] else 'power' if name.upper().startswith(('VCC', 'VDD', 'AVDD', 'DVDD')) else 'signal')
            if kind not in ['signal', 'power', 'ground']:
                raise ValueError('Marker kind must be signal, power or ground')
            style = item.get('style', 'port')
            direction = item.get('direction', 'BI' if kind in ('ground', 'signal') else 'IN')
            if style not in ('port', 'flag') or direction not in ('IN', 'OUT', 'BI'):
                raise ValueError('Network style must be port or flag; direction must be IN, OUT or BI')
            if style == 'flag' and kind == 'signal':
                raise ValueError('Signal networks require a real network port')
            scope = item.get('scope', 'local')
            if scope not in ['local', 'boundary']:
                raise ValueError('Marker scope must be local or boundary')
            if kind == 'signal' and scope != 'boundary':
                raise ValueError(
                    f'Local signal marker {name} is not allowed by readable_local_v1; '
                    'draw the local peripheral with circuit.apply wiring, or set scope="boundary" '
                    'only when the net intentionally leaves the local block.'
                )
            if item.get('component_id'):
                pins = await self.api(p, 'sch_PrimitiveComponent.getAllPinsByPrimitiveId', [item['component_id']])
                matches = [pin for pin in pins or [] if str(pin.get('PinNumber')) == str(item.get('pin_number'))]
                if len(matches) != 1:
                    raise ValueError('Pin number does not uniquely identify a component pin')
                if matches[0].get('NoConnected'):
                    raise ValueError('The target pin is marked unconnected')
                pin = matches[0]
                start_x, start_y = finite(pin['X'], 'pin x'), finite(pin['Y'], 'pin y')
                length = finite(item.get('lead_length', 60), 'lead_length')
                if length <= 0:
                    raise ValueError('A pin marker requires a positive lead_length; overlapping pins are not electrically connected')
                angle = math.radians(finite(pin['Rotation'], 'pin rotation'))
                x = round(start_x + length * math.cos(angle), 8)
                y = round(start_y - length * math.sin(angle), 8)
                lead = [start_x, start_y, x, y]
            else:
                x, y = finite(item.get('x'), 'x'), finite(item.get('y'), 'y')
                lead = None
            default_rotation = pin['Rotation'] if item.get('component_id') and kind == 'signal' else 0
            rotation = finite(item.get('rotation', default_rotation), 'rotation')
            if rotation % 90:
                raise ValueError('Markers require quarter-turn rotation')
            prepared.append((name, kind, scope, x, y, rotation % 360, lead, style, direction))
        backup = await self.backup(p)
        created = []
        wires = []
        expected_markers = {}
        allow_flags = any(row[-2] == 'flag' for row in prepared)
        prior = await marker_preflight.review(self, p, backup, allow_flags, prepared)
        expression_audit = {
            'policy': 'explicit_flags' if allow_flags else 'ports_only',
            'passed': False, 'state': 'pending', 'violations': [],
            'native_port_ids': [], 'native_flag_ids': [],
            'source_verified': False, 'native_component_types_verified': False,
            'native_coverage_verified': False,
            'scope': 'Current editor source and native components only; saving and reopening are not verified',
        }
        after = None
        try:
            for name, kind, scope, x, y, rotation, lead, style, direction in prepared:
                await self.check_target(p)
                if lead:
                    wire = plain(await self.api(p, 'sch_PrimitiveWire.create', [lead]))
                    if not wire or not wire.get('PrimitiveId'):
                        raise RuntimeError('The connecting lead could not be created')
                    wires.append(wire)
                path = 'sch_PrimitiveComponent.createNetPort' if style == 'port' else 'sch_PrimitiveComponent.createNetFlag'
                identity = direction if style == 'port' else 'Ground' if kind == 'ground' else 'Power'
                obj = plain(await self.api(p, path, [identity, name, x, y, 0]))
                if not isinstance(obj, dict) or not obj.get('PrimitiveId'):
                    raise RuntimeError('Marker creation did not return a native primitive identity')
                created.append(obj)
                cid = obj['PrimitiveId']
                if not isinstance(cid, str) or not cid.strip() or len(cid) > 128 or cid in expected_markers:
                    raise RuntimeError('Marker creation returned an invalid or duplicate native identity')
                expected_type = 'netport' if style == 'port' else 'netflag'
                if obj.get('ComponentType') != expected_type:
                    raise RuntimeError(f'Marker creation returned native type {obj.get("ComponentType")!r}; expected {expected_type}')
                if obj.get('Net') != name:
                    raise RuntimeError('Marker creation did not return the requested net')
                expected_markers[cid] = (expected_type, name)
                if rotation % 360:
                    from .network_rotation import set_created_marker_rotation
                    obj = await set_created_marker_rotation(self, p, obj, rotation)
                    created[-1] = obj
                await self.schematic_component_fonts(p, obj['PrimitiveId'])
            layout_target = {k: v for k, v in p.items() if k not in ('expected_fingerprint', 'network_expression', 'arrange')}
            layout = None
            if p.get('arrange', True):
                layout = await self.finish_network_write(layout_target, [obj['PrimitiveId'] for obj in created])
            await self.check_target(p)
            components = plain(await self.api(p, 'sch_PrimitiveComponent.getAll'))
            if not isinstance(components, list):
                raise RuntimeError('Network expression audit requires complete native component readback')
            native = {}
            for component in components:
                if not isinstance(component, dict):
                    raise RuntimeError('Network expression audit received an invalid native component')
                cid = component.get('PrimitiveId')
                if not isinstance(cid, str) or not cid.strip() or len(cid) > 128 or cid in native:
                    raise RuntimeError('Network expression audit received invalid or duplicate native component identities')
                if not isinstance(component.get('ComponentType'), str) or not component['ComponentType']:
                    raise RuntimeError('Network expression audit requires actual native component types')
                native[cid] = component
            expression_audit['native_component_ids'] = sorted(native)
            expression_audit['native_port_ids'] = sorted(cid for cid, row in native.items() if row['ComponentType'] == 'netport')
            expression_audit['native_flag_ids'] = sorted(cid for cid, row in native.items() if row['ComponentType'] == 'netflag')
            for cid, (expected_type, name) in expected_markers.items():
                actual = native.get(cid)
                if not actual or actual.get('ComponentType') != expected_type or actual.get('Net') != name:
                    raise RuntimeError(f'Created marker {cid} did not retain its requested native type and net')
            expression_audit['native_component_types_verified'] = True
            after = await self.capture(p)
            expression_audit['fingerprint'] = after['fingerprint']
            from .net_expression import wire_net_display_violations
            from .text_patch import source_records
            raw = after.get('source')
            records = source_records(raw)
            heads = [row for row in records if row['key'][0] == 'DOCHEAD']
            if (len(heads) != 1 or heads[0]['properties'].get('uuid') != p.get('document_id')
                    or heads[0]['properties'].get('docType') != 'SCH_PAGE'):
                raise RuntimeError('Network expression audit requires complete native source for the requested schematic page')
            source_ids = [row['key'][1] for row in records if row['key'][0] == 'COMPONENT']
            if (any(not isinstance(cid, str) or not cid.strip() or len(cid) > 128 for cid in source_ids)
                    or len(set(source_ids)) != len(source_ids)):
                raise RuntimeError('Network expression audit found invalid or duplicate source COMPONENT identities')
            expression_audit['source_component_ids'] = sorted(source_ids)
            if set(source_ids) != set(native):
                raise RuntimeError('Network expression audit native/source COMPONENT coverage differs')
            expression_audit['native_coverage_verified'] = True
            expression_audit['violations'] = wire_net_display_violations(raw)
            expression_audit['source_verified'] = True
            expression_audit.update(marker_preflight.audit(
                prior, native, expected_markers, records, expression_audit['violations']))
            model = await marker_contacts.read(self, p, raw, records, components)
            expression_audit['contacts'] = marker_contacts.verify(
                prior['model'], model, prior['targets'], created, wires)
            if layout is None:
                try:
                    layout = await self.visual_review({**layout_target, 'primitive_ids': [], 'max_objects': 1000})
                except Exception as error:
                    layout = dict(state='incomplete', error=str(error))
            if (await self.capture(p))['fingerprint'] != after['fingerprint']:
                raise ValueError('Schematic changed during marker contact verification')
            if prior['preserve']:
                expression = 'preserve'
                expression_audit['violations'] = []
            else:
                if expression_audit['native_flag_ids'] and not allow_flags:
                    raise RuntimeError('Ports-only network expression audit found native netflags on the page')
                expression = 'explicit_flags' if expression_audit['native_flag_ids'] else 'ports_only'
            expression_audit.update(policy=expression, passed=True, state='clear')
            return {
                'state': 'completed' if layout['state'] == 'clear' else 'needs_layout', **backup,
                'automatic_layout': p.get('arrange', True), 'created': created, 'wires': wires, 'after_fingerprint': after['fingerprint'], 'visual_review': layout,
                'signal_style': 'network port with explicit direction', 'scope_policy': 'signal markers require explicit boundary scope',
                'network_expression': expression, 'network_expression_audit': expression_audit, 'persistence_verified': False,
                'electrical_verification': 'Run DRC and manufacturing netlist review; geometry alone is not proof of connectivity',
            }
        except Exception as error:
            expression_audit.update(passed=False, state='failed', error=str(error))
            return {
                'state': 'partial' if created or wires else 'failed', **backup, 'created': created, 'wires': wires,
                **({'after_fingerprint': after.get('fingerprint')} if after is not None else {}),
                'network_expression_audit': expression_audit, 'persistence_verified': False, 'error': str(error),
                'note': 'No write was replayed. Inspect the backup and partial objects before recovery',
            }

    async def netlabel_modify(self, p):
        from .marker_rename import modify
        return await modify(self, p)
