"""Local BOM identity/quantity audit; never uploads a design or creates orders."""
import csv
from decimal import Decimal, InvalidOperation
import hashlib
from pathlib import Path
import re
import zipfile

ALIASES = {
    'code': ('supplierpart', 'supplierid', 'lcsc', 'lcscpart', 'lcsc编号', '立创编号', '立创料号', '商品编号'),
    'quantity': ('quantity', 'qty', '数量', '采购数量', '用量'),
    'mpn': ('manufacturerpart', 'manufacturerpartnumber', 'mpn', '型号', '制造商型号'),
    'manufacturer': ('manufacturer', '品牌', '制造商'),
    'package': ('footprint', 'package', '封装', '封装名称'),
    'designators': ('designator', 'designators', 'ref', '位号'),
}
MAX_ROWS = 10000
MAX_BYTES = 20 * 1024 * 1024


def header_key(value):
    return re.sub(r'[\s_-]+', '', str(value)).casefold()


def _rows(path, sheet, encoding):
    if path.suffix.lower() == '.csv':
        with path.open(encoding=encoding, newline='') as source:
            sample = source.read(8192)
            source.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=',\t;')
            except csv.Error:
                dialect = csv.excel
            yield from csv.reader(source, dialect)
    elif path.suffix.lower() == '.xlsx':
        with zipfile.ZipFile(path) as archive:
            if sum(i.file_size for i in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError('BOM workbook expands beyond the bounded limit')
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            if not sheet and len(book.sheetnames) != 1:
                raise ValueError('Select an explicit sheet in a multi-sheet workbook')
            if sheet and sheet not in book.sheetnames:
                raise ValueError('Requested BOM sheet does not exist')
            selected = book[sheet] if sheet else book[book.sheetnames[0]]
            for cells in selected.iter_rows():
                if any(cell.data_type == 'f' for cell in cells):
                    raise ValueError('BOM formula cells are not evaluated; supply saved values')
                yield [cell.value for cell in cells]
        finally:
            book.close()
    else:
        raise ValueError('Use a CSV or XLSX BOM')


def quantity(value):
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if re.fullmatch(r'[0-9]{1,3}(?:,[0-9]{3})+', text):
        text = text.replace(',', '')
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return int(number) if number.is_finite() and number == number.to_integral_value() and 0 < number <= 1000000 else None


def analyze(path, sheet='', encoding='auto'):
    path = Path(path).resolve()
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError('Select a bounded local BOM file')
    if encoding not in {'auto', 'utf-8-sig', 'utf-16', 'gb18030'}:
        raise ValueError('Use an explicit supported CSV encoding')
    if encoding == 'auto':
        with path.open('rb') as source:
            marker = source.read(4)
        encoding = 'utf-16' if marker.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    source = iter(_rows(path, sheet, encoding))
    try:
        headers = next(source)
    except StopIteration:
        raise ValueError('BOM is empty') from None
    keys = [header_key(h) for h in headers]
    if len(keys) > 50 or len(set(keys)) != len(keys):
        raise ValueError('BOM headers are duplicated or too wide')
    columns = {field: [i for i, key in enumerate(keys) if key in aliases] for field, aliases in ALIASES.items()}
    if not columns['quantity']:
        raise ValueError('Explicit quantity column required')
    rows, groups, invalid, unresolved = [], {}, 0, 0
    for position, values in enumerate(source, 2):
        if position > MAX_ROWS + 1:
            raise ValueError('BOM row budget exceeded')
        if not any(v not in (None, '') for v in values):
            continue
        if len(values) > 50 or any(isinstance(v, str) and len(v) > 4000 for v in values):
            raise ValueError('BOM row exceeds the bounded cell limit')
        row = {'row': position, 'state': 'resolved'}
        for field, indexes in columns.items():
            candidates = [str(values[i]).strip() for i in indexes if i < len(values) and values[i] not in (None, '')]
            if len(set(candidates)) > 1:
                row['state'] = 'conflicting_columns'
            row[field] = candidates[0] if candidates else ''
        count = quantity(row['quantity'])
        code = row['code'].upper()
        if count is None:
            row['state'] = 'invalid_quantity'
        elif code and not re.fullmatch(r'C[0-9]{1,12}', code):
            row['state'] = 'invalid_code'
        elif not code and row['state'] == 'resolved':
            row['state'] = 'missing_code'
            unresolved += 1
        row.update(quantity=count, code=code)
        rows.append(row)
        if row['state'] not in {'resolved', 'missing_code'}:
            invalid += 1
            continue
        key = code or f'unresolved-row-{position}'
        group = groups.setdefault(key, {'code': code or None, 'quantity': 0, 'rows': [],
                                        'mpns': set(), 'manufacturers': set(), 'packages': set(),
                                        'designators': [], 'state': row['state']})
        group['quantity'] += count
        group['rows'].append(position)
        for field, plural in [('mpn', 'mpns'), ('manufacturer', 'manufacturers'), ('package', 'packages')]:
            if row[field]:
                group[plural].add(row[field])
        group['designators'].extend(v.strip() for v in re.split('[,;，；]', row['designators']) if v.strip())
    lines = []
    for group in groups.values():
        if any(len(group[field]) > 1 for field in ('mpns', 'manufacturers', 'packages')):
            group['state'] = 'identity_conflict'
        for field in ('mpns', 'manufacturers', 'packages'):
            group[field] = sorted(group[field])
        lines.append(group)
    return {'schema': 'lcsc-bom-audit-v1', 'source_path': str(path), 'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'sheet': sheet, 'encoding': encoding, 'headers': [str(h) for h in headers], 'rows': rows, 'lines': lines,
            'summary': {'input_rows': len(rows), 'grouped_lines': len(lines), 'invalid_rows': invalid,
                        'unresolved_rows': unresolved, 'identity_conflicts': sum(g['state'] == 'identity_conflict' for g in lines),
                        'total_quantity': sum(g['quantity'] for g in lines)},
            'scope': 'Local procurement-row audit only; no inventory queries, uploads, substitutions, cart or order changes.'}
