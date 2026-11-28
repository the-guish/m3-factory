"""A person's journey in the console, in a real browser.

The person submits a task on the Submit task screen, and sees its result on the task's page.
tests/browser/run.sh starts the Compose project, and runs this file with the console's address:

    uv run pytest tests/browser/browser_journey.py --base-url http://127.0.0.1:28081

The file's name keeps it out of `uv run pytest`, which has no console and no browser.
"""

from __future__ import annotations

import re

from playwright.sync_api import ConsoleMessage, Page, expect

# The receipt runner reads no inputs. The integer is past 2^53, where JavaScript would round it.
INPUTS = '{\n  "kind": "note",\n  "text": "from the browser",\n  "n": 9007199254740993\n}'

TASK_PAGE = re.compile(r"#/tasks/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
UNKNOWN_TASK = "00000000-0000-4000-8000-000000000000"

# A worker takes a task within a second or two. The page reads the task every 1.5 seconds.
RESULT_TIMEOUT = 30_000


def test_a_person_submits_a_task_and_sees_its_result(page: Page) -> None:
    # The browser reports a refused script or style, and a failed load, as an error.
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.extend(_error_of(message)))

    page.goto("/")
    page.get_by_role("link", name="Submit task").click()
    page.locator("#task-json").fill(INPUTS)
    page.get_by_role("button", name="Submit task").click()

    # The console leads to the task's page, under the id that the task queue made.
    expect(page).to_have_url(TASK_PAGE)
    result = page.get_by_test_id("task-result")
    # The page reads the task again by itself, until the worker's result is there.
    expect(result).to_have_attribute("data-outcome", "result", timeout=RESULT_TIMEOUT)
    expect(result).to_have_text('"received"')
    expect(page.get_by_test_id("task-state")).to_have_attribute("data-state", "finished")
    # The inputs show as they were typed.
    expect(page.get_by_text("9007199254740993")).to_be_visible()

    # A reload reads the task from the task queue again.
    page.reload()
    expect(page.get_by_test_id("task-result")).to_have_text('"received"')
    assert errors == []


def test_a_task_that_the_task_queue_does_not_hold_is_not_found(page: Page) -> None:
    page.goto(f"/ui/#/tasks/{UNKNOWN_TASK}")
    expect(page.get_by_test_id("task-missing")).to_be_visible()


def _error_of(message: ConsoleMessage) -> list[str]:
    return [message.text] if message.type == "error" else []
