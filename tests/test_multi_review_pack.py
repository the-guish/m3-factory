"""examples/extensions: the pack multi-review, in neorc's cluster: its flows multi_review, and
review_with_report, which calls it as a sub-flow and waits for a person to acknowledge the report.

neorc's cluster runs in this process, with one code location that holds every pack's functions,
which the functions worker runs, and m3-factory's handlers, which the code worker runs. The pack's
runners ask the deployment's stand-in agent, as the example's Compose project does without a
gateway.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import AsyncIterator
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
CODE_WORKER = EXAMPLE / "code-worker"
DEADLINE: JsonValue = {"$datetime": datetime(2100, 1, 1, tzinfo=UTC).isoformat()}
PULL_REQUEST = "https://github.com/example/web/pull/7"
ACKNOWLEDGEMENTS = "review-ack"

sys.path.insert(0, str(PACK / "runners"))
from multi_review import (  # noqa: E402
    Consolidation,
    MultiReviewVerify,
    Verification,
    majority,
    problems_of,
    verification_problems,
)
from multi_review_functions import AGENTS, collect, plan  # noqa: E402
from packs_testing import code_location, forget_modules  # noqa: E402


def _image_env() -> dict[str, str]:
    """The ENV of the deployment's code worker's Dockerfile."""
    text = (CODE_WORKER / "Dockerfile").read_text().replace("\\\n", " ")
    line = next(line for line in text.splitlines() if line.startswith("ENV "))
    return dict(part.split("=", 1) for part in line.split()[1:])


def review_of(*rows: tuple[str, str], instructions: str = "") -> dict[str, JsonValue]:
    reviewers = json.dumps([{"model": model, "effort": effort} for model, effort in rows])
    return {
        "pull_request": PULL_REQUEST,
        "reviewers": reviewers,
        "instructions": instructions,
        "deadline": DEADLINE,
    }


def multi_review_of(*rows: tuple[str, str], instructions: str = "") -> dict[str, JsonValue]:
    """multi_review's inputs: review_with_report's, and an empty consolidator, Opus at medium."""
    return {**review_of(*rows, instructions=instructions), "consolidator": ""}


THREE = (("haiku", "medium"), ("sonnet", "medium"), ("opus", "medium"))


@pytest.fixture
async def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalCluster]:
    code = code_location(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.syspath_prepend(str(CODE_WORKER / "runners"))
    monkeypatch.setenv("M3_RUNNERS", _image_env()["M3_RUNNERS"])
    monkeypatch.setenv("M3_RUNNER_PACKS", str(PACKS))
    monkeypatch.setenv("M3_RUNNER", "receipt")
    monkeypatch.setenv("MULTI_REVIEW_AGENT", "stand-in-agent")
    async with LocalCluster(code_location=code, poll_timeout=0.5) as cluster:
        await cluster.upload(ROOT / "components" / "worker-neorc" / "flows")
        await cluster.upload(PACK / "flows")
        await cluster.start()
        yield cluster
    await close_runner()
    forget_modules()


async def test_three_reviewers_and_one_consolidation_grade_by_majority(
    cluster: LocalCluster,
) -> None:
    run = await cluster.run("multi_review", multi_review_of(*THREE), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    claude = "nvidia.fabric.claude"
    assert report["reviewers"] == {
        "reviewer-1": {"harness": claude, "model": "haiku", "effort": "medium", "findings": 1},
        "reviewer-2": {"harness": claude, "model": "sonnet", "effort": "medium", "findings": 2},
        "reviewer-3": {"harness": claude, "model": "opus", "effort": "medium", "findings": 2},
    }
    assert report["consolidated_by"] == {"harness": claude, "model": "opus", "effort": "medium"}
    g1, g2 = report["findings"]
    # Haiku says high, Sonnet and Opus blocker: the majority is blocker.
    assert g1["key"] == "G1"
    assert g1["title"] == "Session token compared in variable time"
    assert g1["severity"] == "blocker"
    assert g1["links"] == {
        "reviewer-1": {"finding": 1, "severity": "high"},
        "reviewer-2": {"finding": 1, "severity": "blocker"},
        "reviewer-3": {"finding": 1, "severity": "blocker"},
    }
    # Haiku missed it: Sonnet says low, Opus medium, and the tie goes to the more severe.
    assert g2["key"] == "G2"
    assert g2["severity"] == "medium"
    assert g2["links"] == {
        "reviewer-2": {"finding": 2, "severity": "low"},
        "reviewer-3": {"finding": 2, "severity": "medium"},
    }
    assert report["reviews"]["reviewer-1"]["findings"][0]["finding"] == 1
    markdown = str(report["report"])
    assert markdown.startswith(f"## Multi review of {PULL_REQUEST}\n")
    assert "### G1 🔴 Session token compared in variable time" in markdown
    assert "| reviewer-1 | 1: Session token compared in variable time | high |" in markdown


async def test_each_reviewer_asks_its_own_model_at_its_effort_with_the_instructions(
    cluster: LocalCluster,
) -> None:
    asked: list[dict[str, Any]] = []
    named: list[str] = []

    class Agent(Runner):
        async def run(self, task: Task, deadline: datetime) -> Outcome:
            inputs: Any = task.inputs
            asked.append(inputs)
            named.append(str(task.id))
            if "summary" in inputs["answer_schema"]["properties"]:
                return Outcome(
                    result={"response": {"summary": "ok", "findings": []}, "usage": None}
                )
            return Outcome(result={"response": {"findings": []}, "usage": None})

    use_runner(Agent(), "stand-in-agent")

    run = await cluster.run(
        "multi_review",
        multi_review_of(("haiku", "low"), ("haiku", "max"), instructions="Look at the SQL alone."),
        timeout=60,
    )

    assert run.status is RunStatus.SUCCEEDED, run.reason
    *reviewers, consolidation = asked
    assert sorted(
        (a["model"]["model"], a["harness"]["settings"]["reasoning_effort"]) for a in reviewers
    ) == [("claude-haiku-5-5", "low"), ("claude-haiku-5-5", "max")]
    for inputs in reviewers:
        assert inputs["kind"] == "review"
        assert inputs["pull_request"] == PULL_REQUEST
        assert inputs["harness"]["adapter_id"] == "nvidia.fabric.claude"
        assert inputs["prompt"].startswith("Review this pull request.")
        assert inputs["prompt"].endswith("adds:\n\nLook at the SQL alone.")
        assert set(inputs["answer_schema"]["required"]) == {"summary", "findings"}
    # The consolidation, on Opus at medium effort, gets every review.
    assert consolidation["model"] == {"provider": "anthropic", "model": "claude-opus-5-5"}
    assert consolidation["harness"]["settings"] == {"reasoning_effort": "medium"}
    assert '"reviewer": "reviewer-2"' in consolidation["prompt"]
    # Each agent of the run has a name of its own: its neorc task's id and its attempt.
    agents = [t for t in await cluster.manager.run_tasks(run.id) if t.queue == "m3-code"]
    assert sorted(named) == sorted(f"{t.id}-1" for t in agents)
    assert len(set(named)) == 3


async def test_a_row_names_its_harness_and_the_consolidator_its_own_agent(
    cluster: LocalCluster,
) -> None:
    asked: list[dict[str, Any]] = []

    class Agent(Runner):
        async def run(self, task: Task, deadline: datetime) -> Outcome:
            inputs: Any = task.inputs
            asked.append(inputs)
            if "summary" in inputs["answer_schema"]["properties"]:
                return Outcome(
                    result={"response": {"summary": "ok", "findings": []}, "usage": None}
                )
            return Outcome(result={"response": {"findings": []}, "usage": None})

    use_runner(Agent(), "stand-in-agent")
    codex = {
        "harness": "nvidia.fabric.codex",
        "model_provider": "openai",
        "model": "gpt-5.6-luna",
        "effort": "high",
    }
    hermes = {
        "harness": "nvidia.fabric.hermes",
        "model_provider": "openrouter",
        "model": "google/gemini-4-neon",
        "effort": "low",
    }

    run = await cluster.run(
        "multi_review",
        {
            **multi_review_of(),
            "reviewers": json.dumps([codex]),
            "consolidator": json.dumps(hermes),
        },
        timeout=60,
    )

    assert run.status is RunStatus.SUCCEEDED, run.reason
    reviewer, consolidation = asked
    assert reviewer["harness"] == {
        "adapter_id": "nvidia.fabric.codex",
        "settings": {"reasoning_effort": "high"},
    }
    assert reviewer["model"] == {"provider": "openai", "model": "gpt-5.6-luna"}
    assert consolidation["harness"] == {
        "adapter_id": "nvidia.fabric.hermes",
        "settings": {"reasoning_effort": "low"},
    }
    assert consolidation["model"] == {"provider": "openrouter", "model": "google/gemini-4-neon"}
    report: Any = run.output
    assert report["reviewers"]["reviewer-1"] == {
        "harness": "nvidia.fabric.codex",
        "model": "gpt-5.6-luna",
        "effort": "high",
        "findings": 0,
    }
    assert report["consolidated_by"] == {
        "harness": "nvidia.fabric.hermes",
        "model": "google/gemini-4-neon",
        "effort": "low",
    }


async def test_a_reviewer_off_the_lists_fails_the_plan(cluster: LocalCluster) -> None:
    run = await cluster.run("multi_review", multi_review_of(("gpt", "medium")), timeout=30)

    assert run.status is RunStatus.FAILED


def test_plan_keys_the_reviewers_by_row_with_the_instructions() -> None:
    reviewers = json.dumps([dict(model=m, effort=e) for m, e in THREE])

    briefs = [json.loads(brief) for brief in plan(reviewers, " ")]
    assert [{k: v for k, v in b.items() if k != "agent"} for b in briefs] == [
        {"key": "reviewer-1", "model": "haiku", "effort": "medium", "instructions": ""},
        {"key": "reviewer-2", "model": "sonnet", "effort": "medium", "instructions": ""},
        {"key": "reviewer-3", "model": "opus", "effort": "medium", "instructions": ""},
    ]
    # A row without a harness is Claude Code's.
    assert briefs[0]["agent"] == {
        "harness": "nvidia.fabric.claude",
        "model_provider": "anthropic",
        "model": "claude-haiku-5-5",
        "effort": "medium",
    }


def test_a_row_may_name_hermes_on_a_model_of_openrouter() -> None:
    carbon = {
        "harness": "nvidia.fabric.hermes",
        "model_provider": "openrouter",
        "model": "google/gemini-4-carbon",
        "effort": "high",
    }

    (brief,) = [json.loads(b) for b in plan(json.dumps([carbon]), "")]
    assert brief["agent"] == carbon
    with pytest.raises(ValueError, match="takes an effort of"):
        plan(json.dumps([{**carbon, "effort": "xhigh"}]), "")


def test_the_full_cycle_screen_offers_the_agents_that_plan_takes() -> None:
    """ui/agents.ts lists each harness's efforts and models, as AGENTS does."""
    screen = (PACK / "ui" / "agents.ts").read_text()
    offered: dict[str, tuple[tuple[str, ...], set[tuple[str, str]]]] = {}
    for block in re.findall(
        r"\{\s*id: [^{]*?efforts: \[[^\]]*\],\s*models: \[.*?\],\s*\}", screen, re.S
    ):
        harness = re.search(r'id: (?:"([^"]+)"|CLAUDE)', block)
        assert harness is not None
        efforts = tuple(re.findall(r'"([^"]+)"', re.search(r"efforts: \[([^\]]*)\]", block)[1]))  # type: ignore[index]
        models = set(re.findall(r'provider: "([^"]+)", model: "([^"]+)"', block))
        offered[harness[1] or "nvidia.fabric.claude"] = (efforts, models)

    assert offered == {h: (tuple(a["efforts"]), a["models"]) for h, a in AGENTS.items()}

    reviews = [{"reviewer": "reviewer-1", "findings": []}]

    assert json.loads(collect(reviews, ""))["consolidator"] == {
        "model": "opus",
        "effort": "medium",
        "agent": {
            "harness": "nvidia.fabric.claude",
            "model_provider": "anthropic",
            "model": "claude-opus-5-5",
            "effort": "medium",
        },
    }
    with pytest.raises(ValueError, match="consolidator: expected a model"):
        collect(reviews, '{"model": "gpt", "effort": "low"}')


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        ([], "one row at least"),
        ([{"model": "haiku", "effort": "huge"}], "row 1"),
        ([{"model": "haiku", "effort": "low"}] * 11, "10 at most"),
        ([{"harness": "nvidia.fabric.codex", "model": "claude-opus-5-5"}], "no such model"),
        (
            [
                {
                    "harness": "nvidia.fabric.codex",
                    "model_provider": "openai",
                    "model": "gpt-5.6-luna",
                    "effort": "max",
                }
            ],
            "takes an effort of",
        ),
    ],
)
def test_plan_refuses_rows_off_the_lists(rows: list[dict[str, str]], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        plan(json.dumps(rows), "")


def test_a_tie_goes_to_the_more_severe() -> None:
    assert majority(["low", "medium"]) == "medium"
    assert majority(["high", "blocker", "high"]) == "high"
    assert majority(["low", "low", "blocker", "blocker", "medium"]) == "blocker"


REVIEWS = {
    "reviewer-1": [{"severity": "high"}, {"severity": "low"}],
    "reviewer-2": [{"severity": "blocker"}],
}


def _consolidation(*groups: dict[str, Any]) -> Consolidation:
    return Consolidation.model_validate(
        {
            "findings": [
                {"title": "t", "description": "d", **group, "key": f"G{i}"}
                for i, group in enumerate(groups, start=1)
            ]
        }
    )


def test_a_right_consolidation_has_no_problem() -> None:
    right = _consolidation(
        {
            "severity": "blocker",
            "links": {
                "reviewer-1": {"finding": 1, "severity": "high"},
                "reviewer-2": {"finding": 1, "severity": "blocker"},
            },
        },
        {"severity": "low", "links": {"reviewer-1": {"finding": 2, "severity": "low"}}},
    )

    assert problems_of(right, REVIEWS) == []


def test_the_runner_finds_every_problem_of_a_consolidation() -> None:
    wrong = _consolidation(
        # A severity off its links' majority, and a severity the reviewer did not give.
        {
            "severity": "low",
            "links": {
                "reviewer-1": {"finding": 1, "severity": "medium"},
                "reviewer-2": {"finding": 1, "severity": "blocker"},
            },
        },
        # A finding in two groups, one that does not exist, and a reviewer that does not.
        {
            "severity": "blocker",
            "links": {
                "reviewer-2": {"finding": 1, "severity": "blocker"},
                "reviewer-3": {"finding": 1, "severity": "low"},
            },
        },
        {"severity": "low", "links": {"reviewer-1": {"finding": 3, "severity": "low"}}},
    )

    assert problems_of(wrong, REVIEWS) == [
        "G1 gives reviewer-1's finding 1 the severity medium, and the reviewer gave high",
        "G1 is low, and its links' majority is blocker",
        "G2 links reviewer-3, which is no reviewer",
        "G3 links reviewer-1's finding 3, which it has not",
        "reviewer-1's finding 2 is in no group",
        "reviewer-2's finding 1 is in 2 groups",
    ]


def test_the_pack_brings_its_runners() -> None:
    offered = runner_names(
        {"M3_RUNNERS": _image_env()["M3_RUNNERS"], "M3_RUNNER_PACKS": str(PACKS)}
    )

    assert offered["multi-review"] == "multi_review:MultiReview"
    assert offered["multi-review-consolidate"] == "multi_review:MultiReviewConsolidate"
    assert offered["multi-review-verify"] == "multi_review:MultiReviewVerify"


VERIFIER = {
    "harness": "nvidia.fabric.codex",
    "model_provider": "openai",
    "model": "gpt-5.6-luna",
    "effort": "low",
}


def _verify_task(findings: list[dict[str, Any]], instructions: str = "") -> Task:
    brief = {"agent": VERIFIER, "instructions": instructions, "findings": findings}
    return Task(
        id="verify",
        inputs={"pull_request": PULL_REQUEST, "prompt": json.dumps(brief)},
        deadline=datetime(2100, 1, 1, tzinfo=UTC),
    )


def _check(key: str, verdict: str = "confirmed") -> dict[str, str]:
    return {"key": key, "verdict": verdict, "reason": f"{key} is {verdict}."}


class Verifier(Runner):
    """A verifier that gives each answer in turn, and keeps what it was asked."""

    def __init__(self, *answers: list[dict[str, str]]) -> None:
        self.answers = list(answers)
        self.asked: list[dict[str, Any]] = []

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.asked.append(task.inputs)
        checks: list[Any] = self.answers.pop(0)
        return Outcome(result={"response": {"checks": checks}, "usage": None})


@pytest.fixture
async def verifier_agent(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setenv("MULTI_REVIEW_AGENT", "stand-in-agent")
    yield
    await close_runner()


async def test_the_verifier_asks_its_agent_one_verdict_per_finding(verifier_agent: None) -> None:
    findings = [
        {"key": "G1", "severity": "high", "title": "Race on the cache", "findings": []},
        {"key": "G3", "severity": "medium", "title": "Magic number", "findings": []},
    ]
    # The agent answers in its own order: the result keeps the brief's.
    agent = Verifier([_check("G3", "refuted"), _check("G1")])
    use_runner(agent, "stand-in-agent")

    outcome = await MultiReviewVerify().run(
        _verify_task(findings, "The task."), datetime(2100, 1, 1, tzinfo=UTC)
    )

    assert outcome.error is None
    assert outcome.result == {
        "harness": "nvidia.fabric.codex",
        "model": "gpt-5.6-luna",
        "effort": "low",
        "checks": [_check("G1"), _check("G3", "refuted")],
    }
    (asked,) = agent.asked
    # A review task, on the brief's agent, which reads the pull request and changes nothing.
    assert asked["kind"] == "review"
    assert asked["pull_request"] == PULL_REQUEST
    assert asked["harness"] == {
        "adapter_id": "nvidia.fabric.codex",
        "settings": {"reasoning_effort": "low"},
    }
    assert asked["model"] == {"provider": "openai", "model": "gpt-5.6-luna"}
    assert set(asked["answer_schema"]["properties"]) == {"checks"}
    question = asked["prompt"]
    assert question.startswith("Reviewers of this pull request reported the findings below.")
    assert "The reviewers read these instructions:\n\nThe task." in question
    # The findings come last, as JSON.
    assert question.endswith("```") and '"title": "Magic number"' in question


async def test_a_wrong_verification_is_asked_again_then_fails(verifier_agent: None) -> None:
    findings = [{"key": "G1", "severity": "high", "title": "Race", "findings": []}]
    deadline = datetime(2100, 1, 1, tzinfo=UTC)

    again = Verifier([_check("G2")], [_check("G1")])
    use_runner(again, "stand-in-agent")
    outcome = await MultiReviewVerify().run(_verify_task(findings), deadline)
    assert outcome.error is None
    assert "fix every point:\n\n- G1 has no verdict\n- G2 is no finding" in again.asked[1]["prompt"]

    wrong = Verifier([_check("G1"), _check("G1")], [])
    use_runner(wrong, "stand-in-agent")
    outcome = await MultiReviewVerify().run(_verify_task(findings), deadline)
    assert outcome.error == "the verification is wrong: G1 has no verdict"


async def test_a_brief_without_findings_asks_no_agent(verifier_agent: None) -> None:
    agent = Verifier()
    use_runner(agent, "stand-in-agent")

    outcome = await MultiReviewVerify().run(_verify_task([]), datetime(2100, 1, 1, tzinfo=UTC))

    assert outcome.result == {
        "harness": "nvidia.fabric.codex",
        "model": "gpt-5.6-luna",
        "effort": "low",
        "checks": [],
    }
    assert agent.asked == []


def test_the_runner_finds_every_problem_of_a_verification() -> None:
    answer = Verification.model_validate(
        {"checks": [_check("G1"), _check("G1", "refuted"), _check("G4")]}
    )

    assert verification_problems(answer, ["G1", "G2"]) == [
        "G1 has 2 verdicts",
        "G2 has no verdict",
        "G4 is no finding of the list",
    ]
    right = Verification.model_validate({"checks": [_check("G2", "unsure"), _check("G1")]})
    assert verification_problems(right, ["G1", "G2"]) == []


async def _waiting(cluster: LocalCluster, run_id: str) -> Any:
    """The run's task on the queue of acknowledgements, once the reviews have ended."""
    for _ in range(120):
        for delivery in await cluster.manager.pending_tasks(ACKNOWLEDGEMENTS):
            if str(delivery.task.run_id) == run_id:
                return delivery
        await asyncio.sleep(0.5)
    raise AssertionError(f"no task of the run {run_id} waits on {ACKNOWLEDGEMENTS}")


async def test_the_report_waits_on_the_queue_until_a_person_acknowledges_it(
    cluster: LocalCluster,
) -> None:
    run = await cluster.client.start_run("review_with_report", review_of(*THREE))

    waiting = await _waiting(cluster, str(run.id))
    review: Any = waiting.inputs["review"]
    assert review["pull_request"] == PULL_REQUEST
    assert [group["key"] for group in review["findings"]] == ["G1", "G2"]
    assert waiting.task.handler == "Read the multi review of the pull request, then acknowledge it."
    # The console's My Queue opens the task on the pack's screen.
    assert waiting.task.fixed_params == {"m3_screen": "x/multi-review/ack"}
    assert (await cluster.client.get_run(run.id)).status is RunStatus.ACTIVE

    # As the screen ui/ack.ts completes it. The task has no form: neorc takes the result as it is.
    acknowledged: JsonValue = {
        "status": "acknowledged",
        "completed_by": {"name": "Ada Lovelace", "email": "ada@example.org"},
    }
    await cluster.manager.complete_task(waiting.task.id, result=acknowledged)

    ended = await cluster.wait(run.id, timeout=30)
    assert ended.status is RunStatus.SUCCEEDED, ended.reason
    output: Any = ended.output
    assert output == review
    assert await cluster.manager.pending_tasks(ACKNOWLEDGEMENTS) == []


def test_the_pack_s_task_screen_is_off_the_menu_and_names_the_flow_s_screen() -> None:
    manifest = json.loads((PACK / "ui" / "manifest.json").read_text())
    ack = next(screen for screen in manifest["screens"] if screen["id"] == "ack")
    flow = (PACK / "flows" / "review_with_report.yaml").read_text()

    assert ack["menu"] is False
    assert "m3_screen: x/multi-review/ack" in flow
