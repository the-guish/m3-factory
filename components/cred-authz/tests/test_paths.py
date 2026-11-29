"""A path names its route on cred-proxy, and the repository it reaches."""

from __future__ import annotations

import pytest

from m3_cred_authz.paths import Target, parse, repository_name


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ("/anthropic/v1/messages", Target("anthropic")),
        ("/anthropic/", Target("anthropic")),
        ("/openai/v1/responses", Target("openai")),
        ("/openai/v1/chat/completions?stream=true", Target("openai")),
        ("/openai/", Target("openai")),
        ("/tools/mcp", Target("tools")),
        ("/tools/api/pulls/7/comments", Target("tools")),
        ("/git/github.com/acme/widgets.git/info/refs", Target("git", "acme/widgets")),
        ("/git/github.com/acme/widgets/git-upload-pack", Target("git", "acme/widgets")),
        ("/git/github.com/Acme/Widgets.git/git-receive-pack", Target("git", "Acme/Widgets")),
        ("/github-api/repos/acme/widgets", Target("github-api", "acme/widgets")),
        ("/github-api/repos/acme/widgets/pulls/7", Target("github-api", "acme/widgets")),
        (
            "/github-api/repos/acme/widgets/contents/docs/a%20b.md",
            Target("github-api", "acme/widgets"),
        ),
    ],
)
def test_a_path_of_a_route_names_its_target(path: str, target: Target) -> None:
    assert parse(path) == target


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/anthropic",
        "/Anthropic/v1/messages",
        "/openai",
        "/OpenAI/v1/responses",
        "/openai/../github-api/repos/other/secret",
        "/openai/v1/%2e%2e/files",
        "/unknown/v1/messages",
        "/check/anthropic/v1/messages",
        # A route to GitHub accepts the paths of a repository alone.
        "/git/github.com/acme/widgets.git",
        "/git/github.com/acme",
        "/git/gitlab.com/acme/widgets.git/info/refs",
        "/git/github.com/acme/.git/info/refs",
        "/git/github.com/acme/..git/info/refs",
        "/git/github.com/acme/widgets.git.git/info/refs",
        "/github-api/repos/acme/widgets.git/pulls",
        "/github-api/user",
        "/github-api/graphql",
        "/github-api/repos/acme",
        "/github-api/repos/acme/",
        "/github-api/repositories/1234/pulls",
        "/github-api/repos/acme/wid gets/pulls",
        # No path climbs out of its repository.
        "/github-api/repos/acme/widgets/../other/pulls",
        "/github-api/repos/acme/widgets/./../other",
        "/github-api/repos/acme/widgets/%2e%2e/other/pulls",
        "/github-api/repos/acme/widgets/%2E%2E/other/pulls",
        "/github-api/repos/acme/widgets%2f..%2f..%2fother/pulls",
        "/github-api/repos/acme/widgets/..%5c..%5cother",
        "/github-api/repos/acme/widgets/%252e%252e/other",
        "/github-api/repos/acme/widgets\\..\\other",
        "/github-api/repos/acme//widgets/pulls",
        "/github-api//repos/acme/widgets",
        "/git/github.com/acme/widgets.git/../../other/secret.git/info/refs",
        "/anthropic/../github-api/repos/other/secret",
        "/anthropic/v1/messages#/github-api",
    ],
)
def test_no_route_accepts_another_path(path: str) -> None:
    assert parse(path) is None


@pytest.mark.parametrize("name", ["acme/widgets", "a-b/c_d.e", "A/B"])
def test_a_repository_is_owner_and_name(name: str) -> None:
    assert repository_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "acme",
        "acme/",
        "/widgets",
        "acme/widgets/x",
        "acme/..",
        "./widgets",
        "a b/c",
        # GitHub lets no name end in `.git`, and the git route drops the suffix from its path.
        "acme/widgets.git",
        "acme/widgets.GIT",
    ],
)
def test_another_string_names_no_repository(name: str) -> None:
    assert not repository_name(name)
