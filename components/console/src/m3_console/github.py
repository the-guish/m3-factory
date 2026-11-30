"""The console's client of GitHub: the repositories its token can push to, and their branches.

With a token, GitHub's list replaces the catalog's repositories. The console offers each
repository the token can push to and that is not archived, and the branches of the one a person
picks. It checks a code task's repository and branch against GitHub before it starts a run.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

API_URL = "https://api.github.com"
PAGE_SIZE = 100
MAX_PAGES = 10
"""At most 1,000 repositories, or 1,000 branches of one repository."""
CACHE_SECONDS = 60.0
"""How long the console keeps GitHub's list of repositories."""

_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubError(Exception):
    """GitHub did not answer. ``status`` is what the console answers."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class GitHubRepository:
    name: str
    """``owner/name``."""
    default_branch: str


class GitHub:
    """GitHub's REST API, with the console's token."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._clock = clock
        self._cached: tuple[float, tuple[GitHubRepository, ...]] | None = None

    async def repositories(self) -> tuple[GitHubRepository, ...]:
        """The repositories the token can push to, not archived, by name."""
        now = self._clock()
        if self._cached and now - self._cached[0] < CACHE_SECONDS:
            return self._cached[1]
        items = await self._pages(
            "/user/repos",
            {"affiliation": "owner,collaborator,organization_member", "sort": "full_name"},
        )
        found = tuple(
            sorted(
                (
                    GitHubRepository(item["full_name"], item["default_branch"])
                    for item in items
                    if item.get("permissions", {}).get("push") and not item.get("archived")
                ),
                key=lambda r: r.name.lower(),
            )
        )
        self._cached = (now, found)
        return found

    async def repository(self, name: str) -> GitHubRepository | None:
        return next((r for r in await self.repositories() if r.name == name), None)

    async def branches(self, repository: GitHubRepository) -> list[str]:
        """The repository's branches, its default branch first."""
        items = await self._pages(f"/repos/{_path(repository.name)}/branches", {})
        names = sorted(item["name"] for item in items if item["name"] != repository.default_branch)
        return [repository.default_branch, *names]

    async def has_branch(self, repository: GitHubRepository, branch: str) -> bool:
        path = f"/repos/{_path(repository.name)}/branches/{quote(branch, safe='')}"
        res = await self._get(path, {})
        if res.status_code == 404:
            return False
        _check(res)
        return True

    async def _pages(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        url: str | None = path
        query: dict[str, str] | None = {**params, "per_page": str(PAGE_SIZE)}
        for _ in range(MAX_PAGES):
            if url is None:
                break
            res = await self._get(url, query)
            _check(res)
            page = res.json()
            if not isinstance(page, list):
                raise GitHubError(502, "GitHub answered without a list.")
            items.extend(page)
            # The next page's address holds its query.
            match = _NEXT.search(res.headers.get("link", ""))
            url, query = (match.group(1), None) if match else (None, None)
        return items

    async def _get(self, url: str, params: dict[str, str] | None) -> httpx.Response:
        try:
            return await self._client.get(url, params=params)
        except httpx.TimeoutException:
            log.warning("GitHub did not answer in time")
            raise GitHubError(504, "GitHub did not answer in time.") from None
        except httpx.HTTPError as e:
            log.warning("GitHub is not reachable: %s", type(e).__name__)
            raise GitHubError(502, "GitHub is not reachable.") from None


def client(token: str, *, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """An HTTP client of GitHub's API with ``token``."""
    return httpx.AsyncClient(
        base_url=API_URL,
        headers={
            "authorization": f"Bearer {token}",
            "accept": "application/vnd.github+json",
            "x-github-api-version": "2022-11-28",
        },
        timeout=10.0,
        transport=transport,
    )


def _path(name: str) -> str:
    owner, _, repo = name.partition("/")
    return f"{quote(owner, safe='')}/{quote(repo, safe='')}"


def _check(res: httpx.Response) -> None:
    if res.status_code in (401, 403):
        # The person can do nothing about the console's token.
        log.warning("GitHub refused the console's token: %s", res.status_code)
        raise GitHubError(502, "GitHub refused the console's token.")
    if res.status_code >= 300:
        log.warning("GitHub answered %s", res.status_code)
        raise GitHubError(502, f"GitHub answered {res.status_code}.")
