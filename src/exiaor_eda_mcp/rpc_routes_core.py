"""Declarative backend RPC routes for core service control, coordination, jobs, workbench and Python execution."""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from . import __version__
from .rpc_router import RpcRoute

SEMANTIC_SNAPSHOT = 'schematic.semantic_snapshot'


def _dashboard_state(service: Any, _p: dict[str, Any]):
    from . import dashboard
    return dashboard.state(service)


def _status(service: Any, _p: dict[str, Any]):
    from .profile_migration import profile_diagnostics
    from .features import load_flags
    return {
        'version': __version__, 'protocol': 1, 'pid': os.getpid(), 'service_id': service.instance_id,
        'uptime_seconds': round(time.time() - service.started),
        'build': service.build_info, 'profile': profile_diagnostics(service.settings),
        'experimental_features': load_flags(service.settings.directory),
        'capabilities': {
            'jobs': [op for op in sorted(service.jobs.allowed) if service.operation_enabled(op)],
            'persistent_timings': True, 'bounded_responses': True,
            'component_inspect': True, 'component_transform_plan': True, 'net_policy': 'otool-ascii-uppercase-v1',
        },
        'sessions': [{
            'id': k, 'instance_id': v.get('instance_id'), 'document': v.get('document'),
            'version': v.get('version'), 'last_seen': v['last_seen'],
            'shell_version': v.get('shell_version'), 'update_status': v.get('update_status'),
            'delivery_protocol': v.get('delivery_protocol'), 'pending_results': v.get('pending_results'),
            'foreground_events': v.get('foreground_events'),
            'update_error': v.get('update_error'), 'unsettled_write': service.unsettled_writes.get(k),
        } for k, v in service.extensions.items()],
        'pending_requests': len(service.pending),
    }


def _stop(service: Any, _p: dict[str, Any]):
    if service.shell_updater.busy:
        raise ValueError('Shell installation or recovery is active; wait before stopping')
    if service.python_executions.tasks:
        raise ValueError('Service has active Python executions; wait or cancel them before stopping')
    if service.pending or service.active_operations or service.jobs.tasks or any(v.get('updating') for v in service.extensions.values()):
        raise ValueError('Service has active EDA requests; wait before stopping')
    if service.unsettled_writes:
        raise ValueError('原 EDA 连接仍有结果待核对，请在“协作与任务”核对对应请求后重启后台。')
    asyncio.get_running_loop().call_later(.1, service.stop_event.set)
    return {'stopping': True}


def _logs(service: Any, p: dict[str, Any]):
    rows = list(service.store.logs)
    if p.get('query'):
        rows = [r for r in rows if p['query'].casefold() in json.dumps(r).casefold()]
    return {'entries': rows[-max(1, min(p.get('limit', 50), 200)):]}


def _features_list(service: Any, _p: dict[str, Any]):
    from .features import feature_states, load_flags
    return {'items': feature_states(service.settings.directory), 'flags': load_flags(service.settings.directory)}


def _features_set(service: Any, p: dict[str, Any]):
    from .features import FEATURES, feature_states, save_flags
    key = str(p.get('feature') or '')
    enabled = p.get('enabled')
    if key not in FEATURES:
        raise ValueError(f'未知的实验性功能：{key}')
    if type(enabled) is not bool:
        raise ValueError('enabled 必须为布尔值')
    if not enabled:
        service._teardown_feature(key)
    flags = save_flags(service.settings.directory, {key: enabled})
    items = feature_states(service.settings.directory)
    service.store.log('feature.toggled', feature=key, enabled=enabled)
    service.workbench_registry.broadcast_features(flags)
    return {
        'feature': key,
        'enabled': enabled,
        'flags': flags,
        'items': items,
        'mcp_note': '界面与后台已立即生效；已连接的 MCP 客户端可能需要刷新或重连以同步工具列表。',
    }


async def _observability(service: Any, p: dict[str, Any], mode: str):
    service.telemetry.recover()
    if mode == 'trace':
        return await asyncio.to_thread(service.history.trace, p)
    if mode == 'export':
        return await asyncio.to_thread(service.history.export, p)
    return await asyncio.to_thread(service.history.query, p, events=mode == 'events')


async def _artifact_export(service: Any, p: dict[str, Any]):
    from .artifact_access import export_artifact
    return await asyncio.to_thread(export_artifact, service.settings.directory, p['id'])


def _artifact_slice(service: Any, p: dict[str, Any]):
    from .responses import slice_artifact
    return slice_artifact(service.store, p['id'], p.get('path'), p.get('offset', 0), p.get('limit', 50), p.get('mode', 'value'))


async def _workflow_run(service: Any, p: dict[str, Any]):
    from .sequences import run
    return await run(service, p)


def _prepare_workflow_job(_service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from .sequences import validate
    return validate(p)


def _job_status(service: Any, p: dict[str, Any]):
    from .drc_workflows import schedule_late_pcb_drc
    from .schematic_snapshot_jobs import attach_host_receipt
    status = service.jobs.status(p['job_id'])
    if status.get('operation') == 'pcb.drc':
        schedule_late_pcb_drc(service, p['job_id'])
    if status.get('operation') == SEMANTIC_SNAPSHOT:
        return attach_host_receipt(service, status)
    return status


def _update_status(service: Any, _p: dict[str, Any]):
    service.shell_updater.feed.runtime_feed = service.runtime_feed
    return {
        **service.runtime_feed.summary(),
        'github': service.github.status,
        'shell': service.shell_updater.summary(),
        'sync_shell': service.sync_shell,
        'sessions': [{
            'id': k,
            **{field: v.get(field) for field in ['version', 'shell_version', 'eda_version', 'runtime_hash', 'instance_id',
               'update_status', 'update_state', 'update_error', 'failed_hash']},
            'active_operations': service.active_operations.get(k, 0),
        } for k, v in service.extensions.items()],
    }


async def _sync_extensions(service, parameters):
    if not service.extensions:
        raise ValueError('请先连接 EDA 插件。')
    if service.unsettled_writes or service.pending or service.active_operations or service.jobs.tasks or service.shell_updater.busy:
        raise ValueError('尚有任务或写入等待确认，请在空闲时同步。')
    if not service.runtime_feed.read():
        raise ValueError('本机插件发布清单不可用。')
    for sid in tuple(service.extensions):
        await service.offer_update(sid)
    result = _update_status(service, parameters)
    target = result['published']
    current = result['sessions'] and target and all(
        s['update_status'] == 'current' and not s.get('update_error')
        and s['version'] == s['shell_version'] == target['version'] and s['runtime_hash'] == target['sha256']
        for s in result['sessions'])
    result['message'] = '插件外壳与运行代码已同步。' if current else '正在核对插件状态，请留意外壳与运行代码的版本。'
    return result


def _update_shell(service: Any, p: dict[str, Any], operation: str):
    service.shell_updater.feed.runtime_feed = service.runtime_feed
    if p.get('expected_sha256'):
        publication = service.shell_updater.feed.read()
        if (not publication or publication['sha256'] != p['expected_sha256'] or service.shell_updater.busy):
            raise ValueError('外壳发布或安装状态已变化，请重新检查。')
    return service.shell_updater.begin(
        p['session'],
        reload=operation != 'update.shell.apply',
        test_rollback=operation.endswith('.rollback_test'),
    )


def _pairing_open(service: Any, p: dict[str, Any]):
    result = service.pairing_window.open(p.get('ttl_seconds', 120))
    service.store.log('pairing.opened')
    return result


def _coordination_status(service: Any, _p: dict[str, Any]):
    return {
        **service.coordinator.snapshot(),
        'blocks': [
            {**b, 'action': b.get('action') or service.host_receipts.block_action(b)}
            for b in service.store.host_blocks()
        ],
    }


async def _reconcile_navigation(service: Any, p: dict[str, Any]):
    from .navigation_recovery import reconcile
    return await reconcile(service, p)


async def _reconcile_check(service: Any, p: dict[str, Any]):
    from .check_recovery import reconcile
    return await reconcile(service, p)


def _coordination_resolve(service: Any, p: dict[str, Any]):
    if p.get('acknowledge') is not True:
        raise ValueError('必须明确确认已人工核对图纸；解除阻塞不会撤回已有写入')
    all_blocks = service.store.host_blocks()
    if p.get('request_id'):
        blocks = [b for b in all_blocks if b['request_id'] == p['request_id']]
    elif p.get('project_id'):
        blocks = [b for b in all_blocks if b.get('project_id') == p['project_id']]
        if len(blocks) != 1:
            raise ValueError('请指定唯一的未决操作 request_id，不能批量解除阻塞')
    else:
        raise ValueError('必须指定核对过的未决操作 request_id')
    if any(b['session'] in service.extensions for b in blocks):
        raise ValueError('原 EDA 连接仍有未结束的操作，不能解除阻塞')
    if any(o.get('project_id') == b.get('project_id') for o in service.coordinator.snapshot()['active'] for b in blocks):
        raise ValueError('该工程仍有运行中的操作，请等待结束')
    for block in blocks:
        service.store.resolve_host_block(
            block['request_id'],
            {'method': 'operator-reviewed', 'client': p.get('_client'), 'note': str(p.get('note', ''))[:500]},
        )
        stale = service.unsettled_writes.get(block['session'])
        if stale and stale['request_id'] == block['request_id']:
            service.unsettled_writes.pop(block['session'])
    return {'resolved': len(blocks)}


async def _document_claim(service: Any, p: dict[str, Any]):
    if p.get('session') not in service.extensions:
        raise ValueError('Select a connected EDA instance')
    return await service.coordinator.claim(
        p['session'], p.get('project_id'), p.get('document_id'),
        p.get('_client'), p.get('ttl_seconds', 120),
    )


async def _workbench_navigate(service: Any, p: dict[str, Any]):
    from .features import FEATURES, feature_for_navigate_params
    nav_keys = {'page', 'sidebar_collapsed', 'note', 'expected_revision'} | {
        field for spec in FEATURES.values() for field in spec.workbench_navigate_fields
    }
    nav_params = {k: v for k, v in p.items() if k in nav_keys}
    field_spec = feature_for_navigate_params({k: v for k, v in nav_params.items() if k != 'page'})
    if field_spec is not None and nav_params.get('page') not in (None, *field_spec.ui_pages):
        raise ValueError(f'{field_spec.title}视口操作仅适用于{field_spec.title}页面')
    return await service.workbench_registry.call_command(
        p.get('workbench_id'),
        'navigate',
        nav_params,
        level='L1',
        caller=p.get('_client') or {},
        expected_revision=p.get('expected_revision'),
    )


def _prepare_recovery_plan(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from .recovery_plans import prepare_target
    return prepare_target(service.workflows, p)


async def _recovery_plan(service: Any, p: dict[str, Any]):
    from .recovery_plans import recovery_plan
    return await recovery_plan(service.workflows, p)


async def _python_info(_service: Any, _p: dict[str, Any]):
    from .python_runtime import runtime_info
    return await asyncio.to_thread(runtime_info)


def build_routes() -> tuple[RpcRoute, ...]:
    return (
        # Service control, diagnostics, dashboard & feature flags
        RpcRoute('status', _status, scope='local', is_read=True),
        RpcRoute('stop', _stop, scope='local'),
        RpcRoute('logs', _logs, scope='local', is_read=True),
        RpcRoute('artifact', lambda svc, p: svc.store.read(p['id'], p.get('section', ''), p.get('offset', 0), p.get('limit', 50)), scope='local', is_read=True),
        RpcRoute('artifact.slice', _artifact_slice, scope='local', is_read=True),
        RpcRoute('artifact.export', _artifact_export, scope='local', is_read=True),
        RpcRoute('dashboard.state', _dashboard_state, scope='local', is_read=True),
        RpcRoute('features.list', _features_list, scope='local', is_read=True),
        RpcRoute('features.set', _features_set, scope='local'),
        # Pairing
        RpcRoute('pairing.open', _pairing_open, scope='local'),
        RpcRoute('pairing.close', lambda svc, _p: svc.pairing_window.close(), scope='local'),
        # Coordination & document leases
        RpcRoute('coordination.status', _coordination_status, scope='local', is_read=True),
        RpcRoute('coordination.reconcile_navigation', _reconcile_navigation, scope='local'),
        RpcRoute('coordination.reconcile_check', _reconcile_check, scope='local'),
        RpcRoute('coordination.resolve', _coordination_resolve, scope='local'),
        RpcRoute('document.claim', _document_claim, scope='local'),
        RpcRoute('document.renew', lambda svc, p: svc.coordinator.renew(p['lease_id'], p.get('_client'), p.get('ttl_seconds')), scope='local'),
        RpcRoute('document.release', lambda svc, p: svc.coordinator.release(p['lease_id'], p.get('_client')), scope='local'),
        # Jobs & bounded workflow sequences
        RpcRoute('job.submit', lambda svc, p: svc.jobs.submit(p['operation'], p['parameters'], client=p.get('_client')), scope='local', blocked_during_shell_maintenance=True),
        RpcRoute('job.status', _job_status, scope='local', is_read=True),
        RpcRoute('job.cancel', lambda svc, p: svc.jobs.cancel(p['job_id'], client=p.get('_client')), scope='local'),
        RpcRoute('job.steps', lambda svc, p: svc.store.job_steps(p['job_id']), scope='local', is_read=True),
        RpcRoute('workflow.run', _workflow_run, scope='document', job_capable=True, prepare_job=_prepare_workflow_job),
        # Extension runtime & shell maintenance
        RpcRoute('update.sync', _sync_extensions, scope='local', blocked_during_shell_maintenance=True),
        RpcRoute('update.status', _update_status, scope='local', is_read=True),
        RpcRoute('update.shell.apply', lambda svc, p: _update_shell(svc, p, 'update.shell.apply'), scope='local'),
        RpcRoute('update.shell.reload', lambda svc, p: _update_shell(svc, p, 'update.shell.reload'), scope='local'),
        RpcRoute('update.shell.rollback_test', lambda svc, p: _update_shell(svc, p, 'update.shell.rollback_test'), scope='local'),
        RpcRoute('update.shell.selftest', lambda svc, p: svc.shell_updater.begin_selftest(p['session']), scope='local'),
        # Observability, telemetry & storage
        RpcRoute('observability.query', lambda svc, p: _observability(svc, p, 'query'), scope='local', is_read=True),
        RpcRoute('observability.events', lambda svc, p: _observability(svc, p, 'events'), scope='local', is_read=True),
        RpcRoute('observability.trace', lambda svc, p: _observability(svc, p, 'trace'), scope='local', is_read=True),
        RpcRoute('observability.export', lambda svc, p: _observability(svc, p, 'export'), scope='local', is_read=True),
        RpcRoute('performance.read', lambda svc, p: asyncio.to_thread(svc.telemetry.read_readonly, **{k: v for k, v in p.items() if k in {'job_id', 'trace_id', 'stage', 'offset', 'limit'}}), scope='local', is_read=True),
        RpcRoute('storage.usage', lambda svc, _p: asyncio.to_thread(svc.store.storage_usage_readonly), scope='local', is_read=True),
        # Desktop workbench collaboration
        RpcRoute('workbench.instances', lambda svc, _p: svc.workbench_registry.list_instances(), scope='local', is_read=True),
        RpcRoute('workbench.state', lambda svc, p: svc.workbench_registry.get_state(p.get('workbench_id'), include_proposals=bool(p.get('include_proposals', True))), scope='local', is_read=True),
        RpcRoute('workbench.capture', lambda svc, p: svc.workbench_registry.call_command(
            p.get('workbench_id'), 'capture',
            {'target': p.get('target', 'window'), 'max_width': p.get('max_width', 1440)},
            level='L0', caller=p.get('_client') or {},
        ), scope='local', is_read=True),
        RpcRoute('workbench.navigate', _workbench_navigate, scope='local'),
        RpcRoute('workbench.propose', lambda svc, p: svc.workbench_registry.create_proposal(
            kind=str(p.get('kind') or 'review'), title=str(p['title']), summary=str(p['summary']),
            payload=p.get('payload'), plan_id=p.get('plan_id'),
            caller=p.get('_client') or {}, workbench_id=p.get('workbench_id'),
        ), scope='local'),
        RpcRoute('workbench.proposal_decide', lambda svc, p: svc.workbench_registry.decide_proposal(
            str(p['proposal_id']), str(p['decision']), note=str(p.get('note') or ''), actor=p.get('_client'),
        ), scope='local'),
        # Recovery plans
        RpcRoute('recovery.plan', _recovery_plan, scope='session', skip_auto_activate=True, prepare=_prepare_recovery_plan),
        # Backend-owned Python executor
        RpcRoute('python.info', _python_info, scope='local', is_read=True),
        RpcRoute('python.preflight', lambda svc, p: svc.python_executions.preflight(p, p.get('_client')), scope='local', is_read=True),
        RpcRoute('python.submit', lambda svc, p: svc.python_executions.submit(p, p.get('_client')), scope='local', blocked_during_shell_maintenance=True),
        RpcRoute('python.status', lambda svc, p: svc.python_executions.status(p['execution_id'], p.get('_client')), scope='local', is_read=True),
        RpcRoute('python.cancel', lambda svc, p: svc.python_executions.cancel(p['execution_id'], p.get('_client')), scope='local'),
    )


ROUTES = build_routes()
