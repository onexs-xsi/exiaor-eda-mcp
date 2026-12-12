import argparse
import asyncio
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile
from html.parser import HTMLParser

from . import __version__
from .config import settings, pairing
from .incident_hooks import process_hooks


def project_root():
    return Path(__file__).resolve().parents[2]


def validate_manifest(manifest):
    """Check fields consumed by the EDA loader and installed-extension detail view."""
    for key in ['name', 'displayName', 'description', 'publisher', 'license', 'entry']:
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            raise ValueError(f'Extension manifest requires a nonempty {key}')
    if not re.fullmatch(r'[a-z0-9-]{5,30}', manifest['name']):
        raise ValueError('Invalid extension name')
    if not re.fullmatch(r'[a-z0-9]{32}', manifest.get('uuid', '')):
        raise ValueError('Invalid extension UUID')
    keywords = manifest.get('keywords')
    if not isinstance(keywords, list) or not all(isinstance(word, str) for word in keywords):
        raise ValueError('keywords must be an array of strings: EDA detail rendering requires it')
    categories = manifest.get('categories')
    if not isinstance(categories, (str, list)) or not categories:
        raise ValueError('categories must be a nonempty string or array')
    if not isinstance(manifest.get('engines', {}).get('eda'), str):
        raise ValueError('engines.eda is required')
    if not re.fullmatch(r'\d+\.\d+\.\d+', manifest.get('version', '')):
        raise ValueError('Extension version must be major.minor.patch')


def build_extension():
    root = project_root()
    extension = root / 'extension'
    npm = shutil.which('npm.cmd') or shutil.which('npm')
    if not npm:
        raise RuntimeError('Node/npm is required to build the TypeScript extension')
    manifest = json.loads((extension / 'extension.json').read_text(encoding='utf-8'))
    validate_manifest(manifest)
    subprocess.run([npm, 'run', 'build'], cwd=extension, check=True)
    manifest = json.loads((extension / 'extension.json').read_text(encoding='utf-8'))
    validate_manifest(manifest)
    target = root / 'dist' / manifest['version'] / f'{manifest["name"]}-{manifest["version"]}.eext'
    target.parent.mkdir(exist_ok=True)
    entries = {'images/logo.png': root / 'src/exiaor_eda_mcp/data/exiaor.png',
               'extension.json': extension / 'extension.json', 'dist/index.js': extension / 'dist/index.js',
               'dist/settings.js': extension / 'dist/settings.js', 'iframe/settings.html': extension / 'iframe/settings.html',
               'LICENSE': root / 'LICENSE', 'README.md': extension / 'README.md', 'CHANGELOG.md': extension / 'CHANGELOG.md',
               'licenses/noble-hashes-MIT.txt': extension / 'node_modules/@noble/hashes/LICENSE'}
    class PackageReferences(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == 'script' and attrs.get('src'):
                source = attrs['src']
                if not source.startswith('/') or source.lstrip('/') not in entries:
                    raise ValueError(f'EDA iframe scripts require an existing package-root URL: {source}')
            if tag == 'form':
                raise ValueError('Settings must not use native form navigation in an EDA blob iframe')
    PackageReferences().feed(entries['iframe/settings.html'].read_text(encoding='utf-8'))
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, source in entries.items():
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, source.read_bytes())
    from .shell_updates import HOST, validate_package, atomic_json
    data = target.read_bytes()
    shell = validate_package(data)
    release = json.loads((target.parent / 'updates/latest.json').read_text(encoding='utf-8'))
    shell.update(installer_protocol=1, host_version=HOST, filename=f'shell-{shell["sha256"]}.eext',
                 runtime_sha256=release['sha256'], min_shell_version=release['min_shell_version'])
    publication = target.parent / 'updates'
    (publication / shell['filename']).write_bytes(data)
    atomic_json(publication / 'shell.json', shell)
    print(target)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    from .project_commands import COMMANDS, project_command
    if sys.argv[1:2] and sys.argv[1] in COMMANDS:
        raise SystemExit(project_command(sys.argv[1:], settings().directory))
    parser = argparse.ArgumentParser(prog='exiaor-eda-mcp')
    parser.add_argument('command', nargs='?', default='ui', choices=['ui', 'serve', 'service', 'doctor', 'pair', 'build-extension', 'update-status', 'check-update', 'telemetry', 'shell-update', 'shell-reload', 'shell-self-test', 'shell-rollback-test', 'index-api', 'stop', 'restart', 'migrate-profile', 'configure-mcp', 'render-svg', *COMMANDS])
    parser.add_argument('--session', help='Explicit connected EDA session for shell maintenance')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--backup-profile', type=Path, action='append', default=[])
    parser.add_argument('--apply', action='store_true', help='Apply the explicitly requested configure-mcp preview')
    parser.add_argument('--render-contract', type=Path)
    parser.add_argument('--upgrade-receipt', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--consent', choices=('on', 'off'), help='Explicitly enable or disable usage reporting')
    args = parser.parse_args()
    if args.command in ('serve', 'service', 'doctor', 'pair', 'restart', 'update-status') or args.command.startswith('shell-'):
        from .usage_reporting import identity
        if not identity(settings().directory):
            parser.error('未授权，服务未启动。请先在工作台查看使用统计说明并确认授权。')
    if args.command == 'render-svg':
        if args.render_contract is None:
            parser.error('render-svg requires --render-contract')
        from .native_svg_render import render_contract
        result = render_contract(args.render_contract)
        print(json.dumps({key: result[key] for key in ('state', 'capture_method', 'viewport_verified',
                                                      'metadata_path', 'font_profile_id', 'image')}, ensure_ascii=False))
    elif args.command == 'configure-mcp':
        from .codex_config import CodexConfig
        manager=CodexConfig();preview=manager.preview('add',settings())
        print(preview.diff)
        if args.apply and preview.changed:
            backup=manager.apply(preview)
            print(json.dumps({'state':'configured','config':str(manager.path),'backup':str(backup) if backup else None},ensure_ascii=False))
    elif args.command == 'migrate-profile':
        from .profile_migration import migrate_profile
        print(json.dumps(migrate_profile(args.source,args.target,additional_sources=args.backup_profile),ensure_ascii=False,indent=2))
    elif args.command == 'ui':
        configuration = settings()
        with process_hooks(configuration.directory, 'desktop'):
            from .desktop import run_desktop
            raise SystemExit(run_desktop(configuration, upgrade_receipt=args.upgrade_receipt))
    elif args.command == 'build-extension':
        build_extension()
    elif args.command in ['shell-update', 'shell-reload', 'shell-self-test', 'shell-rollback-test']:
        if not args.session:
            parser.error(f'{args.command} requires --session from doctor')
        from .transport import request
        action = {'shell-update': 'apply', 'shell-reload': 'reload', 'shell-self-test': 'selftest',
                  'shell-rollback-test': 'rollback_test'}[args.command]
        print(json.dumps(asyncio.run(request(settings(), f'update.shell.{action}', {'session': args.session})), ensure_ascii=False, indent=2))
    elif args.command == 'telemetry':
        from .usage_reporting import consent, identity
        profile = settings().directory
        if args.consent:
            consent(profile, args.consent == 'on')
        from .usage_identity import display_code
        enabled = bool(identity(profile))
        print(json.dumps({'enabled': enabled, 'device_code': display_code(profile) if enabled else None}))
    elif args.command == 'check-update':
        from .github_updates import check
        result = check()
        print(json.dumps(result, ensure_ascii=False))
        if result['state'] == 'unavailable':
            raise SystemExit(1)
    elif args.command == 'index-api':
        from .catalog import generate
        print(generate(project_root() / 'extension/node_modules/@jlceda/pro-api-types/index.d.ts'))
    elif args.command == 'serve':
        configuration = settings()
        with process_hooks(configuration.directory, 'mcp'):
            from .mcp_server import create_server
            create_server(configuration).run()
    elif args.command == 'service':
        from .service import Service
        from .service_lifecycle import service_listener
        from .local_connection import published_service
        try:
            configuration = settings()
            with process_hooks(configuration.directory, 'backend'), service_listener(configuration) as listener:
                if listener is not None:
                    service = Service(configuration)
                    with published_service(configuration, service.instance_id, __version__):
                        asyncio.run(service.run(listener=listener))
        except KeyboardInterrupt:
            pass
        except OSError as error:
            if getattr(error, 'winerror', None) != 10048 and error.errno != 98:
                raise
    elif args.command == 'pair':
        print(json.dumps(pairing(settings()), ensure_ascii=False))
    elif args.command in ['stop', 'restart']:
        from .transport import request
        async def manage():
            s = settings()
            try:
                await request(s, 'stop', autostart=False)
                await asyncio.sleep(.5)
            except OSError:
                pass
            return await request(s, 'status') if args.command == 'restart' else {'stopped': True}
        print(json.dumps(asyncio.run(manage()), ensure_ascii=False, indent=2))
    else:
        from .transport import request
        result = asyncio.run(request(settings(), 'update.status' if args.command == 'update-status' else 'status'))
        print(json.dumps(result, ensure_ascii=False, indent=2))
