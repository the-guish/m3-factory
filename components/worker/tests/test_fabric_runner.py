"""The ``fabric-openshell`` runner, on a stand-in for NeMo Fabric and its OpenShell provider."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fabric_testing import CLAUDE, CODEX, OPENCODE, inputs, settings
from nemo_fabric import Fabric, FabricConfig, FabricRuntimeError, RunResult

from m3_core import Outcome, Task
from m3_worker.fabric import FabricOpenShellRunner
from m3_worker.tasks import CodeTask


def result(**fields: Any) -> RunResult:
    """Fabric's result of one invocation."""
    return RunResult.from_mapping(
        {
            "agent_name": "m3-task",
            "harness": "claude",
            "adapter_kind": "python",
            "adapter_id": CLAUDE,
            "runtime_id": "runtime-1",
            "invocation_id": "invocation-1",
            "request_id": "request-1",
            **fields,
        }
    )


class Sandboxes:
    """Stands in for Fabric: keeps the steps of a run, and fails or waits where a test says.

    It is the runtime of its own sandbox too, so ``invoke`` and ``stop`` are here.
    """

    def __init__(self) -> None:
        self.steps: list[str] = []
        self.configs: list[FabricConfig] = []
        self.inputs: list[str] = []
        self.failures: dict[str, Exception] = {}
        self.result = result(status="succeeded", output={"response": "The test is steady."})
        self.invoking = asyncio.Event()
        self.waits = False
        """Whether ``invoke`` waits until the run is ended from outside."""

    def _step(self, name: str) -> None:
        self.steps.append(name)
        if name in self.failures:
            raise self.failures[name]

    async def prepare_environment(self, config: FabricConfig) -> str:
        self._step("prepare")
        self.configs.append(config)
        return "the-sandbox"

    async def start_runtime_in(self, config: FabricConfig, environment: str) -> Sandboxes:
        assert environment == "the-sandbox"
        self._step("start")
        return self

    async def invoke(self, *, input: str) -> RunResult:
        self._step("invoke")
        self.inputs.append(input)
        self.invoking.set()
        if self.waits:
            await asyncio.Event().wait()
        return self.result

    async def stop(self) -> None:
        # A real stop takes a moment, and the release must wait for it.
        await asyncio.sleep(0)
        self._step("stop")

    async def release_environment(self, environment: str) -> None:
        assert environment == "the-sandbox"
        self._step("release")


def in_an_hour() -> datetime:
    return datetime.now(UTC) + timedelta(hours=1)


def task(**changed: Any) -> Task:
    return Task(id="6f1c0d4e", inputs={**inputs(), **changed}, deadline=in_an_hour())


@pytest.fixture
def sandboxes() -> Sandboxes:
    return Sandboxes()


@pytest.fixture
def runner(tmp_path: Path, sandboxes: Sandboxes) -> FabricOpenShellRunner:
    return FabricOpenShellRunner(settings(tmp_path), fabric=cast(Fabric, sandboxes))


async def test_a_task_runs_in_a_sandbox_of_its_own_which_ends_with_it(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(result={"response": "The test is steady.", "usage": None})
    assert sandboxes.steps == ["prepare", "start", "invoke", "stop", "release"]
    assert sandboxes.inputs == [
        "Repository: https://github.com/the-guish/m3-factory\n"
        "Base branch: main\n\n"
        "Make the flaky test steady."
    ]


@pytest.mark.parametrize(
    ("adapter_id", "provider", "image"),
    [(CLAUDE, "anthropic", "a"), (CODEX, "openai", "b"), (OPENCODE, "openai", "c")],
)
async def test_each_task_runs_on_the_harness_it_names(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes, adapter_id: str, provider: str, image: str
) -> None:
    named = Task(id="6f1c0d4e", inputs=inputs(adapter_id, provider), deadline=in_an_hour())
    assert (await runner.run(named, in_an_hour())).error is None
    [config] = sandboxes.configs
    assert config.harness is not None and config.environment is not None
    assert config.harness.adapter_id == adapter_id
    assert config.environment.settings["image"] == f"sha256:{image * 64}"
    assert config.metadata.name == "m3-task-6f1c0d4e"


async def test_the_tasks_effort_reaches_the_harness(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    chosen = task(harness={"adapter_id": CLAUDE, "settings": {"reasoning_effort": "xhigh"}})
    await runner.run(chosen, in_an_hour())
    [config] = sandboxes.configs
    assert config.harness is not None
    assert config.harness.settings == {
        "permission_mode": "bypassPermissions",
        "reasoning_effort": "xhigh",
    }


async def test_the_run_has_the_time_left_to_the_deadline(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    await runner.run(task(), datetime.now(UTC) + timedelta(minutes=15))
    [config] = sandboxes.configs
    assert config.runtime.timeout_seconds is not None
    assert 890 < config.runtime.timeout_seconds <= 900


async def test_the_usage_comes_with_the_response(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.result = result(
        status="succeeded",
        output={"response": "Done."},
        usage={"input_tokens": 1200, "output_tokens": 340, "cost_usd": 0.02},
    )
    outcome = await runner.run(task(), in_an_hour())
    assert outcome.result == {
        "response": "Done.",
        "usage": {"input_tokens": 1200, "output_tokens": 340, "cost_usd": 0.02, "metadata": {}},
    }


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"kind": "review"}, "the task's inputs are refused: kind: Input should be 'code'"),
        (
            {"harness": {"adapter_id": "nvidia.fabric.hermes"}},
            "harness.adapter_id=nvidia.fabric.hermes: this worker runs no such harness.",
        ),
        (
            {"model": {"provider": "openai", "model": "a-model"}},
            "model.provider=openai: nvidia.fabric.claude reaches no such provider here.",
        ),
        (
            {"harness": {"adapter_id": CLAUDE, "settings": {"reasoning_effort": "ultra"}}},
            "the harness refuses the task: harness.settings.reasoning_effort: is not one of",
        ),
    ],
)
async def test_a_refused_task_gets_no_sandbox(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes, changed: dict[str, Any], said: str
) -> None:
    outcome = await runner.run(task(**changed), in_an_hour())
    assert outcome.error is not None and outcome.error.startswith(said)
    assert sandboxes.steps == []


async def test_an_effort_on_opencode_is_refused(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    asked = Task(
        id="6f1c0d4e",
        inputs=inputs(OPENCODE, "openai", reasoning_effort="high"),
        deadline=in_an_hour(),
    )
    outcome = await runner.run(asked, in_an_hour())
    assert outcome.error == (
        "the harness refuses the task: harness.settings.reasoning_effort: "
        "is not declared by the adapter settings schema"
    )
    assert sandboxes.steps == []


async def test_a_failed_run_becomes_the_tasks_error(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.result = result(
        status="failed",
        error={
            "stage": "invoke",
            "code": "timeout",
            "message": "the invocation passed its deadline",
            "retryable": False,
        },
    )
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(error="timeout: the invocation passed its deadline")
    assert sandboxes.steps[-2:] == ["stop", "release"]


async def test_a_run_that_ends_without_an_error_says_how_it_ended(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.result = result(status="cancelled")
    assert await runner.run(task(), in_an_hour()) == Outcome(error="the run ended as cancelled")


async def test_a_gateway_that_makes_no_sandbox_is_the_tasks_error(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.failures["prepare"] = FabricRuntimeError(
        "environment provider `openshell` failed during `prepare` (connect)",
        stage="environment_prepare",
    )
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(
        error="fabric, at environment_prepare: "
        "environment provider `openshell` failed during `prepare` (connect)"
    )
    assert sandboxes.steps == ["prepare"]


async def test_a_harness_that_does_not_start_leaves_no_sandbox(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.failures["start"] = FabricRuntimeError("the adapter did not start", stage="start")
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(error="fabric, at start: the adapter did not start")
    assert sandboxes.steps == ["prepare", "start", "release"]


async def test_a_runtime_that_does_not_stop_still_loses_its_sandbox(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes, caplog: pytest.LogCaptureFixture
) -> None:
    sandboxes.failures["stop"] = FabricRuntimeError("the runtime is busy", stage="stop")
    sandboxes.failures["release"] = FabricRuntimeError("the gateway is gone", stage="release")
    outcome = await runner.run(task(), in_an_hour())
    assert outcome.error is None
    assert sandboxes.steps == ["prepare", "start", "invoke", "stop", "release"]
    assert "the runtime did not stop: the runtime is busy" in caplog.text
    assert "the sandbox was not released, and may be left behind" in caplog.text


async def test_a_task_past_its_deadline_gets_no_sandbox(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    outcome = await runner.run(task(), datetime.now(UTC) - timedelta(seconds=1))
    assert outcome == Outcome(error="deadline")
    assert sandboxes.steps == []


async def test_the_deadline_ends_the_run_and_its_sandbox(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.waits = True
    outcome = await runner.run(task(), datetime.now(UTC) + timedelta(seconds=0.05))
    assert outcome == Outcome(error="deadline")
    assert sandboxes.steps == ["prepare", "start", "invoke", "stop", "release"]


async def test_a_cancelled_run_ends_its_sandbox_before_it_goes(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.waits = True
    run = asyncio.create_task(runner.run(task(), in_an_hour()))
    await sandboxes.invoking.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert sandboxes.steps == ["prepare", "start", "invoke", "stop", "release"]


async def test_a_run_cancelled_twice_still_ends_its_sandbox(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    sandboxes.waits = True
    run = asyncio.create_task(runner.run(task(), in_an_hour()))
    await sandboxes.invoking.wait()
    run.cancel()
    # The second cancel comes while the sandbox is closing, as when the worker's process ends.
    await asyncio.sleep(0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    for _ in range(5):
        await asyncio.sleep(0)
    assert sandboxes.steps == ["prepare", "start", "invoke", "stop", "release"]


async def test_a_code_task_runs_without_a_task_of_the_queue(
    runner: FabricOpenShellRunner, sandboxes: Sandboxes
) -> None:
    outcome = await runner.run_code(CodeTask.from_inputs(inputs()), in_an_hour())
    assert outcome.error is None
    [config] = sandboxes.configs
    assert config.metadata.name == "m3-task"
