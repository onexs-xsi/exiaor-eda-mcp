"""Bidirectional workbench connection registry and human-priority collaboration gates."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from uuid import uuid4

from websockets.exceptions import ConnectionClosed

from . import WORKBENCH_TITLE


COLLAB_MODES = frozenset({'silent', 'follow', 'manual_lock'})
SENSITIVE_WORDS = ('token', 'secret', 'password', 'api_key', 'authorization')


def _sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _sanitize(item)
            for key, item in value.items()
            if not any(word in str(key).lower() for word in SENSITIVE_WORDS)
        }
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    return value


class WorkbenchRegistry:
    """Tracks connected desktop workbench windows and mediates MCP/agent collaboration."""

    def __init__(self, service):
        self.service = service
        self.workbenches: dict[str, dict] = {}
        self.pending: dict[str, tuple[str, asyncio.Future]] = {}
        self._proposal_handlers: dict[str, tuple[Any, Any]] = {}

    def register_proposal_handler(self, kinds, *, validate=None, on_decide=None) -> None:
        for kind in kinds:
            self._proposal_handlers[kind] = (validate, on_decide)

    async def connection(self, socket, hello: dict):
        wid = str(hello.get('workbench_id') or '').strip()[:128] or ('wb-' + uuid4().hex[:8])
        now_ts = time.time()
        collab_mode = str(hello.get('collab_mode') or 'silent')
        if collab_mode not in COLLAB_MODES:
            collab_mode = 'silent'
        revision = hello.get('revision') if type(hello.get('revision')) is int else 0
        ui_state = _sanitize(hello.get('ui_state')) if isinstance(hello.get('ui_state'), dict) else {}
        peer = {
            'workbench_id': wid,
            'socket': socket,
            'pid': hello.get('pid'),
            'version': str(hello.get('version') or ''),
            'window_title': str(hello.get('window_title') or WORKBENCH_TITLE)[:120],
            'connected_at': now_ts,
            'last_seen': now_ts,
            'collab_mode': collab_mode,
            'revision': revision,
            'ui_state': ui_state,
        }
        self.workbenches[wid] = peer
        self.service.store.log('workbench.connected', workbench_id=wid, version=peer['version'], pid=peer['pid'])
        try:
            pending_items = self.service.store.workbench_proposals(state='pending', limit=10)
            await socket.send(json.dumps({'type': 'proposals_sync', 'items': pending_items}, ensure_ascii=False))
            async for raw in socket:
                message = json.loads(raw)
                if not isinstance(message, dict):
                    continue
                peer['last_seen'] = time.time()
                mtype = message.get('type')
                if mtype == 'heartbeat':
                    await socket.send(json.dumps({'type': 'heartbeat_ack'}))
                elif mtype == 'ui_state':
                    state = message.get('ui_state')
                    if isinstance(state, dict):
                        peer['ui_state'] = _sanitize(state)
                    mode = message.get('collab_mode')
                    if mode in COLLAB_MODES:
                        peer['collab_mode'] = mode
                    elif isinstance(peer['ui_state'].get('collab_mode'), str) and peer['ui_state']['collab_mode'] in COLLAB_MODES:
                        peer['collab_mode'] = peer['ui_state']['collab_mode']
                    rev = message.get('revision')
                    if type(rev) is int:
                        peer['revision'] = rev
                    elif type(peer['ui_state'].get('revision')) is int:
                        peer['revision'] = peer['ui_state']['revision']
                    if message.get('window_title'):
                        peer['window_title'] = str(message['window_title'])[:120]
                elif mtype == 'command_result':
                    req_id = message.get('id')
                    pending = self.pending.get(req_id)
                    if pending and pending[0] == wid and not pending[1].done():
                        if message.get('ok'):
                            pending[1].set_result(message.get('result'))
                        else:
                            pending[1].set_exception(RuntimeError(str(message.get('error') or 'Workbench command failed')))
                elif mtype == 'proposal_decision':
                    pid = str(message.get('proposal_id') or '')
                    decision = str(message.get('decision') or '')
                    note = str(message.get('note') or '')
                    if pid and decision in {'approved', 'rejected'}:
                        try:
                            await self.decide_proposal(pid, decision, note=note, actor={'id': wid, 'name': '桌面用户'}, source_window=wid)
                        except ValueError:
                            self.service.store.log('workbench.proposal_decision_denied', proposal_id=pid, workbench_id=wid)
        except (ConnectionClosed, ValueError, TypeError):
            pass
        finally:
            if self.workbenches.get(wid, {}).get('socket') is socket:
                self.workbenches.pop(wid, None)
            for req_id, (owner, future) in list(self.pending.items()):
                if owner == wid and not future.done():
                    future.set_exception(ConnectionError('Workbench disconnected before returning command result'))
            self.service.store.log('workbench.disconnected', workbench_id=wid)

    @staticmethod
    def _public_peer(peer: dict, *, include_ui: bool = False) -> dict:
        ui = peer.get('ui_state') or {}
        summary = {
            'workbench_id': peer['workbench_id'],
            'pid': peer.get('pid'),
            'version': peer.get('version'),
            'window_title': peer.get('window_title'),
            'collab_mode': peer.get('collab_mode', 'silent'),
            'revision': peer.get('revision', 0),
            'active_page': ui.get('active_page'),
            'active_page_title': ui.get('active_page_title'),
            'sidebar_collapsed': ui.get('sidebar_collapsed'),
            'window_size': ui.get('window_size'),
            'connected_at': peer.get('connected_at'),
            'last_seen': peer.get('last_seen'),
        }
        if include_ui:
            summary['ui_state'] = ui
        return summary

    def list_instances(self) -> dict:
        ordered = sorted(self.workbenches.values(), key=lambda p: p.get('last_seen', 0), reverse=True)
        items = [self._public_peer(peer, include_ui=False) for peer in ordered]
        return {
            'count': len(items),
            'default_workbench_id': items[0]['workbench_id'] if items else None,
            'items': items,
        }

    def resolve_workbench(self, workbench_id: str | None = None) -> str:
        if workbench_id:
            if workbench_id not in self.workbenches:
                raise ValueError(f'Workbench window is not connected: {workbench_id}')
            return workbench_id
        if not self.workbenches:
            raise ValueError('No EXIAOR EDA workbench window is currently connected')
        latest = max(self.workbenches.values(), key=lambda p: p.get('last_seen', 0))
        return latest['workbench_id']

    def get_state(self, workbench_id: str | None = None, *, include_proposals: bool = True) -> dict:
        wid = self.resolve_workbench(workbench_id)
        peer = self.workbenches[wid]
        result = self._public_peer(peer, include_ui=True)
        if include_proposals:
            result['pending_proposals'] = self.service.store.workbench_proposals(state='pending', limit=10)
        return result

    async def _send_command(self, wid: str, action: str, params: dict, *, caller: dict, timeout: float = 10.0) -> Any:
        peer = self.workbenches.get(wid)
        if not peer:
            raise ValueError(f'Workbench window is not connected: {wid}')
        req_id = uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[req_id] = (wid, future)
        try:
            payload = {
                'type': 'command',
                'id': req_id,
                'action': action,
                'params': params,
                'caller': {'id': caller.get('id', ''), 'name': caller.get('name', 'MCP')},
            }
            await peer['socket'].send(json.dumps(payload, ensure_ascii=False))
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(req_id, None)

    async def call_command(
        self,
        workbench_id: str | None,
        action: str,
        params: dict,
        *,
        level: str,
        caller: dict,
        expected_revision: int | None = None,
        timeout: float = 10.0,
    ) -> dict:
        wid = self.resolve_workbench(workbench_id)
        peer = self.workbenches[wid]
        if level == 'L0':
            result = await self._send_command(wid, action, params, caller=caller, timeout=timeout)
            return result if isinstance(result, dict) else {'result': result}

        mode = peer.get('collab_mode', 'silent')
        if mode == 'manual_lock':
            return {
                'accepted': False,
                'applied': False,
                'reason': 'rejected_by_human_lock',
                'collab_mode': 'manual_lock',
                'workbench_id': wid,
                'revision': peer.get('revision', 0),
            }

        from .features import FEATURES
        requires_revision = any(
            params.get(field) is not None
            for spec in FEATURES.values()
            for field in spec.workbench_navigate_fields
        )
        revision = peer.get('revision', 0)
        if requires_revision and mode == 'follow' and type(expected_revision) is not int:
            return {'accepted': False, 'applied': False, 'reason': 'expected_revision_required',
                    'current_revision': revision, 'workbench_id': wid}
        if expected_revision is not None and revision != expected_revision:
            return {'accepted': False, 'applied': False, 'reason': 'revision_conflict',
                    'current_revision': revision, 'workbench_id': wid}

        if mode == 'silent' and action == 'navigate':
            # In silent mode, only show a non-intrusive suggestion banner unless the user opted into follow mode.
            notify_result = await self._send_command(wid, 'notify_navigation', params, caller=caller, timeout=timeout)
            return {
                'accepted': True,
                'applied': False,
                'deferred_in_silent_mode': True,
                'collab_mode': 'silent',
                'workbench_id': wid,
                'target_page': params.get('page'),
                'revision': peer.get('revision', 0),
                'notice': notify_result,
            }

        result = await self._send_command(wid, action, params, caller=caller, timeout=timeout)
        if isinstance(result, dict):
            return {'accepted': True, 'applied': True, 'collab_mode': mode, 'workbench_id': wid, **result}
        return {'accepted': True, 'applied': True, 'collab_mode': mode, 'workbench_id': wid, 'result': result}

    def _schedule_broadcast(self, message: dict, workbench_id: str | None = None):
        raw = json.dumps(message, ensure_ascii=False)
        targets = ([self.workbenches[workbench_id]] if workbench_id and workbench_id in self.workbenches
                   else list(self.workbenches.values()))
        loop = asyncio.get_running_loop()
        for peer in targets:
            socket = peer.get('socket')
            if socket is not None:
                loop.create_task(self._safe_send(socket, raw))

    @staticmethod
    async def _safe_send(socket, raw: str):
        try:
            await socket.send(raw)
        except Exception:
            pass

    async def create_proposal(
        self,
        *,
        kind: str,
        title: str,
        summary: str,
        payload: dict | None,
        plan_id: str | None,
        caller: dict,
        workbench_id: str | None = None,
    ) -> dict:
        if workbench_id and workbench_id not in self.workbenches:
            raise ValueError(f'Workbench window is not connected: {workbench_id}')
        proposal_id = 'P-' + uuid4().hex[:6].upper()
        record = {
            'proposal_id': proposal_id,
            'kind': kind,
            'title': title,
            'summary': summary,
            'plan_id': plan_id,
            'payload': _sanitize(payload) if isinstance(payload, dict) else None,
            'state': 'pending',
            'caller': {'id': caller.get('id', ''), 'name': caller.get('name', 'MCP')},
            'workbench_id': workbench_id,
            'created_at': time.time(),
            'requires_human_confirmation': True,
        }
        self.service.store.workbench_proposal(proposal_id, record)
        self.service.store.log('workbench.proposal_created', proposal_id=proposal_id, kind=kind, title=title)
        self._schedule_broadcast({'type': 'proposal', 'proposal': record}, workbench_id=workbench_id)
        pending_items = self.service.store.workbench_proposals(state='pending', limit=10)
        self._schedule_broadcast({'type': 'proposals_sync', 'items': pending_items}, workbench_id=workbench_id)
        return record

    async def decide_proposal(self, proposal_id: str, decision: str, *, note: str = '', actor: dict | None = None,
                        source_window: str | None = None) -> dict:
        if decision not in {'approved', 'rejected'}:
            raise ValueError('Proposal decision must be approved or rejected')
        existing = self.service.store.workbench_proposal(proposal_id)
        if existing is None:
            raise ValueError(f'Unknown workbench proposal: {proposal_id}')
        from .features import disabled_error, feature_for_proposal_kind
        spec = feature_for_proposal_kind(existing.get('kind'))
        if spec is not None and not self.service.feature_enabled(spec.key):
            raise ValueError(disabled_error(spec))
        handler = self._proposal_handlers.get(existing.get('kind'))
        if handler and handler[0] is not None:
            handler[0](self.service, existing, decision, source_window)
        if existing.get('state') != 'pending':
            return existing
        if handler and handler[1] is not None:
            outcome = await handler[1](self.service, existing, decision, source_window)
            current = self.service.store.workbench_proposal(proposal_id)
            if current.get('state') != 'pending':
                return current
            if outcome == 'invalidated':
                decision = 'invalidated'
        updated = {
            **existing,
            'state': decision,
            'decision_note': str(note or '')[:300],
            'decided_by': {'id': (actor or {}).get('id', ''), 'name': (actor or {}).get('name', '桌面用户')},
            'decided_at': time.time(),
        }
        self.service.store.workbench_proposal(proposal_id, updated)
        self.service.store.log('workbench.proposal_decided', proposal_id=proposal_id, decision=decision)
        try:
            pending_items = self.service.store.workbench_proposals(state='pending', limit=10)
            self._schedule_broadcast({'type': 'proposals_sync', 'items': pending_items})
        except RuntimeError:
            pass
        return updated

    def broadcast_features(self, flags: dict[str, bool]):
        try:
            self._schedule_broadcast({'type': 'features_sync', 'flags': dict(flags)})
        except RuntimeError:
            pass

    async def close(self):
        for wid, peer in list(self.workbenches.items()):
            socket = peer.get('socket')
            if socket is not None:
                try:
                    await socket.close()
                except Exception:
                    pass
            self.workbenches.pop(wid, None)
        for req_id, (_, future) in list(self.pending.items()):
            if not future.done():
                future.set_exception(ConnectionError('Service stopped'))
            self.pending.pop(req_id, None)
