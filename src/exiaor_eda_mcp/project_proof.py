"""Independent native checks of an isolated, complete folder snapshot."""
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from . import eprj3, jlc_hidden as host, jlc_review, project_assets, project_edit, project_net_diff, project_pages
from .project_edit_session import CopyError
from . import project_checks, schematic_text_review, schematic_topology


def pdf_labels(page, data, pdf):
    """Compare standalone PDF text runs; never infer invisible labels from missing glyphs."""
    from pypdf import PdfReader
    doc = PdfReader(BytesIO(pdf), strict=True)
    if len(doc.pages) != 1:
        raise CopyError('Expected exactly one page in the schematic PDF')
    runs = Counter()

    def record(text, *_):
        if text.strip():
            runs[text.strip()] += 1

    # Independently placed labels on the same baseline can be extracted as
    # one line. Keep both views without double-counting the same draw.
    text = doc.pages[0].extract_text(visitor_text=record)
    lines = runs | Counter(line.strip() for line in text.splitlines() if line.strip())
    docs = eprj3._documents(data)
    rows = docs['SCH_PAGE'][page['id']]
    visibility = defaultdict(set)
    for attr in rows.get('ATTR', {}).values():
        if attr.get('key') == 'NET' and attr.get('value') and attr.get('parentId') in rows.get('WIRE', {}):
            visibility[attr['value']].add(attr.get('valueVisible'))
    labels = [dict(net=name, saved_visible=True if True in flags else False if flags == {False} else None,
                   pdf_text_found=name in lines,
                   review_required=(name in lines) != (True in flags) or len(flags) != 1 or None in flags)
              for name, flags in sorted(visibility.items())]
    # A native port can have a valid netlist and a blank symbol in the PDF.
    # Do not let one matching label vouch for multiple ports or a wire too.
    attrs = eprj3._attrs(rows, {'Symbol', 'Name'})
    ports = defaultdict(list)
    for owner in rows.get('COMPONENT', {}):
        symbol = docs.get('SYMBOL', {}).get(attrs[owner].get('Symbol'), {})
        if eprj3._meta(symbol).get('docType') == 19:
            ports[attrs[owner].get('Name', '')].append(owner)
    flags_by_owner = defaultdict(list)
    for attr in rows.get('ATTR', {}).values():
        if attr.get('key') == 'Name':
            flags_by_owner[attr.get('parentId')].append(attr.get('valueVisible'))
    for name, owners in sorted(ports.items()):
        flags = [flags_by_owner[owner] for owner in owners]
        visible = (True if all(len(f) == 1 and f[0] is True for f in flags) else
                   False if all(len(f) == 1 and f[0] is False for f in flags) else None)
        labels.append(dict(kind='port', net=name, ports=len(owners), saved_visible=visible,
                           pdf_text_found=name in lines, pdf_text_count=lines[name],
                           review_required=(not name or visible is not True or name in visibility
                                            or lines[name] != len(owners))))
    return labels


def page_nets(report, files, groups):
    result = []
    endpoints = defaultdict(lambda: defaultdict(list))
    for page in report['pages']:
        uid, group = page['id'], page['schematic']
        data = files[page['file']]
        docs = eprj3._documents(data)
        rows = docs['SCH_PAGE'][uid]
        markers = []
        attrs = eprj3._attrs(rows, {'Symbol','Global Net Name','Name'})
        for pid in rows.get('COMPONENT', {}):
            values = attrs[pid]
            symbol = eprj3._meta(docs['SYMBOL'].get(values.get('Symbol'), {}))
            kind = symbol.get('docType')
            if kind in (18,19) or values.get('Global Net Name'):
                markers.append(dict(kind={18:'flag',19:'port'}.get(kind,'marker'),
                                    name=values.get('Global Net Name') or values.get('Name')))
                if kind == 19 and symbol.get('title') in ('Netport-IN', 'Netport-OUT', 'Netport-BI'):
                    markers[-1]['direction'] = symbol['title'].split('-')[-1]
        refs = sorted(c['ref'] for c in page['components'])
        pins = {k:v for k,v in groups[group]['pins'].items() if k.split('.')[0] in refs}
        for terminal, net in pins.items():
            if net:
                endpoints[group,net][uid].append(terminal)
        result.append(dict(document_id=uid, schematic_id=group, parts=refs, pins=pins,
                           markers=sorted(markers, key=lambda item: (item['kind'], str(item['name']))),
                           buses=len(rows.get('BUS', {})), port_records=len(rows.get('PORT', {}))))
    shared = [dict(schematic_id=group, net=net, pages={k:sorted(v) for k,v in items.items()})
              for (group,net),items in sorted(endpoints.items()) if len(items) > 1]
    return dict(pages=result, shared_nets=shared, signals=project_checks.signals(result))


def measure(name, files, cancel, deadline, *, visual=False, intent=None):
    with TemporaryDirectory(prefix='exiaor-inspect-') as tmp:
        root = Path(tmp)/'native'
        project_assets.write(files, root)
        index = root/name
        report = project_edit._inspect(index)
        data = project_assets.metadata(index, files)
        report['exports'] = []
        exports = {}
        with host.renderer(index, cancel, deadline) as (version, invoke):
            formats = ('pdf','netlist') if visual else ('netlist',)
            jlc_review._inspect(invoke, report, formats, exports, None,
                                check_tree=lambda tree: project_pages.check_tree(tree, data))
            native = None
            if intent and intent.get('native_drc', 'off') != 'off':
                native = project_checks.native(invoke, report, intent)
        closed = project_edit._inspect(index)
        expected = {p['id']:p['sha256'] for p in report['pages']}
        if {p['id']:p['sha256'] for p in closed['pages']} != expected:
            raise CopyError('The editor rewrote a project sheet during final verification')
    groups = project_net_diff.groups_from_exports(report, exports)
    labels, typography = {}, {}
    if visual:
        for n,page in enumerate(report['pages'],1):
            pdf = exports[f'page-{n:03d}.pdf']
            labels[page['id']] = pdf_labels(page, files[page['file']], pdf)
            typography[page['id']] = schematic_text_review.glyphs(pdf)
    checks = None
    if intent:
        inventory = project_checks.devices(report, exports, intent['schematic_id'])
        checks = project_checks.evaluate(intent, groups, inventory, native)
    structure = schematic_topology.scan(report, files) if visual else {}
    return dict(version=version, checks=checks, groups=groups, electrical=page_nets(report,files,groups),
                topology=structure, typography=typography,
                labels=labels, verified_pages=expected, fingerprint=report['fingerprint'])


def compare(before, after, changed, last):
    if before['version'] != after['version']:
        raise CopyError('Native client version changed during editing')
    untouched = {p['document_id']:p for p in before['electrical']['pages'] if p['document_id'] not in changed}
    current = {p['document_id']:p for p in after['electrical']['pages']}
    for doc, page in untouched.items():
        if current.get(doc) != page:
            raise CopyError('The native endpoint map changed on an unedited page')
        group = page['schematic_id']
        for ref in page['parts']:
            if before['groups'][group]['parts'].get(ref) != after['groups'][group]['parts'].get(ref):
                raise CopyError('A sibling component changed manufacturing identity')
    for group, pins in last.items():
        if after['groups'][group]['pins'] != pins:
            raise CopyError('Final project pins differ from the verified module result')
    delta = project_net_diff.compare(before['groups'], after['groups'])
    for row in delta:
        # IDs of inserted components vary between independent native executions.
        row['instances'] = [dict(designator=change['designator'], before=change['before'],
                                 action='insert' if change['before'] is None else
                                        'remove' if change['after'] is None else 'replace')
                            for change in row['instances']]
    return delta
