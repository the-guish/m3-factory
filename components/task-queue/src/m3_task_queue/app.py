"""The task queue's HTTP server: a translation of its endpoints onto ``TaskQueue``.

    uvicorn m3_task_queue.app:create_app --factory

docs/architecture/components.md, "Task queue", lists the endpoints and their roles.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from m3_core import (
    Delivery,
    Lease,
    Outcome,
    Result,
    Task,
    TaskNotFoundError,
    TaskRecord,
    TaskStateError,
    adapters,
)
from m3_task_queue.queue import Connected, TaskQueue, utc_now
from m3_task_queue.store import TaskStore
from m3_task_queue.tokens import Role, Tokens

MAX_WAIT_SECONDS = 60.0
"""The longest wait a long poll may ask for."""

SWEEP_SECONDS = 1.0
"""How often the server looks for lapsed leases and passed deadlines."""

_log = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False, description="A token of the endpoint's role.")


def allow(role: Role) -> Any:
    """The dependency of an endpoint that serves this role alone."""

    def check(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        tokens: Tokens = request.app.state.tokens
        held = tokens.role_of(credentials.credentials) if credentials else None
        if held is None:
            raise HTTPException(401, "unknown token", headers={"WWW-Authenticate": "Bearer"})
        if held is not role:
            raise HTTPException(403, f"the {held} role has no access to this endpoint")

    return Depends(check)


def _queue(request: Request) -> TaskQueue:
    queue: TaskQueue = request.app.state.queue
    return queue


def _connected(request: Request) -> Connected:
    async def connected() -> bool:
        return not await request.is_disconnected()

    return connected


Queue = Annotated[TaskQueue, Depends(_queue)]
StillConnected = Annotated[Connected, Depends(_connected)]
Wait = Annotated[
    float, Query(ge=0, le=MAX_WAIT_SECONDS, description="The seconds to wait for an answer.")
]
LeaseId = Annotated[str, Query(description="The lease's id, from the claim.")]


class Published(BaseModel):
    id: str


class Problem(BaseModel):
    detail: str


_EMPTY: dict[int | str, dict[str, Any]] = {204: {"description": "The wait ended empty."}}
_REFUSED: dict[int | str, dict[str, Any]] = {
    404: {"model": Problem, "description": "No task has this id."},
    409: {"model": Problem, "description": "The task's state refuses the step."},
}

router = APIRouter(
    responses={
        401: {"model": Problem, "description": "The token is unknown."},
        403: {"model": Problem, "description": "The token holds another role."},
    }
)


@router.post("/tasks", status_code=201, dependencies=[allow(Role.ADMIN)])
async def publish_task(task: Task, queue: Queue) -> Published:
    """Publish a task, and return its id."""
    if task.id is not None:
        raise HTTPException(422, "the task queue makes a task's id")
    return Published(id=await queue.publish(task))


@router.get(
    "/tasks/{task_id}",
    responses={404: {"model": Problem, "description": "No task has this id."}},
    dependencies=[allow(Role.ADMIN)],
)
async def read_task(task_id: str, queue: Queue) -> TaskRecord:
    """Read the task: its inputs, its deadline, its state, and its outcome once its run has
    ended. Reading changes nothing: it takes no lease, and neither hands over nor
    acknowledges the result."""
    return await queue.read(task_id)


@router.post(
    "/tasks/claim", response_model=Lease, responses=_EMPTY, dependencies=[allow(Role.WORKER)]
)
async def claim_next_task(queue: Queue, connected: StillConnected, wait: Wait = 0) -> Any:
    """Wait for a queued task, and lease it."""
    lease = await queue.claim_next(wait, connected)
    return lease if lease is not None else Response(status_code=204)


@router.post("/tasks/{task_id}/claim", responses=_REFUSED, dependencies=[allow(Role.WORKER)])
async def claim_task(task_id: str, queue: Queue) -> Lease:
    """Lease the task with this id."""
    return await queue.claim(task_id)


@router.post("/tasks/{task_id}/heartbeat", responses=_REFUSED, dependencies=[allow(Role.WORKER)])
async def heartbeat(task_id: str, lease: LeaseId, queue: Queue) -> Lease:
    """Extend the lease. ``409`` when the task is no longer under it."""
    return await queue.heartbeat(task_id, lease)


@router.post(
    "/tasks/{task_id}/result",
    status_code=204,
    responses=_REFUSED,
    dependencies=[allow(Role.WORKER)],
)
async def report_result(task_id: str, lease: LeaseId, outcome: Outcome, queue: Queue) -> None:
    """Report the result or the error of the task's run, under its lease."""
    await queue.finish(task_id, lease, outcome)


@router.post(
    "/results/claim", response_model=Result, responses=_EMPTY, dependencies=[allow(Role.ADMIN)]
)
async def claim_result(queue: Queue, connected: StillConnected, wait: Wait = 0) -> Any:
    """Wait for a finished task, and hand over its result until it is acknowledged."""
    result = await queue.claim_result(wait, connected)
    return result if result is not None else Response(status_code=204)


@router.post(
    "/results/{task_id}/ack",
    status_code=204,
    responses=_REFUSED,
    dependencies=[allow(Role.ADMIN)],
)
async def acknowledge_result(task_id: str, queue: Queue) -> None:
    """Acknowledge the task's result: the task queue hands it over no more."""
    await queue.acknowledge(task_id)


def create_app(
    *,
    database_url: str | None = None,
    delivery: Delivery | None = None,
    tokens: Tokens | None = None,
    clock: Callable[[], datetime] = utc_now,
    sweep_seconds: float = SWEEP_SECONDS,
) -> FastAPI:
    """The server. What the caller leaves out comes from the process's variables.

    The server connects to its database as it starts, and serves no request before.
    """
    if tokens is None:
        path = os.environ.get("M3_QUEUE_TOKENS_FILE")
        if not path:
            raise RuntimeError("M3_QUEUE_TOKENS_FILE names no file with the tokens' hashes")
        tokens = Tokens.read(path)
    if delivery is None:
        delivery = adapters.load(Delivery)()
    if database_url is None:
        database_url = os.environ.get("M3_QUEUE_DATABASE_URL") or None

    async def sweep_forever(queue: TaskQueue) -> None:
        while True:
            await asyncio.sleep(sweep_seconds)
            try:
                await queue.sweep()
            except Exception:
                _log.exception("the sweep failed")

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store = await TaskStore.open(database_url)
        app.state.queue = queue = TaskQueue(store, delivery, clock=clock)
        sweeper = asyncio.create_task(sweep_forever(queue))
        try:
            yield
        finally:
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeper
            await store.close()

    # The interactive pages load scripts from a CDN. The spec alone is served.
    app = FastAPI(title="m3-factory task queue", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.tokens = tokens
    app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # Where and why, without the value: a task's inputs stay out of answers and logs.
        problems = [
            {"loc": list(problem["loc"]), "msg": problem["msg"], "type": problem["type"]}
            for problem in error.errors()
        ]
        return JSONResponse({"detail": problems}, status_code=422)

    @app.exception_handler(TaskNotFoundError)
    async def not_found(request: Request, error: TaskNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=404)

    @app.exception_handler(TaskStateError)
    async def conflict(request: Request, error: TaskStateError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    return app
