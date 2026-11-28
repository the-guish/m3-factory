"""The token of the worker's sandbox: what lets the sandbox through ``cred-proxy``.

The worker asks ``cred-authz`` for one token per sandbox, for every repository that the
sandbox keeps. The gateway holds the token as a provider, so the sandbox holds a placeholder
alone (docs/architecture/components.md, "The sandbox's token").
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from openshell import GatewayError, SandboxClient, SandboxError
from openshell._proto import datamodel_pb2, openshell_pb2

from m3_worker.settings import Settings
from m3_worker.tasks import TaskFailedError

REQUEST_SECONDS = 10.0

_log = logging.getLogger(__name__)


class SandboxToken:
    """Mints, extends and revokes the token of one sandbox, and keeps its provider."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        least_seconds: float = 1.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        access = settings.credentials
        self._least_seconds = least_seconds
        """The shortest wait before an extension, as a token nears its end."""
        self._clock = clock
        self._sleep = sleep
        self._settings = settings
        verify: ssl.SSLContext | bool = True
        if access.ca_file is not None:
            verify = ssl.create_default_context(cafile=str(access.ca_file))
        self._http = httpx.AsyncClient(
            base_url=access.url,
            headers={"Authorization": f"Bearer {access.token_file.read_text().strip()}"},
            timeout=REQUEST_SECONDS,
            verify=verify,
            transport=transport,
        )
        self._id: str | None = None
        self._extending: asyncio.Task[None] | None = None
        self.lost = asyncio.Event()
        """Set when ``cred-authz`` no longer knows the token, or when the token ended with no
        extension. The sandbox is then made again."""

    async def mint(self, name: str) -> str:
        """A token for the sandbox of this name, for every repository of the settings."""
        answer = await self._ask(
            "POST",
            "/tokens",
            {
                "task": name,
                "repositories": list(self._settings.repositories),
                "deadline": self._deadline(),
            },
        )
        self._id = str(answer["id"])
        self.lost.clear()
        self._extending = asyncio.create_task(self._extend(_ends(answer)))
        return str(answer["token"])

    async def revoke(self) -> None:
        """End the token, as its sandbox ends. A token already gone is no failure."""
        if self._extending is not None:
            self._extending.cancel()
            self._extending = None
        token, self._id = self._id, None
        if token is None:
            return
        try:
            await self._http.delete(f"/tokens/{token}")
        except httpx.HTTPError as error:
            _log.warning("the sandbox's token was not revoked, and ends by itself: %s", error)

    async def close(self) -> None:
        await self.revoke()
        await self._http.aclose()

    def _deadline(self) -> str:
        hours = self._settings.credentials.token_hours
        return (self._clock() + timedelta(hours=hours)).isoformat()

    async def _extend(self, ends: datetime) -> None:
        """Move the token's end forward while the sandbox lives. A dead worker's token lapses.

        cred-authz answers a token's true end, which may come before the end that the worker
        asked for. Each extension comes a quarter into what is left of that life, so a failed
        one is tried again three times before the token ends.
        """
        while True:
            left = (ends - self._clock()).total_seconds()
            await self._sleep(max(left / 4, self._least_seconds))
            try:
                response = await self._http.put(
                    f"/tokens/{self._id}", json={"deadline": self._deadline()}
                )
            except httpx.HTTPError as error:
                _log.warning("the sandbox's token was not extended this time: %s", error)
                if self._ended(ends):
                    return
                continue
            if response.status_code == 404:
                # cred-authz forgot the token as it restarted, or the token ended.
                _log.warning("cred-authz knows the sandbox's token no more")
                self.lost.set()
                return
            if response.is_error:
                _log.warning(
                    "cred-authz answered %d to the token's extension", response.status_code
                )
                if self._ended(ends):
                    return
                continue
            ends = _ends(response.json())

    def _ended(self, ends: datetime) -> bool:
        """Whether the token ended with no extension. The sandbox then holds a dead token."""
        if self._clock() < ends:
            return False
        _log.warning("the sandbox's token ended before cred-authz extended it")
        self.lost.set()
        return True

    async def _ask(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._http.request(method, path, json=body)
        except httpx.HTTPError as error:
            raise TaskFailedError(f"cred-authz gave no token: {type(error).__name__}") from None
        if response.is_error:
            raise TaskFailedError(
                f"cred-authz gave no token: it answered {response.status_code} to {method} {path}"
            )
        answer: dict[str, Any] = response.json()
        return answer


def _ends(answer: dict[str, Any]) -> datetime:
    """The token's true end, as cred-authz answered it."""
    return datetime.fromisoformat(str(answer["expires"]))


def create_provider(
    gateway: SandboxClient, workspace: str, name: str, settings: Settings, token: str
) -> None:
    """Give the gateway the token, as a provider that the sandbox gets a placeholder of."""
    access = settings.credentials
    request = openshell_pb2.CreateProviderRequest(
        workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=workspace),
        provider=datamodel_pb2.Provider(
            metadata=datamodel_pb2.ObjectMeta(name=name),
            type=access.provider_type,
            # One token under two variables: the profile places each in its own header.
            credentials={access.token_env: token, access.api_key_env: token},
        ),
    )
    try:
        # The SDK of this version has no call of its own for a provider.
        gateway._stub.CreateProvider(request, timeout=REQUEST_SECONDS)
    except (GatewayError, SandboxError) as error:
        raise TaskFailedError(f"the gateway took no provider for the sandbox: {error}") from None


def delete_provider(gateway: SandboxClient, workspace: str, name: str) -> None:
    """Take the token's provider off the gateway. A provider already gone is no failure."""
    request = openshell_pb2.DeleteProviderRequest(
        workspace_scope=datamodel_pb2.WorkspaceSelector(workspace=workspace),
        name=name,
        allow_missing=True,
    )
    try:
        gateway._stub.DeleteProvider(request, timeout=REQUEST_SECONDS)
    except (GatewayError, SandboxError) as error:
        _log.warning("the provider %s stays on the gateway: %s", name, error)
