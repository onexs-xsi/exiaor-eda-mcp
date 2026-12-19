"""Human-approved native copper transactions with scoped, durable readback receipts."""
import asyncio
from collections import Counter
import json
from math import isclose

from ..document_source import content_fingerprint
from ..pcb_routing_workflows import host_mm
from ..store import now
from ..native_scope import TargetChanged, check_target, pin_target
from .receipts import drc_result, progress, reconcile
from .assessment import assess, blockers, decision, requires_groups
from .geometry import geometry_bounds, merge_bounds
from .review import network_review, review_findings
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
    from dataclasses import asdict

    def weak(spatial):
        return [dict(row, code='pad_contact', severity='warning', nets=[row['net']])
                for row in inspect_pad_contacts(spatial) if row['weak']]

    weak_after = weak(new)
    contacts = [row for row in weak_after if row['track_id'] in tracks]
    checks = dict(local=review_findings(map(asdict,a.findings),map(asdict,b.findings)),
                  contacts=review_findings(weak(old),weak_after))
    if contacts:
        blockers.append(f'{len(contacts)} 个改动走线接点尚未从焊盘中心引出')
    if signal_constraints:
        from .signal_tuning import verify_signals
        blockers.extend(verify_signals(new,signal_constraints))
    operations=[]
    summary=[]
    fills = {uid:p.boundary_id for board in (base,candidate) for p in board.copper_pours for uid in p.filled_ids}
    definitions = {f.id:f for f in base.features if f.kind == 'pour'}

    def describe(f, state, action):
        bounds = merge_bounds(box for shape in f.geometry if (box:=geometry_bounds(shape)))
        return dict(id=f.id, action=action, state=state, kind=f.kind, net=f.net, layers=list(f.layers),
                    layer=', '.join(f.layers), operations=0, bounds_mm=bounds, at_mm=f.anchor_mm)

    for offset,(key,(before,after)) in enumerate(changes.items()):

        feature=after or before
        state,action = ('modified','修改') if before and after else ('added','新增') if after else ('removed','删除')
        row = describe(feature, state, action)
        row.update(diff_offset=offset, old_net=before.net if before else None)
        summary.append(row)
        start = len(operations)
        try:
            if feature.kind == 'poured':
                boundary = fills.get(key)
                if not boundary or boundary not in definitions or boundary not in base.source.object_ids:
                    raise ValueError('实填图形缺少可重铺的原生边界')
                row.update(via_rebuild=boundary)
                continue
            if (before and before.locked) or feature.locked:
                raise ValueError('图元已锁定')
            first=pieces(before,base) if before else []
            last=pieces(after,base) if after else []
            native=base.source.object_ids.get(key) if before else None
            if before and (not native or len(first)!=1):
                raise ValueError('原生对象身份或形状不完整')
        except (ValueError,KeyError,TypeError) as error:
            row['reason'] = str(error)
            blockers.append(f'{key} · {error}')
            continue
        if len(first)==len(last)==1 and first[0][0]==last[0][0]:
            operations.append(dict(action='modify',kind=last[0][0],id=native,props=last[0][1],local_id=key))
        else:
            if first: operations.append(dict(action='delete',kind=first[0][0],id=native,local_id=key))
            for kind,props in last: operations.append(dict(action='create',kind=kind,props=props,local_id=key))
        row['operations'] = len(operations)-start
    if not operations: blockers.append('没有可写回的走线或通孔变更')
    pours=[base.source.object_ids[p.boundary_id] for p in base.copper_pours if p.boundary_id in base.source.object_ids]
    if len(pours)!=len(base.copper_pours): blockers.append('有铺铜定义缺少宿主身份')
    rebuilds = []
    for pour in base.copper_pours:
        boundary = definitions.get(pour.boundary_id)
        if boundary is None:
            blockers.append(f'{pour.boundary_id} · 未找到铺铜边界')
            continue
        row = describe(boundary, 'rebuild', '重铺')
        if pour.boundary_id not in base.source.object_ids:
            row['reason'] = '缺少原生边界身份'
        rebuilds.append(row)
    return dict(centered_pad_policy=1,ready=not blockers,blockers=blockers,changes=summary,
                change_count=len(summary), network_changes=network_review(summary,rebuilds),
                rebuilds=rebuilds, review_checks=checks, edit_count=len(operations),operations=operations,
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
        header = self.lab.header(mirror)
        plan['blockers'].extend(blockers(header, meta.get('context')))
        plan.update(mirror_id=mirror, branch_id=branch, capture_target=header.get('capture_target'),
                    ready=not plan['blockers'], capture_health=header.get('capture_health'),
                    requires_groups=requires_groups(meta.get('context')))
        key=self.store.save(PLAN,plan)
        return {k:v for k,v in plan.items() if k!='operations'} | {'plan_id':key,'scope':'native_copper',
                'state':'planned' if plan['ready'] else 'blocked', **decision('planned' if plan['ready'] else 'blocked',ready=plan['ready'])}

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

    async def _live(self, plan, target, p, *, expected=None, restoring=False):
        if target != plan.get('capture_target') or not target or target.get('document_type') != 3:
            raise TargetChanged('原目标凭据不可用，请重新采集并审阅')
        check_target(self.service, target, writing=True)
        self.service.assert_no_host_block(target['session'], target['project_id'], target['document_id'], OP)
        with pin_target(self.service, target, writing=True):
            capture = await capture_open_board(self.service, p, bound=target)
            board = await asyncio.to_thread(decode_mirror, capture)
            check_target(self.service, target, writing=True)
        physical = {l.id: board.source.layer_ids.get(l.id) for l in board.layers if l.copper_index is not None}
        if (physical != plan['layers'] or capture['native']['copper_layers'] != len(physical)
                or expected is not None and board.source.source_fingerprint != expected):
            raise TargetChanged('原板内容或铜层映射已变化，请重新采集和审阅')
        if not restoring:
            health = assess(board, capture)
            reasons = blockers(dict(capture_health=health, capture_target=target),
                               {'requires_groups': plan.get('requires_groups')})
            if reasons:
                raise ValueError('现场证据不完整 · ' + ' / '.join(reasons))
        return board

    def _approval_focus(self, target):
        check_target(self.service, target, writing=True)
        return self.service.extensions[target['session']].get('focus_id')

    def _check_approval(self, record):
        if self._approval_focus(record['target']) != record.get('focus_id'):
            raise TargetChanged('审批期间原标签曾离开或重新打开，请重新审阅')

    async def propose(self,p):
        plan_id=p['plan_id']
        plan=self.store.get(plan_id,kind=PLAN)
        for k in ('mirror_id','branch_id','project_id','document_id'):
            if not p.get(k) or p[k]!=plan[k]: raise ValueError('写回目标和已审阅版本不一致')
        await self._check_legacy_plan(plan)
        if not plan.get('capture_health'):
            raise TargetChanged('该清单缺少采集证据，请重新采集并审阅')
        if not plan['ready'] or p.get('session') not in self.service.extensions:
            raise ValueError('写回尚未满足条件，或 EDA 已断开')
        existing=self.record(plan_id)
        if existing: return self.status(p)
        registry=self.service.workbench_registry
        wid=registry.resolve_workbench(p.get('workbench_id'))
        target = plan.get('capture_target')
        if not target or target.get('session') != p['session']:
            raise TargetChanged('请重新采集原窗口中的 PCB，并重新审阅')
        await self._live(plan, target, target, expected=plan['source_fingerprint'])
        if self.record(plan_id):
            return self.status(p)
        focus = self._approval_focus(target)
        proposal=await registry.create_proposal(kind='board_lab_native_write',title='批准并写回嘉立创 PCB',
            summary=f"{plan['board_name']} · 候选 {plan['branch_id'][:7]} · {plan['edit_count']} 项 · 窗口 {target['instance_id'][:8]} · 标签 {target['tab_id']} · 源 {plan['source_fingerprint'][:12]}",
            payload={**target,'scope':'native_copper','branch_id':plan['branch_id']},
            plan_id=plan_id,caller=p.get('_client') or {},workbench_id=wid)
        record=dict(plan_id=plan_id,state='awaiting_approval',proposal_id=proposal['proposal_id'],workbench_id=wid,
                    target=target,focus_id=focus,mirror_id=plan['mirror_id'],branch_id=plan['branch_id'],
                    edit_count=plan['edit_count'], source_fingerprint=plan['source_fingerprint'])
        self.save(plan_id,record)
        return self.status(p)

    async def recovery(self,p):
        source=self.status({'plan_id':p['plan_id']})
        if (source.get('state') not in ('verified','written_needs_review','needs_review') or not source.get('backup_id')
                or source.get('recovery_of') or (source.get('mirror_id'),source.get('branch_id'))!=(p['mirror_id'],p['branch_id'])):
            raise ValueError('该版本没有可供恢复的写前备份')
        target=source['target']
        if target.get('session') not in self.service.extensions: raise ValueError('请连接原写回目标')
        registry=self.service.workbench_registry
        wid=registry.resolve_workbench(p.get('workbench_id'))
        plan = self.store.get(p['plan_id'], kind=PLAN)
        live = await self._live(plan, target, target, restoring=True)
        with pin_target(self.service, target, writing=True):
            current = await self.service.workflows.capture({**target,'kind':'pcb'})
        if current['fingerprint'] != live.source.source_fingerprint:
            raise TargetChanged('恢复预览期间源板变化')
        old = self.store.get(source['backup_id'], kind='document-backup')
        if old['fingerprint'] != plan['source_fingerprint']:
            raise ValueError('写前备份与原提议指纹不同')
        def inventory(snapshot):
            return Counter((row['type'], row.get('id'), json.dumps(row.get('properties'),sort_keys=True))
                           for row in snapshot['records'])
        initial, present = inventory(old), inventory(current)
        delta = dict(removed_or_modified=sum((present-initial).values()),
                     restored_or_modified=sum((initial-present).values()))
        data=dict(recovery_of=p['plan_id'],backup_id=source['backup_id'],expected_fingerprint=current['fingerprint'],
                  restore_delta=delta, focus_id=self._approval_focus(target), source_fingerprint=plan['source_fingerprint'],
                  mirror_id=p['mirror_id'],branch_id=p['branch_id'],target=target,workbench_id=wid)
        key=self.store.save('board-lab-restore-review',data)
        proposal=await registry.create_proposal(kind='board_lab_native_restore',title='恢复 PCB 写前备份',
            summary=(f"整板覆盖 · 将再次备份当前版本 · 移除或改写 {delta['removed_or_modified']} 条，"
                     f"恢复或改写 {delta['restored_or_modified']} 条 · 备份 {source['backup_id'][:12]} · "
                     f"窗口 {target['instance_id'][:8]} · 标签 {target['tab_id']} · 当前 {current['fingerprint'][:12]}"),
            payload={**target,'scope':'restore_board'},plan_id=key,caller=p.get('_client') or {},workbench_id=wid)
        record={**data,'plan_id':key,'proposal_id':proposal['proposal_id'],'state':'awaiting_approval','edit_count':1}
        self.save(key,record)
        return self.status({'plan_id':key})

    async def decide(self,proposal,decision,source_window):
        key=proposal['plan_id']; r=self.record(key)
        if not source_window or source_window!=r.get('workbench_id') or proposal['proposal_id']!=r.get('proposal_id'):
            raise ValueError('写回批准必须来自审阅该清单的工作台')
        if r['state']!='awaiting_approval': return 'invalidated'
        if decision=='rejected':
            self.save(key,{**r,'state':'rejected'}); return
        try:
            self._check_approval(r)
            plan = self.store.get(r.get('recovery_of') or key, kind=PLAN)
            await self._live(plan, r['target'], r['target'], restoring=bool(r.get('recovery_of')),
                             expected=r.get('expected_fingerprint') or r['source_fingerprint'])
            self._check_approval(r)
        except (ValueError, RuntimeError, OSError, TimeoutError) as error:
            if self.record(key) == r:
                self.save(key, {**r,'state':'invalidated','error':str(error)})
            return 'invalidated'
        # A concurrent rejection or another approval may have won during the read.
        if self.record(key) != r or not self.service.feature_enabled('board_lab'):
            return 'invalidated'
        p={**r['target'],'plan_id':key,'proposal_id':r['proposal_id']}
        try:
            job=self.service.jobs.submit(RESTORE if r.get('recovery_of') else OP,p,{'id':source_window,'name':'PCB 写回审阅'})
        except (RuntimeError,ValueError) as error:
            self.save(key,{**r,'state':'failed','error':str(error)})
            raise
        self.save(key,{**r,'state':'queued','job_id':job['job_id']})

    async def read_status(self, p):
        await reconcile(self, self.record(p['plan_id']))
        return self.status(p)

    def status(self,p):
        r=self.record(p['plan_id'])
        if not r:
            plan=self.store.get(p['plan_id'],kind=PLAN)
            ready = bool(plan['ready'] and plan.get('capture_target') and plan.get('capture_health'))
            state = 'planned' if ready else 'blocked'
            return dict(plan_id=p['plan_id'],state=state,result_state=state,execution_state='not_started',ready=ready,applied_count=0,edit_count=plan['edit_count'],
                        **decision(state, ready=ready),
                        mirror_id=plan['mirror_id'],branch_id=plan['branch_id'])
        job = self.store.job(r['job_id']) if r.get('job_id') else {}
        if job and r['state'] in ('queued','writing'):
            if job.get('state') in ('interrupted','failed','cancelled'):
                uncertain = r.get('pending') or r.get('backup_id') or r.get('before_restore_backup')
                r.update(state='needs_review' if uncertain else job['state'],
                         error=job.get('error') or '任务已中断，未自动重放，请核对原请求')
                self.save(p['plan_id'], r)
        if r.get('job_id'):
            r['operation_counts'] = progress(self, r)
        return ({k:v for k,v in r.items() if k!='applied'} |
                {'applied_count':r.get('applied_count',len(r.get('applied',()))),
                 'execution_state':job.get('state','not_started'), 'result_state':r['state']} |
                decision(r['state'], reason=r.get('error')))

    async def history(self,p):
        self.lab._target(p['mirror_id'],p.get('branch_id'))
        rows=self.store.db.execute("""SELECT plan_id FROM board_lab_writebacks
            WHERE json_extract(value,'$.mirror_id')=? AND json_extract(value,'$.branch_id') IS ?
            ORDER BY rowid DESC LIMIT 30""",(p['mirror_id'],p.get('branch_id')))
        return {'items':[await self.read_status({'plan_id':key}) for key, in rows.fetchall()]}

    async def _run(self, p, restoring):
        key = p['plan_id']
        record = self.record(key)
        if (not record or record['state'] != 'queued' or not p.get('_job_id')
                or p['_job_id'] != record.get('job_id') or p.get('proposal_id') != record.get('proposal_id')
                or bool(record.get('recovery_of')) != restoring
                or any(p.get(k) != v for k, v in record['target'].items())):
            raise ValueError('写回或恢复缺少匹配的单次工作台批准')
        journal = {**record, 'state':'writing', 'started':now(), 'applied_count':0,
                   'requests':{}, 'save_confirmed':False, 'persistence_verified':False}
        self.save(key, journal)

        def dispatch(request_id, path):
            self._check_approval(record)
            pending = journal.get('pending')
            if not pending:
                raise ValueError('原生操作缺少已审阅的阶段')
            pending.update(request_id=request_id, path=path)
            if 'index' not in pending:
                journal['requests'][pending['action']] = request_id
            self.save(key, journal)
            return dict(plan_id=key, native_phase=pending['action'], operation_index=pending.get('index'),
                        tab_id=record['target']['tab_id'], native_job_id=record['job_id'])

        applied = []
        try:
            self._check_approval(record)
            with pin_target(self.service, record['target'], writing=True, journal=dispatch):
                if restoring:
                    await self._restore(p, journal)
                else:
                    await self._execute(p, journal, applied)
        except asyncio.CancelledError:
            journal.update(state='needs_review' if journal.get('pending') or applied else 'cancelled',
                           error='原生任务已中断，请核对原始回执')
            self._finish(key, journal, applied)
            raise
        except Exception as error:
            state = ('needs_review' if journal.get('pending') or applied else
                     'invalidated' if isinstance(error, TargetChanged) else 'failed')
            journal.update(state=state, error=str(error))
        return self._finish(key, journal, applied)

    def _finish(self, key, journal, applied):
        journal.update(finished=now(), **decision(journal['state'], reason=journal.get('error')))
        kind = 'board-lab-native-recovery' if journal.get('recovery_of') else 'board-lab-native-receipt'
        journal['artifact_id'] = self.store.save(kind, {**journal, 'applied':applied})
        self.save(key, journal)
        return journal

    async def restore(self, p):
        return await self._run(p, True)

    async def execute(self, p):
        return await self._run(p, False)

    async def _restore(self, p, journal):
        key, r = p['plan_id'], journal
        target = {**p, 'kind':'pcb'}
        original = self.store.get(r['recovery_of'], kind=PLAN)
        await self._live(original, r['target'], target, expected=r['expected_fingerprint'], restoring=True)
        backup=await self.service.workflows.backup(target)
        if backup['fingerprint']!=r['expected_fingerprint']: raise ValueError('批准后 PCB 已变化，请重新核对')
        journal.update(before_restore_backup=backup['backup_id'],pending={'action':'restore'})
        self.save(key,journal)
        receipt=await self.service.workflows.restore({**target,'expected_fingerprint':r['expected_fingerprint'],'backup_id':r['backup_id']})
        snapshot=await self.service.workflows.capture(target)
        if receipt.get('state') != 'completed':
            raise ValueError('整板恢复返回结果未确认')
        if snapshot['fingerprint']!=original['source_fingerprint']: raise ValueError('恢复后指纹与写前板不同')
        journal.update(state='restored',restore_receipt=receipt,after_fingerprint=snapshot['fingerprint'],
                       editor_readback_verified=True, applied_count=1,pending=None)

    async def _execute(self, p, journal, applied):
        key = p['plan_id']
        plan = self.store.get(key,kind=PLAN)
        wf = self.service.workflows
        p = {**p, 'kind':'pcb'}
        if not plan['ready']:
            raise ValueError('清单尚未就绪')
        await self._live(plan, journal['target'], p, expected=plan['source_fingerprint'])
        await self._check_legacy_plan(plan)
        before=await wf.capture(p)
        if before['fingerprint']!=plan['source_fingerprint']:
            raise ValueError('源指纹已变化，请重新采集和审阅')
        journal['pending'] = dict(action='drc_before')
        self.save(key, journal)
        native_before=await wf.pcb_drc(p)
        journal['native_before'] = native_before
        self.save(key, journal)
        if (not native_before.get('complete') or not native_before.get('current_state_verified')
                or native_before.get('after_fingerprint')!=plan['source_fingerprint']):
            raise ValueError('原生 DRC 基线不完整')
        journal['pending'] = None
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
            result={'id':uid,'action':op['action'],'kind':op['kind'],'index':i,
                    'local_id':op['local_id'],'request_id':journal['pending'].get('request_id')}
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
        journal.update(save_confirmed=True, pending=None)
        self.save(key, journal)
        after=await wf.capture(p)
        journal['after_fingerprint'] = after['fingerprint']
        self.save(key, journal)
        await asyncio.to_thread(verify_native,before,after,plan['operations'],applied,plan['native_pours'])
        readback=await self._live(plan, journal['target'], p, expected=after['fingerprint'])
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
        journal.update(editor_readback_verified=True,pending=dict(action='drc_after'))
        self.save(key, journal)
        native=await wf.pcb_drc(p)
        journal.update(native_drc=native,after_fingerprint=after['fingerprint'])
        if not native.get('current_state_verified') or not native.get('complete'):
            raise ValueError('保存后的原生 DRC 结果不完整')
        if native.get('after_fingerprint')!=after['fingerprint']: raise ValueError('原生 DRC 返回了另一版 PCB')
        drc_result(journal, native)
