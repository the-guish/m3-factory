"""GitHub's API for the functions of every pack, with the functions worker's own token.

A pack's function that reads GitHub, such as multi-review's reads of CI, takes its client here,
so every pack shares one token and one setting:

- ``M3_GITHUB_TOKEN_FILE``: a file with the GitHub token. ``M3_GITHUB_TOKEN`` holds the token
  itself instead.
- ``M3_GITHUB_API_URL``: GitHub's API, ``https://api.github.com`` by default.

The worker runs every pack's functions in one process, so each of them may use the token. A
token grants what the packs need together, and no more: reading pull requests, checks, statuses
and Actions' logs takes ``pull_requests: read``, ``checks: read``, ``statuses: read`` and
``actions: read``. A pack's function that writes takes more: multi-review's
full_cycle_code_review creates a branch, with ``contents: write``, and writes a comment of a
pull request, with ``pull_requests: write``.

    async with GitHub() as github:
        pull = await github.get("/repos/owner/name/pulls/7")
        await github.post("/repos/owner/name/issues/7/comments", {"body": "..."})
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

TOKEN_FILE_ENV = "M3_GITHUB_TOKEN_FILE"
TOKEN_ENV = "M3_GITHUB_TOKEN"
API_URL_ENV = "M3_GITHUB_API_URL"
DEFAULT_API_URL = "https://api.github.com"


class GitHubError(RuntimeError):
    """GitHub refused a call, or the worker holds no token. Its message says which.

    ``status`` is GitHub's answer, such as 404 for what GitHub does not hold, and ``None`` when
    no call was made.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def github_token(environ: Mapping[str, str] = os.environ) -> str:
    """The worker's GitHub token: the file of ``M3_GITHUB_TOKEN_FILE``, or ``M3_GITHUB_TOKEN``."""
    token_file = environ.get(TOKEN_FILE_ENV, "").strip()
    if token_file:
        try:
            token = Path(token_file).read_text().strip()
        except OSError as error:
            raise GitHubError(f"{TOKEN_FILE_ENV}={token_file}: {error.strerror}") from None
        if not token:
            raise GitHubError(f"{TOKEN_FILE_ENV}={token_file}: the file is empty")
        return token
    token = environ.get(TOKEN_ENV, "").strip()
    if not token:
        raise GitHubError(
            f"{TOKEN_FILE_ENV} names no file with a GitHub token, nor does {TOKEN_ENV} hold one"
        )
    return token


class GitHub:
    """An async client of GitHub's API, with the worker's token, for one task's calls."""

    def __init__(self, environ: Mapping[str, str] = os.environ) -> None:
        self._client = httpx.AsyncClient(
            base_url=environ.get(API_URL_ENV) or DEFAULT_API_URL,
            headers={
                "Authorization": f"Bearer {github_token(environ)}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
            # A job's log redirects to a store of its own. httpx sends the token to GitHub's
            # origin alone.
            follow_redirects=True,
        )

    async def __aenter__(self) -> GitHub:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()

    async def get(self, path: str, **params: str | int) -> Any:
        """The JSON of ``GET path``. Raises ``GitHubError`` on an answer other than 200."""
        response = await self._client.get(path, params=params)
        if response.status_code != 200:
            raise GitHubError(
                f"GitHub answered {response.status_code} on {path}: {response.text[:300]}",
                response.status_code,
            )
        return response.json()

    async def text(self, path: str) -> str:
        """The text of ``GET path``, such as a job's log."""
        response = await self._client.get(path)
        if response.status_code != 200:
            raise GitHubError(
                f"GitHub answered {response.status_code} on {path}", response.status_code
            )
        return response.text

    async def post(self, path: str, body: Mapping[str, Any]) -> Any:
        """The JSON of ``POST path`` with ``body``, which makes something: a branch, a comment.
        Raises ``GitHubError`` on an answer other than 200 and 201."""
        return await self._write("POST", path, body)

    async def patch(self, path: str, body: Mapping[str, Any]) -> Any:
        """The JSON of ``PATCH path`` with ``body``, which changes something: a comment's text.
        Raises ``GitHubError`` on an answer other than 200."""
        return await self._write("PATCH", path, body)

    async def _write(self, method: str, path: str, body: Mapping[str, Any]) -> Any:
        response = await self._client.request(method, path, json=dict(body))
        if response.status_code not in (200, 201):
            raise GitHubError(
                f"GitHub answered {response.status_code} on {method} {path}: {response.text[:300]}",
                response.status_code,
            )
        return response.json()
