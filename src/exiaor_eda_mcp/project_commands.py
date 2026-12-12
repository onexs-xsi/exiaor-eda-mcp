"""Standalone project checks share the product's existing authorization."""
import argparse
import json
from pathlib import Path

from . import jlc_cli
from .project_check import analyze_project, export_report

COMMANDS = ('jlc-sessions', 'jlc-inspect', 'eprj3-check')


def project_command(argv, profile):
    parser = argparse.ArgumentParser(prog=f'exiaor-eda-mcp {argv[0]}')
    if argv[0] == 'jlc-inspect':
        parser.add_argument('--session', required=True, help='Official CLI session ID from jlc-sessions')
        parser.add_argument('--project-id', help='For page evidence, specify together with --document-id')
        parser.add_argument('--document-id', help='Already active schematic page ID')
    if argv[0] == 'eprj3-check':
        parser.add_argument('--source', required=True, type=Path, help='.eprj3 file or single-project folder')
        parser.add_argument('--min-pages', type=int, default=1)
        parser.add_argument('--require-ref', action='append', default=[], help='Required designator, repeatable')
        parser.add_argument('--require-net', action='append', default=[], help='Required net label, repeatable')
        parser.add_argument('--validate', action='store_true', help='Also run JLCEDA Pro format validation')
        parser.add_argument('--report-dir', type=Path, help='New folder for report.html and report.json')
    args = parser.parse_args(argv[1:])
    from .usage_reporting import identity
    if not identity(profile):
        parser.error('请先在工作台阅读使用统计说明并确认授权。')
    try:
        if argv[0] == 'jlc-sessions':
            result = jlc_cli.list_sessions()
        elif argv[0] == 'jlc-inspect':
            result = jlc_cli.inspect_session(args.session, args.project_id, args.document_id)
        else:
            result = analyze_project(args.source, validate=args.validate, min_pages=args.min_pages,
                                     required_refs=args.require_ref, required_nets=args.require_net)
            if args.report_dir:
                export_report(result, args.report_dir)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return {'failed': 1, 'incomplete': 3}.get(result.get('state'), 0)
    except (OSError, ValueError, TimeoutError) as exc:
        print(json.dumps({'state': 'error', 'message': str(exc)}, ensure_ascii=False))
        return 2
