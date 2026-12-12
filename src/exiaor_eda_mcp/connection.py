"""Authenticated client recovery shared by MCP and the desktop; never replay writes."""
import logging
from .local_connection import connection_candidates
from .transport import AuthenticationError, RequestError, request as transport_request

RESOLVED = {}
LOG = logging.getLogger(__name__)


async def connected_request(settings, operation, parameters=None, *, client=None, request_fn=None, response_budget_bytes=None, autostart=True):
    request = request_fn or transport_request
    options = {} if response_budget_bytes is None else {'response_budget_bytes': response_budget_bytes}
    key = (settings.directory, settings.port, settings.token)
    selected = RESOLVED.get(key, settings)
    try:
        return await request(selected, operation, parameters, client=client, autostart=autostart, **options)
    except AuthenticationError:
        # AuthenticationError is raised only before the operation has been sent.
        LOG.warning('Refreshing local connection identity: port=%s profile=%s', selected.port, selected.directory)
        for candidate in connection_candidates(settings):
            if candidate == selected:
                continue
            try:
                result = await request(candidate, operation, parameters, client=client, autostart=False, **options)
            except (AuthenticationError, ConnectionRefusedError):
                # A timeout or reset may follow a committed write. Trying another
                # candidate then would replay the operation and hide the failure.
                continue
            except RequestError:
                _remember(key, candidate)
                raise
            _remember(key, candidate)
            return result
        raise AuthenticationError('无法验证本机 EXIAOR 后台身份。请核对共享数据目录、端口与运行构建；操作未发送。') from None


def _remember(key, value):
    if len(RESOLVED) >= 16 and key not in RESOLVED:
        RESOLVED.pop(next(iter(RESOLVED)))
    RESOLVED[key] = value
