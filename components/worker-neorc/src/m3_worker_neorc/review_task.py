"""A review task of a neorc flow, handed to the runner that it names.

A review reads a pull request, and answers: a review, or the answer to its question. The flow's
inputs are flat, so ``run_review_task`` builds a review task's inputs from them
(docs/architecture/components.md, "The tasks").

Each value but the pull request, the deadline and the runner is optional. A runner of one's own,
which asks its own question in its own schema on its own model, needs none of them; the
built-in ``fabric-openshell`` needs the harness and the model.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from m3_worker_neorc.follows import followed
from m3_worker_neorc.runs import RunFailedError, run_task


class ReviewTaskFailedError(RunFailedError):
    """The run of the review task ended with an error. neorc fails the task with the message."""


def review_task_inputs(
    *,
    pull_request: str,
    prompt: str = "",
    harness: str = "",
    reasoning_effort: str = "",
    model_provider: str = "",
    model: str = "",
    follows: Any = None,
) -> dict[str, Any]:
    """The inputs of a review task, from the flow's. An empty value is left out.

    ``follows`` is the result of an earlier task of the flow: a review on its harness resumes
    its session (``follows.py``).
    """
    inputs: dict[str, Any] = {"kind": "review", "pull_request": pull_request}
    if prompt.strip():
        inputs["prompt"] = prompt
    if harness.strip():
        settings = {"reasoning_effort": reasoning_effort} if reasoning_effort.strip() else {}
        inputs["harness"] = {"adapter_id": harness, "settings": settings}
    if model_provider.strip() or model.strip():
        inputs["model"] = {"provider": model_provider, "model": model}
    session = followed(follows).session_of(harness)
    if session is not None:
        inputs["session"] = session
    return inputs


async def run_review_task(
    *,
    run_id: str,
    pull_request: str,
    deadline: datetime,
    runner: str = "",
    prompt: str = "",
    harness: str = "",
    reasoning_effort: str = "",
    model_provider: str = "",
    model: str = "",
    follows: Any = None,
) -> Any:
    """Run the review task on the runner that ``runner`` names, and return its result.

    ``runner`` names one of the runners this worker offers; empty is the runner of
    ``M3_RUNNER`` (``runs.py``). Raises ``ReviewTaskFailedError`` with the run's error.
    """
    inputs = review_task_inputs(
        pull_request=pull_request,
        prompt=prompt,
        harness=harness,
        reasoning_effort=reasoning_effort,
        model_provider=model_provider,
        model=model,
        follows=follows,
    )
    return await run_task(
        inputs, run_id=run_id, deadline=deadline, runner=runner, failed=ReviewTaskFailedError
    )
