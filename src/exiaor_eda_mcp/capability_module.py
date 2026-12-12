"""Declarative capability module contract for vertical feature slices."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .features import FeatureSpec


@dataclass(frozen=True)
class CapabilityModule:
    """Self-contained vertical feature slice registered with core registries."""

    key: str
    feature: FeatureSpec | None = None
    register_backend: Callable[[Any], None] | None = None
    teardown_backend: Callable[[Any], None] | None = None
    register_mcp: Callable[[Any, Any, Any], None] | None = None
    desktop_plugin_factory: Callable[[], Any] | None = None
    read_operations: frozenset[str] = frozenset()
