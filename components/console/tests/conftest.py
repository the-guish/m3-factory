"""Fixtures: a stand-in UI folder, and a stand-in task queue on httpx's mock transport."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from m3_console import Settings, create_app

TOKEN = "admin-token-for-tests"
QUEUE_URL = "http://task-queue.test"


@pytest.fixture
def static(tmp_path: Path) -> Path:
    """What a UI folder holds: an index.html naming a script."""
    (tmp_path / "index.html").write_text(
        '<!doctype html><script type="module" src="app.js"></script><main id="view"></main>'
    )
    (tmp_path / "app.js").write_text("console.log('ui')")
    return tmp_path


@dataclass
class FakeQueue:
    """The task queue's ``POST /tasks``: what it got, and what it answers next."""

    received: list[httpx.Request] = field(default_factory=list)
    answer: Callable[[httpx.Request], httpx.Response] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.received.append(request)
        if self.answer is not None:
            return self.answer(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"detail": "unknown token"})
        assert request.method == "POST" and request.url.path == "/tasks"
        return httpx.Response(200, json={"id": "6f1c2e2a-0d5e-4b8e-9a51-2c1d3f4e5a6b"})

    def body(self, i: int = -1) -> Any:
        return json.loads(self.received[i].content)


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


async def client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://console.test"
        ) as c,
    ):
        yield c


@pytest.fixture
async def console(queue: FakeQueue, static: Path) -> AsyncIterator[httpx.AsyncClient]:
    """The console, configured with a task queue, serving the stand-in UI."""
    app = create_app(
        Settings(queue_url=QUEUE_URL, queue_token=TOKEN),
        ui=static,
        transport=httpx.MockTransport(queue.handle),
    )
    async for c in client_for(app):
        yield c
