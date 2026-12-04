"""examples/extensions: the flow take_over_pr of the pack multi-review, in neorc's cluster.

The flow reads a person's pull request as it stands: whether it merges, CI on its head, and a
multi review. A person triages the findings, and on Rework full_cycle_code_review takes the rest,
on m3/<branch>. The stand-ins of test_multi_review_full_cycle hold GitHub and the agents; the
GitHub here holds the person's pull request too, number 3, from the person's branch into main.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from neorc_core import RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome
from m3_worker_neorc import use_runner

# The stand-ins of the full cycle's tests, which this flow runs as a sub-flow.
sys.path.insert(0, str(Path(__file__).parent))
from test_multi_review_full_cycle import (
    BRANCH,
    PACK,
    PULL_REQUEST,
    REPOSITORY,
    TASK,
    WORK,
    Agents,
    Answer,
    StandInGitHub,
    _sha,
    cluster,
    errors_of,
    person,
)

sys.path.insert(0, str(PACK / "functions"))

import multi_review_take_over as take_over

__all__ = ["cluster"]

PERSON = f"https://github.com/{REPOSITORY}/pull/3"
TITLE = "Add a health check"


class TakeOverGitHub(StandInGitHub):
    """The stand-in of the full cycle, with the person's pull request: number 3, from the
    person's branch into main. ``failing`` names the checks that fail on each commit."""

    def __init__(self) -> None:
        super().__init__()
        self.branches[BRANCH] = _sha(2)
        self.person: dict[str, Any] = {"state": "open", "mergeable": True, "fork": False}
        self.failing: dict[str, list[str]] = {}

    def answer(self, method: str, path: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        repo = f"/repos/{REPOSITORY}"
        if (method, path) == ("GET", f"{repo}/pulls/3"):
            self.calls.append((method, path))
            fork = self.person["fork"]
            return 200, {
                "state": self.person["state"],
                "title": TITLE,
                "body": TASK,
                "mergeable": self.person["mergeable"],
                "mergeable_state": "dirty" if self.person["mergeable"] is False else "clean",
                "head": {
                    "sha": self.branches[BRANCH],
                    "ref": BRANCH,
                    "repo": {"full_name": "someone/web" if fork else REPOSITORY},
                },
                "base": {"ref": "main"},
            }
        sha = path.split("/commits/")[-1].split("/")[0] if "/commits/" in path else ""
        if method == "GET" and path.endswith("/check-runs") and self.failing.get(sha):
            self.calls.append((method, path))
            self.checked.add(sha)
            runs = [
                {
                    "id": number,
                    "name": name,
                    "status": "completed",
                    "conclusion": "failure",
                    "html_url": f"https://github.com/{REPOSITORY}/runs/{number}",
                    "app": {"slug": "github-actions"},
                    "output": {"title": f"{name} failed", "summary": None, "text": None},
                }
                for number, name in enumerate(self.failing[sha], start=10)
            ]
            passing = {**runs[0], "id": 1, "name": "lint", "conclusion": "success"}
            return 200, {"total_count": len(runs) + 1, "check_runs": [passing, *runs]}
        return super().answer(method, path, query, body)


@pytest.fixture
def github() -> Iterator[tuple[TakeOverGitHub, str]]:
    stand_in = TakeOverGitHub()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            url = urlsplit(self.path)
            query = {name: values[0] for name, values in parse_qs(url.query).items()}
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, answer = stand_in.answer(self.command, url.path, query, body)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = _answer

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield stand_in, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


class TakeOverAgents(Agents):
    """The full cycle's agents, with the review of the person's pull request: the one that
    runs while the agent's own pull request is not open. ``first`` is what it finds."""

    def __init__(self, github: StandInGitHub, first: list[tuple[str, int]], **tiers: Any):
        super().__init__(github, tiers.get("quick", []), tiers.get("deep", []))
        self.first = first

    def _review(self, inputs: dict[str, Any]) -> Outcome:
        if self.github.pull is not None:
            return super()._review(inputs)
        if self._slot == 0:
            self.did.append("take_over")
            self.questions.append(inputs["prompt"])
            self.heads.append(self.github.branches[BRANCH])
        self.reviewers.append(
            (
                "take_over",
                inputs["model"]["model"],
                inputs["harness"]["settings"]["reasoning_effort"],
            )
        )
        found: list[JsonValue] = [
            {
                "severity": "high",
                "title": title,
                "file": "app/health.py",
                "line": 10 + number,
                "detail": f"{title}: what is wrong, and why it matters.",
                "fix": f"The fix of {title}.",
            }
            for number, (title, by) in enumerate(self.first)
            if by > self._slot
        ]
        self._slot += 1
        return Outcome(result={"response": {"summary": "A scripted review.", "findings": found}})


def agents(github: StandInGitHub, first: list[tuple[str, int]], **tiers: Any) -> TakeOverAgents:
    scripted = TakeOverAgents(github, first, **tiers)
    use_runner(scripted, "stand-in-agent")
    use_runner(scripted, None)
    return scripted


INPUTS: dict[str, JsonValue] = {"pull_request": PERSON, "reviewers": "", "task": ""}


async def run_to_end(
    cluster: LocalCluster, *answers: Answer, inputs: dict[str, JsonValue] = INPUTS
) -> tuple[Any, list[dict[str, Any]]]:
    run = await cluster.client.start_run("take_over_pr", inputs)
    answering = asyncio.ensure_future(person(cluster, *answers))
    done = await cluster.wait(run.id, timeout=120)
    if done.status is not RunStatus.SUCCEEDED:
        answering.cancel()
    assert done.status is RunStatus.SUCCEEDED, f"{done.reason}\n{await errors_of(cluster, run.id)}"
    return done.output, await answering


async def failure_of(cluster: LocalCluster, inputs: dict[str, JsonValue] = INPUTS) -> str:
    run = await cluster.client.start_run("take_over_pr", inputs)
    done = await cluster.wait(run.id, timeout=60)
    assert done.status is RunStatus.FAILED
    return await errors_of(cluster, run.id)


async def test_a_clean_pull_request_ends_with_no_person_and_no_agent(
    cluster: LocalCluster, github: tuple[TakeOverGitHub, str]
) -> None:
    stand_in = github[0]
    scripted = agents(stand_in, first=[])

    output, briefs = await run_to_end(cluster)

    assert briefs == []
    assert scripted.did == ["take_over"]
    assert scripted.code == []
    # 2 Sonnet and 1 Opus at xhigh, by default. They read the pull request's title and
    # description as its task.
    assert scripted.reviewers == [
        ("take_over", "claude-sonnet-5-5", "xhigh"),
        ("take_over", "claude-sonnet-5-5", "xhigh"),
        ("take_over", "claude-opus-5-5", "xhigh"),
    ]
    assert f"The pull request implements this task:\n\n{TITLE}\n\n{TASK}" in scripted.questions[0]
    # The review reads the head whose CI the run read. Nothing is written to GitHub.
    assert scripted.heads == [_sha(2)]
    assert _sha(2) in stand_in.checked
    assert [call for call in stand_in.calls if call[0] != "GET"] == []
    assert stand_in.pull is None
    assert output["state"] == "clean"
    assert output["full_cycle"] is None
    assert output["report"] == (
        f"## Take over of {PERSON}\n\nThe review found nothing. CI passed on `{_sha(2)[:12]}`. "
        "It merges into main with no conflict.\n"
    )


async def test_rework_hands_conflicts_ci_and_findings_to_the_full_cycle(
    cluster: LocalCluster, github: tuple[TakeOverGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.person["mergeable"] = False
    stand_in.failing[_sha(2)] = ["tests"]
    scripted = agents(
        stand_in, first=[("Unbounded retry", 3), ("Typo in a comment", 1), ("Magic number", 2)]
    )

    output, (triage, ready) = await run_to_end(
        cluster,
        (
            [
                ("fix", "Bound it by the client's timeout."),
                ("ignore", ""),
                ("defer", "After the docs move."),
            ],
            "rework",
        ),
        ([], "ready"),
    )

    # The person sees every finding, those of every reviewer first, with CI and the conflicts.
    assert triage["state"] == "triage"
    assert [(f["key"], f["found"]) for f in triage["findings"]] == [
        ("G1", "3/3"),
        ("G2", "1/3"),
        ("G3", "2/3"),
    ]
    assert triage["summary"] == (
        f"The review found 3 findings, 1 of every reviewer. CI failed on `{_sha(2)[:12]}`: "
        "tests. It has conflicts with main. Rework hands the agent the findings marked Fix, "
        "CI's failures and the conflicts. Ready ends the run."
    )

    # The full cycle's agent starts from the person's branch, on m3/<branch>, with the task.
    assert scripted.did == ["take_over", "implement", "quick", "deep"]
    implement = scripted.code[0]
    assert implement["repositories"] == [{"name": REPOSITORY, "base_branch": BRANCH}]
    assert implement["branch"] == WORK
    prompt = implement["prompt"]
    assert prompt.startswith(f'Take over the pull request {PERSON}, "{TITLE}". Its branch {BRANCH}')
    assert "1. Merge origin/main into the branch, and resolve the conflicts." in prompt
    assert "2. Make CI pass. These checks failed on the pull request's head" in prompt
    assert '"name": "tests"' in prompt
    assert "3. Fix each finding below" in prompt
    assert '"note": "Bound it by the client\'s timeout."' in prompt
    assert "- Typo in a comment (`app/health.py:11`): ignored." in prompt
    assert (
        "- Magic number (`app/health.py:12`): deferred. The person's note: After the docs move."
        in prompt
    )
    # The full cycle's reviewers read the same task, ledger and all.
    assert "- Typo in a comment (`app/health.py:11`): ignored." in scripted.questions[1]
    assert stand_in.pull == {"head": WORK, "base": BRANCH, "state": "open"}
    assert ready["findings"] == []

    assert output["state"] == "fixed"
    assert output["ci"] == "failed"
    assert output["conflicts"] is True
    assert [(f["title"], f["decision"]) for f in output["findings"]] == [
        ("Unbounded retry", "fix"),
        ("Typo in a comment", "ignore"),
        ("Magic number", "defer"),
    ]
    assert output["full_cycle"]["pull_request"] == PULL_REQUEST
    report = str(output["report"])
    assert f"The agent's work is on {PULL_REQUEST}, from {WORK} into {BRANCH}." in report
    assert f"### Full cycle code review of {PULL_REQUEST}" in report
    assert "| Typo in a comment | 1/3 | high | ignore |  |" in report


async def test_ready_ends_the_run_with_no_agent(
    cluster: LocalCluster, github: tuple[TakeOverGitHub, str]
) -> None:
    scripted = agents(github[0], first=[("Unbounded retry", 3)])

    output, (brief,) = await run_to_end(cluster, ([("fix", "")], "ready"))

    assert brief["summary"].startswith("The review found 1 finding, 1 of every reviewer.")
    assert scripted.code == []
    assert output["state"] == "ready"
    assert output["full_cycle"] is None
    assert output["report"].endswith(
        "A person ended the run with no fix. Marked Fix, and not done: Unbounded retry.\n"
    )


async def test_rework_with_nothing_to_do_ends_the_run(
    cluster: LocalCluster, github: tuple[TakeOverGitHub, str]
) -> None:
    scripted = agents(github[0], first=[("Typo in a comment", 1)])

    output, _ = await run_to_end(cluster, ([("ignore", "")], "rework"))

    assert scripted.code == []
    assert output["state"] == "ready"


async def test_the_run_s_reviewers_review_the_pull_request(
    cluster: LocalCluster, github: tuple[TakeOverGitHub, str]
) -> None:
    scripted = agents(github[0], first=[])
    reviewers = [{"model": "haiku", "effort": "low"}, {"model": "fable", "effort": "max"}]

    await run_to_end(
        cluster,
        inputs={**INPUTS, "reviewers": json.dumps(reviewers), "task": "Probe the database."},
    )

    assert scripted.reviewers == [
        ("take_over", "claude-haiku-5-5", "low"),
        ("take_over", "claude-fable-5-2", "max"),
    ]
    assert (
        "The pull request implements this task:\n\nProbe the database." in (scripted.questions[0])
    )


async def test_a_failed_sign_off_fails_the_run(
    cluster: LocalCluster, github: tuple[TakeOverGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.failing[_sha(2)] = ["DCO sign-off and no AI"]
    scripted = agents(stand_in, first=[])

    errors = await failure_of(cluster)

    assert f"DCO sign-off and no AI failed on {PERSON}: sign off and sign its commits" in errors
    assert scripted.did == []


@pytest.mark.parametrize(
    ("pull", "inputs", "error"),
    [
        ({"fork": True}, INPUTS, "comes from a fork"),
        ({"state": "closed"}, INPUTS, "is closed, not open"),
        ({}, {**INPUTS, "reviewers": '[{"model": "gpt"}]'}, "reviewers: row 1"),
        ({}, {**INPUTS, "pull_request": "example/web#3"}, "pull_request: expected a link"),
    ],
)
async def test_prepare_refuses_what_the_agent_cannot_take_over(
    cluster: LocalCluster,
    github: tuple[TakeOverGitHub, str],
    pull: dict[str, Any],
    inputs: dict[str, JsonValue],
    error: str,
) -> None:
    github[0].person.update(pull)
    agents(github[0], first=[])

    assert error in await failure_of(cluster, inputs)


def _brief(ci: str = "passed", conflicts: bool = False) -> dict[str, Any]:
    return {"ci": {"state": ci}, "conflicts": conflicts}


def _decided(verdict: str, *decisions: str) -> dict[str, Any]:
    return {"verdict": verdict, "findings": [{"decision": d} for d in decisions]}


@pytest.mark.parametrize(
    ("brief", "decided", "step"),
    [
        (_brief(), None, "done"),
        (_brief(), _decided("ready", "fix"), "done"),
        (_brief(), _decided("rework", "ignore", "defer"), "done"),
        (_brief(), _decided("rework", "ignore", "fix"), "fix"),
        (_brief(ci="failed"), _decided("rework"), "fix"),
        (_brief(conflicts=True), _decided("rework", "ignore"), "fix"),
    ],
)
def test_the_agent_takes_over_after_a_rework_with_something_to_do(
    brief: dict[str, Any], decided: dict[str, Any] | None, step: str
) -> None:
    assert take_over.next_step(brief, decided) == step
