"""The console's settings, read from variables at start."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

QUEUE_URL_ENV = "M3_QUEUE_URL"
QUEUE_TOKEN_FILE_ENV = "M3_QUEUE_TOKEN_FILE"  # noqa: S105 - the name of a variable
UI_DIR_ENV = "M3_CONSOLE_UI_DIR"


class SettingsError(RuntimeError):
    """A setting is missing or wrong. The process stops at start, naming the fix."""


@dataclass(frozen=True)
class Settings:
    """Where the task queue is, and the admin key the console calls it with.

    Without ``queue_url`` the console still serves its UI, and ``POST /api/tasks`` answers
    503: the task queue is not built yet, and the UI is worth seeing without it.
    """

    queue_url: str | None = None
    # repr=False keeps the token out of logs and tracebacks.
    queue_token: str | None = field(default=None, repr=False)
    queue_timeout: float = 10.0
    ui_dir: Path | None = None

    @property
    def queue_configured(self) -> bool:
        return bool(self.queue_url and self.queue_token)

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        """Read the settings from ``env``.

        - ``M3_QUEUE_URL``: the task queue's address, such as ``https://task-queue:8000``.
        - ``M3_QUEUE_TOKEN_FILE``: a file holding the console's admin token, alone.
        - ``M3_CONSOLE_UI_DIR``: another UI to serve, in place of the one in the package.

        A task queue's address needs its token file, and the reverse.
        """
        url = env.get(QUEUE_URL_ENV) or None
        token_file = env.get(QUEUE_TOKEN_FILE_ENV) or None
        if bool(url) != bool(token_file):
            given, missing = (
                (QUEUE_URL_ENV, QUEUE_TOKEN_FILE_ENV)
                if url
                else (QUEUE_TOKEN_FILE_ENV, QUEUE_URL_ENV)
            )
            raise SettingsError(f"{given} is set and {missing} is not: set both, or neither")
        token = None
        if token_file:
            try:
                token = Path(token_file).read_text().strip()
            except OSError as e:
                raise SettingsError(
                    f"{QUEUE_TOKEN_FILE_ENV} names {token_file}, which cannot be read: {e.strerror}"
                ) from None
            if not token:
                raise SettingsError(f"{QUEUE_TOKEN_FILE_ENV} names {token_file}, which is empty")
        ui_dir = env.get(UI_DIR_ENV) or None
        return cls(
            queue_url=url.rstrip("/") if url else None,
            queue_token=token,
            ui_dir=Path(ui_dir) if ui_dir else None,
        )
