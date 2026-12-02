"""A person's journey in the console, in a real browser.

The person starts a code task on the "+ Code Task" screen, from the console's lists, and the
neorc worker runs it. The person finds the run in My Runs, opens it in neorc's UI from there, and
signs in at the Keycloak of the tests as ada. tests/browser/run.sh starts the Compose project of
examples/extensions, and runs this file with the console's address, the secret of the console's
caller m3-tests, and the manager's address and a secret that reads runs:

    M3_NEORC_URL=http://127.0.0.1:8420 M3_NEORC_TOKEN=... M3_CONSOLE_CALLER_SECRET=... \
        uv run pytest tests/browser/browser_journey.py --base-url http://127.0.0.1:28081

The file's name keeps it out of `uv run pytest`, which has no console and no browser.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

import pytest
from playwright.sync_api import BrowserContext, ConsoleMessage, Page, Route, expect

RUN_ID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

# A worker takes a task within a second or two, and the scheduler ends the run.
RUN_TIMEOUT = 60.0


@pytest.fixture
def context(context: BrowserContext, base_url: str) -> BrowserContext:
    """The console's requests carry the secret of its caller m3-tests: nobody signs in to the
    console here. Its address alone gets the secret, so neorc's UI signs ada in at Keycloak."""
    secret = os.environ["M3_CONSOLE_CALLER_SECRET"]

    def as_the_caller(route: Route) -> None:
        route.continue_(headers={**route.request.headers, "authorization": f"Bearer {secret}"})

    context.route(f"{base_url}/**", as_the_caller)
    return context


def test_a_person_starts_a_code_task_and_the_worker_runs_it(page: Page) -> None:
    # The browser reports a refused script or style, and a failed load, as an error.
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.extend(_error_of(message)))

    page.goto("/")
    page.get_by_role("link", name="+ Code Task").click()
    page.get_by_label("Repository").select_option("example/web")
    page.get_by_label("Starting branch").select_option("release/1.x")
    description = page.get_by_label("Task description")
    description.fill("Add a health endpoint.")
    # The form proposes a branch from the description, and follows it. A person's own name for
    # the branch stays when the description changes.
    branch = page.get_by_label("Task branch")
    expect(branch).to_have_value(re.compile(r"^m3/add-a-health-endpoint-[0-9a-f]{4}$"))
    branch.fill("m3/healthz")
    description.fill("Add a health endpoint at /healthz, with a test.")
    expect(branch).to_have_value("m3/healthz")
    page.get_by_label("Agent").select_option("nvidia.fabric.claude")
    page.get_by_label("Model").select_option(label="Claude Sonnet 5.5")
    page.get_by_label("Reasoning effort").select_option("high")
    page.get_by_label("Time limit").select_option("30")
    # The request the console's server sends to neorc shows beside the form.
    expect(page.locator("#ct-preview")).to_contain_text('"model": "claude-sonnet-5-5"')
    page.get_by_role("button", name="Start code task").click()

    started = page.get_by_test_id("run-started")
    expect(started).to_be_visible()
    run_id = started.get_attribute("data-run-id") or ""
    assert RUN_ID.match(run_id), run_id
    expect(started).to_contain_text("m3/healthz")
    link = page.get_by_role("link", name="Open the run in neorc")
    expect(link).to_have_attribute("href", re.compile(f"/ui/#/runs/{run_id}$"))
    assert errors == []

    run = _run_when_ended(run_id)
    assert run["status"] == "succeeded", run
    assert run["inputs"]["base_branch"] == "release/1.x"
    assert run["inputs"]["model"] == "claude-sonnet-5-5"
    assert run["output"] == "received"

    # My Runs lists the run as neorc records it. The caller m3-tests calls for no person, so the
    # console's caller at neorc started the run.
    assert run["started_by"] == {"kind": "service", "id": "m3-console", "name": "m3-console"}
    started.get_by_role("link", name="See My Runs").click()
    expect(page).to_have_url(re.compile(r"/ui/#/my-runs$"))
    expect(page.locator("#my-runs-whose")).to_contain_text("started as m3-console")
    mine = page.get_by_test_id("my-runs").locator(f'tr[data-run-id="{run_id}"]')
    expect(mine).to_contain_text("m3_code_task")
    expect(mine).to_contain_text("example/web Add a health endpoint at /healthz, with a test.")
    expect(mine.locator(".badge")).to_have_text("succeeded")
    assert errors == []

    # The run's link opens it in neorc's UI, in a new tab. Signed in as ada, the person sees it.
    link = mine.get_by_role("link", name=f"Open the run {run_id} in neorc")
    expect(link).to_have_attribute("href", re.compile(f"/ui/#/runs/{run_id}$"))
    with page.context.expect_page() as opened:
        link.click()
    neorc = opened.value
    neorc.get_by_role("button", name="Sign in").click()
    _sign_in_at_keycloak(neorc, "ada")
    expect(neorc).to_have_url(f"{os.environ['M3_NEORC_URL']}/ui/#/runs/{run_id}")
    title = neorc.get_by_role("heading", level=1)
    expect(title).to_contain_text("m3_code_task")
    expect(title).to_contain_text("succeeded")


def test_an_agent_without_efforts_offers_none(page: Page) -> None:
    page.goto("/ui/#/code-task")
    page.get_by_label("Agent").select_option("nvidia.fabric.opencode")

    expect(page.get_by_label("Reasoning effort")).to_be_disabled()
    expect(page.locator("#ct-effort-hint")).to_have_text("This agent takes no effort.")


def test_the_branches_are_the_repository_s(page: Page) -> None:
    page.goto("/ui/#/code-task")
    page.get_by_label("Repository").select_option("example/payments")

    branches = page.get_by_label("Starting branch").locator("option").all_inner_texts()
    assert branches == ["main", "develop"]


def test_a_task_needs_a_description(page: Page) -> None:
    page.goto("/ui/#/code-task")
    page.get_by_role("button", name="Start code task").click()

    expect(page.get_by_role("alert")).to_have_text(
        "Describe the task: the agent reads it as its task."
    )
    expect(page.get_by_label("Task description")).to_have_attribute("aria-invalid", "true")


def test_a_refusal_shows_its_reason_and_the_form_stays(page: Page) -> None:
    def refuse(route: Route) -> None:
        detail = {"detail": "neorc's manager is not reachable."}
        route.fulfill(status=502, content_type="application/json", body=json.dumps(detail))

    page.route("**/api/code-tasks", refuse)
    page.goto("/ui/#/code-task")
    page.get_by_label("Task description").fill("Fix the typo in the README.")
    page.get_by_role("button", name="Start code task").click()

    expect(page.get_by_role("alert")).to_have_text("neorc's manager is not reachable.")
    expect(page.get_by_role("button", name="Start code task")).to_be_enabled()
    expect(page.get_by_test_id("run-started")).to_have_count(0)


def test_run_again_brings_a_task_s_repository_and_prompt(page: Page) -> None:
    page.goto("/ui/#/tasks")
    page.locator("tr[data-href]").first.click()
    # The task's screen shows the task's inputs as JSON: the prompt is one of them.
    inputs = json.loads(page.locator("pre.prompt-box").first.inner_text())
    page.get_by_role("link", name="Run again").click()

    expect(page.get_by_label("Task description")).to_have_value(inputs["prompt"])


def _sign_in_at_keycloak(page: Page, person: str) -> None:
    """Sign in at Keycloak's form. A password of the realm of the tests is the user name."""
    expect(page.get_by_role("heading", name="Sign in to your account")).to_be_visible()
    page.get_by_label("Username or email").fill(person)
    page.get_by_label("Password", exact=True).fill(person)
    page.get_by_role("button", name="Sign In", exact=True).click()


def _run_when_ended(run_id: str) -> dict[str, Any]:
    """The run, as neorc's manager holds it, once it has ended."""
    address, token = os.environ["M3_NEORC_URL"], os.environ["M3_NEORC_TOKEN"]
    request = urllib.request.Request(
        f"{address}/neorc/runs/{run_id}", headers={"Authorization": f"Bearer {token}"}
    )
    deadline = time.monotonic() + RUN_TIMEOUT
    while True:
        with urllib.request.urlopen(request, timeout=10) as answer:
            run: dict[str, Any] = json.load(answer)
        if run["status"] != "active" or time.monotonic() > deadline:
            return run
        time.sleep(1)


def _error_of(message: ConsoleMessage) -> list[str]:
    # The browser asks for /favicon.ico, which the console does not serve.
    if message.location.get("url", "").endswith("/favicon.ico"):
        return []
    return [message.text] if message.type == "error" else []
