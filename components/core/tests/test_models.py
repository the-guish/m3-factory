"""The models keep a task's inputs and a result as JSON, whatever they hold."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import JsonValue, ValidationError

from m3_core import Outcome, Task, TaskRecord


def test_a_task_keeps_any_json_inputs() -> None:
    inputs: dict[str, JsonValue] = {
        "kind": "review",
        "pull_request": 7,
        "labels": ["a", None],
        "nested": {"deep": 1.5},
    }
    task = Task.model_validate_json(
        Task(inputs=inputs, deadline=datetime(2030, 1, 1, tzinfo=UTC)).model_dump_json()
    )
    assert task.inputs == inputs
    assert task.id is None


def test_a_deadline_needs_a_time_zone() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Task(inputs={}, deadline=datetime(2030, 1, 1))


def test_an_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError, match="repository"):
        Task.model_validate({"inputs": {}, "deadline": "2030-01-01T00:00:00Z", "repository": "x"})


def test_an_outcome_is_json() -> None:
    assert Outcome(result={"branch": "m3/task"}).to_json() == {
        "result": {"branch": "m3/task"},
        "error": None,
    }


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), "a\ud800b", {"deep": [float("nan")]}]
)
def test_what_json_cannot_carry_is_refused(value: JsonValue) -> None:
    with pytest.raises(ValidationError, match=r"not finite|not valid Unicode"):
        Task(inputs={"x": value}, deadline=datetime(2030, 1, 1, tzinfo=UTC))
    with pytest.raises(ValidationError, match=r"not finite|not valid Unicode"):
        Outcome(result=value)


def test_an_error_is_valid_unicode() -> None:
    with pytest.raises(ValidationError, match=r"(?i)unicode"):
        Outcome(error="a\ud800b")


def test_an_outcome_holds_a_result_or_an_error_and_one_alone() -> None:
    assert Outcome(result=0).result == 0
    assert Outcome(result=False).result is False
    assert Outcome(error="RuntimeError: no sandbox").result is None
    for both_or_neither in ({}, {"result": None}, {"result": 1, "error": "both"}):
        with pytest.raises(ValidationError, match="a result or an error, and one alone"):
            Outcome.model_validate(both_or_neither)
    with pytest.raises(ValidationError, match="at least 1 character"):
        Outcome(error="")


def test_a_task_record_holds_an_outcome_once_its_run_has_ended() -> None:
    task = Task(id="t", inputs={}, deadline=datetime(2026, 1, 1, tzinfo=UTC))
    ended = Outcome(result="ok")
    assert TaskRecord(task=task, state="queued").outcome is None
    assert TaskRecord(task=task, state="delivered", outcome=ended).outcome == ended
    for state, outcome in (("leased", ended), ("finished", None)):
        with pytest.raises(ValidationError, match="once finished, and not before"):
            TaskRecord.model_validate({"task": task, "state": state, "outcome": outcome})
    with pytest.raises(ValidationError):
        TaskRecord.model_validate({"task": task, "state": "waiting"})
