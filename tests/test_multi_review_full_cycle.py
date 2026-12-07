"""examples/extensions: the flow full_cycle_code_review of the pack multi-review, in neorc's
cluster.

The flow takes a task to a pull request that a person calls ready, in three nested loops. Every
round of the innermost one starts with the code agent's work on m3/<branch>: the implementation,
the fix of a review's findings to fix, or a person's rework. ci_fix, the multi reviews and their
verifier follow it, and a person triages the rest. A stand-in for GitHub's API, in this process,
holds the branches, the pull request, its checks and its comments. One scripted agent stands in
for every agent: the implementer, the reviewers, the consolidation, the verifier and the fixes.
The test answers the triage as a person would.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import tomllib
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from neorc_core import RunStatus
from neorc_core.flows import LoopStep, load_flow_file
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import close_runner, use_runner

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "extensions"
PACKS = EXAMPLE / "packs"
PACK = PACKS / "multi-review"
CODE_WORKER = EXAMPLE / "code-worker"
REPOSITORY = "example/web"
BRANCH = "feature/health-check"
WORK = "m3/feature/health-check"
PULL_REQUEST = f"https://github.com/{REPOSITORY}/pull/7"
TASK = "Add a health check that answers 200 on /health."
TRIAGE = "review-triage"
COMMENT = 65_536
"""The most characters of a comment that GitHub takes."""

sys.path.insert(0, str(PACK / "functions"))
sys.path.insert(0, str(CODE_WORKER / "runners"))
import multi_review_ci  # noqa: E402
import multi_review_full_cycle as full_cycle  # noqa: E402
import stand_in_agent  # noqa: E402
from packs_testing import code_location, forget_modules  # noqa: E402


def _sha(n: int) -> str:
    return f"{n:040x}"


class StandInGitHub:
    """GitHub's API for one repository: its branches, one pull request, the checks of each
    commit and the pull request's comments."""

    def __init__(self) -> None:
        self.branches = {"main": _sha(1)}
        self.pull: dict[str, Any] | None = None
        self.comments: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []
        self.checked: set[str] = set()
        """The commits whose checks were read."""

    def open(self, head: str, base: str) -> None:
        """A pull request from ``head`` into ``base``, as the code worker opens a draft."""
        self.pull = {"head": head, "base": base, "state": "open"}

    def push(self, branch: str) -> str:
        """A new commit on ``branch``, as the code worker pushes an agent's."""
        sha = _sha(int(max(self.branches.values()), 16) + 1)
        self.branches[branch] = sha
        return sha

    def answer(self, method: str, path: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        self.calls.append((method, path))
        repo = f"/repos/{REPOSITORY}"
        if method == "GET" and (match := re.fullmatch(rf"{repo}/git/ref/heads/(.+)", path)):
            sha = self.branches.get(match.group(1))
            return (200, {"object": {"sha": sha}}) if sha else (404, {"message": "Not Found"})
        if (method, path) == ("POST", f"{repo}/git/refs"):
            self.branches[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return 201, {"ref": body["ref"]}
        if (method, path) == ("GET", f"{repo}/pulls"):
            pull = self.pull
            owner = REPOSITORY.split("/")[0]
            if (
                pull
                and pull["state"] == "open"
                and query.get("head") == f"{owner}:{pull['head']}"
                and query.get("base") in (None, pull["base"])
            ):
                listed = {
                    "number": 7,
                    "html_url": PULL_REQUEST,
                    "head": {"sha": self.branches[pull["head"]]},
                    "base": {"ref": pull["base"]},
                }
                return 200, [listed]
            return 200, []
        if (method, path) == ("GET", f"{repo}/pulls/7") and self.pull:
            pull = self.pull
            return 200, {
                "state": pull["state"],
                "title": "Add a health check",
                "head": {
                    "sha": self.branches[pull["head"]],
                    "ref": pull["head"],
                    "repo": {"full_name": REPOSITORY},
                },
                "base": {"ref": pull["base"]},
            }
        if method == "GET" and (match := re.fullmatch(rf"{repo}/commits/(\w+)/check-runs", path)):
            self.checked.add(match.group(1))
            run = {
                "id": 1,
                "name": "tests",
                "status": "completed",
                "conclusion": "success",
                "html_url": f"https://github.com/{REPOSITORY}/runs/1",
                "app": {"slug": "github-actions"},
                "output": {"title": "tests", "summary": None, "text": None},
            }
            return 200, {"total_count": 1, "check_runs": [run]}
        if method == "GET" and re.fullmatch(rf"{repo}/commits/\w+/status", path):
            return 200, {"statuses": []}
        if (method, path) == ("GET", f"{repo}/issues/7/comments"):
            return 200, self.comments
        if method in ("POST", "PATCH") and "/comments" in path and len(body["body"]) > COMMENT:
            return 422, {"message": f"body is too long (maximum is {COMMENT} characters)"}
        if (method, path) == ("POST", f"{repo}/issues/7/comments"):
            comment = {
                "id": len(self.comments) + 1,
                "body": body["body"],
                "html_url": f"{PULL_REQUEST}#issuecomment-{len(self.comments) + 1}",
            }
            self.comments.append(comment)
            return 201, comment
        if method == "PATCH" and (match := re.fullmatch(rf"{repo}/issues/comments/(\d+)", path)):
            comment = self.comments[int(match.group(1)) - 1]
            comment["body"] = body["body"]
            return 200, comment
        return 404, {"message": "Not Found"}


@pytest.fixture
def github() -> Iterator[tuple[StandInGitHub, str]]:
    stand_in = StandInGitHub()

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


Found = list[tuple[str, int] | tuple[str, int, str]]
"""What one multi review finds: each finding's title, how many of its reviewers find it, and the
severity that each of them gives it, high by default."""


class Agents(Runner):
    """Every agent of the flow: the implementer, the reviewers, the consolidation, the verifier
    and the fixes.

    ``quick`` and ``deep`` say what each review of the tier finds, in order; a review past the
    list finds nothing. ``checks`` is the verifier's verdict on a finding, by its title: unsure
    by default. A code task whose kind is in ``silent`` commits nothing.
    """

    def __init__(self, github: StandInGitHub, quick: list[Found], deep: list[Found]) -> None:
        self.github = github
        self.found = {"quick": list(quick), "deep": list(deep)}
        self.silent: set[str] = set()
        self.checks: dict[str, str] = {}
        self.verified: list[list[str]] = []
        """The titles of each verification's findings."""
        self.verifiers: list[tuple[str, str, str]] = []
        """Each verifier's harness, model and effort."""
        self.verify_questions: list[str] = []
        self.did: list[str] = []
        """What ran, in order: implement, quick, deep, fix, rework."""
        self.code: list[dict[str, Any]] = []
        self.reviewers: list[tuple[str, str, str]] = []
        """Each reviewer's tier, model and effort."""
        self.consolidators: list[tuple[str, str, str]] = []
        """Each consolidation's harness, model and effort."""
        self.questions: list[str] = []
        """Each review's question, as its first reviewer read it."""
        self.heads: list[str] = []
        """The pull request's head at each review."""
        self.deadlines: list[datetime] = []
        self._tier = "quick"
        self._slot = 0

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        inputs: Any = task.inputs
        if inputs["kind"] == "code":
            self.deadlines.append(deadline)
            return self._code(inputs)
        properties = set(inputs["answer_schema"]["properties"])
        if properties == {"checks"}:
            return self._verify(inputs)
        if properties == {"findings"}:
            reviews = stand_in_agent._reviews_in(inputs["prompt"])
            self._slot = 0
            self.consolidators.append(_agent_of(inputs))
            return Outcome(
                result={"response": stand_in_agent._consolidation(reviews), "usage": None}
            )
        return self._review(inputs)

    def _verify(self, inputs: dict[str, Any]) -> Outcome:
        findings = stand_in_agent._reviews_in(inputs["prompt"])
        self.verified.append([f["title"] for f in findings])
        self.verifiers.append(_agent_of(inputs))
        self.verify_questions.append(inputs["prompt"])
        checks: list[JsonValue] = []
        for f in findings:
            verdict = self.checks.get(f["title"], "unsure")
            checks.append(
                {"key": f["key"], "verdict": verdict, "reason": f"{f['title']}: {verdict}."}
            )
        return Outcome(result={"response": {"checks": checks}, "usage": None})

    def _code(self, inputs: dict[str, Any]) -> Outcome:
        prompt = str(inputs["prompt"])
        kind = (
            "fix"
            if prompt.startswith("A review found the problems below")
            else "rework"
            if prompt.startswith("A person read the reviews")
            else "implement"
        )
        self.did.append(kind)
        self.code.append(inputs)
        pushed: list[JsonValue] = []
        if kind not in self.silent:
            branch, base = inputs["branch"], inputs["repositories"][0]["base_branch"]
            self.github.push(branch)
            if self.github.pull is None:
                self.github.open(branch, base)
            pushed = [{"repository": REPOSITORY, "branch": branch, "url": PULL_REQUEST}]
        return Outcome(
            result={
                "response": {"summary": f"The {kind} is done."},
                "usage": None,
                "pull_requests": pushed,
                "uncommitted": [],
                "failed": [],
            }
        )

    def _review(self, inputs: dict[str, Any]) -> Outcome:
        _, model, effort = _agent_of(inputs)
        if self._slot == 0:
            self._tier = "deep" if effort == "xhigh" else "quick"
            self.did.append(self._tier)
            self.questions.append(inputs["prompt"])
            assert self.github.pull is not None
            self.heads.append(self.github.branches[self.github.pull["head"]])
            self._found = self.found[self._tier].pop(0) if self.found[self._tier] else []
        self.reviewers.append((self._tier, model, effort))
        findings: list[JsonValue] = [
            {
                "severity": (*found, "high")[2],
                "title": found[0],
                "file": "app/health.py",
                "line": 10 + number,
                "detail": f"{found[0]}: what is wrong, and why it matters.",
                "fix": f"The fix of {found[0]}.",
            }
            for number, found in enumerate(self._found)
            if found[1] > self._slot
        ]
        self._slot += 1
        return Outcome(result={"response": {"summary": "A scripted review.", "findings": findings}})


def _agent_of(inputs: dict[str, Any]) -> tuple[str, str, str]:
    """The harness, model and effort that a task asks: an empty effort is the harness's own."""
    harness = inputs["harness"]
    return (
        harness["adapter_id"],
        inputs["model"]["model"],
        harness["settings"].get("reasoning_effort", ""),
    )


def _image_env() -> dict[str, str]:
    """The ENV of the deployment's code worker's Dockerfile."""
    text = (CODE_WORKER / "Dockerfile").read_text().replace("\\\n", " ")
    line = next(line for line in text.splitlines() if line.startswith("ENV "))
    return dict(part.split("=", 1) for part in line.split()[1:])


@pytest.fixture
async def cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github: tuple[StandInGitHub, str]
) -> AsyncIterator[LocalCluster]:
    code = code_location(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("M3_RUNNERS", _image_env()["M3_RUNNERS"])
    monkeypatch.setenv("M3_RUNNER_PACKS", str(PACKS))
    monkeypatch.setenv("M3_RUNNER", "receipt")
    monkeypatch.setenv("MULTI_REVIEW_AGENT", "stand-in-agent")
    token = tmp_path / "github-token"
    token.write_text("the-token\n")
    monkeypatch.setenv("M3_GITHUB_TOKEN_FILE", str(token))
    monkeypatch.setenv("M3_GITHUB_API_URL", github[1])
    monkeypatch.setenv("MULTI_REVIEW_CI_POLL_SECONDS", "0.05")
    monkeypatch.setenv("MULTI_REVIEW_CI_QUIET_SECONDS", "1")
    async with LocalCluster(code_location=code, poll_timeout=0.5) as cluster:
        await cluster.upload(ROOT / "components" / "worker-neorc" / "flows")
        await cluster.upload(PACK / "flows")
        await cluster.start()
        yield cluster
    await close_runner()
    forget_modules()


def agents(github: StandInGitHub, quick: list[Found], deep: list[Found]) -> Agents:
    """The scripted agent, as the pack's agent and as the worker's default runner, which the
    agent's code tasks run on."""
    scripted = Agents(github, quick, deep)
    use_runner(scripted, "stand-in-agent")
    use_runner(scripted, None)
    return scripted


def row(harness: str, provider: str, model: str, effort: str) -> dict[str, str]:
    """An agent's row, as the screen sends it."""
    return {"harness": harness, "model_provider": provider, "model": model, "effort": effort}


def claude(model: str, effort: str) -> dict[str, str]:
    return row("nvidia.fabric.claude", "anthropic", model, effort)


AGENTS: dict[str, JsonValue] = {
    "implementer_harness": "nvidia.fabric.claude",
    "implementer_provider": "anthropic",
    "implementer_model": "claude-opus-5-5",
    "implementer_effort": "high",
    "quick_reviewers": json.dumps(
        [claude("claude-sonnet-5-5", "high")] * 2 + [claude("claude-opus-5-5", "high")]
    ),
    "quick_consolidator": json.dumps(claude("claude-opus-5-5", "medium")),
    "deep_reviewers": json.dumps(
        [claude("claude-opus-5-5", "xhigh")] * 2 + [claude("claude-fable-5-2", "xhigh")]
    ),
    "deep_consolidator": json.dumps(claude("claude-opus-5-5", "medium")),
}
"""The screen's agents, by default."""

INPUTS: dict[str, JsonValue] = {
    "task": TASK,
    "branch": BRANCH,
    "repository": REPOSITORY,
    **AGENTS,
}

Answer = tuple[list[tuple[str, str]], str]
"""A person's triage: a decision and a note per card, then the verdict."""


async def person(cluster: LocalCluster, *answers: Answer) -> list[dict[str, Any]]:
    """Answers each triage that waits, in order, as a person on the form. Returns the briefs."""
    briefs: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for decided, verdict in answers:
        while True:
            waiting = [
                d for d in await cluster.manager.pending_tasks(TRIAGE) if d.task.id not in seen
            ]
            if waiting:
                break
            await asyncio.sleep(0.05)
        delivery = waiting[0]
        seen.add(delivery.task.id)
        brief: Any = delivery.inputs["brief"]
        briefs.append(brief)
        assert len(brief["findings"]) == len(decided), brief["findings"]
        result: JsonValue = {
            "decision": [decision for decision, _ in decided],
            "notes": [note for _, note in decided],
            "verdict": verdict,
        }
        await cluster.manager.complete_task(delivery.task.id, result=result)
    return briefs


async def errors_of(cluster: LocalCluster, run_id: Any) -> str:
    """The errors of every failed task of a run, and of its sub-flows' runs."""
    errors = [str(t.error) for t in await cluster.manager.run_tasks(run_id) if t.error]
    for sub in await cluster.manager.sub_runs(run_id):
        errors.append(await errors_of(cluster, sub.id))
    return "\n".join(error for error in errors if error)


async def ended(
    cluster: LocalCluster, *answers: Answer, inputs: dict[str, JsonValue] | None = None
) -> tuple[Any, list[dict[str, Any]]]:
    """A run of the flow to its end, with a person's answers, on ``INPUTS`` changed by
    ``inputs``. Returns its output and the triages' briefs."""
    run = await cluster.client.start_run("full_cycle_code_review", {**INPUTS, **(inputs or {})})
    answering = asyncio.ensure_future(person(cluster, *answers))
    done = await cluster.wait(run.id, timeout=120)
    if done.status is not RunStatus.SUCCEEDED:
        answering.cancel()
    assert done.status is RunStatus.SUCCEEDED, f"{done.reason}\n{await errors_of(cluster, run.id)}"
    return done.output, await answering


async def test_a_task_goes_through_ci_both_reviews_and_a_person_to_ready(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    scripted = agents(
        stand_in,
        # The first quick review finds one finding of all three, and one of a single reviewer.
        quick=[[("Unbounded retry", 3), ("Typo in a comment", 1)]],
        deep=[
            [("Race on the cache", 3)],
            [("No timeout on the probe", 2), ("Magic number", 1)],
            [("Probe is not documented", 2)],
        ],
    )
    started = datetime.now(UTC)

    output, briefs = await ended(
        cluster,
        (
            [("fix", "Use the client's own timeout."), ("ignore", "It is a protocol constant.")],
            "rework",
        ),
        ([("defer", "After the docs move.")], "ready"),
    )

    # The person's branch comes from main, and the agent's branch is its own, under m3/.
    assert stand_in.branches[BRANCH] == _sha(1)
    assert ("POST", f"/repos/{REPOSITORY}/git/refs") in stand_in.calls
    implement = scripted.code[0]
    assert implement["repositories"] == [{"name": REPOSITORY, "base_branch": BRANCH}]
    assert implement["branch"] == WORK
    assert implement["prompt"] == TASK
    assert implement["harness"] == {
        "adapter_id": "nvidia.fabric.claude",
        "settings": {"reasoning_effort": "high"},
    }
    assert implement["model"] == {"provider": "anthropic", "model": "claude-opus-5-5"}
    assert stand_in.pull == {"head": WORK, "base": BRANCH, "state": "open"}

    # The agent's work is first in its round, and CI and the quick review follow it. The deep
    # review runs after a clean quick one alone, and the person's rework starts the next round.
    assert scripted.did == [
        "implement",
        "quick",  # finds one of all three
        "fix",
        "quick",  # clean
        "deep",  # finds one of all three
        "fix",
        "quick",  # the deep review's fix, read by the quick review first
        "deep",  # clean, two unsettled
        "rework",
        "quick",
        "deep",  # clean, one unsettled
    ]
    # Each review reads a head whose CI ci_fix has read.
    assert set(scripted.heads) <= stand_in.checked
    assert len(set(scripted.heads)) == 4

    # 2 Sonnet and 1 Opus at high, then 2 Opus and 1 Fable at xhigh.
    assert scripted.reviewers[:3] == [
        ("quick", "claude-sonnet-5-5", "high"),
        ("quick", "claude-sonnet-5-5", "high"),
        ("quick", "claude-opus-5-5", "high"),
    ]
    assert scripted.reviewers[6:9] == [
        ("deep", "claude-opus-5-5", "xhigh"),
        ("deep", "claude-opus-5-5", "xhigh"),
        ("deep", "claude-fable-5-2", "xhigh"),
    ]

    # A fix reads the findings of every reviewer alone, with each reviewer's own finding.
    fix = scripted.code[1]
    assert fix["repositories"] == [{"name": REPOSITORY, "base_branch": WORK}]
    assert fix["branch"] == WORK
    assert f"Commit the fix on {WORK}." in fix["prompt"]
    assert fix["prompt"].count('"detail": "Unbounded retry: what is wrong') == 3
    assert "Typo in a comment" not in fix["prompt"]
    assert "Race on the cache" in scripted.code[2]["prompt"]

    # The triage shows the unsettled findings of the round's last review, the deep one.
    first, second = briefs
    assert first["state"] == "clean"
    assert [(f["key"], f["title"], f["found"]) for f in first["findings"]] == [
        ("G1", "No timeout on the probe", "2/3"),
        ("G2", "Magic number", "1/3"),
    ]
    assert first["findings"][0]["where"] == "app/health.py:10"
    assert first["counts"] == {"deep_reviews": 2, "quick_reviews": 3, "fixes": 2}
    assert first["summary"] == (
        "The reviews are clean: no finding to fix is left. 2 findings left to decide. "
        "3 quick reviews and 2 deep reviews ran, with 2 fixes."
    )

    # The rework fixes what the person marked Fix, with the note and the task.
    rework = scripted.code[3]["prompt"]
    assert rework.startswith(f"A person read the reviews of the work on the branch {WORK}")
    assert TASK in rework
    assert "No timeout on the probe" in rework
    assert "Use the client's own timeout." in rework
    assert "Magic number" not in rework

    # Every reviewer reads the task. The reviewers of the next round also read what the person
    # ignored, from the pull request's ledger.
    assert f"The pull request implements this task:\n\n{TASK}" in scripted.questions[0]
    assert "A person already decided" not in scripted.questions[4]
    for question in scripted.questions[5:]:
        assert (
            "A person already decided on the findings below. Do not report them again" in question
        )
        assert (
            "- Magic number (`app/health.py:11`): ignored. The person's note: It is a protocol "
            "constant." in question
        )
    assert [f["title"] for f in second["findings"]] == ["Probe is not documented"]

    # The ledger is one comment of the pull request, with every decision that holds.
    (comment,) = stand_in.comments
    assert comment["body"].startswith(full_cycle.LEDGER)
    assert (
        "| ignored | Magic number | app/health.py:11 | It is a protocol constant. |"
        in (comment["body"])
    )
    assert "| deferred | Probe is not documented |" in comment["body"]
    assert [(e["decision"], e["title"]) for e in full_cycle.entries_of(comment["body"])] == [
        ("ignore", "Magic number"),
        ("defer", "Probe is not documented"),
    ]

    assert output["pull_request"] == PULL_REQUEST
    assert output["state"] == "ready"
    assert [(r["verdict"], r["state"]) for r in output["rounds"]] == [
        ("rework", "clean"),
        ("ready", "clean"),
    ]
    # Each round starts with the agent's work, and the quick review reads each fix before the
    # deep review does. The second round starts with what the person marked Fix in the first.
    assert [
        [
            [(q["work"], q["pushed"], q["state"]) for q in deep["quick"]] + [deep["state"]]
            for deep in r["deep_rounds"]
        ]
        for r in output["rounds"]
    ] == [
        [
            [("implement", True, "found"), ("review", True, "clean"), "found"],
            [("review", True, "clean"), "clean"],
        ],
        [[("rework", True, "clean"), "clean"]],
    ]
    assert [f["title"] for f in output["rounds"][0]["marked"]] == ["No timeout on the probe"]
    assert [f["title"] for f in output["deferred"]] == ["Probe is not documented"]
    assert output["not_done"] == []
    report = str(output["report"])
    assert report.startswith(
        f"## Full cycle code review of {PULL_REQUEST}\n\nA person called it ready after 2 rounds."
    )
    assert "| 1 | 2 | 3 | 2 | clean | rework |" in report
    assert "| Magic number | 1/3 | unsure | ignore | It is a protocol constant. |" in report
    assert (
        "### Deferred\n\n- Probe is not documented (`app/health.py:10`): After the docs" in report
    )

    # The implementation and the rework have two hours, and a review's fix has one.
    limits = [deadline - started for deadline in scripted.deadlines]
    for limit, minutes in zip(limits, (120, 60, 60, 120), strict=True):
        assert timedelta(minutes=minutes - 1) < limit < timedelta(minutes=minutes + 1)


async def test_the_verifier_sends_confirmed_findings_to_the_fix_and_refuted_ones_to_the_person(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    deep: Found = [
        ("Unbounded retry", 3),  # refuted: to the person, though every reviewer found it
        ("No timeout on the probe", 1),  # confirmed: to the fix, though one reviewer found it
        ("Magic number", 2, "medium"),  # unsure, and unsettled: to the person
        ("Typo in a comment", 3, "low"),  # low: not verified, and unanimous: to the fix
    ]
    scripted = agents(
        github[0],
        quick=[],
        # The second deep review still finds what the fix left: the refuted and the unsure one.
        deep=[deep, [deep[0], deep[2]]],
    )
    scripted.checks = {"Unbounded retry": "refuted", "No timeout on the probe": "confirmed"}

    output, (brief,) = await ended(
        cluster,
        ([("fix", "Retry three times at most."), ("ignore", "A protocol constant.")], "ready"),
    )

    assert scripted.did == ["implement", "quick", "deep", "fix", "quick", "deep"]
    # The verifier runs after every review that has a finding to check, on the implementer, and
    # reads the medium findings and the more severe ones alone, whatever their votes.
    assert scripted.verified == [
        ["Unbounded retry", "No timeout on the probe", "Magic number"],
        ["Unbounded retry", "Magic number"],
    ]
    assert set(scripted.verifiers) == {("nvidia.fabric.claude", "claude-opus-5-5", "high")}
    assert f"The pull request implements this task:\n\n{TASK}" in scripted.verify_questions[0]

    # The fix holds the confirmed finding and the low unanimous one, and the verifier's reason.
    fix = scripted.code[1]["prompt"]
    assert fix.startswith("A review found the problems below")
    assert "No timeout on the probe" in fix
    assert '"reason": "No timeout on the probe: confirmed."' in fix
    assert "Typo in a comment" in fix
    assert "Unbounded retry" not in fix
    assert "Magic number" not in fix

    # The person gets the refuted and the unsure finding, each with its verdict and reason.
    assert brief["state"] == "clean"
    assert [(f["title"], f["found"], f["check"]) for f in brief["findings"]] == [
        ("Unbounded retry", "3/3", {"verdict": "refuted", "reason": "Unbounded retry: refuted."}),
        ("Magic number", "2/3", {"verdict": "unsure", "reason": "Magic number: unsure."}),
    ]
    findings = output["rounds"][0]["findings"]
    assert [(f["title"], f["check"], f["decision"]) for f in findings] == [
        ("Unbounded retry", "refuted", "fix"),
        ("Magic number", "unsure", "ignore"),
    ]
    assert (
        "| Unbounded retry | 3/3 | refuted | fix | Retry three times at most. |"
        in (output["report"])
    )


async def test_a_refuted_finding_of_a_quick_review_reaches_the_triage(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    # The quick review's one finding, of all three, is refuted: nothing is to fix, the quick
    # loop ends clean, and the deep review, which finds nothing, is the one triaged.
    scripted = agents(github[0], quick=[[("Unbounded retry", 3)]], deep=[])
    scripted.checks = {"Unbounded retry": "refuted"}

    output, (brief,) = await ended(cluster, ([("fix", "It is unbounded.")], "ready"))

    assert scripted.did == ["implement", "quick", "deep"]
    assert [(f["key"], f["title"], f["found"], f["tier"]) for f in brief["findings"]] == [
        ("E1", "Unbounded retry", "3/3", "quick")
    ]
    assert brief["findings"][0]["check"]["verdict"] == "refuted"
    assert brief["summary"].startswith(
        "The reviews are clean: no finding to fix is left. 1 finding left to decide."
    )
    assert "| Unbounded retry | 3/3 | refuted | fix | It is unbounded. |" in output["report"]


async def test_a_refuted_finding_beside_one_to_fix_reaches_the_triage_after_the_fix(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    # The first deep review refutes G1 and sends G2 to the fix. The next reviews, which read
    # the fix, find nothing: the triage still shows G1, once.
    scripted = agents(
        github[0], quick=[], deep=[[("Unbounded retry", 3), ("No timeout on the probe", 3)]]
    )
    scripted.checks = {"Unbounded retry": "refuted"}

    _, (brief,) = await ended(cluster, ([("ignore", "The caller bounds it.")], "ready"))

    assert scripted.did == ["implement", "quick", "deep", "fix", "quick", "deep"]
    assert "Unbounded retry" not in scripted.code[1]["prompt"]
    assert [(f["key"], f["title"], f["tier"]) for f in brief["findings"]] == [
        ("E1", "Unbounded retry", "deep")
    ]


async def test_a_review_with_low_findings_alone_asks_no_verifier(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[], deep=[[("Typo in a comment", 1, "low")]])

    output, (brief,) = await ended(cluster, ([("ignore", "")], "ready"))

    # The verify task runs, and asks no agent: the brief holds no finding to check.
    assert scripted.verified == []
    assert [(f["title"], f["found"], f["check"]) for f in brief["findings"]] == [
        ("Typo in a comment", "1/3", None)
    ]
    assert "| Typo in a comment | 1/3 | not verified | ignore |  |" in output["report"]


async def test_the_person_s_agents_implement_review_and_consolidate(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[], deep=[])
    nemotron = row("nvidia.fabric.hermes", "openrouter", "nvidia/nemotron-3.5-lightning", "")

    await ended(
        cluster,
        ([], "ready"),
        inputs={
            "implementer_harness": "nvidia.fabric.codex",
            "implementer_provider": "openai",
            "implementer_model": "gpt-5.6-terra",
            "implementer_effort": "medium",
            # Two quick reviewers, of two harnesses, and Hermes at its own effort.
            "quick_reviewers": json.dumps(
                [row("nvidia.fabric.codex", "openai", "gpt-5.6-luna", "low"), nemotron]
            ),
            "quick_consolidator": json.dumps(nemotron),
            "deep_reviewers": json.dumps([claude("claude-fable-5-2", "xhigh")]),
            "deep_consolidator": json.dumps(claude("claude-sonnet-5-5", "max")),
        },
    )

    assert scripted.did == ["implement", "quick", "deep"]
    implement = scripted.code[0]
    assert implement["harness"] == {
        "adapter_id": "nvidia.fabric.codex",
        "settings": {"reasoning_effort": "medium"},
    }
    assert implement["model"] == {"provider": "openai", "model": "gpt-5.6-terra"}
    assert scripted.reviewers == [
        ("quick", "gpt-5.6-luna", "low"),
        ("quick", "nvidia/nemotron-3.5-lightning", ""),
        ("deep", "claude-fable-5-2", "xhigh"),
    ]
    assert scripted.consolidators == [
        ("nvidia.fabric.hermes", "nvidia/nemotron-3.5-lightning", ""),
        ("nvidia.fabric.claude", "claude-sonnet-5-5", "max"),
    ]


async def test_a_quick_loop_at_its_last_round_goes_to_the_person(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[[("Unbounded retry", 3)]] * 5, deep=[])

    # neorc fails a run whose loop is not done after max_cycles: this one ends, and succeeds.
    output, briefs = await ended(
        cluster,
        ([("ignore", "The caller bounds it.")], "rework"),
        ([], "ready"),
    )

    stuck, clean = briefs
    # Five quick rounds, and no deep review. The last thing before the person is a review: the
    # agent fixes nothing that no review reads.
    assert scripted.did[:10] == ["implement", "quick", *["fix", "quick"] * 4]
    assert stuck["state"] == "stuck"
    assert [(f["title"], f["found"]) for f in stuck["findings"]] == [("Unbounded retry", "3/3")]
    assert stuck["counts"] == {"deep_reviews": 0, "quick_reviews": 5, "fixes": 4}
    assert stuck["summary"] == (
        "The quick review is stuck: its last round still found 1 finding to fix. Decide on "
        "each. 5 quick reviews and 0 deep reviews ran, with 4 fixes."
    )
    # Rework with nothing marked Fix reviews again as the branch stands: no agent.
    assert scripted.did[10:] == ["quick", "deep"]
    assert "- Unbounded retry (`app/health.py:10`): ignored." in scripted.questions[5]
    assert clean["state"] == "clean"
    assert clean["findings"] == []
    assert clean["summary"].startswith(
        "The reviews are clean: no finding to fix is left. No finding is left."
    )
    assert [r["verdict"] for r in output["rounds"]] == ["rework", "ready"]
    assert output["rounds"][0]["marked"] == []
    (after,) = output["rounds"][1]["deep_rounds"][0]["quick"]
    assert (after["work"], after["pushed"], after["state"]) == ("none", False, "clean")


async def test_a_deep_loop_at_its_last_round_goes_to_the_person(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(
        github[0], quick=[], deep=[[("Race on the cache", 3), ("Magic number", 1)]] * 3
    )

    output, (brief,) = await ended(cluster, ([("defer", ""), ("fix", "")], "ready"))

    # Three deep rounds, and the last thing before the person is the deep review.
    assert scripted.did == ["implement", "quick", "deep", *["fix", "quick", "deep"] * 2]
    assert brief["state"] == "stuck"
    assert brief["counts"] == {"deep_reviews": 3, "quick_reviews": 3, "fixes": 2}
    assert [(f["title"], f["found"]) for f in brief["findings"]] == [
        ("Race on the cache", "3/3"),
        ("Magic number", "1/3"),
    ]
    assert brief["summary"].startswith(
        "The deep review is stuck: its last round still found 1 finding to fix. Decide on each."
    )
    # Ready ends the run as it stands: a finding still marked Fix is listed as not done.
    assert [f["title"] for f in output["not_done"]] == ["Magic number"]
    assert "### Marked Fix, and not done\n\n- Magic number (`app/health.py:11`)" in output["report"]


async def test_a_fix_without_a_commit_is_stuck_at_once(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[[("Unbounded retry", 3)]], deep=[])
    scripted.silent.add("fix")

    _, (brief,) = await ended(cluster, ([("ignore", "")], "ready"))

    # The same code would get the same findings: no second review.
    assert scripted.did == ["implement", "quick", "fix"]
    assert brief["state"] == "stuck"
    assert [(f["title"], f["found"]) for f in brief["findings"]] == [("Unbounded retry", "3/3")]
    assert brief["counts"] == {"deep_reviews": 0, "quick_reviews": 1, "fixes": 0}
    assert brief["summary"].startswith(
        "The quick review is stuck: the agent committed no fix of its 1 finding to fix."
    )


async def test_a_fix_of_the_deep_review_without_a_commit_is_stuck_at_once(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[], deep=[[("Race on the cache", 3), ("Magic number", 1)]])
    scripted.silent.add("fix")

    output, (brief,) = await ended(cluster, ([("ignore", ""), ("ignore", "")], "ready"))

    # The fix is the first work of the next deep round, whose quick loop has no review yet: the
    # person gets the findings of the deep review.
    assert scripted.did == ["implement", "quick", "deep", "fix"]
    assert brief["state"] == "stuck"
    assert [(f["title"], f["found"]) for f in brief["findings"]] == [
        ("Race on the cache", "3/3"),
        ("Magic number", "1/3"),
    ]
    assert brief["counts"] == {"deep_reviews": 1, "quick_reviews": 1, "fixes": 0}
    assert brief["summary"].startswith(
        "The deep review is stuck: the agent committed no fix of its 1 finding to fix."
    )
    assert [d["state"] for d in output["rounds"][0]["deep_rounds"]] == ["found", "stuck"]


async def test_a_rework_without_a_commit_still_gets_its_reviews(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[], deep=[[("No timeout on the probe", 2)]])
    scripted.silent.add("rework")

    output, _ = await ended(
        cluster, ([("fix", "Use the client's own timeout.")], "rework"), ([], "ready")
    )

    assert scripted.did == ["implement", "quick", "deep", "rework", "quick", "deep"]
    (after,) = output["rounds"][1]["deep_rounds"][0]["quick"]
    assert (after["work"], after["pushed"], after["state"]) == ("rework", False, "clean")


async def test_a_ledger_that_fills_its_comment_drops_its_oldest_decisions(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    # Decisions with long notes, as rounds before left them: as many as GitHub takes. The last
    # one is as a hand wrote it, with texts of any length.
    by_hand = {"decision": "defer", "title": "T" * 900, "where": "w" * 900, "note": "x" * 900}
    before: list[dict[str, Any]] = [by_hand]
    while len(full_cycle.ledger_body(before)) <= COMMENT:
        earlier = {
            "decision": "ignore",
            "title": f"Earlier finding {len(before):02d}",
            "where": "app/health.py:10",
            "note": "n" * 500,
        }
        before.insert(-1, earlier)
    del before[-2]
    body = full_cycle.ledger_body(before)
    assert COMMENT - 2000 < len(body) <= COMMENT
    assert len(before) > 40
    stand_in.comments.append({"id": 1, "body": body, "html_url": f"{PULL_REQUEST}#issuecomment-1"})
    scripted = agents(
        stand_in, quick=[], deep=[[("No timeout on the probe", 2), ("Magic number", 1)]]
    )

    # One more decision, with a note longer than the ledger keeps. GitHub would refuse the
    # ledger with it, and the run would fail after the person's triage.
    output, _ = await ended(
        cluster,
        ([("fix", "Use the client's own timeout."), ("ignore", "é" * 800)], "rework"),
        ([], "ready"),
    )

    (comment,) = stand_in.comments
    assert len(comment["body"].encode()) <= full_cycle.MOST_LEDGER_BYTES < COMMENT
    kept = full_cycle.entries_of(comment["body"])
    # The last decisions stay, the new one last, and the oldest ones left.
    assert kept[-1] == {
        "decision": "ignore",
        "title": "Magic number",
        "where": "app/health.py:11",
        "note": "é" * 499 + "…",
    }
    assert kept[0]["title"].startswith("Earlier finding ")
    assert kept[0]["title"] != before[0]["title"]
    dropped = output["rounds"][0]["ledger"]["dropped"]
    assert dropped == len(before) + 1 - len(kept) > 0
    # Each text of a decision is cut, a hand's too.
    by_hand = kept[-2]
    assert (len(by_hand["title"]), len(by_hand["where"]), len(by_hand["note"])) == (200, 300, 500)
    # The round went on: the rework ran, and the next round's reviewers read the new decision.
    assert scripted.did == ["implement", "quick", "deep", "rework", "quick", "deep"]
    assert "- Magic number (`app/health.py:11`): ignored." in scripted.questions[-1]
    assert f"- {before[0]['title']} (" not in scripted.questions[-1]
    assert f"- {kept[0]['title']} (" in scripted.questions[-1]


async def test_a_run_carries_on_from_the_agent_s_branch_while_its_pull_request_is_open(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.branches[BRANCH] = _sha(2)
    stand_in.branches[WORK] = _sha(3)
    stand_in.open(WORK, BRANCH)
    scripted = agents(stand_in, quick=[], deep=[])
    # The agent finds the task done, and commits nothing.
    scripted.silent.add("implement")

    output, _ = await ended(cluster, ([], "ready"))

    # A code task on the agent's own branch, as a fix: the worker finds its pull request open.
    assert scripted.code[0]["repositories"] == [{"name": REPOSITORY, "base_branch": WORK}]
    assert scripted.code[0]["branch"] == WORK
    assert ("POST", f"/repos/{REPOSITORY}/git/refs") not in stand_in.calls
    assert stand_in.branches[BRANCH] == _sha(2)
    assert output["pull_request"] == PULL_REQUEST
    assert scripted.heads == [_sha(3), _sha(3)]


async def test_an_agent_s_branch_with_a_pull_request_into_another_branch_fails_the_run(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.branches[WORK] = _sha(3)
    stand_in.open(WORK, "main")
    scripted = agents(stand_in, quick=[], deep=[])

    run = await cluster.run("full_cycle_code_review", INPUTS, timeout=60)

    assert run.status is RunStatus.FAILED
    assert (
        f"{WORK} has an open pull request into main, {PULL_REQUEST}: close it, or enter main"
        in await errors_of(cluster, run.id)
    )
    assert scripted.did == []


async def test_an_implementation_without_a_commit_fails_the_run(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    scripted = agents(github[0], quick=[], deep=[])
    scripted.silent.add("implement")

    run = await cluster.run("full_cycle_code_review", INPUTS, timeout=60)

    assert run.status is RunStatus.FAILED
    assert f"the agent committed nothing on {WORK}: no pull request." in await errors_of(
        cluster, run.id
    )


@pytest.mark.parametrize(
    ("result", "why"),
    [
        ({"decision": ["fix"], "notes": [""], "verdict": "ready"}, "1 decisions and 1 notes for 2"),
        (
            {"decision": ["fix", "later"], "notes": ["", ""], "verdict": "ready"},
            "decision 'later' is not one of",
        ),
        (
            {"decision": ["fix", "ignore"], "notes": ["", ""], "verdict": "merge"},
            "verdict 'merge' is not one of",
        ),
        ({"decision": ["fix", "ignore"], "verdict": "ready"}, "no list 'notes'"),
        ("ready", "is not an object"),
    ],
)
async def test_a_wrong_triage_fails_the_run_with_the_reason(
    cluster: LocalCluster, github: tuple[StandInGitHub, str], result: JsonValue, why: str
) -> None:
    # The triage has no form, so neorc takes any result: the pack's screen sends the right one,
    # and record refuses the others before anything is written.
    agents(github[0], quick=[], deep=[[("No timeout on the probe", 2), ("Magic number", 1)]])
    run = await cluster.client.start_run("full_cycle_code_review", INPUTS)
    while not (waiting := await cluster.manager.pending_tasks(TRIAGE)):
        await asyncio.sleep(0.05)
    assert waiting[0].task.fixed_params["m3_screen"] == "x/multi-review/triage"

    await cluster.manager.complete_task(waiting[0].task.id, result=result)
    done = await cluster.wait(run.id, timeout=60)

    assert done.status is RunStatus.FAILED
    assert why in await errors_of(cluster, run.id)


@pytest.mark.parametrize(
    ("inputs", "error"),
    [
        ({"repository": "web"}, "repository: expected owner/name"),
        ({"branch": "feature/health check"}, "branch: expected a branch of words that git takes"),
        ({"branch": "feature/x.lock"}, "branch: expected a branch"),
        ({"branch": "/feature"}, "branch: expected a branch"),
        ({"task": "  "}, "task: expected the task's description"),
        ({"implementer_harness": "nvidia.fabric.aider"}, "implementer: expected a harness"),
        # Codex on OpenRouter is off the lists.
        (
            {
                "implementer_harness": "nvidia.fabric.codex",
                "implementer_provider": "openrouter",
                "implementer_model": "openai/gpt-6.2-sol",
            },
            "implementer: .* has no such model",
        ),
        ({"implementer_effort": "huge"}, "implementer: .* takes an effort"),
        ({"quick_reviewers": "[]"}, "the quick review's reviewers: expected one row"),
        (
            {"deep_reviewers": json.dumps([claude("claude-opus-5-5", "xhigh"), {"model": "gpt"}])},
            "the deep review's reviewers: row 2",
        ),
        (
            {"deep_consolidator": json.dumps(row("nvidia.fabric.hermes", "x", "y", ""))},
            "the deep review's consolidator: .* has no such model",
        ),
    ],
)
async def test_prepare_refuses_wrong_inputs_before_it_asks_github(
    inputs: dict[str, str], error: str
) -> None:
    given: dict[str, Any] = {**INPUTS, **inputs}

    with pytest.raises(ValueError, match=error):
        await full_cycle.prepare(**given)


REVIEW: dict[str, Any] = {
    "pull_request": PULL_REQUEST,
    "reviewers": {f"reviewer-{n}": {"model": "opus", "effort": "high"} for n in (1, 2, 3)},
    "findings": [
        {
            "key": "G1",
            "title": "Race on the cache",
            "description": "Two requests write the cache at once.",
            "severity": "blocker",
            "links": {
                "reviewer-1": {"finding": 1, "severity": "blocker"},
                "reviewer-2": {"finding": 1, "severity": "high"},
                "reviewer-3": {"finding": 2, "severity": "blocker"},
            },
        },
        {
            "key": "G2",
            "title": "Magic number",
            "description": "x" * 5000,
            "severity": "low",
            "links": {"reviewer-3": {"finding": 1, "severity": "low"}},
        },
    ],
    "reviews": {
        reviewer: {
            "summary": "...",
            "findings": [
                {
                    "finding": number,
                    "severity": "high",
                    "title": f"{reviewer}'s finding {number}",
                    "file": "app/cache.py",
                    "line": line,
                    "detail": "what is wrong",
                    "fix": "the fix",
                }
                for number, line in ((1, 7), (2, None))
            ],
        }
        for reviewer in ("reviewer-1", "reviewer-2", "reviewer-3")
    },
}


def test_a_unanimous_finding_is_to_fix_and_the_others_are_left_without_a_verdict() -> None:
    # The verifier checked G1, a blocker, and was unsure. G2 is low: it has no verdict.
    checks = [{"key": "G1", "verdict": "unsure", "reason": "It turns on the load."}]
    agreed = full_cycle.agreed({**REVIEW, "checks": checks})

    (unanimous,), (unsettled,) = agreed["to_fix"], agreed["left"]
    assert (unanimous["key"], unanimous["found"]) == ("G1", "3/3")
    assert (unsettled["key"], unsettled["found"]) == ("G2", "1/3")
    assert unanimous["check"] == {"verdict": "unsure", "reason": "It turns on the load."}
    assert unsettled["check"] is None
    # Each place once: two reviewers found line 7, and one names no line.
    assert unanimous["where"] == "app/cache.py:7, app/cache.py"
    # A unanimous finding holds its reviewers' own findings, for the agent of the fix. An
    # unsettled one holds none, and a long description is cut.
    assert [f["reviewer"] for f in unanimous["findings"]] == [
        "reviewer-1",
        "reviewer-2",
        "reviewer-3",
    ]
    assert unanimous["findings"][2]["title"] == "reviewer-3's finding 2"
    assert [f["detail"] for f in unanimous["findings"]] == ["what is wrong"] * 3
    assert "findings" not in unsettled
    assert len(unsettled["description"]) == full_cycle.MOST_DESCRIPTION_CHARS

    work = full_cycle.work([], [], [])
    code_task = {"response": {"summary": "Done."}, "pull_requests": [{"url": PULL_REQUEST}]}
    review = {**REVIEW, "checks": checks}
    found = full_cycle.outcome(work, code_task, PULL_REQUEST, review)
    assert found == {
        "pull_request": PULL_REQUEST,
        "work": "implement",
        "pushed": True,
        "state": "found",
        "tier": "quick",
        "review": agreed,
        "refuted": [],
    }
    clean = full_cycle.outcome(work, code_task, PULL_REQUEST, {**REVIEW, "findings": []})
    assert clean["state"] == "clean"
    # The deep review ends its round the same way, and a quick loop that is not clean ends it
    # with its own last review.
    deep = full_cycle.deep_outcome([clean], review)
    assert (deep["state"], deep["tier"], deep["review"]) == ("found", "deep", agreed)
    assert deep["quick"] == [
        {"work": "implement", "pushed": True, "state": "clean", "to_fix": 0, "left": 0}
    ]
    stuck = full_cycle.deep_outcome([found], None)
    assert (stuck["state"], stuck["tier"], stuck["review"]) == ("stuck", "quick", agreed)
    assert stuck["deep"] is None


def _split(*cards: tuple[str, str, str | None]) -> dict[str, Any]:
    """A review as ``agreed`` splits it: each card's title, where it goes, and its verdict."""
    split: dict[str, Any] = {"to_fix": [], "left": []}
    for title, to, verdict in cards:
        check = {"verdict": verdict, "reason": "why"} if verdict else None
        split[to].append({"key": "G1", "title": title, "check": check})
    return split


def test_a_round_hands_on_the_refuted_findings_until_the_triage() -> None:
    # A quick review refutes "Retry": the round hands it on, with its review's tier.
    first = full_cycle.refuted(
        [], _split(("Retry", "left", "refuted"), ("Typo", "left", None)), "quick"
    )
    assert first == [
        {
            "key": "G1",
            "title": "Retry",
            "check": {"verdict": "refuted", "reason": "why"},
            "tier": "quick",
        }
    ]
    # A later review that finds it no more, or leaves it unsure, keeps it.
    assert full_cycle.refuted(first, _split(), "quick") == first
    assert full_cycle.refuted(first, _split(("Retry", "left", "unsure")), "deep") == first
    # One that refutes it again holds the later one, once. One that sends it to the fix drops it.
    again = full_cycle.refuted(first, _split(("Retry", "left", "refuted")), "deep")
    assert [(f["title"], f["tier"]) for f in again] == [("Retry", "deep")]
    assert full_cycle.refuted(first, _split(("Retry", "to_fix", "confirmed")), "deep") == []

    # The triage adds the refuted findings of earlier reviews that no card holds, keyed E1, ...
    review = _split(("Probe", "left", "unsure"), ("Retry", "left", "refuted"))
    carried = [
        {
            "key": "G2",
            "title": "Cache",
            "check": {"verdict": "refuted", "reason": "w"},
            "tier": "quick",
        },
        {
            "key": "G1",
            "title": "Retry",
            "check": {"verdict": "refuted", "reason": "w"},
            "tier": "deep",
        },
    ]
    last = {
        "pull_request": PULL_REQUEST,
        "state": "clean",
        "tier": "deep",
        "review": review,
        "refuted": carried,
        "quick": [{"work": "implement", "pushed": True, "state": "clean"}],
        "deep": {"state": "clean"},
    }
    brief = full_cycle.triage_brief([last])
    assert [(f["key"], f["title"], f.get("tier")) for f in brief["findings"]] == [
        ("G1", "Probe", None),
        ("G1", "Retry", None),
        ("E1", "Cache", "quick"),
    ]


def _group(key: str, severity: str, reviewers: int) -> dict[str, Any]:
    """A merged finding of ``REVIEW``'s reviewers, which the first ``reviewers`` of them found."""
    return {
        "key": key,
        "title": f"Finding {key}",
        "description": "...",
        "severity": severity,
        "links": {
            f"reviewer-{n}": {"finding": 1, "severity": severity} for n in range(1, reviewers + 1)
        },
    }


@pytest.mark.parametrize(
    ("severity", "reviewers", "verdict", "to"),
    [
        # A low finding gets no verdict: the votes alone decide.
        ("low", 3, None, "to_fix"),
        ("low", 1, None, "left"),
        # A confirmed finding is to fix, whatever its votes.
        ("medium", 1, "confirmed", "to_fix"),
        ("high", 2, "confirmed", "to_fix"),
        ("blocker", 3, "confirmed", "to_fix"),
        # Unsure keeps the votes' say.
        ("high", 3, "unsure", "to_fix"),
        ("high", 2, "unsure", "left"),
        # Refuted goes to the person, a unanimous finding too.
        ("blocker", 3, "refuted", "left"),
        ("medium", 1, "refuted", "left"),
    ],
)
def test_the_verifier_s_verdict_and_the_votes_say_what_the_agent_fixes(
    severity: str, reviewers: int, verdict: str | None, to: str
) -> None:
    checks = [{"key": "G1", "verdict": verdict, "reason": "why"}] if verdict else []
    review = {**REVIEW, "findings": [_group("G1", severity, reviewers)], "checks": checks}

    split = full_cycle.agreed(review)

    (card,) = split[to]
    other = "left" if to == "to_fix" else "to_fix"
    assert split[other] == []
    assert card["check"] == ({"verdict": verdict, "reason": "why"} if verdict else None)
    # A finding to fix carries its reviewers' own findings to the agent of the fix.
    assert ("findings" in card) is (to == "to_fix")


def test_the_verifier_reads_the_medium_findings_and_the_more_severe_ones_alone() -> None:
    review = {
        **REVIEW,
        "findings": [
            _group("G1", "blocker", 1),
            _group("G2", "high", 3),
            _group("G3", "medium", 2),
            _group("G4", "low", 3),
        ],
    }

    brief = json.loads(
        full_cycle.verify_brief(
            review, "The task.", "nvidia.fabric.codex", "openai", "gpt-5.6-luna", "low"
        )
    )

    # The implementer's model, and the reviewers' instructions.
    assert brief["agent"] == {
        "harness": "nvidia.fabric.codex",
        "model_provider": "openai",
        "model": "gpt-5.6-luna",
        "effort": "low",
    }
    assert brief["instructions"] == "The task."
    # Whatever their votes, each with its reviewers' own findings.
    assert [(f["key"], f["severity"]) for f in brief["findings"]] == [
        ("G1", "blocker"),
        ("G2", "high"),
        ("G3", "medium"),
    ]
    assert [len(f["findings"]) for f in brief["findings"]] == [1, 3, 2]
    assert brief["findings"][0]["findings"][0]["detail"] == "what is wrong"

    # The checks join the review. A check of no finding of it fails the round.
    verification = {
        "harness": "nvidia.fabric.codex",
        "model": "gpt-5.6-luna",
        "effort": "low",
        "checks": [{"key": "G1", "verdict": "refuted", "reason": "It is guarded."}],
    }
    verified = full_cycle.verified(review, verification)
    assert verified["checks"] == verification["checks"]
    assert verified["verified_by"] == {
        "harness": "nvidia.fabric.codex",
        "model": "gpt-5.6-luna",
        "effort": "low",
    }
    for wrong in ({"key": "G9", "verdict": "refuted"}, {"key": "G1", "verdict": "maybe"}):
        with pytest.raises(ValueError, match="the verifier's check is not of the review"):
            full_cycle.verified(review, {**verification, "checks": [{**wrong, "reason": "."}]})


def test_the_agent_s_work_follows_from_the_rounds_before() -> None:
    quick = {"review": {"to_fix": ["Q"]}, "refuted": [{"title": "Q's"}]}
    deep = {"review": {"to_fix": ["D"]}, "refuted": [{"title": "D's"}]}
    marked = [{"title": "No timeout on the probe", "note": "Use {the} client's."}]

    # No round yet: the implementation. Then the nearest loop's last round says what to do, and
    # hands on its refuted findings. A person's round starts with none.
    implement = full_cycle.work([], [], [])
    review = full_cycle.work([{"marked": marked}], [deep], [{"review": {}}, quick])
    after_deep = full_cycle.work([{"marked": marked}], [deep], [])
    rework = full_cycle.work([{"marked": []}, {"marked": marked}], [], [])
    nothing = full_cycle.work([{"marked": []}], [], [])
    assert [json.loads(w) for w in (implement, review, after_deep, rework, nothing)] == [
        {"kind": "implement", "refuted": []},
        {"kind": "review", "tier": "quick", **quick},
        {"kind": "review", "tier": "deep", **deep},
        {"kind": "rework", "findings": marked, "refuted": []},
        {"kind": "none", "refuted": []},
    ]
    assert [full_cycle.work_kind(w) for w in (implement, review, rework, nothing)] == [
        "work",
        "work",
        "work",
        "none",
    ]

    # The implementation reads the task itself, and a fix reads a question with its findings.
    assert full_cycle.prompt(implement, TASK, WORK) == TASK
    asked = full_cycle.prompt(review, TASK, WORK)
    assert asked.startswith("A review found the problems below")
    assert '[\n  "Q"\n]' in asked
    asked = full_cycle.prompt(rework, TASK, WORK)
    assert asked.startswith(f"A person read the reviews of the work on the branch {WORK}")
    assert f"Commit the fix on {WORK}." in asked
    assert TASK in asked
    assert '"note": "Use {the} client\'s."' in asked

    # A fix of a review's findings with no commit gets no review: the round is stuck, and holds
    # the review whose findings got no fix. Any other work gets its reviews.
    silent: dict[str, Any] = {"pull_requests": []}
    pushed = {"pull_requests": [{"url": PULL_REQUEST}]}
    assert full_cycle.review_gate(review, silent) == "stuck"
    assert full_cycle.review_gate(review, pushed) == "review"
    assert full_cycle.review_gate(rework, silent) == "review"
    assert full_cycle.review_gate(nothing, None) == "review"
    assert full_cycle.review_gate(implement, silent) == "review"
    assert full_cycle.outcome(after_deep, silent, PULL_REQUEST, None) == {
        "pull_request": PULL_REQUEST,
        "work": "review",
        "pushed": False,
        "state": "stuck",
        "tier": "deep",
        **deep,
    }


def test_the_ledger_reads_back_what_it_wrote() -> None:
    entries = [
        {"decision": "ignore", "title": "A | B --> C", "where": "a.py:1", "note": "<!-- no -->"},
        {"decision": "defer", "title": "Later", "where": "", "note": ""},
    ]

    body = full_cycle.ledger_body(entries)

    assert body.startswith(full_cycle.LEDGER)
    assert full_cycle.entries_of(body) == entries
    assert "| ignored | A \\| B --> C | a.py:1 | <!-- no --> |" in body
    # The data's own comment ends once: a decision's text holds no end of a comment there.
    assert body.count("-->") == 4
    for broken in (full_cycle.LEDGER, body.replace('"decision": "ignore"', '"decision": "x"')):
        with pytest.raises(RuntimeError, match="ledger of review decisions is not as the flow"):
            full_cycle.entries_of(broken)


def test_the_ledger_keeps_the_last_decisions_that_fit_in_one_comment() -> None:
    def decisions(count: int, note: str) -> list[dict[str, Any]]:
        return [
            {"decision": "ignore", "title": f"Finding {n:03d}", "where": "a.py:1", "note": note}
            for n in range(count)
        ]

    few = decisions(20, "n" * 500)
    assert full_cycle.fitting(few) == few

    # A hundred decisions with long notes make far more than GitHub takes: each is written
    # twice, in the table and in the data.
    many = decisions(100, "n" * 500)
    assert len(full_cycle.ledger_body(many)) > 100_000 > COMMENT
    kept = full_cycle.fitting(many)
    assert 40 < len(kept) < 100
    assert kept == many[-len(kept) :]
    assert len(full_cycle.ledger_body(kept).encode()) <= full_cycle.MOST_LEDGER_BYTES
    assert (
        len(full_cycle.ledger_body(many[-len(kept) - 1 :]).encode()) > full_cycle.MOST_LEDGER_BYTES
    )

    # The bound is in bytes, which are never fewer than GitHub's characters; and "<" travels as
    # six characters in the ledger's data.
    for note in ("é" * 500, "<" * 500):
        wide = full_cycle.fitting(decisions(100, note))
        assert 0 < len(wide) < len(kept)
        assert len(full_cycle.ledger_body(wide).encode()) <= full_cycle.MOST_LEDGER_BYTES
    assert full_cycle.fitting([]) == []


def test_a_loop_is_settled_once_clean_or_stuck_or_at_its_last_round() -> None:
    assert full_cycle.settled([{"state": "found"}, {"state": "clean"}], 2, 5)
    assert full_cycle.settled([{"state": "stuck"}], 1, 5)
    assert not full_cycle.settled([{"state": "found"}], 4, 5)
    assert full_cycle.settled([{"state": "found"}], 5, 5)
    assert full_cycle.gate([{"state": "found"}]) == "stuck"
    assert full_cycle.gate([{"state": "clean"}]) == "clean"

    # The person's loop fails the run at its last round without Ready.
    assert full_cycle.approved([{"verdict": "ready"}], 20)
    assert not full_cycle.approved([{"verdict": "rework"}], 19)
    with pytest.raises(RuntimeError, match="asked for a rework 20 times"):
        full_cycle.approved([{"verdict": "rework"}], 20)


def _loop(flow: str, name: str) -> LoopStep:
    step = load_flow_file(PACK / "flows" / f"{flow}.yaml").step(name)
    assert isinstance(step, LoopStep)
    return step


def test_the_loops_cycles_are_the_request_s_and_their_exit_conditions_know_them() -> None:
    person_s = _loop("full_cycle_code_review", "rounds")
    deep = _loop("full_cycle_code_review_round", "deep")
    quick = _loop("deep_review_round", "quick")

    assert (person_s.max_cycles, deep.max_cycles, quick.max_cycles) == (20, 3, 5)
    assert person_s.max_cycles == full_cycle.MAX_ROUNDS
    for loop in (deep, quick):
        (exit_condition,) = (s for s in loop.steps if s.name == loop.exit_condition)
        assert exit_condition.fixed_params == {"most": loop.max_cycles}  # type: ignore[union-attr]


def test_the_agent_s_work_is_one_code_task_first_in_the_innermost_round() -> None:
    quick = load_flow_file(PACK / "flows" / "quick_review_round.yaml")

    # The implementer, then the reviewers: every loop's round ends with a review.
    assert [step.name for step in quick.steps][:3] == ["work", "work_kind", "implementer"]
    # No other flow of the cycle runs a code task: the implementation and each fix are this one.
    # The other agents, the reviewers and the verifier, run review tasks, which change nothing.
    assert (PACK / "flows" / "quick_review_round.yaml").read_text().count("m3_tasks:code_task") == 1
    for name in ("full_cycle_code_review", "full_cycle_code_review_round", "deep_review_round"):
        assert "m3_tasks:code_task" not in (PACK / "flows" / f"{name}.yaml").read_text()


def test_ci_fix_runs_on_the_implementer() -> None:
    quick = load_flow_file(PACK / "flows" / "quick_review_round.yaml")
    (reviewers,) = (step for step in quick.steps if step.name == "reviewers")
    case = reviewers.case("review")  # type: ignore[union-attr]
    assert case is not None
    steps = {step.name: step for step in case.steps}

    ci_agent, ci = steps["ci_agent"], steps["ci"]
    assert {k: str(v) for k, v in ci_agent.params.items()} == {  # type: ignore[union-attr]
        "harness": "inputs.implementer_harness",
        "provider": "inputs.implementer_provider",
        "model": "inputs.implementer_model",
    }
    assert {k: str(v) for k, v in ci.params.items()} == {  # type: ignore[union-attr]
        "pull_request": "tasks.pull_request",
        "agent": "tasks.ci_agent",
        "effort": "inputs.implementer_effort",
    }
    assert not ci.fixed_params  # type: ignore[union-attr]
    # ci_fix's plan takes the implementer as it is.
    row = full_cycle.ci_agent("nvidia.fabric.codex", "openai", "gpt-5.6-luna")
    plan = multi_review_ci.plan(PULL_REQUEST, row, "low")
    assert plan["agent"] == {
        "harness": "nvidia.fabric.codex",
        "model_provider": "openai",
        "model": "gpt-5.6-luna",
    }
    assert plan["effort"] == "low"


def test_the_pack_brings_the_queue_of_the_triage() -> None:
    queues = tomllib.loads((PACK / "flows" / "queues.toml").read_text())["queues"]
    assert queues[TRIAGE] == {"kind": "external"}
    # The console lists the triage in My Queue, and its caller completes it for a person.
    compose = (EXAMPLE / "compose.yaml").read_text()
    assert f"M3_FACTORY_CONSOLE_MY_QUEUES: review-ack,{TRIAGE}" in compose
    roles = tomllib.loads((EXAMPLE / "neorc" / "roles.toml").read_text())["roles"]
    assert f"neorc/queues/{TRIAGE}:respond" in roles["m3-console"]["permissions"]
