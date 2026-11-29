"""The ``inprocess`` delivery: wakes the long polls of ``POST /tasks/claim``, in this process."""

from __future__ import annotations

import asyncio

from m3_core import Delivery


class Bell:
    """Wakes every long poll that listens, in this process."""

    def __init__(self) -> None:
        self._ring = asyncio.Event()

    def listen(self) -> asyncio.Event:
        """The event of the next ring.

        A long poll takes the event before it looks at the store. A ring between the look and
        the wait is then heard.
        """
        return self._ring

    def ring(self) -> None:
        self._ring.set()
        self._ring = asyncio.Event()


class InProcessDelivery(Delivery):
    """Rings a bell that the task queue's own long polls hear."""

    def __init__(self) -> None:
        self.bell = Bell()

    async def announce(self, task_id: str) -> None:
        self.bell.ring()
