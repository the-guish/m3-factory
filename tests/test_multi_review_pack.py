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
from multi_review import Consolidation, majority, problems_of  # noqa: E402
from multi_review_functions import commits_of, plan  # noqa: E402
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
    run = await cluster.run("multi_review", review_of(*THREE), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    assert report["reviewers"] == {
        "reviewer-1": {"model": "haiku", "effort": "medium", "findings": 1},
        "reviewer-2": {"model": "sonnet", "effort": "medium", "findings": 2},
        "reviewer-3": {"model": "opus", "effort": "medium", "findings": 2},
    }
    assert report["consolidated_by"] == {"model": "opus", "effort": "medium"}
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

    run = await cluster.run(
        "multi_review",
        review_of(("haiku", "low"), ("haiku", "max"), instructions="Look at the SQL alone."),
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


def _commits(head: str) -> dict[str, JsonValue]:
    """The commits of a review that read ``head``, as the code worker names them."""
    return {"head": head, "base_branch": "main", "base": "b" * 40, "merge_base": "c" * 40}


class Reads(Runner):
    """An agent that names the commits it read and what it spent, as the code worker does.

    ``heads`` gives each reviewer's head, by its model. ``wrong`` consolidations come first:
    each links no finding, which the runner refuses.
    """

    def __init__(self, heads: dict[str, str], wrong: int = 0) -> None:
        self.heads = heads
        self.wrong = wrong

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        inputs: Any = task.inputs
        usage: JsonValue = {"input_tokens": 1200, "output_tokens": 300, "cost_usd": 0.02}
        if "summary" in inputs["answer_schema"]["properties"]:
            model = inputs["model"]["model"]
            finding: JsonValue = {
                "severity": "high",
                "title": "Unbounded retry",
                "file": "app/client.py",
                "line": 12,
                "detail": "The loop retries for ever.",
                "fix": "Cap the retries.",
            }
            return Outcome(
                result={
                    "response": {"summary": "A review.", "findings": [finding]},
                    "usage": usage,
                    "commits": _commits(self.heads[model]),
                }
            )
        answer: JsonValue = {"findings": []}
        if self.wrong:
            self.wrong -= 1
        else:
            links: dict[str, JsonValue] = {
                key: {"finding": 1, "severity": "high"} for key in ("reviewer-1", "reviewer-2")
            }
            group: dict[str, JsonValue] = {
                "key": "G1",
                "title": "Unbounded retry",
                "description": "It never ends.",
                "severity": "high",
                "links": links,
            }
            answer = {"findings": [group]}
        return Outcome(result={"response": answer, "usage": usage, "commits": _commits("a" * 40)})


TWO = (("sonnet", "medium"), ("opus", "medium"))
OPUS_AT_MEDIUM = {
    "harness": "nvidia.fabric.claude",
    "provider": "anthropic",
    "model": "claude-opus-5-5",
    "effort": "medium",
}


async def test_a_review_names_its_run_and_the_commits_that_its_reviewers_read(
    cluster: LocalCluster,
) -> None:
    use_runner(
        Reads({"claude-sonnet-5-5": "a" * 40, "claude-opus-5-5": "a" * 40}), "stand-in-agent"
    )

    run = await cluster.run("multi_review", review_of(*TWO), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    # A pull request moves: the run and the commits say which review of which code this is.
    assert report["id"] == str(run.id)
    assert report["commits"] == _commits("a" * 40)
    usage = {"input_tokens": 1200, "output_tokens": 300, "cost_usd": 0.02}
    for reviewer in ("reviewer-1", "reviewer-2"):
        assert report["reviews"][reviewer]["commits"] == _commits("a" * 40)
        assert report["reviews"][reviewer]["usage"] == usage
    # Who answered, in full: a name such as sonnet names another model one day.
    assert report["reviews"]["reviewer-1"]["agent"] == {
        "harness": "nvidia.fabric.claude",
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "effort": "medium",
    }
    # Two reviewers of one review read the same question.
    questions = {report["reviews"][r]["question"] for r in ("reviewer-1", "reviewer-2")}
    assert len(questions) == 1 and len(questions.pop()) == 64
    assert report["consolidation"] == {
        "agent": OPUS_AT_MEDIUM,
        "questions": 1,
        "commits": _commits("a" * 40),
        "usages": [usage],
    }
    assert f"The reviewers read `{'a' * 12}`, against `main` at `{'b' * 12}`." in report["report"]
    # The reviewers' rows stay as they were.
    assert report["reviewers"]["reviewer-1"] == {
        "model": "sonnet",
        "effort": "medium",
        "findings": 1,
    }


async def test_a_review_whose_reviewers_read_two_heads_names_no_commits(
    cluster: LocalCluster,
) -> None:
    # A push landed between the two reviewers' checkouts.
    use_runner(
        Reads({"claude-sonnet-5-5": "a" * 40, "claude-opus-5-5": "d" * 40}), "stand-in-agent"
    )

    run = await cluster.run("multi_review", review_of(*TWO), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    assert report["commits"] is None
    assert [report["reviews"][r]["commits"]["head"] for r in ("reviewer-1", "reviewer-2")] == [
        "a" * 40,
        "d" * 40,
    ]
    assert (
        f"The reviewers read different commits: reviewer-1 `{'a' * 12}`, reviewer-2 `{'d' * 12}`."
        in report["report"]
    )


async def test_a_consolidation_asked_twice_counts_both_questions(cluster: LocalCluster) -> None:
    heads = {"claude-sonnet-5-5": "a" * 40, "claude-opus-5-5": "a" * 40}
    use_runner(Reads(heads, wrong=1), "stand-in-agent")

    run = await cluster.run("multi_review", review_of(*TWO), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    consolidation: Any = run.output["consolidation"]  # type: ignore[index,call-overload]
    assert consolidation["questions"] == 2
    assert len(consolidation["usages"]) == 2


async def test_an_agent_that_names_no_commits_leaves_the_review_without_them(
    cluster: LocalCluster,
) -> None:
    # The stand-in agent checks nothing out, as a runner of one's own may.
    run = await cluster.run("multi_review", review_of(*THREE), timeout=60)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    assert report["id"] == str(run.id)
    assert report["commits"] is None
    assert report["reviews"]["reviewer-1"]["commits"] is None
    assert report["consolidation"] == {
        "agent": OPUS_AT_MEDIUM,
        "questions": 1,
        "commits": None,
        "usages": [None],
    }
    assert "The reviewers read" not in report["report"]


def test_the_review_s_commits_are_the_ones_that_every_reviewer_read() -> None:
    one, other = _commits("a" * 40), _commits("d" * 40)
    assert commits_of([{"commits": one}, {"commits": dict(one)}]) == one
    assert commits_of([{"commits": one}, {"commits": other}]) is None
    # The same head from a base branch that moved between two checkouts is another diff.
    assert commits_of([{"commits": one}, {"commits": {**one, "base": "e" * 40}}]) is None
    assert commits_of([{"commits": one}, {"commits": None}]) is None
    assert commits_of([{}, {}]) is None
    assert commits_of([]) is None


async def test_a_reviewer_off_the_lists_fails_the_plan(cluster: LocalCluster) -> None:
    run = await cluster.run("multi_review", review_of(("gpt", "medium")), timeout=30)

    assert run.status is RunStatus.FAILED


def test_plan_keys_the_reviewers_by_row_with_the_instructions() -> None:
    reviewers = json.dumps([dict(model=m, effort=e) for m, e in THREE])

    briefs = [json.loads(brief) for brief in plan(reviewers, " ")]
    assert briefs == [
        {"key": "reviewer-1", "model": "haiku", "effort": "medium", "instructions": ""},
        {"key": "reviewer-2", "model": "sonnet", "effort": "medium", "instructions": ""},
        {"key": "reviewer-3", "model": "opus", "effort": "medium", "instructions": ""},
    ]


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        ([], "one row at least"),
        ([{"model": "haiku", "effort": "huge"}], "row 1"),
        ([{"model": "haiku", "effort": "low"}] * 11, "10 at most"),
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


def test_the_pack_brings_its_two_runners() -> None:
    offered = runner_names(
        {"M3_RUNNERS": _image_env()["M3_RUNNERS"], "M3_RUNNER_PACKS": str(PACKS)}
    )

    assert offered["multi-review"] == "multi_review:MultiReview"
    assert offered["multi-review-consolidate"] == "multi_review:MultiReviewConsolidate"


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
