"""Human-approved native copper transactions with scoped, durable readback receipts."""
import asyncio
from collections import Counter
import json
from math import isclose

from ..document_source import content_fingerprint
from ..pcb_routing_workflows import host_mm
from ..store import now
from .candidates import changed_features, electrical_regressions, finding_regressions
from .drc import check_board
from .manufacturing import fabrication_findings, profile_enabled
from .mirror import capture_open_board, decode_mirror, read_mirror
from .spatial import BoardGeometry, connectivity

PLAN='board-lab-native-plan'
OP='board_lab.writeback.apply'
RESTORE='board_lab.writeback.restore'
CREATE_FIELDS = {
    'Line': ('net','layer','startX','startY','endX','endY','lineWidth'),
    'Arc': ('net','layer','startX','startY','endX','endY','arcAngle','lineWidth'),
    'Via': ('net','x','y','holeDiameter','diameter'),
}


def pieces(feature,board):
    physical = [l.id for l in sorted((l for l in board.layers if l.copper_index is not None),key=lambda l:l.copper_index)]
    if feature.kind=='via':
        if feature.plated is not True or set(feature.layers)!=set(physical) or len(feature.geometry)!=1:
            raise ValueError('首批写回支持贯穿所有铜层的通孔')
        g=feature.geometry[0].oval
        h=feature.hole and feature.hole.oval
        if not g or not h or g.kind!='ellipse' or h.kind!='ellipse' or g.width_mm!=g.height_mm or h.width_mm!=h.height_mm or g.center!=h.center:
            raise ValueError('通孔孔径或铜环形状无法精确写回')
        x,y=map(host_mm,g.center)
        return [('Via',dict(net=feature.net,x=x,y=y,holeDiameter=host_mm(h.width_mm),diameter=host_mm(g.width_mm)))]
    if feature.kind!='track' or len(feature.layers)!=1 or feature.layers[0] not in physical:
        raise ValueError('首批仅支持走线与通孔')
    layer=int(board.source.layer_ids[feature.layers[0]])
    result=[]
    for geometry in feature.geometry:
        if geometry.filled or geometry.oval or geometry.width_mm<=0:
            raise ValueError('铜图形无法精确转换为宿主走线')
        for path in geometry.contours:
            if path.closed: raise ValueError('闭合图形需要单独审阅')
            start=path.start
            for seg in path.segments:
                if len(seg) not in (2,3): raise ValueError('宿主写回需要直线或确定圆弧')
                args=dict(net=feature.net,layer=layer,startX=host_mm(start[0]),startY=host_mm(start[1]),
                          endX=host_mm(seg[0]),endY=host_mm(seg[1]))
                if len(seg)==3: args['arcAngle']=seg[2]
                args['lineWidth']=host_mm(geometry.width_mm)
                result.append(('Arc' if len(seg)==3 else 'Line',args))
                start=seg[:2]
    if not result: raise ValueError('走线几何为空')
    return result


def prepare(base,candidate,profile,signal_constraints=()):
    old, new = BoardGeometry(base), BoardGeometry(candidate)
    a,b = (check_board(x,native_reference=False) for x in (old,new))
    regressions=electrical_regressions(a,b)
    if profile_enabled(profile):
        regressions+=finding_regressions(fabrication_findings(old),fabrication_findings(new))
    blockers=[]
    if regressions: blockers.append(f'相对源板有 {len(regressions)} 项新增或加重的电气或制板错误')
    changes=changed_features(base,candidate,inspect_rebuild=True)
    from .routing_landings import inspect_pad_contacts
    tracks = {uid for uid,(_,feature) in changes.items() if feature and feature.kind=='track'}
    contacts = [row for row in inspect_pad_contacts(new,track_ids=tracks) if row['weak']] if tracks else []
    if contacts:
        blockers.append(f'{len(contacts)} 个改动走线接点尚未从焊盘中心引出')
    if signal_constraints:
        from .signal_tuning import verify_signals
        blockers.extend(verify_signals(new,signal_constraints))
    operations=[]
    summary=[]
    for key,(before,after) in changes.items():
        feature=after or before
        if feature.kind=='poured': continue
        if (before and before.locked) or feature.locked:
            blockers.append(f'{key} · 图元已锁定'); continue
        try:
            first=pieces(before,base) if before else []
            last=pieces(after,base) if after else []
            native=base.source.object_ids.get(key) if before else None
            if before and (not native or len(first)!=1):
                raise ValueError('原生对象身份或形状不完整')
        except (ValueError,KeyError) as error:
            blockers.append(f'{key} · {error}'); continue
        action='修改' if first and last else '新增' if last else '移除'
        summary.append(dict(id=key,action=action,kind=feature.kind,net=feature.net,layer=', '.join(feature.layers)))
        if len(first)==len(last)==1 and first[0][0]==last[0][0]:
            operations.append(dict(action='modify',kind=last[0][0],id=native,props=last[0][1],local_id=key))
        else:
            if first: operations.append(dict(action='delete',kind=first[0][0],id=native,local_id=key))
            for kind,props in last: operations.append(dict(action='create',kind=kind,props=props,local_id=key))
    if not operations: blockers.append('没有可写回的走线或通孔变更')
    pours=[base.source.object_ids[p.boundary_id] for p in base.copper_pours if p.boundary_id in base.source.object_ids]
    if len(pours)!=len(base.copper_pours): blockers.append('有铺铜定义缺少宿主身份')
    return dict(centered_pad_policy=1,ready=not blockers,blockers=blockers,changes=summary,edit_count=len(operations),operations=operations,
                source_fingerprint=base.source.source_fingerprint,project_id=base.source.project_id,document_id=base.source.document_id,
                board_name=base.source.name,layers={l.id:base.source.layer_ids.get(l.id) for l in base.layers if l.copper_index is not None},
                native_pours=pours,regressions=regressions)


def pour_readback(candidate,readback):
    def pours(board):
        return {board.source.object_ids.get(p.boundary_id,p.boundary_id):p for p in board.copper_pours}
    expected,actual=pours(candidate),pours(readback)
    rows=[]
    for uid in sorted(expected.keys() | actual.keys()):
        planned,observed=expected.get(uid),actual.get(uid)
        status='matched'
        if planned is None or observed is None: status='definition_changed'
        elif planned.filled_ids and not observed.filled_ids: status='missing_native_fill'
        elif planned.rebuilt and not planned.filled_ids and observed.filled_ids: status='native_fill_present'
        elif not planned.filled_ids and not planned.rebuilt: status='candidate_fill_unmeasured'
        rows.append(dict(boundary_id=uid,candidate_islands=len(planned.filled_ids) if planned else None,
                         native_islands=len(observed.filled_ids) if observed else None,state=status))
    return dict(items=rows,requires_review=any(r['state']!='matched' for r in rows))


def _verify_piece(row,op):
    props=row.get('properties') or {}
    if row['type']!={'Line':'LINE','Via':'VIA','Arc':'ARC'}[op['kind']]:
        raise ValueError('原生回读类型变化')
    names={'net':'netName','layer':'layerId','lineWidth':'width','arcAngle':'angle','x':'centerX','y':'centerY',
           'diameter':'viaDiameter'}
    for key,wanted in op['props'].items():
        actual=props.get(names.get(key,key))
        good=actual==wanted if isinstance(wanted,str) or key=='layer' else (
            isinstance(actual,(int,float)) and isclose(actual,wanted,abs_tol=.0005,rel_tol=0))
        if not good: raise ValueError(f"原生对象 {row['id']} 的 {key} 与审阅值不同")
    if op['kind']=='Via' and (props.get('viaType','NORMAL')!='NORMAL' or props.get('unusedInnerLayers')):
        raise ValueError('读回过孔不是完整层跨度')


def verify_native(before,after,operations,applied,pours):
    existing = {r['id'] for r in before['records'] if isinstance(r.get('id'),str)}
    ids_after = Counter(r['id'] for r in after['records'] if isinstance(r.get('id'),str))
    actual={(r['type'],r['id']):r for r in after['records'] if isinstance(r.get('id'),str)}
    created=set()
    skip=set()
    for op,receipt in zip(operations,applied,strict=True):
        key=({'Line':'LINE','Arc':'ARC','Via':'VIA'}[op['kind']],receipt['id'])
        uid=receipt['id']
        if op['action']=='create':
            if uid in existing or uid in created or ids_after[uid]!=1:
                raise ValueError('新增图元的宿主身份与原板或同批图元重复')
            created.add(uid)
        elif uid!=op['id']:
            raise ValueError('原生回执的图元身份不匹配')
        skip.add(key)
        if op['action']=='delete':
            if key in actual: raise ValueError('原生对象仍存在，移除未生效')
        else:
            if key not in actual: raise ValueError('未回读到写入的原生对象')
            _verify_piece(actual[key],op)
    def retained(board):
        # Native re-pour regenerates POURED records; boundary definitions remain part of the fingerprint.
        return {'records':[r for r in board['records'] if (r['type'],r.get('id')) not in skip
                           and not (pours and r['type']=='POURED')]}
    if content_fingerprint(retained(before))!=content_fingerprint(retained(after)):
        raise ValueError('目标几何之外的工程记录发生变化')


class NativeWriteback:
    def __init__(self,lab):
        self.lab=lab
        self.service=lab.service
        self.store=lab.store

    def record(self,key):
        row=self.store.db.execute('SELECT value FROM board_lab_writebacks WHERE plan_id=?',(key,)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self,key,value):
        with self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO board_lab_writebacks VALUES (?,?)',
                                  (key,json.dumps(value,ensure_ascii=False)))

    async def plan(self,p):
        mirror,branch=p['mirror_id'],p.get('branch_id')
        key,meta=self.lab._target(mirror,branch)
        if not meta: raise ValueError('请选择要审阅的本地候选')
        base,board=(read_mirror(self.store.get(k)) for k in (mirror,key))
        plan=await asyncio.to_thread(prepare,base,board,meta.get('context',{}).get('manufacturing_profile'),
                                     meta.get('context',{}).get('signal_constraints',[]))
        plan.update(mirror_id=mirror,branch_id=branch)
        key=self.store.save(PLAN,plan)
        return {k:v for k,v in plan.items() if k!='operations'} | {'plan_id':key,'scope':'native_copper'}

    async def _check_legacy_plan(self,plan):
        if plan.get('centered_pad_policy')==1:
            return
        mirror,branch=plan['mirror_id'],plan['branch_id']
        key,meta=self.lab._target(mirror,branch)
        base,board=(read_mirror(self.store.get(k)) for k in (mirror,key))
        ctx=meta.get('context',{})
        checked=await asyncio.to_thread(prepare,base,board,ctx.get('manufacturing_profile'),ctx.get('signal_constraints',[]))
        if not checked['ready'] or checked['operations']!=plan['operations']:
            raise ValueError('请重新审阅历史提议 · '+' / '.join(checked['blockers'] or ['铜操作发生变化']))

    async def propose(self,p):
        plan_id=p['plan_id']
        plan=self.store.get(plan_id,kind=PLAN)
        for k in ('mirror_id','branch_id','project_id','document_id'):
            if not p.get(k) or p[k]!=plan[k]: raise ValueError('写回目标和已审阅版本不一致')
        await self._check_legacy_plan(plan)
        if not plan['ready'] or p.get('session') not in self.service.extensions:
            raise ValueError('写回尚未满足条件，或 EDA 已断开')
        existing=self.record(plan_id)
        if existing: return existing
        registry=self.service.workbench_registry
        wid=registry.resolve_workbench(p.get('workbench_id'))
        target={k:p[k] for k in ('session','project_id','document_id')}
        proposal=await registry.create_proposal(kind='board_lab_native_write',title='批准并写回嘉立创 PCB',
            summary=f"{plan['board_name']} · 候选 {plan['branch_id'][:7]} · {plan['edit_count']} 项 · 源 {plan['source_fingerprint'][:12]}",
            payload={**target,'scope':'native_copper','branch_id':plan['branch_id']},
            plan_id=plan_id,caller=p.get('_client') or {},workbench_id=wid)
        record=dict(plan_id=plan_id,state='awaiting_approval',proposal_id=proposal['proposal_id'],workbench_id=wid,
                    target=target,mirror_id=plan['mirror_id'],branch_id=plan['branch_id'])
        self.save(plan_id,record)
        return record

    async def recovery(self,p):
        source=self.status({'plan_id':p['plan_id']})
        if (source.get('state') not in ('verified','written_needs_review','needs_review') or not source.get('backup_id')
                or source.get('recovery_of') or (source.get('mirror_id'),source.get('branch_id'))!=(p['mirror_id'],p['branch_id'])):
            raise ValueError('该版本没有可供恢复的写前备份')
        target=source['target']
        if target.get('session') not in self.service.extensions: raise ValueError('请连接原写回目标')
        registry=self.service.workbench_registry
        wid=registry.resolve_workbench(p.get('workbench_id'))
        current=await self.service.workflows.capture({**target,'kind':'pcb'})
        identity=current.get('document') or {}
        if identity.get('id')!=target['document_id'] or identity.get('project_id')!=target['project_id']:
            raise ValueError('恢复目标与当前打开的 PCB 不匹配')
        data=dict(recovery_of=p['plan_id'],backup_id=source['backup_id'],expected_fingerprint=current['fingerprint'],
                  mirror_id=p['mirror_id'],branch_id=p['branch_id'],target=target,workbench_id=wid)
        key=self.store.save('board-lab-restore-review',data)
        proposal=await registry.create_proposal(kind='board_lab_native_restore',title='恢复 PCB 写前备份',
            summary=f"将整板恢复到备份 {source['backup_id'][:12]} · 目标 {target['document_id']} · 当前指纹 {current['fingerprint'][:12]}",
            payload={**target,'scope':'restore_board'},plan_id=key,caller=p.get('_client') or {},workbench_id=wid)
        record={**data,'plan_id':key,'proposal_id':proposal['proposal_id'],'state':'awaiting_approval','edit_count':1}
        self.save(key,record)
        return record

    def decide(self,proposal,decision,source_window):
        key=proposal['plan_id']; r=self.record(key)
        if not source_window or source_window!=r.get('workbench_id') or proposal['proposal_id']!=r.get('proposal_id'):
            raise ValueError('写回批准必须来自审阅该清单的工作台')
        if r['state']!='awaiting_approval': return
        if decision=='rejected':
            self.save(key,{**r,'state':'rejected'}); return
        p={**r['target'],'plan_id':key,'proposal_id':r['proposal_id']}
        try:
            job=self.service.jobs.submit(RESTORE if r.get('recovery_of') else OP,p,{'id':source_window,'name':'PCB 写回审阅'})
        except (RuntimeError,ValueError) as error:
            self.save(key,{**r,'state':'failed','error':str(error)})
            raise
        self.save(key,{**r,'state':'queued','job_id':job['job_id']})

    def status(self,p):
        r=self.record(p['plan_id'])
        if not r:
            plan=self.store.get(p['plan_id'],kind=PLAN)
            return dict(plan_id=p['plan_id'],state='planned',applied_count=0,edit_count=plan['edit_count'],
                        mirror_id=plan['mirror_id'],branch_id=plan['branch_id'])
        if r.get('job_id') and r['state'] in ('queued','writing'):
            job=self.store.job(r['job_id'])
            if job.get('state') in ('interrupted','failed','cancelled'):
                r={**r,'state':'needs_review' if r.get('backup_id') else job['state'],'error':job.get('error')}
        return {k:v for k,v in r.items() if k!='applied'} | {'applied_count':r.get('applied_count',len(r.get('applied',())))}

    def history(self,p):
        self.lab._target(p['mirror_id'],p.get('branch_id'))
        rows=self.store.db.execute("""SELECT plan_id FROM board_lab_writebacks
            WHERE json_extract(value,'$.mirror_id')=? AND json_extract(value,'$.branch_id') IS ?
            ORDER BY rowid DESC LIMIT 30""",(p['mirror_id'],p.get('branch_id')))
        return {'items':[self.status({'plan_id':key}) for key, in rows]}

    async def restore(self,p):
        key=p['plan_id']
        r=self.record(key)
        if (not r.get('recovery_of') or r.get('state')!='queued' or not p.get('_job_id') or r.get('job_id')!=p['_job_id']
                or any(p.get(k)!=v for k,v in r['target'].items())):
            raise ValueError('恢复操作缺少匹配的工作台批准')
        journal={**r,'state':'writing','started':now(),'applied_count':0}
        self.save(key,journal)
        target={**p,'kind':'pcb'}
        try:
            backup=await self.service.workflows.backup(target)
            if backup['fingerprint']!=r['expected_fingerprint']: raise ValueError('批准后 PCB 已变化，请重新核对')
            journal.update(before_restore_backup=backup['backup_id'],pending={'action':'restore'})
            self.save(key,journal)
            receipt=await self.service.workflows.restore({**target,'expected_fingerprint':r['expected_fingerprint'],'backup_id':r['backup_id']})
            snapshot=await self.service.workflows.capture(target)
            original=self.store.get(r['recovery_of'],kind=PLAN)
            if snapshot['fingerprint']!=original['source_fingerprint']: raise ValueError('恢复后指纹与写前板不同')
            journal.update(state='restored',restore_receipt=receipt,after_fingerprint=snapshot['fingerprint'],applied_count=1,pending=None)
        except Exception as error:
            journal.update(state='needs_review' if journal.get('pending') else 'failed',error=str(error))
        journal['finished']=now()
        journal['artifact_id']=self.store.save('board-lab-native-recovery',journal)
        self.save(key,journal)
        return journal

    async def execute(self,p):
        key=p['plan_id']
        r=self.record(key)
        if (r.get('state')!='queued' or not p.get('_job_id') or r.get('job_id')!=p['_job_id']
                or any(p.get(k)!=v for k,v in r['target'].items())):
            raise ValueError('本次写回缺少匹配的单次工作台批准')
        plan=self.store.get(key,kind=PLAN)
        wf=self.service.workflows
        p={**p,'kind':'pcb'}
        applied=[]
        journal={**r,'state':'writing','applied_count':0,'edit_count':plan['edit_count'],'started':now()}
        self.save(key,journal)
        try:
            await self._check_legacy_plan(plan)
            before=await wf.capture(p)
            if before['fingerprint']!=plan['source_fingerprint']:
                raise ValueError('源指纹已变化，请重新采集和审阅')
            count=await wf.api(p,'pcb_Layer.getTheNumberOfCopperLayers')
            if count!=len(plan['layers']): raise ValueError('铜层数变化')
            capture=await capture_open_board(self.service,p)
            live=await asyncio.to_thread(decode_mirror,capture)
            layers={l.id:live.source.layer_ids.get(l.id) for l in live.layers if l.copper_index is not None}
            if layers!=plan['layers'] or live.source.source_fingerprint!=plan['source_fingerprint']:
                raise ValueError('源版本或物理层映射已变化')
            native_before=await wf.pcb_drc(p)
            if (not native_before.get('complete') or not native_before.get('current_state_verified')
                    or native_before.get('after_fingerprint')!=plan['source_fingerprint']):
                raise ValueError('原生 DRC 基线不完整')
            backup=await wf.backup(p)
            if backup['fingerprint']!=plan['source_fingerprint']: raise ValueError('备份指纹与批准清单不同')
            journal.update(backup_id=backup['backup_id'],native_before=native_before)
            self.save(key,journal)
            occupied={row['id'] for row in before['records'] if isinstance(row.get('id'),str)}
            for i,op in enumerate(plan['operations']):
                self.service.jobs.checkpoint(p['_job_id'],stage='board-lab:native-write',completed=i,total=plan['edit_count'])
                journal['pending']={'index':i,'action':op['action'],'id':op.get('id'),'local_id':op['local_id']}
                self.save(key,journal)
                method='pcb_Primitive'+op['kind']+'.'+op['action']
                if op['action']=='delete':
                    if await wf.api(p,method,[op['id']]) is not True: raise ValueError('原生移除结果未确认')
                    uid=op['id']
                else:
                    args=[op['props'][k] for k in CREATE_FIELDS[op['kind']]] if op['action']=='create' else [op['id'],op['props']]
                    result=await wf.api(p,method,args)
                    uid=result.get('PrimitiveId') if isinstance(result,dict) else None
                    if not uid or op['action']=='modify' and uid!=op['id']: raise ValueError('宿主未返回预期的图元身份')
                if op['action']=='create':
                    if uid in occupied: raise ValueError('宿主复用了已有图元身份，请核对备份与当前 PCB')
                    occupied.add(uid)
                result={'id':uid,'action':op['action'],'kind':op['kind'],'index':i}
                applied.append(result)
                journal.pop('pending')
                journal['applied_count']=len(applied)
                with self.store.db:
                    self.store.db.execute('INSERT INTO board_lab_writeback_ops VALUES (?,?,?)',(key,i,json.dumps(result)))
                    self.store.db.execute('UPDATE board_lab_writebacks SET value=? WHERE plan_id=?',
                                          (json.dumps(journal,ensure_ascii=False),key))
            if plan['native_pours']:
                journal['pending']={'action':'repour'}
                self.save(key,journal)
                rebuilt=await wf.api(p,'pcb_PrimitivePour.rebuildCopperRegions',[plan['native_pours']])
                if not isinstance(rebuilt,list): raise ValueError('宿主重铺结果未知')
            journal['pending']={'action':'save'}
            self.save(key,journal)
            if await wf.api(p,'pcb_Document.save') is not True: raise ValueError('宿主未确认文件保存')
            after=await wf.capture(p)
            await asyncio.to_thread(verify_native,before,after,plan['operations'],applied,plan['native_pours'])
            readback=await asyncio.to_thread(decode_mirror,await capture_open_board(self.service,p))
            if readback.source.source_fingerprint!=after['fingerprint']: raise ValueError('保存与读回期间 PCB 已变化')
            candidate=read_mirror(self.store.get(plan['branch_id']))
            def signature(board):
                spatial=BoardGeometry(board)
                nets=[n.name for n in board.nets if len(n.pad_ids)>1]
                groups=connectivity(spatial,nets)
                # Compare pad membership, not host-generated IDs of new copper.
                return {n:sorted(island.pads for island in parts) for n,parts in groups.items()}
            journal['pour_readback']=pour_readback(candidate,readback)
            left,right=await asyncio.to_thread(lambda:(signature(candidate),signature(readback)))
            if left!=right: raise ValueError('原生读回后的焊盘连通分组与候选不同')
            native=await wf.pcb_drc(p)
            journal.update(native_drc=native,after_fingerprint=after['fingerprint'])
            if not native.get('current_state_verified') or not native.get('complete'):
                raise ValueError('保存后的原生 DRC 结果不完整')
            if native.get('after_fingerprint')!=after['fingerprint']: raise ValueError('原生 DRC 返回了另一版 PCB')
            fields=('fatal_errors','errors','warnings','infos','total_count')
            journal['native_delta']={k:native[k]-native_before[k] for k in fields
                                      if type(native.get(k)) is int and type(native_before.get(k)) is int}
            state='written_needs_review' if native.get('requires_attention') or journal['pour_readback']['requires_review'] else 'verified'
            journal.update(state=state,pending=None)
        except asyncio.CancelledError:
            journal.update(state='needs_review' if journal.get('pending') or applied else 'cancelled',error='写回任务已中断')
            self.save(key,journal)
            raise
        except Exception as error:
            journal.update(state='needs_review' if journal.get('pending') or applied else 'failed',error=str(error))
        journal['finished']=now()
        result_id=self.store.save('board-lab-native-receipt',{**journal,'applied':applied})
        journal['artifact_id']=result_id
        self.save(key,journal)
        return journal
