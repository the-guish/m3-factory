"""The `file` adapter of SecretSource: one file per secret, in a folder."""

from __future__ import annotations

import os
import re
from pathlib import Path

from m3_core import SecretSource

# A name is a file of the folder itself: no separator, and no leading dot.
_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


class FileSecretSource(SecretSource):
    """Reads `<M3_SECRETS_DIR>/<name>` at each call, so a replaced file needs no restart."""

    def __init__(self, folder: str | os.PathLike[str] | None = None) -> None:
        self._folder = Path(folder or os.environ.get("M3_SECRETS_DIR") or "/run/secrets")

    def get(self, name: str) -> str:
        if not _NAME.fullmatch(name):
            raise KeyError(name)
        try:
            return (self._folder / name).read_text().strip()
        except FileNotFoundError:
            raise KeyError(name) from None
