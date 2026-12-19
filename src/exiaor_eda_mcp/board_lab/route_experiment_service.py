"""Persistent local routing runs, layered onto the engineering job and snapshot stores."""
import asyncio
from collections import Counter
from dataclasses import asdict
import json
from queue import Empty, SimpleQueue
from threading import Event
from time import monotonic
from .resources import ResourceMonitor, statistics, percentile

from ..jobs import JobCancelled
from .history import ACTIVE_RUN_STATES as _ACTIVE, ROUTING_OPERATION as _OPERATION, routing_runs
from .assessment import limitations
from .mirror import read_mirror
from .route_experiment import iterate, measure, network_failures, parse_profile
from .service import _CANDIDATE


class RoutingExperiments:
    def __init__(self, board_lab):
        self.lab = board_lab
        self.service = board_lab.service
        self.store = board_lab.store
        self.monitor = ResourceMonitor(self.store.directory)
        self.pause_requests = set()
        self.host_cursor=0
        self.host_span=None

    def settings(self, mirror, board, values=None):
        if values is None:
            row = self.store.db.execute('SELECT value FROM board_lab_routing_profiles WHERE mirror_id=?',(mirror,)).fetchone()
            return parse_profile(board,json.loads(row[0]) if row else None)
        settings = parse_profile(board,values)
        raw = json.dumps(asdict(settings),ensure_ascii=False)
        with self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO board_lab_routing_profiles VALUES (?,?)',(mirror,raw))
        return settings

    def _runs(self, mirror):
        return routing_runs(self.store.db, mirror)

    def _run_record(self, mirror, run_id):
        record = self.store.job(run_id)
        if record.get('operation')!=_OPERATION or record.get('mirror_id')!=mirror:
            raise ValueError('这次布线迭代不属于当前镜像')
        return record

    async def resources(self, p):
        mirror, run_id = p.get('mirror_id'), p.get('run_id')
        peers = self.service.workbench_registry.workbenches
        peer = peers.get(p.get('workbench_id')) or next(iter(peers.values()), {})
        sample = await self.monitor.sample(peer.get('pid'))
        result = {'sample':sample,'history':self.monitor.recent() if p.get('history') else [],
                  'jobs_active':len(self.service.jobs.tasks)}
        recent=self.store.db.execute('SELECT rowid,stage,value,state FROM timings WHERE rowid>? ORDER BY rowid DESC LIMIT 256',(self.host_cursor,)).fetchall()
        if recent:
            self.host_cursor=recent[0][0]
            latest=next((json.loads(value) for _,stage,value,state in recent if stage=='host' and state!='running'),None)
            if latest: self.host_span={k:latest.get(k) for k in ('elapsed_ms','started','operation','session')}
        result['last_host_call']=self.host_span
        if run_id:
            self._run_record(mirror,run_id)
            result['rounds'] = [dict(round=num,**json.loads(raw)) for num,raw in self.store.db.execute(
                'SELECT round,value FROM board_lab_run_samples WHERE run_id=? ORDER BY round',(run_id,))]
        return result

    def dispatch(self, action, p):
        mirror = p['mirror_id']
        self.lab._verify(mirror)
        if action=='compare':
            from .review import compare_runs
            return compare_runs(self,p)
        if action in ('configure','start','pause','resume'):
            denied = self.lab.gate(p)
            if denied:
                return denied
        if action == 'pause':
            run = self._run_record(mirror,p['run_id'])
            if run['state'] not in _ACTIVE:
                raise ValueError('所选运行已结束')
            actor, owner = p.get('_client') or {}, run.get('owner') or {}
            peer = self.service.workbench_registry.workbenches.get(p.get('workbench_id')) or {}
            desktop = bool(peer) and actor.get('pid')==peer.get('pid') and str(actor.get('id','')).startswith('desktop-')
            if owner and not desktop and actor.get('id')!=owner.get('id'):
                raise ValueError('仅当前工作台或任务所有者可暂停')
            self.pause_requests.add(run['id'])
            return {'state':'pausing','run_id':run['id']}
        if action == 'resume':
            run = self._run_record(mirror,p['run_id'])
            result = run.get('result') or {}
            if result.get('state')!='paused' or any(row['state'] in _ACTIVE for row in self._runs(mirror)):
                raise ValueError('请选择已暂停的运行，并等待本镜像的活动运行结束')
            existing = self.store.db.execute("""SELECT j.id FROM jobs j JOIN artifacts a
                ON a.id=json_extract(j.value,'$.input_artifact_id')
                WHERE json_extract(a.value,'$.parameters.resume_from')=? AND j.state='finished' LIMIT 1""",(run['id'],)).fetchone()
            if existing:
                raise ValueError(f'此暂停点已有后续运行 {existing[0][:8]}，可在运行历史中打开')
            saved = self.store.get(run['input_artifact_id'],kind='job-input')['parameters']
            data = {k:saved[k] for k in ('mirror_id','profile','source_fingerprint')}
            from .review import run_environment
            data.update(evidence=saved.get('evidence'), environment=run_environment(),branch_id=result['best_branch_id'], resume_after=result['rounds'], resume_from=run['id'],
                        initial_branch=saved.get('initial_branch',saved.get('branch_id')),
                        original_baseline=result['baseline'], failures=result.get('failures') or {})
            return self.service.jobs.submit(_OPERATION,data,p.get('_client'),local_runner=self.run)
        if action == 'cancel':
            run = self._run_record(mirror,p['run_id'])
            actor = p.get('_client') or {}
            peer = self.service.workbench_registry.workbenches.get(p.get('workbench_id')) or {}
            desktop = bool(peer) and actor.get('pid')==peer.get('pid') and str(actor.get('id','')).startswith('desktop-')
            return self.service.jobs.cancel(run['id'],None if desktop else p.get('_client'))
        if action=='view' and p.get('include_profile') is False:
            return self._view(mirror,p)
        base = read_mirror(self.store.get(mirror))
        if action == 'configure':
            if not isinstance(p.get('profile'),dict):
                raise ValueError('缺少要保存的布线设置')
            return {'state':'saved','mirror_id':mirror,'profile':asdict(self.settings(mirror,base,p['profile']))}
        if action == 'start':
            if any(row['state'] in _ACTIVE for row in self._runs(mirror)):
                raise ValueError('当前镜像已有正在运行的布线迭代')
            branch = p.get('branch_id')
            selected,_ = self.lab._target(mirror,branch)
            profile = (parse_profile(base,p['profile']) if p.get('profile') is not None else self.settings(mirror,base))
            from .review import run_environment, run_evidence
            evidence=run_evidence(self.store.read(selected,'header'),self.store.read(selected,'rules'))
            data = {'mirror_id':mirror,'branch_id':branch,'profile':asdict(profile),'environment':run_environment(),
                    'evidence':evidence,
                    'source_fingerprint':base.source.source_fingerprint}
            return self.service.jobs.submit(_OPERATION,data,p.get('_client'),local_runner=self.run)
        if action != 'view':
            raise ValueError('未知的布线迭代操作')
        return {**self._view(mirror,p),'profile':asdict(self.settings(mirror,base))}

    def _view(self,mirror,p):
        runs = self._runs(mirror)
        running = next((row['id'] for row in runs if row['state'] in _ACTIVE),None)
        header = self.store.read(mirror,'header')
        result = {'mirror_id':mirror, 'source_fingerprint':header['source_fingerprint'], **limitations(header),
                  'active_run_id':running,
                  'runs':runs}
        requested = p.get('run_id') or running or (runs[0]['id'] if runs else None)
        if requested:
            record = self._run_record(mirror,requested)
            input_artifact = self.store.get(record['input_artifact_id'],kind='job-input')
            rows = self.store.job_steps(requested)['items']
            result['run'] = {**{k:record.get(k) for k in ('id','state','error','progress','result')},
                             'parameters':input_artifact['parameters'],
                             'rounds':[{k:v for k,v in row.items() if k!='outcomes'} for row in rows]}
            elapsed = [r['elapsed_s'] for r in rows if isinstance(r.get('elapsed_s'),(float,int))]
            if (record.get('result') or {}).get('state') == 'paused':
                result.update(can_continue=False, reason='paused', requires_attention=True)
            result['run']['performance'] = {'rounds':len(rows),'accepted':sum(r['state']=='accepted' for r in rows),
                'p50_s':percentile(elapsed,.5), 'p95_s':percentile(elapsed,.95), 'elapsed_s':sum(elapsed),
                'attempted_nets_per_s':sum(r.get('attempted_nets',0) for r in rows)/sum(elapsed) if sum(elapsed) else None}
            totals,engines=Counter(),Counter()
            for row in rows:
                totals.update(row.get('stages_s',{}))
                engines.update(row.get('engines',{}))
            result['run']['performance'].update(stages_s={k:round(v,3) for k,v in totals.items()},engines=dict(engines))
            if all(isinstance(record.get(k),(int,float)) for k in ('started_at','submitted_at')):
                result['run']['performance']['queue_s']=max(0,record['started_at']-record['submitted_at'])
            result['run']['pause_requested'] = requested in self.pause_requests
        return result

    async def _round(self, key, failures, number, args):
        events = SimpleQueue()
        stop = Event()
        jobs = self.service.jobs
        task = asyncio.create_task(asyncio.to_thread(iterate,*args,number,failures,
                                   progress=events.put,cancelled=stop.is_set))
        samples = []
        last_sample = -1
        phase = 'plan'
        network = None
        try:
            while True:
                await asyncio.wait({task},timeout=.30)
                updates = {}
                while True:
                    try:
                        updates.update(events.get_nowait())
                    except Empty:
                        break
                if updates:
                    phase = updates.get('phase',phase)
                    network = updates.get('network',network) if phase=='route' else None
                if monotonic()-last_sample >= 1:
                    peers=self.service.workbench_registry.workbenches.values()
                    pid=next((peer['pid'] for peer in peers if peer.get('pid')),None)
                    sample = await self.monitor.sample(pid)
                    samples.append({**sample,'phase':phase,'network':network})
                    last_sample = monotonic()
                if key in jobs.cancelled:
                    stop.set()
                elif updates:
                    jobs.checkpoint(key,round=number,**updates)
                if task.done():
                    result = task.result()
                    if stop.is_set():
                        raise JobCancelled('已停止本地布线。此前通过的候选和记录可继续查看。')
                    return result
        finally:
            stop.set()
            summary = statistics(samples)
            for name,values in summary['counters'].items():
                peak = max((r for r in samples if r.get(name) is not None), key=lambda r:r[name])
                values.update(time=peak['time'], phase=peak['phase'], network=peak['network'])
            with self.store.db:
                self.store.db.execute('INSERT OR REPLACE INTO board_lab_run_samples VALUES (?,?,?)',
                                      (key,number,json.dumps(summary)))

    async def run(self, p):
        key, mirror, parent = p['_job_id'],p['mirror_id'],p['branch_id']
        selected,_ = self.lab._target(mirror,parent)
        raw = self.store.get(selected)
        start = read_mirror(raw)
        if start.source.source_fingerprint!=p['source_fingerprint']:
            raise ValueError('布线起点的源指纹已变化')
        if p.get('evidence'):
            from .review import run_evidence
            if run_evidence(raw['header'],raw['rules']) != p['evidence']:
                raise ValueError('起点的采集或规则证据已变化，请重新发起实验。')
        profile = parse_profile(start,p['profile'])
        context = dict((raw.get('candidate') or {}).get('context', {}))
        if profile.manufacturing_profile:
            context['manufacturing_profile'] = profile.manufacturing_profile
        targets = profile.nets or tuple(net.name for net in start.nets if len(net.pad_ids)>1)
        if not targets:
            raise ValueError('没有需要测试的多焊盘网络')
        jobs = self.service.jobs
        jobs.checkpoint(key,stage='board-lab:routing',round=0,total=profile.iterations,finished_rounds=0,phase='baseline')
        best = await asyncio.to_thread(measure,start,targets)
        baseline = best.metrics
        first_round = p.get('resume_after',0)+1
        if first_round>1:
            initial,_ = self.lab._target(mirror,p.get('initial_branch'))
            start = read_mirror(self.store.get(initial))
            baseline = p['original_baseline']
            if 'electrically_connected_nets' not in baseline:
                baseline = (await asyncio.to_thread(measure,start,targets)).metrics
        failures = Counter(p.get('failures') or {})
        for number in range(first_round,profile.iterations+1):
            jobs.checkpoint(key,round=number,phase='plan',network='',net_index=0,net_total=0,
                            best=best.metrics,baseline=baseline,best_branch_id=parent)
            candidate,row = await self._round(key,failures,number,(start,best,profile,targets))
            if row['state']=='accepted' and context.get('signal_constraints'):
                from .signal_tuning import verify_signals
                failures_signal = await asyncio.to_thread(verify_signals,candidate.spatial,context['signal_constraints'])
                if failures_signal:
                    row.update(state='rejected',signal_constraints=failures_signal)
            save_start=monotonic()
            if row['state']=='accepted':
                serial = await asyncio.to_thread(self.lab._candidate_payload,candidate.spatial.board,raw,mirror,parent,
                                                'route-iteration',{'run_id':key,'round':number,'metrics':candidate.metrics},
                                                context)
                jobs.checkpoint(key)
                self.lab._target(mirror,parent)
                parent = self.store.save_serialized(_CANDIDATE,serial)
                best = candidate
            row.setdefault('stages_s',{})['save']=round(monotonic()-save_start,4) if row['state']=='accepted' else 0.
            row['network_failures']=await asyncio.to_thread(network_failures,best,row)
            row.update(best_branch_id=parent,problem_nets=[r['net'] for r in row['network_failures'][:5]])
            self.store.job_step(key,number-1,row)
            jobs.checkpoint(key,finished_rounds=number,phase='checked',best=best.metrics,best_branch_id=parent)
            if key in self.pause_requests:
                self.pause_requests.discard(key)
                if number < profile.iterations:
                    return {**limitations(raw['header']), 'state':'paused','can_continue':False,'requires_attention':True,'reason':'paused','mirror_id':mirror,'source_fingerprint':p['source_fingerprint'],
                            'baseline':baseline,'best':best.metrics,'best_branch_id':parent,'rounds':number,
                            'failures':dict(failures),'eda_writes':0}
        return {**limitations(raw['header']), 'state':'completed','mirror_id':mirror,'source_fingerprint':p['source_fingerprint'],
                'baseline':baseline,'best':best.metrics,'best_branch_id':parent,'rounds':profile.iterations,'eda_writes':0}
