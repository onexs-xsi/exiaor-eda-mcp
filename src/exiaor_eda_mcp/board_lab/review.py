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
        terms=str(p.get('query') or '').lstrip('#').casefold().split()
        for uid in sorted(old.keys()|new.keys()):
            prev,current=old.get(uid),new.get(uid)
            state='resolved' if current is None else 'new' if prev is None else 'existing'
            row=current or prev
            if p.get('state') and state!=p['state'] or p.get('severity') and row.get('severity')!=p['severity']: continue
            fields=' '.join(str(v or '') for v in (uid,row.get('code'),row.get('rule'),row.get('layer'),row.get('ref'),*row.get('nets',()))).casefold()
            if terms and not all(term in fields for term in terms): continue
            rows.append(dict(row,finding_id=uid,change=state,before_measured=(prev or {}).get('measured')))
        offset,limit=page_bounds(p,100)
        return dict(items=rows[offset:offset+limit],total=len(rows),next_offset=offset+limit if offset+limit<len(rows) else None,
                    before_count=len(old),after_count=len(new),new_count=len(new.keys()-old.keys()),resolved_count=len(old.keys()-new.keys()))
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


def compare_runs(experiments,p):
    def describe(key):
        run=experiments._run_record(p['mirror_id'],key)
        args=experiments.store.get(run['input_artifact_id'],kind='job-input')['parameters']
        rows=experiments.store.job_steps(key)['items']
        elapsed=sum(r.get('elapsed_s',0) for r in rows)
        end=(run.get('result') or {}).get('best') or (run.get('progress') or {}).get('best') or {}
        return dict(id=key,branch_id=args.get('branch_id'),source=args.get('source_fingerprint'),profile=args['profile'],
                    completion_basis='pad_center' if 'electrically_connected_nets' in end else 'copper_contact',
                    resume_after=args.get('resume_after',0),environment=args.get('environment'),state=run['state'],
                    rounds=[r['round'] for r in rows],engines=sorted({e for r in rows for e in r.get('engines',{})}),elapsed_s=round(elapsed,3),metrics=end,
                    accepted=sum(r['state']=='accepted' for r in rows))
    base,current=describe(p['base_run_id']),describe(p['run_id'])
    changes={k:[base['profile'].get(k),current['profile'].get(k)] for k in sorted(base['profile'].keys()|current['profile'].keys())
             if base['profile'].get(k)!=current['profile'].get(k)}
    same=(base['environment'] is not None and base['state']==current['state']=='finished' and
          all(base[k]==current[k] for k in ('branch_id','source','environment','engines','rounds','resume_after','completion_basis')) and not changes)
    ratio=round(base['elapsed_s']/current['elapsed_s'],3) if same and current['elapsed_s'] else None
    return dict(baseline=base,current=current,profile_changes=changes,comparable=same,speed_ratio=ratio)
