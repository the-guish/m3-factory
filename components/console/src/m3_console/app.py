"""The console's service: the UI under ``/ui/``, its API under ``/api/``."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from m3_console.queue import QueueError, TaskQueue
from m3_console.settings import Settings
from m3_console.ui import STATIC, mount_ui

MAX_TASK_BYTES = 1024 * 1024
"""The largest task the console takes: 1 MiB of JSON."""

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

    app = FastAPI(
        title="m3-factory console",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        if request.url.path.startswith("/api/docs"):
            # FastAPI's docs page loads its script and styles from a CDN, inline.
            return response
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
                "content": {"application/json": {"schema": {"type": "object"}}},
            }
        },
        responses={
            413: {"description": "The task is larger than 1 MiB."},
            422: {"description": "The body is not a JSON object, or the task queue refused it."},
            502: {"description": "The task queue failed, or refused the console's token."},
            503: {"description": "No task queue is configured."},
            504: {"description": "The task queue did not answer in time."},
        },
    )
    async def submit(request: Request) -> JSONResponse:
        """Publish a task: any JSON object, sent to the task queue's ``POST /tasks`` as it is.

        A task's fields are not settled yet, so the console checks only that the body is a
        JSON object of at most 1 MiB.
        """
        task = await _json_object(request)
        queue: TaskQueue | None = request.app.state.queue
        if queue is None:
            raise HTTPException(
                503, "No task queue is configured: set M3_QUEUE_URL and M3_QUEUE_TOKEN_FILE."
            )
        try:
            task_id = await queue.publish(task)
        except QueueError as e:
            raise HTTPException(e.status, e.detail) from None
        return JSONResponse({"id": task_id}, status_code=201)

    if ui:
        directory = ui if isinstance(ui, Path) else settings.ui_dir or STATIC
        mount_ui(app, directory)
    return app


async def _json_object(request: Request) -> dict[str, Any]:
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_TASK_BYTES:
        raise HTTPException(413, "A task is at most 1 MiB of JSON.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_TASK_BYTES:
            raise HTTPException(413, "A task is at most 1 MiB of JSON.")
    try:
        task = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "The body is not valid JSON.") from None
    if not isinstance(task, dict):
        raise HTTPException(422, "A task is a JSON object.")
    return task
