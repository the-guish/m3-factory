"""Cursor's token keeper, on a stand-in for Cursor's exchange and for the OpenShell gateway."""

from __future__ import annotations

import base64
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import grpc
import httpx
import pytest

from m3_worker.cursor_token import (
    CREDENTIAL,
    RETRY,
    Gateway,
    KeeperError,
    Token,
    exchange,
    expiry,
    keep,
    main,
    wait_after,
)

KEY = "the-cursor-api-key"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def jwt(exp: datetime | None) -> str:
    claims = {} if exp is None else {"exp": int(exp.timestamp())}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{body}.signature"


def cursor(status: int = 200, body: Any = None) -> tuple[httpx.Client, list[httpx.Request]]:
    """A stand-in for Cursor's exchange, and the requests that it took."""
    taken: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        taken.append(request)
        answered = {"accessToken": jwt(NOW + timedelta(hours=1))} if body is None else body
        return httpx.Response(status, json=answered)

    return httpx.Client(transport=httpx.MockTransport(answer)), taken


class Refused(grpc.RpcError, grpc.Call):  # type: ignore[misc]
    """An error of the gateway, as gRPC raises it."""

    def __init__(self, code: grpc.StatusCode, details: str) -> None:
        self._code, self._details = code, details

    def code(self) -> grpc.StatusCode:
        return self._code

    def details(self) -> str:
        return self._details


class Steps(threading.Event):
    """A stop event that waits for nothing: it keeps each wait, and stops after ``steps``."""

    def __init__(self, steps: int) -> None:
        super().__init__()
        self.steps = steps
        self.waits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        if len(self.waits) >= self.steps:
            self.set()
        return self.is_set()


class Stub:
    """A stand-in for the gateway's provider calls, which keeps the provider it holds."""

    def __init__(self, held: bool = False) -> None:
        self.provider: dict[str, Any] | None = None
        if held:
            self.provider = {"type": "m3-cursor", "token": "old", "ends": None}
        self.calls: list[str] = []

    def GetProvider(self, request: Any) -> Any:
        self.calls.append("GetProvider")
        assert request.workspace_scope.workspace == "default"
        if self.provider is None:
            raise Refused(grpc.StatusCode.NOT_FOUND, "provider not found")
        return request

    def CreateProvider(self, request: Any) -> Any:
        self.calls.append("CreateProvider")
        provider = request.provider
        self.provider = {
            "type": provider.type,
            "token": provider.credentials[CREDENTIAL],
            "ends": None,
        }
        return request

    def UpdateProvider(self, request: Any) -> Any:
        self.calls.append("UpdateProvider")
        assert self.provider is not None
        assert request.provider.metadata.name == "m3-cursor"
        self.provider["token"] = request.provider.credentials[CREDENTIAL]
        ends = request.credential_expiration_times
        self.provider["ends"] = ends[CREDENTIAL].ToDatetime(UTC) if CREDENTIAL in ends else None
        return request


def test_the_end_of_a_token_is_its_jwts_exp() -> None:
    assert expiry(jwt(NOW)) == NOW
    assert expiry(jwt(None)) is None
    assert expiry("an-opaque-token") is None
    assert expiry("a.%%%.c") is None


def test_the_keeper_trades_the_key_as_cursors_cli_does() -> None:
    client, taken = cursor()
    token = exchange(client, KEY)
    assert token.expires == NOW + timedelta(hours=1)
    [request] = taken
    assert str(request.url) == "https://api2.cursor.sh/auth/exchange_user_api_key"
    assert request.method == "POST"
    assert request.headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    ("status", "body", "said"),
    [
        (401, {}, "Cursor refused the key: HTTP 401"),
        (503, {}, "Cursor's exchange answered HTTP 503"),
        (200, {"refreshToken": "r"}, "Cursor's exchange answered no accessToken"),
    ],
)
def test_a_failed_exchange_says_why_without_the_key(status: int, body: Any, said: str) -> None:
    client, _ = cursor(status, body)
    with pytest.raises(KeeperError) as failed:
        exchange(client, KEY)
    assert str(failed.value) == said
    assert KEY not in str(failed.value)


def test_the_keeper_makes_the_provider_when_the_gateway_has_none() -> None:
    stub = Stub()
    Gateway(stub, "m3-cursor", "default").hand(Token("first", NOW))
    # The provider's type is its profile's id, which openshell-setup imports.
    assert stub.provider == {"type": "m3-cursor", "token": "first", "ends": NOW}
    assert stub.calls == ["GetProvider", "CreateProvider", "UpdateProvider"]


def test_the_keeper_replaces_the_token_of_the_provider_that_the_gateway_holds() -> None:
    stub = Stub(held=True)
    Gateway(stub, "m3-cursor", "default").hand(Token("second", None))
    assert stub.provider == {"type": "m3-cursor", "token": "second", "ends": None}
    assert stub.calls == ["GetProvider", "UpdateProvider"]


def test_a_gateway_that_refuses_says_why() -> None:
    stub = Stub()

    def refuse(request: Any) -> Any:
        raise Refused(grpc.StatusCode.INVALID_ARGUMENT, "profile 'm3-cursor' not found")

    stub.CreateProvider = refuse  # type: ignore[method-assign]
    with pytest.raises(KeeperError) as failed:
        Gateway(stub, "m3-cursor", "default").hand(Token("first", None))
    assert str(failed.value) == (
        "the gateway, at CreateProvider: INVALID_ARGUMENT: profile 'm3-cursor' not found"
    )


def test_a_token_is_replaced_before_its_end() -> None:
    assert wait_after(Token("t", NOW + timedelta(hours=1)), NOW) == timedelta(minutes=50)
    # A token that ends soon is replaced soon, and one with no end every half an hour.
    assert wait_after(Token("t", NOW + timedelta(minutes=5)), NOW) == timedelta(seconds=30)
    assert wait_after(Token("t", NOW + timedelta(days=30)), NOW) == timedelta(hours=6)
    assert wait_after(Token("t", None), NOW) == timedelta(minutes=30)


def test_the_keeper_hands_each_new_token_and_marks_itself_ready(tmp_path: Path) -> None:
    stub = Stub()
    stopped = Steps(2)
    tokens = iter(["first", "second"])

    def renew() -> Token:
        return Token(next(tokens), NOW + timedelta(hours=1))

    ready = tmp_path / "ready"
    keep(
        renew, Gateway(stub, "m3-cursor", "default"), stopped=stopped, ready=ready, now=lambda: NOW
    )
    assert stub.provider is not None and stub.provider["token"] == "second"
    assert stopped.waits == [3000.0, 3000.0]
    assert ready.exists()


def test_a_failure_is_tried_again_and_the_keeper_is_not_ready(tmp_path: Path) -> None:
    stopped = Steps(1)

    def renew() -> Token:
        raise KeeperError("Cursor refused the key: HTTP 401")

    ready = tmp_path / "ready"
    keep(renew, Gateway(Stub(), "m3-cursor", "default"), stopped=stopped, ready=ready)
    assert stopped.waits == [RETRY.total_seconds()]
    assert not ready.exists()


def test_without_a_key_cursor_is_off_and_the_keeper_is_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float | None] = []
    monkeypatch.setattr(threading.Event, "wait", lambda self, timeout=None: waited.append(timeout))
    main({"M3_CURSOR_READY_FILE": str(tmp_path / "ready")})
    assert (tmp_path / "ready").exists()
    assert waited == [None]


def test_a_key_without_a_gateway_stops_the_start() -> None:
    with pytest.raises(SystemExit, match="M3_GATEWAY_URL names no gateway"):
        main({"CURSOR_API_KEY": KEY})
