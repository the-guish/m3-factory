"""A neorc task, handed to a ``Runner``: the handlers of every flow of m3-factory use this.

A handler of the code location builds the task's inputs from its flow's, and calls
``run_task``. The runner's result is the neorc task's result. The runner's error fails the neorc
task.

A handler may name its runner: an adapter of ``m3.runners``, or an import path,
``module:attribute``, of a ``Runner`` class or of a plain ``async`` function of a task and its
deadline. A handler that names none gets the runner that ``M3_RUNNER`` names, as the worker's
own loop does: ``fabric-openshell`` by default. So a flow of one's own runs on a runner of one's
own, and the code task keeps the worker's (docs/architecture/ports-and-adapters.md, "A runner
of your own").

A runner keeps what it holds between two tasks, such as the worker's sandbox. So the process
makes each runner at the first task that names it, and every later task calls the same one.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from m3_core import M3Error, Runner, Task, adapters

_runners: dict[str | None, Runner] = {}
_making = asyncio.Lock()


class RunFailedError(M3Error):
    """The run of the task ended with an error. neorc fails the task with the message."""


def use_runner(runner: Runner | None, name: str | None = None) -> None:
    """Run the next tasks that name ``name`` with ``runner``, in place of the one it names.

    ``None`` as the name is the runner of the tasks that name none, which ``M3_RUNNER`` names.
    For a test, or a process that makes its runner itself. ``None`` as the runner forgets it,
    and the next task makes it again.
    """
    if runner is None:
        _runners.pop(name, None)
    else:
        _runners[name] = runner


async def close_runner() -> None:
    """End what every runner keeps, sandboxes included, and forget the runners."""
    runners = list(_runners.values())
    _runners.clear()
    for runner in runners:
        await runner.close()


async def the_runner(name: str | None = None) -> Runner:
    """The runner that ``name`` names, or ``M3_RUNNER`` without a name, made at its first use.

    A wrong name raises ``AdapterNotFoundError``: it fails this task, and the next task that
    names the runner tries again.
    """
    async with _making:
        runner = _runners.get(name)
        if runner is None:
            runner = _runners[name] = adapters.load(Runner, name=name)()
        return runner


async def run_task(
    inputs: Any,
    *,
    run_id: str,
    deadline: datetime,
    runner: str | None = None,
    failed: type[M3Error] = RunFailedError,
) -> Any:
    """Run the task with these inputs on the runner that ``runner`` names, and return its result.

    ``run_id`` is the neorc run's id, and names the task. A task that runs twice, after a lost
    lease, has the same id. ``deadline`` ends the run.

    Raises ``failed``, ``RunFailedError`` by default, with the run's error.
    """
    task = Task(id=run_id, inputs=inputs, deadline=deadline)
    outcome = await (await the_runner(runner)).run(task, deadline)
    if outcome.error is not None:
        raise failed(outcome.error)
    return outcome.result
