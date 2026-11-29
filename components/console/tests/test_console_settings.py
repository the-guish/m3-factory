"""The console's settings, from variables."""

from __future__ import annotations

from pathlib import Path

import pytest

from m3_console.settings import Settings, SettingsError


def test_nothing_set_serves_the_ui_without_a_task_queue() -> None:
    s = Settings.from_env({})

    assert s.queue_url is None and not s.queue_configured


def test_the_address_and_the_token_file_configure_the_task_queue(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("secret-admin-token\n")

    s = Settings.from_env(
        {
            "M3_FACTORY_CONSOLE_QUEUE_URL": "http://task-queue:8080/",
            "M3_FACTORY_CONSOLE_TOKEN_FILE": str(token),
        }
    )

    assert s.queue_url == "http://task-queue:8080"
    assert s.queue_token == "secret-admin-token"
    assert s.queue_configured


def test_the_token_stays_out_of_the_settings_repr(tmp_path: Path) -> None:
    s = Settings(queue_url="https://q", queue_token="secret-admin-token")

    assert "secret-admin-token" not in repr(s)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        (
            {"M3_FACTORY_CONSOLE_QUEUE_URL": "https://q"},
            "M3_FACTORY_CONSOLE_QUEUE_URL is set and M3_FACTORY_CONSOLE_TOKEN_FILE is not",
        ),
        (
            {"M3_FACTORY_CONSOLE_TOKEN_FILE": "/x"},
            "M3_FACTORY_CONSOLE_TOKEN_FILE is set and M3_FACTORY_CONSOLE_QUEUE_URL is not",
        ),
        (
            {
                "M3_FACTORY_CONSOLE_QUEUE_URL": "https://q",
                "M3_FACTORY_CONSOLE_TOKEN_FILE": "/no/such/file",
            },
            "cannot be read",
        ),
    ],
)
def test_half_a_task_queue_stops_the_start(env: dict[str, str], message: str) -> None:
    with pytest.raises(SettingsError, match=message):
        Settings.from_env(env)


def test_an_empty_token_file_stops_the_start(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("  \n")

    with pytest.raises(SettingsError, match="empty"):
        Settings.from_env(
            {
                "M3_FACTORY_CONSOLE_QUEUE_URL": "https://q",
                "M3_FACTORY_CONSOLE_TOKEN_FILE": str(token),
            }
        )


def test_the_console_listens_on_this_host_alone_and_beside_the_task_queue() -> None:
    s = Settings.from_env({})

    assert (s.host, s.port) == ("127.0.0.1", 8081)
    assert s.allowed_hosts == ("localhost", "127.0.0.1", "::1")


def test_the_variables_set_where_it_listens_and_its_names() -> None:
    s = Settings.from_env(
        {
            "M3_FACTORY_CONSOLE_HOST": "0.0.0.0",
            "M3_FACTORY_CONSOLE_PORT": "9000",
            "M3_FACTORY_CONSOLE_ALLOWED_HOSTS": " Console.Example , [::1],,",
        }
    )

    assert (s.host, s.port) == ("0.0.0.0", 9000)
    assert s.allowed_hosts == ("console.example", "::1")


@pytest.mark.parametrize("port", ["0", "65536", "http", "-1"])
def test_a_port_that_is_not_one_stops_the_start(port: str) -> None:
    with pytest.raises(SettingsError, match="M3_FACTORY_CONSOLE_PORT"):
        Settings.from_env({"M3_FACTORY_CONSOLE_PORT": port})
