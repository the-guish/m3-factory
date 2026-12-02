"""A task's branch is under m3/, of words that git takes as parts of a ref."""

from __future__ import annotations

import pytest

from m3_core import task_branch


@pytest.mark.parametrize(
    "branch", ["m3/fix-login", "m3/ada/fix-login", "m3/v1.2_fix", "m3/x.locked", "m3/task-1"]
)
def test_a_branch_under_m3_is_a_task_s_branch(branch: str) -> None:
    assert task_branch(branch) == branch


@pytest.mark.parametrize(
    "branch",
    [
        "main",
        "feature/login",
        "m3",
        "m3/",
        "m3//login",
        "m3/login/",
        "m3/../main",
        "m3/a..b",
        "m3/login.",
        "m3/.login",
        "m3/-login",
        "m3/login.lock",
        "m3/a.lock/b",
        "m3/--upload-pack=x",
        "m3/log in",
        "m3/fix~1",
        "m3/fix^",
        "m3/fix:x",
        "m3/fix@{1}",
        " m3/fix",
    ],
)
def test_any_other_branch_is_refused(branch: str) -> None:
    with pytest.raises(ValueError, match="a branch under m3/"):
        task_branch(branch)
