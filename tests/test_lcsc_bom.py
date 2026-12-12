import csv

import pytest

from exiaor_eda_mcp import lcsc_bom


def write_bom(tmp_path, rows, headers=('Supplier Part', 'Quantity', 'Manufacturer Part', 'Designator')):
    path = tmp_path / 'bom.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as output:
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def test_csv_groups_exact_codes_and_keeps_unresolved_rows(tmp_path):
    path = write_bom(tmp_path, [['C8734', '2', 'STM32F103C8T6', 'U1,U2'],
                                ['C8734', '3', 'STM32F103C8T6', 'U3,U4,U5'],
                                ['', '1', 'Unknown part', 'U6']])
    result = lcsc_bom.analyze(path)
    assert result['lines'][0]['code'] == 'C8734' and result['lines'][0]['quantity'] == 5
    assert result['summary']['unresolved_rows'] == 1
    assert result['summary']['total_quantity'] == 6


def test_invalid_quantity_and_conflicting_identity_are_explicit(tmp_path):
    path = write_bom(tmp_path, [['C8734', '1', 'Part A', 'U1'], ['C8734', '1', 'Part B', 'U2'],
                                ['C1', '-1', 'Part C', 'U3']])
    result = lcsc_bom.analyze(path)
    assert result['lines'][0]['state'] == 'identity_conflict'
    assert result['summary']['invalid_rows'] == 1


def test_duplicate_headers_and_missing_quantity_never_guess(tmp_path):
    for headers in [('Qty', 'Qty'), ('MPN', 'Supplier Part')]:
        with pytest.raises(ValueError):
            lcsc_bom.analyze(write_bom(tmp_path, [['1', 'C1']], headers))


def test_xlsx_formulas_and_ambiguous_sheets_rejected(tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    book.active.append(['立创编号', '数量', '型号'])
    book.active.append(['C1', '=1+1', 'Part'])
    path = tmp_path / 'bom.xlsx'
    book.save(path)
    with pytest.raises(ValueError, match='formula'):
        lcsc_bom.analyze(path)
    book.active['B2'] = 2
    book.create_sheet('Other')
    book.save(path)
    with pytest.raises(ValueError, match='sheet'):
        lcsc_bom.analyze(path)
    assert lcsc_bom.analyze(path, sheet='Sheet')['summary']['total_quantity'] == 2


def test_current_native_utf16_tab_bom_is_detected_from_bom_marker(tmp_path):
    path = tmp_path / 'native.csv'
    path.write_text('Supplier Part\tQuantity\tManufacturer Part\nC8734\t2\tSTM32F103C8T6\n', encoding='utf-16')
    result = lcsc_bom.analyze(path)
    assert result['summary']['total_quantity'] == 2 and result['lines'][0]['code'] == 'C8734'
    assert result['encoding'] == 'utf-16'
