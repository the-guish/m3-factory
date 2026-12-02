"""The tasks of a coding agent, as a task's inputs hold them: a code task and a review task.

The harness and the model keep NeMo Fabric's own names. ``harness.adapter_id`` names the
harness, and ``harness.settings.reasoning_effort`` its effort
(docs/architecture/components.md, "The tasks").
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Self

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
    model_validator,
)

from m3_core import M3Error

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
    """The branch that the draft pull request goes into."""
    branch: Annotated[str, StringConstraints(pattern=_BRANCH)] | None = None
    """A branch on GitHub to continue, such as an earlier task's ``m3/task-<id>``.

    The agent then starts from that branch's head, and the worker pushes its commits back there,
    without force. Without it, the task makes a branch of its own from ``base_branch``.
    """

    @model_validator(mode="after")
    def _not_the_base(self) -> Self:
        if self.branch is not None and self.branch == self.base_branch:
            raise ValueError("branch names the base branch: a task continues another branch")
        return self

    @property
    def folder(self) -> str:
        """The folder of the repository's worktree, in a workspace."""
        return folder_of(self.name)


_AGENT = r"^m3-[A-Za-z0-9_-]{1,120}$"
"""An agent's name that the worker made: one folder name, the folder of its kept state."""


class SessionReference(_Frozen):
    """NeMo Fabric's ``SessionRef``: a harness's native session, as Fabric names it."""

    schema_version: Literal["fabric.session_ref/v1alpha1"]
    adapter_id: _Name
    session_id: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    """Opaque to the worker and to Fabric."""


class Session(_Frozen):
    """A harness's session that an earlier task left, as that task's result holds it.

    The session's state is kept in the worker's sandbox, under the agent's name. It is lost when
    the sandbox is made again, or the worker restarts, and another worker has none of it.
    """

    agent: Annotated[str, StringConstraints(pattern=_AGENT)]
    """The name of the agent whose kept state holds the session: Fabric's ``metadata.name``."""
    ref: SessionReference


class _Agent(_Frozen):
    """What every task of an agent holds: its harness, its model and its two executables, and
    the session that it resumes, when it resumes one."""

    harness: Harness
    model: Model
    prepare_env_exec: Executable | None = None
    """Sets the workspace up. What it makes stays there."""
    run_tests_exec: Executable | None = None
    """Runs the tests.

    The worker runs both before the agent of a code task, and a failure ends the task. The
    agent of a review runs them when it needs them: they are the pull request's own code.
    """
    session: Session | None = None
    """The session of an earlier task, which the harness resumes: the ``session`` of its result.

    The harness must be the session's, and its Fabric adapter must declare ``session_resume``.
    """

    @model_validator(mode="after")
    def _the_sessions_harness(self) -> Self:
        if self.session is not None and self.session.ref.adapter_id != self.harness.adapter_id:
            raise ValueError(
                "session.ref.adapter_id: the session is of another harness than harness.adapter_id"
            )
        return self


class CodeTask(_Agent):
    """The inputs of a task of the kind ``code``. It ends in a draft pull request."""

    kind: Literal["code"]
    repositories: Annotated[tuple[Repository, ...], Field(min_length=1)]
    prompt: Annotated[str, StringConstraints(min_length=1)]


MAX_PROMPT = 20_000
"""The longest question of a review task, in characters."""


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
