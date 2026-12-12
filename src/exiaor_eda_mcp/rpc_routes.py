"""Static PyInstaller-safe aggregation of all core backend RPC routes."""
from __future__ import annotations

from . import rpc_routes_core, rpc_routes_eda, rpc_routes_library, rpc_routes_workflows
from .rpc_router import RpcRoute, RpcRouter

CORE_ROUTES: tuple[RpcRoute, ...] = (
    *rpc_routes_core.ROUTES,
    *rpc_routes_eda.ROUTES,
    *rpc_routes_library.ROUTES,
    *rpc_routes_workflows.ROUTES,
)


def register_core_routes(router: RpcRouter) -> None:
    router.register_many(CORE_ROUTES)


def core_job_operations() -> frozenset[str]:
    return frozenset(route.operation for route in CORE_ROUTES if route.job_capable)


def core_read_operations() -> frozenset[str]:
    return frozenset(route.operation for route in CORE_ROUTES if route.is_read)
