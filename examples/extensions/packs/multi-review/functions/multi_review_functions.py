"""The Python tasks of the flow multi_review, which the functions worker runs on m3-functions.

- ``plan``: one brief per reviewer, for the fan-out reviews.
- ``collect``: every review, as the consolidation's brief.
- ``report``: the merged findings and the reviews, as one report: the run's output.
"""

from __future__ import annotations

import json
from typing import Any

CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "default"
EFFORTS = {
    "haiku": CLAUDE_EFFORTS,
    "sonnet": CLAUDE_EFFORTS,
    "opus": CLAUDE_EFFORTS,
    "fable": CLAUDE_EFFORTS,
    # OpenCode takes no effort: the model's own is its only one. runners/multi_review.py holds
    # the same models.
    "gemini-hydrogen": (DEFAULT_EFFORT,),
    "gemini-neon": (DEFAULT_EFFORT,),
    "gemini-carbon": (DEFAULT_EFFORT,),
    "nemotron-lightning": (DEFAULT_EFFORT,),
    "nemotron-super": (DEFAULT_EFFORT,),
    "nemotron-ultra": (DEFAULT_EFFORT,),
}
"""The efforts of each model of a reviewer."""
MODELS = tuple(EFFORTS)
MOST = 10
"""The most reviewers of one run."""

ICONS = {"blocker": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}
ORDER = list(ICONS)


def plan(reviewers: str, instructions: str) -> list[str]:
    """The briefs, each one string of JSON: ``{"key": "reviewer-1", "model": "haiku",
    "effort": "medium", "instructions": ...}``. ``reviewers`` is a JSON list of rows,
    ``{"model": ..., "effort": ...}``, as one string. A model that takes no effort may leave it
    out: its effort is then ``default``. Reviewers are keyed by their row, from 1.
    """
    try:
        rows = json.loads(reviewers or "")
    except json.JSONDecodeError as error:
        raise ValueError(f"reviewers: expected a JSON list of rows: {error}") from None
    if not isinstance(rows, list) or not rows:
        raise ValueError("reviewers: expected one row at least")
    if len(rows) > MOST:
        raise ValueError(f"reviewers: {len(rows)} rows, and {MOST} at most")
    said = str(instructions or "").strip()
    briefs = []
    for number, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or row.get("model") not in MODELS:
            raise ValueError(f"reviewers: row {number}: expected a model of {MODELS}: {row!r}")
        allowed = EFFORTS[row["model"]]
        effort = row.get("effort", DEFAULT_EFFORT if allowed == (DEFAULT_EFFORT,) else None)
        if effort not in allowed:
            raise ValueError(
                f"reviewers: row {number}: {row['model']} takes an effort of {allowed}: {row!r}"
            )
        brief = {
            "key": f"reviewer-{number}",
            "model": row["model"],
            "effort": effort,
            "instructions": said,
        }
        briefs.append(json.dumps(brief))
    return briefs


def collect(reviews: Any) -> str:
    """One string of JSON, ``{"reviews": [{"reviewer": "reviewer-1", "findings": [...]}, ...]}``,
    which the task consolidate hands its runner as its prompt."""
    if not isinstance(reviews, list) or not all(isinstance(r, dict) for r in reviews):
        raise ValueError("reviews: expected the list of the reviews")
    brief = {"reviews": [{"reviewer": r["reviewer"], "findings": r["findings"]} for r in reviews]}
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
        "| reviewer | model | effort | findings |",
        "|---|---|---|---|",
        *(
            f"| {r['reviewer']} | {r['model']} | {r['effort']} | {len(r['findings'])} |"
            for r in reviews
        ),
        f"| consolidation | {consolidation['model']} | {consolidation['effort']} "
        f"| {len(groups)} groups |",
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
                "model": r["model"],
                "effort": r["effort"],
                "findings": len(r["findings"]),
            }
            for r in reviews
        },
        "consolidated_by": {"model": consolidation["model"], "effort": consolidation["effort"]},
        "findings": groups,
        "reviews": {
            r["reviewer"]: {"summary": r["summary"], "findings": r["findings"]} for r in reviews
        },
        "report": "\n".join(lines) + "\n",
    }
