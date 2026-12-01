"""The console's client of neorc's manager: the secret of one caller.

The caller's role holds ``neorc/runs:start``, ``neorc/queues:read`` and ``neorc/runs:read``. The
console starts runs, and reads the queues and their tasks for its screens Queues, Tasks and My
Queue, and the runs for My Runs.

A run started for a person names that person, with oneberth-access's header of a call for a
user. neorc's manager then records the person as the run's starter, and the console's caller
alone otherwise.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

API_PREFIX = "/neorc"
"""Where the manager serves its API, under its address."""

EVER = "1970-01-01T00:00:00+00:00"
"""The ``since`` of a read of every pending task: neorc's list of a queue's tasks keeps those that
changed since then, and a pending task changed when it was published."""

USER_HEADER = "Oneberth-User"
"""oneberth-access's header of a call for a user: the person's subject at the identity provider,
which the console and the manager share."""


class NeorcError(Exception):
    """The manager did not start the run. ``status`` is what the console answers."""

    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class StartedRun:
    id: str
    flow: str
    status: str


class NeorcManager:
    """The manager's ``POST /neorc/flows/{name}/runs``, as the console calls it."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._caller: str | None = None

    async def start_run(
        self,
        flow: str,
        inputs: dict[str, Any],
        *,
        user: str | None = None,
        upload: str = "components/worker-neorc/flows",
    ) -> StartedRun:
        """Start a run of the latest version of ``flow`` with ``inputs``, and return it.

        ``user`` is the subject of the person the console starts the run for. The manager
        records that person as the run's starter, and the console's caller without one.

        - A ``401`` or a ``403`` refuses the console's token, and a ``404`` says the manager
          holds no such flow: the error names ``upload``, the flows to upload. The person can
          do nothing about either, so the console answers ``502`` and logs it.
        - A ``400`` or a ``422`` refuses the inputs: the flow and the console do not agree.
          The console answers ``502`` with the manager's detail.
        - An unreachable manager, a ``5xx`` or an answer without a run gives ``502``; a
          timeout gives ``504``.
        """
        path = f"{API_PREFIX}/flows/{quote(flow, safe='')}/runs"
        try:
            res = await self._client.post(
                path, json={"inputs": inputs}, headers={USER_HEADER: user} if user else None
            )
        except httpx.TimeoutException:
            log.warning("neorc's manager did not answer in time")
            raise NeorcError(504, "neorc's manager did not answer in time.") from None
        except httpx.HTTPError as e:
            log.warning("neorc's manager is not reachable: %s", e)
            raise NeorcError(502, "neorc's manager is not reachable.") from None

        if res.status_code in (401, 403):
            log.error("neorc's manager refused the console's token: %s", res.status_code)
            raise NeorcError(502, "neorc's manager refused the console's token.")
        if res.status_code == 404:
            log.error("neorc's manager holds no flow %s: %s", flow, res.text[:500])
            raise NeorcError(
                502,
                f"neorc's manager holds no flow {flow}: upload {upload}.",
            )
        if 400 <= res.status_code < 500:
            detail = _detail(res)
            log.error("neorc's manager refused the run's inputs: %s", detail)
            raise NeorcError(502, f"neorc's manager refused the run: {detail}")
        if not res.is_success:
            log.warning("neorc's manager failed: %s %s", res.status_code, res.text[:500])
            raise NeorcError(502, f"neorc's manager failed with {res.status_code}.")

        try:
            body = res.json()
        except ValueError:
            body = None
        run_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(run_id, str) or not run_id:
            log.warning("neorc's manager answered without a run: %s", res.text[:500])
            raise NeorcError(502, "neorc's manager answered without a run.")
        assert isinstance(body, dict)
        return StartedRun(
            id=run_id, flow=str(body.get("flow", flow)), status=str(body.get("status", ""))
        )

    async def queues(self) -> list[dict[str, Any]]:
        """Every declared queue, with its ``name`` and ``kind``. Needs ``neorc/queues:read``."""
        body = await self._get(f"{API_PREFIX}/queues")
        return _list(body, "queues")

    async def queue_tasks(self, queue: str, *, limit: int) -> list[dict[str, Any]]:
        """Up to ``limit`` tasks of ``queue`` that changed in the last 24 hours, the last
        published first. Each is ``{"task": ..., "flow": ..., "version": ...}``. Needs
        ``neorc/queues:read``."""
        path = f"{API_PREFIX}/queues/{quote(queue, safe='')}/tasks/recent"
        body = await self._get(path, params={"limit": limit})
        return _list(body, "tasks")

    async def pending_tasks(self, queue: str, *, limit: int) -> list[dict[str, Any]]:
        """Up to ``limit`` pending tasks of ``queue``, however long they have waited, the last
        published first. Each is ``{"task": ..., "flow": ..., "version": ...}``. Needs
        ``neorc/queues:read``: unlike neorc's list of a queue's pending tasks, which a responder
        of the queue reads, this one takes no permission on the queue."""
        path = f"{API_PREFIX}/queues/{quote(queue, safe='')}/tasks/recent"
        params = {"status": "pending", "since": EVER, "limit": limit}
        return _list(await self._get(path, params=params), "tasks")

    async def task_inputs(self, task_id: str) -> dict[str, Any] | None:
        """A task with its inputs, ``{"task": ..., "inputs": ...}``, or ``None`` when the manager
        holds no such task. Needs ``neorc/runs:read``."""
        body = await self._get(f"{API_PREFIX}/tasks/{quote(task_id, safe='')}/inputs", found=False)
        if body is None:
            return None
        if not isinstance(body, dict) or not isinstance(body.get("task"), dict):
            raise NeorcError(502, "neorc's manager answered without a task.")
        return body

    async def complete_task(self, task_id: str, result: Any, *, user: str | None = None) -> None:
        """Complete a pending task with ``result``, for the person ``user`` names. Needs the
        caller's ``neorc/queues/<queue>:respond`` on the task's queue: a call for a user has its
        caller's permissions.

        - A ``404`` says neorc holds no such task, and a ``409`` that it is no longer pending:
          the console answers the same.
        - A ``400`` or a ``422`` refuses the result: the console answers ``422`` with neorc's
          detail.
        - A ``401`` or a ``403`` refuses the console's token on the task's queue, which the
          person can do nothing about: ``502``, logged.
        - An unreachable manager or a ``5xx`` gives ``502``; a timeout gives ``504``.
        """
        path = f"{API_PREFIX}/tasks/{quote(task_id, safe='')}/complete"
        try:
            res = await self._client.post(
                path, json={"result": result}, headers={USER_HEADER: user} if user else None
            )
        except httpx.TimeoutException:
            log.warning("neorc's manager did not answer in time")
            raise NeorcError(504, "neorc's manager did not answer in time.") from None
        except httpx.HTTPError as e:
            log.warning("neorc's manager is not reachable: %s", e)
            raise NeorcError(502, "neorc's manager is not reachable.") from None
        if res.status_code == 404:
            raise NeorcError(404, "neorc holds no such task.")
        if res.status_code == 409:
            raise NeorcError(409, "The task is no longer pending: someone completed it.")
        if res.status_code in (401, 403):
            detail = _detail(res)
            log.error("neorc's manager refused the console's completion of %s: %s", task_id, detail)
            raise NeorcError(502, f"neorc's manager refused the console's token: {detail}")
        if 400 <= res.status_code < 500:
            raise NeorcError(422, f"neorc's manager refused the result: {_detail(res)}")
        if not res.is_success:
            log.warning("neorc's manager failed: %s %s", res.status_code, res.text[:500])
            raise NeorcError(502, f"neorc's manager failed with {res.status_code}.")

    async def caller(self) -> str:
        """The name the manager knows the console's secret by, such as ``m3-console``: the
        starter of each run the console starts for no person. The manager says it once, in
        oneberth-access's ``GET /auth/session``."""
        if self._caller is None:
            body = await self._get("/auth/session")
            principal = body.get("principal") if isinstance(body, dict) else None
            subject = principal.get("subject") if isinstance(principal, dict) else None
            if not isinstance(subject, str) or not subject:
                log.error("neorc's manager knows no caller by the console's token")
                raise NeorcError(502, "neorc's manager refused the console's token.")
            self._caller = subject
        return self._caller

    async def runs(
        self, *, limit: int, status: str | None = None, before: str | None = None
    ) -> list[dict[str, Any]] | None:
        """Up to ``limit`` runs, the newest first, each with its ``started_by``. Sub-flow runs
        stay out. ``status`` keeps the runs in that status, and ``before`` is the last run of the
        page before. ``None`` when the manager holds no run ``before``. Needs
        ``neorc/runs:read``."""
        params: dict[str, Any] = {"limit": limit, "root_only": "true"}
        if status:
            params["status"] = status
        if before:
            params["before"] = before
        body = await self._get(f"{API_PREFIX}/runs", params=params, found=False)
        return None if body is None else _list(body, "runs")

    async def _get(
        self, path: str, *, params: dict[str, Any] | None = None, found: bool = True
    ) -> Any:
        """The JSON of a read. ``found=False`` turns a ``404`` into ``None``.

        A ``401`` or a ``403`` gives ``502`` with the manager's detail, which names the
        permission the console's caller lacks. An unreachable manager or a ``5xx`` gives
        ``502``; a timeout gives ``504``.
        """
        try:
            res = await self._client.get(path, params=params)
        except httpx.TimeoutException:
            log.warning("neorc's manager did not answer in time")
            raise NeorcError(504, "neorc's manager did not answer in time.") from None
        except httpx.HTTPError as e:
            log.warning("neorc's manager is not reachable: %s", e)
            raise NeorcError(502, "neorc's manager is not reachable.") from None
        if res.status_code == 404 and not found:
            return None
        if res.status_code in (401, 403):
            detail = _detail(res)
            log.error("neorc's manager refused the console's read of %s: %s", path, detail)
            raise NeorcError(502, f"neorc's manager refused the console's token: {detail}")
        if not res.is_success:
            log.warning("neorc's manager failed: %s %s", res.status_code, res.text[:500])
            raise NeorcError(502, f"neorc's manager failed with {res.status_code}.")
        try:
            return res.json()
        except ValueError:
            raise NeorcError(502, "neorc's manager answered without JSON.") from None


def _list(body: Any, key: str) -> list[dict[str, Any]]:
    items = body.get(key) if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise NeorcError(502, f"neorc's manager answered without {key}.")
    return [item for item in items if isinstance(item, dict)]


def _detail(res: httpx.Response) -> Any:
    try:
        body = res.json()
    except ValueError:
        return res.text[:2000] or None
    return body.get("detail", body) if isinstance(body, dict) else body
