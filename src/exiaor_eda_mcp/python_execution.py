"""Supervised local Python processes and an authenticated same-tool SDK broker.

User code runs with the user's OS permissions. These limits provide reliability,
not an adversarial security sandbox. Only the SDK route is tool-allowlisted.
"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
from uuid import uuid4

from .coordination import normalize_client, validate_public_parameters
from .python_runtime import runtime_executable
from .responses import pack

MAX_MESSAGE = 16 * 1024 * 1024
OUTPUT_LIMIT = 1024 * 1024
TERMINAL = {'completed', 'failed', 'cancelled', 'timed_out', 'interrupted'}


def _extract_error_content(content) -> str:
    if isinstance(content, list):
        parts = [getattr(block, 'text', str(block)) for block in content]
        text = '\n'.join(part for part in parts if part).strip()
        if text:
            return text
    return str(content)


def _unwrap_tool_error(error: Exception) -> Exception:
    current = error
    for _ in range(4):
        cause = getattr(current, '__cause__', None)
        if not isinstance(cause, Exception) or cause is current:
            break
        if type(current).__name__ in ('UnexpectedToolError', 'ToolError'):
            current = cause
            continue
        break
    return current


def json_bytes(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, TypeError) as error:
        raise ValueError('Expected finite JSON data') from error


def output_files(directory):
    files, warnings, total, visited = [], [], 0, 0
    root = directory.resolve()
    for base, directories, names in os.walk(directory, followlinks=False):
        directories[:] = [name for name in directories if not _is_link(Path(base) / name)]
        for name in names:
            visited += 1
            if visited > 1000:
                warnings.append('File collection stopped at 1000 files')
                return files, warnings
            path = Path(base) / name
            if _is_link(path) or not path.resolve().is_relative_to(root) or not path.is_file():
                warnings.append(f'Skipped non-regular output: {path.relative_to(directory)}')
                continue
            size = path.stat().st_size
            if size > 20 * 1024 * 1024 or total + size > 50 * 1024 * 1024:
                warnings.append(f'Output file exceeds collection limit: {path.relative_to(directory)}')
                continue
            digest = hashlib.sha256()
            with path.open('rb') as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    digest.update(chunk)
            files.append({'name': path.relative_to(directory).as_posix(), 'path': str(path.resolve()),
                          'bytes': size, 'sha256': digest.hexdigest()})
            total += size
    return files, warnings


def _is_link(path):
    return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)


class PythonExecutions:
    def __init__(self, service):
        self.service = service
        self.tasks = {}
        self.active = {}
        db = service.store.db
        db.execute('CREATE TABLE IF NOT EXISTS python_executions (id TEXT PRIMARY KEY, value TEXT)')
        for key, raw in db.execute('SELECT id,value FROM python_executions').fetchall():
            row = json.loads(raw)
            if row['state'] not in TERMINAL:
                row.update(state='interrupted', error='Backend restarted; inspect recorded EDA calls/jobs before any retry')
                self._save(row)
        db.commit()

    def _save(self, row):
        self.service.store.db.execute('INSERT OR REPLACE INTO python_executions VALUES (?,?)',
                                      (row['execution_id'], json.dumps(row, ensure_ascii=False)))
        self.service.store.db.commit()

    def _load(self, key, client):
        found = self.service.store.db.execute('SELECT value FROM python_executions WHERE id=?', (key,)).fetchone()
        if not found:
            raise ValueError('Unknown Python execution')
        row = json.loads(found[0])
        if normalize_client(client)['id'] != row['owner']['id']:
            raise ValueError('Only the execution owner may inspect or cancel it')
        return row

    async def preflight(self, parameters, client):
        """Same payload validation as submit, without registering or starting work."""
        from .python_inputs import prepare, INPUT_LIMIT
        try:
            prepared = prepare(self.service.store, parameters)
            from .mcp_server import create_server
            server = create_server(self.service.settings)
            names = {tool.name for tool in await server.list_tools()}
            missing = set(prepared['allowed']) - names
            if missing:
                raise ValueError(f'Unknown allowed_tools: {sorted(missing)}')
        except (ValueError, KeyError, TypeError) as error:
            return {'state': 'rejected', 'reason': str(error), 'input_limit_bytes': INPUT_LIMIT,
                    'next_action': 'project_artifact_inputs' if '8 MiB' in str(error) else 'correct_parameters',
                    'execution_started': False}
        owner = normalize_client(client)
        own = [key for key, state in self.active.items() if state['row']['owner']['id'] == owner['id']]
        available = max(0, 2 - len(self.tasks))
        coordination = self.service.coordinator.snapshot()
        coordination['blocks'] = self.service.store.host_blocks()
        return {'state': 'ready' if available else 'busy', 'available_slots': available,
                'active_execution_ids': own, 'input_bytes': prepared['input_bytes'], 'input_limit_bytes': INPUT_LIMIT,
                'artifact_pages': prepared['artifact_pages'], 'execution_started': False,
                'eda_coordination': coordination,
                'job_slots_available': max(0, 4 - len(self.service.jobs.tasks)),
                'next_action': 'submit' if available else 'wait_for_execution_status' if own else 'wait_for_execution_capacity',
                'note': 'Capacity is a snapshot; submit revalidates before reserving a slot.'}

    async def submit(self, parameters, client):
        if len(self.tasks) >= 2:
            raise ValueError('At most two Python executions may run concurrently')
        from .python_inputs import prepare
        prepared = prepare(self.service.store, parameters)
        code, timeout, inputs, artifacts, allowed = (prepared[k] for k in ('code', 'timeout', 'inputs', 'artifacts', 'allowed'))
        executable = str(await asyncio.to_thread(runtime_executable))
        owner = normalize_client(client)
        from .mcp_server import create_server
        from .mcp_logging import CURRENT_TOOL

        async def request_handler(settings, operation, values=None, **options):
            public = validate_public_parameters(values or {})
            with self.service.telemetry.span('python_tool', operation, client_id=owner['id'], execution_id=key):
                value = await self.service.dispatch(operation, {**public, '_client': owner})
                # Image wrappers need the original payload to construct MCP
                # ImageContent. _tool packs the completed wrapper response.
                if operation in {'visual.image', 'pcb.image', 'library.preview'}:
                    return value
                return pack(self.service.store, value, options.get('response_budget_bytes') or 48 * 1024)

        server = create_server(self.service.settings, request_handler=request_handler)
        schemas = {tool.name: tool for tool in await server.list_tools()}
        missing = set(allowed) - schemas.keys()
        if missing:
            raise ValueError(f'Unknown allowed_tools: {sorted(missing)}')
        # No await between the second capacity check and registration.
        if len(self.tasks) >= 2:
            raise ValueError('At most two Python executions may run concurrently')
        key = uuid4().hex
        root = self.service.settings.directory / 'python-executions' / key
        work = root / 'work'
        work.mkdir(parents=True)
        input_id = self.service.store.save('python-input', {k: v for k, v in parameters.items() if not k.startswith('_')})
        row = {'execution_id': key, 'state': 'queued', 'owner': owner, 'submitted_at': time.time(),
               'timeout_seconds': timeout, 'input_artifact_id': input_id, 'allowed_tools': sorted(set(allowed)),
               'directory': str(work), 'calls': [], 'files': [], 'warnings': [], 'result': None,
               'stdout': '', 'stderr': '', 'stdout_truncated': False, 'stderr_truncated': False}
        state = {'row': row, 'cancel': asyncio.Event(), 'server': server, 'schemas': schemas,
                 'token': secrets.token_urlsafe(32), 'work': work, 'executable': executable,
                 'bootstrap': {'code': code, 'inputs': inputs, 'artifacts': artifacts},
                 'connections': set(), 'authenticated': False, 'stopping': False, 'finish': None}
        self._save(row)
        self.active[key] = state
        token = CURRENT_TOOL.set(None)
        try:
            self.tasks[key] = asyncio.create_task(self._run(state))
        finally:
            CURRENT_TOOL.reset(token)
        return {'execution_id': key, 'state': 'queued', 'owner': owner,
                'scope': 'Local code with user OS permissions; EDA changes are not rolled back by cancellation'}

    def status(self, key, client):
        row = self._load(key, client)
        value = dict(row)
        for field in ('stdout', 'stderr'):
            value[field] = row.get(field, '').encode('utf-8')[:8192].decode('utf-8', errors='ignore')
            value[field + '_preview_truncated'] = len(row.get(field, '').encode('utf-8')) > 8192
        value['calls_total'] = len(row.get('calls', []))
        value['calls'] = row.get('calls', [])[-10:]
        value['result'] = pack(self.service.store, row.get('result'), 16 * 1024)
        value['read_with'] = 'artifact_slice on artifact_id for complete retained logs, results and call receipts'
        return value

    def cancel(self, key, client):
        row = self._load(key, client)
        if key in self.active:
            self.active[key]['cancel'].set()
            self.active[key]['stopping'] = True
            self.active[key]['row']['state'] = 'cancelling'
            self._save(self.active[key]['row'])
        return {'execution_id': key, 'state': 'cancelling' if key in self.active else row['state'],
                'scope': 'Stops Python; in-flight EDA calls retain receipts and submitted jobs remain queryable'}

    async def _rpc(self, state, reader, writer):
        task = asyncio.current_task()
        state['connections'].add(task)
        try:
            raw = await asyncio.wait_for(reader.readline(), 5)
            hello = json.loads(raw)
            if (state['authenticated'] or state['stopping'] or not isinstance(hello, dict)
                    or not secrets.compare_digest(str(hello.get('token', '')), state['token'])):
                return
            state['authenticated'] = True
            writer.write(b'{"ok":true}\n')
            await writer.drain()
            while not state['stopping']:
                raw = await reader.readline()
                if not raw:
                    break
                message = json.loads(raw)
                if not isinstance(message, dict) or type(message.get('id')) is not int:
                    raise ValueError('Malformed SDK request')
                reply = {'id': message['id']}
                try:
                    if message.get('method') == 'finish':
                        result = message.get('result')
                        if len(json_bytes(result)) > 8 * 1024 * 1024:
                            raise ValueError('JSON result exceeds 8 MiB')
                        state['finish'] = {'result': result, 'error': str(message['error'])[:16000] if message.get('error') else None}
                        value = None
                    else:
                        value = await self._tool(state, message)
                    reply.update(ok=True, result=value)
                except Exception as error:
                    reply.update(ok=False, error=f'{type(error).__name__}: {error}')
                payload = json_bytes(reply)
                if len(payload) > MAX_MESSAGE:
                    payload = json_bytes({'id': message['id'], 'ok': False, 'error': 'SDK response exceeds 16 MiB'})
                writer.write(payload + b'\n')
                await writer.drain()
                if message.get('method') == 'finish':
                    break
        except (OSError, ValueError, TimeoutError, asyncio.LimitOverrunError) as error:
            if state['authenticated'] and not state['stopping']:
                state['row']['warnings'].append(f'Worker protocol closed: {type(error).__name__}')
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            state['connections'].discard(task)

    async def _tool(self, state, message):
        name = message.get('tool')
        if not isinstance(name, str) or name not in state['row']['allowed_tools']:
            raise ValueError('Tool is not in this execution allowed_tools')
        if message.get('method') == 'schema':
            tool = state['schemas'][name]
            return {'name': name, 'description': tool.description, 'input_schema': tool.input_schema}
        if message.get('method') != 'call':
            raise ValueError('Unknown SDK method')
        arguments = validate_public_parameters(message.get('arguments', {}))
        if len(state['row']['calls']) >= 1000:
            raise ValueError('Execution reached 1000 SDK tool calls')
        receipt = {'tool': name, 'state': 'running', 'started_at': time.time(),
                   'argument_keys': sorted(arguments)}
        state['row']['calls'].append(receipt)
        self._save(state['row'])
        try:
            response = await state['server'].call_tool(name, arguments)
            if getattr(response, 'is_error', False):
                raise RuntimeError(_extract_error_content(response.content))
            value = response.structured_content
            if value is None:
                value = {'content': [block.model_dump(mode='json', by_alias=True) for block in response.content]}
            value = pack(self.service.store, value)
            receipt.update(state='completed', result=value)
            return value
        except Exception as error:
            unwrapped = _unwrap_tool_error(error)
            receipt.update(state='failed', error=f'{type(unwrapped).__name__}: {unwrapped}')
            if unwrapped is not error:
                raise unwrapped from error
            raise
        finally:
            receipt['finished_at'] = time.time()
            self._save(state['row'])

    async def _drain(self, reader, state, field):
        data = bytearray()
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            remaining = OUTPUT_LIMIT - len(data)
            data.extend(chunk[:max(0, remaining)])
            if len(chunk) > remaining:
                state['row'][field + '_truncated'] = True
        text = bytes(data).decode('utf-8', errors='replace').encode('utf-8')
        if len(text) > OUTPUT_LIMIT:
            state['row'][field + '_truncated'] = True
        state['row'][field] = text[:OUTPUT_LIMIT].decode('utf-8', errors='ignore')

    async def _process_exit(self, process):
        # Process.wait can wait for inherited output pipes after the parent has
        # exited. Observe parent exit, then close its Job before draining pipes.
        while process.returncode is None:
            await asyncio.sleep(.025)
        return process.returncode

    async def _run(self, state):
        row = state['row']
        process = listener = job = None
        wait_task = cancel_task = None
        drains = []
        outcome = 'failed'
        try:
            if state['cancel'].is_set():
                outcome = 'cancelled'
                return
            listener = await asyncio.start_server(lambda r, w: self._rpc(state, r, w), '127.0.0.1', 0, limit=MAX_MESSAGE)
            worker = (Path(state['executable']).parent / 'exiaor_eda_mcp_worker.py' if getattr(sys, 'frozen', False)
                      else Path(__file__).with_name('python_worker.py'))
            environment = {k: v for k, v in os.environ.items() if k.upper() in {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE'}}
            environment['PATH'] = str(Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32') if os.name == 'nt' else '/usr/bin:/bin'
            process = await asyncio.create_subprocess_exec(state['executable'], '-I', '-X', 'utf8', str(worker),
                       cwd=state['work'], env=environment, stdin=asyncio.subprocess.PIPE,
                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                       creationflags=0x08000000 if os.name == 'nt' else 0, start_new_session=os.name != 'nt')
            if os.name == 'nt':
                from .windows_job import WindowsJob
                job = WindowsJob()
                job.attach(process.pid)
            row.update(state='running', started_at=time.time(), pid=process.pid)
            self._save(row)
            drains = [asyncio.create_task(self._drain(getattr(process, field), state, field)) for field in ('stdout', 'stderr')]
            bootstrap = {**state['bootstrap'], 'token': state['token'], 'port': listener.sockets[0].getsockname()[1]}
            process.stdin.write(json_bytes(bootstrap) + b'\n')
            await process.stdin.drain()
            process.stdin.close()
            wait_task = asyncio.create_task(self._process_exit(process))
            cancel_task = asyncio.create_task(state['cancel'].wait())
            done, _ = await asyncio.wait({wait_task, cancel_task}, timeout=row['timeout_seconds'], return_when=asyncio.FIRST_COMPLETED)
            if cancel_task in done or state['cancel'].is_set():
                outcome = 'cancelled'
            elif wait_task not in done:
                outcome = 'timed_out'
            elif state['finish'] is not None and not state['finish'].get('error') and process.returncode == 0:
                outcome = 'completed'
            else:
                row['error'] = (state['finish'] or {}).get('error') or f'Python exited without a successful result (exit code {process.returncode})'
            if outcome in {'cancelled', 'timed_out'}:
                row.update(state='cancelling' if outcome == 'cancelled' else 'timing_out')
                self._save(row)
        except Exception as error:
            row['error'] = f'{type(error).__name__}: {error}'
        finally:
            state['stopping'] = True
            if listener:
                listener.close()
            if job:
                job.close()
            if process:
                if os.name != 'nt':
                    import signal
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.wait()
                row['exit_code'] = process.returncode
            if cancel_task:
                cancel_task.cancel()
                await asyncio.gather(cancel_task, return_exceptions=True)
            if wait_task:
                await asyncio.gather(wait_task, return_exceptions=True)
            if drains:
                await asyncio.gather(*drains, return_exceptions=True)
            # Broker tasks may be awaiting EDA. Preserve those calls and receipts.
            if state['connections']:
                await asyncio.gather(*list(state['connections']), return_exceptions=True)
            if listener:
                await listener.wait_closed()
            row['result'] = (state['finish'] or {}).get('result')
            try:
                row['files'], warnings = await asyncio.to_thread(output_files, state['work'])
                row['warnings'].extend(warnings)
            except OSError as error:
                row['warnings'].append(f'Output collection failed: {error}')
            row.update(state=outcome, finished_at=time.time())
            row['artifact_id'] = self.service.store.save('python-execution', dict(row))
            self._save(row)
            self.active.pop(row['execution_id'], None)
            self.tasks.pop(row['execution_id'], None)

    async def close(self):
        for state in self.active.values():
            state['stopping'] = True
            state['cancel'].set()
        if self.tasks:
            await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)
