"""Submit task: any JSON object, sent to the task queue with the console's admin token."""

from __future__ import annotations

import httpx
import pytest

from m3_console import Settings, create_app
from m3_console.app import MAX_TASK_BYTES

from conftest import QUEUE_URL, TOKEN, FakeQueue, client_for


async def test_the_task_reaches_the_task_queue_as_it_is(
    console: httpx.AsyncClient, queue: FakeQueue
) -> None:
    task = {"kind": "anything", "nested": {"list": [1, 2, 3], "none": None}, "ünïcode": "✓"}

    response = await console.post("/api/tasks", json=task)

    assert response.status_code == 201
    assert response.json() == {"id": "6f1c2e2a-0d5e-4b8e-9a51-2c1d3f4e5a6b"}
    assert len(queue.received) == 1
    sent = queue.received[0]
    assert str(sent.url) == f"{QUEUE_URL}/tasks"
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert queue.body() == task


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (b"[1, 2]", "A task is a JSON object."),
        (b'"text"', "A task is a JSON object."),
        (b"null", "A task is a JSON object."),
        (b"{not json", "The body is not valid JSON."),
        (b"", "The body is not valid JSON."),
    ],
)
async def test_the_console_takes_json_objects_alone(
    console: httpx.AsyncClient, queue: FakeQueue, body: bytes, detail: str
) -> None:
    response = await console.post(
        "/api/tasks", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == detail
    assert queue.received == []


async def test_a_task_over_one_mib_is_refused(console: httpx.AsyncClient, queue: FakeQueue) -> None:
    big = {"blob": "x" * MAX_TASK_BYTES}

    response = await console.post("/api/tasks", json=big)

    assert response.status_code == 413
    assert queue.received == []


async def test_without_a_task_queue_submit_answers_503() -> None:
    async for http in client_for(create_app(Settings(), ui=False)):
        config = await http.get("/api/config")
        response = await http.post("/api/tasks", json={"a": 1})

        assert config.json() == {"queue_configured": False}
        assert response.status_code == 503
        assert "M3_QUEUE_URL" in response.json()["detail"]


async def test_the_config_says_a_task_queue_is_there(console: httpx.AsyncClient) -> None:
    assert (await console.get("/api/config")).json() == {"queue_configured": True}


async def test_a_refused_token_is_the_console_s_fault_not_the_person_s(
    console: httpx.AsyncClient, queue: FakeQueue
) -> None:
    queue.answer = lambda _: httpx.Response(403, json={"detail": "wrong role"})

    response = await console.post("/api/tasks", json={"a": 1})

    assert response.status_code == 502
    assert response.json()["detail"] == "The task queue refused the console's token."


async def test_a_task_the_task_queue_refuses_comes_back_with_its_detail(
    console: httpx.AsyncClient, queue: FakeQueue
) -> None:
    queue.answer = lambda _: httpx.Response(
        422, json={"detail": [{"loc": ["body", "repository"], "msg": "required"}]}
    )

    response = await console.post("/api/tasks", json={"a": 1})

    assert response.status_code == 422
    assert response.json()["detail"] == [{"loc": ["body", "repository"], "msg": "required"}]


@pytest.mark.parametrize(
    ("answer", "status", "detail"),
    [
        (lambda _: httpx.Response(500, text="boom"), 502, "The task queue failed with 500."),
        (
            lambda _: httpx.Response(200, json={"no": "id"}),
            502,
            "The task queue answered without a task id.",
        ),
        (
            lambda _: httpx.Response(200, text="not json"),
            502,
            "The task queue answered without a task id.",
        ),
    ],
)
async def test_a_task_queue_that_fails_gives_502(
    console: httpx.AsyncClient, queue: FakeQueue, answer: object, status: int, detail: str
) -> None:
    queue.answer = answer  # type: ignore[assignment]

    response = await console.post("/api/tasks", json={"a": 1})

    assert response.status_code == status
    assert response.json()["detail"] == detail


async def test_an_unreachable_task_queue_gives_502_and_a_slow_one_504(
    console: httpx.AsyncClient, queue: FakeQueue
) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    queue.answer = unreachable
    down = await console.post("/api/tasks", json={"a": 1})
    queue.answer = slow
    late = await console.post("/api/tasks", json={"a": 1})

    assert down.status_code == 502 and down.json()["detail"] == "The task queue is not reachable."
    assert (
        late.status_code == 504
        and late.json()["detail"] == "The task queue did not answer in time."
    )
