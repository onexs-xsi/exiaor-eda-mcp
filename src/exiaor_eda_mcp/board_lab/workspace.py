"""Read models for immutable board versions, their quality evidence and comparisons."""
import asyncio
from collections import Counter, OrderedDict, defaultdict
from dataclasses import asdict
import json

from .constraints import BoardRules
from .drc import _PRECISION
from .history import ACTIVE_RUN_STATES, routing_runs
from .mirror import read_mirror
from .route_experiment import measure
from .scoring import score_board
from .spatial import centerlines
from ..store import now


def page_bounds(p, default=30):
    offset, limit = p.get('offset', 0), p.get('limit', default)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('分页范围无效')
    return offset, limit


def library(store, p):
    offset, limit = page_bounds(p)
    query = str(p.get('query') or '').strip().casefold()
    # Resolve the newest visible version before paginating, even for old boards.
    rows = store.db.execute("""
        WITH latest AS (
            SELECT json_extract(v.value,'$.candidate.mirror_id') AS design,
                   count(*) AS versions, max(v.rowid) AS last_row
            FROM artifacts v LEFT JOIN board_lab_archived_history h ON h.item_id=v.id
            WHERE v.kind='board-lab-candidate' AND h.item_id IS NULL
            GROUP BY design
        )
        SELECT a.id,json_extract(a.value,'$.header.board_name'),
               json_extract(a.value,'$.header.captured_at'),json_extract(a.value,'$.header.document_id'),
               json_extract(a.value,'$.header.project_id'),json_extract(a.value,'$.header.source_fingerprint'),
               m.bytes,n.value,a.created,l.versions,c.id,json_extract(c.value,'$.candidate.operation'),
               c.created,k.name
        FROM artifacts a LEFT JOIN artifact_meta m ON m.id=a.id
        LEFT JOIN board_lab_mirror_labels n ON n.mirror_id=a.id
        LEFT JOIN latest l ON l.design=a.id
        LEFT JOIN artifacts c ON c.rowid=l.last_row
        LEFT JOIN board_lab_retained_candidates k ON k.branch_id=c.id
        WHERE a.kind='board-lab-mirror'
        ORDER BY CASE WHEN ? THEN coalesce(l.last_row,a.rowid) ELSE a.rowid END DESC""",
        (bool(p.get('design_home')),))
    items = []
    total = 0
    for uid, name, when, document, project, fingerprint, size, raw, created, count, branch, op, changed, label in rows:
        note = json.loads(raw) if raw else {}
        trashed = bool(note.get('deleted_at'))
        if trashed != bool(p.get('trashed')):
            continue
        if not trashed and bool(note.get('archived')) != bool(p.get('archived')):
            continue
        if p.get('favorites') and not note.get('favorite'):
            continue
        fields = (uid, name, when, document, project, fingerprint, note.get('alias'), note.get('note'), *note.get('tags', []))
        if query and not all(word in ' '.join(str(value or '') for value in fields).casefold() for word in query.split()):
            continue
        if offset <= total < offset + limit:
            items.append(dict(mirror_id=uid, board_name=name, captured_at=when, design_created_at=created, document_id=document,
                              project_id=project, source_fingerprint=fingerprint, bytes=size, **note))
            if branch and not trashed:
                items[-1].update(candidate_count=count, latest_candidate=dict(
                    branch_id=branch, operation=op, created_at=changed, name=label))
        total += 1
    return dict(items=items, total=total, offset=offset, next_offset=offset+limit if offset+limit < total else None)


def design_name(p):
    name = p.get('design_name', '')
    if not isinstance(name, str) or len(name) > 100 or any(not c.isprintable() for c in name):
        raise ValueError('请填写不超过 100 个字符的单行设计名称')
    return name.strip()


def _mirror_label(db, mirror):
    row = db.execute('SELECT value FROM board_lab_mirror_labels WHERE mirror_id=?', (mirror,)).fetchone()
    return json.loads(row[0]) if row else {}


def _save_label(db, mirror, data):
    db.execute('INSERT OR REPLACE INTO board_lab_mirror_labels VALUES (?,?)',
               (mirror, json.dumps(data, ensure_ascii=False)))


def set_label(lab, p):
    mirror = p['mirror_id']
    lab._verify(mirror)
    if denied := lab.gate(p):
        return denied
    data = _mirror_label(lab.store.db, mirror)
    for field, maximum in (('alias', 100), ('note', 2000)):
        if field in p:
            value = p[field]
            if not isinstance(value, str) or len(value) > maximum:
                raise ValueError('镜像名称或批注过长')
            data[field] = value.strip()
    for field in ('archived', 'favorite'):
        if field in p:
            if type(p[field]) is not bool:
                raise ValueError('归档和收藏需要布尔值')
            data[field] = p[field]
    if 'tags' in p:
        tags = p['tags']
        if not isinstance(tags, list) or len(tags)>20 or any(not isinstance(t,str) or len(t)>40 for t in tags):
            raise ValueError('标签应为最多 20 个短文本')
        data['tags'] = list(dict.fromkeys(t.strip() for t in tags if t.strip()))
    with lab.store.db:
        _save_label(lab.store.db, mirror, data)
    return {'mirror_id':mirror, 'state':'saved', **data}


def mirror_lifecycle(lab, p):
    mirror, action = p['mirror_id'], p.get('action')
    if action == 'new_design':
        if denied := lab.gate(p):
            return denied
        name = design_name(p)
        if not name or p.get('branch_id') is not None:
            raise ValueError('请为新设计命名，只能沿用原板基准')
        lab._verify(mirror)
        if _mirror_label(lab.store.db, mirror).get('archived'):
            raise ValueError('请先恢复已归档的设计')
        # Copy only the captured board. Never count candidate edits as native PCB content.
        raw, = lab.store.db.execute('SELECT value FROM artifacts WHERE id=? AND kind=?',
                                    (mirror, 'board-lab-mirror')).fetchone()
        new_id = lab.store.save_serialized('board-lab-mirror', raw)
        with lab.store.db:
            _save_label(lab.store.db, new_id, {'alias': name})
        return {'state':'created', 'mirror_id':new_id, 'alias':name, 'source_id':mirror}
    if action not in ('trash', 'restore'):
        raise ValueError('未知的镜像管理操作')
    if denied := lab.gate(p):
        return denied
    db = lab.store.db
    with db:
        db.execute('BEGIN IMMEDIATE')
        lab._verify(mirror, include_deleted=True)
        data = _mirror_label(db, mirror)
        if action == 'trash' and not data.get('deleted_at'):
            if any(row['state'] in ACTIVE_RUN_STATES for row in routing_runs(db, mirror)):
                raise ValueError('该镜像仍在布线迭代，请等待迭代结束后再删除。')
            pending = db.execute('''
                SELECT 1 FROM board_lab_writebacks AS w
                WHERE json_extract(w.value,'$.mirror_id')=? AND (
                    json_extract(w.value,'$.state') IN ('queued','writing') OR EXISTS (
                        SELECT 1 FROM workbench_proposals AS p
                        WHERE p.id=json_extract(w.value,'$.proposal_id') AND p.state='pending'
                    )
                ) LIMIT 1
            ''', (mirror,)).fetchone()
            if pending:
                raise ValueError('该镜像有待审或进行中的写回，请先处理该任务。')
            data['deleted_at'] = now()
            _save_label(db, mirror, data)
        elif action == 'restore' and data.pop('deleted_at', None):
            _save_label(db, mirror, data)
    return {'mirror_id':mirror, 'state':'trashed' if action=='trash' else 'restored', **data}


def geometry_stats(board):
    counts = Counter(f.kind for f in board.features)
    return dict(tracks=counts['track'], vias=counts['via'], pads=counts['pad'], components=counts['component'],
                fills=sum(bool(p.filled_ids) for p in board.copper_pours), pours=len(board.copper_pours))


def _fraction(numerator, denominator):
    return {'numerator':numerator, 'denominator':denominator,
            'percent':round(100*numerator/denominator, 2) if denominator else None}


def width_compliance(board):
    """Each net/layer with tracks is one applicable official-width rule scope."""
    scopes = defaultdict(list)
    for f in board.features:
        if f.kind == 'track':
            for layer in f.layers:
                scopes[f.net, layer].extend(shape.width_mm for shape in f.geometry)
    checked = passed = 0
    rows = []
    for (net, layer), widths in sorted(scopes.items()):
        rule = board.rules.get('net_rules', {}).get(net, {}).get('layers', {}).get(layer, {}).get('track_width') or {}
        low, high = rule.get('minimum_mm'), rule.get('maximum_mm')
        state = 'unmeasured'
        if widths and low is not None and high is not None:
            checked += 1
            state = 'passed' if min(widths) >= low-_PRECISION and max(widths) <= high+_PRECISION else 'failed'
            passed += state == 'passed'
        rows.append(dict(net=net, layer=layer, state=state, minimum_mm=low, maximum_mm=high,
                         measured_min_mm=min(widths,default=None), measured_max_mm=max(widths,default=None)))
    return dict(scope='官方线宽规则 · 有走线的网络与铜层', compliance=_fraction(passed,checked),
                coverage=_fraction(checked,len(scopes)), unmeasured=len(scopes)-checked, units=rows)


def rule_summary(spatial, report, widths):
    group = defaultdict(list)
    for f in spatial.board.features:
        if f.kind in ('track','via'):
            for layer in f.layers:
                group[(f.net,layer,f.kind)].append(f.id)
    rules = BoardRules(spatial.board)
    edge_failures = {(f.layer,uid) for f in report.findings if f.code=='copper_board_edge' for uid in f.feature_ids}
    rows = [{'rule':'track_width',**r} for r in widths['units']]
    for (net,layer,kind), ids in sorted(group.items()):
        limit = rules.edge(kind,layer,net)
        measured = limit is not None and not spatial.outline.is_empty and all(uid in spatial.regions for uid in ids)
        state = ('failed' if any((layer,uid) in edge_failures for uid in ids) else 'passed') if measured else 'unmeasured'
        rows.append(dict(rule=kind+'_to_edge',net=net,layer=layer,state=state,minimum_mm=limit))
    for net in sorted({net for net,_,kind in group if kind=='via'}):
        # The host exports preferred via dimensions; a preference alone cannot establish compliance.
        rows.append(dict(rule='via_bounds',net=net,layer=None,state='unmeasured'))
    counts = Counter(r['state'] for r in rows)
    checked = counts['passed']+counts['failed']
    by_rule = defaultdict(Counter)
    for row in rows:
        by_rule[row['rule']][row['state']] += 1
    return dict(scope='线宽、铜到板边与过孔尺寸界限',compliance=_fraction(counts['passed'],checked),
                coverage=_fraction(checked,len(rows)), unmeasured=counts['unmeasured'],
                by_rule={k:dict(v) for k,v in by_rule.items()}, units=rows)


class BoardWorkspace:
    def __init__(self, lab):
        self.lab = lab
        self.cache = OrderedDict()
        self.running = {}
        self.diffs = OrderedDict()
        self.diff_tasks = {}

    async def metrics(self, p):
        mirror, branch = p['mirror_id'], p.get('branch_id')
        key, meta = self.lab._target(mirror, branch)
        cache_key = (key, bool(p.get('quality')))
        if cache_key in self.cache:
            self.cache.move_to_end(cache_key)
            return self.cache[cache_key]
        if cache_key not in self.running:
            raw = self.lab.store.get(key)
            base_raw = self.lab.store.get(mirror) if branch else raw
            self.running[cache_key] = asyncio.create_task(asyncio.to_thread(
                self._measure, mirror, branch, meta or {}, raw, base_raw, cache_key[1]))
        task = self.running[cache_key]
        try:
            value = await asyncio.shield(task)
            self.cache[cache_key] = value
            while len(self.cache)>8:
                self.cache.popitem(last=False)
            return value
        finally:
            if task.done():
                self.running.pop(cache_key, None)

    @staticmethod
    def _measure(mirror, branch, meta, raw, base_raw, quality):
        board = read_mirror(raw)
        base = read_mirror(base_raw) if branch else board
        targets = [net.name for net in board.nets if len(net.pad_ids)>1]
        observed = measure(board, targets)
        metrics = dict(observed.metrics)
        metrics['net_percent'] = _fraction(metrics['connected_nets'],len(targets))['percent']
        lengths = Counter()
        for f in board.features:
            if f.kind == 'track':
                for layer in f.layers:
                    lengths[layer] += sum(line.length for line in centerlines(f))
        result = dict(mirror_id=mirror, branch_id=branch, source_fingerprint=board.source.source_fingerprint,
                      target_scope='全板多焊盘网络', source=geometry_stats(base), current=geometry_stats(board),
                      metrics=metrics, length_by_layer_mm={k:round(v,4) for k,v in lengths.items()},
                      rules=width_compliance(board), coverage_limits=list(observed.report.limitations))
        if health := raw['header'].get('capture_health'):
            result.update(capture_health=health)
            if health['requires_attention']:
                result.update(can_continue=False, requires_attention=True, reason='capture_incomplete')
                result['coverage_limits'].extend(health['warnings'])
        result['rule_summary'] = rule_summary(observed.spatial, observed.report, result['rules'])
        if quality:
            result['score'] = score_board(observed.spatial, observed.report, baseline=base, context=meta.get('context') or {})
        return result

    async def compare(self, p):
        mirror, branch = p['mirror_id'], p.get('branch_id')
        other = p.get('base_mirror_id') or mirror
        key, _ = self.lab._target(mirror, branch)
        base_key, _ = self.lab._target(other, p.get('base_branch_id'))
        offset,limit = page_bounds(p,100)
        pair = base_key,key
        if pair not in self.diffs:
            if pair not in self.diff_tasks:
                self.diff_tasks[pair] = asyncio.create_task(asyncio.to_thread(
                    self._compare_versions,self.lab.store.get(base_key),self.lab.store.get(key)))
            task = self.diff_tasks[pair]
            try:
                self.diffs[pair] = await asyncio.shield(task)
                while len(self.diffs)>2:
                    self.diffs.popitem(last=False)
            finally:
                if task.done():
                    self.diff_tasks.pop(pair,None)
        self.diffs.move_to_end(pair)
        summary,changes = self.diffs[pair]
        def page():
            return [dict(id=uid,state='added' if a is None else 'removed' if b is None else 'changed',
                         before=asdict(a) if a else None,after=asdict(b) if b else None)
                    for uid,a,b in changes[offset:offset+limit]]
        result=dict(**summary,mirror_id=mirror,branch_id=branch,base_mirror_id=other,base_branch_id=p.get('base_branch_id'),
                    items=await asyncio.to_thread(page),next_offset=offset+limit if offset+limit<len(changes) else None)
        if p.get('include_metrics') and offset==0:
            before,after=await asyncio.gather(self.metrics(dict(mirror_id=other,branch_id=p.get('base_branch_id'))),
                                              self.metrics(dict(mirror_id=mirror,branch_id=branch)))
            result['measured']={'before':before['metrics'],'after':after['metrics']}
        return result

    @staticmethod
    def _compare_versions(base_raw,raw):
        base,board = read_mirror(base_raw),read_mirror(raw)
        if (board.source.project_id,board.source.document_id)!=(base.source.project_id,base.source.document_id):
            raise ValueError('只能比较同一项目和 PCB 的版本')
        before,after = ({f.id:f for f in b.features} for b in (base,board))
        changes = [(uid,before.get(uid),after.get(uid)) for uid in sorted(before.keys() | after.keys())
                   if before.get(uid)!=after.get(uid)]
        kinds = Counter((b or a).kind for _,a,b in changes)
        summary = dict(source_fingerprint=board.source.source_fingerprint,base_fingerprint=base.source.source_fingerprint,
                       current=geometry_stats(board),baseline=geometry_stats(base),total=len(changes),by_kind=dict(kinds))
        return summary,changes
