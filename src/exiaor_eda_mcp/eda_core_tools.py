"""Core connection, document, API, job, data and recovery MCP tools."""
from typing import Annotated, Any, Literal
from pydantic import Field, StrictBool
from mcp.types import ToolAnnotations
from mcp.server.mcpserver.exceptions import ToolError

from . import catalog, __version__
from .mcp_models import WorkflowStep, JobOperation, payload


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
    create = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    # --- jobs ---

    @registrar.tool(domain='jobs', annotations=write, structured_output=True)
    async def engineering_workflow_submit(session: str, project_id: str, document_id: str, steps: Annotated[list[WorkflowStep], Field(min_length=1, max_length=20)]) -> dict[str, Any]:
        """Persist a bounded single-document sequence and return job_id. Read exiaor_eda_mcp_guidance(workflow) for step/reference schema; use engineering_job_status/steps. No automatic write replay."""
        from .sequences import validate
        parameters = validate(dict(session=session, project_id=project_id, document_id=document_id, steps=[payload(step) for step in steps]))
        return await request(settings, 'job.submit', {'operation': 'workflow.run', 'parameters': parameters})

    @registrar.tool(domain='jobs', annotations=read, structured_output=True)
    async def engineering_jobs(state: Literal['', 'queued', 'running', 'cancelling', 'finished', 'failed',
                                                'interrupted', 'cancelled'] = '',
                               session: str = '', project_id: str = '', document_id: str = '',
                               include_other_clients: StrictBool = False, before: str = '',
                               limit: Annotated[int, Field(ge=1, le=50)] = 20) -> dict[str, Any]:
        """Recover recent durable job IDs, newest first. Default is this caller. Use include_other_clients=true after a client restart, then read engineering_job_status for the full result. Pass next_before as before for the next page. No cancellation or retries."""
        return await request(settings, 'job.list', dict(state=state, session=session, project_id=project_id,
                             document_id=document_id, include_other_clients=include_other_clients,
                             before=before, limit=limit))

    @registrar.tool(domain='jobs', annotations=read, structured_output=True)
    async def engineering_job_steps(job_id: str) -> dict[str, Any]:
        """Read persisted step states, timings and result artifact IDs, including interrupted/partial work."""
        return await request(settings, 'job.steps', {'job_id': job_id})

    @registrar.tool(domain='jobs', annotations=write, structured_output=True)
    async def engineering_job_submit(operation: JobOperation, parameters: dict[str, Any]) -> dict[str, Any]:
        """Start a persistent job: circuit.apply (parts/wiring/annotations phases), circuit.refine (measured part or text refinement), circuit.finalize (mandatory after wiring: deduplicate native wire names and preserve library identity); repair_native_wire_names=true recovers only visibility on an exact wiring_after partial; geometry_rebase_fingerprint explicitly rechecks moved/saved geometry against native identities and all pin nets, circuit.verify, visual.review/plan/apply, review, design.review. Orthogonal routes are required. Block wiring/layout gates apply only to wiring_policy local_first WITH declared blocks; mode explicit skips block gates, preserving pin/net/body/short checks. needs_layout_review writes no wires; refine first or accept_layout_warnings=true for an intentional layout exception. boundary_nets are intended signal-port boundaries. Writes need session/project_id/document_id and the stored plan/assembly. Read job status; finished is not engineering acceptance. Native image review is required even with zero measured collisions."""
        return await request(settings, 'job.submit', dict(operation=operation, parameters=parameters))

    @registrar.tool(domain='jobs', annotations=read, structured_output=True)
    async def engineering_job_status(job_id: str) -> dict[str, Any]:
        """Read job progress, backup and result. Inspect result.state and its warnings before claiming completion."""
        return await request(settings, 'job.status', dict(job_id=job_id))

    @registrar.tool(domain='jobs', annotations=control, structured_output=True)
    async def engineering_job_cancel(job_id: str) -> dict[str, Any]:
        """Request cancellation at the next host-operation boundary. Does not forcibly stop or roll back the current EDA call. Inspect partial result and backup."""
        return await request(settings, 'job.cancel', dict(job_id=job_id))

    # --- data ---

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def performance_read(job_id: str = '', trace_id: str = '', stage: str = '', offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Page persisted request/job/queue/activation/host/verification/encoding spans. Parent times include children; do not add them. No payloads or credentials are recorded."""
        return await request(settings, 'performance.read', dict(job_id=job_id, trace_id=trace_id, stage=stage, offset=offset, limit=limit))

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def storage_usage() -> dict[str, Any]:
        """Read indexed artifact growth, duplicates and database/WAL sizes. Legacy unindexed data is explicit; does not delete, vacuum or migrate history."""
        return await request(settings, 'storage.usage')

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def activity_query(query: str = '', client: str = '', job_id: str = '', state: str = '', since: str = '', until: str = '',
                             view: Literal['calls', 'all', 'events', 'jobs'] = 'calls', include_observers: bool = False,
                             offset: int = 0, limit: int = 50, snapshot_seq: int | None = None) -> dict[str, Any]:
        """Query persistent tool calls, stages or events by keyword, caller, job, state and timezone-qualified dates. calls avoids counting nested stages twice. Page using the returned snapshot_seq; observer traffic is hidden by default."""
        params = dict(query=query, client=client, job_id=job_id, state=state, since=since, until=until, view=view,
                      include_observers=include_observers, offset=offset, limit=limit)
        if snapshot_seq is not None:
            params['snapshot_seq'] = snapshot_seq
        return await request(settings, 'observability.events' if view == 'events' else 'observability.query', params)

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def artifact_slice(artifact_id: str, path: list[str | int] | None = None, offset: int = 0, limit: int = 50, mode: Literal['value', 'json'] = 'value') -> dict[str, Any]:
        """Page nested artifact values using literal path keys/indices. Strings return Unicode chunks; containers return up to 20 entries with paths to oversized children. Follow next_offset; limit <=8192 for text."""
        return await request(settings, 'artifact.slice', dict(id=artifact_id, path=path, offset=offset, limit=limit, mode=mode))

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def document_backup(session: str, project_id: str, document_id: str, kind: str = 'sch') -> dict[str, Any]:
        """Back up current document content to local storage. Does not back up unrelated project/library assets."""
        return await request(settings, 'document.backup', dict(session=session, project_id=project_id, document_id=document_id, kind=kind))

    @registrar.tool(domain='data', annotations=write, structured_output=True)
    async def document_restore(session: str, project_id: str, document_id: str, backup_id: str, expected_fingerprint: str, kind: str = 'sch') -> dict[str, Any]:
        """Restore backed-up document content only if the current content matches expected_fingerprint. Imported project library assets remain."""
        return await request(settings, 'document.restore', dict(session=session, project_id=project_id, document_id=document_id, backup_id=backup_id, expected_fingerprint=expected_fingerprint, kind=kind))

    @registrar.tool(domain='data', annotations=create, structured_output=True)
    async def artifact_export(artifact_id: Annotated[str, Field(min_length=1, max_length=256)]) -> dict[str, Any]:
        """Export a full stored JSON artifact to a unique file under this local profile's exports directory. Returns its path, byte count and SHA-256. May include private project data. Does not modify any document."""
        return await request(settings, 'artifact.export', {'id': artifact_id})

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def artifact_read(artifact_id: str, section: str = '', offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Read a stored snapshot/review section. Arrays are paginated; use section names from snapshot counts."""
        return {'data': await request(settings, 'artifact', {'id': artifact_id, 'section': section, 'offset': offset, 'limit': limit})}

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def debug_logs(query: str = '', limit: int = 50) -> dict[str, Any]:
        """Read recent service events. Query by operation, request ID, session or error."""
        return await request(settings, 'logs', {'query': query, 'limit': limit})

    # --- connection ---

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def eda_sessions() -> dict[str, Any]:
        """Refresh visible JLCEDA Pro CLI windows, active documents and service health. No extension pairing needed."""
        status = await request(settings, 'status', {'refresh_cli': True, 'mcp_version': __version__})
        current = status.get('version')
        if not current:
            # Acknowledgements and partial transport results are not version evidence.
            return status
        return {**status, 'mcp_version': __version__,
                'version_match': current == __version__,
                'reconnect_required': current != __version__}

    @registrar.tool(domain='connection', annotations=create, structured_output=True)
    async def eda_schematic_page_create(session: str, project_id: str, schematic_id: str, document_id: str, name: str,
                                        exclusive_editor_control: StrictBool = False) -> dict[str, Any]:
        """Create one page in an explicit schematic. document_id must be an existing reference page in that schematic. Returns a job; inspect its result and created_document_id before use. Only when no other editor can change this project, set exclusive_editor_control=True to allow naming a uniquely verified new standalone page after a known native error. No automatic write retry."""
        return await request(settings, 'job.submit', {'operation': 'documents.page_create', 'parameters': dict(session=session, project_id=project_id, schematic_id=schematic_id, document_id=document_id, name=name, exclusive_editor_control=exclusive_editor_control)})

    @registrar.tool(domain='connection', annotations=write, structured_output=True)
    async def eda_schematic_page_reorder(session: str, project_id: str, schematic_id: str, document_id: str, page_ids: list[str]) -> dict[str, Any]:
        """Reorder all existing pages of one explicit schematic. Supply every page UUID exactly once; document_id is an existing reference page. Uses fresh host metadata, backup and exact permutation read-back. Never creates, renames, removes or automatically retries a page."""
        return await request(settings, 'job.submit', {'operation': 'documents.page_reorder', 'parameters': dict(session=session, project_id=project_id, schematic_id=schematic_id, document_id=document_id, page_ids=page_ids)})

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def eda_documents(session: str, project_id: str = '', include_projects: StrictBool = False) -> dict[str, Any]:
        """Read only this user's visible window, current project and open tabs. No catalog or automatic project opening."""
        if include_projects or not session.strip():
            raise ToolError('请指定已打开的用户窗口，不支持跨工程目录查询。')
        return await request(settings, 'documents.list', dict(session=session, project_id=project_id,
                                                              include_projects=False, refresh=True))

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def eda_selection(session: str, project_id: str, document_id: str, details: StrictBool = False,
                            mouse: StrictBool = False) -> dict[str, Any]:
        """Read sorted selected primitive IDs in the current schematic or PCB tab without activating it. Optional native details for up to 200 objects, and optional pointer position (null outside canvas). Poll for changes. A sample does not prove that no intermediate events occurred."""
        return await request(settings, 'selection.read', dict(session=session, project_id=project_id,
                             document_id=document_id, details=details, mouse=mouse))

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def eda_select(session: str, project_id: str, document_id: str,
                         expected_primitive_ids: Annotated[list[str], Field(max_length=20000)],
                         primitive_ids: Annotated[list[str], Field(max_length=1000)],
                         zoom: StrictBool = False) -> dict[str, Any]:
        """Replace the active tab selection, or pass [] to clear. Read eda_selection first and supply those IDs as expected_primitive_ids. Does not switch tabs or change document contents. Optional zoom requires a nonempty selection. Inspect selected_verified and zoomed. No automatic retry."""
        return await request(settings, 'selection.set', dict(session=session, project_id=project_id,
                             document_id=document_id, expected_primitive_ids=expected_primitive_ids,
                             primitive_ids=primitive_ids, zoom=zoom))

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def eda_document_activate(session: str, project_id: str, document_id: str) -> dict[str, Any]:
        """Open and activate an explicit project page inside the serialized host workflow. Other live tools also activate their target automatically. Activation does not edit circuit contents."""
        return await request(settings, 'documents.activate', dict(session=session, project_id=project_id, document_id=document_id))

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def eda_document_close(session: str, project_id: str, document_id: str, save_before_close: bool = True, exclusive_editor_control: StrictBool = False, allow_project_save_all: StrictBool = False) -> dict[str, Any]:
        """Save and close one already-open schematic/PCB tab. Default Save All scope is one schematic. Explicit user authorization permits allow_project_save_all=True for all opened SCH/PCB in this exact project, with complete backups and source verification; foreign/library editors remain refused. All public close calls require exclusive_editor_control=True and this client's live exact-document lease: the caller confirms no manual editing from submission through return. The host has no atomic save/close or UI lock; the flag and lease do not provide one. Source checks detect observed drift only. Never opens a closed page or retries an uncertain close; reopen/readback is separate."""
        parameters = dict(session=session, project_id=project_id, document_id=document_id,
                          save_before_close=save_before_close)
        if exclusive_editor_control is True:
            parameters['exclusive_editor_control'] = True
        if allow_project_save_all is True:
            parameters['allow_project_save_all'] = True
        return await request(settings, 'documents.close', parameters)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def eda_coordination() -> dict[str, Any]:
        """Read active workflows, waiting callers, document leases and their owners. Distinct EDA instances can work concurrently when their projects do not overlap."""
        return await request(settings, 'coordination.status')

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def eda_document_claim(session: str, project_id: str, document_id: str, ttl_seconds: int = 120) -> dict[str, Any]:
        """Reserve a document for this caller across several tool calls (TTL 1..3600 seconds). Refuses another owner or conflicting active/queued work. Renew and release with the returned lease_id. Running work remains protected even past TTL."""
        return await request(settings, 'document.claim', dict(session=session, project_id=project_id,
                                                            document_id=document_id, ttl_seconds=ttl_seconds))

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def eda_document_renew(lease_id: str, ttl_seconds: int = 120) -> dict[str, Any]:
        """Extend this process's document reservation; expired idle leases must be claimed again. Inspect eda_coordination for current ownership."""
        return await request(settings, 'document.renew', dict(lease_id=lease_id, ttl_seconds=ttl_seconds))

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def eda_document_release(lease_id: str) -> dict[str, Any]:
        """Release this process's document reservation. A workflow already executing still retains its scheduling locks until completion."""
        return await request(settings, 'document.release', dict(lease_id=lease_id))

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def diagnostics() -> dict[str, Any]:
        """Read service version, connected sessions and pending requests."""
        return await request(settings, 'status')

    # --- api ---

    @registrar.tool(domain='api', annotations=read, structured_output=True)
    async def eda_native_capabilities(session: str) -> dict[str, Any]:
        """Read host version and native schematic/PCB automation support, distinguishing missing methods, known empty implementations and version gates. Presence alone is not an engineering acceptance test."""
        return await request(settings, 'native.capabilities', {'session': session})

    @registrar.tool(domain='api', annotations=read, structured_output=True)
    def api_catalog(owner: str = '', offset: int = 0, limit: int = 25) -> dict[str, Any]:
        """List official API signatures by owner prefix, e.g. sch_ or pcb_Drc. Paginated."""
        return catalog.search(owner=owner, offset=offset, limit=limit)

    @registrar.tool(domain='api', annotations=read, structured_output=True)
    def api_search(query: str, owner: str = '', limit: int = 20) -> dict[str, Any]:
        """Find official EDA API signatures. Search method names or parameter types."""
        return catalog.search(query=query, owner=owner, limit=limit)

    @registrar.tool(domain='api', annotations=read, structured_output=True)
    async def eda_api_capabilities(session: str, paths: list[str] | None = None, document_id: str = '') -> dict[str, Any]:
        """Check presence of up to 100 documented methods without executing them. Distinguishes native methods and public adapters; presence is not a behavior test. Omit paths for common geometry/DRC/layout probes."""
        parameters = {'session': session, 'document_id': document_id}
        if paths is not None:
            parameters['paths'] = paths
        return await request(settings, 'api.capabilities', parameters)

    @registrar.tool(domain='api', annotations=write, structured_output=True)
    async def eda_api_call(session: str, path: str, args: list, document_id: str = '', allow_write: bool = False,
                           local_artwork_baseline: str | None = None) -> dict[str, Any]:
        """Call a documented EDA API. Changes need explicit document and allow_write. PCB via modify/delete require standalone VIA records in the active PCB source. Footprint child vias are refused before dispatch. Native acknowledgements and canvas reads do not prove persistence. PCB command-group rollback returns a verification state and native acknowledgement. Inspect the record delta and backup before any explicit restore. local_artwork_baseline is only for reconciliation of an inspected dirty instance-footprint editor: supply its captured original source and current expected source in args; validates additions/protected content, saves without replaying the setter. Other library writes remain prohibited."""
        parameters = {'session': session, 'path': path, 'args': args, 'document_id': document_id, 'allow_write': allow_write}
        if local_artwork_baseline is not None:
            parameters['local_artwork_baseline'] = local_artwork_baseline
        result = await request(settings, 'api.call', parameters)
        return {'result': result}

    # --- recovery ---

    @registrar.tool(domain='recovery', annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True), structured_output=True)
    async def eda_recover_progress(session: str, project_id: str, document_id: str) -> dict[str, Any]:
        """Clear a stale native progress bar only when its explicit schematic/PCB is already active and EDA is idle. Audits source before/after and reports cleared only when the native action confirms success and content is unchanged. Never switches/closes documents, clears a loading mask, retries or restarts EDA. Inspect rejected/failed/verification_failed results and audit artifact."""
        return await request(settings, 'ui.recover_progress', dict(session=session, project_id=project_id, document_id=document_id))

    @registrar.tool(domain='recovery', annotations=create, structured_output=True)
    async def eda_test_fixture_create(session: str, project_id: str, name: str) -> dict[str, Any]:
        """Create a disposable board/schematic/PCB in the exact project authorized by local test-scope.json. The fixture label must start exiaor-eda-mcp_Test_. Use the returned board_name and document IDs. Projects with Panels and known affected EDA builds keep the host-generated board name."""
        return await request(settings, 'job.submit', {'operation': 'lab.fixture_create', 'parameters': dict(session=session, project_id=project_id, name=name)})

    @registrar.tool(domain='recovery', annotations=write, structured_output=True)
    async def eda_test_fixture_recover(session: str, project_id: str, artifact_id: str, expected_fixture_name: str = '', acknowledge_name_recovery: bool = False) -> dict[str, Any]:
        """Open the exact Panel, wait for readiness, and restore the single collateral name proven by a failed authorized fixture's before/current metadata. Verify the entire project tree after the rename. Older artifacts need the inspected current fixture name and explicit acknowledgement."""
        return await request(settings, 'lab.fixture_recover', dict(session=session, project_id=project_id, artifact_id=artifact_id, expected_fixture_name=expected_fixture_name, acknowledge_name_recovery=acknowledge_name_recovery))

    @registrar.tool(domain='recovery', annotations=control, structured_output=True)
    async def eda_navigation_reconcile(request_id: str, session: str, project_id: str, document_id: str,
                                       original_client_closed: bool = False, expected_fingerprint: str | None = None) -> dict[str, Any]:
        """Verify an already-active tab after a timed-out documents.activate. Reads native readiness and source twice.
        Set original_client_closed only after confirmed exit of the original client when using a different instance.
        Optionally require a previously captured content fingerprint. Preserves the original unknown outcome."""
        return await request(settings, 'coordination.reconcile_navigation', dict(request_id=request_id, session=session,
            project_id=project_id, document_id=document_id, original_client_closed=original_client_closed,
            expected_fingerprint=expected_fingerprint))

    @registrar.tool(domain='recovery', annotations=control, structured_output=True)
    async def eda_check_reconcile(request_id: str, session: str, project_id: str, document_id: str) -> dict[str, Any]:
        """Automatically reconcile one timed-out sch_Drc.check. Requires an already-active exact target, native idle barriers and two identical source/netlist reads. Archives evidence without replaying the check or claiming a DRC pass. Other uncertain mutations remain blocked. The service also attempts this on idle heartbeats."""
        return await request(settings, 'coordination.reconcile_check', dict(request_id=request_id,
                             session=session, project_id=project_id, document_id=document_id))

    @registrar.tool(domain='recovery', annotations=read, structured_output=True)
    async def engineering_resume_plan(session: str, job_id: str = '', plan_id: str = '') -> dict[str, Any]:
        """Inspect exactly one existing job or attempted library plan and produce a read-only recovery plan. Verifies existing native metadata/exports against receipts, separates completed/unknown/remaining steps and references backups. For schematic persistence jobs, use the original session and client. After an acknowledged project_export save with an attribute verification failure during save or first reload, or a legacy wire_digest mismatch after confirmed reopen, check schematic_observation.export_review for fresh native and export evidence. Check reopen_verified separately. For an acknowledged reversed marker lead stopped at checked_marker_caches, check schematic_observation.transform_review for verified_unsaved before a separate save. Never repeat the transform. This cannot prove disk persistence or remote sync. Library plan IDs are not job IDs. Does not activate a page, apply a plan, create assets, resume automatically or replay uncertain writes."""
        if bool(job_id) == bool(plan_id):
            raise ValueError('Provide exactly one job_id or plan_id')
        return await request(settings, 'recovery.plan', dict(session=session, job_id=job_id, plan_id=plan_id))
