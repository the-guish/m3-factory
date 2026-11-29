"""The ``receipt`` runner, for a worker with no OpenShell gateway.

This runner stands in for a run: it prints that a task arrived, and ends at once. The run with
NeMo Fabric and OpenShell is the ``fabric-openshell`` runner (``fabric.py``).
"""

from __future__ import annotations

from datetime import datetime

from m3_core import Outcome, Runner, Task


class ReceiptRunner(Runner):
    """Prints ``task received``, with the task's id when the task has one."""

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        print("task received" if task.id is None else f"task received {task.id}", flush=True)
        return Outcome(result="received")
