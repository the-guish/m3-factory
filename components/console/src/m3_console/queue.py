"""The console's client of the task queue: one admin token, over HTTP."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from pydantic import ValidationError

from m3_core import Task, TaskRecord

log = logging.getLogger(__name__)


class QueueError(Exception):
    """The task queue did not take a task. ``status`` is what the console answers."""

    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class TaskQueue:
    """The task queue's admin endpoints, as the console calls them.

    The console holds one token with the ``admin`` role, and sends it on every call. The
    person in front of the console has no token of their own yet.
    """

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def publish(self, task: Task) -> str:
        """``POST /tasks`` with ``task``, and return the new task's id.

        - The task queue's ``4xx`` other than ``401`` and ``403`` refuses the task itself;
          the console passes it on, with its detail.
        - A ``401`` or a ``403`` refuses the console's token; the person can do nothing
          about it, so the console answers ``502`` and logs it.
        - An unreachable task queue, a ``5xx`` or an answer without an id gives ``502``; a
          timeout gives ``504``.
        """
        res = await self._call(
            "POST", "/tasks", json=task.model_dump(mode="json", exclude_none=True)
        )
        if 400 <= res.status_code < 500:
            raise QueueError(res.status_code, _detail(res) or "The task queue refused the task.")

        try:
            body = res.json()
        except ValueError:
            body = None
        task_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(task_id, str) or not task_id:
            log.warning("the task queue answered without an id: %s", res.text[:500])
            raise QueueError(502, "The task queue answered without a task id.")
        return task_id

    async def read(self, task_id: str) -> TaskRecord:
        """``GET /tasks/{task_id}``: the task, its state and its outcome. Reading changes
        nothing in the task queue.

        ``task_id`` is a task's id, a UUID, checked by the caller. A ``404`` is passed on, and
        the other answers give what ``publish`` gives for them. An answer that is not the
        task asked for gives ``502``.
        """
        res = await self._call("GET", f"/tasks/{task_id}")
        if 400 <= res.status_code < 500:
            raise QueueError(res.status_code, _detail(res) or "The task queue refused the read.")
        try:
            record = TaskRecord.model_validate_json(res.content)
        except ValidationError:
            record = None
        if record is None or record.task.id != task_id:
            log.warning("the task queue answered without the task: %s", res.text[:500])
            raise QueueError(502, "The task queue answered without the task.")
        return record

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """The task queue's answer, once it is neither a failure nor a refused token."""
        try:
            res = await self._client.request(method, path, **kwargs)
        except httpx.TimeoutException:
            log.warning("the task queue did not answer in time")
            raise QueueError(504, "The task queue did not answer in time.") from None
        except httpx.HTTPError as e:
            log.warning("the task queue is not reachable: %s", e)
            raise QueueError(502, "The task queue is not reachable.") from None

        if res.status_code in (401, 403):
            log.error("the task queue refused the console's token: %s", res.status_code)
            raise QueueError(502, "The task queue refused the console's token.")
        if not res.is_success and not 400 <= res.status_code < 500:
            log.warning("the task queue failed: %s %s", res.status_code, res.text[:500])
            raise QueueError(502, f"The task queue failed with {res.status_code}.")
        return res


def _detail(res: httpx.Response) -> Any:
    try:
        body = res.json()
    except ValueError:
        return res.text[:2000] or None
    return body.get("detail", body) if isinstance(body, dict) else body
