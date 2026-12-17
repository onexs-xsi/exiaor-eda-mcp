"""Bounded evidence for flat and ambiguous V3 sheet structures. Never join by coordinates alone."""
from collections import Counter, defaultdict
import re

from . import eprj3


def segments(rows, budget=100000):
    """Measure horizontal and vertical junctions, keeping coincident wire groups separate."""
    horizontal, vertical = [], []
    diagonal = invalid = 0
    edges = defaultdict(set)
    contacts = defaultdict(set)
    for row in rows.get('LINE', {}).values():
        owner = row.get('lineGroup')
        if owner not in rows.get('WIRE', {}):
            continue
        x,y,u,v = (row[k] for k in ('startX','startY','endX','endY'))
        if x == u and y == v:
            invalid += 1
            continue
        if x != u and y != v:
            diagonal += 1
            continue
        if x == u:
            vertical.append((x,min(y,v),max(y,v),owner))
            direction = 'u' if y < v else 'd'
            reverse = 'd' if y < v else 'u'
        else:
            horizontal.append((y,min(x,u),max(x,u),owner))
            direction = 'r' if x < u else 'l'
            reverse = 'l' if x < u else 'r'
        edges[x,y,owner].add(direction)
        edges[u,v,owner].add(reverse)
        contacts[x,y].add(owner)
        contacts[u,v].add(owner)
    exhausted = len(horizontal)*len(vertical) > budget
    crossings = set()
    if not exhausted:
        for x,b,t,g in vertical:
            for y,l,r,h in horizontal:
                if not (b <= y <= t and l <= x <= r):
                    continue
                if b < y < t and l < x < r:
                    crossings.add((x,y))
                    continue
                if g != h:
                    contacts[x,y].update((g,h))
                elif l < x < r:
                    edges[x,y,g].update(('r','l'))
                elif b < y < t:
                    edges[x,y,g].update(('u','d'))
    branches = sorted({(x,y) for (x,y,_), dirs in edges.items() if len(dirs) >= 3})
    conflicts = sorted(pos for pos,groups in contacts.items() if len(groups) > 1)
    return dict(branch_count=len(branches), branches=branches[:50], crossing_count=len(crossings),
                crossings=sorted(crossings)[:50], ambiguous_contacts=len(conflicts),
                contact_points=conflicts[:50], pair_limit=exhausted, diagonal=diagonal, degenerate=invalid,
                complete=not (exhausted or diagonal or invalid))


def _source(meta):
    value = meta.get('source')
    if isinstance(value, str) and re.fullmatch(r'[0-9A-Fa-f]{16,64}\|[0-9A-Fa-f]{16,64}', value):
        return value
    return None


def footprint(part, attributes, docs):
    device = eprj3._meta(docs.get('DEVICE', {}).get(part['device'], {}))
    symbol = eprj3._meta(docs.get('SYMBOL', {}).get(part['symbol'], {}))
    key = attributes.get('Footprint') or device.get('attributes', {}).get('Footprint')
    if not isinstance(key, str):
        key = None
    lib = docs.get('FOOTPRINT', {}).get(key, {})
    meta = eprj3._meta(lib)
    pins = Counter(pin['number'] for pin in part['pins'])
    pads = Counter(str(pad['num']) for pad in lib.get('PAD', {}).values()
                   if type(pad.get('num')) in (int,str) and str(pad['num']).strip())
    unmatched = sorted(pins.keys()-pads.keys())
    extra = sorted(pads.keys()-pins.keys())
    duplicated = sorted(k for k,v in pins.items() if v>1)
    ambiguous = sorted(k for k,v in pads.items() if v>1)
    return dict(ref=part['ref'], name=meta.get('title'), device_source=_source(device),
                symbol_source=_source(symbol), footprint_source=_source(meta),
                pins=len(pins), pads=len(pads), missing_pads=unmatched, extra_pads=extra,
                repeated_pins=duplicated, repeated_pads=ambiguous,
                one_to_one=bool(pins and '' not in pins and not (unmatched or extra or duplicated or ambiguous)))


def scan(report, files):
    results = []
    refs, units = defaultdict(list), defaultdict(list)
    local = defaultdict(set)
    for page in report['pages']:
        group, uid = page['schematic'], page['id']
        docs = eprj3._documents(files[page['file']])
        rows = docs['SCH_PAGE'][uid]
        attrs = eprj3._attrs(rows, {'Global Net Name','Name','Unique ID','Symbol','Footprint'})
        owners, ambiguous, footprints = {}, set(), []
        flags = Counter()
        for part in page['components']:
            ref, pid = part['ref'], part['id']
            refs[group,ref].append(uid)
            footprints.append(footprint(part, attrs[pid], docs))
            if instance := attrs[pid].get('Unique ID'):
                units[group,instance].append(dict(ref=ref, document_id=uid,
                                                 unit=rows['COMPONENT'][pid].get('partId')))
            for pin in part['pins']:
                key = pid+'-'+pin['id']
                if key in owners:
                    ambiguous.add(key)
                owners[key] = ref+'.'+pin['number']
        nc = []
        unresolved = 0
        for field in rows.get('ATTR',{}).values():
            if field.get('key') == 'NO_CONNECT' and field.get('value') == 'yes':
                key = field.get('parentId')
                if key not in owners or key in ambiguous:
                    unresolved += 1
                else:
                    nc.append(owners[key])
        for pid in rows.get('COMPONENT',{}):
            data = attrs[pid]
            kind = eprj3._meta(docs['SYMBOL'].get(data.get('Symbol'),{})).get('docType')
            if kind in (18,19) or data.get('Global Net Name'):
                label = data.get('Global Net Name') or data.get('Name')
                if label:
                    flags[label] += 1
        for wire in page['wires']:
            if wire['net'] and wire['net'] not in flags:
                local[group,wire['net']].add(uid)
        evidence = segments(rows)
        results.append(dict(document_id=uid, schematic_id=group, wires=evidence,
                            footprints=footprints, nc=sorted(nc), unresolved_nc=unresolved,
                            buses=len(rows.get('BUS',{})), entries=len(rows.get('BUS_ENTRY',{})),
                            ports=len(rows.get('PORT',{})), markers=dict(flags)))
    repeated = [dict(schematic_id=g, ref=ref, pages=docs) for (g,ref),docs in sorted(refs.items()) if len(docs)>1]
    shared = [dict(schematic_id=g, units=items) for (g,_),items in units.items() if len(items)>1]
    names = [dict(schematic_id=g,net=n,pages=sorted(uids)) for (g,n),uids in sorted(local.items()) if len(uids)>1]
    review = bool(repeated or shared or names or any(
        any(not f['one_to_one'] for f in item['footprints']) or
        item['buses'] or item['entries'] or item['ports'] or item['unresolved_nc'] or
        item['wires']['ambiguous_contacts'] or item['wires']['crossing_count'] or not item['wires']['complete']
        for item in results))
    return dict(pages=results, duplicate_references=repeated, shared_instances=shared,
                repeated_unmarked_nets=names, review_required=review,
                scope='Same-group segment evidence only. Review crossings, buses, hierarchy and shared units separately.')
