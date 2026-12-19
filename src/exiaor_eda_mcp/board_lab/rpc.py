"""Declarative backend RPC routes, proposal handlers, and teardown for Board Lab."""
from __future__ import annotations

from typing import Any

from ..rpc_router import RpcRoute

FEATURE_KEY = 'board_lab'


def _get_board_lab(service: Any):
    instance = service.module_state.get('board_lab')
    if instance is None:
        from .service import BoardLabService
        instance = BoardLabService(service)
        service.module_state['board_lab'] = instance
    return instance


def _get_routing_experiments(service: Any):
    instance = service.module_state.get('routing_experiments')
    if instance is None:
        from .route_experiment_service import RoutingExperiments
        instance = RoutingExperiments(_get_board_lab(service))
        service.module_state['routing_experiments'] = instance
    return instance


async def _issue_changes(service: Any, p: dict):
    from .review import issue_changes
    return await issue_changes(_get_board_lab(service), p)


def _map_notes(service: Any, p: dict, *, view_only: bool = False):
    from .review import notes
    return notes(_get_board_lab(service), {**p, 'action': 'list'} if view_only else p)


def _set_label(service: Any, p: dict):
    from .workspace import set_label
    return set_label(_get_board_lab(service), p)


def _mirror_lifecycle(service: Any, p: dict):
    from .workspace import mirror_lifecycle
    return mirror_lifecycle(_get_board_lab(service), p)


async def _review_page(service, p):
    from .review_export import review_page
    return await review_page(_get_board_lab(service), p)


def build_routes() -> tuple[RpcRoute, ...]:
    def local(op: str, handler, *, is_read: bool = False, blocked_shell: bool = False) -> RpcRoute:
        return RpcRoute(
            operation=op,
            handler=handler,
            feature=FEATURE_KEY,
            scope='local',
            is_read=is_read,
            blocked_during_shell_maintenance=blocked_shell,
        )

    routes: list[RpcRoute] = [
        local('board_lab.submit', lambda svc, p: _get_board_lab(svc).submit(p), blocked_shell=True),
        RpcRoute(
            operation='board_lab.mirror',
            handler=lambda svc, p: _get_board_lab(svc).mirror(p),
            feature=FEATURE_KEY,
            scope='document',
            job_capable=True,
            skip_auto_activate=True,
        ),
        local('board_lab.header', lambda svc, p: _get_board_lab(svc).header(p['mirror_id'], p.get('branch_id')), is_read=True),
        local('board_lab.features', lambda svc, p: _get_board_lab(svc).features(p), is_read=True),
        local('board_lab.summaries', lambda svc, p: _get_board_lab(svc).summaries(p), is_read=True),
        local('board_lab.writeback.plan', lambda svc, p: _get_board_lab(svc).writeback.plan(p), is_read=True),
        local('board_lab.writeback.submit', lambda svc, p: _get_board_lab(svc).writeback.propose(p)),
        local('board_lab.writeback.status', lambda svc, p: _get_board_lab(svc).writeback.read_status(p), is_read=True),
        local('board_lab.writeback.history', lambda svc, p: _get_board_lab(svc).writeback.history(p), is_read=True),
        local('board_lab.writeback.recovery', lambda svc, p: _get_board_lab(svc).writeback.recovery(p)),
        RpcRoute(
            operation='board_lab.writeback.restore',
            handler=lambda svc, p: _get_board_lab(svc).writeback.restore(p),
            feature=FEATURE_KEY,
            scope='document',
            job_capable=True,
            skip_auto_activate=True,
        ),
        RpcRoute(
            operation='board_lab.writeback.apply',
            handler=lambda svc, p: _get_board_lab(svc).writeback.execute(p),
            feature=FEATURE_KEY,
            scope='document',
            job_capable=True,
            skip_auto_activate=True,
        ),
        local('board_lab.review_page', _review_page, is_read=True),
        local('board_lab.issue_changes', _issue_changes, is_read=True),
        local('board_lab.map_notes', lambda svc, p: _map_notes(svc, p, view_only=False)),
        local('board_lab.map_notes.view', lambda svc, p: _map_notes(svc, p, view_only=True), is_read=True),
        local('board_lab.metrics', lambda svc, p: _get_board_lab(svc).workspace.metrics(p), is_read=True),
        local('board_lab.diff', lambda svc, p: _get_board_lab(svc).workspace.compare(p), is_read=True),
        local('board_lab.label', _set_label),
        local('board_lab.mirror_lifecycle', _mirror_lifecycle),
        local('board_lab.geometry', lambda svc, p: _get_board_lab(svc).edit('geometry', p)),
        local('board_lab.resources', lambda svc, p: _get_routing_experiments(svc).resources(p), is_read=True),
        local('board_lab.rules', lambda svc, p: _get_board_lab(svc).rules(p), is_read=True),
        local('board_lab.branches', lambda svc, p: _get_board_lab(svc).branches(
            p['mirror_id'], p.get('offset', 0), p.get('limit', 128), p.get('branch_id')), is_read=True),
        local('board_lab.candidate_history', lambda svc, p: _get_board_lab(svc).history.dispatch(p)),
        local('board_lab.explore', lambda svc, p: _get_board_lab(svc).explore(p)),
        local('board_lab.merge', lambda svc, p: _get_board_lab(svc).merge(p)),
        local('board_lab.apply_plan', lambda svc, p: _get_board_lab(svc).apply_plan(p)),
    ]

    for action in ('view', 'configure', 'start', 'cancel', 'pause', 'resume', 'compare'):
        routes.append(local(
            f'board_lab.experiment.{action}',
            lambda svc, p, act=action: _get_routing_experiments(svc).dispatch(act, p),
            is_read=action in {'view', 'compare'},
        ))
    for name in ('pours', 'clearance', 'exchange'):
        routes.append(local(
            f'board_lab.{name}',
            lambda svc, p, kind=name: _get_board_lab(svc).inspect(kind, p),
            is_read=name == 'pours',
        ))
    for name in ('place', 'route', 'repour'):
        routes.append(local(
            f'board_lab.{name}',
            lambda svc, p, kind=name: _get_board_lab(svc).edit(kind, p),
        ))
    for name in ('drc', 'score', 'compare', 'overlay'):
        routes.append(local(
            f'board_lab.{name}',
            lambda svc, p, kind=name: _get_board_lab(svc).analyze(kind, p),
            is_read=True,
        ))
    return tuple(routes)


ROUTES = build_routes()
READ_OPERATIONS = frozenset(route.operation for route in ROUTES if route.is_read) | frozenset({
    'board_lab.open',
    'board_lab.job_status',
})


def _validate_proposal(service: Any, existing: dict, decision: str, source_window: str | None) -> None:
    if (existing.get('kind') == 'board_lab_apply'
            and (existing.get('payload') or {}).get('scope') == 'local_simulation'
            and (not source_window or source_window != existing.get('workbench_id'))):
        raise ValueError('请在收到该离线提议的工作台内审批')


async def _on_proposal_decided(service: Any, existing: dict, decision: str, source_window: str | None) -> str | None:
    if existing.get('kind') in ('board_lab_native_write', 'board_lab_native_restore'):
        return await _get_board_lab(service).writeback.decide(existing, decision, source_window)


def register_backend(service: Any) -> None:
    service.rpc_router.register_many(ROUTES)
    service.workbench_registry.register_proposal_handler(
        ('board_lab_apply', 'board_lab_native_write', 'board_lab_native_restore'),
        validate=_validate_proposal,
        on_decide=_on_proposal_decided,
    )


def teardown_backend(service: Any) -> None:
    active_jobs = []
    for job_id, task in list(service.jobs.tasks.items()):
        if task.done():
            continue
        row = service.store.job(job_id) or {}
        if str(row.get('operation') or '').startswith('board_lab.'):
            active_jobs.append(job_id)
    if active_jobs:
        raise ValueError('请先停止正在运行的绘板实验室任务后再关闭「绘板实验室」。')
    experiments = service.module_state.get('routing_experiments')
    if experiments is not None and getattr(experiments, 'active', None):
        if any(not task.done() for task in experiments.active.values()):
            raise ValueError('请先停止正在运行的自动布线实验后再关闭「绘板实验室」。')
    service.module_state.pop('routing_experiments', None)
    service.module_state.pop('board_lab', None)
