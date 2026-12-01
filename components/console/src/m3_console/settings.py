"""The console's settings, read from variables at start."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from oneberth_access import Config, ConfigError, load_config

from m3_console.catalog import Catalog, CatalogError
from m3_console.extensions import ExtensionError, Extensions
from m3_console.guard import host_name

NEORC_URL_ENV = "M3_FACTORY_CONSOLE_NEORC_URL"
NEORC_TOKEN_FILE_ENV = "M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE"
NEORC_UI_URL_ENV = "M3_FACTORY_CONSOLE_NEORC_UI_URL"
CATALOG_FILE_ENV = "M3_FACTORY_CONSOLE_CATALOG_FILE"
UI_DIR_ENV = "M3_FACTORY_CONSOLE_UI_DIR"
ALLOWED_HOSTS_ENV = "M3_FACTORY_CONSOLE_ALLOWED_HOSTS"
HOST_ENV = "M3_FACTORY_CONSOLE_HOST"
PORT_ENV = "M3_FACTORY_CONSOLE_PORT"
SHELL_URL_ENV = "M3_FACTORY_CONSOLE_SHELL_URL"
GITHUB_TOKEN_ENV = "M3_FACTORY_CONSOLE_GITHUB_TOKEN"
EXTENSIONS_DIR_ENV = "M3_FACTORY_CONSOLE_EXTENSIONS_DIR"
ACCESS_FILE_ENV = "M3_FACTORY_CONSOLE_ACCESS_FILE"
MY_QUEUES_ENV = "M3_FACTORY_CONSOLE_MY_QUEUES"

QUEUE_NAME = re.compile(r"[A-Za-z0-9_-]+")
"""What may name a neorc queue: letters, digits, ``_`` and ``-``, as neorc's manager says."""

DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1")
DEFAULT_HOST = "127.0.0.1"
"""This host alone: nobody signs in yet. The image listens on every interface instead."""
DEFAULT_PORT = 8081
"""Beside neorc's manager, which takes 8420."""


class SettingsError(RuntimeError):
    """A setting is missing or wrong. The process stops at start, naming the fix."""


@dataclass(frozen=True)
class Settings:
    """Where neorc's manager is, the secret the console starts runs with, and the lists of
    values of "+ Code Task".

    Without ``neorc_url`` the console still serves its UI, and ``POST /api/code-tasks``
    answers 503.
    """

    neorc_url: str | None = None
    # repr=False keeps the secret out of logs and tracebacks.
    neorc_token: str | None = field(default=None, repr=False)
    neorc_ui_url: str | None = None
    """Where a person opens neorc's UI, for the link to a run. ``neorc_url`` without it."""
    neorc_timeout: float = 10.0
    catalog: Catalog = field(default_factory=Catalog)
    ui_dir: Path | None = None
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    """The host names a request may name in its ``Host`` header; ``*`` for any."""
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    shell_url: str | None = None
    """The origin of oneberth's shell, which may show the console in a frame under its icon
    rail. Without it, no page may frame the console."""
    # repr=False keeps the secret out of logs and tracebacks.
    github_token: str | None = field(default=None, repr=False)
    extensions: Extensions = field(default_factory=Extensions)
    """The screens of the extensions' packs: none without ``M3_FACTORY_CONSOLE_EXTENSIONS_DIR``."""
    """A GitHub token. With it, the repositories of "+ Code Task" are those it can push to, in
    place of the catalog's."""
    my_queues: tuple[str, ...] = ()
    """The queues of My Queue: the console lists their pending tasks, for people to complete in
    neorc's UI. None by default."""
    access: Config | None = field(default=None, repr=False)
    """oneberth-access's configuration: the sign-in, the roles and the callers. Without it,
    nobody signs in, and the API answers anyone who reaches it."""

    @property
    def neorc_configured(self) -> bool:
        return bool(self.neorc_url and self.neorc_token)

    @property
    def run_link_base(self) -> str | None:
        """The address of neorc's UI, without a trailing slash."""
        base = self.neorc_ui_url or self.neorc_url
        return base.rstrip("/") if base else None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        """Read the settings from ``env``.

        - ``M3_FACTORY_CONSOLE_NEORC_URL``: the address of neorc's manager, such as
          ``http://neorc-manager:8420``.
        - ``M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE``: a file holding the secret of the console's
          neorc caller, alone. The caller's role holds ``neorc/runs:start``.
        - ``M3_FACTORY_CONSOLE_NEORC_UI_URL``: where people open neorc's UI, for the link to
          a run; the manager's address by default.
        - ``M3_FACTORY_CONSOLE_CATALOG_FILE``: the TOML file of the lists of values of
          "+ Code Task": the repositories with their branches, the agents and their models.
        - ``M3_FACTORY_CONSOLE_UI_DIR``: another UI to serve, in place of the package's.
        - ``M3_FACTORY_CONSOLE_ALLOWED_HOSTS``: the host names the console answers to, split
          by commas, with any port dropped; ``localhost``, ``127.0.0.1`` and ``::1`` by default.
        - ``M3_FACTORY_CONSOLE_HOST`` and ``M3_FACTORY_CONSOLE_PORT``: where it listens;
          ``127.0.0.1`` and ``8081`` by default.
        - ``M3_FACTORY_CONSOLE_SHELL_URL``: the origin of oneberth's shell, such as
          ``https://m3.example``. That origin alone may show the console in a frame.
        - ``M3_FACTORY_CONSOLE_GITHUB_TOKEN``: a GitHub token. "+ Code Task" then offers the
          repositories it can push to, in place of the catalog's.
        - ``M3_FACTORY_CONSOLE_EXTENSIONS_DIR``: the folder of the extensions' compiled screens,
          one folder per pack (``extensions.py``).
        - ``M3_FACTORY_CONSOLE_ACCESS_FILE``: oneberth-access's ``oneberth.toml``. People then
          sign in with its identity provider, and the API needs a permission of its roles.
        - ``M3_FACTORY_CONSOLE_MY_QUEUES``: the queues of My Queue, split by commas, such as
          ``review-ack,approvals``. My Queue lists their pending tasks.

        The manager's address needs its secret's file, and the reverse.
        """
        url = env.get(NEORC_URL_ENV) or None
        token_file = env.get(NEORC_TOKEN_FILE_ENV) or None
        if bool(url) != bool(token_file):
            given, missing = (
                (NEORC_URL_ENV, NEORC_TOKEN_FILE_ENV)
                if url
                else (NEORC_TOKEN_FILE_ENV, NEORC_URL_ENV)
            )
            raise SettingsError(f"{given} is set and {missing} is not: set both, or neither")
        token = None
        if token_file:
            try:
                token = Path(token_file).read_text().strip()
            except OSError as e:
                raise SettingsError(
                    f"{NEORC_TOKEN_FILE_ENV} names {token_file}, which cannot be read: {e.strerror}"
                ) from None
            if not token:
                raise SettingsError(f"{NEORC_TOKEN_FILE_ENV} names {token_file}, which is empty")
        catalog = Catalog()
        catalog_file = env.get(CATALOG_FILE_ENV) or None
        if catalog_file:
            try:
                catalog = Catalog.from_file(Path(catalog_file))
            except CatalogError as e:
                raise SettingsError(f"{CATALOG_FILE_ENV}={catalog_file}: {e}") from None
        ui_url = env.get(NEORC_UI_URL_ENV) or None
        ui_dir = env.get(UI_DIR_ENV) or None
        # Without ports: a port never decides (guard.allowed_names).
        hosts = tuple(
            host_name(h) for h in env.get(ALLOWED_HOSTS_ENV, "").split(",") if host_name(h)
        )
        hosts = hosts or DEFAULT_ALLOWED_HOSTS
        port_text = env.get(PORT_ENV) or str(DEFAULT_PORT)
        if not port_text.isdigit() or not 0 < int(port_text) < 65536:
            raise SettingsError(f"{PORT_ENV}={port_text}: expected a port, from 1 to 65535")
        shell_url = env.get(SHELL_URL_ENV) or None
        if shell_url:
            shell_url = shell_url.rstrip("/").lower()
            parts = urlsplit(shell_url)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.path
                or parts.query
                or parts.fragment
            ):
                raise SettingsError(
                    f"{SHELL_URL_ENV}={shell_url}: expected an origin, such as https://m3.example"
                )
        extensions = Extensions()
        extensions_dir = env.get(EXTENSIONS_DIR_ENV) or None
        if extensions_dir:
            try:
                extensions = Extensions.from_directory(Path(extensions_dir))
            except ExtensionError as e:
                raise SettingsError(f"{EXTENSIONS_DIR_ENV}={extensions_dir}: {e}") from None
        access = None
        access_file = env.get(ACCESS_FILE_ENV) or None
        if access_file:
            try:
                access = load_config(access_file)
            except (ConfigError, OSError) as e:
                raise SettingsError(f"{ACCESS_FILE_ENV}={access_file}: {e}") from None
        my_queues: list[str] = []
        for name in (n.strip() for n in env.get(MY_QUEUES_ENV, "").split(",")):
            if not name or name in my_queues:
                continue
            if not QUEUE_NAME.fullmatch(name):
                raise SettingsError(
                    f"{MY_QUEUES_ENV}: {name!r} is not a queue name: letters, digits, _ and -"
                )
            my_queues.append(name)
        return cls(
            neorc_url=url.rstrip("/") if url else None,
            neorc_token=token,
            neorc_ui_url=ui_url.rstrip("/") if ui_url else None,
            catalog=catalog,
            ui_dir=Path(ui_dir) if ui_dir else None,
            allowed_hosts=hosts,
            host=env.get(HOST_ENV) or DEFAULT_HOST,
            port=int(port_text),
            shell_url=shell_url,
            github_token=(env.get(GITHUB_TOKEN_ENV) or "").strip() or None,
            extensions=extensions,
            access=access,
            my_queues=tuple(my_queues),
        )
