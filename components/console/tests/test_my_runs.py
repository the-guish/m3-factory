"""My Runs: the runs that the one who asks started, as neorc's manager records them.

Nobody signs in here, so the console's own caller at neorc stands for whoever asks.
``test_sign_in.py`` has the runs of a person.
"""

from __future__ import annotations

import httpx
import pytest
from console_testing import NEORC_URL, TOKEN, FakeNeorc, NeorcRuns, client_for, code_task

from m3_console import Settings, create_app
from m3_console.app import MAX_INPUT_CHARACTERS, MAX_MY_RUNS, RUN_READS, RUNS_READ


@pytest.fixture
def neorc(fake_neorc: FakeNeorc) -> NeorcRuns:
    """The runs of the stand-in manager that the console of ``console`` calls."""
    runs = NeorcRuns()
    fake_neorc.answer = runs.handle
    return runs


async def test_my_runs_are_the_runs_that_the_console_s_caller_started(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    first = neorc.add("service", "m3-console", repository="acme/web", prompt="Fix the typo.")
    neorc.add("user", "ada")
    neorc.add("service", "bookings-webhook")
    neorc.add(None)
    last = neorc.add(
        "service", "m3-console", flow="sec_triage", status="active", pull_request="acme/web#7"
    )

    response = await console.get("/api/my-runs")

    assert response.status_code == 200, response.text
    listed = response.json()
    assert listed["starter"] == {"kind": "service", "id": "m3-console"}
    assert listed["next"] is None
    assert [run["id"] for run in listed["runs"]] == [last["id"], first["id"]]
    assert listed["runs"][0] == {
        "id": last["id"],
        "run_url": f"https://neorc.example/ui/#/runs/{last['id']}",
        "flow": "sec_triage",
        "version": "1.1.0",
        "status": "active",
        "reason": None,
        "created_at": last["created_at"],
        "finished_at": None,
        "inputs": {"pull_request": "acme/web#7"},
    }
    assert listed["runs"][1]["inputs"] == {"repository": "acme/web", "prompt": "Fix the typo."}
    assert listed["runs"][1]["finished_at"] == first["finished_at"]
    asked = neorc.received[-1]
    assert asked.headers["authorization"] == f"Bearer {TOKEN}"
    assert dict(asked.url.params) == {"limit": str(RUNS_READ), "root_only": "true"}


async def test_the_manager_names_the_console_s_caller_once(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    neorc.caller = "console-of-team-a"
    neorc.add("service", "console-of-team-a")
    neorc.add("service", "m3-console")

    listed = [(await console.get("/api/my-runs")).json() for _ in range(2)]

    assert listed[0]["starter"] == {"kind": "service", "id": "console-of-team-a"}
    assert [len(answer["runs"]) for answer in listed] == [1, 1]
    assert neorc.paths() == ["/auth/session", "/neorc/runs", "/neorc/runs"]


async def test_a_run_started_in_the_console_shows_in_my_runs(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    started = (await console.post("/api/code-tasks", json=code_task())).json()

    listed = (await console.get("/api/my-runs")).json()

    assert "oneberth-user" not in neorc.received[0].headers
    assert [run["id"] for run in listed["runs"]] == [started["run_id"]]
    assert listed["runs"][0]["inputs"]["repository"] == "acme/web"


async def test_a_run_comes_without_its_output_and_with_its_long_inputs_cut(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    neorc.add(
        "service",
        "m3-console",
        prompt="x" * 5000,
        deadline={"$datetime": "2026-11-29T13:00:00+00:00"},
        attempts=3,
        dry_run=False,
        labels=["a"],
    )

    [run] = (await console.get("/api/my-runs")).json()["runs"]

    assert "output" not in run
    assert run["inputs"] == {
        "prompt": "x" * MAX_INPUT_CHARACTERS + "…",
        "attempts": 3,
        "dry_run": False,
    }


async def test_a_sub_flow_run_stays_out(console: httpx.AsyncClient, neorc: NeorcRuns) -> None:
    parent = neorc.add("service", "m3-console")
    neorc.add("service", "m3-console", parent=parent["id"])

    listed = (await console.get("/api/my-runs")).json()

    assert [run["id"] for run in listed["runs"]] == [parent["id"]]


async def test_a_status_keeps_the_runs_in_it(console: httpx.AsyncClient, neorc: NeorcRuns) -> None:
    neorc.add("service", "m3-console", status="succeeded")
    going = neorc.add("service", "m3-console", status="active")
    neorc.add("service", "m3-console", status="failed")

    listed = (await console.get("/api/my-runs", params={"status": "active"})).json()

    assert [run["id"] for run in listed["runs"]] == [going["id"]]
    assert neorc.received[-1].url.params["status"] == "active"


async def test_a_page_goes_on_from_the_one_before(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    mine = [neorc.add("service", "m3-console")["id"] for _ in range(5)][::-1]
    neorc.add("user", "ada")

    first = (await console.get("/api/my-runs", params={"limit": 2})).json()
    second = (
        await console.get("/api/my-runs", params={"limit": 2, "before": first["next"]})
    ).json()
    third = (
        await console.get("/api/my-runs", params={"limit": 2, "before": second["next"]})
    ).json()

    assert [run["id"] for run in first["runs"]] == mine[:2]
    assert first["next"] == mine[1]
    assert [run["id"] for run in second["runs"]] == mine[2:4]
    assert [run["id"] for run in third["runs"]] == mine[4:]
    assert third["next"] is None


async def test_a_page_that_ends_neorc_s_runs_has_no_next(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    for _ in range(2):
        neorc.add("service", "m3-console")

    listed = (await console.get("/api/my-runs", params={"limit": 2})).json()

    assert len(listed["runs"]) == 2 and listed["next"] is None


async def test_the_console_reads_on_past_the_runs_of_others(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    mine = neorc.add("service", "m3-console")
    for _ in range(RUNS_READ + 20):
        neorc.add("user", "ada")

    listed = (await console.get("/api/my-runs")).json()

    assert [run["id"] for run in listed["runs"]] == [mine["id"]]
    assert listed["next"] is None
    assert neorc.paths().count("/neorc/runs") == 2
    assert neorc.received[-1].url.params["before"] == neorc.runs[RUNS_READ - 1]["id"]


async def test_a_page_reads_so_many_of_neorc_s_runs_and_the_next_goes_on(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    mine = neorc.add("service", "m3-console")
    for _ in range(RUNS_READ * RUN_READS):
        neorc.add("user", "ada")

    first = (await console.get("/api/my-runs")).json()
    second = (await console.get("/api/my-runs", params={"before": first["next"]})).json()

    assert first["runs"] == [] and first["next"] == neorc.runs[RUNS_READ * RUN_READS - 1]["id"]
    assert neorc.paths().count("/neorc/runs") == RUN_READS + 1
    assert [run["id"] for run in second["runs"]] == [mine["id"]]
    assert second["next"] is None


@pytest.mark.parametrize(
    "params",
    [{"status": "running"}, {"before": "the-run-before"}, {"limit": 0}, {"limit": MAX_MY_RUNS + 1}],
    ids=["no status of a run", "no id of a run", "no run", "too many runs"],
)
async def test_a_wrong_parameter_is_refused_before_any_call(
    console: httpx.AsyncClient, neorc: NeorcRuns, params: dict[str, str | int]
) -> None:
    response = await console.get("/api/my-runs", params=params)

    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [["query", next(iter(params))]]
    assert neorc.received == []


async def test_a_before_that_names_no_run_is_not_found(
    console: httpx.AsyncClient, neorc: NeorcRuns
) -> None:
    neorc.add("service", "m3-console")

    response = await console.get(
        "/api/my-runs", params={"before": "6f1c2e2a-0d5e-4b8e-9a51-2c1d3f4e5a6b"}
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "neorc holds no run to go on from."}


async def test_a_caller_that_may_not_read_runs_says_which_permission(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    def manager(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/session":
            return httpx.Response(200, json={"principal": {"subject": "m3-console"}})
        refusal = {"error": "Forbidden", "detail": "this needs the permission neorc/runs:read"}
        return httpx.Response(403, json=refusal)

    fake_neorc.answer = manager

    response = await console.get("/api/my-runs")

    assert response.status_code == 502
    assert response.json() == {
        "detail": "neorc's manager refused the console's token: "
        "this needs the permission neorc/runs:read"
    }


async def test_a_secret_that_proves_no_caller_is_the_manager_s_refusal(
    fake_neorc: FakeNeorc, neorc: NeorcRuns
) -> None:
    settings = Settings(neorc_url=NEORC_URL, neorc_token="another secret")
    app = create_app(settings, ui=False, transport=httpx.MockTransport(fake_neorc.handle))
    async for console in client_for(app):
        response = await console.get("/api/my-runs")

        assert response.status_code == 502
        assert response.json() == {
            "detail": "neorc's manager refused the console's token: "
            "the call proves no calling application"
        }
        assert neorc.paths() == ["/auth/session"]


async def test_a_manager_that_names_no_caller_is_a_refusal_too(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    fake_neorc.answer = lambda request: httpx.Response(200, json={"principal": None})

    response = await console.get("/api/my-runs")

    assert response.status_code == 502
    assert response.json() == {"detail": "neorc's manager refused the console's token."}
    assert len(fake_neorc.received) == 1


async def test_a_slow_manager_is_a_gateway_timeout(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    fake_neorc.answer = slow

    response = await console.get("/api/my-runs")

    assert response.status_code == 504


async def test_without_a_manager_there_are_no_runs_to_read() -> None:
    async for console in client_for(create_app(Settings(), ui=False)):
        response = await console.get("/api/my-runs")

        assert response.status_code == 503


async def test_another_site_reads_no_runs(console: httpx.AsyncClient, neorc: NeorcRuns) -> None:
    neorc.add("service", "m3-console")

    response = await console.get("/api/my-runs", headers={"sec-fetch-site": "cross-site"})

    assert response.status_code == 403
    assert neorc.received == []
