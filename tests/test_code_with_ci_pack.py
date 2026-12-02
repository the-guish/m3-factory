"""examples/extensions: the pack multi-review's flow code_with_ci, in neorc's cluster.

neorc's cluster runs in this process, with one code location that holds the executables of
multi-review-functions and m3-factory's handlers. The code worker's runners are the test's: one
for the code tasks, which opens a draft, and one for the agent that reads CI.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from neorc_core import RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import close_runner, runner_names, use_runner

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "extensions"
PACKS = EXAMPLE / "packs"
PACK = PACKS / "multi-review"
EXECUTABLES = PACK / "workers" / "multi-review-functions" / "executables"
CODE_WORKER = EXAMPLE / "code-worker"
DRAFT = "https://github.com/acme/web/pull/9"
INPUTS: dict[str, JsonValue] = {
    "repository": "acme/web",
    "base_branch": "main",
    "branch": "m3/healthz",
    "prompt": "Add a health endpoint at /healthz, with a test.",
    "harness": "nvidia.fabric.claude",
    "model_provider": "anthropic",
    "model": "claude-opus-5-5",
    "reasoning_effort": "high",
    "deadline": {"$datetime": datetime(2100, 1, 1, tzinfo=UTC).isoformat()},
    "runner": "",
}

sys.path.insert(0, str(PACK / "runners"))


def _image_env() -> dict[str, str]:
    text = (CODE_WORKER / "Dockerfile").read_text().replace("\\\n", " ")
    line = next(line for line in text.splitlines() if line.startswith("ENV "))
    return dict(part.split("=", 1) for part in line.split()[1:])


FAILED = {
    "state": "failed",
    "summary": "tests failed.",
    "failures": [{"check": "pytest", "detail": "test_healthz: 404 != 200"}],
}
PASSED = {"state": "passed", "summary": "All green.", "failures": []}


class CodeAgent(Runner):
    """The code worker: keeps each code task, and opens the draft of the first."""

    def __init__(self) -> None:
        self.tasks: list[dict[str, Any]] = []

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.tasks.append(dict(task.inputs))
        return Outcome(
            result={
                "response": {"summary": "done"},
                "pull_requests": [{"repository": "acme/web", "branch": "m3/healthz", "url": DRAFT}],
            }
        )


class CiAgent(Runner):
    """The agent that reads CI: answers each question with the next of its verdicts."""

    def __init__(self, *verdicts: dict[str, Any]) -> None:
        self.verdicts = list(verdicts)
        self.asked: list[dict[str, Any]] = []

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.asked.append(dict(task.inputs))
        return Outcome(result={"response": self.verdicts.pop(0), "usage": None})


@pytest.fixture(autouse=True)
def no_runner() -> Iterator[None]:
    use_runner(None)
    use_runner(None, "stand-in-agent")
    yield
    use_runner(None)
    use_runner(None, "stand-in-agent")


@pytest.fixture
async def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalCluster]:
    code = tmp_path / "neorc-code"
    shutil.copytree(ROOT / "components" / "worker-neorc" / "neorc-code", code)
    shutil.copytree(EXECUTABLES, code / "executables")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("M3_RUNNERS", _image_env()["M3_RUNNERS"])
    monkeypatch.setenv("M3_RUNNER_PACKS", str(PACKS))
    monkeypatch.setenv("M3_RUNNER", "receipt")
    monkeypatch.setenv("CODE_CI_AGENT", "stand-in-agent")
    monkeypatch.delitem(sys.modules, "m3_tasks", raising=False)
    async with LocalCluster(code_location=code, poll_timeout=0.5) as cluster:
        await cluster.upload(ROOT / "components" / "worker-neorc" / "flows")
        await cluster.upload(PACK / "flows")
        await cluster.start()
        yield cluster
    await close_runner()
    sys.modules.pop("m3_tasks", None)


async def test_ci_that_passes_at_once_needs_no_fix(cluster: LocalCluster) -> None:
    code, ci = CodeAgent(), CiAgent(PASSED)
    use_runner(code)
    use_runner(ci, "stand-in-agent")

    run = await cluster.run("code_with_ci", INPUTS, timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    output: Any = run.output
    assert output["pull_request"] == DRAFT
    assert output["rounds"] == 1
    assert output["fixes"] == 0
    assert "Passed after 1 round(s), with 0 fix(es)." in output["report"]
    [implement] = code.tasks
    assert implement["repositories"] == [{"name": "acme/web", "base_branch": "main"}]
    assert implement["branch"] == "m3/healthz"
    assert implement["prompt"] == INPUTS["prompt"]
    assert implement["harness"] == {
        "adapter_id": "nvidia.fabric.claude",
        "settings": {"reasoning_effort": "high"},
    }
    # The agent that reads CI is the task's own, on the draft.
    [asked] = ci.asked
    assert asked["pull_request"] == DRAFT
    assert asked["model"] == {"provider": "anthropic", "model": "claude-opus-5-5"}
    assert set(asked["answer_schema"]["required"]) == {"state", "summary", "failures"}


async def test_failing_ci_gets_a_fix_on_the_same_branch_until_it_passes(
    cluster: LocalCluster,
) -> None:
    code, ci = CodeAgent(), CiAgent(FAILED, FAILED, PASSED)
    use_runner(code)
    use_runner(ci, "stand-in-agent")

    run = await cluster.run("code_with_ci", INPUTS, timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    output: Any = run.output
    assert output["rounds"] == 3
    assert output["fixes"] == 2
    assert [check["state"] for check in output["checks"]] == ["failed", "failed", "passed"]
    implement, *fixes = code.tasks
    assert len(fixes) == 2
    for fix in fixes:
        # On the draft's own branch, so the worker pushes over it.
        assert fix["repositories"] == [{"name": "acme/web", "base_branch": "m3/healthz"}]
        assert fix["branch"] == "m3/healthz"
        assert INPUTS["prompt"] in fix["prompt"]
        assert DRAFT in fix["prompt"]
        assert isinstance(fix["prompt"], str)
    assert implement["prompt"] == INPUTS["prompt"]


async def test_a_run_whose_ci_never_passes_fails_after_five_rounds(cluster: LocalCluster) -> None:
    code, ci = CodeAgent(), CiAgent(*[FAILED] * 10)
    use_runner(code)
    use_runner(ci, "stand-in-agent")

    run = await cluster.run("code_with_ci", INPUTS, timeout=120)

    assert run.status is RunStatus.FAILED
    assert len(ci.asked) == 5


@pytest.mark.parametrize("state", ["no_checks", "timeout"])
async def test_ci_with_no_verdict_fails_the_run(cluster: LocalCluster, state: str) -> None:
    use_runner(CodeAgent())
    use_runner(CiAgent({"state": state, "summary": "none.", "failures": []}), "stand-in-agent")

    run = await cluster.run("code_with_ci", INPUTS, timeout=60)

    assert run.status is RunStatus.FAILED


async def test_a_code_task_with_no_draft_fails_the_run(cluster: LocalCluster) -> None:
    class NoDraft(Runner):
        async def run(self, task: Task, deadline: datetime) -> Outcome:
            return Outcome(result={"response": {}, "pull_requests": []})

    use_runner(NoDraft())
    use_runner(CiAgent(PASSED), "stand-in-agent")

    run = await cluster.run("code_with_ci", INPUTS, timeout=60)

    assert run.status is RunStatus.FAILED


def _run(name: str, given: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [EXECUTABLES / name], input=json.dumps(given), capture_output=True, text=True
    )


def test_ci_state_and_exit_read_the_last_check() -> None:
    checks = [FAILED, PASSED]

    assert json.loads(_run("ci-state", {"checks": checks}).stdout) == "passed"
    assert json.loads(_run("ci-passed", {"checks": checks}).stdout) is True
    assert json.loads(_run("ci-state", {"checks": checks[:1]}).stdout) == "failed"
    assert json.loads(_run("ci-passed", {"checks": checks[:1]}).stdout) is False


def test_the_pack_brings_the_ci_runner() -> None:
    offered = runner_names(
        {"M3_RUNNERS": _image_env()["M3_RUNNERS"], "M3_RUNNER_PACKS": str(PACKS)}
    )

    assert offered["code-ci-check"] == "code_ci:CodeCiCheck"
