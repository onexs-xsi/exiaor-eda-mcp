"""Standalone project checks share the product's existing authorization."""
import argparse
import json
import sys
from pathlib import Path

from . import jlc_cli, local_project_access as access
from .project_check import analyze_project, export_report
from .jlc_review import FORMATS, review_project

COMMANDS = ('jlc-sessions', 'jlc-inspect', 'eprj3-check', 'eprj3-review', 'eprj3-edit', 'eprj3-verify', 'eprj3-diff',
            'eprj3-create', 'eprj3-project', 'eprj3-audit', 'eprj3-design')


def project_command(argv, profile):
    parser = argparse.ArgumentParser(prog=f'exiaor-eda-mcp {argv[0]}', allow_abbrev=False)
    if argv[0] == 'eprj3-design':
        parser.description = 'Compile inspected components and connections into a project draft, without writing.'
        parser.add_argument('--input', required=True, help='Circuit JSON or - for stdin')
    if argv[0] == 'eprj3-project':
        parser.description = 'Review and deliver an entire trusted folder project including all local assets.'
        parser.add_argument('--source', type=Path, required=True)
        parser.add_argument('--input', required=True, help='JSON changes file or - for stdin. Use {} for no edits')
        parser.add_argument('--expected-source-manifest-sha256')
        parser.add_argument('--apply', metavar='REVIEW_TOKEN')
        parser.add_argument('--output-dir', help='New delivery directory outside the source')
        parser.add_argument('--allow-remove', action='store_true')
        parser.add_argument('--allow-connectivity-change', action='store_true')
    if argv[0] == 'eprj3-audit':
        parser.description = 'Recheck every file against the portable delivery receipt offline.'
        parser.add_argument('--package', required=True)
        parser.add_argument('--source', help='Optionally also check all original files')
        parser.add_argument('--expected-receipt-sha256')
    if argv[0] == 'eprj3-create':
        parser.description = 'Create and verify a new blank folder project with ordered schematic pages.'
        parser.add_argument('--name', required=True)
        parser.add_argument('--schematic', required=True)
        parser.add_argument('--page', action='append', required=True, help='Page title, repeat in display order')
        parser.add_argument('--output-dir', required=True)
    if argv[0] == 'eprj3-edit':
        parser.description = 'Inspect or edit a private schematic copy. Never modifies the input project.'
        parser.add_argument('--source', type=Path, required=True, help='Folder or .eprj3 project file')
        parser.add_argument('--expected-source-fingerprint', help='Require this saved project fingerprint before opening')
        parser.add_argument('--document-id', required=True, help='Page ID from eprj3-check')
        parser.add_argument('--input', help='JSON file or - for stdin. Omit to inventory pins, wires and graphics')
        parser.add_argument('--apply', metavar='REVIEW_TOKEN', help='Recheck and apply the exact preview')
        parser.add_argument('--output-dir', help='New folder for the schematic-only project and receipt')
        parser.add_argument('--allow-remove', action='store_true')
        parser.add_argument('--allow-connectivity-change', action='store_true')
    if argv[0] == 'eprj3-diff':
        parser.description = 'Compare native manufacturing netlists using two temporary schematic projects.'
        parser.add_argument('--source', type=Path, required=True)
        parser.add_argument('--copy', type=Path, required=True)
    if argv[0] == 'eprj3-verify':
        parser.description = 'Compare the saved source and exported schematic copy against receipt.json offline.'
        parser.add_argument('--source', type=Path, required=True, help='Original .eprj3 file or single-project folder')
        parser.add_argument('--copy', type=Path, required=True, help='Exported .eprj3 file or its folder')
        parser.add_argument('--expected-receipt-sha256', help='Independent receipt_sha256 returned at export')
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
    native = argv[0] in ('eprj3-review', 'eprj3-edit', 'eprj3-create', 'eprj3-project', 'eprj3-diff')
    if native:
        parser.add_argument('--open-local', action='store_true',
                            help=access.NOTICE + '仅限用户明确要求或已同意打开本次指定的工程。')
    args = parser.parse_args(argv[1:])
    from .usage_reporting import identity
    if not identity(profile):
        parser.error('请先在工作台阅读使用统计说明并确认授权。')
    try:
        if native:
            targets = [getattr(args, key) for key in ('source', 'copy', 'output_dir') if getattr(args, key, None)]
            decision = access.console_decision(args.open_local, targets)
            with access.permitted_open(decision):
                return _execute(argv, args, profile)
        return _execute(argv, args, profile)
    except jlc_cli.JlcCliError as exc:
        print(json.dumps({'state': 'error', 'reason': exc.code, 'message': str(exc)}, ensure_ascii=False))
        return 2
    except PermissionError as exc:
        print(json.dumps({'state': 'error', 'reason': 'permission_denied', 'message': str(exc)}, ensure_ascii=False))
        return 2
    except (TimeoutError, RuntimeError) as exc:
        from .log_records import message
        print(json.dumps({'state':'error','reason':type(exc).__name__,'message':message(exc,())},ensure_ascii=False))
        return 2
    except OSError:
        print(json.dumps({'state': 'error', 'message': '无法读取工程或写入新报告目录，请检查文件及权限。'}, ensure_ascii=False))
        return 2
    except ValueError as exc:
        print(json.dumps({'state': 'error', 'message': str(exc)}, ensure_ascii=False))
        return 2


def _execute(argv, args, profile):
    if argv[0] in ('eprj3-edit', 'eprj3-project', 'eprj3-design'):
        from .tool_commands import _read_json, INPUT_LIMIT
        request = None
        if args.input == '-':
            request = _read_json(sys.stdin.buffer.read(INPUT_LIMIT+1))
        elif args.input is not None:
            with Path(args.input).open('rb') as stream:
                request = _read_json(stream.read(INPUT_LIMIT+1))
    if argv[0] == 'eprj3-design':
        from .schematic_design import compile_design
        result = compile_design(request)
    elif argv[0] == 'eprj3-project':
        from .project_delivery import deliver
        result = deliver(profile, args.source, request, token=args.apply, output=args.output_dir,
                         allow_remove=args.allow_remove, allow_connectivity=args.allow_connectivity_change,
                         expected_source_manifest_sha256=args.expected_source_manifest_sha256)
    elif argv[0] == 'eprj3-audit':
        from .project_assets import audit
        result = audit(args.package, args.expected_receipt_sha256, source=args.source)
    elif argv[0] == 'eprj3-create':
        from .project_pages import create
        result = create(profile, args.output_dir, args.name, args.schematic, args.page)
    elif argv[0] == 'eprj3-edit':
        from .project_edit import edit
        result = edit(profile, args.source, args.document_id, data=request, token=args.apply,
                      output=args.output_dir, allow_remove=args.allow_remove,
                      allow_connectivity=args.allow_connectivity_change,
                      expected_source_fingerprint=args.expected_source_fingerprint)
    elif argv[0] == 'eprj3-diff':
        from .project_net_diff import diff
        result = diff(args.source, args.copy)
    elif argv[0] == 'eprj3-verify':
        from .project_edit import verify
        result = verify(args.source, args.copy, args.expected_receipt_sha256)
    elif argv[0] == 'jlc-sessions':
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
    return {'failed': 1, 'blocked': 1, 'error': 2, 'bridge_mismatch': 2, 'incomplete': 3}.get(result.get('state'), 0)
