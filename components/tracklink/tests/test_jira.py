"""``JiraTracker``, against canned answers shaped like Jira Cloud's."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, field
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
    StateCategory,
    TrackerUnavailableError,
)
from tracklink.jira import JiraTracker, _adf_to_text, _text_to_adf

BASE = "https://acme.atlassian.net"

Route = tuple[int, Any] | Callable[[httpx2.Request], httpx2.Response]


@dataclass
class Jira:
    """A Jira that answers by (method, path), and records what it was asked."""

    routes: dict[tuple[str, str], Route]
    calls: list[tuple[str, str, dict[str, str], Any]] = field(default_factory=list)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, dict(request.url.params), body))
        route = self.routes[(request.method, request.url.path)]
        if callable(route):
            return route(request)
        status, payload = route
        return (
            httpx2.Response(status, json=payload)
            if payload is not None
            else httpx2.Response(status)
        )

    @property
    def requests(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path, _, _ in self.calls]


def tracker_for(routes: dict[tuple[str, str], Route]) -> tuple[JiraTracker, Jira]:
    jira = Jira(routes)
    client = httpx2.AsyncClient(base_url=BASE, transport=httpx2.MockTransport(jira))
    return JiraTracker(base_url=BASE + "/", client=client), jira


def issue_json(
    key: str = "ACME-1",
    *,
    description: Any = None,
    assignee: dict[str, Any] | None = None,
    labels: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "id": "10001",
        "key": key,
        "self": f"{BASE}/rest/api/3/issue/10001",
        "fields": {
            "summary": "Flaky test",
            "description": description,
            "status": {
                "id": "3",
                "name": "In Progress",
                "statusCategory": {"id": 4, "key": "indeterminate"},
            },
            "assignee": assignee,
            "labels": list(labels),
            "project": {"id": "10000", "key": "ACME", "name": "Acme"},
            "created": "2024-01-02T03:04:05.000+0000",
            "updated": "2024-02-03T04:05:06.123+0100",
        },
    }


ADA = {"accountId": "acc-1", "displayName": "Ada", "emailAddress": "ada@acme.test"}


# The constructor.


def test_credentials_are_required_without_a_client() -> None:
    with pytest.raises(ValueError):
        JiraTracker(base_url=BASE)
    with pytest.raises(ValueError):
        JiraTracker(base_url=BASE, email="ada@acme.test")
    with pytest.raises(ValueError):
        JiraTracker(base_url=BASE, api_token="t")


async def test_basic_auth_is_built_from_the_email_and_the_token() -> None:
    async with JiraTracker(base_url=BASE + "/", email="ada@acme.test", api_token="tok") as tracker:
        headers = tracker._client.headers
        expected = base64.b64encode(b"ada@acme.test:tok").decode()
        assert headers["Authorization"] == f"Basic {expected}"
        assert headers["Accept"] == "application/json"
        assert str(tracker._client.base_url).rstrip("/") == BASE


async def test_a_given_client_needs_no_credentials() -> None:
    tracker, _ = tracker_for({})
    await tracker.aclose()


# Users, projects and states.


async def test_get_current_user() -> None:
    tracker, jira = tracker_for({("GET", "/rest/api/3/myself"): (200, ADA)})
    user = await tracker.get_current_user()
    assert (user.id, user.name, user.email) == ("acc-1", "Ada", "ada@acme.test")
    assert jira.requests == [("GET", "/rest/api/3/myself")]


async def test_list_projects_follows_the_pages() -> None:
    def search(request: httpx2.Request) -> httpx2.Response:
        start = int(request.url.params["startAt"])
        if start == 0:
            values = [{"id": "1", "key": "A", "name": "Alpha"}]
            return httpx2.Response(200, json={"values": values, "isLast": False})
        values = [{"id": "2", "key": "B", "name": "Beta"}]
        return httpx2.Response(200, json={"values": values, "isLast": True})

    tracker, jira = tracker_for({("GET", "/rest/api/3/project/search"): search})
    projects = await tracker.list_projects()
    assert [(p.id, p.name, p.key) for p in projects] == [("1", "Alpha", "A"), ("2", "Beta", "B")]
    assert [call[2]["startAt"] for call in jira.calls] == ["0", "1"]


async def test_list_states_drops_the_repeats_and_maps_the_categories() -> None:
    def status(sid: str, name: str, key: str) -> dict[str, Any]:
        return {"id": sid, "name": name, "statusCategory": {"key": key}}

    todo, doing, done = (
        status("1", "To Do", "new"),
        status("3", "In Progress", "indeterminate"),
        status("5", "Done", "done"),
    )
    answer = [
        {"id": "10", "name": "Task", "statuses": [todo, doing, done]},
        {"id": "11", "name": "Bug", "statuses": [todo, status("6", "Review", "indeterminate")]},
    ]
    tracker, _ = tracker_for({("GET", "/rest/api/3/project/10000/statuses"): (200, answer)})
    states = await tracker.list_states("10000")
    assert [(s.id, s.name, s.category) for s in states] == [
        ("1", "To Do", StateCategory.TODO),
        ("3", "In Progress", StateCategory.IN_PROGRESS),
        ("5", "Done", StateCategory.DONE),
        ("6", "Review", StateCategory.IN_PROGRESS),
    ]


# Issues.


async def test_get_issue() -> None:
    description = _text_to_adf("Fails on CI.\n\nSeen twice.")
    answer = issue_json(description=description, assignee=ADA, labels=("ci", "flaky"))
    tracker, jira = tracker_for({("GET", "/rest/api/3/issue/ACME-1"): (200, answer)})
    issue = await tracker.get_issue("ACME-1")
    assert (issue.id, issue.key, issue.title) == ("10001", "ACME-1", "Flaky test")
    assert issue.description == "Fails on CI.\n\nSeen twice."
    assert (issue.state.id, issue.state.category) == ("3", StateCategory.IN_PROGRESS)
    assert issue.project_id == "10000"
    assert issue.url == f"{BASE}/browse/ACME-1"
    assert issue.created_at == datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert issue.updated_at.utcoffset() is not None
    assert issue.updated_at == datetime(2024, 2, 3, 3, 5, 6, 123000, tzinfo=UTC)
    assert issue.assignee is not None
    assert issue.assignee.id == "acc-1"
    assert issue.labels == ("ci", "flaky")
    assert issue.raw == answer
    fields = jira.calls[0][2]["fields"].split(",")
    assert fields == [
        "summary", "description", "status", "assignee", "labels", "project", "created", "updated"
    ]  # fmt: skip


async def test_an_issue_without_assignee_or_description() -> None:
    tracker, _ = tracker_for({("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json())})
    issue = await tracker.get_issue("ACME-1")
    assert issue.assignee is None
    assert issue.description == ""
    assert issue.labels == ()


async def test_a_missing_issue_is_not_found() -> None:
    body = {"errorMessages": ["Issue does not exist"], "errors": {}}
    tracker, _ = tracker_for({("GET", "/rest/api/3/issue/ACME-9"): (404, body)})
    with pytest.raises(NotFoundError):
        await tracker.get_issue("ACME-9")


async def test_a_malformed_issue_is_unavailable() -> None:
    tracker, _ = tracker_for({("GET", "/rest/api/3/issue/ACME-1"): (200, {"id": "1"})})
    with pytest.raises(TrackerUnavailableError):
        await tracker.get_issue("ACME-1")


async def test_an_answer_of_the_wrong_shape_is_unavailable() -> None:
    tracker, _ = tracker_for({("GET", "/rest/api/3/project/search"): (200, ["no"])})
    with pytest.raises(TrackerUnavailableError):
        await tracker.list_projects()


# Search.


async def test_search_builds_the_jql_of_a_full_query() -> None:
    answer = {"issues": [issue_json()], "nextPageToken": "tok-2"}
    tracker, jira = tracker_for({("POST", "/rest/api/3/search/jql"): (200, answer)})
    query = IssueQuery(
        project_id="10000",
        text='say "hi" \\ now',
        assignee_id="712020:abc",
        state_category=StateCategory.IN_PROGRESS,
        limit=25,
    )
    page = await tracker.search_issues(query)
    body = jira.calls[0][3]
    assert body["jql"] == (
        'project = 10000 AND text ~ "say \\"hi\\" \\\\ now" AND assignee = "712020:abc"'
        ' AND statusCategory = "In Progress" ORDER BY updated DESC'
    )
    assert body["maxResults"] == 25
    assert "summary" in body["fields"]
    assert "nextPageToken" not in body
    assert [i.key for i in page.items] == ["ACME-1"]
    assert page.next_cursor == "tok-2"


async def test_search_takes_the_cursor_and_ends_on_the_last_page() -> None:
    answer = {"issues": [issue_json("ACME-2")], "isLast": True}
    tracker, jira = tracker_for({("POST", "/rest/api/3/search/jql"): (200, answer)})
    page = await tracker.search_issues(IssueQuery(project_id="ACME"), cursor="tok-2")
    assert jira.calls[0][3]["nextPageToken"] == "tok-2"
    assert jira.calls[0][3]["jql"] == 'project = "ACME" ORDER BY updated DESC'
    assert page.next_cursor is None


@pytest.mark.parametrize(
    ("category", "name"),
    [
        (StateCategory.TODO, "To Do"),
        (StateCategory.DONE, "Done"),
    ],
)
async def test_search_maps_each_category(category: StateCategory, name: str) -> None:
    tracker, jira = tracker_for({("POST", "/rest/api/3/search/jql"): (200, {"issues": []})})
    await tracker.search_issues(IssueQuery(state_category=category))
    assert jira.calls[0][3]["jql"] == f'statusCategory = "{name}" ORDER BY updated DESC'


async def test_cancelled_has_no_jira_category_and_asks_nothing() -> None:
    tracker, jira = tracker_for({})
    page = await tracker.search_issues(IssueQuery(state_category=StateCategory.CANCELLED))
    assert page.items == ()
    assert page.next_cursor is None
    assert jira.calls == []


# Writes.


async def test_create_issue_with_a_state() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("POST", "/rest/api/3/issue"): (201, {"id": "10001", "key": "ACME-1"}),
        ("GET", "/rest/api/3/issue/ACME-1/transitions"): (
            200,
            {"transitions": [{"id": "21", "name": "Start", "to": {"id": "3"}}]},
        ),
        ("POST", "/rest/api/3/issue/ACME-1/transitions"): (204, None),
        ("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json()),
    }
    tracker, jira = tracker_for(routes)
    issue = await tracker.create_issue(
        IssueCreate(
            project_id="10000",
            title="Flaky test",
            description="Fails on CI.",
            assignee_id="acc-1",
            labels=("ci",),
            state_id="3",
        )
    )
    assert issue.key == "ACME-1"
    assert jira.requests == [
        ("POST", "/rest/api/3/issue"),
        ("GET", "/rest/api/3/issue/ACME-1/transitions"),
        ("POST", "/rest/api/3/issue/ACME-1/transitions"),
        ("GET", "/rest/api/3/issue/ACME-1"),
    ]
    assert jira.calls[0][3] == {
        "fields": {
            "project": {"id": "10000"},
            "summary": "Flaky test",
            "issuetype": {"name": "Task"},
            "description": _text_to_adf("Fails on CI."),
            "assignee": {"accountId": "acc-1"},
            "labels": ["ci"],
        }
    }
    assert jira.calls[2][3] == {"transition": {"id": "21"}}


async def test_create_issue_without_a_state_makes_no_transition() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("POST", "/rest/api/3/issue"): (201, {"id": "10001", "key": "ACME-1"}),
        ("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json()),
    }
    client = httpx2.AsyncClient(base_url=BASE, transport=httpx2.MockTransport(jira := Jira(routes)))
    tracker = JiraTracker(base_url=BASE, client=client, issue_type="Bug")
    await tracker.create_issue(IssueCreate(project_id="10000", title="Flaky test"))
    assert jira.calls[0][3] == {
        "fields": {
            "project": {"id": "10000"},
            "summary": "Flaky test",
            "issuetype": {"name": "Bug"},
        }
    }
    assert len(jira.calls) == 2


async def test_update_issue_sends_only_the_fields_it_sets() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("PUT", "/rest/api/3/issue/ACME-1"): (204, None),
        ("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json()),
    }
    tracker, jira = tracker_for(routes)
    await tracker.update_issue("ACME-1", IssueUpdate(title="New", labels=("a", "b")))
    assert jira.calls[0][3] == {"fields": {"summary": "New", "labels": ["a", "b"]}}
    assert jira.requests[-1] == ("GET", "/rest/api/3/issue/ACME-1")


async def test_update_issue_can_unassign_and_clear_the_description() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("PUT", "/rest/api/3/issue/ACME-1"): (204, None),
        ("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json()),
    }
    tracker, jira = tracker_for(routes)
    await tracker.update_issue("ACME-1", IssueUpdate(unassign=True, description=""))
    assert jira.calls[0][3] == {"fields": {"assignee": None, "description": None}}


async def test_update_issue_with_nothing_to_set_only_reads() -> None:
    tracker, jira = tracker_for({("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json())})
    await tracker.update_issue("ACME-1", IssueUpdate())
    assert jira.requests == [("GET", "/rest/api/3/issue/ACME-1")]


async def test_update_issue_with_a_new_assignee() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("PUT", "/rest/api/3/issue/ACME-1"): (204, None),
        ("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json()),
    }
    tracker, jira = tracker_for(routes)
    await tracker.update_issue("ACME-1", IssueUpdate(assignee_id="acc-2"))
    assert jira.calls[0][3] == {"fields": {"assignee": {"accountId": "acc-2"}}}


TRANSITIONS = {
    "transitions": [
        {"id": "11", "name": "Back", "to": {"id": "1"}},
        {"id": "31", "name": "Finish", "to": {"id": "5"}},
    ]
}


async def test_transition_picks_the_transition_to_the_status() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("GET", "/rest/api/3/issue/ACME-1/transitions"): (200, TRANSITIONS),
        ("POST", "/rest/api/3/issue/ACME-1/transitions"): (204, None),
        ("GET", "/rest/api/3/issue/ACME-1"): (200, issue_json()),
    }
    tracker, jira = tracker_for(routes)
    issue = await tracker.transition_issue("ACME-1", "5")
    assert issue.key == "ACME-1"
    assert jira.calls[1][3] == {"transition": {"id": "31"}}


async def test_a_transition_that_is_not_available_is_invalid() -> None:
    routes: dict[tuple[str, str], Route] = {
        ("GET", "/rest/api/3/issue/ACME-1/transitions"): (200, TRANSITIONS),
    }
    tracker, jira = tracker_for(routes)
    with pytest.raises(InvalidRequestError):
        await tracker.transition_issue("ACME-1", "99")
    assert jira.requests == [("GET", "/rest/api/3/issue/ACME-1/transitions")]


# Comments.


def comment_json(cid: str, text: str) -> dict[str, Any]:
    return {
        "id": cid,
        "author": ADA,
        "body": _text_to_adf(text),
        "created": "2024-03-04T05:06:07.000+0000",
    }


async def test_list_comments_follows_the_pages() -> None:
    def comments(request: httpx2.Request) -> httpx2.Response:
        start = int(request.url.params["startAt"])
        page = [comment_json("1", "first")] if start == 0 else [comment_json("2", "second")]
        return httpx2.Response(200, json={"startAt": start, "total": 2, "comments": page})

    tracker, jira = tracker_for({("GET", "/rest/api/3/issue/ACME-1/comment"): comments})
    found = await tracker.list_comments("ACME-1")
    assert [(c.id, c.body) for c in found] == [("1", "first"), ("2", "second")]
    assert found[0].author is not None
    assert found[0].author.name == "Ada"
    assert found[0].created_at == datetime(2024, 3, 4, 5, 6, 7, tzinfo=UTC)
    assert [call[2]["startAt"] for call in jira.calls] == ["0", "1"]
    assert jira.calls[0][2]["orderBy"] == "created"


async def test_add_comment_sends_a_document() -> None:
    answer = comment_json("7", "Line one\nline two")
    tracker, jira = tracker_for({("POST", "/rest/api/3/issue/ACME-1/comment"): (201, answer)})
    comment = await tracker.add_comment("ACME-1", "Line one\nline two")
    assert jira.calls[0][3] == {"body": _text_to_adf("Line one\nline two")}
    assert (comment.id, comment.body) == ("7", "Line one\nline two")


# Atlassian Document Format.


def test_text_becomes_one_paragraph_per_block() -> None:
    assert _text_to_adf("one\ntwo\n\nthree") == {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "one"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "two"},
                ],
            },
            {"type": "paragraph", "content": [{"type": "text", "text": "three"}]},
        ],
    }


@pytest.mark.parametrize("text", ["one", "one\ntwo", "one\n\ntwo", "a\nb\n\nc\nd\n\ne"])
def test_text_round_trips(text: str) -> None:
    assert _adf_to_text(_text_to_adf(text)) == text


def test_adf_to_text_reads_what_jira_writes() -> None:
    doc = {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "heading", "attrs": {"level": 1}, "content": [{"type": "text", "text": "T"}]},
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "Hi ", "marks": [{"type": "strong"}]},
                    {"type": "mention", "attrs": {"id": "a", "text": "@Ada"}},
                ],
            },
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {"type": "paragraph", "content": [{"type": "text", "text": x}]}
                        ],
                    }
                    for x in ("x", "y")
                ],
            },
        ],
    }
    assert _adf_to_text(doc) == "T\n\nHi @Ada\n\n- x\n- y"


def test_no_description_is_the_empty_text() -> None:
    assert _adf_to_text(None) == ""
    assert _adf_to_text({"type": "doc", "version": 1, "content": []}) == ""
