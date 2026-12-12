"""Self-contained CapabilityModule entrypoint for Board Lab."""
from __future__ import annotations

from ..capability_module import CapabilityModule
from ..features import BOARD_LAB_FEATURE
from .desktop_plugin import build_desktop_plugin
from .mcp_tools import register as register_mcp
from .rpc import READ_OPERATIONS, register_backend, teardown_backend

BOARD_LAB_MODULE = CapabilityModule(
    key='board_lab',
    feature=BOARD_LAB_FEATURE,
    register_backend=register_backend,
    teardown_backend=teardown_backend,
    register_mcp=register_mcp,
    desktop_plugin_factory=build_desktop_plugin,
    read_operations=READ_OPERATIONS,
)
