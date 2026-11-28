"""The tokens' file holds a role and the SHA-256 of a token on each line."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from m3_task_queue.tokens import Role, Tokens


def sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def test_a_token_holds_the_role_of_its_hash(tmp_path: Path) -> None:
    file = tmp_path / "tokens"
    file.write_text(
        f"# the task queue's tokens\n\nadmin  {sha256('a')}\n"
        f"worker {sha256('w1')}\nworker {sha256('w2').upper()}\n"
    )
    tokens = Tokens.read(file)
    assert tokens.role_of("a") is Role.ADMIN
    assert tokens.role_of("w1") is Role.WORKER
    assert tokens.role_of("w2") is Role.WORKER
    assert tokens.role_of("other") is None
    # The hash itself opens nothing.
    assert tokens.role_of(sha256("a")) is None


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (f"owner {sha256('a')}\n", "line 1"),
        ("admin the-token-in-the-clear\n", "line 1"),
        (f"admin {sha256('a')}\nworker\n", "line 2"),
        ("# no token\n", "holds no token"),
    ],
)
def test_a_wrong_file_stops_the_start(tmp_path: Path, content: str, problem: str) -> None:
    file = tmp_path / "tokens"
    file.write_text(content)
    with pytest.raises(ValueError, match=problem) as refused:
        Tokens.read(file)
    assert "the-token-in-the-clear" not in str(refused.value)


@pytest.mark.parametrize("second", ["admin", "worker"])
def test_a_hash_on_two_lines_stops_the_start(tmp_path: Path, second: str) -> None:
    file = tmp_path / "tokens"
    file.write_text(f"worker {sha256('t')}\n# again\n{second} {sha256('t').upper()}\n")
    with pytest.raises(ValueError, match=r"line 3.*line 1 holds the same hash"):
        Tokens.read(file)
