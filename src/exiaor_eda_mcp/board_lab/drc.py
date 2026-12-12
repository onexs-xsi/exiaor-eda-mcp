"""Offline PCB rule checks over measured layer-local copper."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from shapely import STRtree
from shapely.ops import nearest_points, unary_union

from .calibration import connectivity_diagnostic, has_native_zero_ratlines
from .repour import PROVENANCE as REPOUR_PROVENANCE
from .constraints import BoardRules, forbids, pair_key
from .layout import finite_number
from .spatial import airwires, area, centerlines, connectivity

_SEVERITIES = ('fatal', 'error', 'warning', 'info')
_PRECISION = .0005


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    severity: str
    feature_ids: tuple
    nets: tuple
    layer: str | None
    at_mm: tuple | None
    measured: float | None = None
    required: float | None = None
    rule: str | None = None


@dataclass(frozen=True, slots=True)
class Margin:
    key: str
    layer: str
    ids: tuple[str, str]
    ratio: float


@dataclass(frozen=True, slots=True)
class DrcReport:
    findings: tuple[Finding, ...]
    margins: tuple[Margin, ...]
    ratlines: tuple[dict, ...]
    limitations: tuple[str, ...]
    checked_copper_pairs: int
    incremental_copper: bool

    def as_dict(self):
        counts = Counter(f.severity for f in self.findings)
        return {'checks': dict((level, counts[level]) for level in _SEVERITIES),
                'by_check': dict(Counter(f.code for f in self.findings)),
                'violations': [asdict(f) for f in self.findings],
                'ratlines': list(self.ratlines), 'limitations': list(self.limitations),
                'checked_copper_pairs': self.checked_copper_pairs,
                'incremental_copper': self.incremental_copper,
                'clearance_sample_count': len(self.margins)}


def _position(shape, other=None):
    if other is None:
        point = shape.representative_point()
        return point.x, point.y
    a, b = nearest_points(shape, other)
    return (a.x+b.x)/2, (a.y+b.y)/2


def _finding(code, severity, items, layer=None, at=None, measured=None, required=None, rule=None):
    ids = tuple(sorted({f.id for f in items}))
    nets = tuple(sorted({f.net for f in items if f.net}))
    return Finding(code, severity, ids, nets, layer, at, measured, required, rule)


def _identity(f):
    return f.code, f.rule or '', f.layer or '', f.feature_ids, f.nets


def _copper_pairs(spatial, rules, focus):
    findings, margins = {}, {}
    checked = 0
    for i, first in enumerate(spatial.copper):
        a = first.feature
        for j in spatial.nearby(first.layer, first.shape, rules.maximum_clearance * 1.3):
            if j <= i:
                continue
            other = spatial.copper[j]
            b = other.feature
            if a.id == b.id or a.net and a.net == b.net or focus is not None and a.id not in focus and b.id not in focus:
                continue
            checked += 1
            key = pair_key(a.kind, b.kind)
            minimum = rules.clearance(key, first.layer, a.net, b.net)
            if 'poured' in (a.kind, b.kind):
                peer = b if a.kind == 'poured' else a
                zone_gap = rules.zone_clearance(peer.kind, a.net, b.net)
                if zone_gap is not None:
                    key, minimum = 'copperZoneClearance', zone_gap
                elif minimum is None and REPOUR_PROVENANCE in (a.provenance, b.provenance):
                    key, minimum = 'localPourClearance', rules.pour_clearance(peer.kind, first.layer, a.net, b.net)
            distance = first.shape.distance(other.shape)
            if minimum and distance <= 1.3 * minimum:
                ids = tuple(sorted((a.id, b.id)))
                margin = Margin(key, first.layer, ids, distance / minimum)
                index = key, first.layer, ids
                if index not in margins or margin.ratio < margins[index].ratio:
                    margins[index] = margin
            if distance == 0:
                code, severity = ('short', 'fatal') if a.net and b.net else ('unassigned_copper_contact', 'warning')
            elif minimum is not None and distance + _PRECISION < minimum:
                code, severity = 'copper_clearance', 'error'
            else:
                continue
            item = _finding(code, severity, (a,b), first.layer, _position(first.shape,other.shape),
                            distance, minimum, key)
            index = _identity(item)
            if index not in findings or distance < findings[index].measured:
                findings[index] = item
    return findings, margins, checked


def _physical_rules(spatial, rules, annular, hole_gap):
    board = spatial.outline
    edge = board.boundary
    tolerance_face = board.buffer(_PRECISION)
    regions = spatial.regions
    features = spatial.features
    for f in features.values():
        region = regions.get(f.id)
        if f.kind == 'component' and region is not None and not board.is_empty:
            owns_mechanical_hole = any(spatial.features[uid].owner_id==f.id for uid in spatial.holes
                                       if spatial.features[uid].kind=='npth')
            if not owns_mechanical_hole and not tolerance_face.covers(region):
                code, level = _mechanical_code('board_edge', f)
                yield _finding(code, level, (f,), f.layers[0], _position(region.difference(board)))
        if f.kind == 'poured' and region is not None and not board.is_empty:
            if not tolerance_face.covers(region):
                yield _finding('poured_board_edge', 'error', (f,), f.layers[0], _position(region.difference(board)))
            elif f.provenance == REPOUR_PROVENANCE:
                limit = rules.pour_edge(f.layers[0], f.net)
                gap = region.distance(edge)
                if limit is not None and gap + _PRECISION < limit:
                    yield _finding('poured_board_edge', 'error', (f,), f.layers[0], _position(region, edge), gap, limit)
        if f.kind not in ('track', 'via'):
            continue
        for layer in f.layers:
            limits = rules.layer(f.net, layer).get('track_width')
            if f.kind == 'track' and limits:
                at = None
                for width in sorted({shape.width_mm for shape in f.geometry}):
                    if width + _PRECISION < limits['minimum_mm']:
                        at = at or (_position(region) if region is not None else f.anchor_mm)
                        yield _finding('track_width_min', 'fatal', (f,), layer, at, width, limits['minimum_mm'])
                    elif width - _PRECISION > limits['maximum_mm']:
                        at = at or (_position(region) if region is not None else f.anchor_mm)
                        yield _finding('track_width_max', 'error', (f,), layer, at, width, limits['maximum_mm'])
            limit = rules.edge(f.kind, layer, f.net)
            if region is not None and not board.is_empty:
                gap = region.distance(edge) if board.covers(region) else 0.0
                if not tolerance_face.covers(region) or limit is not None and gap + _PRECISION < limit:
                    yield _finding('copper_board_edge', 'fatal', (f,), layer, _position(region,edge), gap, limit)
    for uid, hole in spatial.holes.items():
        f = features[uid]
        land = regions.get(uid)
        if f.plated is True and land is not None:
            ring = hole.distance(land.boundary) if land.covers(hole) else 0.0
            if not land.buffer(_PRECISION).covers(hole) or annular is not None and ring + _PRECISION < annular:
                yield _finding('annular_ring', 'fatal', (f,), at=_position(hole), measured=ring, required=annular)
    drills = tuple(spatial.holes.items())
    tree = STRtree([hole for _, hole in drills])
    source = spatial.board.source.object_ids
    for i, (uid, a) in enumerate(drills):
        for index in tree.query(a, predicate='dwithin', distance=hole_gap or 0):
            j = int(index)
            if j <= i:
                continue
            other, b = drills[j]
            if source.get(uid, uid)==source.get(other, other):
                continue
            gap = a.distance(b)
            if gap == 0 or hole_gap is not None and gap + _PRECISION < hole_gap:
                yield _finding('drill_clearance', 'fatal', (features[uid],features[other]),
                               at=_position(a,b), measured=gap, required=hole_gap)


def _mechanical_code(kind, *components):
    if any(f.provenance=='native component envelope' for f in components):
        return f'component_envelope_{kind}', 'warning'
    return f'component_{kind}', 'fatal'


def _outline_slots(spatial, spacing):
    if not spacing or not spatial.slots:
        return
    minimum = spacing['minimum_mm']
    for outline in spatial.features.values():
        if outline.kind != 'outline' or outline.slot_region:
            continue
        edge = unary_union([area(g, face=True) for g in outline.geometry]).boundary
        if edge.is_empty:
            continue
        for uid, slot in spatial.slots.items():
            gap = slot.distance(edge)
            if gap + _PRECISION < minimum:
                yield _finding('board_outline_slot_clearance', 'error', (outline, spatial.features[uid]),
                               'outline', _position(slot, edge), gap, minimum, spacing['name'])


def _placements_and_regions(spatial, rules):
    regions, features = spatial.regions, spatial.features
    components = [f for f in features.values() if f.kind=='component' and f.id in regions]
    tree = STRtree([regions[f.id] for f in components])
    for i, f in enumerate(components):
        body = regions[f.id]
        for j in tree.query(body, predicate='intersects'):
            other = components[int(j)]
            if int(j)>i and set(f.layers).intersection(other.layers):
                collide = body.intersection(regions[other.id])
                if collide.area > .001:
                    code, level = _mechanical_code('overlap', f, other)
                    yield _finding(code, level, (f,other), f.layers[0], _position(collide))
        for uid, hole in spatial.holes.items():
            blocker=features[uid]
            if blocker.kind=='npth' and blocker.owner_id!=f.id and body.intersection(hole).area>.001:
                code, level = _mechanical_code('drill_overlap', f)
                yield _finding(code, level, (f,blocker), f.layers[0], _position(body,hole))
    for f in features.values():
        if f.kind not in ('keepout','protected') or f.id not in regions:
            continue
        region = regions[f.id]
        for layer in set(f.layers).intersection(spatial.layers):
            if f.kind == 'keepout' and forbids(f,'component',native=True):
                for index in tree.query(region, predicate='intersects'):
                    part=components[int(index)]
                    if layer in part.layers and region.intersection(regions[part.id]).area>.001:
                        code, level = _mechanical_code('keepout', part)
                        yield _finding(code,level,(f,part),layer,_position(region,regions[part.id]))
            native_boundary = bool(f.native_keepout_rules)
            for index in spatial.nearby(layer,region,0 if native_boundary else rules.maximum_clearance):
                item=spatial.copper[index]
                if f.kind=='keepout' and not forbids(f,item.feature.kind,native=True):
                    continue
                key = 'RuleType' if native_boundary else pair_key('keepout', item.feature.kind)
                limit = None if native_boundary else rules.clearance(key, layer, item.feature.net)
                distance=region.distance(item.shape)
                if distance==0 or limit is not None and distance+_PRECISION<limit:
                    kind='protected_copper' if f.kind=='protected' else 'copper_keepout'
                    yield _finding(kind,'error',(item.feature,f),layer,_position(region,item.shape),
                                   distance,limit,key)


def _silkscreen(spatial):
    if not spatial.layers:
        return
    faces={'silk-top':spatial.layers[0], 'silk-bottom':spatial.layers[-1]}
    for f in spatial.features.values():
        if f.kind not in ('artwork','text','fill') or f.id not in spatial.regions:
            continue
        shape=spatial.regions[f.id]
        for silk in f.layers:
            if silk not in faces:
                continue
            for index in spatial.nearby(faces[silk],shape):
                pads=spatial.copper[index]
                if pads.feature.kind=='pad':
                    yield _finding('silkscreen_pad','warning',(f,pads.feature),silk,_position(shape,pads.shape))
            board=spatial.outline
            if not board.is_empty and not board.buffer(_PRECISION).covers(shape):
                yield _finding('silkscreen_edge','warning',(f,),silk,_position(shape.difference(board)))


def _track_data(spatial):
    nets = defaultdict(list)
    for feature in spatial.features.values():
        if feature.kind == 'track' and feature.net:
            for line in centerlines(feature):
                nets[feature.net].append((feature,line))
    return nets


def _length_and_pairs(spatial, rules, equal_length_tolerances_mm):
    tracks = _track_data(spatial)
    from .signal_paths import signal_path
    sets = [*(spatial.board.rules.get('equal_length_groups') or {}).values(),
            *(spatial.board.rules.get('differential_pairs') or {}).values()]
    lengths = {}
    for net in {net for group in sets for net in group if net in tracks}:
        try:
            lengths[net] = signal_path(spatial,net)['length_mm']
        except ValueError:
            continue
    for group,nets in (spatial.board.rules.get('equal_length_groups') or {}).items():
        rows = [(net,lengths[net]) for net in nets if net in lengths]
        if len(rows)<2 or len(rows)!=len(nets):
            continue
        maximum, minimum = max(rows,key=lambda r:r[1]), min(rows,key=lambda r:r[1])
        if group not in equal_length_tolerances_mm:
            continue
        tolerance=finite_number(equal_length_tolerances_mm[group],'等长组容差')
        if tolerance<0:
            raise ValueError('等长组容差不得为负')
        if maximum[1]-minimum[1] > tolerance+_PRECISION:
            names = tuple(sorted((minimum[0],maximum[0])))
            yield Finding('length_mismatch','warning',(),names,None,None,maximum[1]-minimum[1],tolerance,group)
    for pair,nets in (spatial.board.rules.get('differential_pairs') or {}).items():
        if len(nets)!=2 or any(net not in tracks for net in nets):
            continue
        a,b=nets
        preset=rules.net_rules.get(a,{}).get('differential_preset')
        limits=(spatial.board.rules.get('differential_presets') or {}).get(preset,{})
        scope = [row for layer,row in limits.items()
                 if any(f.layers[0]==layer for net in nets for f,_ in tracks[net])]
        tolerances=[row['length_tolerance_mm'] for row in scope if row.get('length_tolerance_mm') is not None]
        delta=abs(lengths[a]-lengths[b]) if a in lengths and b in lengths else None
        if tolerances and delta is not None and delta>min(tolerances)+_PRECISION:
            yield Finding('differential_length','error',(),tuple(sorted(nets)),None,None,delta,min(tolerances),pair)
        for f,_ in tracks[a]:
            layer=f.layers[0]
            clearance=(limits.get(layer) or {}).get('clearances_mm')
            if not isinstance(clearance,(tuple,list)) or not clearance:
                continue
            minimum=min(clearance)
            for j in spatial.nearby(layer,spatial.regions[f.id],minimum):
                other=spatial.copper[j]
                if other.feature.kind!='track' or other.feature.net!=b:
                    continue
                distance=spatial.regions[f.id].distance(other.shape)
                if distance+_PRECISION<minimum:
                    yield _finding('differential_gap','error',(f,other.feature),layer,
                                   _position(spatial.regions[f.id],other.shape),distance,minimum,pair)


def check_board(spatial, *, baseline=None, annular_min_mm=None, hole_gap_mm=None,
                equal_length_tolerances_mm=None, previous=None, native_reference=True):
    """Check copper, connectivity and mechanics. Reuse unchanged copper pairs when supplied."""
    rules=BoardRules(spatial.board)
    if annular_min_mm is not None:
        annular_min_mm=finite_number(annular_min_mm,'最小环宽')
        if annular_min_mm<0:
            raise ValueError('最小环宽不得为负')
    if hole_gap_mm is not None:
        hole_gap_mm=finite_number(hole_gap_mm,'最小孔距')
        if hole_gap_mm<0:
            raise ValueError('最小孔距不得为负')
    if rules.hole_gap is not None:
        hole_gap_mm = max(rules.hole_gap, hole_gap_mm or 0.)
    info=[]
    if spatial.outline.is_empty:
        info.append('板框未闭合，无法核对板边。')
    if not rules.net_rules or spatial.board.rules.get('state')!='available':
        info.append('部分网络缺少逐层官方规则。')
    if spatial.unresolved or any(k.get('missing') for k in spatial.board.coverage_audit.values()):
        info.append('源镜像有未解码图元，局部检查结果有覆盖限制。')
    if spatial.unavailable_pour_ids:
        info.append(f'{len(spatial.unavailable_pour_ids)} 处铺铜缺少实填数据，连通与净空按已取得的铜形检查。')
    if annular_min_mm is None:
        info.append('官方导出缺少环宽下限，默认检查环宽破边。')
    if hole_gap_mm is None:
        info.append('未取得钻孔间距下限，默认检查孔相交。')
    if rules.outline_slot is None and (spatial.slots or any(f.kind == 'npth' for f in spatial.features.values())):
        info.append('未取得明确启用的原生板框到槽区间距规则。')
    if any(f.kind=='text' and f.id not in spatial.regions for f in spatial.features.values()):
        info.append('丝印文字缺少精确轮廓，文字压盘未计入。')
    tolerances=equal_length_tolerances_mm or {}
    if set(spatial.board.rules.get('equal_length_groups') or {})-tolerances.keys():
        info.append('部分等长组缺少相对长度容差。')
    info.append('器件外包络交叠标记为待核查。')
    if any(pour.rebuilt for pour in spatial.board.copper_pours):
        info.append('本地重铺按实心直连铜形检查。原生热焊、最小覆铜细度和制板验证仍待核对。')
    else:
        info.append('覆铜使用镜像保留的上次实填轮廓。')
    focus=None
    retained,old_margins={},{}
    if previous:
        old_spatial, old=previous
        if (old_spatial.board.source.source_fingerprint==spatial.board.source.source_fingerprint and
                old_spatial.board.rules==spatial.board.rules):
            focus={key for key in spatial.features.keys()|old_spatial.features.keys()
                   if spatial.features.get(key)!=old_spatial.features.get(key)}
            retained={_identity(row):row for row in old.findings if row.code in ('short','unassigned_copper_contact','copper_clearance')
                      and not focus.intersection(row.feature_ids)}
            old_margins={(row.key,row.layer,row.ids):row for row in old.margins if not focus.intersection(row.ids)}
    copper,margins,checked=_copper_pairs(spatial,rules,focus)
    retained.update(copper)
    old_margins.update(margins)
    checks=list(retained.values())
    checks.extend(_physical_rules(spatial,rules,annular_min_mm,hole_gap_mm))
    checks.extend(_outline_slots(spatial,rules.outline_slot))
    checks.extend(_placements_and_regions(spatial,rules))
    checks.extend(_silkscreen(spatial))
    checks.extend(_length_and_pairs(spatial,rules,tolerances))
    groups=connectivity(spatial)
    wires=airwires(spatial,groups)
    native_zero = native_reference and has_native_zero_ratlines(spatial.board)
    diagnosed = False
    for net,islands in groups.items():
        if len(islands)>1:
            if native_zero and (diagnostic := connectivity_diagnostic(spatial, islands)):
                code, first, second, gap = diagnostic
                checks.append(_finding(code, 'warning', (first.feature, second.feature), first.layer,
                                       _position(first.shape, second.shape), gap, rule='pcb_Document.getRatlines'))
                diagnosed = True
                continue
            wire=next((row for row in wires if row['net']==net),None)
            at=wire['start_mm'] if wire else None
            ids=tuple(sorted({p for island in islands for p in island.pads}))
            checks.append(Finding('open','error',ids,(net,),None,at,len(islands),1))
    if diagnosed:
        info.append('同源原生飞线为零。钻孔内焊盘或同一实填覆铜的局部分岛仍按测得铜形保留飞线。')
    if baseline:
        for old in baseline.features:
            if old.kind!='component' or not old.locked:
                continue
            new=spatial.features.get(old.id)
            if new is None or any(getattr(old,key)!=getattr(new,key) for key in ('anchor_mm','rotation_deg','layers','geometry')):
                checks.append(_finding('locked_component_changed','fatal',(old,),at=old.anchor_mm))
    unique={}
    for row in checks:
        key=_identity(row)
        previous_row=unique.get(key)
        if previous_row is None or row.measured is not None and previous_row.measured is not None and row.measured<previous_row.measured:
            unique[key]=row
    ordered=tuple(sorted(unique.values(),key=lambda row:(_SEVERITIES.index(row.severity),_identity(row))))
    return DrcReport(ordered,tuple(old_margins[k] for k in sorted(old_margins)),tuple(wires),tuple(info),checked,focus is not None)
