"""Slim EDA workflow kernel composing focused domain workflow mixins."""
import asyncio
from contextlib import nullcontext

from .capabilities import BATCH_LIMIT, READ_PATHS, supports_reads
from .circuit_workflows import CircuitWorkflows
from .component_inspection import ComponentInspection
from .component_selection import ComponentSelection
from .document_recovery_workflows import DocumentRecoveryWorkflows
from .document_source import content_fingerprint, parse_source
from .instance_inspection import InstanceInspection
from .lab_workflows import LabWorkflows
from .layout_workflows import LayoutWorkflows
from .lcsc_documents import LcscDocuments
from .lcsc_workflows import LcscWorkflows
from .library_workflows import LibraryWorkflows
from .native_workflows import NativeWorkflows
from .netlabel_workflows import NetlabelWorkflows
from .pcb_native_reads import PCB_COMPONENT_APIS, component_references
from .pcb_workflows import PCBWorkflows
from .pin_no_connect import PinNoConnect
from .placement_workflows import PlacementWorkflows
from .review_workflows import ReviewWorkflows
from .transform_workflows import TransformWorkflows
from .visual_workflows import VisualWorkflows
from .workflow_helpers import decode_netlist, finite, plain

READ_WORKFLOW_OPERATIONS = frozenset({
    'pcb.ground_plan', 'pcb.copper_plan', 'pcb.drc', 'pcb.routing_plan',
    'pcb.visual_review', 'pcb.placement_optimize', 'pcb.text_plan', 'pcb.scene',
    'pcb.outline_plan', 'pcb.placement_plan', 'component.search',
    'visual.review', 'visual.image', 'visual.plan', 'visual.port_plan',
    'layout.plan', 'circuit.plan',
})

MUTATION_WORKFLOW_OPERATIONS = frozenset({
    'pcb.copper_apply', 'pcb.routing_apply', 'pcb.text_apply',
    'pcb.outline_apply', 'pcb.placement_apply',
    'component.place', 'component.pin_no_connect',
    'netlabel.place', 'netlabel.modify',
    'document.backup', 'document.restore', 'document.text_patch',
    'ui.recover_progress',
    'visual.apply', 'visual.port_apply', 'layout.apply',
    'circuit.apply', 'circuit.refine', 'circuit.finalize', 'circuit.verify',
})

DISPATCHED_WORKFLOW_OPERATIONS = READ_WORKFLOW_OPERATIONS | MUTATION_WORKFLOW_OPERATIONS


class Workflows(
    DocumentRecoveryWorkflows,
    PlacementWorkflows,
    NetlabelWorkflows,
    VisualWorkflows,
    LayoutWorkflows,
    CircuitWorkflows,
    ReviewWorkflows,
    PCBWorkflows,
    LabWorkflows,
    NativeWorkflows,
    ComponentInspection,
    TransformWorkflows,
    LibraryWorkflows,
    InstanceInspection,
    PinNoConnect,
    ComponentSelection,
    LcscWorkflows,
    LcscDocuments,
):
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def measured(self, stage, operation):
        telemetry = getattr(self.service, 'telemetry', None)
        return telemetry.span(stage, operation) if telemetry else nullcontext()

    def placement_progress(self, p, **progress):
        if p.get('_job_id'):
            self.service.jobs.checkpoint(p['_job_id'], **progress)

    async def schematic_native(self, p, mode='review', *, doc_ids=None):
        canvas_states = ('ready', 'timeout', 'unavailable')
        sections = {
            'canvas': {'canvas': canvas_states},
            'persist': {'persistence': ('persisted', 'not_applicable', 'unconfirmed')},
            'review': {'canvas': canvas_states, 'persistence': ('non_folder', 'idle', 'pending', 'unconfirmed'),
                       'overlaps': ('not_checked', 'incomplete', 'findings', 'clear')},
        }
        if not isinstance(mode, str) or mode not in sections:
            raise ValueError('Unsupported native schematic check mode')
        project = p.get('project_id') or self.service.target_project(p['session'], p)
        document = p.get('document_id')
        if not project or not document:
            raise ValueError('Native schematic checks require explicit project and document identities')
        target = {'project_id': project, 'document_id': document, 'mode': mode}
        if doc_ids is not None:
            target['doc_ids'] = list(doc_ids)
        result = await self.service.call(p['session'], 'schematic.native', target)
        identity = (result.get('document') or {}) if isinstance(result, dict) else {}
        if (not isinstance(identity, dict) or identity.get('id') != document or identity.get('project_id') != project
                or type(identity.get('type')) is not int or identity['type'] != 1):
            raise ValueError('Native schematic check did not confirm the requested target')
        for name, states in sections[mode].items():
            section = result.get(name)
            if not isinstance(section, dict) or section.get('state') not in states:
                raise ValueError(f'Native schematic check returned an invalid {name} result')
        if mode == 'review':
            overlaps = result['overlaps']
            if result['canvas']['state'] == 'ready':
                counts = [overlaps.get(key) for key in ('checked', 'count', 'unchecked')]
                if any(type(count) is not int or count < 0 for count in counts):
                    raise ValueError('Native schematic check returned invalid overlap coverage')
                expected_state = 'incomplete' if overlaps['unchecked'] else 'findings' if overlaps['count'] else 'clear'
            else:
                expected_state = 'not_checked'
            if overlaps['state'] != expected_state:
                raise ValueError('Native schematic check returned inconsistent overlap coverage')
        return result

    async def api(self, p, path, args=None, *, result_projection=None, timeout=None):
        if p.get('_job_id'):
            self.service.jobs.checkpoint(p['_job_id'])
        if (path == 'sch_PrimitiveComponent.getAll' and result_projection is None
                and (not args or len(args) < 2 or args[1] is False)):
            from .schematic_component_reads import read_page
            return await read_page(self, p, args[0] if args else None)
        if timeout is None and path in ('sch_Document.autoLayout', 'sch_Document.autoRouting'):
            timeout = 600
        if timeout is None and p.get('_job_id') and path in (
                'sch_PrimitiveComponent.createNetPort', 'sch_PrimitiveComponent.createNetFlag'):
            # Loading the first library symbol can exceed the interactive RPC
            # budget. A persistent job can wait for the original reply once.
            timeout = 120
        component_readback = path in PCB_COMPONENT_APIS and result_projection is None
        if component_readback:
            active = self.service.extensions.get(p['session'], {}).get('document') or {}
            if active.get('type') == 3:
                document_id = p.get('document_id') or active.get('id')
                if document_id and document_id == active.get('id'):
                    p = {**p, 'document_id': document_id, 'project_id': p.get('project_id') or active.get('project_id')}
        kwargs = {} if timeout is None else {'timeout': timeout}

        async def invoke(method, parameters):
            return await self.service.call(p['session'], 'api.call', {
                'document_id': p.get('document_id', ''), 'project_id': p.get('project_id'), 'path': method, 'args': parameters,
                **({'result_projection': result_projection} if result_projection is not None else {}),
            }, **kwargs)

        if path == 'pcb_Net.getNetlist' and (not args or args[0] in (None, 'JLCEDA')):
            if result_projection is not None:
                raise ValueError('PCB netlist scope verification requires the complete native value')
            from .pcb_native_reads import scoped_netlist
            return await scoped_netlist(invoke, p, args or [])
        value = await invoke(path, args or [])
        if component_readback and value is not None:
            value = component_references(value, document_id=p.get('document_id'), project_id=p.get('project_id'))
        return value

    async def api_reads(self, p, calls):
        """Batch independent geometry reads; preserve order and fail on incomplete data."""
        if any(path not in READ_PATHS for path, _ in calls):
            raise ValueError('Only independent geometry reads can be batched')
        peer = self.service.extensions.get(p['session'], {})
        if not supports_reads(peer):
            return [await self.api(p, path, args) for path, args in calls]
        values = []
        for start in range(0, len(calls), BATCH_LIMIT):
            if p.get('_job_id'):
                self.service.jobs.checkpoint(p['_job_id'])
            chunk = calls[start:start + BATCH_LIMIT]
            response = await self.service.call(p['session'], 'api.read_batch', {
                'document_id': p['document_id'], 'calls': [{'path': path, 'args': args} for path, args in chunk],
            })
            results = response.get('results') if isinstance(response, dict) else None
            if not isinstance(results, list) or len(results) != len(chunk):
                raise RuntimeError('Host returned an incomplete geometry batch')
            for (path, _), row in zip(chunk, results, strict=True):
                if not isinstance(row, dict) or row.get('ok') is not True or 'result' not in row:
                    raise RuntimeError(f'Geometry read {path} failed: {row.get("error") if isinstance(row, dict) else row}')
                values.append(row['result'])
        return values

    async def check_target(self, p):
        if not p.get('project_id') or not p.get('document_id'):
            raise ValueError('Writes require explicit project_id and document_id')
        doc = await self.api(p, 'dmt_SelectControl.getCurrentDocumentInfo')
        if not doc or doc.get('uuid') != p['document_id'] or doc.get('parentProjectUuid') != p['project_id']:
            raise ValueError('Active document/project differs from the requested write target')
        return doc

    async def capture(self, p):
        source = await self.api(p, 'sys_FileManager.getDocumentSource')
        if not isinstance(source, str) or not source:
            raise ValueError('EDA returned no document source')
        doc = dict(self.service.extensions[p['session']].get('document') or {})
        if (doc.get('id') != p['document_id']
                or p.get('project_id') and doc.get('project_id') != p['project_id']):
            info = await self.check_target(p)
            doc = {'id': info.get('uuid'), 'project_id': info.get('parentProjectUuid'),
                   'tab_id': info.get('tabId'), 'type': info.get('documentType')}
        snapshot = parse_source(source, doc, p.get('kind', 'sch'))
        heads = snapshot.get('dochead', [])
        if heads and heads[0].get('properties', {}).get('uuid') != p['document_id']:
            raise ValueError('Source identity differs from the requested document')
        snapshot['fingerprint'] = content_fingerprint(snapshot)
        return snapshot

    async def netlist(self, p):
        kind = p.get('kind', 'sch')
        if kind not in ['sch', 'pcb']:
            raise ValueError('kind must be sch or pcb')
        if kind == 'sch':
            from .schematic_netlist import guarded_schematic_netlist
            data, _ = await guarded_schematic_netlist(self, p)
            return data
        return decode_netlist(await self.api(p, 'pcb_ManufactureData.getNetlistFile'))

    async def semantic_snapshot(self, p, *, netlist_reader=None, layer_audit=None):
        snapshot = await self.capture(p)
        if p.get('semantic'):
            kind = p.get('kind', 'sch')
            components = plain(await self.api(p, f'{kind}_PrimitiveComponent.getAll'))
            if layer_audit is not None:
                from .schematic_reopen import component_digest
                initial_digest = component_digest(components)
            snapshot['components_runtime'] = components
            snapshot['devices'] = [c for c in components if c.get('ComponentType') == 'part' or (kind == 'pcb' and c.get('Designator'))]
            snapshot['coordinate_system'] = 'EDA API coordinates; raw source coordinates remain in records'
            try:
                netlist = await (netlist_reader or self.netlist)(p)
                snapshot['project_netlist'] = netlist
                excluded = (layer_audit or {}).get('omitted_non_pcb', {})
                for component in snapshot['devices']:
                    net = netlist['components'].get(component.get('UniqueId'))
                    omission = excluded.get(component.get('UniqueId'))
                    if net and net.get('props', {}).get('Designator') == component.get('Designator'):
                        component['net_pins'] = net['pinInfoMap']
                    elif (net is None and omission and component.get('AddIntoPcb') is False
                          and omission.get('excluded_from_pcb') is True
                          and omission.get('document_id') == snapshot['document']['id']
                          and omission.get('primitive_id') == component['PrimitiveId']
                          and omission.get('designator') == component.get('Designator')):
                        component['netlist_excluded_from_pcb'] = True
                    else:
                        snapshot['warnings'].append(f'Netlist mapping unavailable for {component.get("Designator") or component.get("PrimitiveId")}')
            except (RuntimeError, ValueError, KeyError) as error:
                snapshot['warnings'].append(f'Netlist: {error}')
            if p.get('include_pins'):
                devices = snapshot.get('devices', [])
                measurements = await self.api_reads(p, [call for c in devices for call in (
                    (f'{kind}_PrimitiveComponent.getAllPinsByPrimitiveId', [c['PrimitiveId']]),
                    (f'{kind}_Primitive.getPrimitivesBBox', [[c['PrimitiveId']]]))])
                for index, component in enumerate(devices):
                    component['pins'] = plain(measurements[index * 2])
                    component['bbox'] = plain(measurements[index * 2 + 1])
            after = await self.capture(p)
            if after['fingerprint'] != snapshot['fingerprint']:
                defaults = (layer_audit or {}).get('verified_layer_defaults')
                if (not defaults or 'project_netlist' not in snapshot
                        or defaults['before_fingerprint'] != snapshot['fingerprint']
                        or defaults['after_fingerprint'] != after['fingerprint']
                        or defaults['component_digest'] != initial_digest or after['document'] != snapshot['document']):
                    raise ValueError('Document changed during semantic capture. Inspect the source changes before continuing.')
                for field in ('components_runtime', 'devices', 'coordinate_system', 'project_netlist'):
                    after[field] = snapshot[field]
                after['warnings'] = list(dict.fromkeys(snapshot['warnings'] + after['warnings']))
                snapshot = after
        return snapshot

    async def document_text_patch(self, p):
        from .text_patch import apply_text_patch
        return await apply_text_patch(self, p)

    async def ui_recover_progress(self, p):
        from .progress_recovery import recover_progress
        return await recover_progress(self, p)

    async def dispatch(self, operation, p):
        if operation == 'visual.image':
            return await self.visual_image(p, standalone=True)
        if operation == 'component.inspect_instance':
            return await self.component_inspect_instance(p)
        if operation == 'component.search_more':
            return await self.component_search_more(p)
        method = getattr(self, operation.replace('.', '_'), None)
        if method is None or operation not in DISPATCHED_WORKFLOW_OPERATIONS:
            raise ValueError(f'Unknown workflow {operation}')
        if operation in READ_WORKFLOW_OPERATIONS:
            return await method(p)
        key = ('project', p.get('project_id'))
        async with self.service.mutation_locks.setdefault(key, asyncio.Lock()):
            return await method(p)
