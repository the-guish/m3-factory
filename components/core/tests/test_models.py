"""The models keep a task's inputs and a result as JSON, whatever they hold."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import JsonValue, ValidationError

from m3_core import Outcome, Task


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
    assert (task.id, task.run_id, task.attempt) == (None, None, None)


def test_a_task_names_its_run_and_its_attempt() -> None:
    task = Task(
        id="t1", run_id="r1", attempt=2, inputs={}, deadline=datetime(2030, 1, 1, tzinfo=UTC)
    )
    assert Task.model_validate_json(task.model_dump_json()) == task
    assert (task.id, task.run_id, task.attempt) == ("t1", "r1", 2)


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
        "usage": None,
    }


def test_an_outcome_holds_the_usage_beside_a_result_or_an_error() -> None:
    usage: JsonValue = {
        "invocations": [{"seq": 1, "input_tokens": 3}],
        "total": {"cost_usd": None},
    }
    assert Outcome(result="ok", usage=usage).usage == usage
    assert Outcome(error="deadline", usage=usage).to_json() == {
        "result": None,
        "error": "deadline",
        "usage": usage,
    }
    with pytest.raises(ValidationError, match="a result or an error, and one alone"):
        Outcome(usage=usage)
    with pytest.raises(ValidationError, match="not finite"):
        Outcome(result="ok", usage={"cost_usd": float("nan")})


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
