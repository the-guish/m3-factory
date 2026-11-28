"""Each endpoint serves one role: ``401`` for an unknown token, ``403`` for another role's."""

from __future__ import annotations

from collections.abc import Awaitable

import httpx
import pytest
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, WORKER_TOKEN, client

ADMIN_ENDPOINTS = [
    ("POST", "/tasks"),
    ("GET", "/tasks/an-id"),
    ("POST", "/results/claim"),
    ("POST", "/results/an-id/ack"),
]
WORKER_ENDPOINTS = [
    ("POST", "/tasks/claim"),
    ("POST", "/tasks/an-id/claim"),
    ("POST", "/tasks/an-id/heartbeat"),
    ("POST", "/tasks/an-id/result"),
]


def call(http: httpx.AsyncClient, method: str, path: str) -> Awaitable[httpx.Response]:
    return http.request(method, path, json={} if method == "POST" else None)


@pytest.mark.parametrize(("method", "path"), ADMIN_ENDPOINTS + WORKER_ENDPOINTS)
@pytest.mark.parametrize("token", [None, "a-token-nobody-holds"])
async def test_an_unknown_token_gets_401(
    app: FastAPI, method: str, path: str, token: str | None
) -> None:
    async with client(app, token) as stranger:
        response = await call(stranger, method, path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("token", "role", "endpoints"),
    [(WORKER_TOKEN, "worker", ADMIN_ENDPOINTS), (ADMIN_TOKEN, "admin", WORKER_ENDPOINTS)],
)
async def test_a_token_on_another_roles_endpoint_gets_403(
    app: FastAPI, token: str, role: str, endpoints: list[tuple[str, str]]
) -> None:
    async with client(app, token) as other:
        for method, path in endpoints:
            response = await call(other, method, path)
            assert response.status_code == 403, path
            assert response.json() == {"detail": f"the {role} role has no access to this endpoint"}


async def test_the_spec_is_served_to_anyone(app: FastAPI) -> None:
    async with client(app, None) as anyone:
        spec = (await anyone.get("/openapi.json")).json()
    assert sorted(spec["paths"]) == [
        "/results/claim",
        "/results/{task_id}/ack",
        "/tasks",
        "/tasks/claim",
        "/tasks/{task_id}",
        "/tasks/{task_id}/claim",
        "/tasks/{task_id}/heartbeat",
        "/tasks/{task_id}/result",
    ]
    methods = {path: sorted(spec["paths"][path]) for path in spec["paths"]}
    assert {path for path, verbs in methods.items() if verbs != ["post"]} == {"/tasks/{task_id}"}
    assert methods["/tasks/{task_id}"] == ["get"]
    read = spec["paths"]["/tasks/{task_id}"]["get"]["responses"]
    assert read["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TaskRecord"
    }
    assert set(read) >= {"200", "401", "403", "404"}


async def test_the_server_needs_the_tokens_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from m3_task_queue.app import create_app

    monkeypatch.delenv("M3_QUEUE_TOKENS_FILE", raising=False)
    with pytest.raises(RuntimeError, match="M3_QUEUE_TOKENS_FILE"):
        create_app()
