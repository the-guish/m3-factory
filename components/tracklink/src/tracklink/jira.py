"""``JiraTracker``: Jira Cloud, REST API v3."""

from __future__ import annotations

import base64
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx2

from tracklink.base import DEFAULT_TIMEOUT, IssueTracker
from tracklink.errors import InvalidRequestError, TrackerUnavailableError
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

ISSUE_FIELDS = (
    "summary",
    "description",
    "status",
    "assignee",
    "labels",
    "project",
    "created",
    "updated",
)
"""The fields of an issue that tracklink asks Jira for."""

_PAGE_SIZE = 100

_CATEGORIES = {
    "new": StateCategory.TODO,
    "indeterminate": StateCategory.IN_PROGRESS,
    "done": StateCategory.DONE,
}

_JQL_CATEGORIES = {
    StateCategory.TODO: "To Do",
    StateCategory.IN_PROGRESS: "In Progress",
    StateCategory.DONE: "Done",
}


class JiraTracker(IssueTracker):
    """Jira Cloud, over REST API v3.

    It signs in with an Atlassian account's email and API token. A given client carries its own
    credentials. Jira asks for an issue type when it creates an issue: ``issue_type`` names it.
    """

    name = "jira"

    def __init__(
        self,
        *,
        base_url: str,
        email: str | None = None,
        api_token: str | None = None,
        client: httpx2.AsyncClient | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        issue_type: str = "Task",
    ) -> None:
        headers: dict[str, str] | None = None
        if client is None:
            if not email or not api_token:
                raise ValueError("JiraTracker needs an email and an api_token, or a client")
            token = base64.b64encode(f"{email}:{api_token}".encode()).decode("ascii")
            headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
        self._base_url = base_url.rstrip("/")
        self._issue_type = issue_type
        super().__init__(base_url=self._base_url, headers=headers, client=client, timeout=timeout)

    async def get_current_user(self) -> User:
        data = await self._request("GET", "/rest/api/3/myself")
        return _map("user", _user, data)

    async def list_projects(self) -> Sequence[Project]:
        projects: list[Project] = []
        start = 0
        while True:
            data = await self._request(
                "GET",
                "/rest/api/3/project/search",
                params={"startAt": start, "maxResults": 50},
            )
            page, last = _map("project page", _project_page, data)
            projects.extend(page)
            if last or not page:
                return projects
            start += len(page)

    async def list_states(self, project_id: str) -> Sequence[IssueState]:
        data = await self._request("GET", f"/rest/api/3/project/{_seg(project_id)}/statuses")
        return _map("status list", _status_list, data)

    async def get_issue(self, issue_id: str) -> Issue:
        data = await self._request(
            "GET",
            f"/rest/api/3/issue/{_seg(issue_id)}",
            params={"fields": ",".join(ISSUE_FIELDS)},
        )
        return self._issue(data)

    async def search_issues(self, query: IssueQuery, cursor: str | None = None) -> Page[Issue]:
        if query.state_category is StateCategory.CANCELLED:
            return Page(items=())
        body: dict[str, Any] = {
            "jql": _jql(query),
            "fields": list(ISSUE_FIELDS),
            "maxResults": query.limit,
        }
        if cursor is not None:
            body["nextPageToken"] = cursor
        data = await self._request("POST", "/rest/api/3/search/jql", json=body)
        issues, token = _map("search page", lambda d: (d["issues"], d.get("nextPageToken")), data)
        return Page(items=tuple(self._issue(i) for i in issues), next_cursor=token or None)

    async def create_issue(self, issue: IssueCreate) -> Issue:
        fields: dict[str, Any] = {
            "project": {"id": issue.project_id},
            "summary": issue.title,
            "issuetype": {"name": self._issue_type},
        }
        description = _adf_or_none(issue.description)
        if description is not None:
            fields["description"] = description
        if issue.assignee_id is not None:
            fields["assignee"] = {"accountId": issue.assignee_id}
        if issue.labels:
            fields["labels"] = list(issue.labels)
        data = await self._request("POST", "/rest/api/3/issue", json={"fields": fields})
        key = _map("created issue", lambda d: str(d["key"]), data)
        if issue.state_id is not None:
            await self._transition(key, issue.state_id)
        return await self.get_issue(key)

    async def update_issue(self, issue_id: str, update: IssueUpdate) -> Issue:
        fields: dict[str, Any] = {}
        if update.title is not None:
            fields["summary"] = update.title
        if update.description is not None:
            fields["description"] = _adf_or_none(update.description)
        if update.assignee_id is not None:
            fields["assignee"] = {"accountId": update.assignee_id}
        if update.unassign:
            fields["assignee"] = None
        if update.labels is not None:
            fields["labels"] = list(update.labels)
        if fields:
            await self._request(
                "PUT", f"/rest/api/3/issue/{_seg(issue_id)}", json={"fields": fields}
            )
        return await self.get_issue(issue_id)

    async def transition_issue(self, issue_id: str, state_id: str) -> Issue:
        await self._transition(issue_id, state_id)
        return await self.get_issue(issue_id)

    async def list_comments(self, issue_id: str) -> Sequence[Comment]:
        comments: list[Comment] = []
        start = 0
        while True:
            data = await self._request(
                "GET",
                f"/rest/api/3/issue/{_seg(issue_id)}/comment",
                params={"startAt": start, "maxResults": _PAGE_SIZE, "orderBy": "created"},
            )
            page, total = _map("comment page", _comment_page, data)
            comments.extend(page)
            start += len(page)
            if not page or start >= total:
                return comments

    async def add_comment(self, issue_id: str, body: str) -> Comment:
        data = await self._request(
            "POST",
            f"/rest/api/3/issue/{_seg(issue_id)}/comment",
            json={"body": _text_to_adf(body)},
        )
        return _map("comment", _comment, data)

    async def _transition(self, issue_id: str, state_id: str) -> None:
        path = f"/rest/api/3/issue/{_seg(issue_id)}/transitions"
        data = await self._request("GET", path)
        transitions = _map("transition list", lambda d: list(d["transitions"]), data)
        for transition in transitions:
            if _map("transition", lambda t: str(t["to"]["id"]), transition) == state_id:
                move = _map("transition", lambda t: str(t["id"]), transition)
                await self._request("POST", path, json={"transition": {"id": move}})
                return
        raise InvalidRequestError(
            f"jira: {issue_id} has no transition to the status {state_id}", status=400
        )

    def _issue(self, data: Any) -> Issue:
        return _map("issue", lambda d: _to_issue(d, self._base_url), data)


# The mapping of Jira's objects.


def _map[T](what: str, build: Callable[[Any], T], data: Any) -> T:
    """Builds ``what`` from Jira's answer, or raises ``TrackerUnavailableError`` if it is off."""
    try:
        return build(data)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        raise TrackerUnavailableError(f"jira: unexpected {what}: {error!r}") from error


def _seg(value: str) -> str:
    return quote(value, safe="")


def _user(data: Mapping[str, Any]) -> User:
    return User(
        id=str(data["accountId"]),
        name=str(data["displayName"]),
        email=data.get("emailAddress"),
    )


def _project(data: Mapping[str, Any]) -> Project:
    return Project(id=str(data["id"]), name=str(data["name"]), key=data.get("key"))


def _project_page(data: Mapping[str, Any]) -> tuple[list[Project], bool]:
    return [_project(p) for p in data["values"]], bool(data.get("isLast", True))


def _state(data: Mapping[str, Any]) -> IssueState:
    category = (data.get("statusCategory") or {}).get("key")
    return IssueState(
        id=str(data["id"]),
        name=str(data["name"]),
        category=_CATEGORIES.get(str(category), StateCategory.TODO),
    )


def _status_list(data: Sequence[Mapping[str, Any]]) -> list[IssueState]:
    states: dict[str, IssueState] = {}
    for issue_type in data:
        for status in issue_type["statuses"]:
            state = _state(status)
            states.setdefault(state.id, state)
    return list(states.values())


def _to_issue(data: Mapping[str, Any], base_url: str) -> Issue:
    fields = data["fields"]
    assignee = fields.get("assignee")
    key = str(data["key"])
    return Issue(
        id=str(data["id"]),
        key=key,
        title=str(fields["summary"]),
        description=_adf_to_text(fields.get("description")),
        state=_state(fields["status"]),
        project_id=str(fields["project"]["id"]),
        url=f"{base_url}/browse/{key}",
        created_at=_parse_date(fields["created"]),
        updated_at=_parse_date(fields["updated"]),
        assignee=_user(assignee) if assignee else None,
        labels=tuple(str(label) for label in fields.get("labels") or ()),
        raw=data,
    )


def _comment(data: Mapping[str, Any]) -> Comment:
    author = data.get("author")
    return Comment(
        id=str(data["id"]),
        body=_adf_to_text(data.get("body")),
        created_at=_parse_date(data["created"]),
        author=_user(author) if author else None,
    )


def _comment_page(data: Mapping[str, Any]) -> tuple[list[Comment], int]:
    comments = [_comment(c) for c in data["comments"]]
    return comments, int(data.get("total", len(comments)))


def _parse_date(value: str) -> datetime:
    """Parses Jira's ``2024-01-02T03:04:05.000+0000``. A date with no offset is UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# JQL.


def _jql_string(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    escaped = escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return f'"{escaped}"'


def _jql(query: IssueQuery) -> str:
    clauses: list[str] = []
    if query.project_id is not None:
        project = query.project_id
        clauses.append(f"project = {project if project.isdigit() else _jql_string(project)}")
    if query.text:
        clauses.append(f"text ~ {_jql_string(query.text)}")
    if query.assignee_id is not None:
        clauses.append(f"assignee = {_jql_string(query.assignee_id)}")
    if query.state_category is not None:
        clauses.append(f"statusCategory = {_jql_string(_JQL_CATEGORIES[query.state_category])}")
    where = " AND ".join(clauses)
    return f"{where} ORDER BY updated DESC".lstrip()


# Atlassian Document Format.


def _adf_or_none(text: str | None) -> dict[str, Any] | None:
    """The text as a document, or ``None`` for no text: Jira keeps no empty description."""
    if text is None or not text.strip():
        return None
    return _text_to_adf(text)


def _text_to_adf(text: str) -> dict[str, Any]:
    """A document of one paragraph per block of text, with a ``hardBreak`` at each line break."""
    blocks = re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").strip())
    paragraphs: list[dict[str, Any]] = []
    for block in blocks:
        if not block.strip():
            continue
        content: list[dict[str, Any]] = []
        for number, line in enumerate(block.split("\n")):
            if number:
                content.append({"type": "hardBreak"})
            if line:
                content.append({"type": "text", "text": line})
        paragraphs.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": paragraphs}


def _adf_to_text(node: Any) -> str:
    """The plain text of a document. A missing document is the empty text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    return _node_text(node)


def _node_text(node: Mapping[str, Any]) -> str:
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text", ""))
    if kind == "hardBreak":
        return "\n"
    children = [c for c in node.get("content") or () if isinstance(c, Mapping)]
    if not children:
        attrs = node.get("attrs") or {}
        return str(attrs.get("text") or attrs.get("url") or attrs.get("shortName") or "")
    texts = [_node_text(c) for c in children]
    if kind in ("paragraph", "heading", "codeBlock"):
        return "".join(texts)
    if kind == "listItem":
        return "\n".join(t for t in texts if t)
    if kind == "bulletList":
        return "\n".join(f"- {t}" for t in texts)
    if kind == "orderedList":
        first = int((node.get("attrs") or {}).get("order", 1))
        return "\n".join(f"{number}. {t}" for number, t in enumerate(texts, first))
    return "\n\n".join(t for t in texts if t)
