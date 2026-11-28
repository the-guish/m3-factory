"""Reads a request's path: its route on cred-proxy, and the repository it reaches.

The prefixes are the ones of components/cred-proxy/envoy.yaml. Envoy sends the path as the
client wrote it, before the route's rewrite.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ANTHROPIC = "anthropic"
OPENAI = "openai"
GIT = "git"
GITHUB_API = "github-api"
TOOLS = "tools"

# What an owner's or a repository's name is made of on GitHub.
_NAME = re.compile(r"[A-Za-z0-9_.-]+")

# A path that an upstream may read as another path: an encoded slash, backslash, dot or percent
# sign, a backslash, or a fragment. Envoy normalizes the path first; this is the second fence.
_AMBIGUOUS = re.compile(r"%2f|%5c|%2e|%25|\\|#", re.IGNORECASE)


@dataclass(frozen=True)
class Target:
    route: str
    # "owner/name" on the routes to GitHub, in the case the client wrote.
    repository: str | None = None


def parse(path: str) -> Target | None:
    """The target of a path, without its query. None when no route accepts the path."""
    if not path.startswith("/") or _AMBIGUOUS.search(path):
        return None
    segments = path[1:].split("/")
    # A trailing slash leaves one empty segment at the end. Any other empty segment, and any dot
    # segment, would let the path climb out of its repository.
    if any(segment in (".", "..") for segment in segments) or "" in segments[:-1]:
        return None

    match segments:
        case ["anthropic", _, *_]:
            return Target(ANTHROPIC)
        case ["openai", _, *_]:
            return Target(OPENAI)
        case ["tools", _, *_]:
            return Target(TOOLS)
        case ["git", "github.com", owner, name, _, *_]:
            return _repository(GIT, owner, name.removesuffix(".git"))
        case ["github-api", "repos", owner, name, *_]:
            return _repository(GITHUB_API, owner, name)
    return None


def repository_name(repository: str) -> bool:
    """Whether a string is "owner/name", as a task token and a path name a repository.

    GitHub lets no name end in `.git`. The git route drops that suffix from its path, so a
    grant with the suffix would match no path.
    """
    owner, _, name = repository.partition("/")
    named = all(_NAME.fullmatch(part) and part not in (".", "..") for part in (owner, name))
    return named and not name.lower().endswith(".git")


def _repository(route: str, owner: str, name: str) -> Target | None:
    repository = f"{owner}/{name}"
    return Target(route, repository) if repository_name(repository) else None
