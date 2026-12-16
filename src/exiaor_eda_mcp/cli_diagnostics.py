"""Local readiness checks. Never replace a backend as a side effect of diagnosis."""
import argparse
import asyncio
import hashlib
import json
import subprocess
import sys

from . import __version__
from . import backend_activity, jlc_cli
from .build_info import runtime_build_info
from .cli_host import adapter_source
from .transport import request, ServiceStoppedError


def _adapter():
    try:
        source = adapter_source().encode('utf-8')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {'state': 'unavailable', 'reason': type(exc).__name__}
    return {'state': 'ready', 'sha256': hashlib.sha256(source).hexdigest(), 'bytes': len(source)}


async def diagnose(configuration, *, autostart, editor):
    build = runtime_build_info()
    checks = {'local_version': __version__, 'local_build_id': build['build_id'],
              'paused': (configuration.directory / 'backend-paused').exists()}
    problems = []

    def problem(code, remedy):
        problems.append({'reason': code, 'action': remedy})

    try:
        # Never rediscover another profile for a management operation.
        status = await request(configuration, 'status', autostart=autostart)
    except (OSError, RuntimeError) as exc:
        checks['backend'] = {'state': 'unavailable', 'reason': type(exc).__name__}
        if isinstance(exc, (ConnectionRefusedError, ServiceStoppedError)):
            problem('backend_stopped', '确认使用此构建后运行 start。')
        else:
            problem('backend_unavailable', '核对工作台授权、本机数据目录及端口，检查后台日志。')
        status = {}
    else:
        actual = status.get('build') or {}
        transport = (status.get('editor') or {}).get('transport')
        checks['backend'] = {'state': 'running', 'transport': transport, 'version': status.get('version'),
                             'build_id': actual.get('build_id'), 'cli_host_sha256': status.get('cli_host_sha256')}
        if status.get('service_id') and status.get('pid'):
            try:
                checks['activity'] = await backend_activity.review(configuration, status, request)
            except (OSError, RuntimeError, ValueError):
                checks['activity'] = {'idle': None}
                problem('unknown_activity', '无法核对后台任务，请重新诊断。')
        if transport != 'official-cli':
            problem('incompatible_backend', '当前后台不支持官方 CLI 直连。等待任务结束后，使用当前构建的 restart 切换后台。')
        elif (status.get('version') != __version__ or
              (build.get('source_sha256') and actual.get('source_sha256') != build['source_sha256'])):
            problem('build_mismatch', '后台构建与命令行不一致。确认无任务或待处理写入后，运行 restart。')
        if any(row.get('unsettled_write') for row in status.get('sessions', [])):
            problem('unsettled_write', '使用 eda_coordination 查询原任务和阻断记录，核对工程与备份。')
    if editor:
        adapter, official = await asyncio.gather(asyncio.to_thread(_adapter),
                                                asyncio.to_thread(jlc_cli.session_report))
        checks['adapter'] = adapter
        checks['official'] = {k: official[k] for k in ('state', 'message', 'version', 'reason', 'visible', 'excluded')
                              if k in official}
        if adapter.get('state') != 'ready':
            problem('adapter_unavailable', '源码环境请检查 Node.js 并执行 npm ci --prefix extension。打包环境请核验完整安装目录。')
        elif status.get('cli_host_sha256') and status['cli_host_sha256'] != adapter['sha256']:
            problem('adapter_mismatch', '后台加载的适配器与当前构建不同。确认任务结束后，运行 restart。')
        if official.get('state') != 'ready':
            problem(official.get('reason') or official['state'], official['message'])
        elif (status.get('editor') or {}).get('transport') == 'official-cli' and (
                status['editor'].get('state') != 'ready' or not status.get('sessions')):
            problem('no_editor_session', '官方窗口存在，后台尚未发现编辑目标。核对窗口后用 sessions 重新检测。')
    checks.update(state='needs_attention' if problems else 'ready', issues=problems)
    # Suppress historical extension peers from old services, even when versions coincide.
    if status and checks['backend'].get('transport') != 'official-cli':
        status = {k: status.get(k) for k in ('version', 'pid', 'protocol', 'service_id', 'pending_requests')}
    return {**status, 'diagnostics': checks}


async def _manage(configuration, command, args):
    if command == 'doctor':
        return await diagnose(configuration, autostart=not args.no_start, editor=args.editor)
    from .desktop_connection import desktop_request
    if command == 'restart' and _adapter()['state'] != 'ready':
        raise RuntimeError('适配器未就绪，保留当前后台。请先运行 doctor --no-start --editor。')
    # Desktop and console share service-ID binding, active-work checks, pause and exit polling.
    if command in ('restart', 'stop'):
        selected = await backend_activity.bind_idle(configuration, args.if_service_id, request)
        await desktop_request(selected, 'backend.' + command, {'require_idle': True})
    else:
        await desktop_request(configuration, 'backend.' + command)
    if command == 'stop':
        return {'stopped': True}
    return await diagnose(configuration, autostart=False, editor=False)


def maintenance_command(argv, configuration):
    from .log_records import message
    from .usage_reporting import identity
    command = argv[0]
    parser = argparse.ArgumentParser(prog='exiaor-eda-mcp ' + command, allow_abbrev=False)
    if command == 'doctor':
        parser.add_argument('--no-start', action='store_true', help='Do not start a missing backend')
        parser.add_argument('--editor', action='store_true', help='Also verify the host adapter and official windows')
    if command in ('restart', 'stop'):
        parser.add_argument('--if-service-id', help='Stop only the idle service ID reported by doctor')
    args = parser.parse_args(argv[1:])
    if command in ('restart', 'stop') and args.if_service_id is not None and not args.if_service_id.strip():
        parser.error('--if-service-id requires the nonempty service_id from doctor')
    if command != 'stop' and not identity(configuration.directory):
        print(json.dumps({'state': 'error', 'reason': 'not_authorized',
                          'message': '未授权。请先在工作台查看使用统计说明并确认授权。'}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        result = asyncio.run(_manage(configuration, command, args))
    except Exception as exc:
        print(json.dumps({'state': 'error', 'reason': getattr(exc, 'code', None) or type(exc).__name__,
                          'message': message(exc, (configuration.token,))}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 3 if result.get('diagnostics', {}).get('issues') else 0
