"""The GitHub App: mints an installation token that reaches one repository alone."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from m3_core import SecretSource

PRIVATE_KEY = "github-app-private-key"

PERMISSIONS = {"contents": "write", "pull_requests": "write", "metadata": "read"}
"""What a task's token may do on its repository, whatever else the App holds.

A push of a branch needs the contents, and the tools server needs the pull requests. The App
holds these three at least: GitHub refuses a token that asks for more than the App has.
"""

_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

# A token this close to its end is replaced.
_MARGIN = timedelta(minutes=5)


class GitHubRefused(Exception):
    """GitHub answered no: the App is not installed on the repository, or its key is wrong."""


class GitHubUnavailable(Exception):
    """GitHub gave no answer, or failed."""


class KeyUnusable(Exception):
    """The secret of the App's private key holds no RSA key in PEM."""


@dataclass(frozen=True)
class InstallationToken:
    token: str
    expires: datetime

    def fresh(self, now: datetime) -> bool:
        return self.expires - now > _MARGIN


class GitHubApp:
    def __init__(
        self,
        secrets: SecretSource,
        app_id: str,
        api_url: str = "https://api.github.com",
        client: httpx2.Client | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._secrets = secrets
        self._app_id = app_id
        self._api_url = api_url.rstrip("/")
        # Two calls mint a token, and Envoy waits 15 seconds for the check.
        self._client = client or httpx2.Client(timeout=5)
        self._clock = clock

    def token(self, repository: str) -> InstallationToken:
        """An installation token for "owner/name", which expires within an hour."""
        jwt = self._jwt()
        found = self._call(jwt, "GET", f"/repos/{repository}/installation")
        try:
            minted = self._call(
                jwt,
                "POST",
                f"/app/installations/{found['id']}/access_tokens",
                {"repositories": [repository.partition("/")[2]], "permissions": PERMISSIONS},
            )
            expires = datetime.fromisoformat(minted["expires_at"])
            return InstallationToken(minted["token"], expires)
        except (LookupError, TypeError, ValueError) as error:
            raise GitHubUnavailable(f"an answer of GitHub lacks {error}") from error

    def _call(
        self, jwt: str, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        headers = _HEADERS | {"Authorization": f"Bearer {jwt}"}
        try:
            response = self._client.request(
                method, self._api_url + path, json=body, headers=headers
            )
        except httpx2.HTTPError as error:
            raise GitHubUnavailable(f"{method} {path}: {type(error).__name__}") from error
        if response.status_code >= 500:
            raise GitHubUnavailable(f"{method} {path}: {response.status_code}")
        if response.status_code >= 400:
            raise GitHubRefused(f"{method} {path}: {response.status_code}")
        try:
            answer: dict[str, Any] = response.json()
        except ValueError as error:
            raise GitHubUnavailable(f"{method} {path}: an answer that is no JSON") from error
        return answer

    def _jwt(self) -> str:
        """The App's own credential: a JWT of ten minutes at most, signed with its key."""
        now = int(self._clock().timestamp())
        # The start is a minute back, for a clock ahead of GitHub's.
        claims = {"iat": now - 60, "exp": now + 540, "iss": self._app_id}
        signed = _b64(json.dumps({"alg": "RS256", "typ": "JWT"})) + "." + _b64(json.dumps(claims))
        pem = self._secrets.get(PRIVATE_KEY).encode()
        try:
            key = serialization.load_pem_private_key(pem, password=None)
        except (ValueError, TypeError, UnsupportedAlgorithm) as error:
            # The error's own text may quote the secret, so its type alone goes on.
            raise KeyUnusable(f"no key in PEM: {type(error).__name__}") from None
        if not isinstance(key, rsa.RSAPrivateKey):
            raise KeyUnusable(f"no RSA key: {type(key).__name__}")
        signature = key.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256())
        return signed + "." + _b64(signature)


def _b64(data: str | bytes) -> str:
    raw = data.encode() if isinstance(data, str) else data
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
