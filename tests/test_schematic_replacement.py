from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.document_source import parse_source
from exiaor_eda_mcp.replacement_topology import contact_signature, source_wires
from exiaor_eda_mcp.schematic_replacement import replacement_apply, replacement_plan
from exiaor_eda_mcp.store import Store, fingerprint


DOC = {'project_id': 'test-project', 'id': 'test-page', 'type': 1}
PARAMS = {'session': 'test-host', 'project_id': DOC['project_id'], 'document_id': DOC['id']}
RESISTOR = {'primitive_id': 'r-original', 'library_uuid': 'system', 'device_uuid': 'target-r'}
CAPACITOR = {'primitive_id': 'c-original', 'library_uuid': 'system', 'device_uuid': 'target-c'}


def ref(uuid, name=''):
    return {'uuid': uuid, 'name': name, 'libraryUuid': 'system'}


class ReplacementFixture:
    def __init__(self, directory):
        self.store = Store(directory)
        self.service = SimpleNamespace(call=self.call)
        self.supports_apply = True
        self.supports_stage = True
        self.supports_nc = True
        self.rejected_parts = set()
        self.mutate_rejection = False
        self.change_wire = False
        self.change_no_connect = False
        self.drop_original_nc = False
        self.nc = {}
        self.change_footprint = False
        self.change_net_visibility = False
        self.native_wire_default = False
        self.removal_attribute_updates = {}
        self.mismatch = False
        self.extra_source_pins = []
        self.change_point_ticket = False
        self.change_point_payload = False
        self.canvas_states = []
        self.calls = []
        self.backups = []
        self.parts = {}
        self.records = {}
        self.add_part('r-original', 'R1', 120, False, True)

    def add_part(self, primitive, designator, x, bom, pcb):
        self.parts[primitive] = {
            'PrimitiveId': primitive, 'ComponentType': 'part', 'Component': ref('original-part', 'Old'),
            'Symbol': ref('source-symbol'), 'Footprint': ref('old-footprint'), 'Designator': designator,
            'UniqueId': 'unique-' + designator, 'X': x, 'Y': 210, 'Rotation': 0, 'Mirror': False,
            'AddIntoBom': bom, 'AddIntoPcb': pcb, 'SubPartName': 'Old.1',
        }
        for n, side in [('1', -1), ('2', 1)]:
            uid = designator + '-' + n
            self.records['WIRE', uid] = {}
            self.records['LINE', uid + '-line'] = {'lineGroup': uid,
                'startX': x + side*20, 'startY': -210, 'endX': x + side*60, 'endY': -210}
            self.records['ATTR', uid + '-net'] = {'parentId': uid, 'key': 'NET', 'value': uid, 'valueVisible': False,'zIndex':3}

    async def check_target(self, p):
        assert (p['project_id'], p['document_id']) == (DOC['project_id'], DOC['id'])

    async def capture(self, p):
        await self.check_target(p)
        rows = [{'type': 'COMPONENT', 'id': pid, 'properties': deepcopy(c)} for pid, c in self.parts.items()]
        rows.extend({'type': kind, 'id': identity, 'properties': deepcopy(props)}
                    for (kind, identity), props in self.records.items())
        source = '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"test-page","client":"volatile","version":1}|\n'
        for row in rows:
            header = {'type': row['type'], 'id': row['id']}
            if row['id'] == 'fixture-point':
                header['ticket'] = 41 + int(self.change_point_ticket and 'r-original' not in self.parts)
                if self.change_point_payload and 'r-original' not in self.parts:
                    row['properties']['strokeWidth'] = 2
            source += json.dumps(header) + '||' + json.dumps(row['properties']) + '|\n'
        snapshot = parse_source(source, DOC, 'sch')
        return {**snapshot, 'fingerprint': fingerprint(rows)}

    def pins(self, primitive):
        part = self.parts[primitive]
        source = part['Symbol']['uuid'] == 'source-symbol'
        pitch = 15 if self.mismatch and not source else 20
        offsets = [('1', -pitch), ('2', pitch)]
        if source:
            offsets.extend((number, 40 + 20 * i) for i, number in enumerate(self.extra_source_pins))
        return [{'PrimitiveId': f'{primitive}-{number}', 'PinNumber':number, 'X':part['X'] + offset, 'Y':part['Y'],
                 'NoConnected': self.nc.get(primitive, {}).get(number, False)
                 or self.change_no_connect and not source and number == '2'}
                for number, offset in offsets]

    def set_nc(self, primitive, number):
        row = next(pin for pin in self.pins(primitive) if pin['PinNumber'] == number)
        self.nc.setdefault(primitive, {})[number] = True
        self.records['ATTR', row['PrimitiveId'] + '-nc'] = {'parentId': row['PrimitiveId'], 'key': 'NO_CONNECT',
                                                          'x': row['X'], 'y': -row['Y'], 'value': 'yes'}

    def remove_nc(self, primitive):
        for number in self.nc.pop(primitive, {}):
            del self.records['ATTR', f'{primitive}-{number}-nc']

    async def native_measurements(self, p, snapshot, *, include_boxes=True):
        assert include_boxes is False
        return {**snapshot, 'all_component_pins': {pid: self.pins(pid) for pid in self.parts}}

    async def schematic_native(self, p, mode):
        assert mode == 'canvas'
        return {'canvas': {'state': self.canvas_states.pop(0) if self.canvas_states else 'ready'}}

    async def api(self, p, path, args):
        if path == 'sch_PrimitiveComponent.get':
            return deepcopy(self.parts.get(args[0]))
        if path == 'sch_PrimitiveComponent.getAllPinsByPrimitiveId':
            return self.pins(args[0])
        if path == 'lib_Device.get':
            uuid = args[0]
            family = uuid[-1].upper()
            name = 'Replacement' + family
            assert args[1] == 'system' and family in 'RCD'
            return {**ref(uuid, name), 'subPartNames': [name + '.1'],
                    'association': {'symbol': ref('target-symbol'), 'footprint': ref('target-footprint')},
                    'property': {'manufacturerId': 'test-mpn-' + family, 'supplierId': 'TEST-' + family,
                                 'designator': family + '?'}}
        if path == 'lib_Symbol.getGeometry':
            old = args[0] == 'source-symbol'
            pitch = 15 if self.mismatch and not old else 20
            offsets = [('1', -pitch), ('2', pitch)]
            if old:
                offsets.extend((number, 40 + 20 * i) for i, number in enumerate(self.extra_source_pins))
            return {'uuid': args[0], 'pins': [{'pinNumber': num, 'x': x, 'y': 0, 'rotation': 180 if x < 0 else 0}
                                               for num, x in offsets]}
        if path == 'lib_Footprint.get':
            return ref(args[0], 'target-pad')
        if path == 'lib_Footprint.getGeometry':
            width = 80 if self.change_footprint and args[0] == 'cached-target-footprint' else 50
            return {'uuid': args[0], 'pads': [{'padNumber': str(i), 'x': 10 * i, 'y': 0, 'width': width} for i in (1, 2)]}
        raise AssertionError(path)

    def transfer_device(self, incoming, old):
        name = 'Replacement' + old['Designator'][0]
        return {**old, 'PrimitiveId': incoming, 'Component':ref('cached-target-device', name),
                'Symbol':ref('cached-target-symbol'), 'Footprint':ref('cached-target-footprint', 'target-pad'),
                'SubPartName': name + '.1', 'ManufacturerId':'test-mpn-' + old['Designator'][0],
                'SupplierId':'TEST-' + old['Designator'][0]}

    async def call(self, session, action, parameters):
        assert session == PARAMS['session']
        if action == 'api.capabilities':
            return {'scoped_component_replacement': self.supports_apply, 'scoped_component_replacement_stage': self.supports_stage,
                    'scoped_component_replacement_nc': self.supports_nc,
                    'scoped_component_replacement_tails': True}
        body = (await self.capture(PARAMS))['source'].partition('\n')[2]
        assert parameters['source_body_sha256'] == sha256(body.encode()).hexdigest()
        assert parameters['source_head'] == {'header': {'type': 'DOCHEAD'}, 'properties': {'docType': 'SCH_PAGE', 'uuid': 'test-page'}}
        self.calls.append((action, deepcopy(parameters)))
        if action == 'schematic.component.replace':
            original = parameters['primitive_id']
            if original in self.rejected_parts:
                if self.mutate_rejection:
                    self.records['ATTR','R1-1-net']['value'] = 'OTHER'
                return {'ok': False, 'error': {'code': 'REPLACE_REJECTED'}}
            new = original + '-replacement'
            old = self.parts.pop(original)
            assert parameters['unique_id'] == old['UniqueId']
            self.parts[new] = self.transfer_device(new, old)
            if not self.drop_original_nc:
                for number in self.nc.get(original, {}):
                    self.set_nc(new, number)
            self.remove_nc(original)
            if self.change_wire:
                self.records['ATTR',old['Designator'] + '-1-net']['value'] = 'UNEXPECTED'
            return {'ok': True, 'value': {'primitiveId': new, 'designator': old['Designator']}}
        if action == 'schematic.component.replace_stage':
            phase, original = parameters['phase'], parameters['primitive_id']
            if phase == 'add':
                staged = original + '-draft'
                ref_name = self.parts[original]['Designator'][0] + '900'
                self.parts[staged] = {**self.transfer_device(staged, self.parts[original]),
                                      'Designator': ref_name, 'UniqueId':'draft', 'AddIntoBom':True, 'AddIntoPcb':True}
                return {'ok': True, 'value': {'primitiveId': staged, 'designator': ref_name}}
            staged = parameters['stage_id']
            if phase == 'remove_original':
                del self.parts[original]
                self.remove_nc(original)
                for identity, changes in self.removal_attribute_updates.items():
                    self.records['ATTR', identity].update(changes)
                return {'ok': True, 'value': {'primitiveId': original, 'removedWires': 0}}
            assert phase == 'transfer'
            self.parts[staged].update(Designator=parameters['designator'], UniqueId=parameters['unique_id'],
                                      AddIntoBom=parameters['add_into_bom'], AddIntoPcb=parameters['add_into_pcb'])
            return {'ok': True, 'value': {'primitiveId': staged, 'designator': parameters['designator']}}
        if action == 'pin.no_connect':
            primitive, number = parameters['component_id'], parameters['pin_number']
            row = next(pin for pin in self.pins(primitive) if pin['PinNumber'] == number)
            assert row['PrimitiveId'] == parameters['expected_pin_id'] and row['NoConnected'] is parameters['previous'] is False
            assert (row['X'],row['Y']) == (parameters['x'],parameters['y']) and parameters['value'] is True
            self.set_nc(primitive, number)
            return next(pin for pin in self.pins(primitive) if pin['PinNumber'] == number)
        assert action == 'schematic.component.replace_tails'
        for edit in parameters['wire_updates']:
            original_id = edit['wire_id'] + '-line'
            old = self.records.pop(('LINE', original_id))
            (x1,y1,x2,y2), = edit['after']
            self.records['LINE', original_id + '-new'] = {**old, 'startX':x1, 'startY':-y1, 'endX':x2, 'endY':-y2}
            if self.change_net_visibility:
                self.records['ATTR', edit['wire_id']+'-net']['valueVisible'] = True
            if self.native_wire_default:
                group = edit['wire_id']
                self.records['ATTR', group+'-relevance'] = {
                    **dict.fromkeys(('x','y','rotation','color','fontFamily','fontSize','fontWeight','italic','underline',
                                     'align','keyVisible','valueVisible','fillColor')),
                    'parentId':group,'key':'Relevance','value':'[]','zIndex':3}
                self.records['ATTR', group+'-net']['zIndex'] = 4
        return {'ok': True}

    async def netlist(self, p):
        raise AssertionError('A clean PCB editor would block the native Save All path')

    async def backup(self, p):
        snapshot = await self.capture(p)
        key = self.store.save('document-backup', snapshot)
        self.backups.append(key)
        return {'backup_id': key, 'fingerprint': snapshot['fingerprint']}


@pytest.fixture
def host(tmp_path):
    fixture = ReplacementFixture(tmp_path)
    yield fixture
    fixture.store.db.close()


async def plan_single(host):
    return await replacement_plan(host, {**PARAMS, **RESISTOR})


async def apply(host, plan):
    return await replacement_apply(host, {**PARAMS, 'plan_id': plan['plan_id']})


async def test_number_change_rejected_before_backup_or_write(host):
    host.extra_source_pins = ['3', '4']
    result = await plan_single(host)
    assert result['state'] == 'blocked' and (result['source_pin_count'], result['target_pin_count']) == (4, 2)
    assert not host.calls and not host.backups


async def test_compatible_replacement_requires_guarded_runtime(host):
    plan = await plan_single(host)
    host.supports_apply = False
    with pytest.raises(ValueError, match='guarded native replacement'):
        await apply(host, plan)
    assert not host.calls and not host.backups


async def test_same_anchor_replacement_preserves_identity_without_save_all(host):
    plan = await plan_single(host)
    result = await apply(host, plan)
    assert result['state'] == 'replaced' and result['connectivity_verified'] and not result['save_all_used']
    assert result['primitive_id'] == 'r-original-replacement' and result['pin_count'] == 2
    assert result['footprint']['name'] == 'target-pad' and not result['exact_footprint_ref']
    assert (result['unique_id'], result['add_into_bom'], result['add_into_pcb']) == ('unique-R1', False, True)
    assert host.store.get(result['backup_id'])['component'][0]['id'] == 'r-original'
    assert len(host.calls) == len(host.backups) == 1
    assert await apply(host, plan) == result and len(host.calls) == 1


@pytest.mark.parametrize(('states','result_state'), [
    (['timeout','ready'], 'replaced'),
    (['timeout','timeout'], 'needs_review'),
    (['unavailable'], 'needs_review'),
])
async def test_confirmed_replace_rechecks_only_canvas_timeout_and_keeps_original_receipt(host, states, result_state):
    plan = await plan_single(host)
    host.canvas_states = list(states)
    result = await apply(host, plan)
    assert result['state'] == result_state
    assert result['current_state_verified'] is (result_state == 'replaced')
    assert [check['state'] for check in result['steps'][0]['canvas_checks']] == states
    assert result['steps'][0]['response']['ok'] and not host.canvas_states
    assert await apply(host, plan) == result
    assert [action for action, _ in host.calls] == ['schematic.component.replace']


def mark_unwired_pin(host, number):
    wire = 'R1-' + number
    for kind, identity in [('WIRE', wire), ('LINE', wire + '-line'), ('ATTR', wire + '-net')]:
        del host.records[kind, identity]
    host.set_nc('r-original', number)


async def test_native_replacement_restores_only_original_nc_pins_without_replay(host):
    mark_unwired_pin(host, '1')
    mark_unwired_pin(host, '2')
    host.add_part('c-original', 'C2', 450, True, False)
    host.drop_original_nc = True
    plan = await plan_single(host)
    assert plan['nc_pins'] == ['1', '2']
    result = await apply(host, plan)
    assert result['state'] == 'replaced' and result['restored_nc_pins'] == ['1', '2']
    assert result['no_connects'] == {'1': True, '2': True}
    assert [action for action, _ in host.calls] == ['schematic.component.replace', 'pin.no_connect', 'pin.no_connect']
    assert all(host.records['ATTR', f"r-original-replacement-{n}-nc"]['value'] == 'yes' for n in ('1','2'))
    assert await apply(host, plan) == result and len(host.calls) == 3


async def test_existing_nc_requires_native_guard_and_isolated_terminal(host):
    host.set_nc('r-original', '1')
    blocked = await plan_single(host)
    assert blocked['state'] == 'blocked' and 'must be isolated' in blocked['reason']
    for key in [('WIRE','R1-1'),('LINE','R1-1-line'),('ATTR','R1-1-net')]:
        del host.records[key]
    plan = await plan_single(host)
    host.supports_nc = False
    with pytest.raises(ValueError, match='guarded NC preservation'):
        await apply(host, plan)
    assert not host.calls and not host.backups


async def test_reviewed_diode_can_stage_only_with_matching_pin_anchors(host):
    host.parts['r-original']['Designator'] = 'D7'
    host.rejected_parts.add('r-original')
    selection = {**RESISTOR, 'device_uuid': 'target-d', 'allow_staged_same_anchor': True}
    host.mismatch = True
    result = await replacement_plan(host, {**PARAMS, **selection})
    assert result['state'] == 'blocked' and 'every numbered pin anchor' in result['reason']
    assert not host.calls
    host.mismatch = False
    plan = await replacement_plan(host, {**PARAMS, **selection})
    assert plan['allow_staged_same_anchor'] is True
    applied = await apply(host, plan)
    assert applied['state'] == 'replaced' and applied['method'] == 'staged_same_anchor_replacement'
    assert applied['designator'] == 'D7' and not applied['line_edits']
    assert [fields.get('phase') for _, fields in host.calls] == [None,'add','remove_original','transfer']


@pytest.mark.parametrize('change', [None, 'ticket', 'payload'])
async def test_same_anchor_preserves_raw_point_wires_and_both_excluded_flags(host, change):
    host.add_part('other', 'R2', 420, True, True)
    host.parts['r-original'].update(Designator='D7', AddIntoBom=False, AddIntoPcb=False)
    host.rejected_parts.add('r-original')
    host.change_point_ticket = change == 'ticket'
    host.change_point_payload = change == 'payload'
    host.records['WIRE', 'other-point-group'] = {}
    host.records['LINE', 'fixture-point'] = {'lineGroup': 'other-point-group',
                                            'startX': 400, 'endX': 400, 'startY': -210, 'endY': -210}
    before = await host.capture(PARAMS)
    associations, _ = contact_signature(source_wires(before), {('other', '1'): ((400, 210), False)})
    assert associations == [(('other', '1'), ['R2-1', 'other-point-group'], False)]
    plan = await replacement_plan(host, {**PARAMS, **RESISTOR, 'device_uuid': 'target-d', 'allow_staged_same_anchor': True})
    result = await apply(host, plan)
    if change == 'payload':
        assert result['state'] == 'needs_review' and 'outside the old instance' in result['error']
        assert not any(fields.get('phase') == 'transfer' for _, fields in host.calls)
    else:
        assert result['state'] == 'replaced' and result['line_edits'] == []
        assert result['add_into_bom'] is False and result['add_into_pcb'] is False
        after = await host.capture(PARAMS)
        original_payload = before['source'].split('fixture-point')[1].split('\n')[0].split('||', 1)[1]
        current_payload = after['source'].split('fixture-point')[1].split('\n')[0].split('||', 1)[1]
        assert original_payload == current_payload


async def test_tail_edit_refused_before_write_when_its_wire_group_contains_a_point(host):
    host.mismatch = True
    host.records['LINE', 'fixture-point'] = {'lineGroup': 'R1-1', 'startX': 63, 'endX': 63, 'startY': -210, 'endY': -210}
    result = await plan_single(host)
    assert result['state'] == 'blocked' and 'wire group containing a zero-length record' in result['reason']
    assert not host.calls and not host.backups


@pytest.mark.parametrize(('change', 'message'), [
    ('change_wire', 'wiring records'), ('change_no_connect', 'unexpected NC'),
    ('change_footprint', 'footprint or absolute pin anchors'),
])
async def test_unexpected_readback_is_journaled_and_never_replayed(host, change, message):
    plan = await plan_single(host)
    setattr(host, change, True)
    result = await apply(host, plan)
    assert result['state'] == 'needs_review' and message in result['error']
    assert result['backup_id'] and len(host.calls) == 1
    assert await apply(host, plan) == result and len(host.calls) == 1


async def test_native_rejection_without_staged_runtime_is_zero_write(host):
    plan = await plan_single(host)
    host.supports_stage = False
    host.rejected_parts.add('r-original')
    result = await apply(host, plan)
    assert result['state'] == 'blocked' and len(host.calls) == 1
    assert (await host.capture(PARAMS))['fingerprint'] == plan['fingerprint']


async def test_rejected_native_call_with_changed_source_cannot_stage(host):
    plan = await plan_single(host)
    host.rejected_parts.add('r-original')
    host.mutate_rejection = True
    result = await apply(host, plan)
    assert result['state'] == 'needs_review' and 'rejection changed' in result['error']
    assert len(host.calls) == 1 and 'r-original' in host.parts


async def test_stale_page_rejects_replacement_without_native_write(host):
    plan = await plan_single(host)
    host.records['ATTR','R1-1-net']['value'] = 'EDITED'
    with pytest.raises(ValueError, match='stale'):
        await apply(host, plan)
    assert not host.calls and not host.backups


async def test_variant_reconnects_two_short_tails_after_staged_passive_replacement(host):
    host.mismatch = True
    host.rejected_parts.add('r-original')
    host.removal_attribute_updates = {'R1-1-net': {'zIndex': 4}, 'R1-2-net': {'zIndex': 4}}
    plan = await plan_single(host)
    assert len(plan['line_edits']) == 2
    result = await apply(host, plan)
    assert result['state'] == 'replaced' and result['method'] == 'staged_passive_replacement'
    assert result['pin_positions'] == {'1':[105,210], '2':[135,210]}
    assert (result['unique_id'], result['add_into_bom'], result['add_into_pcb']) == ('unique-R1', False, True)
    assert host.records['LINE','R1-1-line-new']['startX'] == 105
    assert host.records['LINE','R1-2-line-new']['startX'] == 135
    assert [fields.get('phase') for _, fields in host.calls] == [None,'add','remove_original','transfer',None]
    assert await apply(host, plan) == result and len(host.calls) == 5


@pytest.mark.parametrize('attribute, changes', [
    ('R1-1-net', {'valueVisible': True, 'zIndex': 4}),
    ('C2-1-net', {'zIndex': 4}),
])
async def test_staged_removal_stops_on_changed_label_or_unplanned_wire(host, attribute, changes):
    host.mismatch = True
    host.rejected_parts.add('r-original')
    host.add_part('c-original', 'C2', 450, True, False)
    host.removal_attribute_updates = {attribute: changes}
    plan = await plan_single(host)
    result = await apply(host, plan)
    assert result['state'] == 'needs_review' and 'outside the old instance' in result['error']
    assert [fields.get('phase') for _, fields in host.calls] == [None, 'add', 'remove_original']


async def test_junction_or_unrelated_terminal_in_sweep_blocks_variant_plan(host):
    host.mismatch = True
    host.records['WIRE','branch'] = {}
    host.records['LINE','branch-line'] = {'lineGroup':'branch','startX':100,'startY':-210,'endX':100,'endY':-190}
    result = await plan_single(host)
    assert result['state'] == 'blocked' and 'one explicit line end' in result['reason']
    assert not host.backups and not host.calls


async def test_reconnected_line_label_visibility_change_is_detected(host):
    host.mismatch = True
    plan = await plan_single(host)
    host.change_net_visibility = True
    result = await apply(host, plan)
    assert result['state'] == 'needs_review' and 'unrelated schematic content' in result['error']
    assert len(host.calls) == 2


async def test_reconnected_line_accepts_measured_hidden_relevance_and_net_reindex(host):
    host.mismatch = host.native_wire_default = True
    plan = await plan_single(host)
    result = await apply(host, plan)
    assert result['state'] == 'replaced'
    assert host.records['ATTR','R1-1-relevance']['valueVisible'] is None
    assert host.records['ATTR','R1-1-net']['valueVisible'] is False


async def test_batch_preserves_resistor_and_capacitor_with_separate_backups(host):
    host.add_part('c-original', 'C2', 450, True, False)
    plan = await replacement_plan(host, {**PARAMS, 'items':[RESISTOR,CAPACITOR]})
    result = await apply(host, plan)
    assert result['state'] == 'replaced' and result['completed_count'] == 2
    assert [(x['designator'], x['add_into_bom'], x['add_into_pcb']) for x in result['items']] == [
        ('R1', False, True), ('C2', True, False)]
    assert result['items'][0]['fingerprint'] == result['items'][1]['before_fingerprint']
    assert len(set(host.backups)) == len(host.calls) == 2
    assert await apply(host, plan) == result and len(host.calls) == 2


async def test_batch_stops_on_native_rejection_without_replaying_completed_item(host):
    host.add_part('c-original', 'C2', 450, True, False)
    plan = await replacement_plan(host, {**PARAMS, 'items':[RESISTOR,CAPACITOR]})
    host.supports_stage = False
    host.rejected_parts.add('c-original')
    result = await apply(host, plan)
    assert result['state'] == 'partial' and result['completed_count'] == 1
    assert result['items'][0]['connectivity_verified'] and result['items'][1]['state'] == 'blocked'
    assert 'c-original' in host.parts and len(host.calls) == 2
    assert await apply(host, plan) == result and len(host.calls) == 2


async def test_mixed_or_duplicate_selections_rejected(host):
    with pytest.raises(ValueError, match='one replacement or a batch'):
        await replacement_plan(host, {**PARAMS, **RESISTOR, 'items':[CAPACITOR]})
    with pytest.raises(ValueError, match='distinct component IDs'):
        await replacement_plan(host, {**PARAMS, 'items':[RESISTOR,RESISTOR]})
    assert not host.backups and not host.calls
