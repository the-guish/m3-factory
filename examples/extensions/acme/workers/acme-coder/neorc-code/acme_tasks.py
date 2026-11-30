"""The handler of the flow acme_code_task, in the code location of acme's coding worker.

neorc runs a function defined in its code location alone. So the handler is here: it builds a
code task from the flow's inputs, with acme's agent and model, and hands it to acme's runner.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from m3_worker_neorc import run_task
from m3_worker_neorc.code_task import CodeTaskFailedError, code_task_inputs

RUNNER = "acme_runner:CheckedCodeRunner"


async def code_task(
    run_id: str, repository: str, base_branch: str, prompt: str, deadline: datetime
) -> Any:
    """A code task of acme's: Claude Code, on acme's model."""
    inputs = code_task_inputs(
        repository=repository,
        base_branch=base_branch,
        prompt=prompt,
        harness="nvidia.fabric.claude",
        reasoning_effort="",
        model_provider="anthropic",
        model="claude-sonnet-5-5",
    )
    return await run_task(
        inputs, run_id=run_id, deadline=deadline, runner=RUNNER, failed=CodeTaskFailedError
    )
