"""Background WebSocket bridge connecting the Qt workbench to the EXIAOR EDA service."""
from __future__ import annotations

import asyncio
import json
import os
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from . import WORKBENCH_TITLE, __version__
from .config import Settings, read_token


class WorkbenchBridge(QObject):
    """Maintains a non-blocking /workbench WebSocket outside the Qt GUI thread."""

    command_received = Signal(str, str, dict, dict)
    proposal_received = Signal(dict)
    proposals_synced = Signal(list)
    features_synced = Signal(dict)
    connection_changed = Signal(bool)

    def __init__(self, settings: Settings, workbench_id: str, initial_state_fn: Callable[[], dict], parent=None):
        super().__init__(parent)
        self.settings = settings
        self.workbench_id = workbench_id
        self._initial_state_fn = initial_state_fn
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._latest_state: dict = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[dict] | None = None
        self._active_socket = None
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        with self._lock:
            self._latest_state = dict(self._initial_state_fn())
        self._thread = threading.Thread(target=self._run_thread, name='exiaor-eda-mcp-workbench-bridge', daemon=True)
        self._thread.start()

    def _enqueue(self, message: dict):
        with self._lock:
            loop = self._loop
            queue = self._queue
        if loop is not None and queue is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(queue.put_nowait, message)
            except RuntimeError:
                pass

    def publish_state(self, state: dict):
        with self._lock:
            self._latest_state = dict(state)
        self._enqueue({
            'type': 'ui_state',
            'workbench_id': self.workbench_id,
            'collab_mode': state.get('collab_mode', 'silent'),
            'revision': state.get('revision', 0),
            'window_title': state.get('window_title', WORKBENCH_TITLE),
            'ui_state': state,
        })

    def send_command_result(self, request_id: str, ok: bool, result: Any = None, error: str = ''):
        self._enqueue({
            'type': 'command_result',
            'id': request_id,
            'ok': bool(ok),
            'result': result,
            'error': error,
        })

    def send_proposal_decision(self, proposal_id: str, decision: str, note: str = ''):
        self._enqueue({
            'type': 'proposal_decision',
            'proposal_id': proposal_id,
            'decision': decision,
            'note': note,
        })

    def stop(self):
        self._stop_event.set()
        with self._lock:
            loop = self._loop
            socket = self._active_socket
        if loop is not None and not loop.is_closed():
            try:
                if socket is not None:
                    asyncio.run_coroutine_threadsafe(socket.close(), loop)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run_thread(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._loop_main(loop))
        finally:
            with self._lock:
                self._loop = None
                self._queue = None
                self._active_socket = None
            loop.close()

    async def _loop_main(self, loop: asyncio.AbstractEventLoop):
        backoff = 0.25
        while not self._stop_event.is_set():
            queue: asyncio.Queue[dict] = asyncio.Queue()
            with self._lock:
                self._loop = loop
                self._queue = queue
            try:
                try:
                    token = read_token(self.settings.directory)
                except (OSError, ValueError):
                    token = self.settings.token
                url = f'ws://127.0.0.1:{self.settings.port}/workbench'
                async with connect(url, proxy=None, max_size=32 * 1024 * 1024, open_timeout=3) as socket:
                    with self._lock:
                        self._active_socket = socket
                        latest = dict(self._latest_state)
                    await socket.send(json.dumps({
                        'protocol': 1,
                        'token': token,
                        'workbench_id': self.workbench_id,
                        'pid': os.getpid(),
                        'version': __version__,
                        'window_title': latest.get('window_title', WORKBENCH_TITLE),
                        'collab_mode': latest.get('collab_mode', 'silent'),
                        'revision': latest.get('revision', 0),
                        'ui_state': latest,
                    }, ensure_ascii=False))
                    welcome = json.loads(await asyncio.wait_for(socket.recv(), 5))
                    if welcome.get('type') != 'welcome':
                        raise ConnectionError('Unexpected workbench handshake reply')
                    backoff = 0.25
                    self.connection_changed.emit(True)
                    sender = asyncio.create_task(self._sender(socket, queue))
                    try:
                        await self._receiver(socket)
                    finally:
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
            except (OSError, TimeoutError, ConnectionError, ConnectionClosed, ValueError):
                pass
            finally:
                with self._lock:
                    self._active_socket = None
                self.connection_changed.emit(False)
            if self._stop_event.is_set():
                break
            await asyncio.sleep(backoff)
            backoff = min(3.0, backoff * 1.6)

    async def _sender(self, socket, queue: asyncio.Queue[dict]):
        while not self._stop_event.is_set():
            try:
                item = await asyncio.wait_for(queue.get(), 15.0)
            except TimeoutError:
                item = {'type': 'heartbeat'}
            await socket.send(json.dumps(item, ensure_ascii=False))

    async def _receiver(self, socket):
        async for raw in socket:
            if self._stop_event.is_set():
                break
            message = json.loads(raw)
            if not isinstance(message, dict):
                continue
            mtype = message.get('type')
            if mtype == 'command':
                self.command_received.emit(
                    str(message.get('id') or ''),
                    str(message.get('action') or ''),
                    message.get('params') if isinstance(message.get('params'), dict) else {},
                    message.get('caller') if isinstance(message.get('caller'), dict) else {},
                )
            elif mtype == 'proposal' and isinstance(message.get('proposal'), dict):
                self.proposal_received.emit(message['proposal'])
            elif mtype == 'proposals_sync' and isinstance(message.get('items'), list):
                self.proposals_synced.emit(message['items'])
            elif mtype == 'features_sync' and isinstance(message.get('flags'), dict):
                self.features_synced.emit(message['flags'])
