"""``IssueTracker``: the interface that every tracker implements, with its HTTP plumbing."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import Any, ClassVar, Self

import httpx2

from tracklink.errors import (
    AuthenticationError,
    InvalidRequestError,
    NotFoundError,
    RateLimitError,
    TrackerError,
    TrackerUnavailableError,
)
from tracklink.models import (
    Comment,
    Issue,
    IssueCreate,
    IssueQuery,
    IssueState,
    IssueUpdate,
    Page,
    Project,
    User,
)

DEFAULT_TIMEOUT = 30.0


class IssueTracker(ABC):
    """One issue tracker, reached over HTTP with httpx2.

    A tracker holds an ``httpx2.AsyncClient``. It makes one from ``base_url`` and ``headers``
    when it is given none, and closes that one in ``aclose``. A client it is given stays its
    caller's to close: the caller sets its base URL and its credentials, and the tests pass one
    with an ``httpx2.MockTransport``.

    A tracker raises the errors of ``tracklink.errors`` alone.

        async with LinearTracker(api_key="...") as tracker:
            issue = await tracker.get_issue("ENG-12")
    """

    name: ClassVar[str]
    """The tracker's name: ``jira``, ``shortcut`` or ``linear``."""

    def __init__(
        self,
        *,
        base_url: str,
        headers: Mapping[str, str] | None = None,
        client: httpx2.AsyncClient | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx2.AsyncClient(
            base_url=base_url, headers=dict(headers or {}), timeout=timeout
        )

    # The interface.

    @abstractmethod
    async def get_current_user(self) -> User:
        """The user whose credentials the tracker holds."""

    @abstractmethod
    async def list_projects(self) -> Sequence[Project]:
        """The projects the credentials reach."""

    @abstractmethod
    async def list_states(self, project_id: str) -> Sequence[IssueState]:
        """The states an issue of the project can take, in the tracker's order."""

    @abstractmethod
    async def get_issue(self, issue_id: str) -> Issue:
        """The issue of this id, or of this key. ``NotFoundError`` if there is none."""

    @abstractmethod
    async def search_issues(self, query: IssueQuery, cursor: str | None = None) -> Page[Issue]:
        """A page of the issues that match the query, the most recently updated first.

        ``cursor`` takes the ``next_cursor`` of the page before, for the same query.
        """

    @abstractmethod
    async def create_issue(self, issue: IssueCreate) -> Issue:
        """Creates the issue, and returns it as the tracker holds it."""

    @abstractmethod
    async def update_issue(self, issue_id: str, update: IssueUpdate) -> Issue:
        """Changes the fields the update sets, and returns the issue as the tracker holds it."""

    @abstractmethod
    async def transition_issue(self, issue_id: str, state_id: str) -> Issue:
        """Moves the issue to the state, and returns it as the tracker holds it.

        ``InvalidRequestError`` if the tracker allows no move from the issue's state to that one.
        """

    @abstractmethod
    async def list_comments(self, issue_id: str) -> Sequence[Comment]:
        """The issue's comments, the oldest first."""

    @abstractmethod
    async def add_comment(self, issue_id: str, body: str) -> Comment:
        """Adds the comment to the issue, and returns it as the tracker holds it."""

    # The life of the client.

    async def aclose(self) -> None:
        """Closes the client, if the tracker made it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    # The plumbing that the implementations share.

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """Sends the request, and returns the answer's JSON, or ``None`` for an empty answer.

        A transport error or a status of ``400`` and over raises ``tracklink``'s error for it.
        """
        try:
            response = await self._client.request(method, path, params=params, json=json)
        except httpx2.HTTPError as error:
            raise TrackerUnavailableError(f"{self.name}: {error}") from error
        raise_for_status(self.name, response)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as error:
            raise TrackerUnavailableError(
                f"{self.name}: the answer is not JSON", status=response.status_code
            ) from error


def raise_for_status(tracker: str, response: httpx2.Response) -> None:
    """Raises ``tracklink``'s error for a status of ``400`` and over."""
    status = response.status_code
    if status < 400:
        return
    message = f"{tracker}: {status} {_detail(response)}".rstrip()
    if status in (401, 403):
        raise AuthenticationError(message, status=status)
    if status == 404:
        raise NotFoundError(message, status=status)
    if status == 429:
        raise RateLimitError(message, retry_after=retry_after(response))
    if status in (400, 409, 422):
        raise InvalidRequestError(message, status=status)
    if status >= 500:
        raise TrackerUnavailableError(message, status=status)
    raise TrackerError(message, status=status)


def _detail(response: httpx2.Response) -> str:
    # A tracker's error body may be long: a line of it says enough.
    return response.text[:500].replace("\n", " ")


def retry_after(response: httpx2.Response) -> float | None:
    """The seconds that the answer's ``Retry-After`` asks to wait, when it says."""
    value = response.headers.get("Retry-After")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None
