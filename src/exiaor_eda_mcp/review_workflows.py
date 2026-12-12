"""Read-only design review and low-volume queries over immutable captured data."""
import asyncio

from .design_review import analyze
from .review_models import ReviewConstraints
from .schematic_graph import build_graph, query_graph
from .drc import normalize_drc


class ReviewWorkflows:
    def review_graph(self, artifact_id):
        item=self.store.get(artifact_id)
        if item.get('graph_id'):return self.store.get(item['graph_id'])
        if item.get('scope')=='current_page' and 'parts' in item and 'nets' in item:return item
        return build_graph(item)

    async def design_review(self,p):
        constraints=ReviewConstraints.model_validate(p.get('constraints',{})).model_dump()
        native={'state':'not_requested','scope':'not_checked'}
        if p.get('snapshot_id'):
            snapshot_id=p['snapshot_id'];graph=self.review_graph(snapshot_id)
            freshness='stored_snapshot'
        else:
            if not p.get('session') or not p.get('document_id'):raise ValueError('Live review needs session and document_id')
            snapshot=await self.semantic_snapshot({**p,'kind':'sch','semantic':True,'include_pins':True})
            snapshot_id=self.store.save('snapshot',snapshot);graph=build_graph(snapshot)
            if p.get('include_native_drc',True):
                try:
                    raw=await self.api(p,'sch_Drc.check',[False,False,True])
                    native=normalize_drc(raw)
                except (RuntimeError,TimeoutError) as error:native={**normalize_drc(None),'error':str(error)}
            if (await self.capture(p))['fingerprint']!=graph['fingerprint']:
                raise ValueError('Page changed during design review; no consistent report produced')
            freshness='captured_live_at_review_time'
        self.service.jobs.checkpoint(p.get('_job_id'),stage='independent_rules')
        report=await asyncio.to_thread(analyze,graph,constraints)
        self.service.jobs.checkpoint(p.get('_job_id'),stage='persist_report')
        if native['state']=='violations_found' or any(v>0 for field in ('observed_counts','reported_counts') for v in native.get(field,{}).values()):
            report['state']='needs_attention'
        elif native['state'] in ('incomplete','unavailable') and report['state']=='no_findings_in_checked_rules':
            report['state']='incomplete'
        graph_id=self.store.save('schematic-connectivity',graph)
        report.update(snapshot_id=snapshot_id,graph_id=graph_id,native_drc=native,freshness=freshness)
        review_id=self.store.save('schematic-design-review',report)
        return {k:v for k,v in report.items() if k not in ('constraints','findings')} | {
            'native_drc':{k:v for k,v in native.items() if k not in ('raw','findings')},
            'review_id':review_id,'findings':report['findings'][:10],
            'findings_total':len(report['findings']),'findings_next_offset':10 if len(report['findings'])>10 else None}

    def design_query(self,p):
        return query_graph(self.review_graph(p['snapshot_id']),p.get('refs'),p.get('nets'),
                           p.get('hops',0),p.get('offset',0),p.get('limit',20),p.get('include_pins',False))

    def design_findings(self,p):
        review=self.store.get(p['review_id'])
        if 'rule_set_version' not in review or 'findings' not in review:raise ValueError('Expected a design-review artifact')
        severity=p.get('severity','')
        if severity not in ('','error','warning','unknown'):raise ValueError('Invalid finding severity')
        rows=[r for r in review['findings'] if not severity or r['severity']==severity]
        offset=p.get('offset',0);limit=p.get('limit',20)
        if offset<0 or not 1<=limit<=50:raise ValueError('offset >=0 and limit 1..50 required')
        return {'review_id':p['review_id'],'fingerprint':review['fingerprint'],'total':len(rows),'offset':offset,
                'items':rows[offset:offset+limit],'next_offset':offset+limit if offset+limit<len(rows) else None}
