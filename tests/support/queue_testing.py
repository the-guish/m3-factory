"""What the tests share to stand a task queue up: its tokens, a clock in hand, and clients.

The root ``conftest.py`` holds the fixtures. pytest finds this module through ``pythonpath``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI

from m3_core import Delivery
from m3_task_queue.app import create_app
from m3_task_queue.inprocess import InProcessDelivery
from m3_task_queue.tokens import Role, Tokens

ADMIN_TOKEN = "the-admin-token"
WORKER_TOKEN = "the-worker-token"
DEADLINE = "2026-01-01T01:00:00Z"
"""One hour after the clock's start."""


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make_app(
    database: str,
    clock: Clock,
    *,
    sweep_seconds: float = 3600,
    delivery: Delivery | None = None,
) -> FastAPI:
    """The server on this database. A test sweeps by hand, unless it sets ``sweep_seconds``."""
    return create_app(
        database_url=database,
        delivery=delivery or InProcessDelivery(),
        tokens=Tokens.of({ADMIN_TOKEN: Role.ADMIN, WORKER_TOKEN: Role.WORKER}),
        clock=clock,
        sweep_seconds=sweep_seconds,
    )


def client(app: FastAPI, token: str | None) -> httpx.AsyncClient:
    """A client of the server, through ASGI."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://task-queue", headers=headers
    )


async def publish(admin: httpx.AsyncClient, **inputs: object) -> str:
    """Publish a task with these inputs, and return its id."""
    response = await admin.post("/tasks", json={"inputs": inputs, "deadline": DEADLINE})
    assert response.status_code == 201, response.text
    task_id: str = response.json()["id"]
    return task_id
