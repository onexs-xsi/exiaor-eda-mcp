"""Read a bounded native archive into the supported public-primitive workflow.

This is a geometry reconstruction for the documented subset, not a lossless
arbitrary-library importer. Unsupported geometry fails before any EDA write.
"""
import hashlib
from pathlib import Path
import re

from .library_export import _members, _json, _source, inspect_library_export


def file_spec(path, sha256, name, source):
    candidate = Path(path)
    if not candidate.is_absolute() or candidate.is_symlink() or candidate.suffix.lower() != '.elibz':
        raise ValueError('Provide an absolute native .elibz file path')
    if not re.fullmatch(r'[a-f0-9]{64}',sha256 or ''):
        raise ValueError('Expected file SHA-256 is required')
    if not candidate.is_file() or not 100 <= candidate.stat().st_size <= 12*1024*1024:
        raise ValueError('Native library file is missing or outside the bounded size')
    raw=candidate.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=sha256:
        raise ValueError('Native library file changed; SHA-256 differs')
    members=_members(raw)
    if 'device.json' not in members:
        raise ValueError('This importer currently supports a single-device native archive')
    metadata=_json(members['device.json'].decode('utf-8-sig'))
    devices=metadata.get('devices',{})
    if not isinstance(devices,dict) or len(devices)!=1:
        raise ValueError('Provide exactly one device in the native archive')
    uuid,device=next(iter(devices.items()))
    inspected=inspect_library_export(raw,'device',uuid,device.get('path'))
    attrs=device['attributes'];symbol=inspected['associations']['symbol'];foot=inspected['associations'].get('footprint')
    if not foot:
        raise ValueError('A complete device symbol and footprint are required')
    if len(symbol['parts'])!=1:
        raise ValueError('Multipart symbols are not supported by this geometry importer')
    _,rows=_source(members,'symbol',attrs['Symbol'])
    unsupported={r[0] for r in rows}-{'DOCTYPE','HEAD','PART','PIN','ATTR','FONTSTYLE','LINESTYLE','RECT'}
    rects=[r for r in rows if r[0]=='RECT']
    if unsupported or len(rects)!=1 or len(rects[0])!=11:
        raise ValueError('Unsupported symbol graphics; requires one axis-aligned rectangular body')
    r=rects[0];x1,y1,x2,y2=r[2:6]
    if (not all(type(v) in (int,float) for v in (x1,y1,x2,y2))
            or abs(x1+x2)>1e-6 or abs(y1+y2)>1e-6 or r[6:9]!=[0,0,0]):
        raise ValueError('Symbol body is not the supported centered rectangle')
    width,height=abs(x2-x1),abs(y2-y1)
    part=symbol['parts'][0]
    pin_ids={p['id'] for p in part['pins']}
    for row in rows:
        if row[0]=='ATTR' and (row[2] in pin_ids and row[3] not in {'NAME','NUMBER','Pin Type'}
                or row[2] not in pin_ids and not (len(row)==12 and row[2]=='' and row[3]=='Symbol' and row[5:7]==[0,0])):
            raise ValueError('Unsupported symbol attribute; annotations cannot be discarded')
        if row[0]=='PIN' and (len(row)!=11 or row[2]!=1 or row[3] is not None or row[9:11]!=[0,0]):
            raise ValueError('Unsupported symbol pin shape/visibility flags')
    pins=[];lengths=set()
    for pin in part['pins']:
        rotation=float(pin['rotation'])%360
        side={0:'left',180:'right',90:'bottom',270:'top'}.get(rotation)
        if not side:
            raise ValueError('Unsupported nonorthogonal symbol pin')
        length=pin['length'];lengths.add(length)
        expected={'left':(-width/2-length,pin['y']),'right':(width/2+length,pin['y']),
                  'top':(pin['x'],height/2+length),'bottom':(pin['x'],-height/2-length)}[side]
        if abs(pin['x']-expected[0])>1e-6 or abs(pin['y']-expected[1])>1e-6:
            raise ValueError('Symbol pins do not meet the body edge; source must be represented explicitly')
        pins.append({'number':pin['number'],'name':pin['name'],'type':pin['type'],'side':side,
                     'offset':pin['y'] if side in ('left','right') else pin['x']})
    if len(lengths)!=1:
        raise ValueError('Mixed pin lengths are not supported by this geometry importer')
    _,frows=_source(members,'footprint',attrs['Footprint'])
    allowed={'DOCTYPE','HEAD','CANVAS','LAYER','LAYER_PHYS','ACTIVE_LAYER','RULE','RULE_TEMPLATE','PREFERENCE','ATTR','PAD'}
    if set(r[0] for r in frows)-allowed or foot['graphics_count']:
        raise ValueError('Unsupported footprint graphics; this importer supports pads and holes without graphic loss')
    for row in frows:
        if row[0]=='PAD' and (len(row)!=22 or row[2:4]!=[0,''] or row[17:21]!=[None,None,None,None] or row[21]!=0):
            raise ValueError('Unsupported footprint pad settings')
        if row[0]=='ATTR' and not (len(row)==22 and row[3]=='' and row[7]=='Footprint' and row[9:11]==[0,0]):
            raise ValueError('Unsupported footprint attribute; annotations cannot be discarded')
    if any(not n.endswith(('.json','.esym','.efoo')) for n in members):
        raise ValueError('Attached resources are not supported by this geometry importer')
    pads=[];holes=[]
    for pad in foot['pads']:
        shape=pad['pad'];hole=pad['hole']
        if (pad['special_pad'] or any(pad[k] for k in ('hole_offset_x','hole_offset_y','hole_rotation'))
                or pad['pad_type']!=0 or shape[0] not in ('RECT','ELLIPSE')
                or shape[0]=='RECT' and len(shape)==4 and shape[3]!=0):
            raise ValueError('Unsupported special/offset/rounded footprint pad')
        if hole and (hole[0]!='ROUND' or abs(hole[1]-hole[2])>1e-8):
            raise ValueError('Unsupported nonround footprint hole')
        if not pad['number']:
            if not hole or pad['plated'] or pad['layer']!=12 or shape[0]!='ELLIPSE' or shape[1:3]!=hole[1:3]:
                raise ValueError('Unsupported mechanical hole geometry')
            holes.append({'x':pad['x']*.0254,'y':pad['y']*.0254,'diameter':hole[1]*.0254})
            continue
        if (hole and (pad['layer']!=12 or not pad['plated'])) or (not hole and pad['layer']!=1):
            raise ValueError('Only plated through holes and top SMD pads are supported')
        item={'number':pad['number'],'x':pad['x']*.0254,'y':pad['y']*.0254,
              'width':shape[1]*.0254,'height':shape[2]*.0254,'rotation':pad['rotation'],
              'kind':'tht' if hole else 'smd','shape':'rect' if shape[0]=='RECT' else 'ellipse'}
        if hole:item['drill']=hole[1]*.0254
        pads.append(item)
    spec={'kind':'device','name':name,'source':source,'classification':['exiaor-eda-mcp'],
          'designator':str(attrs.get('Designator','U?')).rstrip('?'),
          'symbol':{'pins':pins,'width':width,'height':height,'pin_length':next(iter(lengths))},
          'footprint':{'pads':pads,'holes':holes}}
    return {'spec':spec,'archive_sha256':sha256,'source_asset_uuid':uuid,
            'model_binding_required':bool(attrs.get('3D Model')),'mesh_in_archive':False,
            'source_model_reference':attrs.get('3D Model'),
            'limitations':['Geometry reconstructed with official primitives; native font/style defaults apply',
                           '3D model UUIDs are account/library references; import STEP and bind explicitly']}


def file_plan(w,p):
    result=file_spec(p['path'],p['sha256'],p['name'],p['source'])
    proof=w.store.save('library-file-source',{'path':p['path'],'sha256':p['sha256'],**result})
    planned=w.library_plan({'library_uuid':p['library_uuid'],'spec':result['spec']})
    return {**planned,**{k:v for k,v in result.items() if k!='spec'},'source_artifact_id':proof,
            'next_tool':'library_apply'}
