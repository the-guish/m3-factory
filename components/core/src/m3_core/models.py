"""The models the task queue and the worker exchange, in their JSON form.

A task's inputs and a result are JSON that the task queue stores unread. Each kind of task
defines its own inputs, and the code that runs the task reads them.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal, Self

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
    """A random UUID, made by the task queue when the task is published."""


class Lease(_Model):
    """A task in a worker's hands, until ``expires_at`` unless a heartbeat extends it."""

    id: str
    """The lease's own id. A heartbeat and a result name it, so a lapsed lease moves nothing."""
    task: Task
    expires_at: AwareDatetime


class Outcome(_Model):
    """How a run ended: with a result, or with an error, and never with both."""

    result: Json = None
    error: Annotated[str, StringConstraints(min_length=1), AfterValidator(_storable)] | None = None

    @model_validator(mode="after")
    def _one_alone(self) -> Self:
        if (self.result is None) == (self.error is None):
            raise ValueError("an outcome holds a result or an error, and one alone")
        return self

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class Result(_Model):
    """The outcome of a finished task, as an admin claims it."""

    task_id: str
    outcome: Outcome


TaskState = Literal["queued", "leased", "finished", "delivered"]
"""Where a task stands: ``queued``, then ``leased``, then ``finished``, then ``delivered``."""

_ENDED: frozenset[TaskState] = frozenset({"finished", "delivered"})
"""The states of a task whose run has ended, with an outcome."""


class TaskRecord(_Model):
    """A task as the task queue holds it, as an admin reads it: its state, and its outcome
    once its run has ended."""

    task: Task
    state: TaskState
    outcome: Outcome | None = None

    @model_validator(mode="after")
    def _outcome_once_ended(self) -> Self:
        if (self.state in _ENDED) != (self.outcome is not None):
            raise ValueError("a task holds an outcome once finished, and not before")
        return self
