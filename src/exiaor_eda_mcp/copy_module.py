"""Execute reviewed module steps only inside a freshly created private CLI renderer."""
import asyncio

from . import copy_electrical as electrical, copy_steps, project_edit_session as jobs
from .jlc_hidden import checkpoint
from .project_edit_session import CopyError
from .store import fingerprint


class ModuleEditor:
    def __init__(self, service, client, target, base, authorized, deadline, index, exports=None):
        self.exports = exports
        self.index = index
        self.service, self.client, self.target = service, client, target
        self.w = service.workflows
        self.base, self.authorized, self.deadline = base, authorized, deadline

    def is_set(self):
        return not self.authorized()

    def check(self):
        checkpoint(None, self.deadline)
        if not self.authorized():
            raise PermissionError('Copy edit cancelled or authorization withdrawn')

    async def job(self, op, **kw):
        self.phase = op
        self.check()
        return await jobs._job(self.service, self.client, op, dict(**self.target, **kw))

    async def rpc(self, op, **kw):
        self.phase = op
        self.check()
        return await self.service.dispatch(op, dict(**self.target, **kw, _client=self.client))

    async def sample(self):
        inv = (await self.job('schematic.wire_inventory'))['result']
        parts = await self.w.api(self.target, 'sch_PrimitiveComponent.getAll')
        self.components = {p['Designator']: p['PrimitiveId'] for p in parts if p['ComponentType'] == 'part'}
        self.pins = {electrical.endpoint(dict(ref=t['designator'], pin=t['pin_number'])): (key, t)
                     for key, t in inv['terminals'].items() if t['component_type'] == 'part'}
        if any(c.get('AddIntoPcb') is False for c in parts if c['ComponentType'] == 'part'):
            self.external_export = True
        self.current = inv['fingerprint']
        return electrical.graph(inv, parts)

    async def stable(self):
        self.check()
        if (await self.w.capture(self.target))['fingerprint'] != self.current:
            raise CopyError('Module source changed between measurements')

    async def nets(self, *, initial=False):
        self.check()
        # The V4 getter can Save All. Only call inside the disposable project.
        from . import project_edit, project_net_diff
        report = project_edit._inspect(self.index)
        if len(report['pages']) > 1 or getattr(self, 'external_export', False):
            # Keep extra tabs out of the editor's save scope. The independent exporter
            # checks actual PCB membership and all pages of each schematic.
            if self.exports is None:
                version, groups = await asyncio.to_thread(project_net_diff._snapshot, self.index, report,
                                                          self, self.deadline)
            else:
                version, groups = await asyncio.to_thread(self.exports.snapshot, self.index, report, self,
                                                          self.deadline, self.base['eda_version'], initial)
            if (version != self.base['eda_version']
                    or project_edit._inspect(self.index)['fingerprint'] != report['fingerprint']):
                raise CopyError('Native window or project changed during independent netlist export')
            result = groups[self.base['schematic_id']]['pins']
        else:
            result = electrical.netlist(await self.w.netlist(self.target))
        await self.stable()
        return result

    def terminal(self, pin):
        pair = self.pins.get(electrical.endpoint(pin))
        if pair is None:
            raise CopyError('No exact component and pin in the current module')
        return pair

    async def save(self, edited, **receipt):
        return await self.job('schematic.save_reopen_verify', expected_fingerprint=edited,
                              exclusive_editor_control=True, verification='folder', **receipt)

    async def place(self, step):
        status = await self.job('component.place', components=step['components'], strategy='fixed')
        r = status['result']
        if r['state'] not in ('completed', 'needs_layout') or len(r['created']) != len(step['components']):
            raise CopyError('Placement incomplete. Check the official device/library pair and unique references')
        self.layout = r['state'] == 'needs_layout'
        return await self.save(r['after_fingerprint'], placement_job_id=status['id'])

    async def replace(self, step):
        pid = self.components.get(step['ref'])
        if not pid:
            raise CopyError('Replacement requires an existing annotated component')
        params = {k:v for k,v in step.items() if k not in ('operation','ref')}
        plan = (await self.job('schematic.component_replace.plan', primitive_id=pid, **params))['result']
        if plan.get('state') != 'planned' or plan['fingerprint'] != self.current:
            raise CopyError('Replacement preflight failed. Check the footprint and numbered pin functions')
        status = await self.job('schematic.component_replace.apply', plan_id=plan['plan_id'])
        result = status['result']
        if result['state'] != 'replaced' or result.get('connectivity_verified') is not True:
            raise CopyError('No verified replacement. Check pin identity and attachment geometry')
        return await self.save(result['after_fingerprint'], replacement_job_id=status['id'])

    async def connect(self, step):
        changes = []
        for item in step['connections']:
            (a, start), (b, end) = map(self.terminal, item['ends'])
            path = [start['point'], *item.get('via', []), end['point']]
            change = dict(action='connect', net=item['net'], terminal_ids=[a,b], points=path)
            if 'label' in item:
                change['label'] = item['label']
            changes.append(change)
        plan = (await self.job('schematic.wire_plan', changes=changes, expected_fingerprint=self.current,
                               verification='folder'))['result']
        if plan.get('state') != 'planned' or plan.get('sibling_ids') != []:
            raise CopyError('Wire plan did not cover exactly the active module')
        return await self.job('schematic.wire_apply', plan_id=plan['plan_id'], allow_connectivity_change=True,
                              exclusive_editor_control=True)

    async def markers(self, step):
        items = []
        for entry in step['placements']:
            item = dict(entry)
            if 'terminal' in item:
                _, pin = self.terminal(item.pop('terminal'))
                item.update(component_id=pin['component_id'], pin_number=pin['pin_number'])
            else:
                item['x'], item['y'] = item.pop('point')
            items.append(item)
        result = await self.rpc('netlabel.place', placements=items, network_expression='preserve',
                                expected_fingerprint=self.current, arrange=True)
        if (result.get('state') not in ('completed', 'needs_layout')
                or result['network_expression_audit'].get('passed') is not True):
            raise CopyError('Marker or lead placement failed. Use a free pin or an existing vertex of the named wire')
        self.layout = result['state'] == 'needs_layout'
        return await self.save(result['after_fingerprint'])

    async def no_connect(self, step):
        _, pin = self.terminal(step['terminal'])
        result = await self.rpc('component.pin_no_connect', primitive_id=pin['component_id'],
                                pin_number=pin['pin_number'], enabled=step['enabled'])
        if result.get('state') != 'updated' or result.get('changed') is not True:
            raise CopyError('NC change did not complete or pin already has the requested state')
        return await self.save((await self.w.capture(self.target))['fingerprint'])

    async def presentation(self, step):
        from .schematic_annotations import _view
        from .schematic_graphics import TYPES
        from .schematic_graphics_job import _expected
        from .text_patch import source_records
        snapshot = await self.w.capture(self.target)
        if snapshot['fingerprint'] != self.current:
            raise CopyError('Presentation changed after native readback')
        kinds = {record:name for name,(record,_) in TYPES.items()}
        visual = []
        for row in source_records(snapshot['source']):
            kind, key = row['key']
            props = row['properties']
            if kind in kinds and step['operation'] == 'graphics':
                visual.append([kind, _expected(kinds[kind], props)])
            elif kind == 'ATTR' and props.get('key') in ('Designator','Name','NET') and props.get('value'):
                visual.append([props['key'], _view(props)])
        return fingerprint(sorted(visual, key=fingerprint))

    async def execute(self, request):
        actions = dict(place=self.place, replace=self.replace, markers=self.markers,
                       connect=self.connect, no_connect=self.no_connect)
        initial = before = await self.sample()
        prior = await self.nets(initial=True)
        steps, receipts = [], []
        for i, step in enumerate(copy_steps.steps(request), 1):
            op = step['operation']
            self.layout = False
            self.phase = 'preflight'
            location = f"Step {i} ({op}) page={fingerprint(self.target['document_id'])[:12]}"
            try:
                await self.stable()
                if op == 'no_connect' and electrical.endpoint(step['terminal']) in before['contacts']:
                    raise CopyError('Cannot mark a wired pin as unconnected')
                extra = {}
                if op in jobs.OPERATIONS:
                    report, status = await jobs.fixed(self.service, self.client, self.target, step, self.base,
                                                      self.authorized, self.deadline, simulate=True)
                    if report['plan']['fingerprint'] != self.current:
                        raise CopyError('Step preflight did not match the measured input')
                    if report['plan'].get('connectivity_change') and not copy_steps.changes_connections(step):
                        raise CopyError('Unexpected connectivity change in a non-electrical step')
                    extra['display_differences'] = len(report['plan'].get('net_visibility_differences', []))
                else:
                    status = await actions[op](step)
                self.phase = 'reopen_receipt'
                proof = jobs.verified(status, self.target['document_id'], self.base['schematic_id'])
                required = {'place':'placement_receipt_verified', 'replace':'replacement_on_disk_verified',
                            'connect':'terminal_contacts_verified'}.get(op)
                if required and proof.get(required) is not True:
                    raise CopyError('The host did not confirm the operation-specific receipt')
                after = await self.sample()
                self.phase = 'verify_inventory'
                if self.current != proof['fingerprint']:
                    raise CopyError('Native inventory differs from the verified reopen result')
                if op in jobs.OPERATIONS:
                    # The shared native jobs prove exact object/owner changes and terminal geometry.
                    # Also bind observable appearance and contact state across preview and execution.
                    if op == 'graphics' and before != after:
                        raise CopyError('Graphic changes affected components or contacts')
                    if op == 'transform' and before['contacts'] != after['contacts']:
                        raise CopyError('Transform changed terminal contacts')
                    if op == 'wire' and proof.get('terminal_contacts_verified') is not True:
                        raise CopyError('No terminal evidence after wire editing')
                    if op == 'remove' and sorted(proof.get('removed_ids', [])) != sorted(step['primitive_ids']):
                        raise CopyError('Removed component IDs differ from the approved set')
                    extra['presentation_digest'] = await self.presentation(step)
                else:
                    self.phase = 'verify_electrical'
                    electrical.check_step(step, before, after)
            except CopyError as exc:
                raise CopyError(f'{location} phase={self.phase}: {exc}') from None
            except ValueError as exc:
                from .jlc_cli import JlcCliError
                if isinstance(exc, JlcCliError):
                    raise
                raise CopyError(f'{location} phase={self.phase}: native check failed. No copy published') from None
            steps.append(dict(operation=op, result_digest=fingerprint(after), needs_layout=self.layout, **extra))
            receipts.append(dict(operation=op, readback=proof))
            before = after
        current = await self.nets()
        # A manufacturing export can save. Recheck native and disk-backed terminals after it.
        if await self.sample() != after or self.current != proof['fingerprint']:
            raise CopyError('Netlist export changed the last verified result')
        diff = electrical.compare(initial, after, prior, current)
        self.check()
        plan = dict(state='planned', verification='folder', steps=steps, request=request,
                    connectivity_change=copy_steps.changes_connections(request), electrical=diff,
                    before=initial, after=after, target_fingerprint=fingerprint(after))
        return plan, receipts


async def run(editor, request, token, allow_connectivity):
    # Native instance IDs are freshly generated on every dry run. Bind the input before
    # any step and the measured semantic outcome before publishing to a caller path.
    signature = fingerprint(dict(schema='exiaor.module.v1', source=editor.base, request=request,
                                 adapter=editor.service.cli_host.adapter_sha256))[:32]
    if token is not None:
        if token[:32] != signature:
            raise CopyError('Module review token mismatch. Recheck the input, source and editor build')
        if copy_steps.changes_connections(request) and not allow_connectivity:
            raise CopyError('Explicit connectivity approval is required to publish this module')
    plan, receipts = await editor.execute(request)
    reviewed = signature + fingerprint(plan)[:32]
    result = dict(state='planned', review_token=reviewed, plan=plan,
                  layout_review_required=any(step['needs_layout'] for step in plan['steps']))
    if token is None:
        return dict(**result, step_receipts=receipts)
    if token != reviewed:
        raise CopyError('Module readback differs from the reviewed result. No output published')
    return {**result, 'state':'verified', 'acceptance':'verified_persistence',
            'readback':receipts[-1]['readback'], 'step_receipts':receipts}
