"""Fair, task-aware workflow scheduling and short-lived document ownership.

All native calls for one workflow must stay inside ``operation``. Host sessions
serialize page activation; project keys also serialize shared project exports
and writes across EDA instances. Locks are acquired together, never in a loop.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import math
import time
from typing import Any
from uuid import uuid4


RESERVED_PARAMETERS = {'_client', '_job_id', '_operation_token', '_coordination'}


def normalize_client(value: Any = None, *, fallback_id: str | None = None) -> dict:
    """Normalize a connection's identity; identity is attribution, not authentication."""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError('client must contain an id and optional name')
    key = value.get('id') or fallback_id or ('anonymous-' + uuid4().hex)
    name = value.get('name') or 'Anonymous client'
    for label, text, limit in [('id', key, 160), ('name', name, 120)]:
        if not isinstance(text, str) or not text.strip() or len(text) > limit or any(ord(c) < 32 for c in text):
            raise ValueError(f'client {label} must be nonempty text of at most {limit} characters')
    result = {'id': key, 'name': name}
    if isinstance(value.get('pid'), int) and not isinstance(value['pid'], bool) and value['pid'] > 0:
        result['pid'] = value['pid']
    return result


def validate_public_parameters(parameters: Any) -> dict:
    """Reject impersonation/job control fields at control-request boundaries.

    Nested job submissions are envelopes too; arbitrary engineering JSON remains
    untouched. Call before injecting the authenticated connection's ``_client``.
    """
    if not isinstance(parameters, dict):
        raise ValueError('parameters must be an object')
    forbidden = RESERVED_PARAMETERS.intersection(parameters)
    if forbidden:
        raise ValueError('Reserved internal parameters are not accepted: ' + ', '.join(sorted(forbidden)))
    if 'parameters' in parameters and isinstance(parameters['parameters'], dict):
        validate_public_parameters(parameters['parameters'])
    return parameters


class CoordinationBusy(RuntimeError):
    def __init__(self, message: str, details: dict):
        self.details = details
        super().__init__(message)


@dataclass
class _Operation:
    id: str
    session: str
    project: str | None
    document: str | None
    client: dict
    operation: str
    task: asyncio.Task
    enqueued: float
    host_id: str | None = None
    started: float | None = None
    job_id: str | None = None


@dataclass
class _Lease:
    id: str
    session: str
    project: str
    document: str
    client: dict
    ttl: float
    expires: float


class Coordinator:
    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._condition = asyncio.Condition()
        self._active: dict[str, _Operation] = {}
        self._queued: list[_Operation] = []
        self._leases: dict[str, _Lease] = {}
        self._context: ContextVar[_Operation | None] = ContextVar('eda_operation', default=None)

    @staticmethod
    def _conflicts(a, b) -> bool:
        return ((getattr(a, 'host_id', None) or a.session) == (getattr(b, 'host_id', None) or b.session)
                or bool(a.project and b.project and a.project == b.project)
                or bool(a.document and b.document and a.document == b.document
                        and (not a.project or not b.project or a.project == b.project)))

    @staticmethod
    def _lease_covers(lease: _Lease, target) -> bool:
        if lease.project and target.project and lease.project != target.project:
            return False
        if target.document:
            return lease.document == target.document
        return lease.project == target.project if target.project else lease.session == target.session

    def _lease_busy(self, lease: _Lease) -> bool:
        return any(row.client['id'] == lease.client['id'] and self._lease_covers(lease, row)
                   for row in self._active.values())

    def _purge(self):
        now = self._clock()
        for key, lease in list(self._leases.items()):
            if lease.expires <= now and not self._lease_busy(lease):
                del self._leases[key]

    def _blocking_leases(self, item: _Operation) -> list[_Lease]:
        return [lease for lease in self._leases.values()
                if lease.client['id'] != item.client['id'] and self._lease_covers(lease, item)]

    def _ready(self, item: _Operation) -> bool:
        if self._blocking_leases(item) or any(self._conflicts(item, row) for row in self._active.values()):
            return False
        # A lease holder may renew/work before a waiter blocked on that lease.
        # Other conflicting requests remain FIFO; unrelated projects never wait.
        for earlier in self._queued:
            if earlier is item:
                return True
            if self._conflicts(item, earlier) and not self._blocking_leases(earlier):
                return False
        return False

    def _row(self, item: _Operation) -> dict:
        now = self._clock()
        return {'id': item.id, 'session': item.session, 'host_id': item.host_id or item.session, 'project_id': item.project,
                'document_id': item.document, 'client': dict(item.client), 'owner': dict(item.client),
                'operation': item.operation, 'job_id': item.job_id,
                'state': 'running' if item.started is not None else 'queued',
                'waiting_seconds': round((item.started if item.started is not None else now) - item.enqueued, 3),
                'running_seconds': round(now - item.started, 3) if item.started is not None else 0}

    def _lease_row(self, lease: _Lease) -> dict:
        return {'lease_id': lease.id, 'session': lease.session, 'project_id': lease.project,
                'document_id': lease.document, 'client': dict(lease.client), 'owner': dict(lease.client),
                'ttl_seconds': lease.ttl, 'expires_in_seconds': round(max(0, lease.expires-self._clock()), 3),
                'busy': self._lease_busy(lease)}

    def snapshot(self) -> dict:
        self._purge()
        return {'active': [self._row(item) for item in self._active.values()],
                'queued': [{**self._row(item), 'position': index+1,
                            'blocked_by': [self._lease_row(lease) for lease in self._blocking_leases(item)]}
                           for index, item in enumerate(self._queued)],
                'leases': [self._lease_row(lease) for lease in self._leases.values()]}

    def current(self) -> dict | None:
        item = self._context.get()
        return self._row(item) if item is not None and item.task is asyncio.current_task() else None

    @asynccontextmanager
    async def operation(self, session: str, project: str | None = None, document: str | None = None,
                        client: dict | None = None, operation: str = '', *, job_id: str | None = None,
                        wait_timeout: float | None = 45, host_id: str | None = None):
        if not isinstance(session, str) or not session:
            raise ValueError('A connected host session is required')
        if wait_timeout is not None and (not math.isfinite(wait_timeout) or wait_timeout < 0):
            raise ValueError('wait_timeout must be finite and nonnegative or None')
        if host_id is not None and (not isinstance(host_id, str) or not host_id):
            raise ValueError('host_id must be nonempty text')
        task = asyncio.current_task()
        nested = self._context.get()
        if nested is not None and nested.task is task:
            if (session != nested.session or project and project != nested.project
                    or document and document != nested.document
                    or host_id and host_id != nested.host_id
                    or client and client.get('id') != nested.client['id']):
                raise ValueError('A nested EDA operation cannot change host, project, document or owner')
            yield self._row(nested)
            return
        item = _Operation(uuid4().hex, session, project or None, document or None,
                          normalize_client(client), operation, task, self._clock(), host_id=host_id or session, job_id=job_id)
        deadline = self._clock() + wait_timeout if wait_timeout is not None else None
        async with self._condition:
            self._queued.append(item)
            try:
                while True:
                    self._purge()
                    if self._ready(item):
                        self._queued.remove(item)
                        item.started = self._clock()
                        self._active[item.id] = item
                        break
                    remaining = None if deadline is None else deadline-self._clock()
                    if remaining is not None and remaining <= 0:
                        state = self.snapshot()
                        owners = sorted({row.client['name'] for row in self._active.values()
                                         if self._conflicts(item, row)}
                                        | {lease.client['name'] for lease in self._blocking_leases(item)})
                        raise CoordinationBusy('EDA target busy' + (': ' + ', '.join(owners) if owners else '')
                                               + '; inspect coordination.status or submit a job', state)
                    expiries = [lease.expires-self._clock() for lease in self._leases.values()
                                if lease.expires > self._clock()]
                    wake = min(expiries + ([remaining] if remaining is not None else []), default=None)
                    try:
                        await asyncio.wait_for(self._condition.wait(), wake)
                    except TimeoutError:
                        continue
            except BaseException:
                if item in self._queued:
                    self._queued.remove(item)
                self._condition.notify_all()
                raise
        token = self._context.set(item)
        try:
            yield self._row(item)
        finally:
            self._context.reset(token)
            async with self._condition:
                self._active.pop(item.id, None)
                self._purge()
                self._condition.notify_all()

    @staticmethod
    def _ttl(ttl_seconds) -> float:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)) or not math.isfinite(ttl_seconds) or not 1 <= ttl_seconds <= 3600:
            raise ValueError('ttl_seconds must be between 1 and 3600')
        return float(ttl_seconds)

    async def claim(self, session: str, project: str, document: str, client: dict,
                    ttl_seconds: float = 120) -> dict:
        if not session or not project or not document:
            raise ValueError('Document claims require session, project_id and document_id')
        owner = normalize_client(client)
        ttl = self._ttl(ttl_seconds)
        async with self._condition:
            self._purge()
            target = _Lease('', session, project, document, owner, ttl, self._clock()+ttl)
            for lease in self._leases.values():
                if self._lease_covers(lease, target):
                    if lease.client['id'] != owner['id']:
                        raise CoordinationBusy(f'Document is reserved by {lease.client["name"]}', self._lease_row(lease))
                    lease.expires, lease.ttl = self._clock()+ttl, ttl
                    self._condition.notify_all()
                    return self._lease_row(lease)
            for item in [*self._active.values(), *self._queued]:
                if item.client['id'] != owner['id'] and self._conflicts(item, target):
                    raise CoordinationBusy(f'EDA target is busy or queued by {item.client["name"]}', self._row(item))
            target.id = uuid4().hex
            self._leases[target.id] = target
            self._condition.notify_all()
            return self._lease_row(target)

    async def renew(self, lease_id: str, client: dict, ttl_seconds: float | None = None) -> dict:
        owner = normalize_client(client)
        async with self._condition:
            self._purge()
            lease = self._leases.get(lease_id)
            if lease is None:
                raise ValueError('Document lease expired or does not exist; claim it again')
            if lease.client['id'] != owner['id']:
                raise CoordinationBusy(f'Only {lease.client["name"]} can renew this lease', self._lease_row(lease))
            lease.ttl = lease.ttl if ttl_seconds is None else self._ttl(ttl_seconds)
            lease.expires = self._clock()+lease.ttl
            self._condition.notify_all()
            return self._lease_row(lease)

    async def release(self, lease_id: str, client: dict) -> dict:
        owner = normalize_client(client)
        async with self._condition:
            self._purge()
            lease = self._leases.get(lease_id)
            if lease is None:
                return {'lease_id': lease_id, 'released': False, 'reason': 'expired_or_released'}
            if lease.client['id'] != owner['id']:
                raise CoordinationBusy(f'Only {lease.client["name"]} can release this lease', self._lease_row(lease))
            del self._leases[lease_id]
            self._condition.notify_all()
            return {'lease_id': lease_id, 'released': True}
