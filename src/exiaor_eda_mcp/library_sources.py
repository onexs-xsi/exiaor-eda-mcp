"""Compare V4 library sources independently from dispatch receipts and page fingerprints."""
from collections import Counter

from .store import fingerprint
from .text_patch import source_records


def _index(source, kind, uid):
    rows = {row['key']: row['properties'] for row in source_records(source)}
    headers = [k for k in rows if k[0] == 'DOCHEAD']
    allowed = {'symbol': ('SYMBOL',), 'footprint': ('FOOTPRINT', 'PCB'), 'sheet': ('SCH_PAGE',)}
    if (len(headers) != 1 or rows[headers[0]].get('uuid') != uid
            or rows[headers[0]].get('docType') not in allowed[kind]):
        raise ValueError('Source identity does not match the selected library save target')
    head = rows.pop(headers[0])
    return head['docType'], rows


def compare(left, right, kind, uid, *, pin_defaults=False):
    """Allow only the implicit zero canvas and serialization order in ordinary reads.

    Pin label defaults are an editor-only projection. Their stored values are
    checked independently against the original drawing and native export.
    """
    before, old = _index(left, kind, uid)
    after, new = _index(right, kind, uid)
    if before != after:
        raise ValueError('Source document type changed')
    canvas = ('CANVAS', 'CANVAS')
    zero = fingerprint(dict(originX=0, originY=0))
    omitted = kind != 'sheet' and (canvas in old) != (canvas in new)
    if omitted:
        present = old if canvas in old else new
        if fingerprint(present[canvas]) == zero:
            del present[canvas]
    if old.keys() != new.keys():
        changes = Counter(k[0] for k in old.keys() ^ new.keys())
        raise ValueError(f'Source record identities differ ({dict(changes)})')
    defaults = 0
    for key, a in old.items():
        b = new[key]
        if fingerprint(a) == fingerprint(b):
            continue
        if (pin_defaults and kind == 'symbol' and key[0] == 'ATTR'
                and a.get('key') in ('Pin Type', 'Pin Name', 'Pin Number')
                and ('PIN', a.get('parentId')) in old and ('PART', a.get('partId')) in old
                and old['PIN', a['parentId']].get('partId') == a['partId']):
            b = dict(b)
            if ('zIndex' in a and a['zIndex'] is None and type(b.get('zIndex')) is int
                    and 0 <= b['zIndex'] <= 100000):
                b['zIndex'] = None
            if 'strikeout' not in a and b.get('strikeout') is False:
                del b['strikeout']
            if fingerprint(a) == fingerprint(b):
                defaults += 1
                continue
        fields = sorted(k for k in a.keys() | b.keys()
                        if k not in a or k not in b or fingerprint(a[k]) != fingerprint(b[k]))
        raise ValueError(f'Source differs on {key[0]} {key[1]} fields {fields[:8]}')
    return dict(verified=True, records=len(old), zero_canvas_omitted=omitted,
                reordered=list(old) != list(new), pin_defaults=defaults)


def require_match(store, left, right, kind, uid, stage, *, pin_defaults=False):
    """Keep a bounded error message and local evidence before refusing a transition."""
    try:
        return compare(left, right, kind, uid, pin_defaults=pin_defaults)
    except ValueError as error:
        evidence = store.save('library-source-mismatch', dict(kind=kind, uuid=uid, stage=stage,
                              expected=left, observed=right, reason=str(error)))
        raise ValueError(f'{stage}: {error}. Source evidence {evidence}') from error
