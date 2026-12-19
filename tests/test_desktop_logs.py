import asyncio
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json
import os

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest

from exiaor_eda_mcp.desktop import DesktopWindow
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.history import History
from exiaor_eda_mcp.responses import slice_artifact
from test_desktop import app, BASE_STATE, settle


class LogService:
    def __init__(self,path):
        self.path=path;self.history=History(path);self.calls=[];self.delay=.01
        self.source='离线测试图纸😀\n'*3000
        store=Store(path)
        self.artifact=store.save('fixture',{'source':self.source,'counts':{'parts':87}})
        now=datetime.now(timezone.utc)
        for i in range(55):
            row={'id':'call'+str(i),'trace_id':'trace'+str(i),'parent_id':None,'started':(now-timedelta(seconds=100-i)).isoformat(timespec='milliseconds'),
                 'stage':'tool','operation':'component_place','tool_name':'component_place','state':'completed',
                 'client_name':'离线验证助手','client_id':'fixture','elapsed_ms':1800+i,'raw_response_bytes':380013,
                 'response_bytes':620,'artifact_id':self.artifact,'result_state':'parts_ready','job_id':'job'+str(i)}
            if i==54:row.update(tool_name='component_search',operation='component_search',elapsed_ms=17300)
            store.timing(row)
            child={**row,'id':'request'+str(i),'parent_id':row['id'],'stage':'request','tool_call_id':row['id'],'operation':'component.place'}
            store.timing(child)
        store.log('extension.connected',session='fixture')
        store.db.close()

    async def __call__(self,settings,operation,p,*,client):
        self.calls.append((operation,p));await asyncio.sleep(self.delay)
        if operation=='dashboard.state':return deepcopy(BASE_STATE)
        if operation=='observability.query':return self.history.query(p)
        if operation=='observability.events':return self.history.query(p,events=True)
        if operation=='observability.trace':return self.history.trace(p)
        if operation=='observability.export':return self.history.export(p)
        if operation=='artifact.slice':
            store=Store(self.path)
            try:return slice_artifact(store,p['id'],p['path'],p['offset'],p['limit'],p['mode'])
            finally:store.db.close()
        return {}


@pytest.fixture
def log_ui(app,tmp_path):
    backend=LogService(tmp_path)
    window=DesktopWindow(Settings(tmp_path,18767,'never-show-fixture-token'),request_fn=backend,autorefresh=False)
    window.resize(1550,1000);window.show();window.refresh();settle(window)
    window.log_panel.auto.setChecked(False);window.navigate(4);settle(window)
    yield window,backend
    window.close();window.pool.waitForDone(3000);app.processEvents()


def test_log_ui_pagination_search_trace_and_async_responsiveness(log_ui):
    window,backend=log_ui;panel=window.log_panel
    assert panel.table.rowCount()==50 and panel.page_info.text().endswith('/ 55')
    panel.next.click();settle(window)
    assert panel.table.rowCount()==5
    panel.search.setText('component_search');QTest.qWait(300);settle(window)
    assert panel.table.rowCount()==1 and '17.30 s' in panel.table.item(0,4).text()
    panel.table.setCurrentCell(0,0);settle(window)
    assert panel.trace_tree.topLevelItemCount()==1
    assert panel.trace_tree.topLevelItem(0).childCount()==1
    backend.delay=.15;responsive=[]
    panel.reset();QTimer.singleShot(15,lambda:responsive.append(True));QTest.qWait(50)
    assert responsive;settle(window)
    screenshot=os.environ.get('EXIAOR_EDA_MCP_LOG_UI_SCREENSHOT')
    if screenshot:
        panel.status.setText('隔离测试界面 · 下方记录为离线验证样例，不是真实工程操作。')
        assert window.grab().save(screenshot)


def test_log_ui_artifact_navigation_and_full_filter_export(log_ui):
    window,backend=log_ui;panel=window.log_panel
    panel.table.setCurrentCell(0,0);settle(window);panel.open_artifact.click();settle(window)
    assert panel.artifact_tree.topLevelItemCount()==2
    item=next(panel.artifact_tree.topLevelItem(i) for i in range(2) if panel.artifact_tree.topLevelItem(i).text(0)=='source')
    panel.artifact_dive(item);settle(window)
    assert panel.artifact_text.toPlainText()==backend.source[:8192]
    panel.artifact_more.click();settle(window)
    assert panel.artifact_text.toPlainText()==backend.source[8192:16384]
    panel.artifact_prev.click();settle(window)
    assert panel.artifact_text.toPlainText()==backend.source[:8192]
    panel.export_button.click();settle(window)
    rows=[json.loads(x) for x in open(panel.last_export,encoding='utf-8')]
    assert len(rows)==55 and all(r['stage']=='tool' for r in rows)


def test_log_ui_discards_stale_filter_results_and_reads_persisted_events(log_ui):
    window,backend=log_ui;panel=window.log_panel
    old_revision=panel.revision
    panel.revision+=1
    panel.accept('observability.query',{'items':[],'total':0},{'view_revision':old_revision})
    assert panel.table.rowCount()==50
    panel.view.setCurrentIndex(2);QTest.qWait(300);settle(window)
    assert panel.table.rowCount()==1 and panel.table.item(0,1).text()=='extension.connected'


def test_log_ui_can_read_local_history_when_backend_is_unavailable(log_ui):
    window,backend=log_ui;panel=window.log_panel
    async def unavailable(*args,**kwargs):raise OSError('backend offline')
    window.request_fn=unavailable
    panel.reset();settle(window)
    assert panel.table.rowCount()==50
    assert '离线历史' in panel.status.text()
    assert History(backend.path).query({'query':'desktop.request_failed'},events=True)['total']>=1
