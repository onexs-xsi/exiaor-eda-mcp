"""Declarative backend RPC routes delegating to Workflows.dispatch()."""
from __future__ import annotations

from typing import Any

from .rpc_router import RpcRoute


def _wf(operation: str):
    return lambda svc, p, op=operation: svc.workflows.dispatch(op, p)


def _prep_component_search_more(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from . import component_selection
    state = component_selection.load_cursor(service.store, p)
    return {**p, 'library_uuid': state['query'].get('library_uuid', '')}


def _prep_pcb_drc_job(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    session = p.get('session')
    return {**p, 'project_id': service.target_project(session, p)}


def build_routes() -> tuple[RpcRoute, ...]:
    return (
        # Component search, placement & pin NC
        RpcRoute('component.inspect_instance', _wf('component.inspect_instance'), scope='document', skip_auto_activate=True),
        RpcRoute('component.search', _wf('component.search'), scope='session'),
        RpcRoute('component.search_more', _wf('component.search_more'), scope='session', prepare=_prep_component_search_more),
        RpcRoute('component.place', _wf('component.place'), scope='document', job_capable=True),
        RpcRoute('component.pin_no_connect', _wf('component.pin_no_connect'), scope='document'),
        # PCB planning, routing, copper, outline, placement, text, DRC & visual review
        RpcRoute('pcb.copper_plan', _wf('pcb.copper_plan'), scope='document'),
        RpcRoute('pcb.ground_plan', _wf('pcb.ground_plan'), scope='document', job_capable=True),
        RpcRoute('pcb.copper_apply', _wf('pcb.copper_apply'), scope='document', job_capable=True),
        RpcRoute('pcb.drc', _wf('pcb.drc'), scope='document', job_capable=True, prepare_job=_prep_pcb_drc_job),
        RpcRoute('pcb.routing_plan', _wf('pcb.routing_plan'), scope='document', job_capable=True,
                 skip_auto_activate=True),
        RpcRoute('pcb.routing_apply', _wf('pcb.routing_apply'), scope='document', job_capable=True),
        RpcRoute('pcb.visual_review', _wf('pcb.visual_review'), scope='document', job_capable=True,
                 skip_auto_activate=lambda p: p.get('mode') == 'saved_layout'),
        RpcRoute('pcb.placement_optimize', _wf('pcb.placement_optimize'), scope='document', job_capable=True,
                 skip_auto_activate=lambda p: p.get('mode') in ('preserve_fixed','compact_board')),
        RpcRoute('pcb.text_plan', _wf('pcb.text_plan'), scope='document', job_capable=True),
        RpcRoute('pcb.text_apply', _wf('pcb.text_apply'), scope='document', job_capable=True),
        RpcRoute('pcb.scene', _wf('pcb.scene'), scope='document', job_capable=True),
        RpcRoute('pcb.outline_plan', _wf('pcb.outline_plan'), scope='document'),
        RpcRoute('pcb.outline_apply', _wf('pcb.outline_apply'), scope='document'),
        RpcRoute('pcb.placement_plan', _wf('pcb.placement_plan'), scope='document'),
        RpcRoute('pcb.placement_apply', _wf('pcb.placement_apply'), scope='document', job_capable=True,
                 skip_auto_activate=True),
        # Network markers & document backup/restore/text patch
        RpcRoute('netlabel.place', _wf('netlabel.place'), scope='document'),
        RpcRoute('netlabel.modify', _wf('netlabel.modify'), scope='document'),
        RpcRoute('document.backup', _wf('document.backup'), scope='document'),
        RpcRoute('document.restore', _wf('document.restore'), scope='document'),
        RpcRoute('document.text_patch', _wf('document.text_patch'), scope='document'),
        # UI recovery
        RpcRoute('ui.recover_progress', _wf('ui.recover_progress'), scope='document', skip_auto_activate=True),
        # Visual review, viewport images, text & port layout
        RpcRoute('visual.review', _wf('visual.review'), scope='document', job_capable=True),
        RpcRoute('visual.image', _wf('visual.image'), scope='document',
                 skip_auto_activate=lambda p: p.get('capture_mode') == 'geometry'),
        RpcRoute('visual.plan', _wf('visual.plan'), scope='document', job_capable=True),
        RpcRoute('visual.apply', _wf('visual.apply'), scope='document', job_capable=True),
        RpcRoute('visual.port_plan', _wf('visual.port_plan'), scope='document', job_capable=True),
        RpcRoute('visual.port_apply', _wf('visual.port_apply'), scope='document', job_capable=True),
        # Unconnected schematic packing layout
        RpcRoute('layout.plan', _wf('layout.plan'), scope='document'),
        RpcRoute('layout.apply', _wf('layout.apply'), scope='document'),
        # Circuit workflow
        RpcRoute('circuit.plan', _wf('circuit.plan'), scope='document',
                 skip_auto_activate=lambda p: isinstance(p.get('spec'), dict)
                 and p['spec'].get('mode') in ('convert_named_wires', 'verify_named_wires')),
        RpcRoute('circuit.apply', _wf('circuit.apply'), scope='document', job_capable=True,
                 skip_auto_activate=lambda p: p.get('phase') == 'convert_named_wires'),
        RpcRoute('circuit.refine', _wf('circuit.refine'), scope='document', job_capable=True),
        RpcRoute('circuit.finalize', _wf('circuit.finalize'), scope='document', job_capable=True),
        RpcRoute('circuit.verify', _wf('circuit.verify'), scope='document', job_capable=True),
    )


ROUTES = build_routes()
