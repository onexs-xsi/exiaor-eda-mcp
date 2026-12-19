"""Observe the actual SDK tools/call boundary, including local tools and validation errors."""
from contextvars import ContextVar
import json
import logging
import os
import time
from uuid import uuid4

from .log_records import message, outcome, exception_info, OBSERVERS, PROCESS_BIRTH
from .store import Store, now
from .transport import client_identity
from .incident_hooks import failure

CURRENT_TOOL = ContextVar('exiaor_eda_mcp_tool', default=None)


class ToolLogging:
    def __init__(self, configuration):
        self.configuration = configuration
        self.store = None

    def save(self, row):
        try:
            if self.store is None:
                self.configuration.directory.mkdir(parents=True, exist_ok=True)
                self.store = Store(self.configuration.directory)
                self.store.redactions = (self.configuration.token,)
            self.store.timing(row)
        except Exception as error:
            # Observability must not turn a successful write into a retried write.
            logging.getLogger(__name__).error('Tool journal unavailable: %s', type(error).__name__)

    async def __call__(self, context, call_next):
        if context.method != 'tools/call': return await call_next(context)
        params = context.params or {}
        name = str(params.get('name', 'unknown'))[:160]
        identity = client_identity()
        key = uuid4().hex
        row = {'id':key, 'trace_id':key, 'parent_id':None, 'tool_call_id':key, 'tool_name':name,
               'stage':'tool', 'operation':name, 'state':'running', 'started':now(), 'owner_pid':os.getpid(), 'owner_birth':PROCESS_BIRTH,
               'client_id':identity['id'], 'client_name':identity['name'], 'observer':name in OBSERVERS,
               'request_id':str(context.request_id)[:160], 'elapsed_ms':None}
        # Only target identifiers are recorded, never argument bodies/values.
        args = params.get('arguments')
        if isinstance(args, dict):
            row['argument_keys'] = [str(k)[:80] for k in list(args)[:30]]
            for k in ('session','project_id','document_id','job_id'):
                if isinstance(args.get(k),str): row[k] = args[k][:160]
        self.save(row)
        token = CURRENT_TOOL.set(row)
        start = time.perf_counter()
        raised = None
        try:
            result = await call_next(context)
            value = result.model_dump(mode='json', by_alias=True) if hasattr(result,'model_dump') else result
            failed = bool(isinstance(value,dict) and (value.get('isError') or value.get('is_error')))
            row['state'] = 'failed' if failed else 'completed'
            if isinstance(value,dict):
                hints=outcome(value.get('structuredContent') or value.get('structured_content') or {})
                if 'state' in hints:hints.setdefault('result_state',hints.pop('state'))
                row.update(hints)
                if failed:
                    text='\n'.join(v.get('text','') for v in value.get('content',[]) if isinstance(v,dict))
                    row.setdefault('error_message',message(text,(self.configuration.token,)))
                    if len(text)>1500:row.setdefault('error_details',message(text,(self.configuration.token,),8000))
                row['response_bytes'] = len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
            return result
        except BaseException as error:
            raised = error
            row.update(state='cancelled' if type(error).__name__=='CancelledError' else 'failed')
            row.update(exception_info(error,(self.configuration.token,)))
            raise
        finally:
            row.update(finished=now(), elapsed_ms=round((time.perf_counter()-start)*1000,3))
            CURRENT_TOOL.reset(token)
            remote = row.pop('_backend_failure', False)
            if row['state'] == 'failed' and not remote:
                failure(self.configuration.directory, 'mcp', name, raised, duration_ms=row['elapsed_ms'])
            self.save(row)
