"""The usage of a run: each invocation's tokens and cost, in one meaning for every harness.

The results are Fabric's, in the forms that its Claude Code, Codex and OpenCode adapters give.
"""

from __future__ import annotations

from typing import Any

from fabric_testing import CLAUDE, CODEX, OPENCODE, result

from m3_worker.usage import DETAILED, combined, invocation, tokens, usage_record

SESSION_REF = {
    "schema_version": "fabric.session_ref/v1alpha1",
    "adapter_id": CLAUDE,
    "session_id": "ref-1",
}


def claude(cost: float | None = 0.42, **output: Any) -> dict[str, Any]:
    """Claude Code's result: Anthropic's input excludes the cache, and the detailed counters
    name the cache's reads and writes."""
    return result(
        status="succeeded",
        session_ref=SESSION_REF,
        output={
            "response": "Done.",
            "session_id": "session-1",
            "model_usage": {"claude-opus-5-5": {"inputTokens": 12, "outputTokens": 500}},
            "num_turns": 3,
            "duration_ms": 1200,
            **output,
        },
        usage={
            "input_tokens": 12,
            "output_tokens": 500,
            "total_tokens": 512,
            "cost_usd": cost,
            "metadata": {
                DETAILED: {
                    "input_tokens": 12,
                    "cached_input_tokens": 3000,
                    "cache_write_input_tokens": 800,
                    "input_tokens_include_cache": False,
                    "output_tokens": 500,
                    "output_tokens_include_reasoning": True,
                }
            },
        },
    ).to_mapping()


def test_a_claude_invocation_counts_the_input_apart_from_the_cache() -> None:
    assert invocation(1, claude()) == {
        "seq": 1,
        "status": "succeeded",
        "session_id": "session-1",
        "input_tokens": 12,
        "output_tokens": 500,
        "cache_read_tokens": 3000,
        "cache_write_tokens": 800,
        "cost_usd": 0.42,
        "num_turns": 3,
        "duration_ms": 1200,
        "model_usage": {"claude-opus-5-5": {"inputTokens": 12, "outputTokens": 500}},
    }


def test_a_codex_invocation_takes_the_cache_out_of_its_input() -> None:
    codex = result(
        adapter_id=CODEX,
        status="succeeded",
        output={"response": "Done.", "thread_id": "thread-1", "duration_ms": 900},
        usage={
            "input_tokens": 1000,
            "cached_input_tokens": 600,
            "input_tokens_include_cache": True,
            "output_tokens": 50,
            "total_tokens": 1050,
        },
    ).to_mapping()
    assert invocation(1, codex) == {
        "seq": 1,
        "status": "succeeded",
        "session_id": "thread-1",
        "input_tokens": 400,
        "output_tokens": 50,
        "cache_read_tokens": 600,
        "cache_write_tokens": None,
        "cost_usd": None,
        "num_turns": None,
        "duration_ms": 900,
        "model_usage": None,
    }


def test_an_input_that_holds_an_unknown_cache_is_unknown() -> None:
    # OpenCode's input counts the cache. Without the cache's count, the input alone is unknown.
    opencode = {"input_tokens": 1000, "input_tokens_include_cache": True, "output_tokens": 50}
    assert tokens(opencode) == {
        "input_tokens": None,
        "output_tokens": 50,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
    }
    # A cache larger than the input that holds it is no count either.
    wrong = {"input_tokens": 10, "cached_input_tokens": 20, "input_tokens_include_cache": True}
    assert tokens(wrong)["input_tokens"] is None


def test_an_input_of_unknown_meaning_is_taken_as_it_is() -> None:
    assert tokens({"input_tokens": 12, "output_tokens": 5})["input_tokens"] == 12


def test_the_detailed_counters_of_an_adapter_are_read_from_its_extensions_too() -> None:
    usage = {
        "input_tokens": 99,
        "output_tokens": 7,
        "extensions": {
            DETAILED: {
                "input_tokens": 12,
                "cached_input_tokens": 30,
                "cache_write_input_tokens": 8,
                "input_tokens_include_cache": False,
            }
        },
    }
    # The detailed counters give the input, and the usage's own counters the output.
    assert tokens(usage) == {
        "input_tokens": 12,
        "output_tokens": 7,
        "cache_read_tokens": 30,
        "cache_write_tokens": 8,
    }


def test_a_failed_invocation_without_usage_reports_nulls() -> None:
    failed = result(
        adapter_id=OPENCODE,
        status="failed",
        output=None,
        error={"stage": "invoke", "code": "opencode_failed", "message": "exit 1"},
    ).to_mapping()
    assert invocation(2, failed) == {
        "seq": 2,
        "status": "failed",
        "session_id": None,
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "cost_usd": None,
        "num_turns": None,
        "duration_ms": None,
        "model_usage": None,
    }


def test_the_session_falls_back_on_fabrics_reference() -> None:
    mapping = claude()
    del mapping["output"]["session_id"]
    assert invocation(1, mapping)["session_id"] == "ref-1"


def test_a_record_names_its_task_and_sums_its_invocations() -> None:
    record = usage_record(
        [claude(cost=0.1), claude(cost=0.2, session_id="session-1")],
        run_id="run-1",
        task_id="task-1",
        attempt=2,
        harness=CLAUDE,
        provider="anthropic",
        model="claude-opus-5-5",
    )
    assert {key: value for key, value in record.items() if key != "invocations"} == {
        "run_id": "run-1",
        "task_id": "task-1",
        "attempt": 2,
        "harness": CLAUDE,
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "total": {
            "input_tokens": 24,
            "output_tokens": 1000,
            "cache_read_tokens": 6000,
            "cache_write_tokens": 1600,
            "cost_usd": 0.3,
        },
    }
    assert [entry["seq"] for entry in record["invocations"]] == [1, 2]


def test_a_total_sums_the_known_counts_and_an_unknown_cost_leaves_it_unknown() -> None:
    no_usage = result(status="failed", output=None).to_mapping()
    record = usage_record(
        [claude(cost=None), no_usage],
        run_id=None,
        task_id=None,
        attempt=None,
        harness=CLAUDE,
        provider="anthropic",
        model="claude-opus-5-5",
    )
    assert record["total"] == {
        "input_tokens": 12,
        "output_tokens": 500,
        "cache_read_tokens": 3000,
        "cache_write_tokens": 800,
        "cost_usd": None,
    }
    # A count that no invocation reports stays unknown in the total.
    record = usage_record(
        [no_usage],
        run_id=None,
        task_id=None,
        attempt=None,
        harness=CLAUDE,
        provider="anthropic",
        model="claude-opus-5-5",
    )
    assert set(record["total"].values()) == {None}


def test_a_task_that_asked_twice_combines_its_records() -> None:
    def record(cost: float) -> dict[str, Any]:
        return usage_record(
            [claude(cost=cost)],
            run_id="run-1",
            task_id="task-1",
            attempt=1,
            harness=CLAUDE,
            provider="anthropic",
            model="claude-opus-5-5",
        )

    both = combined([record(0.1), None, record(0.2)])
    assert both is not None
    assert (both["task_id"], both["model"]) == ("task-1", "claude-opus-5-5")
    assert [entry["seq"] for entry in both["invocations"]] == [1, 2]
    assert both["total"]["cost_usd"] == 0.3
    assert both["total"]["input_tokens"] == 24
    # A runner whose agent never answered has no usage to combine.
    assert combined([None, None]) is None
