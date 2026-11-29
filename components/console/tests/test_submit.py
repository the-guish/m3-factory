"""Submit task: inputs of any shape and a deadline, published with the console's admin token."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from console_testing import DEADLINE, QUEUE_URL, TASK_ID, TOKEN, FakeQueue, client_for, new_task

from m3_console import Settings, create_app
from m3_console.app import MAX_DEPTH, MAX_TASK_BYTES


async def test_the_task_reaches_the_task_queue_with_the_admin_token(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    inputs = {"kind": "anything", "nested": {"list": [1, 2, 3], "none": None}, "ünïcode": "✓"}

    response = await console.post("/api/tasks", json={"inputs": inputs, "deadline": DEADLINE})

    assert response.status_code == 201
    assert response.json() == {"id": TASK_ID}
    assert len(fake_queue.received) == 1
    sent = fake_queue.received[0]
    assert str(sent.url) == f"{QUEUE_URL}/tasks"
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert fake_queue.body() == {"inputs": inputs, "deadline": DEADLINE}


async def test_a_deadline_in_another_zone_reaches_the_task_queue_in_utc(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    await console.post("/api/tasks", json={"inputs": {}, "deadline": "2100-01-01T02:00:00+02:00"})

    assert fake_queue.body()["deadline"] == "2100-01-01T00:00:00Z"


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
    console: httpx.AsyncClient, fake_queue: FakeQueue, body: bytes, detail: str
) -> None:
    response = await console.post(
        "/api/tasks", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == detail
    assert fake_queue.received == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"deadline": DEADLINE}, "inputs"),
        ({"inputs": [1, 2], "deadline": DEADLINE}, "inputs"),
        ({"inputs": {}}, "deadline"),
        ({"inputs": {}, "deadline": "2100-01-01T00:00:00"}, "deadline"),
        ({"inputs": {}, "deadline": "tomorrow"}, "deadline"),
        ({**new_task(), "id": "mine"}, "id"),
        ({**new_task(), "priority": 1}, "priority"),
    ],
    ids=[
        "no inputs",
        "inputs not an object",
        "no deadline",
        "deadline without a zone",
        "deadline not a time",
        "an id of its own",
        "an unknown field",
    ],
)
async def test_a_task_that_is_not_one_names_its_field(
    console: httpx.AsyncClient, fake_queue: FakeQueue, body: dict[str, object], field: str
) -> None:
    response = await console.post("/api/tasks", json=body)

    assert response.status_code == 422
    assert field in {e["loc"][0] for e in response.json()["detail"]}
    assert fake_queue.received == []


async def test_inputs_that_strict_json_cannot_carry_are_refused(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = b'{"inputs": {"x": NaN}, "deadline": "2100-01-01T00:00:00Z"}'

    response = await console.post(
        "/api/tasks", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert "not finite" in response.text
    assert fake_queue.received == []


async def test_a_task_over_one_mib_is_refused(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    response = await console.post("/api/tasks", json=new_task(blob="x" * MAX_TASK_BYTES))

    assert response.status_code == 413
    assert fake_queue.received == []


async def test_without_a_task_queue_submit_answers_503() -> None:
    async for http in client_for(create_app(Settings(), ui=False)):
        config = await http.get("/api/config")
        response = await http.post("/api/tasks", json=new_task(a=1))

        assert config.json() == {"queue_configured": False}
        assert response.status_code == 503
        assert "M3_FACTORY_CONSOLE_QUEUE_URL" in response.json()["detail"]


async def test_the_config_says_a_task_queue_is_there(console: httpx.AsyncClient) -> None:
    assert (await console.get("/api/config")).json() == {"queue_configured": True}


async def test_a_refused_token_is_the_console_s_fault_not_the_person_s(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    fake_queue.answer = lambda _: httpx.Response(403, json={"detail": "wrong role"})

    response = await console.post("/api/tasks", json=new_task(a=1))

    assert response.status_code == 502
    assert response.json()["detail"] == "The task queue refused the console's token."


async def test_a_task_the_task_queue_refuses_comes_back_with_its_detail(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    detail = [{"loc": ["body", "inputs"], "msg": "too large"}]
    fake_queue.answer = lambda _: httpx.Response(422, json={"detail": detail})

    response = await console.post("/api/tasks", json=new_task(a=1))

    assert response.status_code == 422
    assert response.json()["detail"] == detail


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        (lambda _: httpx.Response(500, text="boom"), "The task queue failed with 500."),
        (
            lambda _: httpx.Response(201, json={"no": "id"}),
            "The task queue answered without a task id.",
        ),
        (
            lambda _: httpx.Response(201, text="not json"),
            "The task queue answered without a task id.",
        ),
    ],
)
async def test_a_task_queue_that_fails_gives_502(
    console: httpx.AsyncClient,
    fake_queue: FakeQueue,
    answer: Callable[[httpx.Request], httpx.Response],
    detail: str,
) -> None:
    fake_queue.answer = answer

    response = await console.post("/api/tasks", json=new_task(a=1))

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
    down = await console.post("/api/tasks", json=new_task(a=1))
    fake_queue.answer = slow
    late = await console.post("/api/tasks", json=new_task(a=1))

    assert down.status_code == 502
    assert down.json()["detail"] == "The task queue is not reachable."
    assert late.status_code == 504
    assert late.json()["detail"] == "The task queue did not answer in time."


async def test_numbers_reach_the_task_queue_as_they_were_sent(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = (
        b'{"inputs": {"big": 9007199254740993, "float": 1.0, "neg": -0.5e-3},'
        b' "deadline": "2100-01-01T00:00:00Z"}'
    )

    response = await console.post(
        "/api/tasks", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 201
    sent = fake_queue.received[0].content
    assert b"9007199254740993" in sent
    assert b'"float":1.0' in sent.replace(b" ", b"")
    assert fake_queue.body()["inputs"]["neg"] == -0.0005


async def test_a_number_out_of_range_is_refused_not_rounded(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = b'{"inputs": {"huge": 1e400}, "deadline": "2100-01-01T00:00:00Z"}'

    response = await console.post(
        "/api/tasks", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert fake_queue.received == []


def _post_raw(inputs: str) -> bytes:
    return ('{"inputs": ' + inputs + ', "deadline": "2100-01-01T00:00:00Z"}').encode()


async def test_a_decimal_keeps_its_value_not_its_spelling(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    """A decimal is a binary double on the way, in the console as in the task queue."""
    body = _post_raw('{"e": 1e2, "trailing": 1.10, "long": 0.1000000000000000055511151231257827}')

    await console.post("/api/tasks", content=body, headers={"content-type": "application/json"})

    sent = fake_queue.received[0].content.replace(b" ", b"")
    assert b'"e":100.0' in sent and b'"trailing":1.1' in sent and b'"long":0.1' in sent


async def test_an_integer_past_python_s_limit_is_refused_not_a_crash(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    response = await console.post(
        "/api/tasks",
        content=_post_raw('{"n": ' + "9" * 4301 + "}"),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "An integer has more than 4300 digits."
    assert fake_queue.received == []


@pytest.mark.parametrize("depth", [MAX_DEPTH, 300, 100_000])
async def test_json_nested_too_deep_is_refused_not_a_crash(
    console: httpx.AsyncClient, fake_queue: FakeQueue, depth: int
) -> None:
    # The task's object and its inputs take two levels.
    nested = "[" * (depth - 1) + "]" * (depth - 1)

    response = await console.post(
        "/api/tasks",
        content=_post_raw('{"x": ' + nested + "}"),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == f"A task nests at most {MAX_DEPTH} levels deep."
    assert fake_queue.received == []


async def test_json_at_the_deepest_level_and_brackets_in_strings_pass(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    nested = "[" * (MAX_DEPTH - 2) + "]" * (MAX_DEPTH - 2)
    brackets = '"' + "[{" * 500 + '\\"' + '"'

    response = await console.post(
        "/api/tasks",
        content=_post_raw('{"x": ' + nested + ', "s": ' + brackets + "}"),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 201, response.text
