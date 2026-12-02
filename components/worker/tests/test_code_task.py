"""An agent's task names its harness, its effort and its model as NeMo Fabric does."""

from __future__ import annotations

from typing import Any

import pytest
from fabric_testing import CODEX, code, review

from m3_worker.tasks import MAX_PROMPT, CodeTask, ReviewTask, TaskRefusedError, from_inputs


def test_a_code_task_names_its_repositories_its_harness_and_its_model() -> None:
    task = from_inputs(code(CODEX, "openai", reasoning_effort="high"))
    assert isinstance(task, CodeTask)
    [repository] = task.repositories
    assert (repository.name, repository.base_branch) == ("the-guish/m3-factory", "main")
    assert repository.folder == "m3-factory"
    assert task.harness.adapter_id == "nvidia.fabric.codex"
    assert task.harness.settings.reasoning_effort == "high"
    assert (task.model.provider, task.model.model) == ("openai", "a-model")


def test_a_code_task_names_its_branch_under_m3() -> None:
    task = from_inputs({**code(), "branch": "m3/ada/fix-login"})
    assert isinstance(task, CodeTask)
    assert task.branch == "m3/ada/fix-login"


def test_a_code_task_may_name_several_repositories() -> None:
    both = code()
    both["repositories"].append({"name": "the-guish/fa1", "base_branch": "release/1.x"})
    task = from_inputs(both)
    assert isinstance(task, CodeTask)
    assert [repository.folder for repository in task.repositories] == ["m3-factory", "fa1"]


def test_a_review_task_names_a_pull_request_by_its_link() -> None:
    task = from_inputs(review())
    assert isinstance(task, ReviewTask)
    assert (task.repository, task.number) == ("the-guish/m3-factory", 7)


def test_a_task_names_the_executables_that_run_before_its_agent() -> None:
    task = from_inputs(
        {
            **code(),
            "prepare_env_exec": "m3-factory/scripts/prepare-env.sh",
            "run_tests_exec": "m3-factory/scripts/run-tests.sh",
        }
    )
    assert task.prepare_env_exec == "m3-factory/scripts/prepare-env.sh"
    assert task.run_tests_exec == "m3-factory/scripts/run-tests.sh"
    assert from_inputs(code()).prepare_env_exec is None


def test_a_task_without_an_effort_leaves_the_harness_its_default() -> None:
    plain = code()
    del plain["harness"]["settings"]
    assert from_inputs(plain).harness.settings.reasoning_effort is None


def test_a_task_chooses_the_effort_alone_among_the_settings() -> None:
    with pytest.raises(TaskRefusedError) as refused:
        from_inputs(code(permission_mode="bypassPermissions"))
    assert str(refused.value) == (
        "the task's inputs are refused: "
        "code.harness.settings.permission_mode: Extra inputs are not permitted"
    )


@pytest.mark.parametrize(
    "path",
    ["/usr/bin/env", "../outside.sh", "m3-factory/../../outside.sh", "-rf", "m3-factory//x.sh"],
)
def test_an_executable_outside_the_workspace_is_refused(path: str) -> None:
    with pytest.raises(TaskRefusedError, match="expected a path inside the workspace"):
        from_inputs({**code(), "run_tests_exec": path})


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"kind": "note"}, "does not match any of the expected tags: 'code', 'review'"),
        ({"repositories": []}, "repositories: Tuple should have at least 1 item"),
        (
            {"repositories": [{"name": "m3-factory; rm -rf /", "base_branch": "main"}]},
            "repositories.0.name: String should match pattern",
        ),
        (
            {"repositories": [{"name": "the-guish/m3-factory", "base_branch": "--upload-pack=x"}]},
            "repositories.0.base_branch: String should match pattern",
        ),
        ({"branch": "main"}, "branch: Value error, a branch under m3/"),
        ({"branch": "m3/../main"}, "branch: Value error, a branch under m3/"),
    ],
)
def test_a_wrong_code_task_is_refused_by_its_field(changed: dict[str, Any], said: str) -> None:
    with pytest.raises(TaskRefusedError) as refused:
        from_inputs({**code(), **changed})
    assert said in str(refused.value)


@pytest.mark.parametrize(
    "link",
    [
        "https://github.com/the-guish/m3-factory/issues/7",
        "https://gitlab.com/the-guish/m3-factory/pull/7",
        "https://github.com/the-guish/m3-factory/pull/seven",
        "the-guish/m3-factory#7",
    ],
)
def test_a_review_of_what_is_no_pull_request_is_refused(link: str) -> None:
    with pytest.raises(TaskRefusedError, match="pull_request: String should match pattern"):
        from_inputs({**review(), "pull_request": link})


def test_each_missing_field_is_named() -> None:
    with pytest.raises(TaskRefusedError) as refused:
        from_inputs({"kind": "code", "prompt": "Make the flaky test steady."})
    for field in ("repositories", "branch", "harness", "model"):
        assert f"code.{field}: Field required" in str(refused.value)


def test_a_review_s_question_holds_a_brief_of_several_reviews() -> None:
    finding = {"title": "t" * 80, "detail": "d" * 1_500, "fix": "f" * 400}
    brief = {
        "reviews": [{"reviewer": f"reviewer-{n}", "findings": [finding] * 5} for n in range(4)]
    }
    question = str(brief)
    assert 30_000 < len(question) <= MAX_PROMPT

    task = from_inputs({**review(), "prompt": question})

    assert isinstance(task, ReviewTask)
    assert task.prompt == question


def test_a_review_s_question_past_the_limit_is_refused() -> None:
    with pytest.raises(TaskRefusedError, match=f"at most {MAX_PROMPT} characters"):
        from_inputs({**review(), "prompt": "x" * (MAX_PROMPT + 1)})


def test_a_refusal_holds_no_value_of_the_inputs() -> None:
    with pytest.raises(TaskRefusedError) as refused:
        from_inputs({**code(), "prompt": ["a secret the admin pasted"]})
    assert "prompt: Input should be a valid string" in str(refused.value)
    assert "secret" not in str(refused.value)
