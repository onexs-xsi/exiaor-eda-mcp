import asyncio
import json
import os
from uuid import uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .config import Settings
from .coordination import normalize_client


_PROCESS_CLIENT = normalize_client({
    'id': os.environ.get('EXIAOR_EDA_MCP_CLIENT_ID') or ('mcp-' + uuid4().hex),
    'name': os.environ.get('EXIAOR_EDA_MCP_CLIENT_NAME') or f'EDA client (PID {os.getpid()})',
    'pid': os.getpid(),
})


def client_identity():
    """One attribution identity per process, stable across short control sockets."""
    return dict(_PROCESS_CLIENT)


class RequestError(RuntimeError):
    """A service rejection with optional ownership/queue detail for native UIs."""

    _exiaor_incident = True  # The backend owns reporting for rejected RPCs.
    def __init__(self, error):
        self.code = error.get('code', 'RequestError')
        self.details = error.get('details')
        self.trace_id = error.get('trace_id')
        super().__init__(error.get('message', 'Request failed'))


class AuthenticationError(RuntimeError):
    """Handshake failed before any operation was sent; safe to rediscover."""


class IncompatibleBackendError(RuntimeError):
    """Handshake capability check failed before an operation was sent."""

    code = 'incompatible_backend'


class ServiceStoppedError(RuntimeError):
    """The user explicitly paused automatic backend startup."""

    code = 'backend_stopped'


async def request(s: Settings, operation: str, parameters: dict | None = None, *, autostart=True, client: dict | None = None, response_budget_bytes=None):
    try:
        # On Windows the loopback refusal can take just over two seconds.
        # Preserve a distinct timeout for a listening but unresponsive service.
        socket = await connect(s.url + '/control', max_size=32 * 1024 * 1024, open_timeout=3 if os.name == 'nt' else 2, proxy=None)
    except OSError:
        if not autostart:
            raise
        if (s.directory / 'backend-paused').exists():
            from . import WORKBENCH_TITLE
            raise ServiceStoppedError(f'后台已手动停止，请在 {WORKBENCH_TITLE}点击「启动后台」。') from None
        from .service_launch import launch_service
        await asyncio.to_thread(launch_service, s)
        for _ in range(40):
            await asyncio.sleep(.15)
            try:
                socket = await connect(s.url + '/control', max_size=32 * 1024 * 1024, open_timeout=1, proxy=None)
                break
            except OSError:
                continue
        else:
            raise RuntimeError(f'Python service did not start; inspect diagnostics in {s.directory}')
    try:
        try:
            await socket.send(json.dumps({'type': 'hello', 'protocol': 1, 'token': s.token,
                                         'client': normalize_client(client) if client is not None else client_identity()}))
            hello = json.loads(await asyncio.wait_for(socket.recv(), 3))
        except ConnectionClosed as error:
            if error.rcvd is not None and error.rcvd.code == 1008:
                raise AuthenticationError('本机后台的连接凭据或协议不匹配') from error
            raise
        if hello.get('type') != 'welcome':
            raise AuthenticationError('本机后台未确认登录')
        if s.service_id is not None and hello.get('service_id') != s.service_id:
            raise AuthenticationError('本机后台已更换，请刷新连接信息')
        if response_budget_bytes is not None and not (hello.get('features') or {}).get('bounded_responses'):
            raise IncompatibleBackendError('后台不支持大响应引用协议。请更新后台到包含 bounded_responses 能力的构建并刷新 MCP；本次操作尚未发送。')
        # A development checkout can share a version number and profile with
        # an older running build. Gate each control socket before sending work.
        cli = (hello.get('features') or {}).get('editor_transport') == 'official-cli'
        maintenance = operation in ('dashboard.state', 'stop') or (
            operation == 'status' and not (parameters or {}).get('refresh_cli'))
        if not cli and not maintenance:
            raise IncompatibleBackendError('当前后台不支持官方 CLI 直连。请在工作台切换后台并刷新 MCP，本次操作尚未发送。')
        key = uuid4().hex
        envelope = {'id': key, 'operation': operation, 'parameters': parameters or {}}
        from .mcp_logging import CURRENT_TOOL
        tool = CURRENT_TOOL.get()
        if tool:
            envelope['telemetry'] = {k:tool[k] for k in ('trace_id','tool_call_id','tool_name')}
            envelope['telemetry']['parent_id'] = tool['id']
        if response_budget_bytes is not None:
            envelope['response_budget_bytes'] = response_budget_bytes
        await socket.send(json.dumps(envelope, ensure_ascii=False))
        result = json.loads(await asyncio.wait_for(socket.recv(), 55))
        if result.get('id') != key:
            raise RuntimeError('Mismatched response ID')
        if not result.get('ok'):
            if tool is not None:
                # The SDK may convert this exception into an isError response.
                tool['_backend_failure'] = True
            raise RequestError(result.get('error', {}))
        payload = result['result']
        if not cli and operation == 'dashboard.state' and isinstance(payload, dict):
            # Show the backend switch control without auto-discovering old windows.
            payload = {**payload, 'backend_legacy': True, 'sessions': [], 'documents': [], 'projects': []}
        return payload
    finally:
        await socket.close()
