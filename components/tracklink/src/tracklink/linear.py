"""``LinearTracker``: Linear's GraphQL API.

A project is a team, and an issue's key is its identifier, such as ``ENG-12``. Linear takes either
the id or the identifier wherever a method here takes an issue's id.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import httpx2

from tracklink.base import DEFAULT_TIMEOUT, IssueTracker, raise_for_status, retry_after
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
    StateCategory,
    User,
)

_MAX_PAGE = 250

_CATEGORIES = {
    "triage": StateCategory.TODO,
    "backlog": StateCategory.TODO,
    "unstarted": StateCategory.TODO,
    "started": StateCategory.IN_PROGRESS,
    "completed": StateCategory.DONE,
    "canceled": StateCategory.CANCELLED,
}

_TYPES = {
    category: [type_ for type_, of in _CATEGORIES.items() if of is category]
    for category in StateCategory
}

_ISSUE_FIELDS = """
fragment IssueFields on Issue {
  id identifier title description url createdAt updatedAt
  state { id name type }
  assignee { id name email }
  labels { nodes { name } }
  team { id }
}
"""

_PAGE_INFO = "pageInfo { hasNextPage endCursor }"

_VIEWER = "query Viewer { viewer { id name email } }"

_TEAMS = f"""
query Teams($after: String) {{
  teams(first: 100, after: $after) {{ nodes {{ id name key }} {_PAGE_INFO} }}
}}
"""

_TEAM_STATES = """
query TeamStates($id: String!) {
  team(id: $id) { states { nodes { id name type position } } }
}
"""

_GET_ISSUE = (
    """
query GetIssue($id: String!) { issue(id: $id) { ...IssueFields } }
"""
    + _ISSUE_FIELDS
)

_SEARCH_ISSUES = (
    f"""
query SearchIssues($filter: IssueFilter, $first: Int!, $after: String) {{
  issues(filter: $filter, first: $first, after: $after, orderBy: updatedAt) {{
    nodes {{ ...IssueFields }} {_PAGE_INFO}
  }}
}}
"""
    + _ISSUE_FIELDS
)

_ISSUE_LABELS = """
query IssueLabels($filter: IssueLabelFilter!) {
  issueLabels(filter: $filter, first: 250) { nodes { id name team { id } } }
}
"""

_CREATE_ISSUE = (
    """
mutation CreateIssue($input: IssueCreateInput!) {
  issueCreate(input: $input) { success issue { ...IssueFields } }
}
"""
    + _ISSUE_FIELDS
)

_UPDATE_ISSUE = (
    """
mutation UpdateIssue($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success issue { ...IssueFields } }
}
"""
    + _ISSUE_FIELDS
)

_COMMENT_FIELDS = "id body createdAt user { id name email }"

_ISSUE_COMMENTS = f"""
query IssueComments($id: String!, $first: Int!, $after: String) {{
  issue(id: $id) {{
    comments(first: $first, after: $after, orderBy: createdAt) {{
      nodes {{ {_COMMENT_FIELDS} }} {_PAGE_INFO}
    }}
  }}
}}
"""

_CREATE_COMMENT = f"""
mutation CreateComment($input: CommentCreateInput!) {{
  commentCreate(input: $input) {{ success comment {{ {_COMMENT_FIELDS} }} }}
}}
"""


class LinearTracker(IssueTracker):
    """Linear, through its GraphQL API.

    ``api_key`` is a personal API key, and ``access_token`` an OAuth token. Without a ``client``,
    exactly one of them is required.
    """

    name = "linear"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        access_token: str | None = None,
        base_url: str = "https://api.linear.app",
        client: httpx2.AsyncClient | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        headers: dict[str, str] = {}
        if client is None:
            if (api_key is None) == (access_token is None):
                raise ValueError("give exactly one of api_key and access_token")
            headers["Authorization"] = api_key if api_key is not None else f"Bearer {access_token}"
        super().__init__(base_url=base_url, headers=headers, client=client, timeout=timeout)

    # The interface.

    async def get_current_user(self) -> User:
        data = await self._graphql(_VIEWER)
        return _user(_dig(data, "viewer"))

    async def list_projects(self) -> Sequence[Project]:
        projects: list[Project] = []
        after: str | None = None
        while True:
            data = await self._graphql(_TEAMS, {"after": after})
            connection = _dig(data, "teams")
            projects.extend(_project(node) for node in _dig(connection, "nodes"))
            after = _next_cursor(connection)
            if after is None:
                return projects

    async def list_states(self, project_id: str) -> Sequence[IssueState]:
        data = await self._graphql(_TEAM_STATES, {"id": project_id})
        team = _dig(data, "team")
        if team is None:
            raise NotFoundError(f"linear: no team {project_id}")
        nodes = sorted(_dig(team, "states", "nodes"), key=lambda node: _dig(node, "position"))
        return [_state(node) for node in nodes]

    async def get_issue(self, issue_id: str) -> Issue:
        data = await self._graphql(_GET_ISSUE, {"id": issue_id})
        node = _dig(data, "issue")
        if node is None:
            raise NotFoundError(f"linear: no issue {issue_id}")
        return _issue(node)

    async def search_issues(self, query: IssueQuery, cursor: str | None = None) -> Page[Issue]:
        variables = {
            "filter": _filter(query),
            "first": min(max(query.limit, 1), _MAX_PAGE),
            "after": cursor,
        }
        data = await self._graphql(_SEARCH_ISSUES, variables)
        connection = _dig(data, "issues")
        items = tuple(_issue(node) for node in _dig(connection, "nodes"))
        return Page(items, _next_cursor(connection))

    async def create_issue(self, issue: IssueCreate) -> Issue:
        fields: dict[str, Any] = {"teamId": issue.project_id, "title": issue.title}
        if issue.description is not None:
            fields["description"] = issue.description
        if issue.assignee_id is not None:
            fields["assigneeId"] = issue.assignee_id
        if issue.state_id is not None:
            fields["stateId"] = issue.state_id
        if issue.labels:
            fields["labelIds"] = await self._label_ids(issue.project_id, issue.labels)
        data = await self._graphql(_CREATE_ISSUE, {"input": fields})
        return _issue(_payload(data, "issueCreate", "issue"))

    async def update_issue(self, issue_id: str, update: IssueUpdate) -> Issue:
        fields: dict[str, Any] = {}
        if update.title is not None:
            fields["title"] = update.title
        if update.description is not None:
            fields["description"] = update.description
        if update.unassign:
            fields["assigneeId"] = None
        elif update.assignee_id is not None:
            fields["assigneeId"] = update.assignee_id
        if update.labels is not None:
            team_id = (await self.get_issue(issue_id)).project_id
            fields["labelIds"] = await self._label_ids(team_id, update.labels)
        if not fields:
            return await self.get_issue(issue_id)
        return await self._update(issue_id, fields)

    async def transition_issue(self, issue_id: str, state_id: str) -> Issue:
        return await self._update(issue_id, {"stateId": state_id})

    async def list_comments(self, issue_id: str) -> Sequence[Comment]:
        comments: list[Comment] = []
        after: str | None = None
        while True:
            variables = {"id": issue_id, "first": _MAX_PAGE, "after": after}
            data = await self._graphql(_ISSUE_COMMENTS, variables)
            issue = _dig(data, "issue")
            if issue is None:
                raise NotFoundError(f"linear: no issue {issue_id}")
            connection = _dig(issue, "comments")
            comments.extend(_comment(node) for node in _dig(connection, "nodes"))
            after = _next_cursor(connection)
            if after is None:
                return sorted(comments, key=lambda comment: comment.created_at)

    async def add_comment(self, issue_id: str, body: str) -> Comment:
        data = await self._graphql(_CREATE_COMMENT, {"input": {"issueId": issue_id, "body": body}})
        return _comment(_payload(data, "commentCreate", "comment"))

    # The plumbing.

    async def _graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> Any:
        """Sends the operation, and returns the answer's ``data``.

        Linear sends GraphQL errors with a status of ``200`` or of ``400``, so the body is read
        before the status is.
        """
        body = {"query": query, "variables": dict(variables or {})}
        try:
            response = await self._client.post("/graphql", json=body)
        except httpx2.HTTPError as error:
            raise TrackerUnavailableError(f"linear: {error}") from error
        try:
            answer: Any = response.json()
        except ValueError:
            answer = None
        if isinstance(answer, dict) and answer.get("errors"):
            raise _graphql_error(response, answer["errors"])
        raise_for_status(self.name, response)
        data = answer.get("data") if isinstance(answer, dict) else None
        if not isinstance(data, dict):
            raise TrackerUnavailableError("linear: the answer holds no data", status=200)
        return data

    async def _update(self, issue_id: str, fields: Mapping[str, Any]) -> Issue:
        data = await self._graphql(_UPDATE_ISSUE, {"id": issue_id, "input": dict(fields)})
        return _issue(_payload(data, "issueUpdate", "issue"))

    async def _label_ids(self, team_id: str, names: Sequence[str]) -> list[str]:
        """The ids of the labels of these names, among the team's labels and the workspace's."""
        if not names:
            return []
        label_filter = {
            "name": {"in": list(names)},
            "or": [{"team": {"id": {"eq": team_id}}}, {"team": {"null": True}}],
        }
        data = await self._graphql(_ISSUE_LABELS, {"filter": label_filter})
        by_name: dict[str, str] = {}
        for node in _dig(data, "issueLabels", "nodes"):
            team = _dig(node, "team")
            # A team's label wins over a workspace label of the same name.
            if team is not None or _dig(node, "name") not in by_name:
                by_name[_dig(node, "name")] = _dig(node, "id")
        for name in names:
            if name not in by_name:
                raise InvalidRequestError(f"linear: no label named {name!r}")
        return [by_name[name] for name in names]


# The GraphQL errors.


def _graphql_error(response: httpx2.Response, errors: object) -> TrackerError:
    first = errors[0] if isinstance(errors, list) and errors else None
    error: Mapping[str, Any] = first if isinstance(first, dict) else {}
    extensions = error.get("extensions")
    extensions = extensions if isinstance(extensions, dict) else {}
    message = str(error.get("message", "GraphQL error"))
    status = response.status_code
    text = f"linear: {message}"
    kind = f"{extensions.get('code', '')}{extensions.get('type', '')}"
    kind = kind.lower().replace("_", "").replace(" ", "")
    if "authentication" in kind or "forbidden" in kind:
        return AuthenticationError(text, status=status)
    if "ratelimit" in kind:
        return RateLimitError(text, status=status, retry_after=retry_after(response))
    if "notfound" in kind or "not found" in message.lower():
        return NotFoundError(text, status=status)
    return InvalidRequestError(text, status=status)


# The answers.


def _dig(node: Any, *path: str) -> Any:
    """The value at the path, or ``TrackerUnavailableError`` when the answer lacks it."""
    for step in path:
        if not isinstance(node, dict) or step not in node:
            raise TrackerUnavailableError(f"linear: the answer lacks {'.'.join(path)}")
        node = node[step]
    return node


def _payload(data: Any, operation: str, field: str) -> Any:
    """The object of a mutation's payload, or an error when the mutation did not succeed."""
    payload = _dig(data, operation)
    if not _dig(payload, "success"):
        raise InvalidRequestError(f"linear: {operation} did not succeed")
    node = _dig(payload, field)
    if node is None:
        raise TrackerUnavailableError(f"linear: {operation} returned no {field}")
    return node


def _next_cursor(connection: Any) -> str | None:
    info = _dig(connection, "pageInfo")
    if not _dig(info, "hasNextPage"):
        return None
    cursor = _dig(info, "endCursor")
    return str(cursor) if cursor is not None else None


def _date(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise TrackerUnavailableError(f"linear: {value!r} is not a date") from error


def _user(node: Any) -> User:
    return User(id=_dig(node, "id"), name=_dig(node, "name"), email=node.get("email"))


def _project(node: Any) -> Project:
    return Project(id=_dig(node, "id"), name=_dig(node, "name"), key=node.get("key"))


def _state(node: Any) -> IssueState:
    kind = _dig(node, "type")
    if kind not in _CATEGORIES:
        raise TrackerUnavailableError(f"linear: unknown state type {kind!r}")
    return IssueState(id=_dig(node, "id"), name=_dig(node, "name"), category=_CATEGORIES[kind])


def _issue(node: Any) -> Issue:
    assignee = _dig(node, "assignee")
    return Issue(
        id=_dig(node, "id"),
        key=_dig(node, "identifier"),
        title=_dig(node, "title"),
        description=_dig(node, "description") or "",
        state=_state(_dig(node, "state")),
        project_id=_dig(node, "team", "id"),
        url=_dig(node, "url"),
        created_at=_date(_dig(node, "createdAt")),
        updated_at=_date(_dig(node, "updatedAt")),
        assignee=_user(assignee) if assignee is not None else None,
        labels=tuple(_dig(label, "name") for label in _dig(node, "labels", "nodes")),
        raw=node,
    )


def _comment(node: Any) -> Comment:
    author = _dig(node, "user")
    return Comment(
        id=_dig(node, "id"),
        body=_dig(node, "body"),
        created_at=_date(_dig(node, "createdAt")),
        author=_user(author) if author is not None else None,
    )


# The search.


def _filter(query: IssueQuery) -> dict[str, Any]:
    issue_filter: dict[str, Any] = {}
    if query.project_id is not None:
        issue_filter["team"] = {"id": {"eq": query.project_id}}
    if query.assignee_id is not None:
        issue_filter["assignee"] = {"id": {"eq": query.assignee_id}}
    if query.state_category is not None:
        issue_filter["state"] = {"type": {"in": _TYPES[query.state_category]}}
    if query.text:
        issue_filter["or"] = [
            {"title": {"containsIgnoreCase": query.text}},
            {"description": {"containsIgnoreCase": query.text}},
        ]
    return issue_filter
