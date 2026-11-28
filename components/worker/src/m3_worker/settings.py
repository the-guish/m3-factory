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


class Credentials(_Frozen):
    """Where the sandbox's token for ``cred-proxy`` comes from, and how the sandbox gets it."""

    url: str
    """The address of ``cred-authz``."""
    token_file: Path
    """The file with the worker's own token for ``cred-authz``."""
    ca_file: Path | None = None
    """The private CA that signed the certificate of ``cred-authz``."""
    provider_type: str = "m3-cred-proxy"
    """The provider profile on the gateway that swaps the placeholder on its way to
    ``cred-proxy``."""
    token_env: str = "TASK_TOKEN"
    """The sandbox's variable with the token's placeholder, for a client that sends a bearer:
    git, curl, Codex and OpenCode."""
    api_key_env: str = "TASK_TOKEN_KEY"
    """A second variable with the same token, for a client that sends ``x-api-key``: Claude
    Code. OpenShell swaps a placeholder in one place of a request, so each place has its own."""
    token_hours: float = 6.0
    """The life the worker asks for the token. The worker extends it four times in that time."""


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
    credentials: Credentials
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
        # A relative path starts at the settings file.
        access = settings.credentials
        placed = access.model_copy(
            update={
                "token_file": path.parent / access.token_file,
                "ca_file": None if access.ca_file is None else path.parent / access.ca_file,
            }
        )
        policy = None if settings.policy_file is None else path.parent / settings.policy_file
        return settings.model_copy(update={"credentials": placed, "policy_file": policy})

    def policy_yaml(self) -> str | None:
        return None if self.policy_file is None else self.policy_file.read_text()
