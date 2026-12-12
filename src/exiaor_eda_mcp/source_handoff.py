"""Preserve current-host device references and hidden wire names on SCH reload.

Null DeviceName caches are not safe inputs to 4.1.99's source loader: it
empties the redundant Device ATTR while runtime/netlist references remain.
Fill that cache from an independent native reference; authenticate both forms. Restore only proven false->true NET display drift after the load.
No geometry, net values or unknown serializer changes are accepted.
"""
from copy import deepcopy
import json
import re


def _rows(source):
    from .text_patch import source_records
    return source_records(source)


def _text(rows):
    return '|\n'.join(r['raw'] for r in rows) + '|\n'


def _replace(row):
    row['raw']=row['header_text']+'||'+json.dumps(row['properties'],ensure_ascii=False,separators=(',',':'))


def hydrate_device_caches(source, components):
    """Use exact native UUID/library/name identities, never a guessed part name."""
    rows=_rows(source)
    native={c['PrimitiveId']:c for c in components}
    owners={r['key'][1] for r in rows if r['key'][0]=='COMPONENT'}
    if len(native)!=len(components) or owners!=native.keys():
        raise ValueError('Source handoff needs complete independent component coverage')
    devices={}
    for r in rows:
        p=r['properties']
        if r['key'][0]=='ATTR' and p.get('key')=='Device':
            owner=p.get('parentId')
            if owner in devices:raise ValueError('Ambiguous source Device attributes')
            devices[owner]=p.get('value')
    changes=[]
    for r in rows:
        if r['key'][0]!='COMPONENT':continue
        p=r['properties'];attrs=p.get('attrs');key=r['key'][1]
        if not isinstance(attrs,dict) or 'DeviceName' not in attrs:continue
        value=devices.get(key)
        cache=json.loads(attrs['DeviceName']) if isinstance(attrs['DeviceName'],str) else None
        if not value and isinstance(cache,dict):value=cache.get('uuid')
        if not value:continue
        ref=native[key].get('Component')
        if (not isinstance(ref,dict) or ref.get('uuid')!=value
                or not isinstance(ref.get('name'),str)
                or not re.fullmatch(r'(?:[a-f0-9]{16}|[a-f0-9]{32})',value)
                or not isinstance(ref.get('libraryUuid'),str) or not ref['libraryUuid']):
            raise ValueError('Source Device lacks an exact independent native association')
        hydrated=attrs['DeviceName'] is None
        if hydrated:
            attrs['DeviceName']=json.dumps({'name':ref['name'],'source':'','uuid':value},ensure_ascii=False,separators=(',',':'))
            _replace(r)
        changes.append({'primitive_id':key,'reference':deepcopy(ref),'hydrated':hydrated})
    return _text(rows),changes


async def prepare(w,p,source):
    # Preserve simple/older sources without optional cache records; their strict
    # source comparison still applies. Current-host null caches require coverage.
    if not any(r['key'][0]=='COMPONENT' and isinstance(r['properties'].get('attrs'),dict)
               and 'DeviceName' in r['properties']['attrs'] for r in _rows(source)):
        return source,[]
    return hydrate_device_caches(source,await w.api(p,'sch_PrimitiveComponent.getAll'))


def display_repairs(expected, actual, verifier=None):
    """Authenticate the entire record set before allowing any corrective write."""
    wanted={r['key']:r['properties'] for r in _rows(expected)}
    observed=_rows(actual);got={r['key']:r['properties'] for r in observed}
    if wanted.keys()!=got.keys():raise ValueError('Source handoff changed record identities')
    wires={key[1] for key in wanted if key[0]=='WIRE'}
    repairs=[]
    for key,left in wanted.items():
        right=deepcopy(got[key]);old=deepcopy(left)
        if key[0]=='DOCHEAD':
            for f in ('client','updateTime','version'):old.pop(f,None);right.pop(f,None)
        if (key[0]=='ATTR' and old.get('key')=='NET' and old.get('parentId') in wires
                and old.get('valueVisible') is False and right.get('valueVisible') is True):
            right['valueVisible']=False;repairs.append(key[1])
        if verifier is None and old!=right:raise ValueError(f'Unrequested source handoff change: {key}')
    if verifier:
        for row in observed:
            if row['key'][1] in repairs:
                row['properties']['valueVisible']=False;_replace(row)
        verifier(expected,_text(observed))
    return repairs


def effective_device_source(expected,actual,references,components):
    """Authenticate the current host's redundant Device ATTR representation.

    A blank ATTR is accepted only with an exact full DeviceName cache and an
    unchanged independently captured native UUID/library/name reference. The
    native manufacturing netlist remains a separate final acceptance check.
    """
    rows=_rows(expected);observed={r['key']:r for r in _rows(actual)}
    native={c['PrimitiveId']:c for c in components};proof={r['primitive_id']:r['reference'] for r in references}
    parents={r['key'][1]:r['properties'] for r in rows if r['key'][0]=='COMPONENT'}
    defaults=[]
    for row in rows:
        p=row['properties'];got=observed.get(row['key'],{}).get('properties',{})
        # 4.1.99 materializes the A3 frame's derived Symbol position on reload.
        # Authenticate its exact attribute pose and independent native identity;
        # arbitrary symbolPos changes still fail the complete-source verifier.
        if (row['key'][0]=='ATTR' and p.get('key')=='Symbol'
                and p.get('symbolPos') is None and isinstance(got.get('symbolPos'),dict)):
            owner=p.get('parentId');ref=proof.get(owner);part=native.get(owner,{})
            pose={k:p.get(k) for k in ('x','y','rotation')}
            if (ref and ref==part.get('Component') and ref.get('name')=='Sheet-Symbol_A3'
                    and part.get('Symbol',{}).get('uuid')==p.get('value')
                    and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in pose.values())
                    and got['symbolPos']==pose):
                p['symbolPos']=deepcopy(pose);_replace(row)
                defaults.append({'attribute_id':row['key'][1],'primitive_id':owner,
                                 'field':'symbolPos','derived_pose':pose,'reference':deepcopy(ref)})
        if row['key'][0]!='ATTR' or p.get('key')!='Device' or not p.get('value') or got.get('value')!='':continue
        owner=p.get('parentId');ref=proof.get(owner)
        if not ref or native.get(owner,{}).get('Component')!=ref or p['value']!=ref.get('uuid'):
            raise ValueError('Blank Device ATTR lacks unchanged independent native identity')
        wanted={'name':ref['name'],'source':'','uuid':ref['uuid']}
        for source in (parents.get(owner,{}),observed.get(('COMPONENT',owner),{}).get('properties',{})):
            raw=(source.get('attrs') or {}).get('DeviceName')
            from .text_patch import _object
            if not isinstance(raw,str) or json.loads(raw,object_pairs_hook=_object)!=wanted:
                raise ValueError('Blank Device ATTR lacks an exact verified DeviceName cache')
        p['value']='';_replace(row);defaults.append({'attribute_id':row['key'][1],'primitive_id':owner,'reference':deepcopy(ref)})
    return _text(rows),defaults


async def finish(w,p,expected,after,verifier=None,references=()):
    components=await w.api(p,'sch_PrimitiveComponent.getAll') if references else []
    effective,defaults=effective_device_source(expected,after['source'],references,components)
    repairs=display_repairs(effective,after['source'],verifier)
    for aid in repairs:
        await w.api(p,'sch_PrimitiveAttribute.modify',[aid,{'valueVisible':False}])
        observed=await w.api(p,'sch_PrimitiveAttribute.get',[aid])
        if not isinstance(observed,dict) or observed.get('ValueVisible') is not False:
            raise ValueError('Hidden NET display repair has no independent readback')
    if repairs:after=await w.capture(p)
    if display_repairs(effective,after['source'],verifier):raise ValueError('Host did not retain hidden wire displays')
    return after,{'hidden_net_attributes':repairs,'device_attribute_representations':defaults,'complete_source_verified':True},effective


def reconcile_candidate(expected, actual, components):
    """Recover an observed partial TEXT handoff, never replay its TEXT edits.

    Only the exact 4.1.99 null-cache -> empty Device/display side effects are
    admitted. Current geometry/TEXT must equal the already-requested source.
    """
    wanted={r['key']:r for r in _rows(expected)};got={r['key']:r for r in _rows(actual)}
    if wanted.keys()!=got.keys():raise ValueError('Partial handoff record set changed')
    native={c['PrimitiveId']:c for c in components}
    wire_ids={k[1] for k in wanted if k[0]=='WIRE'}
    devices={r['properties'].get('parentId'):r['properties'].get('value') for k,r in wanted.items()
             if k[0]=='ATTR' and r['properties'].get('key')=='Device'}
    for key,row in wanted.items():
        left=deepcopy(row['properties']);right=deepcopy(got[key]['properties'])
        if key[0]=='DOCHEAD':
            for f in ('client','updateTime','version'):left.pop(f,None);right.pop(f,None)
        if key[0]=='COMPONENT' and isinstance(left.get('attrs'),dict) and left['attrs'].get('DeviceName') is None:
            a=right.get('attrs');raw=a.get('DeviceName') if isinstance(a,dict) else None
            if isinstance(raw,str):
                cache=json.loads(raw);ref=native.get(key[1],{}).get('Component',{})
                if (cache=={'name':'','source':'','uuid':devices.get(key[1])}
                        and ref.get('uuid')==devices.get(key[1])):a['DeviceName']=None
        if key[0]=='ATTR':
            if left.get('key')=='Device' and right.get('value')=='' and left.get('value'):
                owner=left.get('parentId');ref=native.get(owner,{}).get('Component',{})
                parent=wanted.get(('COMPONENT',owner),{}).get('properties',{})
                raw=(parent.get('attrs') or {}).get('DeviceName')
                cache=json.loads(raw) if isinstance(raw,str) else None
                if ref.get('uuid')==left['value'] and (raw is None or cache=={'name':ref.get('name'),'source':'','uuid':ref.get('uuid')}):
                    right['value']=left['value']
            if (left.get('key')=='NET' and left.get('parentId') in wire_ids
                    and left.get('valueVisible') is False and right.get('valueVisible') is True):right['valueVisible']=False
        if left!=right:raise ValueError(f'Partial handoff has an unrelated change: {key}')
    return hydrate_device_caches(expected,components)
