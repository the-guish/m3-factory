"""A person on the screen of an extension, in a real browser: tests/extensions/run.sh runs it.

The console lists acme's screens beside its own, loads the module of "Word count" from the
pack's compiled ui/, and the screen starts a run of acme_word_count through the console.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any

from playwright.sync_api import ConsoleMessage, Page, expect

RUN_TIMEOUT = 60.0


def test_a_person_counts_words_on_acme_s_screen(page: Page) -> None:
    errors: list[str] = []
    page.on("console", lambda message: errors.extend(_error_of(message)))
    page.goto("/")

    page.get_by_role("link", name="Word count").click()

    expect(page).to_have_url("/ui/#/x/acme/word-count")
    expect(page.get_by_role("heading", name="Word count")).to_be_visible()
    page.get_by_label("Text").fill("one two three\nfour five")
    page.get_by_role("button", name="Count the words").click()
    status = page.get_by_test_id("acme-status")
    expect(status).to_contain_text("Run started")
    expect(status.get_by_role("link", name="Open the run in neorc")).to_be_visible()
    run_id = status.get_attribute("data-run-id")
    assert run_id
    run = _run_when_ended(run_id)
    assert run["status"] == "succeeded", run
    assert run["output"] == {"words": 5, "lines": 2}
    assert errors == []


def test_the_quick_fix_screen_says_the_console_s_refusal(page: Page) -> None:
    page.goto("/ui/#/x/acme/quick-fix")

    page.route(
        "**/api/flows/acme_code_task/runs",
        lambda route: route.fulfill(
            status=502, json={"detail": "neorc's manager refused the run: no"}
        ),
    )
    page.get_by_label("Repository").fill("acme/web")
    page.get_by_label("Fix").fill("Fix the typo in the README.")
    page.get_by_role("button", name="Start the fix").click()

    expect(page.get_by_test_id("acme-status")).to_have_text("neorc's manager refused the run: no")


def test_leaving_a_screen_shows_the_console_s_own(page: Page) -> None:
    page.goto("/ui/#/x/acme/word-count")
    expect(page.get_by_role("button", name="Count the words")).to_be_visible()

    page.get_by_role("link", name="Tasks").click()

    expect(page.get_by_role("heading", name="Tasks")).to_be_visible()
    expect(page.get_by_role("button", name="Count the words")).to_have_count(0)


def test_an_unknown_screen_says_so(page: Page) -> None:
    page.goto("/ui/#/x/acme/nothing")

    expect(page.get_by_role("heading", name="Screen not found")).to_be_visible()


def _run_when_ended(run_id: str) -> dict[str, Any]:
    address, token = os.environ["M3_NEORC_URL"], os.environ["M3_NEORC_TOKEN"]
    request = urllib.request.Request(
        f"{address}/neorc/runs/{run_id}", headers={"Authorization": f"Bearer {token}"}
    )
    deadline = time.monotonic() + RUN_TIMEOUT
    while True:
        with urllib.request.urlopen(request, timeout=10) as answer:
            run: dict[str, Any] = json.load(answer)
        if run["status"] not in {"active", "pending"} or time.monotonic() > deadline:
            return run
        time.sleep(1)


def _error_of(message: ConsoleMessage) -> list[str]:
    if message.location.get("url", "").endswith("/favicon.ico"):
        return []
    return [message.text] if message.type == "error" else []
