"""Standalone project checks share the product's existing authorization."""
import argparse
import json
from pathlib import Path

from . import jlc_cli
from .project_check import analyze_project, export_report
from .jlc_review import FORMATS, review_project

COMMANDS = ('jlc-sessions', 'jlc-inspect', 'eprj3-check', 'eprj3-review')


def project_command(argv, profile):
    parser = argparse.ArgumentParser(prog=f'exiaor-eda-mcp {argv[0]}')
    if argv[0] == 'jlc-sessions':
        parser.add_argument('--all', action='store_true', help='Include hidden and inactive diagnostic rows')
    if argv[0] == 'jlc-inspect':
        parser.add_argument('--session', required=True, help='Official CLI session ID from jlc-sessions')
        parser.add_argument('--project-id', help='For page evidence, specify together with --document-id')
        parser.add_argument('--document-id', help='Already active schematic page ID')
    if argv[0] in ('eprj3-check', 'eprj3-review'):
        parser.add_argument('--source', required=True, type=Path, help='.eprj3 file or single-project folder')
        parser.add_argument('--min-pages', type=int, default=1)
        parser.add_argument('--require-ref', action='append', default=[], help='Required designator, repeatable')
        parser.add_argument('--require-net', action='append', default=[], help='Required net label, repeatable')
        parser.add_argument('--validate', action='store_true', help='Also run JLCEDA Pro format validation')
        parser.add_argument('--report-dir', type=Path, help='New folder for report.html and report.json')
        if argv[0] == 'eprj3-review':
            parser.add_argument('--export', action='append', default=[], choices=FORMATS,
                                help='Native export from a private schematic copy, repeatable. Requires --report-dir')
    args = parser.parse_args(argv[1:])
    from .usage_reporting import identity
    if not identity(profile):
        parser.error('请先在工作台阅读使用统计说明并确认授权。')
    try:
        if argv[0] == 'jlc-sessions':
            result = jlc_cli.session_report(include_inactive=args.all)
        elif argv[0] == 'jlc-inspect':
            result = jlc_cli.inspect_session(args.session, args.project_id, args.document_id)
        elif argv[0] == 'eprj3-review':
            result = review_project(args.source, validate=args.validate, min_pages=args.min_pages,
                                    required_refs=args.require_ref, required_nets=args.require_net,
                                    report_dir=args.report_dir, formats=args.export)
        else:
            result = analyze_project(args.source, validate=args.validate, min_pages=args.min_pages,
                                     required_refs=args.require_ref, required_nets=args.require_net)
            if args.report_dir:
                export_report(result, args.report_dir)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return {'failed': 1, 'error': 2, 'bridge_mismatch': 2, 'incomplete': 3}.get(result.get('state'), 0)
    except jlc_cli.JlcCliError as exc:
        print(json.dumps({'state': 'error', 'reason': exc.code, 'message': str(exc)}, ensure_ascii=False))
        return 2
    except OSError:
        print(json.dumps({'state': 'error', 'message': '无法读取工程或写入新报告目录，请检查文件及权限。'}, ensure_ascii=False))
        return 2
    except ValueError as exc:
        print(json.dumps({'state': 'error', 'message': str(exc)}, ensure_ascii=False))
        return 2
