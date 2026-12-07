"""examples/extensions: the flow ci_fix of the pack multi-review, in neorc's cluster.

The flow waits for CI on a pull request, has a code agent fix what fails, and loops until CI
passes. A stand-in for GitHub's API, in this process, holds the pull request, its checks and its
jobs' logs. The agent is a stand-in runner of the code worker, which "pushes" its fix by moving
the pull request's head to a commit whose checks it chooses.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
CODE_WORKER = EXAMPLE / "code-worker"
REPOSITORY = "example/web"
PULL_REQUEST = f"https://github.com/{REPOSITORY}/pull/7"
BRANCH = "m3/fix-login"

sys.path.insert(0, str(PACK / "functions"))
import multi_review_ci  # noqa: E402
from packs_testing import code_location, forget_modules  # noqa: E402


def _sha(n: int) -> str:
    return f"{n:040x}"


def check(
    name: str, conclusion: str | None, *, id: int, app: str = "github-actions"
) -> dict[str, Any]:
    return {
        "id": id,
        "name": name,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "html_url": f"https://github.com/{REPOSITORY}/runs/{id}",
        "app": {"slug": app},
        "output": {"title": f"{name}: {conclusion}", "summary": None, "text": None},
    }


class StandInGitHub:
    """GitHub's API for one pull request: its head, the checks of each commit, the jobs' logs."""

    def __init__(self) -> None:
        self.head = _sha(1)
        self.ref = BRANCH
        self.state = "open"
        self.fork = False
        self.checks: dict[str, list[dict[str, Any]]] = {}
        self.statuses: dict[str, list[dict[str, Any]]] = {}
        self.pending_reads: dict[str, int] = {}
        """How many reads of a commit's checks see them still running."""
        self.logs: dict[int, str] = {}
        self.annotations: dict[int, list[dict[str, Any]]] = {}
        self.tokens: set[str | None] = set()

    def push(self, checks: list[dict[str, Any]], *, pending_reads: int = 0) -> str:
        sha = _sha(int(self.head, 16) + 1)
        self.head = sha
        self.checks[sha] = checks
        self.pending_reads[sha] = pending_reads
        return sha

    def answer(self, path: str) -> tuple[int, Any, dict[str, str]]:
        repo = f"/repos/{REPOSITORY}"
        if path == f"{repo}/pulls/7":
            return (
                200,
                {
                    "state": self.state,
                    "title": "Fix the login",
                    "head": {
                        "sha": self.head,
                        "ref": self.ref,
                        "repo": {"full_name": "someone/web" if self.fork else REPOSITORY},
                    },
                },
                {},
            )
        if match := re.fullmatch(rf"{repo}/commits/(\w+)/check-runs", path):
            sha = match.group(1)
            runs = self.checks.get(sha, [])
            if self.pending_reads.get(sha, 0) > 0:
                self.pending_reads[sha] -= 1
                runs = [{**r, "status": "in_progress", "conclusion": None} for r in runs]
            return 200, {"total_count": len(runs), "check_runs": runs}, {}
        if match := re.fullmatch(rf"{repo}/commits/(\w+)/status", path):
            return 200, {"statuses": self.statuses.get(match.group(1), [])}, {}
        if match := re.fullmatch(rf"{repo}/check-runs/(\d+)/annotations", path):
            return 200, self.annotations.get(int(match.group(1)), []), {}
        if match := re.fullmatch(rf"{repo}/actions/jobs/(\d+)/logs", path):
            # GitHub redirects to the log's own store.
            return 302, None, {"Location": f"/blob/logs/{match.group(1)}"}
        if match := re.fullmatch(r"/blob/logs/(\d+)", path):
            return 200, self.logs.get(int(match.group(1)), ""), {}
        return 404, {"message": "Not Found"}, {}


@pytest.fixture
def github() -> Iterator[tuple[StandInGitHub, str]]:
    stand_in = StandInGitHub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if not path.startswith("/blob/"):
                stand_in.tokens.add(self.headers.get("Authorization"))
            status, body, headers = stand_in.answer(path)
            data = (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield stand_in, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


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
    monkeypatch.syspath_prepend(str(CODE_WORKER / "runners"))
    monkeypatch.setenv("M3_RUNNERS", _image_env()["M3_RUNNERS"])
    monkeypatch.setenv("M3_RUNNER_PACKS", str(PACKS))
    monkeypatch.setenv("M3_RUNNER", "receipt")
    monkeypatch.setenv("MULTI_REVIEW_AGENT", "stand-in-agent")
    # The functions worker's token, which every pack's functions share, in a file as Compose
    # hands it.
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
    use_runner(None, "stand-in-agent")
    forget_modules()


class Fixer(Runner):
    """The agent of a fix: it commits, and the worker "pushes" the commit with ``next_checks``."""

    def __init__(self, github: StandInGitHub, *rounds: list[dict[str, Any]]) -> None:
        self.github = github
        self.rounds = list(rounds)
        self.asked: list[dict[str, Any]] = []
        self.deadlines: list[datetime] = []

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        inputs: Any = task.inputs
        self.asked.append(inputs)
        self.deadlines.append(deadline)
        if not self.rounds:
            return Outcome(
                result={
                    "response": {"summary": "Nothing to change."},
                    "usage": None,
                    "pull_requests": [],
                    "uncommitted": [],
                    "failed": [],
                }
            )
        self.github.push(self.rounds.pop(0))
        return Outcome(
            result={
                "response": {"summary": f"Fixed round {len(self.asked)}."},
                "usage": {"input_tokens": 10},
                "pull_requests": [
                    {"repository": REPOSITORY, "branch": BRANCH, "url": PULL_REQUEST}
                ],
                "uncommitted": [],
                "failed": [],
            }
        )


async def errors_of(cluster: LocalCluster, run_id: Any) -> str:
    """The errors of every failed task of a run, and of its sub-flows' runs."""
    errors = [str(t.error) for t in await cluster.manager.run_tasks(run_id) if t.error]
    for sub in await cluster.manager.sub_runs(run_id):
        errors.append(await errors_of(cluster, sub.id))
    return "\n".join(errors)


OPUS = {
    "harness": "nvidia.fabric.claude",
    "model_provider": "anthropic",
    "model": "claude-opus-5-5",
}
LUNA = {"harness": "nvidia.fabric.codex", "model_provider": "openai", "model": "gpt-5.6-luna"}


def fix_of(
    agent: dict[str, str] = OPUS, effort: str = "high", link: str = PULL_REQUEST
) -> dict[str, JsonValue]:
    return {"pull_request": link, "agent": json.dumps(agent), "effort": effort}


DCO = check("DCO sign-off and no AI", "failure", id=90)
SIGNATURES = check("verified signatures", "failure", id=91)


async def test_ci_that_passes_needs_no_fix_and_the_signature_checks_are_skipped(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.checks[stand_in.head] = [check("tests", "success", id=1), DCO, SIGNATURES]
    stand_in.statuses[stand_in.head] = [
        {"context": "DCO", "state": "failure", "target_url": None, "description": "unsigned"}
    ]
    stand_in.pending_reads[stand_in.head] = 3
    fixer = Fixer(stand_in)
    use_runner(fixer, "stand-in-agent")

    run = await cluster.run("ci_fix", fix_of(), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    output: Any = run.output
    assert output["state"] == "passed"
    assert output["head"] == _sha(1)
    assert [(r["state"], r["fix"]) for r in output["rounds"]] == [("passed", None)]
    assert output["rounds"][0]["ci"]["skipped"] == [
        "DCO",
        "DCO sign-off and no AI",
        "verified signatures",
    ]
    assert "Skipped: DCO, DCO sign-off and no AI, verified signatures." in output["report"]
    assert fixer.asked == []
    # The handlers send the token; the log's own store gets none.
    assert stand_in.tokens == {"Bearer the-token"}


async def test_failed_ci_gets_a_fix_on_the_pull_request_s_branch_until_it_passes(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.checks[stand_in.head] = [
        check("tests", "failure", id=1),
        check("lint", "success", id=2),
        DCO,
    ]
    # As GitHub writes a job's log: the failed step ends with an error line, and the job's
    # cleanup and its services' logs come after it.
    stand_in.logs[1] = (
        "set up\n" * 2000
        + "FAILED tests/test_login.py::test_expired - KeyError\n"
        + "##[error]Process completed with exit code 1.\n"
        + "Post job cleanup.\n"
        + "postgres: database system is shut down\n" * 400
    )
    stand_in.annotations[1] = [
        {
            "path": "app/login.py",
            "start_line": 12,
            "annotation_level": "failure",
            "message": "KeyError: 'expires'",
        }
    ]
    fixer = Fixer(
        stand_in,
        # The first fix mends the tests, and breaks the lint, whose checks run a while.
        [check("tests", "success", id=3), check("lint", "failure", id=4), DCO],
        [check("tests", "success", id=5), check("lint", "success", id=6), DCO],
    )
    stand_in.logs[4] = "E501 line too long\n"
    use_runner(fixer, "stand-in-agent")

    # A link with a slash at its end is the same pull request.
    started = datetime.now(UTC)
    run = await cluster.run("ci_fix", fix_of(LUNA, "medium", PULL_REQUEST + "/"), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    output: Any = run.output
    # Each round fixes once, and waits for CI on its fix.
    assert [(r["ci"]["state"], r["state"]) for r in output["rounds"]] == [
        ("failed", "failed"),
        ("failed", "passed"),
    ]
    assert output["head"] == _sha(3)
    fixes = [r["fix"] for r in output["rounds"]]
    assert [(f["before"], f["after"], f["fixed"], f["ci"]["head"]) for f in fixes] == [
        (_sha(1), _sha(2), ["tests"], _sha(2)),
        (_sha(2), _sha(3), ["lint"], _sha(3)),
    ]
    assert fixes[0]["summary"] == "Fixed round 1."
    assert fixes[0]["usage"] == {"input_tokens": 10}
    report = str(output["report"])
    assert report.startswith(
        f"## CI fix of {PULL_REQUEST}\n\nCI passed on `{_sha(3)[:12]}` after 2"
    )
    assert f"| 1 | `{_sha(1)[:12]}` | failed | tests | `{_sha(2)[:12]}` | failed |" in report
    assert "### The fix of round 2\n\nFixed round 2." in report

    # The run has no deadline. Each fix has its own, an hour from its start.
    for deadline in fixer.deadlines:
        assert timedelta(minutes=59) < deadline - started < timedelta(minutes=61)

    first, second = fixer.asked
    # A code task on the pull request's own branch: its base, and the branch it pushes.
    assert first["kind"] == "code"
    assert first["repositories"] == [{"name": REPOSITORY, "base_branch": BRANCH}]
    assert first["branch"] == BRANCH
    assert first["harness"] == {
        "adapter_id": "nvidia.fabric.codex",
        "settings": {"reasoning_effort": "medium"},
    }
    assert first["model"] == {"provider": "openai", "model": "gpt-5.6-luna"}
    prompt = first["prompt"]
    assert f"CI fails on the pull request {PULL_REQUEST}: Fix the login." in prompt
    assert f"is checked out at\nits head, {_sha(1)}." in prompt
    assert "FAILED tests/test_login.py::test_expired - KeyError" in prompt
    assert "KeyError: 'expires'" in prompt
    # The end of the failed step alone, and no skipped check.
    assert "##[error]Process completed with exit code 1." in prompt
    assert prompt.count("set up") < 1000
    assert "Post job cleanup" not in prompt
    assert '"name": "DCO sign-off and no AI"' not in prompt
    assert "E501 line too long" in second["prompt"]


async def test_a_fix_without_a_commit_fails_the_run(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.checks[stand_in.head] = [check("tests", "failure", id=1)]
    use_runner(Fixer(stand_in), "stand-in-agent")

    run = await cluster.run("ci_fix", fix_of(), timeout=60)

    assert run.status is RunStatus.FAILED
    assert f"the agent committed no fix on {BRANCH}" in await errors_of(cluster, run.id)


async def test_ci_that_still_fails_after_the_last_fix_fails_the_run(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    failing = [check("tests", "failure", id=1)]
    stand_in.checks[stand_in.head] = failing
    fixer = Fixer(stand_in, *[failing] * 10)
    use_runner(fixer, "stand-in-agent")

    run = await cluster.run("ci_fix", fix_of(), timeout=60)

    assert run.status is RunStatus.FAILED
    assert f"CI still fails on {_sha(6)} after 5 fixes: tests" in await errors_of(cluster, run.id)
    # Each fix checked: none is left without its CI.
    assert len(fixer.asked) == multi_review_ci.MAX_FIXES


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (
            {"ref": "feature/login"},
            "is on feature/login: the code worker pushes to a branch under m3/",
        ),
        ({"fork": True}, "comes from a fork"),
        ({"state": "closed"}, "is closed, not open"),
    ],
)
async def test_a_pull_request_the_worker_cannot_push_to_fails_the_run(
    cluster: LocalCluster,
    github: tuple[StandInGitHub, str],
    change: dict[str, Any],
    error: str,
) -> None:
    stand_in = github[0]
    for name, value in change.items():
        setattr(stand_in, name, value)

    run = await cluster.run("ci_fix", fix_of(), timeout=60)

    assert run.status is RunStatus.FAILED
    assert error in await errors_of(cluster, run.id)


async def test_a_head_without_ci_fails_the_round(
    cluster: LocalCluster, github: tuple[StandInGitHub, str]
) -> None:
    stand_in = github[0]
    stand_in.checks[stand_in.head] = [DCO]

    run = await cluster.run("ci_fix", fix_of(), timeout=60)

    assert run.status is RunStatus.FAILED
    errors = await errors_of(cluster, run.id)
    assert "no CI check started on" in errors
    assert "but the skipped DCO sign-off and no AI" in errors


HERMES = {
    "harness": "nvidia.fabric.hermes",
    "model_provider": "openrouter",
    "model": "nvidia/nemotron-3.5-lightning",
}


@pytest.mark.parametrize(
    ("inputs", "error"),
    [
        ({"pull_request": "https://gitlab.com/example/web/-/merge_requests/7"}, "pull_request"),
        # ci_fix has no agents of its own: it takes a row, as the full cycle's implementer.
        ({"agent": "claude"}, "agent: expected a JSON row of harness, provider and model"),
        ({"agent": "{not json"}, "agent: expected a JSON row of harness, provider and model"),
        ({"agent": '["claude"]'}, "agent: expected a row of harness, provider and model"),
        (
            {"agent": json.dumps(LUNA), "effort": "max"},
            "agent: nvidia.fabric.codex takes an effort",
        ),
        (
            {"agent": '{"harness": "nvidia.fabric.hermes", "model_provider": "openrouter"}'},
            "agent: nvidia.fabric.hermes has no such model",
        ),
        (
            {"agent": json.dumps(HERMES), "effort": "max"},
            "agent: nvidia.fabric.hermes takes an effort of ('low', 'medium', 'high')",
        ),
        # Fabric's OpenCode adapter takes no effort: the pack offers no OpenCode.
        (
            {"agent": json.dumps({**HERMES, "harness": "nvidia.fabric.opencode"})},
            "agent: expected a harness of",
        ),
    ],
)
def test_plan_refuses_inputs_off_the_lists(inputs: dict[str, str], error: str) -> None:
    given = {"pull_request": PULL_REQUEST, "agent": json.dumps(OPUS), "effort": "high", **inputs}

    with pytest.raises(ValueError, match=re.escape(error)):
        multi_review_ci.plan(**given)


def test_an_agent_may_be_a_row_of_harness_provider_and_model() -> None:
    sys.path.insert(0, str(PACK / "runners"))
    from multi_review_fix import code_task

    plan = multi_review_ci.plan(PULL_REQUEST, json.dumps(HERMES), "")
    assert (plan["agent"], plan["effort"]) == (HERMES, "")
    ci = {"branch": BRANCH, "head": _sha(1), "title": "Fix the login."}
    brief = json.loads(multi_review_ci.brief(plan, {**ci, "failures": [], "more_failures": []}))

    asked = code_task(brief)
    # An empty effort: the harness keeps its own.
    assert asked["harness"] == {"adapter_id": "nvidia.fabric.hermes", "settings": {}}
    assert asked["model"] == {"provider": "openrouter", "model": "nvidia/nemotron-3.5-lightning"}


def test_plan_parses_the_pull_request() -> None:
    assert multi_review_ci.plan(PULL_REQUEST + "/", json.dumps(OPUS), "max") == {
        "pull_request": PULL_REQUEST,
        "repository": REPOSITORY,
        "number": 7,
        "agent": OPUS,
        "effort": "max",
    }


@pytest.mark.parametrize(
    "name",
    [
        "DCO",
        "DCO sign-off and no AI",
        "verified signatures",
        "Signed-off-by",
        "signed commits",
        "commit signature check",
    ],
)
def test_the_checks_of_sign_offs_and_signatures_are_skipped(name: str) -> None:
    assert multi_review_ci.is_skipped(name)


@pytest.mark.parametrize("name", ["tests", "lint", "build (ubuntu-24.04)", "e2e", "docs"])
def test_other_checks_count(name: str) -> None:
    assert not multi_review_ci.is_skipped(name)


EXIT = "##[error]Process completed with exit code 1.\n"


@pytest.mark.parametrize(
    ("log", "kept"),
    [
        ("a\nFAILED t\n" + EXIT + "Post job cleanup.\n", "a\nFAILED t\n" + EXIT),
        ("##[error]the build failed\n" + EXIT + "cleanup\n", "##[error]the build failed\n" + EXIT),
        ("a\n##[error]one\nb\n##[error]two\ncleanup\n", "a\n##[error]one\nb\n##[error]two\n"),
        ("a\nb\n", "a\nb\n"),
        ("", ""),
    ],
)
def test_a_job_s_log_ends_at_its_failed_step(log: str, kept: str) -> None:
    assert multi_review_ci._failed_step(log) == kept


def test_the_loop_s_cycles_are_the_fixes() -> None:
    cycles = re.findall(r"max_cycles: (\d+)", (PACK / "flows" / "ci_fix.yaml").read_text())

    assert cycles == [str(multi_review_ci.MAX_FIXES)]


def test_the_pack_brings_the_runner_of_the_fixes() -> None:
    offered = runner_names(
        {"M3_RUNNERS": _image_env()["M3_RUNNERS"], "M3_RUNNER_PACKS": str(PACKS)}
    )

    assert offered["multi-review-ci-fix"] == "multi_review_fix:CiFix"
