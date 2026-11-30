"""The ports: what the worker and cred-authz need from queues, runs and secrets.

A port is an abstract base class, and an adapter implements it
(docs/architecture/ports-and-adapters.md). An adapter reads its own settings from variables.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from m3_core.models import Lease, Outcome, Task

# In the worker.


class TaskApi(ABC):
    """A queue's API, as the worker's own loop uses it. The API is the lock on every task.

    m3-factory ships no adapter of it: its tasks reach the worker through neorc, whose worker
    keeps the leases itself (docs/architecture/ports-and-adapters.md, "The neorc worker").
    Whoever runs the worker's loop on another queue writes the adapter.

    ``heartbeat`` and ``report`` raise ``TaskNotFoundError`` or ``TaskStateError`` when the task
    is no longer under the lease: the lease lapsed, or the task has ended. Every method raises
    ``AccessError`` when the queue refuses the token.
    """

    async def close(self) -> None:  # noqa: B027  an API that keeps nothing closes nothing
        """End what the API keeps, such as its connections, as the worker stops."""

    @abstractmethod
    async def claim(self, task_id: str) -> Lease | None:
        """Lease the task with this id. ``None``: another worker holds it, or it has ended."""

    @abstractmethod
    async def heartbeat(self, lease: Lease) -> None:
        """Extend the lease."""

    @abstractmethod
    async def report(self, lease: Lease, outcome: Outcome) -> None:
        """Report how the task's run ended, under its lease."""


class TaskSource(ABC):
    """Where a worker learns of its next task.

    A source that learns of a task elsewhere, such as a message queue, claims it through the
    ``TaskApi``. So a source's factory takes the worker's ``TaskApi``. A queue whose API finds a
    task and leases it in one call serves both ports with one object.
    """

    @abstractmethod
    async def next(self, wait: float) -> Lease | None:
        """Wait up to ``wait`` seconds for a task, and lease it. ``None`` when none came."""


class Runner(ABC):
    """Runs a task."""

    @abstractmethod
    async def run(self, task: Task, deadline: datetime) -> Outcome:
        """Run the task, and end the run at ``deadline``."""

    async def close(self) -> None:  # noqa: B027  a runner that keeps nothing closes nothing
        """End what the runner keeps between tasks, as the worker stops."""


# In cred-authz.


class SecretSource(ABC):
    """Where cred-authz reads its secrets: the models' API keys, the GitHub App's private key.

    ``get`` blocks while it reads. cred-authz calls it from a thread, at each use of a secret.
    """

    @abstractmethod
    def get(self, name: str) -> str:
        """The secret of this name. Raises ``KeyError`` when the source holds none."""
