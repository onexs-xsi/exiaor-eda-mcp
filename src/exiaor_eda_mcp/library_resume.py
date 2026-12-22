"""Read-only evidence for continuing an interrupted, already drawn device symbol."""
from .library_identity import has_marker
from .store import fingerprint


def pending_symbol(receipt):
    asset = (receipt or {}).get('assets', {}).get('symbol', {})
    return bool(asset.get('drawn_artifact_id') and not asset.get('persisted_export')
                and not asset.get('verification') and not (receipt or {}).get('cleanup'))


def verify_symbol_export(spec, inspected):
    from .library_workflows import close
    if (len(inspected['parts']) != 1 or inspected['pin_count'] != len(spec['pins'])
            or inspected['record_counts'].get('RECT') != 1):
        raise ValueError('Persisted symbol body/part/pin count differs')
    if 'fill_color' in spec:
        bodies = inspected.get('rectangles', [])
        if (len(bodies) != 1 or str(bodies[0].get('fill_color', '')).lower() != spec['fill_color']
                or bodies[0].get('fill_style') != 1):
            raise ValueError('Persisted symbol body fill differs from the plan')
    saved = {v['number']: v for v in inspected['parts'][0]['pins']}
    if set(saved) != {v['number'] for v in spec['pins']}:
        raise ValueError('Persisted library pin/pad numbers differ from the plan')
    for pin in spec['pins']:
        v = saved[pin['number']]
        # The exported .esym uses API Cartesian Y. Editor PIN source uses -Y.
        if (not close(v['x'], pin['x']) or not close(v['y'], pin['y'])
                or not close(v['length'], pin['length']) or not close(v['rotation'] % 360, pin['rotation'])
                or v.get('name') != pin['name'] or v.get('type') != pin['type']):
            raise ValueError('Persisted symbol pin geometry/type differs')


def check_drawn_symbol(store, key, plan, receipt, meta, inspected, library_source):
    """Do not infer an acknowledged save from an export of an open editor."""
    from .library_workflows import verify_geometry
    from .library_sources import compare
    from .text_patch import source_records
    spec, library = plan['spec'], plan['library_uuid']
    asset = receipt['assets']['symbol']
    uid = asset.get('uuid')
    name = spec['name'] + ('_SYM' if spec['kind'] == 'device' else '')
    if (not pending_symbol(receipt) or not uid or asset.get('kind') != 'symbol'
            or receipt['plan_id'] != key or receipt['library_uuid'] != library
            or receipt.get('spec_hash') != plan['spec_hash'] or plan['spec_hash'] != fingerprint(spec)
            or any(row.get('uuid') != uid or row.get('libraryUuid') != library for row in (asset, meta, inspected))
            or str(meta.get('name', '')).casefold() != name.casefold() or not has_marker(meta.get('description'), key, plan)
            or inspected.get('kind') != 'symbol' or not inspected.get('source_sha256')):
        raise ValueError('Drawn symbol no longer matches the original plan and library')
    drawn = store.get(asset['drawn_artifact_id'])
    current = drawn.get('current') or {}
    heads = [row['properties'] for row in source_records(drawn['source']) if row['key'][0] == 'DOCHEAD']
    if (current.get('uuid') != uid or current.get('tabId') != f'{uid}@{library}'
            or str(current.get('documentType')) != '2' or current.get('parentLibraryUuid') != library
            or len(heads) != 1 or heads[0].get('uuid') != uid or heads[0].get('docType') != 'SYMBOL'):
        raise ValueError('Drawn symbol editor evidence is incomplete')
    evidence = verify_geometry('symbol', spec['symbol'], drawn)
    verify_symbol_export(spec['symbol'], inspected)
    symbol = spec['symbol']
    width, height = symbol['width'] / 2, symbol['height'] / 2
    if (inspected['parts'][0].get('bbox') != [-width, -height, width, height]
            or inspected.get('graphics_count') != 1):
        raise ValueError('Exported symbol body differs from the drawn plan')
    return dict(evidence, library_source=compare(drawn['source'], library_source, 'symbol', uid))
