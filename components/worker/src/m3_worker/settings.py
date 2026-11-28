"""The settings of the ``fabric-openshell`` runner, as its TOML file holds them.

``M3_FABRIC_OPENSHELL_SETTINGS_FILE`` names the file
(docs/architecture/components.md, "Settings").
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, JsonValue, StringConstraints, ValidationError

from m3_worker.tasks import _REPOSITORY, folder_of, issues

SETTINGS_VARIABLE = "M3_FABRIC_OPENSHELL_SETTINGS_FILE"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelAccess(_Frozen):
    """How a harness reaches the models of one provider from the sandbox."""

    api_key_env: str
    """The variable the harness reads its key from. The sandbox holds a placeholder there."""
    base_url: str | None = None


class HarnessSetup(_Frozen):
    """One harness that this worker runs."""

    settings: dict[str, JsonValue] = {}
    """The worker's own settings of the harness. A task's settings go over them."""
    models: dict[str, ModelAccess]
    """The access to each model provider, by the provider's name."""


class SandboxSetup(_Frozen):
    """The worker's sandbox."""

    image: str
    """The sandbox image, as a digest or a local image id. OpenShell takes no moving tag."""
    providers: tuple[str, ...] = ()
    """The gateway's providers that the sandbox gets: the models' and GitHub's."""
    task_discovery_paths: tuple[str, ...] = ()
    """Where the image keeps the descriptors of the adapters that no Python package installs."""


class GitHubAccess(_Frozen):
    """How git and the worker's API calls reach GitHub from the sandbox, through ``cred-proxy``."""

    url: str
    """The route of ``cred-proxy`` to github.com, such as ``https://cred-proxy/git/github.com``."""
    api_url: str
    """The route of ``cred-proxy`` to GitHub's API, such as ``https://cred-proxy/github-api``."""
    auth_header: str = "Authorization: Bearer"
    """The header that carries the token: its name, and what comes before the token."""
    token_env: str = "TASK_TOKEN"
    """The sandbox's variable with the placeholder of the token for ``cred-proxy``."""


class GitIdentity(_Frozen):
    """Who the agent's commits are from."""

    user_name: str = ""
    user_email: str = ""


class OpenShellAccess(_Frozen):
    """How the worker's own commands reach the gateway, through OpenShell's SDK."""

    endpoint: str | None = None
    """The gateway's ``host:port``. Without it, the host and the port of ``connection.gateway``."""
    workspace: str | None = None
    """OpenShell's workspace. Without it, ``connection.workspace``, or ``default``."""
    ca_file: Path | None = None
    cert_file: Path | None = None
    key_file: Path | None = None
    token_env: str | None = None
    """The worker's variable with its token for the gateway."""


class Settings(_Frozen):
    connection: dict[str, JsonValue]
    """The gateway's connection, as Fabric's OpenShell provider reads it. ``gateway`` is its
    address."""
    openshell: OpenShellAccess = OpenShellAccess()
    policy_file: Path | None = None
    """The sandbox's OpenShell policy, in YAML. A relative path starts at the settings file."""
    repositories: tuple[Annotated[str, StringConstraints(pattern=_REPOSITORY)], ...]
    """The repositories that the sandbox keeps a clone of, as ``owner/name``."""
    sandbox: SandboxSetup
    github: GitHubAccess
    git: GitIdentity = GitIdentity()
    harnesses: dict[str, HarnessSetup]
    """The harnesses, by the id of their Fabric adapter."""

    @classmethod
    def from_file(cls, path: Path) -> Settings:
        """The settings of this file. A wrong file stops the start."""
        try:
            settings = cls.model_validate(tomllib.loads(path.read_text()))
        except OSError as error:
            raise SystemExit(f"{SETTINGS_VARIABLE}={path}: {error.strerror}") from None
        except tomllib.TOMLDecodeError as error:
            raise SystemExit(f"{path}: not TOML: {error}") from None
        except ValidationError as error:
            raise SystemExit(f"{path}: {issues(error)}") from None
        if not settings.connection.get("gateway"):
            raise SystemExit(f"{path}: connection.gateway holds no address of the gateway")
        if not settings.harnesses:
            raise SystemExit(f"{path}: harnesses names no harness")
        if not settings.repositories:
            raise SystemExit(f"{path}: repositories names no repository")
        folders = [folder_of(repository) for repository in settings.repositories]
        twice = sorted({folder for folder in folders if folders.count(folder) > 1})
        if twice:
            # A workspace holds each repository in a folder of the repository's own name.
            raise SystemExit(f"{path}: repositories holds two of the name {twice[0]}")
        if settings.policy_file is None:
            return settings
        return settings.model_copy(update={"policy_file": path.parent / settings.policy_file})

    def policy_yaml(self) -> str | None:
        return None if self.policy_file is None else self.policy_file.read_text()
