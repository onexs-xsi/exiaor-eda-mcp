"""Direct copper edits on a versioned, immutable Board IR."""
from dataclasses import asdict, replace
from math import dist
from hashlib import sha256
import json

from .candidates import electrical_regressions, finding_regressions
from .constraints import BoardRules
from .drc import check_board
from .ir import Contour, Feature, Geometry
from .layout import finite_number
from .manufacturing import fabrication_findings
from .routing import LOCAL_ROUTING
from .spatial import BoardGeometry


def point(pair):
    if not isinstance(pair, (list, tuple)) or len(pair)!=2:
        raise ValueError('需要毫米 XY 坐标')
    return tuple(round(finite_number(v, '坐标'), 6) for v in pair)


def path_vertices(feature):
    if len(feature.geometry)!=1 or len(feature.geometry[0].contours)!=1:
        raise ValueError('所选走线包含多个轮廓')
    contour = feature.geometry[0].contours[0]
    if contour.closed or any(len(seg) not in (2,3) for seg in contour.segments):
        raise ValueError('所选轮廓无法进行端点编辑')
    return (contour.start, *(seg[:2] for seg in contour.segments))


def move_vertices(feature, changes):
    path = feature.geometry[0].contours[0]
    vertices = path_vertices(feature)
    moved = [changes.get(xy, xy) for xy in vertices]
    if any(dist(a,b)<.000001 for a,b in zip(moved,moved[1:])):
        raise ValueError('编辑会生成零长度走线')
    segments = tuple((*xy, *old[2:]) for xy,old in zip(moved[1:],path.segments,strict=True))
    return replace(feature, geometry=(replace(feature.geometry[0], contours=(Contour(moved[0],segments),)),))


def reshape(board, p):
    action = p['action']
    if action == 'draw':
        net, layer = p.get('net'), p.get('layer')
        if net not in {n.name for n in board.nets} or layer not in {l.id for l in board.layers if l.copper_index is not None}:
            raise ValueError('请选择网络和活动铜层')
        rules = BoardRules(board).layer(net,layer).get('track_width') or {}
        width = finite_number(p['width_mm'] if p.get('width_mm') is not None else rules.get('preferred_mm'), '线宽')
        if width<=0:
            raise ValueError('线宽必须大于零')
        points = tuple(point(xy) for xy in (p.get('points_mm') or ()))
        if len(points)<2 or any(dist(a,b)<.000001 for a,b in zip(points,points[1:])):
            raise ValueError('走线需要至少两个坐标，相邻点不能重合')
        key = json.dumps([board.source.source_fingerprint,p.get('branch_id'),net,layer,width,points],separators=(',',':'))
        token = sha256(key.encode()).hexdigest()[:24]
        additions = [Feature(f'local-{token}-{i}','track',(layer,), (Geometry((Contour(a,(b,)),),width_mm=width),),
                             net=net,provenance=LOCAL_ROUTING) for i,(a,b) in enumerate(zip(points,points[1:]))]
        if {f.id for f in additions}.intersection(f.id for f in board.features):
            raise ValueError('当前版本中已经存在这段走线')
        return replace(board,features=(*board.features,*additions)), [f.id for f in additions]
    f = next((f for f in board.features if f.id==p.get('feature_id')),None)
    if f is None or f.locked or f.kind not in ('track','via'):
        raise ValueError('请选择可编辑的走线或过孔')
    target = point(p.get('at_mm'))
    updated = {}
    if f.kind=='via':
        if action != 'move' or f.anchor_mm is None or not f.hole or not f.hole.oval or any(not g.oval for g in f.geometry):
            raise ValueError('请选择可移动的圆形通孔')
        changes = {f.anchor_mm:target}
        def translated(g):
            return replace(g,oval=replace(g.oval,center=target))
        updated[f.id]=replace(f,anchor_mm=target,geometry=tuple(map(translated,f.geometry)),hole=translated(f.hole))
    else:
        vertices = path_vertices(f)
        if action == 'vertex':
            i = p.get('vertex')
            if type(i) is not int or not 0<=i<len(vertices):
                raise ValueError('走线端点已变化')
            changes = {vertices[i]:target}
        elif action == 'move':
            start = point(p.get('from_mm'))
            changes = {xy:point([xy[i]+target[i]-start[i] for i in range(2)]) for xy in vertices}
        else:
            raise ValueError('未知的铜编辑操作')
        updated[f.id]=move_vertices(f,changes)
    for other in board.features:
        if other.id==f.id or other.kind!='track' or other.net!=f.net or not set(f.layers).intersection(other.layers):
            continue
        if len(other.geometry)!=1 or len(other.geometry[0].contours)!=1:
            continue
        path = other.geometry[0].contours[0]
        if path.closed or any(len(seg) not in (2,3) for seg in path.segments):
            continue
        vertices = path_vertices(other)
        shared = {xy:changes[xy] for xy in vertices if xy in changes and changes[xy]!=xy}
        if shared:
            if other.locked:
                raise ValueError('相连走线已锁定')
            updated[other.id]=move_vertices(other,shared)
    return replace(board,features=tuple(updated.get(item.id,item) for item in board.features)), list(updated)


def evaluate_edit(board, parameters, manufacturing):
    candidate, affected = reshape(board,parameters)
    old, new = BoardGeometry(board), BoardGeometry(candidate)
    old.require_editable_copper()
    before = check_board(old,native_reference=False)
    after = check_board(new,native_reference=False,previous=(old,before))
    problems = electrical_regressions(before,after)
    from .routing_landings import inspect_pad_contacts
    tracks = {f for f in affected if f in new.features and new.features[f].kind=='track'}
    if tracks:
        for row in inspect_pad_contacts(new,track_ids=tracks):
            if row['weak']:
                problems.append(dict(code='pad_center_contact',severity='error',layer=row['layer'],nets=[row['net']],
                                     feature_ids=[row['pad_id'],row['track_id']],at_mm=row['at_mm']))
    if manufacturing:
        problems += finding_regressions(fabrication_findings(old),fabrication_findings(new))
    result = dict(affected_ids=affected, regressions=problems, checks=after.as_dict()['checks'],ready=not problems, eda_writes=0)
    if parameters.get('preview') or problems:
        result['geometry'] = [dict(id=uid, before=asdict(old.features[uid]) if uid in old.features else None,
                                   after=asdict(new.features[uid])) for uid in affected]
    return candidate,result
