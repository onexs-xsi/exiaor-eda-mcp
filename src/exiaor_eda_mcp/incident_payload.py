"""Fixed diagnostic fields with optional, separately validated manual content."""
from __future__ import annotations

from collections import deque
from datetime import date, datetime, timezone
from pathlib import Path
import platform
import re
import secrets
import sys

from . import __version__, incident_content
from .usage_identity import identifiers
from .usage_reporting import REVISION


COMPONENTS = frozenset('desktop backend mcp plugin updater'.split())
AREAS = frozenset(('startup overview documents tasks connection logs settings board update pairing '
                   'schematic pcb library automation transport storage other').split())
KINDS = frozenset('crash failure timeout unexpected performance suggestion'.split())
CODES = frozenset(('unknown timeout network permission missing invalid conflict busy cancelled dependency '
                   'unavailable protocol integrity memory internal').split())
OPERATIONS = frozenset(('unknown launch connect refresh open read write check export execute download '
                        'verify install sync switch configure search render close').split())
IMPACTS = ('minor', 'normal', 'blocker')
FREQUENCIES = ('once', 'sometimes', 'always')
_EXCEPTIONS = (
    (TimeoutError, 'timeout'), (PermissionError, 'permission'), (FileNotFoundError, 'missing'),
    (ConnectionError, 'network'), (MemoryError, 'memory'), (ImportError, 'dependency'),
    (KeyError, 'missing'), (IndexError, 'invalid'), (ValueError, 'invalid'), (TypeError, 'invalid'),
    (AttributeError, 'internal'), (AssertionError, 'internal'), (RuntimeError, 'internal'),
    (OSError, 'unavailable'),
)
# Only approved source modules can appear in a stack summary, including in frozen builds.
_FRAME_MODULES = frozenset("""
artifact_access base build_info calibration candidates canonical capabilities capability_module catalog
cbb_export cbb_workflows check_recovery circuit_workflows clearance cli codex_config component_inspection
component_selection config connected_workflows connection constraints coordination dashboard datasheet_evidence
design_review desktop desktop_artwork desktop_board_canvas desktop_board_iterations desktop_board_lab
desktop_board_library desktop_board_review desktop_board_sandbox desktop_board_studio desktop_board_tools
desktop_bridge desktop_chrome desktop_collab_host desktop_connection desktop_dialog_widgets desktop_features
desktop_interaction desktop_log_details desktop_logs desktop_mcp desktop_page_connection desktop_page_documents
desktop_page_overview desktop_page_tasks desktop_plugin desktop_plugins desktop_signal_routing desktop_theme
desktop_update desktop_widgets differential document_close_control document_persistence
document_recovery_workflows document_refresh document_source drc drc_tools drc_workflows eda_core_tools
editor_inventory editor_previews engineering_values exploration features geometry github_updates history
host_receipts incident_dialog incident_hooks incident_payload incident_reporting instance_inspection interactive ir jlceda_geometry jlceda_pro jobs
lab_workflows label_layout layer_view layout layout_workflows lcsc_bom lcsc_documents lcsc_public lcsc_workflows
library_apertures library_classification library_cleanup library_copy library_device_delete
library_device_footprint library_export library_file library_import library_merge library_models library_native
library_outlines library_pad_geometry library_project_cleanup library_regions library_spec library_tools
library_workflows local_cleanup_workflows local_connection log_records manufacturing marker_layout mcp_logging
mcp_models mcp_server mcp_tools mirror model_fit model_selection module modules native_attribute_position
native_effect native_lineage native_svg_capture native_svg_fonts native_svg_render native_topology
native_workflows navigation_recovery net_expression netlabel_workflows network_rotation page_workflows
pairing_service pcb_command_groups pcb_document_persistence pcb_geometry pcb_grid_search pcb_ground
pcb_local_npth pcb_native_reads pcb_optimize pcb_router pcb_routing_workflows pcb_rules pcb_tools
pcb_trace_style pcb_via_repair pcb_workflows pin_no_connect placement_workflows planes port_layout pour_preview
pours profile_migration progress_recovery project_connectivity project_save_all python_execution python_inputs
python_runtime python_tools python_worker recovery_plans replacement_topology repour resources responses review
review_followup review_models review_workflows route_cleanup route_experiment route_experiment_service routing
routing_landings routing_options routing_telemetry rpc rpc_router rpc_routes rpc_routes_core rpc_routes_eda
rpc_routes_library rpc_routes_workflows rules runtime schematic_auto_layout schematic_auto_workflows
schematic_blocks schematic_component_reads schematic_core_tools schematic_dispatch schematic_documents
schematic_fonts schematic_graph schematic_netlist schematic_reflow schematic_replacement schematic_snapshot_jobs
schematic_tools scoring selection_models selection_parameters selection_tools sequences service service_launch
service_lifecycle shell_updates signal_paths signal_tuning source_handoff source_verify spatial storage store
symbol_design symbol_edit_workflows telemetry text_patch tool_directory tool_registry transform_workflows
transport update_center updates usage_choice usage_identity usage_reporting visual visual_workflows windows_job
workbench_registry workbench_tools workflow_helpers workflows workspace writeback
""".split())
_PACKAGE = Path(__file__).resolve().parent


def _frames(error):
    """Read traceback metadata only. Neither source lines nor frame locals are accessed."""
    output = deque(maxlen=6)
    tb = error.__traceback__ if isinstance(error, BaseException) else None
    while tb is not None:
        frame, line = tb.tb_frame, tb.tb_lineno
        tb = tb.tb_next
        name = frame.f_globals.get('__name__')
        if type(name) is not str or not name.startswith('exiaor_eda_mcp.') or not 1 <= line <= 99999:
            continue
        module = sys.modules.get(name)
        stem = name.rsplit('.', 1)[-1]
        if stem not in _FRAME_MODULES or module is None or frame.f_globals is not vars(module):
            continue
        relative = Path(*name.split('.')[1:]).with_suffix('.py')
        filename = Path(frame.f_code.co_filename)
        # PyInstaller preserves the package-relative filename in code objects.
        if filename == _PACKAGE / relative or (getattr(sys, 'frozen', False) and filename == Path('exiaor_eda_mcp') / relative):
            output.append(f'{stem}:{line}')
    return list(output)


def _duration(milliseconds):
    if type(milliseconds) not in (float, int) or not 0 <= milliseconds < float('inf'):
        return 'unknown'
    for limit, label in ((1000, 'lt1s'), (5000, '1to5s')):
        if milliseconds < limit:
            return label
    return '5to30s' if milliseconds <= 30000 else 'gt30s'


def _choice(value, allowed, default):
    return value if type(value) is str and value in allowed else default


def _version(value):
    return value if type(value) is str and REVISION.fullmatch(value) else ''


def _build(directory, component, area, *, source, kind, code, operation, impact, frequency, steps,
          connected, runtime, shell, error=None, duration_ms=None):
    exception = 'None' if error is None else 'Other'
    inferred = 'unknown'
    for base, classification in _EXCEPTIONS:
        if isinstance(error, base):
            exception, inferred = base.__name__, classification
            break
    if kind == 'timeout':
        inferred = 'timeout'
    arch = {'amd64': 'x64', 'x86_64': 'x64', 'i386': 'x86', 'i686': 'x86', 'x86': 'x86',
            'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine().lower(), 'other')
    return dict(
        schema=1, report_id=secrets.token_hex(16), day=datetime.now(timezone.utc).date().isoformat(),
        source=source, component=component, area=_choice(area, AREAS, 'other'), kind=kind,
        code=_choice(code, CODES, inferred), operation=_choice(operation, OPERATIONS, 'unknown'),
        impact=impact, frequency=frequency, steps=list(steps), version=__version__,
        runtime=_version(runtime), shell=_version(shell),
        platform={'win32': 'windows', 'linux': 'linux', 'darwin': 'macos'}.get(sys.platform, 'other'),
        arch=arch, python='.'.join(map(str, sys.version_info[:3])),
        connected=connected if type(connected) is bool else None,
        duration=_duration(duration_ms), frames=_frames(error), exception=exception,
        device=identifiers(directory)[0],
    )


def manual(directory, component, area, *, kind, code, impact, frequency, steps, operation, connected, runtime, shell,
           content=None, diagnostic=None):
    choices = ((component, COMPONENTS), (area, AREAS), (kind, KINDS), (code, CODES),
               (impact, IMPACTS), (frequency, FREQUENCIES), (operation, OPERATIONS))
    if (any(_choice(value, allowed, None) is None for value, allowed in choices)
            or type(steps) not in (list, tuple) or len(steps) > 8
            or any(not _choice(step, OPERATIONS, None) for step in steps)
            or (connected is not None and type(connected) is not bool)
            or any(type(v) is not str or _version(v) != v for v in (runtime, shell))):
        raise ValueError('报告只能包含指定的分类、操作步骤和版本。')
    report = _build(directory, component, area, source='manual', kind=kind, code=code, impact=impact,
                    frequency=frequency, steps=steps, operation=operation, connected=connected,
                    runtime=runtime, shell=shell)
    if diagnostic is not None:
        from .incident_diagnostics import validate_log
        report.update(schema=3, diagnostic=validate_log(diagnostic),
                      content=[] if content is None or content == [] else incident_content.sanitize(content))
        return report
    if content is None or (type(content) is list and not content):
        return report
    report.update(schema=2, content=incident_content.sanitize(content))
    return report


def automatic(directory, component, area, error, *, kind, code, duration_ms, connected, runtime, shell, operation):
    if not _choice(component, COMPONENTS, None) or not _choice(kind, ('crash', 'failure', 'timeout'), None):
        raise ValueError('无效的自动报告分类。')
    if kind == 'failure' and (isinstance(error, TimeoutError) or code == 'timeout'):
        kind = 'timeout'
    return _build(directory, component, area, source='auto', kind=kind, code=code, operation=operation,
                 impact='blocker' if kind == 'crash' else 'normal', frequency='once', steps=(),
                 connected=connected, runtime=runtime, shell=shell, error=error, duration_ms=duration_ms)


_ENUMS = {
    'source': ('manual', 'auto'), 'component': COMPONENTS, 'area': AREAS, 'kind': KINDS,
    'code': CODES, 'operation': OPERATIONS, 'impact': IMPACTS, 'frequency': FREQUENCIES,
    'platform': ('windows', 'linux', 'macos', 'other'), 'arch': ('x64', 'x86', 'arm64', 'other'),
    'duration': ('unknown', 'lt1s', '1to5s', '5to30s', 'gt30s'),
    'exception': ('None', 'Other', *(cls.__name__ for cls, _ in _EXCEPTIONS)),
}
_FIELDS = set(_ENUMS) | {'schema', 'report_id', 'day', 'steps', 'version', 'runtime', 'shell',
                        'python', 'connected', 'frames', 'device'}


def valid(directory, payload):
    """Recheck the wire schema on disk, independent of the local integrity check."""
    if type(payload) is not dict or type(payload.get('schema')) is not int:
        return False
    schema = payload['schema']
    if schema in (2, 3):
        extra = {'content', 'diagnostic'} if schema == 3 else {'content'}
        if payload.keys() != _FIELDS | extra or payload['source'] != 'manual':
            return False
        try:
            if schema == 3:
                from .incident_diagnostics import validate_log
                validate_log(payload['diagnostic'])
            if (schema == 2 or payload['content'] != []) and incident_content.sanitize(payload['content']) != payload['content']:
                return False
        except ValueError:
            return False
    elif schema != 1 or payload.keys() != _FIELDS:
        return False
    if any(type(payload[k]) is not str for k in _FIELDS - {'schema', 'steps', 'connected', 'frames'}):
        return False
    if any(payload[key] not in allowed for key, allowed in _ENUMS.items()):
        return False
    if (not re.fullmatch('[0-9a-f]{32}', payload['report_id'])
            or not re.fullmatch('[0-9a-f]{64}', payload['device'])
            or payload['device'] != identifiers(directory)[0]
            or not _version(payload['version']) or not _version(payload['python'])
            or any(_version(payload[k]) != payload[k] for k in ('runtime', 'shell'))
            or (payload['connected'] is not None and type(payload['connected']) is not bool)):
        return False
    try:
        day = date.fromisoformat(payload['day'])
    except ValueError:
        return False
    if day.isoformat() != payload['day'] or not 0 <= (datetime.now(timezone.utc).date() - day).days < 7:
        return False
    steps, frames = payload['steps'], payload['frames']
    if (type(steps) is not list or len(steps) > 8 or any(not _choice(s, OPERATIONS, None) for s in steps)
            or type(frames) is not list or len(frames) > 6):
        return False
    for frame in frames:
        if type(frame) is not str:
            return False
        stem, _, line = frame.partition(':')
        if stem not in _FRAME_MODULES or not re.fullmatch('[1-9][0-9]{0,4}', line):
            return False
    if payload['source'] == 'manual':
        return not frames and payload['duration'] == 'unknown' and payload['exception'] == 'None'
    return not steps and payload['kind'] in ('crash', 'timeout', 'failure') and payload['frequency'] == 'once'
