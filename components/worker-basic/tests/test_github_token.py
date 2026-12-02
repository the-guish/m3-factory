"""The functions worker's GitHub client, which every pack's functions share."""

from __future__ import annotations

from pathlib import Path

import pytest

from m3_worker_basic.github import GitHubError, github_token


def test_the_token_comes_from_its_file_before_the_variable(tmp_path: Path) -> None:
    token = tmp_path / "github-token"
    token.write_text("from-the-file\n")

    assert github_token({"M3_GITHUB_TOKEN_FILE": str(token), "M3_GITHUB_TOKEN": "x"}) == (
        "from-the-file"
    )
    assert github_token({"M3_GITHUB_TOKEN": " from-the-variable "}) == "from-the-variable"


@pytest.mark.parametrize(
    ("contents", "error"),
    [(None, "No such file"), ("\n", "the file is empty")],
)
def test_a_token_file_that_holds_none_is_refused(
    tmp_path: Path, contents: str | None, error: str
) -> None:
    token = tmp_path / "github-token"
    if contents is not None:
        token.write_text(contents)

    with pytest.raises(GitHubError, match=error):
        github_token({"M3_GITHUB_TOKEN_FILE": str(token)})


def test_no_token_is_refused_with_both_names() -> None:
    with pytest.raises(GitHubError, match=r"M3_GITHUB_TOKEN_FILE .* M3_GITHUB_TOKEN"):
        github_token({})
