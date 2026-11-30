"""The worker's token for its sandbox, against cred-authz's own server in one process.

The worker's request and cred-authz's answer are each other's here, so a change of one side
alone fails a test.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from authz_testing import ANTHROPIC_API_KEY, OPENAI_API_KEY, FakeGitHub
from fabric_testing import settings
from fastapi import FastAPI

from m3_cred_authz.app import create_app
from m3_cred_authz.file_secrets import FileSecretSource
from m3_cred_authz.github import GitHubApp
from m3_worker.credentials import SandboxToken
from m3_worker.settings import Settings

SANDBOX = "m3-0123456789ab"


@pytest.fixture
def authz(secrets: FileSecretSource, roles_file: str, fake_github: FakeGitHub) -> FastAPI:
    """cred-authz, on this machine's own clock as the worker is."""
    github = GitHubApp(secrets, "1234", client=fake_github.client())
    return create_app(secrets, github, roles_file)


@pytest.fixture
def setup(tmp_path: Path) -> Settings:
    """The worker keeps the two repositories that the stand-in for GitHub has the App on."""
    return settings(tmp_path, repositories=["acme/widgets", "acme/gadgets"])


def envoy(authz: FastAPI) -> httpx.AsyncClient:
    """Asks cred-authz for a check, as Envoy does for each request of the sandbox."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=authz), base_url="http://authz")


async def test_the_sandboxs_token_opens_every_repository_that_the_worker_keeps(
    setup: Settings, authz: FastAPI
) -> None:
    token = SandboxToken(setup, transport=httpx.ASGITransport(app=authz))
    secret = await token.mint(SANDBOX)
    # git sends the token as a bearer, in the header that the worker's settings name.
    bearer = {"authorization": f"Bearer {secret}"}
    async with envoy(authz) as checks:
        for repository in setup.repositories:
            fetch = await checks.get(
                f"/check/git/github.com/{repository}.git/info/refs", headers=bearer
            )
            assert fetch.status_code == 200, fetch.text
            api = await checks.post(f"/check/github-api/repos/{repository}/pulls", headers=bearer)
            assert api.status_code == 200, api.text
        other = await checks.get(
            "/check/git/github.com/acme/sprockets.git/info/refs", headers=bearer
        )
        assert other.status_code == 403
    await token.close()


async def test_each_harness_reaches_its_model_with_the_token_in_its_own_place(
    setup: Settings, authz: FastAPI
) -> None:
    token = SandboxToken(setup, transport=httpx.ASGITransport(app=authz))
    secret = await token.mint(SANDBOX)
    async with envoy(authz) as checks:
        # Claude Code writes its key in x-api-key. Codex and OpenCode send a bearer.
        claude = await checks.post("/check/anthropic/v1/messages", headers={"x-api-key": secret})
        assert claude.status_code == 200, claude.text
        assert claude.headers["x-api-key"] == ANTHROPIC_API_KEY
        codex = await checks.post(
            "/check/openai/v1/responses", headers={"authorization": f"Bearer {secret}"}
        )
        assert codex.status_code == 200, codex.text
        assert codex.headers["authorization"] == f"Bearer {OPENAI_API_KEY}"
    await token.close()


async def test_a_revoked_token_opens_nothing(setup: Settings, authz: FastAPI) -> None:
    token = SandboxToken(setup, transport=httpx.ASGITransport(app=authz))
    secret = await token.mint(SANDBOX)
    await token.revoke()
    async with envoy(authz) as checks:
        gone = await checks.post("/check/anthropic/v1/messages", headers={"x-api-key": secret})
        assert gone.status_code == 403
    await token.close()


async def test_cred_authz_moves_the_deadline_that_the_worker_extends(
    setup: Settings, authz: FastAPI
) -> None:
    assert setup.credentials is not None
    # A token of a tenth of a second, which the worker extends four times in that time.
    brief = setup.model_copy(
        update={"credentials": setup.credentials.model_copy(update={"token_hours": 0.1 / 3600})}
    )
    token = SandboxToken(brief, transport=httpx.ASGITransport(app=authz), least_seconds=0.001)
    secret = await token.mint(SANDBOX)
    # Three lives of the token later, the extensions have kept it.
    await asyncio.sleep(0.3)
    async with envoy(authz) as checks:
        kept = await checks.post("/check/anthropic/v1/messages", headers={"x-api-key": secret})
        assert kept.status_code == 200, kept.text
    assert not token.lost.is_set()
    await token.close()
