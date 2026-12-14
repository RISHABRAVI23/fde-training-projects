import asyncio
import signal

import pytest
from worker import run_worker


def test_all_jobs_finish():
    done = []

    async def work(job):
        done.append(job)

    assert asyncio.run(run_worker(range(1, 8), work)) == ([], [])
    assert sorted(done) == [1, 2, 3, 4, 5, 6, 7]


def test_empty_queue_exits():
    assert asyncio.run(run_worker([])) == ([], [])


def test_job_that_always_times_out_is_dead_lettered_after_three_attempts():
    attempts = []

    async def work(job):
        attempts.append(job)
        await asyncio.sleep(10)

    result = asyncio.run(run_worker([1], work, timeout=0.01, backoff_unit=0.001))

    assert result == ([1], [])
    assert len(attempts) == 3


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_shutdown_finishes_running_jobs_and_reports_the_rest(sig):
    done = []

    async def work(job):
        if job == 3:  # the third consumer has just started: all three are busy
            signal.raise_signal(sig)
        await asyncio.sleep(0.05)
        done.append(job)

    dead_letters, unfinished = asyncio.run(run_worker(range(1, 7), work))

    assert sorted(done) == [1, 2, 3]
    assert unfinished == [4, 5, 6]
    assert dead_letters == []


def test_no_retry_once_shutdown_has_started():
    attempts = []

    async def work(job):
        attempts.append(job)
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(10)

    result = asyncio.run(run_worker([1], work, timeout=0.05))

    assert result == ([], [1])
    assert len(attempts) == 1


def test_shutdown_during_backoff_does_not_wait_for_the_delay():
    async def work(job):
        await asyncio.sleep(10)

    async def scenario():
        # Signal after the first timeout, while the consumer is backing off.
        asyncio.get_running_loop().call_later(0.1, signal.raise_signal, signal.SIGINT)
        async with asyncio.timeout(2):
            # A huge backoff unit: without the early wake-up this takes far longer than 2s.
            return await run_worker([1], work, timeout=0.01, backoff_unit=10_000)

    assert asyncio.run(scenario()) == ([], [1])
