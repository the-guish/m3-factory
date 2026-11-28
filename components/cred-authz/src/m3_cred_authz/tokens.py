"""The task tokens: minted as a run starts, checked at each request, revoked as the run ends."""

from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from m3_cred_authz.github import InstallationToken


@dataclass
class Grant:
    """What a task token allows: the routes of one task, on one repository, until a deadline."""

    id: str
    task: str
    repository: str
    expires: datetime
    # The GitHub App token of this task, which the service mints at the first request that needs
    # it. The lock keeps two requests of a task from minting it twice.
    github_token: InstallationToken | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TaskTokens:
    """Holds the grants in memory, under the SHA-256 of their tokens."""

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._grants: dict[str, Grant] = {}

    def mint(self, task: str, repository: str, expires: datetime) -> tuple[Grant, str]:
        """A new grant and its token. The token is returned once, and kept nowhere."""
        token = secrets.token_urlsafe(32)
        grant = Grant(id=str(uuid.uuid4()), task=task, repository=repository, expires=expires)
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
