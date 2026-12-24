"""Independent bounded multilayer grid routing with exact copper clearance checks.

All public geometry is mm. This router is not an impedance or differential-pair solver.
"""
import heapq
import math
import time
from collections import defaultdict

import numpy as np
from shapely import intersects_xy, STRtree
from shapely.affinity import rotate, scale, translate
from shapely.geometry import Point, Polygon, LineString, box

from .routing_telemetry import backend as measured_backend
from .pcb_routing_pads import check_assignments, routing_pad, LEGACY_GUARD_MM
from .pcb_grid_search import native_available, search_indices, search as search_native_grid


def compact_path(path):
    result = []
    for point in path:
        if result and point == result[-1]:
            continue
        if len(result) > 1:
            first, middle = result[-2:]
            dx, dy = middle[1] - first[1], middle[2] - first[2]
            ex, ey = point[1] - middle[1], point[2] - middle[2]
            if first[0] == middle[0] == point[0] and abs(dx * ey - dy * ex) < 1e-9 and dx * ex + dy * ey > 0:
                result[-1] = point
                continue
        result.append(point)
    return result


def _land_shape(p):
    data=p['Pad'];kind=data[0];x,y=p['X']*.0254,p['Y']*.0254
    if kind=='POLYGON':
        values=[v for v in data[1] if isinstance(v,(int,float))]
        if any(isinstance(v,str) and v!='L' for v in data[1]):raise ValueError('Curved polygon pad is unsupported')
        result=Polygon([(a*.0254,b*.0254) for a,b in zip(values[::2],values[1::2])])
    else:
        w,h=float(data[1])*.0254,float(data[2])*.0254
        if kind=='RECT':result=box(-w/2,-h/2,w/2,h/2)
        elif kind=='ELLIPSE':result=scale(Point(0,0).buffer(1,quad_segs=128),w/2,h/2)
        elif kind=='OVAL':
            if w>=h:result=LineString([(-(w-h)/2,0),((w-h)/2,0)]).buffer(h/2,quad_segs=128)
            else:result=LineString([(0,-(h-w)/2),(0,(h-w)/2)]).buffer(w/2,quad_segs=128)
        else:raise ValueError(f'Unsupported pad shape: {kind}')
        result=translate(rotate(result,p['Rotation'],origin=(0,0)),x,y)
    if not result.is_valid or result.is_empty:raise ValueError('Invalid pad geometry')
    return result


def pad_shape(p, *, snapshot=None, component=None):
    normalized,_ = routing_pad(snapshot or {},component or {'PrimitiveId':p.get('ParentComponentPrimitiveId')},p)
    return _land_shape(normalized)


def scene_objects(snapshot,clearance=.1524,*,selected_nets=None):
    check_assignments(snapshot)
    pads=[];obstacles=[];warnings=[]
    unmeasured_rounds=0
    for c in snapshot['devices']:
        if not c.get('pad_geometry'):raise ValueError('Router requires include_pads=True snapshot')
        reserved=False
        for p in c['pad_geometry']:
            if p.get('SpecialPad'):raise ValueError('Special pad overrides require explicit geometry coverage')
            if ((p.get('Hole') or [None])[0]=='SLOT' and 'pad_bounds' not in snapshot
                    and p['PrimitiveId'] not in snapshot.get('slot_bounds',{})):
                if selected_nets is None or p['Net'] in selected_nets:
                    raise ValueError('Re-capture with include_pads=true to measure slotted terminals')
                if not reserved:
                    from .board_lab.adapters.jlceda_geometry import native_bounds
                    bounds=native_bounds(c.get('bbox'))
                    if not bounds:
                        raise ValueError('No verified footprint envelope for unmeasured slots')
                    obstacles.append(dict(id=c['PrimitiveId']+':slots',net=None,layer=12,shape=box(*bounds)))
                    warnings.append(f'{c["Designator"]}: unmeasured slots, entire footprint reserved on every layer. Capture a new pad snapshot.')
                    reserved=True
                continue
            p,guard=routing_pad(snapshot,c,p)
            shape=_land_shape(p)
            pad=dict(id=p['PrimitiveId'],ref=c['Designator'],number=str(p['PadNumber']),net=p['Net'],
                     x=p['X']*.0254,y=p['Y']*.0254,layer=p['Layer'],shape=shape,
                     track_gap=clearance+guard,via_gap=clearance+guard,uncertainty=guard)
            if p.get('Hole'):
                pad.update(hole_mm=p['Hole'][1]*.0254,drill_keepout=True,drilled_pad=True)
                if p['Pad'][0]=='ELLIPSE' and abs(p['Pad'][1]-p['Pad'][2])<=.00011:
                    pad['round_mm']=max(p['Pad'][1:3])*.0254
                    unmeasured_rounds+=int(p['PrimitiveId'] not in snapshot.get('pad_bounds',{}))
                if p['Metallization'] is False:
                    obstacles.append(dict(pad,net=None,npth=True))
                    continue
            pads.append(pad);obstacles.append(pad)
        for via in c.get('internal_vias',[]):
            if via.get('ViaType',0)!=0 or via.get('DesignRuleBlindViaName'):
                raise ValueError('Footprint blind/suture via needs explicit physical-layer geometry')
            if not 0<via['HoleDiameter']<via['Diameter']:
                raise ValueError('Invalid footprint via drill')
            shape=Point(via['X']*.0254,via['Y']*.0254).buffer(via['Diameter']*.0254/2,quad_segs=128)
            item=dict(id=via['PrimitiveId'],ref=c['Designator'],number=via['PrimitiveId'][len(c['PrimitiveId']):],net=via['Net'],x=via['X']*.0254,y=via['Y']*.0254,layer=12,shape=shape)
            item.update(hole_mm=via['HoleDiameter']*.0254,round_mm=via['Diameter']*.0254,
                        drill_keepout=True,uncertainty=LEGACY_GUARD_MM,
                        track_gap=clearance+LEGACY_GUARD_MM,via_gap=clearance+LEGACY_GUARD_MM)
            pads.append(item);obstacles.append(item)
        if len(c.get('Pads',[]))!=len(c['pad_geometry'])+len(c.get('internal_vias',[])):
            if selected_nets is not None:
                raise ValueError(f'{c["Designator"]}: incomplete component pad/via inventory')
            # V3 omits footprint-internal vias from component-pad geometry. Reserve the
            # complete footprint on non-top routing layers until its library geometry is decoded.
            b=c['bbox'];obstacles.append(dict(id=c['PrimitiveId']+':internal',net='__reserved__',layer='inner',
                                            shape=box(b['minX']*.0254,b['minY']*.0254,b['maxX']*.0254,b['maxY']*.0254)))
            warnings.append(f'{c["Designator"]}: internal objects not returned as pads; footprint reserved on non-top route layers')
    if unmeasured_rounds:
        warnings.append(f'{unmeasured_rounds} round pads/drills inferred from paired dimensions and drill data. '
                        'Use a fresh include_pads=true snapshot for independent native bounds.')
    for r in snapshot.get('line',[]):
        p=r['properties']
        if p['layerId']==11:continue
        obstacles.append(dict(id=r['id'],net=p['netName'],layer=p['layerId'],stroke_mm=p['width']*.0254,
                              anchors=[(p['startX']*.0254,p['startY']*.0254),(p['endX']*.0254,p['endY']*.0254)],
                              shape=LineString([(p['startX']*.0254,p['startY']*.0254),(p['endX']*.0254,p['endY']*.0254)]).buffer(p['width']*.0254/2)))
    for r in snapshot.get('via',[]):
        p=r['properties']
        if not all(k in p for k in ('centerX','centerY','viaDiameter','holeDiameter','netName')):
            raise ValueError('Existing via native format needs explicit decoding before routing')
        if p.get('viaType','NORMAL')!='NORMAL' or p.get('unusedInnerLayers'):
            raise ValueError('Blind/suture via or removed inner annulus needs explicit physical-layer geometry')
        if not 0<p['holeDiameter']<p['viaDiameter']:
            raise ValueError('Invalid through via dimensions')
        obstacles.append(dict(id=r['id'],net=p['netName'],layer=12,x=p['centerX']*.0254,y=p['centerY']*.0254,
                              round_mm=p['viaDiameter']*.0254,
                              shape=Point(p['centerX']*.0254,p['centerY']*.0254).buffer(p['viaDiameter']*.0254/2,quad_segs=128),
                              hole_mm=p['holeDiameter']*.0254,drill_keepout=True))
    for obstacle in snapshot.get('mechanical_obstacles',[]):
        b=obstacle['bbox'];shape=box(b['minX']*.0254,b['minY']*.0254,b['maxX']*.0254,b['maxY']*.0254)
        obstacles.append(dict(id=obstacle['id'],net='__mechanical__',layer=12,shape=shape.buffer(max(0,obstacle['clearance_mm']-clearance))))
    if snapshot.get('fill'):
        if selected_nets is None:
            raise ValueError('Existing fill objects require routing geometry coverage')
        from .pcb_routing_geometry import protected_fill
        obstacles.extend(protected_fill(row) for row in snapshot['fill'])
    for kind in ('arc','pour','region'):
        if snapshot.get(kind):raise ValueError(f'Existing {kind} objects require routing geometry coverage')
    if snapshot.get('pad'):raise ValueError('Free pads require explicit copper/hole geometry coverage')
    return pads,obstacles,warnings


class Router:
    def __init__(self,pads,obstacles,board,layers=(1,2),step=.1,clearance=.1524,via_diameter=.6,via_hole=.3,
                 *, outline=None, edge_clearance=.25, via_edge_clearance=None, corners=45,
                 guide=None, width_limits=(.127,2), escape_cells=0, via_cost_mm=3., layer_costs=None,
                 grid_margin=.72, via_hole_gap_mm=0., free_angles=False, standard_pcb=False):
        self.standard_pcb = standard_pcb or outline is None
        if step <= 0 or not .1<=clearance<=1:raise ValueError('Unsupported router grid/clearance')
        if not (0<via_hole<via_diameter) or (self.standard_pcb and not .2<=via_hole<via_diameter<=1.5):
            raise ValueError('Invalid via geometry')
        supported = (1,2,15,16) if self.standard_pcb else (1, 2, *range(15, 45))
        if not layers or len(set(layers))!=len(layers) or any(l not in supported for l in layers):raise ValueError('Unsupported routing layers')
        self.pads=pads;self.obstacles=list(obstacles);self.board=board;self.layers=list(layers)
        self.step=step;self.clearance=clearance;self.via_diameter=via_diameter;self.via_hole=via_hole
        self.x0=board.get('x_mm',0);self.y0=board.get('y_mm',0)
        if not all(math.isfinite(v) for v in (self.x0,self.y0,board['width_mm'],board['height_mm'],step,clearance,via_diameter,via_hole)):
            raise ValueError('Routing parameters must be finite')
        if min(board['width_mm'],board['height_mm'])<=0:raise ValueError('Invalid board size')
        self.nx=int(board['width_mm']/step)+1;self.ny=int(board['height_mm']/step)+1
        self.lines=[];self.vias=[];self.failures=[]
        self.stats=dict(direct_routes=0,grid_searches=0,expanded_cells=0,mask_builds=0)
        self._tree=None;self._tree_size=-1
        self._route_mask = None
        self.outline=outline
        self.edge_clearance=edge_clearance
        self.route_face=box(self.x0,self.y0,self.x0+board['width_mm'],self.y0+board['height_mm']) if outline is None else outline
        self.trace_area=self.route_face.buffer(-edge_clearance)
        self.via_area=self.route_face.buffer(-(edge_clearance if via_edge_clearance is None else via_edge_clearance))
        self.corners=corners
        self.free_angles=free_angles
        self.guide=guide
        self.width_limits=width_limits
        self.escape_cells=escape_cells
        self.via_cost = via_cost_mm / step
        self.layer_costs = tuple(1.0 if layer_costs is None else layer_costs.get(layer, 1.0) for layer in layers)
        self.grid_margin = grid_margin
        self.via_hole_gap_mm = via_hole_gap_mm
        self.max_gap=max((o.get('track_gap',clearance) for o in self.obstacles),default=clearance)

    def relevant(self,o,layer):return o['layer']==12 or o['layer']==layer or o['layer']=='inner' and layer!=1

    def blocks_trace(self, obstacle, net, layer):
        return obstacle['net']!=net and not obstacle.get('via_only') and self.relevant(obstacle,layer)

    def blocks_via(self, obstacle, net):
        return not obstacle.get('trace_only') and (obstacle['net']!=net or obstacle.get('drill_keepout'))

    def via_exclusion_radius(self, obstacle, net):
        if self.blocks_via(obstacle, net):
            if obstacle['net'] == net and obstacle.get('protect_solder_land'):
                return self.via_hole / 2 + .002
            radius = self.via_diameter / 2 + obstacle.get('via_gap', self.clearance)
            if 'drill_gap' in obstacle:
                radius = max(radius, self.via_hole / 2 + obstacle['drill_gap'])
            return radius
        return None

    def via_clear(self,x,y,net):
        center = Point(x, y)
        copper = center.buffer(self.via_diameter / 2, quad_segs=16)
        if self.outline is not None and not self.via_area.covers(copper):
            return False
        if self.standard_pcb and any(o.get('ref') and o['layer'] in (1,2) and copper.distance(o['shape'])<.1-1e-7 for o in self.obstacles):
            return False
        if self.standard_pcb and any(o.get('hole_mm') and center.distance(o['shape'])<self.via_diameter/2
                                     for o in self.obstacles):
            return False
        return not any(center.distance(o['shape']) < radius - 1e-7 for o in self.obstacles
                       if (radius := self.via_exclusion_radius(o, net)) is not None)

    def _elbows(self,start,end):
        if self.free_angles:
            return (start,)
        if self.corners==90:
            return ((start[0],end[1]),(end[0],start[1]))
        dx,dy=end[0]-start[0],end[1]-start[1];d=min(abs(dx),abs(dy))
        sx,sy=math.copysign(d,dx),math.copysign(d,dy)
        return ((start[0]+sx,start[1]+sy),(end[0]-sx,end[1]-sy))

    def paint(self,mask,shape):
        if shape.is_empty:return
        x1,y1,x2,y2=shape.bounds
        i1=max(0,int(math.floor((x1-self.x0)/self.step)));i2=min(self.nx-1,int(math.ceil((x2-self.x0)/self.step)))
        j1=max(0,int(math.floor((y1-self.y0)/self.step)));j2=min(self.ny-1,int(math.ceil((y2-self.y0)/self.step)))
        if i2<i1 or j2<j1:return
        xs=self.x0+np.arange(i1,i2+1)*self.step;ys=self.y0+np.arange(j1,j2+1)*self.step
        mask[j1:j2+1,i1:i2+1]|=intersects_xy(shape,xs[None,:],ys[:,None])

    def masks(self,net,width,allowed,include_vias=True):
        self.stats['mask_builds']+=1
        mask=np.zeros((len(self.layers),self.ny,self.nx),dtype=bool);via=np.zeros((self.ny,self.nx),dtype=bool)
        for i,layer in enumerate(self.layers):
            if layer not in allowed:mask[i,:,:]=True
        raster_margin = self.step * self.grid_margin
        trace_radius=width/2+raster_margin
        via_radius=self.via_diameter/2+raster_margin
        for o in self.obstacles:
            # Standard through vias must not drill into SMT solder lands.
            # Filled/capped via-in-pad is a separate manufacturing process.
            if include_vias and self.standard_pcb and o.get('ref') and o['layer'] in (1,2):
                self.paint(via,o['shape'].buffer(self.via_diameter/2+.1+self.step*.72))
            if include_vias and self.standard_pcb and o['net']==net and o.get('hole_mm') is not None:
                self.paint(via,o['shape'].buffer(.3+self.step*.72))
            if o['net']!=net and not o.get('via_only'):
                grown=o['shape'].buffer(trace_radius+o.get('track_gap',self.clearance))
                for i,layer in enumerate(self.layers):
                    if layer in allowed and self.relevant(o,layer):self.paint(mask[i],grown)
            if include_vias and (radius := self.via_exclusion_radius(o, net)) is not None:
                self.paint(via, o['shape'].buffer(radius + raster_margin))
        if self.outline is None:
            margin=max(1,int(math.ceil((self.edge_clearance+width/2)/self.step)))
            mask[:,:margin,:]=True;mask[:,-margin:,:]=True;mask[:,:,:margin]=True;mask[:,:,-margin:]=True
        else:
            rectangle=box(self.x0,self.y0,self.x0+self.board['width_mm'],self.y0+self.board['height_mm'])
            edge=np.zeros((self.ny,self.nx),dtype=bool)
            self.paint(edge,rectangle.difference(self.trace_area.buffer(-trace_radius)))
            mask|=edge
            if include_vias:
                self.paint(via,rectangle.difference(self.via_area.buffer(-via_radius)))
        return mask,via

    def cell(self,x,y):return round((x-self.x0)/self.step),round((y-self.y0)/self.step)
    def coord(self,x,y):return self.x0+x*self.step,self.y0+y*self.step

    def _search_masks(self, net, width, allowed, allow_vias):
        key = net, width, tuple(allowed), allow_vias, len(self.obstacles)
        if self._route_mask is None or self._route_mask[0] != key:
            self._route_mask = key, self.masks(net, width, allowed, include_vias=allow_vias)
        return self._route_mask[1]

    def copper_components(self,net):
        """Return pad-bearing connected copper islands, with safe endpoint anchors.

        Use measured copper and layer overlap, never proximity of pad centres. A
        through pad/via bridges layers; crossing tracks on different layers do not.
        This is geometric evidence and still requires the editor's connectivity DRC.
        """
        terminals=[p for p in self.pads if p['net']==net]
        items=terminals+[o for o in self.obstacles if o['net']==net and o['layer'] in (1,2,12,15,16)]
        if not items:return []
        parents=list(range(len(items)));sizes=[1]*len(items)
        def root(i):
            while parents[i]!=i:
                parents[i]=parents[parents[i]];i=parents[i]
            return i
        tree=STRtree([o['shape'] for o in items])
        for i,item in enumerate(items):
            for j in tree.query(item['shape'].buffer(1e-8),predicate='intersects'):
                j=int(j)
                if j<=i:continue
                other=items[j]
                if item['layer']!=other['layer'] and 12 not in (item['layer'],other['layer']):continue
                a,b=root(i),root(j)
                if a!=b:
                    if sizes[a]<sizes[b]:a,b=b,a
                    parents[b]=a;sizes[a]+=sizes[b]
        groups={}
        for i,pad in enumerate(terminals):
            groups.setdefault(root(i),dict(pads=[],anchors=[]))['pads'].append(pad)
        seen=defaultdict(set)
        for i,item in enumerate(items):
            r=root(i)
            if r not in groups:continue
            points=item.get('anchors',[])
            if 'x' in item and 'y' in item:points=[(item['x'],item['y']),*points]
            for x,y in points:
                key=(item['layer'],x,y)
                if key not in seen[r]:
                    seen[r].add(key)
                    groups[r]['anchors'].append(dict(x=x,y=y,layer=item['layer'],net=net))
        return list(groups.values())

    def _nearby_obstacles(self,copper,distance):
        if self._tree_size!=len(self.obstacles):
            self._tree=STRtree([o['shape'] for o in self.obstacles]);self._tree_size=len(self.obstacles)
        return (self.obstacles[int(i)] for i in self._tree.query(copper.buffer(distance)))

    def _line_clear(self,start,end,net,layer,width):
        copper=LineString([start,end]).buffer(width/2)
        return self.trace_clear(copper,net,layer)

    def trace_clear(self,copper,net,layer):
        if not self.trace_area.covers(copper):return False
        return not any(self.blocks_trace(o,net,layer) and copper.distance(o['shape'])<o.get('track_gap',self.clearance)-1e-7
                       for o in self._nearby_obstacles(copper,max(self.clearance,self.max_gap)))

    def _direct_route(self,a,b,net,width,allowed):
        """Try the two shortest octilinear paths before allocating a grid.

        A* remains the obstacle-detour fallback. This independently implemented
        analytic fast path uses the same exact copper checks as the final route.
        """
        start=(a['x'],a['y']);end=(b['x'],b['y'])
        for layer in self.layers:
            if layer not in allowed or any(p['layer'] not in (12,layer) for p in (a,b)):continue
            for elbow in self._elbows(start,end):
                points=[start]
                for point in (elbow,end):
                    if math.dist(points[-1],point)>1e-8:points.append(point)
                if self.guide is not None and len(points)>1 and not self.guide.covers(LineString(points)):
                    continue
                if all(self._line_clear(p,q,net,layer,width) for p,q in zip(points,points[1:])):
                    self.stats['direct_routes']+=1
                    return ([dict(net=net,layer=layer,start_mm=list(p),end_mm=list(q),width_mm=width)
                             for p,q in zip(points,points[1:])],[])
        return None

    def _pad_escapes(self, terminal, indices, mask, net, width):
        anchor = terminal['x'], terminal['y']
        ax, ay = self.cell(*anchor)
        depth = self.escape_cells
        options = sorted(((x, y) for x in range(max(0, ax-depth), min(self.nx, ax+depth+1))
                          for y in range(max(0, ay-depth), min(self.ny, ay+depth+1))),
                         key=lambda cell: math.dist(anchor, self.coord(*cell)))
        paths = {}
        for index in sorted(indices):
            layer = self.layers[index]
            accepted = 0
            for x, y in options:
                if mask[index, y, x]:
                    continue
                target = self.coord(x, y)
                for elbow in self._elbows(anchor, target):
                    path = [anchor]
                    for point in (elbow, target):
                        if math.dist(path[-1], point) > 1e-8:
                            path.append(point)
                    legs = list(zip(path, path[1:]))
                    if all(self._line_clear(a,b,net,layer,width) for a,b in legs):
                        paths[index,y,x] = (tuple((layer,*point) for point in path), sum(math.dist(a,b) for a,b in legs)/self.step)
                        accepted += 1
                        break
                if accepted == 3:
                    break
        return paths

    def _search_grid(self, mask, via_mask, preferred, starts, goals, allow_vias, timeout):
        self.stats['grid_searches'] += 1
        via_cost = self.via_cost if allow_vias else 0.
        if self.outline is not None:
            native = search_native_grid(mask, via_mask, preferred, starts, goals, self.corners,
                                        via_cost, self.layer_costs, timeout)
            if native is not None:
                measured_backend('native_cpu')
                path, expanded, reason = native
                self.stats['expanded_cells'] += expanded
                return path, reason
        measured_backend('python_cpu_fallback' if self.outline is not None else 'python_cpu')
        size=self.nx*self.ny
        key=lambda l,y,x:l*size+y*self.nx+x
        unpack=lambda k:(k//size,(k%size)//self.nx,k%self.nx)
        costs=np.full(mask.size,np.inf,dtype=np.float64);parents=np.full(mask.size,-1,dtype=np.int32)
        heap=[]
        left,right=min(x for _,_,x in goals),max(x for _,_,x in goals)
        top,bottom=min(y for _,y,_ in goals),max(y for _,y,_ in goals)
        goal_layers={layer for layer,_,_ in goals}
        cheapest=min(self.layer_costs)

        def heuristic(layer,x,y):
            dx,dy=max(left-x,x-right,0),max(top-y,y-bottom,0)
            planar=max(dx,dy)+.41421356237*min(dx,dy) if self.corners==45 else dx+dy
            return planar*cheapest+(via_cost if layer not in goal_layers else 0.)

        for (l,y,x),(_,cost) in starts.items():
            k=key(l,y,x);costs[k]=cost;heapq.heappush(heap,(heuristic(l,x,y)+cost,cost,k))
        deadline=time.monotonic()+timeout;goal=None;expanded=0
        directions=[(1,0,1),(-1,0,1),(0,1,1),(0,-1,1)]
        if self.corners==45:
            directions.extend((x,y,math.sqrt(2)) for x,y in ((1,1),(1,-1),(-1,1),(-1,-1)))
        while heap:
            _,cost,k=heapq.heappop(heap)
            if cost!=costs[k]:continue
            l,y,x=unpack(k)
            if (l,y,x) in goals:goal=k;break
            expanded+=1
            self.stats['expanded_cells']+=1
            if expanded%2048==0 and time.monotonic()>deadline:return None,'bounded search timeout'
            candidates=[]
            for dx,dy,length in directions:
                xx,yy=x+dx,y+dy
                if 0<=xx<self.nx and 0<=yy<self.ny and not mask[l,yy,xx]:
                    if dx and dy and (mask[l,y,xx] or mask[l,yy,x]):continue
                    cost_factor=2 if preferred is not None and not preferred[yy,xx] else 1
                    candidates.append((l,yy,xx,length*cost_factor*self.layer_costs[l]))
            if allow_vias and not via_mask[y,x]:
                for ll in range(len(self.layers)):
                    if ll!=l and not mask[ll,y,x]:candidates.append((ll,y,x,via_cost))
            for ll,yy,xx,length in candidates:
                kk=key(ll,yy,xx);next_cost=cost+length
                if next_cost<costs[kk]:
                    costs[kk]=next_cost;parents[kk]=k;heapq.heappush(heap,(next_cost+heuristic(ll,xx,yy),next_cost,kk))
        if goal is None:return None,'no legal grid path'
        path=[];k=goal
        while k>=0:
            path.append(unpack(k));k=int(parents[k])
        path.reverse()
        return path,'routed'

    def route_pair(self,a,b,net,width,allowed=None,allow_vias=True,timeout=8):
        allowed=allowed or self.layers
        if not math.isfinite(width) or not self.width_limits[0]<=width<=self.width_limits[1]:
            raise ValueError(f'Trace width must be {self.width_limits[0]}..{self.width_limits[1]} mm')
        if not all(math.isfinite(p[k]) for p in (a,b) for k in ('x','y')):raise ValueError('Terminal coordinates must be finite')
        ax,ay=self.cell(a['x'],a['y']);bx,by=self.cell(b['x'],b['y'])
        if not (0<=ax<self.nx and 0<=bx<self.nx and 0<=ay<self.ny and 0<=by<self.ny):
            return None,'terminal outside routing board'
        direct=self._direct_route(a,b,net,width,allowed)
        if direct is not None:return direct,'routed directly'
        mask,via_mask=self._search_masks(net,width,allowed,allow_vias)
        preferred=None
        if self.guide is not None:
            preferred=np.zeros((self.ny,self.nx),dtype=bool)
            self.paint(preferred,self.guide)
        start_layers=[i for i,l in enumerate(self.layers) if l in allowed and (a['layer']==12 or l==a['layer'])]
        end_layers={i for i,l in enumerate(self.layers) if l in allowed and (b['layer']==12 or l==b['layer'])}
        if self.escape_cells:
            starts=self._pad_escapes(a,start_layers,mask,net,width)
            goals=self._pad_escapes(b,end_layers,mask,net,width)
        else:
            starts={(i,ay,ax): (((self.layers[i],a['x'],a['y']),),0.) for i in start_layers if not mask[i,ay,ax]}
            goals={(i,by,bx): (((self.layers[i],b['x'],b['y']),),0.) for i in end_layers}
        if not starts or not goals:return None,'pad escape blocked by clearance/grid'
        path, reason = self._search_grid(mask,via_mask,preferred,starts,goals,allow_vias,timeout)
        if not path:
            return None, reason
        route=compact_path([*starts[path[0]][0], *((self.layers[l], *self.coord(x,y)) for l,y,x in path),
                            *reversed(goals[path[-1]][0])])
        return self._path_copper(route, net, width)

    def route_copper(self, start_copper, goal_copper, net, width, allow_vias, timeout, *, inside_terminals=False):
        """Search from any legal trace contact with the two measured copper sets."""
        if not native_available():
            return None, 'native grid unavailable'
        mask, via_mask = self._search_masks(net, width, self.layers, allow_vias)
        terminals = []
        for collection in (start_copper, goal_copper):
            gates = np.zeros_like(mask)
            for layer, shape in collection:
                contact = shape if inside_terminals else shape.buffer(max(0., width / 2 - .002))
                self.paint(gates[self.layers.index(layer)], contact)
            gates &= ~mask
            terminals.append(gates)
        starts, goals = terminals
        goals &= ~starts
        source = np.flatnonzero(starts).astype(np.int32)
        target = np.flatnonzero(goals).astype(np.int32)
        if not source.size or not target.size:
            return None, 'pad escape blocked by clearance/grid'
        preferred = None
        if self.guide is not None:
            preferred = np.zeros((self.ny, self.nx), dtype=bool)
            self.paint(preferred, self.guide)
        result = search_indices(mask, via_mask, preferred, source, np.zeros(source.size, dtype=np.float32),
                                target, self.corners, self.via_cost if allow_vias else 0., self.layer_costs, timeout)
        if result is None:
            return None, 'native grid unavailable'
        measured_backend('native_cpu')
        path, count, reason = result
        self.stats['grid_searches'] += 1
        self.stats['expanded_cells'] += count
        if not path:
            return None, reason
        route = compact_path((self.layers[layer], *self.coord(x, y)) for layer, y, x in path)
        return self._path_copper(route, net, width)

    def _path_copper(self, route, net, width):
        # Pull grid staircases into clear 45-degree/orthogonal runs. Layer-change
        # coordinates stay fixed and every shortcut uses exact expanded copper.
        from .pcb_trace_style import characterize, simplify_run
        smoothed = []
        start = 0
        while start < len(route):
            layer = route[start][0]
            end = start + 1
            while end < len(route) and route[end][0] == layer:
                end += 1
            points = simplify_run([point[1:] for point in route[start:end]], self, net, layer, width)
            if characterize(points, width)['repeating_stairs']:
                return None, 'no clearance-checked path without a short staircase'
            smoothed.extend((layer,*xy) for xy in points)
            start = end
        compact=compact_path(smoothed)
        lines=[];vias=[]
        for p,q in zip(compact,compact[1:]):
            if p[0]!=q[0]:vias.append(dict(net=net,x_mm=p[1],y_mm=p[2],diameter_mm=self.via_diameter,hole_mm=self.via_hole))
            elif math.hypot(q[1]-p[1],q[2]-p[2])>1e-8:lines.append(dict(net=net,layer=p[0],start_mm=list(p[1:]),end_mm=list(q[1:]),width_mm=width))
        # Never trust a grid-only pass: independently check the complete segment geometries.
        for line in lines:
            if self.outline is not None and not self.free_angles:
                dx,dy=(abs(a-b) for a,b in zip(line['start_mm'],line['end_mm'],strict=True))
                if min(dx,dy)>1e-7 and (self.corners==90 or abs(dx-dy)>1e-7):
                    return None,'pad escape cannot preserve the selected corner angle'
            if not self._line_clear(line['start_mm'],line['end_mm'],net,line['layer'],width):
                return None,'exact clearance or board-edge check failed'
        for via in vias:
            if not self.via_clear(via['x_mm'],via['y_mm'],net):
                return None,'exact via clearance check failed'
        return (lines,vias),'routed'

    def accept(self,lines,vias):
        for line in lines:
            self.lines.append(line);self.obstacles.append(dict(net=line['net'],layer=line['layer'],anchors=[line['start_mm'],line['end_mm']],shape=LineString([line['start_mm'],line['end_mm']]).buffer(line['width_mm']/2)))
        for via in vias:
            if any(v['net']==via['net'] and math.hypot(v['x_mm']-via['x_mm'],v['y_mm']-via['y_mm'])<1e-7 for v in self.vias):continue
            self.vias.append(via);self.obstacles.append(dict(net=via['net'],layer=12,x=via['x_mm'],y=via['y_mm'],shape=Point(via['x_mm'],via['y_mm']).buffer(via['diameter_mm']/2,quad_segs=128),hole_mm=via['hole_mm'],drill_keepout=True))

    def route_nets(self,nets,widths=None,top_only=()):
        groups=defaultdict(list)
        for p in self.pads:
            if p['net']:groups[p['net']].append(p)
        outcomes=[]
        for net in nets:
            if len(groups.get(net,[]))<2:raise ValueError(f'Net needs at least two pads: {net}')
            width=(widths or {}).get(net,.127)
            if not math.isfinite(width) or not .127<=width<=2:raise ValueError('Trace width must be 0.127..2 mm')
            components=self.copper_components(net);initial_components=len(components);connections=0
            allowed=[1] if net in top_only else self.layers
            while len(components)>1:
                connected=components[0]['anchors']
                pending=[a for component in components[1:] for a in component['anchors']]
                # Keep candidate memory bounded even for a densely routed net.
                pairs=heapq.nsmallest(6,((math.hypot(a['x']-b['x'],a['y']-b['y']),i,j)
                    for i,a in enumerate(connected) for j,b in enumerate(pending)
                    if any(a['layer'] in (12,l) for l in allowed) and any(b['layer'] in (12,l) for l in allowed)))
                success=False;error=''
                for _,i,j in pairs:
                    a,b=connected[i],pending[j]
                    result,error=self.route_pair(a,b,net,width,allowed,net not in top_only)
                    if result is None and self.step>=.05:
                        # Refine a bounded local window rather than declaring a
                        # narrow, legal channel unroutable on the coarse grid.
                        x0=max(self.x0,min(a['x'],b['x'])-4);y0=max(self.y0,min(a['y'],b['y'])-4)
                        x1=min(self.x0+self.board['width_mm'],max(a['x'],b['x'])+4)
                        y1=min(self.y0+self.board['height_mm'],max(a['y'],b['y'])+4)
                        local=Router(self.pads,self.obstacles,dict(x_mm=x0,y_mm=y0,width_mm=x1-x0,height_mm=y1-y0),
                                     self.layers,.025,self.clearance,self.via_diameter,self.via_hole,
                                     outline=self.outline,edge_clearance=self.edge_clearance,
                                     standard_pcb=self.standard_pcb,escape_cells=self.escape_cells)
                        result,error=local.route_pair(a,b,net,width,allowed,net not in top_only)
                        for key,value in local.stats.items():self.stats[key]+=value
                    if result is not None:
                        self.accept(*result)
                        fresh=self.copper_components(net)
                        if len(fresh)>=len(components):
                            error='Route did not join the measured copper components';break
                        components=fresh;connections+=1;success=True;break
                if not success:
                    self.failures.append(dict(net=net,pads=[p['id'] for c in components[1:] for p in c['pads']],
                                              reason=error or 'No accessible copper anchors on requested layers'));break
            outcomes.append(dict(net=net,connected_terminals=len(components[0]['pads']),total_terminals=len(groups[net]),
                                 initial_components=initial_components,remaining_components=len(components),added_connections=connections))
        return dict(lines=self.lines,vias=self.vias,failures=self.failures,nets=outcomes,
                    routing_stats=dict(self.stats),
                    scope='Geometric grid routing and exact clearance against modeled copper; host DRC and impedance/return-path review required')

    def fanout(self,descriptors,width=.127):
        """Reserve explicit pin escapes before long routes; move tree terminals to vias."""
        used=set();prepared=[]
        for d in descriptors:
            candidates=[(i,p) for i,p in enumerate(self.pads) if p.get('ref')==d['ref'] and p.get('number')==str(d['pad'])]
            if len(candidates)!=1:raise ValueError('Fanout must identify exactly one measured pad')
            index,pad=candidates[0]
            if pad['id'] in used or pad['layer']!=1:raise ValueError('Duplicate or non-top fanout')
            used.add(pad['id']);x,y=d['x_mm'],d['y_mm']
            if not all(math.isfinite(v) for v in (x,y)):raise ValueError('Nonfinite fanout position')
            shape=Point(x,y).buffer(self.via_diameter/2)
            if not self.via_clear(x,y,pad['net']):
                raise ValueError('Fanout via violates board edge or drill clearance')
            if any(o.get('ref') and o['layer'] in (1,2) and shape.distance(o['shape'])<.1-1e-7 for o in self.obstacles):
                raise ValueError(f'Fanout via would drill an SMT land: {d}')
            if any(o['net']!=pad['net'] and shape.distance(o['shape'])<self.clearance-1e-7 for o in self.obstacles):
                raise ValueError(f'Fanout via clearance failed: {d}')
            target={**pad,'x':x,'y':y,'shape':shape}
            prepared.append((d,index,pad,target))
            self.obstacles.append(dict(net=pad['net'],layer=12,shape=shape))
        for d,index,pad,target in prepared:
            x,y=target['x'],target['y']
            result,reason=self.route_pair(pad,target,pad['net'],width,[1],False)
            if not result:raise ValueError(f'Fanout escape failed: {d}: {reason}')
            lines,_=result
            self.accept(lines,[dict(net=pad['net'],x_mm=x,y_mm=y,diameter_mm=self.via_diameter,hole_mm=self.via_hole)])
            self.pads[index]={**target,'layer':12}
