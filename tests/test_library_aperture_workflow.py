"""Manufacturing recipes must reach persisted native manufacturing layers."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp.library_spec import validate_spec, commands, MIL
from exiaor_eda_mcp.library_workflows import verify_geometry
from exiaor_eda_mcp.library_regions import planned, verify_regions
from exiaor_eda_mcp.library_native import operate
from exiaor_eda_mcp.library_workflows import native_library_metadata
from exiaor_eda_mcp.store import fingerprint
from test_library_native import native, record


def recipe():
    return {'kind':'footprint','name':'Off-origin aperture fixture','source':'Measured regression geometry',
            'footprint':{'pads':[{'number':'1','x':1,'y':2,'width':1,'height':1,'kind':'smd','shape':'rect',
                                  'suppress_mask':True,'suppress_paste':True}],
                         'apertures':[{'kind':'solder_mask','pads':['1'],
                                       'points':[[.6,1.6],[1.4,1.6],[1.4,2.4],[.6,2.4]]},
                                      {'kind':'paste','pads':['1'],
                                       'points':[[.7,1.7],[1.3,1.7],[1.3,2.3],[.7,2.3]]}]}}


def test_recipe_retains_apertures_and_suppresses_automatic_windows():
    raw=recipe();before=deepcopy(raw);spec=validate_spec(raw)
    assert raw==before
    assert len(spec['footprint']['apertures'])==2
    args=commands(spec,'footprint')[0]['args']
    assert args[14]=={'topSolderMask':pytest.approx(-MIL),'bottomSolderMask':0,'topPasteMask':pytest.approx(-MIL),'bottomPasteMask':pytest.approx(-MIL)}
    regions=planned(spec['footprint'])
    assert [r['layer']for r in regions]==[5,7]
    assert regions[0]['paths'][0][:2]==pytest.approx([.6*MIL,1.6*MIL])


def test_explicit_group_permits_only_its_connected_copper_pair():
    raw=recipe();raw['footprint']={'pads':[{'number':'1','x':0,'y':0,'width':1,'height':1,'kind':'smd','shape':'rect'},
                                         {'number':'2','x':1,'y':0,'width':1,'height':1,'kind':'smd','shape':'rect'}],
                                  'connected_pad_groups':[['1','2']]}
    assert validate_spec(raw)['footprint']['connected_pad_groups']==[['1','2']]
    del raw['footprint']['connected_pad_groups']
    with pytest.raises(ValueError,match='clearance'):validate_spec(raw)


def native_fixture(fp):
    item={'PrimitiveId':'pad','PadNumber':'1','X':MIL,'Y':2*MIL,'Rotation':0,'Layer':1,
          'Hole':None,'Metallization':True,'Pad':['RECT',MIL,MIL,0],'SpecialPad':[],
          'SolderMaskAndPasteMaskExpansion':{'topSolderMask':-MIL,'bottomSolderMask':0,
                                            'topPasteMask':-MIL,'bottomPasteMask':-MIL}}
    native={'num':'1','centerX':MIL,'centerY':2*MIL,'padAngle':0,
            'defaultPad':{'padType':'RECT','width':MIL,'height':MIL,'radius':0},'specialPad':[],
            'topSolderExpansion':-MIL,'bottomSolderExpansion':0,
            'topPasteExpansion':-MIL,'bottomPasteExpansion':-MIL}
    rows=[json.dumps({'type':'PAD','id':'pad'})+'||'+json.dumps(native)]
    for i,r in enumerate(planned(fp)):
        rows.append(json.dumps({'type':'FILL','id':'f'+str(i)})+'||'+json.dumps({
            'layerId':r['layer'],'width':.2,'path':r['paths'],'fillStyle':'SOLID'}))
    return {'items':[item],'graphics':[],'source':'|\n'.join(rows)}


def test_native_source_checks_aperture_layers_shapes_and_suppression():
    fp=validate_spec(recipe())['footprint'];response=native_fixture(fp)
    assert verify_geometry('footprint',fp,response)['verified']
    broken=deepcopy(response);broken['source']=broken['source'].replace('"layerId": 7','"layerId": 8')
    with pytest.raises(ValueError,match='layer|aperture'):verify_geometry('footprint',fp,broken)
    broken=deepcopy(response);broken['source']=broken['source'].split('|\n')[0]
    with pytest.raises(ValueError,match='count|aperture'):verify_geometry('footprint',fp,broken)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',[None,'width','corner','missing','extra'])
async def test_canonical_fill_prefix_resumes_without_replaying_accepted_dispatch(native,fault):
    raw=recipe();fp=validate_spec(raw)['footprint'];response=native_fixture(fp)
    key=native.w.library_plan({'library_uuid':'personal','spec':raw})['plan_id']
    plan=native.w.store.get(key)
    response['source']=record('DOCHEAD','head',{'uuid':'owned','docType':'FOOTPRINT'})+'\n'+response['source'].split('|\n')[0]+'|'
    # The installed normal editor canonicalizes a Fill Region to .02 internal
    # units, serialized as .2 mil, even when create requested 1 mil.
    first={'layerId':5,'width':.2,'fillStyle':'SOLID',
           'path':[[55.1181,94.4882,'L',55.1181,62.9921,23.6220,62.9921,
                    23.6220,94.4882,55.1181,94.4882]]}
    if fault=='width':first['width']=1.
    if fault=='corner':first['path'][0][3]+=.002
    if fault!='missing':response['source']+='\n'+record('FILL','existing',first)
    if fault=='extra':
        response['source']+='\n'+record('FILL','extra1',first)+'\n'+record('FILL','extra2',first)
    request=planned(fp)[0]
    assert request['width']==1.  # Existing dispatch identity stays unchanged.
    accepted={'accepted':True,'primitive_id':'existing','fingerprint':fingerprint(request),
              'path':'pcb_PrimitiveFill.create','attempted_at':'before-upgrade','confirmed_at':'before-upgrade'}
    native.w.store.library_run(key,{'plan_id':key,'assets':{'footprint':{'uuid':'owned','libraryUuid':'personal'}},
        'native_dispatches':{'region:footprint:owned:0':deepcopy(accepted)}})
    async def raw_api(mode,**values):
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='get':return {'description':native_library_metadata(key,plan['spec'])['description']}
        if mode=='current':return {'uuid':'owned','documentType':4}
        if mode=='inspect':return deepcopy(response)
        raise AssertionError(mode)
    calls=[]
    async def api(session,action,p,timeout=60):
        calls.append(deepcopy(p))
        if p['path']=='pcb_MathPolygon.createPolygon':return {'$handle':'next-polygon'}
        assert p['path']=='pcb_PrimitiveFill.create'
        assert p['args']==[7,{'$handle':'next-polygon'},'',0,1.,False]
        response['source']+='\n'+record('FILL','next',{'layerId':7,'width':.2,'fillStyle':'SOLID',
            'path':[[27.5591,66.9291,'L',51.1811,66.9291,51.1811,90.5512,
                     27.5591,90.5512,27.5591,66.9291]]})
        return {'PrimitiveId':'next'}
    native.w.service.call=api
    values={'kind':'footprint','uuid':'owned','libraryUuid':'personal'}
    if fault:
        with pytest.raises(ValueError,match='aperture|region|dispatch retry'):
            await operate(native.w,{'session':'s'},'region_draw',values,raw_api)
        assert calls==[]
    else:
        assert (await operate(native.w,{'session':'s'},'region_draw',values,raw_api))['verified']
        assert (await operate(native.w,{'session':'s'},'region_draw',values,raw_api))['verified']
        assert [call['path']for call in calls]==['pcb_MathPolygon.createPolygon','pcb_PrimitiveFill.create']
    assert native.w.store.library_run(key)['native_dispatches']['region:footprint:owned:0']==accepted


def test_persisted_regions_cover_manufacturing_fills_and_reject_geometry_loss():
    fp=validate_spec(recipe())['footprint'];exported=deepcopy(planned(fp))
    for row in exported:row['width']=.2
    assert verify_regions(fp,exported,exported=True)==2
    exported[1]['paths'][0][0]+=.1
    with pytest.raises(ValueError,match='geometry|path|aperture'):
        verify_regions(fp,exported,exported=True)


def test_codec_manufacturing_fill_width_is_distinct_from_slot_fill_width():
    from exiaor_eda_mcp.library_export import _footprint_graphic
    raw={'kind':'footprint','name':'Mixed native fill codec fixture','source':'Installed codec regression',
         'footprint':{'pads':[{'number':'1','kind':'smd','shape':'rect','x':1.27,'y':2.54,
                              'width':2.54,'height':2.54,'suppress_mask':True,'suppress_paste':True}],
                      'cutouts':[{'x':5.08,'y':5.08,'diameter':.254}],
                      'apertures':[{'kind':'solder_mask','pads':['1'],
                                    'points':[[.635,1.905],[1.905,1.905],[1.905,3.175],[.635,3.175]]},
                                   {'kind':'paste','pads':['1'],
                                    'points':[[.762,2.032],[1.778,2.032],[1.778,3.048],[.762,3.048]]}]}}
    fp=validate_spec(raw)['footprint']
    # Installed P3.encodeRegionFill uses .2 mil; encodeRegionSlot uses .1 mil.
    # Both codecs emit FILL and solid mode 0, preserving layer and mil paths.
    rows=[['FILL','slot',0,'',12,.1,0,[['CIRCLE',200,200,5]],0],
          ['FILL','mask',0,'',5,.2,0,[[25,75,'L',75,75,75,125,25,125,25,75]],0],
          ['FILL','paste',0,'',7,.2,0,[[30,80,'L',70,80,70,120,30,120,30,80]],0]]
    actual=[_footprint_graphic(row) for row in rows]
    assert verify_regions(fp,actual,exported=True)==3
    for index,wrong_width in [(0,.2),(1,.1),(1,1.),(2,.1),(2,.201)]:
        altered=deepcopy(actual);altered[index]['width']=wrong_width
        with pytest.raises(ValueError,match='width'):
            verify_regions(fp,altered,exported=True)


@pytest.mark.parametrize('field,value',[('suppress_mask',1),('suppress_paste','yes')])
def test_suppression_requires_a_boolean(field,value):
    raw=recipe();raw['footprint']['pads'][0][field]=value
    with pytest.raises(ValueError,match='bool'):validate_spec(raw)
