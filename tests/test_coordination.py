import asyncio

import pytest

from exiaor_eda_mcp.coordination import (
    Coordinator, CoordinationBusy, normalize_client, validate_public_parameters,
)


A = {'id': 'codex-a', 'name': 'Codex A'}
B = {'id': 'codex-b', 'name': 'Codex B'}


async def spin_until(predicate):
    for _ in range(100):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError('Expected scheduling state did not appear')


@pytest.mark.asyncio
async def test_whole_workflow_serializes_pages_and_shared_projects_but_not_unrelated_instances():
    coordinator = Coordinator()
    entered, release = asyncio.Event(), asyncio.Event()
    events = []

    async def first():
        async with coordinator.operation('host-1', 'project-1', 'sheet-1', A, 'first'):
            events.append('first-read')
            entered.set()
            await release.wait()  # No native RPC in flight; the workflow still owns the host.
            events.append('first-write')

    async def other(session, project, document, label):
        async with coordinator.operation(session, project, document, B, label):
            events.append(label)

    running = asyncio.create_task(first())
    await entered.wait()
    same_host = asyncio.create_task(other('host-1', 'project-2', 'sheet-2', 'same-host'))
    shared_project = asyncio.create_task(other('host-2', 'project-1', 'sheet-3', 'shared-project'))
    parallel = asyncio.create_task(other('host-3', 'project-3', 'sheet-4', 'parallel'))
    await parallel
    assert events == ['first-read', 'parallel']
    assert len(coordinator.snapshot()['queued']) == 2
    assert coordinator.snapshot()['active'][0]['owner'] == A
    release.set()
    await asyncio.gather(running, same_host, shared_project)
    assert events.index('first-write') < events.index('same-host')
    assert events.index('first-write') < events.index('shared-project')
    assert coordinator.snapshot() == {'active': [], 'queued': [], 'leases': []}


@pytest.mark.asyncio
async def test_conflicting_queue_is_fifo_and_cancelled_waiters_are_removed():
    coordinator = Coordinator()
    events = []

    async def waiting(label):
        async with coordinator.operation('host', 'project', 'sheet', B, label):
            events.append(label)

    async with coordinator.operation('host', 'project', 'sheet', A, 'owner'):
        one = asyncio.create_task(waiting('one'))
        two = asyncio.create_task(waiting('two'))
        three = asyncio.create_task(waiting('three'))
        await spin_until(lambda: len(coordinator.snapshot()['queued']) == 3)
        two.cancel()
        await asyncio.gather(two, return_exceptions=True)
        assert [row['operation'] for row in coordinator.snapshot()['queued']] == ['one', 'three']
    await asyncio.gather(one, three)
    assert events == ['one', 'three']


@pytest.mark.asyncio
async def test_two_sockets_in_same_native_instance_serialize_different_projects():
    coordinator = Coordinator()
    entered = asyncio.Event()

    async def other_socket():
        async with coordinator.operation('socket-2', 'project-2', 'sheet-2', B, 'second', host_id='native-window'):
            entered.set()

    async with coordinator.operation('socket-1', 'project-1', 'sheet-1', A, 'first', host_id='native-window'):
        other = asyncio.create_task(other_socket())
        await spin_until(lambda: len(coordinator.snapshot()['queued']) == 1)
        assert not entered.is_set()
        active = coordinator.snapshot()['active'][0]
        assert active['session'] == 'socket-1' and active['host_id'] == 'native-window'
    await other
    assert entered.is_set()


@pytest.mark.asyncio
async def test_nested_same_task_reenters_but_child_tasks_and_target_changes_cannot_bypass():
    coordinator = Coordinator()
    async with coordinator.operation('host', 'project', 'sheet', A, 'outer') as outer:
        async with coordinator.operation('host', 'project', 'sheet', A, 'nested') as inner:
            assert outer['id'] == inner['id']
        with pytest.raises(ValueError, match='cannot change'):
            async with coordinator.operation('host', 'project', 'other', A, 'nested'):
                pass

        async def inherited():
            assert coordinator.current() is None
            with pytest.raises(CoordinationBusy, match='Codex A'):
                async with coordinator.operation('host', 'project', 'sheet', A, 'child', wait_timeout=0):
                    raise AssertionError('A child task bypassed the lock')
        await asyncio.create_task(inherited())
    assert not coordinator.snapshot()['active']


@pytest.mark.asyncio
async def test_exception_and_active_cancellation_release_every_resource():
    coordinator = Coordinator()
    with pytest.raises(RuntimeError, match='broken'):
        async with coordinator.operation('host', 'project', 'sheet', A, 'failed'):
            raise RuntimeError('broken')
    entered = asyncio.Event()

    async def task():
        async with coordinator.operation('host', 'project', 'sheet', A, 'cancelled'):
            entered.set()
            await asyncio.Event().wait()

    work = asyncio.create_task(task())
    await entered.wait()
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)
    async with coordinator.operation('other-host', 'project', 'sheet', B, 'next', wait_timeout=0):
        pass
    assert not coordinator.snapshot()['active']


@pytest.mark.asyncio
async def test_claim_renew_release_expiry_and_owner_checks():
    now = [10.0]
    coordinator = Coordinator(clock=lambda: now[0])
    lease = await coordinator.claim('host', 'project', 'sheet', A, ttl_seconds=2)
    with pytest.raises(CoordinationBusy, match='Codex A'):
        await coordinator.claim('other-host', 'project', 'sheet', B)
    with pytest.raises(CoordinationBusy):
        await coordinator.renew(lease['lease_id'], B)
    with pytest.raises(CoordinationBusy):
        await coordinator.release(lease['lease_id'], B)
    now[0] += 1
    renewed = await coordinator.renew(lease['lease_id'], A, ttl_seconds=5)
    assert renewed['expires_in_seconds'] == 5
    now[0] += 6
    assert coordinator.snapshot()['leases'] == []
    with pytest.raises(ValueError, match='expired'):
        await coordinator.renew(lease['lease_id'], A)
    other = await coordinator.claim('other-host', 'project', 'sheet', B)
    assert (await coordinator.release(other['lease_id'], B))['released']


@pytest.mark.asyncio
async def test_lease_cannot_expire_during_work_and_holder_can_work_ahead_of_blocked_waiter():
    now = [1.0]
    coordinator = Coordinator(clock=lambda: now[0])
    lease = await coordinator.claim('host', 'project', 'sheet', A, ttl_seconds=1)
    entered = asyncio.Event()

    async def waiting():
        async with coordinator.operation('host', 'project', 'sheet', B, 'wait', wait_timeout=None):
            entered.set()

    waiter = asyncio.create_task(waiting())
    await spin_until(lambda: len(coordinator.snapshot()['queued']) == 1)
    async with coordinator.operation('host', 'project', 'sheet', A, 'holder', wait_timeout=0):
        now[0] += 5
        assert coordinator.snapshot()['leases'][0]['busy']
        with pytest.raises(CoordinationBusy):
            await coordinator.claim('other-host', 'project', 'sheet', B)
        assert not entered.is_set()
    await waiter
    assert entered.is_set()
    assert coordinator.snapshot()['leases'] == []
    assert not (await coordinator.release(lease['lease_id'], A))['released']


@pytest.mark.asyncio
async def test_waiting_operation_wakes_on_idle_lease_expiry():
    coordinator = Coordinator()
    await coordinator.claim('host', 'project', 'sheet', A, ttl_seconds=1)
    async with coordinator.operation('other-host', 'project', 'sheet', B, 'wait', wait_timeout=3):
        assert not coordinator.snapshot()['leases']


def test_identity_and_reserved_parameter_boundary():
    assert normalize_client({'id': 'fixed', 'name': 'Desktop', 'pid': 22})['pid'] == 22
    assert normalize_client()['id'] != normalize_client()['id']
    for value in ({'_client': B}, {'_job_id': 'fake'}, {'operation': 'review', 'parameters': {'_client': B}}):
        with pytest.raises(ValueError, match='Reserved'):
            validate_public_parameters(value)
    with pytest.raises(ValueError, match='client id'):
        normalize_client({'id': 'bad\nidentity'})
    assert validate_public_parameters({'spec': {'_custom_library_field': 3}})
