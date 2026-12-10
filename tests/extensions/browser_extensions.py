"""A person on the screens of the extensions, in a real browser: tests/extensions/run.sh runs it.

The console lists sec-triage's and multi-review's screens beside its own, loads each module from
its pack's compiled ui/, and each screen starts a run of its flow through the console. The code
worker's runners ask the stand-in agent. multi-review's screen starts review_with_report, whose
report waits on neorc's external queue review-ack: a person opens it from My Queue on the pack's
screen ack, and acknowledges it there.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

import pytest
from playwright.sync_api import Browser, ConsoleMessage, Page, Route, expect

RUN_TIMEOUT = 60.0
PULL_REQUEST = "https://github.com/example/web/pull/11"
CLAUDE = "nvidia.fabric.claude"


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
    for n, model in enumerate(("Claude Haiku 5.5", "Claude Sonnet 5.5", "Claude Opus 5.5"), 1):
        expect(page.get_by_label(f"Harness of reviewer-{n}")).to_have_value(CLAUDE)
        expect(page.get_by_label(f"Model of reviewer-{n}").locator("option:checked")).to_have_text(
            model
        )
    expect(page.get_by_label("Effort of reviewer-3")).to_have_value("medium")
    expect(page.get_by_label("Instructions")).to_have_value("")
    # Sonnet goes, Opus moves up to reviewer-2 at high effort, and Gemini on Hermes comes in last.
    page.get_by_role("button", name="Remove reviewer-2").click()
    page.get_by_label("Effort of reviewer-2").select_option("high")
    page.get_by_role("button", name="Add a reviewer").click()
    page.get_by_label("Harness of reviewer-3").select_option("nvidia.fabric.hermes")
    # Hermes offers Gemini and Nemotron, each at an effort.
    models = page.get_by_label("Model of reviewer-3").locator("option")
    expect(models).to_contain_text(["Gemini 4 Neon", "Nemotron 3 Ultra"])
    page.get_by_label("Model of reviewer-3").select_option(label="Gemini 4 Neon")
    page.get_by_label("Effort of reviewer-3").select_option("low")
    # Codex offers GPT on the person's ChatGPT plan. Terra, the everyday tier, comes first.
    page.get_by_label("Harness of reviewer-1").select_option("nvidia.fabric.codex")
    expect(page.get_by_label("Model of reviewer-1").locator("option")).to_have_text(
        ["GPT-5.6 Terra", "GPT-6 Astra", "GPT-5.6 Sol", "GPT-5.6 Luna"]
    )
    page.get_by_label("Harness of reviewer-1").select_option(CLAUDE)
    page.get_by_label("Model of reviewer-1").select_option(label="Claude Haiku 5.5")
    page.get_by_label("Effort of reviewer-1").select_option("medium")
    expect(page.get_by_label("Harness of reviewer-1").locator("option")).not_to_contain_text(
        ["OpenCode"]
    )
    page.get_by_label("Pull request").fill(PULL_REQUEST)
    page.get_by_label("Instructions").fill("Look at the session handling.")
    with page.expect_response(
        lambda r: r.request.method == "POST" and "/api/flows/" in r.url
    ) as sent:
        page.get_by_role("button", name="Review the pull request").click()
    run_id = sent.value.json()["run_id"]
    # The screen sends the person to My Queue, where the report comes once the reviewers end.
    expect(page).to_have_url(re.compile(r"/ui/#/my-queue$"))
    # Once the reviews end, the report waits in My Queue. Its Open goes to the pack's screen ack,
    # which the flow names, and not to neorc's UI.
    waiting = page.get_by_test_id("my-queue").locator("tr[data-task-id]", has_text=run_id[:8])
    expect(waiting).to_be_visible(timeout=RUN_TIMEOUT * 1000)
    task_id = waiting.get_attribute("data-task-id")
    waiting.get_by_role("link", name="Open", exact=True).click()

    expect(page).to_have_url(f"/ui/#/x/multi-review/ack?task={task_id}")
    expect(page.get_by_role("link", name=PULL_REQUEST)).to_be_visible()
    # Each merged finding says how many reviewers found it, and the range of their severities:
    # G1 by all three, Haiku as high, Opus and Gemini as blocker; G2 by Opus and Gemini, as medium.
    g1, g2 = page.locator('details[data-key="G1"]'), page.locator('details[data-key="G2"]')
    expect(g1.locator(":scope > summary")).to_contain_text(
        "Session token compared in variable time"
    )
    expect(g1.locator(".mr-found")).to_have_text("3/3")
    expect(g1.locator(".mr-range")).to_have_text("high-blocker")
    expect(g2.locator(".mr-found")).to_have_text("2/3")
    expect(g2.locator(".mr-range")).to_have_text("medium")
    # The reviewers' own findings stay folded until the person opens the merged one.
    opus = g1.locator('[data-reviewer="reviewer-2"]')
    expect(opus).to_be_hidden()
    expect(g1).to_have_js_property("open", False)
    g1.locator(":scope > summary").click()
    expect(g1).to_have_js_property("open", True)
    expect(g1.locator(".mr-response")).to_have_count(3)
    # Each reviewer's line names it alone: its finding opens on its own click.
    expect(opus.locator("summary")).to_have_text(
        re.compile(r"reviewer-2\s*Claude Opus 5.5 · high effort\s*blocker")
    )
    expect(g1.locator('[data-reviewer="reviewer-3"] summary')).to_contain_text(
        "Gemini 4 Neon on Hermes · low effort"
    )
    expect(g1.locator('[data-reviewer="reviewer-1"] .mr-sev')).to_have_text("high")
    detail = opus.get_by_text("An attacker who can time requests recovers a valid token")
    expect(detail).to_be_hidden()
    opus.locator("summary").click()
    expect(detail).to_be_visible()
    expect(opus).to_contain_text("app/auth/session.py:42")
    expect(g1.locator('[data-reviewer="reviewer-1"]')).to_have_js_property("open", False)
    # The screen ack is off the menu.
    expect(page.get_by_role("link", name="Acknowledge a review")).to_have_count(0)
    page.get_by_role("button", name="Acknowledge").click()

    # Back in My Queue, the task is gone.
    expect(page).to_have_url(re.compile(r"/ui/#/my-queue$"))
    expect(page.get_by_test_id("my-queue").locator(f'tr[data-task-id="{task_id}"]')).to_have_count(
        0
    )
    run = _run_when_ended(run_id)
    assert run["status"] == "succeeded", run
    assert run["inputs"]["instructions"] == "Look at the session handling."
    assert run["output"]["reviewers"] == {
        "reviewer-1": {
            "harness": CLAUDE,
            "model": "claude-haiku-5-5",
            "effort": "medium",
            "findings": 1,
        },
        "reviewer-2": {
            "harness": CLAUDE,
            "model": "claude-opus-5-5",
            "effort": "high",
            "findings": 2,
        },
        "reviewer-3": {
            "harness": "nvidia.fabric.hermes",
            "model": "google/gemini-4-neon",
            "effort": "low",
            "findings": 2,
        },
    }
    # Haiku says high, Opus and Gemini blocker: the majority is blocker.
    first = run["output"]["findings"][0]
    assert (first["key"], first["severity"]) == ("G1", "blocker")
    assert errors == []


def test_the_last_reviewer_stays(page: Page) -> None:
    page.goto("/ui/#/x/multi-review/review")

    page.get_by_role("button", name="Remove reviewer-3").click()
    page.get_by_role("button", name="Remove reviewer-2").click()

    expect(page.get_by_role("button", name="Remove reviewer-1")).to_be_disabled()


def test_the_full_cycle_screen_refuses_a_branch_git_refuses(page: Page) -> None:
    # A run of full_cycle_code_review needs GitHub, which the journey has not: the screen's
    # checks alone run here. tests/test_multi_review_full_cycle.py runs the flow.
    errors: list[str] = []
    page.on("console", lambda message: errors.extend(_error_of(message)))
    page.goto("/")
    page.get_by_role("link", name="Full cycle code review").click()

    expect(page).to_have_url("/ui/#/x/multi-review/cycle")
    # The route changes before the screen renders, and the screen before it, Queues, has an SVG
    # whose label has "task" in it: look in the form, which waits for the screen.
    form = page.locator("form.mr-form")
    expect(form).to_be_visible()
    form.get_by_label("Task").fill("Add a health check endpoint.")
    form.get_by_label("Repository").fill("example/web")
    form.get_by_label("Branch").fill("feature/x.lock")
    form.get_by_role("button", name="Start the full cycle").click()

    # The browser holds the form: the page stays, and starts no run.
    expect(page).to_have_url("/ui/#/x/multi-review/cycle")
    assert form.get_by_label("Branch").evaluate("e => e.validationMessage")
    # The screen triage is off the menu: My Queue opens it with its task.
    expect(page.get_by_role("link", name="Triage a review")).to_have_count(0)
    assert errors == []


def test_the_full_cycle_screen_folds_each_review_s_agents(page: Page) -> None:
    errors: list[str] = []
    page.on("console", lambda message: errors.extend(_error_of(message)))
    sent: list[dict[str, Any]] = []

    def answer(route: Route) -> None:
        sent.append(json.loads(route.request.post_data or "{}")["inputs"])
        route.fulfill(status=201, json={"run_id": "0123456789abcdef"})

    page.route("**/api/flows/full_cycle_code_review/runs", answer)
    page.goto("/ui/#/x/multi-review/cycle")
    form = page.locator("form.mr-form")
    quick = form.locator('details[data-tier="quick"]')
    deep = form.locator('details[data-tier="deep"]')

    # Each review is folded, under a line that says its reviewers and its consolidator.
    expect(quick.locator(":scope > summary")).to_contain_text(
        "Claude Sonnet 5.5 · high \N{MULTIPLICATION SIGN}2, Claude Opus 5.5 · high; "
        "consolidation: Claude Opus 5.5 · medium"
    )
    expect(deep.locator(":scope > summary")).to_contain_text(
        "Claude Opus 5.5 · xhigh \N{MULTIPLICATION SIGN}2, Claude Fable 5.2 · xhigh"
    )
    expect(form.get_by_label("Model of quick reviewer-1")).to_be_hidden()
    quick.locator(":scope > summary").click()
    # The models and the efforts follow the harness: Hermes offers low, medium and high.
    form.get_by_label("Harness of quick reviewer-3").select_option("nvidia.fabric.hermes")
    form.get_by_label("Model of quick reviewer-3").select_option(label="Nemotron 3 Ultra")
    expect(form.get_by_label("Effort of quick reviewer-3").locator("option")).to_have_text(
        ["low", "medium", "high"]
    )
    # A new reviewer is the last one again.
    form.get_by_role("button", name="Add a quick reviewer").click()
    expect(form.get_by_label("Harness of quick reviewer-4")).to_have_value("nvidia.fabric.hermes")
    form.get_by_role("button", name="Remove quick reviewer-1").click()
    form.get_by_label("Effort of the quick consolidator").select_option("low")
    expect(quick.locator(":scope > summary")).to_contain_text(
        "Claude Sonnet 5.5 · high, Nemotron 3 Ultra on Hermes · high \N{MULTIPLICATION SIGN}2; "
        "consolidation: Claude Opus 5.5 · low"
    )
    expect(deep).to_have_js_property("open", False)
    form.get_by_label("Harness of the implementer").select_option("nvidia.fabric.codex")
    expect(form.get_by_label("Model of the implementer").locator("option:checked")).to_have_text(
        "GPT-5.6 Terra"
    )
    form.get_by_label("Task").fill("Add a health check endpoint.")
    form.get_by_label("Repository").fill("example/web")
    form.get_by_label("Branch").fill("feature/health-check")
    form.get_by_role("button", name="Start the full cycle").click()

    expect(page).to_have_url(re.compile(r"/ui/#/my-runs$"))
    (inputs,) = sent
    assert inputs["implementer_harness"] == "nvidia.fabric.codex"
    assert inputs["implementer_provider"] == "openai"
    assert inputs["implementer_model"] == "gpt-5.6-terra"
    assert inputs["implementer_effort"] == "high"
    hermes = {
        "harness": "nvidia.fabric.hermes",
        "model_provider": "openrouter",
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "effort": "high",
    }
    assert json.loads(inputs["quick_reviewers"]) == [
        {
            "harness": "nvidia.fabric.claude",
            "model_provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "effort": "high",
        },
        hermes,
        hermes,
    ]
    assert json.loads(inputs["quick_consolidator"])["effort"] == "low"
    assert len(json.loads(inputs["deep_reviewers"])) == 3
    assert errors == []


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
