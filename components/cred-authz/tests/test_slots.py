"""A request carries the task token in `x-task-token`, or where its client writes a credential."""

from __future__ import annotations

import base64

import pytest

from m3_cred_authz.slots import task_token


def basic(user_and_password: str) -> str:
    return "Basic " + base64.b64encode(user_and_password.encode()).decode()


@pytest.mark.parametrize(
    "headers",
    [
        {"x-task-token": "the-token"},
        # Codex, OpenCode and curl.
        {"authorization": "Bearer the-token"},
        {"authorization": "bearer the-token"},
        {"authorization": "Bearer   the-token"},
        # GitHub's own scheme, as gh writes it.
        {"authorization": "token the-token"},
        {"authorization": "Token the-token"},
        # git, with any name for the user.
        {"authorization": basic("x-access-token:the-token")},
        {"authorization": basic("git:the-token")},
        {"authorization": basic(":the-token")},
        {"authorization": basic("x-access-token:the-token").replace("Basic", "basic")},
        # Claude Code.
        {"x-api-key": "the-token"},
    ],
)
def test_each_slot_of_a_client_holds_the_task_token(headers: dict[str, str]) -> None:
    assert task_token(headers) == "the-token"


def test_a_basic_password_keeps_its_colons() -> None:
    assert task_token({"authorization": basic("user:a:b")}) == "a:b"


def test_x_task_token_goes_before_the_other_slots() -> None:
    headers = {
        "x-api-key": "third",
        "authorization": "Bearer second",
        "x-task-token": "first",
    }
    assert task_token(headers) == "first"

    del headers["x-task-token"]
    assert task_token(headers) == "second"

    del headers["authorization"]
    assert task_token(headers) == "third"


@pytest.mark.parametrize(
    "authorization",
    [
        "Basic",
        "Basic ",
        "Basic not base64",
        "Basic !!!!",
        # Base64 that lacks its padding.
        "Basic " + base64.b64encode(b"user:the-token").decode().rstrip("="),
        # No colon, so no password.
        basic("the-token"),
        basic("user:"),
        basic(""),
        # Bytes that are no UTF-8.
        "Basic " + base64.b64encode(b"user:\xff\xfe").decode(),
    ],
)
def test_a_malformed_basic_value_holds_no_token(authorization: str) -> None:
    assert task_token({"authorization": authorization}) is None


@pytest.mark.parametrize(
    "authorization",
    ["the-token", "Bearer", "Bearer ", "token", "Digest the-token", "Negotiate the-token"],
)
def test_another_authorization_holds_no_token(authorization: str) -> None:
    assert task_token({"authorization": authorization}) is None


def test_the_first_header_present_decides_alone() -> None:
    # A request names one token. A later header does not stand in for a header without one.
    headers = {"authorization": "Basic !!!!", "x-api-key": "the-token"}
    assert task_token(headers) is None


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"x-task-token": ""},
        {"x-task-token": " "},
        {"cookie": "session=the-token"},
        {"proxy-authorization": "Bearer the-token"},
    ],
)
def test_a_request_without_a_slot_holds_no_token(headers: dict[str, str]) -> None:
    assert task_token(headers) is None


def test_an_empty_header_leaves_the_next_slot_its_turn() -> None:
    assert task_token({"x-task-token": "", "x-api-key": "the-token"}) == "the-token"
