"""Native creation must honor inspected library BOM/PCB defaults and overrides."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.workflows import Workflows


class NativePlacement:
    def __init__(self, properties):
        self.properties = properties
        self.calls = []
        self.instances = {}
        self.patch_failure = False
        self.ignore_flags = False
        self.annotation_clobbers_flag = False
        self.inspections = 0
        self.font_sizes = {}
        self.ignore_fonts = False

    async def inspect(self, p, item):
        self.inspections += 1
        return {'property': deepcopy(self.properties)}

    async def api(self, p, path, args=None):
        args = args or []
        self.calls.append((path, deepcopy(args)))
        if path == 'lib_Device.get':
            return {'uuid': args[0], 'libraryUuid': args[1]}
        if path == 'sch_PrimitiveComponent.getAll':
            return []
        if path == 'sch_PrimitiveComponent.create':
            identity = f'created-{len(self.instances)+1}'
            # The observed V3 regression: both flags ignore a library no/false.
            self.instances[identity] = {
                'PrimitiveId': identity, 'ComponentType': 'part', 'Designator': 'U?',
                'UniqueId': '', 'Name': 'Fixture', 'X': args[1], 'Y': args[2],
                'Rotation': 0, 'AddIntoBom': True, 'AddIntoPcb': True,
                'OtherProperty': {'Assembly': 'Fixture'}, 'SupplierId': 'C1',
            }
            return deepcopy(self.instances[identity])
        if path == 'sch_PrimitiveComponent.modify':
            if self.patch_failure:
                raise RuntimeError('Fixture flag patch failed after native creation')
            for key, value in args[1].items():
                assert key in {'addIntoBom', 'addIntoPcb'}, 'Flag patch must not rewrite library metadata'
                if not self.ignore_flags:
                    self.instances[args[0]][{'addIntoBom': 'AddIntoBom', 'addIntoPcb': 'AddIntoPcb'}[key]] = value
            return deepcopy(self.instances[args[0]])
        if path == 'sch_PrimitiveComponent.get':
            return deepcopy(self.instances[args[0]])
        if path == 'sch_PrimitiveAttribute.getAll':
            return [{'PrimitiveId': args[0]+':'+key, 'Key': key,
                     'FontSize': self.font_sizes.get(args[0]+':'+key, 5.5)} for key in ['Designator', 'Unique ID']]
        if path == 'sch_PrimitiveAttribute.modify':
            identity, key = args[0].split(':')
            if 'fontSize' in args[1]:
                assert set(args[1]) == {'fontSize'}
                if not self.ignore_fonts:
                    self.font_sizes[args[0]] = args[1]['fontSize']
                return {'PrimitiveId': args[0]}
            self.instances[identity][{'Designator': 'Designator', 'Unique ID': 'UniqueId'}[key]] = args[1]['value']
            if self.annotation_clobbers_flag:
                self.instances[identity]['AddIntoPcb'] = True
            return {'PrimitiveId': args[0]}
        raise AssertionError(path)

    def flag_patches(self):
        return [args for path, args in self.calls if path == 'sch_PrimitiveComponent.modify']


def setup(properties):
    native = NativePlacement(properties)
    workflow = Workflows(SimpleNamespace(store=None))
    workflow.api = native.api
    workflow.inspect_device = native.inspect
    workflow.netlist = AsyncMock(side_effect=AssertionError('Placement must not generate a netlist'))
    workflow.placement_inventory = AsyncMock(return_value=(set(), 'before'))
    workflow.backup = AsyncMock(return_value={'backup_id': 'isolated-backup', 'fingerprint': 'before'})
    workflow.check_target = AsyncMock()
    workflow.finish_visual_write = AsyncMock(return_value={'state': 'clear'})
    workflow.capture = AsyncMock(return_value={'fingerprint': 'after'})
    return workflow, native


@pytest.mark.asyncio
async def test_project_wide_designator_collision_is_rejected_before_backup():
    workflow, native = setup({'addIntoBom': 'yes'})
    workflow.placement_inventory.return_value = ({'C832'}, 'before')
    with pytest.raises(ValueError, match='used in the project'):
        await workflow.component_place({'components': [descriptor(designator='C832')]})
    workflow.backup.assert_not_awaited()
    assert not any(path == 'sch_PrimitiveComponent.create' for path, _ in native.calls)


def descriptor(**overrides):
    return {'uuid': 'device', 'libraryUuid': 'library', 'x': 10, 'y': 20, **overrides}


@pytest.mark.asyncio
async def test_auto_annotation_reserves_later_explicit_and_case_insensitive_names():
    workflow, native = setup({})
    workflow.placement_inventory.return_value = ({'u2'}, 'before')
    result = await workflow.component_place({'components': [descriptor(), descriptor(x=50, designator='U1')]})
    assert [part['Designator'] for part in result['created']] == ['U3', 'U1']
    workflow.netlist.assert_not_awaited()


@pytest.mark.asyncio
async def test_placement_refuses_page_changed_at_backup():
    workflow, native = setup({})
    workflow.backup.return_value['fingerprint'] = 'changed'
    with pytest.raises(ValueError, match='changed'):
        await workflow.component_place({'components': [descriptor()]})
    assert not native.instances


@pytest.mark.asyncio
@pytest.mark.parametrize('properties, patch', [
    ({'addIntoPcb': 'no'}, {'addIntoPcb': False}),
    ({'addIntoBom': 'no'}, {'addIntoBom': False}),
    ({'addIntoBom': False, 'addIntoPcb': False}, {'addIntoBom': False, 'addIntoPcb': False}),
    ({'addIntoBom': 'yes', 'addIntoPcb': 'no'}, {'addIntoPcb': False}),
])
async def test_native_true_flags_are_corrected_from_inspected_defaults(properties, patch):
    workflow, native = setup(properties)
    result = await workflow.component_place({'components': [descriptor()]})
    assert result['state'] == 'completed', result
    assert native.flag_patches() == [['created-1', patch]]
    for key, value in patch.items():
        field = {'addIntoBom': 'AddIntoBom', 'addIntoPcb': 'AddIntoPcb'}[key]
        assert result['created'][0][field] is value
    assert result['created'][0]['SupplierId'] == 'C1'
    assert result['created'][0]['OtherProperty'] == {'Assembly': 'Fixture'}
    paths = [path for path, _ in native.calls]
    index = paths.index('sch_PrimitiveComponent.modify')
    assert paths[index+1] == 'sch_PrimitiveComponent.get', 'Do not trust a flag patch wrapper without independent readback'
    assert not any(path.startswith('lib_') and not path.endswith('.get') for path in paths)


@pytest.mark.asyncio
@pytest.mark.parametrize('properties', [
    {'addIntoBom': 'yes', 'addIntoPcb': 'yes'},
    {'addIntoBom': True, 'addIntoPcb': True},
    {}, {'addIntoBom': None, 'addIntoPcb': ''},
])
async def test_yes_or_missing_defaults_do_not_add_unnecessary_flag_writes(properties):
    workflow, native = setup(properties)
    result = await workflow.component_place({'components': [descriptor()]})
    assert result['state'] == 'completed'
    assert native.flag_patches() == []
    assert result['created'][0]['AddIntoBom'] is True and result['created'][0]['AddIntoPcb'] is True


@pytest.mark.asyncio
async def test_explicit_boolean_overrides_win_per_instance_without_reinspecting_shared_device():
    workflow, native = setup({'addIntoBom': 'no', 'addIntoPcb': 'no'})
    result = await workflow.component_place({'components': [
        descriptor(addIntoBom=True, addIntoPcb=True),
        descriptor(x=50, addIntoBom=False, addIntoPcb=True),
    ]})
    assert result['state'] == 'completed'
    assert native.inspections == 1
    assert native.flag_patches() == [['created-2', {'addIntoBom': False}]]
    assert result['created'][0]['AddIntoBom'] is True
    assert result['created'][1]['AddIntoBom'] is False
    assert all(item['AddIntoPcb'] is True for item in result['created'])


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['addIntoBom', 'addIntoPcb'])
@pytest.mark.parametrize('value', ['yes', 'no', 0, 1, None, {}, []])
async def test_invalid_override_anywhere_in_batch_is_rejected_before_native_calls(key, value):
    workflow, native = setup({'addIntoPcb': 'no'})
    with pytest.raises(ValueError, match='must be boolean'):
        await workflow.component_place({'components': [descriptor(), descriptor(x=50, **{key: value})]})
    assert native.calls == [] and native.inspections == 0
    workflow.backup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('value', [0, 1, 'false', 'true', 'invalid', [], {}])
async def test_ambiguous_library_flag_is_rejected_before_creation(value):
    workflow, native = setup({'addIntoPcb': value})
    with pytest.raises(ValueError, match='Library addIntoPcb'):
        await workflow.component_place({'components': [descriptor()]})
    assert native.instances == {}
    workflow.backup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['patch_failure', 'ignore_flags', 'annotation_clobbers_flag'])
async def test_failed_flag_verification_keeps_new_id_and_stops_later_creations(failure):
    workflow, native = setup({'addIntoPcb': 'no'})
    setattr(native, failure, True)
    result = await workflow.component_place({'components': [descriptor(), descriptor(x=50)]})
    assert result['state'] == 'partial', result
    assert result['created'][0]['PrimitiveId'] == 'created-1'
    assert len(result['created']) == len(native.instances) == 1
    assert len(native.flag_patches()) == 1, 'An uncertain patch must never be replayed'
    assert 'flag' in result['error'].lower()
    workflow.finish_visual_write.assert_not_awaited()
