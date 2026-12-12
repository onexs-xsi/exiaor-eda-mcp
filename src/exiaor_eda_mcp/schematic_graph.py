"""Page-scoped manufacturing-netlist projection and bounded local queries."""
from collections import defaultdict


def build_graph(snapshot):
    if snapshot.get('kind') not in ('sch', 'schematic'):
        raise ValueError('A schematic snapshot is required')
    netlist=snapshot.get('project_netlist')
    if not isinstance(netlist,dict) or not isinstance(netlist.get('components'),dict):
        raise ValueError('Snapshot has no manufacturing netlist; capture with include_semantics=True')
    ids={r['id'] for r in snapshot['records'] if r['type']=='COMPONENT'}
    parts={}; warnings=list(snapshot.get('warnings',[]))
    grouped=defaultdict(list)
    for component in snapshot.get('devices',[]):
        if component.get('PrimitiveId') in ids:grouped[component.get('UniqueId')].append(component)
    for c in snapshot.get('devices',[]):
        if c['PrimitiveId'] not in ids:continue
        uid=c.get('UniqueId');native=netlist['components'].get(uid)
        if uid in parts:continue
        if not uid or not native or native.get('props',{}).get('Designator')!=c.get('Designator'):
            warnings.append(f'No unambiguous manufacturing identity: {c.get("Designator") or c["PrimitiveId"]}')
            continue
        props=native.get('props',{});pins={}
        units=grouped[uid]
        if any(unit.get('Designator')!=c.get('Designator') for unit in units):
            warnings.append(f'Conflicting designators share manufacturing identity {uid}')
            continue
        runtime={};owners=defaultdict(list)
        for unit in units:
            for pin in unit.get('pins',[]):
                number=str(pin['PinNumber']);owners[number].append(unit['PrimitiveId'])
                if number in runtime and runtime[number].get('NoConnected')!=pin.get('NoConnected'):
                    warnings.append(f'Ambiguous no-connect state across units for {c.get("Designator")}.{number}')
                    runtime[number]={}
                elif number not in runtime:runtime[number]=pin
        multiunit=len(units)>1 or any(unit.get('SubPartName') for unit in units)
        if multiunit and not runtime:
            warnings.append(f'Multi-unit pin ownership was not measured for {c.get("Designator")}')
        for number,pin in native.get('pinInfoMap',{}).items():
            if multiunit and str(number) not in runtime:continue
            state=runtime.get(str(number),{})
            pins[str(number)]={'number':str(number),'name':pin.get('name',''),'net':pin.get('net') or '',
                               'nc':state.get('NoConnected'),'x':state.get('X'),'y':state.get('Y'),
                               'primitive_id':owners[str(number)][0] if len(owners[str(number)])==1 else None,
                               'primitive_ids':owners[str(number)]}
        parts[uid]={'id':uid,'primitive_id':c['PrimitiveId'] if len(units)==1 else None,'ref':c.get('Designator',''),
                    'units':[{'primitive_id':unit['PrimitiveId'],'subpart':unit.get('SubPartName'),
                              'pins':[str(pin['PinNumber']) for pin in unit.get('pins',[])]} for unit in units],
                    'manufacturer_part':props.get('Manufacturer Part',''),'supplier_id':props.get('Supplier Part',''),
                    'value':props.get('Value',''),'footprint':props.get('FootprintName',''),
                    'pins':pins}
    nets=defaultdict(list)
    for uid,c in parts.items():
        for n,p in c['pins'].items():
            if p['net']:nets[p['net']].append({'id':uid,'ref':c['ref'],'pin':n})
    external=defaultdict(int)
    for uid,c in netlist['components'].items():
        for number,pin in c.get('pinInfoMap',{}).items():
            if uid in parts and str(number) in parts[uid]['pins']:continue
            if pin.get('net') in nets:external[pin['net']]+=1
    if not parts:warnings.append('No page components could be mapped; coverage is incomplete')
    return {'document':snapshot['document'],'fingerprint':snapshot['fingerprint'],
            'scope':'current_page','parts':parts,'nets':dict(nets),'external_net_pin_counts':dict(external),
            'warnings':sorted(set(warnings)),
            'limits':['Other-page geometry and identities are not covered; external peers are counts only.']}


def query_graph(graph, refs=None, nets=None, hops=0, offset=0, limit=20, include_pins=False):
    if not 0<=hops<=2 or not 1<=limit<=50 or offset<0:raise ValueError('hops 0..2, limit 1..50 and offset >=0 required')
    refs=set(refs or []); requested_nets=set(nets or []);parts=graph['parts']
    selected={uid for uid,c in parts.items() if c['ref'] in refs}
    for net in requested_nets:selected.update(p['id'] for p in graph['nets'].get(net,[]))
    if not refs and not requested_nets:selected=set(parts)
    for _ in range(hops):
        adjacent={p['net'] for uid in selected for p in parts[uid]['pins'].values() if p['net']}
        selected.update(p['id'] for net in adjacent for p in graph['nets'].get(net,[]))
    ordered=sorted(selected,key=lambda uid:(parts[uid]['ref'],uid));rows=[]
    for uid in ordered[offset:offset+limit]:
        c=parts[uid];row={k:v for k,v in c.items() if k!='pins'}
        row.update(pin_count=len(c['pins']),nets=sorted({p['net'] for p in c['pins'].values() if p['net']}))
        if include_pins:row['pins']=list(c['pins'].values())[:200];row['pins_truncated']=len(c['pins'])>200
        rows.append(row)
    return {'document':graph['document'],'fingerprint':graph['fingerprint'],'scope':graph['scope'],
            'total':len(ordered),'offset':offset,'next_offset':offset+len(rows) if offset+len(rows)<len(ordered) else None,
            'items':rows,'missing_refs':sorted(refs-{c['ref'] for c in parts.values()}),
            'missing_nets':sorted(requested_nets-set(graph['nets'])),
            'external_net_pin_counts':{n:graph['external_net_pin_counts'].get(n,0) for n in requested_nets},
            'warnings':graph['warnings'],'freshness':'Stored snapshot; no claim of current live content.'}
