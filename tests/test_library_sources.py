"""Source comparisons at the boundary between a library file and a live editor."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp.library_sources import compare


def encode(rows):
    return '\n'.join(json.dumps(dict(type=t,id=i))+'||'+json.dumps(fields)+'|' for (t,i),fields in rows.items())


@pytest.mark.parametrize('kind,doctype',[('symbol','SYMBOL'),('footprint','PCB'),('footprint','FOOTPRINT')])
@pytest.mark.parametrize('fault',[None,'x','nonzero','extra','false','type','uuid','new_id','removed','order'])
def test_only_empty_origin_and_record_order_are_optional(kind,doctype,fault):
    old={('DOCHEAD','h'):dict(docType=doctype,uuid='owned',updateTime=1),
         ('CANVAS','CANVAS'):dict(originX=0,originY=0),
         ('TEXT','t'):dict(x=0,value='A'),('LINE','l'):dict(startX=0,endX=1)}
    new=deepcopy(old)
    new.pop(('CANVAS','CANVAS'))
    new['DOCHEAD','h']['updateTime']=2
    if fault=='x':new['TEXT','t']['x']=1
    if fault=='nonzero':old['CANVAS','CANVAS']['originY']=2
    if fault=='extra':old['CANVAS','CANVAS']['units']='mm'
    if fault=='false':old['CANVAS','CANVAS']['originX']=False
    if fault=='type':new['DOCHEAD','h']['docType']='FOOTPRINT' if doctype=='PCB' else 'PCB'
    if fault=='uuid':new['DOCHEAD','h']['uuid']='other'
    if fault=='new_id':new['TEXT','other']=new.pop(('TEXT','t'))
    if fault=='removed':new.pop(('LINE','l'))
    if fault=='order':new['TEXT','t']=new.pop(('TEXT','t'))
    if fault in (None,'order'):
        for left,right in ((old,new),(new,old)):
            result=compare(encode(left),encode(right),kind,'owned')
            assert result['zero_canvas_omitted'] and result['records']==2 and result['reordered']==(fault=='order')
    else:
        with pytest.raises(ValueError):
            compare(encode(old),encode(new),kind,'owned')


@pytest.mark.parametrize('fault',[None,'style','name','owner','hidden','x','strikeout','type','missing','body'])
def test_pin_defaults_never_apply_to_live_drift_or_unrelated_records(fault):
    old={('DOCHEAD','h'):dict(docType='SYMBOL',uuid='owned'),('PART','part'):dict(title='unit'),
         ('PIN','pin'):dict(partId='part',length=20,x=0,y=30),
         ('ATTR','a'):dict(parentId='pin',partId='part',valueVisible=True,key='Pin Name',value='A',zIndex=None,x=1)}
    if fault=='missing':old['ATTR','a'].pop('zIndex')
    new=deepcopy(old)
    a=new['ATTR','a']
    a['zIndex']=1
    if fault=='style':a['strikeout']=False
    if fault=='name':a['value']='B'
    if fault=='owner':a['parentId']='part'
    if fault=='hidden':a['valueVisible']=False
    if fault=='x':a['x']=2
    if fault=='strikeout':a['strikeout']=True
    if fault=='type':a['zIndex']=True
    if fault=='body':new['PIN','pin']['x']=1
    args=encode(old),encode(new),'symbol','owned'
    with pytest.raises(ValueError):
        compare(*args)
    if fault in (None,'style'):
        assert compare(*args,pin_defaults=True)['pin_defaults']==1
    else:
        with pytest.raises(ValueError):
            compare(*args,pin_defaults=True)


def test_sheet_canvas_is_not_a_library_default():
    old={('DOCHEAD','h'):dict(docType='SCH_PAGE',uuid='sheet'),('CANVAS','CANVAS'):dict(originX=0,originY=0)}
    with pytest.raises(ValueError):
        compare(encode(old),encode({('DOCHEAD','h'):old['DOCHEAD','h']}),'sheet','sheet')
