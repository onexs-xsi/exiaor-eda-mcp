import csv
import json

import pytest

from exiaor_eda_mcp.lcsc_workflows import LcscWorkflows
from exiaor_eda_mcp.store import Store


def test_bom_summary_and_details_stay_small_with_many_rows(tmp_path):
    path = tmp_path / 'bom.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as output:
        writer = csv.writer(output)
        writer.writerow(['Supplier Part', 'Quantity', 'MPN', 'Designator'])
        for i in range(150):
            writer.writerow([f'C{i+1}', 1, 'Part '+str(i), 'R'+str(i)])
    obj = LcscWorkflows()
    obj.store = Store(tmp_path)
    try:
        summary = obj.lcsc_bom_audit({'path': str(path)})
        assert summary['summary']['grouped_lines'] == 150
        assert len(summary['preview']) == 10 and len(json.dumps(summary)) < 8000
        detail = obj.lcsc_bom_lines({'artifact_id': summary['artifact_id'], 'offset': 10, 'limit': 10})
        assert detail['total'] == 150 and len(detail['items']) == 10 and detail['items'][0]['code'] == 'C11'
    finally:
        obj.store.db.close()
