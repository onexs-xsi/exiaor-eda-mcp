"""Shared operation scopes for the native workbench, independent of polling."""

from .modules import module_read_operations
from .rpc_routes import core_read_operations

STATE_READS = frozenset({'dashboard.state', 'backend.status'})
BACKEND_ACTIONS = frozenset({'backend.connect', 'backend.start', 'backend.stop', 'backend.restart', 'backend.switch', 'desktop.update', 'github.download', 'update.sync', 'update.shell.apply', 'desktop.update_all'})
PAIRING_ACTIONS = frozenset({'pairing.open', 'pairing.close'})
DOCUMENT_ACTIONS = frozenset({'documents.activate', 'documents.close', 'document.claim', 'document.renew', 'document.release'})
RECOVERY_ACTIONS = frozenset({'coordination.resolve', 'coordination.reconcile_check', 'coordination.reconcile_navigation'})
READS = (STATE_READS
         | frozenset({'desktop.check_update', 'github.check'})
         | core_read_operations()
         | module_read_operations())


def is_read(operation: str) -> bool:
    return operation in READS or operation.startswith('observability.')


def conflicts(operation: str, busy: set[str]) -> bool:
    if operation in busy:
        return True
    if is_read(operation):
        return False
    if busy & BACKEND_ACTIONS:
        return True
    if operation in BACKEND_ACTIONS:
        return any(not is_read(item) for item in busy)
    return any(operation in group and busy & group
               for group in (PAIRING_ACTIONS, DOCUMENT_ACTIONS, RECOVERY_ACTIONS))


def action_state(widget, *, available: bool, busy: bool = False, reason: str = ''):
    """Keep labels/geometry stable; pending is a distinct visual and accessible state."""
    widget.setEnabled(bool(available and not busy))
    if widget.property('pending') != busy:
        widget.setProperty('pending', busy)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
    description = '正在执行，请勿重复提交。' if busy else reason if not available else ''
    widget.setToolTip(description)
    widget.setAccessibleDescription(description)
