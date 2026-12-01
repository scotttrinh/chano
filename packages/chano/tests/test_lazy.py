import asyncio
import gc
import inspect
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest

from chano import Chano, Depends, lazy
from tests.helpers import make_client


def test_lazy_dependencies_are_shared_across_requests_not_request_inputs():
    opened = []

    def client(timeout: int = 5):
        opened.append("client")
        return timeout

    class Pool:
        async def __call__(self):
            opened.append("pool")
            return "ready"

    def route(timeout: int = Depends(lazy(client)), pool: str = Depends(lazy(Pool()))):
        return [timeout, pool]

    app = Chano()
    app.add_route("/clients", route, ["GET"])
    request = make_client(app)
    assert opened == []
    assert request("GET", "/clients?timeout=9").json() == [5, "ready"]
    assert request("GET", "/clients").json() == [5, "ready"]
    assert sorted(opened) == ["client", "pool"]
    assert (
        "parameters"
        not in request("GET", "/openapi.json").json()["paths"]["/clients"]["get"]
    )


def test_concurrent_sync_calls_retry_once_then_cache_even_none():
    calls = []
    started = threading.Event()
    builders_and_callers = threading.Barrier(8)

    @lazy
    def get():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("offline")
        if len(calls) == 2:
            started.set()
            builders_and_callers.wait(5)
        return None

    def join(_):
        builders_and_callers.wait(5)
        return get()

    with pytest.raises(ConnectionError, match="offline"):
        get()
    with ThreadPoolExecutor(8) as pool:
        first = pool.submit(get)
        assert started.wait(5)
        assert list(pool.map(join, range(7))) == [None] * 7
        assert first.result(5) is None
    assert len(calls) == 2


def test_async_creation_is_shared_across_overlapping_event_loops():
    started, joined, release = (threading.Event() for _ in range(3))
    calls = []

    @lazy
    async def get():
        calls.append(1)
        started.set()
        await asyncio.to_thread(release.wait, 5)
        return object()

    async def join():
        # Fires after get() yields to the loop, not just when the thread starts.
        asyncio.get_running_loop().call_soon(joined.set)
        return await get()

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(asyncio.run, get())
        assert started.wait(5)
        second = pool.submit(asyncio.run, join())
        assert joined.wait(5)
        release.set()
        assert first.result(5) is second.result(5) is asyncio.run(get())
    assert len(calls) == 1


def test_creation_outlives_its_cancelled_and_dropped_initiator():
    async def run():
        waiting = weakref.WeakSet()
        started = asyncio.Event()

        @lazy
        async def get():
            future = asyncio.get_running_loop().create_future()
            waiting.add(future)
            started.set()
            return await future

        first = asyncio.create_task(get())
        await started.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        del first
        await asyncio.sleep(0)
        gc.collect()
        (live_future,) = waiting
        live_future.set_result("pool")
        assert await get() == "pool"

    asyncio.run(asyncio.wait_for(run(), 5))


@pytest.mark.parametrize("failure", [ConnectionError, asyncio.CancelledError])
def test_abandoned_waiter_does_not_cancel_or_leak_shared_failure(caplog, failure):
    async def run():
        release = asyncio.Event()
        calls = []

        @lazy
        async def get():
            calls.append(1)
            if len(calls) == 1:
                await release.wait()
                raise failure()
            return None

        abandoned, *active = [asyncio.create_task(get()) for _ in range(3)]
        await asyncio.sleep(0)
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        release.set()
        for task in active:
            with pytest.raises(failure):
                await task
        assert await get() is None
        assert await get() is None
        assert len(calls) == 2

    asyncio.run(asyncio.wait_for(run(), 5))
    gc.collect()
    assert not [r for r in caplog.records if r.name == "asyncio"]


def test_async_factory_that_raises_before_returning_an_awaitable_can_retry():
    attempts = []

    @inspect.markcoroutinefunction
    def factory():
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("offline")
        return asyncio.sleep(0, "pool")

    get = lazy(factory)

    async def run():
        with pytest.raises(ConnectionError, match="offline"):
            await get()
        assert await get() == "pool"

    asyncio.run(asyncio.wait_for(run(), 5))
