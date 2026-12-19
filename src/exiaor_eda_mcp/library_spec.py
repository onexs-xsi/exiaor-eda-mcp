"""Bounded library specifications; millimetres for footprints, 10 mil for symbols."""
from copy import deepcopy
from html import escape
import math
import re

from shapely.geometry import Point, box, LineString
from shapely.affinity import rotate
from .symbol_design import ground_or_nc, group_steps, label_width

MIL = 1000 / 25.4
PIN_TYPES = {'IN', 'OUT', 'BI', 'Passive', 'Power', 'Ground', 'HIZ', 'Undefined', 'Open Collector', 'Open Emitter', 'Terminator'}


def number(value, field, low=-1000, high=1000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{field} must be finite in [{low}, {high}]')
    return float(value)


def text(value, field, limit=80):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f'{field} requires 1..{limit} printable characters')
    return value.strip()


def reference(value):
    if not isinstance(value, dict) or set(value) != {'uuid', 'libraryUuid'}:
        raise ValueError('An existing association requires exactly uuid and libraryUuid')
    return {key: text(value[key], key, 128) for key in value}


def pad_shape(p):
    x, y, w, h = p['x'], p['y'], p['width'], p['height']
    if p['shape'] == 'ellipse':
        from shapely.affinity import scale
        shape = scale(Point(x, y).buffer(1, quad_segs=32), w/2, h/2, origin=(x, y))
    elif p['shape'] == 'oval':
        shape = capsule(x, y, w, h)
    else:
        radius = p.get('corner_radius', 0)
        shape = box(x-w/2+radius, y-h/2+radius, x+w/2-radius, y+h/2-radius)
        if radius:
            shape = shape.buffer(radius, quad_segs=64)
    return rotate(shape, p['rotation'], origin=(x, y))


def capsule(x, y, width, height):
    """A true obround (not an ellipse), including the circular limiting case."""
    if width >= height:
        points = [(x-(width-height)/2,y),(x+(width-height)/2,y)]
    else:
        points = [(x,y-(height-width)/2),(x,y+(height-width)/2)]
    return LineString(points).buffer(min(width,height)/2,quad_segs=64)


def hole_shape(p):
    if p.get('slot'):
        s=p['slot']
        return rotate(capsule(p['x'],p['y'],s['length'],s['width']),
                      p['rotation']+s['rotation'],origin=(p['x'],p['y']))
    return Point(p['x'],p['y']).buffer(p['drill']/2,quad_segs=64)


def footprint_lines(f):
    return ([{'layer':3,'width':.15,'points':line} for line in f['silk']]
            + f.get('lines',[]))


def pad_layer(p):
    return 12 if p['kind']=='tht' else (2 if p.get('side')=='bottom' else 1)


def validate_spec(raw):
    if not isinstance(raw, dict):
        raise ValueError('spec must be an object')
    allowed = {'kind', 'name', 'description', 'classification', 'designator', 'source', 'symbol', 'footprint', 'symbol_ref', 'footprint_ref', 'copy_from', 'mechanical'}
    if set(raw) - allowed:
        raise ValueError(f'Unknown specification fields: {sorted(set(raw)-allowed)}')
    spec = deepcopy(raw)
    kind = spec.get('kind', 'device')
    if kind not in {'device', 'symbol', 'footprint'}:
        raise ValueError('kind must be device, symbol or footprint')
    mechanical = spec.get('mechanical', False)
    if not isinstance(mechanical, bool):raise ValueError('mechanical must be boolean')
    spec['kind'] = kind
    spec['name'] = text(spec.get('name'), 'name')
    spec['description'] = text(spec.get('description') or spec['name'], 'description', 2000)
    spec['source'] = text(spec.get('source'), 'source / dimensional provenance', 2000)
    classification = spec.get('classification', ['exiaor-eda-mcp', 'Custom'])
    if not isinstance(classification, list) or len(classification) > 2:
        raise ValueError('classification must contain at most two names: primary and secondary')
    spec['classification'] = [text(v, 'classification', 80) for v in classification]
    spec['designator'] = text(spec.get('designator', 'U'), 'designator', 12)
    if not re.fullmatch('[A-Za-z][A-Za-z0-9_]*', spec['designator']):
        raise ValueError('designator must be a letter prefix such as J or U')
    for asset in ('symbol', 'footprint'):
        # Workflows distinguish newly generated geometry by key presence. Do not
        # retain an optional null or accept a false-like malformed definition.
        if asset in spec:
            if spec[asset] is None:
                spec.pop(asset)
            elif not isinstance(spec[asset], dict) or not spec[asset]:
                raise ValueError(f'{asset} requires a nonempty geometry object')
        if spec.get(asset) is not None and spec.get(asset+'_ref') is not None:
            raise ValueError(f'Provide either {asset} or {asset}_ref, not both')
        if asset+'_ref' in spec:
            spec[asset+'_ref'] = reference(spec[asset+'_ref'])
    if 'copy_from' in spec:
        if kind == 'device':
            raise ValueError('copy_from supports only standalone symbol or footprint plans')
        if any(key in spec for key in ('symbol', 'footprint', 'symbol_ref', 'footprint_ref')):
            raise ValueError('copy_from is exclusive with new geometry and existing association references')
        spec['copy_from'] = reference(spec['copy_from'])
        return spec
    if kind == 'device' and not (spec.get('symbol') or spec.get('symbol_ref')):
        raise ValueError('A device requires a symbol or an existing symbol_ref')
    if kind in {'symbol', 'footprint'} and (not spec.get(kind) or any(k in spec for k in ({'symbol','footprint','symbol_ref','footprint_ref'}-{kind}))):
        raise ValueError(f'A {kind} plan requires only its own geometry')
    if spec.get('symbol'):
        s = spec['symbol']
        if not isinstance(s, dict) or set(s)-{'pins','width','height','pin_pitch','pin_length','top_pin_reason','bottom_pin_reason','fill_color'}:
            raise ValueError('symbol supports pins, width, height, pin_pitch, pin_length, top_pin_reason, bottom_pin_reason and fill_color')
        fill = {}
        if 'fill_color' in s:
            color = s['fill_color']
            if not isinstance(color, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
                raise ValueError('symbol.fill_color must be an opaque #RRGGBB color')
            fill['fill_color'] = color.lower()
        reasons = {key: text(s[key], key, 240) for key in ('top_pin_reason', 'bottom_pin_reason') if key in s}
        pins = s.get('pins')
        if not isinstance(pins, list) or not (0 if mechanical else 1) <= len(pins) <= 256:
            raise ValueError('symbol requires 1..256 pins')
        if mechanical and pins:raise ValueError('Mechanical symbol must have no electrical pins')
        pitch = number(s.get('pin_pitch', 10), 'pin_pitch', 10, 100)
        length = number(s.get('pin_length', 20), 'pin_length', 10, 100)
        if pitch % 5 or length % 5:
            raise ValueError('Symbol pitch and length must lie on the 5-unit grid')
        groups = {'left': [], 'right': [], 'top': [], 'bottom': []}
        seen = set()
        for p in pins:
            if not isinstance(p, dict) or set(p)-{'number','name','side','type','offset','group'}:
                raise ValueError('pin supports number, name, side, type, offset and group')
            n = text(p.get('number'), 'pin number', 20)
            if n in seen:
                raise ValueError('Duplicate symbol pin number; stacked pins are not supported in this version')
            seen.add(n)
            side = p.get('side', 'bottom' if ground_or_nc(p) else 'left')
            if side not in groups:
                raise ValueError('Pin side must be left, right, top or bottom')
            typ = p.get('type', 'Passive')
            if typ not in PIN_TYPES:
                raise ValueError(f'Unsupported pin type: {typ}')
            pin = {'number': n, 'name': text(p.get('name', n), 'pin name', 80), 'type': typ, 'side': side}
            if 'group' in p:
                pin['group'] = text(p['group'], 'pin.group', 40)
            if 'offset' in p:
                pin['offset'] = number(p['offset'], 'pin.offset', -2500, 2500)
                if pin['offset'] % 5:
                    raise ValueError('Pin offset must lie on the 5-unit grid')
            groups[side].append(pin)
        # Group gaps affect only automatic offsets. Explicit coordinates remain
        # authoritative, including legacy drawings without group metadata.
        spans = {side: sum(group_steps(values, pitch))+2*pitch if values else 0 for side, values in groups.items()}
        labels = {side: max((label_width(p['name']) for p in values), default=0) for side, values in groups.items()}
        automatic_width = 10*math.ceil(max(80, labels['left']+labels['right']+20, spans['top'], spans['bottom'])/10)
        automatic_height = 10*math.ceil(max(40, spans['left'], spans['right'], labels['top']+labels['bottom']+20)/10)
        for side, values in groups.items():
            required = 2 * (max((abs(p['offset']) for p in values if 'offset' in p), default=0) + 10)
            if side in {'top', 'bottom'}:
                automatic_width = max(automatic_width, required)
            else:
                automatic_height = max(automatic_height, required)
        width = number(s.get('width', automatic_width), 'symbol.width', 20, 5000)
        height = number(s.get('height', automatic_height), 'symbol.height', 20, 5000)
        if width % 10 or height % 10:
            raise ValueError('Symbol body dimensions must be multiples of 10')
        normalized = []
        for side, values in groups.items():
            if not values:
                continue
            span = height if side in {'left','right'} else width
            if not any('offset' in p for p in values) and spans[side] > span:
                raise ValueError(f'Symbol body is too small for {side} pins')
            # An even count at a 15/25/... pitch cannot be perfectly centred on
            # a 5-unit grid. Shift the whole group by at most 2.5 units, keeping
            # every successive interval equal to the requested pitch.
            steps = group_steps(values, pitch)
            start = round(sum(steps)/10)*5
            offsets = [p.get('offset', start-sum(steps[:i])) for i, p in enumerate(values)]
            if any('offset' in p for p in values) and any(abs(v) > span/2-10 for v in offsets):
                raise ValueError(f'{side} pin offset needs 10 units of corner clearance')
            if any(b-a < 10 for a,b in zip(sorted(offsets), sorted(offsets)[1:])):
                raise ValueError(f'{side} pins need at least 10 units of separation')
            for i, p in enumerate(values):
                offset = offsets[i]
                x,y,rotation = {'left':(-width/2-length,offset,0),'right':(width/2+length,offset,180),
                                'top':(offset,height/2+length,270),'bottom':(offset,-height/2-length,90)}[side]
                normalized.append({**p,'x':x,'y':y,'rotation':rotation,'length':length})
        spec['symbol'] = {'width':width,'height':height,'pins':normalized,'units':'10mil','pin_pitch':pitch,'pin_length':length,**reasons,**fill}
    if spec.get('footprint'):
        f = spec['footprint']
        if not isinstance(f, dict) or set(f)-{'pads','holes','body','clearance','annular_ring','silk_clearance','outlines','cutouts','keepouts','apertures','connected_pad_groups'}:
            raise ValueError('footprint supports pads, holes, body, outlines, clearance, annular_ring and silk_clearance (all mm)')
        clearance = number(f.get('clearance', .2), 'clearance', .05, 10)
        annular = number(f.get('annular_ring', .15), 'annular_ring', .05, 5)
        silk_clearance = number(f.get('silk_clearance', .2), 'silk_clearance', .05, 10)
        pads = f.get('pads', [])
        if not isinstance(pads, list) or not (0 if mechanical else 1) <= len(pads) <= 256:
            raise ValueError('footprint requires 1..256 electrical pads')
        if mechanical and pads:raise ValueError('Mechanical footprint must have no electrical pads')
        from .library_regions import normalize_regions
        regions = normalize_regions(f)
        if mechanical and not (f.get('holes') or regions.get('cutouts')):
            raise ValueError('Mechanical footprint requires a physical hole or cutout')
        normalized, seen = [], set()
        for p in pads:
            if not isinstance(p, dict) or set(p)-{'number','x','y','width','height','shape','kind','drill','rotation','slot','side','corner_radius','mask_expansion','suppress_mask','suppress_paste'}:
                raise ValueError('Unsupported pad fields')
            n=text(p.get('number'),'pad.number',20)
            shape=p.get('shape','ellipse'); mounting=p.get('kind','tht')
            if shape not in {'ellipse','rect','oval'} or mounting not in {'tht','smd'}:
                raise ValueError('Supported pads: ellipse/rect/oval, tht/smd')
            if mounting=='smd' and p.get('side','top') not in ('top','bottom'):
                raise ValueError('SMD side must be top or bottom')
            out={'number':n,'x':number(p.get('x'),'pad.x'),'y':number(p.get('y'),'pad.y'),
                 'width':number(p.get('width'),'pad.width',.05,100),'height':number(p.get('height'),'pad.height',.05,100),
                 'rotation':number(p.get('rotation',0),'pad.rotation',-360,360)%360,'shape':shape,'kind':mounting}
            # A logical pin can own several physical pads (for example a long
            # SMD land with an embedded plated hole). Keep every contact.
            identity=(n,out['x'],out['y'],12 if mounting=='tht' else p.get('side','top'))
            if identity in seen:raise ValueError('Duplicate physical pad identity is ambiguous')
            seen.add(identity)
            if 'corner_radius' in p:
                if shape != 'rect':raise ValueError('pad.corner_radius is only supported for rect pads')
                out['corner_radius'] = number(p['corner_radius'], 'pad.corner_radius', 0, min(out['width'],out['height'])/2)
            if 'mask_expansion' in p:
                expansion = p['mask_expansion']
                keys = {'topSolderMask','bottomSolderMask','topPasteMask','bottomPasteMask'}
                if not isinstance(expansion,dict) or set(expansion)-keys:
                    raise ValueError('pad.mask_expansion requires named solder/paste mask expansion values in mm')
                allowed = ({'topSolderMask','bottomSolderMask'} if mounting == 'tht' else
                           {p.get('side','top')+'SolderMask',p.get('side','top')+'PasteMask'})
                if set(expansion)-allowed:
                    raise ValueError('pad.mask_expansion contains keys ineffective for this pad kind/side')
                out['mask_expansion'] = {key:number(value, 'pad.mask_expansion.'+key) for key,value in expansion.items()}
                if any(min(out['width'],out['height'])+2*value <= 0 for value in out['mask_expansion'].values()):
                    raise ValueError('pad.mask_expansion collapses a manufacturing opening')
            if mounting=='tht':
                if 'side' in p:raise ValueError('THT pads span both sides; side is only for SMD')
                if 'slot' in p:
                    s=p['slot']
                    if 'drill' in p or not isinstance(s,dict) or set(s)-{'width','length','rotation'}:
                        raise ValueError('slot requires width/length/rotation, exclusive with drill')
                    sw=number(s.get('width'),'slot.width',.1,50)
                    out['slot']={'width':sw,'length':number(s.get('length'),'slot.length',sw,100),
                                 'rotation':number(s.get('rotation',0),'slot.rotation',-360,360)%360}
                else:out['drill']=number(p.get('drill'),'pad.drill (finished hole, not lead diameter)',.1,50)
                if not pad_shape(out).buffer(1e-7).covers(hole_shape(out).buffer(annular-1e-7,quad_segs=64)):
                    raise ValueError(f'Pad {n} violates the selected annular ring')
            else:
                if p.get('drill') is not None or 'slot' in p:raise ValueError('SMD pads cannot have a drill or slot')
                if 'side' in p:out['side']=p['side']
            for key in ('suppress_mask','suppress_paste'):
                if key in p:
                    if type(p[key]) is not bool:raise ValueError('Pad aperture suppression must be boolean')
                    if p[key] and out['kind']!='smd':raise ValueError('Explicit aperture suppression requires SMD pads')
                    out[key]=p[key]
            normalized.append(out)
        from .library_apertures import normalize_manufacturing, connected_pairs, native_expansions
        manufacturing=normalize_manufacturing(f,normalized)
        for pad in normalized:native_expansions(pad)
        connections=connected_pairs(manufacturing)
        shapes=[pad_shape(p) for p in normalized]
        for i,a in enumerate(shapes):
            for j,b in enumerate(shapes[:i]):
                pa,pb=normalized[i],normalized[j]
                shared_layer=pad_layer(pa)==pad_layer(pb) or 'tht' in {pa['kind'],pb['kind']}
                if shared_layer and pa['number']!=pb['number'] and frozenset((pa['number'],pb['number'])) not in connections and (a.intersects(b) or a.distance(b)<clearance-1e-8):
                    raise ValueError(f'Pads {normalized[i]["number"]}/{normalized[j]["number"]} violate clearance')
        holes=f.get('holes',[])
        if not isinstance(holes,list) or len(holes)>32:
            raise ValueError('At most 32 NPTH mechanical holes are supported')
        normalized_holes=[]
        for h in holes:
            if not isinstance(h,dict) or set(h)-{'x','y','diameter'}:
                raise ValueError('Mechanical holes support x, y and diameter only (NPTH)')
            v={'x':number(h.get('x'),'hole.x'),'y':number(h.get('y'),'hole.y'),'diameter':number(h.get('diameter'),'hole.diameter',.1,100)}
            disk=Point(v['x'],v['y']).buffer(v['diameter']/2,quad_segs=32)
            if any(disk.intersects(s) or disk.distance(s)<clearance-1e-8 for s in shapes):
                raise ValueError('Mechanical hole conflicts with a pad or another hole')
            shapes.append(disk);normalized_holes.append(v)
        silk=[]
        body=f.get('body')
        if body is not None:
            if not isinstance(body,dict) or set(body)-{'width','height','x','y','chamfer'}:
                raise ValueError('body requires width/height, optional centre x/y and pin-1 chamfer')
            chamfer=body.get('chamfer')
            body={'width':number(body.get('width'),'body.width',.1,1000),'height':number(body.get('height'),'body.height',.1,1000),
                  'x':number(body.get('x',0),'body.x'),'y':number(body.get('y',0),'body.y')}
            x,y=body['x'],body['y'];w,h=body['width']/2,body['height']/2
            outline=box(x-w,y-h,x+w,y+h).boundary
            marker=None
            if chamfer is not None:
                corners={'bottom_left':0,'bottom_right':1,'top_right':2,'top_left':3}
                if (not isinstance(chamfer,dict) or set(chamfer)!={'corner','size'}
                        or not isinstance(chamfer.get('corner'),str) or chamfer['corner'] not in corners):
                    raise ValueError('body.chamfer requires a valid corner and size in mm')
                size=number(chamfer['size'],'body.chamfer.size',.2,min(w,h))
                points=[(x-w,y-h),(x+w,y-h),(x+w,y+h),(x-w,y+h)]
                index=corners[chamfer['corner']];corner=points[index]
                def along(other):
                    distance=math.dist(corner,other)
                    return tuple(a+(b-a)*size/distance for a,b in zip(corner,other))
                entry,leave=along(points[index-1]),along(points[(index+1)%4])
                marker=LineString([entry,leave])
                points[index:index+1]=[entry,leave]
                outline=LineString(points+[points[0]])
                body['chamfer']={'corner':chamfer['corner'],'size':size}
            # Mitred expansion is conservative at copper corners. A polygonal
            # round buffer can cut slightly inside the requested clearance.
            for shape in shapes: outline=outline.difference(shape.buffer(silk_clearance+.075,join_style='mitre'))
            if marker is not None and outline.intersection(marker).length < marker.length-1e-8:
                raise ValueError('Pin-1 chamfer conflicts with the selected silk clearance')
            lines=list(outline.geoms) if hasattr(outline,'geoms') else [outline]
            for line in lines:
                if line.geom_type!='LineString': continue
                coords=list(line.coords)
                silk.extend([list(a)+list(b) for a,b in zip(coords,coords[1:]) if math.dist(a,b)>.1])
        outlines=f.get('outlines',[]);lines=[]
        if not isinstance(outlines,list) or len(outlines)>32:raise ValueError('At most 32 footprint outlines')
        for outline in outlines:
            if not isinstance(outline,dict) or set(outline)-{'layer','width','points'}:
                raise ValueError('outline supports layer, width and points')
            layer=outline.get('layer')
            if type(layer) is not int or layer not in {3,4,11,13,48}:raise ValueError('outline layer must be 3/4 silk, 11 board, 13 document or 48 shape')
            width=number(outline.get('width',.1),'outline.width',.01,2)
            points=outline.get('points')
            if not isinstance(points,list) or not 2<=len(points)<=512:raise ValueError('outline requires 2..512 points')
            if any(not isinstance(v,list) or len(v)!=2 for v in points):raise ValueError('outline points must be [x,y]')
            points=[[number(x,'outline.x'),number(y,'outline.y')] for x,y in points]
            if not LineString(points).is_simple:raise ValueError('outline must not self-intersect')
            for a,b in zip(points,points[1:]):
                if math.dist(a,b)<.001:raise ValueError('outline has a zero-length edge')
                if layer in {3,4}:
                    line=LineString([a,b]).buffer(width/2)
                    for p,shape in zip(normalized,shapes):
                        if (pad_layer(p) in {12,1 if layer==3 else 2}
                                and line.distance(shape)<silk_clearance-1e-8):
                            raise ValueError('Explicit silk outline violates copper clearance')
                lines.append({'layer':layer,'width':width,'points':a+b})
        if len(lines)>2048:raise ValueError('Footprint outlines exceed 2048 segments')
        spec['footprint']={'pads':normalized,'holes':normalized_holes,'body':body,'silk':silk,'units':'mm',
                           'clearance':clearance,'annular_ring':annular,'silk_clearance':silk_clearance}
        spec['footprint'].update(manufacturing)
        if lines:spec['footprint']['lines']=lines
    if spec.get('footprint'):
        spec['footprint'].update(regions)
    if spec.get('symbol') and spec.get('footprint'):
        if {p['number'] for p in spec['symbol']['pins']} != {p['number'] for p in spec['footprint']['pads']}:
            raise ValueError('Electrical symbol pin numbers must match footprint pad numbers')
    return spec


def commands(spec, kind):
    if kind=='symbol':
        s=spec[kind];w,h=s['width']/2,s['height']/2
        rectangle = [-w,h,2*w,2*h]
        if 'fill_color' in s:
            rectangle.extend([0,0,None,s['fill_color'],None,None,'Solid'])
        return ([{'path':'sch_PrimitiveRectangle.create','args':rectangle}]
                +[{'path':'sch_PrimitivePin.create','args':[p['x'],p['y'],p['number'],p['name'],(p['rotation']+180)%360,p['length'],None,'None',p['type']]} for p in s['pins']])
    f=spec[kind]; rows=[]
    for p in f['pads']:
        shape=[p['shape'].upper(),p['width']*MIL,p['height']*MIL]
        if p['shape']=='rect':
            from .library_pad_geometry import corner_percent
            shape.append(corner_percent(p))
        slot=p.get('slot');hole=(['SLOT',slot['width']*MIL,slot['length']*MIL] if slot else ['ROUND',p['drill']*MIL]) if p['kind']=='tht' else None
        rows.append({'path':'pcb_PrimitivePad.create','args':[pad_layer(p),p['number'],p['x']*MIL,p['y']*MIL,p['rotation'],shape,'',
                    hole,0,0,slot['rotation'] if slot else 0,True,0]})
        from .library_apertures import native_expansions
        expansion=native_expansions(p)
        if expansion:
            rows[-1]['args'].extend([[],{key:value*MIL for key,value in expansion.items()}])
    for h in f['holes']:
        rows.append({'path':'pcb_PrimitivePad.create','args':[12,'',h['x']*MIL,h['y']*MIL,0,['ELLIPSE',h['diameter']*MIL,h['diameter']*MIL],'',
                    ['ROUND',h['diameter']*MIL],0,0,0,False,0]})
    for line in footprint_lines(f):
        rows.append({'path':'pcb_PrimitiveLine.create','args':['',line['layer'],*[v*MIL for v in line['points']],line['width']*MIL]})
    return rows


def preview_svg(spec):
    """A local plan preview. Host read-back and native rendering remain separate."""
    svg=['<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="560" viewBox="0 0 1100 560">',
         '<rect width="1100" height="560" fill="#f7f9fc"/>',
         f'<text x="30" y="40" font-family="Arial" font-size="22">{escape(spec["name"])}</text>',
         '<text x="30" y="67" font-family="Arial" font-size="13" fill="#526078">Plan preview · not saved to EDA</text>']
    if spec.get('copy_from'):
        ref=spec['copy_from']
        svg.extend([
            '<text x="30" y="135" font-family="Arial" font-size="18">Native library copy · geometry will be independently verified during apply</text>',
            f'<text x="30" y="175" font-family="Arial" font-size="14">{escape(spec["kind"]+": "+ref["uuid"])}</text>',
            f'<text x="30" y="205" font-family="Arial" font-size="14">{escape("Source library: "+ref["libraryUuid"])}</text>',
            '<text x="30" y="250" font-family="Arial" font-size="14">This metadata preview does not display the original native geometry.</text>',
            '</svg>',
        ])
        return ''.join(svg)
    if spec.get('symbol'):
        s=spec['symbol'];extent=max(s['width']+2*s['pin_length'],s['height']+2*s['pin_length']);scale=min(3,370/extent)
        svg.append(f'<g transform="translate(280 300) scale({scale} {-scale})" stroke="#21334b" fill="none" stroke-width=".8">')
        svg.append(f'<rect x="{-s["width"]/2}" y="{-s["height"]/2}" width="{s["width"]}" height="{s["height"]}" fill="{s.get("fill_color", "#ffffff")}"/>')
        for p in s['pins']:
            r=math.radians(p['rotation']);x2=p['x']+p['length']*math.cos(r);y2=p['y']+p['length']*math.sin(r)
            svg.append(f'<path d="M {p["x"]} {p["y"]} L {x2} {y2}"/><circle cx="{p["x"]}" cy="{p["y"]}" r="1.4"/>')
            # Approximate native inward names and separate outside numbers.
            side=p['side'];anchor='start' if side in {'left','bottom'} else 'end'
            tx,ty,angle={'left':(x2+3,y2,0),'right':(x2-3,y2,0),
                         'top':(x2,y2-3,-90),'bottom':(x2,y2+3,-90)}[side]
            svg.append(f'<text transform="translate({tx} {ty}) scale(1 -1) rotate({angle})" text-anchor="{anchor}" dominant-baseline="middle" font-family="Arial" font-size="8" stroke="none" fill="#21334b">{escape(p["name"])}</text>')
            nx,ny=(p['x']+x2)/2,(p['y']+y2)/2
            svg.append(f'<text transform="translate({nx} {ny+3}) scale(1 -1)" text-anchor="middle" font-family="Arial" font-size="7" stroke="none" fill="#21334b">{escape(p["number"])}</text>')
        svg.append('</g>')
    if spec.get('footprint'):
        f=spec['footprint'];shapes=[pad_shape(p) for p in f['pads']]
        shapes.extend(Point(h['x'],h['y']).buffer(h['diameter']/2) for h in f['holes']+f.get('cutouts',[])+f.get('keepouts',[]))
        shapes.extend(LineString([line['points'][:2],line['points'][2:]]) for line in footprint_lines(f))
        if f['body']:
            b=f['body'];shapes.append(box(b['x']-b['width']/2,b['y']-b['height']/2,b['x']+b['width']/2,b['y']+b['height']/2))
        from shapely.ops import unary_union
        minx,miny,maxx,maxy=unary_union(shapes).bounds
        sc=min(55,360/max(maxx-minx,maxy-miny,.1));cx=(minx+maxx)/2;cy=(miny+maxy)/2
        svg.append(f'<g transform="translate(820 300) scale({sc} {-sc}) translate({-cx} {-cy})">')
        for p in f['pads']:
            coords=' '.join(f'{x},{y}' for x,y in pad_shape(p).exterior.coords)
            color='#668cdd' if p.get('side')=='bottom' else '#cc8a31'
            svg.append(f'<polygon points="{coords}" fill="{color}" fill-opacity=".75"/>')
            if p['kind']=='tht':
                hole=' '.join(f'{x},{y}' for x,y in hole_shape(p).exterior.coords)
                svg.append(f'<polygon points="{hole}" fill="#f7f9fc"/>')
            svg.append(f'<text transform="translate({p["x"]} {p["y"]}) scale(1 -1)" text-anchor="middle" dominant-baseline="middle" font-family="Arial" font-size=".5">{escape(p["number"])}</text>')
        for h in f['holes']+f.get('cutouts',[])+f.get('keepouts',[]):svg.append(f'<circle cx="{h["x"]}" cy="{h["y"]}" r="{h["diameter"]/2}" fill="none" stroke="#21334b" stroke-width=".1"/>')
        for line in footprint_lines(f):
            x1,y1,x2,y2=line['points'];color={11:'#b937ce',4:'#537abd',13:'#999',48:'#aaa'}.get(line['layer'],'#128078')
            svg.append(f'<path d="M{x1} {y1}L{x2} {y2}" fill="none" stroke="{color}" stroke-width="{line["width"]}"/>')
        svg.append('</g>')
    svg.append('<text x="640" y="520" font-family="Arial" font-size="13" fill="#526078">Footprint dimensions: mm · top view</text></svg>')
    return ''.join(svg)
