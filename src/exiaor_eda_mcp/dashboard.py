"""Native desktop view models; all controls use the authenticated local channel."""
import json
from pathlib import Path
import sys
import time

from . import __version__
from .features import feature_for_proposal_kind, feature_states, load_flags
from .recovery_plans import INCOMPLETE


def distribution_directory():
    return Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2] / 'dist' / __version__


def document_rows(service):
    leases = service.coordinator.snapshot()['leases']
    rows = []
    for session, peer in service.extensions.items():
        workspace = service.workspaces.get(session, {})
        current = peer.get('document') or {}
        for project in workspace.get('projects', []):
            for document in project.get('documents', []):
                key = document.get('id') or document.get('uuid')
                project_id = document.get('project_id') or project.get('id')
                lease = next((l for l in leases if l.get('session') == session and l['project_id'] == project_id and l['document_id'] == key), None)
                rows.append({**document, 'id': key, 'uuid': key, 'session_id': session,
                             'project_id': project_id, 'project_name': project.get('name') or project_id,
                             'active': current.get('id') == key and current.get('project_id') == project_id,
                             'lease': ({**lease, 'owner': lease['client']['name'], 'client_id': lease['client']['id'],
                                        'expires_at': time.time() + lease['expires_in_seconds']} if lease else None)})
        if current.get('id') and not any(
            r['session_id'] == session and r['id'] == current['id'] and r.get('project_id') == current.get('project_id')
            for r in rows
        ):
            rows.append({**current, 'uuid': current['id'], 'session_id': session,
                         'name': current.get('name') or '当前图纸', 'project_name': '当前工程',
                         'active': True, 'opened': True, 'lease': None})
    for row in rows:
        lease = next((l for l in leases if l.get('session') == row['session_id'] and l['project_id'] == row.get('project_id') and l['document_id'] == row['id']), None)
        if lease:
            row['lease'] = {**lease, 'owner': lease['client']['name'], 'client_id': lease['client']['id'],
                            'expires_at': time.time() + lease['expires_in_seconds']}
    return rows


def state(service):
    documents = document_rows(service)
    coordination = service.coordinator.snapshot()
    operations = [{**o, 'status': o['state'], 'client_id': o['client']['id'],
                   'client_name': o['client']['name'], 'document_uuid': o.get('document_id')}
                  for o in coordination['active'] + coordination['queued']]
    sessions = []
    for key, peer in service.extensions.items():
        current = peer.get('document') or {}
        document = next((d for d in documents if d['session_id'] == key and d['active']), {})
        sessions.append({'id': key, 'name': peer.get('name') or f'EDA · {key[:6]}', 'connected': True,
                         'transport': peer.get('transport'), 'instance_id': peer.get('instance_id'),
                         'document_read_only': bool(peer.get('document_read_only')),
                         'active_page_only': bool(peer.get('active_page_only')),
                         'document': current, 'project_name': document.get('project_name', ''),
                         'document_name': document.get('name', ''), 'version': peer.get('version'),
                         'eda_version': peer.get('eda_version'), 'last_seen': peer.get('last_seen'),
                         'unsettled_write': service.unsettled_writes.get(key),
                         'project_page': service.workspaces.get(key, {}).get('project_page'),
                         'inventory_loaded': key in service.workspaces})
    jobs = []
    for row in service.store.db.execute('''SELECT id,state,
            json_extract(value,'$.operation'),json_extract(value,'$.document_id'),
            json_extract(value,'$.client'),json_extract(value,'$.error'),
            json_extract(value,'$.progress'),json_extract(value,'$.project_id'),
            json_extract(value,'$.result.state'),value -> '$.result.warnings',
            json_extract(value,'$.submitted_at')
            FROM jobs ORDER BY rowid DESC LIMIT 50'''):
        key, status, operation, document_id, client_text, error, progress_text, project_id, result_state, warning_text, submitted_at = row
        client = json.loads(client_text) if client_text else {}
        warnings = json.loads(warning_text) if warning_text is not None else None
        # DRC stores a count; older workflows store a list. Keep JSON scalar
        # types intact so booleans/invalid values cannot masquerade as counts.
        warning_count = (0 if warnings is None else len(warnings) if isinstance(warnings, list)
                         else warnings if type(warnings) is int and warnings >= 0 else None)
        summary = error or ('提示数据格式待核对' if warning_count is None
                            else f'已完成，{warning_count} 条提示' if warning_count
                            else '检查结果已保存' if status == 'finished' else '')
        requires_attention = status in {'failed', 'interrupted', 'cancelled'} or result_state in INCOMPLETE
        if status == 'finished' and result_state in INCOMPLETE:
            summary = error or f'执行已结束，业务结果待核验（{result_state}）'
        elif status == 'finished' and not result_state and operation not in {'schematic.drc', 'pcb.drc'}:
            summary = error or '执行已结束，业务结果待核验'
            requires_attention = True
        jobs.append({'id': key, 'state': status, 'status': status, 'operation': operation,
                     'document_id': document_id, 'document_uuid': document_id, 'project_id': project_id,
                     'client_id': client.get('id'), 'client_name': client.get('name'),
                     'error': error, 'progress': json.loads(progress_text) if progress_text else {},
                     'execution_state': status, 'business_state': result_state or 'unknown',
                     'requires_attention': bool(requires_attention),
                     'result_state': result_state, 'summary': summary, 'submitted_at': submitted_at})
    jobs.reverse()  # UI places the newest entries first.
    logs = [{'time': row.get('time'), 'level': 'error' if any(part in row.get('event', '') for part in ['failed','timeout','rejected']) else 'info',
             'message': row.get('event', '') + (f" · {row['operation']}" if row.get('operation') else '')
             + (f" · {row['error']}" if row.get('error') else '')} for row in list(service.store.logs)[-80:]]
    return {'service': {'version': __version__, 'recent_mcp_versions': [
                            v for v,t in getattr(service, 'mcp_seen', {}).items() if time.monotonic()-t < 300], 'pid': __import__('os').getpid(),
                        'build_id': (getattr(service, 'build_info', None) or {}).get('build_id'),
                        'uptime_seconds': round(time.time()-service.started), 'port': service.settings.port},
            **({'editor': dict(service.cli_host.health)} if getattr(service, 'cli_host', None) else {}),
            'sessions': sessions, 'documents': documents,
            'projects': [{'id': project['id'], 'name': project.get('name', project['id']), 'session_id': session,
                          'current': project['id'] == (service.extensions.get(session, {}).get('document') or {}).get('project_id'),
                          'documents_complete': project.get('documents_complete', False),
                          'document_count': len(project.get('documents', []))}
                         for session, workspace in service.workspaces.items() for project in workspace.get('projects', [])],
            'clients': [{**client, 'status': 'running' if any(o['client_id'] == client['id'] for o in operations)
                         else 'idle' if time.time()-client['last_seen'] < 120 else 'offline'} for client in service.clients.values()],
            'operations': operations, 'leases': coordination['leases'], 'jobs': jobs,
            'blocks': [{**b, 'action': b.get('action') or service.host_receipts.block_action(b),
                        'connected': b['session'] in service.extensions,
                        'navigation_recovery': b['session'] in service.extensions and not b.get('path')
                            and service.host_receipts.block_action(b) == 'documents.activate',
                        'automatic_check_recovery': b.get('path') == 'sch_Drc.check',
                        'recovery_running': b['request_id'] in service.recovery_tasks}
                       for b in service.store.host_blocks()],
            'logs': logs,
            'workbenches': service.workbench_registry.list_instances()['items'],
            'proposals': [
                item for item in service.store.workbench_proposals(state='pending', limit=10)
                if (feature_for_proposal_kind(item.get('kind')) is None
                    or load_flags(service.settings.directory).get(feature_for_proposal_kind(item.get('kind')).key, False))
            ],
            'features': feature_states(service.settings.directory),
            'feature_flags': load_flags(service.settings.directory),
            'paths': {'dist_directory': str(distribution_directory()), 'data_directory': str(service.settings.directory)},
            'warnings': [warning for workspace in service.workspaces.values() for warning in workspace.get('warnings', [])]}
