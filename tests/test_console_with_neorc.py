"""'+ Code Task' through neorc: the console starts a run of the real flow, and neorc's worker
hands the task to the runner.

neorc's manager, scheduler and worker run in this process, on neorc's in-memory cluster, with
the flows and the handlers of components/worker-neorc/. The console reaches the manager through
a transport that hands its ``POST /neorc/flows/{name}/runs`` to the cluster, as the manager's
route does: so the flow's inputs and the console's agree.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from console_testing import CATALOG, NEORC_URL, NOW, TOKEN, client_for, code_task
from neorc_core import RunStatus
from neorc_core.local import LocalCluster

from m3_console import Settings, create_app
from m3_core import Outcome, Runner, Task
from m3_worker_neorc import use_runner

WORKER_NEORC = Path(__file__).parents[1] / "components" / "worker-neorc"


class Recorder(Runner):
    def __init__(self) -> None:
        self.tasks: list[Task] = []

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.tasks.append(task)
        return Outcome(result={"response": f"done: {task.inputs['prompt']}"})


@pytest.fixture
def runner() -> Iterator[Recorder]:
    recorder = Recorder()
    use_runner(recorder)
    yield recorder
    use_runner(None)


@pytest.fixture
async def cluster() -> AsyncIterator[LocalCluster]:
    async with LocalCluster(code_location=WORKER_NEORC / "neorc-code", poll_timeout=0.5) as cluster:
        await cluster.upload(WORKER_NEORC / "flows")
        await cluster.start()
        yield cluster


@pytest.fixture
async def console(cluster: LocalCluster) -> AsyncIterator[httpx.AsyncClient]:
    async def manager(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        prefix, _, rest = request.url.path.partition("/neorc/flows/")
        flow, _, tail = rest.partition("/")
        assert (prefix, tail, request.method) == ("", "runs", "POST")
        run = await cluster.client.start_run(flow, json.loads(request.content)["inputs"])
        return httpx.Response(
            201, json={"id": str(run.id), "flow": run.flow, "status": run.status.value}
        )

    app = create_app(
        Settings(neorc_url=NEORC_URL, neorc_token=TOKEN, catalog=CATALOG),
        ui=False,
        transport=httpx.MockTransport(manager),
        clock=lambda: NOW,
    )
    async for c in client_for(app):
        yield c


async def test_a_code_task_from_the_console_reaches_the_runner(
    console: httpx.AsyncClient, cluster: LocalCluster, runner: Recorder
) -> None:
    response = await console.post("/api/code-tasks", json=code_task())

    assert response.status_code == 201, response.text
    started = response.json()
    run = await cluster.wait(started["run_id"], timeout=30)
    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == {"response": "done: Add a health endpoint at /healthz, with a test."}
    [task] = runner.tasks
    assert task.id == started["run_id"]
    assert started["branch"] == f"m3/task-{task.id}"
    assert task.deadline == NOW + timedelta(minutes=60)
    assert task.inputs["repositories"] == [{"name": "acme/web", "base_branch": "release/1.x"}]
    assert task.inputs["harness"] == {
        "adapter_id": "nvidia.fabric.claude",
        "settings": {"reasoning_effort": "high"},
    }
    assert task.inputs["model"] == {"provider": "anthropic", "model": "claude-opus-5-5"}


async def test_an_agent_without_an_effort_reaches_the_runner_without_one(
    console: httpx.AsyncClient, cluster: LocalCluster, runner: Recorder
) -> None:
    body = code_task(harness="nvidia.fabric.opencode", model_provider="openai", model="gpt-5")
    del body["reasoning_effort"]

    started = (await console.post("/api/code-tasks", json=body)).json()

    run = await cluster.wait(started["run_id"], timeout=30)
    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert runner.tasks[0].inputs["harness"] == {
        "adapter_id": "nvidia.fabric.opencode",
        "settings": {},
    }
