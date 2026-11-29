"""``m3-worker-neorc`` runs neorc's worker on the queue of code tasks, with the token's file."""

from __future__ import annotations

from pathlib import Path

import pytest

from m3_worker_neorc.__main__ import command


def test_the_command_serves_the_queue_with_the_handlers_of_the_image(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("the-worker-token\n")

    argv, env = command(
        {"NEORC_MANAGER_ADDRESS": "http://neorc-manager:8420", "M3_NEORC_TOKEN_FILE": str(token)},
        ["--poll-timeout", "5"],
    )

    assert argv == [
        "neorc", "worker", "start",
        "--code-location", "/app/neorc-code",
        "--queue", "m3-code",
        "--poll-timeout", "5",
    ]  # fmt: skip
    assert env["NEORC_API_TOKEN"] == "the-worker-token"


def test_the_variables_name_another_folder_and_queue() -> None:
    argv, _ = command(
        {
            "NEORC_MANAGER_ADDRESS": "http://m",
            "NEORC_API_TOKEN": "t",
            "M3_NEORC_CODE_LOCATION": "/code",
            "M3_NEORC_QUEUE": "m3-code-gpu",
        }
    )

    assert argv[3:] == ["--code-location", "/code", "--queue", "m3-code-gpu"]


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"NEORC_MANAGER_ADDRESS": "http://m"}, "M3_NEORC_TOKEN_FILE names no file"),
        ({"NEORC_API_TOKEN": "t"}, "NEORC_MANAGER_ADDRESS holds no address"),
        (
            {"NEORC_MANAGER_ADDRESS": "http://m", "M3_NEORC_TOKEN_FILE": "/no/such/file"},
            "M3_NEORC_TOKEN_FILE=/no/such/file",
        ),
    ],
)
def test_a_missing_setting_stops_the_start(environ: dict[str, str], message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        command(environ)
