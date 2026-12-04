"""The Python tasks of the flow multi_review, which the functions worker runs on m3-functions.

- ``plan``: one brief per reviewer, for the fan-out reviews.
- ``collect``: every review, as the consolidation's brief.
- ``report``: the merged findings and the reviews, as one report: the run's output. It names
  the run and the commits that the reviewers read.
"""

from __future__ import annotations

import json
from typing import Any

MODELS = ("haiku", "sonnet", "opus", "fable")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MOST = 10
"""The most reviewers of one run."""

ICONS = {"blocker": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}
ORDER = list(ICONS)


def plan(reviewers: str, instructions: str) -> list[str]:
    """The briefs, each one string of JSON: ``{"key": "reviewer-1", "model": "haiku",
    "effort": "medium", "instructions": ...}``. ``reviewers`` is a JSON list of rows,
    ``{"model": ..., "effort": ...}``, as one string. Reviewers are keyed by their row, from 1.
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
        if (
            not isinstance(row, dict)
            or row.get("model") not in MODELS
            or row.get("effort") not in EFFORTS
        ):
            raise ValueError(
                f"reviewers: row {number}: expected a model of {MODELS} and an effort of "
                f"{EFFORTS}: {row!r}"
            )
        brief = {
            "key": f"reviewer-{number}",
            "model": row["model"],
            "effort": row["effort"],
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


def commits_of(reviews: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The commits that the review is about: the ones that every reviewer read. ``None`` when
    two reviewers read different ones, or when a reviewer's agent names none.

    Each reviewer checks the pull request out on its own, so a push between two checkouts gives
    two reviewers two heads. A finding that 2 of 3 found says little then.
    """
    read = [r.get("commits") for r in reviews]
    first = read[0] if read else None
    if not isinstance(first, dict) or not first.get("head"):
        return None
    return first if all(commits == first for commits in read) else None


def _short(commit: Any) -> str:
    return str(commit or "")[:12] or "no commit"


def _read(reviews: list[dict[str, Any]], commits: dict[str, Any] | None) -> list[str]:
    """The report's lines on the commits that the reviewers read: none when no agent names
    any."""
    if commits is not None:
        base = f"`{commits.get('base_branch')}` at `{_short(commits.get('base'))}`"
        return [f"The reviewers read `{_short(commits['head'])}`, against {base}.", ""]
    heads = [(r["reviewer"], (r.get("commits") or {}).get("head")) for r in reviews]
    if not any(head for _, head in heads):
        return []
    told = ", ".join(f"{reviewer} `{_short(head)}`" for reviewer, head in heads)
    return [f"The reviewers read different commits: {told}.", ""]


def report(
    pull_request: str,
    reviews: list[dict[str, Any]],
    consolidation: dict[str, Any],
    run_id: str = "",
) -> dict[str, Any]:
    """The run's output: the reviewers, the merged findings, each reviewer's own findings, and
    the report in Markdown under ``report``, which a person reads in neorc's UI.

    ``id`` is the run's own, and ``commits`` names the code that the reviewers read: a pull
    request moves, so the two say which review of which code a finding belongs to.
    """
    groups = sorted(consolidation["findings"], key=lambda g: ORDER.index(g["severity"]))
    by_reviewer = {r["reviewer"]: r for r in reviews}
    counts = {s: sum(1 for g in groups if g["severity"] == s) for s in ORDER}
    commits = commits_of(reviews)
    lines = [
        f"## Multi review of {pull_request}",
        "",
        *_read(reviews, commits),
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
        "id": str(run_id or "") or None,
        "pull_request": pull_request,
        "commits": commits,
        "reviewers": {
            r["reviewer"]: {
                "model": r["model"],
                "effort": r["effort"],
                "findings": len(r["findings"]),
            }
            for r in reviews
        },
        "consolidated_by": {"model": consolidation["model"], "effort": consolidation["effort"]},
        # What the consolidation read and cost. It is asked twice when its first answer is wrong.
        "consolidation": {
            "agent": consolidation.get("agent"),
            "questions": len(consolidation.get("usages") or [None]),
            "commits": consolidation.get("commits"),
            "usages": consolidation.get("usages") or [],
        },
        "findings": groups,
        "reviews": {
            r["reviewer"]: {
                "summary": r["summary"],
                "findings": r["findings"],
                "agent": r.get("agent"),
                "question": r.get("question"),
                "commits": r.get("commits"),
                "usage": r.get("usage"),
            }
            for r in reviews
        },
        "report": "\n".join(lines) + "\n",
    }
