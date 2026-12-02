"""The flow ``m3_code_task`` runs its one task with the handler of ``neorc-code/``.

neorc's own cluster runs in this process: its manager, its scheduler and its worker on the queue
``m3-code``, with the handlers of the code location, as a deployment runs them. The runner is the
test's.
"""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from neorc_core import Run, RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import CODE_TASK_FLOW, FollowsRefusedError, close_runner, use_runner
from m3_worker_neorc.code_task import code_task_inputs
from m3_worker_neorc.review_task import review_task_inputs

COMPONENT = Path(__file__).parents[1]
FLOWS = COMPONENT / "flows"
CODE_LOCATION = COMPONENT / "neorc-code"
DEADLINE = datetime(2100, 1, 1, tzinfo=UTC)

INPUTS: dict[str, JsonValue] = {
    "repository": "acme/web",
    "base_branch": "release/1.x",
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
    assert task.id == str(run.id)
    assert task.deadline == deadline == DEADLINE
    assert task.inputs == {
        "kind": "code",
        "repositories": [{"name": "acme/web", "base_branch": "release/1.x"}],
        "prompt": "Add a health endpoint at /healthz, with a test.",
        "harness": {"adapter_id": "nvidia.fabric.claude", "settings": {"reasoning_effort": "high"}},
        "model": {"provider": "anthropic", "model": "claude-opus-5-5"},
    }


async def test_an_error_of_the_run_fails_the_neorc_task(cluster: LocalCluster) -> None:
    use_runner(Recorder(Outcome(error="deadline")))

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.FAILED
    assert await error_of(cluster, run) == "CodeTaskFailedError: deadline"


async def test_without_a_runner_the_variable_names_it(
    cluster: LocalCluster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("M3_RUNNER", "receipt")

    run = await cluster.run(CODE_TASK_FLOW, INPUTS, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == "received"
    assert f"task received {run.id}" in capsys.readouterr().out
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
            prompt="Fix it.",
            harness="nvidia.fabric.claude",
            reasoning_effort="high",
            model_provider="anthropic",
            model="claude-opus-5-5",
        )
    )

    assert isinstance(task, CodeTask)
    assert task.harness.settings.reasoning_effort == "high"


async def test_the_task_s_runner_input_names_one_the_worker_offers(
    cluster: LocalCluster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("M3_RUNNER", "no-such-default")

    run = await cluster.run(CODE_TASK_FLOW, {**INPUTS, "runner": "receipt"}, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == "received"
    assert f"task received {run.id}" in capsys.readouterr().out
    await close_runner()


async def test_a_runner_the_worker_does_not_offer_fails_the_task(cluster: LocalCluster) -> None:
    run = await cluster.run(CODE_TASK_FLOW, {**INPUTS, "runner": "os:system"}, timeout=30)

    assert run.status is RunStatus.FAILED
    assert await error_of(cluster, run) == (
        "RunnerRefusedError: runner=os:system: this worker offers no such runner. "
        "It offers: fabric-openshell, receipt."
    )


# A task that follows an earlier task of its flow.

SESSION: dict[str, JsonValue] = {
    "agent": "m3-task-1-0a1b2c3d",
    "ref": {
        "schema_version": "fabric.session_ref/v1alpha1",
        "adapter_id": "nvidia.fabric.claude",
        "session_id": "session-1",
    },
}
EARLIER: dict[str, JsonValue] = {
    "response": {"summary": "I added the endpoint."},
    "pull_requests": [
        {
            "repository": "acme/web",
            "branch": "m3/task-1",
            "url": "https://github.com/acme/web/pull/3",
        }
    ],
    "uncommitted": [],
    "failed": [],
    "session": SESSION,
}

FOLLOW_UP = """
name: m3_code_task_and_follow_up
version: 1.0.0

inputs:
  repository: string
  base_branch: string
  prompt: string
  harness: string
  reasoning_effort: string
  model_provider: string
  model: string
  deadline: datetime
  runner: string

output: tasks.follow_up

steps:
  first:
    queue: m3-code
    handler: m3_tasks:code_task
    params:
      run_id: neorc.flow_run_id
      repository: inputs.repository
      base_branch: inputs.base_branch
      prompt: inputs.prompt
      harness: inputs.harness
      reasoning_effort: inputs.reasoning_effort
      model_provider: inputs.model_provider
      model: inputs.model
      deadline: inputs.deadline
      runner: inputs.runner

  follow_up:
    queue: m3-code
    handler: m3_tasks:code_task
    params:
      run_id: neorc.flow_run_id
      repository: inputs.repository
      base_branch: inputs.base_branch
      prompt: inputs.prompt
      harness: inputs.harness
      reasoning_effort: inputs.reasoning_effort
      model_provider: inputs.model_provider
      model: inputs.model
      deadline: inputs.deadline
      runner: inputs.runner
      follows: tasks.first
"""


def follow_up_inputs(follows: Any, harness: str = "nvidia.fabric.claude") -> dict[str, Any]:
    return code_task_inputs(
        repository="acme/web",
        base_branch="main",
        prompt="Add a test of the endpoint.",
        harness=harness,
        reasoning_effort="",
        model_provider="anthropic",
        model="claude-opus-5-5",
        follows=follows,
    )


async def test_a_step_follows_an_earlier_step_on_its_branch_and_in_its_session(
    tmp_path: Path,
) -> None:
    flows = tmp_path / "flows"
    flows.mkdir()
    shutil.copy(FLOWS / "queues.toml", flows / "queues.toml")
    (flows / "follow_up.yaml").write_text(FOLLOW_UP)
    runner = Recorder(Outcome(result=EARLIER))
    use_runner(runner)
    async with LocalCluster(code_location=CODE_LOCATION, poll_timeout=0.5) as cluster:
        await cluster.upload(flows)
        await cluster.start()
        inputs = {**INPUTS, "base_branch": "main"}
        run = await cluster.run("m3_code_task_and_follow_up", inputs, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    [(first, _), (follow_up, _)] = runner.tasks
    assert "session" not in first.inputs
    assert follow_up.inputs["repositories"] == [
        {"name": "acme/web", "base_branch": "main", "branch": "m3/task-1"}
    ]
    assert follow_up.inputs["session"] == SESSION


def test_a_follow_up_is_a_code_task_the_runner_reads() -> None:
    from m3_worker.tasks import CodeTask, from_inputs

    task = from_inputs(follow_up_inputs(EARLIER))
    assert isinstance(task, CodeTask)
    assert task.repositories[0].branch == "m3/task-1"
    assert task.session is not None
    assert task.session.agent == "m3-task-1-0a1b2c3d"


def test_an_earlier_task_without_a_draft_or_a_session_leaves_none() -> None:
    plain = {"response": {"summary": "Nothing."}, "pull_requests": [], "failed": []}
    assert follow_up_inputs(plain) == follow_up_inputs(None)
    assert "branch" not in follow_up_inputs(plain)["repositories"][0]
    assert "session" not in follow_up_inputs(plain)


def test_another_harness_continues_the_branch_in_a_session_of_its_own() -> None:
    inputs = follow_up_inputs(EARLIER, harness="nvidia.fabric.codex")
    assert inputs["repositories"][0]["branch"] == "m3/task-1"
    assert "session" not in inputs


def test_a_review_follows_the_session_of_an_earlier_task_on_its_harness() -> None:
    link = "https://github.com/acme/web/pull/3"
    asked = review_task_inputs(pull_request=link, harness="nvidia.fabric.claude", follows=EARLIER)
    assert asked["session"] == SESSION
    assert "session" not in review_task_inputs(pull_request=link, follows=EARLIER)


def test_what_is_no_tasks_result_is_refused() -> None:
    with pytest.raises(FollowsRefusedError, match="follows holds no task's result, but a str"):
        follow_up_inputs("received")
