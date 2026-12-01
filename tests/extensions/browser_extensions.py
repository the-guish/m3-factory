"""A person on the screens of the extensions, in a real browser: tests/extensions/run.sh runs it.

The console lists sec-triage's and multi-review's screens beside its own, loads each module from
its pack's compiled ui/, and each screen starts a run of its flow through the console. The code
worker's runners ask the stand-in agent. multi-review's screen starts review_with_report, whose
report waits on neorc's external queue review-ack: the test acknowledges it there, as
neorc's caller m3-tests.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

import pytest
from playwright.sync_api import Browser, ConsoleMessage, Page, expect

RUN_TIMEOUT = 60.0
PULL_REQUEST = "https://github.com/example/web/pull/11"


@pytest.fixture
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    """Every request carries the secret of the console's caller m3-tests: nobody signs in at
    Keycloak here."""
    secret = os.environ["M3_CONSOLE_CALLER_SECRET"]
    headers = {"Authorization": f"Bearer {secret}"}
    return {**browser_context_args, "extra_http_headers": headers}


def test_a_person_triages_a_pull_request(page: Page) -> None:
    errors: list[str] = []
    page.on("console", lambda message: errors.extend(_error_of(message)))
    page.goto("/")
    expect(page.locator("#profile")).to_contain_text("m3-tests")

    page.get_by_role("link", name="Security triage").click()

    expect(page).to_have_url("/ui/#/x/sec-triage/triage")
    expect(page.get_by_role("heading", name="Security triage")).to_be_visible()
    page.get_by_label("Pull request").fill(PULL_REQUEST)
    page.get_by_role("button", name="Triage the pull request").click()
    status = page.get_by_test_id("sec-status")
    expect(status).to_contain_text("Run started")
    expect(status.get_by_role("link", name="Open the run in neorc")).to_be_visible()
    run_id = status.get_attribute("data-run-id")
    assert run_id
    run = _run_when_ended(run_id)
    assert run["status"] == "succeeded", run
    assert run["output"]["pull_request"] == PULL_REQUEST
    assert run["output"]["reviewed_by"] == {"model": "claude-fable-5-2", "effort": "xhigh"}

    # The screen's run shows in My Runs. The caller m3-tests is no person, so its runs are
    # those that the console started as its own caller at neorc.
    page.get_by_role("link", name="My Runs").click()
    expect(page.locator("#my-runs-whose")).to_contain_text("started as m3-console")
    mine = page.get_by_test_id("my-runs").locator(f'tr[data-run-id="{run_id}"]')
    expect(mine).to_contain_text("sec_triage")
    expect(mine).to_contain_text(PULL_REQUEST)
    expect(mine.locator(".badge")).to_have_text("succeeded")
    assert errors == []


def test_a_person_s_runs_are_theirs_alone(page: Page, browser: Browser, base_url: str) -> None:
    """The caller of the tests calls for a person, as the console does for the person signed
    in: neorc records the person, and My Runs lists their runs alone."""
    page.goto("/ui/#/x/sec-triage/triage")
    page.get_by_label("Pull request").fill(PULL_REQUEST)
    page.get_by_role("button", name="Triage the pull request").click()
    expect(page.get_by_test_id("sec-status")).to_contain_text("Run started")
    of_the_caller = page.get_by_test_id("sec-status").get_attribute("data-run-id")

    secret = os.environ["M3_CONSOLE_CALLER_SECRET"]
    as_grace = {"Authorization": f"Bearer {secret}", "Oneberth-User": "grace-of-the-journey"}
    context = browser.new_context(base_url=base_url, extra_http_headers=as_grace)
    try:
        grace = context.new_page()
        grace.goto("/ui/#/x/sec-triage/triage")
        expect(grace.locator("#profile")).to_contain_text("grace-of-the-journey")
        grace.get_by_label("Pull request").fill(PULL_REQUEST)
        grace.get_by_role("button", name="Triage the pull request").click()
        expect(grace.get_by_test_id("sec-status")).to_contain_text("Run started")
        hers = grace.get_by_test_id("sec-status").get_attribute("data-run-id")
        assert hers and of_the_caller and hers != of_the_caller
        started_by = _run_when_ended(hers)["started_by"]
        assert (started_by["kind"], started_by["id"]) == ("user", "grace-of-the-journey")

        grace.get_by_role("link", name="My Runs").click()
        expect(grace.locator("#my-runs-whose")).to_contain_text("started by you")
        mine = grace.get_by_test_id("my-runs")
        expect(mine.locator(f'tr[data-run-id="{hers}"]')).to_be_visible()
        expect(mine.locator(f'tr[data-run-id="{of_the_caller}"]')).to_have_count(0)
    finally:
        context.close()


def test_the_browser_refuses_what_is_not_a_pull_request(page: Page) -> None:
    started: list[str] = []
    page.on("request", lambda r: started.append(r.url) if "/api/flows/" in r.url else None)
    page.goto("/ui/#/x/sec-triage/triage")

    page.get_by_label("Pull request").fill("https://github.com/example/web/issues/3")
    page.get_by_role("button", name="Triage the pull request").click()

    expect(page.get_by_label("Pull request")).to_have_js_property("validity.valid", False)
    assert started == []


def test_the_screen_says_the_console_s_refusal(page: Page) -> None:
    page.goto("/ui/#/x/sec-triage/triage")
    page.route(
        "**/api/flows/sec_triage/runs",
        lambda route: route.fulfill(
            status=502, json={"detail": "neorc's manager refused the run: no"}
        ),
    )

    page.get_by_label("Pull request").fill(PULL_REQUEST)
    page.get_by_role("button", name="Triage the pull request").click()

    expect(page.get_by_test_id("sec-status")).to_have_text("neorc's manager refused the run: no")


def test_leaving_a_screen_shows_the_console_s_own(page: Page) -> None:
    page.goto("/ui/#/x/sec-triage/triage")
    expect(page.get_by_role("button", name="Triage the pull request")).to_be_visible()

    page.get_by_role("link", name="Tasks").click()

    expect(page.get_by_role("heading", name="Tasks")).to_be_visible()
    expect(page.get_by_role("button", name="Triage the pull request")).to_have_count(0)


def test_an_unknown_screen_says_so(page: Page) -> None:
    page.goto("/ui/#/x/sec-triage/nothing")

    expect(page.get_by_role("heading", name="Screen not found")).to_be_visible()


def test_a_person_edits_the_reviewers_and_starts_a_review_with_report(page: Page) -> None:
    errors: list[str] = []
    page.on("console", lambda message: errors.extend(_error_of(message)))
    page.goto("/")
    page.get_by_role("link", name="Review with report").click()

    expect(page).to_have_url("/ui/#/x/multi-review/review")
    expect(page.get_by_label("Model of reviewer-1")).to_have_value("haiku")
    expect(page.get_by_label("Model of reviewer-2")).to_have_value("sonnet")
    expect(page.get_by_label("Model of reviewer-3")).to_have_value("opus")
    expect(page.get_by_label("Effort of reviewer-3")).to_have_value("medium")
    expect(page.get_by_label("Instructions")).to_have_value("")
    # Sonnet goes, Opus moves up to reviewer-2 at high effort, and a Haiku comes in last.
    page.get_by_role("button", name="Remove reviewer-2").click()
    page.get_by_label("Effort of reviewer-2").select_option("high")
    page.get_by_role("button", name="Add a reviewer").click()
    page.get_by_label("Model of reviewer-3").select_option("haiku")
    page.get_by_label("Pull request").fill(PULL_REQUEST)
    page.get_by_label("Instructions").fill("Look at the session handling.")
    page.get_by_role("button", name="Review the pull request").click()

    status = page.get_by_test_id("mr-status")
    expect(status).to_contain_text("Run started")
    run_id = status.get_attribute("data-run-id")
    assert run_id
    # Once the reviews end, the report waits in My Queue, with a link to complete it in neorc.
    page.get_by_role("link", name="My Queue").click()
    waiting = page.get_by_test_id("my-queue").locator("tr[data-task-id]", has_text=run_id[:8])
    expect(waiting).to_be_visible(timeout=RUN_TIMEOUT * 1000)
    expect(waiting.get_by_role("link", name="Open in neorc")).to_have_attribute(
        "href", re.compile(r"/ui/#/queues/review-ack\?window=1y&task=")
    )
    _acknowledge(run_id)
    expect(waiting).to_have_count(0, timeout=15_000)
    run = _run_when_ended(run_id)
    assert run["status"] == "succeeded", run
    assert run["inputs"]["instructions"] == "Look at the session handling."
    assert run["output"]["reviewers"] == {
        "reviewer-1": {"model": "haiku", "effort": "medium", "findings": 1},
        "reviewer-2": {"model": "opus", "effort": "high", "findings": 2},
        "reviewer-3": {"model": "haiku", "effort": "medium", "findings": 1},
    }
    # Two Haikus say high and Opus blocker: the majority is high.
    first = run["output"]["findings"][0]
    assert (first["key"], first["severity"]) == ("G1", "high")
    assert errors == []


def test_the_last_reviewer_stays(page: Page) -> None:
    page.goto("/ui/#/x/multi-review/review")

    page.get_by_role("button", name="Remove reviewer-3").click()
    page.get_by_role("button", name="Remove reviewer-2").click()

    expect(page.get_by_role("button", name="Remove reviewer-1")).to_be_disabled()


def _acknowledge(run_id: str) -> None:
    """Completes the run's task on review-ack, once it waits there, as the form's
    button Acknowledge does."""
    address, token = os.environ["M3_NEORC_URL"], os.environ["M3_NEORC_RESPONDER_TOKEN"]
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pending = urllib.request.Request(
        f"{address}/neorc/queues/review-ack/tasks/pending", headers=headers
    )
    deadline = time.monotonic() + RUN_TIMEOUT
    while True:
        with urllib.request.urlopen(pending, timeout=10) as answer:
            tasks: list[dict[str, Any]] = json.load(answer)["tasks"]
        ours = [t["task"]["id"] for t in tasks if t["task"]["run_id"] == run_id]
        if ours:
            break
        assert time.monotonic() < deadline, f"no task of the run {run_id} waits to be acknowledged"
        time.sleep(1)
    complete = urllib.request.Request(
        f"{address}/neorc/tasks/{ours[0]}/complete",
        data=json.dumps({"result": {"status": "acknowledged"}}).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(complete, timeout=10) as answer:
        assert answer.status == 204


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
