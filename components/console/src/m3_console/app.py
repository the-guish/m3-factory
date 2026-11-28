"""The console's service: the UI under ``/ui/``, its API under ``/api/``."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue, ValidationError
from starlette.responses import Response

from m3_console.guard import allowed_names, host_refusal, read_refusal, write_refusal
from m3_console.queue import QueueError, TaskQueue
from m3_console.settings import Settings
from m3_console.ui import STATIC, mount_ui
from m3_core import Task, TaskRecord

MAX_TASK_BYTES = 1024 * 1024
"""The largest task the console takes: 1 MiB of JSON."""

TASK_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
"""A task's id: a UUID in lower case, as the task queue makes it. The id goes into the path of
a call made with the admin token, so the console takes nothing else."""

MAX_DEPTH = 64
"""The deepest a task's JSON may nest, counting the task's own object. Deeper JSON would run
the parser and the validators out of stack: the console refuses it before it parses."""


class NewTask(BaseModel):
    """A task to publish: its inputs, any JSON object, and the time by which it must end.

    The kinds of task are not settled yet, so the console reads nothing in the inputs. The
    task queue stores them unread, and the code that runs the task reads them.
    """

    model_config = ConfigDict(extra="forbid")

    inputs: dict[str, JsonValue]
    deadline: AwareDatetime


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
"""Scripts, styles, images and connections from the console's own origin alone, with no
inline script or style. A compromised file then neither loads more code nor sends what it
reads to another host."""

SECURITY_HEADERS = {
    "content-security-policy": CONTENT_SECURITY_POLICY,
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


def create_app(
    settings: Settings | None = None,
    *,
    ui: bool | Path = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """The console's ASGI app.

    ``ui`` is ``True`` for the UI in the package or in ``settings.ui_dir``, a folder for
    another one, or ``False`` for the API alone. ``transport`` replaces the network to the
    task queue, for tests.
    """
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.queue_configured:
            app.state.queue = None
            yield
            return
        async with httpx.AsyncClient(
            base_url=settings.queue_url or "",
            headers={"authorization": f"Bearer {settings.queue_token}"},
            timeout=settings.queue_timeout,
            transport=transport,
        ) as client:
            app.state.queue = TaskQueue(client)
            yield

    # No docs pages: FastAPI's load Swagger UI from a CDN, with inline script, on the origin of
    # the admin token's API. The task queue turns them off too. The spec stays.
    app = FastAPI(
        title="m3-factory console",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    allowed_hosts = allowed_names(settings.allowed_hosts)

    @app.middleware("http")
    async def guard_and_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        refusal = host_refusal(request, allowed_hosts)
        response: Response = (
            JSONResponse({"detail": refusal}, status_code=400)
            if refusal
            else await call_next(request)
        )
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.get("/health", tags=["service"])
    async def health() -> dict[str, str]:
        """The service answers. It says nothing of the task queue."""
        return {"status": "ok"}

    @app.get("/api/config", tags=["console"])
    async def config() -> dict[str, Any]:
        """What the UI needs to know of the service."""
        return {"queue_configured": settings.queue_configured}

    @app.post(
        "/api/tasks",
        status_code=201,
        tags=["console"],
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": NewTask.model_json_schema()}},
            }
        },
        responses={
            403: {"description": "The write comes from another site."},
            413: {"description": "The task is larger than 1 MiB."},
            415: {"description": "The body is not sent as application/json."},
            422: {"description": "The body is not a task, or the task queue refused it."},
            502: {"description": "The task queue failed, or refused the console's token."},
            503: {"description": "No task queue is configured."},
            504: {"description": "The task queue did not answer in time."},
        },
    )
    async def submit(request: Request) -> JSONResponse:
        """Publish a task with the task queue's ``POST /tasks``, and return its id.

        The body is a ``NewTask`` of at most 1 MiB. The console checks it as the task queue
        does, with ``m3_core.Task``, so a refusal names the field before any call.
        """
        refused = write_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        task = _task(await _json_object(request))
        queue = _configured(request)
        try:
            task_id = await queue.publish(task)
        except QueueError as e:
            raise HTTPException(e.status, e.detail) from None
        return JSONResponse({"id": task_id}, status_code=201)

    @app.get(
        "/api/tasks/{task_id}",
        tags=["console"],
        responses={
            403: {"description": "The read comes from another site."},
            404: {"description": "No task has this id."},
            502: {"description": "The task queue failed, or refused the console's token."},
            503: {"description": "No task queue is configured."},
            504: {"description": "The task queue did not answer in time."},
        },
    )
    async def read_task(task_id: str, request: Request) -> TaskRecord:
        """Read the task with the task queue's ``GET /tasks/{id}``: its inputs, its deadline,
        its state, and its outcome once its run has ended.

        A task's id is a UUID in lower case; the console refuses any other id before any call.
        """
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        if not TASK_ID.fullmatch(task_id):
            raise HTTPException(404, "No task has this id: a task's id is a UUID.")
        queue = _configured(request)
        try:
            return await queue.read(task_id)
        except QueueError as e:
            raise HTTPException(e.status, e.detail) from None

    if ui:
        directory = ui if isinstance(ui, Path) else settings.ui_dir or STATIC
        mount_ui(app, directory)
    return app


def _configured(request: Request) -> TaskQueue:
    queue: TaskQueue | None = request.app.state.queue
    if queue is None:
        raise HTTPException(
            503,
            "No task queue is configured: set M3_FACTORY_CONSOLE_QUEUE_URL and "
            "M3_FACTORY_CONSOLE_TOKEN_FILE.",
        )
    return queue


async def _json_object(request: Request) -> dict[str, Any]:
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_TASK_BYTES:
        raise HTTPException(413, "A task is at most 1 MiB of JSON.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_TASK_BYTES:
            raise HTTPException(413, "A task is at most 1 MiB of JSON.")
    if _depth(body) > MAX_DEPTH:
        raise HTTPException(422, f"A task nests at most {MAX_DEPTH} levels deep.")
    try:
        task = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "The body is not valid JSON.") from None
    except ValueError:
        # Python refuses to read an integer longer than its limit, 4300 digits by default.
        raise HTTPException(
            422, f"An integer has more than {sys.get_int_max_str_digits()} digits."
        ) from None
    if not isinstance(task, dict):
        raise HTTPException(422, "A task is a JSON object.")
    return task


def _depth(body: bytes | bytearray) -> int:
    """How deep the JSON in ``body`` nests, in one pass and without recursion.

    Brackets inside strings do not count. Invalid JSON gets a number all the same, and the
    parser refuses it next.
    """
    deepest = depth = 0
    in_string = escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            deepest = max(deepest, depth)
        elif byte in (0x5D, 0x7D):  # ] }
            depth -= 1
    return deepest


def _task(body: dict[str, Any]) -> Task:
    try:
        new = NewTask.model_validate(body)
        return Task(inputs=new.inputs, deadline=new.deadline.astimezone(UTC))
    except ValidationError as e:
        # Without the input: it may hold what JSON cannot carry, such as NaN.
        errors = e.errors(include_url=False, include_context=False, include_input=False)
        raise HTTPException(422, jsonable_encoder(errors)) from None
