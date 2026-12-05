"""The settings of the ``fabric-openshell`` runner, as its TOML file holds them.

``M3_FABRIC_OPENSHELL_SETTINGS_FILE`` names the file
(docs/architecture/components.md, "Settings").
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    JsonValue,
    PrivateAttr,
    StringConstraints,
    ValidationError,
)

from m3_worker.tasks import _REPOSITORY, folder_of, issues

SETTINGS_VARIABLE = "M3_FABRIC_OPENSHELL_SETTINGS_FILE"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelAccess(_Frozen):
    """How a harness reaches the models of one provider from the sandbox."""

    api_key_env: str | None = None
    """The variable the harness reads its key from. The sandbox holds a placeholder there.
    Without it, the harness signs in by itself: Claude Code from its credentials file."""
    base_url: str | None = None
    sign_in_exec: tuple[str, ...] = ()
    """A command, as its words, that the worker runs in the sandbox before each run on this
    provider's models: such as one that writes the harness's sign-in from a placeholder of the
    sandbox, which changes with each token that the gateway gets. A failure ends the task."""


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
    """How git and the worker's API calls reach GitHub from the sandbox: through ``cred-proxy``,
    or straight to GitHub with a provider of the gateway that swaps the token's placeholder."""

    url: str
    """Where git reaches github.com, such as ``https://github.com``, or the route of
    ``cred-proxy`` there, such as ``https://cred-proxy/git/github.com``."""
    api_url: str
    """Where the worker reaches GitHub's API, such as ``https://api.github.com``, or the route of
    ``cred-proxy`` there, such as ``https://cred-proxy/github-api``."""
    auth_header: str = "Authorization: Bearer"
    """The header that carries the token: its name, and what comes before the token."""
    git_auth_header: str | None = None
    """The header of git's requests, when it is not ``auth_header``. ``Authorization: Basic``
    sends ``x-access-token:<token>`` in base64, as github.com takes it."""
    token_env: str | None = None
    """The sandbox's variable with the GitHub token's placeholder. Without it,
    ``credentials.token_env``."""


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
    """Who the agent's commits are from, and the key that signs them."""

    user_name: str = ""
    user_email: str = ""
    signing_key_file: Path | None = None
    """The private SSH key that signs the agent's commits. The worker reads it once, as it starts,
    and writes it into the sandbox, where git signs each commit with it. A key without a
    passphrase. Without this, the commits are unsigned."""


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
    credentials: Credentials | None = None
    """The sandbox's token from ``cred-authz``. Without it, the gateway's providers of
    ``sandbox.providers`` hold the credentials, and the worker mints no token."""
    github: GitHubAccess
    git: GitIdentity = GitIdentity()
    harnesses: dict[str, HarnessSetup]
    """The harnesses, by the id of their Fabric adapter."""
    _policy: str | None = PrivateAttr(default=None)
    """The text of ``policy_file``, as the worker read it at its start."""
    _signing_key: bytes | None = PrivateAttr(default=None)
    """The bytes of ``git.signing_key_file``, as the worker read them at its start."""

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
        gateway = urlsplit(str(settings.connection["gateway"]))
        if gateway.scheme not in ("http", "https") or not gateway.hostname:
            raise SystemExit(
                f"{path}: connection.gateway: expected an address such as https://host:8080"
            )
        if not settings.harnesses:
            raise SystemExit(f"{path}: harnesses names no harness")
        if not settings.repositories:
            raise SystemExit(f"{path}: repositories names no repository")
        if settings.credentials is None and settings.github.token_env is None:
            raise SystemExit(
                f"{path}: github.token_env names no variable, and no credentials give one"
            )
        folders = [folder_of(repository) for repository in settings.repositories]
        twice = sorted({folder for folder in folders if folders.count(folder) > 1})
        if twice:
            # A workspace holds each repository in a folder of the repository's own name.
            raise SystemExit(f"{path}: repositories holds two of the name {twice[0]}")
        # A relative path starts at the settings file.
        folder = path.parent
        access = settings.credentials
        credentials = (
            None
            if access is None
            else access.model_copy(
                update={
                    "token_file": folder / access.token_file,
                    "ca_file": _placed(folder, access.ca_file),
                }
            )
        )
        gateway_files = {
            name: _placed(folder, getattr(settings.openshell, name))
            for name in ("ca_file", "cert_file", "key_file")
        }
        placed = settings.model_copy(
            update={
                "credentials": credentials,
                "openshell": settings.openshell.model_copy(update=gateway_files),
                "policy_file": _placed(folder, settings.policy_file),
                "git": settings.git.model_copy(
                    update={"signing_key_file": _placed(folder, settings.git.signing_key_file)}
                ),
            }
        )
        if placed.policy_file is not None:
            # Read once, at the start: a missing policy stops the worker, and fails no task.
            try:
                placed._policy = placed.policy_file.read_text()
            except OSError as error:
                raise SystemExit(f"{path}: policy_file: {error.strerror}") from None
        if placed.git.signing_key_file is not None:
            # Read once, at the start, for the same reason.
            try:
                placed._signing_key = placed.git.signing_key_file.read_bytes()
            except OSError as error:
                raise SystemExit(f"{path}: git.signing_key_file: {error.strerror}") from None
        return placed

    def signing_key(self) -> bytes | None:
        """The key that signs the agent's commits, or ``None`` when they are unsigned."""
        return self._signing_key

    def github_token_env(self) -> str:
        """The sandbox's variable with the GitHub token's placeholder."""
        if self.github.token_env is not None:
            return self.github.token_env
        assert self.credentials is not None, "from_file checks one of the two"
        return self.credentials.token_env

    def policy_yaml(self) -> str | None:
        """The sandbox's policy, as the worker read it at its start."""
        return self._policy


def _placed(folder: Path, file: Path | None) -> Path | None:
    return None if file is None else folder / file
