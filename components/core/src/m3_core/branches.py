"""The branch of a code task's work, which its caller names and the worker pushes by force.

It is under ``m3/``, so the worker never pushes over a branch of people. Each part is a word
that git takes as a part of a ref: no ``..``, no part that ends in ``.`` or ``.lock``, no empty
part. The console checks it before it starts a run, and the worker before it runs the task.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator

TASK_BRANCH_PREFIX = "m3/"
"""Where every task's branch is."""

_PART = r"[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"
_TASK_BRANCH = re.compile(rf"^{re.escape(TASK_BRANCH_PREFIX)}{_PART}(?:/{_PART})*$")


def task_branch(branch: str) -> str:
    """``branch``, when it is a task's branch. Raises ``ValueError`` otherwise."""
    if not _TASK_BRANCH.match(branch) or any(p.endswith(".lock") for p in branch.split("/")):
        raise ValueError("a branch under m3/, of words that git takes, such as m3/fix-login")
    return branch


TaskBranch = Annotated[str, AfterValidator(task_branch)]
"""A task's branch, as a field of a model."""
