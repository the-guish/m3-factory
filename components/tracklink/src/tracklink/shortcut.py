"""``ShortcutTracker``: the Shortcut REST API v3.

A project is a team (a "group"), an issue is a story, and a state is a workflow state. A story
carries ids alone for its state and its owners, so the tracker loads the workflows and the
members once, when it first needs them, and keeps them for its life.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2

from tracklink.base import DEFAULT_TIMEOUT, IssueTracker
from tracklink.errors import (
    InvalidRequestError,
    NotFoundError,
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

_API = "/api/v3"
_PAGE_SIZE_MAX = 25
_KEY_PREFIX = "sc-"

_CATEGORY_OF_TYPE = {
    "backlog": StateCategory.TODO,
    "unstarted": StateCategory.TODO,
    "started": StateCategory.IN_PROGRESS,
    "done": StateCategory.DONE,
}

_OPERATOR_OF_CATEGORY = {
    StateCategory.TODO: "is:unstarted",
    StateCategory.IN_PROGRESS: "is:started",
    StateCategory.DONE: "is:done",
}


class ShortcutTracker(IssueTracker):
    """Shortcut, reached with an API token.

    A story's id is an integer, and its key is ``sc-<id>``. Every method that takes an issue's id
    takes the key too, in either case.
    """

    name = "shortcut"

    def __init__(
        self,
        *,
        api_token: str | None = None,
        base_url: str = "https://api.app.shortcut.com",
        client: httpx2.AsyncClient | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        if client is None and not api_token:
            raise ValueError("ShortcutTracker needs an api_token, or a client")
        super().__init__(
            base_url=base_url,
            headers={"Shortcut-Token": api_token or "", "Content-Type": "application/json"},
            client=client,
            timeout=timeout,
        )
        self._workflows: list[dict[str, Any]] | None = None
        self._states: dict[int, IssueState] = {}
        self._members: dict[str, dict[str, Any]] | None = None

    # The interface.

    async def get_current_user(self) -> User:
        """The member that owns the token."""
        data = _as_dict(await self._request("GET", f"{_API}/member"))
        try:
            return _user(data)
        except (KeyError, TypeError) as error:
            raise _unexpected("the member") from error

    async def list_projects(self) -> Sequence[Project]:
        """The teams that are not archived."""
        try:
            return [
                Project(id=str(group["id"]), name=group["name"])
                for group in await self._groups()
                if not group.get("archived")
            ]
        except (KeyError, TypeError) as error:
            raise _unexpected("the teams") from error

    async def list_states(self, project_id: str) -> Sequence[IssueState]:
        """The states of the team's workflows, workflow by workflow, in their order.

        A team with no workflow of its own takes every workflow of the workspace.
        """
        group = _as_dict(await self._request("GET", f"{_API}/groups/{project_id}"))
        workflows = await self._load_workflows()
        wanted = {int(i) for i in group.get("workflow_ids") or []}
        chosen = [w for w in workflows if w["id"] in wanted] if wanted else workflows
        return [self._state_of(state) for workflow in chosen for state in _ordered(workflow)]

    async def get_issue(self, issue_id: str) -> Issue:
        """The story."""
        return await self._story(await self._get_story(issue_id))

    async def search_issues(self, query: IssueQuery, cursor: str | None = None) -> Page[Issue]:
        """A page of the stories that match.

        The query becomes Shortcut's search operators: ``team:`` for the project, ``owner:`` for
        the assignee, ``is:unstarted``, ``is:started`` or ``is:done`` for the category, and the
        text in quotes. Shortcut has no cancelled type, so that category gives an empty page with
        no request. The search takes no sort: the stories come in Shortcut's own order, and the
        ``Page`` does not promise the most recently updated first. A query with no filter searches
        ``is:story``, as Shortcut refuses an empty query. Quotes in the text are dropped.
        """
        if query.state_category is StateCategory.CANCELLED:
            return Page(items=())
        parts: list[str] = []
        if query.project_id is not None:
            parts.append(f"team:{await self._group_mention(query.project_id)}")
        if query.assignee_id is not None:
            parts.append(f"owner:{await self._member_mention(query.assignee_id)}")
        if query.state_category is not None:
            parts.append(_OPERATOR_OF_CATEGORY[query.state_category])
        if query.text:
            parts.append('"' + query.text.replace('"', " ").strip() + '"')
        params: dict[str, Any] = {
            "query": " ".join(parts) or "is:story",
            "page_size": max(1, min(query.limit, _PAGE_SIZE_MAX)),
        }
        if cursor is not None:
            params["next"] = cursor
        data = _as_dict(await self._request("GET", f"{_API}/search/stories", params=params))
        stories = data.get("data")
        if not isinstance(stories, list):
            raise _unexpected("the search")
        items = tuple([await self._story(story) for story in stories])
        return Page(items=items, next_cursor=_next_token(data.get("next")))

    async def create_issue(self, issue: IssueCreate) -> Issue:
        """Creates the story in the team.

        With no state, the story takes the default state of the team's first workflow.
        """
        state_id = issue.state_id
        if state_id is None:
            state_id = str(await self._default_state_id(issue.project_id))
        body: dict[str, Any] = {
            "name": issue.title,
            "group_id": issue.project_id,
            "workflow_state_id": _number(state_id),
        }
        if issue.description is not None:
            body["description"] = issue.description
        if issue.assignee_id is not None:
            body["owner_ids"] = [issue.assignee_id]
        if issue.labels:
            body["labels"] = [{"name": label} for label in issue.labels]
        story = await self._request("POST", f"{_API}/stories", json=body)
        return await self._story(_as_dict(story))

    async def update_issue(self, issue_id: str, update: IssueUpdate) -> Issue:
        """Changes the fields the update sets."""
        body: dict[str, Any] = {}
        if update.title is not None:
            body["name"] = update.title
        if update.description is not None:
            body["description"] = update.description
        if update.assignee_id is not None:
            body["owner_ids"] = [update.assignee_id]
        if update.unassign:
            body["owner_ids"] = []
        if update.labels is not None:
            body["labels"] = [{"name": label} for label in update.labels]
        if not body:
            return await self.get_issue(issue_id)
        story = await self._request("PUT", f"{_API}/stories/{_story_number(issue_id)}", json=body)
        return await self._story(_as_dict(story))

    async def transition_issue(self, issue_id: str, state_id: str) -> Issue:
        """Moves the story to the workflow state."""
        body = {"workflow_state_id": _number(state_id)}
        story = await self._request("PUT", f"{_API}/stories/{_story_number(issue_id)}", json=body)
        return await self._story(_as_dict(story))

    async def list_comments(self, issue_id: str) -> Sequence[Comment]:
        """The story's comments that are not deleted, the oldest first."""
        story = await self._get_story(issue_id)
        comments = story.get("comments") or []
        if not isinstance(comments, list):
            raise _unexpected("the comments")
        live = [c for c in comments if isinstance(c, dict) and not c.get("deleted")]
        live.sort(key=lambda c: _when(c, "created_at"))
        return [await self._comment(c) for c in live]

    async def add_comment(self, issue_id: str, body: str) -> Comment:
        """Adds the comment to the story."""
        path = f"{_API}/stories/{_story_number(issue_id)}/comments"
        comment = await self._request("POST", path, json={"text": body})
        return await self._comment(_as_dict(comment))

    # The loads.

    async def _groups(self) -> list[dict[str, Any]]:
        return _as_list(await self._request("GET", f"{_API}/groups"))

    async def _load_workflows(self) -> list[dict[str, Any]]:
        if self._workflows is None:
            workflows = _as_list(await self._request("GET", f"{_API}/workflows"))
            try:
                for workflow in workflows:
                    for state in workflow["states"]:
                        self._states[int(state["id"])] = self._state_of(state)
                    workflow["id"] = int(workflow["id"])
            except (KeyError, TypeError, ValueError) as error:
                raise _unexpected("the workflows") from error
            self._workflows = workflows
        return self._workflows

    async def _load_members(self) -> dict[str, dict[str, Any]]:
        if self._members is None:
            members = _as_list(await self._request("GET", f"{_API}/members"))
            try:
                self._members = {str(member["id"]): member for member in members}
            except KeyError as error:
                raise _unexpected("the members") from error
        return self._members

    async def _default_state_id(self, project_id: str) -> int:
        group = _as_dict(await self._request("GET", f"{_API}/groups/{project_id}"))
        workflows = await self._load_workflows()
        wanted = [int(i) for i in group.get("workflow_ids") or []]
        chosen = [w for w in workflows if w["id"] in wanted] if wanted else workflows
        for workflow in chosen:
            default = workflow.get("default_state_id")
            if default is not None:
                return int(default)
            states = _ordered(workflow)
            if states:
                return int(states[0]["id"])
        raise InvalidRequestError(f"{self.name}: no workflow state for the new story")

    async def _group_mention(self, project_id: str) -> str:
        for group in await self._groups():
            if str(group.get("id")) == project_id and group.get("mention_name"):
                return str(group["mention_name"])
        raise NotFoundError(f"{self.name}: no team {project_id}")

    async def _member_mention(self, user_id: str) -> str:
        member = (await self._load_members()).get(user_id)
        mention = member.get("profile", {}).get("mention_name") if member else None
        if not mention:
            raise NotFoundError(f"{self.name}: no member {user_id}")
        return str(mention)

    # The mapping.

    async def _get_story(self, issue_id: str) -> dict[str, Any]:
        path = f"{_API}/stories/{_story_number(issue_id)}"
        return _as_dict(await self._request("GET", path))

    def _state_of(self, state: Mapping[str, Any]) -> IssueState:
        try:
            category = _CATEGORY_OF_TYPE[state["type"]]
            return IssueState(id=str(state["id"]), name=state["name"], category=category)
        except (KeyError, TypeError) as error:
            raise _unexpected("a workflow state") from error

    async def _user_by_id(self, member_id: str) -> User:
        member = (await self._load_members()).get(member_id)
        if member is None:
            return User(id=member_id, name=member_id)
        try:
            return _user(member)
        except (KeyError, TypeError) as error:
            raise _unexpected("a member") from error

    async def _story(self, story: dict[str, Any]) -> Issue:
        try:
            state_id = int(story["workflow_state_id"])
            if state_id not in self._states:
                self._workflows = None
                await self._load_workflows()
            state = self._states[state_id]
            owners = story.get("owner_ids") or []
            assignee = await self._user_by_id(str(owners[0])) if owners else None
            return Issue(
                id=str(story["id"]),
                key=f"{_KEY_PREFIX}{story['id']}",
                title=story["name"],
                description=story.get("description") or "",
                state=state,
                project_id=str(story.get("group_id") or ""),
                url=story["app_url"],
                created_at=_when(story, "created_at"),
                updated_at=_when(story, "updated_at"),
                assignee=assignee,
                labels=tuple(label["name"] for label in story.get("labels") or []),
                raw=story,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise _unexpected("a story") from error

    async def _comment(self, comment: dict[str, Any]) -> Comment:
        try:
            author_id = comment.get("author_id")
            return Comment(
                id=str(comment["id"]),
                body=comment.get("text") or "",
                created_at=_when(comment, "created_at"),
                author=await self._user_by_id(str(author_id)) if author_id else None,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise _unexpected("a comment") from error


def _story_number(issue_id: str) -> int:
    text = issue_id.strip().lower().removeprefix(_KEY_PREFIX)
    if not text.isdigit():
        raise InvalidRequestError(f"shortcut: {issue_id!r} is not a story id or key")
    return int(text)


def _number(state_id: str) -> int:
    if not state_id.strip().isdigit():
        raise InvalidRequestError(f"shortcut: {state_id!r} is not a workflow state id")
    return int(state_id)


def _ordered(workflow: Mapping[str, Any]) -> list[dict[str, Any]]:
    return sorted(workflow.get("states") or [], key=lambda state: state.get("position", 0))


def _user(member: Mapping[str, Any]) -> User:
    profile = member.get("profile") or {}
    return User(
        id=str(member["id"]),
        name=profile.get("name") or member["name"],
        email=profile.get("email_address"),
    )


def _when(data: Mapping[str, Any], field: str) -> datetime:
    return datetime.fromisoformat(data[field])


def _next_token(next_path: object) -> str | None:
    if not isinstance(next_path, str) or not next_path:
        return None
    tokens = parse_qs(urlparse(next_path).query).get("next")
    return tokens[0] if tokens else None


def _as_dict(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise _unexpected("the answer")
    return data


def _as_list(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise _unexpected("the answer")
    return data


def _unexpected(what: str) -> TrackerUnavailableError:
    return TrackerUnavailableError(f"shortcut: unexpected shape of {what}")
