import json
from copy import deepcopy
import pytest
from exiaor_eda_mcp.library_outlines import contours,path_segments,export_graphics
from exiaor_eda_mcp.library_native import operate
from exiaor_eda_mcp.library_workflows import verify_geometry,native_library_metadata
from exiaor_eda_mcp.library_spec import validate_spec,MIL
from test_library_slots import raw,native_fixture
from test_library_native import native,record


# Measured current-host POLY source after creating a 1.25 x 2 mm body
# outline. The host changed the start vertex and winding, not the geometry.
HOST_BODY_PATH=[-24.6063,-39.3701,'L',-24.6063,39.3701,24.6063,39.3701,
                24.6063,-39.3701,-24.6063,-39.3701]


def test_contour_equivalence_accepts_measured_native_cyclic_start_and_winding():
    import exiaor_eda_mcp.library_outlines as outlines
    wanted=[-24.606299,-39.370079,'L',24.606299,-39.370079,24.606299,39.370079,
            -24.606299,39.370079,-24.606299,-39.370079]
    assert outlines.equivalent_path(HOST_BODY_PATH,wanted)
    shifted=[24.6063,39.3701,'L',24.6063,-39.3701,-24.6063,-39.3701,
             -24.6063,39.3701,24.6063,39.3701]
    assert outlines.equivalent_path(shifted,wanted)


@pytest.mark.parametrize('observed', [
    [0,0,'L',4,0,4,3.002,0,3,0,0],  # Moved corner beyond .001 native mil.
    [0,0,'L',4,0,0,3,0,0],  # Dropped vertex/edge.
    [0,0,'L',2,0,4,0,4,3,0,3,0,0],  # Extra vertex, even if collinear.
    [0,0,'L',4,3,4,0,0,3,0,0],  # Same points, different connectivity.
    [0,0,'L',4,0,4,3,0,3],  # Missing closure.
    [0,0,'L',4,0,4,3,0,3,0,.0001],  # Open endpoints must stay open.
    [0,0,'L',4,0,4,float('nan'),0,3,0,0],
    [0,0,'L',4,0,4,True,0,3,0,0],
    [0,0,'ARC',4,0,4,3,0,3,0,0],
])
def test_contour_equivalence_rejects_changed_shape_topology_or_vertex_count(observed):
    import exiaor_eda_mcp.library_outlines as outlines
    assert not outlines.equivalent_path(observed,[0,0,'L',4,0,4,3,0,3,0,0])


def test_open_contours_allow_reversal_but_never_cyclic_or_arbitrary_reordering():
    import exiaor_eda_mcp.library_outlines as outlines
    wanted=[1,2,'L',3,2,3,4,5,4]
    assert outlines.equivalent_path([5,4,'L',3,4,3,2,1,2],wanted)
    assert not outlines.equivalent_path([3,2,'L',3,4,5,4,1,2],wanted)
    assert not outlines.equivalent_path([1,2,'L',3,4,3,2,5,4],wanted)


def test_asymmetric_contours_keep_native_pad_frame_y_sign_in_both_readers():
    # The installed MathPolygon/Polyline/Fill and Pad creation routes forward
    # Y unchanged into the same native Point constructor. No path-only flip.
    spec={'silk':[], 'lines':[
        {'layer':3,'width':.1,'points':[.9525,-1.143,1.143,-1.143]},
        {'layer':3,'width':.1,'points':[1.143,-1.143,1.143,-1.27]},
        {'layer':13,'width':.05,'points':[-.254,.127,.762,.127]},
        {'layer':13,'width':.05,'points':[.762,.127,.762,.635]},
        {'layer':13,'width':.05,'points':[.762,.635,-.254,.635]},
        {'layer':13,'width':.05,'points':[-.254,.635,-.254,.127]}]}
    rows=contours(spec)
    assert rows[0]['path'][:2]+rows[0]['path'][3:]==pytest.approx([37.5,-45,45,-45,45,-50])
    assert rows[1]['path'][:2]+rows[1]['path'][3:]==pytest.approx([-10,5,30,5,30,25,-10,25,-10,5])
    from exiaor_eda_mcp.library_outlines import editor_graphics
    actual={'graphics':[], 'source':record('POLY','marker',{'layerId':3,'width':3.937,
        'path':[37.5,-45,'L',45,-45,45,-50]})}
    assert [g['EndY'] for g in editor_graphics(actual)]==[-45,-50]
    exported=export_graphics([{'kind':'POLY','layer':3,'width':3.937,'path':[37.5,-45,'L',45,-45,45,-50]}])
    assert [g['end_y'] for g in exported]==[-45,-50]


@pytest.mark.asyncio
@pytest.mark.parametrize('corruption',[None,'layer','width','corner','missing','extra'])
async def test_measured_canonical_contour_prefix_resumes_without_duplicate_native_write(native,corruption):
    raw_spec=raw();raw_spec['footprint']['outlines']=[
        {'layer':13,'width':.05,'points':[[-.625,-1],[.625,-1],[.625,1],[-.625,1],[-.625,-1]]},
        {'layer':13,'width':.05,'points':[[2,2],[3,2],[3,3]]}]
    spec=validate_spec(raw_spec)['footprint'];_,response=native_fixture();response['graphics']=[]
    plan_id=native.w.library_plan({'library_uuid':'personal','spec':raw_spec})['plan_id']
    plan=native.w.store.get(plan_id)
    response['source']=record('DOCHEAD','head',{'uuid':'owned','docType':'FOOTPRINT'})+'\n'+response['source']
    first={'layerId':13,'width':1.9685,'path':deepcopy(HOST_BODY_PATH)}
    if corruption=='layer':first['layerId']=11
    if corruption=='width':first['width']+=.002
    if corruption=='corner':first['path'][3]+=.002
    if corruption!='missing':response['source']+='\n'+record('POLY','existing',first)
    if corruption=='extra':
        response['source']+='\n'+record('POLY','extra1',first)+'\n'+record('POLY','extra2',first)
    native.w.store.library_run(plan_id,{'plan_id':plan_id,'assets':{'footprint':{'uuid':'owned','libraryUuid':'personal'}},
        'native_dispatches':{'outline:footprint:owned:0':{'accepted':True,'primitive_id':'existing'}}})
    async def raw_api(mode,**values):
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='get':return {'description':native_library_metadata(plan_id,plan['spec'])['description']}
        if mode=='current':return {'uuid':'owned','documentType':4}
        if mode=='inspect':return deepcopy(response)
        raise AssertionError(mode)
    writes=[]
    async def api(session,action,p,timeout=60):
        writes.append(deepcopy(p))
        if p['path']=='pcb_MathPolygon.createPolygon':return {'$handle':'next-polygon'}
        assert p['path']=='pcb_PrimitivePolyline.create'
        response['source']+='\n'+record('POLY','new',{'layerId':13,'width':1.9685,
            'path':[118.1102,118.1102,'L',118.1102,78.7402,78.7402,78.7402]})
        return {'PrimitiveId':'new'}
    native.w.service.call=api
    values={'kind':'footprint','uuid':'owned','libraryUuid':'personal'}
    if corruption:
        with pytest.raises(ValueError,match='contour|outline'):
            await operate(native.w,{'session':'s'},'outline_draw',values,raw_api)
        assert writes==[]
        return
    assert (await operate(native.w,{'session':'s'},'outline_draw',values,raw_api))['verified']
    assert (await operate(native.w,{'session':'s'},'outline_draw',values,raw_api))['verified']
    assert [row['path'] for row in writes]==['pcb_MathPolygon.createPolygon','pcb_PrimitivePolyline.create']
    assert verify_geometry('footprint',spec,response)['verified']


def automatic_silk_fixture():
    """The failed current-host RTC shape: complete SMD pads and two body silk lines."""
    pads=[]
    for i,y in enumerate([1.55,.7,0,-.7,-1.55]):
        for number,x in [(i+1,-1),(10-i,1)]:
            pads.append({'number':str(number),'x':x,'y':y,'width':.9,
                         'height':.7 if i in {0,4} else .4,'kind':'smd','shape':'rect'})
    raw={'kind':'footprint','name':'Automatic RTC silk','source':'Measured RTC regression fixture',
         'footprint':{'pads':pads,'body':{'width':2.5,'height':3.2}}}
    spec=validate_spec(raw)['footprint'];items=[];source=[]
    for i,p in enumerate(spec['pads']):
        identity=f'pad-{i}';width=p['width']*MIL;height=p['height']*MIL
        items.append({'PrimitiveId':identity,'PadNumber':p['number'],'X':p['x']*MIL,
                      'Y':p['y']*MIL,'Rotation':0,'Pad':['RECT',width,height,0],
                      'Hole':None,'Metallization':True,'Layer':1})
        source.append(record('PAD',identity,{'num':p['number'],'centerX':p['x']*MIL,
                      'centerY':p['y']*MIL,'padAngle':0,
                      'defaultPad':{'padType':'RECT','width':width,'height':height}}))
    return raw,spec,{'items':items,'source':'\n'.join(source),'graphics':[]}


@pytest.mark.asyncio
@pytest.mark.parametrize('resume',[False,True])
async def test_automatic_silk_creation_and_partial_recovery_use_native_contours(native,resume):
    raw,spec,complete_pads=automatic_silk_fixture()
    planned=native.w.library_plan({'library_uuid':'personal','spec':raw});key=planned['plan_id']
    assert 'lines' not in spec and len(contours(spec))==2  # Existing body-only plans.
    if resume:
        native.w.store.library_run(key,{'plan_id':key,'state':'partial',
            'assets':{'footprint':{'kind':'footprint','uuid':'owned','libraryUuid':'personal'}},
            'attempted_creates':['footprint']})
    state={'drawn':resume};calls=[]
    async def host(p,mode,**values):
        calls.append((mode,deepcopy(values)))
        if mode=='current':return {'tabId':'old-tab'}
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='search':return []
        if mode=='classification':return ['exiaor-eda-mcp']
        if mode in {'adopt','classify','open','restore'}:return {'accepted':True}
        if mode=='create':return {'kind':'footprint','uuid':'owned','libraryUuid':'personal'}
        if mode=='get':return {'name':raw['name'],'classification':['exiaor-eda-mcp']}
        if mode=='inspect':
            return deepcopy(complete_pads if state['drawn'] else {
                'items':[],'graphics':[],
                'source':record('DOCHEAD','head',{'uuid':'owned','docType':'FOOTPRINT'})})
        if mode=='draw':
            assert not resume,'Recovery must never replay the existing pad batch'
            assert len(values['commands'])==10
            assert all(row['path']=='pcb_PrimitivePad.create' for row in values['commands'])
            state['drawn']=True;return {'accepted':True}
        if mode=='outline_draw':
            # Stop before persistence: the real contour implementation is exercised below.
            raise RuntimeError('Reached guarded native contour path')
        raise AssertionError(mode)
    native.w.library_api=host
    result=await native.w.library_apply({'session':'s','plan_id':key,'resume':resume})
    assert result['state']=='partial' and result['error']=='RuntimeError: Reached guarded native contour path'
    assert sum(mode=='outline_draw' for mode,_ in calls)==1
    assert sum(mode=='draw' for mode,_ in calls)==(0 if resume else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('corruption',['missing_pad','shifted_pad','unexpected_graphic'])
async def test_automatic_silk_resume_rejects_unexpected_partial_geometry_before_native_write(native,corruption):
    raw,spec,response=automatic_silk_fixture()
    if corruption=='missing_pad':response['items'].pop()
    elif corruption=='shifted_pad':response['items'][0]['X']+=1
    else:response['graphics'].append({'PrimitiveId':'unexpected'})
    planned=native.w.library_plan({'library_uuid':'personal','spec':raw});key=planned['plan_id']
    plan=native.w.store.get(key)
    response['source']=record('DOCHEAD','head',{'uuid':'owned','docType':'FOOTPRINT'})+'\n'+response['source']
    native.w.store.library_run(key,{'plan_id':key,'assets':{'footprint':{'uuid':'owned','libraryUuid':'personal'}}})
    async def raw_api(mode,**values):
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='get':return {'description':native_library_metadata(key,plan['spec'])['description']}
        if mode=='current':return {'uuid':'owned','documentType':4}
        if mode=='inspect':return deepcopy(response)
        raise AssertionError(mode)
    async def forbidden(*args,**kwargs):raise AssertionError('No native geometry write before exact partial verification')
    native.w.service.call=forbidden
    with pytest.raises(ValueError):
        await operate(native.w,{'session':'s'},'outline_draw',
                      {'kind':'footprint','uuid':'owned','libraryUuid':'personal'},raw_api)


@pytest.mark.asyncio
async def test_automatic_silk_partial_contour_prefix_is_completed_without_replaying_pads_or_lines(native):
    raw,spec,response=automatic_silk_fixture();expected=contours(spec)
    planned=native.w.library_plan({'library_uuid':'personal','spec':raw});key=planned['plan_id']
    plan=native.w.store.get(key)
    first=expected[0]
    response['source']=record('DOCHEAD','head',{'uuid':'owned','docType':'FOOTPRINT'})+'\n'+response['source']
    response['source']+='\n'+record('POLY','first',{'layerId':first['layer'],'width':first['width'],'path':first['path']})
    native.w.store.library_run(key,{'plan_id':key,'assets':{'footprint':{'uuid':'owned','libraryUuid':'personal'}},
        'native_dispatches':{'outline:footprint:owned:0':{'accepted':True,'primitive_id':'first'}}})
    async def raw_api(mode,**values):
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='get':return {'description':native_library_metadata(key,plan['spec'])['description']}
        if mode=='current':return {'uuid':'owned','documentType':4}
        if mode=='inspect':return deepcopy(response)
        raise AssertionError(mode)
    calls=[]
    async def api(session,action,p,timeout=60):
        calls.append(p)
        if p['path']=='pcb_MathPolygon.createPolygon':return {'$handle':'polygon'}
        assert p['path']=='pcb_PrimitivePolyline.create'
        second=expected[1]
        response['source']+='\n'+record('POLY','second',{'layerId':second['layer'],'width':second['width'],'path':second['path']})
        return {'PrimitiveId':'second'}
    native.w.service.call=api
    values={'kind':'footprint','uuid':'owned','libraryUuid':'personal'}
    assert (await operate(native.w,{'session':'s'},'outline_draw',values,raw_api))['verified']
    assert (await operate(native.w,{'session':'s'},'outline_draw',values,raw_api))['verified']
    assert [row['path'] for row in calls]==['pcb_MathPolygon.createPolygon','pcb_PrimitivePolyline.create']


def test_contours_keep_each_layer_and_measured_segments():
    spec,response=native_fixture();rows=contours(spec)
    assert len(rows)==1 and len(path_segments(rows[0]['path']))==5
    poly={'kind':'POLY',**rows[0]};graphics=export_graphics([poly])
    assert len(graphics)==5 and all(x['layer']==11 for x in graphics)
    response['graphics']=[]
    response['source']+='\n'+record('POLY','edge',{'layerId':11,'width':rows[0]['width'],'path':rows[0]['path']})
    assert verify_geometry('footprint',spec,response)['verified']
    bad=deepcopy(response);bad['source']=bad['source'].replace('"layerId": 11','"layerId": 13')
    with pytest.raises(ValueError,match='line geometry'):verify_geometry('footprint',spec,bad)
    with pytest.raises(ValueError):path_segments([0,0,'ARC',1,2])


@pytest.mark.asyncio
@pytest.mark.parametrize('unknown',[False,True])
@pytest.mark.parametrize('automatic',[False,True])
async def test_outline_resume_never_replays_unknown_native_creation(native,unknown,automatic):
    if automatic:raw_spec,spec,response=automatic_silk_fixture()
    else:raw_spec=raw();spec,response=native_fixture()
    planned=native.w.library_plan({'library_uuid':'personal','spec':raw_spec});key=planned['plan_id']
    plan=native.w.store.get(key);response['graphics']=[]
    response['source']=record('DOCHEAD','head',{'uuid':'owned','docType':'FOOTPRINT'})+'\n'+response['source']
    receipt={'plan_id':key,'assets':{'footprint':{'uuid':'owned','libraryUuid':'personal'}}}
    native.w.store.library_run(key,receipt);calls=[]
    async def raw_api(mode,**values):
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='get':return {'description':native_library_metadata(key,plan['spec'])['description']}
        if mode=='current':return {'uuid':'owned','documentType':4}
        if mode=='inspect':return deepcopy(response)
        raise AssertionError(mode)
    async def api(session,action,p,timeout=60):
        calls.append(p)
        if p['path']=='pcb_MathPolygon.createPolygon':return {'$handle':'polygon'}
        assert p['path']=='pcb_PrimitivePolyline.create'
        if unknown:raise TimeoutError('Unknown native outcome')
        index=sum(row['path']=='pcb_PrimitivePolyline.create' for row in calls)-1
        c=contours(spec)[index];identity=f'edge-{index}'
        response['source']+='\n'+record('POLY',identity,{'layerId':c['layer'],'width':c['width'],'path':c['path']})
        return {'PrimitiveId':identity}
    native.w.service.call=api
    values={'kind':'footprint','uuid':'owned','libraryUuid':'personal'}
    if unknown:
        with pytest.raises(TimeoutError):await operate(native.w,{'session':'s'},'outline_draw',values,raw_api)
        with pytest.raises(ValueError,match='no dispatch retry'):await operate(native.w,{'session':'s'},'outline_draw',values,raw_api)
    else:
        assert (await operate(native.w,{'session':'s'},'outline_draw',values,raw_api))['verified']
        assert (await operate(native.w,{'session':'s'},'outline_draw',values,raw_api))['verified']
    assert sum(c['path']=='pcb_PrimitivePolyline.create' for c in calls)==(1 if unknown else len(contours(spec)))
