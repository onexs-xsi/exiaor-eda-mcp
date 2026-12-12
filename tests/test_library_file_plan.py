import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from exiaor_eda_mcp import library_import


def bundle(path: Path, extra_graphic=False, extra_pin_attr=False):
    symbol = [
        ['DOCTYPE','SYMBOL','1.1'], ['HEAD',{'originX':0,'originY':0,'symbolType':2}],
        ['PART','Battery.1',{'BBOX':[-35,-20,35,20]}],
        ['PIN','p1',1,None,50,10,15,180,'#880000',0,0],
        ['ATTR','a1','p1','NUMBER','1'], ['ATTR','a2','p1','NAME','BAT+'], ['ATTR','a3','p1','Pin Type','Passive'],
        ['PIN','p2',1,None,50,-10,15,180,'#880000',0,0],
        ['ATTR','a4','p2','NUMBER','2'], ['ATTR','a5','p2','NAME','BAT-'], ['ATTR','a6','p2','Pin Type','Passive'],
        ['RECT','body',-35,20,35,-20,0,0,0,'style',0],
    ]
    footprint = [
        ['DOCTYPE','FOOTPRINT','1.8'], ['HEAD',{'uuid':'foot','title':'Battery_FP'}],
        ['PAD','pad1',0,'',12,'1',0,680,0,['ROUND',86.6142,86.6142],['RECT',125.9843,125.9843,0],[],0,0,0,1,0,None,None,None,None,0],
        ['PAD','pad2',0,'',12,'2',0,-680,0,['ROUND',86.6142,86.6142],['ELLIPSE',125.9843,125.9843],[],0,0,0,1,0,None,None,None,None,0],
    ]
    if extra_graphic:
        footprint.append(['POLY','line',0,'',3,6,[0,0,'L',1,1],0])
    if extra_pin_attr:
        symbol.append(['ATTR','visible_note','p1','Custom label','Must preserve'])
    with ZipFile(path,'w') as archive:
        archive.writestr('device.json', json.dumps({'devices':{'device':{'uuid':'device','path':'old-library','title':'Battery','attributes':{'Symbol':'symbol','Footprint':'foot','Designator':'CN?','3D Model':'foreign-model'}}},'symbols':{'symbol':{'uuid':'symbol','path':'old-library','title':'Battery_SYM'}},'footprints':{'foot':{'uuid':'foot','path':'old-library','title':'Battery_FP'}}}))
        archive.writestr('symbol.json', json.dumps({'symbols':{'symbol':{'uuid':'symbol','path':'old-library','title':'Battery_SYM'}}}))
        archive.writestr('footprint.json', json.dumps({'footprints':{'foot':{'uuid':'foot','path':'old-library','title':'Battery_FP'}}}))
        archive.writestr('SYMBOL/symbol.esym','\n'.join(json.dumps(r) for r in symbol))
        archive.writestr('FOOTPRINT/foot.efoo','\n'.join(json.dumps(r) for r in footprint))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_file_plan_recovers_native_pin_and_mm_pad_geometry_without_foreign_refs(tmp_path):
    path=tmp_path/'battery.elibz'
    digest=bundle(path)
    result=library_import.file_spec(str(path),digest,'Battery_Imported','Archived native design')
    spec=result['spec']
    assert spec['kind']=='device' and spec['designator']=='CN'
    assert spec['symbol']['pins']==[
        {'number':'1','name':'BAT+','type':'Passive','side':'right','offset':10},
        {'number':'2','name':'BAT-','type':'Passive','side':'right','offset':-10},
    ]
    assert spec['symbol']['width']==70 and spec['symbol']['height']==40
    assert spec['footprint']['pads'][0]['y']==pytest.approx(17.272)
    assert spec['footprint']['pads'][0]['drill']==pytest.approx(2.2,abs=.00001)
    assert spec['footprint']['pads'][0]['width']==pytest.approx(3.2,abs=.00001)
    assert 'symbol_ref' not in spec and 'footprint_ref' not in spec
    assert result['model_binding_required'] is True
    assert result['mesh_in_archive'] is False


def test_file_plan_blocks_unsupported_graphics_instead_of_dropping_them(tmp_path):
    path=tmp_path/'battery.elibz'
    digest=bundle(path,extra_graphic=True)
    with pytest.raises(ValueError,match='graphic|supported'):
        library_import.file_spec(str(path),digest,'Battery_Imported','Archived native design')


def test_file_plan_rejects_changed_input_before_any_plan(tmp_path):
    path=tmp_path/'battery.elibz'
    bundle(path)
    with pytest.raises(ValueError,match='changed|SHA'):
        library_import.file_spec(str(path),'0'*64,'Battery_Imported','Archived native design')


def test_file_plan_rejects_extra_symbol_attributes_instead_of_losing_annotations(tmp_path):
    path=tmp_path/'battery.elibz'
    digest=bundle(path,extra_pin_attr=True)
    with pytest.raises(ValueError,match='attribute|supported'):
        library_import.file_spec(str(path),digest,'Battery_Imported','Archived native design')
