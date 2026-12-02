"""What a task of a flow takes from an earlier task of the same flow: its branch, its session.

A flow's step names an earlier step's result, ``follows: tasks.<step>``, and neorc hands the
handler that result whole. A code task then continues the branch that the earlier task pushed
to its repository, and a task on the same harness resumes the earlier task's session
(docs/architecture/components.md, "The tasks").

A session lives in the sandbox of the worker that ran it. A follow-up that another worker takes,
or that comes after its worker restarted, fails with ``session_not_found``.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from m3_worker_neorc.runs import RunFailedError


class FollowsRefusedError(RunFailedError):
    """``follows`` holds no result of a task. neorc fails the task with the message."""


class Followed(NamedTuple):
    """What an earlier task left for a later one."""

    branches: dict[str, str]
    """The branch that the earlier task pushed, by repository: one of its drafts."""
    session: dict[str, Any] | None
    """The harness's session, as the earlier task's result holds it, or ``None``."""

    def branch(self, repository: str, base_branch: str) -> str | None:
        """The branch to continue in the repository, or ``None`` for a branch of its own."""
        branch = self.branches.get(repository)
        return None if branch == base_branch else branch

    def session_of(self, harness: str) -> dict[str, Any] | None:
        """The session, when it is of this harness: another harness starts a session anew."""
        if self.session is None:
            return None
        ref = self.session.get("ref")
        return self.session if isinstance(ref, dict) and ref.get("adapter_id") == harness else None


def followed(result: Any) -> Followed:
    """The branches and the session of an earlier task's result, ``None`` for no earlier task.

    A result without drafts or without a session leaves none: the task then starts its own
    branch, or its own session. A value that is no task's result raises ``FollowsRefusedError``.
    """
    if result is None:
        return Followed({}, None)
    if not isinstance(result, dict):
        raise FollowsRefusedError(
            f"follows holds no task's result, but a {type(result).__name__}: a flow passes "
            "follows: tasks.<step>, the step of a code task or a review task"
        )
    branches = {
        drafted["repository"]: drafted["branch"]
        for drafted in result.get("pull_requests") or ()
        if isinstance(drafted, dict)
        and isinstance(drafted.get("repository"), str)
        and isinstance(drafted.get("branch"), str)
    }
    session = result.get("session")
    return Followed(branches, session if isinstance(session, dict) else None)
