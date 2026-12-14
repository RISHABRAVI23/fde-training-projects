import asyncio
import random
import signal
from collections.abc import Awaitable, Callable, Iterable

MAX_ATTEMPTS = 3
CONSUMER_NAMES = ["A", "B", "C"]


async def do_job(job: int) -> None:
    await asyncio.sleep(5 if job == 3 else 2)  # pretend to work


async def consumer(
    name: str,
    queue: asyncio.Queue,
    dead_letters: list[int],
    stopping: asyncio.Event,
    unfinished: list[int],
    work: Callable[[int], Awaitable[None]],
    timeout: float,
    backoff_unit: float,
) -> None:
    while True:
        try:
            job = await queue.get()
        except asyncio.QueueShutDown:
            return
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                async with asyncio.timeout(timeout):
                    print(name, "started", job)
                    await work(job)
                    print(name, "finished", job)
                    break
            except TimeoutError:
                print(name, "timed out", job)
                if attempt == MAX_ATTEMPTS:
                    dead_letters.append(job)
                    break
                # Back off, but wake at once if shutdown starts.
                try:
                    async with asyncio.timeout(
                        random.uniform(0, backoff_unit * 2**attempt)
                    ):
                        await stopping.wait()
                except TimeoutError:
                    continue  # waited the full delay: try again
                print(name, "not retrying, shutting down", job)
                unfinished.append(job)
                break
        queue.task_done()


async def run_worker(
    jobs: Iterable[int],
    work: Callable[[int], Awaitable[None]] = do_job,
    timeout: float = 3,
    backoff_unit: float = 1,
) -> tuple[list[int], list[int]]:
    """Run the jobs and return (dead_letters, unfinished)."""
    dead_letters: list[int] = []
    unfinished: list[int] = []
    q: asyncio.Queue = asyncio.Queue()
    for job in jobs:
        q.put_nowait(job)

    stopping = asyncio.Event()

    def request_shutdown() -> None:
        stopping.set()
        # Take the waiting jobs out ourselves, so none are thrown away unrecorded.
        while not q.empty():
            unfinished.append(q.get_nowait())
            q.task_done()
        q.shutdown()

    # Register the handlers before any job starts, so a signal can arrive mid-work.
    loop = asyncio.get_running_loop()
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(
            sig, lambda s, f: loop.call_soon_threadsafe(request_shutdown)
        )

    try:
        async with asyncio.TaskGroup() as tg:
            for name in CONSUMER_NAMES:
                tg.create_task(
                    consumer(
                        name,
                        q,
                        dead_letters,
                        stopping,
                        unfinished,
                        work,
                        timeout,
                        backoff_unit,
                    )
                )
            await q.join()
            q.shutdown()  # wakes the idle consumers so they return
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # put the old handlers back

    return dead_letters, unfinished


async def main() -> None:
    dead_letters, unfinished = await run_worker(range(1, 5))
    print("dead letters:", dead_letters)
    print("unfinished:", unfinished)


if __name__ == "__main__":
    asyncio.run(main())
