"""What the console's tests share: a stand-in neorc manager, a catalog, a client, and a code task.

The root ``conftest.py`` holds the fixtures. pytest finds this module through ``pythonpath``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

from m3_console.catalog import Catalog

TOKEN = "the-console-token"
NEORC_URL = "http://neorc-manager.test:8420"
RUN_ID = "6f1c2e2a-0d5e-4b8e-9a51-2c1d3f4e5a6b"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
"""The console's clock in the tests."""

CATALOG = Catalog.model_validate(
    {
        "time_limits": [30, 60],
        "repositories": [
            {"name": "acme/web", "branches": ["main", "release/1.x"]},
            {"name": "acme/api", "branches": ["develop"]},
        ],
        "agents": [
            {
                "harness": "nvidia.fabric.claude",
                "label": "Claude Code",
                "efforts": ["low", "high"],
                "models": [{"provider": "anthropic", "model": "claude-opus-5-5"}],
            },
            {
                "harness": "nvidia.fabric.opencode",
                "models": [{"provider": "openai", "model": "gpt-5"}],
            },
        ],
    }
)


def code_task(**changes: object) -> dict[str, Any]:
    """The body of ``POST /api/code-tasks``, on the lists of ``CATALOG``, with ``changes``."""
    body: dict[str, Any] = {
        "repository": "acme/web",
        "base_branch": "release/1.x",
        "prompt": "Add a health endpoint at /healthz, with a test.",
        "harness": "nvidia.fabric.claude",
        "model_provider": "anthropic",
        "model": "claude-opus-5-5",
        "reasoning_effort": "high",
        "time_limit_minutes": 60,
    }
    body.update(changes)
    return body


@dataclass
class FakeNeorc:
    """neorc's ``POST /neorc/flows/{name}/runs``: what it got, and what it answers next."""

    received: list[httpx.Request] = field(default_factory=list)
    answer: Callable[[httpx.Request], httpx.Response] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.received.append(request)
        if self.answer is not None:
            return self.answer(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"detail": "unknown token"})
        assert request.method == "POST" and request.url.path == "/neorc/flows/m3_code_task/runs"
        inputs = json.loads(request.content)["inputs"]
        return httpx.Response(
            201, json={"id": RUN_ID, "flow": "m3_code_task", "status": "running", "inputs": inputs}
        )

    def body(self, i: int = -1) -> Any:
        return json.loads(self.received[i].content)


async def client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client of the console, with its lifespan started."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c,
    ):
        yield c
