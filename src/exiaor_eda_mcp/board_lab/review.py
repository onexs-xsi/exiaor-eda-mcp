"""Version-scoped map notes, finding identities and comparisons between routing runs."""
from dataclasses import asdict
from hashlib import sha256
import json
import os
import platform
from uuid import uuid4

from .. import __version__
from ..store import now
from .layout import finite_number


def finding_id(row):
    fields = [row.get('code','pad_contact'),row.get('layer'),row.get('rule'),sorted(row.get('feature_ids') or ()),
              sorted(row.get('nets') or ()),row.get('pad_id'),row.get('track_id'),row.get('net')]
    return sha256(json.dumps(fields,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()[:12]


async def issue_changes(lab,p):
    import asyncio
    from .manufacturing import fabrication_findings
    from .mirror import read_mirror
    from .routing_landings import inspect_pad_contacts
    from .workspace import page_bounds
    async def version(mirror,branch):
        key,meta=lab._target(mirror,branch)
        base=read_mirror(lab.store.get(mirror))
        snapshot,report=await lab._local_report(key,base,{},(meta.get('parent_id') or mirror) if meta else None)
        return snapshot,report
    bm=p.get('base_mirror_id') or p['mirror_id']
    a,ar=await version(bm,p.get('base_branch_id'))
    b,br=await version(p['mirror_id'],p.get('branch_id'))
    if (a.board.source.project_id,a.board.source.document_id)!=(b.board.source.project_id,b.board.source.document_id):
        raise ValueError('问题比较需要同一项目和 PCB')
    scope=p.get('kind','drc')
    def findings(spatial,report):
        if scope=='drc': rows=[asdict(f) for f in report.findings]
        elif scope=='fab': rows=[asdict(f) for f in fabrication_findings(spatial)]
        elif scope=='contact': rows=[dict(r,code='pad_contact',severity='warning',nets=[r['net']]) for r in inspect_pad_contacts(spatial) if r['weak']]
        else: raise ValueError('未知的问题类型')
        return {finding_id(r):r for r in rows}
    def compare():
        old,new=findings(a,ar),findings(b,br)
        rows=[]
        worsened = 0
        terms=str(p.get('query') or '').lstrip('#').casefold().split()
        for uid in sorted(old.keys()|new.keys()):
            prev,current=old.get(uid),new.get(uid)
            state=finding_change(prev,current)
            worsened += int(state == "worsened")
            row=current or prev
            if p.get('state') and state!=p['state'] or p.get('severity') and row.get('severity')!=p['severity']: continue
            fields=' '.join(str(v or '') for v in (uid,row.get('code'),row.get('rule'),row.get('layer'),row.get('ref'),*row.get('nets',()))).casefold()
            if terms and not all(term in fields for term in terms): continue
            rows.append(dict(row,finding_id=uid,change=state,before_measured=(prev or {}).get('measured')))
        offset,limit=page_bounds(p,100)
        return dict(items=rows[offset:offset+limit],total=len(rows),next_offset=offset+limit if offset+limit<len(rows) else None,
                    before_count=len(old),after_count=len(new),worsened_count=worsened,new_count=len(new.keys()-old.keys()),resolved_count=len(old.keys()-new.keys()))
    return await asyncio.to_thread(compare)


def notes(lab,p):
    mirror,branch=p['mirror_id'],p.get('branch_id')
    selected,_=lab._target(mirror,branch)
    db=lab.store.db
    action=p.get('action','list')
    if action!='list':
        if denied:=lab.gate(p): return denied
        if action=='add':
            xy=p.get('at_mm')
            text=p.get('text')
            if not isinstance(text,str) or not text.strip() or len(text)>1000 or not isinstance(xy,(list,tuple)) or len(xy)!=2:
                raise ValueError('批注需要坐标和 1 至 1000 字的说明')
            layer=p.get('layer')
            h=lab.store.read(selected,'header')
            if layer not in {l['id'] for l in h['layers']}: raise ValueError('批注图层与版本不匹配')
            data=dict(id=uuid4().hex,at_mm=[finite_number(v,'毫米坐标') for v in xy],layer=layer,
                      text=text.strip(),created_at=now(),feature_id=p.get('feature_id'))
            with db:
                db.execute('INSERT INTO board_lab_map_notes VALUES (?,?,?)',(data['id'],selected,json.dumps(data,ensure_ascii=False)))
        elif action=='remove':
            with db:
                changed=db.execute('DELETE FROM board_lab_map_notes WHERE id=? AND version_id=?',(p.get('note_id'),selected))
                if not changed.rowcount: raise ValueError('当前版本中没有该批注')
        else: raise ValueError('未知批注操作')
    rows=db.execute('SELECT value FROM board_lab_map_notes WHERE version_id=? ORDER BY rowid',(selected,))
    return {'mirror_id':mirror,'branch_id':branch,'items':[json.loads(r[0]) for r in rows]}


def run_environment():
    details=dict(engine_version=__version__,cpu=platform.processor() or platform.machine(),
                 logical_cores=os.cpu_count(),system=platform.platform(),machine=platform.node())
    # Compare runs on the same installation without exporting the computer name.
    token=sha256(json.dumps(details,sort_keys=True).encode()).hexdigest()[:16]
    return {k:v for k,v in details.items() if k!='machine'} | {'host_id':token}


def run_evidence(header, rules):
    """Freeze only semantic inputs. Clock, host timings and window handles do not define coverage."""
    from ..store import fingerprint
    from .assessment import LABELS
    health = header.get('capture_health') or {}
    sections = health.get('sections') or {}
    measures = header.get('measurement_scope') or {}
    counts = {k:measures.get(k) for k in ('total','confirmed')}
    for key in ('missing','not_attempted'):
        counts[key] = len(measures[key]) if key in measures else None
    coverage = dict(states={k:s.get('state') for k,s in sections.items()}, measurements=counts,
                    audit=header.get('coverage_audit'), warnings=header.get('coverage_warning_count'),
                    detail_digest=fingerprint([sections,header.get('coverage_warnings'),
                        sorted(header.get('unavailable_reads',())),measures.get('missing'),measures.get('not_attempted')]))
    digest = fingerprint(rules)
    source = rules.get('source_api')
    adapter = header.get('capture_adapter_sha256')
    missing = []
    if not LABELS.keys() <= sections.keys() or None in counts.values() or not all(coverage['states'].values()):
        missing.append('采集覆盖记录不全')
    if not source or header.get('rule_digest') != digest:
        missing.append('规则来源或摘要未核验')
    if not adapter:
        missing.append('缺少采集适配器摘要')
    return dict(coverage=coverage, rule_source=source, rule_digest=digest,
                adapter_sha256=adapter, randomness=dict(used=False,parameters={}), missing=missing)


def compare_runs(experiments,p):
    def describe(key):
        run=experiments._run_record(p['mirror_id'],key)
        args=experiments.store.get(run['input_artifact_id'],kind='job-input')['parameters']
        rows=experiments.store.job_steps(key)['items']
        elapsed=sum(r.get('elapsed_s',0) for r in rows)
        result=run.get('result') or {}
        end=result.get('best') or (run.get('progress') or {}).get('best') or {}
        failures={}
        for row in rows:
            for failure in row.get('network_failures',()):
                failures[failure['net']]=dict(failure,round=row['round'])
        return dict(id=key,branch_id=args.get('branch_id'),source=args.get('source_fingerprint'),profile=args['profile'],
                    completion_basis='pad_center' if 'electrically_connected_nets' in end else 'copper_contact',
                    resume_after=args.get('resume_after',0),environment=args.get('environment'),state=run['state'],
                    initial_branch=args.get('initial_branch',args.get('branch_id')),baseline=result.get('baseline'),
                    result_state=result.get('state'),evidence=args.get('evidence'),network_failures=list(failures.values()),
                    rounds=[r['round'] for r in rows],engines=sorted({e for r in rows for e in r.get('engines',{})}),elapsed_s=round(elapsed,3),metrics=end,
                    accepted=sum(r['state']=='accepted' for r in rows))
    base,current=describe(p['base_run_id']),describe(p['run_id'])
    changes = {k:[base['profile'].get(k),current['profile'].get(k)] for k in sorted(base['profile'].keys()|current['profile'].keys())
               if base['profile'].get(k)!=current['profile'].get(k)}
    reasons=[]
    for run in (base,current):
        if run['state']!='finished' or run['result_state']!='completed':
            reasons.append('运行尚未完整结束')
        if not run['environment'] or not run['source'] or not run['baseline']:
            reasons.append('缺少环境或起点记录')
        if not run['rounds'] or run['rounds']!=list(range(run['resume_after']+1,run['profile'].get('iterations',0)+1)):
            reasons.append('轮次记录不完整')
        evidence = run['evidence'] or {}
        reasons.extend(evidence.get('missing', ['历史运行缺少采集证据']))
        if not all(evidence.get(k) for k in ('coverage','rule_source','rule_digest','adapter_sha256','randomness')):
            reasons.append('复现信息不足')
    for k,label in (('branch_id','起点'),('initial_branch','原始分支'),('baseline','原始基准'),('source','源指纹'),
                    ('environment','环境'),('engines','引擎'),('rounds','完成轮次'),('resume_after','暂停点'),
                    ('completion_basis','布通口径'),('profile','布线参数')):
        if base[k]!=current[k]:
            reasons.append(label+'不同')
    for k,label in (('coverage','采集覆盖'),('rule_source','规则来源'),('rule_digest','规则摘要'),
                    ('adapter_sha256','适配器摘要'),('randomness','随机参数')):
        if (base['evidence'] or {}).get(k)!=(current['evidence'] or {}).get(k):
            reasons.append(label+'不同')
    ratio = (round(base['elapsed_s']/current['elapsed_s'],3)
             if not reasons and min(base['elapsed_s'],current['elapsed_s'])>0 else None)
    return dict(baseline=base,current=current,profile_changes=changes,comparable=not reasons,
                differences=list(dict.fromkeys(reasons)),speed_ratio=ratio)


def finding_change(previous, current):
    """A larger violation or a higher severity is a regression, even with a stable ID."""
    if current is None:
        return 'resolved'
    if previous is None:
        return 'new'
    order = {'info':0, 'warning':1, 'error':2, 'fatal':3}
    if order.get(current.get('severity'), 0) > order.get(previous.get('severity'), 0):
        return 'worsened'
    def deviation(row):
        if row.get('code') == 'pad_contact':
            return row.get('center_distance_mm')
        if row.get('measured') is not None and row.get('required') is not None:
            return abs(row['measured'] - row['required'])
    old, new = deviation(previous), deviation(current)
    if old is not None and new is not None and new > old + .0005:
        return 'worsened'
    return 'existing'


def review_findings(before, after):
    old = {finding_id(row):row for row in before}
    items = []
    for row in after:
        uid = finding_id(row)
        prior = old.get(uid)
        items.append(dict(row, finding_id=uid, change=finding_change(prior,row),
                          before_measured=(prior or {}).get('measured')))
    return sorted(items, key=lambda r: r['change'] == 'existing')


def network_review(changes, rebuilds):
    groups = {}
    for row in [*changes, *rebuilds]:
        net = row['net']
        summary = groups.setdefault(net, dict(net=net, objects=0, operations=0, added=0,
                                               modified=0, removed=0, blocked=0, rebuild=0))
        summary[row['state']] += 1
        summary['objects'] += int(row['state'] != 'rebuild')
        summary['operations'] += row['operations']
        summary['blocked'] += int(bool(row.get('reason')))
    return sorted(groups.values(), key=lambda r: (-r['blocked'],r['net']))
