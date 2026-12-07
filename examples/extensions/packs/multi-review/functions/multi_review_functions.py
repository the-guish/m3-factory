"""The Python tasks of the flow multi_review, which the functions worker runs on m3-functions.

- ``plan``: one brief per reviewer, for the fan-out reviews.
- ``collect``: every review, and the consolidator, as the consolidation's brief.
- ``report``: the merged findings and the reviews, as one report: the run's output.

A row names an agent: a reviewer or the consolidator. It holds a harness, a model of the
harness's, with its provider, and an effort of the harness's, as ``AGENTS`` lists them:
``{"harness": "nvidia.fabric.codex", "model_provider": "openrouter", "model":
"openai/gpt-6.2-sol", "effort": "high"}``. A row without a harness is Claude Code's, with a
model of ``MODELS``: ``{"model": "opus", "effort": "medium"}``, as the screen "Review with
report" sends it. ``agent`` checks a row, and the briefs carry the agent that it names.
"""

from __future__ import annotations

import json
from typing import Any

CLAUDE = "nvidia.fabric.claude"

AGENTS: dict[str, dict[str, Any]] = {
    CLAUDE: {
        "efforts": ("low", "medium", "high", "xhigh", "max"),
        "models": {
            ("anthropic", "claude-opus-5-5"),
            ("anthropic", "claude-sonnet-5-5"),
            ("anthropic", "claude-haiku-5-5"),
            ("anthropic", "claude-fable-5-2"),
        },
    },
    # Codex, OpenCode and Hermes reach their models through OpenRouter, and Codex the provider
    # openai's on a ChatGPT plan, as examples/extensions/catalog.toml lists them.
    "nvidia.fabric.codex": {
        "efforts": ("low", "medium", "high"),
        "models": {
            ("openrouter", "openai/gpt-6.2-sol"),
            ("openrouter", "openai/gpt-6.1-terra"),
            ("openai", "gpt-5.6-luna"),
            ("openai", "gpt-5.6-terra"),
        },
    },
    # OpenCode takes no effort: its rows hold an empty one, the harness's default.
    "nvidia.fabric.opencode": {
        "efforts": (),
        "models": {
            ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b"),
            ("openrouter", "nvidia/nemotron-3.5-super-vl"),
            ("openrouter", "nvidia/nemotron-3.5-lightning"),
            ("openrouter", "google/gemini-4-neon"),
            ("openrouter", "google/gemini-4-hydrogen"),
            ("openrouter", "mistralai/mistral-large-4-0"),
        },
    },
    # Hermes reaches Gemini and Nemotron through OpenRouter. The worker turns the effort into
    # the adapter's own reasoning_config.
    "nvidia.fabric.hermes": {
        "efforts": ("low", "medium", "high"),
        "models": {
            ("openrouter", "google/gemini-4-neon"),
            ("openrouter", "google/gemini-4-hydrogen"),
            ("openrouter", "google/gemini-4-carbon"),
            ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b"),
            ("openrouter", "nvidia/nemotron-3.5-super-vl"),
            ("openrouter", "nvidia/nemotron-3.5-lightning"),
        },
    },
}
"""The harnesses that a row may name, each with its efforts and its models, as (provider,
model). The screens of ``ui/agents.ts`` list the same."""

MODELS = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "fable": "claude-fable-5-2",
}
"""The short names of Claude's models, of a row without a harness."""

EFFORTS = AGENTS[CLAUDE]["efforts"]

CONSOLIDATOR: dict[str, str] = {"model": "opus", "effort": "medium"}
"""The consolidator of a run that names none."""

MOST = 10
"""The most reviewers of one run."""


def agent(row: Any, at: str) -> dict[str, str]:
    """The agent that a row names, checked against ``AGENTS``: ``{"harness": ...,
    "model_provider": ..., "model": ..., "effort": ...}``, as a runner asks it. ``at`` names the
    row in the error. An empty effort is the harness's default."""
    if not isinstance(row, dict):
        raise ValueError(f"{at}: expected a row of harness, model and effort: {row!r}")
    if "harness" not in row:
        if row.get("model") not in MODELS or row.get("effort") not in EFFORTS:
            raise ValueError(
                f"{at}: expected a model of {tuple(MODELS)} and an effort of {EFFORTS}: {row!r}"
            )
        return {
            "harness": CLAUDE,
            "model_provider": "anthropic",
            "model": MODELS[row["model"]],
            "effort": row["effort"],
        }
    harness = AGENTS.get(row["harness"])
    if harness is None:
        raise ValueError(f"{at}: expected a harness of {tuple(AGENTS)}: {row!r}")
    if (row.get("model_provider"), row.get("model")) not in harness["models"]:
        raise ValueError(f"{at}: {row['harness']} has no such model: {row!r}")
    effort = row.get("effort") or ""
    if effort and effort not in harness["efforts"]:
        efforts = harness["efforts"] or "none"
        raise ValueError(f"{at}: {row['harness']} takes an effort of {efforts}: {row!r}")
    return {
        "harness": row["harness"],
        "model_provider": row["model_provider"],
        "model": row["model"],
        "effort": effort,
    }


def reviewers_of(reviewers: str) -> list[dict[str, Any]]:
    """The rows of reviewers, checked: a JSON list, in one string, of one row at least and of
    ``MOST`` at most. Raises ``ValueError`` on the first wrong row."""
    try:
        rows = json.loads(reviewers or "")
    except json.JSONDecodeError as error:
        raise ValueError(f"reviewers: expected a JSON list of rows: {error}") from None
    if not isinstance(rows, list) or not rows:
        raise ValueError("reviewers: expected one row at least")
    if len(rows) > MOST:
        raise ValueError(f"reviewers: {len(rows)} rows, and {MOST} at most")
    for number, row in enumerate(rows, start=1):
        agent(row, f"reviewers: row {number}")
    return rows


def consolidator_of(consolidator: str) -> dict[str, Any]:
    """The consolidator's row, checked: one row, as JSON in one string. Empty is
    ``CONSOLIDATOR``."""
    if not str(consolidator or "").strip():
        return dict(CONSOLIDATOR)
    try:
        row = json.loads(consolidator)
    except json.JSONDecodeError as error:
        raise ValueError(f"consolidator: expected a JSON row: {error}") from None
    agent(row, "consolidator")
    return row  # type: ignore[no-any-return]


ICONS = {"blocker": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}
ORDER = list(ICONS)


def plan(reviewers: str, instructions: str) -> list[str]:
    """The briefs, each one string of JSON: ``{"key": "reviewer-1", "model": "haiku",
    "effort": "medium", "agent": {...}, "instructions": ...}``. ``reviewers`` is a JSON list of
    rows, as one string. ``model`` and ``effort`` are the row's, as the report shows them, and
    ``agent`` is the agent that the row names. Reviewers are keyed by their row, from 1.
    """
    said = str(instructions or "").strip()
    briefs = []
    for number, row in enumerate(reviewers_of(reviewers), start=1):
        chosen = agent(row, f"reviewers: row {number}")
        brief = {
            "key": f"reviewer-{number}",
            "model": row["model"],
            "effort": chosen["effort"],
            "agent": chosen,
            "instructions": said,
        }
        briefs.append(json.dumps(brief))
    return briefs


def collect(reviews: Any, consolidator: str = "") -> str:
    """One string of JSON, ``{"reviews": [{"reviewer": "reviewer-1", "findings": [...]}, ...],
    "consolidator": {"model": ..., "effort": ..., "agent": {...}}}``, which the task consolidate
    hands its runner as its prompt. ``consolidator`` is the consolidator's row, as JSON; empty
    is ``CONSOLIDATOR``."""
    if not isinstance(reviews, list) or not all(isinstance(r, dict) for r in reviews):
        raise ValueError("reviews: expected the list of the reviews")
    row = consolidator_of(consolidator)
    chosen = agent(row, "consolidator")
    brief = {
        "reviews": [{"reviewer": r["reviewer"], "findings": r["findings"]} for r in reviews],
        "consolidator": {"model": row["model"], "effort": chosen["effort"], "agent": chosen},
    }
    return json.dumps(brief, ensure_ascii=False)


def report(
    pull_request: str, reviews: list[dict[str, Any]], consolidation: dict[str, Any]
) -> dict[str, Any]:
    """The run's output: the reviewers, the merged findings, each reviewer's own findings, and
    the report in Markdown under ``report``, which a person reads in neorc's UI."""
    groups = sorted(consolidation["findings"], key=lambda g: ORDER.index(g["severity"]))
    by_reviewer = {r["reviewer"]: r for r in reviews}
    counts = {s: sum(1 for g in groups if g["severity"] == s) for s in ORDER}
    lines = [
        f"## Multi review of {pull_request}",
        "",
        " · ".join(f"{ICONS[s]} {counts[s]} {s}" for s in ORDER),
        "",
        "| reviewer | harness | model | effort | findings |",
        "|---|---|---|---|---|",
        *(
            f"| {r['reviewer']} | {_harness(r)} | {r['model']} | {r['effort']} "
            f"| {len(r['findings'])} |"
            for r in reviews
        ),
        f"| consolidation | {_harness(consolidation)} | {consolidation['model']} "
        f"| {consolidation['effort']} | {len(groups)} groups |",
    ]
    for group in groups:
        lines += [
            "",
            f"### {group['key']} {ICONS[group['severity']]} {group['title']}",
            f"{group['severity']}, by majority vote",
            "",
            group["description"],
            "",
            "| reviewer | finding | severity | where |",
            "|---|---|---|---|",
        ]
        for reviewer, link in sorted(group["links"].items()):
            finding = by_reviewer[reviewer]["findings"][link["finding"] - 1]
            where = finding["file"] + (f":{finding['line']}" if finding.get("line") else "")
            lines.append(
                f"| {reviewer} | {link['finding']}: {finding['title']} | {link['severity']} "
                f"| `{where}` |"
            )
    missed = [r["reviewer"] for r in reviews if not r["findings"]]
    if missed:
        lines += ["", "Found nothing: " + ", ".join(missed) + "."]
    return {
        "pull_request": pull_request,
        "reviewers": {
            r["reviewer"]: {
                "harness": _harness(r),
                "model": r["model"],
                "effort": r["effort"],
                "findings": len(r["findings"]),
            }
            for r in reviews
        },
        "consolidated_by": {
            "harness": _harness(consolidation),
            "model": consolidation["model"],
            "effort": consolidation["effort"],
        },
        "findings": groups,
        "reviews": {
            r["reviewer"]: {"summary": r["summary"], "findings": r["findings"]} for r in reviews
        },
        "report": "\n".join(lines) + "\n",
    }


def _harness(answer: dict[str, Any]) -> str:
    """The harness of a reviewer's or of the consolidation's answer: Claude Code's for a runner
    that named none."""
    return str(answer.get("harness") or CLAUDE)
