"""Native straight POLY contours for board/document layers; no guessed curves."""
from copy import deepcopy
import math
from .library_spec import footprint_lines, MIL
from .text_patch import source_records


def path_segments(path):
    if (not isinstance(path,list) or len(path)<5 or path[2]!='L'
            or (len(path)-3)%2 or any(not isinstance(v,(int,float)) or isinstance(v,bool)
            or not math.isfinite(v) for v in path[:2]+path[3:])):
        raise ValueError('Expected a measured straight native outline path')
    points=[path[:2]]+[path[i:i+2] for i in range(3,len(path),2)]
    return [a+b for a,b in zip(points,points[1:])]


def equivalent_path(actual, expected, tolerance=.001):
    """Compare measured linear contours without changing their connectivity.

    The current host may reverse a contour or move a closed loop's start.
    Retain vertex count and closure; an open path permits reversal only.
    """
    try:
        observed_segments=path_segments(actual)
        expected_segments=path_segments(expected)
    except ValueError:
        return False
    if len(observed_segments)!=len(expected_segments):return False
    observed=[observed_segments[0][:2]]+[s[2:] for s in observed_segments]
    wanted=[expected_segments[0][:2]]+[s[2:] for s in expected_segments]
    closed=wanted[0]==wanted[-1]
    if (observed[0]==observed[-1])!=closed:return False
    if closed:observed=observed[:-1];wanted=wanted[:-1]
    for direction in (observed,observed[::-1]):
        for offset in range(len(direction) if closed else 1):
            candidate=direction[offset:]+direction[:offset]
            if all(abs(a-b)<=tolerance for p,q in zip(candidate,wanted) for a,b in zip(p,q)):
                return True
    return False


def editor_graphics(response):
    result=deepcopy(response['graphics'])
    for row in source_records(response['source']):
        if row['key'][0]!='POLY':continue
        p=row['properties']
        for i,coords in enumerate(path_segments(p.get('path'))):
            result.append({'PrimitiveId':str(row['key'][1])+':'+str(i),'Layer':p['layerId'],
                           'LineWidth':p['width'],**dict(zip(['StartX','StartY','EndX','EndY'],coords))})
    return result


def export_graphics(graphics):
    result=[]
    for g in graphics:
        if g['kind']!='POLY':result.append(g);continue
        for coords in path_segments(g['path']):
            result.append({'kind':'LINE','layer':g['layer'],'width':g['width'],
                           **dict(zip(['start_x','start_y','end_x','end_y'],coords))})
    return result


def contours(spec):
    result=[]
    for line in footprint_lines(spec):
        coords=[round(v*MIL,6) for v in line['points']]
        layer=line['layer'];width=round(line['width']*MIL,6)
        if result and result[-1]['layer']==layer and result[-1]['width']==width and result[-1]['path'][-2:]==coords[:2]:
            result[-1]['path']+=coords[2:]
        else:result.append({'layer':layer,'width':width,'path':coords[:2]+['L']+coords[2:]})
    return result
