"""The task queue itself: the steps of a task, over its store and a ``Delivery``.

The store keeps each task's state, and the delivery announces each queued task. The queue adds
the clock, the task's id and the long polls.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from m3_core import LEASE_SECONDS, Delivery, Lease, Outcome, Result, Task
from m3_task_queue.inprocess import Bell, InProcessDelivery
from m3_task_queue.store import TaskStore

RECHECK_SECONDS = 1.0
"""How long a long poll waits before it looks at the store again, bell or no bell.

A long poll then ends within this time of its client's leaving. A long poll also finds what no
bell of this process rang for, such as a task that another replica published.
"""

Connected = Callable[[], Awaitable[bool]]
"""Whether a long poll's client still waits for the answer."""


def utc_now() -> datetime:
    return datetime.now(UTC)


class TaskQueue:
    def __init__(
        self,
        store: TaskStore,
        delivery: Delivery,
        *,
        clock: Callable[[], datetime] = utc_now,
        lease_seconds: float = LEASE_SECONDS,
    ) -> None:
        self._store = store
        self._delivery = delivery
        self._clock = clock
        self._lease = timedelta(seconds=lease_seconds)
        # The long polls of POST /tasks/claim hear the in-process delivery alone.
        self._queued = delivery.bell if isinstance(delivery, InProcessDelivery) else Bell()
        self._finished = Bell()

    async def publish(self, task: Task) -> str:
        """Store the task and announce it. Returns the id made for it."""
        task_id = str(uuid.uuid4())
        await self._store.add(task.model_copy(update={"id": task_id}))
        await self._delivery.announce(task_id)
        return task_id

    async def claim_next(self, wait: float, connected: Connected) -> Lease | None:
        """Wait up to ``wait`` seconds for a queued task, and lease it."""

        async def lease_next() -> Lease | None:
            now = self._clock()
            return await self._store.lease_next(now, now + self._lease)

        return await _long_poll(lease_next, self._queued, wait, connected)

    async def claim(self, task_id: str) -> Lease:
        now = self._clock()
        return await self._store.lease(task_id, now, now + self._lease)

    async def heartbeat(self, task_id: str) -> Lease:
        now = self._clock()
        return await self._store.extend(task_id, now, now + self._lease)

    async def finish(self, task_id: str, outcome: Outcome) -> None:
        await self._store.finish(task_id, outcome)
        self._finished.ring()

    async def claim_result(self, wait: float, connected: Connected) -> Result | None:
        """Wait up to ``wait`` seconds for a finished task, and hand over its result once."""
        return await _long_poll(self._store.deliver_next, self._finished, wait, connected)

    async def sweep(self) -> None:
        """Finish the tasks past their deadlines, and announce again those with a lapsed lease."""
        swept = await self._store.sweep(self._clock())
        for task_id in swept.requeued:
            await self._delivery.announce(task_id)
        if swept.expired:
            self._finished.ring()


async def _long_poll[T](
    attempt: Callable[[], Awaitable[T | None]], bell: Bell, wait: float, connected: Connected
) -> T | None:
    """Try ``attempt`` until it finds something, the wait ends, or the client leaves."""
    loop = asyncio.get_running_loop()
    end = loop.time() + wait
    while True:
        ring = bell.listen()
        found = await attempt()
        remaining = end - loop.time()
        if found is not None or remaining <= 0:
            return found
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(ring.wait(), min(remaining, RECHECK_SECONDS))
        # A task leased for a client that left would wait out its whole lease.
        if not await connected():
            return None
