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
    with pytest.raises(ValidationError, match="not valid Unicode"):
        Outcome(error="a\ud800b")
