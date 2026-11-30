"""acme's runner of code tasks: the worker's own runner, behind acme's rules.

A runner of one's own is a ``Runner`` subclass, or a plain ``async`` function of a task and its
deadline (docs/architecture/ports-and-adapters.md, "A runner of your own"). This one holds the
runner that ``M3_RUNNER`` names, the agent of ``fabric-openshell`` or the stand-in ``receipt``,
and hands it the tasks that keep acme's rules.
"""

from __future__ import annotations

from datetime import datetime

from m3_core import Outcome, Runner, Task, adapters

MIN_PROMPT_WORDS = 3
"""A code task of acme's says what to change in three words at least."""


class CheckedCodeRunner(Runner):
    """Refuses a code task whose prompt is too short, and runs the others on the worker's runner.

    The worker's runner keeps its sandbox between two tasks, so this runner makes it once, and
    ends it as it closes.
    """

    def __init__(self) -> None:
        self._runner = adapters.load(Runner)()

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
