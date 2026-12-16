"""Transactional local EEXT installation through the current native manager.

The maintenance socket belongs to the editor, not the extension being unloaded.
Only immutable local publications and the native package backup can be installed.
"""
import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import time
from uuid import uuid4
import zipfile

from exiaor_eda_mcp.updates import version

UUID = 'c6c84daaf76a43428bd91fe1f30462ab'
PROBE_UUID = '7723fa85cce44aec846dbbd51f24da10'
HOST = '4.1.126'
MAX_PACKAGE = 4 * 1024 * 1024
TERMINAL = {'completed', 'rolled_back', 'failed'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def validate_package(data, *, uuid=UUID, expected_version=None):
    """Bound and validate the complete ZIP before the current shell is stopped."""
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_PACKAGE:
        raise ValueError('Invalid shell package size')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > 256 or sum(e.file_size for e in entries) > 16 * 1024 * 1024:
                raise ValueError('Shell package exceeds extraction limits')
            names = set()
            for entry in entries:
                path = PurePosixPath(entry.filename)
                if (entry.filename in names or path.is_absolute() or '..' in path.parts
                        or '\\' in entry.orig_filename or ':' in entry.filename or not path.parts
                        or (entry.external_attr >> 16) & 0o170000 == 0o120000 or entry.flag_bits & 1):
                    raise ValueError('Invalid or duplicate shell package entry')
                names.add(entry.filename)
            if 'extension.json' not in names or archive.getinfo('extension.json').file_size > 32768:
                raise ValueError('Shell manifest is missing or too large')
            manifest = json.loads(archive.read('extension.json'))
            if not isinstance(manifest, dict) or not isinstance(manifest.get('entry'), str):
                raise ValueError('Shell manifest must declare a string entry point')
            if manifest.get('uuid') != uuid or uuid not in {UUID, PROBE_UUID}:
                raise ValueError('Shell package UUID mismatch')
            version(manifest['version'])
            if expected_version and manifest['version'] != expected_version:
                raise ValueError('Shell package version mismatch')
            entry = manifest.get('entry', '').removeprefix('./').lstrip('/')
            if not entry.endswith('.js'):
                entry += '.js'
            if entry not in names or not entry.endswith('.js') or not archive.read(entry):
                raise ValueError('Shell entry point is missing')
            if uuid == UUID and (manifest.get('name') != 'otool-eda-link'
                                 or not {'dist/settings.js', 'iframe/settings.html'}.issubset(names)):
                raise ValueError('Incomplete EXIAOR shell package')
            if uuid == UUID:
                source = archive.read(entry).decode('utf-8')
                shell = re.search(r'\bvar SHELL = [\'"]([0-9.]+)[\'"]', source)
                if not shell or shell[1] != manifest['version']:
                    raise ValueError('Shell bootstrap and manifest versions differ')
            if archive.testzip() is not None:
                raise ValueError('Shell package CRC mismatch')
            return {'uuid': uuid, 'name': manifest['name'], 'version': manifest['version'],
                    'sha256': digest(data), 'bytes': len(data)}
    except (zipfile.BadZipFile, KeyError, TypeError, UnicodeError) as error:
        raise ValueError('Invalid EEXT package') from error


class ShellFeed:
    def __init__(self, runtime_feed):
        self.runtime_feed = runtime_feed
        self.error = None

    def read(self):
        try:
            folder = self.runtime_feed.directory
            path = folder / 'shell.json'
            if path.stat().st_size > 8192:
                raise ValueError('Shell publication manifest is too large')
            publication = json.loads(path.read_text(encoding='utf-8'))
            sha = publication['sha256']
            if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha):
                raise ValueError('Invalid shell publication hash')
            if (publication.get('installer_protocol') != 1 or publication.get('host_version') != HOST
                    or publication['filename'] != f'shell-{sha}.eext'):
                raise ValueError('Unsupported shell publication contract')
            package = folder / publication['filename']
            if not package.resolve().is_relative_to(folder.resolve()) or package.stat().st_size > MAX_PACKAGE:
                raise ValueError('Shell publication escapes its directory or exceeds limits')
            data = package.read_bytes()
            validated = validate_package(data, expected_version=publication['version'])
            if any(publication.get(k) != validated[k] for k in validated):
                raise ValueError('Shell package differs from its publication')
            runtime = self.runtime_feed.read()
            if (not runtime or runtime['version'] != publication['version']
                    or runtime['sha256'] != publication.get('runtime_sha256')
                    or runtime['min_shell_version'] != publication.get('min_shell_version')):
                raise ValueError('Shell and runtime publications do not match')
            self.error = None
            return {**publication, 'data': data}
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.error = str(error)
            return None


class ShellUpdater:
    def __init__(self, service):
        self.service = service
        self.feed = ShellFeed(service.runtime_feed)
        self.peers = {}
        self.pending = {}
        self.task = None
        self.active = None
        self.selftesting = False
        self.health_timeout = 45
        self.command_timeout = 50
        self.directory = service.settings.directory / 'shell-updates'
        self.state_path = self.directory / 'state.json'
        self.blocked = {}
        self.last = None
        self.startup_error = None
        try:
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
            self.blocked = state.get('blocked', {})
            identifier = state.get('last')
            if isinstance(identifier, str) and re.fullmatch('[a-f0-9]{32}', identifier):
                self.last = json.loads((self.directory / f'{identifier}.json').read_text(encoding='utf-8'))
                if self.last['state'] not in TERMINAL:
                    self.active = self.last
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.startup_error = f'Shell recovery journal could not be read: {error}'

    @property
    def busy(self):
        return self.active is not None or self.selftesting or self.startup_error is not None

    def save(self, record, state=None, **values):
        if state:
            record['state'] = state
        record.update(values, updated_at=time.time())
        self.last = record
        atomic_json(self.directory / f'{record["id"]}.json', record)
        atomic_json(self.state_path, {'last': record['id'], 'blocked': self.blocked})
        self.service.store.log('shell.update', id=record['id'], state=record['state'])

    def summary(self):
        publication = self.feed.read()
        return {'published': {k: v for k, v in publication.items() if k != 'data'} if publication else None,
                'error': self.startup_error or self.feed.error, 'busy': self.busy, 'last': self.last,
                'blocked': dict(self.blocked),
                'hosts': [{'instance_id': k, 'host_version': v['host_version'], 'installer_protocol': 1}
                          for k, v in self.peers.items()]}

    def assert_idle(self):
        service = self.service
        if (service.pending or service.active_operations or service.unsettled_writes or service.jobs.tasks
                or any(deadline > time.monotonic() for deadline in service.host_settle_until.values())
                or service.python_executions.tasks or any(p.get('updating') for p in service.extensions.values())):
            raise ValueError('Shell update waits for active operations, Python executions and unresolved host writes')
        instances = {p.get('instance_id') for p in service.extensions.values()}
        if any(b.get('instance_id') in instances for b in service.store.host_blocks()):
            raise ValueError('Shell update waits for unresolved writes in the current EDA instance')

    def begin(self, session, *, reload=False, test_rollback=False):
        if self.busy:
            if self.active:
                return {'id': self.active['id'], 'state': self.active['state']}
            raise ValueError(self.startup_error or 'Native shell self-test is active')
        peer = self.service.extensions.get(session)
        if not peer:
            raise ValueError('Refresh the connected EDA session before a shell update')
        host = peer['instance_id']
        if host not in self.peers or self.peers[host]['host_version'] != HOST:
            raise ValueError('The EDA 4.1.126 native shell coordinator is not connected')
        self.assert_idle()
        publication = self.feed.read()
        if not publication:
            raise ValueError(self.feed.error)
        if publication['sha256'] in self.blocked:
            raise ValueError('This shell package previously failed; publish a repaired version')
        if not reload:
            target = version(publication['version'])
            if version(peer.get('shell_version')) >= target:
                raise ValueError('外壳已是当前版本或更高版本，无需重复安装。')
            running = version(peer.get('version'))
            if running > target or (running == target and peer.get('runtime_hash') != publication['runtime_sha256']):
                raise ValueError('插件运行版本较新或同版本摘要冲突，已停止安装。')
        record = {'id': uuid4().hex, 'instance_id': host, 'state': 'preflight', 'started_at': time.time(),
                  'target': {k: v for k, v in publication.items() if k != 'data'},
                  'runtime_before': {k: peer.get(k) for k in ('version', 'shell_version', 'runtime_hash')},
                  'document_before': peer.get('document'), 'reload': reload,
                  'verification_fault': bool(test_rollback)}
        if test_rollback and not reload:
            raise ValueError('Rollback verification requires an unchanged-package native reload')
        self.active = record  # Global barrier is set before yielding to another client.
        self.save(record)
        self.task = asyncio.create_task(self.run(record, publication))
        return {'id': record['id'], 'state': record['state']}

    def begin_selftest(self, session):
        if self.busy:
            raise ValueError('Shell maintenance is already active')
        peer = self.service.extensions.get(session, {})
        if peer.get('instance_id') not in self.peers:
            raise ValueError('Refresh the EDA session with a connected native coordinator')
        self.assert_idle()
        record = {'id': uuid4().hex, 'instance_id': peer['instance_id'], 'uuid': PROBE_UUID,
                  'state': 'self_testing', 'started_at': time.time(), 'tests': []}
        self.selftesting = True
        self.active = record
        self.save(record)
        self.task = asyncio.create_task(self.selftest(record))
        return {'id': record['id'], 'state': record['state']}

    @staticmethod
    def probe_package(number, *, unhealthy=False):
        value = 'injected-unhealthy-startup' if unhealthy else number
        code = ('var edaEsbuildExportName = {activate: function() {'
                f'globalThis.__otool_native_shell_test_version = {json.dumps(value)};'
                'globalThis.__otool_native_shell_test_activations = '
                '(globalThis.__otool_native_shell_test_activations || 0) + 1;}};')
        manifest = {'uuid': PROBE_UUID, 'name': 'otool-shell-probe', 'displayName': 'EXIAOR Shell Update Probe',
                    'version': number, 'entry': '/dist/index.js', 'engines': {'eda': '*'},
                    'description': 'Temporary native installer verification; removed after testing.',
                    'publisher': 'EXIAOR', 'license': 'AGPL-3.0-only', 'categories': ['Tools'], 'keywords': ['test'],
                    'activationEvents': {'onStartupFinished': True}}
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('extension.json', json.dumps(manifest))
            archive.writestr('dist/index.js', code)
        data = stream.getvalue()
        return {**validate_package(data, uuid=PROBE_UUID), 'data': data, 'runtime_sha256': digest(code.encode())}

    async def selftest(self, record):
        owned = set()
        installed = False
        try:
            existing = await self.call(record, 'inspect')
            if existing.get('installed'):
                raise ValueError('The probe UUID already exists; it will not be overwritten')
            baseline = self.probe_package('1.0.0')
            owned.add(baseline['sha256'])
            result = await self.mutation(record, 'install',
                **{k: baseline[k] for k in ('name', 'version', 'sha256', 'bytes')},
                package_base64=base64.b64encode(baseline['data']).decode('ascii'), expected_sha256=None)
            if result.get('state') != 'completed':
                raise RuntimeError(result.get('error', 'Probe installation failed'))
            installed = True
            initial = await self.call(record, 'inspect')
            if initial.get('probe_version') != '1.0.0':
                raise RuntimeError('Probe startup was not executed')
            record['tests'].append({'case': 'native_install', 'passed': True})
            target = self.probe_package('1.0.1')
            fault = self.probe_package('1.0.2', unhealthy=True)
            for name, publication, reload in [('upgrade', target, False), ('reload', target, True), ('failed_health_rollback', fault, False)]:
                owned.add(publication['sha256'])
                before = await self.call(record, 'inspect')
                child = {'id': uuid4().hex, 'instance_id': record['instance_id'], 'uuid': PROBE_UUID,
                         'state': 'preflight', 'started_at': time.time(), 'reload': reload,
                         'target': {k: v for k, v in publication.items() if k != 'data'},
                         'runtime_before': {'version': before['version']}}
                self.active = child
                saved_timeout = self.health_timeout
                if name == 'failed_health_rollback':
                    self.health_timeout = 2
                try:
                    await self.run(child, publication)
                finally:
                    self.health_timeout = saved_timeout
                self.active = record
                after = await self.call(record, 'inspect')
                expected_state = 'rolled_back' if name == 'failed_health_rollback' else 'completed'
                passed = child['state'] == expected_state and after.get('probe_version') == '1.0.1'
                if reload:
                    passed = passed and after.get('probe_activations', 0) > before.get('probe_activations', 0)
                record['tests'].append({'case': name, 'passed': passed, 'receipt_id': child['id'], 'state': child['state']})
                self.save(record)
                if not passed:
                    raise RuntimeError(f'Native shell self-test failed: {name}')
            self.save(record, 'completed', finished_at=time.time())
        except Exception as error:
            self.save(record, 'failed', error=str(error), finished_at=time.time())
        finally:
            if installed:
                try:
                    current = await self.call(record, 'inspect')
                    if current.get('sha256') not in owned:
                        raise RuntimeError('Probe package changed externally; cleanup stopped')
                    removed = await self.mutation(record, 'remove_probe', expected_sha256=current['sha256'])
                    if removed.get('state') != 'completed' or removed.get('result', {}).get('installed'):
                        raise RuntimeError('Probe cleanup was not confirmed')
                    self.save(record, probe_removed=True)
                except Exception as error:
                    self.save(record, 'failed', cleanup_error=str(error))
            self.selftesting = False
            self.active = None

    async def connection(self, socket, hello):
        host = hello.get('instance_id')
        if (not isinstance(host, str) or not 0 < len(host) <= 160
                or hello.get('installer_protocol') != 1 or hello.get('host_version') != HOST):
            await socket.close(1008, 'Unsupported native shell coordinator')
            return
        old = self.peers.get(host)
        if old and old['socket'] is not socket:
            await old['socket'].close(1000, 'Native coordinator reconnected')
        peer = {'socket': socket, 'host_version': HOST}
        self.peers[host] = peer
        if self.active and (self.task is None or self.task.done()) and self.active['instance_id'] == host:
            self.task = asyncio.create_task(self.recover(self.active))
        try:
            async for raw in socket:
                message = json.loads(raw)
                pending = self.pending.get(message.get('id'))
                if message.get('type') == 'shell.result' and pending and pending[0] is socket and not pending[1].done():
                    if message.get('ok'):
                        pending[1].set_result(message.get('result'))
                    else:
                        pending[1].set_exception(RuntimeError(str(message.get('error'))))
        finally:
            if self.peers.get(host) is peer:
                self.peers.pop(host, None)
            for owner, future in list(self.pending.values()):
                if owner is socket and not future.done():
                    future.set_exception(ConnectionError('Native shell coordinator disconnected'))

    async def call(self, record, action, **parameters):
        peer = self.peers.get(record['instance_id'])
        if not peer:
            raise ConnectionError('Native shell coordinator is disconnected')
        identifier = uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[identifier] = (peer['socket'], future)
        try:
            if parameters.get('expected_sha256', 'present') is None:
                parameters.pop('expected_sha256')  # Native absent package has an undefined digest.
            await peer['socket'].send(json.dumps({'type': 'shell.command', 'id': identifier,
                'uuid': record.get('uuid', UUID), 'action': action, **parameters}))
            return await asyncio.wait_for(future, self.command_timeout)
        finally:
            self.pending.pop(identifier, None)

    async def mutation(self, record, action, **parameters):
        transaction = uuid4().hex
        self.save(record, native_transaction=transaction, native_action=action)
        try:
            result = await self.call(record, action, transaction=transaction, **parameters)
        except (TimeoutError, ConnectionError):
            result = await self.settled(record, transaction)
        if result.get('state') == 'running':
            result = await self.settled(record, transaction)
        if result.get('state') not in {'completed', 'failed'}:
            raise TimeoutError('Native write outcome is unknown; installation was not replayed')
        return result

    async def settled(self, record, transaction):
        deadline = time.monotonic() + self.command_timeout
        while time.monotonic() < deadline:
            try:
                result = await self.call(record, 'transaction', transaction=transaction)
                if result.get('state') in {'completed', 'failed'}:
                    return result
                if result.get('state') == 'unknown':
                    return result
            except (ConnectionError, TimeoutError):
                pass
            await asyncio.sleep(.5)
        raise TimeoutError('Native shell operation has not settled; no rollback write was sent')

    async def backup(self, record):
        before = await self.call(record, 'backup')
        if not before.get('installed') or not before.get('flags', {}).get('isEnable'):
            raise ValueError('An enabled installed EXIAOR shell is required for automatic replacement')
        data = base64.b64decode(before.pop('package_base64'), validate=True)
        meta = validate_package(data, uuid=record.get('uuid', UUID), expected_version=before['version'])
        if meta['sha256'] != before['sha256'] or meta['bytes'] != before['bytes']:
            raise ValueError('Native shell backup hash mismatch')
        package_path = self.directory / f'{record["id"]}.backup.eext'
        self.directory.mkdir(parents=True, exist_ok=True)
        package_path.write_bytes(data)
        configs = before.pop('configs')
        config_path = self.directory / f'{record["id"]}.configs.json'
        atomic_json(config_path, configs)
        config_path.chmod(0o600)
        self.save(record, 'backed_up', before=before, backup_path=str(package_path), config_path=str(config_path),
                  config_backup_sha256=digest(config_path.read_bytes()))
        return before

    async def health(self, record, expected, runtime, *, since):
        deadline = time.monotonic() + self.health_timeout
        while time.monotonic() < deadline:
            current = await self.call(record, 'inspect')
            if not current.get('installed') or current.get('sha256') != expected['sha256']:
                raise RuntimeError('Installed shell package hash mismatch')
            if current.get('flags') != expected['flags'] or current.get('config_sha256') != expected['config_sha256']:
                raise RuntimeError('Shell permissions or durable configuration changed')
            if record.get('uuid') == PROBE_UUID:
                if current.get('probe_version') == runtime['version']:
                    return current
            else:
                for peer in self.service.extensions.values():
                    if (peer.get('instance_id') == record['instance_id']
                            and peer.get('shell_version') == expected['version']
                            and peer.get('version') == runtime['version']
                            and peer.get('runtime_hash') == runtime['runtime_hash']
                            and peer.get('native_document_heartbeat', 0) >= since
                            and peer.get('update_state') == '自动更新已启用' and not peer.get('update_error')):
                        return current
            await asyncio.sleep(.3)
        raise TimeoutError('New shell did not pass native package, reload and runtime health checks')

    async def run(self, record, publication):
        write_started = False
        try:
            before = await self.backup(record)
            if version(publication['version']) < version(before['version']):
                raise ValueError('Shell downgrade refused')
            if not record['reload'] and publication['version'] == before['version'] and publication['sha256'] != before['sha256']:
                raise ValueError('Same-version shell content conflict')
            if record['reload'] and before['sha256'] != publication['sha256']:
                raise ValueError('Reload requires the installed package to match the publication')
            self.save(record, 'installing')
            write_started = True
            since = time.time()
            parameters = {'expected_sha256': before['sha256']}
            if not record['reload']:
                parameters.update({k: publication[k] for k in ('name', 'version', 'sha256', 'bytes')})
                parameters['package_base64'] = base64.b64encode(publication['data']).decode('ascii')
            result = await self.mutation(record, 'reload' if record['reload'] else 'install', **parameters)
            if result['state'] != 'completed':
                raise RuntimeError(result.get('error', 'Native shell installation failed'))
            self.save(record, 'verifying')
            if record.get('verification_fault'):
                raise RuntimeError('Deliberate verification fault after native reload; exercising exact-package recovery')
            expected = {**before, **{k: publication[k] for k in ('version', 'sha256', 'bytes')}}
            current = await self.health(record, expected,
                {'version': publication['version'], 'runtime_hash': publication['runtime_sha256']}, since=since)
            self.save(record, 'completed', after=current, finished_at=time.time())
        except (TimeoutError, ConnectionError) as error:
            # An unresolved native mutation cannot safely be followed by another write.
            if write_started and record['state'] == 'installing':
                self.save(record, 'uncertain', error=str(error))
                if not record.get('verification_fault'):
                    from exiaor_eda_mcp.incident_hooks import failure
                    failure(self.service.settings.directory, 'updater', 'update.install', error)
                return
            await self.fail(record, error, write_started)
        except Exception as error:
            await self.fail(record, error, write_started)
        finally:
            if record['state'] in TERMINAL:
                self.active = None
                for session in list(self.service.extensions):
                    await self.service.offer_update(session)

    async def fail(self, record, error, write_started):
        if not record.get('verification_fault'):
            from exiaor_eda_mcp.incident_hooks import failure
            failure(self.service.settings.directory, 'updater', 'update.install', error)
            self.blocked[record['target']['sha256']] = {'id': record['id'], 'error': str(error)}
        self.save(record, error=str(error))
        if not write_started:
            self.save(record, 'failed', finished_at=time.time())
            return
        try:
            await self.rollback(record)
        except (TimeoutError, ConnectionError) as rollback_error:
            self.save(record, 'uncertain', rollback_error=str(rollback_error))
        except Exception as rollback_error:
            self.save(record, 'rollback_failed', rollback_error=str(rollback_error), finished_at=time.time())

    async def rollback(self, record):
        current = await self.call(record, 'inspect')
        if current.get('installed') and current['sha256'] not in {record['before']['sha256'], record['target']['sha256']}:
            raise RuntimeError('A different shell was installed externally; automatic rollback stopped')
        package_path = Path(record['backup_path'])
        config_path = Path(record['config_path'])
        if (package_path.resolve() != (self.directory / f'{record["id"]}.backup.eext').resolve()
                or config_path.resolve() != (self.directory / f'{record["id"]}.configs.json').resolve()):
            raise ValueError('Shell rollback files escape the transaction directory')
        data = package_path.read_bytes()
        meta = validate_package(data, uuid=record.get('uuid', UUID), expected_version=record['before']['version'])
        if meta['sha256'] != record['before']['sha256']:
            raise ValueError('Shell rollback backup hash mismatch')
        config_data = config_path.read_bytes()
        if digest(config_data) != record['config_backup_sha256']:
            raise ValueError('Shell rollback configuration backup hash mismatch')
        configs = json.loads(config_data)
        self.save(record, 'rolling_back')
        since = time.time()
        result = await self.mutation(record, 'install', **{k: meta[k] for k in ('name', 'version', 'sha256', 'bytes')},
            package_base64=base64.b64encode(data).decode('ascii'), expected_sha256=current.get('sha256'), restore_configs=configs)
        if result['state'] != 'completed':
            raise RuntimeError(result.get('error', 'Native shell rollback failed'))
        self.save(record, 'verifying_rollback')
        restored = await self.health(record, record['before'], record['runtime_before'], since=since)
        self.save(record, 'rolled_back', after=restored, finished_at=time.time())

    async def recover(self, record):
        """Reconcile the last native transaction after backend/socket interruption."""
        try:
            transaction = record.get('native_transaction')
            if not transaction:
                self.save(record, 'failed', error='Interrupted before native installation; no write was sent')
            else:
                settled = await self.settled(record, transaction)
                if settled.get('state') not in {'completed', 'failed'}:
                    self.save(record, 'uncertain', error='Native transaction cannot be proved settled; no write replayed')
                    return
                await self.fail(record, RuntimeError('Interrupted shell update reconciled; restoring verified backup'), True)
        except Exception as error:
            self.save(record, 'uncertain', error=str(error))
        finally:
            if record['state'] in TERMINAL:
                self.active = None

    async def close(self):
        if self.task and not self.task.done():
            # Normal service stop is guarded; cancellation leaves its durable journal.
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
