"""'+ Code Task': the lists of values, and a code task started as a run of neorc's flow."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from console_testing import CATALOG, RUN_ID, TOKEN, FakeNeorc, client_for, code_task

from m3_console import Settings, create_app
from m3_console.app import MAX_BODY_BYTES, MAX_DEPTH, MAX_PROMPT_CHARACTERS


async def test_the_options_are_the_catalog_s_lists(console: httpx.AsyncClient) -> None:
    response = await console.get("/api/code-task/options")

    assert response.status_code == 200
    options = response.json()
    assert options["time_limits"] == [30, 60]
    assert options["repositories"][0] == {"name": "acme/web", "branches": ["main", "release/1.x"]}
    claude = options["agents"][0]
    assert claude["harness"] == "nvidia.fabric.claude" and claude["efforts"] == ["low", "high"]
    assert claude["models"] == [
        {"provider": "anthropic", "model": "claude-opus-5-5", "label": None}
    ]
    assert options["agents"][1]["efforts"] == []


async def test_a_code_task_starts_a_run_of_the_flow_with_the_console_s_token(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    response = await console.post("/api/code-tasks", json=code_task())

    assert response.status_code == 201
    assert response.json() == {
        "run_id": RUN_ID,
        "flow": "m3_code_task",
        "status": "running",
        "deadline": "2026-11-29T13:00:00Z",
        "branch": "m3/healthz",
        "run_url": f"https://neorc.example/ui/#/runs/{RUN_ID}",
    }
    sent = fake_neorc.received[0]
    assert sent.url == "http://neorc-manager.test:8420/neorc/flows/m3_code_task/runs"
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert fake_neorc.body() == {
        "inputs": {
            "repository": "acme/web",
            "base_branch": "release/1.x",
            "branch": "m3/healthz",
            "prompt": "Add a health endpoint at /healthz, with a test.",
            "harness": "nvidia.fabric.claude",
            "reasoning_effort": "high",
            "model_provider": "anthropic",
            "model": "claude-opus-5-5",
            "deadline": {"$datetime": "2026-11-29T13:00:00+00:00"},
            "runner": "",
        }
    }


async def test_an_agent_without_an_effort_leaves_the_harness_its_default(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    body = code_task(harness="nvidia.fabric.opencode", model_provider="openai", model="gpt-5")
    del body["reasoning_effort"]

    response = await console.post("/api/code-tasks", json=body)

    assert response.status_code == 201, response.text
    assert fake_neorc.body()["inputs"]["reasoning_effort"] == ""


async def test_the_branch_is_trimmed(console: httpx.AsyncClient, fake_neorc: FakeNeorc) -> None:
    response = await console.post("/api/code-tasks", json=code_task(branch=" m3/fix-typo\n"))

    assert response.json()["branch"] == "m3/fix-typo"
    assert fake_neorc.body()["inputs"]["branch"] == "m3/fix-typo"


async def test_the_description_is_trimmed(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    await console.post("/api/code-tasks", json=code_task(prompt="  Fix the typo.\n"))

    assert fake_neorc.body()["inputs"]["prompt"] == "Fix the typo."


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"repository": "acme/unknown"}, "repository"),
        ({"base_branch": "develop"}, "base_branch"),
        ({"harness": "nvidia.fabric.codex"}, "harness"),
        ({"model": "claude-haiku-5-5"}, "model"),
        ({"model_provider": "openai"}, "model"),
        ({"reasoning_effort": "max"}, "reasoning_effort"),
        (
            {"harness": "nvidia.fabric.opencode", "model_provider": "openai", "model": "gpt-5"},
            "reasoning_effort",
        ),
        ({"time_limit_minutes": 45}, "time_limit_minutes"),
    ],
    ids=[
        "another repository",
        "a branch of another repository",
        "another agent",
        "another model",
        "a model of another provider",
        "another effort",
        "an effort on an agent that takes none",
        "another time limit",
    ],
)
async def test_a_value_off_the_lists_is_refused_before_any_call(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc, changes: dict[str, object], field: str
) -> None:
    response = await console.post("/api/code-tasks", json=code_task(**changes))

    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [[field]]
    assert fake_neorc.received == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({k: v for k, v in code_task().items() if k != "prompt"}, "prompt"),
        (code_task(prompt="   "), "prompt"),
        ({k: v for k, v in code_task().items() if k != "branch"}, "branch"),
        (code_task(branch="main"), "branch"),
        (code_task(branch="m3/../main"), "branch"),
        (code_task(prompt="x" * (MAX_PROMPT_CHARACTERS + 1)), "prompt"),
        (code_task(time_limit_minutes="an hour"), "time_limit_minutes"),
        (code_task(repository=["acme/web"]), "repository"),
        (code_task(priority=1), "priority"),
    ],
    ids=[
        "no description",
        "a blank description",
        "no branch",
        "a branch of people",
        "a branch git refuses",
        "too long",
        "not minutes",
        "a list",
        "unknown",
    ],
)
async def test_a_body_that_is_not_a_code_task_names_its_field(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc, body: dict[str, object], field: str
) -> None:
    response = await console.post("/api/code-tasks", json=body)

    assert response.status_code == 422
    assert field in {e["loc"][0] for e in response.json()["detail"]}
    assert fake_neorc.received == []


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (b"[1, 2]", "A request is a JSON object."),
        (b"null", "A request is a JSON object."),
        (b"{not json", "The body is not valid JSON."),
        (b"", "The body is not valid JSON."),
        (b'{"n": ' + b"9" * 4301 + b"}", "An integer has more than 4300 digits."),
        (b"[" * 300 + b"]" * 300, f"A request nests at most {MAX_DEPTH} levels deep."),
    ],
)
async def test_the_console_takes_json_objects_alone(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc, body: bytes, detail: str
) -> None:
    response = await console.post(
        "/api/code-tasks", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == detail
    assert fake_neorc.received == []


async def test_a_body_over_one_mib_is_refused(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    response = await console.post("/api/code-tasks", json=code_task(prompt="x" * MAX_BODY_BYTES))

    assert response.status_code == 413
    assert fake_neorc.received == []


async def test_without_a_manager_a_code_task_answers_503() -> None:
    async for http in client_for(create_app(Settings(catalog=CATALOG), ui=False)):
        config = await http.get("/api/config")
        response = await http.post("/api/code-tasks", json=code_task())

        assert config.json() == {
            "neorc_configured": False,
            "catalog_configured": True,
            "repositories_from": "catalog",
            "sign_in": False,
        }
        assert response.status_code == 503
        assert "M3_FACTORY_CONSOLE_NEORC_URL" in response.json()["detail"]


async def test_without_a_catalog_every_value_is_off_the_lists() -> None:
    async for http in client_for(create_app(Settings(), ui=False)):
        config = await http.get("/api/config")
        options = await http.get("/api/code-task/options")
        response = await http.post("/api/code-tasks", json=code_task())

        assert config.json() == {
            "neorc_configured": False,
            "catalog_configured": False,
            "repositories_from": "catalog",
            "sign_in": False,
        }
        assert options.json()["repositories"] == [] and options.json()["agents"] == []
        assert response.status_code == 422


async def test_the_config_says_a_manager_and_a_catalog_are_there(
    console: httpx.AsyncClient,
) -> None:
    assert (await console.get("/api/config")).json() == {
        "neorc_configured": True,
        "catalog_configured": True,
        "repositories_from": "catalog",
        "sign_in": False,
    }


async def test_the_run_s_link_starts_at_the_manager_without_a_ui_address(
    fake_neorc: FakeNeorc,
) -> None:
    app = create_app(
        Settings(neorc_url="http://127.0.0.1:8420", neorc_token=TOKEN, catalog=CATALOG),
        ui=False,
        transport=httpx.MockTransport(fake_neorc.handle),
    )
    async for http in client_for(app):
        response = await http.post("/api/code-tasks", json=code_task())

        assert response.json()["run_url"] == f"http://127.0.0.1:8420/ui/#/runs/{RUN_ID}"


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        (
            lambda _: httpx.Response(403, json={"detail": "wrong role"}),
            "neorc's manager refused the console's token.",
        ),
        (
            lambda _: httpx.Response(404, json={"detail": "no flow"}),
            "neorc's manager holds no flow m3_code_task: upload components/worker-neorc/flows.",
        ),
        (
            lambda _: httpx.Response(400, json={"detail": "deadline: not a datetime"}),
            "neorc's manager refused the run: deadline: not a datetime",
        ),
        (lambda _: httpx.Response(500, text="boom"), "neorc's manager failed with 500."),
        (
            lambda _: httpx.Response(201, json={"no": "id"}),
            "neorc's manager answered without a run.",
        ),
        (
            lambda _: httpx.Response(201, text="not json"),
            "neorc's manager answered without a run.",
        ),
    ],
    ids=["refused token", "no flow", "refused inputs", "failure", "no id", "not json"],
)
async def test_what_the_person_cannot_fix_gives_502(
    console: httpx.AsyncClient,
    fake_neorc: FakeNeorc,
    answer: Callable[[httpx.Request], httpx.Response],
    detail: str,
) -> None:
    fake_neorc.answer = answer

    response = await console.post("/api/code-tasks", json=code_task())

    assert response.status_code == 502
    assert response.json()["detail"] == detail


async def test_an_unreachable_manager_gives_502_and_a_slow_one_504(
    console: httpx.AsyncClient, fake_neorc: FakeNeorc
) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    fake_neorc.answer = unreachable
    down = await console.post("/api/code-tasks", json=code_task())
    fake_neorc.answer = slow
    late = await console.post("/api/code-tasks", json=code_task())

    assert down.status_code == 502
    assert down.json()["detail"] == "neorc's manager is not reachable."
    assert late.status_code == 504
    assert late.json()["detail"] == "neorc's manager did not answer in time."
