"""Keep a trashed mirror and its dependent Board Lab data recoverable."""

import asyncio

import pytest
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from exiaor_eda_mcp import desktop_board_studio
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service
from test_board_lab_iterations import _finish, two_pads
from test_board_lab_m3 import board


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})


def save_mirror(service, board):
    return service.store.save_serialized('board-lab-mirror', BoardLabService.serialize(board))


async def test_trash_restores_a_named_candidate_and_its_original_archive_state(tmp_path, two_pads):
    config = Settings(tmp_path, 18767, 'fixture')
    service = Service(config)
    mirror = save_mirror(service, two_pads)
    other = save_mirror(service, two_pads)
    scope = {'mirror_id': mirror}
    try:
        run = await _finish(service, mirror, {'iterations': 1, 'seconds': 2})
        retained = run['result']['best_branch_id']
        original = service.store.get(retained)
        await service.dispatch('board_lab.candidate_history', {
            **scope, 'action': 'retain', 'target_branch_id': retained, 'name': '保留候选',
        })
        await service.dispatch('board_lab.label', {
            **scope, 'archived': True, 'alias': '同名试板 A', 'favorite': True,
        })
        trash = await service.dispatch('board_lab.mirror_lifecycle', {**scope, 'action': 'trash'})
        assert trash['state'] == 'trashed'
        assert await service.dispatch('board_lab.mirror_lifecycle', {**scope, 'action': 'trash'}) == trash
        assert [row['mirror_id'] for row in service.board_lab.summaries()['items']] == [other]
        assert service.board_lab.summaries({'archived': True})['total'] == 0
        [row] = service.board_lab.summaries({'trashed': True, 'query': '同名', 'favorites': True})['items']
        assert row['mirror_id'] == mirror and row['deleted_at'] == trash['deleted_at']
        with pytest.raises(ValueError, match='回收站'):
            service.board_lab.header(mirror, retained)
        assert service.store.get(retained) == original
    finally:
        service.store.db.close()

    service = Service(config)
    try:
        result = await service.dispatch('board_lab.mirror_lifecycle', {**scope, 'action': 'restore'})
        assert result['state'] == 'restored' and result['archived'] and 'deleted_at' not in result
        assert [row['mirror_id'] for row in service.board_lab.summaries({'archived': True})['items']] == [mirror]
        assert service.board_lab.summaries({'trashed': True})['total'] == 0
        [candidate] = service.board_lab.branches(mirror)['items']
        assert candidate['branch_id'] == retained and candidate['retained_name'] == '保留候选'
        assert service.store.get(retained) == original
        history = await service.dispatch('board_lab.experiment.view', {**scope, 'run_id': run['id']})
        assert history['run']['id'] == run['id']
        assert not service.extensions and not service.active_operations
    finally:
        service.store.db.close()


async def test_trash_refuses_a_running_iteration_or_pending_writeback(tmp_path, two_pads):
    service = Service(Settings(tmp_path, 18767, 'fixture'))
    mirror = save_mirror(service, two_pads)
    scope = {'mirror_id': mirror}
    try:
        job = await service.dispatch('board_lab.experiment.start', {
            **scope, 'profile': {'iterations': 1, 'seconds': 2},
        })
        task = service.jobs.tasks[job['job_id']]
        with pytest.raises(ValueError, match='仍在布线迭代'):
            await service.dispatch('board_lab.mirror_lifecycle', {**scope, 'action': 'trash'})
        await asyncio.wait_for(asyncio.shield(task), 15)

        service.store.workbench_proposal('approval', {'state': 'pending'})
        service.board_lab.writeback.save('plan', {**scope, 'state': 'awaiting_approval', 'proposal_id': 'approval'})
        with pytest.raises(ValueError, match='待审或进行中的写回'):
            await service.dispatch('board_lab.mirror_lifecycle', {**scope, 'action': 'trash'})
        assert service.board_lab.summaries()['total'] == 1
        assert service.board_lab.summaries({'trashed': True})['total'] == 0
    finally:
        service.store.db.close()


async def test_workbench_lists_confirm_trash_and_restore_without_losing_selection(qapp, tmp_path, monkeypatch, two_pads):
    workspace = QSettings(str(tmp_path / 'board-lab.ini'), QSettings.Format.IniFormat)
    monkeypatch.setattr(desktop_board_studio, 'QSettings', lambda *_: workspace)
    service = Service(Settings(tmp_path, 18767, 'fixture'))
    mirror = save_mirror(service, two_pads)
    other = save_mirror(service, two_pads)
    requests = []
    page = BoardLabPage(lambda: None, lambda: None, dict)
    page.request.connect(lambda operation, params: requests.append((operation, params)))
    page.show()
    page.update_context(True, [
        {'name': '重复板名', 'type': 3, 'opened': True, 'session': 'one', 'project_id': 'a', 'document_id': 'pcb'},
        {'name': '重复板名', 'type': 3, 'opened': True, 'session': 'two', 'project_id': 'b', 'document_id': 'pcb'},
    ])
    page.target_list.setCurrentRow(1)
    assert page.target_list.selected()['session'] == 'two'

    async def flush():
        while requests:
            operation, params = requests.pop(0)
            if operation == 'board_lab.open':
                data = {'header': service.board_lab.header(params['mirror_id']),
                        'features': service.store.get(params['mirror_id'])['features']}
            elif operation in ('board_lab.summaries', 'board_lab.mirror_lifecycle'):
                data = await service.dispatch(operation, params)
            else:
                continue
            page.accept(operation, data, params)

    def answer(label):
        def choose():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                choices.append(dialog.defaultButton().text())
                next(control for control in dialog.buttons() if control.text() == label).click()
        QTimer.singleShot(0, choose)

    try:
        page.enter()
        await flush()
        page.saved_list.select_id(mirror)
        item = page.saved_list.currentItem()
        page.refresh_mirrors()
        await flush()
        assert page.saved_list.currentItem() is item
        page.open_button.click()
        await flush()
        for _ in range(40):
            if page.canvas.loaded:
                break
            QTest.qWait(10)
        assert page.canvas.loaded and page._snapshot_key() == (mirror, None)

        page.manage_button.click()
        await flush()
        library = page.studio.library
        assert library.current() == mirror and library.delete.isEnabled()
        choices = []
        answer('取消')
        library.delete.click()
        assert choices == ['取消'] and library.mutation is None
        answer('移到回收站')
        library.delete.click()
        assert not library.delete.isEnabled()
        await flush()
        assert choices == ['取消', '取消']
        assert page._snapshot_key() == (None, None) and not page.canvas.loaded
        assert list(library.rows) == [other] and page.saved_list.item(0).text()
        assert page.saved_list.selected() != mirror

        library.views.setCurrentIndex(2)
        await flush()
        library.list.select_id(mirror)
        assert library.current() == mirror and library.archive.isEnabled() and not library.open_button.isEnabled()
        library.archive.click()
        await flush()
        assert library.list.item(0).text() == '回收站为空'
        page.saved_list.select_id(mirror)
        assert page.saved_list.selected() == mirror and service.board_lab.header(mirror)['mirror_id'] == mirror
    finally:
        page.close()
        service.store.db.close()
