"""My Queue: the pending tasks of the queues the console names, for people to complete in
neorc's UI."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from console_testing import NEORC_URL, TOKEN, FakeNeorc, client_for

from m3_console import Settings, create_app
from m3_console.app import QUEUE_TASKS


def _task(queue: str, task_id: str, created_at: str, status: str = "pending") -> dict[str, Any]:
    return {
        "task": {
            "id": task_id,
            "run_id": f"run-of-{task_id}",
            "queue": queue,
            "handler": "Read the multi review of the pull request, then acknowledge it.",
            "status": status,
            "attempts": 0,
            "created_at": created_at,
        },
        "flow": "review_with_report",
        "version": "1.0.0",
    }


PENDING = {
    "review-ack": [
        _task("review-ack", "t-2", "2026-11-29T11:00:00Z"),
        _task("review-ack", "t-1", "2026-11-20T09:00:00Z"),
    ],
    "approvals": [_task("approvals", "t-3", "2026-11-25T10:00:00Z")],
}


@pytest.fixture
def neorc(fake_neorc: FakeNeorc) -> FakeNeorc:
    """A manager that declares review-ack and approvals, each with its pending tasks."""

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        path = request.url.path
        if path == "/neorc/queues":
            names = ["review-ack", "approvals", "m3-code"]
            return httpx.Response(200, json={"queues": [{"name": n} for n in names]})
        queue = path.removeprefix("/neorc/queues/").removesuffix("/tasks/recent")
        return httpx.Response(200, json={"tasks": PENDING.get(queue, [])})

    fake_neorc.answer = answer
    return fake_neorc


@asynccontextmanager
async def _console(fake: FakeNeorc, *queues: str) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        neorc_url=NEORC_URL,
        neorc_token=TOKEN,
        neorc_ui_url="https://neorc.example",
        my_queues=queues,
    )
    app = create_app(settings, ui=False, transport=httpx.MockTransport(fake.handle))
    async for client in client_for(app):
        yield client


async def test_the_pending_tasks_of_its_queues_wait_oldest_first(
    neorc: FakeNeorc,
) -> None:
    async with _console(neorc, "review-ack", "approvals") as console:
        response = await console.get("/api/my-queue")

    assert response.status_code == 200, response.text
    listed = response.json()
    assert listed["queues"] == [
        {"name": "review-ack", "declared": True},
        {"name": "approvals", "declared": True},
    ]
    assert [task["id"] for task in listed["tasks"]] == ["t-1", "t-3", "t-2"]
    first = listed["tasks"][0]
    assert first["queue"] == "review-ack"
    assert first["flow"] == "review_with_report"
    assert first["handler"] == "Read the multi review of the pull request, then acknowledge it."
    assert first["run_url"] == "https://neorc.example/ui/#/runs/run-of-t-1"
    assert first["task_url"] == "https://neorc.example/ui/#/queues/review-ack?window=1y&task=t-1"
    # neorc's list of a queue's tasks, kept to the pending ones, however old.
    reads = [r for r in neorc.received if r.url.path.endswith("/tasks/recent")]
    assert {r.url.path for r in reads} == {
        "/neorc/queues/review-ack/tasks/recent",
        "/neorc/queues/approvals/tasks/recent",
    }
    assert dict(reads[0].url.params) == {
        "status": "pending",
        "since": "1970-01-01T00:00:00+00:00",
        "limit": str(QUEUE_TASKS),
    }


async def test_a_task_that_is_no_longer_pending_stays_out(neorc: FakeNeorc) -> None:
    PENDING["later"] = [_task("later", "t-9", "2026-11-29T11:00:00Z", status="succeeded")]
    try:
        async with _console(neorc, "later") as console:
            listed = (await console.get("/api/my-queue")).json()
    finally:
        del PENDING["later"]

    assert listed["tasks"] == []


async def test_a_queue_the_manager_does_not_hold_says_so(neorc: FakeNeorc) -> None:
    async with _console(neorc, "review-ack", "typo-queue") as console:
        listed = (await console.get("/api/my-queue")).json()

    assert listed["queues"][1] == {"name": "typo-queue", "declared": False}
    assert [task["id"] for task in listed["tasks"]] == ["t-1", "t-2"]


async def test_without_queues_my_queue_is_empty_and_asks_neorc_nothing(
    neorc: FakeNeorc,
) -> None:
    async with _console(neorc) as console:
        response = await console.get("/api/my-queue")

    assert response.json() == {"queues": [], "tasks": []}
    assert neorc.received == []


async def test_a_manager_that_refuses_the_console_s_token_is_a_502(fake_neorc: FakeNeorc) -> None:
    fake_neorc.answer = lambda _: httpx.Response(403, json={"detail": "needs neorc/queues:read"})
    async with _console(fake_neorc, "review-ack") as console:
        response = await console.get("/api/my-queue")

    assert response.status_code == 502
    assert "neorc/queues:read" in response.json()["detail"]
