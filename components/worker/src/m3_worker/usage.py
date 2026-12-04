"""What an agent's run used: the tokens and the cost of each invocation of its harness.

The record goes in the run's ``Outcome.usage``, beside its result or its error
(docs/architecture/components.md, "The usage"). It holds the run's task, its harness and its
model, an entry for each invocation, and their total.

Fabric's result of an invocation holds its usage, as its adapter reports it. The record reads
each count in one meaning for every harness: Anthropic's.

- ``input_tokens`` excludes the cache reads, and the cache writes that the harness counts apart.
- ``cache_read_tokens`` and ``cache_write_tokens`` count the cache's reads and writes.
- ``cost_usd`` is the invocation's cost that the harness reports, at the API's list prices. The
  worker computes no price.

A count that the harness does not report is ``None``. Pure code: Fabric's results in, a record
out.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

DETAILED = "nemo_fabric.detailed_token_usage.v1"
"""The key of an adapter's detailed counters, in the usage's ``metadata`` of a Fabric result."""

COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
"""The token counts of an invocation, and of the total."""

_DETAILED_INPUT = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "input_tokens_include_cache",
)
"""A detailed field of the input: any one makes the detailed counters the input's source."""


def usage_record(
    results: Sequence[Mapping[str, Any]],
    *,
    run_id: str | None,
    task_id: str | None,
    attempt: int | None,
    harness: str,
    provider: str,
    model: str,
) -> dict[str, Any]:
    """The usage of a run, from Fabric's results of its invocations, in their order.

    Each result is the plain form of a ``RunResult``, as its ``to_mapping()`` gives it.
    """
    invocations = [invocation(seq, result) for seq, result in enumerate(results, start=1)]
    return {
        "run_id": run_id,
        "task_id": task_id,
        "attempt": attempt,
        "harness": harness,
        "provider": provider,
        "model": model,
        "invocations": invocations,
        "total": total(invocations),
    }


def invocation(seq: int, result: Mapping[str, Any]) -> dict[str, Any]:
    """The usage of one invocation, from Fabric's result of it."""
    usage = _mapping(result.get("usage"))
    output = _mapping(result.get("output"))
    model_usage = output.get("model_usage")
    status = result.get("status")
    return {
        "seq": seq,
        "status": status if isinstance(status, str) else None,
        "session_id": _session_id(result, output),
        **tokens(usage),
        "cost_usd": _amount(usage.get("cost_usd")),
        "num_turns": _count(output.get("num_turns")),
        "duration_ms": _amount(output.get("duration_ms")),
        "model_usage": model_usage if isinstance(model_usage, dict) else None,
    }


def tokens(usage: Mapping[str, Any]) -> dict[str, int | None]:
    """The four token counts of a Fabric usage.

    The adapter's detailed counters give the input when they hold any field of it, and the
    output when they hold its count. The usage's own counters give the rest.
    """
    metadata = _mapping(usage.get("metadata"))
    detailed = _mapping(metadata.get(DETAILED) or _mapping(usage.get("extensions")).get(DETAILED))
    source = detailed if any(field in detailed for field in _DETAILED_INPUT) else usage
    reads = _count(source.get("cached_input_tokens"))
    writes = _count(source.get("cache_write_input_tokens"))
    inputs = _count(source.get("input_tokens"))
    if inputs is not None and source.get("input_tokens_include_cache") is True:
        # The input counts the cache too: an unknown cache leaves the input unknown.
        cached = None if reads is None else reads + (writes or 0)
        inputs = None if cached is None or cached > inputs else inputs - cached
    output = detailed if "output_tokens" in detailed else usage
    return {
        "input_tokens": inputs,
        "output_tokens": _count(output.get("output_tokens")),
        "cache_read_tokens": reads,
        "cache_write_tokens": writes,
    }


def total(invocations: Sequence[Mapping[str, Any]]) -> dict[str, int | float | None]:
    """The sum of each count that the invocations report, and their cost.

    A count that no invocation reports is ``None``. The cost is ``None`` when any invocation's
    cost is unknown.
    """
    summed: dict[str, int | float | None] = {}
    for name in COUNTS:
        known = [entry[name] for entry in invocations if entry.get(name) is not None]
        summed[name] = sum(known) if known else None
    costs = [entry.get("cost_usd") for entry in invocations]
    known_costs = [cost for cost in costs if isinstance(cost, int | float)]
    summed["cost_usd"] = (
        # Drop the float sum's noise, far below a token's price.
        round(sum(known_costs), 10) if costs and len(known_costs) == len(costs) else None
    )
    return summed


def combined(records: Sequence[object]) -> dict[str, Any] | None:
    """One record of the records of a task that asked its agent more than once, in order.

    It names the first record's task, harness and model, and holds every invocation. A record
    that is no mapping, such as the ``None`` of a run whose agent never answered, adds nothing.
    """
    known = [record for record in records if isinstance(record, Mapping)]
    if not known:
        return None
    entries = [
        entry
        for record in known
        for entry in record.get("invocations") or ()
        if isinstance(entry, Mapping)
    ]
    invocations = [{**entry, "seq": seq} for seq, entry in enumerate(entries, start=1)]
    return {**known[0], "invocations": invocations, "total": total(invocations)}


def _session_id(result: Mapping[str, Any], output: Mapping[str, Any]) -> str | None:
    """The harness's session: Claude Code's ``session_id``, Codex's ``thread_id``, or Fabric's
    reference of the session."""
    for found in (
        output.get("session_id"),
        output.get("thread_id"),
        _mapping(result.get("session_ref")).get("session_id"),
    ):
        if isinstance(found, str) and found:
            return found
    return None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _amount(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value
