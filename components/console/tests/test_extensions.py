"""The screens of extensions: their manifests, their files, and the runs they start."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from console_testing import NEORC_URL, RUN_ID, TOKEN, FakeNeorc, client_for

from m3_console import Settings, create_app
from m3_console.extensions import ExtensionError, Extensions
from m3_console.settings import SettingsError

SCREEN: dict[str, Any] = {
    "id": "word-count",
    "title": "Word count",
    "module": "word-count.ts",
    "flows": ["acme_word_count"],
    "styles": ["acme.css"],
}


def pack(root: Path, name: str = "acme", screens: list[Any] | None = None) -> Path:
    """A pack's compiled ui/, as the console's image holds it."""
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"screens": screens or [SCREEN]}))
    (folder / "word-count.js").write_text("export function mount(root, host) {}\n")
    (folder / "acme.css").write_text(".acme-form { display: grid; }\n")
    return folder


def run_answer(request: httpx.Request) -> httpx.Response:
    flow = request.url.path.split("/")[3]
    return httpx.Response(201, json={"id": RUN_ID, "flow": flow, "status": "pending"})


@pytest.fixture
async def console(tmp_path: Path, fake_neorc: FakeNeorc) -> AsyncIterator[httpx.AsyncClient]:
    pack(tmp_path)
    fake_neorc.answer = run_answer
    settings = Settings(
        neorc_url=NEORC_URL,
        neorc_token=TOKEN,
        neorc_ui_url="https://neorc.example",
        extensions=Extensions.from_directory(tmp_path),
    )
    app = create_app(settings, ui=False, transport=httpx.MockTransport(fake_neorc.handle))
    async for c in client_for(app):
        yield c


async def test_the_console_lists_each_screen_with_its_files(
    console: httpx.AsyncClient,
) -> None:
    response = await console.get("/api/extensions")

    assert response.status_code == 200
    assert response.json() == {
        "screens": [
            {
                "pack": "acme",
                "id": "word-count",
                "title": "Word count",
                "module": "/extensions/acme/word-count.js",
                "styles": ["/extensions/acme/acme.css"],
                "flows": ["acme_word_count"],
                "menu": True,
            }
        ]
    }


async def test_the_console_serves_the_compiled_module(console: httpx.AsyncClient) -> None:
    response = await console.get("/extensions/acme/word-count.js")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert "default-src 'self'" in response.headers["content-security-policy"]


async def test_a_screen_starts_a_run_of_its_flow(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    inputs = {"text": "three short words"}

    response = await console.post("/api/flows/acme_word_count/runs", json={"inputs": inputs})

    assert response.status_code == 201, response.text
    assert response.json() == {
        "run_id": RUN_ID,
        "flow": "acme_word_count",
        "status": "pending",
        "run_url": f"https://neorc.example/ui/#/runs/{RUN_ID}",
    }
    [sent] = fake_neorc.received
    assert sent.url == f"{NEORC_URL}/neorc/flows/acme_word_count/runs"
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert fake_neorc.body() == {"inputs": inputs}


async def test_a_flow_that_no_screen_names_is_not_started(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    for flow in ("m3_code_task", "acme_other"):
        response = await console.post(f"/api/flows/{flow}/runs", json={"inputs": {}})
        assert response.status_code == 404
    assert fake_neorc.received == []


@pytest.mark.parametrize(
    "body", [{}, {"inputs": []}, {"inputs": {}, "flow": "x"}, {"inputs": "text"}]
)
async def test_the_body_holds_the_inputs_alone(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc, body: dict[str, Any]
) -> None:
    response = await console.post("/api/flows/acme_word_count/runs", json=body)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["inputs"]
    assert fake_neorc.received == []


async def test_a_write_from_another_site_is_refused(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    response = await console.post(
        "/api/flows/acme_word_count/runs",
        json={"inputs": {}},
        headers={"origin": "https://evil.example", "sec-fetch-site": "cross-site"},
    )

    assert response.status_code == 403
    assert fake_neorc.received == []


async def test_a_flow_the_manager_lacks_names_the_pack_s_flows(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    fake_neorc.answer = lambda request: httpx.Response(404, json={"detail": "no flow"})

    response = await console.post("/api/flows/acme_word_count/runs", json={"inputs": {}})

    assert response.status_code == 502
    assert response.json()["detail"] == (
        "neorc's manager holds no flow acme_word_count: upload the flows/ of its extension's pack."
    )


async def test_without_extensions_there_is_no_screen() -> None:
    app = create_app(Settings(), ui=False)
    async for console in client_for(app):
        assert (await console.get("/api/extensions")).json() == {"screens": []}
        assert (await console.get("/extensions/acme/word-count.js")).status_code == 404
        response = await console.post("/api/flows/acme_word_count/runs", json={"inputs": {}})
        assert response.status_code == 404


def test_a_folder_without_a_manifest_has_no_screen(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    pack(tmp_path, "acme")

    extensions = Extensions.from_directory(tmp_path)

    assert [s.pack for s in extensions.screens] == ["acme"]
    assert extensions.flows == {"acme_word_count"}


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"module": "missing.ts"}, "acme/missing.js is not in the build"),
        ({"module": "../word-count.js"}, "is not a plain path"),
        ({"module": "/word-count.js"}, "is not a plain path"),
        ({"module": "acme.css"}, "is not a .ts or .js module"),
        ({"styles": ["../x.css"]}, "is not a plain path"),
        ({"id": "Word Count"}, "screens[0].id"),
        ({"title": " "}, "screens[0].title"),
        ({"flows": []}, "screens[0].flows"),
        ({"flows": ["a/b"]}, "screens[0].flows"),
        ({"menu": "no"}, "screens[0].menu"),
        ({"script": "x"}, "unknown fields script"),
    ],
)
def test_a_wrong_manifest_says_what_is_wrong(
    tmp_path: Path, change: dict[str, Any], says: str
) -> None:
    pack(tmp_path, screens=[{**SCREEN, **change}])

    with pytest.raises(ExtensionError, match=says.replace("[", r"\[").replace("]", r"\]")):
        Extensions.from_directory(tmp_path)


def test_a_screen_off_the_menu_may_start_no_flow_and_has_a_route(tmp_path: Path) -> None:
    task_screen = {"id": "ack", "title": "Acknowledge", "module": "word-count.ts", "menu": False}
    pack(tmp_path, screens=[SCREEN, task_screen])

    extensions = Extensions.from_directory(tmp_path)

    ack = extensions.screen("x/acme/ack")
    assert ack is not None
    assert (ack.menu, ack.flows, ack.route) == (False, (), "x/acme/ack")
    assert extensions.screen("x/acme/word-count") is not None
    assert extensions.screen("x/acme/nothing") is None
    assert extensions.flows == {"acme_word_count"}


def test_a_screen_listed_twice_is_refused(tmp_path: Path) -> None:
    pack(tmp_path, screens=[SCREEN, SCREEN])

    with pytest.raises(ExtensionError, match="the screen word-count is listed twice"):
        Extensions.from_directory(tmp_path)


def test_a_pack_s_name_is_plain(tmp_path: Path) -> None:
    pack(tmp_path, "Acme Pack")

    with pytest.raises(ExtensionError, match="Acme Pack: a pack's name"):
        Extensions.from_directory(tmp_path)


def test_the_variable_names_the_folder_and_a_wrong_one_stops_the_start(tmp_path: Path) -> None:
    pack(tmp_path)

    settings = Settings.from_env({"M3_FACTORY_CONSOLE_EXTENSIONS_DIR": str(tmp_path)})

    assert [s.id for s in settings.extensions.screens] == ["word-count"]
    with pytest.raises(SettingsError, match="M3_FACTORY_CONSOLE_EXTENSIONS_DIR=/no/such"):
        Settings.from_env({"M3_FACTORY_CONSOLE_EXTENSIONS_DIR": "/no/such"})
