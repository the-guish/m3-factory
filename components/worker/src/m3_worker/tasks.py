"""A code task: what an admin asks of a coding agent, as the task's inputs hold it.

The harness and the model keep NeMo Fabric's own names. ``harness.adapter_id`` names the
harness, and ``harness.settings.reasoning_effort`` its effort
(docs/architecture/components.md, "A code task").
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from m3_core import M3Error

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TaskRefusedError(M3Error):
    """The task cannot run as it is asked. The message becomes the task's error."""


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


class CodeTask(_Frozen):
    """The inputs of a task of the kind ``code``."""

    kind: Literal["code"]
    repository: _Name
    """The repository on GitHub, as ``owner/name``."""
    base_branch: _Name
    prompt: Annotated[str, StringConstraints(min_length=1)]
    harness: Harness
    model: Model

    @classmethod
    def from_inputs(cls, inputs: object) -> CodeTask:
        """The code task these inputs hold. A wrong field raises ``TaskRefusedError``."""
        try:
            return cls.model_validate(inputs)
        except ValidationError as error:
            raise TaskRefusedError(f"the task's inputs are refused: {issues(error)}") from None


def issues(error: ValidationError) -> str:
    """Each wrong field with what is wrong with it, without the values."""
    return "; ".join(
        f"{'.'.join(str(part) for part in issue['loc']) or 'the whole'}: {issue['msg']}"
        for issue in error.errors(include_url=False, include_input=False)
    )
