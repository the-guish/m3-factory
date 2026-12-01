"""The console's settings, from variables."""

from __future__ import annotations

from pathlib import Path

import pytest

from m3_console.settings import Settings, SettingsError


def test_nothing_set_serves_the_ui_without_a_manager_or_a_catalog() -> None:
    s = Settings.from_env({})

    assert s.neorc_url is None and not s.neorc_configured
    assert not s.catalog.configured
    assert s.catalog.time_limits == (30, 60, 120, 240)


def test_the_address_and_the_token_file_configure_the_manager(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("secret-trigger-token\n")

    s = Settings.from_env(
        {
            "M3_FACTORY_CONSOLE_NEORC_URL": "http://neorc-manager:8420/",
            "M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE": str(token),
        }
    )

    assert s.neorc_url == "http://neorc-manager:8420"
    assert s.neorc_token == "secret-trigger-token"
    assert s.neorc_configured
    assert s.run_link_base == "http://neorc-manager:8420"


def test_the_ui_address_is_the_link_to_a_run() -> None:
    s = Settings.from_env({"M3_FACTORY_CONSOLE_NEORC_UI_URL": "https://neorc.example/"})

    assert s.run_link_base == "https://neorc.example"


def test_the_token_stays_out_of_the_settings_repr() -> None:
    s = Settings(neorc_url="https://n", neorc_token="secret-trigger-token")

    assert "secret-trigger-token" not in repr(s)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        (
            {"M3_FACTORY_CONSOLE_NEORC_URL": "https://n"},
            "M3_FACTORY_CONSOLE_NEORC_URL is set and M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE is not",
        ),
        (
            {"M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE": "/x"},
            "M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE is set and M3_FACTORY_CONSOLE_NEORC_URL is not",
        ),
        (
            {
                "M3_FACTORY_CONSOLE_NEORC_URL": "https://n",
                "M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE": "/no/such/file",
            },
            "cannot be read",
        ),
    ],
)
def test_half_a_manager_stops_the_start(env: dict[str, str], message: str) -> None:
    with pytest.raises(SettingsError, match=message):
        Settings.from_env(env)


def test_an_empty_token_file_stops_the_start(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("  \n")

    with pytest.raises(SettingsError, match="empty"):
        Settings.from_env(
            {
                "M3_FACTORY_CONSOLE_NEORC_URL": "https://n",
                "M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE": str(token),
            }
        )


CATALOG_TOML = """
time_limits = [15, 60]

[[repositories]]
name = "acme/web"
branches = ["main", "release/1.x"]

[[agents]]
harness = "nvidia.fabric.claude"
label = "Claude Code"
efforts = ["low", "high"]

[[agents.models]]
provider = "anthropic"
model = "claude-opus-5-5"
label = "Claude Opus 5.5"
"""


def test_the_catalog_file_holds_the_lists(tmp_path: Path) -> None:
    file = tmp_path / "catalog.toml"
    file.write_text(CATALOG_TOML)

    s = Settings.from_env({"M3_FACTORY_CONSOLE_CATALOG_FILE": str(file)})

    assert s.catalog.configured
    assert s.catalog.time_limits == (15, 60)
    assert s.catalog.repository("acme/web") is not None
    agent = s.catalog.agent("nvidia.fabric.claude")
    assert agent is not None and agent.efforts == ("low", "high")
    assert agent.models[0].label == "Claude Opus 5.5"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[[repositories]\n", "not TOML"),
        ('[[repositories]]\nname = "acme"\nbranches = ["main"]\n', "repositories.0.name"),
        ('[[repositories]]\nname = "acme/web"\nbranches = []\n', "repositories.0.branches"),
        (
            '[[repositories]]\nname = "a/b"\nbranches = ["x"]\n'
            '[[repositories]]\nname = "a/b"\nbranches = ["y"]\n',
            "the repository a/b is listed twice",
        ),
        ('[[agents]]\nharness = "nvidia.fabric.claude"\n', "agents.0.models"),
        ("time_limits = [1]\n", "time_limits.0"),
        ('colour = "blue"\n', "colour"),
    ],
)
def test_a_wrong_catalog_stops_the_start(tmp_path: Path, text: str, message: str) -> None:
    file = tmp_path / "catalog.toml"
    file.write_text(text)

    with pytest.raises(SettingsError, match=message):
        Settings.from_env({"M3_FACTORY_CONSOLE_CATALOG_FILE": str(file)})


def test_a_missing_catalog_stops_the_start(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match=r"M3_FACTORY_CONSOLE_CATALOG_FILE=.*cannot be read"):
        Settings.from_env({"M3_FACTORY_CONSOLE_CATALOG_FILE": str(tmp_path / "none.toml")})


def test_the_console_listens_on_this_host_alone_by_default() -> None:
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


def test_my_queue_names_its_queues_once_each_and_none_by_default() -> None:
    assert Settings.from_env({}).my_queues == ()

    s = Settings.from_env({"M3_FACTORY_CONSOLE_MY_QUEUES": " review-ack, approvals,,review-ack "})

    assert s.my_queues == ("review-ack", "approvals")


def test_a_queue_name_off_neorc_s_rule_stops_the_start() -> None:
    with pytest.raises(SettingsError, match="'a/b' is not a queue name"):
        Settings.from_env({"M3_FACTORY_CONSOLE_MY_QUEUES": "review-ack,a/b"})
