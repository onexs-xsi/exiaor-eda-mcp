"""Public MCP entry points for the backend-owned Python executor."""
from typing import Annotated, Any
from pydantic import Field
from mcp.types import ToolAnnotations


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    execute = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def python_runtime_info() -> dict[str, Any]:
        """Inspect the backend's bundled Python 3.15.2, actual modules, integrity and limits. No system Python or pip setup needed. Independent worker processes provide fault isolation, not an OS security sandbox."""
        return await request(settings, 'python.info')

    @registrar.tool(domain='data', annotations=execute, structured_output=True)
    async def python_execute(code: Annotated[str, Field(max_length=131072)], inputs: Any = None,
                             artifact_inputs: dict[str, str | dict[str, Any]] | None = None,
                             allowed_tools: list[str] | None = None,
                             timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 60) -> dict[str, Any]:
        """Execute Python; returns execution_id immediately. Code has inputs, artifacts, result and exiaor_eda_mcp.call(tool, params_dict_or_**kwargs) / exiaor_eda_mcp.schema(tool) / exiaor_eda_mcp.wait_job(job_id, poll_seconds=0.25, timeout_seconds=None). artifact_inputs maps names to whole artifact IDs or bounded {artifact_id,path,offset,limit,mode} projections; projected values are artifact_slice envelopes with text/items/next_offset. Use projections or SDK artifact_slice for large data; combined input limit remains 8 MiB. Read python_execution_preflight for capacity/size before submitting. Explicit allowed_tools and existing EDA guards apply. Runs with user OS permissions; cancellation never rolls back or replays EDA calls. Read python_execution_status for logs/results/receipts."""
        return await request(settings, 'python.submit', {'code': code, 'inputs': {} if inputs is None else inputs,
                             'artifact_inputs': artifact_inputs or {}, 'allowed_tools': allowed_tools or [],
                             'timeout_seconds': timeout_seconds})

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def python_execution_preflight(code: Annotated[str, Field(max_length=131072)], inputs: Any = None,
                                         artifact_inputs: dict[str, str | dict[str, Any]] | None = None,
                                         allowed_tools: list[str] | None = None,
                                         timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 60) -> dict[str, Any]:
        """Validate executor code, finite JSON size, artifact projections and allowed tool names without starting work. Reports available slots, own active execution IDs and next action for busy/oversize input. Capacity is a snapshot; python_execute repeats validation and reserves atomically. Does not submit EDA operations."""
        return await request(settings, 'python.preflight', {'code': code, 'inputs': {} if inputs is None else inputs,
                             'artifact_inputs': artifact_inputs or {}, 'allowed_tools': allowed_tools or [],
                             'timeout_seconds': timeout_seconds})

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def python_execution_status(execution_id: str) -> dict[str, Any]:
        """Read this caller's Python execution, bounded stdout/stderr, JSON result and file/call receipts. Full retained evidence is in artifact_id; use artifact_slice. completed means code ended successfully, not circuit acceptance."""
        return await request(settings, 'python.status', {'execution_id': execution_id})

    @registrar.tool(domain='data', annotations=control, structured_output=True)
    async def python_execution_cancel(execution_id: str) -> dict[str, Any]:
        """Stop this caller's Python worker tree. In-flight EDA calls finish under existing guards and retain receipts; already submitted jobs remain queryable. No rollback and no automatic retry."""
        return await request(settings, 'python.cancel', {'execution_id': execution_id})
