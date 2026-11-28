"""The console's settings, read from variables at start."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from m3_console.guard import host_name

QUEUE_URL_ENV = "M3_FACTORY_CONSOLE_QUEUE_URL"
TOKEN_FILE_ENV = "M3_FACTORY_CONSOLE_TOKEN_FILE"
UI_DIR_ENV = "M3_FACTORY_CONSOLE_UI_DIR"
ALLOWED_HOSTS_ENV = "M3_FACTORY_CONSOLE_ALLOWED_HOSTS"
HOST_ENV = "M3_FACTORY_CONSOLE_HOST"
PORT_ENV = "M3_FACTORY_CONSOLE_PORT"

DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1")
DEFAULT_HOST = "127.0.0.1"
"""This host alone: nobody signs in yet. The image listens on every interface instead."""
DEFAULT_PORT = 8081
"""The task queue takes 8080."""


class SettingsError(RuntimeError):
    """A setting is missing or wrong. The process stops at start, naming the fix."""


@dataclass(frozen=True)
class Settings:
    """Where the task queue is, and the admin key the console calls it with.

    Without ``queue_url`` the console still serves its UI, and ``POST /api/tasks`` answers
    503.
    """

    queue_url: str | None = None
    # repr=False keeps the token out of logs and tracebacks.
    queue_token: str | None = field(default=None, repr=False)
    queue_timeout: float = 10.0
    ui_dir: Path | None = None
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    """The host names a request may name in its ``Host`` header; ``*`` for any."""
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT

    @property
    def queue_configured(self) -> bool:
        return bool(self.queue_url and self.queue_token)

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        """Read the settings from ``env``.

        - ``M3_FACTORY_CONSOLE_QUEUE_URL``: the task queue's address, such as
          ``http://task-queue:8080``.
        - ``M3_FACTORY_CONSOLE_TOKEN_FILE``: a file holding the console's admin token, alone.
        - ``M3_FACTORY_CONSOLE_UI_DIR``: another UI to serve, in place of the package's.
        - ``M3_FACTORY_CONSOLE_ALLOWED_HOSTS``: the host names the console answers to, split
          by commas, with any port dropped; ``localhost``, ``127.0.0.1`` and ``::1`` by default.
        - ``M3_FACTORY_CONSOLE_HOST`` and ``M3_FACTORY_CONSOLE_PORT``: where it listens;
          ``127.0.0.1`` and ``8081`` by default.

        A task queue's address needs its token file, and the reverse.
        """
        url = env.get(QUEUE_URL_ENV) or None
        token_file = env.get(TOKEN_FILE_ENV) or None
        if bool(url) != bool(token_file):
            given, missing = (
                (QUEUE_URL_ENV, TOKEN_FILE_ENV) if url else (TOKEN_FILE_ENV, QUEUE_URL_ENV)
            )
            raise SettingsError(f"{given} is set and {missing} is not: set both, or neither")
        token = None
        if token_file:
            try:
                token = Path(token_file).read_text().strip()
            except OSError as e:
                raise SettingsError(
                    f"{TOKEN_FILE_ENV} names {token_file}, which cannot be read: {e.strerror}"
                ) from None
            if not token:
                raise SettingsError(f"{TOKEN_FILE_ENV} names {token_file}, which is empty")
        ui_dir = env.get(UI_DIR_ENV) or None
        # Without ports: a port never decides (guard.allowed_names).
        hosts = tuple(
            host_name(h) for h in env.get(ALLOWED_HOSTS_ENV, "").split(",") if host_name(h)
        )
        hosts = hosts or DEFAULT_ALLOWED_HOSTS
        port_text = env.get(PORT_ENV) or str(DEFAULT_PORT)
        if not port_text.isdigit() or not 0 < int(port_text) < 65536:
            raise SettingsError(f"{PORT_ENV}={port_text}: expected a port, from 1 to 65535")
        return cls(
            queue_url=url.rstrip("/") if url else None,
            queue_token=token,
            ui_dir=Path(ui_dir) if ui_dir else None,
            allowed_hosts=hosts,
            host=env.get(HOST_ENV) or DEFAULT_HOST,
            port=int(port_text),
        )
