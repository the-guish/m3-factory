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
