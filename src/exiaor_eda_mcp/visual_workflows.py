"""Live official-API measurements and verified, text-only layout changes."""
import base64
import math
import asyncio
import hashlib
import json
from io import BytesIO

from PIL import Image

from . import visual
from .source_verify import materialization_overrides
from .store import now


def image_region(value):
    keys = ('left', 'right', 'top', 'bottom')
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError('Image region requires exactly left/right/top/bottom')
    values = [value[key] for key in keys]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError('Image region coordinates must be finite numbers')
    if values[0] >= values[1] or values[2] <= values[3]:
        raise ValueError('Image region requires left < right and top > bottom (top is the larger API Y)')
    return values


def pcb_viewport_bounds(native):
    if not isinstance(native, dict):
        return None
    try:
        left, right, top, bottom = image_region(native)
        # The current PCB host accepts a mil center but returns zoomTo bounds
        # in 10 mil units. The region workflow verifies the converted center.
        bounds = dict(left=left * 10, right=right * 10, top=top * 10, bottom=bottom * 10)
        image_region(bounds)
        return bounds
    except (ValueError, OverflowError):
        return None


class VisualWorkflows:
    async def finish_network_write(self,p,primitive_ids):
        """Creation/rename shares the strict marker workflow used for repairs."""
        from .marker_layout import plan,apply
        try:
            planned=await plan(self,{**p,'primitive_ids':primitive_ids,'mode':'markers'})
            if planned['state']!='planned':return {'state':'needs_review','layout':planned}
            result=await apply(self,{**p,'plan_id':planned['plan_id']},self.store.get(planned['plan_id']))
            return {'state':'clear' if result['state']=='completed' else 'needs_review','layout':result}
        except Exception as error:return {'state':'incomplete','error':str(error)}

    async def visual_port_plan(self, p):
        if p.get('anchor_moves') or p.get('network_expression') == 'ports_only':
            from .marker_layout import plan
            return await plan(self, p)
        from .port_layout import plan
        return await plan(self, p)

    async def visual_port_apply(self, p):
        saved = self.store.get(p['plan_id'])
        if saved.get('workflow') == 'marker-cleanup':
            from .marker_layout import apply
            return await apply(self, p, saved)
        from .port_layout import apply
        return await apply(self, p)

    async def finish_visual_write(self, p, primitive_ids):
        """New and renamed text must be reviewed before reporting placement complete."""
        try:
            planned = await self.visual_plan({**p, 'primitive_ids': primitive_ids})
            if planned['change_count']:
                applied = await self.visual_apply({**p, 'plan_id': planned['plan_id']})
                if applied['state'] not in ('completed', 'needs_review'):
                    return {'state': 'needs_review', 'layout': applied}
                return {'state': applied['visual_review']['state'], 'layout': applied}
            return planned
        except Exception as error:
            return {'state': 'incomplete', 'error': str(error)}

    async def visual_scene(self, p):
        before = await self.capture(p)
        limit = max(1, min(int(p.get('max_objects', 400)), 1000))
        selected = set(p.get('primitive_ids') or [])
        components = await self.api(p, 'sch_PrimitiveComponent.getAll')
        # V3 stores inherited visibility as null. Read effective attributes instead
        # of silently treating a visible port Name as hidden.
        effective = {}
        owners = {r['properties'].get('parentId') for r in before['records']
                  if r['type'] == 'ATTR' and r['properties'].get('valueVisible') is None}
        for owner in sorted(owners, key=str):
            # getAll() without a parent returns ONLY unattached attributes on V3.
            for a in await self.api(p, 'sch_PrimitiveAttribute.getAll', [owner] if owner else []):
                effective[a['PrimitiveId']] = a
        sheets = {c['PrimitiveId'] for c in components if c.get('ComponentType') == 'sheet'}
        wire_ids = {r['id'] for r in before['records'] if r['type'] == 'WIRE'}
        objects, warnings = [], list(before['warnings'])
        if selected:
            warnings.append('Scoped review: objects outside the selected IDs are not collision obstacles. Use a full-page review before acceptance.')
        candidates = []
        locked_ids = {r['id'] for r in before['records'] if (r.get('properties') or {}).get('locked')}
        for r in before['records']:
            prop = r.get('properties') or {}
            if r['type'] == 'ATTR' and r['id'] in effective:
                native = effective[r['id']]
                prop = dict(prop)
                for source, field in [('valueVisible','ValueVisible'),('keyVisible','KeyVisible'),('value','Value')]:
                    if prop.get(source) is None: prop[source] = native.get(field)
                r = {**r, 'properties': prop}
            parent = prop.get('parentId')
            if r.get('id') in sheets or parent in sheets:
                continue
            if selected and r.get('id') not in selected and parent not in selected:
                continue
            if r['type'] == 'COMPONENT':
                candidates.append((r, 'body'))
            elif r['type'] == 'ATTR' and (prop.get('keyVisible') or prop.get('valueVisible')):
                if not prop.get('keyVisible') and prop.get('value') == '':
                    continue
                candidates.append((r, 'text'))
            elif r['type'] == 'TEXT':
                candidates.append((r, 'text'))
            elif r['type'] == 'RECT':
                candidates.append((r, 'graphic'))
            elif r['type'] not in ('DOCHEAD', 'CANVAS', 'ATTR', 'WIRE', 'LINE'):
                warnings.append(f'Unmodeled record type: {r["type"]}')
            elif r['type'] == 'LINE' and prop.get('lineGroup') not in wire_ids:
                candidates.append((r, 'graphic'))
        total_candidates = len(candidates)
        truncated = total_candidates > limit
        if truncated:
            warnings.append(f'Object budget exceeded: measuring {limit}/{total_candidates}; this is not a full-page pass.')
        measured = set()
        candidates = candidates[:limit]
        boxes = await self.api_reads(p, [('sch_Primitive.getPrimitivesBBox', [[r['id']]]) for r, _ in candidates])
        for (r, kind), bbox in zip(candidates, boxes, strict=True):
            prop = r['properties']; key = r['id']
            if not visual.valid_box(bbox):
                warnings.append(f'No host bounding box: {key}')
                continue
            obj = {'id': key, 'kind': kind, 'bbox': bbox, 'parent_id': prop.get('parentId'),
                   'locked': bool(prop.get('locked') or prop.get('parentId') in locked_ids), 'movable': False}
            if r['type']=='RECT':
                rectangle=visual.rectangle_graphic(prop,bbox)
                if rectangle is None:
                    warnings.append(f'Unsupported RECT geometry: {key}');continue
                obj.update(rectangle)
            if kind == 'body':
                component = next((c for c in components if c['PrimitiveId'] == key), {})
                obj['component_type'] = component.get('ComponentType')
            if kind == 'text':
                from .port_layout import SOURCE_ALIGN_MODES
                obj.update(rotation=prop.get('rotation') or 0, alignMode=SOURCE_ALIGN_MODES.get(prop.get('align')))
                obj['font_size']=prop.get('fontSize') or effective.get(key,{}).get('FontSize')
                obj['attribute_key'] = prop.get('key') if r['type'] == 'ATTR' else None
                obj['net_label']=r['type']=='ATTR' and prop.get('key')=='NET'
                obj['text'] = str(prop.get('value', prop.get('text', ''))) if r['type'] != 'ATTR' or prop.get('valueVisible') else ''
                if r['type'] == 'ATTR' and prop.get('value') is None:
                    inherited = await self.api(p, 'sch_PrimitiveAttribute.get', [key])
                    obj['text'] = str((inherited or {}).get('Value') or '')
                if bbox['minX'] == bbox['maxX'] or bbox['minY'] == bbox['maxY']:
                    if not obj['text']:
                        continue
                    warnings.append(f'Visible text has no measurable area: {key}')
                if prop.get('keyVisible'):
                    obj['text'] = str(prop.get('key', '')) + ': ' + obj['text']
                if r['type'] == 'ATTR' and isinstance(prop.get('x'), (int, float)) and isinstance(prop.get('y'), (int, float)):
                    obj.update(x=prop['x'], y=-prop['y'], movable=True)
                    owner=next((c['PrimitiveId'] for c in components if str(obj['parent_id'] or '').startswith(c['PrimitiveId']+'-')),None)
                    if owner:
                        obj.update(embedded_in=owner,movable=False)
            objects.append(obj); measured.add(key)
        measured_components = [c for c in components if c['PrimitiveId'] in measured]
        pin_groups = await self.api_reads(p, [('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [c['PrimitiveId']]) for c in measured_components])
        for c, pins in zip(measured_components, pin_groups, strict=True):
            for pin in pins or []:
                if not all(isinstance(pin.get(k), (int, float)) for k in ('X', 'Y', 'Rotation', 'PinLength')):
                    warnings.append(f'Pin geometry missing for {c["PrimitiveId"]}'); continue
                x, y = pin['X'], pin['Y']; angle = math.radians(pin['Rotation']); length = pin['PinLength']
                if length > 0:
                    # Host marker pin rotation conventions differ from ordinary parts.
                    # Resolve the body end against the measured symbol envelope.
                    from shapely.geometry import Point
                    body = next(o for o in objects if o['id'] == c['PrimitiveId'])
                    ends = [[x+sign*length*math.cos(angle), y-sign*length*math.sin(angle)] for sign in (-1, 1)]
                    end = min(ends, key=lambda pt: visual.shape(body).distance(Point(pt)))
                    objects.append({'id': f'{c["PrimitiveId"]}:pin:{pin.get("PinNumber")}', 'parent_id': c['PrimitiveId'],
                                    'kind': 'pin', 'points': [[x, y], end]})
        # Native LINE records are independent segments. V3 Wire.Line can flatten
        # a branched island; joining that array would invent diagonal obstacles.
        for record in before['records']:
            prop=record['properties'];owner=prop.get('lineGroup')
            if record['type']!='LINE' or owner not in wire_ids:
                continue
            if selected and owner not in selected:continue
            objects.append({'id':f'{owner}:{record["id"]}','kind':'wire',
                            'points':[[prop['startX'],-prop['startY']],[prop['endX'],-prop['endY']]],
                            'width':prop.get('strokeWidth') or 1})
        for obj in objects:
            if obj.get('net_label'):
                from shapely.geometry import Point, LineString
                segments=[]
                for wire in objects:
                    if wire['kind']=='wire' and wire['id'].startswith(obj['parent_id']+':'):
                        segments.extend(zip(wire['points'],wire['points'][1:]))
                if segments:
                    segment=min(segments,key=lambda s:LineString(s).distance(Point(obj['x'],obj['y'])))
                    obj['attachment_axis']='x' if segment[0][1]==segment[1][1] else 'y'
                    obj['attachment_segment']=[list(point) for point in segment]
        after = await self.capture(p)
        if before['fingerprint'] != after['fingerprint']:
            raise ValueError('Document changed during visual capture; no consistent scene produced')
        visual.attach_port_names(objects)
        return {'document': before['document'], 'fingerprint': before['fingerprint'],
                'objects': objects, 'warnings': sorted(set(warnings)), 'conflicts': visual.conflicts(objects),
                'budget': {'limit': limit, 'total_candidates': total_candidates, 'measured_candidates': len(measured), 'truncated': truncated},
                'coordinate_system': 'EDA API coordinates, positive Y up; SVG preview flips Y'}

    def save_visual(self, scene):
        key = self.store.save('schematic-visual', scene)
        folder = self.service.settings.directory / 'visual'
        folder.mkdir(exist_ok=True)
        path = folder / f'{key}.svg'
        path.write_text(visual.svg_preview(scene), encoding='utf-8')
        report = {**visual.summary(scene), 'artifact_id': key, 'preview_path': str(path)}
        if native := scene.get('native_overlap'):
            report['native_overlap'] = native
            if native.get('count'):
                report['state'] = 'needs_layout'
            elif native['state'] != 'clear' and report['state'] == 'clear':
                report['state'] = 'incomplete'
        return report

    async def visual_review(self, p):
        scene = await self.visual_scene(p)
        if not p.get('primitive_ids'):
            native = await self.schematic_native({**p, 'project_id': scene['document']['project_id']})
            if (await self.capture(p))['fingerprint'] != scene['fingerprint']:
                raise ValueError('Document changed during the native overlap check')
            scene['native_overlap'] = native['overlaps']
        return self.save_visual(scene)

    async def visual_image(self, p, *, standalone=False):
        if standalone and p.get('kind') == 'pcb' and p.get('capture_mode') == 'geometry':
            from .pcb_geometry_preview import preview
            if p.get('region') is not None:
                image_region(p['region'])
            return await preview(self, p)
        mode = p.get('capture_mode', 'auto') if standalone and p.get('kind','sch') == 'sch' else 'viewport'
        if mode not in ('auto', 'viewport', 'geometry'):
            raise ValueError('Choose auto, viewport or geometry capture')
        before = await self.capture(p)
        tab_id = before['document'].get('tab_id')
        if not tab_id:
            raise ValueError('No explicit tab ID available for this document')
        requested_region = p.get('region')
        suffixes = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}
        formats = {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WEBP'}
        kind = 'pcb-image' if p.get('kind') == 'pcb' else 'schematic-image'
        folder = self.service.settings.directory / 'visual'
        target = {**p, 'project_id': before['document']['project_id'], 'document_id': before['document']['id']}
        identity = tuple(before['document'].get(k) for k in ('id', 'project_id', 'type', 'tab_id'))
        invalid = []

        async def unchanged():
            current = await self.capture(target)
            if (current['fingerprint'] != before['fingerprint']
                    or tuple(current['document'].get(k) for k in ('id', 'project_id', 'type', 'tab_id')) != identity):
                raise ValueError('Document or target changed during image capture')

        scope = 'Current EDA rendered viewport only; not a full-sheet image'
        region_evidence = {}
        if mode == 'geometry':
            from .schematic_geometry_preview import preview
            if requested_region is not None:
                image_region(requested_region)
            return await preview(self, target, before, unchanged, invalid)
        if requested_region is not None:
            region = image_region(requested_region)
            if kind == 'pcb-image':
                positioning = await self.position_pcb_image(target, tab_id, region, unchanged)
                # Document readiness and bitmap validity are separate from
                # knowing which camera revision produced the rendered frame.
                await asyncio.sleep(.5)
                ready = await self.api(target, 'dmt_EditorControl.getDocumentReadyState', [tab_id])
                scope = 'Native PCB image for manual region review'
                region_evidence = {
                    'state': 'needs_review', 'region_verified': False, 'positioning': positioning,
                    'document_ready_state': ready, 'render_state': 'decoded_nontransparent',
                    'review_reason': 'Native rendered image carries no viewport bounds or paint revision',
                }
            else:
                accepted = await self.api(target, 'dmt_EditorControl.zoomToRegion', [*region, tab_id])
                if accepted is not True:
                    raise ValueError('Host did not confirm the requested image region; no full-region coverage is claimed')
                # V3 schematic export reads a canvas painted after zoom resolves.
                await asyncio.sleep(.2)

        def retain_invalid(blob, raw, attempt, captured_at, primary):
            """Retain native bytes unchanged; evidence I/O must not replace primary."""
            key = None
            try:
                folder.mkdir(exist_ok=True)
                payload = raw if raw is not None else json.dumps(blob, ensure_ascii=False).encode('utf8')
                digest = hashlib.sha256(payload).hexdigest()
                value = {**(blob if isinstance(blob, dict) else {'native_response': blob}),
                         'document': before['document'], 'fingerprint': before['fingerprint'],
                         'attempt': attempt, 'captured_at': captured_at, 'invalid_reason': str(primary), 'sha256': digest}
                key = self.store.save(kind + '-invalid', value)
                suffix = suffixes.get(blob.get('mime'), '.bin') if isinstance(blob, dict) else '.bin'
                path = folder / (key + (suffix if raw is not None else '.blob.json'))
                path.write_bytes(payload)
                return {'artifact_id': key, 'path': str(path), 'sha256': digest, 'attempt': attempt,
                        'captured_at': captured_at, 'reason': str(primary)}
            except Exception as error:
                note = f'Invalid-image diagnostic persistence failed: {type(error).__name__}: {error}; artifact_id={key}'
                primary.add_note(note)
                primary.args = (str(primary) + '; ' + note,)
                raise primary from error

        for attempt in range(1, 4):
            if attempt > 1:
                await asyncio.sleep(1)
            await unchanged()
            # Only the native getter repeats. Never zoom, activate or save again.
            blob = await self.api(target, 'dmt_EditorControl.getCurrentRenderedAreaImage', [tab_id])
            captured_at = now()
            raw = None
            transparent = False
            error = None
            try:
                if not isinstance(blob, dict) or blob.get('kind') != 'file':
                    raise ValueError('Host did not return a supported rendered image; use visual_review for measured geometry')
                raw = base64.b64decode(blob['base64'], validate=True)
                if blob.get('mime') not in suffixes:
                    raise ValueError('Host did not return a supported rendered image; use visual_review for measured geometry')
                with Image.open(BytesIO(raw)) as image:
                    image.load()
                    if image.format != formats[blob['mime']]:
                        raise ValueError('Rendered image encoding differs from its native MIME')
                    has_alpha = 'A' in image.getbands() or 'transparency' in image.info
                    transparent = has_alpha and image.convert('RGBA').getchannel('A').getextrema()[1] == 0
            except Exception as cause:
                error = ValueError(f'Invalid native rendered image: {type(cause).__name__}: {cause}')
            try:
                await unchanged()
            except BaseException as cause:
                if error is None:
                    error = cause
                else:
                    error.add_note(f'Post-image source/target verification also failed: {type(cause).__name__}: {cause}')
            if error is not None or transparent:
                primary = error if error is not None else ValueError('Host returned a fully transparent rendered image')
                invalid.append(retain_invalid(blob, raw, attempt, captured_at, primary))
                if error is not None:
                    raise error
                if attempt == 3:
                    if mode == 'auto' and kind == 'schematic-image':
                        from .schematic_geometry_preview import preview
                        try:
                            return await preview(self, target, before, unchanged, invalid)
                        except Exception as cause:
                            raise ValueError('Fully transparent native viewport after 3 reads. Geometry preview '
                                             f'failed: {cause}. Invalid-image artifacts: '
                                             + ', '.join(item['artifact_id'] for item in invalid)) from cause
                    raise ValueError('Host returned fully transparent rendered images after 3 reads; invalid-image diagnostics: '
                                     + json.dumps(invalid, ensure_ascii=False))
                continue
            folder.mkdir(exist_ok=True)
            result = {**blob, 'fingerprint': before['fingerprint'], 'scope': scope,
                      'requested_region': requested_region, 'render_attempts': attempt,
                      'invalid_image_attempts': invalid, **region_evidence}
            if kind == 'schematic-image':
                result['capture_method'] = 'viewport'
            else:
                from .pcb_saved_view import frame_key
                digest = hashlib.sha256(raw).hexdigest()
                result.update(state='needs_review', capture_method='viewport', frame_verified=False, sha256=digest)
                result.setdefault('review_reason', 'No native paint revision. Use capture_mode=geometry to check placement.')
                result.setdefault('render_state', 'decoded_nontransparent')
                lookup = getattr(self.store, 'operation_receipt', None)
                warning = lookup(frame_key(before['document'], before['fingerprint'], digest)) if lookup else None
                if warning:
                    result.update(render_state='suspected_stale', frame_review=warning,
                                  review_reason='Matches a previously flagged bitmap. Use capture_mode=geometry. Do not repeat edits.')
            key = self.store.save(kind, {'document': before['document'], **result})
            path = folder / (key + suffixes[blob['mime']])
            path.write_bytes(raw)
            return {'artifact_id': key, 'path': str(path), **result}

    async def position_pcb_image(self, target, tab_id, region, unchanged):
        left, right, top, bottom = region
        width, height = right - left, top - bottom
        if not math.isfinite(width) or not math.isfinite(height):
            raise ValueError('Image region width and height must be finite')
        center_x, center_y = left / 2 + right / 2, bottom / 2 + top / 2
        method = 'dmt_EditorControl.zoomTo'

        def centered(bounds):
            return (bounds is not None
                    and math.isclose(bounds['left'] / 2 + bounds['right'] / 2, center_x, abs_tol=.1)
                    and math.isclose(bounds['bottom'] / 2 + bounds['top'] / 2, center_y, abs_tol=.1))

        # Measure the explicit tab at a known ratio, then fit the requested
        # rectangle using that tab's actual aspect ratio with room for rulers.
        scale = 100
        native = await self.api(target, method, [center_x, center_y, scale, tab_id])
        bounds = pcb_viewport_bounds(native)
        if centered(bounds):
            fit = .9 * min((bounds['right'] - bounds['left']) / width,
                           (bounds['top'] - bounds['bottom']) / height)
            fit_scale = min(200, max(1, scale * fit))
            if not math.isclose(fit_scale, scale, rel_tol=.005):
                await unchanged()
                scale = fit_scale
                native = await self.api(target, method, [center_x, center_y, scale, tab_id])
                bounds = pcb_viewport_bounds(native)

        if bounds is None:
            state = 'bounds_unavailable'
        elif not centered(bounds):
            state = 'bounds_center_mismatch'
        elif bounds['left'] <= left and bounds['right'] >= right and bounds['top'] >= top and bounds['bottom'] <= bottom:
            state = 'bounds_cover_request'
        else:
            state = 'bounds_do_not_cover_request'
        return {'method': method, 'state': state, 'native_acknowledged': native is not False and bounds is not None,
                'bounds_mil': bounds, 'scale_ratio': scale}

    async def visual_plan(self, p):
        # A normal schematic quickly exceeds the review default of 160 objects.
        # Text moves must still use the complete page as collision obstacles.
        scene = await self.visual_scene({**p, 'primitive_ids': [], 'max_objects': 1000})
        if scene['warnings']:
            raise ValueError('Text planning requires complete supported geometry: ' + '; '.join(scene['warnings'][:5]))
        plan = await asyncio.to_thread(visual.text_plan, scene, p.get('primitive_ids'), p.get('clearance', 2),
                                       p.get('grid', 5), p.get('max_shift', 100))
        planned_scene = {**scene, 'objects': plan['objects'], 'conflicts': plan['remaining_conflicts']}
        result = self.save_visual(planned_scene)
        key = self.store.save('schematic-text-plan', {**plan, 'document': scene['document'], 'fingerprint': scene['fingerprint']})
        return {**result, 'plan_id': key, 'change_count': len(plan['changes']), 'changes': plan['changes'],
                'unresolved': plan['unresolved'], 'scope': 'Visible attribute positions only; symbol/pin/wire positions unchanged'}

    async def visual_apply(self, p):
        await self.check_target(p)
        plan = self.store.get(p['plan_id'])
        if plan['document'].get('id') != p['document_id'] or plan['document'].get('project_id') != p['project_id']:
            raise ValueError('Visual plan belongs to another document/project')
        before = await self.capture(p)
        if before['fingerprint'] != plan['fingerprint']:
            raise ValueError('Document changed since the visual plan; generate a new plan')
        backup = await self.backup(p)
        completed = []
        attribute_values = {}
        try:
            for change in plan['changes']:
                await self.check_target(p)
                attr = await self.api(p, 'sch_PrimitiveAttribute.get', [change['primitive_id']])
                attribute_values[change['primitive_id']] = attr or {}
                await self.api(p, 'sch_PrimitiveAttribute.modify', [change['primitive_id'], change['after']])
                completed.append(change['primitive_id'])
            after = await self.capture(p)
            expected = {c['primitive_id']: c for c in plan['changes']}
            before_rows = {(r['type'], r['id']): r['properties'] for r in before['records'] if r['type'] != 'DOCHEAD'}
            after_rows = {(r['type'], r['id']): r['properties'] for r in after['records'] if r['type'] != 'DOCHEAD'}
            for (kind, key), props in list(before_rows.items()):
                if kind == 'ATTR' and key in expected:
                    props = {**props, 'x': expected[key]['after']['x'], 'y': -expected[key]['after']['y']}
                before_rows[(kind, key)] = props
            materialized = materialization_overrides(before_rows, after_rows, {}, attribute_values)
            review = await self.visual_review(p)
            return {'state': 'completed' if review['state'] == 'clear' else 'needs_review', **backup,
                    'changed_ids': completed, 'visual_review': review, 'materialized_defaults': len(materialized),
                    'content_verified': 'Planned text X/Y; any materialized defaults equal the original effective values'}
        except Exception as error:
            return {'state': 'partial' if completed else 'failed', **backup, 'changed_ids': completed, 'error': str(error)}
