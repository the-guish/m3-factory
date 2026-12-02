"""The Python tasks of the flow sec_triage, which the functions worker runs on m3-functions.

- ``pick_reviewer``: the reviewer that the triage's answer calls for, as a runner's name.
- ``report``: the triage and the review, as one report: the run's output.
"""

from __future__ import annotations

from typing import Any

DEEP = "sec-review-deep"
STANDARD = "sec-review"

ICONS = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}
VERDICTS = {
    "block": "Block: fix before merging",
    "concerns": "Concerns: look before merging",
    "no_issues": "No security issue found",
}


def pick_reviewer(triage: Any) -> str:
    """A pull request that touches security gets the deep review, on Fable at extra-high
    effort; any other gets the review on Opus at medium effort. The answer is a runner of the
    code worker's, which the flow's next task, review, takes as its runner."""
    if not isinstance(triage, dict) or not isinstance(triage.get("touches_security"), bool):
        raise ValueError("triage: expected the answer of sec-triage, with touches_security")
    return DEEP if triage["touches_security"] else STANDARD


def report(pull_request: str, triage: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """The report, with its text in Markdown under ``markdown``: the run's output, which a
    person reads in neorc's UI, or a step after this one posts on the pull request."""
    order = list(ICONS)
    findings = sorted(
        review.get("findings", []), key=lambda f: order.index(f.get("severity", "low"))
    )
    reviewer = review["model"] + (f", {review['effort']} effort" if review.get("effort") else "")
    touches = "yes: " + ", ".join(triage["areas"]) if triage["touches_security"] else "no"
    lines = [
        f"## Security triage of {pull_request}",
        "",
        f"**{VERDICTS.get(review['verdict'], review['verdict'])}**",
        "",
        "| | |",
        "|---|---|",
        f"| touches security | {touches} |",
        f"| triage | {triage['reason']} ({triage['model']}) |",
        f"| reviewed by | {reviewer} |",
        "",
        review["summary"],
    ]
    for finding in findings:
        where = finding["file"] + (f":{finding['line']}" if finding.get("line") else "")
        lines += [
            "",
            f"### {ICONS.get(finding['severity'], '')} {finding['title']}",
            f"`{where}`, {finding['severity']}",
            "",
            finding["detail"],
            "",
            f"**Fix:** {finding['fix']}",
        ]
    return {
        "pull_request": pull_request,
        "touches_security": triage["touches_security"],
        "areas": triage["areas"],
        "reviewed_by": {"model": review["model"], "effort": review.get("effort")},
        "verdict": review["verdict"],
        "findings": findings,
        "markdown": "\n".join(lines) + "\n",
    }
