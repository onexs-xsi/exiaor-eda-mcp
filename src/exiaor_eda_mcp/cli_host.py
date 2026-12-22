"""Authenticated backend to the local signed JLCEDA client, without EDA Link."""
import asyncio
import base64
from contextlib import suppress
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from uuid import uuid4

from . import __version__, jlc_cli
from .jlc_stdio import PrivateClient, _object, _require

_CURRENT = jlc_cli._DOCUMENT_PROBE + """
let doc, proof = false;
try { doc = await readDocumentIdentity(eda, true, inv => { proof = inv.partial ? 'active_page' : true; }); }
catch { return {document:null, unconfirmed:true}; }
const prior = globalThis.__exiaor_cli_session_v1;
const busyId = prior?.busy && prior.recent instanceof Set ? [...prior.recent].at(-1) : null;
return {proof, busyId, document:doc ? {id:doc.uuid,tab_id:doc.tabId,type:doc.documentType,
                        project_id:doc.parentProjectUuid??null} : null};
"""


@lru_cache(maxsize=1)
def adapter_source():
    """Only run the project-owned host adapter. Never accept code or paths from RPC."""
    if getattr(sys, 'frozen', False):
        directory = Path(__file__).parent / 'data'
        body = (directory / 'cli-host.js').read_bytes()
        manifest = json.loads((directory / 'build-info.json').read_bytes())
        if manifest.get('version') != __version__ or hashlib.sha256(body).hexdigest() != manifest.get('cli_host_sha256'):
            raise ValueError('CLI adapter version or digest mismatch.')
    else:
        root = Path(__file__).resolve().parents[2] / 'extension'
        node = shutil.which('node')
        if not node or not (root / 'node_modules/esbuild/package.json').is_file():
            raise ValueError('Missing CLI adapter build dependencies. Run npm ci --prefix extension.')
        result = subprocess.run([node, str(root / 'build-cli.mjs')], cwd=root,
                                shell=False, env=jlc_cli._environment(), timeout=25,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise ValueError('Official CLI adapter build failed.')
        body = result.stdout
    if not 0 < len(body) < 1024 * 1024 or not body.rstrip().endswith(b'return await ExiaorHost.run(__CLI__.args);'):
        raise ValueError('Invalid official CLI adapter.')
    return body.decode('utf-8')


def _document(doc):
    if doc is None:
        return None
    _require(isinstance(doc, dict) and type(doc.get('type')) is int
             and isinstance(doc.get('id'), str) and bool(doc['id'])
             and (doc.get('tab_id') is None or isinstance(doc['tab_id'], str))
             and (doc.get('project_id') is None or isinstance(doc['project_id'], str)))
    return {k: doc.get(k) for k in ('id', 'type', 'tab_id', 'project_id')}


def _request_frame(args):
    # Keep the original UTF-8 size limit. Only ASCII crosses the bridge.
    text = json.dumps(args, ensure_ascii=False, allow_nan=False)
    if len(text.encode('utf-8')) > 24 * 1024 * 1024:
        raise ValueError('CLI 请求超过 24 MiB，未派发。')
    if not text.isascii():
        text = json.dumps(args, ensure_ascii=True, allow_nan=False)
    return {'json': text, 'sha256': hashlib.sha256(text.encode('ascii')).hexdigest()}


def _decode_reply(frame):
    _require(isinstance(frame, dict) and set(frame) == {'base64', 'sha256'}
             and isinstance(frame['base64'], str))
    raw = base64.b64decode(frame['base64'], validate=True)
    _require(hashlib.sha256(raw).hexdigest() == frame['sha256'])
    return _object(raw.decode('utf-8'))


class EditorClient(PrivateClient):
    commands = {'session.list': set(), 'invoke': {'session', 'code', 'args', 'timeout'}}
    reply_limit = 48 * 1024 * 1024

    def _call(self, name, fields):
        _require(name in self.commands)
        value = self._tool('lceda-pro.call', {'path': name, 'input': fields})
        _require(value.get('ok') is True and value.get('path') == name and 'data' in value)
        return value['data']

    def windows(self):
        rows = self._call('session.list', {})
        if getattr(self, '_private_window', None) is not None:
            return self._private_window.select(rows)
        _require(isinstance(rows, list))
        found, seen = {}, set()
        for row in rows:
            _require(isinstance(row, dict))
            sid = row.get('sessionId')
            if type(sid) is int and sid > 0:
                sid = str(sid)
            sid = jlc_cli._id(sid)
            _require(sid not in seen)
            seen.add(sid)
            if jlc_cli.user_window(row):
                _require(type(row.get('renderId')) is int)
                found[sid] = row['renderId']
        return found

    def observe(self, session):
        value = self._call('invoke', dict(session=session, code=_CURRENT, args={}, timeout=5000))
        _require(isinstance(value, dict) and 'document' in value)
        if value.get('unconfirmed') is True:
            raise jlc_cli.JlcCliError('当前窗口存在，无法可靠确认焦点文档。', 'document_unconfirmed')
        proof = value.get('proof')
        _require(proof is None or type(proof) is bool or proof == 'active_page')
        return _document(value['document']), value.get('busyId'), proof

    def current(self, session):
        return self.observe(session)[0]

    def active_index(self, sid, render, project, document):
        """Resolve only a folder index reported by the exact live CLI window."""
        from .eprj3 import resolve_project_file

        if self.windows().get(sid) != render:
            raise ValueError('The original CLI window is unavailable')
        current = self.current(sid)
        if current != dict(id=document, project_id=project, type=1, tab_id=f'{document}@{project}'):
            raise ValueError('The active CLI schematic changed')
        rows = self._call('session.list', {})
        _require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows))
        if getattr(self, '_private_window', None) is not None:
            self._private_window.select(rows)
        matches = [r for r in rows if str(r.get('sessionId')) == sid]
        if (len(matches) != 1 or matches[0].get('status') != 'alive'
                or matches[0].get('renderId') != render
                or (getattr(self, '_private_window', None) is None and not jlc_cli.user_window(matches[0]))):
            raise ValueError('The CLI window changed during project lookup')
        path = matches[0].get('path')
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError('A local CLI folder project is required for embedded devices')
        return resolve_project_file(path)

    def execute(self, sid, render, scope, request, project, tab, timeout, guard, stalled_read=None):
        # Re-list for every dispatch. An ID alone must never authorize a reused window.
        if self.windows().get(sid) != render:
            raise ValueError('CLI 窗口已关闭或更换，请重新查询会话。')
        args = dict(request=request, project=project, tab=tab, scope=scope, version=__version__)
        if stalled_read:
            args['stalledRead'] = stalled_read
        frame = _request_frame(args)
        code = adapter_source()
        self._check()
        ms = int(min(timeout, self.deadline - time.monotonic()) * 1000) - 250
        if ms <= 0:
            raise ValueError('CLI 调用准备超时，未派发。')
        guard()
        try:
            reply = _decode_reply(self._call('invoke', dict(session=sid, code=code, args=frame, timeout=ms)))
            _require(isinstance(reply, dict) and reply.get('id') == request['id']
                     and reply.get('scope') == scope and reply.get('action') == request['action']
                     and type(reply.get('ok')) is bool and 'document' in reply
                     and ('result' in reply if reply['ok'] else isinstance(reply.get('error'), str)))
            reply['document'] = _document(reply['document'])
        except Exception as exc:
            # The host may still be executing. Never try another window or resend.
            raise ConnectionError('CLI 未能确认原生回执。') from exc
        return reply


def _observe_focus(peer, document):
    # A return to the same tab after an observed departure requires fresh approval.
    def identity(doc):
        return tuple((doc or {}).get(k) for k in ('project_id', 'id', 'tab_id', 'type'))
    if 'focus_id' not in peer or identity(peer.get('document')) != identity(document):
        peer['focus_id'] = uuid4().hex


class CliHost:
    """A service-owned stdio process. All pipe activity runs on serialized workers."""

    def __init__(self, service, *, private_window=None):
        self.service = service
        self._private_window = private_window
        self._lock = threading.Lock()
        self._refresh_lock = asyncio.Lock()
        self._stop = threading.Event()
        self._client = None
        self.adapter_sha256 = None
        self._last = 0
        self._stalled_reads = {}
        self._offline = os.environ.get('EXIAOR_CLI_OFFLINE') == '1'
        self.health = {'state': 'idle', 'transport': 'official-cli'}

    def _reset(self):
        client, self._client = self._client, None
        if client:
            with suppress(Exception):
                client._close(abort=True)

    def _run(self, until, fn):
        with self._lock:
            if self._stop.is_set() or time.monotonic() >= until:
                raise TimeoutError('CLI queue expired')
            try:
                if self._client is None:
                    self._client = EditorClient(until, self._stop).__enter__()
                    if self._private_window is not None:
                        self._client._private_window = self._private_window
                client = self._client
                client.deadline = until
                client.rpc_timeout = max(1, until - time.monotonic())
                return fn(client)
            except BaseException:
                self._reset()
                raise

    def _scan(self, client):
        if self.adapter_sha256 is None:
            self.adapter_sha256 = hashlib.sha256(adapter_source().encode('utf-8')).hexdigest()
        found = {}
        unconfirmed = 0
        for sid, render in client.windows().items():
            try:
                doc, busy_id, proof = client.observe(sid)
            except jlc_cli.JlcCliError as exc:
                if exc.code in ('cancelled', 'time_limit', 'timeout', 'process_exit'):
                    raise
                unconfirmed += 1
                continue
            found[sid] = (render, doc, busy_id, proof)
        return client.version, found, unconfirmed

    async def refresh(self, *, force=False):
        async with self._refresh_lock:
            svc = self.service
            if self._stop.is_set() or (svc.authorized and not svc.authorized()):
                return
            if self._offline:
                self.health = dict(transport='official-cli', state='offline')
                return
            if not force and time.monotonic() - self._last < 3:
                return
            try:
                version, windows, unconfirmed = await asyncio.to_thread(self._run, time.monotonic() + 15, self._scan)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                self.health = dict(transport='official-cli', state='unavailable',
                                   reason=getattr(exc, 'code', 'client_error'))
                windows = {}
            else:
                self.health = dict(transport='official-cli', state='ready' if windows else 'no_windows',
                                   version=version, visible_windows=len(windows) + unconfirmed)
                if unconfirmed:
                    self.health.update(unconfirmed_windows=unconfirmed, reason='document_unconfirmed')
                    if not windows:
                        self.health['state'] = 'unavailable'
            self._last = time.monotonic()
            if self._stop.is_set() or (svc.authorized and not svc.authorized()):
                return
            for sid, peer in list(svc.extensions.items()):
                if peer.get('transport') != 'official-cli':
                    continue
                if svc.active_operations.get(sid) or svc.locks.get(sid) and svc.locks[sid].locked():
                    windows.pop(sid, None)
                    continue
                if sid not in windows or peer['render_id'] != windows[sid][0]:
                    svc.extensions.pop(sid)
                    svc.workspaces.pop(sid, None)
                    svc.host_settle_until.pop(sid, None)
                    svc.locks.pop(sid, None)
                    # Unresolved writes stay in the durable project ledger.
                    svc.unsettled_writes.pop(sid, None)
            self._stalled_reads = {sid: key for sid, key in self._stalled_reads.items()
                                   if sid in svc.extensions and sid not in windows}
            for sid, (render, doc, busy_id, proof) in windows.items():
                peer = svc.extensions.setdefault(sid, {})
                if peer and peer.get('transport') != 'official-cli':
                    continue
                instance = hashlib.sha256(f'{sid}/{render}'.encode()).hexdigest()
                if proof:
                    self.health['verified_schematic_windows'] = self.health.get('verified_schematic_windows', 0) + 1
                partial = proof == 'active_page'
                if partial:
                    self.health['active_page_only_windows'] = self.health.get('active_page_only_windows', 0) + 1
                if partial != bool(peer.get('active_page_only')) or (partial and peer.get('document') != doc):
                    svc.workspaces.pop(sid, None)
                peer['active_page_only'] = partial
                if (self._private_window is None and isinstance(busy_id, str)
                        and svc.host_receipts.stalled_discovery(busy_id, sid, instance)):
                    self._stalled_reads[sid] = busy_id
                _observe_focus(peer, doc)
                peer['document_read_only'] = (bool(proof) or sid in self._stalled_reads
                                              or svc.host_receipts.pending_selection(busy_id, sid, instance))
                if peer['document_read_only']:
                    self.health['read_only_windows'] = self.health.get('read_only_windows', 0) + 1
                peer.update(transport='official-cli', instance_id=instance, render_id=render,
                            document=doc, name=f'EDA CLI · {sid[:8]}', last_seen=time.time(),
                            eda_version=version, version=__version__, update_status='cli',
                            pending_results=0, delivery_protocol=1, foreground_events=0,
                            native_document_heartbeat=time.time() if doc else 0)
            if windows:
                if (self._private_window is None and not unconfirmed
                        and not svc.pending and not svc.active_operations):
                    from .selection_recovery import reconcile_retired_selection
                    for block in svc.store.host_blocks():
                        reconcile_retired_selection(svc.store, block, svc.extensions)
                from .check_recovery import schedule
                schedule(svc)

    async def active_index(self, p):
        """Internal provenance check. Callers cannot supply a filesystem path."""
        svc, sid = self.service, p['session']
        peer = svc.extensions.get(sid)
        if self._offline or not peer or peer.get('transport') != 'official-cli':
            raise ValueError('Embedded devices require the original CLI window')
        render = peer['render_id']

        def lookup(client):
            if svc.authorized and not svc.authorized():
                raise ValueError('CLI access is no longer authorized')
            return client.active_index(sid, render, p['project_id'], p['document_id'])

        index = await asyncio.to_thread(self._run, time.monotonic() + 15, lookup)
        if svc.extensions.get(sid) is not peer or peer['render_id'] != render:
            raise ValueError('The original CLI window was replaced')
        return index

    async def call(self, sid, peer, request, timeout, project):
        svc = self.service
        if self._offline:
            raise ValueError('Editor access disabled for offline verification')
        if peer.get('transport') != 'official-cli':
            raise ValueError('Invalid CLI host identity')
        doc = peer.get('document') or {}
        params = request['parameters']
        project = params.get('project_id') or project or doc.get('project_id')
        tab = doc.get('tab_id') if doc.get('id') == params.get('document_id') else None
        scope = hashlib.sha256(f"{svc.instance_id}/{peer['instance_id']}".encode()).hexdigest()
        until = time.monotonic() + timeout
        dispatch_gate = threading.Lock()
        cancelled = False
        started = False

        def guard(*, dispatch=True):
            nonlocal started
            if svc.authorized and not svc.authorized():
                raise PermissionError('授权已撤回，未派发。')
            with dispatch_gate:
                if cancelled or self._stop.is_set():
                    raise ValueError('请求已取消，未派发。')
                if dispatch:
                    started = True

        stalled = self._stalled_reads.get(sid)

        def execute(client):
            # Recheck both after the queue and just before native dispatch.
            guard(dispatch=False)
            return client.execute(sid, peer['render_id'], scope, request, project, tab, timeout, guard, stalled)

        track = params.get('expected_tab_id') and (svc.host_receipts.get(request['id']) or {}).get('native_phase')
        worker = asyncio.create_task(asyncio.to_thread(self._run, until, execute)) if track else None
        try:
            call = asyncio.shield(worker) if worker else asyncio.to_thread(self._run, until, execute)
            reply = await asyncio.wait_for(call, timeout)
        except BaseException:
            # A cancelled to_thread worker may still be in preflight. Atomically
            # close the gate before recording a definite non-dispatch.
            with dispatch_gate:
                cancelled = True
                not_sent = not started
            if not_sent:
                svc.host_receipts.not_sent(request['id'])
            if worker:
                # The original invocation may finish after its caller stops waiting.
                # Never reuse its document as the current focus, or issue another invocation.
                def collect(done):
                    if done.cancelled() or done.exception() or not_sent or self._stop.is_set():
                        return
                    late = done.result()
                    doc = late.get('document') or {}
                    if (svc.extensions.get(sid) is not peer or doc.get('project_id') != project
                            or doc.get('id') != params['document_id'] or doc.get('type') != params['expected_document_type']
                            or doc.get('tab_id') != params['expected_tab_id']):
                        return
                    with suppress(Exception):
                        svc.host_receipts.accept(sid, peer, dict(
                            id=request['id'], instance_id=peer['instance_id'], receipt_id='cli-' + request['id'],
                            ok=late['ok'], result=late.get('result'), error=late.get('error')))
                worker.add_done_callback(collect)
            raise
        if svc.extensions.get(sid) is not peer:
            raise ConnectionError('CLI 会话已更换。')
        _observe_focus(peer, reply['document'])
        peer.update(document=reply['document'], last_seen=time.time(),
                    native_document_heartbeat=time.time() if reply['document'] else 0)
        msg = dict(id=request['id'], instance_id=peer['instance_id'], receipt_id='cli-' + request['id'],
                   ok=reply['ok'], result=reply.get('result'), error=reply.get('error'))
        try:
            accepted = svc.host_receipts.accept(sid, peer, msg)
        except Exception as exc:
            raise ConnectionError('CLI 操作回执无法保存。') from exc
        if not accepted:
            raise ConnectionError('CLI 操作回执身份无法确认。')
        if params.get('expected_tab_id'):
            doc = reply.get('document') or {}
            if (doc.get('tab_id') != params['expected_tab_id'] or doc.get('type') != params['expected_document_type']
                    or doc.get('project_id') != project or doc.get('id') != params.get('document_id')
                    or not msg['ok'] and any(word in str(msg.get('error')) for word in
                                             ('Pinned document changed', 'Active tab', 'Target project', 'Target document'))):
                from .native_scope import TargetChanged
                raise TargetChanged('原生调用期间用户选择的文档或标签已变化，请核对回执')
        if not msg['ok']:
            raise RuntimeError(msg['error'])
        return msg['result']

    async def close(self):
        self._stop.set()
        def close_worker():
            with self._lock:
                self._reset()
        await asyncio.to_thread(close_worker)
