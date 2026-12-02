"""The tasks of a coding agent, as a task's inputs hold them: a code task and a review task.

The harness and the model keep NeMo Fabric's own names. ``harness.adapter_id`` names the
harness, and ``harness.settings.reasoning_effort`` its effort
(docs/architecture/components.md, "The tasks").
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)

from m3_core import M3Error, TaskBranch

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# What a shell and git take as one plain word: a repository, a branch, a path.
_REPOSITORY = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
_BRANCH = r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$"
_PULL_REQUEST = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([0-9]+)/?$"
)


class TaskRefusedError(M3Error):
    """The task cannot run as it is asked. The message becomes the task's error."""


class TaskFailedError(M3Error):
    """A step of the task's run failed. The message becomes the task's error."""


def _inside_the_workspace(path: str) -> str:
    parts = path.split("/")
    if path.startswith("/") or ".." in parts or "" in parts or path.startswith("-"):
        raise ValueError("expected a path inside the workspace, such as repo/scripts/test.sh")
    return path


Executable = Annotated[str, StringConstraints(min_length=1), AfterValidator(_inside_the_workspace)]
"""The path of an executable, from the workspace's folder."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class HarnessSettings(_Frozen):
    """The settings of a harness that a task chooses. The worker holds the others."""

    reasoning_effort: _Name | None = None
    """One of the harness's own effort values. Without it the harness keeps its default."""


class Harness(_Frozen):
    adapter_id: _Name
    """The id of the harness's Fabric adapter, such as ``nvidia.fabric.claude``."""
    settings: HarnessSettings = HarnessSettings()


class Model(_Frozen):
    provider: _Name
    model: _Name


class Repository(_Frozen):
    """A repository that the agent works on, from one of its branches."""

    name: Annotated[str, StringConstraints(pattern=_REPOSITORY)]
    """The repository on GitHub, as ``owner/name``."""
    base_branch: Annotated[str, StringConstraints(pattern=_BRANCH)]

    @property
    def folder(self) -> str:
        """The folder of the repository's worktree, in a workspace."""
        return folder_of(self.name)


class _Agent(_Frozen):
    """What every task of an agent holds: its harness, its model and its two executables."""

    harness: Harness
    model: Model
    prepare_env_exec: Executable | None = None
    """Sets the workspace up. What it makes stays there."""
    run_tests_exec: Executable | None = None
    """Runs the tests.

    The worker runs both before the agent of a code task, and a failure ends the task. The
    agent of a review runs them when it needs them: they are the pull request's own code.
    """


class CodeTask(_Agent):
    """The inputs of a task of the kind ``code``. It ends in a draft pull request."""

    kind: Literal["code"]
    repositories: Annotated[tuple[Repository, ...], Field(min_length=1)]
    branch: TaskBranch
    """The branch of the task's work, in each repository, such as ``m3/fix-login``. The worker
    starts it from the base branch, pushes it by force and opens its draft from it: a task
    that runs twice pushes over its first run's branch. ``m3_core.branches`` holds its rule."""
    prompt: Annotated[str, StringConstraints(min_length=1)]


MAX_PROMPT = 100_000
"""The longest question of a review task, in characters. A consolidation's brief holds every
reviewer's findings: four reviews at a high effort make some 30,000."""


def _a_schema(schema: dict[str, Any]) -> dict[str, Any]:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        raise ValueError(f"not a JSON Schema: {error.message}") from None
    return schema


class ReviewTask(_Agent):
    """The inputs of a task of the kind ``review``. Its result holds the review, or the answer
    to its question."""

    kind: Literal["review"]
    pull_request: Annotated[str, StringConstraints(pattern=_PULL_REQUEST.pattern)]
    """The pull request's link, as ``https://github.com/owner/name/pull/12``."""
    prompt: Annotated[str, StringConstraints(min_length=1, max_length=MAX_PROMPT)] | None = None
    """What the agent answers of the pull request, in place of a review of it."""
    answer_schema: Annotated[dict[str, Any], AfterValidator(_a_schema)] | None = None
    """A JSON Schema, of draft 2020-12, that the agent's answer fits. With one, the agent runs
    nothing of the pull request's, and the worker refuses an answer that does not fit."""

    @property
    def repository(self) -> str:
        return self._parts()[0]

    @property
    def number(self) -> int:
        return int(self._parts()[1])

    def _parts(self) -> tuple[str, str]:
        match = _PULL_REQUEST.match(self.pull_request)
        assert match is not None
        return match.group(1), match.group(2)


AgentTask = Annotated[CodeTask | ReviewTask, Field(discriminator="kind")]

_TASKS: TypeAdapter[CodeTask | ReviewTask] = TypeAdapter(AgentTask)


def folder_of(repository: str) -> str:
    """The folder of a repository's worktree, in a workspace: the repository's own name."""
    return repository.split("/", 1)[1]


def from_inputs(inputs: object) -> CodeTask | ReviewTask:
    """The task these inputs hold. A wrong field raises ``TaskRefusedError``."""
    try:
        return _TASKS.validate_python(inputs)
    except ValidationError as error:
        raise TaskRefusedError(f"the task's inputs are refused: {issues(error)}") from None


def issues(error: ValidationError) -> str:
    """Each wrong field with what is wrong with it, without the values."""
    return "; ".join(
        f"{'.'.join(str(part) for part in issue['loc']) or 'the whole'}: {issue['msg']}"
        for issue in error.errors(include_url=False, include_input=False)
    )
