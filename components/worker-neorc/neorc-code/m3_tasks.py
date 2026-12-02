"""The handlers of m3-factory's neorc flows, in the code location of the neorc worker.

neorc runs a function defined in its code location alone, so each handler is defined here, and
calls m3-factory's code from its body. The flows in ``../flows/`` name them by import path:
``m3_tasks:code_task`` and ``m3_tasks:review_task``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from m3_worker_neorc import run_code_task, run_review_task


async def code_task(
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
    """The one task of the flow ``m3_code_task``: an agent's change, in draft pull requests.

    ``runner`` names one of the worker's runners, the built-in ones and the image's own; empty
    is the worker's default, ``M3_RUNNER``. ``follows``, in a flow of one's own, is an earlier
    step's result, ``tasks.<step>``: the task continues its branch and its session.
    """
    return await run_code_task(
        run_id=run_id,
        repository=repository,
        base_branch=base_branch,
        prompt=prompt,
        harness=harness,
        reasoning_effort=reasoning_effort,
        model_provider=model_provider,
        model=model,
        deadline=deadline,
        runner=runner,
        follows=follows,
    )


async def review_task(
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
    """A review of a pull request, or the answer to a question about it, on a runner.

    ``runner`` names one of the worker's runners, the built-in ones and the image's own; empty
    is the worker's default, ``M3_RUNNER``. A runner of one's own may ask its own question, on
    its own model: the flow then passes neither. ``follows`` is an earlier step's result,
    ``tasks.<step>``: a review on its harness resumes its session.
    """
    return await run_review_task(
        run_id=run_id,
        pull_request=pull_request,
        deadline=deadline,
        runner=runner,
        prompt=prompt,
        harness=harness,
        reasoning_effort=reasoning_effort,
        model_provider=model_provider,
        model=model,
        follows=follows,
    )
