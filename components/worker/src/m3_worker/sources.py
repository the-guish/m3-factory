"""The ``http`` task source: long-polls the task queue's own API for the next task."""

from __future__ import annotations

from m3_core import Lease, TaskApi, TaskSource
from m3_worker.api import M3TaskApi


class HttpTaskSource(TaskSource):
    """Long-polls ``POST /tasks/claim``, which finds a task and leases it in one call."""

    def __init__(self, api: TaskApi) -> None:
        if not isinstance(api, M3TaskApi):
            raise TypeError("the http source needs the task queue's own API, M3TaskApi")
        self._api = api

    async def next(self, wait: float) -> Lease | None:
        return await self._api.claim_next(wait)
