import pytest
from types import SimpleNamespace

from exiaor_eda_mcp.document_source import parse_source
from exiaor_eda_mcp.workflows import Workflows


def test_restore_preflights_additions_before_deleting_anything():
    old = parse_source('{"type":"COMPONENT","id":"original"}||{"x":0,"y":0}|', {}, 'sch')
    current = parse_source(old['source'] + '\n{"type":"COMPONENT","id":"new"}||{"x":10,"y":0}|\n{"type":"ATTR","id":"a"}||{"parentId":"new","key":"Name","value":"test"}|', {}, 'sch')
    assert Workflows.inverse_supported_edits(old, current) == [('sch_PrimitiveComponent.delete', ['new'])]
    changed = parse_source(current['source'].replace('"x":0', '"x":1,"rotation":90'), {}, 'sch')
    with pytest.raises(ValueError, match='existing geometry'):
        Workflows.inverse_supported_edits(old, changed)


def test_restore_text_positions_converts_native_y_back_to_api_coordinates():
    old = parse_source('{"type":"ATTR","id":"label"}||{"parentId":"p","value":"GND","x":10,"y":-20}|', {}, 'sch')
    current = parse_source(old['source'].replace('"y":-20', '"y":-30'), {}, 'sch')
    assert Workflows.inverse_supported_edits(old, current) == [('sch_PrimitiveAttribute.modify', ['label', {'y': 20}])]


@pytest.mark.asyncio
async def test_success_boolean_without_deletion_stops_restore_before_next_write():
    old = parse_source('', {'id':'d','project_id':'p'}, 'sch')
    old['fingerprint'] = 'old'
    current = parse_source('{"type":"WIRE","id":"a"}||{}|{"type":"WIRE","id":"b"}||{}|',old['document'],'sch')
    current['fingerprint'] = 'current'
    calls = []
    class Workflow(Workflows):
        async def check_target(self, p): pass
        async def capture(self, p): return current
        async def api(self, p, path, args=None):
            calls.append((path,args))
            return True
    store = SimpleNamespace(get=lambda _:old, log=lambda *args,**kwargs:None)
    workflow = Workflow(SimpleNamespace(store=store))
    result = await workflow.restore({'backup_id':'backup','document_id':'d','project_id':'p','expected_fingerprint':'current'})
    assert result['state'] == 'partial' and 'did not change' in result['error']
    assert len(calls) == 1
