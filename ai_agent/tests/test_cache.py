import asyncio

import pytest

from app.cache import Cache
from app.models import CacheStatus, ErrorCategory, ToolFailure


async def test_consumers_share_load_even_if_first_is_cancelled():
    cache = Cache[str](2, 0)
    ready = asyncio.Event()
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        await ready.wait()
        return "snapshot"

    first = asyncio.create_task(cache.get("quote", 10, fetch))
    second = asyncio.create_task(cache.get("quote", 10, fetch))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    ready.set()
    assert (await second)[1] == CacheStatus.SHARED
    assert (await cache.get("quote", 10, fetch))[1] == CacheStatus.HIT
    assert calls == 1


async def test_expiry_refresh_and_retryable_stale_fallback():
    clock = 0.0
    cache = Cache[int](1, 10, clock=lambda: clock)
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        return calls

    assert await cache.get("day", 2, fetch) == (1, CacheStatus.MISS)
    clock += 1
    assert await cache.get("day", 2, fetch, refresh=True) == (2, CacheStatus.MISS)
    clock += 3

    async def broken():
        raise ToolFailure(ErrorCategory.UPSTREAM, "offline", "Provider offline", True)

    assert await cache.get("day", 2, broken) == (2, CacheStatus.STALE)
    clock += 11
    with pytest.raises(ToolFailure):
        await cache.get("day", 2, broken)
    assert await cache.get("day", 2, fetch) == (3, CacheStatus.MISS)
    await cache.get("other", 2, fetch)
    assert await cache.get("day", 2, fetch) == (5, CacheStatus.MISS)


async def test_failure_or_cancelled_loader_does_not_poison_key():
    cache = Cache[str](2, 0)
    waiting = asyncio.Event()
    reached = asyncio.Event()

    async def blocked():
        reached.set()
        await waiting.wait()
        return "old"

    first = asyncio.create_task(cache.get("shared", 10, blocked))
    second = asyncio.create_task(cache.get("shared", 10, blocked))
    await reached.wait()
    await cache.close()
    for task in (first, second):
        with pytest.raises(asyncio.CancelledError):
            await task

    async def healthy():
        return "new"

    assert await cache.get("shared", 10, healthy) == ("new", CacheStatus.MISS)
