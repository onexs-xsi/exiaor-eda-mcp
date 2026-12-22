import asyncio
import json
import secrets
import time
import re
from dataclasses import replace
from uuid import uuid4

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from . import __version__
from .config import Settings, read_token
from .store import Store, fingerprint
from .document_source import parse_source
from .workflows import Workflows
from .updates import version
from .cli_host import CliHost
from .jobs import Jobs
from .host_receipts import HostReceipts, NativeResultUnconfirmed
from .selection_recovery import selection_only
from .drc_workflows import PCB_DRC_PATH
from .schematic_snapshot_jobs import NATIVE_NETLIST, SEMANTIC_SNAPSHOT
from .coordination import Coordinator, CoordinationBusy, normalize_client, validate_public_parameters
from . import dashboard
from .telemetry import Telemetry
from .incident_hooks import backend_failure, record


class Service:
    def __init__(self, settings: Settings, *, private_window=None):
        from .build_info import runtime_build_info
        self.build_info = runtime_build_info()
        self.settings = settings
        self.instance_id = uuid4().hex
        self.store = Store(settings.directory)
        self.store.redactions = (settings.token,)
        self.host_receipts = HostReceipts(self.store)
        self.telemetry = Telemetry(self.store)
        from .history import History
        self.history = History(settings.directory)
        self.extensions = {}
        self.cli_host = CliHost(self, private_window=private_window) if private_window is not None else CliHost(self)
        self.pending = {}
        self.progress = {}
        self.unsettled_writes = {}
        self.stopping = False
        self.locks = {}
        self.mutation_locks = {}
        self.host_settle_until = {}
        self.active_operations = {}
        self.recovery_tasks = {}
        self.drc_receipt_tasks = {}
        self.navigation_reads = {}
        self.recovery_attempts = {}
        self.coordinator = Coordinator()
        self.clients = {}
        self.workspaces = {}
        from .github_updates import ReleaseMonitor
        from .usage_reporting import observe
        self.observe_usage = observe
        self.authorized = None
        self.github = ReleaseMonitor(settings.directory)
        from .workbench_registry import WorkbenchRegistry
        self.workbench_registry = WorkbenchRegistry(self)
        self.workflows = Workflows(self)
        from .rpc_router import RpcRouter
        from .rpc_routes import register_core_routes
        from .modules import iter_modules
        self.rpc_router = RpcRouter()
        register_core_routes(self.rpc_router)
        self.module_state = {}
        self.jobs = Jobs(self)
        for module in iter_modules():
            if module.register_backend is not None:
                module.register_backend(self)
        self.jobs.register_operations(self.rpc_router.job_operations())
        from .python_execution import PythonExecutions
        self.python_executions = PythonExecutions(self)
        self.started = time.time()
        self.stop_event = asyncio.Event()

    @property
    def board_lab(self):
        instance = self.module_state.get('board_lab')
        if instance is None:
            from .board_lab.rpc import _get_board_lab
            instance = _get_board_lab(self)
        return instance

    @board_lab.setter
    def board_lab(self, value):
        if value is None:
            self.module_state.pop('board_lab', None)
        else:
            self.module_state['board_lab'] = value

    @property
    def routing_experiments(self):
        instance = self.module_state.get('routing_experiments')
        if instance is None:
            from .board_lab.rpc import _get_routing_experiments
            instance = _get_routing_experiments(self)
        return instance

    @routing_experiments.setter
    def routing_experiments(self, value):
        if value is None:
            self.module_state.pop('routing_experiments', None)
        else:
            self.module_state['routing_experiments'] = value

    def feature_enabled(self, key: str) -> bool:
        from .features import is_enabled
        return is_enabled(self.settings.directory, key)

    def operation_enabled(self, operation: str) -> bool:
        from .features import feature_for_rpc
        feature_key = self.rpc_router.feature_of(operation)
        if feature_key is not None:
            return self.feature_enabled(feature_key)
        spec = feature_for_rpc(operation)
        return True if spec is None else self.feature_enabled(spec.key)

    def _assert_operation_enabled(self, operation: str, p: dict):
        from .features import (
            FEATURES, disabled_error, feature_for_capture_target, feature_for_navigate_params,
            feature_for_proposal_kind, feature_for_rpc,
        )
        route_feature = self.rpc_router.feature_of(operation)
        spec = FEATURES.get(route_feature) if route_feature else feature_for_rpc(operation)
        if spec is None and operation == 'job.submit':
            target_op = str(p.get('operation') or '')
            target_feature = self.rpc_router.feature_of(target_op)
            spec = FEATURES.get(target_feature) if target_feature else feature_for_rpc(target_op)
        elif spec is None and operation == 'workbench.navigate':
            spec = feature_for_navigate_params(p)
        elif spec is None and operation == 'workbench.capture':
            spec = feature_for_capture_target(str(p.get('target') or 'window'))
        elif spec is None and operation == 'workbench.propose':
            spec = feature_for_proposal_kind(str(p.get('kind') or 'review'))
        elif spec is None and operation == 'workbench.proposal_decide' and p.get('proposal_id'):
            existing = self.store.workbench_proposal(str(p['proposal_id']))
            if existing is not None:
                spec = feature_for_proposal_kind(existing.get('kind'))
        if spec is not None and not self.feature_enabled(spec.key):
            raise ValueError(disabled_error(spec))

    def _teardown_feature(self, key: str):
        from .modules import module_by_key
        module = module_by_key(key)
        if module is not None and module.teardown_backend is not None:
            module.teardown_backend(self)

    async def call(self, session: str, action: str, parameters: dict, timeout=40):
        with self.telemetry.span('host', action, session=session, api_path=parameters.get('path')):
            return await self._call_host(session, action, parameters, timeout)

    async def _call_host(self, session: str, action: str, parameters: dict, timeout=40, *, recovery_request_id=None):
        peer = self.extensions.get(session)
        if not peer or peer.get('retiring'):
            raise ValueError('官方 CLI 会话不可用，请使用 eda_sessions 刷新窗口。')
        timing = self.telemetry.current.get()
        async with self.telemetry.acquire(self.locks.setdefault(session, asyncio.Lock()), 'host_queue', action):
            if self.extensions.get(session) is not peer or peer.get('retiring'):
                raise ValueError('EDA session changed while waiting for the host; refresh the workspace')
            from .native_scope import scoped_request
            parameters, journal = scoped_request(self, session, action, parameters)
            from .check_recovery import recovery_call_allowed
            from .navigation_recovery import read_allowed as navigation_read_allowed
            recovery_read = recovery_request_id and (
                recovery_call_allowed(self, session, action, parameters, recovery_request_id)
                or navigation_read_allowed(self, session, action, parameters, recovery_request_id))
            if recovery_request_id and not recovery_read:
                raise ValueError('Unapproved recovery call')
            if session in self.unsettled_writes and not recovery_read:
                raise RuntimeError(f'Host write still unresolved: {self.unsettled_writes[session]}. '
                                   'No further requests queued; wait for its result or restart EDA and inspect the document.')
            path = parameters.get('path', '')
            if action == 'api.call' and path in {'sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'}:
                try:
                    capable = version(peer.get('version')) >= (0, 1, 125)
                except (TypeError, ValueError):
                    capable = False
                if not capable:
                    raise ValueError('Native schematic netlist side effects require EDA runtime 0.1.125 or newer; no native call was dispatched')
            is_write = action in ('selection.set', 'pin.no_connect', 'netport.geometry', 'network_marker.rotation', 'documents.activate', 'documents.close',
                                  'schematic.component.replace', 'schematic.component.replace_tails',
                                  'schematic.component.replace_stage', 'pcb.local_npth.apply') or action == 'api.call' and not path.split('.')[-1].startswith(('get', 'is', 'search'))
            is_write = is_write or action == 'api.call' and path in {
                'sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'}
            is_write = is_write or action == 'library.operation' and parameters.get('mode') not in {'get','source','search','inspect','render','export','libraries','current','merge_snapshot'}
            # UI commands still need write permission and scheduling. Losing their
            # reply does not leave a possible document mutation in the journal.
            ui_only = is_write and journal is None and selection_only(action, path)
            document_write = is_write and not ui_only
            if is_write:
                if peer.get('document_read_only'):
                    raise ValueError('当前文档仅可复核，原生焦点查询或旧请求尚未恢复，未派发编辑。')
                delay = self.host_settle_until.get(session, 0) - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
            key = uuid4().hex
            if timing and timing['stage'] == 'host':
                timing['native_request_id'] = key
            self.pending[key] = session
            context = self.coordinator.current() or {}
            drc_job_id = None
            if action == 'api.call' and path == PCB_DRC_PATH and (context.get('operation') == 'pcb.drc' or journal):
                drc_job_id = context.get('job_id')
            snapshot_job_id = (context.get('job_id') if action == 'api.call' and path == NATIVE_NETLIST
                               and context.get('operation') == SEMANTIC_SNAPSHOT else None)
            try:
                if snapshot_job_id:
                    self.jobs.checkpoint(snapshot_job_id, stage='native_netlist', native_request_id=key)
                if version(peer.get('version') or '0.0.0') >= (0, 2, 1):
                    correlation = journal(key, path) if journal and is_write else {}
                    self.host_receipts.dispatched(key, {
                        **correlation,
                        'request_id': key, 'session': session, 'instance_id': peer.get('instance_id', session),
                        'action': action, 'path': path, 'runtime_version': peer.get('version'),
                        'project_id': parameters.get('project_id') or context.get('project_id') or (peer.get('document') or {}).get('project_id'),
                        'document_id': parameters.get('document_id'), 'write_uncertain': document_write,
                        **({'effect': 'selection_only'} if ui_only else {}),
                        'owner': context.get('client'), 'time': time.time(),
                        **({'drc_job_id': drc_job_id} if drc_job_id else {}),
                        **({'snapshot_job_id': snapshot_job_id} if snapshot_job_id else {})})
                started = time.monotonic()
                try:
                    self.progress[key] = {'stage': 'cli_invoke'}
                    request = {'type': 'execute', 'id': key, 'action': action, 'parameters': parameters}
                    return await self.cli_host.call(session, peer, request, timeout, context.get('project_id'))
                except (TimeoutError, ConnectionError, ConnectionClosed, asyncio.CancelledError) as error:
                    if (self.host_receipts.get(key) or {}).get('dispatched') is False:
                        raise
                    if isinstance(error, TimeoutError):
                        record(self.settings.directory, 'backend', 'transport', error, operation='execute',
                               duration_ms=(time.monotonic() - started) * 1000, connected=True,
                               runtime=peer.get('eda_version'))
                    elif isinstance(error, ConnectionClosed):
                        # The socket's finally block owns this disconnection.
                        error._exiaor_incident = True
                    stage = self.progress.get(key, {}).get('stage', 'cli_invoke')
                    diagnostic = {'request_id': key, 'action': action, 'path': path, 'stage': stage,
                                  'session': session, 'instance_id': peer.get('instance_id', session),
                                  'runtime_version': peer.get('version'),
                                  'project_id': parameters.get('project_id') or context.get('project_id') or (peer.get('document') or {}).get('project_id'),
                                  'document_id': parameters.get('document_id'), 'write_uncertain': document_write,
                                  'owner': context.get('client'), 'time': time.time(),
                                  'failure_type': type(error).__name__, 'wait_timeout_seconds': timeout,
                                  'reason': ('写入结果未确认：超时或连接中断，请核对图纸后继续' if is_write
                                             else '只读请求超时或连接中断。')}
                    if ui_only:
                        diagnostic.update(effect='selection_only', request_replayed=False,
                                          reason='选中或缩放结果未确认。未重试，未写入图纸。')
                    if timing:
                        diagnostic['trace_id'] = timing['trace_id']
                        if timing.get('request_id'):
                            diagnostic['control_request_id'] = timing['request_id']
                    if path == 'sch_PrimitiveComponent.create':
                        diagnostic['component'] = (parameters.get('args') or [None])[0]
                    receipt = (self.host_receipts.get(key) or {}).get('receipt')
                    if receipt:
                        diagnostic['received_result'] = receipt
                        diagnostic['write_uncertain'] = False
                    elif path == 'sch_PrimitiveComponent.create' and stage == 'calling_api' and isinstance(error, TimeoutError):
                        diagnostic['native_prompt'] = 'unobserved'
                        diagnostic['operator_hint'] = ('Check the EDA window for a pending placement confirmation and verify '
                                                       'the target schematic before resolving the original write.')
                    if document_write and not receipt:
                        if session in self.extensions:
                            self.unsettled_writes[session] = diagnostic
                        self.store.host_block(key, diagnostic)
                    diagnostic_id = self.store.save('host-timeout', diagnostic)
                    if timing and timing['stage'] == 'host':
                        timing.update(native_stage=stage, diagnostic_id=diagnostic_id)
                    self.store.log('eda.timeout', **diagnostic, diagnostic_id=diagnostic_id)
                    if isinstance(error, asyncio.CancelledError):
                        raise
                    message = (f'EDA {path or action} did not confirm its result (stage: {stage}); '
                               f'diagnostic: {diagnostic_id}. Native request {key}. The request was not retried.')
                    if diagnostic.get('operator_hint'):
                        message += ' ' + diagnostic['operator_hint']
                    if drc_job_id or snapshot_job_id:
                        raise NativeResultUnconfirmed(message, key) from error
                    raise TimeoutError(message) from error
            finally:
                # V3 netlist export can reply while the editor still rejects modifications.
                # Bounded settling is followed by workflow read-back, never a write replay.
                if path.endswith('_ManufactureData.getNetlistFile') and session in self.extensions:
                    self.host_settle_until[session] = time.monotonic() + 1.0
                self.pending.pop(key, None)
                self.progress.pop(key, None)

    async def dispatch(self, operation: str, p: dict):
        if self.authorized and not self.authorized() and operation not in ('status', 'stop'):
            raise PermissionError('授权已撤回，停止接受新请求。')
        if operation.startswith(('pcb.', 'schematic.', 'board.', 'library.', 'api.', 'document.', 'sch.')):
            self.observe_usage(self.settings.directory, 'backend', activity='use')
        with self.telemetry.span('operation', operation, job_id=p.get('_job_id'), session=p.get('session'),
                                 project_id=p.get('project_id'), document_id=p.get('document_id')):
            return await self._dispatch_scoped(operation, p)

    async def _dispatch_scoped(self, operation: str, p: dict):
        if self.stopping and operation not in ('status', 'dashboard.state', 'stop'):
            raise RuntimeError('后台正在停止，未接收新任务。')
        self._assert_operation_enabled(operation, p)
        if operation in ('status', 'dashboard.state', 'update.status', 'workspace.discover') or (
                p.get('session') and p['session'] not in self.extensions):
            force = operation in ('status', 'update.status') and p.get('refresh_cli') is True
            await self.cli_host.refresh(force=force)
        p = self.rpc_router.prepare_params(self, operation, p)
        session = p.get('session')
        counted = session is not None and not self.rpc_router.is_local(operation)
        bounded_op = self.rpc_router.bounded_plan_operation(operation, p)
        if bounded_op and not p.get('_job_id'):
            return await self.jobs.bounded_plan(bounded_op, p)
        if counted:
            peer = self.extensions.get(session)
            if peer and peer.get('retiring'):
                raise ValueError('EDA 会话已由同一窗口的新连接接管，请刷新工程。')
            if peer and peer.get('updating'):
                raise ValueError('EDA runtime is updating; wait for reconnection and read sessions again')
            self.active_operations[session] = self.active_operations.get(session, 0) + 1
        try:
            if not counted:
                return await self._dispatch(operation, p)
            if session not in self.extensions:
                raise ValueError('EDA session is no longer connected; refresh the workspace')
            project = (p.get('project_id') if self.rpc_router.uses_explicit_project(operation, p)
                       else self.target_project(session, p))
            project_scope = self.rpc_router.is_project_scope(operation, p)
            lock_document = None if project_scope else p.get('document_id')
            async with self.telemetry.acquire(self.coordinator.operation(session, project, lock_document, p.get('_client'), operation,
                                                  job_id=p.get('_job_id'), wait_timeout=None if p.get('_job_id') else 8,
                                                  host_id=self.extensions[session].get('instance_id', session)), 'queue', operation):
                self.assert_no_host_block(session, project, lock_document, operation)
                if p.get('_job_id'):
                    self.jobs.checkpoint(p['_job_id'])
                    self.jobs.update(p['_job_id'], state='running')
                if p.get('document_id') and not self.rpc_router.skip_auto_activate(operation, p):
                    with self.telemetry.span('activate', operation):
                        await self.activate_target(session, project, p['document_id'])
                if self.rpc_router.requires_schematic(operation, p):
                    await self.require_schematic(p)
                with self.telemetry.span('workflow', operation):
                    return await self._dispatch(operation, p)
        finally:
            if counted:
                self.active_operations[session] -= 1
                if not self.active_operations[session]:
                    del self.active_operations[session]

    def target_project(self, session, p):
        if p.get('library_uuid'):
            return 'library:' + p['library_uuid']
        project = p.get('project_id')
        if project:
            return project
        document = p.get('document_id')
        matches = {row['project_id'] for row in dashboard.document_rows(self)
                   if row['session_id'] == session and row['id'] == document and row.get('project_id')}
        if len(matches) == 1:
            return matches.pop()
        return (self.extensions.get(session, {}).get('document') or {}).get('project_id')

    def schematic_drc_parameters(self, p):
        session, document, project = p.get('session'), p.get('document_id'), p.get('project_id')
        if not all(isinstance(value, str) and value for value in (session, document)):
            raise ValueError('Schematic DRC requires session and document_id')
        if project is not None and not isinstance(project, str):
            raise ValueError('Schematic DRC project_id must be a string')
        if project:
            return p
        matches = {
            row['project_id'] for row in dashboard.document_rows(self)
            if row['session_id'] == session and row['id'] == document and row.get('project_id')
        }
        if len(matches) != 1:
            raise ValueError('Schematic DRC requires project_id when the requested document is unknown or ambiguous')
        return {**p, 'project_id': matches.pop()}

    async def require_schematic(self, p):
        if not p.get('document_id'):
            raise ValueError('Schematic operation requires an explicit schematic page document_id')
        target = {**p, 'project_id': p.get('project_id') or self.target_project(p['session'], p)}
        document = await self.workflows.check_target(target)
        if document.get('documentType') != 1:
            raise ValueError('Schematic operation requires a schematic page, not a PCB or library document')
        return document

    def assert_no_host_block(self, session, project, document, operation):
        if self.rpc_router.allows_host_block(operation):
            return
        instance = self.extensions.get(session, {}).get('instance_id', session)
        for block in self.store.host_blocks():
            if ((project and block.get('project_id') == project)
                    or (document and block.get('document_id') == document)
                    or block.get('instance_id') == instance
                    or not block.get('project_id') and not block.get('document_id')):
                raise CoordinationBusy('该工程有结果未确认的操作；请先在工作台核对阻塞详情，不能自动重试', {'block': block})

    async def activate_target(self, session, project, document, *, explicit=False, tab_id=None):
        peer = self.extensions.get(session)
        if not peer:
            raise ValueError('EDA session disconnected; refresh the workspace')
        current = peer.get('document') or {}
        if (tab_id is None and not explicit and not peer.get('force_activation') and current.get('id') == document
                and (not project or current.get('project_id') == project)):
            if version(peer.get('version') or '0.0.0') >= (0, 2, 1):
                result = await self.call(session, 'documents.ready', {'project_id': project, 'document_id': document})
                current = result['current']
                peer['document'] = current
            return current
        if not project or not document:
            raise ValueError('Select an explicit project and document')
        if version(peer.get('version', '0.0.0')) < (0, 1, 14):
            raise ValueError('Multi-document routing requires EDA runtime 0.1.14; wait for automatic update')
        if tab_id is not None:
            # UUID navigation can open a page or even cold-open its project.
            # Close workflows may only activate the exact already-open tab.
            async def native_current():
                info=await self.call(session,'api.call',{
                    'project_id':project,'document_id':'','path':'dmt_SelectControl.getCurrentDocumentInfo','args':[]})
                return ({'id':info.get('uuid'),'project_id':info.get('parentProjectUuid'),
                         'tab_id':info.get('tabId'),'type':info.get('documentType')} if isinstance(info,dict) else {})

            def matches_target(current):
                return (current.get('id')==document and current.get('project_id')==project
                        and current.get('tab_id')==tab_id)

            # A cached tab can change independently of this service.
            current=await native_current()
            if not matches_target(current):
                accepted=await self.call(session,'api.call',{
                    'project_id':project,'document_id':'','path':'dmt_EditorControl.activateDocument','args':[tab_id]})
                if accepted is not True:
                    raise ValueError('EDA did not activate the opened target tab; no open was attempted')
                async with asyncio.timeout(8):
                    for attempt in range(12):
                        current=await native_current()
                        if matches_target(current):break
                        if attempt<11:await asyncio.sleep(.1)
        else:
            target = {'project_id': project, 'document_id': document}
            already_active = False
            if peer.get('delivery_protocol') == 1:
                # Probe the native active tab before dispatching a journaled navigation.
                try:
                    info = await self.call(session, 'api.call', {'project_id': project, 'document_id': '',
                        'path': 'dmt_SelectControl.getCurrentDocumentInfo', 'args': []}, timeout=8)
                except TimeoutError as error:
                    raise TimeoutError(f'原 EDA 窗口未响应只读查询，尚未发送切换图纸请求。{error}') from error
                already_active = (isinstance(info, dict) and info.get('uuid') == document
                                  and info.get('parentProjectUuid') == project)
            result = await self.call(session, 'documents.ready' if already_active else 'documents.activate', target)
            current = result.get('current', result) if isinstance(result, dict) else {}
        if tab_id is not None and version(peer.get('version') or '0.0.0') >= (0, 2, 1):
            result = await self.call(session, 'documents.ready', {'project_id': project, 'document_id': document, 'tab_id': tab_id})
            current = result['current']
        if (current.get('id') != document or current.get('project_id') != project
                or tab_id is not None and current.get('tab_id')!=tab_id):
            raise ValueError('EDA did not confirm the requested project/document')
        peer['document'] = current
        peer.pop('force_activation', None)
        return current

    async def _dispatch(self, operation: str, p: dict):
        if operation in self.rpc_router:
            return await self.rpc_router.invoke(self, operation, p)
        raise ValueError(f'Unknown operation: {operation}')

    async def control_reply(self, socket, message, client):
        from .responses import pack, DEFAULT_BUDGET
        from .log_records import QUIET_POLL_OPERATIONS, message as safe_message, outcome, exception_info
        key, operation = message.get('id'), message.get('operation')
        started = time.monotonic()
        parameters = {}
        supplied = message.get('telemetry')
        context = {}
        if (isinstance(supplied,dict) and all(isinstance(supplied.get(k),str) and re.fullmatch('[a-f0-9]{32}',supplied[k])
                                           for k in ('trace_id','parent_id','tool_call_id'))
                and isinstance(supplied.get('tool_name'),str) and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',supplied['tool_name'])):
            context={k:supplied[k] for k in ('trace_id','parent_id','tool_call_id','tool_name')}
        with self.telemetry.span('request', operation, request_id=key,client_id=client['id'],client_name=client['name'],**context) as timing:
            try:
                budget = message.get('response_budget_bytes')
                if budget is not None and (type(budget) is not int or not 4096 <= budget <= DEFAULT_BUDGET):
                    raise ValueError('response_budget_bytes must be 4096..49152')
                parameters = validate_public_parameters(message.get('parameters', {}))
                if isinstance(parameters.get('session'), str) and parameters['session'] in self.extensions and operation not in ('dashboard.state', 'status'):
                    from .incident_diagnostics import reproduction_context
                    sid = parameters['session']
                    peer = self.extensions[sid]
                    timing['reproduction'] = reproduction_context(
                        {'document': peer.get('document'), 'unsettled_write': sid in self.unsettled_writes},
                        parameters, connections=len(self.extensions))
                self.clients[client['id']] = {**client, 'last_seen': time.time(), 'last_operation': operation}
                result = await self.dispatch(operation, {**parameters, '_client': client})
                hints=outcome(result)
                if 'state' in hints: hints.setdefault('result_state',hints.pop('state'))
                timing.update(hints)
                for field in ('session','project_id','document_id','job_id'):
                    if isinstance(parameters.get(field),str):timing[field]=parameters[field][:160]
                if isinstance(result, dict) and result.get('job_id'):
                    timing['job_id'] = str(result['job_id'])[:160]
                if budget is not None:
                    with self.telemetry.span('response_pack', operation):
                        result = pack(self.store, result, budget,metrics=timing)
                response = {'id': key, 'ok': True, 'result': result}
                if operation not in QUIET_POLL_OPERATIONS:
                    self.store.log('request.completed', request_id=key, operation=operation,trace_id=timing['trace_id'],
                                   tool_name=timing.get('tool_name'),client_id=client['id'],client_name=client['name'],job_id=timing.get('job_id'))
            except Exception as error:
                backend_failure(self, operation, error, started, parameters.get('session'))
                from .incident_diagnostics import failure_location
                timing.update(state='failed', error_type=type(error).__name__, failure_location=failure_location(error))
                timing.update(exception_info(error,self.store.redactions))
                response = {'id': key, 'ok': False, 'error': {'code': type(error).__name__, 'message': str(error), 'trace_id': timing['trace_id']}}
                if isinstance(error, CoordinationBusy):
                    response['error']['details'] = error.details
                self.store.log('request.failed', request_id=key, operation=operation, error=str(error)[:300],
                               trace_id=timing['trace_id'],tool_name=timing.get('tool_name'),client_id=client['id'],client_name=client['name'])
            with self.telemetry.span('encode', operation):
                raw = json.dumps(response, ensure_ascii=False,separators=(',',':'))
            timing['response_bytes'] = len(raw.encode('utf-8'))
            with self.telemetry.span('send',operation): await socket.send(raw)

    async def connection(self, socket):
        try:
            path = socket.request.path.split('?')[0]
            if path not in ('/control', '/workbench'):
                await socket.close(1008, 'Only official CLI editor sessions are supported')
                return
            # A profile token can be replaced while this long-lived service is
            # running. The local file is authoritative; never learn it from a peer.
            try:
                current_token = read_token(self.settings.directory)
                if current_token != self.settings.token and re.fullmatch(r'[A-Za-z0-9_-]{43,128}', current_token):
                    self.settings = replace(self.settings, token=current_token)
                    self.store.redactions=(current_token,)
                    self.store.log('connection.credentials_reloaded')
            except (OSError, ValueError):
                pass
            if self.authorized and not self.authorized():
                await socket.close(1008, 'Authorization required')
                return
            hello = json.loads(await asyncio.wait_for(socket.recv(), 5))
            if hello.get('protocol') != 1 or not secrets.compare_digest(str(hello.get('token', '')), self.settings.token):
                await socket.close(1008, 'Credential or protocol mismatch')
                return
            if self.authorized and not self.authorized():
                await socket.close(1008, 'Authorization withdrawn')
                return
            await socket.send(json.dumps({'type': 'welcome', 'protocol': 1, 'authorized': True, 'version': __version__,
                                          'service_id': self.instance_id,
                                          'features': {'bounded_responses': True, 'editor_transport': 'official-cli',
                                                       'result_ack': 1, 'native_readiness': True, 'workbench': 1}}))
            if path == '/workbench':
                await self.workbench_registry.connection(socket, hello)
                return
            client = normalize_client(hello.get('client'), fallback_id='legacy-' + uuid4().hex)
            self.clients[client['id']] = {**client, 'last_seen': time.time()}
            if len(self.clients) > 100:
                oldest = min(self.clients, key=lambda key: self.clients[key]['last_seen'])
                self.clients.pop(oldest)
            async for raw in socket:
                await self.control_reply(socket, json.loads(raw), client)
        except (ConnectionClosed, TimeoutError, ValueError):
            pass

    async def run(self, listener=None):
        from .usage_reporting import identity
        from .rpc_routes_core import _stop
        grant = identity(self.settings.directory)
        if not grant:
            raise PermissionError('未授权，后台未启动。')
        self.authorized = lambda: identity(self.settings.directory) == grant
        server = serve(self.connection, sock=listener, max_size=32*1024*1024, ping_interval=20) if listener is not None else \
                 serve(self.connection, '127.0.0.1', self.settings.port, max_size=32*1024*1024, ping_interval=20)
        async with server:
            self.observe_usage(self.settings.directory, 'backend')
            self.github.schedule()
            try:
                while not self.stop_event.is_set():
                    try:
                        await asyncio.wait_for(self.stop_event.wait(), timeout=1)
                    except asyncio.TimeoutError:
                        if not self.authorized():
                            try:
                                _stop(self, {})
                            except ValueError:
                                continue  # Finish outstanding work before closing the local sockets.
            finally:
                tasks = [*self.drc_receipt_tasks.values(), *self.recovery_tasks.values()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await self.cli_host.close()
                await self.workbench_registry.close()
                await self.python_executions.close()
