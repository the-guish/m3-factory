"""A person's journey in the console, in a real browser.

The person submits a task on the Submit task screen, and sees its result on the task's page.
tests/browser/run.sh starts the Compose project, and runs this file with the console's address:

    uv run pytest tests/browser/browser_journey.py --base-url http://127.0.0.1:28081

The file's name keeps it out of `uv run pytest`, which has no console and no browser.
"""

from __future__ import annotations

import json
import re
import time

from playwright.sync_api import ConsoleMessage, Page, Route, expect

# The receipt runner reads no inputs. The integer is past 2^53, where JavaScript would round it.
INPUTS = '{\n  "kind": "note",\n  "text": "from the browser",\n  "n": 9007199254740993\n}'

TASK_PAGE = re.compile(r"#/tasks/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
UNKNOWN_TASK = "00000000-0000-4000-8000-000000000000"

# A worker takes a task within a second or two. The page reads the task every 1.5 seconds.
RESULT_TIMEOUT = 30_000

# A task that no worker takes, as the console's API answers it. The browser gets it from the
# test, so the page's reads of it are the test's to count, and to fail.
STAND_IN_TASK = "11111111-1111-4111-8111-111111111111"
QUEUED = json.dumps(
    {
        "task": {
            "id": STAND_IN_TASK,
            "inputs": {"kind": "note"},
            "deadline": "2100-01-01T00:00:00Z",
        },
        "state": "queued",
        "outcome": None,
    }
)
FAILURE = json.dumps({"detail": "The task queue failed with 500."})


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


def test_the_line_of_a_failed_read_goes_once_a_read_works_again(page: Page) -> None:
    # The second and the third read fail. The task is the same before and after.
    statuses = iter([200, 502, 502])
    reads: list[float] = []

    def answer(route: Route) -> None:
        reads.append(time.monotonic())
        status = next(statuses, 200)
        body = QUEUED if status == 200 else FAILURE
        route.fulfill(status=status, content_type="application/json", body=body)

    page.route(f"**/api/tasks/{STAND_IN_TASK}", answer)
    page.goto(f"/ui/#/tasks/{STAND_IN_TASK}")
    problem = page.get_by_test_id("task-problem")
    expect(problem).to_have_text("The task queue failed with 500.")
    # The fourth read works, some nine seconds after the first failure.
    expect(problem).to_be_empty(timeout=20_000)
    expect(page.get_by_test_id("task-state")).to_have_attribute("data-state", "queued")
    # The page waits longer after the second failure than after the first.
    assert reads[3] - reads[2] > 1.5 * (reads[2] - reads[1]), reads


def test_a_hidden_page_reads_nothing_until_it_shows_again(page: Page) -> None:
    reads: list[float] = []

    def answer(route: Route) -> None:
        reads.append(time.monotonic())
        route.fulfill(status=200, content_type="application/json", body=QUEUED)

    page.route(f"**/api/tasks/{STAND_IN_TASK}", answer)
    # A test's browser hides no tab, so the page is told when it is hidden.
    page.add_init_script(
        "window.hiddenForTheTest = false;"
        "Object.defineProperty(document, 'hidden', { get: () => window.hiddenForTheTest });"
    )
    page.goto(f"/ui/#/tasks/{STAND_IN_TASK}")
    expect(page.get_by_test_id("task-state")).to_have_attribute("data-state", "queued")

    page.evaluate("window.hiddenForTheTest = true")
    page.wait_for_timeout(2_000)  # a read on its way ends, and the next one finds the page hidden
    while_hidden = len(reads)
    page.wait_for_timeout(3_500)  # two reads' time
    assert len(reads) == while_hidden, reads

    with page.expect_response(f"**/api/tasks/{STAND_IN_TASK}"):
        page.evaluate(
            "window.hiddenForTheTest = false;document.dispatchEvent(new Event('visibilitychange'))"
        )
    assert len(reads) == while_hidden + 1, reads


def _error_of(message: ConsoleMessage) -> list[str]:
    return [message.text] if message.type == "error" else []
