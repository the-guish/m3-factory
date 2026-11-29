"""The task tokens: minted, checked at each request, then moved or revoked by the worker."""

from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from m3_cred_authz.github import InstallationToken


@dataclass
class Repository:
    """One repository of a grant, with the GitHub App token that reaches it."""

    # "owner/name", as the worker wrote it.
    name: str
    # The service mints the token at the first request that needs this repository. The lock keeps
    # two requests from minting it twice, and a mint for another repository does not wait on it.
    github_token: InstallationToken | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


@dataclass
class Grant:
    """What a task token allows: the routes of one task, on its repositories, until a deadline.

    `task` is a label for the logs. A worker with one sandbox for many tasks mints one token for
    the sandbox, and names the sandbox there.
    """

    id: str
    task: str
    repositories: list[Repository]
    expires: datetime

    def repository(self, name: str) -> Repository | None:
        """The grant's repository of this name, whatever the case of its letters."""
        wanted = name.lower()
        for repository in self.repositories:
            if repository.name.lower() == wanted:
                return repository
        return None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TaskTokens:
    """Holds the grants in memory, under the SHA-256 of their tokens."""

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._grants: dict[str, Grant] = {}

    def mint(self, task: str, repositories: Sequence[str], expires: datetime) -> tuple[Grant, str]:
        """A new grant and its token. The token is returned once, and kept nowhere."""
        token = secrets.token_urlsafe(32)
        grant = Grant(
            id=str(uuid.uuid4()),
            task=task,
            repositories=[Repository(name) for name in repositories],
            expires=expires,
        )
        now = self._clock()
        with self._lock:
            for key in [key for key, old in self._grants.items() if old.expires <= now]:
                del self._grants[key]
            self._grants[_hash(token)] = grant
        return grant, token

    def check(self, token: str) -> Grant | None:
        """The grant of a token, while the token is known and before its deadline."""
        with self._lock:
            grant = self._grants.get(_hash(token))
            if grant is None or grant.expires <= self._clock():
                return None
            return grant

    def move(self, grant_id: str, expires: datetime) -> Grant | None:
        """Moves the end of the grant of this id. None for a grant that is gone, or has ended."""
        with self._lock:
            for grant in self._grants.values():
                if grant.id == grant_id:
                    if grant.expires <= self._clock():
                        return None
                    grant.expires = expires
                    return grant
        return None

    def revoke(self, grant_id: str) -> Grant | None:
        """Forgets the grant of this id. A grant already gone changes nothing."""
        with self._lock:
            for key, grant in self._grants.items():
                if grant.id == grant_id:
                    del self._grants[key]
                    return grant
        return None

    def __len__(self) -> int:
        with self._lock:
            return len(self._grants)
