"""A task through the task queue's endpoints: published, leased, finished, delivered."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, DEADLINE, WORKER_TOKEN, Clock, client, make_app, publish

from m3_task_queue.inprocess import Bell
from m3_task_queue.queue import TaskQueue, _long_poll


async def claim(worker: httpx.AsyncClient) -> str | None:
    """The id of the next task, leased, or ``None`` when no task is queued."""
    response = await worker.post("/tasks/claim")
    if response.status_code == 204:
        return None
    assert response.status_code == 200, response.text
    task_id: str = response.json()["task"]["id"]
    return task_id


async def test_a_task_goes_from_the_admin_to_a_worker_and_back(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"kind": "review", "pull_request": 7, "notes": ["a", None, {"deep": 1.5}]}
    published = await admin.post("/tasks", json={"inputs": inputs, "deadline": DEADLINE})
    assert published.status_code == 201
    task_id = published.json()["id"]

    claimed = await worker.post("/tasks/claim")
    assert claimed.status_code == 200
    assert claimed.json() == {
        "task": {"id": task_id, "inputs": inputs, "deadline": DEADLINE},
        "expires_at": "2026-01-01T00:01:00Z",
    }

    reported = await worker.post(f"/tasks/{task_id}/result", json={"result": {"verdict": "ok"}})
    assert reported.status_code == 204

    result = await admin.post("/results/claim")
    assert result.status_code == 200
    assert result.json() == {
        "task_id": task_id,
        "outcome": {"result": {"verdict": "ok"}, "error": None},
    }
    # A result is handed over once.
    assert (await admin.post("/results/claim")).status_code == 204


async def test_an_error_is_a_result_too(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    task_id = await publish(admin)
    await worker.post("/tasks/claim")
    await worker.post(f"/tasks/{task_id}/result", json={"error": "RuntimeError: no sandbox"})
    assert (await admin.post("/results/claim")).json()["outcome"] == {
        "result": None,
        "error": "RuntimeError: no sandbox",
    }


async def test_tasks_are_leased_in_the_order_of_publication(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    first, second = await publish(admin, n=1), await publish(admin, n=2)
    assert [await claim(worker), await claim(worker), await claim(worker)] == [first, second, None]


async def test_the_server_makes_the_id(admin: httpx.AsyncClient) -> None:
    response = await admin.post("/tasks", json={"id": "mine", "inputs": {}, "deadline": DEADLINE})
    assert response.status_code == 422
    assert response.json() == {"detail": "the task queue makes a task's id"}


@pytest.mark.parametrize(
    "task",
    [
        {"inputs": {}},
        {"deadline": DEADLINE},
        {"inputs": {}, "deadline": "2026-01-01T01:00:00"},
        {"inputs": ["a", "list"], "deadline": DEADLINE},
        {"inputs": {}, "deadline": DEADLINE, "repository": "the-guish/m3-factory"},
    ],
)
async def test_a_task_needs_inputs_and_a_deadline_with_a_zone(
    admin: httpx.AsyncClient, task: dict[str, object]
) -> None:
    assert (await admin.post("/tasks", json=task)).status_code == 422


@pytest.mark.parametrize("value", ["NaN", "[1e999]", '"a\\ud800b"'])
async def test_what_json_cannot_carry_is_refused_at_the_door(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, value: str
) -> None:
    json = {"content-type": "application/json"}
    task = f'{{"inputs": {{"x": {value}}}, "deadline": "{DEADLINE}"}}'
    refused = await admin.post("/tasks", content=task, headers=json)
    assert refused.status_code == 422
    # The answer says where and why, without the value.
    assert refused.json()["detail"][0]["loc"] == ["body", "inputs"]
    assert set(refused.json()["detail"][0]) == {"loc", "msg", "type"}

    task_id = await publish(admin)
    result = f'{{"result": {value}}}'
    refused = await worker.post(f"/tasks/{task_id}/result", content=result, headers=json)
    assert refused.status_code == 422
    assert await claim(worker) == task_id


async def test_a_nul_character_and_a_big_number_pass_through(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"text": "a\u0000b", "big": 123456789012345678901234567890, "float": 1.0}
    task_id = await publish(admin, **inputs)
    assert (await worker.post("/tasks/claim")).json()["task"]["inputs"] == inputs
    await worker.post(f"/tasks/{task_id}/result", json={"error": "a\u0000b"})
    assert (await admin.post("/results/claim")).json()["outcome"]["error"] == "a\u0000b"


# The claim by id.


async def test_a_task_is_leased_by_its_id(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    task_id = await publish(admin, n=1)
    claimed = await worker.post(f"/tasks/{task_id}/claim")
    assert claimed.status_code == 200
    assert claimed.json()["task"] == {"id": task_id, "inputs": {"n": 1}, "deadline": DEADLINE}

    # Another worker holds it.
    again = await worker.post(f"/tasks/{task_id}/claim")
    assert again.status_code == 409
    assert again.json() == {"detail": f"task {task_id} is leased"}
    assert await claim(worker) is None

    # It has ended.
    await worker.post(f"/tasks/{task_id}/result", json={"result": 1})
    ended = await worker.post(f"/tasks/{task_id}/claim")
    assert ended.status_code == 409
    assert ended.json() == {"detail": f"task {task_id} is finished"}


@pytest.mark.parametrize("step", ["claim", "heartbeat", "result"])
async def test_an_unknown_id_is_not_found(worker: httpx.AsyncClient, step: str) -> None:
    response = await worker.post(f"/tasks/no-such-task/{step}", json={})
    assert response.status_code == 404
    assert response.json() == {"detail": "no task has the id no-such-task"}


# Leases.


async def test_a_heartbeat_extends_the_lease(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    await worker.post("/tasks/claim")

    clock.advance(40)
    beat = await worker.post(f"/tasks/{task_id}/heartbeat")
    assert beat.status_code == 200
    assert beat.json()["expires_at"] == "2026-01-01T00:01:40Z"

    # Past the first lease's end, and inside the extended one.
    clock.advance(40)
    await queue.sweep()
    assert await claim(worker) is None


async def test_a_lapsed_lease_returns_the_task_to_the_queue(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    first, second = await publish(admin, n=1), await publish(admin, n=2)
    assert await claim(worker) == first

    clock.advance(59)
    await queue.sweep()
    assert (await worker.post(f"/tasks/{first}/claim")).status_code == 409

    clock.advance(1)
    await queue.sweep()
    # The task queued again keeps its place, ahead of the second.
    assert [await claim(worker), await claim(worker)] == [first, second]


async def test_a_heartbeat_needs_a_lease(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    queued = await worker.post(f"/tasks/{task_id}/heartbeat")
    assert queued.status_code == 409
    assert queued.json() == {"detail": f"task {task_id} is queued"}

    await worker.post("/tasks/claim")
    clock.advance(60)
    await queue.sweep()
    assert (await worker.post(f"/tasks/{task_id}/heartbeat")).status_code == 409


# Results.


async def test_the_first_result_wins(admin: httpx.AsyncClient, worker: httpx.AsyncClient) -> None:
    task_id = await publish(admin)
    await worker.post("/tasks/claim")
    assert (await worker.post(f"/tasks/{task_id}/result", json={"result": 1})).status_code == 204

    later = await worker.post(f"/tasks/{task_id}/result", json={"result": 2})
    assert later.status_code == 409
    assert later.json() == {"detail": f"task {task_id} is finished"}
    assert (await worker.post(f"/tasks/{task_id}/heartbeat")).status_code == 409

    assert (await admin.post("/results/claim")).json()["outcome"]["result"] == 1
    delivered = await worker.post(f"/tasks/{task_id}/result", json={"result": 3})
    assert delivered.json() == {"detail": f"task {task_id} is delivered"}


async def test_a_worker_whose_lease_lapsed_still_reports_first(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    await worker.post("/tasks/claim")
    clock.advance(60)
    await queue.sweep()

    assert (await worker.post(f"/tasks/{task_id}/result", json={"result": 1})).status_code == 204
    # The task has ended: it is not handed out again.
    assert await claim(worker) is None


# Deadlines.


async def test_a_task_past_its_deadline_finishes_with_the_error_deadline(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    queued, leased = await publish(admin, n=1), await publish(admin, n=2)
    assert await claim(worker) == queued
    queued, leased = leased, queued

    clock.advance(3600)
    # The deadline counts before the sweep sees it: no claim hands the task out.
    assert await claim(worker) is None
    by_id = await worker.post(f"/tasks/{queued}/claim")
    assert by_id.status_code == 409
    assert by_id.json() == {"detail": f"task {queued} is past its deadline"}
    assert (await worker.post(f"/tasks/{leased}/heartbeat")).status_code == 409

    await queue.sweep()
    results = [(await admin.post("/results/claim")).json() for _ in range(2)]
    assert sorted(result["task_id"] for result in results) == sorted([queued, leased])
    assert [result["outcome"] for result in results] == [{"result": None, "error": "deadline"}] * 2

    late = await worker.post(f"/tasks/{leased}/result", json={"result": 1})
    assert late.status_code == 409


# Long polls.


async def test_a_claim_waits_for_a_task(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    waiting = asyncio.create_task(worker.post("/tasks/claim", params={"wait": 30}))
    await asyncio.sleep(0.1)
    assert not waiting.done()

    task_id = await publish(admin)
    # The publication wakes the poll: no look at the store every second is needed.
    claimed = await asyncio.wait_for(waiting, 0.5)
    assert claimed.json()["task"]["id"] == task_id


async def test_a_claim_ends_empty_when_its_wait_ends(worker: httpx.AsyncClient) -> None:
    loop = asyncio.get_running_loop()
    start = loop.time()
    response = await worker.post("/tasks/claim", params={"wait": 0.3})
    assert response.status_code == 204
    assert 0.3 <= loop.time() - start < 1


async def test_a_lapsed_lease_wakes_a_waiting_claim(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    assert await claim(worker) == task_id
    waiting = asyncio.create_task(worker.post("/tasks/claim", params={"wait": 30}))
    await asyncio.sleep(0.1)

    clock.advance(60)
    await queue.sweep()
    claimed = await asyncio.wait_for(waiting, 0.5)
    assert claimed.json()["task"]["id"] == task_id


async def test_a_result_claim_waits_for_a_finished_task(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    task_id = await publish(admin)
    await worker.post("/tasks/claim")
    waiting = asyncio.create_task(admin.post("/results/claim", params={"wait": 30}))
    await asyncio.sleep(0.1)
    assert not waiting.done()

    await worker.post(f"/tasks/{task_id}/result", json={"result": "done"})
    result = await asyncio.wait_for(waiting, 0.5)
    assert result.json()["task_id"] == task_id


async def test_a_passed_deadline_wakes_a_waiting_result_claim(
    admin: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    waiting = asyncio.create_task(admin.post("/results/claim", params={"wait": 30}))
    await asyncio.sleep(0.1)

    clock.advance(3600)
    await queue.sweep()
    result = await asyncio.wait_for(waiting, 0.5)
    assert result.json() == {"task_id": task_id, "outcome": {"result": None, "error": "deadline"}}


async def test_a_claim_whose_client_left_leases_nothing(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, queue: TaskQueue
) -> None:
    async def gone() -> bool:
        return False

    waiting = asyncio.create_task(queue.claim_next(30, gone))
    await asyncio.sleep(0.1)
    task_id = await publish(admin)
    assert await asyncio.wait_for(waiting, 0.5) is None
    assert await claim(worker) == task_id


async def test_a_ring_while_the_poll_looks_at_the_store_is_heard() -> None:
    bell = Bell()
    looks = 0

    async def look() -> str | None:
        nonlocal looks
        looks += 1
        if looks == 1:
            # A task is published while the store answers that none is queued.
            bell.ring()
            return None
        return "found"

    async def connected() -> bool:
        return True

    assert await asyncio.wait_for(_long_poll(look, bell, 30, connected), 0.5) == "found"
    assert looks == 2


@pytest.mark.parametrize("wait", ["-1", "61", "soon"])
async def test_a_wait_is_between_zero_and_sixty_seconds(
    worker: httpx.AsyncClient, wait: str
) -> None:
    assert (await worker.post("/tasks/claim", params={"wait": wait})).status_code == 422


# The server's own sweep, and its database.


async def test_the_server_sweeps_on_its_own(database: str, clock: Clock) -> None:
    app = make_app(database, clock, sweep_seconds=0.02)
    async with (
        app.router.lifespan_context(app),
        client(app, ADMIN_TOKEN) as admin,
        client(app, WORKER_TOKEN) as worker,
    ):
        task_id = await publish(admin)
        assert await claim(worker) == task_id
        clock.advance(60)
        claimed = await worker.post("/tasks/claim", params={"wait": 5})
        assert claimed.json()["task"]["id"] == task_id


async def test_the_tasks_outlive_the_server(database: str, clock: Clock) -> None:
    async def serve() -> FastAPI:
        return make_app(database, clock)

    app = await serve()
    async with app.router.lifespan_context(app), client(app, ADMIN_TOKEN) as admin:
        queued = await publish(admin, n=1)
        finished = await publish(admin, n=2)
        async with client(app, WORKER_TOKEN) as worker:
            await worker.post(f"/tasks/{finished}/claim")
            await worker.post(f"/tasks/{finished}/result", json={"result": "kept"})

    app = await serve()
    async with (
        app.router.lifespan_context(app),
        client(app, ADMIN_TOKEN) as admin,
        client(app, WORKER_TOKEN) as worker,
    ):
        assert await claim(worker) == queued
        assert (await admin.post("/results/claim")).json() == {
            "task_id": finished,
            "outcome": {"result": "kept", "error": None},
        }


async def test_two_servers_on_one_database_lease_each_task_once(
    database: str, clock: Clock
) -> None:
    one, two = make_app(database, clock), make_app(database, clock)
    async with (
        one.router.lifespan_context(one),
        two.router.lifespan_context(two),
        client(one, ADMIN_TOKEN) as admin,
        client(one, WORKER_TOKEN) as worker_one,
        client(two, WORKER_TOKEN) as worker_two,
    ):
        published = [await publish(admin, n=n) for n in range(20)]
        claims = await asyncio.gather(
            *(claim(worker) for _ in range(15) for worker in (worker_one, worker_two))
        )
        leased = [task_id for task_id in claims if task_id is not None]
        assert sorted(leased) == sorted(published)
