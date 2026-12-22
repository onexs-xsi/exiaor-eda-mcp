"""Declarative RPC route table replacing hardcoded operation dispatch & whitelists."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
from typing import Any, Callable, Literal

RouteScope = Literal['local', 'session', 'document', 'project', 'schematic']


@dataclass(frozen=True)
class RpcRoute:
    operation: str
    handler: Callable[[Any, dict[str, Any]], Any]
    feature: str | None = None
    scope: RouteScope = 'local'
    is_read: bool = False
    job_capable: bool = False
    blocked_during_shell_maintenance: bool = False
    skip_auto_activate: bool | Callable[[dict[str, Any]], bool] = False
    allow_host_block: bool = False
    require_schematic: bool | Callable[[dict[str, Any]], bool] = False
    explicit_project: bool | Callable[[dict[str, Any]], bool] = False
    project_scope_fn: Callable[[dict[str, Any]], bool] | None = None
    bounded_plan_operation: str | Callable[[dict[str, Any]], str | None] | None = None
    prepare: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = None
    prepare_job: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = None
    library_job_project: bool = False


class RpcRouter:
    """Registry of declarative RPC routes with scope/read/job/prepare metadata."""

    def __init__(self):
        self._routes: dict[str, RpcRoute] = {}

    def register(self, route: RpcRoute) -> None:
        if route.operation in self._routes:
            raise ValueError(f'Duplicate RPC route: {route.operation}')
        self._routes[route.operation] = route

    def register_many(self, routes: tuple[RpcRoute, ...] | list[RpcRoute]) -> None:
        for route in routes:
            self.register(route)

    def get(self, operation: str) -> RpcRoute | None:
        return self._routes.get(operation)

    def __contains__(self, operation: str) -> bool:
        return operation in self._routes

    def is_local(self, operation: str) -> bool:
        route = self._routes.get(operation)
        return route is not None and route.scope == 'local'

    def is_project_scope(self, operation: str, params: dict[str, Any] | None = None) -> bool:
        route = self._routes.get(operation)
        if route is None:
            return False
        if route.scope == 'project':
            return True
        if params is not None and route.project_scope_fn is not None:
            return bool(route.project_scope_fn(params))
        return False

    def requires_schematic(self, operation: str, params: dict[str, Any] | None = None) -> bool:
        route = self._routes.get(operation)
        if route is None:
            return False
        if route.scope == 'schematic':
            return True
        req = route.require_schematic
        if callable(req):
            return bool(req(params)) if params is not None else False
        return bool(req)

    def uses_explicit_project(self, operation: str, params: dict[str, Any]) -> bool:
        route = self._routes.get(operation)
        if route is None:
            return False
        exp = route.explicit_project
        return bool(exp(params)) if callable(exp) else bool(exp)

    def skip_auto_activate(self, operation: str, params: dict[str, Any] | None = None) -> bool:
        route = self._routes.get(operation)
        rule = route.skip_auto_activate if route else False
        return rule(params or {}) if callable(rule) else rule

    def allows_host_block(self, operation: str) -> bool:
        route = self._routes.get(operation)
        return route is not None and route.allow_host_block

    def blocked_during_shell_maintenance(self, operation: str) -> bool:
        route = self._routes.get(operation)
        return route is not None and route.blocked_during_shell_maintenance

    def bounded_plan_operation(self, operation: str, params: dict[str, Any]) -> str | None:
        route = self._routes.get(operation)
        if route is None or route.bounded_plan_operation is None:
            return None
        spec = route.bounded_plan_operation
        return spec(params) if callable(spec) else spec

    def prepare_params(self, service: Any, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        route = self._routes.get(operation)
        if route is not None and route.prepare is not None:
            return route.prepare(service, params)
        return params

    def prepare_job_params(self, service: Any, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        route = self._routes.get(operation)
        if route is not None and route.prepare_job is not None:
            return route.prepare_job(service, params)
        return params

    def prepare_library_job_project(self, service: Any, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        route = self._routes.get(operation)
        if route is not None and route.library_job_project and route.prepare is not None:
            updated = route.prepare(service, params)
            return {**updated, 'project_id': 'library:' + updated['library_uuid']}
        return params

    def job_operations(self) -> set[str]:
        return {op for op, route in self._routes.items() if route.job_capable}

    def read_operations(self) -> frozenset[str]:
        return frozenset(op for op, route in self._routes.items() if route.is_read)

    def feature_of(self, operation: str) -> str | None:
        route = self._routes.get(operation)
        return route.feature if route is not None else None

    def routes(self) -> dict[str, RpcRoute]:
        return dict(self._routes)

    async def invoke(self, service: Any, operation: str, params: dict[str, Any]) -> Any:
        route = self._routes.get(operation)
        if route is None:
            raise KeyError(operation)
        result = route.handler(service, params)
        if inspect.isawaitable(result):
            return await result
        return result
