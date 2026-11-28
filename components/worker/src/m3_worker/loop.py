"""The worker's loop: take a lease, run the task under heartbeats, report its outcome.

The loop is the same for every ``TaskSource``. It keeps up to ``max_concurrency`` tasks in hand,
and polls for another while it holds fewer (docs/architecture/components.md, "Worker").
"""

from __future__ import annotations

import asyncio
import logging
from asyncio import FIRST_COMPLETED

from m3_core import (
    LEASE_SECONDS,
    AccessError,
    Lease,
    Outcome,
    Runner,
    Task,
    TaskApi,
    TaskNotFoundError,
    TaskSource,
    TaskStateError,
)

POLL_SECONDS = 30.0
"""How long one poll of the source waits for a task."""

HEARTBEAT_SECONDS = LEASE_SECONDS / 3
"""A heartbeat every third of the lease, so one missed beat does not lose the task."""

RETRY_SECONDS = 1.0
"""How long the worker waits after a failed poll."""

MAX_ERROR_BYTES = 64 * 1024
"""The most of an error message that the worker reports."""

CANCEL_SECONDS = 5.0
"""How long a cancelled run has to end before the worker goes on without it."""

_log = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        source: TaskSource,
        api: TaskApi,
        runner: Runner,
        *,
        max_concurrency: int = 1,
        poll_seconds: float = POLL_SECONDS,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("a worker runs one task or more at a time")
        self._source = source
        self._api = api
        self._runner = runner
        self._max_concurrency = max_concurrency
        self._poll_seconds = poll_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        """Finish the tasks in hand, take no new one, and cut an idle poll short."""
        self._stopping.set()

    async def run(self) -> None:
        """Take and run tasks until ``stop``, or until the task queue refuses the token.

        A refused token raises ``AccessError``, and ends the tasks in hand: without heartbeats
        their leases lapse, and other workers take them. A lost lease ends its own task alone.
        """
        _log.info("the worker started, with up to %d task(s) at a time", self._max_concurrency)
        stopped = asyncio.create_task(self._stopping.wait())
        poll: asyncio.Task[Lease | None] | None = None
        in_hand: set[asyncio.Task[None]] = set()
        try:
            while not self._stopping.is_set():
                if poll is None and len(in_hand) < self._max_concurrency:
                    poll = asyncio.create_task(self._next())
                waiting = {stopped, *in_hand} | ({poll} if poll else set())
                await asyncio.wait(waiting, return_when=FIRST_COMPLETED)
                _reap(in_hand)
                if poll is not None and poll.done():
                    lease, poll = poll.result(), None
                    if lease is not None:
                        in_hand.add(asyncio.create_task(self._execute(lease)))
            # A stop: the idle poll is cut short, and the tasks in hand finish.
            if poll is not None:
                poll.cancel()
                await asyncio.wait({poll})
            while in_hand:
                await asyncio.wait(in_hand, return_when=FIRST_COMPLETED)
                _reap(in_hand)
        finally:
            # Left here on a refused token or a cancellation alone: a stop emptied the hand.
            for left in (stopped, poll, *in_hand):
                if left is not None:
                    left.cancel()
            if in_hand:
                await asyncio.wait(in_hand, timeout=CANCEL_SECONDS)
        _log.info("the worker stopped")

    async def _next(self) -> Lease | None:
        """The next lease, or ``None`` after an empty wait or a failed poll."""
        try:
            return await self._source.next(self._poll_seconds)
        except AccessError:
            raise
        except Exception as error:
            _log.warning("the poll failed: %s", _named(error))
            await asyncio.sleep(RETRY_SECONDS)
            return None

    async def _execute(self, lease: Lease) -> None:
        """Run the leased task under heartbeats, and report its outcome."""
        task = lease.task
        heartbeat = asyncio.create_task(self._heartbeat(lease))
        work = asyncio.create_task(self._run(task))
        try:
            await asyncio.wait({work, heartbeat}, return_when=FIRST_COMPLETED)
            if not work.done():
                # A heartbeat ends only when the task is no longer this worker's: the token
                # was refused, or the lease is lost. The run must not go on holding the task.
                try:
                    heartbeat.result()
                except (TaskNotFoundError, TaskStateError) as error:
                    _log.warning(
                        "the lease of task %s is lost, and its run ends: %s", task.id, error
                    )
                    return
                raise AssertionError("a heartbeat ended without a refused token or a lost lease")
            outcome = work.result()
        finally:
            heartbeat.cancel()
            if not work.done():
                # The run ends before the worker goes on: the process may exit right after.
                work.cancel()
                await asyncio.wait({work}, timeout=CANCEL_SECONDS)
                if not work.done():
                    _log.warning(
                        "the run of task %s has not ended %g seconds after its cancellation",
                        task.id,
                        CANCEL_SECONDS,
                    )
        try:
            await self._api.report(lease, outcome)
        except AccessError:
            raise
        except (TaskNotFoundError, TaskStateError) as error:
            _log.warning("the task queue kept no outcome of task %s: %s", task.id, error)
        except Exception as error:
            _log.warning("the report of task %s failed: %s", task.id, _named(error))

    async def _run(self, task: Task) -> Outcome:
        """The outcome of the task's run. An error of the runner becomes the task's error."""
        try:
            outcome = await self._runner.run(task, task.deadline)
        except Exception as error:
            _log.exception("task %s failed", task.id)
            return Outcome(error=_cut(_named(error)))
        if outcome.error is not None:
            outcome = outcome.model_copy(update={"error": _cut(outcome.error)})
        return outcome

    async def _heartbeat(self, lease: Lease) -> None:
        """Keep the lease until cancelled.

        Ends only by raising: a refused token, or the task queue's word that the lease is lost.
        The task has then ended, or another worker may hold it.
        """
        while True:
            await asyncio.sleep(self._heartbeat_seconds)
            try:
                await self._api.heartbeat(lease)
            except (AccessError, TaskNotFoundError, TaskStateError):
                raise
            except Exception as error:
                # Keep beating: one failed call should not cost the task.
                _log.warning("the heartbeat of task %s failed: %s", lease.task.id, _named(error))


def _reap(in_hand: set[asyncio.Task[None]]) -> None:
    """Drop the executions that ended. A refused token of one of them is raised here."""
    for execution in [execution for execution in in_hand if execution.done()]:
        in_hand.discard(execution)
        try:
            execution.result()
        except AccessError:
            raise
        except Exception:
            _log.exception("the execution of a task failed")


def _named(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def _cut(error: str) -> str:
    """The message as the task queue takes it: valid Unicode, of 64 KiB at most."""
    return error.encode(errors="replace")[:MAX_ERROR_BYTES].decode(errors="ignore")
