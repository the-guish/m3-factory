"""What the tests of cred-authz share: its tokens, a clock in hand, and a stand-in for GitHub.

The root ``conftest.py`` loads this module as a plugin, so its fixtures reach every test. pytest
finds the module through ``pythonpath``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from m3_cred_authz.file_secrets import FileSecretSource

WORKER_TOKEN = "the-worker-token"
ADMIN_TOKEN = "the-admin-token"
ANTHROPIC_API_KEY = "sk-ant-real"
OPENAI_API_KEY = "sk-openai-real"


class Clock:
    """The clock of cred-authz, in the test's hand. It starts at 2026-01-01T00:00:00Z."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeGitHub:
    """Stands in for GitHub's API: the App is installed on acme/widgets and acme/gadgets alone."""

    INSTALLED = ("/repos/acme/widgets/installation", "/repos/acme/gadgets/installation")

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.requests: list[httpx2.Request] = []
        self.minted = 0
        self.status: int | None = None
        """Set, it answers every request."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status:
            return httpx2.Response(self.status, json={"message": "no"})
        if request.method == "GET" and request.url.path in self.INSTALLED:
            return httpx2.Response(200, json={"id": 42})
        if request.method == "POST" and request.url.path == "/app/installations/42/access_tokens":
            self.minted += 1
            expires = self.clock() + timedelta(hours=1)
            return httpx2.Response(
                201,
                json={
                    "token": f"ghs_{self.minted}",
                    "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "asked": json.loads(request.content),
                },
            )
        return httpx2.Response(404, json={"message": "Not Found"})

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(self))


def write_roles(file: Path) -> str:
    """A tokens file with a worker and an admin, as the task queue's file holds them."""
    lines = [
        "# role, then the SHA-256 of the token",
        f"worker {hashlib.sha256(WORKER_TOKEN.encode()).hexdigest()}",
        f"admin {hashlib.sha256(ADMIN_TOKEN.encode()).hexdigest()}",
    ]
    file.write_text("\n".join(lines) + "\n")
    return str(file)


@pytest.fixture(scope="session")
def app_key() -> rsa.RSAPrivateKey:
    """The private key of the GitHub App."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def secrets(tmp_path: Path, app_key: rsa.RSAPrivateKey) -> FileSecretSource:
    """The ``file`` adapter, on a folder that holds the three secrets of cred-authz."""
    folder = tmp_path / "secrets"
    folder.mkdir()
    (folder / "anthropic-api-key").write_text(ANTHROPIC_API_KEY + "\n")
    (folder / "openai-api-key").write_text(OPENAI_API_KEY + "\n")
    (folder / "github-app-private-key").write_bytes(
        app_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return FileSecretSource(folder)


@pytest.fixture
def roles_file(tmp_path: Path) -> str:
    return write_roles(tmp_path / "tokens")


@pytest.fixture
def authz_clock() -> Clock:
    return Clock()


@pytest.fixture
def fake_github(authz_clock: Clock) -> FakeGitHub:
    return FakeGitHub(authz_clock)
