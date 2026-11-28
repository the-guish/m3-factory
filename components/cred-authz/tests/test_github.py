"""The GitHub App mints an installation token for one repository."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
from authz_testing import Clock, FakeGitHub
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from m3_cred_authz.file_secrets import FileSecretSource
from m3_cred_authz.github import GitHubApp, GitHubRefused, GitHubUnavailable, KeyUnusable


def decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def answering(response: httpx2.Response) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(lambda request: response))


def test_a_token_is_minted_for_the_repository_alone(
    secrets: FileSecretSource,
    fake_github: FakeGitHub,
    app_key: rsa.RSAPrivateKey,
    authz_clock: Clock,
) -> None:
    app = GitHubApp(secrets, "1234", "https://github.test/", fake_github.client(), authz_clock)

    token = app.token("acme/widgets")

    assert token.token == "ghs_1"
    assert token.expires == authz_clock() + timedelta(hours=1)
    lookup, mint = fake_github.requests
    assert str(lookup.url) == "https://github.test/repos/acme/widgets/installation"
    assert str(mint.url) == "https://github.test/app/installations/42/access_tokens"
    # The token reaches one repository, with the permissions of a task and no other of the App's.
    assert json.loads(mint.content) == {
        "repositories": ["widgets"],
        "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"},
    }

    # The App signs in with a JWT that GitHub checks against the App's public key.
    scheme, jwt = mint.headers["authorization"].split()
    header, claims, signature = jwt.split(".")
    now = int(authz_clock().timestamp())
    assert scheme == "Bearer"
    assert json.loads(decode(header)) == {"alg": "RS256", "typ": "JWT"}
    assert json.loads(decode(claims)) == {"iat": now - 60, "exp": now + 540, "iss": "1234"}
    app_key.public_key().verify(
        decode(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
    )


def test_a_repository_without_the_app_is_refused(
    secrets: FileSecretSource, fake_github: FakeGitHub
) -> None:
    app = GitHubApp(secrets, "1234", client=fake_github.client())
    with pytest.raises(GitHubRefused):
        app.token("acme/other")
    assert fake_github.minted == 0


@pytest.mark.parametrize("status", [500, 502, 503])
def test_a_failing_github_is_unavailable(
    secrets: FileSecretSource, fake_github: FakeGitHub, status: int
) -> None:
    fake_github.status = status
    app = GitHubApp(secrets, "1234", client=fake_github.client())
    with pytest.raises(GitHubUnavailable):
        app.token("acme/widgets")


def test_an_unreachable_github_is_unavailable(secrets: FileSecretSource) -> None:
    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    client = httpx2.Client(transport=httpx2.MockTransport(unreachable))
    with pytest.raises(GitHubUnavailable):
        GitHubApp(secrets, "1234", client=client).token("acme/widgets")


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, json={"id": 42}),
        httpx2.Response(200, json={"id": 42, "token": "ghs_1", "expires_at": "soon"}),
        httpx2.Response(200, text="<html>"),
    ],
)
def test_an_answer_without_a_token_is_unavailable(
    secrets: FileSecretSource, response: httpx2.Response
) -> None:
    with pytest.raises(GitHubUnavailable):
        GitHubApp(secrets, "1234", client=answering(response)).token("acme/widgets")


def test_a_missing_key_is_a_missing_secret(tmp_path: Path, fake_github: FakeGitHub) -> None:
    app = GitHubApp(FileSecretSource(tmp_path), "1234", client=fake_github.client())
    with pytest.raises(KeyError):
        app.token("acme/widgets")
    assert fake_github.requests == []


def elliptic_key() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return pem.decode()


@pytest.mark.parametrize("secret", ["not a key", elliptic_key()])
def test_a_secret_that_is_no_rsa_key_is_unusable(
    tmp_path: Path, fake_github: FakeGitHub, secret: str
) -> None:
    (tmp_path / "github-app-private-key").write_text(secret)
    app = GitHubApp(FileSecretSource(tmp_path), "1234", client=fake_github.client())
    with pytest.raises(KeyUnusable) as unusable:
        app.token("acme/widgets")
    assert secret not in str(unusable.value)
    assert fake_github.requests == []
