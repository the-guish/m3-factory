"""examples/extensions: the flow full_cycle_code_review of the pack multi-review, in neorc's
cluster.

The flow takes a task to a pull request that a person calls ready, in three nested loops. Every
round of the innermost one starts with the code agent's work on m3/<branch>: the implementation,
the fix of what every reviewer of a review found, or a person's rework. ci_fix and the multi
reviews follow it, and a person triages the rest. A stand-in for GitHub's API, in this process,
holds the branches, the pull request, its checks and its comments. One scripted agent stands in
for every agent: the implementer, the reviewers, the consolidation and the fixes. The test
answers the triage as a person would.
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
from neorc_core import NeorcError, RunStatus
from neorc_core.flows import LoopStep, load_flow_file
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import close_runner, runner_names, use_runner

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
            if pull and pull["state"] == "open" and query.get("head") == f"{owner}:{pull['head']}":
                return 200, [{"html_url": PULL_REQUEST, "base": {"ref": pull["base"]}}]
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


Found = list[tuple[str, int]]
"""What one multi review finds: each finding's title, and how many of its reviewers find it."""


class Agents(Runner):
    """Every agent of the flow: the implementer, the reviewers, the consolidation, the fixes.

    ``quick`` and ``deep`` say what each review of the tier finds, in order; a review past the
    list finds nothing. A code task whose kind is in ``silent`` commits nothing.
    """

    def __init__(self, github: StandInGitHub, quick: list[Found], deep: list[Found]) -> None:
        self.github = github
        self.found = {"quick": list(quick), "deep": list(deep)}
        self.silent: set[str] = set()
        self.did: list[str] = []
        """What ran, in order: implement, quick, deep, fix, rework."""
        self.code: list[dict[str, Any]] = []
        self.reviewers: list[tuple[str, str, str]] = []
        """Each reviewer's tier, model and effort."""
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
        if properties == {"findings"}:
            reviews = stand_in_agent._reviews_in(inputs["prompt"])
            self._slot = 0
            return Outcome(
                result={"response": stand_in_agent._consolidation(reviews), "usage": None}
            )
        return self._review(inputs)

    def _code(self, inputs: dict[str, Any]) -> Outcome:
        prompt = str(inputs["prompt"])
        kind = (
            "fix"
            if prompt.startswith("Every reviewer of a review found")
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
        effort = inputs["harness"]["settings"]["reasoning_effort"]
        model = inputs["model"]["model"]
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
                "severity": "high",
                "title": title,
                "file": "app/health.py",
                "line": 10 + number,
                "detail": f"{title}: what is wrong, and why it matters.",
                "fix": f"The fix of {title}.",
            }
            for number, (title, by) in enumerate(self._found)
            if by > self._slot
        ]
        self._slot += 1
        return Outcome(result={"response": {"summary": "A scripted review.", "findings": findings}})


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
    implementation runs on."""
    scripted = Agents(github, quick, deep)
    use_runner(scripted, "stand-in-agent")
    use_runner(scripted, None)
    return scripted


INPUTS: dict[str, JsonValue] = {"task": TASK, "branch": BRANCH, "repository": REPOSITORY}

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


async def ended(cluster: LocalCluster, *answers: Answer) -> tuple[Any, list[dict[str, Any]]]:
    """A run of the flow to its end, with a person's answers. Returns its output and the
    triages' briefs."""
    run = await cluster.client.start_run("full_cycle_code_review", INPUTS)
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
    assert f"in the pull request {PULL_REQUEST}: Add a health check." in fix["prompt"]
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
        "The reviews are clean: no finding of every reviewer is left. 2 findings left to decide. "
        "3 quick reviews and 2 deep reviews ran, with 2 fixes."
    )

    # The rework fixes what the person marked Fix, with the note and the task.
    rework = scripted.code[3]["prompt"]
    assert rework.startswith(f"A person read the reviews of the pull request {PULL_REQUEST}")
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
    # Each round starts with the agent's work, and holds the work that the next one starts with.
    assert output["rounds"][0]["work"] == {
        "kind": "implement",
        "pushed": True,
        "summary": "The implement is done.",
    }
    assert output["rounds"][0]["next"]["kind"] == "rework"
    assert [f["title"] for f in output["rounds"][0]["next"]["findings"]] == [
        "No timeout on the probe"
    ]
    assert output["rounds"][1]["work"] == {
        "kind": "rework",
        "pushed": True,
        "summary": "The rework is done.",
    }
    assert output["rounds"][1]["next"] is None
    # The quick review reads each fix before the deep review does.
    assert [
        [(q["work"], q["state"]) for q in deep["quick"]] + [deep["state"]]
        for deep in output["rounds"][0]["deep_rounds"]
    ] == [
        [("implement", "found"), ("review", "clean"), "found"],
        [("review", "clean"), "clean"],
    ]
    assert [f["title"] for f in output["deferred"]] == ["Probe is not documented"]
    assert output["not_done"] == []
    report = str(output["report"])
    assert report.startswith(
        f"## Full cycle code review of {PULL_REQUEST}\n\nA person called it ready after 2 rounds."
    )
    assert "| 1 | 2 | 3 | 2 | clean | rework |" in report
    assert "| Magic number | 1/3 | ignore | It is a protocol constant. |" in report
    assert (
        "### Deferred\n\n- Probe is not documented (`app/health.py:10`): After the docs" in report
    )

    # The implementation and the rework have two hours, and a review's fix has one.
    limits = [deadline - started for deadline in scripted.deadlines]
    for limit, minutes in zip(limits, (120, 60, 60, 120), strict=True):
        assert timedelta(minutes=minutes - 1) < limit < timedelta(minutes=minutes + 1)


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
        "The quick review is stuck: its last round still found 1 finding of every reviewer. "
        "Decide on each. 5 quick reviews and 0 deep reviews ran, with 4 fixes."
    )
    # Rework with nothing marked Fix reviews again as the branch stands: no agent.
    assert scripted.did[10:] == ["quick", "deep"]
    assert "- Unbounded retry (`app/health.py:10`): ignored." in scripted.questions[5]
    assert clean["state"] == "clean"
    assert clean["findings"] == []
    assert clean["summary"].startswith(
        "The reviews are clean: no finding of every reviewer is left. No finding is left."
    )
    assert [r["verdict"] for r in output["rounds"]] == ["rework", "ready"]
    assert output["rounds"][0]["next"] == {"kind": "none", "pull_request": PULL_REQUEST}
    assert output["rounds"][1]["work"] == {"kind": "none", "pushed": False, "summary": ""}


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
        "The deep review is stuck: its last round still found 1 finding of every reviewer. "
        "Decide on each."
    )
    # Ready ends the run as it stands: a finding still marked Fix is listed as not done.
    assert output["rounds"][0]["next"] is None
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
        "The quick review is stuck: the agent committed no fix for its 1 finding of every reviewer."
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
        "The deep review is stuck: the agent committed no fix for its 1 finding of every reviewer."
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
    assert output["rounds"][1]["work"] == {
        "kind": "rework",
        "pushed": False,
        "summary": "The rework is done.",
    }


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


async def test_neorc_holds_the_triage_to_its_form(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    agents(github[0], quick=[], deep=[[("No timeout on the probe", 2), ("Magic number", 1)]])
    run = await cluster.client.start_run("full_cycle_code_review", INPUTS)
    while not (waiting := await cluster.manager.pending_tasks(TRIAGE)):
        await asyncio.sleep(0.05)
    task = waiting[0].task.id

    wrong: list[tuple[JsonValue, str]] = [
        ({"decision": ["fix"], "notes": [""], "verdict": "ready"}, "has 1 values"),
        (
            {"decision": ["fix", "later"], "notes": ["", ""], "verdict": "ready"},
            "item 2, is not one of fix, ignore, defer",
        ),
        (
            {"decision": ["fix", "ignore"], "notes": ["", ""], "verdict": "merge"},
            "field 'verdict' is not one of rework, ready",
        ),
        ({"decision": ["fix", "ignore"], "verdict": "ready"}, "no field 'notes'"),
    ]
    for result, why in wrong:
        with pytest.raises(NeorcError, match=why):
            await cluster.manager.complete_task(task, result=result)

    right: JsonValue = {
        "decision": ["ignore", "defer"],
        "notes": ["", "Later."],
        "verdict": "ready",
    }
    await cluster.manager.complete_task(task, result=right)
    done = await cluster.wait(run.id, timeout=60)
    assert done.status is RunStatus.SUCCEEDED, done.reason


@pytest.mark.parametrize(
    ("inputs", "error"),
    [
        ({"repository": "web"}, "repository: expected owner/name"),
        ({"branch": "feature/health check"}, "branch: expected a branch of words that git takes"),
        ({"branch": "feature/x.lock"}, "branch: expected a branch"),
        ({"branch": "/feature"}, "branch: expected a branch"),
        ({"task": "  "}, "task: expected the task's description"),
    ],
)
async def test_prepare_refuses_wrong_inputs_before_it_asks_github(
    inputs: dict[str, str], error: str
) -> None:
    given = {"repository": REPOSITORY, "branch": BRANCH, "task": TASK, **inputs}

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


def test_a_finding_of_every_reviewer_is_unanimous_and_the_others_are_unsettled() -> None:
    agreed = full_cycle.agreed(REVIEW)

    (unanimous,), (unsettled,) = agreed["unanimous"], agreed["unsettled"]
    assert (unanimous["key"], unanimous["found"]) == ("G1", "3/3")
    assert (unsettled["key"], unsettled["found"]) == ("G2", "1/3")
    # Each place once: two reviewers found line 7, and one names no line.
    assert unanimous["where"] == "app/cache.py:7, app/cache.py"
    assert [f["reviewer"] for f in unanimous["findings"]] == [
        "reviewer-1",
        "reviewer-2",
        "reviewer-3",
    ]
    assert unanimous["findings"][2]["title"] == "reviewer-3's finding 2"

    # A round keeps a finding without its reviewers' own findings, and a long description cut.
    implement = json.dumps({"kind": "implement", "pull_request": None})
    code_task = {"response": {"summary": "Done."}, "pull_requests": [{"url": PULL_REQUEST}]}
    found = full_cycle.outcome(implement, code_task, agreed)
    assert found["state"] == "found"
    assert found["pull_request"] == PULL_REQUEST
    assert found["work"] == {"kind": "implement", "pushed": True, "summary": "Done."}
    assert "findings" not in found["review"]["unanimous"][0]
    assert len(found["review"]["unsettled"][0]["description"]) == full_cycle.MOST_DESCRIPTION_CHARS
    # Its next round starts with the fix of the unanimous findings alone, each with its
    # reviewers' own findings.
    following = found["next"]
    assert (following["kind"], following["pull_request"]) == ("review", PULL_REQUEST)
    assert [f["key"] for f in following["findings"]] == ["G1"]
    assert [f["detail"] for f in following["findings"][0]["findings"]] == ["what is wrong"] * 3
    clean = full_cycle.outcome(implement, code_task, {**agreed, "unanimous": []})
    assert (clean["state"], clean["next"]) == ("clean", None)


def test_a_round_starts_with_the_work_that_the_round_before_left() -> None:
    first = full_cycle.first_work({"pull_request": None})
    fix = {"kind": "review", "pull_request": PULL_REQUEST, "findings": [{"title": "Race"}]}

    # The first round of a loop takes the loop's first work, and a later one the round before's.
    assert json.loads(first) == {"kind": "implement", "pull_request": None}
    assert full_cycle.work(first, []) == first
    assert json.loads(full_cycle.work(first, [{"next": None}, {"next": fix}])) == fix

    rework = json.dumps({**fix, "kind": "rework"})
    nothing = json.dumps({"kind": "none", "pull_request": PULL_REQUEST})
    assert [full_cycle.work_kind(w) for w in (first, json.dumps(fix), rework, nothing)] == [
        "implement",
        "fix",
        "fix",
        "none",
    ]
    with pytest.raises(ValueError, match="work: expected a round's work"):
        full_cycle.work_kind(json.dumps({"kind": "merge"}))

    # A fix of a review's findings with no commit gets no review: the round is stuck. Any other
    # work gets its reviews.
    assert full_cycle.review_gate(json.dumps(fix), {"pushed": False}) == "stuck"
    assert full_cycle.review_gate(json.dumps(fix), {"pushed": True}) == "review"
    assert full_cycle.review_gate(rework, {"pushed": False}) == "review"
    assert full_cycle.review_gate(nothing, None) == "review"
    assert full_cycle.review_gate(first, {"pull_requests": []}) == "review"
    stuck = full_cycle.outcome(json.dumps(fix), {"pushed": False, "summary": "No change."}, None)
    assert stuck == {
        "pull_request": PULL_REQUEST,
        "state": "stuck",
        "review": None,
        "work": {"kind": "review", "pushed": False, "summary": "No change."},
        "next": None,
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


def test_the_agent_s_work_is_the_first_thing_of_the_innermost_round() -> None:
    quick = load_flow_file(PACK / "flows" / "quick_review_round.yaml")
    names = [step.name for step in quick.steps]

    # The implementer, then the reviewers: every loop's round ends with a review.
    assert names == ["work", "work_kind", "implementer", "review_gate", "reviewers", "outcome"]
    # No other flow of the cycle runs an agent's code task.
    for name in ("full_cycle_code_review", "full_cycle_code_review_round", "deep_review_round"):
        assert "m3-code" not in (PACK / "flows" / f"{name}.yaml").read_text()


def test_the_pack_brings_the_runner_of_the_fixes_and_the_queue_of_the_triage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "path", list(sys.path))
    offered = runner_names({"M3_RUNNER_PACKS": str(PACKS)})
    assert offered["multi-review-fix"] == "multi_review_fix:ReviewFix"

    queues = tomllib.loads((PACK / "flows" / "queues.toml").read_text())["queues"]
    assert queues[TRIAGE] == {"kind": "external"}
    # The console lists the triage in My Queue, and its caller completes it for a person.
    compose = (EXAMPLE / "compose.yaml").read_text()
    assert f"M3_FACTORY_CONSOLE_MY_QUEUES: review-ack,{TRIAGE}" in compose
    roles = tomllib.loads((EXAMPLE / "neorc" / "roles.toml").read_text())["roles"]
    assert f"neorc/queues/{TRIAGE}:respond" in roles["m3-console"]["permissions"]


def test_the_runner_of_the_fixes_asks_by_the_brief_s_kind() -> None:
    from multi_review_fix import fix_question

    brief = {
        "kind": "rework",
        "pull_request": PULL_REQUEST,
        "title": "Add a health check",
        "branch": WORK,
        "head": _sha(4),
        "task": TASK,
        "findings": [{"title": "No timeout on the probe", "note": "Use {the} client's."}],
    }

    asked = fix_question(brief)

    assert asked.startswith(f"A person read the reviews of the pull request {PULL_REQUEST}")
    assert f"Commit the fix on {WORK}." in asked
    assert '"note": "Use {the} client\'s."' in asked
    assert fix_question({**brief, "kind": "review"}).startswith("Every reviewer of a review")
    with pytest.raises(ValueError, match="kind: expected one of review, rework"):
        fix_question({**brief, "kind": "ci"})
    with pytest.raises(ValueError, match="findings: expected one finding at least"):
        fix_question({**brief, "findings": []})
