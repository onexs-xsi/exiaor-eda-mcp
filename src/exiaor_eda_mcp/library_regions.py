"""Native circular keepouts and board cutouts; dimensions supplied in mm."""
import math
from .text_patch import source_records

RULES = {'vias':3, 'tracks':5, 'fills':6, 'pours':7, 'planes':8, 'components':2}

def mechanical_device_inspection(assets):
    """A verified mechanical library asset has no electrical pin preflight."""
    import re
    symbol=assets.get('symbol',{}).get('persisted_export',{})
    footprint=assets.get('footprint',{}).get('persisted_export',{})
    if (symbol.get('verified') is not True or symbol.get('pin_count')!=0
        or footprint.get('verified') is not True or footprint.get('electrical_pad_count')!=0
        or not re.fullmatch('[a-f0-9]{64}',symbol.get('source_sha256',''))
        or not (footprint.get('npth_count',0)>0 or any(g.get('kind')=='FILL' and g.get('layer')==12 for g in footprint.get('graphics',[])))):
        raise ValueError('Mechanical device needs verified zero-contact symbol and physical hole exports')
    return {'supplierId':None,'source_sha256':symbol['source_sha256']}

def accepted_host_plan(plan, receipt):
    """Explicit, durable scope adjustment; the immutable requested plan is retained."""
    from copy import deepcopy
    from .store import fingerprint
    policy=(receipt or {}).get('native_limitations')
    if not policy:return plan
    if policy!={'via_keepout':'pcb_rule_required'}:
        raise ValueError('Unknown native limitation policy')
    spec=plan['spec']
    if spec.get('mechanical') is not True or not any('vias' in r.get('rules',[]) for r in spec.get('footprint',{}).get('keepouts',[])):
        raise ValueError('Native via limitation requires an explicit mechanical via keepout plan')
    result=deepcopy(plan);spec=result['spec']
    for row in spec['footprint']['keepouts']:
        if 'vias' in row['rules']:
            row['rules'].remove('vias')
            if not row['rules']:raise ValueError('Cannot save an empty keepout after scope adjustment')
    spec['description']='Mechanical hole/cutout with native track/fill/pour/plane keepout. Via exclusion requires PCB native local spacing rules; edge/corner notches require board-outline conversion. Ordinary library placement does not automatically configure these PCB operations.'
    result['original_spec_hash']=plan.get('spec_hash')
    result['spec_hash']=fingerprint(spec)
    result['limitations']=[*result.get('limitations',[]),spec['description']]
    return result

def host_blockers(spec):
    # EDA 4.1.78 drops VIA in its live region model, despite the decoder enum.
    # Do not silently replace this independent requirement with TRACK.
    if any('vias' in row.get('rules',[]) for row in spec.get('footprint',{}).get('keepouts',[])):
        return ['Current EDA host cannot persist or enforce keepout rule vias; creation is blocked before native writes']
    return []

def normalize_regions(fp):
    from .library_spec import number
    out={}
    for kind in ('cutouts','keepouts'):
        if kind not in fp:continue
        values=fp[kind]
        if not isinstance(values,list) or len(values)>32:raise ValueError('At most 32 circular regions are supported')
        result=[]
        for value in values:
            allowed={'x','y','diameter'} | ({'rules'} if kind=='keepouts' else set())
            if not isinstance(value,dict) or set(value)!=allowed:raise ValueError('Circular regions require exact coordinates, diameter and keepout rules')
            row={k:number(value.get(k),kind+'.'+k,.1 if k=='diameter' else -1000,100 if k=='diameter' else 1000) for k in ('x','y','diameter')}
            if kind=='keepouts':
                rules=value['rules']
                if not isinstance(rules,list) or not rules or any(not isinstance(r,str) or r not in RULES for r in rules) or len(set(rules))!=len(rules):raise ValueError('Invalid or duplicate keepout rules')
                row['rules']=sorted(rules)
            if row in result:raise ValueError('Duplicate circular region')
            result.append(row)
        out[kind]=result
    return out

def planned(fp):
    from .library_spec import MIL
    from .library_apertures import planned_apertures
    out=[]
    for group,kind in [('cutouts','FILL'),('keepouts','REGION')]:
        for v in fp.get(group,[]):
            out.append({'kind':kind,'layer':12,'width':.2 if kind=='REGION' else 1.,'paths':[['CIRCLE',v['x']*MIL,v['y']*MIL,v['diameter']*MIL/2]],
                        **({'rules':sorted(RULES[r] for r in v['rules'])} if kind=='REGION' else {'fill_mode':0})})
    return out+planned_apertures(fp)

def editor_regions(source):
    out=[]
    for row in source_records(source):
        kind=row['key'][0]
        if kind not in {'FILL','REGION'}:continue
        p=row['properties']
        native_rules={'VIA':3,'TRACK':5,'FILL':6,'COPPER':7,'PLANE':8,'COMPONENT':2}
        rules=p.get('prohibitType')
        if kind=='REGION' and (not isinstance(rules,list) or not rules or any(not isinstance(r,str) or r not in native_rules for r in rules) or len(set(rules))!=len(rules)):
            raise ValueError('Unknown, duplicate or malformed native prohibition rules')
        out.append({'kind':kind,'layer':p.get('layerId'),'width':p.get('width'),'paths':p.get('path'),
                    **({'rules':sorted(native_rules[r] for r in rules),
                        'region_type':p.get('regionType')} if kind=='REGION' else {'fill_mode':0 if p.get('fillStyle')=='SOLID' else None})})
    return out

def verify_regions(fp,actual,prefix=False,exported=False):
    from .library_apertures import verify_apertures
    expected=planned(fp)
    if len(actual)>len(expected) or (not prefix and len(actual)!=len(expected)):raise ValueError('Native region count differs')
    for a,e in zip(actual,expected):
        if e['layer']!=12:continue
        if a.get('kind')!=e['kind'] or a.get('layer')!=12:raise ValueError('Native region kind/layer differs')
        if e['kind']=='REGION' and (a.get('rules')!=e['rules'] or a.get('region_type','PROHIBIT')!='PROHIBIT'):raise ValueError('Native keepout rules differ')
        if e['kind']=='FILL' and a.get('fill_mode')!=0:raise ValueError('Native cutout mode differs')
        width=e['width']/(10 if exported and e['kind']=='FILL' else 1)
        if not isinstance(a.get('width'),(float,int)) or isinstance(a['width'],bool) or not math.isfinite(a['width']) or abs(a['width']-width)>.0002:raise ValueError('Native region boundary width differs')
        paths=a.get('paths')
        if not isinstance(paths,list) or len(paths)!=1 or not isinstance(paths[0],list) or len(paths[0])!=4 or paths[0][0]!='CIRCLE':raise ValueError('Native circular region path differs')
        if any(not isinstance(v,(float,int)) or isinstance(v,bool) or not math.isfinite(v) or abs(v-w)>.0002 for v,w in zip(paths[0][1:],e['paths'][0][1:])):raise ValueError('Native region dimensions differ')
    mechanical_count=len(fp.get('cutouts',[]))+len(fp.get('keepouts',[]))
    verify_apertures(fp,actual[mechanical_count:],prefix=prefix,exported=exported)
    return len(actual)


def append_native_region(source,region,identity):
    """Append one exact current-host region, preserving all pre-existing bytes."""
    import json
    rows=source_records(source)
    if region['kind']!='REGION':
        raise ValueError('Region source identity is not new')
    if any(row['header'].get('id')==identity for row in rows):raise ValueError('Region source identity already exists')
    native={2:'COMPONENT',3:'VIA',5:'TRACK',6:'FILL',7:'COPPER',8:'PLANE'}
    ticket=max((r['header'].get('ticket',0) for r in rows),default=0)+1
    header={'type':'REGION','ticket':ticket,'id':identity}
    props={'groupId':0,'layerId':12,'width':region['width'],'prohibitType':[native[r] for r in region['rules']],
           'path':region['paths'],'locked':False,'zIndex':-1,'name':'','regionType':'PROHIBIT'}
    suffix=json.dumps(header,separators=(',',':'))+'||'+json.dumps(props,separators=(',',':'))
    base=source.rstrip('\r\n')
    result=base+('\n' if base.endswith('|') else '|\n')+suffix
    source_records(result)
    return result
