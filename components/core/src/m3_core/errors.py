"""The errors both sides of the task queue's API share.

The task queue's store raises them, the task queue answers them as HTTP statuses, and the worker's
``TaskApi`` raises them again from those statuses.
"""

from __future__ import annotations


class M3Error(Exception):
    """The base of m3-factory's own errors."""


class TaskNotFoundError(M3Error):
    """No task has this id. The task queue answers ``404``."""


class TaskStateError(M3Error):
    """The task's state refuses the step. The task queue answers ``409``.

    Another worker holds the task, or it has ended, or it already has a result.
    """


class AccessError(M3Error):
    """The task queue refused the token: ``401``, or ``403`` for another role's endpoint."""


class AdapterNotFoundError(M3Error):
    """No installed adapter has the name a variable asks for."""
