"""The lists of values of "+ Code Task": the repositories, their branches, the agents and models.

The console holds them in a TOML file, ``M3_FACTORY_CONSOLE_CATALOG_FILE``, and the UI offers
nothing else. The console checks a code task against them before it starts a run, so a request
made by hand gets no other repository, branch, agent or model either.

```toml
time_limits = [30, 60, 120, 240]   # minutes; 60 is the default when listed, or the first

[[repositories]]
name = "acme/web"
branches = ["main", "release/1.x"]  # the first is the default

[[agents]]
harness = "nvidia.fabric.claude"    # the id of the harness's Fabric adapter
label = "Claude Code"
efforts = ["low", "medium", "high"] # the harness's own effort values; none for OpenCode

[[agents.models]]
provider = "anthropic"
model = "claude-opus-5-5"
label = "Claude Opus 5.5"
```

The worker's settings hold what it can run: its repositories, its harnesses and their model
providers. The catalog offers a part of that, and the worker refuses what it lacks.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

_REPOSITORY = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
_BRANCH = r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$"
_Word = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

DEFAULT_TIME_LIMITS = (30, 60, 120, 240)
"""The time limits of a code task, in minutes, without a list in the file."""

MIN_TIME_LIMIT = 5
"""The shortest time limit, in minutes. A code task keeps its last minute for its drafts."""

MAX_TIME_LIMIT = 24 * 60


class CatalogError(ValueError):
    """The catalog's file is missing, is not TOML, or holds a wrong list."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Repository(_Frozen):
    name: Annotated[str, StringConstraints(pattern=_REPOSITORY)]
    """The repository on GitHub, as ``owner/name``."""
    branches: Annotated[
        tuple[Annotated[str, StringConstraints(pattern=_BRANCH)], ...], Field(min_length=1)
    ]
    """The branches a code task may start from. The first is the default."""


class Model(_Frozen):
    provider: _Word
    model: _Word
    label: _Word | None = None


class Agent(_Frozen):
    harness: _Word
    """The id of the harness's Fabric adapter, such as ``nvidia.fabric.claude``."""
    label: _Word | None = None
    efforts: tuple[_Word, ...] = ()
    """The harness's own effort values. A task may leave the harness its default."""
    models: Annotated[tuple[Model, ...], Field(min_length=1)]


class Catalog(_Frozen):
    time_limits: Annotated[
        tuple[Annotated[int, Field(ge=MIN_TIME_LIMIT, le=MAX_TIME_LIMIT)], ...],
        Field(min_length=1),
    ] = DEFAULT_TIME_LIMITS
    repositories: tuple[Repository, ...] = ()
    agents: tuple[Agent, ...] = ()

    @model_validator(mode="after")
    def _each_once(self) -> Self:
        for kind, names in (
            ("repository", [r.name for r in self.repositories]),
            ("harness", [a.harness for a in self.agents]),
        ):
            twice = sorted({n for n in names if names.count(n) > 1})
            if twice:
                raise ValueError(f"the {kind} {twice[0]} is listed twice")
        return self

    @property
    def configured(self) -> bool:
        """Whether a code task has a repository and an agent to choose."""
        return bool(self.repositories and self.agents)

    @classmethod
    def from_file(cls, path: Path) -> Catalog:
        try:
            data = tomllib.loads(path.read_text())
        except OSError as e:
            raise CatalogError(f"cannot be read: {e.strerror}") from None
        except tomllib.TOMLDecodeError as e:
            raise CatalogError(f"not TOML: {e}") from None
        try:
            return cls.model_validate(data)
        except ValidationError as e:
            raise CatalogError(issues(e)) from None

    def repository(self, name: str) -> Repository | None:
        return next((r for r in self.repositories if r.name == name), None)

    def agent(self, harness: str) -> Agent | None:
        return next((a for a in self.agents if a.harness == harness), None)

    def options(self) -> dict[str, Any]:
        """The lists, as ``GET /api/code-task/options`` answers them."""
        return self.model_dump(mode="json")


def issues(error: ValidationError) -> str:
    """Each wrong field with what is wrong with it, without the values."""
    return "; ".join(
        f"{'.'.join(str(part) for part in issue['loc']) or 'the whole'}: {issue['msg']}"
        for issue in error.errors(include_url=False, include_input=False)
    )
