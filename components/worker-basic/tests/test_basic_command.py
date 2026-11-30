"""``m3-worker-basic`` runs neorc's worker on the queue its variable names."""

from __future__ import annotations

from pathlib import Path

import pytest

from m3_worker_basic import command


def test_the_command_serves_the_queue_of_the_variable(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("the-worker-token\n")

    argv, env = command(
        {
            "NEORC_MANAGER_ADDRESS": "http://neorc-manager:8420",
            "M3_NEORC_TOKEN_FILE": str(token),
            "M3_NEORC_QUEUE": "acme-tools",
        },
        ["--poll-timeout", "5"],
    )

    assert argv == [
        "neorc", "worker", "start",
        "--code-location", "/app/neorc-code",
        "--queue", "acme-tools",
        "--poll-timeout", "5",
    ]  # fmt: skip
    assert env["NEORC_API_TOKEN"] == "the-worker-token"


def test_a_basic_worker_has_no_default_queue() -> None:
    with pytest.raises(SystemExit, match="M3_NEORC_QUEUE names no queue"):
        command({"NEORC_MANAGER_ADDRESS": "http://m", "NEORC_API_TOKEN": "t"})


def test_a_default_queue_serves_when_the_variable_names_none() -> None:
    argv, _ = command(
        {"NEORC_MANAGER_ADDRESS": "http://m", "NEORC_API_TOKEN": "t"}, queue="m3-code"
    )

    assert argv[-1] == "m3-code"
