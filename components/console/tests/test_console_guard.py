"""Other sites cannot start runs through a person's browser; the console answers its own names."""

from __future__ import annotations

import json

import httpx
import pytest
from console_testing import CATALOG, FakeNeorc, client_for, code_task

from m3_console import Settings, create_app
from m3_console.app import CONTENT_SECURITY_POLICY
from m3_console.guard import host_name

TASK = json.dumps(code_task()).encode()


@pytest.mark.parametrize(
    "content_type",
    [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"],
)
async def test_a_write_that_is_not_json_is_refused(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc, content_type: str | None
) -> None:
    """What a form, or a fetch that needs no preflight, can send from another site."""
    headers = {"content-type": content_type} if content_type else {}

    response = await console.post("/api/code-tasks", content=TASK, headers=headers)

    assert response.status_code == 415
    assert fake_neorc.received == []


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
    console: httpx.AsyncClient, fake_neorc: FakeNeorc, headers: dict[str, str], status: int
) -> None:
    response = await console.post(
        "/api/code-tasks", content=TASK, headers={"content-type": "application/json", **headers}
    )

    assert response.status_code == status
    assert len(fake_neorc.received) == (1 if status == 201 else 0)


@pytest.mark.parametrize("path", ["/ui/", "/api/config", "/api/openapi.json"])
async def test_another_host_name_is_refused(console: httpx.AsyncClient, path: str) -> None:
    """A page whose domain is rebound to the console's address names its own host."""
    response = await console.get(path, headers={"host": "evil.example:8081"})

    assert response.status_code == 400
    assert "M3_FACTORY_CONSOLE_ALLOWED_HOSTS" in response.json()["detail"]
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


async def test_a_write_to_another_host_name_never_reaches_neorc(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    response = await console.post(
        "/api/code-tasks",
        json=code_task(),
        headers={"host": "evil.example:8081", "origin": "http://evil.example:8081"},
    )

    assert response.status_code == 400
    assert fake_neorc.received == []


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

    assert response.status_code == 200 and "/api/code-tasks" in response.json()["paths"]
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


async def test_behind_a_proxy_that_rewrites_host_the_console_s_page_still_writes(
    fake_neorc: FakeNeorc,
) -> None:
    """nginx sends its upstream's name as Host; the browser names the console's public one."""
    app = create_app(
        Settings(
            neorc_url="http://n",
            neorc_token="t",
            catalog=CATALOG,
            allowed_hosts=("console", "console.example"),
        ),
        ui=False,
        transport=httpx.MockTransport(fake_neorc.handle),
    )
    proxied = {"host": "console:8081", "content-type": "application/json"}
    async for http in client_for(app):
        own = await http.post(
            "/api/code-tasks",
            content=TASK,
            headers={
                **proxied,
                "origin": "https://console.example",
                "sec-fetch-site": "same-origin",
            },
        )
        other = await http.post(
            "/api/code-tasks", content=TASK, headers={**proxied, "origin": "https://evil.example"}
        )

    assert own.status_code != 403
    assert other.status_code == 403


@pytest.mark.parametrize(
    "allowed", ["console.example:8443", "CONSOLE.example", "[console.example]:443"]
)
async def test_an_allowed_host_with_a_port_is_its_name(allowed: str) -> None:
    app = create_app(Settings.from_env({"M3_FACTORY_CONSOLE_ALLOWED_HOSTS": allowed}), ui=False)
    async for http in client_for(app):
        for host in ("console.example:8443", "console.example"):
            assert (await http.get("/api/config", headers={"host": host})).status_code == 200


async def test_settings_given_in_code_drop_the_port_too() -> None:
    app = create_app(Settings(allowed_hosts=("console.example:8443",)), ui=False)
    async for http in client_for(app):
        response = await http.get("/api/config", headers={"host": "console.example:8443"})

        assert response.status_code == 200


@pytest.mark.parametrize(
    "headers", [{"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"}]
)
async def test_another_site_reads_no_list(
    console: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await console.get("/api/code-task/options", headers=headers)

    assert response.status_code == 403
