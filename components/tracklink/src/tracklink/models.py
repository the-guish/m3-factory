"""The models that every tracker returns and takes.

The models are frozen dataclasses. Each tracker maps its own objects onto them:

| tracklink | Jira | Shortcut | Linear |
|---|---|---|---|
| ``Project`` | a project | a team (a "group") | a team |
| ``Issue`` | an issue | a story | an issue |
| ``IssueState`` | a status | a workflow state | a workflow state |
| ``Comment`` | a comment | a story comment | a comment |
| ``User`` | a user | a member | a user |

``Issue.key`` holds what a person reads: ``ABC-12`` in Jira and Linear, ``sc-12`` in Shortcut.
``Issue.id`` holds what the tracker's API takes. Every method that takes an issue's id also takes
its key.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class StateCategory(StrEnum):
    """What a state means, whatever the tracker names it.

    | category | Jira status category | Shortcut state type | Linear state type |
    |---|---|---|---|
    | ``todo`` | ``new`` | ``backlog``, ``unstarted`` | ``triage``, ``backlog``, ``unstarted`` |
    | ``in_progress`` | ``indeterminate`` | ``started`` | ``started`` |
    | ``done`` | ``done`` | ``done`` | ``completed`` |
    | ``cancelled`` | (none) | (none) | ``canceled`` |
    """

    TODO = "todo"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class User:
    id: str
    name: str
    email: str | None = None


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    key: str | None = None
    """Jira's project key, or Linear's team key. Shortcut's teams have none."""


@dataclass(frozen=True)
class IssueState:
    id: str
    name: str
    category: StateCategory


@dataclass(frozen=True)
class Issue:
    id: str
    key: str
    title: str
    description: str
    """Plain text, or Markdown where the tracker keeps Markdown. Empty when the issue has none."""
    state: IssueState
    project_id: str
    url: str
    created_at: datetime
    updated_at: datetime
    assignee: User | None = None
    labels: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)
    """The tracker's own object, for what the model does not carry."""


@dataclass(frozen=True)
class Comment:
    id: str
    body: str
    created_at: datetime
    author: User | None = None


@dataclass(frozen=True)
class IssueCreate:
    project_id: str
    title: str
    description: str | None = None
    assignee_id: str | None = None
    labels: tuple[str, ...] = ()
    state_id: str | None = None
    """The state of the new issue. ``None`` takes the project's default state."""


@dataclass(frozen=True)
class IssueUpdate:
    """The fields to change. A field left ``None`` keeps its value."""

    title: str | None = None
    description: str | None = None
    assignee_id: str | None = None
    labels: tuple[str, ...] | None = None
    """The issue's labels, all of them: the update replaces the list."""
    unassign: bool = False
    """``True`` removes the assignee. It cannot go with ``assignee_id``."""

    def __post_init__(self) -> None:
        if self.unassign and self.assignee_id is not None:
            raise ValueError("an update cannot both set and remove the assignee")


@dataclass(frozen=True)
class IssueQuery:
    """A search for issues. The filters that are set must all hold."""

    project_id: str | None = None
    text: str | None = None
    """Words to find in the title or the description."""
    assignee_id: str | None = None
    state_category: StateCategory | None = None
    limit: int = 50
    """The most issues on one page. A tracker may return fewer."""


@dataclass(frozen=True)
class Page[T]:
    items: tuple[T, ...]
    next_cursor: str | None = None
    """What gives the next page to the same search. ``None`` on the last page."""
