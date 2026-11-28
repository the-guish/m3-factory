"""The worker's loop, on a source, a task API and runners that the test holds."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime

import pytest

from m3_core import (
    AccessError,
    Lease,
    Outcome,
    Runner,
    Task,
    TaskApi,
    TaskNotFoundError,
    TaskSource,
    TaskStateError,
)
from m3_worker import loop
from m3_worker.loop import Worker

DEADLINE = datetime(2030, 1, 1, tzinfo=UTC)


def lease(task_id: str) -> Lease:
    task = Task(id=task_id, inputs={"n": task_id}, deadline=DEADLINE)
    return Lease(id=f"lease-of-{task_id}", task=task, expires_at=DEADLINE)


class Source(TaskSource):
    """Hands out the leases a test puts in. ``failures`` are raised first, one per poll."""

    def __init__(self) -> None:
        self.leases: asyncio.Queue[Lease] = asyncio.Queue()
        self.failures: list[Exception] = []
        self.polls = 0
        self.polling = 0

    async def next(self, wait: float) -> Lease | None:
        self.polls += 1
        if self.failures:
            raise self.failures.pop(0)
        self.polling += 1
        try:
            return await asyncio.wait_for(self.leases.get(), wait)
        except TimeoutError:
            return None
        finally:
            self.polling -= 1


class Api(TaskApi):
    """Keeps what the worker sends. ``refuse`` makes a step raise."""

    def __init__(self) -> None:
        self.beats: list[str | None] = []
        self.reports: dict[str | None, Outcome] = {}
        self.reported = asyncio.Event()
        self.refuse: dict[str, Exception] = {}

    async def claim(self, task_id: str) -> Lease | None:
        raise NotImplementedError

    async def heartbeat(self, lease: Lease) -> None:
        if "heartbeat" in self.refuse:
            raise self.refuse["heartbeat"]
        self.beats.append(lease.task.id)

    async def report(self, lease: Lease, outcome: Outcome) -> None:
        if "report" in self.refuse:
            raise self.refuse["report"]
        self.reports[lease.task.id] = outcome
        self.reported.set()

    async def reports_of(self, count: int) -> dict[str | None, Outcome]:
        while len(self.reports) < count:
            self.reported.clear()
            await self.reported.wait()
        return self.reports


class Held(Runner):
    """Runs each task until the test lets it end."""

    def __init__(self) -> None:
        self.running: set[str | None] = set()
        self.started: list[str | None] = []
        self.cancelled: list[str | None] = []
        self.most_at_once = 0
        self._changed = asyncio.Event()
        self._released: set[str | None] = set()

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        assert deadline == task.deadline
        self.running.add(task.id)
        self.started.append(task.id)
        self.most_at_once = max(self.most_at_once, len(self.running))
        self._changed.set()
        try:
            while task.id not in self._released:
                self._changed.clear()
                await self._changed.wait()
        except asyncio.CancelledError:
            # A cancelled run takes a moment to end, as one that closes a sandbox does.
            await asyncio.sleep(0.02)
            self.cancelled.append(task.id)
            raise
        finally:
            self.running.discard(task.id)
            self._changed.set()
        return Outcome(result=f"ran {task.id}")

    def release(self, task_id: str) -> None:
        self._released.add(task_id)
        self._changed.set()

    async def runs(self, *task_ids: str) -> None:
        """Wait until exactly these tasks run."""
        while self.running != set(task_ids):
            self._changed.clear()
            await self._changed.wait()


class Fails(Runner):
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        raise self._error


class Returns(Runner):
    def __init__(self, outcome: Outcome) -> None:
        self._outcome = outcome

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        return self._outcome


@pytest.fixture
def source() -> Source:
    return Source()


@pytest.fixture
def api() -> Api:
    return Api()


class Started:
    """A worker whose loop runs beside the test."""

    def __init__(self, worker: Worker) -> None:
        self.worker = worker
        self.loop = asyncio.create_task(worker.run())

    async def stopped(self) -> None:
        """Stop the worker, and wait for its loop to end."""
        self.worker.stop()
        await asyncio.wait_for(self.loop, 2)


Start = Callable[..., Started]
"""Starts a worker on a runner, with the settings of ``Worker``."""


@pytest.fixture
async def start(source: Source, api: Api) -> AsyncIterator[Start]:
    started: list[Started] = []

    def start(
        runner: Runner,
        *,
        max_concurrency: int = 1,
        heartbeat_seconds: float = loop.HEARTBEAT_SECONDS,
    ) -> Started:
        worker = Worker(
            source,
            api,
            runner,
            max_concurrency=max_concurrency,
            heartbeat_seconds=heartbeat_seconds,
        )
        started.append(Started(worker))
        return started[-1]

    yield start
    for one in started:
        one.loop.cancel()
    await asyncio.gather(*(one.loop for one in started), return_exceptions=True)


async def test_the_worker_runs_a_task_and_reports_its_outcome(
    source: Source, api: Api, start: Start
) -> None:
    running = start(Returns(Outcome(result={"branch": "m3/a"})))
    source.leases.put_nowait(lease("a"))
    assert await api.reports_of(1) == {"a": Outcome(result={"branch": "m3/a"})}
    await running.stopped()


async def test_one_task_at_a_time_by_default(source: Source, api: Api, start: Start) -> None:
    held = Held()
    running = start(held)
    for task_id in "abc":
        source.leases.put_nowait(lease(task_id))

    await held.runs("a")
    await asyncio.sleep(0.05)
    # The hand is full: the worker leaves the other leases in the source.
    assert source.leases.qsize() == 2
    assert source.polling == 0

    held.release("a")
    await held.runs("b")
    held.release("b")
    held.release("c")
    assert list(await api.reports_of(3)) == ["a", "b", "c"]
    assert held.most_at_once == 1
    await running.stopped()


async def test_up_to_max_concurrency_tasks_run_in_parallel(
    source: Source, api: Api, start: Start
) -> None:
    held = Held()
    running = start(held, max_concurrency=3)
    for task_id in "abcde":
        source.leases.put_nowait(lease(task_id))

    await held.runs("a", "b", "c")
    await asyncio.sleep(0.05)
    assert source.leases.qsize() == 2
    assert source.polling == 0

    # A task that ends frees one place, and the worker polls for one more.
    held.release("b")
    await held.runs("a", "c", "d")
    assert set(await api.reports_of(1)) == {"b"}

    for task_id in "acde":
        held.release(task_id)
    assert set(await api.reports_of(5)) == set("abcde")
    assert held.most_at_once == 3
    await running.stopped()


async def test_the_worker_polls_while_a_place_is_free(
    source: Source, api: Api, start: Start
) -> None:
    held = Held()
    running = start(held, max_concurrency=2)
    source.leases.put_nowait(lease("a"))
    await held.runs("a")
    await asyncio.sleep(0.05)
    assert source.polling == 1

    source.leases.put_nowait(lease("b"))
    await held.runs("a", "b")
    held.release("a")
    held.release("b")
    await running.stopped()


async def test_the_worker_sends_heartbeats_while_a_task_runs(
    source: Source, api: Api, start: Start
) -> None:
    held = Held()
    running = start(held, heartbeat_seconds=0.01)
    source.leases.put_nowait(lease("a"))
    await held.runs("a")
    await asyncio.sleep(0.1)
    assert len(api.beats) >= 3
    assert set(api.beats) == {"a"}

    held.release("a")
    await api.reports_of(1)
    beats = len(api.beats)
    await asyncio.sleep(0.05)
    assert len(api.beats) == beats
    await running.stopped()


async def test_a_failed_heartbeat_does_not_cost_the_task(
    source: Source, api: Api, start: Start
) -> None:
    held = Held()
    api.refuse["heartbeat"] = ConnectionError("no route to the task queue")
    running = start(held, heartbeat_seconds=0.01)
    source.leases.put_nowait(lease("a"))
    await held.runs("a")
    await asyncio.sleep(0.05)
    assert held.running == {"a"}

    held.release("a")
    assert await api.reports_of(1) == {"a": Outcome(result="ran a")}
    await running.stopped()


@pytest.mark.parametrize(
    "lost",
    [TaskStateError("task a is past its deadline"), TaskNotFoundError("no task has the id a")],
)
async def test_a_lost_lease_ends_its_run_and_frees_its_place(
    source: Source, api: Api, start: Start, lost: Exception
) -> None:
    # The run hangs past its deadline. The task queue has ended the task, and says so.
    held = Held()
    api.refuse["heartbeat"] = lost
    running = start(held, heartbeat_seconds=0.01)
    source.leases.put_nowait(lease("a"))

    # The worker gives the task up, reports nothing for it, and polls again.
    async with asyncio.timeout(2):
        while source.polls < 2:
            await asyncio.sleep(0.01)
    assert held.cancelled == ["a"]
    assert api.reports == {}

    del api.refuse["heartbeat"]
    source.leases.put_nowait(lease("b"))
    await held.runs("b")
    held.release("b")
    assert await api.reports_of(1) == {"b": Outcome(result="ran b")}
    await running.stopped()


async def test_a_lost_lease_leaves_the_other_tasks_in_hand(
    source: Source, api: Api, start: Start
) -> None:
    class LosesA(Api):
        async def heartbeat(self, lease: Lease) -> None:
            if lease.task.id == "a":
                raise TaskStateError("task a is under another lease")
            await super().heartbeat(lease)

    api = LosesA()
    held = Held()
    worker = Worker(source, api, held, max_concurrency=2, heartbeat_seconds=0.01)
    running = asyncio.create_task(worker.run())
    source.leases.put_nowait(lease("a"))
    source.leases.put_nowait(lease("b"))

    await asyncio.wait_for(held.runs("b"), 2)
    assert held.cancelled == ["a"]
    assert set(api.beats) == {"b"}
    held.release("b")
    assert await api.reports_of(1) == {"b": Outcome(result="ran b")}
    worker.stop()
    await asyncio.wait_for(running, 2)


async def test_a_refused_heartbeat_ends_the_tasks_in_hand_and_stops_the_worker(
    source: Source, api: Api, start: Start
) -> None:
    held = Held()
    running = start(held, max_concurrency=2, heartbeat_seconds=0.05)
    source.leases.put_nowait(lease("a"))
    source.leases.put_nowait(lease("b"))
    await held.runs("a", "b")

    api.refuse["heartbeat"] = AccessError("the task queue answered 401")
    with pytest.raises(AccessError, match="401"):
        await asyncio.wait_for(running.loop, 2)
    assert sorted(held.cancelled, key=str) == ["a", "b"]
    assert api.reports == {}


async def test_a_refused_poll_stops_the_worker(source: Source, api: Api, start: Start) -> None:
    source.failures.append(AccessError("the task queue answered 403"))
    running = start(Held())
    with pytest.raises(AccessError, match="403"):
        await asyncio.wait_for(running.loop, 2)
    assert source.polls == 1


async def test_a_refused_report_stops_the_worker(source: Source, api: Api, start: Start) -> None:
    api.refuse["report"] = AccessError("the task queue answered 401")
    running = start(Returns(Outcome(result=1)))
    source.leases.put_nowait(lease("a"))
    with pytest.raises(AccessError):
        await asyncio.wait_for(running.loop, 2)


async def test_a_failed_poll_is_tried_again_after_a_wait(
    source: Source, api: Api, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop, "RETRY_SECONDS", 0.05)
    source.failures.append(ConnectionError("no route to the task queue"))
    running = start(Returns(Outcome(result=1)))
    source.leases.put_nowait(lease("a"))

    await asyncio.sleep(0.02)
    assert source.polls == 1
    assert await api.reports_of(1) == {"a": Outcome(result=1)}
    assert source.polls >= 2
    await running.stopped()


@pytest.mark.parametrize(
    "error", [TaskStateError("task a is finished"), ConnectionError("no route to the task queue")]
)
async def test_a_failed_report_leaves_the_worker_running(
    source: Source, api: Api, start: Start, error: Exception
) -> None:
    api.refuse["report"] = error
    running = start(Returns(Outcome(result=1)))
    source.leases.put_nowait(lease("a"))
    while source.polls < 2:
        await asyncio.sleep(0.01)

    del api.refuse["report"]
    source.leases.put_nowait(lease("b"))
    assert await api.reports_of(1) == {"b": Outcome(result=1)}
    await running.stopped()


async def test_an_error_of_the_runner_is_the_tasks_error(
    source: Source, api: Api, start: Start
) -> None:
    running = start(Fails(RuntimeError("no sandbox")))
    source.leases.put_nowait(lease("a"))
    assert await api.reports_of(1) == {"a": Outcome(error="RuntimeError: no sandbox")}
    await running.stopped()


@pytest.mark.parametrize(
    "runner",
    [Fails(RuntimeError("é" * 100_000)), Returns(Outcome(error="RuntimeError: " + "é" * 100_000))],
)
async def test_an_error_message_is_cut_to_64_kib(
    source: Source, api: Api, start: Start, runner: Runner
) -> None:
    running = start(runner)
    source.leases.put_nowait(lease("a"))
    error = (await api.reports_of(1))["a"].error
    assert error is not None
    assert error.startswith("RuntimeError: éé")
    # "é" takes two bytes: the cut falls between two characters, never inside one.
    assert len(error.encode()) == 64 * 1024
    await running.stopped()


async def test_an_error_message_reaches_the_task_queue_as_valid_unicode(
    source: Source, api: Api, start: Start
) -> None:
    running = start(Fails(RuntimeError("bytes of a process: \udcff")))
    source.leases.put_nowait(lease("a"))
    assert await api.reports_of(1) == {"a": Outcome(error="RuntimeError: bytes of a process: ?")}
    await running.stopped()


async def test_a_stop_finishes_the_tasks_in_hand_and_takes_no_other(
    source: Source, api: Api, start: Start
) -> None:
    held = Held()
    running = start(held, max_concurrency=3)
    source.leases.put_nowait(lease("a"))
    source.leases.put_nowait(lease("b"))
    await held.runs("a", "b")
    await asyncio.sleep(0.05)
    assert source.polling == 1

    running.worker.stop()
    await asyncio.sleep(0.05)
    # The poll for the free place ends with the stop, not with the tasks in hand.
    assert source.polling == 0
    source.leases.put_nowait(lease("c"))
    await asyncio.sleep(0.05)
    assert not running.loop.done()
    assert held.running == {"a", "b"}

    held.release("a")
    held.release("b")
    await asyncio.wait_for(running.loop, 2)
    assert set(api.reports) == {"a", "b"}
    assert held.started == ["a", "b"]
    assert source.leases.qsize() == 1


async def test_a_stop_cuts_an_idle_poll_short(source: Source, api: Api, start: Start) -> None:
    running = start(Held())
    await asyncio.sleep(0.05)
    assert source.polling == 1
    await running.stopped()
    assert source.polling == 0


def test_a_worker_runs_one_task_or_more() -> None:
    with pytest.raises(ValueError, match="one task or more"):
        Worker(Source(), Api(), Held(), max_concurrency=0)


async def test_a_cancelled_run_that_goes_on_is_named_in_the_log(
    source: Source,
    api: Api,
    start: Start,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ends = asyncio.Event()

    class Stuck(Runner):
        """A run that waits for its command through its cancellation."""

        async def run(self, task: Task, deadline: datetime) -> Outcome:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await ends.wait()
                raise
            raise AssertionError

    monkeypatch.setattr(loop, "CANCEL_SECONDS", 0.05)
    api.refuse["heartbeat"] = TaskStateError("task a is past its deadline")
    running = start(Stuck(), heartbeat_seconds=0.01)
    source.leases.put_nowait(lease("a"))
    # The worker goes on without the run, and says that the run has not ended.
    async with asyncio.timeout(5):
        while source.polls < 2:
            await asyncio.sleep(0.01)
    assert "the run of task a has not ended" in caplog.text
    ends.set()
    await running.stopped()
