"""Geometry overlays evaluated in physical board coordinates."""
from math import ceil
from shapely import STRtree, box, union_all
from shapely.ops import nearest_points

from .planes import audit_return_paths


def layer_overlay(spatial, report, layer, mode, signal=None, reference=None):
    if layer not in spatial.layers:
        raise ValueError('请选择物理铜层')
    rows = []
    if mode == 'density':
        outline = spatial.outline
        if outline.is_empty:
            raise ValueError('板框缺少可计量的面积')
        copper = [spatial.copper[i].shape for i in spatial.by_layer[layer]
                  if spatial.copper[i].feature.kind in ('track', 'via')]
        tree = STRtree(copper)
        x0,y0,x1,y1 = outline.bounds
        step = max(x1-x0, y1-y0) / 24
        for ix in range(ceil((x1-x0)/step)):
            for iy in range(ceil((y1-y0)/step)):
                cell = outline.intersection(box(x0+ix*step,y0+iy*step,x0+(ix+1)*step,y0+(iy+1)*step))
                if cell.area < .000001:
                    continue
                covered = [copper[i].intersection(cell) for i in tree.query(cell, predicate='intersects')]
                if covered:
                    pct = 100*union_all(covered).area/cell.area
                    if pct >= .001:
                        rows.append(dict(rect_mm=cell.bounds, at_mm=cell.representative_point().coords[0],
                                         value=round(pct,2),layer=layer))
        return dict(mode=mode, layer=layer, unit='%', label='网格内走线与过孔实铜面积占板面比例', items=sorted(rows,key=lambda r:-r['value']))
    if mode == 'clearance':
        for margin in sorted(report.margins,key=lambda m:m.ratio):
            if margin.layer!=layer:
                continue
            first,second = (spatial.regions.get(uid) for uid in margin.ids)
            if first is None or second is None:
                continue
            a,b = nearest_points(first,second)
            rows.append(dict(at_mm=((a.x+b.x)/2,(a.y+b.y)/2),layer=layer,value=round(margin.ratio,3),
                             rule=margin.key,feature_ids=margin.ids))
        return dict(mode=mode,layer=layer,unit='×',label='邻近铜对实测间距 / 规则下限（采样至 1.3 倍）',items=rows)
    if mode!='reference' or not signal or not reference:
        raise ValueError('回流投影需要选择信号网络和参考网络')
    audit=audit_return_paths(spatial, signal_nets=[signal], reference_net=reference)
    for net in audit['signals']:
        for row in net['layers']:
            if row['layer']==layer:
                rows.extend({**r,'signal_layer':layer,'value':r['uncovered_mm']} for r in row['references'])
    return dict(mode=mode,layer=layer,unit='mm',label=f'{signal} 在相邻 {reference} 参考铜上的几何投影',items=rows,
                limitations=audit['limitations'])
