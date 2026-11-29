"""The worker and the task queue together: the real worker on the real server.

The first tests call the server through ASGI. The last ones start both as processes, as the
images do, and talk to them over HTTP.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, WORKER_TOKEN, Clock, publish

from m3_core import AccessError, Outcome, Runner, Task, TaskNotFoundError, TaskStateError
from m3_task_queue.queue import TaskQueue
from m3_worker.api import M3TaskApi
from m3_worker.loop import Worker
from m3_worker.runner import ReceiptRunner
from m3_worker.sources import HttpTaskSource


def task_api(app: FastAPI, token: str = WORKER_TOKEN) -> M3TaskApi:
    return M3TaskApi("http://task-queue", token, transport=httpx.ASGITransport(app=app))


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[M3TaskApi]:
    api = task_api(app)
    yield api
    await api.close()


async def results_of(admin: httpx.AsyncClient, count: int) -> list[dict[str, object]]:
    """Claim this many results, acknowledging each."""
    results = []
    for _ in range(count):
        result = (await admin.post("/results/claim", params={"wait": 5})).json()
        assert (await admin.post(f"/results/{result['task_id']}/ack")).status_code == 204
        results.append(result)
    return results


async def test_the_worker_takes_the_tasks_prints_them_and_reports(
    admin: httpx.AsyncClient, api: M3TaskApi, capsys: pytest.CaptureFixture[str]
) -> None:
    published = [await publish(admin, n=n) for n in range(3)]
    worker = Worker(HttpTaskSource(api), api, ReceiptRunner(), max_concurrency=2)
    running = asyncio.create_task(worker.run())

    results = await results_of(admin, 3)
    worker.stop()
    await asyncio.wait_for(running, 2)

    assert sorted(str(result["task_id"]) for result in results) == sorted(published)
    assert [result["outcome"] for result in results] == [{"result": "received", "error": None}] * 3
    assert (await admin.post("/results/claim")).status_code == 204
    assert sorted(capsys.readouterr().out.splitlines()) == sorted(
        f"task received {task_id}" for task_id in published
    )


async def test_a_source_claims_a_task_by_its_id(admin: httpx.AsyncClient, api: M3TaskApi) -> None:
    task_id = await publish(admin, kind="review")
    lease = await api.claim(task_id)
    assert lease is not None
    assert (lease.task.id, lease.task.inputs) == (task_id, {"kind": "review"})
    assert lease.expires_at.isoformat() == "2026-01-01T00:01:00+00:00"

    # Another worker holds it, or no task has the id: the source drops the message.
    assert await api.claim(task_id) is None
    assert await api.claim("no-such-task") is None


async def test_the_task_api_raises_what_the_task_queue_refuses(
    admin: httpx.AsyncClient, api: M3TaskApi, clock: Clock, queue: TaskQueue
) -> None:
    lease = await api.claim_next(0)
    assert lease is None

    await publish(admin)
    lease = await api.claim_next(0)
    assert lease is not None
    await api.heartbeat(lease)
    await api.report(lease, Outcome(result=1))

    with pytest.raises(TaskStateError, match="is finished"):
        await api.report(lease, Outcome(result=2))
    with pytest.raises(TaskStateError, match="is finished"):
        await api.heartbeat(lease)
    gone = lease.model_copy(update={"task": lease.task.model_copy(update={"id": "gone"})})
    with pytest.raises(TaskNotFoundError, match="no task has the id gone"):
        await api.heartbeat(gone)


async def test_a_worker_that_stalls_loses_its_task_to_another(
    admin: httpx.AsyncClient, api: M3TaskApi, clock: Clock, queue: TaskQueue
) -> None:
    task_id = await publish(admin)
    stalled = await api.claim_next(0)
    assert stalled is not None
    clock.advance(60)
    await queue.sweep()
    holder = await api.claim_next(0)
    assert holder is not None
    assert (holder.task.id, holder.id != stalled.id) == (task_id, True)

    # The stalled worker hears that the lease is lost, from its heartbeat and from its report.
    with pytest.raises(TaskStateError, match="is under another lease"):
        await api.heartbeat(stalled)
    with pytest.raises(TaskStateError, match="is under another lease"):
        await api.report(stalled, Outcome(result="stale"))

    await api.report(holder, Outcome(result="the holder's"))
    assert (await results_of(admin, 1))[0]["outcome"] == {"result": "the holder's", "error": None}


async def test_a_run_that_hangs_past_the_deadline_gives_its_place_back(
    admin: httpx.AsyncClient, api: M3TaskApi, clock: Clock, queue: TaskQueue
) -> None:
    class Hangs(Runner):
        def __init__(self) -> None:
            self.started: list[str | None] = []

        async def run(self, task: Task, deadline: datetime) -> Outcome:
            self.started.append(task.id)
            if len(self.started) == 1:
                await asyncio.Event().wait()
            return Outcome(result="ran")

    hung = await publish(admin)
    runner = Hangs()
    worker = Worker(HttpTaskSource(api), api, runner, heartbeat_seconds=0.02, poll_seconds=0.2)
    running = asyncio.create_task(worker.run())
    while not runner.started:
        await asyncio.sleep(0.01)

    # The deadline passes while the run hangs. The task queue ends the task, and the worker
    # hears it from its next heartbeat.
    clock.advance(3600)
    await queue.sweep()
    assert (await results_of(admin, 1))[0] == {
        "task_id": hung,
        "outcome": {"result": None, "error": "deadline"},
    }

    # The worker's one place is free again: it takes and runs the next task.
    published = await admin.post("/tasks", json={"inputs": {}, "deadline": "2100-01-01T00:00:00Z"})
    next_task = published.json()["id"]
    assert (await results_of(admin, 1))[0] == {
        "task_id": next_task,
        "outcome": {"result": "ran", "error": None},
    }
    worker.stop()
    await asyncio.wait_for(running, 2)
    assert runner.started == [hung, next_task]


@pytest.mark.parametrize("token", [ADMIN_TOKEN, "a-token-nobody-holds"])
async def test_a_refused_token_stops_the_worker(app: FastAPI, token: str) -> None:
    api = task_api(app, token)
    try:
        worker = Worker(HttpTaskSource(api), api, ReceiptRunner())
        with pytest.raises(AccessError, match=r"answered 40[13] to POST /tasks/claim"):
            await asyncio.wait_for(worker.run(), 2)
    finally:
        await api.close()


# Both as processes.


class Processes:
    """A task queue and its workers, as processes on this host."""

    def __init__(self, database: str, folder: Path) -> None:
        self._folder = folder
        self._started: list[subprocess.Popen[str]] = []
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        tokens = folder / "queue-tokens"
        tokens.write_text(
            "".join(
                f"{role} {hashlib.sha256(token.encode()).hexdigest()}\n"
                for role, token in (("admin", ADMIN_TOKEN), ("worker", WORKER_TOKEN))
            )
        )
        command = [sys.executable, "-m", "uvicorn", "m3_task_queue.app:create_app", "--factory"]
        self._start(
            [*command, "--host", "127.0.0.1", "--port", str(port)],
            M3_QUEUE_TOKENS_FILE=str(tokens),
            M3_QUEUE_DATABASE_URL=database,
        )
        self.admin = httpx.Client(
            base_url=self.url, headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}, timeout=30
        )
        end = time.monotonic() + 20
        while True:
            try:
                self.admin.get("/openapi.json").raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def _start(self, command: list[str], **variables: str) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            command,
            env={**os.environ, **variables},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._started.append(process)
        return process

    def worker(self, token: str = WORKER_TOKEN, **variables: str) -> subprocess.Popen[str]:
        file = self._folder / f"worker-token-{len(self._started)}"
        file.write_text(token + "\n")
        return self._start(
            [sys.executable, "-m", "m3_worker"],
            M3_FACTORY_WORKER_QUEUE_URL=self.url,
            M3_FACTORY_WORKER_TOKEN_FILE=str(file),
            # These tests have no OpenShell gateway.
            M3_RUNNER="receipt",
            **variables,
        )

    def close(self) -> None:
        self.admin.close()
        for process in reversed(self._started):
            if process.poll() is None:
                process.kill()
            process.communicate()


@pytest.fixture
def processes(database: str, tmp_path: Path) -> Iterator[Processes]:
    processes = Processes(database, tmp_path)
    try:
        yield processes
    finally:
        processes.close()


def test_a_task_through_both_processes(processes: Processes) -> None:
    worker = processes.worker(M3_FACTORY_WORKER_MAX_CONCURRENCY="2")
    published = [
        processes.admin.post(
            "/tasks", json={"inputs": {"n": n}, "deadline": "2100-01-01T00:00:00Z"}
        ).json()["id"]
        for n in range(3)
    ]
    results = []
    for _ in published:
        result = processes.admin.post("/results/claim", params={"wait": 20}).json()
        assert processes.admin.post(f"/results/{result['task_id']}/ack").status_code == 204
        results.append(result)
    assert processes.admin.post("/results/claim").status_code == 204
    assert sorted(result["task_id"] for result in results) == sorted(published)
    assert [result["outcome"] for result in results] == [{"result": "received", "error": None}] * 3

    worker.send_signal(signal.SIGTERM)
    out, err = worker.communicate(timeout=10)
    assert worker.returncode == 0, err
    assert sorted(out.splitlines()) == sorted(f"task received {task_id}" for task_id in published)
    assert "the worker started, with up to 2 task(s) at a time" in err
    assert "the worker stopped" in err


def test_a_worker_with_a_refused_token_exits(processes: Processes) -> None:
    worker = processes.worker(token="a-token-nobody-holds")
    out, err = worker.communicate(timeout=20)
    assert worker.returncode == 1
    assert "the worker stops: the task queue answered 401 to POST /tasks/claim" in err
    assert out == ""


def test_a_worker_with_an_unknown_source_exits(processes: Processes) -> None:
    worker = processes.worker(M3_TASK_SOURCE="sqs")
    _, err = worker.communicate(timeout=20)
    assert worker.returncode != 0
    assert "M3_TASK_SOURCE=sqs: no TaskSource adapter has this name. Installed: http." in err
