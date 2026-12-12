"""Desktop UI page & collaboration plugin contract for modular workbench capabilities."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class DesktopPagePlugin:
    """Self-contained descriptor for an optional or modular workbench page."""

    page_key: str
    title: str
    subtitle: str
    icon: str
    feature_key: str | None = None
    rpc_prefixes: tuple[str, ...] = ()
    read_operations: frozenset[str] = frozenset()
    use_scroll_area: bool = False
    create_widget: Callable[[Any], Any] | None = None
    on_enter: Callable[[Any], None] | None = None
    on_context_update: Callable[[Any, bool, list[dict]], None] | None = None
    ui_state: Callable[[Any], dict | None] | None = None
    handle_result: Callable[[Any, str, Any, dict], None] | None = None
    handle_error: Callable[[Any, str, str, dict | None], None] | None = None
    handle_capture: Callable[[Any, str, int], Any] | None = None
    handle_navigate: Callable[[Any, Any, dict], str | None] | None = None
    filter_proposal: Callable[[Any, dict], bool] | None = None
    proposal_approve_label: Callable[[dict], str | None] | None = None
    coalesce_busy: Callable[[Any, str, dict], bool] | None = None
    capture_targets: tuple[str, ...] = ()
    navigate_fields: tuple[str, ...] = ()

    def owns_operation(self, operation: str) -> bool:
        return bool(self.rpc_prefixes) and any(operation.startswith(prefix) for prefix in self.rpc_prefixes)
