"""Read/export consistent, paginated diagnostic snapshots on a worker connection."""
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

ATTENTION_SQL = """(coalesce(json_extract(value,'$.requires_attention'),0)=1 OR
    coalesce(json_extract(value,'$.warning_count'),0)>0 OR
    json_extract(value,'$.result_state') IN
    ('partial','failed','verification_failed','needs_review','needs_layout','electrical_failed','save_failed','delete_partial',
     'needs_layout_review','needs_attention','incomplete','recovery_failed','failed_restored','drawn_needs_review','poured_needs_review'))"""
PROBLEM_SQL = "(state IN ('failed','interrupted','cancelled') OR coalesce(json_extract(value,'$.error_message'),'')<>'' OR "+ATTENTION_SQL+")"


def date_filter(value):
    if not value: return ''
    parsed = datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if parsed.tzinfo is None: raise ValueError('Log dates require an explicit timezone')
    return parsed.astimezone(timezone.utc).isoformat(timespec='milliseconds')


class History:
    def __init__(self, directory): self.directory = Path(directory)

    def connection(self):
        db = sqlite3.connect((self.directory/'state.sqlite3').as_uri()+'?mode=ro', uri=True)
        db.execute('PRAGMA query_only=ON'); db.execute('BEGIN')
        return db

    def where(self, p, *, events=False, omit_snapshot_bound=False, include_view=True):
        clauses, values = [], []
        def add(sql, value): clauses.append(sql); values.append(value)
        time_column = 'time' if events else 'started'
        if p.get('since'): add(time_column+'>=?',date_filter(p['since']))
        if p.get('until'): add(time_column+'<=?',date_filter(p['until']))
        if p.get('snapshot_seq') is not None and not omit_snapshot_bound: add('rowid<=?',int(p['snapshot_seq']))
        if events:
            if p.get('level') or p.get('state'): add('level=?',p.get('level') or p['state'])
            if not p.get('include_observers',False):clauses.append("coalesce(json_extract(value,'$.observer'),0)=0")
            if p.get('query'): add('instr(lower(value),lower(?))>0',str(p['query'])[:200])
            if p.get('client'):add("instr(lower(coalesce(json_extract(value,'$.client_name'),'')||' '||coalesce(json_extract(value,'$.client_id'),'')),lower(?))>0",str(p['client'])[:160])
            if p.get('job_id'):add("json_extract(value,'$.job_id')=?",str(p['job_id'])[:160])
        else:
            if include_view:
                view = p.get('view','calls')
                if view == 'calls':
                    clauses.append("stage IN ('tool','request') AND (stage='tool' OR json_extract(value,'$.tool_call_id') IS NULL OR NOT EXISTS (SELECT 1 FROM timings parent WHERE parent.id=json_extract(timings.value,'$.tool_call_id') AND parent.stage='tool'))")
                elif view == 'jobs':clauses.append("stage='job'")
                elif view != 'all': raise ValueError('view must be calls, jobs or all')
            if not p.get('include_observers',False): clauses.append("coalesce(json_extract(value,'$.observer'),0)=0")
            for key in ('trace_id','job_id','stage','state'):
                if key=='state' and p.get(key)=='attention':clauses.append(PROBLEM_SQL)
                elif p.get(key): add(key+'=?',str(p[key])[:160])
            if p.get('query'):
                fields=('tool_name','operation','api_path','error_message','error_code','error_type','error_details','warning_messages','document_id','project_id')
                text="||' '||".join("coalesce(json_extract(value,'$."+field+"'),'')" for field in fields)
                add('instr(lower('+text+'),lower(?))>0',str(p['query'])[:200])
            if p.get('client'): add("instr(lower(coalesce(json_extract(value,'$.client_name'),'')||' '||coalesce(json_extract(value,'$.client_id'),'')),lower(?))>0",str(p['client'])[:160])
            if p.get('min_ms') is not None: add("coalesce(json_extract(value,'$.elapsed_ms'),0)>=?",max(0,float(p['min_ms'])))
        return (' WHERE '+' AND '.join(clauses) if clauses else ''), values

    def query(self, p=None, *, events=False):
        p = dict(p or {})
        db = self.connection()
        try:
            table = 'event_log' if events else 'timings'
            explicit_snapshot = p.get('snapshot_seq') is not None
            max_seq = db.execute('SELECT coalesce(max(rowid),0) FROM ' + table).fetchone()[0]
            p.setdefault('snapshot_seq', max_seq)
            omit_bound = (not explicit_snapshot) and (int(p['snapshot_seq']) == max_seq)
            clause, args = self.where(p, events=events, omit_snapshot_bound=omit_bound)
            offset, limit = max(0, int(p.get('offset', 0))), max(1, min(200, int(p.get('limit', 50))))
            descending = not p.get('ascending')
            direction = 'DESC' if descending else 'ASC'
            if events:
                total = db.execute('SELECT count(*) FROM event_log' + clause, args).fetchone()[0]
                rows = db.execute(f'SELECT rowid,value,level FROM event_log{clause} ORDER BY time {direction},id {direction} LIMIT ? OFFSET ?',
                                  (*args, limit, offset)).fetchall()
            else:
                agg = db.execute(
                    f"SELECT count(*),sum(state='failed'),sum(state='running'),avg(json_extract(value,'$.elapsed_ms')),"
                    f"max(json_extract(value,'$.elapsed_ms')),sum(coalesce(json_extract(value,'$.response_bytes'),0)),"
                    f"sum({ATTENTION_SQL}) FROM timings{clause}",
                    args,
                ).fetchone()
                total = agg[0] or 0
                view = p.get('view', 'calls')
                if view == 'calls' and not p.get('stage') and not p.get('trace_id') and not p.get('job_id') and offset + limit <= 500:
                    base_clause, base_args = self.where(p, events=False, omit_snapshot_bound=omit_bound, include_view=False)
                    base_prefix = base_clause + (' AND ' if base_clause else ' WHERE ')
                    branch_limit = min(600, offset + limit + 50)
                    tool_rows = db.execute(
                        f"SELECT rowid,value,state,started FROM timings{base_prefix}stage='tool' ORDER BY started {direction},id {direction} LIMIT ?",
                        (*base_args, branch_limit),
                    ).fetchall()
                    req_rows = db.execute(
                        f"SELECT rowid,value,state,started FROM timings{base_prefix}stage='request' "
                        f"AND (json_extract(value,'$.tool_call_id') IS NULL OR NOT EXISTS "
                        f"(SELECT 1 FROM timings parent WHERE parent.id=json_extract(timings.value,'$.tool_call_id') AND parent.stage='tool')) "
                        f"ORDER BY started {direction},id {direction} LIMIT ?",
                        (*base_args, branch_limit),
                    ).fetchall()
                    merged = sorted([*tool_rows, *req_rows], key=lambda r: (r[3], r[0]), reverse=descending)
                    rows = [(seq, value, state) for seq, value, state, _ in merged[offset:offset + limit]]
                else:
                    rows = db.execute(
                        f'SELECT rowid,value,state FROM timings{clause} ORDER BY started {direction},rowid {direction} LIMIT ? OFFSET ?',
                        (*args, limit, offset),
                    ).fetchall()
            items = [{**json.loads(value),'seq':seq,('level' if events else 'state'):state} for seq,value,state in rows]
            if events:
                for row in items:row.setdefault('id','event-'+str(row['seq']))
            else:
                for row in items:
                    if row.get('state')=='running' and row.get('elapsed_ms') is None:
                        try:row['observed_elapsed_ms']=max(0,(datetime.now(timezone.utc)-datetime.fromisoformat(row['started'])).total_seconds()*1000)
                        except (ValueError,TypeError):pass
            result = {'items':items,'total':total,'offset':offset,'limit':limit,'snapshot_seq':p['snapshot_seq'],
                      'next_offset':offset+len(items) if offset+len(items)<total else None}
            if not events:
                result['summary']={'failed':agg[1] or 0,'running':agg[2] or 0,'average_ms':agg[3], 'max_ms':agg[4], 'response_bytes':agg[5] or 0,
                                   'needs_attention':agg[6] or 0}
                result['semantics']='Tool/request records are inclusive. Stages are nested: do not sum parents and children. Observer traffic is hidden unless requested.'
            return result
        finally: db.rollback(); db.close()

    def trace(self,p):
        if not p.get('trace_id'): raise ValueError('trace_id is required')
        result=self.query({**p,'view':'all','include_observers':True,'ascending':True})
        # A failure can be beyond the first 200 timeline stages. Fetch a bounded,
        # separate diagnostic summary over the same snapshot, without payloads.
        db=self.connection()
        try:
            clause=' WHERE trace_id=? AND rowid<=? AND '+PROBLEM_SQL
            args=(p['trace_id'],result['snapshot_seq'])
            total=db.execute('SELECT count(*) FROM timings'+clause,args).fetchone()[0]
            rows=db.execute('SELECT value,state FROM timings'+clause+' ORDER BY started DESC,rowid DESC LIMIT 50',args).fetchall()
            result['diagnostics']={'items':[{**json.loads(v),'state':s} for v,s in rows], 'total':total,'truncated':total>len(rows)}
            return result
        finally:db.rollback();db.close()

    def export(self,p):
        kind=p.get('format','jsonl')
        if kind not in ('jsonl','csv'): raise ValueError('Export format must be jsonl or csv')
        events=p.get('view')=='events'
        filters={k:v for k,v in p.items() if k not in {'format','offset','limit','view_revision'}}
        db=self.connection(); folder=self.directory/'exports';folder.mkdir(exist_ok=True)
        destination=folder/f'logs-{uuid4().hex}.{kind}'
        try:
            table='event_log' if events else 'timings'
            filters.setdefault('snapshot_seq',db.execute('SELECT coalesce(max(rowid),0) FROM '+table).fetchone()[0])
            clause,args=self.where(filters,events=events)
            count=0
            with destination.open('w',encoding='utf-8-sig' if kind=='csv' else 'utf-8',newline='') as stream:
                fields=['started','time','tool_name','operation','client_name','stage','state','level','elapsed_ms','raw_response_bytes','response_bytes','result_state','error_message','trace_id','job_id','artifact_id','event']
                writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore') if kind=='csv' else None
                if writer: writer.writeheader()
                for raw,state in db.execute('SELECT value,'+('level' if events else 'state')+' FROM '+table+clause+' ORDER BY rowid',args):
                    row=json.loads(raw);row['level' if events else 'state']=state
                    if writer:
                        # Spreadsheet programs must not evaluate log text as formulas.
                        writer.writerow({k:("'"+str(v) if isinstance(v,str) and v[:1] in '=+-@\t\r' else v) for k,v in row.items()})
                    else: stream.write(json.dumps(row,ensure_ascii=False)+'\n')
                    count+=1
            with destination.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
            return {'path':str(destination),'rows':count,'bytes':destination.stat().st_size,'sha256':digest,'format':kind,'snapshot_seq':filters['snapshot_seq']}
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        finally: db.rollback();db.close()
