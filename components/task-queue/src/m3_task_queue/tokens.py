"""The roles, and the tokens that hold them.

The task queue keeps the SHA-256 of each token, with its role. ``M3_QUEUE_TOKENS_FILE`` names
the file, and the server reads it as it starts. Each line holds a role and a hash, in hex:

    admin  <the SHA-256 of the admin's token>
    worker <the SHA-256 of a worker's token>

``printf %s "$token" | sha256sum`` prints the hash of a token.

A line that is empty or starts with ``#`` is skipped.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import string
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path


class Role(StrEnum):
    WORKER = "worker"
    ADMIN = "admin"


class Tokens:
    def __init__(self, roles: Mapping[str, Role]) -> None:
        self._roles = dict(roles)
        """The role of each token, by the SHA-256 of the token in lowercase hex."""

    @classmethod
    def of(cls, tokens: Mapping[str, Role]) -> Tokens:
        """The tokens themselves, with their roles."""
        return cls({_sha256(token): role for token, role in tokens.items()})

    @classmethod
    def read(cls, path: str | os.PathLike[str]) -> Tokens:
        roles: dict[str, Role] = {}
        lines: dict[str, int] = {}
        for number, line in enumerate(Path(path).read_text().splitlines(), start=1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                role, digest = line.split()
                digest = digest.lower()
                if len(digest) != 64 or set(digest) - set(string.hexdigits):
                    raise ValueError("the hash is not a SHA-256 in hex")
                if digest in roles:
                    # One token holds one role: a second line would change it in silence.
                    raise ValueError(f"line {lines[digest]} holds the same hash")
                roles[digest] = Role(role)
                lines[digest] = number
            except ValueError as error:
                # The line itself stays out of the error: it may hold a token in the clear.
                raise ValueError(
                    f"{path}, line {number}: expected a role ({', '.join(Role)}) "
                    f"and the SHA-256 of a token in hex ({error})"
                ) from None
        if not roles:
            raise ValueError(f"{path} holds no token")
        return cls(roles)

    def role_of(self, token: str) -> Role | None:
        """The role this token holds, or ``None`` for an unknown token."""
        digest = _sha256(token)
        found = None
        for known, role in self._roles.items():
            if hmac.compare_digest(known, digest):
                found = role
        return found


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
