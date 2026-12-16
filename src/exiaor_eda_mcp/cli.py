import argparse
import asyncio
import json
from pathlib import Path
import sys

from . import __version__
from .config import settings
from .incident_hooks import process_hooks


def project_root():
    return Path(__file__).resolve().parents[2]


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    from .project_commands import COMMANDS, project_command
    from .tool_commands import TOOL_COMMANDS, tool_command
    if sys.argv[1:2] and sys.argv[1] in TOOL_COMMANDS:
        raise SystemExit(tool_command(sys.argv[1:], settings()))
    if sys.argv[1:2] and sys.argv[1] in COMMANDS:
        raise SystemExit(project_command(sys.argv[1:], settings().directory))
    parser = argparse.ArgumentParser(prog='exiaor-eda-mcp',
                                     epilog='Use tools to discover commands, schema TOOL for inputs, '
                                            'call TOOL --input FILE to run one, and job ID --wait 60 for progress.')
    parser.add_argument('command', nargs='?', default='ui', choices=['ui', 'serve', 'service', 'doctor', 'check-update', 'telemetry', 'index-api', 'stop', 'restart', 'migrate-profile', 'configure-mcp', 'render-svg', *COMMANDS, *TOOL_COMMANDS])
    parser.add_argument('--source', type=Path)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--backup-profile', type=Path, action='append', default=[])
    parser.add_argument('--apply', action='store_true', help='Apply the explicitly requested configure-mcp preview')
    parser.add_argument('--render-contract', type=Path)
    parser.add_argument('--upgrade-receipt', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--consent', choices=('on', 'off'), help='Explicitly enable or disable usage reporting')
    args = parser.parse_args()
    if args.command in ('serve', 'service', 'doctor', 'restart'):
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
        result = asyncio.run(request(settings(), 'status'))
        print(json.dumps(result, ensure_ascii=False, indent=2))
