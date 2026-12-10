"""'+ Code Task' through neorc: the console starts a run of the real flow, and neorc's worker
hands the task to the runner.

neorc's manager, scheduler and worker run in this process, on neorc's in-memory cluster, with
the flows and the handlers of components/worker-neorc/. The console reaches the manager through
a transport that hands its ``POST /neorc/flows/{name}/runs`` to the cluster, as the manager's
route does: so the flow's inputs and the console's agree.

The transport lists the cluster's runs too, in neorc's own form, with the starter that the
manager's route records: the person a call names, or the caller. So My Runs and neorc agree on
a run, and on who started it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from console_testing import CATALOG, NEORC_URL, NOW, TOKEN, client_for, code_task
from neorc_core import RunStarter, RunStatus, StarterKind
from neorc_core import _wire as wire
from neorc_core.local import LocalCluster

from m3_console import Settings, create_app
from m3_core import Outcome, Runner, Task
from m3_worker_neorc import use_runner

WORKER_NEORC = Path(__file__).parents[1] / "components" / "worker-neorc"

CALLER = "m3-console"
"""The name of the console's caller, in the manager's ``oneberth.toml``."""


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
        path, query = request.url.path, request.url.params
        if (request.method, path) == ("GET", "/auth/session"):
            return httpx.Response(200, json={"principal": {"subject": CALLER, "name": CALLER}})
        if (request.method, path) == ("GET", "/neorc/runs"):
            assert query["root_only"] == "true"
            runs = await cluster.manager.list_runs(
                status=RunStatus(query["status"]) if "status" in query else None,
                before=uuid.UUID(query["before"]) if "before" in query else None,
                limit=int(query["limit"]),
            )
            return httpx.Response(200, json={"runs": [wire.run_to(run) for run in runs]})
        prefix, _, rest = path.partition("/neorc/flows/")
        flow, _, tail = rest.partition("/")
        assert (prefix, tail, request.method) == ("", "runs", "POST")
        # As the manager's route names the starter of a call: its user, or its caller.
        user = request.headers.get("oneberth-user")
        starter = (
            RunStarter(StarterKind.USER, user, user)
            if user
            else RunStarter(StarterKind.SERVICE, CALLER, CALLER)
        )
        run = await cluster.manager.start_run(
            flow, json.loads(request.content)["inputs"], started_by=starter
        )
        return httpx.Response(201, json=wire.run_to(run))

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
    # The neorc task's id and its first attempt name the agent.
    [in_neorc] = await cluster.manager.run_tasks(run.id)
    assert task.id == f"{in_neorc.id}-1"
    assert started["branch"] == task.inputs["branch"] == "m3/healthz"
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


async def test_a_code_task_from_the_console_shows_in_my_runs_as_neorc_holds_it(
    console: httpx.AsyncClient, cluster: LocalCluster, runner: Recorder
) -> None:
    # Someone else's run, and a run that nobody started: neither is the console's.
    ada = RunStarter(StarterKind.USER, "ada-1", "Ada Lovelace")
    inputs = (await cluster.manager.get_run(uuid.UUID(await _start(console)))).inputs
    await cluster.manager.start_run("m3_code_task", inputs, started_by=ada)
    await cluster.manager.start_run("m3_code_task", inputs)
    started = await _start(console, prompt="Fix the typo in the README.")

    run = await cluster.wait(uuid.UUID(started), timeout=30)
    listed = (await console.get("/api/my-runs")).json()
    succeeded = (await console.get("/api/my-runs", params={"status": "succeeded"})).json()

    assert listed["starter"] == {"kind": "service", "id": CALLER}
    assert len(listed["runs"]) == 2 and listed["next"] is None
    mine = listed["runs"][0]
    assert mine["id"] == started
    assert (mine["flow"], mine["version"]) == ("m3_code_task", str(run.version))
    assert mine["inputs"]["prompt"] == "Fix the typo in the README."
    assert mine["inputs"]["repository"] == "acme/web"
    assert mine["created_at"] == wire.datetime_to(run.created_at)
    assert started in [run["id"] for run in succeeded["runs"]]
    assert {run["status"] for run in succeeded["runs"]} == {"succeeded"}


async def _start(console: httpx.AsyncClient, **changes: object) -> str:
    response = await console.post("/api/code-tasks", json=code_task(**changes))
    assert response.status_code == 201, response.text
    return str(response.json()["run_id"])
