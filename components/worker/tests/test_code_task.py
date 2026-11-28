"""A code task names its harness, its effort and its model as NeMo Fabric does."""

from __future__ import annotations

import pytest
from fabric_testing import CODEX, inputs

from m3_worker.tasks import CodeTask, TaskRefusedError


def test_a_task_names_its_harness_its_effort_and_its_model() -> None:
    task = CodeTask.from_inputs(inputs(CODEX, "openai", reasoning_effort="high"))
    assert task.harness.adapter_id == "nvidia.fabric.codex"
    assert task.harness.settings.reasoning_effort == "high"
    assert (task.model.provider, task.model.model) == ("openai", "a-model")
    assert (task.repository, task.base_branch) == ("the-guish/m3-factory", "main")


def test_a_task_without_an_effort_leaves_the_harness_its_default() -> None:
    plain = inputs()
    del plain["harness"]["settings"]
    assert CodeTask.from_inputs(plain).harness.settings.reasoning_effort is None


def test_a_task_chooses_the_effort_alone_among_the_settings() -> None:
    with pytest.raises(TaskRefusedError) as refused:
        CodeTask.from_inputs(inputs(permission_mode="bypassPermissions"))
    assert str(refused.value) == (
        "the task's inputs are refused: "
        "harness.settings.permission_mode: Extra inputs are not permitted"
    )


def test_a_task_of_another_kind_is_refused() -> None:
    with pytest.raises(TaskRefusedError, match="kind: Input should be 'code'"):
        CodeTask.from_inputs({**inputs(), "kind": "review"})


def test_each_missing_field_is_named() -> None:
    with pytest.raises(TaskRefusedError) as refused:
        CodeTask.from_inputs({"kind": "code", "prompt": "Make the flaky test steady."})
    for field in ("repository", "base_branch", "harness", "model"):
        assert f"{field}: Field required" in str(refused.value)


def test_a_refusal_holds_no_value_of_the_inputs() -> None:
    with pytest.raises(TaskRefusedError) as refused:
        CodeTask.from_inputs({**inputs(), "prompt": ["a secret the admin pasted"]})
    assert "prompt: Input should be a valid string" in str(refused.value)
    assert "secret" not in str(refused.value)
