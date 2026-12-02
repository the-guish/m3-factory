"""The token keeper of Cursor: it holds the Cursor API key, outside every sandbox.

Cursor's CLI trades its API key for a session's token, and Cursor answers with the token in the
response's body. The OpenShell gateway swaps a placeholder in a request's header alone, so a key
in the sandbox would bring a real token back into it. The keeper trades the key itself, and
hands each token to the gateway, as the credential of the provider ``m3-cursor``. The sandbox
holds the token's placeholder alone, and has no key to trade.

    the keeper ──key──► Cursor's exchange ──token──► the keeper ──token──► the gateway
    the CLI ──placeholder──► the gateway ──token──► Cursor

The keeper makes the provider when the gateway has none, and replaces its token before the token
ends, from the ``exp`` of the token's JWT. A placeholder stays the same across tokens, so a sandbox
that runs keeps working. Without a key, the keeper does nothing: Cursor is off.

Its variables:

    CURSOR_API_KEY            the Cursor API key; none turns Cursor off
    M3_GATEWAY_URL            the gateway, such as http://openshell-gateway:17670
    M3_CURSOR_PROVIDER        the provider, m3-cursor by default
    M3_OPENSHELL_WORKSPACE    the gateway's workspace of the provider, default by default
    M3_CURSOR_READY_FILE      a file that the keeper writes once the gateway holds a token
    CURSOR_API_URL            Cursor's API, https://api2.cursor.sh by default
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import signal
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any, cast
from urllib.parse import urlsplit

import grpc
import httpx
from openshell._proto import datamodel_pb2, openshell_pb2, openshell_pb2_grpc

CREDENTIAL = "CURSOR_AUTH_TOKEN"
"""The provider's credential: the variable where the sandbox holds the token's placeholder, and
where Cursor's CLI reads a session's token."""
CURSOR_API = "https://api2.cursor.sh"
EXCHANGE_PATH = "/auth/exchange_user_api_key"
RENEW_BEFORE = timedelta(minutes=10)
"""How long before a token ends the keeper replaces it."""
UNKNOWN_LIFETIME = timedelta(minutes=30)
"""How long the keeper keeps a token whose JWT names no end."""
LONGEST_WAIT = timedelta(hours=6)
SHORTEST_WAIT = timedelta(seconds=30)
RETRY = timedelta(seconds=60)
"""How long the keeper waits after a failure, before it tries again."""
HTTP_SECONDS = 30.0

_log = logging.getLogger(__name__)


class KeeperError(Exception):
    """A step failed. The message names the step, and holds no secret."""


@dataclass(frozen=True)
class Token:
    value: str
    expires: datetime | None
    """When the token ends, from its JWT, or ``None`` when it names no end."""


def expiry(token: str) -> datetime | None:
    """The ``exp`` of a JWT, or ``None`` for a token that is no JWT or names no end."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, binascii.Error):
        return None
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(exp, int | float) or isinstance(exp, bool):
        return None
    return datetime.fromtimestamp(exp, UTC)


def exchange(client: httpx.Client, api_key: str, api_url: str = CURSOR_API) -> Token:
    """Trade the API key for a session's token, as Cursor's CLI does."""
    try:
        response = client.post(
            f"{api_url.rstrip('/')}{EXCHANGE_PATH}",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={},
        )
    except httpx.HTTPError as error:
        raise KeeperError(f"Cursor's exchange did not answer: {type(error).__name__}") from None
    if response.status_code in (401, 403):
        raise KeeperError(f"Cursor refused the key: HTTP {response.status_code}")
    if response.status_code != 200:
        raise KeeperError(f"Cursor's exchange answered HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise KeeperError("Cursor's exchange answered no JSON") from None
    value = body.get("accessToken") if isinstance(body, dict) else None
    if not isinstance(value, str) or not value:
        raise KeeperError("Cursor's exchange answered no accessToken")
    return Token(value, expiry(value))


class Gateway:
    """The provider of the token, on the OpenShell gateway."""

    def __init__(self, stub: Any, provider: str, workspace: str) -> None:
        self._stub = stub
        self._provider = provider
        self._scope = datamodel_pb2.WorkspaceSelector(workspace=workspace)

    @classmethod
    def connect(cls, url: str, provider: str, workspace: str) -> Gateway:
        address = urlsplit(url)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise SystemExit(f"M3_GATEWAY_URL={url}: expected an address such as http://host:17670")
        port = address.port or (443 if address.scheme == "https" else 80)
        endpoint = f"{address.hostname}:{port}"
        channel = (
            grpc.secure_channel(endpoint, grpc.ssl_channel_credentials())
            if address.scheme == "https"
            else grpc.insecure_channel(endpoint)
        )
        stub = openshell_pb2_grpc.OpenShellStub(channel)  # type: ignore[no-untyped-call]
        return cls(stub, provider, workspace)

    def hand(self, token: Token) -> None:
        """Give the provider this token: the provider is made, or its token replaced."""
        provider = datamodel_pb2.Provider(
            metadata=datamodel_pb2.ObjectMeta(name=self._provider),
            credentials={CREDENTIAL: token.value},
        )
        try:
            self._stub.GetProvider(
                openshell_pb2.GetProviderRequest(workspace_scope=self._scope, name=self._provider)
            )
        except grpc.RpcError as error:
            if cast(grpc.Call, error).code() != grpc.StatusCode.NOT_FOUND:
                raise KeeperError(f"the gateway: {_said(error)}") from None
            # The provider's type is the id of its profile, which openshell-setup imports.
            provider.type = self._provider
            self._call(
                "CreateProvider",
                openshell_pb2.CreateProviderRequest(workspace_scope=self._scope, provider=provider),
            )
            if token.expires is None:
                return
        update = openshell_pb2.UpdateProviderRequest(workspace_scope=self._scope, provider=provider)
        if token.expires is None:
            update.clear_credential_expiration_keys.append(CREDENTIAL)
        else:
            update.credential_expiration_times[CREDENTIAL].FromDatetime(token.expires)
        self._call("UpdateProvider", update)

    def _call(self, method: str, request: Any) -> None:
        try:
            getattr(self._stub, method)(request)
        except grpc.RpcError as error:
            raise KeeperError(f"the gateway, at {method}: {_said(error)}") from None


def _said(error: grpc.RpcError) -> str:
    call = cast(grpc.Call, error)
    return f"{call.code().name}: {call.details()}"


def wait_after(token: Token, now: datetime) -> timedelta:
    """How long the keeper waits before it replaces this token."""
    if token.expires is None:
        return UNKNOWN_LIFETIME
    return min(max(token.expires - RENEW_BEFORE - now, SHORTEST_WAIT), LONGEST_WAIT)


def keep(
    renew: Callable[[], Token],
    gateway: Gateway,
    *,
    stopped: threading.Event,
    ready: Path | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Hand the gateway a new token, again and again, until ``stopped`` is set."""
    while not stopped.is_set():
        try:
            token = renew()
            gateway.hand(token)
        except KeeperError as failed:
            _log.error("the token of Cursor was not renewed: %s", failed)
            wait = RETRY
        else:
            if ready is not None:
                ready.touch()
            wait = wait_after(token, now())
            ends = "no end" if token.expires is None else f"its end at {token.expires:%H:%M}Z"
            _log.info("the gateway holds a new token of Cursor, with %s", ends)
        stopped.wait(wait.total_seconds())


def main(environ: Mapping[str, str] = os.environ) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stopped = threading.Event()

    def stop(signum: int, frame: FrameType | None) -> None:
        stopped.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    ready = Path(environ["M3_CURSOR_READY_FILE"]) if environ.get("M3_CURSOR_READY_FILE") else None
    api_key = environ.get("CURSOR_API_KEY", "")
    if not api_key:
        _log.info("CURSOR_API_KEY holds no key: Cursor is off, and the keeper waits")
        if ready is not None:
            ready.touch()
        stopped.wait()
        return
    gateway_url = environ.get("M3_GATEWAY_URL")
    if not gateway_url:
        raise SystemExit("M3_GATEWAY_URL names no gateway")
    gateway = Gateway.connect(
        gateway_url,
        environ.get("M3_CURSOR_PROVIDER", "m3-cursor"),
        environ.get("M3_OPENSHELL_WORKSPACE", "default"),
    )
    api_url = environ.get("CURSOR_API_URL", CURSOR_API)
    with httpx.Client(timeout=HTTP_SECONDS) as client:
        keep(lambda: exchange(client, api_key, api_url), gateway, stopped=stopped, ready=ready)


if __name__ == "__main__":
    main()
