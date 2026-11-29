"""A code task of neorc's flow ``m3_code_task``, handed to the worker's ``Runner``.

The flow's inputs are flat, as a neorc flow's inputs are strings, numbers, booleans and
datetimes. ``run_code_task`` builds the inputs of a code task from them, as
docs/architecture/components.md, "The tasks", holds them, and runs it.

The runner keeps the worker's sandbox between two tasks, so the process makes one runner, at
the first task, and every task calls it. ``M3_RUNNER`` names it, as for the worker's own loop:
``fabric-openshell`` by default, and ``receipt`` where no OpenShell gateway is.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from m3_core import M3Error, Runner, Task, adapters

CODE_TASK_FLOW = "m3_code_task"
"""The neorc flow of a code task, in ``flows/m3_code_task.yaml``."""

CODE_TASK_QUEUE = "m3-code"
"""The neorc queue of the flow's one task, which the neorc worker serves."""

_runner: Runner | None = None
_making = asyncio.Lock()


class CodeTaskFailedError(M3Error):
    """The run of the code task ended with an error. neorc fails the task with the message."""


def use_runner(runner: Runner | None) -> None:
    """Run the next tasks with ``runner``, in place of the one ``M3_RUNNER`` names.

    For a test, or a process that makes its runner itself. ``None`` forgets it, and the next
    task makes the runner from ``M3_RUNNER`` again.
    """
    global _runner
    _runner = runner


async def close_runner() -> None:
    """End what the runner keeps, its sandbox included, and forget the runner."""
    global _runner
    runner, _runner = _runner, None
    if runner is not None:
        await runner.close()


async def _the_runner() -> Runner:
    global _runner
    async with _making:
        if _runner is None:
            # A wrong setting fails this task, and the next task tries again.
            _runner = adapters.load(Runner)()
        return _runner


def code_task_inputs(
    *,
    repository: str,
    base_branch: str,
    prompt: str,
    harness: str,
    reasoning_effort: str,
    model_provider: str,
    model: str,
) -> dict[str, Any]:
    """The inputs of a code task, from the flow's inputs. An empty effort is the harness's
    own default."""
    settings = {"reasoning_effort": reasoning_effort} if reasoning_effort.strip() else {}
    return {
        "kind": "code",
        "repositories": [{"name": repository, "base_branch": base_branch}],
        "prompt": prompt,
        "harness": {"adapter_id": harness, "settings": settings},
        "model": {"provider": model_provider, "model": model},
    }


async def run_code_task(
    *,
    run_id: str,
    repository: str,
    base_branch: str,
    prompt: str,
    harness: str,
    reasoning_effort: str,
    model_provider: str,
    model: str,
    deadline: datetime,
) -> Any:
    """Run the code task, and return its result: its drafts, the agent's response, the usage.

    ``run_id`` is the neorc run's id. It names the task, and so its branch, ``m3/task-<id>``:
    a task that runs twice, after a lost lease, pushes over the branch of its first run.

    Raises ``CodeTaskFailedError`` with the run's error, which fails the neorc task.
    """
    inputs = code_task_inputs(
        repository=repository,
        base_branch=base_branch,
        prompt=prompt,
        harness=harness,
        reasoning_effort=reasoning_effort,
        model_provider=model_provider,
        model=model,
    )
    task = Task(id=run_id, inputs=inputs, deadline=deadline)
    runner = await _the_runner()
    outcome = await runner.run(task, deadline)
    if outcome.error is not None:
        raise CodeTaskFailedError(outcome.error)
    return outcome.result
