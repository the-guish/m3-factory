"""The ``m3`` task API: the task queue's HTTP API, as a worker uses it.

``M3_FACTORY_WORKER_QUEUE_URL`` holds the task queue's address.
``M3_FACTORY_WORKER_TOKEN_FILE`` names the file with the worker's token.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

from m3_core import AccessError, Lease, Outcome, TaskApi, TaskNotFoundError, TaskStateError

REQUEST_SECONDS = 10.0
"""How long the task queue has to answer, beyond the wait of a long poll."""


class M3TaskApi(TaskApi):
    def __init__(
        self, url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_SECONDS,
            transport=transport,
        )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> M3TaskApi:
        url = environ.get("M3_FACTORY_WORKER_QUEUE_URL")
        if not url:
            raise SystemExit("M3_FACTORY_WORKER_QUEUE_URL holds no address of the task queue")
        path = environ.get("M3_FACTORY_WORKER_TOKEN_FILE")
        if not path:
            raise SystemExit("M3_FACTORY_WORKER_TOKEN_FILE names no file with the worker's token")
        return cls(url, Path(path).read_text().strip())

    async def claim_next(self, wait: float) -> Lease | None:
        """Long-poll for a queued task, and lease it. ``None`` when the wait ends empty."""
        response = await self._post(
            "/tasks/claim", params={"wait": wait}, timeout=wait + REQUEST_SECONDS
        )
        if response.status_code == 204:
            return None
        return Lease.model_validate_json(response.content)

    async def claim(self, task_id: str) -> Lease | None:
        try:
            response = await self._post(f"/tasks/{task_id}/claim")
        except (TaskNotFoundError, TaskStateError):
            return None
        return Lease.model_validate_json(response.content)

    async def heartbeat(self, lease: Lease) -> None:
        await self._post(f"/tasks/{lease.task.id}/heartbeat", params={"lease": lease.id})

    async def report(self, lease: Lease, outcome: Outcome) -> None:
        await self._post(
            f"/tasks/{lease.task.id}/result", params={"lease": lease.id}, json=outcome.to_json()
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _post(self, path: str, **request: Any) -> httpx.Response:
        response = await self._http.post(path, **request)
        status = response.status_code
        if status in (401, 403):
            raise AccessError(f"the task queue answered {status} to POST {path}")
        if status == 404:
            raise TaskNotFoundError(_detail(response))
        if status == 409:
            raise TaskStateError(_detail(response))
        response.raise_for_status()
        return response


def _detail(response: httpx.Response) -> str:
    try:
        return str(response.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return response.text
