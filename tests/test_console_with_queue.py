"""The console and the task queue together: the real console before the real server."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from console_testing import client_for
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, DEADLINE, WORKER_TOKEN

from m3_console import Settings, create_app


async def console_before(app: FastAPI, token: str) -> AsyncIterator[httpx.AsyncClient]:
    console = create_app(
        Settings(queue_url="http://task-queue", queue_token=token),
        ui=False,
        transport=httpx.ASGITransport(app=app),
    )
    async for c in client_for(console):
        yield c


@pytest.fixture
async def console(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async for c in console_before(app, ADMIN_TOKEN):
        yield c


async def test_a_task_from_the_console_reaches_a_worker_with_its_inputs(
    console: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"kind": "review", "pr": 812, "options": {"depth": "deep", "paths": ["src/"]}}

    submitted = await console.post("/api/tasks", json={"inputs": inputs, "deadline": DEADLINE})
    claimed = await worker.post("/tasks/claim")

    assert submitted.status_code == 201
    assert claimed.status_code == 200
    task = claimed.json()["task"]
    assert task["id"] == submitted.json()["id"]
    assert task["inputs"] == inputs


async def test_a_console_with_a_worker_s_token_is_refused(app: FastAPI) -> None:
    async for console in console_before(app, WORKER_TOKEN):
        response = await console.post("/api/tasks", json={"inputs": {}, "deadline": DEADLINE})

        assert response.status_code == 502
        assert response.json()["detail"] == "The task queue refused the console's token."


async def test_a_number_reaches_the_worker_with_its_value_and_its_type(
    console: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    big = 123456789012345678901234567890
    body = (
        '{"inputs": {"big": '
        + str(big)
        + ', "one": 1.0, "e": 1e2}, "deadline": "'
        + DEADLINE
        + '"}'
    ).encode()

    await console.post("/api/tasks", content=body, headers={"content-type": "application/json"})
    inputs = (await worker.post("/tasks/claim")).json()["task"]["inputs"]

    assert inputs["big"] == big and isinstance(inputs["big"], int)
    assert inputs["one"] == 1.0 and isinstance(inputs["one"], float)
    assert inputs["e"] == 100.0 and isinstance(inputs["e"], float)


async def test_the_console_reads_a_task_through_its_states_and_changes_nothing(
    console: httpx.AsyncClient, admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"kind": "check", "big": 123456789012345678901234567890, "one": 1.0}
    submitted = await console.post("/api/tasks", json={"inputs": inputs, "deadline": DEADLINE})
    task_id = submitted.json()["id"]
    task = {"id": task_id, "inputs": inputs, "deadline": DEADLINE}

    queued = await console.get(f"/api/tasks/{task_id}")
    assert queued.status_code == 200
    assert queued.json() == {"task": task, "state": "queued", "outcome": None}

    # The read took no lease.
    claimed = (await worker.post("/tasks/claim")).json()
    assert claimed["task"]["id"] == task_id
    assert (await console.get(f"/api/tasks/{task_id}")).json()["state"] == "leased"

    reported = await worker.post(
        f"/tasks/{task_id}/result",
        params={"lease": claimed["id"]},
        json={"result": {"Anthropic API": "ok"}},
    )
    assert reported.status_code == 204
    finished = (await console.get(f"/api/tasks/{task_id}")).json()
    assert finished == {
        "task": task,
        "state": "finished",
        "outcome": {"result": {"Anthropic API": "ok"}, "error": None},
    }

    # The read held nothing back: the result is the admin's to claim, and stays readable.
    assert (await admin.post("/results/claim")).json()["task_id"] == task_id
    assert (await admin.post(f"/results/{task_id}/ack")).status_code == 204
    delivered = (await console.get(f"/api/tasks/{task_id}")).json()
    assert delivered == {**finished, "state": "delivered"}


async def test_the_console_reads_an_unknown_task_as_not_found(console: httpx.AsyncClient) -> None:
    response = await console.get("/api/tasks/0b7d3c1e-5a2f-4c6d-8e9f-a1b2c3d4e5f6")

    assert response.status_code == 404
    assert response.json() == {"detail": "no task has the id 0b7d3c1e-5a2f-4c6d-8e9f-a1b2c3d4e5f6"}


async def test_a_console_with_a_worker_s_token_reads_nothing(app: FastAPI) -> None:
    async for console in console_before(app, WORKER_TOKEN):
        response = await console.get("/api/tasks/0b7d3c1e-5a2f-4c6d-8e9f-a1b2c3d4e5f6")

        assert response.status_code == 502
        assert response.json()["detail"] == "The task queue refused the console's token."
