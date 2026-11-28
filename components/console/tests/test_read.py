"""Reading a task: the task queue's ``GET /tasks/{id}``, read with the console's admin token."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from console_testing import QUEUE_URL, RECORD, TASK_ID, TOKEN, FakeQueue, client_for

from m3_console import Settings, create_app

OTHER_ID = "0b7d3c1e-5a2f-4c6d-8e9f-a1b2c3d4e5f6"


async def test_the_task_comes_from_the_task_queue_with_the_admin_token(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    response = await console.get(f"/api/tasks/{TASK_ID}")

    assert response.status_code == 200
    assert response.json() == RECORD
    assert len(fake_queue.received) == 1
    sent = fake_queue.received[0]
    assert sent.method == "GET"
    assert str(sent.url) == f"{QUEUE_URL}/tasks/{TASK_ID}"
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"


async def test_an_unknown_task_is_not_found(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    response = await console.get(f"/api/tasks/{OTHER_ID}")

    assert response.status_code == 404
    assert response.json() == {"detail": f"no task has the id {OTHER_ID}"}


@pytest.mark.parametrize(
    "task_id",
    [
        "claim",
        "1f0a77b2",
        TASK_ID.upper(),
        "{" + TASK_ID + "}",
        TASK_ID.replace("-", ""),
        TASK_ID + "x",
        TASK_ID + "%0a",
        TASK_ID + "%3Fwait=60",
        TASK_ID + "%23",
        "..%2Fresults%2Fclaim",
        "%2E%2E",
        TASK_ID + "%2Fclaim",
        TASK_ID + "%20",
    ],
)
async def test_an_id_that_is_not_a_uuid_never_reaches_the_task_queue(
    console: httpx.AsyncClient, fake_queue: FakeQueue, task_id: str
) -> None:
    """The id goes into the path of a call made with the admin token."""
    response = await console.get(f"/api/tasks/{task_id}")

    assert response.status_code == 404
    assert fake_queue.received == []


@pytest.mark.parametrize("path", ["/api/tasks/../config", "/api/tasks/" + TASK_ID + "/claim"])
async def test_a_path_past_the_id_reaches_no_read(
    console: httpx.AsyncClient, fake_queue: FakeQueue, path: str
) -> None:
    response = await console.get(path)

    assert fake_queue.received == []
    assert response.status_code in (200, 404, 405)
    assert response.json() != RECORD


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"origin": "https://evil.example"}, 403),
        ({"origin": "null"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"origin": "http://localhost", "sec-fetch-site": "same-origin"}, 200),
        ({"sec-fetch-site": "none"}, 200),
        ({}, 200),
    ],
)
async def test_a_read_from_another_site_is_refused(
    console: httpx.AsyncClient, fake_queue: FakeQueue, headers: dict[str, str], status: int
) -> None:
    response = await console.get(f"/api/tasks/{TASK_ID}", headers=headers)

    assert response.status_code == status
    assert len(fake_queue.received) == (1 if status == 200 else 0)


async def test_a_read_for_another_host_name_never_reaches_the_task_queue(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    response = await console.get(f"/api/tasks/{TASK_ID}", headers={"host": "evil.example:8081"})

    assert response.status_code == 400
    assert fake_queue.received == []


async def test_without_a_task_queue_a_read_answers_503() -> None:
    async for http in client_for(create_app(Settings(), ui=False)):
        response = await http.get(f"/api/tasks/{TASK_ID}")

        assert response.status_code == 503
        assert "M3_FACTORY_CONSOLE_QUEUE_URL" in response.json()["detail"]


@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_token_gives_502_and_a_log_line(
    console: httpx.AsyncClient,
    fake_queue: FakeQueue,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    fake_queue.answer = lambda _: httpx.Response(status, json={"detail": "no"})

    response = await console.get(f"/api/tasks/{TASK_ID}")

    assert response.status_code == 502
    assert response.json()["detail"] == "The task queue refused the console's token."
    assert "refused the console's token" in caplog.text


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        (lambda _: httpx.Response(500, text="boom"), "The task queue failed with 500."),
        (lambda _: httpx.Response(302, text=""), "The task queue failed with 302."),
        (
            lambda _: httpx.Response(200, text="not json"),
            "The task queue answered without the task.",
        ),
        (
            lambda _: httpx.Response(200, json={**RECORD, "state": "waiting"}),
            "The task queue answered without the task.",
        ),
        (
            lambda _: httpx.Response(
                200, json={**RECORD, "task": {**RECORD["task"], "id": OTHER_ID}}
            ),
            "The task queue answered without the task.",
        ),
    ],
    ids=["500", "redirect", "not json", "not a record", "another task"],
)
async def test_a_task_queue_that_fails_gives_502(
    console: httpx.AsyncClient,
    fake_queue: FakeQueue,
    answer: Callable[[httpx.Request], httpx.Response],
    detail: str,
) -> None:
    fake_queue.answer = answer

    response = await console.get(f"/api/tasks/{TASK_ID}")

    assert response.status_code == 502
    assert response.json()["detail"] == detail


async def test_an_unreachable_task_queue_gives_502_and_a_slow_one_504(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    fake_queue.answer = unreachable
    down = await console.get(f"/api/tasks/{TASK_ID}")
    fake_queue.answer = slow
    late = await console.get(f"/api/tasks/{TASK_ID}")

    assert down.status_code == 502
    assert down.json()["detail"] == "The task queue is not reachable."
    assert late.status_code == 504
    assert late.json()["detail"] == "The task queue did not answer in time."


async def test_numbers_come_back_with_their_value_and_their_type(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = (
        b'{"task": {"id": "' + TASK_ID.encode() + b'", "inputs": {"big": 9007199254740993,'
        b' "one": 1.0}, "deadline": "2100-01-01T00:00:00Z"}, "state": "finished",'
        b' "outcome": {"result": [123456789012345678901234567890, 2.50], "error": null}}'
    )
    fake_queue.answer = lambda _: httpx.Response(
        200, content=body, headers={"content-type": "application/json"}
    )

    response = await console.get(f"/api/tasks/{TASK_ID}")

    text = response.content.replace(b" ", b"")
    assert b'"big":9007199254740993' in text and b'"one":1.0' in text
    assert b'"result":[123456789012345678901234567890,2.5]' in text
