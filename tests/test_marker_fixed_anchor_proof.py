"""Graphic-only marker cleanup must not annotate unrelated masked pages."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from test_marker_layout import fixture
from exiaor_eda_mcp import marker_layout as M


def host():
    scene, components = fixture('netport')
    rows = [('COMPONENT','p',{'x':0,'y':0,'rotation':270}),
            ('ATTR','n',{'parentId':'p','key':'Name','value':'VCC','fontSize':10}),
            ('LINE','l',{'startX':0,'startY':0,'endX':60,'endY':0})]
    source = '|\n'.join(json.dumps({'type':t,'id':i})+'||'+json.dumps(p) for t,i,p in rows)+'|\n'
    snapshot = {'kind':'sch','warnings':[],'source':source,'fingerprint':'fp',
                'document':{'id':'d','project_id':'project'}}
    scene.update(fingerprint='fp', warnings=[])
    stored = {}
    def save(kind, value): stored[kind] = deepcopy(value); return kind
    async def api(p, path, args=None):
        if path == 'sch_PrimitiveComponent.getAll': return components
        if path == 'sch_PrimitiveComponent.getAllPinsByPrimitiveId':
            return [{'PinNumber':'1','X':0,'Y':0,'Rotation':0}]
        raise AssertionError(path)
    w = SimpleNamespace(check_target=AsyncMock(),capture=AsyncMock(return_value=snapshot),
        visual_scene=AsyncMock(return_value=scene),api=AsyncMock(side_effect=api),
        netlist=AsyncMock(side_effect=ValueError('unrelated masked page')),
        store=SimpleNamespace(save=save,operation_receipt=lambda key:None), save_visual=lambda x:{})
    async def api_reads(p,calls):return [await w.api(p,path,args) for path,args in calls]
    w.api_reads=AsyncMock(side_effect=api_reads)
    return w, stored


@pytest.mark.asyncio
async def test_fixed_anchor_plan_uses_strict_source_proof_without_native_annotation():
    w, stored=host()
    result=await M.plan(w,{'primitive_ids':['p']})
    assert result['state']=='planned'
    saved=stored['marker-cleanup-plan']
    assert saved['connectivity_mode']=='fixed_anchor_source' and saved['connectivity'] is None
    w.netlist.assert_not_awaited()
    # The serialized proposal retains all wire geometry and net-name content.
    original={r['key']:r['properties'] for r in M.source_records(saved['before']['source'])}
    proposed={r['key']:r['properties'] for r in M.source_records(saved['source'])}
    assert proposed[('LINE','l')]==original[('LINE','l')]
    assert proposed[('ATTR','n')]['value']=='VCC'


@pytest.mark.asyncio
async def test_tail_move_still_requires_guarded_native_connectivity():
    w,_=host()
    with pytest.raises(ValueError,match='unrelated masked'):
        await M.plan(w,{'primitive_ids':['p'],'anchor_moves':[{'primitive_id':'p','x':-20,'y':0}]})
    w.netlist.assert_awaited_once()


@pytest.mark.asyncio
async def test_tail_move_keeps_page_fingerprint_out_of_manufacturing_scope():
    w,_=host()
    p={'primitive_ids':['p'],'expected_fingerprint':'fp',
       'anchor_moves':[{'primitive_id':'p','x':-20,'y':0}]}
    with pytest.raises(ValueError,match='unrelated masked'):
        await M.plan(w,p)
    assert w.netlist.await_args.args[0]=={k:v for k,v in p.items() if k!='expected_fingerprint'}
    assert p['expected_fingerprint']=='fp'
    assert w.capture.await_count>=1


@pytest.mark.asyncio
async def test_stale_page_fingerprint_still_stops_before_measurement_or_netlist():
    w,_=host()
    with pytest.raises(ValueError,match='fingerprint is stale'):
        await M.plan(w,{'primitive_ids':['p'],'expected_fingerprint':'stale',
                        'anchor_moves':[{'primitive_id':'p','x':-20,'y':0}]})
    w.visual_scene.assert_not_awaited()
    w.netlist.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('damage',['wire','net','anchor','tail','proof'])
async def test_fixed_anchor_proof_rejects_unplanned_electrical_changes_before_write(damage):
    w,stored=host();await M.plan(w,{'primitive_ids':['p']})
    saved=stored['marker-cleanup-plan'];w.api.reset_mock()
    if damage=='wire': saved['source']=saved['source'].replace('"endX": 60','"endX": 61')
    if damage=='net': saved['source']=saved['source'].replace('VCC','OTHER')
    if damage=='anchor': saved['anchors']['p'][0]['X']=1
    if damage=='tail': saved['geometry']['anchor_moves']=[{'primitive_id':'p'}]
    if damage=='proof': saved['connectivity_mode']='skip'
    with pytest.raises(ValueError):
        await M.apply(w,{'document_id':'d','project_id':'project','plan_id':'plan'},saved)
    w.api.assert_not_awaited();w.netlist.assert_not_awaited()
