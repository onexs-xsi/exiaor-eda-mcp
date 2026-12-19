"""Persistent nested timings. Values contain identities/measurements, never API payloads."""
from contextlib import contextmanager, asynccontextmanager
from contextvars import ContextVar
import sys
import os
import json
import logging
import sqlite3
import time
from uuid import uuid4

from .store import now
from .log_records import message, exception_info, OBSERVERS, QUIET_POLL_OPERATIONS, PROCESS_BIRTH, process_birth


class Telemetry:
    def __init__(self, store):
        self.store = store
        self.current = ContextVar('exiaor_eda_mcp_trace', default=None)
        self._quiet = ContextVar('exiaor_eda_mcp_quiet_poll', default=False)
        self._recovery_at=0
        self.recover(force=True)

    def recover(self,force=False):
        if not force and time.monotonic()-self._recovery_at<5:return
        self._recovery_at=time.monotonic()
        from .local_connection import process_alive
        owners={}
        for key,raw in self.store.db.execute("SELECT id,value FROM timings WHERE state='running'").fetchall():
            value=json.loads(raw);pid=value.get('owner_pid')
            if pid not in owners:
                alive=process_alive(pid) if type(pid) is int else False
                owners[pid]=(alive,process_birth(pid) if alive else None)
            alive,birth=owners[pid]
            if not alive or (birth is not None and value.get('owner_birth') is not None and birth!=value['owner_birth']):
                self.store.db.execute("UPDATE timings SET state='interrupted',value=json_set(value,'$.state','interrupted','$.interruption_reason','记录进程已退出或被替换；最终耗时未知') WHERE id=?",(key,))
        self.store.db.commit()

    def record(self,row):
        try:self.store.timing(row)
        except Exception as error:
            self.store.db.rollback()
            logging.getLogger(__name__).error('Timing journal unavailable: %s',type(error).__name__)

    @contextmanager
    def span(self, stage, operation, *, detached=False, **fields):
        parent = None if detached else self.current.get()
        quiet = (False if detached else self._quiet.get()) or (operation in QUIET_POLL_OPERATIONS)
        row = {'id': uuid4().hex, 'parent_id': parent['id'] if parent else fields.get('parent_id'),
               'trace_id': parent['trace_id'] if parent else fields.get('trace_id') or uuid4().hex,
               'stage': str(stage)[:80], 'operation': str(operation)[:160], 'started': now(),
               'state': 'running', 'elapsed_ms': None, 'owner_pid':os.getpid(), 'owner_birth':PROCESS_BIRTH,
               'observer':parent.get('observer',False) if parent else operation in OBSERVERS}
        for key in ('request_id', 'job_id', 'session', 'project_id', 'document_id', 'step_id', 'api_path',
                    'tool_name','tool_call_id','client_id','client_name'):
            value = fields.get(key, parent.get(key) if parent else None)
            if value is not None:
                row[key] = str(value)[:160]
        if not quiet:
            self.record(row)
        token = self.current.set(row)
        quiet_token = self._quiet.set(quiet)
        start = time.perf_counter()
        try:
            yield row
            if row['state'] == 'running':
                row['state'] = 'completed'
        except BaseException as error:
            row['state'] = 'cancelled' if type(error).__name__ in ('CancelledError', 'JobCancelled') else 'failed'
            row.update(exception_info(error,self.store.redactions))
            raise
        finally:
            row['elapsed_ms'] = round((time.perf_counter() - start) * 1000, 3)
            row['finished'] = now()
            self._quiet.reset(quiet_token)
            self.current.reset(token)
            if not quiet or row['state'] != 'completed':
                self.record(row)

    @asynccontextmanager
    async def acquire(self, manager, stage, operation):
        with self.span(stage, operation):
            value = await manager.__aenter__()
        try:
            yield value
        except BaseException:
            if not await manager.__aexit__(*sys.exc_info()):
                raise
        else:
            await manager.__aexit__(None, None, None)

    @staticmethod
    def _read_from_db(db, *, job_id='', trace_id='', stage='', offset=0, limit=50):
        offset, limit = max(0, int(offset)), max(1, min(200, int(limit)))
        if not job_id and not trace_id and not stage:
            total = db.execute('SELECT count(*) FROM timings').fetchone()[0]
            rows = db.execute('SELECT value,state FROM timings ORDER BY rowid DESC LIMIT ? OFFSET ?', (limit, offset)).fetchall()
        elif stage and not job_id and not trace_id:
            total = db.execute('SELECT count(*) FROM timings WHERE stage=?', (stage,)).fetchone()[0]
            rows = db.execute('SELECT value,state FROM timings WHERE stage=? ORDER BY started DESC,id DESC LIMIT ? OFFSET ?',
                              (stage, limit, offset)).fetchall()
        else:
            where, parameters = [], []
            for name, value in [('job_id', job_id), ('trace_id', trace_id), ('stage', stage)]:
                if value:
                    where.append(name + '=?'); parameters.append(value)
            clause = ' WHERE ' + ' AND '.join(where) if where else ''
            total = db.execute('SELECT count(*) FROM timings' + clause, parameters).fetchone()[0]
            rows = db.execute('SELECT value,state FROM timings' + clause + ' ORDER BY started DESC,rowid DESC LIMIT ? OFFSET ?',
                              (*parameters, limit, offset)).fetchall()
        return {'total': total, 'offset': offset, 'next_offset': offset + len(rows) if offset + len(rows) < total else None,
                'items': [{**json.loads(text), 'state': state} for text, state in rows],
                'semantics': 'Nested inclusive elapsed times; do not sum parent and child spans. host includes SDK/EDA roundtrip, not cloud-only time.'}

    def read(self, *, job_id='', trace_id='', stage='', offset=0, limit=50):
        return self._read_from_db(self.store.db, job_id=job_id, trace_id=trace_id, stage=stage, offset=offset, limit=limit)

    def read_readonly(self, *, job_id='', trace_id='', stage='', offset=0, limit=50):
        db = sqlite3.connect((self.store.directory / 'state.sqlite3').as_uri() + '?mode=ro', uri=True)
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        try:
            return self._read_from_db(db, job_id=job_id, trace_id=trace_id, stage=stage, offset=offset, limit=limit)
        finally:
            db.rollback()
            db.close()
