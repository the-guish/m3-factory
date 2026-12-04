"""The models a queue and the worker exchange, in their JSON form.

A task's inputs and a result are JSON that a queue stores unread. Each kind of task defines its
own inputs, and the code that runs the task reads them.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    JsonValue,
    StringConstraints,
    model_validator,
)

LEASE_SECONDS = 60.0
"""How long a lease lasts, from a claim or a heartbeat."""

DEADLINE_ERROR = "deadline"
"""The error of a task that passed its deadline before a result came."""


def _storable[T](value: T) -> T:
    """Refuse what strict JSON cannot carry, before a store or a transport fails on it."""
    try:
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise ValueError("the text is not valid Unicode") from None
    except ValueError:
        raise ValueError("a number is not finite") from None
    return value


Json = Annotated[JsonValue, AfterValidator(_storable)]
"""Any JSON value, with finite numbers and valid Unicode alone."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Task(_Model):
    """A task: its inputs, and the time by which it must end."""

    inputs: Annotated[dict[str, JsonValue], AfterValidator(_storable)]
    deadline: AwareDatetime
    id: str | None = None
    """The queue's id of the task, such as a random UUID, or neorc's id of the task."""
    run_id: str | None = None
    """The id of the run that holds the task, such as neorc's id of the flow's run."""
    attempt: int | None = None
    """The task's attempt, from 1: a task that runs again after a lost lease counts up."""


class Lease(_Model):
    """A task in a worker's hands, until ``expires_at`` unless a heartbeat extends it."""

    id: str
    """The lease's own id. A heartbeat and a result name it, so a lapsed lease moves nothing."""
    task: Task
    expires_at: AwareDatetime


class Outcome(_Model):
    """How a run ended: with a result, or with an error, and never with both.

    ``usage`` holds what the run's agent used, its tokens and its cost, beside either one.
    """

    result: Json = None
    error: Annotated[str, StringConstraints(min_length=1), AfterValidator(_storable)] | None = None
    usage: Json = None
    """What the run's agent used: ``m3_worker.usage`` holds its shape. ``None`` without an
    agent, or before its first answer."""

    @model_validator(mode="after")
    def _one_alone(self) -> Self:
        if (self.result is None) == (self.error is None):
            raise ValueError("an outcome holds a result or an error, and one alone")
        return self

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
