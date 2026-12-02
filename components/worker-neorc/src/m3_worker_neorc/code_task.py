"""A code task of neorc's flow ``m3_code_task``, handed to the worker's ``Runner``.

The flow's inputs are flat, as a neorc flow's inputs are strings, numbers, booleans and
datetimes. ``run_code_task`` builds the inputs of a code task from them, as
docs/architecture/components.md, "The tasks", holds them, and runs it.

The task goes to the runner that its ``runner`` input names, one of those the worker offers, or
to the runner of ``M3_RUNNER`` without one: ``fabric-openshell`` by default, and ``receipt`` where
no OpenShell gateway is (``runs.py``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from m3_worker_neorc.follows import followed
from m3_worker_neorc.runs import RunFailedError, run_task

CODE_TASK_FLOW = "m3_code_task"
"""The neorc flow of a code task, in ``flows/m3_code_task.yaml``."""

CODE_TASK_QUEUE = "m3-code"
"""The neorc queue of the flow's one task, which the neorc worker serves."""


class CodeTaskFailedError(RunFailedError):
    """The run of the code task ended with an error. neorc fails the task with the message."""


def code_task_inputs(
    *,
    repository: str,
    base_branch: str,
    prompt: str,
    harness: str,
    reasoning_effort: str,
    model_provider: str,
    model: str,
    follows: Any = None,
) -> dict[str, Any]:
    """The inputs of a code task, from the flow's inputs. An empty effort is the harness's
    own default.

    ``follows`` is the result of an earlier task of the flow (``follows.py``): the task
    continues the branch that it pushed to the repository, and resumes its session on the same
    harness.
    """
    settings = {"reasoning_effort": reasoning_effort} if reasoning_effort.strip() else {}
    earlier = followed(follows)
    worked_on: dict[str, Any] = {"name": repository, "base_branch": base_branch}
    branch = earlier.branch(repository, base_branch)
    if branch is not None:
        worked_on["branch"] = branch
    inputs: dict[str, Any] = {
        "kind": "code",
        "repositories": [worked_on],
        "prompt": prompt,
        "harness": {"adapter_id": harness, "settings": settings},
        "model": {"provider": model_provider, "model": model},
    }
    session = earlier.session_of(harness)
    if session is not None:
        inputs["session"] = session
    return inputs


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
    runner: str = "",
    follows: Any = None,
) -> Any:
    """Run the code task, and return its result: its drafts, the agent's response, the usage,
    and the harness's session when it kept one.

    ``run_id`` is the neorc run's id. It names the task, and so its branch, ``m3/task-<id>``:
    a task that runs twice, after a lost lease, pushes over the branch of its first run.

    ``runner`` names one of the runners this worker offers, such as ``fabric-openshell`` or a
    runner of the image's own; empty is the runner of ``M3_RUNNER`` (``runs.py``).

    ``follows`` is the result of an earlier task of the flow, whose branch and session the task
    continues (``follows.py``).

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
        follows=follows,
    )
    return await run_task(
        inputs, run_id=run_id, deadline=deadline, runner=runner, failed=CodeTaskFailedError
    )
