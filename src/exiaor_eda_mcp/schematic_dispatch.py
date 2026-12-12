"""Small registry for the schematic-focused workflows, inside service coordination."""
import importlib
import inspect
# Explicit imports keep the modules discoverable by the frozen Windows build.
from . import (review_followup, project_connectivity, schematic_documents, cbb_workflows,
               connected_workflows, local_cleanup_workflows, symbol_edit_workflows, schematic_blocks,
               schematic_auto_workflows, native_svg_capture, schematic_replacement, schematic_snapshot_jobs)

HANDLERS = {
    'schematic.visual.export': ('native_svg_capture', 'capture_export_view'),
    'schematic.auto.plan': ('schematic_auto_workflows','auto_plan'),
    'schematic.auto.apply': ('schematic_auto_workflows','auto_apply'),
    'schematic.auto.view': ('schematic_auto_workflows','capture_layout_view'),
    'schematic.auto.compare': ('schematic_auto_workflows','compare_layout_views'),
    'schematic.block.plan': ('schematic_blocks','block_plan'),
    'design.compare': ('review_followup', 'compare_saved'),
    'design.focus': ('review_followup', 'focus_finding'),
    'schematic.project_index': ('project_connectivity', 'capture_index'),
    'schematic.project_query': ('project_connectivity', 'query_saved'),
    'schematic.part_inventory': ('schematic_snapshot_jobs', 'capture_part_inventory'),
    schematic_snapshot_jobs.SEMANTIC_SNAPSHOT: ('schematic_snapshot_jobs', 'run_semantic_snapshot'),
    'schematic.export': ('schematic_documents', 'export_schematic'),
    'schematic.page.manage': ('schematic_documents', 'manage_page'),
    'cbb.search': ('cbb_workflows', 'cbb_search'),
    'cbb.inspect': ('cbb_workflows', 'cbb_inspect'),
    'cbb.plan': ('cbb_workflows', 'cbb_plan'),
    'cbb.apply': ('cbb_workflows', 'cbb_apply'),
    'schematic.connected.plan': ('connected_workflows', 'connected_plan'),
    'schematic.connected.apply': ('connected_workflows', 'connected_apply'),
    'schematic.component_replace.plan': ('schematic_replacement', 'replacement_plan'),
    'schematic.component_replace.apply': ('schematic_replacement', 'replacement_apply'),
    'schematic.cleanup.plan': ('local_cleanup_workflows', 'local_cleanup_plan'),
    'schematic.cleanup.apply': ('local_cleanup_workflows', 'local_cleanup_apply'),
    'library.symbol_inspect': ('symbol_edit_workflows', 'inspect'),
    'library.symbol_edit_plan': ('symbol_edit_workflows', 'plan'),
    'library.symbol_edit_apply': ('symbol_edit_workflows', 'apply'),
}


async def dispatch(w, operation, p):
    module, name = HANDLERS[operation]
    result = getattr(importlib.import_module('.'+module, __package__), name)(w, p)
    return await result if inspect.isawaitable(result) else result
