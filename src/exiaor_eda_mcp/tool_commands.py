"""Console access to the same registered, permission-gated tools as stdio MCP."""
import argparse
import asyncio
from contextlib import nullcontext
import json
import math
import os
from pathlib import Path
import sys

from .tool_directory import DOMAINS

TOOL_COMMANDS = ('tools', 'schema', 'call', 'sessions', 'documents', 'jobs', 'job', 'artifact', 'selection', 'pipe')
INPUT_LIMIT = 8 * 1024 * 1024


class UsageError(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def _parser(command):
    parser = _Parser(prog='exiaor-eda-mcp ' + command, allow_abbrev=False)
    parser.add_argument('--output', type=Path, help='New UTF-8 JSON file. Existing files are never overwritten.')
    if command == 'tools':
        parser.add_argument('--domain', choices=('all', *DOMAINS), default='all')
        parser.add_argument('--query', default='', help='Space-separated keywords or exact tool name')
        parser.add_argument('--offset', type=int, default=0)
        parser.add_argument('--limit', type=int, default=200)
    if command in ('schema', 'call'):
        parser.add_argument('tool', help='Exact name from tools')
    if command in ('call', 'sessions', 'documents', 'jobs', 'job', 'artifact', 'selection', 'pipe'):
        parser.add_argument('--client', help='Stable caller label for a multi-command workflow. '
                                             'Default uses EXIAOR_EDA_MCP_CLIENT_ID or the parent shell.')
    if command == 'call':
        group = parser.add_mutually_exclusive_group()
        group.add_argument('--json', help='JSON object of tool arguments')
        group.add_argument('--input', help='UTF-8 JSON file or - for stdin')
        parser.add_argument('--document-id')
    if command in ('call', 'documents', 'selection'):
        parser.add_argument('--session', required=command != 'call')
        parser.add_argument('--project-id', required=command == 'selection')
    if command == 'selection':
        parser.add_argument('--document-id', required=True)
        parser.add_argument('--details', action='store_true')
        parser.add_argument('--mouse', action='store_true')
        parser.add_argument('--wait-change', type=float, default=0, metavar='SECONDS',
                            help='Observe the active tab until its selected IDs change, up to 3600 seconds')
    if command == 'documents':
        parser.add_argument('--current', action='store_true', help='Only user-opened windows are available (default)')
    if command == 'artifact':
        parser.add_argument('artifact_id', help='Export this complete artifact under the local profile')
    if command == 'jobs':
        from .job_directory import STATES
        parser.add_argument('--state', choices=STATES, default='')
        parser.add_argument('--session', default='')
        parser.add_argument('--project-id', default='')
        parser.add_argument('--document-id', default='')
        parser.add_argument('--all', action='store_true', help='Include other callers')
        parser.add_argument('--limit', type=int, default=20)
        parser.add_argument('--before', default='', help='Cursor from next_before')
    if command == 'job':
        parser.add_argument('job_id')
        group = parser.add_mutually_exclusive_group()
        group.add_argument('--steps', action='store_true', help='Show workflow steps')
        group.add_argument('--cancel', action='store_true', help='Request cancellation at the next safe boundary')
    if command in ('pipe', 'call', 'job'):
        parser.add_argument('--strict', action='store_true',
                            help='Stop on business refusal (1), pending approval or incomplete review (3).')
    if command == 'pipe':
        parser.description = ('Run CLI tools in order, one JSON object per line with id, tool, arguments and '
                              'optional wait. A nonzero result stops the input. No requests are replayed.')
        parser.add_argument('--input', default='-', help='UTF-8 JSON Lines file or - for stdin')
    if command in ('job', 'call', 'pipe'):
        parser.add_argument('--wait', type=float, metavar='SECONDS', default=60 if command == 'pipe' else 0,
                            help='Observe a submitted job for up to this long. Defaults to 60 for pipe, 0 otherwise. No retries or cancellation.')
        parser.add_argument('--progress', action='store_true', help='Stream progress changes as JSON lines on stderr')
    return parser


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise UsageError('Duplicate JSON key')
        result[key] = value
    return result


def _number(text):
    value = float(text)
    if not math.isfinite(value):
        raise UsageError('Non-finite number in JSON')
    return value


def _read_json(raw):
    if len(raw) > INPUT_LIMIT:
        raise UsageError('Input exceeds 8 MiB')
    try:
        data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_pairs,
                          parse_constant=_number, parse_float=_number)
        if not isinstance(data, dict):
            raise UsageError('Expected one JSON object')
        json.dumps(data, ensure_ascii=False).encode('utf-8')
        return data
    except UsageError:
        raise
    except (ValueError, RecursionError) as exc:
        raise UsageError('Cannot read one valid UTF-8 JSON object') from exc


def _arguments(args):
    data = {}
    if args.input is not None or args.json is not None:
        try:
            if args.input == '-':
                raw = sys.stdin.buffer.read(INPUT_LIMIT + 1)
            elif args.input is not None:
                with Path(args.input).open('rb') as stream:
                    raw = stream.read(INPUT_LIMIT + 1)
            else:
                raw = args.json.encode('utf-8')
            data = _read_json(raw)
        except UsageError:
            raise
        except (OSError, ValueError, RecursionError) as exc:
            raise UsageError('Cannot read one valid UTF-8 JSON object') from exc
    for key in ('session', 'project_id', 'document_id'):
        value = getattr(args, key)
        if value is not None:
            if key in data:
                raise UsageError(f'Provide {key} in only one place')
            data[key] = value
    return data


def _client(label):
    from .coordination import normalize_client
    from .log_records import process_birth
    client = os.getenv('EXIAOR_EDA_MCP_CLIENT_ID')
    if label is not None:
        if not label.strip():
            raise UsageError('Client label cannot be empty')
        client = 'cli-' + label.strip()
    elif not client:
        pid = os.getppid()
        client = f'cli-shell-{pid}-{process_birth(pid) or os.getpid()}'
    return normalize_client({'id': client, 'name': 'exiaor-eda-mcp CLI', 'pid': os.getpid()})


def _invocation(command, args):
    if command == 'selection':
        if not 0 <= args.wait_change <= 3600:
            raise UsageError('Expected --wait-change from 0 to 3600 seconds')
        return 'eda_selection', dict(session=args.session, project_id=args.project_id,
                                     document_id=args.document_id, mouse=args.mouse, details=args.details)
    if command == 'sessions':
        return 'eda_sessions', {}
    if command == 'documents':
        return 'eda_documents', dict(session=args.session, project_id=args.project_id or '',
                                     include_projects=False)
    if command == 'artifact':
        return 'artifact_export', {'artifact_id': args.artifact_id}
    if command == 'jobs':
        return 'engineering_jobs', dict(state=args.state, session=args.session, project_id=args.project_id,
                                        document_id=args.document_id, include_other_clients=args.all,
                                        before=args.before, limit=args.limit)
    if command == 'job':
        if args.steps and (args.wait or args.progress):
            raise UsageError('--steps cannot be combined with --wait or --progress')
        action = 'steps' if args.steps else 'cancel' if args.cancel else 'status'
        return 'engineering_job_' + action, {'job_id': args.job_id}
    if command == 'call':
        return args.tool, _arguments(args)
    return getattr(args, 'tool', ''), {}


def _dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def tool_error(exc, configuration, receipt):
    from .log_records import message
    from .transport import IncompatibleBackendError, RequestError, ServiceStoppedError
    from mcp.server.mcpserver.exceptions import ToolError
    from pydantic import ValidationError
    cause = exc.__cause__
    # FastMCP can wrap the handler's ToolError in another ToolError.
    # Only unwrap known wrappers, never expose arbitrary exception details.
    for _ in range(3):
        if not isinstance(cause, ToolError) or cause.__cause__ is None:
            break
        cause = cause.__cause__
    if isinstance(exc, (IncompatibleBackendError, RequestError, ServiceStoppedError)):
        cause = exc
    reason = getattr(cause, 'code', None) or type(exc).__name__
    if isinstance(cause, ValidationError):
        # Never echo opaque input_value or model repr from a validation failure.
        fields = ['.'.join(map(str, e['loc'])) + ' (' + e['type'] + ')'
                  for e in cause.errors(include_input=False, include_url=False, include_context=False)[:8]]
        reason, detail = 'invalid_arguments', 'Invalid tool arguments: ' + ', '.join(fields)
    elif isinstance(cause, (IncompatibleBackendError, RequestError, ServiceStoppedError)):
        detail = cause
    elif isinstance(exc, (ToolError, UsageError, PermissionError)):
        detail = exc
    else:
        detail = 'Tool could not complete. Check the local logs.'
    value = dict(state='error', reason=reason, message=message(detail, (configuration.token,)), **receipt)
    if isinstance(cause, RequestError) and cause.trace_id:
        value['trace_id'] = cause.trace_id
    if isinstance(cause, (IncompatibleBackendError, ServiceStoppedError)):
        value.update(request_sent=False, next='doctor --no-start --editor')
    if receipt.get('job_id'):
        value['next'] = 'Read this job again. Do not resubmit the operation.'
    return value


def tool_command(argv, configuration):
    command = argv[0]
    receipt = {}
    try:
        args = _parser(command).parse_args(argv[1:])
        if command == 'tools' and (args.offset < 0 or not 1 <= args.limit <= 500 or len(args.query) > 160):
            raise UsageError('Expected offset >= 0, limit 1..500 and query up to 160 characters')
        wait = getattr(args, 'wait', 0)
        if not 0 <= wait <= 86400:
            raise UsageError('Expected --wait in seconds from 0 to 86400')
        name, data = _invocation(command, args)
        from .tool_invocation import execute, exit_code
        client = _client(getattr(args, 'client', None))
        # Reserve the output before dispatch. An I/O failure must never repeat a write.
        destination = args.output.open('x', encoding='utf-8') if args.output else nullcontext(sys.stdout)
        with destination as output:
            try:
                if command == 'pipe':
                    from .tool_stream import stream
                    return asyncio.run(stream(configuration, client, args, output, receipt))
                value = asyncio.run(execute(configuration, client, command, name, data, args, receipt))
                code = exit_code(value, strict=getattr(args, 'strict', False), tool=name, arguments=data)
            except Exception as exc:
                if command == 'pipe' and isinstance(exc, OSError):
                    raise
                value, code = tool_error(exc, configuration, receipt), 2
            print(_dump(value), file=output, flush=True)
        return code
    except KeyboardInterrupt:
        print(_dump(dict(state='interrupted', **receipt,
                         message='Observation stopped. Check job status before taking any other action.')),
              file=sys.stderr)
        return 130
    except (UsageError, ValueError, OSError) as exc:
        reason = 'invalid_input' if isinstance(exc, ValueError) else 'output_error'
        detail = str(exc) if isinstance(exc, ValueError) else 'Cannot create or write the requested output'
        print(_dump(dict(state='error', reason=reason, message=detail, **receipt)), file=sys.stderr)
        return 2
