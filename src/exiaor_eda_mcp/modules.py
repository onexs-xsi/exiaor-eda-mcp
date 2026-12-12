"""Static PyInstaller-safe registry of vertical capability modules."""
from __future__ import annotations

from .board_lab.module import BOARD_LAB_MODULE
from .capability_module import CapabilityModule

# Static registration avoids dynamic directory scanning so frozen bundles never drop modules.
CAPABILITY_MODULES: tuple[CapabilityModule, ...] = (
    BOARD_LAB_MODULE,
)


def iter_modules() -> tuple[CapabilityModule, ...]:
    return CAPABILITY_MODULES


def module_by_key(key: str) -> CapabilityModule | None:
    for mod in CAPABILITY_MODULES:
        if mod.key == key:
            return mod
    return None


def desktop_plugins() -> tuple:
    return tuple(
        mod.desktop_plugin_factory()
        for mod in CAPABILITY_MODULES
        if mod.desktop_plugin_factory is not None
    )


def module_read_operations() -> frozenset[str]:
    ops: set[str] = set()
    for mod in CAPABILITY_MODULES:
        ops.update(mod.read_operations)
    return frozenset(ops)
