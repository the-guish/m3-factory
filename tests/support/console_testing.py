"""What the console's tests share: a stand-in neorc manager, a catalog, a client, a code task, and
the runs of a stand-in manager.

The root ``conftest.py`` holds the fixtures. pytest finds this module through ``pythonpath``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
        "branch": "m3/healthz",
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


@dataclass
class NeorcRuns:
    """neorc's manager, as My Runs needs it: the caller that the console's secret proves, the
    runs it holds, and a run started for the person a request names, or for the caller.

    The answers have the form of neorc's own: ``GET /auth/session`` of oneberth-access,
    ``GET /neorc/runs`` and ``POST /neorc/flows/{name}/runs``.
    """

    caller: str = "m3-console"
    runs: list[dict[str, Any]] = field(default_factory=list)
    """The runs, the newest first, as neorc lists them."""
    received: list[httpx.Request] = field(default_factory=list)

    def add(
        self,
        kind: str | None,
        starter: str = "",
        *,
        flow: str = "m3_code_task",
        status: str = "succeeded",
        parent: str | None = None,
        **inputs: Any,
    ) -> dict[str, Any]:
        """A run that ``starter`` started, newer than the others. ``kind`` is ``user`` or
        ``service``, or ``None`` for a run that nobody started."""
        n = len(self.runs) + 1
        run_id = str(uuid.UUID(int=n))
        started = NOW + timedelta(seconds=n)
        run = {
            "id": run_id,
            "flow": flow,
            "version": "1.1.0",
            "inputs": inputs,
            "status": status,
            "root_id": parent or run_id,
            "parent_id": parent,
            "parent_address": None,
            "output": None if status == "active" else {"response": "done"},
            "reason": "cancelled by hand" if status == "cancelled" else None,
            "created_at": started.isoformat(),
            "finished_at": None if status == "active" else (started + timedelta(60)).isoformat(),
            "started_by": kind and {"kind": kind, "id": starter, "name": starter},
        }
        self.runs.insert(0, run)
        return run

    def paths(self) -> list[str]:
        return [request.url.path for request in self.received]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.received.append(request)
        path, query = request.url.path, request.url.params
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            # On every route, as oneberth-access refuses a secret of no caller.
            refusal = {
                "error": "Unauthenticated",
                "detail": "the call proves no calling application",
            }
            return httpx.Response(401, json=refusal)
        if (request.method, path) == ("GET", "/auth/session"):
            who = {"subject": self.caller, "name": self.caller, "roles": [self.caller]}
            return httpx.Response(200, json={"principal": who})
        if (request.method, path) == ("GET", "/neorc/runs"):
            listed = [
                r for r in self.runs if query.get("root_only") != "true" or not r["parent_id"]
            ]
            if "status" in query:
                listed = [r for r in listed if r["status"] == query["status"]]
            if "before" in query:
                at = [i for i, r in enumerate(listed) if r["id"] == query["before"]]
                if not at:
                    return httpx.Response(
                        404, json={"error": "RunNotFoundError", "detail": "no such run"}
                    )
                listed = listed[at[0] + 1 :]
            return httpx.Response(200, json={"runs": listed[: int(query["limit"])]})
        flow = path.removeprefix("/neorc/flows/").removesuffix("/runs")
        assert (request.method, path) == ("POST", f"/neorc/flows/{flow}/runs"), path
        user = request.headers.get("oneberth-user")
        run = self.add(
            "user" if user else "service",
            user or self.caller,
            flow=flow,
            status="active",
            **json.loads(request.content)["inputs"],
        )
        return httpx.Response(201, json=run)


async def client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client of the console, with its lifespan started."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c,
    ):
        yield c
