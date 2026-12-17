"""Compare verified manufacturing endpoints of every schematic in two saved projects."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from . import eprj3, jlc_hidden as host, jlc_review, project_edit, schematic_documents
from .copy_electrical import netlist
from .project_edit_session import CopyError
from .store import fingerprint


def _snapshot(source, report, cancel, deadline):
    # The official exporter may save. Never give it either caller's index.
    files = {}
    report['exports'] = []
    with TemporaryDirectory(prefix='exiaor-netlist-') as tmp:
        index = jlc_review._copy(source, report, Path(tmp))
        with host.renderer(index, cancel, deadline) as (version, invoke):
            jlc_review._inspect(invoke, report, ('netlist',), files, None)
        observed = project_edit._inspect(index)
        clean = [{k:v for k,v in page.items() if k != 'editor'} for page in report['pages']]
        project_edit._compare({**report, 'pages':clean}, observed)
    return version, groups_from_exports(report, files)


class BlockExports:
    """Carry the last verified schematic-only export to the next block of one delivery."""
    def __init__(self, deadline):
        self.deadline = deadline
        self.previous = None

    def snapshot(self, index, report, cancel, deadline, version, initial):
        host.checkpoint(cancel, min(deadline, self.deadline))
        # These are all inputs to jlc_review._copy, including ordered sheet paths,
        # byte digests and embedded libraries. The editor may reserialize its own
        # unrelated window settings, which the exporter never receives.
        key = fingerprint([version, report['schematics'], report['pages']])
        previous, self.previous = self.previous, None
        if initial and previous is not None and previous[0] == key:
            return version, previous[1]
        # Always obtain a new native export after editing, even for a no-op.
        actual, groups = _snapshot(index, report, cancel, min(deadline, self.deadline))
        if actual != version:
            raise CopyError('Editor version changed between project blocks')
        if not initial:
            self.previous = key, deepcopy(groups)
        return actual, groups


def groups_from_exports(report, files):
    groups = {}
    for item in report['exports']:
        group = item['schematic']
        if item['kind'] != 'netlist':
            continue
        if group in groups:
            raise CopyError('Ambiguous native netlist export')
        data = schematic_documents._netlist_json(files[item['file']])
        parts = {c['props']['Designator']: uid for uid,c in data['components'].items()}
        if len(parts) != len(data['components']):
            raise CopyError('Duplicate designator in native export')
        refs = {c['ref'] for page in report['pages'] if page['schematic'] == group for c in page['components']}
        groups[group] = dict(pins=netlist(data), parts=parts, excluded=sorted(refs-parts.keys()))
    if groups.keys() != {page['schematic'] for page in report['pages']}:
        raise CopyError('Incomplete schematic coverage in native exports')
    return groups


def _delta(a, b, field):
    return [{field:key, 'before':a.get(key), 'after':b.get(key)}
            for key in sorted(a.keys() | b.keys()) if key not in a or key not in b or a[key] != b[key]]


def compare(left, right):
    results = []
    for group in sorted(left.keys() | right.keys()):
        empty = dict(parts={}, pins={}, excluded=[])
        a, b = left.get(group, empty), right.get(group, empty)
        results.append(dict(schematic_id=group,
                            status='added' if group not in left else 'removed' if group not in right else 'matched',
                            before_pins=len(a['pins']), after_pins=len(b['pins']),
                            pins=_delta(a['pins'], b['pins'], 'terminal'),
                            instances=_delta(a['parts'], b['parts'], 'designator'),
                            excluded_before=a['excluded'], excluded_after=b['excluded']))
    return results


def diff(source, copy, *, cancel=None):
    deadline = monotonic()+600
    paths = [eprj3.resolve_project_file(x) for x in (source, copy)]
    if paths[0].parent == paths[1].parent:
        raise CopyError('Select two distinct project folders')
    reports = [project_edit._inspect(p) for p in paths]
    samples = []
    with host.batch():
        for path, report in zip(paths, reports, strict=True):
            host.checkpoint(cancel, deadline)
            samples.append(_snapshot(path, report, cancel, deadline))
    host.checkpoint(cancel, deadline)
    if samples[0][0] != samples[1][0] or any(
            project_edit._inspect(p)['fingerprint'] != report['fingerprint']
            for p, report in zip(paths, reports, strict=True)):
        raise CopyError('The editor version or input files changed during netlist comparison')
    left, right = samples[0][1], samples[1][1]
    groups = compare(left, right)
    count = sum(len(g['pins']) for g in groups)
    return dict(state='compared', data_source='official-cli', eda_version=samples[0][0],
                source_fingerprint=reports[0]['fingerprint'], output_fingerprint=reports[1]['fingerprint'],
                source_unchanged=True, private_windows_closed=True, groups=groups,
                coverage=dict(schematics_before=len(left), schematics_after=len(right), changed_terminals=count,
                              identical=fingerprint(left)==fingerprint(right)),
                scope='Manufacturing pins by schematic UUID and reference.pin. Instance changes use Unique ID. '
                      'Excludes non-PCB components. Does not certify ERC or board synchronization.')
