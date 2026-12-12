"""Persisted symbol regressions across API, editor-source, and .esym axes."""
import base64
from copy import deepcopy
import io
import json
import zipfile

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.document_source import parse_source
from exiaor_eda_mcp.service import Service


UUID = 'persisted-symbol'
LIBRARY = 'personal'
PART = 'native-part-1'
NAME = 'Persisted two pin fixture'


def native_record(kind, identity, props):
    return json.dumps({'type': kind, 'id': identity})+'||'+json.dumps(props)+'|'


class SymbolHost:
    """An isolated V3 host with distinct editor and saved representations."""
    def __init__(self, corruption=None):
        self.corruption = corruption
        self.calls = []
        self.items = []
        self.graphics = []
        self.is_open = False
        self.saved = None
        self.metadata = {}
        self.identity = {'kind': 'symbol', 'uuid': UUID, 'libraryUuid': LIBRARY}

    def editor_source(self):
        lines = [
            native_record('DOCHEAD', 'document', {'uuid': UUID, 'docType': 'SYMBOL'}),
            native_record('PART', PART, {'name': NAME+'.1'}),
        ]
        for item in self.items:
            # Observed editor source Y is inverted from the public API. Source
            # rotation is the line heading, 180 degrees from the API getter.
            lines.append(native_record('PIN', item['PrimitiveId'], {
                'partId': PART, 'x': item['X'], 'y': -item['Y'],
                'rotation': (item['Rotation']+180) % 360, 'pinLength': 20,
            }))
        if self.graphics:
            lines.append(native_record('RECT', 'native-body', {
                'partId': 'wrong-part' if self.corruption == 'body_parent' else PART,
                'dotX1': -40, 'dotX2': 40, 'dotY1': -20, 'dotY2': 20,
                'rotation': 0,
            }))
        return '\n'.join(lines)

    def inspect(self):
        return {'items': deepcopy(self.items), 'graphics': deepcopy(self.graphics),
                'source': self.editor_source()}

    def export(self):
        assert self.saved is not None, 'Export must follow a successful save'
        rows = [
            ['DOCTYPE', 'SYMBOL', '1.1'],
            ['HEAD', {'originX': 0, 'originY': 0, 'version': '2', 'symbolType': 2}],
            ['PART', NAME+'.1', {'BBOX': [-60, -20, 40, 20]}],
        ]
        if self.corruption != 'missing_rect':
            rows.append(['RECT', 'native-body', 0, 0, -40, -20, 40, 20])
        for item in self.saved['items']:
            number = item['PinNumber']
            y = -item['Y'] if self.corruption == 'flipped_y' else item['Y']
            rows.extend([
                ['PIN', item['PrimitiveId'], 0, None, item['X'], y, 20, 0],
                ['ATTR', f'number-{number}', item['PrimitiveId'], 'NUMBER', number],
                ['ATTR', f'name-{number}', item['PrimitiveId'], 'NAME', item['PinName']],
                ['ATTR', f'type-{number}', item['PrimitiveId'], 'Pin Type', 'Passive'],
            ])
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('symbol.json', json.dumps({
                'symbols': {UUID: {'uuid': UUID, 'path': LIBRARY}},
            }))
            archive.writestr(f'SYMBOL/{UUID}.esym', '\n'.join(json.dumps(row) for row in rows))
        return {'kind': 'file', 'base64': base64.b64encode(stream.getvalue()).decode()}

    async def __call__(self, p, mode, **args):
        self.calls.append((mode, deepcopy(args)))
        if mode == 'current':
            return {'tabId': 'original-project-tab'}
        if mode == 'libraries':
            return {'personal_library': LIBRARY, 'libraries': []}
        if mode == 'search':
            return []
        if mode == 'classification':
            return []
        if mode == 'create':
            assert not self.items and not self.graphics
            assert args['kind'] == 'symbol' and args['name'] == NAME
            self.metadata = {'description': args['description'], 'classification': []}
            return deepcopy(self.identity)
        if mode == 'get':
            return {**self.identity, 'name': NAME.lower(), **self.metadata}
        if mode == 'open':
            assert not self.is_open
            self.is_open = True
            if self.saved is not None:
                # Reopen from saved state, not whatever the former editor held.
                self.items = deepcopy(self.saved['items'])
                self.graphics = deepcopy(self.saved['graphics'])
            return {'tab_id': 'symbol-tab'}
        if mode == 'inspect':
            assert self.is_open
            return self.inspect()
        if mode == 'draw':
            assert self.is_open and not self.items
            assert args['defer_symbol_body'] is True
            assert [row['path'] for row in args['commands']] == [
                'sch_PrimitiveRectangle.create', 'sch_PrimitivePin.create', 'sch_PrimitivePin.create']
            assert args['commands'][0]['args'] == [-40, 20, 80, 40]
            assert args['commands'][1]['args'] == [-60, 5, '1', 'A', 180, 20, None, 'None', 'Passive']
            assert args['commands'][2]['args'] == [-60, -5, '2', 'B', 180, 20, None, 'None', 'Passive']
            self.items = [
                {'PrimitiveId': 'pin-1', 'PinNumber': '1', 'PinName': 'A', 'X': -60,
                 'Y': 5, 'Rotation': 180, 'PinLength': 20, 'pinType': 'Passive'},
                {'PrimitiveId': 'pin-2', 'PinNumber': '2', 'PinName': 'B', 'X': -60,
                 'Y': -5, 'Rotation': 180, 'PinLength': 20, 'pinType': 'Passive'},
            ]
            return {'created': deepcopy(self.items)}
        if mode == 'symbol_body':
            assert self.is_open and len(self.items) == 2 and not self.graphics
            assert args['width'] == 80 and args['height'] == 40
            assert args['pin_numbers'] == ['1', '2']
            self.graphics = [{'PrimitiveId': 'native-body', 'TopLeftX': -40,
                              'TopLeftY': -20, 'Width': 80, 'Height': 40, 'Rotation': 0}]
            return {'adapted': True}
        if mode == 'save':
            assert self.is_open and self.graphics
            self.saved = self.inspect()
            return {'accepted': True}
        if mode == 'export':
            return self.export()
        if mode == 'close':
            assert self.is_open and self.saved is not None
            self.is_open = False
            self.items = []
            self.graphics = []
            return {'accepted': True}
        if mode == 'render':
            return {'kind': 'blob', 'base64': base64.b64encode(
                b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode()}
        if mode == 'restore':
            assert args['tab_id'] == 'original-project-tab'
            return {'accepted': True}
        raise AssertionError(f'Unexpected native operation: {mode}')


@pytest.fixture
def workflow(tmp_path):
    service = Service(Settings(tmp_path, 18799, 'fixture-only'))
    plan = service.workflows.library_plan({'library_uuid': LIBRARY, 'spec': {
        'kind': 'symbol', 'name': NAME, 'source': 'Isolated persistence fixture',
        'symbol': {'pins': [{'number': '1', 'name': 'A'}, {'number': '2', 'name': 'B'}]},
    }})
    yield service.workflows, plan['plan_id']
    service.store.db.close()


@pytest.mark.asyncio
async def test_symbol_save_independent_export_close_reopen_preserves_observed_axes(workflow):
    library, plan = workflow
    host = SymbolHost()
    library.library_api = host
    result = await library.library_apply({'session': 'fixture', 'plan_id': plan})
    assert result['state'] == 'created', result
    assert result['warnings'] == []
    modes = [mode for mode, _ in host.calls]
    assert modes.count('create') == modes.count('draw') == modes.count('save') == 1
    assert modes.count('symbol_body') == 1
    assert modes.count('export') == 4  # includes before/after classification identity audits
    assert modes.count('open') == modes.count('close') == 2
    assert modes.index('save') < modes.index('export') < modes.index('close')
    assert modes[-1] == 'restore'
    assert host.is_open is False
    saved = result['assets']['symbol']['persisted_export']
    assert saved['record_counts']['RECT'] == 1
    assert [(pin['number'], pin['y'], pin['rotation']) for pin in saved['parts'][0]['pins']] == [
        ('1', 5, 0), ('2', -5, 0)]
    editor = parse_source(host.saved['source'], {}, 'sch')
    assert [(pin['properties']['y'], pin['properties']['rotation']) for pin in editor['pin']] == [
        (-5, 0), (5, 0)]
    assert editor['rect'][0]['properties']['partId'] == editor['part'][0]['id'] == PART
    assert [(pin['Y'], pin['Rotation']) for pin in host.saved['items']] == [(5, 180), (-5, 180)]


@pytest.mark.asyncio
@pytest.mark.parametrize('corruption, error', [
    ('flipped_y', 'Persisted symbol pin geometry/type differs'),
    ('missing_rect', 'Persisted symbol body/part/pin count differs'),
])
async def test_bad_export_stops_before_closing_editor_even_when_save_acknowledges(workflow, corruption, error):
    library, plan = workflow
    host = SymbolHost(corruption)
    library.library_api = host
    result = await library.library_apply({'session': 'fixture', 'plan_id': plan})
    assert result['state'] == 'partial', result
    assert error in result['error']
    modes = [mode for mode, _ in host.calls]
    assert modes.count('save') == modes.count('export') == 1
    assert 'close' not in modes
    assert modes.count('open') == 1
    assert host.is_open is True
    assert result['assets']['symbol']['export_artifact_id']
    before = len(host.calls)
    assert (await library.library_apply({'session': 'fixture', 'plan_id': plan}))['reused']
    assert len(host.calls) == before


@pytest.mark.asyncio
async def test_symbol_body_requires_native_part_identity_before_saving(workflow):
    library, plan = workflow
    host = SymbolHost('body_parent')
    library.library_api = host
    result = await library.library_apply({'session': 'fixture', 'plan_id': plan})
    assert result['state'] == 'partial', result
    assert 'part association differs' in result['error']
    assert not {'save', 'export', 'close'} & {mode for mode, _ in host.calls}
    assert host.is_open is True
