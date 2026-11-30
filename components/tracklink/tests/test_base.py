"""The plumbing that every tracker shares: the client's life, and the errors of each status."""

from __future__ import annotations

from collections.abc import Sequence

import httpx2
import pytest

from tracklink import (
    AuthenticationError,
    Comment,
    InvalidRequestError,
    Issue,
    IssueCreate,
    IssueQuery,
    IssueState,
    IssueTracker,
    IssueUpdate,
    NotFoundError,
    Page,
    Project,
    RateLimitError,
    TrackerError,
    TrackerUnavailableError,
    User,
)


class Bare(IssueTracker):
    """A tracker that implements nothing, to reach the plumbing."""

    name = "bare"

    async def get_current_user(self) -> User:
        raise NotImplementedError

    async def list_projects(self) -> Sequence[Project]:
        raise NotImplementedError

    async def list_states(self, project_id: str) -> Sequence[IssueState]:
        raise NotImplementedError

    async def get_issue(self, issue_id: str) -> Issue:
        raise NotImplementedError

    async def search_issues(self, query: IssueQuery, cursor: str | None = None) -> Page[Issue]:
        raise NotImplementedError

    async def create_issue(self, issue: IssueCreate) -> Issue:
        raise NotImplementedError

    async def update_issue(self, issue_id: str, update: IssueUpdate) -> Issue:
        raise NotImplementedError

    async def transition_issue(self, issue_id: str, state_id: str) -> Issue:
        raise NotImplementedError

    async def list_comments(self, issue_id: str) -> Sequence[Comment]:
        raise NotImplementedError

    async def add_comment(self, issue_id: str, body: str) -> Comment:
        raise NotImplementedError


def answering(response: httpx2.Response) -> Bare:
    client = httpx2.AsyncClient(
        base_url="https://bare.example", transport=httpx2.MockTransport(lambda _: response)
    )
    return Bare(base_url="", client=client)


async def test_returns_the_json() -> None:
    assert await answering(httpx2.Response(200, json={"a": 1}))._request("GET", "/x") == {"a": 1}


async def test_an_empty_answer_is_none() -> None:
    assert await answering(httpx2.Response(204))._request("DELETE", "/x") is None


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (403, AuthenticationError),
        (404, NotFoundError),
        (409, InvalidRequestError),
        (418, TrackerError),
        (422, InvalidRequestError),
        (429, RateLimitError),
        (502, TrackerUnavailableError),
    ],
)
async def test_each_status_raises_its_error(status: int, error: type[TrackerError]) -> None:
    with pytest.raises(error) as raised:
        await answering(httpx2.Response(status, text="no"))._request("GET", "/x")
    assert raised.value.status == status
    assert str(raised.value) == f"bare: {status} no"


async def test_a_rate_limit_carries_the_wait() -> None:
    tracker = answering(httpx2.Response(429, headers={"Retry-After": "7"}))
    with pytest.raises(RateLimitError) as raised:
        await tracker._request("GET", "/x")
    assert raised.value.retry_after == 7


async def test_a_transport_error_is_unavailable() -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    client = httpx2.AsyncClient(
        base_url="https://bare.example", transport=httpx2.MockTransport(fail)
    )
    with pytest.raises(TrackerUnavailableError):
        await Bare(base_url="", client=client)._request("GET", "/x")


async def test_a_given_client_stays_open() -> None:
    client = httpx2.AsyncClient()
    async with Bare(base_url="", client=client):
        pass
    assert not client.is_closed
    await client.aclose()


async def test_a_made_client_is_closed() -> None:
    async with Bare(base_url="https://bare.example") as tracker:
        pass
    assert tracker._client.is_closed


def test_an_update_cannot_both_set_and_remove_the_assignee() -> None:
    with pytest.raises(ValueError):
        IssueUpdate(assignee_id="u1", unassign=True)
