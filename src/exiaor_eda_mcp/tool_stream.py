"""Ordered UTF-8 JSON Lines for clients that reuse the registered CLI tools."""
from contextlib import nullcontext
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from .tool_commands import INPUT_LIMIT, UsageError, _dump, _read_json, tool_error
from .tool_invocation import execute_registered, exit_code, registry

_ID = re.compile(r"[A-Za-z0-9_.-]{1,80}")


def _parse(item, used, defaults):
    if set(item) - {'id', 'tool', 'arguments', 'wait'}:
        raise UsageError('A request accepts id, tool, arguments and wait')
    key, name, data = item.get('id'), item.get('tool'), item.get('arguments', {})
    if not isinstance(key, str) or not _ID.fullmatch(key) or key in used:
        raise UsageError('Expected a unique request id of 1..80 letters, digits, dot, _ or -')
    if not isinstance(name, str) or not name.strip() or not isinstance(data, dict):
        raise UsageError('Specify a tool name and an arguments object')
    wait = item.get('wait', defaults.wait)
    if type(wait) not in (int, float) or not 0 <= wait <= 86400:
        raise UsageError('Expected wait from 0 to 86400 seconds')
    used.add(key)
    return name, data, SimpleNamespace(wait=wait, progress=defaults.progress)


async def stream(configuration, client, args, output, receipt):
    """Dispatch once per line. Stop on the first nonzero exit code."""
    server = registry(configuration, client)
    used = set()
    try:
        source = nullcontext(sys.stdin.buffer) if args.input == '-' else Path(args.input).open('rb')
    except OSError as exc:
        raise UsageError('Cannot open UTF-8 JSON Lines input') from exc
    with source as incoming:
        line = 0
        while True:
            receipt.clear()
            try:
                raw = incoming.readline(INPUT_LIMIT + 1)
            except OSError as exc:
                raise UsageError('Cannot read UTF-8 JSON Lines input') from exc
            if not raw:
                if not line:
                    raise UsageError('Expected a JSON Lines request')
                return 0
            line += 1
            key = None
            try:
                item = _read_json(raw)
                if isinstance(item.get('id'), str) and _ID.fullmatch(item['id']):
                    key = item['id']
                name, data, options = _parse(item, used, args)
                result = await execute_registered(server, 'call', name, data, options, receipt)
                code = exit_code(result, strict=getattr(args, 'strict', False), tool=name, arguments=data)
            except Exception as exc:
                result = tool_error(exc, configuration, receipt)
                code = 2
            print(_dump(dict(id=key, line=line, exit_code=code, result=result)), file=output, flush=True)
            if code:
                return code
