"""Old wire fixtures for receipt, coordination and migration regression tests.

No production module loads this helper. Live editor tests use the production
service and simulate the official client in test_cli_host.py.
"""
import asyncio
import json
import os
import time
from uuid import uuid4

from websockets.exceptions import ConnectionClosed
from exiaor_eda_mcp import __version__
from exiaor_eda_mcp.drc_workflows import schedule_late_pcb_drc
from exiaor_eda_mcp.incident_hooks import record
from exiaor_eda_mcp.service import Service as Backend
from legacy_shell_updates import ShellUpdater
from exiaor_eda_mcp.updates import version
from legacy_feed import RuntimeFeed

NATIVE_HEARTBEAT_MAX_AGE = 180


class SocketFixture:
    health = {'state': 'simulated'}

    def __init__(self, service):
        self.service = service

    async def refresh(self, *, force=False):
        pass

    async def call(self, sid, peer, request, timeout, project):
        pending = asyncio.get_running_loop().create_future()
        self.service.pending[request['id']] = (sid, pending)
        await peer['socket'].send(json.dumps(request, ensure_ascii=False))
        return await asyncio.wait_for(pending, timeout)

    async def close(self):
        await self.service.shell_updater.close()


class Service(Backend):
    def __init__(self, settings):
        super().__init__(settings)
        self.cli_host = SocketFixture(self)
        self.runtime_feed = RuntimeFeed(profile_directory=settings.directory)
        self.shell_updater = ShellUpdater(self)
        self.sync_shell = os.getenv('EXIAOR_DEV_RUNTIME_ONLY') != '1'

    async def _dispatch(self, operation, p):
        if self.shell_updater.busy and (operation == 'stop' or not self.rpc_router.is_local(operation)):
            raise ValueError('Historical shell maintenance is active')
        if operation == 'update.status':
            keys = ('version', 'shell_version', 'eda_version', 'runtime_hash', 'instance_id',
                    'update_status', 'update_state', 'update_error', 'failed_hash')
            return {'sessions': [dict(id=k, **{key:v.get(key) for key in keys})
                                 for k,v in self.extensions.items()]}
        return await super()._dispatch(operation, p)

    async def offer_update(self, session):
        peer = self.extensions.get(session)
        if self.authorized and not self.authorized():
            return
        if peer and self.shell_updater.busy:
            peer['update_status'] = 'shell_installing'
            return
        if not peer or peer.get('updating') or peer.get('retiring') or peer.get('updater_protocol') != 1:
            return
        release = self.runtime_feed.read()
        if not release:
            return
        try:
            installed = version(peer.get('shell_version'))
            target = version(release['version'])
            required = installed < version(release['min_shell_version'])
            running = version(peer.get('version'))
            if running > target:
                peer['update_status'] = 'newer_runtime'
                return
            if running == target and peer.get('runtime_hash') != release['sha256']:
                peer['update_status'] = 'version_conflict'
                return
            peer.pop('shell_update_error', None)
            if not required and release['sha256'] in [peer.get('failed_hash'), peer.get('rejected_hash')]:
                peer['update_status'] = 'failed_release_blocked'
                return
            if required or (self.sync_shell and installed < target):
                peer['update_status'] = 'shell_upgrade_required' if required else 'shell_pending'
                self.shell_updater.feed.runtime_feed = self.runtime_feed
                shell = self.shell_updater.feed.read()
                if shell and shell['sha256'] in self.shell_updater.blocked:
                    peer['update_status'] = 'failed_shell_release_blocked'
                    return
                if shell and peer.get('instance_id') in self.shell_updater.peers:
                    try:
                        self.shell_updater.begin(session)
                        peer['update_status'] = 'shell_installing'
                    except ValueError as error:
                        peer['update_status'] = 'waiting_for_idle'
                        peer['shell_update_error'] = str(error)
                    return
                if required:
                    return
                # Keep compatible hosts useful while waiting for the native installer.
                # A new heartbeat re-evaluates the shell even after a runtime hot update.
            if peer.get('runtime_hash') == release['sha256']:
                peer['update_status'] = 'current' if running == target else 'version_conflict'
                return
        except ValueError:
            peer['update_status'] = 'invalid_runtime_metadata'
            return
        # A workflow spans many RPCs. An empty RPC queue alone does not mean it is idle.
        if self.active_operations.get(session, 0) or any(owner == session for owner, _ in self.pending.values()):
            peer['update_status'] = 'waiting_for_idle'
            return
        if self.host_settle_until.get(session, 0) > time.monotonic():
            peer['update_status'] = 'waiting_for_idle'
            return
        peer['updating'] = True  # Set before the first await so new workflows cannot enter.
        peer['offered_hash'] = release['sha256']
        peer['offer_started'] = time.monotonic()
        peer['update_status'] = 'switching'
        try:
            await peer['socket'].send(json.dumps({'type': 'runtime.update', 'release': release}, ensure_ascii=False))
            self.store.log('runtime.update_offered', session=session, version=release['version'])
        except ConnectionClosed:
            # Socket lifecycle cleanup removes the stale peer; no runtime write is replayed here.
            pass

    async def retire_idle_predecessors(self, session):
        """Close drained sockets only after a newer connection proves the same native window."""
        current = self.extensions[session]
        if current.get('delivery_protocol') != 1 or current.get('updating') or self.shell_updater.busy:
            return
        for previous in tuple(self.extensions):
            # Connection order keeps an older socket from retiring its replacement.
            if previous == session:
                break
            peer = self.extensions.get(previous)
            if not peer or peer.get('instance_id') != current['instance_id'] or peer.get('delivery_protocol') != 1:
                continue
            pending_results = peer.get('pending_results')
            lock = self.locks.get(previous)
            if (time.time() - peer['last_seen'] < NATIVE_HEARTBEAT_MAX_AGE
                    or peer.get('retiring') or peer.get('updating') or type(pending_results) is not int or pending_results
                    or (lock and lock.locked()) or self.active_operations.get(previous)
                    or previous in self.unsettled_writes or any(owner == previous for owner, _ in self.pending.values())):
                continue
            peer['retiring'] = True
            await peer['socket'].close(1000, 'Replaced by a verified connection from the same EDA window')

    async def connection(self, socket):
        path = socket.request.path.split('?')[0]
        if path not in ('/extension', '/shell-maintenance'):
            return await super().connection(socket)
        session = None
        try:
            hello = json.loads(await asyncio.wait_for(socket.recv(), 5))
            if hello.get('protocol') != 1 or hello.get('token') != self.settings.token:
                await socket.close(1008, 'Invalid fixture')
                return
            await socket.send(json.dumps({'type':'welcome', 'protocol':1, 'authorized':True, 'version':__version__,
                                          'features': {'result_ack': 1}}))
            if path == '/shell-maintenance':
                await self.shell_updater.connection(socket, hello)
                return
            if path == '/extension':
                session = uuid4().hex
                connected_at = time.monotonic()
                self.extensions[session] = {'socket': socket, 'document': hello.get('document'), 'version': hello.get('version'), 'last_seen': time.time()}
                peer = self.extensions[session]
                instance = hello.get('instance_id')
                peer['instance_id'] = instance if isinstance(instance, str) and 0 < len(instance) <= 160 else session
                for key in ['shell_version', 'eda_version', 'runtime_hash', 'updater_protocol', 'update_state', 'update_error', 'failed_hash', 'delivery_protocol', 'pending_results', 'foreground_events']:
                    peer[key] = hello.get(key)
                peer['updating'] = hello.get('update_state') == '正在切换运行版本'
                peer['update_status'] = 'checking' if hello.get('updater_protocol') == 1 else 'shell_upgrade_required'
                self.store.log('extension.connected', session=session)
                # Offer once on connection as well as on heartbeat: an old host
                # running in a throttled background tab may never emit a heartbeat.
                await self.offer_update(session)
            async for raw in socket:
                message = json.loads(raw)
                if session:
                    self.extensions[session]['last_seen'] = time.time()
                    if message.get('type') == 'heartbeat':
                        self.extensions[session]['document'] = message.get('document')
                        peer = self.extensions[session]
                        if message.get('instance_id') == peer.get('instance_id'):
                            peer['native_document_heartbeat'] = time.time()
                        else:
                            peer.pop('native_document_heartbeat', None)
                        for key in ['version', 'shell_version', 'eda_version', 'runtime_hash', 'updater_protocol', 'update_state', 'update_error', 'failed_hash', 'delivery_protocol', 'pending_results', 'foreground_events']:
                            if key in message:
                                peer[key] = message[key]
                        # Only a post-welcome heartbeat confirms the new runtime is paired and active.
                        if peer.get('updating') and not peer.get('offered_hash') and message.get('update_state') == '自动更新已启用':
                            peer['updating'] = False
                        if self.authorized and not self.authorized():
                            await socket.send(json.dumps({'type':'authorization.revoked'}))
                            if not (self.pending or self.active_operations or self.jobs.tasks or peer.get('updating')):
                                await socket.close(1008, 'Authorization withdrawn')
                            continue
                        self.observe_usage(self.settings.directory, 'backend')
                        if peer.get('update_status') == 'current' and not peer.get('updating'):
                            self.observe_usage(self.settings.directory, 'plugin', peer.get('version'))
                        ack = {'type': 'heartbeat_ack'}
                        if hello.get('release_channel') == 1:
                            self.github.schedule()
                            ack['github'] = self.github.status
                        await socket.send(json.dumps(ack))
                        if peer.get('native_document_heartbeat') and not peer.get('retiring'):
                            await self.retire_idle_predecessors(session)
                        await self.offer_update(session)
                        from exiaor_eda_mcp.check_recovery import schedule
                        schedule(self)
                    elif message.get('type') == 'runtime.update_result':
                        peer = self.extensions[session]
                        peer['updating'] = False
                        peer['update_status'] = 'waiting_for_idle' if message.get('deferred') else 'failed'
                        peer['update_error'] = str(message.get('error', ''))[:500]
                        if not message.get('deferred'):
                            if peer.get('offered_hash') != peer.get('rejected_hash'):
                                record(self.settings.directory, 'plugin', 'update', operation='sync',
                                       duration_ms=(time.monotonic() - peer['offer_started']) * 1000
                                       if 'offer_started' in peer else None,
                                       connected=True, runtime=peer.get('version'), shell=peer.get('shell_version'))
                            peer['rejected_hash'] = peer.get('offered_hash')
                        self.store.log('runtime.update_rejected', session=session, error=peer['update_error'])
                    elif message.get('type') == 'result':
                        if message.get('receipt_id') is not None:
                            ack = self.host_receipts.accept(session, self.extensions[session], message)
                            if ack is None:
                                continue
                            request = self.host_receipts.get(message['id'])
                            self.store.resolve_host_block(message['id'], {
                                'method': 'acknowledged-host-result', 'ok': message['ok'],
                                'receipt': request['receipt'], 'session': session, 'request_replayed': False})
                            for stale_session, block in list(self.unsettled_writes.items()):
                                if block['request_id'] == message['id']:
                                    self.unsettled_writes.pop(stale_session, None)
                        else:
                            ack = None
                        if type(message.get('ok')) is not bool:
                            continue
                        uncertain = self.unsettled_writes.get(session)
                        if uncertain and uncertain['request_id'] == message.get('id'):
                            self.store.save('host-late-result', {**uncertain, 'ok': message.get('ok'),
                                                               'result': message.get('result'), 'error': message.get('error')})
                            self.unsettled_writes.pop(session, None)
                            self.store.resolve_host_block(message['id'], {'method': 'late-host-result', 'ok': message.get('ok')})
                        else:
                            self.reconcile_reconnected_late_result(session, message)
                        pending = self.pending.get(message.get('id'))
                        if pending and pending[0] == session and not pending[1].done():
                            if message.get('ok'):
                                pending[1].set_result(message.get('result'))
                            else:
                                pending[1].set_exception(RuntimeError(str(message.get('error'))))
                        if ack:
                            # Storage and uncertainty reconciliation precede the
                            # ACK. Losing this frame causes only a result resend.
                            await socket.send(json.dumps(ack))
                            if request.get('drc_job_id'):
                                schedule_late_pcb_drc(self, request['drc_job_id'])
                    elif message.get('type') == 'progress':
                        key = message.get('id')
                        if key in self.pending and self.pending[key][0] == session:
                            self.progress[key] = {'stage': message.get('stage'), 'path': message.get('path')}
                            self.store.log('eda.progress', request_id=key, **self.progress[key])
        except (ConnectionClosed, TimeoutError, ValueError):
            pass
        finally:
            if session:
                peer = self.extensions.pop(session, None) or {}
                self.workspaces.pop(session, None)
                self.host_settle_until.pop(session, None)
                self.locks.pop(session, None)
                self.unsettled_writes.pop(session, None)
                interrupted = False
                for owner, future in list(self.pending.values()):
                    if owner == session and not future.done():
                        interrupted = True
                        error = ConnectionError('EDA disconnected; operation outcome must be checked before retry')
                        error._exiaor_incident = True
                        future.set_exception(error)
                if (not self.stop_event.is_set() and not peer.get('retiring')
                        and (interrupted or socket.close_code not in (None, 1000, 1001, 1008))):
                    record(self.settings.directory, 'plugin', 'transport', operation='close', code='network',
                           duration_ms=(time.monotonic() - connected_at) * 1000,
                           connected=False, runtime=peer.get('version'), shell=peer.get('shell_version'))
                self.store.log('extension.disconnected', session=session, close_code=socket.close_code, reason=socket.close_reason)

    def reconcile_reconnected_late_result(self, session, message):
        """Reconcile one known native completion from the same paired process.

        A hello alone does not establish the native target. Require a matching,
        recent heartbeat and explicit boolean completion; never dispatch a call.
        """
        request_id = message.get('id')
        if not isinstance(request_id, str) or not request_id or type(message.get('ok')) is not bool:
            return False
        peer = self.extensions.get(session, {})
        instance = peer.get('instance_id')
        heartbeat = peer.get('native_document_heartbeat', 0)
        if (not isinstance(instance, str) or not instance or not heartbeat
                or time.time() - heartbeat >= NATIVE_HEARTBEAT_MAX_AGE):
            return False
        block = next((b for b in self.store.host_blocks() if b['request_id'] == request_id), None)
        current = peer.get('document') or {}
        if (not block or block.get('session') == session
                or not isinstance(block.get('instance_id'), str) or not block['instance_id']
                or block['instance_id'] != instance
                or not isinstance(block.get('project_id'), str) or not block['project_id']
                or not isinstance(block.get('document_id'), str) or not block['document_id']
                or current.get('project_id') != block['project_id'] or current.get('id') != block['document_id']):
            return False
        if block.get('path') in {'sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'}:
            # Older runtimes emitted an ok=false read deadline while native
            # annotation/Save All was still running. V0.1.125 retains that queue.
            try:
                if (version(peer.get('version')) < (0, 1, 125)
                        or version(block.get('runtime_version')) < (0, 1, 125)):
                    return False
            except (TypeError, ValueError):
                return False
        receipt_id = self.store.save('host-reconnected-late-result', {
            **block, 'request_id': request_id, 'old_session': block.get('session'), 'session': session,
            'instance_id': instance, 'document': current, 'heartbeat_at': heartbeat,
            'ok': message['ok'], 'result': message.get('result'), 'error': message.get('error'),
            'request_replayed': False})
        self.store.resolve_host_block(request_id, {'method': 'reconnected-late-host-result',
            'receipt_id': receipt_id, 'ok': message['ok'], 'session': session, 'request_replayed': False})
        stale = self.unsettled_writes.get(block.get('session'))
        if stale and stale.get('request_id') == request_id:
            self.unsettled_writes.pop(block['session'], None)
        self.store.log('host.reconnected_late_result', request_id=request_id, receipt_id=receipt_id,
                       old_session=block.get('session'), session=session, ok=message['ok'])
        return True
