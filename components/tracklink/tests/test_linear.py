"""``LinearTracker`` against canned answers shaped like Linear's."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest

from tracklink import (
    AuthenticationError,
    InvalidRequestError,
    IssueCreate,
    IssueQuery,
    IssueUpdate,
    NotFoundError,
    RateLimitError,
    StateCategory,
    TrackerError,
    TrackerUnavailableError,
)
from tracklink.linear import LinearTracker

Variables = dict[str, Any]
Handler = Callable[[Variables], "dict[str, Any] | httpx2.Response"]


def issue_node(**changes: Any) -> dict[str, Any]:
    node: dict[str, Any] = {
        "id": "i-1",
        "identifier": "ENG-12",
        "title": "Fix the login",
        "description": "It **fails**.",
        "url": "https://linear.app/acme/issue/ENG-12/fix-the-login",
        "createdAt": "2026-03-01T10:00:00.000Z",
        "updatedAt": "2026-03-02T11:30:00.000Z",
        "state": {"id": "s-1", "name": "In Progress", "type": "started"},
        "assignee": {"id": "u-1", "name": "Ada", "email": "ada@acme.test"},
        "labels": {"nodes": [{"name": "bug"}, {"name": "web"}]},
        "team": {"id": "t-1"},
    }
    node.update(changes)
    return node


def linear(**handlers: Handler) -> tuple[LinearTracker, list[tuple[str, Variables]]]:
    """A tracker whose operations are answered by the handlers, by operation name."""
    calls: list[tuple[str, Variables]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        match = re.search(r"(?:query|mutation) (\w+)", body["query"])
        assert match
        operation = match[1]
        calls.append((operation, body["variables"]))
        answer = handlers[operation](body["variables"])
        if isinstance(answer, httpx2.Response):
            return answer
        return httpx2.Response(200, json={"data": answer})

    client = httpx2.AsyncClient(
        base_url="https://api.linear.app", transport=httpx2.MockTransport(handle)
    )
    return LinearTracker(api_key="key", client=client), calls


def failing(status: int, code: str, message: str = "No.") -> httpx2.Response:
    error = {"message": message, "extensions": {"code": code}}
    return httpx2.Response(status, json={"errors": [error]})


# The constructor.


def test_an_api_key_is_sent_as_it_is() -> None:
    tracker = LinearTracker(api_key="lin_api_x")
    assert tracker._client.headers["Authorization"] == "lin_api_x"
    assert tracker._client.base_url == "https://api.linear.app"


def test_an_access_token_is_sent_as_a_bearer() -> None:
    tracker = LinearTracker(access_token="tok")
    assert tracker._client.headers["Authorization"] == "Bearer tok"


@pytest.mark.parametrize("keys", [{}, {"api_key": "a", "access_token": "b"}])
def test_exactly_one_credential_is_required(keys: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        LinearTracker(api_key=keys.get("api_key"), access_token=keys.get("access_token"))


def test_a_given_client_needs_no_credential() -> None:
    LinearTracker(client=httpx2.AsyncClient())


# The reads.


async def test_get_current_user() -> None:
    tracker, _ = linear(Viewer=lambda _: {"viewer": {"id": "u-1", "name": "Ada", "email": None}})
    user = await tracker.get_current_user()
    assert (user.id, user.name, user.email) == ("u-1", "Ada", None)


async def test_list_projects_follows_the_cursor() -> None:
    pages = {
        None: {
            "nodes": [{"id": "t-1", "name": "Engineering", "key": "ENG"}],
            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
        },
        "c1": {
            "nodes": [{"id": "t-2", "name": "Design", "key": "DES"}],
            "pageInfo": {"hasNextPage": False, "endCursor": "c2"},
        },
    }
    tracker, calls = linear(Teams=lambda variables: {"teams": pages[variables["after"]]})
    projects = await tracker.list_projects()
    assert [(project.id, project.key) for project in projects] == [("t-1", "ENG"), ("t-2", "DES")]
    assert [variables["after"] for _, variables in calls] == [None, "c1"]


async def test_list_states_is_sorted_by_position_and_categorised() -> None:
    types = [("done", "completed", 4), ("todo", "unstarted", 2), ("doing", "started", 3)]
    types += [("drop", "canceled", 5), ("new", "triage", 0), ("later", "backlog", 1)]
    nodes = [{"id": n, "name": n, "type": t, "position": p} for n, t, p in types]
    tracker, calls = linear(TeamStates=lambda _: {"team": {"states": {"nodes": nodes}}})
    states = await tracker.list_states("t-1")
    assert [state.id for state in states] == ["new", "later", "todo", "doing", "done", "drop"]
    assert [state.category for state in states] == [
        StateCategory.TODO,
        StateCategory.TODO,
        StateCategory.TODO,
        StateCategory.IN_PROGRESS,
        StateCategory.DONE,
        StateCategory.CANCELLED,
    ]
    assert calls == [("TeamStates", {"id": "t-1"})]


async def test_list_states_of_an_unknown_team() -> None:
    tracker, _ = linear(TeamStates=lambda _: {"team": None})
    with pytest.raises(NotFoundError):
        await tracker.list_states("nope")


async def test_get_issue_by_key() -> None:
    node = issue_node()
    tracker, calls = linear(GetIssue=lambda _: {"issue": node})
    issue = await tracker.get_issue("ENG-12")
    assert calls == [("GetIssue", {"id": "ENG-12"})]
    assert (issue.id, issue.key, issue.title) == ("i-1", "ENG-12", "Fix the login")
    assert issue.description == "It **fails**."
    assert (issue.state.id, issue.state.category) == ("s-1", StateCategory.IN_PROGRESS)
    assert issue.project_id == "t-1"
    assert issue.assignee is not None
    assert (issue.assignee.id, issue.assignee.email) == ("u-1", "ada@acme.test")
    assert issue.labels == ("bug", "web")
    assert issue.created_at == datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    assert issue.updated_at == datetime(2026, 3, 2, 11, 30, tzinfo=UTC)
    assert issue.raw == node


async def test_an_issue_without_description_or_assignee() -> None:
    tracker, _ = linear(GetIssue=lambda _: {"issue": issue_node(description=None, assignee=None)})
    issue = await tracker.get_issue("i-1")
    assert issue.description == ""
    assert issue.assignee is None


async def test_a_null_issue_is_not_found() -> None:
    tracker, _ = linear(GetIssue=lambda _: {"issue": None})
    with pytest.raises(NotFoundError):
        await tracker.get_issue("ENG-99")


async def test_an_answer_of_the_wrong_shape_is_unavailable() -> None:
    tracker, _ = linear(GetIssue=lambda _: {"issue": {"id": "i-1"}})
    with pytest.raises(TrackerUnavailableError):
        await tracker.get_issue("i-1")


# The search.


async def test_search_builds_the_filter_from_the_query() -> None:
    tracker, calls = linear(
        SearchIssues=lambda _: {
            "issues": {
                "nodes": [issue_node()],
                "pageInfo": {"hasNextPage": True, "endCursor": "next"},
            }
        }
    )
    query = IssueQuery(
        project_id="t-1",
        text="login",
        assignee_id="u-1",
        state_category=StateCategory.CANCELLED,
        limit=20,
    )
    page = await tracker.search_issues(query, cursor="prev")
    assert [issue.key for issue in page.items] == ["ENG-12"]
    assert page.next_cursor == "next"
    assert calls == [
        (
            "SearchIssues",
            {
                "filter": {
                    "team": {"id": {"eq": "t-1"}},
                    "assignee": {"id": {"eq": "u-1"}},
                    "state": {"type": {"in": ["canceled"]}},
                    "or": [
                        {"title": {"containsIgnoreCase": "login"}},
                        {"description": {"containsIgnoreCase": "login"}},
                    ],
                },
                "first": 20,
                "after": "prev",
            },
        )
    ]


@pytest.mark.parametrize(
    ("category", "types"),
    [
        (StateCategory.TODO, ["triage", "backlog", "unstarted"]),
        (StateCategory.IN_PROGRESS, ["started"]),
        (StateCategory.DONE, ["completed"]),
    ],
)
async def test_search_maps_each_category_to_state_types(
    category: StateCategory, types: list[str]
) -> None:
    empty = {"issues": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
    tracker, calls = linear(SearchIssues=lambda _: empty)
    page = await tracker.search_issues(IssueQuery(state_category=category))
    assert page.items == ()
    assert page.next_cursor is None
    assert calls[0][1]["filter"] == {"state": {"type": {"in": types}}}
    assert calls[0][1]["after"] is None


async def test_search_caps_the_page_size() -> None:
    empty = {"issues": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
    tracker, calls = linear(SearchIssues=lambda _: empty)
    await tracker.search_issues(IssueQuery(limit=1000))
    assert calls[0][1]["first"] == 250


# The writes.


def labels_answer(*labels: tuple[str, str, str | None]) -> dict[str, Any]:
    nodes = [
        {"id": id_, "name": name, "team": {"id": team} if team else None}
        for id_, name, team in labels
    ]
    return {"issueLabels": {"nodes": nodes}}


async def test_create_issue_resolves_label_names() -> None:
    created = issue_node()
    tracker, calls = linear(
        IssueLabels=lambda _: labels_answer(
            ("l-bug", "bug", "t-1"), ("l-web", "web", None), ("l-old", "web", "t-1")
        ),
        CreateIssue=lambda _: {"issueCreate": {"success": True, "issue": created}},
    )
    issue = await tracker.create_issue(
        IssueCreate(
            project_id="t-1",
            title="Fix the login",
            description="It fails.",
            assignee_id="u-1",
            labels=("bug", "web"),
            state_id="s-1",
        )
    )
    assert issue.key == "ENG-12"
    assert calls[0] == (
        "IssueLabels",
        {
            "filter": {
                "name": {"in": ["bug", "web"]},
                "or": [{"team": {"id": {"eq": "t-1"}}}, {"team": {"null": True}}],
            }
        },
    )
    assert calls[1] == (
        "CreateIssue",
        {
            "input": {
                "teamId": "t-1",
                "title": "Fix the login",
                "description": "It fails.",
                "assigneeId": "u-1",
                "stateId": "s-1",
                "labelIds": ["l-bug", "l-old"],
            }
        },
    )


async def test_create_issue_sends_only_what_is_set() -> None:
    tracker, calls = linear(
        CreateIssue=lambda _: {"issueCreate": {"success": True, "issue": issue_node()}}
    )
    await tracker.create_issue(IssueCreate(project_id="t-1", title="A"))
    assert calls == [("CreateIssue", {"input": {"teamId": "t-1", "title": "A"}})]


async def test_an_unknown_label_is_an_invalid_request() -> None:
    tracker, calls = linear(IssueLabels=lambda _: labels_answer(("l-bug", "bug", "t-1")))
    with pytest.raises(InvalidRequestError, match="'nope'"):
        await tracker.create_issue(IssueCreate(project_id="t-1", title="A", labels=("bug", "nope")))
    assert [name for name, _ in calls] == ["IssueLabels"]


async def test_a_creation_that_fails_is_an_invalid_request() -> None:
    tracker, _ = linear(CreateIssue=lambda _: {"issueCreate": {"success": False, "issue": None}})
    with pytest.raises(InvalidRequestError):
        await tracker.create_issue(IssueCreate(project_id="t-1", title="A"))


async def test_update_issue_sends_the_set_fields() -> None:
    tracker, calls = linear(
        UpdateIssue=lambda _: {"issueUpdate": {"success": True, "issue": issue_node()}}
    )
    await tracker.update_issue(
        "ENG-12", IssueUpdate(title="New", description="", assignee_id="u-2")
    )
    assert calls == [
        (
            "UpdateIssue",
            {"id": "ENG-12", "input": {"title": "New", "description": "", "assigneeId": "u-2"}},
        )
    ]


async def test_unassign_sends_a_null_assignee() -> None:
    tracker, calls = linear(
        UpdateIssue=lambda _: {"issueUpdate": {"success": True, "issue": issue_node()}}
    )
    await tracker.update_issue("i-1", IssueUpdate(unassign=True))
    assert calls[0][1]["input"] == {"assigneeId": None}


async def test_update_labels_looks_up_the_issue_team() -> None:
    tracker, calls = linear(
        GetIssue=lambda _: {"issue": issue_node(team={"id": "t-9"})},
        IssueLabels=lambda _: labels_answer(("l-bug", "bug", "t-9")),
        UpdateIssue=lambda _: {"issueUpdate": {"success": True, "issue": issue_node()}},
    )
    await tracker.update_issue("ENG-12", IssueUpdate(labels=("bug",)))
    assert [name for name, _ in calls] == ["GetIssue", "IssueLabels", "UpdateIssue"]
    assert calls[1][1]["filter"]["or"][0] == {"team": {"id": {"eq": "t-9"}}}
    assert calls[2][1]["input"] == {"labelIds": ["l-bug"]}


async def test_an_empty_update_returns_the_issue() -> None:
    tracker, calls = linear(GetIssue=lambda _: {"issue": issue_node()})
    issue = await tracker.update_issue("i-1", IssueUpdate())
    assert issue.id == "i-1"
    assert [name for name, _ in calls] == ["GetIssue"]


async def test_transition_issue_sets_the_state() -> None:
    done = issue_node(state={"id": "s-2", "name": "Done", "type": "completed"})
    tracker, calls = linear(UpdateIssue=lambda _: {"issueUpdate": {"success": True, "issue": done}})
    issue = await tracker.transition_issue("ENG-12", "s-2")
    assert issue.state.category is StateCategory.DONE
    assert calls == [("UpdateIssue", {"id": "ENG-12", "input": {"stateId": "s-2"}})]


# The comments.


def comment_node(id_: str, created_at: str, user: dict[str, Any] | None) -> dict[str, Any]:
    return {"id": id_, "body": f"body {id_}", "createdAt": created_at, "user": user}


async def test_list_comments_follows_the_cursor_and_sorts_oldest_first() -> None:
    ada = {"id": "u-1", "name": "Ada", "email": None}
    pages = {
        None: {
            "nodes": [comment_node("c-3", "2026-03-03T00:00:00.000Z", ada)],
            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
        },
        "c1": {
            "nodes": [
                comment_node("c-1", "2026-03-01T00:00:00.000Z", None),
                comment_node("c-2", "2026-03-02T00:00:00.000Z", ada),
            ],
            "pageInfo": {"hasNextPage": False, "endCursor": None},
        },
    }
    tracker, calls = linear(
        IssueComments=lambda variables: {"issue": {"comments": pages[variables["after"]]}}
    )
    comments = await tracker.list_comments("ENG-12")
    assert [comment.id for comment in comments] == ["c-1", "c-2", "c-3"]
    assert comments[0].author is None
    assert comments[1].author is not None
    assert comments[1].author.name == "Ada"
    assert [variables["after"] for _, variables in calls] == [None, "c1"]
    assert calls[0][1]["id"] == "ENG-12"


async def test_list_comments_of_a_missing_issue() -> None:
    tracker, _ = linear(IssueComments=lambda _: {"issue": None})
    with pytest.raises(NotFoundError):
        await tracker.list_comments("ENG-99")


async def test_add_comment() -> None:
    node = comment_node("c-1", "2026-03-01T00:00:00.000Z", {"id": "u-1", "name": "Ada"})
    tracker, calls = linear(
        CreateComment=lambda _: {"commentCreate": {"success": True, "comment": node}}
    )
    comment = await tracker.add_comment("ENG-12", "Hello")
    assert comment.body == "body c-1"
    assert comment.created_at == datetime(2026, 3, 1, tzinfo=UTC)
    assert calls == [("CreateComment", {"input": {"issueId": "ENG-12", "body": "Hello"}})]


# The errors.


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("AUTHENTICATION_ERROR", AuthenticationError),
        ("FORBIDDEN", AuthenticationError),
        ("RATELIMITED", RateLimitError),
        ("INVALID_INPUT", InvalidRequestError),
    ],
)
async def test_graphql_errors_map_to_errors(
    status: int, code: str, error: type[TrackerError]
) -> None:
    tracker, _ = linear(Viewer=lambda _: failing(status, code))
    with pytest.raises(error) as raised:
        await tracker.get_current_user()
    assert raised.value.status == status


async def test_the_error_type_is_read_too() -> None:
    response = httpx2.Response(
        400, json={"errors": [{"message": "x", "extensions": {"type": "authentication error"}}]}
    )
    tracker, _ = linear(Viewer=lambda _: response)
    with pytest.raises(AuthenticationError):
        await tracker.get_current_user()


@pytest.mark.parametrize("status", [200, 400])
async def test_entity_not_found_is_not_found(status: int) -> None:
    response = failing(status, "INVALID_INPUT", "Entity not found: Issue")
    tracker, _ = linear(GetIssue=lambda _: response)
    with pytest.raises(NotFoundError):
        await tracker.get_issue("ENG-99")


async def test_a_rate_limit_carries_the_wait() -> None:
    response = httpx2.Response(
        400,
        headers={"Retry-After": "12"},
        json={"errors": [{"message": "slow", "extensions": {"code": "RATELIMITED"}}]},
    )
    tracker, _ = linear(Viewer=lambda _: response)
    with pytest.raises(RateLimitError) as raised:
        await tracker.get_current_user()
    assert raised.value.retry_after == 12


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, AuthenticationError),
        (429, RateLimitError),
        (400, InvalidRequestError),
        (502, TrackerUnavailableError),
    ],
)
async def test_a_status_without_graphql_errors_falls_back_to_the_status(
    status: int, error: type[Exception]
) -> None:
    tracker, _ = linear(Viewer=lambda _: httpx2.Response(status, text="no"))
    with pytest.raises(error):
        await tracker.get_current_user()


async def test_an_answer_without_data_is_unavailable() -> None:
    tracker, _ = linear(Viewer=lambda _: httpx2.Response(200, json={}))
    with pytest.raises(TrackerUnavailableError):
        await tracker.get_current_user()


async def test_a_transport_error_is_unavailable() -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    client = httpx2.AsyncClient(
        base_url="https://api.linear.app", transport=httpx2.MockTransport(fail)
    )
    with pytest.raises(TrackerUnavailableError):
        await LinearTracker(api_key="key", client=client).get_current_user()
