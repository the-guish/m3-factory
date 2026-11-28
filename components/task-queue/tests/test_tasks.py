"""A task through the task queue's endpoints: published, leased, finished, delivered."""

from __future__ import annotations

import asyncio
from typing import Any, NamedTuple

import httpx
import pytest
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, DEADLINE, WORKER_TOKEN, Clock, client, make_app, publish

from m3_task_queue.inprocess import Bell, InProcessDelivery
from m3_task_queue.queue import TaskQueue, _long_poll


class Held(NamedTuple):
    """A lease in a worker's hands."""

    task: str
    lease: str


async def claim(worker: httpx.AsyncClient) -> Held | None:
    """The next task, leased, or ``None`` when no task is queued."""
    response = await worker.post("/tasks/claim")
    if response.status_code == 204:
        return None
    assert response.status_code == 200, response.text
    return Held(response.json()["task"]["id"], response.json()["id"])


async def take(worker: httpx.AsyncClient) -> Held:
    held = await claim(worker)
    assert held is not None
    return held


async def beat(worker: httpx.AsyncClient, held: Held) -> httpx.Response:
    return await worker.post(f"/tasks/{held.task}/heartbeat", params={"lease": held.lease})


async def report(worker: httpx.AsyncClient, held: Held, **outcome: object) -> httpx.Response:
    return await worker.post(
        f"/tasks/{held.task}/result", params={"lease": held.lease}, json=outcome
    )


async def tasks_of(worker: httpx.AsyncClient, claims: int) -> list[str | None]:
    """The ids of the tasks that this many claims lease, in order."""
    held = [await claim(worker) for _ in range(claims)]
    return [one.task if one else None for one in held]


async def test_a_task_goes_from_the_admin_to_a_worker_and_back(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"kind": "review", "pull_request": 7, "notes": ["a", None, {"deep": 1.5}]}
    published = await admin.post("/tasks", json={"inputs": inputs, "deadline": DEADLINE})
    assert published.status_code == 201
    task_id = published.json()["id"]

    claimed = await worker.post("/tasks/claim")
    assert claimed.status_code == 200
    lease_id = claimed.json()["id"]
    assert claimed.json() == {
        "id": lease_id,
        "task": {"id": task_id, "inputs": inputs, "deadline": DEADLINE},
        "expires_at": "2026-01-01T00:01:00Z",
    }
    assert lease_id != task_id

    reported = await report(worker, Held(task_id, lease_id), result={"verdict": "ok"})
    assert reported.status_code == 204

    result = await admin.post("/results/claim")
    assert result.status_code == 200
    assert result.json() == {
        "task_id": task_id,
        "outcome": {"result": {"verdict": "ok"}, "error": None},
    }
    assert (await admin.post(f"/results/{task_id}/ack")).status_code == 204
    assert (await admin.post("/results/claim")).status_code == 204


async def test_an_error_is_a_result_too(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    await publish(admin)
    await report(worker, await take(worker), error="RuntimeError: no sandbox")
    assert (await admin.post("/results/claim")).json()["outcome"] == {
        "result": None,
        "error": "RuntimeError: no sandbox",
    }


@pytest.mark.parametrize(
    "outcome", [{}, {"result": None}, {"result": 1, "error": "both"}, {"error": ""}]
)
async def test_an_outcome_holds_a_result_or_an_error_and_one_alone(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, outcome: dict[str, object]
) -> None:
    await publish(admin)
    held = await take(worker)
    assert (await report(worker, held, **outcome)).status_code == 422
    # The task is still the worker's to finish.
    assert (await report(worker, held, result=1)).status_code == 204


async def test_tasks_are_leased_in_the_order_of_publication(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    first, second = await publish(admin, n=1), await publish(admin, n=2)
    assert await tasks_of(worker, 3) == [first, second, None]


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

    await publish(admin)
    held = await take(worker)
    refused = await worker.post(
        f"/tasks/{held.task}/result",
        params={"lease": held.lease},
        content=f'{{"result": {value}}}',
        headers=json,
    )
    assert refused.status_code == 422
    assert (await beat(worker, held)).status_code == 200


async def test_a_nul_character_and_a_big_number_pass_through(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"text": "a\u0000b", "big": 123456789012345678901234567890, "float": 1.0}
    await publish(admin, **inputs)
    claimed = await worker.post("/tasks/claim")
    assert claimed.json()["task"]["inputs"] == inputs
    held = Held(claimed.json()["task"]["id"], claimed.json()["id"])
    await report(worker, held, error="a\u0000b")
    assert (await admin.post("/results/claim")).json()["outcome"]["error"] == "a\u0000b"


# The claim by id.


async def test_a_task_is_leased_by_its_id(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    task_id = await publish(admin, n=1)
    claimed = await worker.post(f"/tasks/{task_id}/claim")
    assert claimed.status_code == 200
    assert claimed.json()["task"] == {"id": task_id, "inputs": {"n": 1}, "deadline": DEADLINE}
    held = Held(task_id, claimed.json()["id"])

    # Another worker holds it.
    again = await worker.post(f"/tasks/{task_id}/claim")
    assert again.status_code == 409
    assert again.json() == {"detail": f"task {task_id} is leased"}
    assert await claim(worker) is None

    # It has ended.
    await report(worker, held, result=1)
    ended = await worker.post(f"/tasks/{task_id}/claim")
    assert ended.status_code == 409
    assert ended.json() == {"detail": f"task {task_id} is finished"}


@pytest.mark.parametrize("step", ["claim", "heartbeat", "result"])
async def test_an_unknown_id_is_not_found(worker: httpx.AsyncClient, step: str) -> None:
    response = await worker.post(
        f"/tasks/no-such-task/{step}", params={"lease": "a-lease"}, json={"result": 1}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "no task has the id no-such-task"}


# Leases.


async def test_a_heartbeat_extends_the_lease(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    await publish(admin)
    held = await take(worker)

    clock.advance(40)
    extended = await beat(worker, held)
    assert extended.status_code == 200
    assert extended.json()["id"] == held.lease
    assert extended.json()["expires_at"] == "2026-01-01T00:01:40Z"

    # Past the first lease's end, and inside the extended one.
    clock.advance(40)
    await queue.sweep()
    assert await claim(worker) is None


async def test_a_lapsed_lease_returns_the_task_to_the_queue(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    first, second = await publish(admin, n=1), await publish(admin, n=2)
    assert (await take(worker)).task == first

    clock.advance(59)
    await queue.sweep()
    assert (await worker.post(f"/tasks/{first}/claim")).status_code == 409

    clock.advance(1)
    await queue.sweep()
    # The task queued again keeps its place, ahead of the second.
    assert await tasks_of(worker, 2) == [first, second]


@pytest.mark.parametrize("step", ["heartbeat", "result"])
async def test_a_heartbeat_and_a_result_name_their_lease(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, step: str
) -> None:
    await publish(admin)
    held = await take(worker)
    without = await worker.post(f"/tasks/{held.task}/{step}", json={"result": 1})
    assert without.status_code == 422
    assert without.json()["detail"][0]["loc"] == ["query", "lease"]


async def test_a_task_nobody_claimed_takes_no_heartbeat_and_no_result(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    task_id = await publish(admin)
    nobody = Held(task_id, "a-lease-nobody-holds")
    for refused in (await beat(worker, nobody), await report(worker, nobody, result=1)):
        assert refused.status_code == 409
        assert refused.json() == {"detail": f"task {task_id} is queued"}
    assert (await take(worker)).task == task_id


async def test_a_worker_whose_lease_lapsed_moves_nothing(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    stalled = await take(worker)
    clock.advance(60)
    await queue.sweep()

    # Queued again, and under nobody's lease.
    for refused in (await beat(worker, stalled), await report(worker, stalled, result="stale")):
        assert refused.status_code == 409
        assert refused.json() == {"detail": f"task {task_id} is queued"}

    # Another worker holds the task now. The stalled one neither extends that lease nor ends it.
    holder = await take(worker)
    assert (holder.task, holder.lease != stalled.lease) == (task_id, True)
    clock.advance(30)
    for refused in (await beat(worker, stalled), await report(worker, stalled, result="stale")):
        assert refused.status_code == 409
        assert refused.json() == {"detail": f"task {task_id} is under another lease"}

    # The stalled worker's heartbeat extended nothing: the holder's lease ends where it did.
    clock.advance(30)
    await queue.sweep()
    assert (await beat(worker, holder)).status_code == 409
    again = await take(worker)
    assert (await report(worker, again, result="the holder's")).status_code == 204
    assert (await admin.post("/results/claim")).json()["outcome"]["result"] == "the holder's"


# Results.


async def test_a_task_takes_one_result(admin: httpx.AsyncClient, worker: httpx.AsyncClient) -> None:
    task_id = await publish(admin)
    held = await take(worker)
    assert (await report(worker, held, result=1)).status_code == 204

    later = await report(worker, held, result=2)
    assert later.status_code == 409
    assert later.json() == {"detail": f"task {task_id} is finished"}
    assert (await beat(worker, held)).status_code == 409

    assert (await admin.post("/results/claim")).json()["outcome"]["result"] == 1
    await admin.post(f"/results/{task_id}/ack")
    delivered = await report(worker, held, result=3)
    assert delivered.json() == {"detail": f"task {task_id} is delivered"}


async def test_a_result_is_handed_over_again_until_it_is_acknowledged(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock
) -> None:
    first, second = await publish(admin, n=1), await publish(admin, n=2)
    for n in (1, 2):
        await report(worker, await take(worker), result=n)

    # The answer to this claim is lost on its way: nobody acknowledges it.
    assert (await admin.post("/results/claim")).json()["task_id"] == first
    # While the first result is in an admin's hands, the next claim hands over the second.
    assert (await admin.post("/results/claim")).json()["task_id"] == second
    assert (await admin.post("/results/claim")).status_code == 204
    assert (await admin.post(f"/results/{second}/ack")).status_code == 204

    clock.advance(59)
    assert (await admin.post("/results/claim")).status_code == 204
    clock.advance(1)
    again = await admin.post("/results/claim")
    assert again.json() == {"task_id": first, "outcome": {"result": 1, "error": None}}

    assert (await admin.post(f"/results/{first}/ack")).status_code == 204
    clock.advance(3600)
    assert (await admin.post("/results/claim")).status_code == 204


async def test_an_acknowledgement_needs_a_result(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    unknown = await admin.post("/results/no-such-task/ack")
    assert unknown.status_code == 404

    task_id = await publish(admin)
    queued = await admin.post(f"/results/{task_id}/ack")
    assert queued.status_code == 409
    assert queued.json() == {"detail": f"task {task_id} is queued"}

    held = await take(worker)
    assert (await admin.post(f"/results/{task_id}/ack")).status_code == 409

    await report(worker, held, result=1)
    # An admin that read the result elsewhere may acknowledge it unclaimed, and twice.
    assert (await admin.post(f"/results/{task_id}/ack")).status_code == 204
    assert (await admin.post(f"/results/{task_id}/ack")).status_code == 204
    assert (await admin.post("/results/claim")).status_code == 204


# Reading.


async def read(admin: httpx.AsyncClient, task_id: str) -> Any:
    response = await admin.get(f"/tasks/{task_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_task_reads_the_same_through_each_state(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient
) -> None:
    inputs = {"kind": "review", "big": 123456789012345678901234567890, "one": 1.0}
    task_id = await publish(admin, **inputs)
    task = {"id": task_id, "inputs": inputs, "deadline": DEADLINE}
    assert await read(admin, task_id) == {"task": task, "state": "queued", "outcome": None}

    held = await take(worker)
    assert await read(admin, task_id) == {"task": task, "state": "leased", "outcome": None}

    await report(worker, held, result={"Anthropic API": "ok"})
    outcome = {"result": {"Anthropic API": "ok"}, "error": None}
    finished = {"task": task, "state": "finished", "outcome": outcome}
    assert await read(admin, task_id) == finished

    assert (await admin.post(f"/results/{task_id}/ack")).status_code == 204
    assert await read(admin, task_id) == {**finished, "state": "delivered"}


async def test_a_task_reads_its_error(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    failed, late = await publish(admin, n=1), await publish(admin, n=2)
    await report(worker, await take(worker), error="RuntimeError: no sandbox")
    clock.advance(3600)
    await queue.sweep()

    assert (await read(admin, failed))["outcome"] == {
        "result": None,
        "error": "RuntimeError: no sandbox",
    }
    assert (await read(admin, late))["outcome"] == {"result": None, "error": "deadline"}


async def test_reading_changes_nothing(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock
) -> None:
    task_id = await publish(admin)
    await read(admin, task_id)
    # No lease: a worker still leases the task.
    held = await take(worker)
    assert held.task == task_id
    await read(admin, task_id)
    # The lease stays the worker's: its heartbeat and its result pass.
    assert (await beat(worker, held)).status_code == 200
    assert (await report(worker, held, result=1)).status_code == 204

    # No hold: the result is handed over after a read.
    await read(admin, task_id)
    assert (await admin.post("/results/claim")).json()["task_id"] == task_id
    # No acknowledgement: the result is handed over again once its hold ends.
    assert (await read(admin, task_id))["state"] == "finished"
    clock.advance(60)
    assert (await admin.post("/results/claim")).json()["task_id"] == task_id


async def test_an_unknown_task_reads_as_not_found(admin: httpx.AsyncClient) -> None:
    response = await admin.get("/tasks/no-such-task")
    assert response.status_code == 404
    assert response.json() == {"detail": "no task has the id no-such-task"}


# Deadlines.


async def test_a_task_past_its_deadline_finishes_with_the_error_deadline(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock, queue: TaskQueue
) -> None:
    leased, queued = await publish(admin, n=1), await publish(admin, n=2)
    held = await take(worker)
    assert held.task == leased

    clock.advance(3600)
    # The deadline counts before the sweep sees it: no claim hands the task out, and its
    # holder neither extends the lease nor reports a result.
    assert await claim(worker) is None
    by_id = await worker.post(f"/tasks/{queued}/claim")
    assert by_id.status_code == 409
    assert by_id.json() == {"detail": f"task {queued} is past its deadline"}
    for refused in (await beat(worker, held), await report(worker, held, result="late")):
        assert refused.status_code == 409
        assert refused.json() == {"detail": f"task {leased} is past its deadline"}

    await queue.sweep()
    results = [(await admin.post("/results/claim")).json() for _ in range(2)]
    assert sorted(result["task_id"] for result in results) == sorted([queued, leased])
    assert [result["outcome"] for result in results] == [{"result": None, "error": "deadline"}] * 2

    late = await report(worker, held, result="late")
    assert late.json() == {"detail": f"task {leased} is finished"}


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
    assert (await take(worker)).task == task_id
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
    held = await take(worker)
    waiting = asyncio.create_task(admin.post("/results/claim", params={"wait": 30}))
    await asyncio.sleep(0.1)
    assert not waiting.done()

    await report(worker, held, result="done")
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


async def test_a_result_claim_finds_a_result_that_is_free_again(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, clock: Clock
) -> None:
    task_id = await publish(admin)
    await report(worker, await take(worker), result=1)
    await admin.post("/results/claim")

    # No bell rings when the hold ends: the poll finds the result as it looks again.
    waiting = asyncio.create_task(admin.post("/results/claim", params={"wait": 30}))
    await asyncio.sleep(0.1)
    clock.advance(60)
    again = await asyncio.wait_for(waiting, 2)
    assert again.json()["task_id"] == task_id


async def test_a_claim_whose_client_left_leases_nothing(
    admin: httpx.AsyncClient, worker: httpx.AsyncClient, queue: TaskQueue
) -> None:
    async def gone() -> bool:
        return False

    waiting = asyncio.create_task(queue.claim_next(30, gone))
    await asyncio.sleep(0.1)
    task_id = await publish(admin)
    assert await asyncio.wait_for(waiting, 0.5) is None
    assert (await take(worker)).task == task_id


async def test_a_task_leased_as_its_client_leaves_returns_to_the_queue_at_once(
    database: str, clock: Clock
) -> None:
    class Recording(InProcessDelivery):
        def __init__(self) -> None:
            super().__init__()
            self.announced: list[str] = []

        async def announce(self, task_id: str) -> None:
            self.announced.append(task_id)
            await super().announce(task_id)

    answers = iter([True, False])

    async def leaves_during_the_lease() -> bool:
        # There when the poll wakes, gone when the store has leased the task.
        return next(answers)

    delivery = Recording()
    app = make_app(database, clock, delivery=delivery)
    async with (
        app.router.lifespan_context(app),
        client(app, ADMIN_TOKEN) as admin,
        client(app, WORKER_TOKEN) as worker,
    ):
        queue: TaskQueue = app.state.queue
        left = asyncio.create_task(queue.claim_next(30, leaves_during_the_lease))
        await asyncio.sleep(0.1)
        task_id = await publish(admin)
        assert await asyncio.wait_for(left, 0.5) is None

        # The task is queued again at once, with no lease to wait out, and announced again.
        assert delivery.announced == [task_id, task_id]
        assert (await take(worker)).task == task_id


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
        assert (await take(worker)).task == task_id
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
            claimed = await worker.post(f"/tasks/{finished}/claim")
            await report(worker, Held(finished, claimed.json()["id"]), result="kept")

    app = await serve()
    async with (
        app.router.lifespan_context(app),
        client(app, ADMIN_TOKEN) as admin,
        client(app, WORKER_TOKEN) as worker,
    ):
        assert (await take(worker)).task == queued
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
        leased = [held.task for held in claims if held is not None]
        assert sorted(leased) == sorted(published)
        assert len({held.lease for held in claims if held is not None}) == 20
