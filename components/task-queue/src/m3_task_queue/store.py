"""The task queue's store: the tasks, their leases and their results, in PostgreSQL.

A task is ``queued``, then ``leased``, then ``finished``, then ``delivered``. Each step is one
statement, so replicas of the task queue share the database safely. The caller keeps the clock,
and passes ``now``.

``M3_QUEUE_DATABASE_URL`` holds the database's URL. Without it the store reads libpq's
variables, such as ``PGHOST`` and ``PGPASSFILE``.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import NamedTuple

import asyncpg

from m3_core import (
    DEADLINE_ERROR,
    Lease,
    M3Error,
    Outcome,
    Result,
    Task,
    TaskNotFoundError,
    TaskStateError,
)

# seq keeps the order of publication, and a task queued again keeps its place. inputs and
# outcome are json, not jsonb: the task queue stores them unread, and hands them back as they
# came.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS m3_tasks (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id text NOT NULL UNIQUE,
    inputs json NOT NULL,
    deadline timestamptz NOT NULL,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'leased', 'finished', 'delivered')),
    lease_expires_at timestamptz,
    outcome json
);
CREATE INDEX IF NOT EXISTS m3_tasks_by_state ON m3_tasks (state, seq);
"""

_SCHEMA_LOCK = 0x6D335F7461736B73
"""The advisory lock of the schema's creation: replicas that start together take turns."""

_TASK = "id, inputs, deadline"


class Swept(NamedTuple):
    """The tasks a sweep moved."""

    requeued: list[str]
    """Their leases lapsed. They are queued again."""
    expired: list[str]
    """They passed their deadlines. They are finished, with the error ``deadline``."""


def _lease(row: asyncpg.Record, expires_at: datetime) -> Lease:
    task = Task(id=row["id"], inputs=json.loads(row["inputs"]), deadline=row["deadline"])
    return Lease(task=task, expires_at=expires_at)


class TaskStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def open(cls, url: str | None = None) -> TaskStore:
        """Connect to the database, and create the store's table when it is missing."""
        pool = await asyncpg.create_pool(url, min_size=1, max_size=10)
        async with pool.acquire() as db, db.transaction():
            await db.execute("SELECT pg_advisory_xact_lock($1)", _SCHEMA_LOCK)
            await db.execute(_SCHEMA)
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def add(self, task: Task) -> None:
        """Store a new task as ``queued``. The task carries its id."""
        if task.id is None:
            raise ValueError("a stored task carries its id")
        await self._pool.execute(
            f"INSERT INTO m3_tasks ({_TASK}) VALUES ($1, $2, $3)",
            task.id,
            json.dumps(task.inputs),
            task.deadline,
        )

    async def lease_next(self, now: datetime, expires_at: datetime) -> Lease | None:
        """Lease the oldest queued task whose deadline is ahead. ``None`` when none is queued."""
        row = await self._pool.fetchrow(
            f"""
            UPDATE m3_tasks SET state = 'leased', lease_expires_at = $1
            WHERE seq = (
                SELECT seq FROM m3_tasks WHERE state = 'queued' AND deadline > $2
                ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            RETURNING {_TASK}
            """,
            expires_at,
            now,
        )
        return _lease(row, expires_at) if row else None

    async def lease(self, task_id: str, now: datetime, expires_at: datetime) -> Lease:
        """Lease this task. ``TaskStateError`` unless it is queued with its deadline ahead."""
        row = await self._pool.fetchrow(
            f"""
            UPDATE m3_tasks SET state = 'leased', lease_expires_at = $1
            WHERE id = $2 AND state = 'queued' AND deadline > $3
            RETURNING {_TASK}
            """,
            expires_at,
            task_id,
            now,
        )
        if row is None:
            raise await self._refusal(task_id, now)
        return _lease(row, expires_at)

    async def extend(self, task_id: str, now: datetime, expires_at: datetime) -> Lease:
        """Move the end of this task's lease. ``TaskStateError`` unless it is leased."""
        row = await self._pool.fetchrow(
            f"""
            UPDATE m3_tasks SET lease_expires_at = $1
            WHERE id = $2 AND state = 'leased' AND deadline > $3
            RETURNING {_TASK}
            """,
            expires_at,
            task_id,
            now,
        )
        if row is None:
            raise await self._refusal(task_id, now)
        return _lease(row, expires_at)

    async def finish(self, task_id: str, outcome: Outcome) -> None:
        """Keep the task's outcome. ``TaskStateError`` when the task already has one."""
        row = await self._pool.fetchrow(
            """
            UPDATE m3_tasks SET state = 'finished', lease_expires_at = NULL, outcome = $1
            WHERE id = $2 AND state IN ('queued', 'leased')
            RETURNING id
            """,
            outcome.model_dump_json(),
            task_id,
        )
        if row is None:
            raise await self._refusal(task_id)

    async def deliver_next(self) -> Result | None:
        """Hand over the result of the oldest finished task, once. ``None`` when none waits."""
        row = await self._pool.fetchrow(
            """
            UPDATE m3_tasks SET state = 'delivered'
            WHERE seq = (
                SELECT seq FROM m3_tasks WHERE state = 'finished'
                ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            RETURNING id, outcome
            """
        )
        if row is None:
            return None
        return Result(task_id=row["id"], outcome=Outcome.model_validate_json(row["outcome"]))

    async def sweep(self, now: datetime) -> Swept:
        """Finish the tasks past their deadlines, and queue again those whose leases lapsed."""
        expired = await self._pool.fetch(
            """
            UPDATE m3_tasks SET state = 'finished', lease_expires_at = NULL, outcome = $1
            WHERE state IN ('queued', 'leased') AND deadline <= $2
            RETURNING id
            """,
            Outcome(error=DEADLINE_ERROR).model_dump_json(),
            now,
        )
        requeued = await self._pool.fetch(
            """
            UPDATE m3_tasks SET state = 'queued', lease_expires_at = NULL
            WHERE state = 'leased' AND lease_expires_at <= $1
            RETURNING id
            """,
            now,
        )
        return Swept(
            requeued=[row["id"] for row in requeued], expired=[row["id"] for row in expired]
        )

    async def _refusal(self, task_id: str, now: datetime | None = None) -> M3Error:
        """Why a step found no task to move: the id is unknown, or the task's state refuses."""
        row = await self._pool.fetchrow(
            "SELECT state, deadline FROM m3_tasks WHERE id = $1", task_id
        )
        if row is None:
            return TaskNotFoundError(f"no task has the id {task_id}")
        if now is not None and row["deadline"] <= now:
            return TaskStateError(f"task {task_id} is past its deadline")
        return TaskStateError(f"task {task_id} is {row['state']}")
