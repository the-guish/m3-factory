"""Other sites cannot publish through a person's browser, and the console answers its own names."""

from __future__ import annotations

import httpx
import pytest
from console_testing import FakeQueue, client_for, new_task

from m3_console import Settings, create_app
from m3_console.app import CONTENT_SECURITY_POLICY
from m3_console.guard import host_name

TASK = b'{"inputs": {"x": 1}, "deadline": "2100-01-01T00:00:00Z"}'


@pytest.mark.parametrize(
    "content_type",
    [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"],
)
async def test_a_write_that_is_not_json_is_refused(
    console: httpx.AsyncClient, fake_queue: FakeQueue, content_type: str | None
) -> None:
    """What a form, or a fetch that needs no preflight, can send from another site."""
    headers = {"content-type": content_type} if content_type else {}

    response = await console.post("/api/tasks", content=TASK, headers=headers)

    assert response.status_code == 415
    assert fake_queue.received == []


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"origin": "https://evil.example"}, 403),
        ({"origin": "http://localhost.evil.example"}, 403),
        ({"origin": "null"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"origin": "http://localhost", "sec-fetch-site": "same-origin"}, 201),
        ({"sec-fetch-site": "none"}, 201),
        ({}, 201),
    ],
)
async def test_a_write_from_another_site_is_refused(
    console: httpx.AsyncClient, fake_queue: FakeQueue, headers: dict[str, str], status: int
) -> None:
    response = await console.post(
        "/api/tasks", content=TASK, headers={"content-type": "application/json", **headers}
    )

    assert response.status_code == status
    assert len(fake_queue.received) == (1 if status == 201 else 0)


@pytest.mark.parametrize("path", ["/ui/", "/api/config", "/api/openapi.json"])
async def test_another_host_name_is_refused(console: httpx.AsyncClient, path: str) -> None:
    """A page whose domain is rebound to the console's address names its own host."""
    response = await console.get(path, headers={"host": "evil.example:8081"})

    assert response.status_code == 400
    assert "M3_FACTORY_CONSOLE_ALLOWED_HOSTS" in response.json()["detail"]
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


async def test_a_write_to_another_host_name_never_reaches_the_task_queue(
    console: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    response = await console.post(
        "/api/tasks",
        json=new_task(x=1),
        headers={"host": "evil.example:8081", "origin": "http://evil.example:8081"},
    )

    assert response.status_code == 400
    assert fake_queue.received == []


async def test_a_probe_reaches_health_by_any_address(console: httpx.AsyncClient) -> None:
    response = await console.get("/health", headers={"host": "10.0.3.7:8081"})

    assert response.status_code == 200


@pytest.mark.parametrize("host", ["localhost:8081", "127.0.0.1:8081", "[::1]:8081", "LOCALHOST"])
async def test_the_default_names_are_this_host_s(console: httpx.AsyncClient, host: str) -> None:
    assert (await console.get("/api/config", headers={"host": host})).status_code == 200


async def test_the_settings_name_the_hosts() -> None:
    app = create_app(Settings(allowed_hosts=("console.example",)), ui=False)
    async for http in client_for(app):
        named = await http.get("/api/config", headers={"host": "console.example"})
        local = await http.get("/api/config")

        assert named.status_code == 200
        assert local.status_code == 400


async def test_a_star_allows_any_host() -> None:
    async for http in client_for(create_app(Settings(allowed_hosts=("*",)), ui=False)):
        assert (await http.get("/api/config", headers={"host": "x.example"})).status_code == 200


@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("localhost:8081", "localhost"),
        ("[::1]:8081", "::1"),
        ("[::1]", "::1"),
        ("Ex.COM", "ex.com"),
    ],
)
def test_host_name(header: str, name: str) -> None:
    assert host_name(header) == name


@pytest.mark.parametrize("path", ["/api/docs", "/docs", "/redoc", "/api/redoc"])
async def test_no_docs_page_runs_beside_the_api(console: httpx.AsyncClient, path: str) -> None:
    """FastAPI's docs pages load Swagger UI from a CDN, with inline script."""
    assert (await console.get(path)).status_code == 404


async def test_the_spec_stays_under_the_policy(console: httpx.AsyncClient) -> None:
    response = await console.get("/api/openapi.json")

    assert response.status_code == 200 and "/api/tasks" in response.json()["paths"]
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
