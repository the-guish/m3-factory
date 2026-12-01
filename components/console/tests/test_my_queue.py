"""My Queue: the pending tasks of the queues the console names, for people to complete, on a
pack's screen or in neorc's UI; and the console's completion of such a task."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from console_testing import NEORC_URL, TOKEN, FakeNeorc, client_for

from m3_console import Settings, create_app
from m3_console.app import QUEUE_TASKS
from m3_console.extensions import Extensions


def _task(
    queue: str,
    task_id: str,
    created_at: str,
    status: str = "pending",
    fixed_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "task": {
            "id": task_id,
            "run_id": f"run-of-{task_id}",
            "queue": queue,
            "handler": "Read the multi review of the pull request, then acknowledge it.",
            "status": status,
            "attempts": 0,
            "created_at": created_at,
            "params": {"review": {"$ref": "flows.review"}},
            "fixed_params": fixed_params or {},
        },
        "flow": "review_with_report",
        "version": "1.0.0",
    }


PENDING = {
    "review-ack": [
        _task(
            "review-ack", "t-2", "2026-11-29T11:00:00Z", fixed_params={"m3_screen": "x/acme/ack"}
        ),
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
        known = {t["task"]["id"]: t["task"] for page in PENDING.values() for t in page}
        known["t-done"] = _task("review-ack", "t-done", "2026-11-20T09:00:00Z", "succeeded")["task"]
        known["t-code"] = _task("m3-code", "t-code", "2026-11-20T09:00:00Z")["task"]
        if path.endswith("/inputs"):
            task = known.get(path.split("/")[3])
            if task is None:
                return httpx.Response(404, json={"detail": "no such task"})
            return httpx.Response(200, json={"task": task, "inputs": {"review": {}}})
        if path.endswith("/complete"):
            return httpx.Response(204)
        queue = path.removeprefix("/neorc/queues/").removesuffix("/tasks/recent")
        return httpx.Response(200, json={"tasks": PENDING.get(queue, [])})

    fake_neorc.answer = answer
    return fake_neorc


@asynccontextmanager
async def _console(
    fake: FakeNeorc, *queues: str, extensions: Extensions | None = None
) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        neorc_url=NEORC_URL,
        neorc_token=TOKEN,
        neorc_ui_url="https://neorc.example",
        my_queues=queues,
        extensions=extensions or Extensions(),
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


def _pack_with_a_task_screen(root: Path) -> Extensions:
    """The compiled ui/ of a pack acme, with a screen ack off the menu."""
    folder = root / "acme"
    folder.mkdir()
    screen = {"id": "ack", "title": "Acknowledge", "module": "ack.js", "menu": False}
    (folder / "manifest.json").write_text(json.dumps({"screens": [screen]}))
    (folder / "ack.js").write_text("export function mount(root, host) {}\n")
    return Extensions.from_directory(root)


async def test_a_task_that_names_a_listed_screen_opens_on_it(
    neorc: FakeNeorc, tmp_path: Path
) -> None:
    extensions = _pack_with_a_task_screen(tmp_path)
    async with _console(neorc, "review-ack", extensions=extensions) as console:
        listed = (await console.get("/api/my-queue")).json()

    by_id = {task["id"]: task for task in listed["tasks"]}
    assert by_id["t-2"]["screen_url"] == "#/x/acme/ack?task=t-2"
    # Without m3_screen, neorc's queue page alone.
    assert by_id["t-1"]["screen_url"] is None
    assert by_id["t-1"]["task_url"].startswith("https://neorc.example/ui/#/queues/review-ack")


async def test_a_screen_the_console_does_not_list_is_no_link(neorc: FakeNeorc) -> None:
    async with _console(neorc, "review-ack") as console:
        listed = (await console.get("/api/my-queue")).json()

    assert [task["screen_url"] for task in listed["tasks"]] == [None, None]


async def test_the_console_completes_a_task_of_my_queue_for_the_person(
    neorc: FakeNeorc,
) -> None:
    result = {"status": "acknowledged", "completed_by": {"name": "Ada", "email": "ada@x"}}
    async with _console(neorc, "review-ack") as console:
        response = await console.post("/api/tasks/t-2/complete", json={"result": result})

    assert response.status_code == 200, response.text
    assert response.json() == {"id": "t-2", "status": "completed"}
    sent = neorc.received[-1]
    assert (sent.method, sent.url.path) == ("POST", "/neorc/tasks/t-2/complete")
    assert json.loads(sent.content) == {"result": result}
    # Nobody signs in here: the console's caller completes it, for no person.
    assert "oneberth-user" not in sent.headers


@pytest.mark.parametrize(
    ("task_id", "status", "says"),
    [
        ("t-code", 404, "no such task on a queue of My Queue"),
        ("t-none", 404, "no such task on a queue of My Queue"),
        ("t-done", 409, "no longer pending"),
    ],
)
async def test_the_console_completes_no_other_task(
    neorc: FakeNeorc, task_id: str, status: int, says: str
) -> None:
    async with _console(neorc, "review-ack") as console:
        response = await console.post(f"/api/tasks/{task_id}/complete", json={"result": {}})

    assert response.status_code == status
    assert says in response.json()["detail"]
    assert not any(r.url.path.endswith("/complete") for r in neorc.received)


async def test_a_result_neorc_refuses_is_a_422(fake_neorc: FakeNeorc) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/inputs"):
            task = _task("review-ack", "t-2", "2026-11-29T11:00:00Z")["task"]
            return httpx.Response(200, json={"task": task, "inputs": {}})
        return httpx.Response(422, json={"detail": "acknowledge: no field 'status'"})

    fake_neorc.answer = answer
    async with _console(fake_neorc, "review-ack") as console:
        response = await console.post("/api/tasks/t-2/complete", json={"result": {}})

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "neorc's manager refused the result: acknowledge: no field 'status'"
    )


async def test_a_body_without_a_result_alone_is_refused(neorc: FakeNeorc) -> None:
    async with _console(neorc, "review-ack") as console:
        response = await console.post("/api/tasks/t-2/complete", json={"status": "x"})

    assert response.status_code == 422
    assert neorc.received == []
