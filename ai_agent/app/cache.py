import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from .models import CacheStatus, ErrorCategory, ToolFailure


class AsyncCache[T](Protocol):
    async def get(
        self,
        key: str,
        ttl: float,
        load: Callable[[], Awaitable[T]],
        *,
        refresh: bool = False,
    ) -> tuple[T, CacheStatus]: ...

    async def close(self) -> None: ...


@dataclass(frozen=True)
class Entry[T]:
    data: T
    expires: float


class Cache[T]:
    """Process-local TTL and LRU storage with shielded single-flight loads."""

    def __init__(
        self,
        size: int,
        stale_grace: float,
        *,
        max_inflight: int = 64,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.size = size
        self.stale_grace = stale_grace
        self.clock = clock
        self.max_inflight = max_inflight
        self.entries: OrderedDict[str, Entry[T]] = OrderedDict()
        self.inflight: dict[str, asyncio.Task[tuple[T, bool]]] = {}

    async def get(
        self,
        key: str,
        ttl: float,
        load: Callable[[], Awaitable[T]],
        *,
        refresh: bool = False,
    ) -> tuple[T, CacheStatus]:
        prior = self.entries.get(key)
        if prior:
            self.entries.move_to_end(key)
            if prior.expires > self.clock() and not refresh:
                return prior.data, CacheStatus.HIT
        task = self.inflight.get(key)
        status = CacheStatus.SHARED if task is not None else CacheStatus.MISS
        if task is None:
            if len(self.inflight) >= self.max_inflight:
                if prior and prior.expires + self.stale_grace > self.clock():
                    return prior.data, CacheStatus.STALE
                raise ToolFailure(
                    ErrorCategory.LIMIT,
                    "cache_load_capacity",
                    "The data service has too many requests in flight.",
                    True,
                )
            task = asyncio.create_task(self._fill(key, ttl, load, prior))
            task.add_done_callback(self._observe_failure)
            self.inflight[key] = task
        data, stale = await asyncio.shield(task)
        return data, CacheStatus.STALE if stale else status

    async def _fill(
        self,
        key: str,
        ttl: float,
        load: Callable[[], Awaitable[T]],
        prior: Entry[T] | None,
    ) -> tuple[T, bool]:
        try:
            data = await load()
            self.entries[key] = Entry(data, self.clock() + ttl)
            self.entries.move_to_end(key)
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)
            return data, False
        except ToolFailure as exc:
            if (
                prior
                and exc.error.retryable
                and prior.expires + self.stale_grace > self.clock()
            ):
                return prior.data, True
            raise
        finally:
            self.inflight.pop(key, None)

    @staticmethod
    def _observe_failure(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception():
            logging.getLogger("apex.cache").debug("cache_load_failed")

    async def close(self) -> None:
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.inflight.clear()
