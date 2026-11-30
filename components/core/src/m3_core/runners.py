"""A runner of one function: the least that runs a task.

A runner of one's own is a ``Runner`` subclass, or a plain ``async`` function of a task and its
deadline. ``runner`` makes the class of such a function, and the adapter loader does it for a
function that ``M3_RUNNER`` names (docs/architecture/ports-and-adapters.md, "A runner of your
own").
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

from m3_core.models import Outcome, Task
from m3_core.ports import Runner

RunFunction = Callable[[Task, datetime], Awaitable[Outcome]]
"""What a runner of one function is: ``async def run(task, deadline) -> Outcome``."""


def runner(function: RunFunction) -> type[Runner]:
    """The ``Runner`` whose ``run`` is ``function``. It keeps nothing, so it closes nothing."""

    class FunctionRunner(Runner):
        async def run(self, task: Task, deadline: datetime) -> Outcome:
            return await function(task, deadline)

    FunctionRunner.__name__ = FunctionRunner.__qualname__ = getattr(
        function, "__name__", "FunctionRunner"
    )
    FunctionRunner.__module__ = getattr(function, "__module__", __name__)
    FunctionRunner.__doc__ = getattr(function, "__doc__", None)
    return FunctionRunner
