"""``ShortcutTracker``, against a mock of Shortcut's REST API v3."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest

from tracklink import (
    InvalidRequestError,
    IssueCreate,
    IssueQuery,
    IssueUpdate,
    NotFoundError,
    ShortcutTracker,
    StateCategory,
    TrackerUnavailableError,
)

GROUP = "g-1111"
ADA = "m-ada"
BOB = "m-bob"

MEMBERS = [
    {"id": ADA, "profile": {"name": "Ada", "email_address": "ada@x.io", "mention_name": "ada"}},
    {"id": BOB, "profile": {"name": "Bob", "email_address": None, "mention_name": "bob"}},
]

WORKFLOWS = [
    {
        "id": 10,
        "name": "Engineering",
        "default_state_id": 100,
        "states": [
            {"id": 102, "name": "Done", "type": "done", "position": 3},
            {"id": 100, "name": "Backlog", "type": "backlog", "position": 1},
            {"id": 101, "name": "In Progress", "type": "started", "position": 2},
            {"id": 103, "name": "Ready", "type": "unstarted", "position": 1.5},
        ],
    },
    {
        "id": 20,
        "name": "Other",
        "default_state_id": 200,
        "states": [{"id": 200, "name": "Todo", "type": "unstarted", "position": 1}],
    },
]


def story(number: int = 12, **fields: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": number,
        "name": "Flaky test",
        "description": "It flakes.",
        "app_url": f"https://app.shortcut.com/acme/story/{number}",
        "workflow_state_id": 101,
        "group_id": GROUP,
        "owner_ids": [ADA],
        "labels": [{"name": "bug"}, {"name": "ci"}],
        "created_at": "2026-01-02T03:04:05Z",
        "updated_at": "2026-02-03T04:05:06Z",
        "comments": [],
    }
    data.update(fields)
    return data


class Mock:
    """Routes on method and path, and keeps the requests."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.bodies: list[Any] = []
        self.routes: dict[tuple[str, str], Callable[[httpx2.Request], httpx2.Response]] = {
            ("GET", "/api/v3/member"): lambda r: httpx2.Response(
                200, json={"id": ADA, "name": "Ada L", "mention_name": "ada"}
            ),
            ("GET", "/api/v3/groups"): lambda r: httpx2.Response(
                200,
                json=[
                    {"id": GROUP, "name": "Core", "archived": False, "mention_name": "core"},
                    {"id": "g-old", "name": "Old", "archived": True, "mention_name": "old"},
                ],
            ),
            ("GET", f"/api/v3/groups/{GROUP}"): lambda r: httpx2.Response(
                200, json={"id": GROUP, "name": "Core", "workflow_ids": [10]}
            ),
            ("GET", "/api/v3/workflows"): lambda r: httpx2.Response(200, json=WORKFLOWS),
            ("GET", "/api/v3/members"): lambda r: httpx2.Response(200, json=MEMBERS),
        }

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        self.bodies.append(json.loads(request.content) if request.content else None)
        route = self.routes.get((request.method, request.url.path))
        if route is None:
            return httpx2.Response(404, json={"message": "Resource does not exist."})
        return route(request)

    def sent(self) -> Any:
        """The body of the last request that wrote."""
        writes = [b for r, b in zip(self.requests, self.bodies, strict=True) if r.method != "GET"]
        return writes[-1]

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]

    def tracker(self) -> ShortcutTracker:
        client = httpx2.AsyncClient(
            base_url="https://api.app.shortcut.com", transport=httpx2.MockTransport(self)
        )
        return ShortcutTracker(client=client)


@pytest.fixture
def mock() -> Mock:
    return Mock()


def test_needs_a_token_without_a_client() -> None:
    with pytest.raises(ValueError):
        ShortcutTracker()


def test_sets_the_token_header() -> None:
    tracker = ShortcutTracker(api_token="tok")
    assert tracker._client.headers["Shortcut-Token"] == "tok"
    assert tracker._client.headers["Content-Type"] == "application/json"
    assert str(tracker._client.base_url).startswith("https://api.app.shortcut.com")


async def test_get_current_user(mock: Mock) -> None:
    user = await mock.tracker().get_current_user()
    assert (user.id, user.name) == (ADA, "Ada L")


async def test_get_current_user_with_a_profile(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/member")] = lambda r: httpx2.Response(200, json=MEMBERS[0])
    user = await mock.tracker().get_current_user()
    assert (user.name, user.email) == ("Ada", "ada@x.io")


async def test_list_projects_skips_archived(mock: Mock) -> None:
    projects = await mock.tracker().list_projects()
    assert [(p.id, p.name, p.key) for p in projects] == [(GROUP, "Core", None)]


async def test_list_states_of_the_group_workflows(mock: Mock) -> None:
    states = await mock.tracker().list_states(GROUP)
    assert [(s.id, s.name, s.category) for s in states] == [
        ("100", "Backlog", StateCategory.TODO),
        ("103", "Ready", StateCategory.TODO),
        ("101", "In Progress", StateCategory.IN_PROGRESS),
        ("102", "Done", StateCategory.DONE),
    ]


async def test_list_states_of_a_group_with_no_workflow_takes_all(mock: Mock) -> None:
    mock.routes[("GET", f"/api/v3/groups/{GROUP}")] = lambda r: httpx2.Response(
        200, json={"id": GROUP, "workflow_ids": []}
    )
    states = await mock.tracker().list_states(GROUP)
    assert [s.id for s in states] == ["100", "103", "101", "102", "200"]


async def test_get_issue(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(200, json=story())
    issue = await mock.tracker().get_issue("12")
    assert issue.id == "12"
    assert issue.key == "sc-12"
    assert issue.title == "Flaky test"
    assert issue.description == "It flakes."
    assert issue.url == "https://app.shortcut.com/acme/story/12"
    assert issue.state.name == "In Progress"
    assert issue.state.category is StateCategory.IN_PROGRESS
    assert issue.project_id == GROUP
    assert issue.assignee is not None
    assert (issue.assignee.id, issue.assignee.name, issue.assignee.email) == (
        ADA,
        "Ada",
        "ada@x.io",
    )
    assert issue.labels == ("bug", "ci")
    assert issue.created_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert issue.updated_at == datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
    assert issue.raw["id"] == 12


async def test_get_issue_without_owner_group_or_description(mock: Mock) -> None:
    bare = story(owner_ids=[], group_id=None, description=None, labels=[])
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(200, json=bare)
    issue = await mock.tracker().get_issue("12")
    assert (issue.assignee, issue.project_id, issue.description, issue.labels) == (None, "", "", ())


@pytest.mark.parametrize("given", ["12", "sc-12", "SC-12", " Sc-12 "])
async def test_issue_ids_in_every_form(mock: Mock, given: str) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(200, json=story())
    assert (await mock.tracker().get_issue(given)).key == "sc-12"


async def test_bad_issue_id(mock: Mock) -> None:
    with pytest.raises(InvalidRequestError):
        await mock.tracker().get_issue("ENG-12")
    assert mock.requests == []


async def test_not_found(mock: Mock) -> None:
    with pytest.raises(NotFoundError):
        await mock.tracker().get_issue("sc-99")


async def test_unexpected_story_shape(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(200, json={"id": 12})
    with pytest.raises(TrackerUnavailableError):
        await mock.tracker().get_issue("12")


async def test_unexpected_answer_type(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(200, json=[1])
    with pytest.raises(TrackerUnavailableError):
        await mock.tracker().get_issue("12")


async def test_search_builds_the_query(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/search/stories")] = lambda r: httpx2.Response(
        200, json={"data": [story(1), story(2)], "next": None, "total": 2}
    )
    query = IssueQuery(
        project_id=GROUP,
        text='flaky "test"',
        assignee_id=BOB,
        state_category=StateCategory.IN_PROGRESS,
        limit=100,
    )
    page = await mock.tracker().search_issues(query)
    search = next(r for r in mock.requests if r.url.path == "/api/v3/search/stories")
    assert search.url.params["query"] == 'team:core owner:bob is:started "flaky  test"'
    assert search.url.params["page_size"] == "25"
    assert "next" not in search.url.params
    assert [i.key for i in page.items] == ["sc-1", "sc-2"]
    assert page.next_cursor is None


@pytest.mark.parametrize(
    ("category", "operator"),
    [
        (StateCategory.TODO, "is:unstarted"),
        (StateCategory.IN_PROGRESS, "is:started"),
        (StateCategory.DONE, "is:done"),
    ],
)
async def test_search_state_categories(mock: Mock, category: StateCategory, operator: str) -> None:
    mock.routes[("GET", "/api/v3/search/stories")] = lambda r: httpx2.Response(
        200, json={"data": [], "next": None}
    )
    await mock.tracker().search_issues(IssueQuery(state_category=category, limit=5))
    request = mock.requests[-1]
    assert request.url.params["query"] == operator
    assert request.url.params["page_size"] == "5"


async def test_search_without_filter(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/search/stories")] = lambda r: httpx2.Response(
        200, json={"data": [], "next": None}
    )
    await mock.tracker().search_issues(IssueQuery())
    assert mock.requests[-1].url.params["query"] == "is:story"


async def test_search_cursor_round_trip(mock: Mock) -> None:
    def search(request: httpx2.Request) -> httpx2.Response:
        if request.url.params.get("next") == "tok123":
            return httpx2.Response(200, json={"data": [story(3)], "next": None})
        nxt = "/api/v3/search/stories?query=flaky&page_size=1&next=tok123"
        return httpx2.Response(200, json={"data": [story(2)], "next": nxt})

    mock.routes[("GET", "/api/v3/search/stories")] = search
    tracker = mock.tracker()
    query = IssueQuery(text="flaky", limit=1)
    first = await tracker.search_issues(query)
    assert first.next_cursor == "tok123"
    second = await tracker.search_issues(query, first.next_cursor)
    assert [i.key for i in second.items] == ["sc-3"]
    assert second.next_cursor is None
    assert mock.requests[-1].url.params["query"] == '"flaky"'


async def test_search_cancelled_makes_no_request(mock: Mock) -> None:
    page = await mock.tracker().search_issues(IssueQuery(state_category=StateCategory.CANCELLED))
    assert page.items == ()
    assert page.next_cursor is None
    assert mock.requests == []


async def test_search_unknown_assignee(mock: Mock) -> None:
    with pytest.raises(NotFoundError):
        await mock.tracker().search_issues(IssueQuery(assignee_id="nobody"))


async def test_create_with_the_default_state(mock: Mock) -> None:
    mock.routes[("POST", "/api/v3/stories")] = lambda r: httpx2.Response(
        201, json=story(13, workflow_state_id=100, name="New", owner_ids=[])
    )
    issue = await mock.tracker().create_issue(IssueCreate(project_id=GROUP, title="New"))
    assert mock.sent() == {"name": "New", "group_id": GROUP, "workflow_state_id": 100}
    assert (issue.key, issue.state.name) == ("sc-13", "Backlog")


async def test_create_with_everything(mock: Mock) -> None:
    mock.routes[("POST", "/api/v3/stories")] = lambda r: httpx2.Response(
        201, json=story(14, workflow_state_id=101)
    )
    await mock.tracker().create_issue(
        IssueCreate(
            project_id=GROUP,
            title="New",
            description="d",
            assignee_id=ADA,
            labels=("bug",),
            state_id="101",
        )
    )
    assert mock.sent() == {
        "name": "New",
        "description": "d",
        "group_id": GROUP,
        "owner_ids": [ADA],
        "labels": [{"name": "bug"}],
        "workflow_state_id": 101,
    }
    assert "GET /api/v3/groups/g-1111" not in mock.paths()


async def test_update_sets_only_the_given_fields(mock: Mock) -> None:
    mock.routes[("PUT", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        200, json=story(name="Renamed")
    )
    issue = await mock.tracker().update_issue(
        "sc-12", IssueUpdate(title="Renamed", assignee_id=BOB, labels=("x",))
    )
    assert mock.sent() == {
        "name": "Renamed",
        "owner_ids": [BOB],
        "labels": [{"name": "x"}],
    }
    assert issue.title == "Renamed"


async def test_update_unassign(mock: Mock) -> None:
    mock.routes[("PUT", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        200, json=story(owner_ids=[])
    )
    issue = await mock.tracker().update_issue("12", IssueUpdate(unassign=True, labels=()))
    assert mock.sent() == {"owner_ids": [], "labels": []}
    assert issue.assignee is None


async def test_update_with_nothing_set_reads_the_story(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(200, json=story())
    await mock.tracker().update_issue("12", IssueUpdate())
    assert "PUT /api/v3/stories/12" not in mock.paths()


async def test_transition(mock: Mock) -> None:
    mock.routes[("PUT", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        200, json=story(workflow_state_id=102)
    )
    issue = await mock.tracker().transition_issue("SC-12", "102")
    assert mock.sent() == {"workflow_state_id": 102}
    assert issue.state.category is StateCategory.DONE


async def test_transition_refused(mock: Mock) -> None:
    mock.routes[("PUT", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        422, json={"message": "Unprocessable"}
    )
    with pytest.raises(InvalidRequestError):
        await mock.tracker().transition_issue("12", "999")


async def test_state_of_a_story_from_a_new_workflow_reloads(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        200, json=story(workflow_state_id=200)
    )
    issue = await mock.tracker().get_issue("12")
    assert issue.state.name == "Todo"


async def test_unknown_state_is_unexpected(mock: Mock) -> None:
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        200, json=story(workflow_state_id=999)
    )
    with pytest.raises(TrackerUnavailableError):
        await mock.tracker().get_issue("12")


async def test_list_comments(mock: Mock) -> None:
    comments = [
        {"id": 2, "text": "second", "author_id": BOB, "created_at": "2026-03-02T00:00:00Z"},
        {"id": 1, "text": "first", "author_id": ADA, "created_at": "2026-03-01T00:00:00Z"},
        {
            "id": 3,
            "text": "gone",
            "author_id": ADA,
            "created_at": "2026-03-03T00:00:00Z",
            "deleted": True,
        },
    ]
    mock.routes[("GET", "/api/v3/stories/12")] = lambda r: httpx2.Response(
        200, json=story(comments=comments)
    )
    result = await mock.tracker().list_comments("sc-12")
    assert [(c.id, c.body) for c in result] == [("1", "first"), ("2", "second")]
    assert result[0].author is not None
    assert result[0].author.name == "Ada"
    assert result[1].created_at == datetime(2026, 3, 2, tzinfo=UTC)


async def test_add_comment(mock: Mock) -> None:
    mock.routes[("POST", "/api/v3/stories/12/comments")] = lambda r: httpx2.Response(
        201,
        json={"id": 7, "text": "hi", "author_id": ADA, "created_at": "2026-03-04T00:00:00Z"},
    )
    comment = await mock.tracker().add_comment("SC-12", "hi")
    assert mock.sent() == {"text": "hi"}
    assert (comment.id, comment.body) == ("7", "hi")
    assert comment.author is not None
    assert comment.author.id == ADA
