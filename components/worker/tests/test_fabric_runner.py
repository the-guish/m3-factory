"""A task's whole run, on real git: a folder of this machine is the sandbox, another is GitHub.

The agent alone is a stand-in: a function that does in the workspace what a harness would.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fabric_testing import (
    CLAUDE,
    CODEX,
    DONE,
    OPENCODE,
    Agent,
    GitHub,
    LocalSandbox,
    code,
    git,
    keeps_state,
    result,
    review,
    session_ref,
    settings,
    use_catalog,
)
from nemo_fabric import FabricConfig, FabricRuntimeError, RunResult, SessionRef

from m3_core import Outcome, Task
from m3_worker import fabric
from m3_worker.answers import CODE_ANSWER, REVIEW_ANSWER, structured_answer
from m3_worker.fabric import FabricOpenShellRunner
from m3_worker.tasks import from_inputs

PREPARE = "m3-factory/scripts/prepare.sh"
TESTS = "m3-factory/scripts/tests.sh"

SCRIPTS = {
    "README.md": "m3-factory\n",
    ".gitignore": ".venv/\n",
    # Each step leaves a line in the workspace, so a test reads their order.
    "scripts/prepare.sh": (
        "#!/bin/sh\necho prepared >> steps.log\n"
        "[ -d m3-factory/.venv ] || { mkdir m3-factory/.venv; echo made >> venvs.log; }\n"
    ),
    "scripts/tests.sh": "#!/bin/sh\necho tested >> steps.log\n",
    "scripts/red.sh": "#!/bin/sh\necho 2 failed >&2\nexit 1\n",
    "scripts/slow.sh": "#!/bin/sh\nsleep 30\n",
}


def workspace_of(config: FabricConfig) -> Path:
    assert config.environment is not None
    return Path(str(config.environment.workspace))


def answer(**fields: Any) -> RunResult:
    """A run that succeeded, with these fields as the agent's answer: one JSON object."""
    return result(status="succeeded", output={"response": json.dumps(fields)})


def commits(changes: dict[str, str], summary: str = "I steadied the test.") -> Agent:
    """An agent that writes these files, by their path in the workspace, and commits them."""

    async def agent(config: FabricConfig, text: str) -> RunResult:
        workspace = workspace_of(config)
        with (workspace / "steps.log").open("a") as steps:
            steps.write("agent\n")
        for path, content in changes.items():
            (workspace / path).write_text(content)
        for folder in sorted({path.split("/", 1)[0] for path in changes}):
            git(workspace / folder, "add", "--all")
            git(workspace / folder, "commit", "--quiet", "--message", "Steady the flaky test")
        return answer(summary=summary)

    return agent


def in_an_hour() -> datetime:
    return datetime.now(UTC) + timedelta(hours=1)


def task(inputs: dict[str, Any] | None = None, **changed: Any) -> Task:
    return Task(id="6f1c0d4e", inputs={**(inputs or code()), **changed}, deadline=in_an_hour())


@pytest.fixture
def github(tmp_path: Path) -> Iterator[GitHub]:
    github = GitHub(tmp_path / "github")
    github.repository("the-guish/m3-factory", SCRIPTS)
    github.repository("the-guish/fa1", {"README.md": "fa1\n"})
    yield github
    github.close()


@pytest.fixture
def sandbox(tmp_path: Path) -> LocalSandbox:
    return LocalSandbox(tmp_path / "sandbox")


@pytest.fixture
def runner(
    tmp_path: Path, github: GitHub, sandbox: LocalSandbox, monkeypatch: pytest.MonkeyPatch
) -> FabricOpenShellRunner:
    """A runner whose harnesses resume no session: they keep no state."""
    use_catalog(monkeypatch)
    return FabricOpenShellRunner(settings(tmp_path, github), workspaces=2, sandbox=sandbox)


# A code task.


async def test_a_code_task_ends_in_a_draft_pull_request(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(
        result={
            "response": {"summary": "I steadied the test."},
            "usage": None,
            "pull_requests": [
                {
                    "repository": "the-guish/m3-factory",
                    "branch": "m3/task-6f1c0d4e",
                    "url": "https://github.com/the-guish/m3-factory/pull/1",
                }
            ],
            "uncommitted": [],
            "failed": [],
        }
    )
    pushed = github.read("the-guish/m3-factory", "m3/task-6f1c0d4e", "README.md")
    assert pushed == "m3-factory, steadier"
    [opened] = github.opened
    assert opened["draft"] is True
    assert (opened["title"], opened["base"], opened["body"]) == (
        "Steady the flaky test",
        "main",
        "I steadied the test.",
    )


async def test_the_agent_starts_in_its_workspace_after_the_two_executables(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    sandbox.agent = commits({})
    asked = task(prepare_env_exec=PREPARE, run_tests_exec=TESTS)
    assert (await runner.run(asked, in_an_hour())).error is None
    workspace = Path(sandbox.home) / "workspaces/workspace-1"
    assert (workspace / "steps.log").read_text() == "prepared\ntested\nagent\n"
    [config] = sandbox.configs
    assert workspace_of(config) == workspace
    assert config.metadata.name == "m3-task-6f1c0d4e"
    assert sandbox.inputs == [
        f"You work in the folder {workspace}. Each repository below is a folder there, "
        "on a branch of this task.\n\n"
        "- the-guish/m3-factory: the folder m3-factory, on the branch m3/task-6f1c0d4e, "
        "from main\n\n"
        f"The tests passed before you started. {TESTS} runs them, from {workspace}.\n\n"
        "Commit your work on those branches. Do not push: the worker pushes each branch and "
        "opens its draft pull request.\n\n"
        f"{CODE_ANSWER}\n\n"
        "Make the flaky test steady."
    ]


@pytest.mark.parametrize(
    ("adapter_id", "provider"), [(CLAUDE, "anthropic"), (CODEX, "openai"), (OPENCODE, "openai")]
)
async def test_each_task_runs_on_the_harness_it_names(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, adapter_id: str, provider: str
) -> None:
    assert (await runner.run(task(code(adapter_id, provider)), in_an_hour())).error is None
    [config] = sandbox.configs
    assert config.harness is not None
    assert config.harness.adapter_id == adapter_id
    assert config.models["default"].provider == provider


async def test_the_tasks_effort_reaches_the_harness(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    await runner.run(task(code(reasoning_effort="xhigh")), in_an_hour())
    [config] = sandbox.configs
    assert config.harness is not None
    assert config.harness.settings == {
        "permission_mode": "bypassPermissions",
        "reasoning_effort": "xhigh",
    }


async def test_a_task_of_two_repositories_gets_a_draft_for_each_one_with_commits(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    both = code()
    both["repositories"].append({"name": "the-guish/fa1", "base_branch": "main"})
    sandbox.agent = commits({"m3-factory/README.md": "one\n", "fa1/README.md": "two\n"})
    outcome = await runner.run(task(both), in_an_hour())
    assert isinstance(outcome.result, dict)
    assert [opened["repository"] for opened in github.opened] == [
        "the-guish/m3-factory",
        "the-guish/fa1",
    ]
    assert outcome.result["pull_requests"] == [
        {
            "repository": "the-guish/m3-factory",
            "branch": "m3/task-6f1c0d4e",
            "url": "https://github.com/the-guish/m3-factory/pull/1",
        },
        {
            "repository": "the-guish/fa1",
            "branch": "m3/task-6f1c0d4e",
            "url": "https://github.com/the-guish/fa1/pull/2",
        },
    ]
    assert github.read("the-guish/fa1", "m3/task-6f1c0d4e", "README.md") == "two"

    # A repository that the agent left alone gets no pull request.
    sandbox.agent = commits({"fa1/README.md": "three\n"})
    again = await runner.run(Task(id="77aa", inputs=both, deadline=in_an_hour()), in_an_hour())
    found: Any = again.result
    assert [opened["repository"] for opened in found["pull_requests"]] == ["the-guish/fa1"]


async def test_an_agent_that_commits_nothing_opens_no_pull_request(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    async def edits_only(config: FabricConfig, text: str) -> RunResult:
        (workspace_of(config) / "m3-factory/README.md").write_text("edited, not committed\n")
        return answer(summary="I found nothing to fix.")

    sandbox.agent = edits_only
    outcome = await runner.run(task(), in_an_hour())
    assert outcome.result == {
        "response": {"summary": "I found nothing to fix."},
        "usage": None,
        "pull_requests": [],
        "uncommitted": ["the-guish/m3-factory"],
        "failed": [],
    }
    assert github.opened == []
    assert github.branches("the-guish/m3-factory") == ["main"]


async def test_a_draft_that_fails_keeps_the_drafts_that_opened(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    both = code()
    both["repositories"].append({"name": "the-guish/fa1", "base_branch": "main"})
    sandbox.agent = commits({"m3-factory/README.md": "one\n", "fa1/README.md": "two\n"})
    github.down = {"the-guish/fa1"}
    outcome = await runner.run(task(both), in_an_hour())
    found: Any = outcome.result
    # The first draft is open on GitHub, so the result names it beside the failure.
    assert outcome.error is None
    assert [opened["url"] for opened in found["pull_requests"]] == [
        "https://github.com/the-guish/m3-factory/pull/1"
    ]
    [failure] = found["failed"]
    assert failure["repository"] == "the-guish/fa1"
    assert failure["branch"] == "m3/task-6f1c0d4e"
    assert "could not POST" in failure["error"]


async def test_a_task_whose_every_draft_fails_ends_with_the_failure(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "one\n"})
    github.down = {"the-guish/m3-factory"}
    outcome = await runner.run(task(), in_an_hour())
    assert outcome.result is None
    assert outcome.error is not None
    assert outcome.error.startswith("the-guish/m3-factory: the worker could not POST")


async def test_a_code_task_keeps_time_for_its_drafts(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    await runner.run(task(), datetime.now(UTC) + timedelta(minutes=15))
    [config] = sandbox.configs
    # The agent ends before the deadline, by the time that the pushes and the drafts take.
    assert config.runtime.timeout_seconds is not None
    assert 830 < config.runtime.timeout_seconds <= 900 - fabric.PUBLISH_SECONDS

    # A review has nothing to push, and its agent takes all the time.
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    sandbox.configs.clear()
    await runner.run(task(review()), datetime.now(UTC) + timedelta(minutes=15))
    [config] = sandbox.configs
    assert config.runtime.timeout_seconds is not None
    assert 890 < config.runtime.timeout_seconds <= 900


async def test_a_code_task_with_no_time_for_its_drafts_does_not_start(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    outcome = await runner.run(task(), datetime.now(UTC) + timedelta(seconds=20))
    assert outcome == Outcome(error="deadline")
    assert sandbox.starts == 0


# The agent's answer.


def answers(*responses: str) -> Agent:
    """An agent that answers these texts, one each time that it is asked."""
    left = iter(responses)

    async def agent(config: FabricConfig, text: str) -> RunResult:
        return result(status="succeeded", output={"response": next(left)})

    return agent


async def test_an_agent_whose_answer_is_refused_is_asked_once_more(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    sandbox.agent = answers("I steadied the test.", '{"summary": "I steadied the test."}')
    outcome = await runner.run(task(), in_an_hour())
    assert outcome.result == {
        "response": {"summary": "I steadied the test."},
        "usage": None,
        "pull_requests": [],
        "uncommitted": [],
        "failed": [],
    }
    assert sandbox.inputs[1:] == [
        'Your answer is refused: it is no JSON. It began: "I steadied the test.". ' + CODE_ANSWER
    ]
    # One run: the same harness answered twice.
    assert len(sandbox.configs) == 1


async def test_a_second_answer_that_is_refused_fails_the_task(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    works = commits({"m3-factory/README.md": "m3-factory, steadier\n"})

    async def never_json(config: FabricConfig, text: str) -> RunResult:
        if len(sandbox.inputs) == 1:
            await works(config, text)
        return result(status="succeeded", output={"response": "Done, as asked."})

    sandbox.agent = never_json
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(
        error='the agent\'s answer is refused: it is no JSON. It began: "Done, as asked."'
    )
    assert len(sandbox.inputs) == 2
    # The task failed. So the worker pushed no branch, and opened no draft.
    assert github.opened == []
    assert "m3/task-6f1c0d4e" not in github.branches("the-guish/m3-factory")


async def test_a_code_tasks_answer_without_a_summary_is_asked_for_one(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    sandbox.agent = answers(
        '{"Anthropic API": "ok"}', '{"summary": "The check.", "Anthropic API": "ok"}'
    )
    outcome = await runner.run(task(), in_an_hour())
    found: Any = outcome.result
    assert found["response"] == {"summary": "The check.", "Anthropic API": "ok"}
    assert sandbox.inputs[1] == (
        'Your answer is refused: it holds no "summary" with text. ' + CODE_ANSWER
    )


async def test_a_review_takes_a_json_object_and_asks_again_for_one(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    sandbox.agent = answers("It lacks a date.", '{"review": "It lacks a date."}')
    outcome = await runner.run(task(review()), in_an_hour())
    # A review's answer needs no summary.
    assert outcome == Outcome(result={"response": {"review": "It lacks a date."}, "usage": None})
    assert sandbox.inputs[1] == (
        'Your answer is refused: it is no JSON. It began: "It lacks a date.". ' + REVIEW_ANSWER
    )


async def test_a_run_that_failed_is_not_asked_again(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    async def fails(config: FabricConfig, text: str) -> RunResult:
        return result(
            status="failed",
            error={"stage": "invoke", "code": "claude_process_failed", "message": "exit 1"},
        )

    sandbox.agent = fails
    outcome = await runner.run(task(), in_an_hour())
    assert outcome == Outcome(error="claude_process_failed: exit 1")
    assert len(sandbox.inputs) == 1


# The executables.


async def test_red_tests_fail_the_task_before_its_agent_starts(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    asked = task(prepare_env_exec=PREPARE, run_tests_exec="m3-factory/scripts/red.sh")
    outcome = await runner.run(asked, in_an_hour())
    assert outcome == Outcome(error="run_tests_exec ended with 1: 2 failed")
    assert sandbox.inputs == []
    workspace = Path(sandbox.home) / "workspaces/workspace-1"
    assert (workspace / "steps.log").read_text() == "prepared\n"


async def test_a_failed_setup_fails_the_task_before_its_tests(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    asked = task(prepare_env_exec="m3-factory/scripts/red.sh", run_tests_exec=TESTS)
    outcome = await runner.run(asked, in_an_hour())
    assert outcome == Outcome(error="prepare_env_exec ended with 1: 2 failed")
    assert sandbox.inputs == []
    assert not (Path(sandbox.home) / "workspaces/workspace-1/steps.log").exists()


async def test_an_executable_that_the_workspace_lacks_fails_the_task(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    outcome = await runner.run(task(run_tests_exec="m3-factory/scripts/none.sh"), in_an_hour())
    assert outcome.error is not None
    assert sandbox.inputs == []


async def test_what_a_task_set_up_stays_for_the_next_task_in_its_workspace(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "changed\n"})
    for number in ("1", "2"):
        asked = Task(
            id=number,
            inputs={**code(), "prepare_env_exec": PREPARE, "run_tests_exec": TESTS},
            deadline=in_an_hour(),
        )
        assert (await runner.run(asked, in_an_hour())).error is None
    workspace = Path(sandbox.home) / "workspaces/workspace-1"
    # Both tasks ran in the one workspace, and the second found the first's environment.
    assert (workspace / "steps.log").read_text() == "prepared\ntested\nagent\n" * 2
    assert (workspace / "venvs.log").read_text() == "made\n"
    assert not (Path(sandbox.home) / "workspaces/workspace-2").exists()
    assert sandbox.starts == 2


# A review task.


async def test_a_review_task_ends_with_the_review(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    seen: list[str] = []

    async def reviews(config: FabricConfig, text: str) -> RunResult:
        seen.append((workspace_of(config) / "m3-factory/CHANGES.md").read_text())
        return answer(review="The changelog lacks a date.")

    sandbox.agent = reviews
    asked = task(review(), prepare_env_exec=PREPARE, run_tests_exec=TESTS)
    outcome = await runner.run(asked, in_an_hour())
    assert outcome == Outcome(
        result={"response": {"review": "The changelog lacks a date."}, "usage": None}
    )
    # The agent read the pull request's head, and the worker pushed and opened nothing.
    assert seen == ["0.2\n"]
    assert github.opened == []
    assert "m3/task-6f1c0d4e" not in github.branches("the-guish/m3-factory")
    workspace = Path(sandbox.home) / "workspaces/workspace-1"
    assert sandbox.inputs == [
        "Review the pull request https://github.com/the-guish/m3-factory/pull/7: "
        "Add the changelog\n\n"
        f"Its head is checked out in the folder m3-factory, in {workspace}. "
        "Its base is the branch origin/main.\n\n"
        f"Nothing of the pull request has run. From {workspace}, "
        f"{PREPARE} sets the workspace up, and {TESTS} runs the tests. "
        "Run them when the review needs them.\n\n"
        f"Change no file. {REVIEW_ANSWER}"
    ]
    # The worker ran neither executable: they are the pull request's own code.
    assert not (workspace / "steps.log").exists()


async def test_a_review_starts_its_agent_whatever_the_pull_requests_tests_do(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    red = task(review(), run_tests_exec="m3-factory/scripts/red.sh")
    outcome = await runner.run(red, in_an_hour())
    # Red tests fail a code task. A review leaves them to its agent.
    assert outcome == Outcome(result={"response": {"summary": "Done."}, "usage": None})
    assert len(sandbox.inputs) == 1


async def test_a_review_without_executables_names_none(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    await runner.run(task(review()), in_an_hour())
    assert "Nothing of the pull request has run" not in sandbox.inputs[0]


# What takes no workspace, and what frees one.


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"kind": "note"}, "the task's inputs are refused: "),
        (
            {"repositories": [{"name": "the-guish/robinauts", "base_branch": "main"}]},
            "the-guish/robinauts: this worker keeps no clone of this repository. "
            "It keeps: the-guish/fa1, the-guish/m3-factory.",
        ),
        (
            {"harness": {"adapter_id": "nvidia.fabric.hermes"}},
            "harness.adapter_id=nvidia.fabric.hermes: this worker runs no such harness.",
        ),
        (
            {"harness": {"adapter_id": CLAUDE, "settings": {"reasoning_effort": "ultra"}}},
            "the harness refuses the task: harness.settings.reasoning_effort: is not one of",
        ),
        (
            {"harness": {"adapter_id": OPENCODE, "settings": {"reasoning_effort": "high"}}},
            "model.provider=anthropic: nvidia.fabric.opencode reaches no such provider here.",
        ),
    ],
)
async def test_a_refused_task_takes_no_workspace(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, changed: dict[str, Any], said: str
) -> None:
    outcome = await runner.run(task(**changed), in_an_hour())
    assert outcome.error is not None and outcome.error.startswith(said)
    assert sandbox.starts == 0


async def test_an_effort_on_opencode_is_refused(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    asked = task(code(OPENCODE, "openai", reasoning_effort="high"))
    outcome = await runner.run(asked, in_an_hour())
    assert outcome.error == (
        "the harness refuses the task: harness.settings.reasoning_effort: "
        "is not declared by the adapter settings schema"
    )
    assert sandbox.starts == 0


async def test_a_failed_agent_is_the_tasks_error_and_opens_no_pull_request(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    async def fails(config: FabricConfig, text: str) -> RunResult:
        return result(
            status="failed",
            error={"stage": "invoke", "code": "timeout", "message": "it took too long"},
        )

    sandbox.agent = fails
    assert await runner.run(task(), in_an_hour()) == Outcome(error="timeout: it took too long")
    assert github.opened == []


async def test_two_tasks_at_once_run_in_two_workspaces(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    both_in = asyncio.Event()

    async def waits_for_the_other(config: FabricConfig, text: str) -> RunResult:
        if len(sandbox.configs) == 2:
            both_in.set()
        await asyncio.wait_for(both_in.wait(), 20)
        return result(status="succeeded", output={"response": DONE})

    sandbox.agent = waits_for_the_other
    one = Task(id="1", inputs=code(), deadline=in_an_hour())
    two = Task(id="2", inputs=code(), deadline=in_an_hour())
    outcomes = await asyncio.gather(runner.run(one, in_an_hour()), runner.run(two, in_an_hour()))
    assert [outcome.error for outcome in outcomes] == [None, None]
    assert sorted(workspace_of(config).name for config in sandbox.configs) == [
        "workspace-1",
        "workspace-2",
    ]


async def test_a_task_past_its_deadline_takes_no_workspace(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    outcome = await runner.run(task(), datetime.now(UTC) - timedelta(seconds=1))
    assert outcome == Outcome(error="deadline")
    assert sandbox.starts == 0


async def test_the_deadline_ends_a_task_and_frees_its_workspace(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No time is kept for the drafts here, so the short deadline falls in the tests.
    monkeypatch.setattr(fabric, "PUBLISH_SECONDS", 0.0)
    slow = task(run_tests_exec="m3-factory/scripts/slow.sh")
    outcome = await runner.run(slow, datetime.now(UTC) + timedelta(seconds=3))
    assert outcome == Outcome(error="deadline")
    assert sandbox.inputs == []
    assert (await runner.run(task(), in_an_hour())).error is None
    assert workspace_of(sandbox.configs[0]).name == "workspace-1"


async def test_a_cancelled_task_frees_its_workspace(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    started = asyncio.Event()

    async def never_ends(config: FabricConfig, text: str) -> RunResult:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("the run was to be cancelled")

    sandbox.agent = never_ends
    run = asyncio.create_task(runner.run(task(), in_an_hour()))
    await started.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    sandbox.agent = commits({})
    assert (await runner.run(task(), in_an_hour())).error is None
    assert workspace_of(sandbox.configs[-1]).name == "workspace-1"


async def test_a_task_runs_without_a_task_of_the_queue(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    outcome = await runner.run_task(from_inputs(code()), in_an_hour())
    assert outcome.error is None
    [config] = sandbox.configs
    assert config.metadata.name.startswith("m3-task-")


async def test_the_sandbox_ends_as_the_runner_closes(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    await runner.run(task(), in_an_hour())
    assert not sandbox.closed
    await runner.close()
    assert sandbox.closed


# A review task with a question and an answer's schema.

TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {"touches_security": {"type": "boolean"}},
    "required": ["touches_security"],
    "additionalProperties": False,
}
TRIAGE = "Does it touch authentication or roles?"


async def test_a_question_with_a_schema_runs_nothing_and_takes_a_fitting_answer(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    sandbox.agent = answers('{"touches_security": "maybe"}', '{"touches_security": false}')
    asked = {**review(), "prompt": TRIAGE, "answer_schema": TRIAGE_SCHEMA}

    outcome = await runner.run(task(asked, run_tests_exec=TESTS), in_an_hour())

    assert outcome == Outcome(result={"response": {"touches_security": False}, "usage": None})
    workspace = Path(sandbox.home) / "workspaces/workspace-1"
    assert sandbox.inputs[0] == (
        "The pull request https://github.com/the-guish/m3-factory/pull/7: Add the changelog\n\n"
        f"Its head is checked out in the folder m3-factory, in {workspace}. "
        "Its base is the branch origin/main.\n\n"
        f"{TRIAGE}\n\n"
        "Change no file, and run nothing of the pull request's: no tests, no scripts. "
        + structured_answer(TRIAGE_SCHEMA)
    )
    assert sandbox.inputs[1] == (
        "Your answer is refused: it does not fit the schema: touches_security: 'maybe' is not "
        "of type 'boolean'. " + structured_answer(TRIAGE_SCHEMA)
    )
    assert not (workspace / "steps.log").exists()


async def test_a_second_answer_off_the_schema_ends_the_task(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    sandbox.agent = answers('{"touches_security": 1}', '{"touches_security": 1}')
    asked = {**review(), "prompt": TRIAGE, "answer_schema": TRIAGE_SCHEMA}

    outcome = await runner.run(task(asked), in_an_hour())

    assert outcome.error == (
        "the agent's answer is refused: it does not fit the schema: "
        "touches_security: 1 is not of type 'boolean'"
    )


def test_a_schema_that_is_no_json_schema_refuses_the_task() -> None:
    with pytest.raises(Exception, match="answer_schema: Value error, not a JSON Schema"):
        from_inputs({**review(), "answer_schema": {"type": "thing"}})


# A task that continues an earlier task's branch.

FIRST = "m3/task-6f1c0d4e"


def continuing(branch: str = FIRST, **changed: Any) -> dict[str, Any]:
    """The inputs of a code task that continues ``branch`` of the-guish/m3-factory."""
    inputs = code()
    inputs["repositories"] = [
        {"name": "the-guish/m3-factory", "base_branch": "main", "branch": branch}
    ]
    return {**inputs, **changed}


def then(inputs: dict[str, Any], id: str = "77aa") -> Task:
    """A later task, with an id of its own."""
    return Task(id=id, inputs=inputs, deadline=in_an_hour())


async def test_a_task_continues_an_earlier_tasks_branch_and_keeps_its_pull_request(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub, tmp_path: Path
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    first = await runner.run(task(), in_an_hour())
    assert first.error is None
    seen: list[str] = []
    works = commits({"m3-factory/CHANGES.md": "steadier\n"}, summary="I added the changelog.")

    async def reads_then_works(config: FabricConfig, text: str) -> RunResult:
        seen.append((workspace_of(config) / "m3-factory/README.md").read_text())
        return await works(config, text)

    sandbox.agent = reads_then_works
    outcome = await runner.run(then(continuing()), in_an_hour())

    # The agent found the first task's work, and its commit went on top of it.
    assert seen == ["m3-factory, steadier\n"]
    assert github.read("the-guish/m3-factory", FIRST, "README.md") == "m3-factory, steadier"
    assert github.read("the-guish/m3-factory", FIRST, "CHANGES.md") == "steadier"
    bare = tmp_path / "github/remotes/the-guish/m3-factory.git"
    assert git(bare, "rev-list", "--count", f"main..{FIRST}") == "2"
    # The draft of the first task is the second's: GitHub opened no other.
    assert outcome.result == {
        "response": {"summary": "I added the changelog."},
        "usage": None,
        "pull_requests": [
            {
                "repository": "the-guish/m3-factory",
                "branch": FIRST,
                "url": "https://github.com/the-guish/m3-factory/pull/1",
            }
        ],
        "uncommitted": [],
        "failed": [],
    }
    assert len(github.opened) == 1
    assert sorted(github.branches("the-guish/m3-factory")) == [FIRST, "main"]
    workspace = Path(sandbox.home) / "workspaces/workspace-1"
    assert sandbox.inputs[-1].startswith(
        f"You work in the folder {workspace}. Each repository below is a folder there, "
        "on a branch of this task.\n\n"
        "- the-guish/m3-factory: the folder m3-factory, on the branch m3/task-77aa, "
        f"which continues {FIRST}, from main\n\n"
    )
    assert (
        "onto that other branch, without force, and keeps its pull request" in (sandbox.inputs[-1])
    )
    # The task's own branch is gone from the clone, and the continued one was never there.
    clone = Path(sandbox.home) / "repos/the-guish/m3-factory"
    assert git(clone, "branch", "--list", "m3/*") == ""


async def test_the_task_s_own_branch_tracks_the_branch_that_it_continues(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    await runner.run(task(), in_an_hour())
    tracked: list[str] = []

    async def asks_git(config: FabricConfig, text: str) -> RunResult:
        worktree = workspace_of(config) / "m3-factory"
        tracked.append(git(worktree, "rev-parse", "--abbrev-ref", "@{upstream}"))
        return answer(summary="Nothing to add.")

    sandbox.agent = asks_git
    await runner.run(then(continuing()), in_an_hour())
    assert tracked == [f"origin/{FIRST}"]


async def test_a_continued_task_that_commits_nothing_pushes_nothing(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    await runner.run(task(), in_an_hour())
    sandbox.agent = commits({})
    outcome = await runner.run(then(continuing()), in_an_hour())
    # The first task's commit is no commit of the second.
    found: Any = outcome.result
    assert found["pull_requests"] == []
    assert len(github.opened) == 1


async def test_a_continued_branch_that_moved_on_github_keeps_what_it_holds(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    await runner.run(task(), in_an_hour())
    works = commits({"m3-factory/CHANGES.md": "steadier\n"})

    async def a_person_pushes_meanwhile(config: FabricConfig, text: str) -> RunResult:
        github.commit("the-guish/m3-factory", FIRST, {"NOTES.md": "mine\n"}, "A person's note")
        return await works(config, text)

    sandbox.agent = a_person_pushes_meanwhile
    outcome = await runner.run(then(continuing()), in_an_hour())
    # The worker pushes a continued branch without force: the person's commit stays.
    assert outcome.error is not None
    assert outcome.error.startswith(f"the-guish/m3-factory: the worker could not push {FIRST}")
    assert github.read("the-guish/m3-factory", FIRST, "NOTES.md") == "mine"


async def test_a_branch_that_github_lacks_fails_the_task_before_its_agent(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    outcome = await runner.run(then(continuing("m3/task-none")), in_an_hour())
    assert outcome.error is not None
    assert outcome.error.startswith("the worker could not check the-guish/m3-factory out: ")
    assert outcome.error.endswith("m3/task-none is no branch of the repository on GitHub")
    assert sandbox.inputs == []


# The harness's session.


@pytest.fixture
def resumer(
    tmp_path: Path, github: GitHub, sandbox: LocalSandbox, monkeypatch: pytest.MonkeyPatch
) -> FabricOpenShellRunner:
    """A runner whose Claude adapter resumes sessions, and keeps its state."""
    use_catalog(monkeypatch, resuming=[CLAUDE])
    return FabricOpenShellRunner(settings(tmp_path, github), workspaces=2, sandbox=sandbox)


async def test_a_harness_that_keeps_no_state_leaves_no_session(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    outcome = await runner.run(task(), in_an_hour())
    assert isinstance(outcome.result, dict)
    assert "session" not in outcome.result
    [config] = sandbox.configs
    assert not keeps_state(config)
    assert config.metadata.name == "m3-task-6f1c0d4e"


async def test_a_harness_that_keeps_its_state_leaves_its_session_in_the_result(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    outcome = await resumer.run(task(), in_an_hour())
    [config] = sandbox.configs
    assert keeps_state(config)
    # An agent of its own: one runtime at a time holds an agent's state.
    agent = config.metadata.name
    assert agent.startswith("m3-task-6f1c0d4e-")
    found: Any = outcome.result
    assert found["session"] == {"agent": agent, "ref": session_ref("session-1")}
    assert found["pull_requests"][0]["branch"] == FIRST
    assert sandbox.resumed == [None]


async def test_a_follow_up_resumes_the_session_on_the_earlier_tasks_branch(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    sandbox.agent = commits({"m3-factory/README.md": "m3-factory, steadier\n"})
    first: Any = (await resumer.run(task(), in_an_hour())).result
    [drafted] = first["pull_requests"]

    sandbox.agent = commits({"m3-factory/CHANGES.md": "steadier\n"})
    follow_up = continuing(drafted["branch"], session=first["session"])
    outcome = await resumer.run(then(follow_up), in_an_hour())

    found: Any = outcome.result
    # The same agent, so the harness finds the state that it kept, and the same session.
    assert [config.metadata.name for config in sandbox.configs] == [first["session"]["agent"]] * 2
    assert sandbox.resumed == [None, SessionRef.from_mapping(session_ref("session-1"))]
    assert found["session"] == first["session"]
    assert found["pull_requests"] == first["pull_requests"]
    assert len(github.opened) == 1


async def test_a_review_resumes_a_session_too(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    first: Any = (await resumer.run(task(review()), in_an_hour())).result
    assert first["session"]["ref"] == session_ref("session-1")
    again = await resumer.run(then({**review(), "session": first["session"]}), in_an_hour())
    assert again.result == {
        "response": {"summary": "Done."},
        "usage": None,
        "session": first["session"],
    }
    assert sandbox.resumed[1] == SessionRef.from_mapping(session_ref("session-1"))


async def test_a_session_on_a_harness_that_resumes_none_is_refused(
    runner: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    session = {"agent": "m3-task-1-0a1b2c3d", "ref": session_ref()}
    outcome = await runner.run(task(session=session), in_an_hour())
    assert outcome.error == (
        "session: nvidia.fabric.claude resumes no session here. Its Fabric adapter declares no "
        "session_resume, or takes no runtime.keep_state."
    )
    assert sandbox.starts == 0


async def test_a_session_of_another_harness_is_refused(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    session = {"agent": "m3-task-1-0a1b2c3d", "ref": session_ref(adapter_id=CODEX)}
    outcome = await resumer.run(task(session=session), in_an_hour())
    assert outcome.error is not None
    assert "the session is of another harness than harness.adapter_id" in outcome.error
    assert sandbox.starts == 0


async def test_a_session_that_the_sandbox_lost_says_where_a_session_lives(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    async def lost(config: FabricConfig, text: str) -> RunResult:
        raise FabricRuntimeError(
            "session was not found in the supplied retained storage",
            stage="start",
            code="session_not_found",
        )

    sandbox.agent = lost
    session = {"agent": "m3-task-1-0a1b2c3d", "ref": session_ref()}
    outcome = await resumer.run(task(session=session), in_an_hour())
    assert outcome.error == (
        "session_not_found: the session's state is not in this worker's sandbox. A session's "
        "state lives in the sandbox of the worker that ran it: it is lost when that sandbox is "
        "made again or the worker restarts, and another worker has none of it (fabric, at "
        "start: session was not found in the supplied retained storage)"
    )


async def test_a_session_that_another_task_holds_fails_the_run(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    async def held(config: FabricConfig, text: str) -> RunResult:
        return result(
            status="failed",
            error={"stage": "start", "code": "state_in_use", "message": "the state is locked"},
        )

    sandbox.agent = held
    session = {"agent": "m3-task-1-0a1b2c3d", "ref": session_ref()}
    outcome = await resumer.run(task(session=session), in_an_hour())
    assert outcome == Outcome(
        error="state_in_use: another task holds the session's state now: one task at a time "
        "resumes a session (the state is locked)"
    )


async def test_a_session_whose_last_turn_was_cut_off_is_not_resumed(
    resumer: FabricOpenShellRunner, sandbox: LocalSandbox
) -> None:
    async def cut_off(config: FabricConfig, text: str) -> RunResult:
        return result(
            status="failed",
            error={
                "stage": "invoke",
                "code": "session_recovery_required",
                "message": "acknowledge the recovery first",
            },
        )

    sandbox.agent = cut_off
    session = {"agent": "m3-task-1-0a1b2c3d", "ref": session_ref()}
    outcome = await resumer.run(task(session=session), in_an_hour())
    assert outcome.error is not None
    assert outcome.error.startswith(
        "session_recovery_required: the session's last turn was cut off before it ended"
    )
    # The task failed, so it leaves no session to resume.
    assert outcome.result is None
