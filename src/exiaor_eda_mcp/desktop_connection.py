"""Desktop backend controls using authenticated, guarded service requests."""
import asyncio
from dataclasses import replace

from . import __version__
from .config import Settings
from .connection import connected_request, RESOLVED
from .transport import RequestError, ServiceStoppedError, request
from .updates import version

_RESOLVED = RESOLVED
_STOP_TIMEOUT_SECONDS = 10
_RESTART_GRACE_SECONDS = .4


def _selected(settings):
    return _RESOLVED.get((settings.directory, settings.port, settings.token), settings)


def _offline(settings):
    return {'service': {'state': 'stopped', 'port': settings.port},
            'paths': {'data_directory': str(settings.directory)}}


async def _dashboard(settings, *, client=None, autostart=False, upgrade_legacy=False):
    try:
        return await connected_request(settings, 'dashboard.state', {}, client=client,
                                       request_fn=request, autostart=autostart)
    except (OSError, ServiceStoppedError):
        return _offline(_selected(settings))
    except RequestError as error:
        if 'unknown operation' not in str(error).lower() or 'dashboard.state' not in str(error).lower():
            raise
        selected = _selected(settings)
        status = await request(selected, 'status', {}, autostart=False, client=client)
        if upgrade_legacy:
            try:
                old_version = version(status.get('version'))
                local_version = version(__version__)
            except (ValueError, AttributeError):
                raise error
            if old_version >= local_version:
                raise error
            if old_version < local_version:
                try:
                    stopped = await request(selected, 'stop', {}, autostart=False, client=client)
                except RequestError as stop_error:
                    raise RuntimeError('旧版后台仍有正在运行的任务或待确认操作，暂时不能更新。'
                                       f'（{stop_error}）') from stop_error
                if not isinstance(stopped, dict) or stopped.get('stopping') is not True:
                    raise RuntimeError('旧版后台尚未确认停止。工作台会稍后自动重试。')
                await asyncio.sleep(_RESTART_GRACE_SECONDS)
                return await request(replace(selected, service_id=None), 'dashboard.state', {}, client=client)
        return {'service': {**status, 'state': 'running', 'port': selected.port},
                'backend_legacy': True, 'paths': {'data_directory': str(selected.directory)}}


async def _stop(settings, *, client=None, require_idle=False):
    selected = _selected(settings)
    try:
        status = await request(selected, 'status', {}, client=client, autostart=False)
    except OSError:
        if require_idle and selected.service_id:
            raise RuntimeError('已核对的后台已退出。请重新诊断。') from None
        (selected.directory / 'backend-paused').touch()
        return selected
    selected = replace(selected, service_id=status.get('service_id') or selected.service_id)
    stop_options = {'require_idle': True} if require_idle else {}
    result = await request(selected, 'stop', stop_options, client=client, autostart=False)
    if not isinstance(result, dict) or result.get('stopping') is not True:
        raise RuntimeError('后台未确认停止；没有启动其他版本。')
    (selected.directory / 'backend-paused').touch()
    deadline = asyncio.get_running_loop().time() + _STOP_TIMEOUT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(.15)
        try:
            current = await request(selected, 'status', {}, client=client, autostart=False)
        except OSError:
            return selected
        if current.get('pid') != status.get('pid'):
            raise RuntimeError('后台进程已被其他程序更换，请刷新后再操作。')
    raise RuntimeError('等待后台退出超时。自动启动已暂停，请查看运行日志；没有强制结束进程。')


async def _start(settings, *, client=None):
    selected = replace(_selected(settings), service_id=None)
    _RESOLVED[(settings.directory, settings.port, settings.token)] = selected
    (selected.directory / 'backend-paused').unlink(missing_ok=True)
    status = await request(selected, 'status', {}, client=client)
    if status.get('version') != __version__:
        raise RuntimeError(f'实际后台 v{status.get("version", "未知")} 与随附版本 v{__version__} 不同，请使用「切换版本并重启」。')
    return await _dashboard(settings, client=client)


async def _update_all(settings, client):
    import sys
    from . import desktop_update, github_updates
    if getattr(sys, 'frozen', False):
        remote = await asyncio.to_thread(github_updates.check)
        if remote.get('state') == 'unavailable':
            raise RuntimeError(remote.get('message') or '无法核对正式版，请检查网络。')
        if remote.get('available'):
            target = remote['version']
            local = await asyncio.to_thread(desktop_update.available_update)
            if not local.get('available') or local['version'] != target:
                if local.get('available') and version(local['version']) > version(target):
                    raise RuntimeError('本机存在更高的开发版，请单独选择工作台版本。')
                await asyncio.to_thread(github_updates.stage, target)
                local = await asyncio.to_thread(desktop_update.available_update)
            if local.get('version') != target:
                raise RuntimeError('校验后的目录与正式版不匹配，请重新检查。')
            receipt = await desktop_update.launch_update(_selected(settings), {**local, 'show_center': True})
            return {**receipt, 'handoff': True}
    state = await _dashboard(settings, client=client, autostart=True, upgrade_legacy=True)
    if state['service'].get('state') == 'stopped':
        state = await _start(settings, client=client)
    if version(state['service'].get('version')) < version(__version__):
        await _stop(settings, client=client)
        state = await _start(settings, client=client)
    if state['service'].get('version') != __version__:
        raise RuntimeError('后台版本与工作台不一致，未覆盖较新的服务。')
    return {'message': '工作台与后台已就绪。', 'editor': state.get('editor', {})}


async def desktop_request(settings: Settings, operation: str, parameters: dict | None = None,
                          *, client: dict | None = None):
    if operation == 'desktop.update_all':
        return await _update_all(settings, client)
    if operation == 'github.check':
        from .github_updates import check
        return await asyncio.to_thread(check)
    if operation == 'github.download':
        from .github_updates import stage
        return await asyncio.to_thread(stage, parameters['version'])
    if operation == 'desktop.check_update':
        from .desktop_update import available_update
        return await asyncio.to_thread(available_update)
    if operation == 'desktop.update':
        from .desktop_update import launch_update
        return await launch_update(_selected(settings), parameters or {})
    if operation == 'backend.status':
        return await _dashboard(settings, client=client)
    if operation == 'backend.connect':
        return await _dashboard(settings, client=client, autostart=True, upgrade_legacy=True)
    if operation == 'backend.stop':
        selected = await _stop(settings, client=client, require_idle=(parameters or {}).get('require_idle') is True)
        return _offline(selected)
    if operation in {'backend.restart', 'backend.switch'}:
        await _stop(settings, client=client, require_idle=(parameters or {}).get('require_idle') is True)
        return await _start(settings, client=client)
    if operation == 'backend.start':
        return await _start(settings, client=client)
    if operation == 'dashboard.state':
        read_only = bool((parameters or {}).get('read_only'))
        return await _dashboard(settings, client=client, autostart=not read_only, upgrade_legacy=not read_only)
    async def local(name, params):
        return await connected_request(settings, name, params, client=client, request_fn=request, autostart=False)

    if operation == 'documents.list' and 'retry_sessions' in (parameters or {}):
        from .workspace_discovery import discover_sessions

        # Send one explicitly scoped RPC per failed instance, even to older services.
        targets = parameters['retry_sessions']
        if not isinstance(targets, list) or not targets or not all(isinstance(s, str) and s.strip() for s in targets):
            raise ValueError('缺少重试目标。')

        async def fetch(session):
            return await local('documents.list', {'session': session, 'refresh': True,
                                                  **({'load_more': True} if parameters.get('load_more') else {})})

        return await discover_sessions(dict.fromkeys(targets), fetch)

    if operation == 'board_lab.job_status':
        return await local('job.status', parameters)
    if operation == 'board_lab.open':
        header = await local('board_lab.header', parameters)
        expected = header['feature_count']
        features = []
        while len(features) < expected:
            page = await local('board_lab.features', {**parameters, 'offset': len(features)})
            if page['total'] != expected or not page['items']:
                raise RuntimeError('镜像分页缺少图元，请重新打开镜像。')
            features.extend(page['items'])
        if len(features) != expected:
            raise RuntimeError('镜像图元数量不一致。')
        return {'header': header, 'features': features}
    return await local(operation, parameters)
