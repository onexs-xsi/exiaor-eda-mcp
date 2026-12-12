import asyncio

import pytest

from exiaor_eda_mcp.coordination import Coordinator
from exiaor_eda_mcp.jobs import Jobs
from exiaor_eda_mcp.store import Store
from test_coordination import A, B, spin_until


class FakeService:
    def __init__(self, directory):
        self.store = Store(directory)
        self.extensions = {'host': {'document': {'id': 'sheet', 'project_id': 'project'}}}
        self.active_operations = {}
        self.coordinator = Coordinator()
        self.jobs = Jobs(self)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.owners = []

    async def dispatch(self, operation, p):
        async with self.coordinator.operation(p['session'], p.get('project_id'), p['document_id'],
                                              p['_client'], operation, job_id=p['_job_id']):
            self.jobs.checkpoint(p['_job_id'])
            self.jobs.update(p['_job_id'], state='running')
            self.owners.append(p['_client'])
            self.entered.set()
            await self.release.wait()
            self.jobs.checkpoint(p['_job_id'])
            return {'state': 'completed'}


@pytest.mark.asyncio
async def test_jobs_keep_owner_while_queued_running_cancelled_and_finished(tmp_path):
    service = FakeService(tmp_path)
    p = {'session': 'host', 'project_id': 'project', 'document_id': 'sheet'}
    try:
        first = service.jobs.submit('review', p, client=A)['job_id']
        await service.entered.wait()
        second = service.jobs.submit('review', {**p, '_client': A}, client=B)['job_id']
        await spin_until(lambda: len(service.coordinator.snapshot()['queued']) == 1)
        assert service.store.job(first)['state'] == 'running'
        assert service.store.job(first)['started_at'] >= service.store.job(first)['submitted_at']
        second_row = service.store.job(second)
        assert second_row['state'] == 'queued' and second_row['owner'] == B
        assert second_row['project_id'] == 'project' and second_row['session'] == 'host'
        assert service.coordinator.snapshot()['queued'][0]['job_id'] == second
        with pytest.raises(ValueError, match='Only job owner'):
            service.jobs.cancel(second, client=A)
        second_task = service.jobs.tasks[second]
        service.jobs.cancel(second, client=B)
        await asyncio.gather(second_task, return_exceptions=True)
        assert service.store.job(second)['state'] == 'cancelled'
        assert service.store.job(second)['owner'] == B
        assert len(service.jobs.tasks) == 1
        first_task = service.jobs.tasks[first]
        service.release.set()
        await first_task
        assert service.store.job(first)['state'] == 'finished'
        assert service.store.job(first)['owner'] == A
        assert service.owners == [A]
        assert not service.active_operations and not service.jobs.tasks
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_cancel_before_job_task_starts_and_running_checkpoint_cleanup(tmp_path):
    service = FakeService(tmp_path)
    p = {'session': 'host', 'project_id': 'project', 'document_id': 'sheet'}
    try:
        key = service.jobs.submit('review', p, client=A)['job_id']
        task = service.jobs.tasks[key]
        service.jobs.cancel(key, client=A)
        await task
        assert service.store.job(key)['state'] == 'cancelled'
        assert not service.active_operations
        key = service.jobs.submit('review', p, client=A)['job_id']
        task = service.jobs.tasks[key]
        await service.entered.wait()
        service.jobs.cancel(key, client=A)
        assert not task.cancelled()
        service.release.set()
        await task
        assert service.store.job(key)['state'] == 'cancelled'
        assert not service.active_operations and not service.coordinator.snapshot()['active']
    finally:
        service.store.db.close()


def test_restart_preserves_interrupted_job_ownership(tmp_path):
    service = FakeService(tmp_path)
    try:
        service.store.job('old-job', {'id': 'old-job', 'state': 'queued', 'owner': A,
                                      'session': 'host', 'project_id': 'project', 'document_id': 'sheet'})
        Jobs(service)
        saved = service.store.job('old-job')
        assert saved['state'] == 'interrupted' and saved['owner'] == A
        assert saved['document_id'] == 'sheet'
    finally:
        service.store.db.close()
