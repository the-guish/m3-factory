"""``run_review_task`` builds a review task's inputs from a flow's, and runs it."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import ReviewTaskFailedError, run_review_task, use_runner
from m3_worker_neorc.review_task import review_task_inputs

PULL_REQUEST = "https://github.com/acme/web/pull/7"
DEADLINE = datetime(2100, 1, 1, tzinfo=UTC)


class Recorder(Runner):
    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome
        self.tasks: list[Task] = []

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.tasks.append(task)
        return self.outcome


def test_empty_values_are_left_to_the_runner() -> None:
    assert review_task_inputs(pull_request=PULL_REQUEST) == {
        "kind": "review",
        "pull_request": PULL_REQUEST,
    }


def test_given_values_make_a_review_task_of_the_worker() -> None:
    from m3_worker.tasks import ReviewTask, from_inputs

    inputs = review_task_inputs(
        pull_request=PULL_REQUEST,
        prompt="Does it touch roles?",
        harness="nvidia.fabric.claude",
        reasoning_effort="medium",
        model_provider="anthropic",
        model="claude-opus-5-5",
    )

    task = from_inputs(inputs)
    assert isinstance(task, ReviewTask)
    assert task.prompt == "Does it touch roles?"
    assert task.harness.settings.reasoning_effort == "medium"


async def test_the_task_runs_on_its_runner_and_its_error_fails_it() -> None:
    recorder = Recorder(Outcome(result={"verdict": "no_issues"}))
    use_runner(recorder, "receipt")
    try:
        result = await run_review_task(
            run_id="r1", pull_request=PULL_REQUEST, deadline=DEADLINE, runner="receipt"
        )
        assert result == {"verdict": "no_issues"}
        assert recorder.tasks[0].inputs == {"kind": "review", "pull_request": PULL_REQUEST}
        assert (recorder.tasks[0].id, recorder.tasks[0].run_id) == ("r1", "r1")
        await run_review_task(
            run_id="r1",
            pull_request=PULL_REQUEST,
            deadline=DEADLINE,
            runner="receipt",
            task_id="t2",
            attempt=3,
        )
        assert (recorder.tasks[1].id, recorder.tasks[1].run_id, recorder.tasks[1].attempt) == (
            "t2",
            "r1",
            3,
        )
        recorder.outcome = Outcome(error="no pull request")
        with pytest.raises(ReviewTaskFailedError, match=r"^no pull request$"):
            await run_review_task(
                run_id="r2", pull_request=PULL_REQUEST, deadline=DEADLINE, runner="receipt"
            )
    finally:
        use_runner(None, "receipt")
