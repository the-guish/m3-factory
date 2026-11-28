"""Each endpoint serves one role: ``401`` for an unknown token, ``403`` for another role's."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, WORKER_TOKEN, client

ADMIN_ENDPOINTS = ["/tasks", "/results/claim", "/results/an-id/ack"]
WORKER_ENDPOINTS = [
    "/tasks/claim",
    "/tasks/an-id/claim",
    "/tasks/an-id/heartbeat",
    "/tasks/an-id/result",
]


@pytest.mark.parametrize("path", ADMIN_ENDPOINTS + WORKER_ENDPOINTS)
@pytest.mark.parametrize("token", [None, "a-token-nobody-holds"])
async def test_an_unknown_token_gets_401(app: FastAPI, path: str, token: str | None) -> None:
    async with client(app, token) as stranger:
        response = await stranger.post(path, json={})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("token", "role", "paths"),
    [(WORKER_TOKEN, "worker", ADMIN_ENDPOINTS), (ADMIN_TOKEN, "admin", WORKER_ENDPOINTS)],
)
async def test_a_token_on_another_roles_endpoint_gets_403(
    app: FastAPI, token: str, role: str, paths: list[str]
) -> None:
    async with client(app, token) as other:
        for path in paths:
            response = await other.post(path, json={})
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
        "/tasks/{task_id}/claim",
        "/tasks/{task_id}/heartbeat",
        "/tasks/{task_id}/result",
    ]
    assert {method for path in spec["paths"].values() for method in path} == {"post"}


async def test_the_server_needs_the_tokens_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from m3_task_queue.app import create_app

    monkeypatch.delenv("M3_QUEUE_TOKENS_FILE", raising=False)
    with pytest.raises(RuntimeError, match="M3_QUEUE_TOKENS_FILE"):
        create_app()
