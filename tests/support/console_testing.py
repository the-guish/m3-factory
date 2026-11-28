"""What the console's tests share: a stand-in task queue, a client, and a task to submit.

The root ``conftest.py`` holds the fixtures. pytest finds this module through
``pythonpath``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI

TOKEN = "the-console-token"
QUEUE_URL = "http://task-queue.test"
DEADLINE = "2100-01-01T00:00:00Z"
TASK_ID = "6f1c2e2a-0d5e-4b8e-9a51-2c1d3f4e5a6b"


RECORD: dict[str, Any] = {
    "task": {"id": TASK_ID, "inputs": {"kind": "check"}, "deadline": DEADLINE},
    "state": "finished",
    "outcome": {"result": {"Anthropic API": "ok"}, "error": None},
}
"""What the stand-in task queue's ``GET /tasks/{TASK_ID}`` answers."""


def new_task(**inputs: object) -> dict[str, Any]:
    """The body of ``POST /api/tasks``: these inputs, and a deadline far ahead."""
    return {"inputs": inputs, "deadline": DEADLINE}


@dataclass
class FakeQueue:
    """The task queue's ``POST /tasks`` and ``GET /tasks/{id}``: what it got, and what it
    answers next."""

    received: list[httpx.Request] = field(default_factory=list)
    answer: Callable[[httpx.Request], httpx.Response] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.received.append(request)
        if self.answer is not None:
            return self.answer(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"detail": "unknown token"})
        if request.method == "GET":
            assert request.url.path.startswith("/tasks/")
            if request.url.path != f"/tasks/{TASK_ID}":
                task_id = request.url.path.removeprefix("/tasks/")
                return httpx.Response(404, json={"detail": f"no task has the id {task_id}"})
            return httpx.Response(200, json=RECORD)
        assert request.method == "POST" and request.url.path == "/tasks"
        return httpx.Response(201, json={"id": TASK_ID})

    def body(self, i: int = -1) -> Any:
        return json.loads(self.received[i].content)


async def client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client of the console, with its lifespan started."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c,
    ):
        yield c
