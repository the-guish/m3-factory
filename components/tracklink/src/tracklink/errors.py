"""tracklink's errors. Every tracker raises these, whatever its own API answered."""

from __future__ import annotations


class TrackerError(Exception):
    """The base of tracklink's errors.

    ``status`` holds the HTTP status of the tracker's answer, when there was one.
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AuthenticationError(TrackerError):
    """The tracker refused the credentials: ``401``, or ``403``."""


class NotFoundError(TrackerError):
    """No issue, project, state or comment has this id: ``404``, or an empty GraphQL answer."""


class InvalidRequestError(TrackerError):
    """The tracker refused the request's content: ``400``, ``409``, ``422``, or a GraphQL error."""


class RateLimitError(TrackerError):
    """The tracker asks to slow down: ``429``.

    ``retry_after`` holds the seconds to wait, when the tracker said.
    """

    def __init__(
        self, message: str, *, status: int | None = 429, retry_after: float | None = None
    ) -> None:
        super().__init__(message, status=status)
        self.retry_after = retry_after


class TrackerUnavailableError(TrackerError):
    """The tracker gave no answer, or failed: a transport error, or a ``5xx``."""
