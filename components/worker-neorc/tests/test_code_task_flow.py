"""The flow ``m3_code_task`` runs its one task with the handler of ``neorc-code/``.

neorc's own cluster runs in this process: its manager, its scheduler and its worker on the queue
``m3-code``, with the handlers of the code location, as a deployment runs them. The runner is the
test's.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from neorc_core import Run, RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import CODE_TASK_FLOW, close_runner, use_runner
from m3_worker_neorc.code_task import code_task_inputs

COMPONENT = Path(__file__).parents[1]
FLOWS = COMPONENT / "flows"
CODE_LOCATION = COMPONENT / "neorc-code"
DEADLINE = datetime(2100, 1, 1, tzinfo=UTC)

INPUTS: dict[str, JsonValue] = {
    "repository": "acme/web",
    "base_branch": "release/1.x",
    "branch": "m3/healthz",
    "prompt": "Add a health endpoint at /healthz, with a test.",
    "harness": "nvidia.fabric.claude",
    "reasoning_effort": "high",
    "model_provider": "anthropic",
    "model": "claude-opus-5-5",
    "deadline": {"$datetime": DEADLINE.isoformat()},
    "runner": "",
}


class Recorder(Runner):
    """Keeps each task it is handed, and ends it with ``outcome``."""

    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome
        self.tasks: list[tuple[Task, datetime]] = []
        self.closed = False

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.tasks.append((task, deadline))
        return self.outcome

    async def close(self) -> None:
        self.closed = True


async def error_of(cluster: LocalCluster, run: Run) -> str:
    """The error of the run's one task."""
    [task] = await cluster.manager.run_tasks(run.id)
    assert task.error is not None
    return task.error


@pytest.fixture(autouse=True)
def no_runner() -> Iterator[None]:
    """Each test makes its runner, and leaves none to the next."""
    use_runner(None)
    yield
    use_runner(None)


@pytest.fixture
async def cluster() -> AsyncIterator[LocalCluster]:
    async with LocalCluster(code_location=CODE_LOCATION, poll_timeout=0.5) as cluster:
        await cluster.upload(FLOWS)
        # The worker checks every handler of its queue against its task's inputs first.
        await cluster.start()
        yield cluster


async def test_the_task_reaches_the_runner_as_a_code_task(cluster: LocalCluster) -> None:
    result: JsonValue = {"response": "Done.", "pull_requests": [], "uncommitted": [], "failed": []}
    runner = Recorder(Outcome(result=result))
    use_runner(runner)

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == result
    [(task, deadline)] = runner.tasks
    # The task's own id names it, beside its run's id and its first attempt.
    [neorc_task] = await cluster.manager.run_tasks(run.id)
    assert (task.id, task.run_id, task.attempt) == (str(neorc_task.id), str(run.id), 1)
    assert task.id != task.run_id
    assert task.deadline == deadline == DEADLINE
    assert task.inputs == {
        "kind": "code",
        "repositories": [{"name": "acme/web", "base_branch": "release/1.x"}],
        "branch": "m3/healthz",
        "prompt": "Add a health endpoint at /healthz, with a test.",
        "harness": {"adapter_id": "nvidia.fabric.claude", "settings": {"reasoning_effort": "high"}},
        "model": {"provider": "anthropic", "model": "claude-opus-5-5"},
    }


async def test_an_error_of_the_run_fails_the_neorc_task(cluster: LocalCluster) -> None:
    use_runner(Recorder(Outcome(error="deadline")))

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.FAILED
    assert await error_of(cluster, run) == "CodeTaskFailedError: deadline"


USAGE: JsonValue = {
    "run_id": "r1",
    "task_id": "t1",
    "attempt": 1,
    "invocations": [{"seq": 1, "input_tokens": 12, "output_tokens": 34, "cost_usd": 0.5}],
    "total": {"input_tokens": 12, "output_tokens": 34, "cost_usd": 0.5},
}


async def test_the_usage_of_a_run_is_its_neorc_task_s_metadata(cluster: LocalCluster) -> None:
    result: JsonValue = {"response": "Done.", "pull_requests": [], "uncommitted": [], "failed": []}
    use_runner(Recorder(Outcome(result=result, usage=USAGE)))

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == result
    [task] = await cluster.manager.run_tasks(run.id)
    assert task.result == result
    assert task.metadata == {"usage": USAGE}


async def test_a_failed_run_keeps_its_usage_and_its_error(cluster: LocalCluster) -> None:
    use_runner(Recorder(Outcome(error="deadline", usage=USAGE)))

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.FAILED
    [task] = await cluster.manager.run_tasks(run.id)
    assert task.error == "CodeTaskFailedError: deadline"
    assert task.metadata == {"usage": USAGE}


async def test_a_run_without_usage_leaves_no_metadata(cluster: LocalCluster) -> None:
    use_runner(Recorder(Outcome(error="deadline")))

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    [task] = await cluster.manager.run_tasks(run.id)
    assert task.metadata is None


async def test_without_a_runner_the_variable_names_it(
    cluster: LocalCluster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("M3_RUNNER", "receipt")

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == "received"
    assert f" of the run {run.id}" in capsys.readouterr().out
    await close_runner()


async def test_a_wrong_runner_fails_the_task_and_the_next_one_tries_again(
    cluster: LocalCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("M3_RUNNER", "no-such-runner")
    failed = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)
    monkeypatch.setenv("M3_RUNNER", "receipt")
    succeeded = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert failed.status is RunStatus.FAILED
    assert "M3_RUNNER=no-such-runner" in await error_of(cluster, failed)
    assert succeeded.status is RunStatus.SUCCEEDED, succeeded.reason
    await close_runner()


async def test_closing_ends_the_runner_and_forgets_it() -> None:
    runner = Recorder(Outcome(result="ok"))
    use_runner(runner)

    await close_runner()
    await close_runner()

    assert runner.closed


def test_an_empty_effort_leaves_the_harness_its_default() -> None:
    inputs = code_task_inputs(
        repository="acme/web",
        base_branch="main",
        branch="m3/fix-it",
        prompt="Fix it.",
        harness="nvidia.fabric.opencode",
        reasoning_effort=" ",
        model_provider="openai",
        model="gpt-5",
    )

    assert inputs["harness"] == {"adapter_id": "nvidia.fabric.opencode", "settings": {}}


def test_the_inputs_are_a_code_task_the_runner_reads() -> None:
    from m3_worker.tasks import CodeTask, from_inputs

    task = from_inputs(
        code_task_inputs(
            repository="acme/web",
            base_branch="main",
            branch="m3/fix-it",
            prompt="Fix it.",
            harness="nvidia.fabric.claude",
            reasoning_effort="high",
            model_provider="anthropic",
            model="claude-opus-5-5",
        )
    )

    assert isinstance(task, CodeTask)
    assert task.branch == "m3/fix-it"
    assert task.harness.settings.reasoning_effort == "high"


async def test_the_task_s_runner_input_names_one_the_worker_offers(
    cluster: LocalCluster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("M3_RUNNER", "no-such-default")

    run = await cluster.run(CODE_TASK_FLOW, {**INPUTS, "runner": "receipt"}, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == "received"
    assert f" of the run {run.id}" in capsys.readouterr().out
    await close_runner()


async def test_a_runner_the_worker_does_not_offer_fails_the_task(cluster: LocalCluster) -> None:
    run = await cluster.run(CODE_TASK_FLOW, {**INPUTS, "runner": "os:system"}, timeout=30)

    assert run.status is RunStatus.FAILED
    assert await error_of(cluster, run) == (
        "RunnerRefusedError: runner=os:system: this worker offers no such runner. "
        "It offers: fabric-openshell, receipt."
    )
