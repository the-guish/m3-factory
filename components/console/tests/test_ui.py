"""The UI served beside the API, as neorc's manager serves its own."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
from console_testing import client_for

from m3_console import Settings, create_app
from m3_console.app import CONTENT_SECURITY_POLICY
from m3_console.ui import STATIC, static_dir


async def test_the_ui_is_served_at_its_prefix_and_the_root_leads_there(
    console: httpx.AsyncClient,
) -> None:
    root = await console.get("/")
    bare = await console.get("/ui")
    index = await console.get("/ui/")
    script = await console.get("/ui/app.js")
    missing = await console.get("/ui/nothing.js")

    assert root.status_code == 307 and root.headers["location"] == "ui/"
    assert bare.status_code == 307 and bare.headers["location"].endswith("/ui/")
    assert index.status_code == 200 and index.text.startswith("<!doctype html>")
    assert script.status_code == 200 and script.text == "console.log('ui')"
    assert missing.status_code == 404


async def test_the_browser_checks_every_file_again(console: httpx.AsyncClient) -> None:
    for path in ("/ui/", "/ui/app.js"):
        response = await console.get(path)

        assert response.headers["cache-control"] == "no-cache"
        assert "etag" in response.headers


async def test_the_ui_and_the_api_carry_the_security_headers(console: httpx.AsyncClient) -> None:
    for path in ("/ui/", "/ui/app.js", "/api/config", "/health"):
        response = await console.get(path)

        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "same-origin"


async def test_without_a_ui_the_api_stands_alone() -> None:
    async for http in client_for(create_app(Settings(), ui=False)):
        assert (await http.get("/ui/")).status_code == 404
        assert (await http.get("/")).status_code == 404
        assert (await http.get("/health")).json() == {"status": "ok"}


async def test_settings_can_name_another_ui(static: Path) -> None:
    async for http in client_for(create_app(Settings(ui_dir=static))):
        assert (await http.get("/ui/app.js")).text == "console.log('ui')"


def test_a_folder_without_index_html_is_refused(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"index\.html"):
        create_app(Settings(), ui=tmp_path)


# The UI in the package, under the Content-Security-Policy: no inline script, no inline event
# handler, no style attribute. The browser would refuse each of them.

SHIPPED = sorted(p for p in STATIC.iterdir() if p.suffix in {".html", ".js"})


def test_the_package_holds_the_ui() -> None:
    assert static_dir() == STATIC
    assert {"index.html", "app.js", "style.css", "themes.css"} <= {p.name for p in STATIC.iterdir()}


def test_index_html_has_no_inline_script() -> None:
    html = (STATIC / "index.html").read_text()

    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, flags=re.S)
    assert scripts, "index.html loads its scripts"
    for attrs, body in scripts:
        assert "src=" in attrs and not body.strip(), f"inline script: {body[:80]!r}"


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.name)
def test_no_inline_handler_or_style_attribute(path: Path) -> None:
    text = path.read_text()

    assert not re.search(r"""\son[a-z]+\s*=\s*["']""", text), "an inline event handler"
    assert not re.search(r"""\sstyle\s*=\s*["']""", text), "a style attribute"


def test_the_code_task_screen_keeps_its_hooks_for_a_browser_test() -> None:
    """README.md, "Screens": the hook of a started run, and the menu's entry."""
    script = (STATIC / "app.js").read_text()
    index = (STATIC / "index.html").read_text()

    assert 'data-testid="run-started"' in script
    assert "data-run-id=" in script
    assert '<a href="#/code-task" data-top="code-task">' in index
    assert "+ Code Task</a>" in index


def test_my_runs_is_on_the_menu_and_keeps_its_hooks_for_a_browser_test() -> None:
    """README.md, "Screens": the menu's entry, the list of the runs, and each run's row."""
    script = (STATIC / "app.js").read_text()
    index = (STATIC / "index.html").read_text()

    assert '<a href="#/my-runs" data-top="my-runs">' in index
    assert "My Runs</a>" in index
    assert 'data-testid="my-runs"' in script
    assert '<tr data-run-id="' in script


def test_my_queue_is_on_the_menu_below_my_runs_and_keeps_its_hooks() -> None:
    """README.md, "Screens": the menu's entry, the list of the tasks, and each task's row."""
    script = (STATIC / "app.js").read_text()
    index = (STATIC / "index.html").read_text()

    assert index.index("My Runs</a>") < index.index('<a href="#/my-queue" data-top="my-queue">')
    assert "My Queue</a>" in index
    assert 'data-testid="my-queue"' in script
    assert '<tr data-task-id="' in script


def test_the_menu_holds_five_screens_and_no_workers_note() -> None:
    """README.md, "Screens": neorc reports no workers, so the console has no Workers screen."""
    script = (STATIC / "app.js").read_text()
    index = (STATIC / "index.html").read_text()

    tops = re.findall(r'<a href="#/([a-z-]+)" data-top="\1">', index)
    assert tops == ["code-task", "my-runs", "my-queue", "queues", "tasks"]
    assert "mockflag" not in index
    assert 'top === "workers"' not in script


def test_a_screen_off_the_menu_stays_off_it_and_my_queue_opens_a_task_s_screen() -> None:
    """docs/architecture/extensions.md, "A task's screen"."""
    script = (STATIC / "app.js").read_text()

    assert "if (s.menu === false) continue;" in script
    assert "t.screen_url" in script
    assert "completeTask: (id, result) =>" in script
