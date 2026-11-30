"""acme's runner of code tasks: the worker's own runner, behind acme's rules.

A runner of one's own is a ``Runner`` subclass, or a plain ``async`` function of a task and its
deadline (docs/architecture/ports-and-adapters.md, "A runner of your own"). The code worker's
image offers it as ``acme-checked``, in ``M3_RUNNERS``, and m3-factory's handler of code tasks runs
on it each task whose ``runner`` input names it: the screen "Quick fix" of the pack acme.

This one wraps the runner that ``ACME_WRAPPED_RUNNER`` names: ``fabric-openshell``, the agent, by
default, or the stand-in ``receipt``. It hands it the tasks that keep acme's rules.
"""

from __future__ import annotations

import os
from datetime import datetime

from m3_core import Outcome, Runner, Task, adapters

MIN_PROMPT_WORDS = 3
"""A code task of acme's says what to change in three words at least."""

WRAPPED_RUNNER = "ACME_WRAPPED_RUNNER"
"""The variable that names the runner this one wraps; ``fabric-openshell`` by default."""


class CheckedCodeRunner(Runner):
    """Refuses a code task whose prompt is too short, and runs the others on the wrapped runner.

    The wrapped runner keeps its sandbox between two tasks, so this runner makes it once, and
    ends it as it closes.
    """

    def __init__(self) -> None:
        name = os.environ.get(WRAPPED_RUNNER) or "fabric-openshell"
        if name.endswith(":CheckedCodeRunner"):
            raise ValueError(f"{WRAPPED_RUNNER}={name}: acme's runner cannot wrap itself")
        self._runner = adapters.load(Runner, name=name)()

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        prompt = task.inputs.get("prompt") if isinstance(task.inputs, dict) else None
        if not isinstance(prompt, str) or len(prompt.split()) < MIN_PROMPT_WORDS:
            return Outcome(error=f"prompt: acme asks for {MIN_PROMPT_WORDS} words at least")
        outcome = await self._runner.run(task, deadline)
        if outcome.error is not None:
            return outcome
        return Outcome(result={"checked_by": "acme", "run": outcome.result})

    async def close(self) -> None:
        await self._runner.close()
