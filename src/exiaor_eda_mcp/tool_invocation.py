"""Execute registered tools once and optionally follow their durable job receipts."""
import asyncio
import re
import sys

from .tool_commands import UsageError, _dump

PENDING = frozenset({'queued', 'running', 'cancelling'})
FAILED = frozenset({'error', 'failed', 'cancelled', 'interrupted', 'verification_failed', 'electrical_failed'})
ATTENTION = frozenset({'partial', 'blocked', 'unavailable', 'needs_review', 'needs_attention',
                       'needs_layout', 'violations_found', 'incomplete', 'delete_partial', 'needs_layout_review'})


def exit_code(value, *, strict=False, tool=None, arguments=None):
    if not isinstance(value, dict):
        return 0
    if value.get('observation') == 'timeout':
        return 4
    if not strict and tool == 'board_lab_writeback' and (arguments or {}).get('action') in ('status', 'history'):
        return 0
    states = (value.get('state'), value.get('result_state'))
    if any(state in FAILED for state in states if isinstance(state, str)):
        return 1
    if strict:
        result = value.get('result')
        checks = [value] + ([result] if isinstance(result, dict) else [])
        for entry in checks:
            if (any(isinstance(entry.get(k), str) and entry[k] in FAILED for k in ('state', 'result_state', 'execution_state'))
                    or entry.get('accepted') is False or entry.get('state') in ('rejected', 'invalidated')
                    or entry.get('result_state') in ('rejected', 'invalidated')):
                return 1
        waiting = PENDING | {'awaiting_approval', 'writing', 'written_needs_review', 'paused',
                             'pausing', 'pending', 'blocked', 'needs_review'}
        for entry in checks:
            if (entry.get('can_continue') is False or entry.get('ready') is False
                    or entry.get('ready_for_review') is False or entry.get('requires_attention')
                    or isinstance(entry.get('state'), str) and entry['state'] in waiting
                    or isinstance(entry.get('result_state'), str) and entry['result_state'] in waiting
                    or isinstance(entry.get('execution_state'), str) and entry['execution_state'] in PENDING):
                return 3
    if value.get('requires_attention') or value.get('warnings') or any(
            state in ATTENTION for state in states if isinstance(state, str)):
        return 3
    return 0


async def _call(server, name, data):
    result = await server.call_tool(name, data)
    if result.is_error:
        from mcp.server.mcpserver.exceptions import ToolError
        raise ToolError(' '.join(block.text for block in result.content if block.type == 'text') or 'Tool error')
    if result.structured_content is not None and all(block.type == 'text' for block in result.content):
        return result.structured_content
    return result.model_dump(mode='json', by_alias=True, exclude_none=True)


async def _observe(server, value, key, seconds, progress):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    last = None
    queried = bool(value.get('id'))
    while True:
        state = value.get('execution_state') or value.get('state')
        if progress:
            line = _dump({'job_id': key, 'state': state, 'progress': value.get('progress', {})})
            if line != last:
                print(line, file=sys.stderr, flush=True)
                last = line
        if not seconds or state not in PENDING:
            return value
        remaining = deadline - loop.time()
        if remaining > 0:
            try:
                async with asyncio.timeout(remaining):
                    if queried:
                        await asyncio.sleep(0.5)
                    queried = True
                    current = await _call(server, 'engineering_job_status', {'job_id': key})
                if not isinstance(current, dict) or current.get('id', current.get('job_id')) != key:
                    raise UsageError('Status did not match the submitted job')
                value = {**current, 'job_id': key}
                continue
            except TimeoutError:
                pass
        return {**value, 'job_id': key, 'observation': 'timeout',
                'next': 'Check this job again. Observation ended without cancellation or resubmission.'}


async def _selection_change(server, data, initial, seconds):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    current = initial
    samples = 1
    while True:
        if not isinstance(current.get('primitive_ids'), list):
            return {**current, 'observation': 'incomplete', 'requires_attention': True}
        if current['document'] != initial['document']:
            raise UsageError('Tab identity changed during observation')
        if current['primitive_ids'] != initial['primitive_ids']:
            return {**current, 'samples': samples, 'observation': 'changed'}
        try:
            async with asyncio.timeout_at(deadline):
                await asyncio.sleep(0.5)
                current = await _call(server, 'eda_selection', data)
                samples += 1
        except TimeoutError:
            return {**current, 'samples': samples, 'observation': 'timeout'}


async def execute(configuration, client, command, name, data, args, receipt):
    server = registry(configuration, client)
    return await execute_registered(server, command, name, data, args, receipt)


def registry(configuration, client):
    from . import mcp_server

    async def request(*pos, **kwargs):
        return await mcp_server.request(*pos, **kwargs, client=client)

    server = mcp_server.create_server(configuration, request_handler=request)
    server.bind_authorization()
    return server


async def execute_registered(server, command, name, data, args, receipt):
    from .tool_directory import page
    visible = await server.list_tools()
    if command == 'tools':
        return page(visible, args.domain, args.query, args.offset, args.limit, tool_domains=server._tool_domains)
    tool = next((item for item in visible if item.name == name), None)
    if tool is None:
        raise UsageError('Unknown or disabled tool. Run tools to see available names.')
    if command == 'schema':
        return tool.model_dump(mode='json', by_alias=True, exclude_none=True)
    schema = tool.input_schema
    extra = data.keys() - schema.get('properties', {}).keys()
    if extra:
        raise UsageError('Unexpected tool argument(s) ' + ', '.join(sorted(extra))[:250])
    missing = set(schema.get('required', [])) - data.keys()
    if missing:
        raise UsageError('Missing tool argument(s) ' + ', '.join(sorted(missing)))
    if name in {'engineering_job_status', 'engineering_job_cancel', 'engineering_job_steps'}:
        key = data['job_id']
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', key):
            raise UsageError('Invalid job identifier')
        receipt['job_id'] = key
    value = await _call(server, name, data)
    if not isinstance(value, dict):
        return value
    if command == 'selection' and args.wait_change:
        return await _selection_change(server, data, value, args.wait_change)
    key = value.get('job_id') or receipt.get('job_id')
    if not isinstance(key, str) or not key or name == 'engineering_job_steps':
        return value
    receipt['job_id'] = key
    return await _observe(server, value, key, getattr(args, 'wait', 0), getattr(args, 'progress', False))
