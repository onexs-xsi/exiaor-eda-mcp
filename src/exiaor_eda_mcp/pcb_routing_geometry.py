"""Verified native routing boundary, separate from the rectangular search extent."""
from collections import Counter

from shapely.geometry import LineString, Point, Polygon, box

from .board_lab.adapters.jlceda_geometry import path_contour
from .board_lab.geometry import contour_points, point_bounds
from .board_lab.spatial import CURVE_ERROR_MM, path_points
from .pcb_geometry import MM_PER_MIL, number, rectangle, verify_rectangle

EDGE_MM = .25
# Chords may cut across a concave edge. Keep the full chord error on the
# material side, plus a margin for four-decimal native mil quantization.
GUARD = CURVE_ERROR_MM + .00001
_METADATA = frozenset("""
    DOCHEAD CANVAS LAYER LAYER_PHYS ACTIVE_LAYER NET RULE_TEMPLATE RULE RULE_SELECTOR
    PRIMITIVE SILK_OPTS D3_ATTRIBUTE PREFERENCE PANELIZE COMPONENT ATTR PAD_NET
    GROUP PARTITION NETCLASS NET_CLASS VARIANT
""".split())


def _polygon(raw):
    if not isinstance(raw, list) or len(raw) > 16000:
        raise ValueError('Expected one bounded native polygon path')
    contour = path_contour(raw)
    if not contour.closed or any(len(seg) not in (2, 3) for seg in contour.segments):
        raise ValueError('Routing requires an explicitly closed line/arc outline')
    if raw[0] not in ('R', 'CIRCLE') and contour.segments[-1][:2] != contour.start:
        raise ValueError('Open routing outline')
    bounds = point_bounds(contour_points(contour))
    if max(bounds[2]-bounds[0], bounds[3]-bounds[1]) > 1000.001:
        raise ValueError('Routing outline exceeds the supported extent')
    poly = Polygon(path_points(contour))
    if not poly.is_valid or poly.is_empty or not poly.area or poly.minimum_clearance <= 2*GUARD:
        raise ValueError('Degenerate, ambiguous or self-intersecting routing outline')
    return poly, bounds


def routing_domain(scene, board):
    if (not isinstance(board, dict) or not {'width_mm', 'height_mm'} <= board.keys()
            or board.keys() - {'x_mm', 'y_mm', 'width_mm', 'height_mm'}):
        raise ValueError('board accepts width_mm, height_mm and optional x_mm, y_mm. Pass clearance_mm at the top level.')
    size = rectangle(**board)
    if scene.get('warnings'):
        raise ValueError('Resolve PCB source warnings before routing')
    rows = scene.get('records')
    if rows is None:
        rows = [dict(row, type=kind.upper()) for kind in ('line','poly','arc','fill','via')
                for row in scene.get(kind, [])]
    else:
        for section in ('line','poly','arc','fill','via'):
            if [r for r in rows if r['type']==section.upper()] != scene.get(section, []):
                raise ValueError('Inconsistent routing snapshot sections')
    edges = []
    for row in rows:
        kind = row['type']
        if kind in _METADATA:
            continue
        p = row['properties']
        layer = p.get('layerId')
        if layer == 11:
            if kind not in ('LINE','POLY') or p.get('netName'):
                raise ValueError('Unsupported board outline or cutout')
            edges.append(row)
        elif kind == 'POLY':
            if layer not in (3, 4) or p.get('netName') or p.get('polyType') not in (None, 'NORMAL'):
                raise ValueError('Unmodeled non-silk polygon prevents routing')
        elif kind not in ('LINE','VIA','FILL'):
            raise ValueError(f'Unmodeled PCB object prevents routing: {kind}')
    if len(edges)==1 and edges[0]['type']=='POLY':
        p = edges[0]['properties']
        if p.get('polyType') not in ('NORMAL','BOARD_OUTLINE'):
            raise ValueError('Require an outer board contour')
        layers = [r['properties'] for r in rows if r['type']=='LAYER'
                  and (r['properties'].get('layerId')==11 or r['properties'].get('layerType')=='OUTLINE')]
        if (len(layers)!=1 or layers[0].get('layerId')!=11 or layers[0].get('layerType')!='OUTLINE'
                or layers[0].get('use') is not True):
            raise ValueError('Expected one enabled physical outline layer')
        face, bounds = _polygon(p['path'])
        x,y = size['x_mm'],size['y_mm']
        if any(abs(i-j)>.0001 for i,j in zip(bounds,(x,y,x+size['width_mm'],y+size['height_mm']),strict=True)):
            raise ValueError('Requested board extent disagrees with the closed outline')
        mode = 'closed_poly'
    else:
        if any(row['type']!='LINE' for row in edges):
            raise ValueError('Multiple or mixed board outlines are unsupported')
        lines = [dict(Layer=11, StartX=p['startX'], StartY=p['startY'], EndX=p['endX'], EndY=p['endY'])
                 for p in (row['properties'] for row in edges)]
        verify_rectangle(lines, size)
        # Do not join endpoints across an open gap, even within extent tolerance.
        vertices = Counter((p[a], p[b]) for p in lines for a,b in (('StartX','StartY'),('EndX','EndY')))
        if len(vertices)!=4 or set(vertices.values())!={2}:
            raise ValueError('Rectangle must be closed')
        from shapely.ops import polygonize
        faces = list(polygonize([LineString([(p['StartX'],p['StartY']), (p['EndX'],p['EndY'])]) for p in lines]))
        if len(faces)!=1:
            raise ValueError('Expected one rectangular board')
        face = faces[0]
        if not face.is_valid or not face.area:
            raise ValueError('Invalid line rectangle')
        bounds, mode = face.bounds, 'line_rectangle'
    return face, dict(kind=mode, closed=True, bounds_mm=list(bounds), edge_mm=EDGE_MM,
                      tolerance_guard_mm=GUARD, area_mm2_approx=face.area)


def protected_fill(row):
    p = row['properties']
    paths = p.get('path')
    if (p.get('layerId')!=12 or p.get('fillStyle')!='SOLID' or p.get('netName')
            or p.get('networkList') or p.get('refs') or p.get('preNet') or p.get('isBridgingCopper')
            or not isinstance(paths,list) or len(paths)!=1 or number(p['width'])<0):
        raise ValueError('Only isolated solid all-layer fills can be reserved for routing')
    _,bounds = _polygon(paths[0])
    # Reserve the complete outer envelope including the border on every layer.
    return dict(id=row['id'],layer=12,net=None,
                shape=box(*bounds).buffer(p['width']*MM_PER_MIL/2+GUARD,join_style='mitre'))


def validate_edges(face, lines, vias):
    def rounded(value):
        return round(number(value)/MM_PER_MIL,4)*MM_PER_MIL
    def require(shape, diameter):
        if not face.covers(shape) or shape.distance(face.boundary) < EDGE_MM+GUARD+rounded(diameter)/2:
            raise ValueError('Rounded route would violate the verified physical board edge')
    for line in lines:
        require(LineString([tuple(map(rounded, line[k])) for k in ('start_mm','end_mm')]),line['width_mm'])
    for via in vias:
        require(Point(rounded(via['x_mm']),rounded(via['y_mm'])),via['diameter_mm'])
