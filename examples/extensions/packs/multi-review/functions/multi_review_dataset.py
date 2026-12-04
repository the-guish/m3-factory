"""The dataset of the pack's reviews, and its copy on Kaggle, on m3-functions.

``backup`` is the one task of the flow review_dataset_backup. It reads every run of the pack's
flows from neorc's manager, writes them as a folder of tables, and uploads the folder to Kaggle
as a new version of one dataset (README.md, "The flow, review_dataset_backup"). neorc starts
no run on a schedule: a cron outside it starts the flow, once a week.

The folder holds:

- ``runs.jsonl``: every run, as neorc holds it: the copy that the tables are made of.
- ``reviews.jsonl``: one line per run of multi_review, with the commits that it read.
- ``reviewers.jsonl``: one line per reviewer of a review, with its agent, question and usage.
- ``findings.jsonl``: one line per finding of a reviewer, with the group it was merged into.
- ``groups.jsonl``: one line per merged finding, with the reviewers and the models that found it.
- ``work.jsonl``: one line per round of the quick loop: the agent's work, and the review after.
- ``decisions.jsonl``: one line per finding that a person triaged, with the decision and note.
- ``manifest.json``, ``README.md`` and ``dataset-metadata.json``, which Kaggle reads.

Each version is the whole dataset: a table is made again from the runs, every time. A line of a
table names its review by the id of the review's run, and a merged finding by that id and its
key, such as ``G1``.

The variables of this module:

- ``NEORC_MANAGER_ADDRESS`` and ``NEORC_API_TOKEN``: neorc's manager and the worker's own
  secret, as ``m3-worker-basic`` hands them to neorc's worker. The caller's role takes
  ``neorc/runs:read``.
- ``MULTI_REVIEW_DATASET``: the dataset on Kaggle, as ``owner/slug``. Without it the task writes
  the folder alone.
- ``MULTI_REVIEW_DATASET_TITLE``: the dataset's title on Kaggle, 6 to 50 characters.
- ``MULTI_REVIEW_DATASET_DIR``: where the folder is written, a temporary folder by default.
- ``KAGGLE_API_TOKEN``: Kaggle's token, which its command reads.
- ``MULTI_REVIEW_KAGGLE``: Kaggle's command, ``kaggle`` by default. The worker's image holds it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

SCHEMA = 1
"""The version of the tables' columns. A column that changes its meaning raises it."""

FLOWS = (
    "multi_review",
    "review_with_report",
    "full_cycle_code_review",
    "full_cycle_code_review_round",
    "deep_review_round",
    "quick_review_round",
    "ci_fix",
    "ci_fix_round",
)
"""The pack's flows, whose runs the dataset keeps."""

TABLES = ("reviews", "reviewers", "findings", "groups", "work", "decisions")

TIERS = {
    "quick_review_round": "quick",
    "deep_review_round": "deep",
    "review_with_report": "report",
}
"""A review's tier, by the flow that called multi_review. A review that a person started by
itself is ``direct``."""

DATASET, TITLE, FOLDER = (
    "MULTI_REVIEW_DATASET",
    "MULTI_REVIEW_DATASET_TITLE",
    "MULTI_REVIEW_DATASET_DIR",
)
KAGGLE = "MULTI_REVIEW_KAGGLE"
DEFAULT_TITLE = "multi-review: reviewers of pull requests"
PAGE = 200
"""The runs of one read. neorc's manager gives 500 at most."""
KAGGLE_SECONDS = 1800.0
"""How long one command of Kaggle's has: an upload of the whole dataset is the longest."""

CREATED = "is being created"
"""What Kaggle's command prints once it took a dataset or a version. It ends with 0 after an
error too, so the task reads what it printed."""

_DATASET = re.compile(r"^[A-Za-z0-9_-]+/[A-Za-z0-9_-]+$")
_PULL = re.compile(r"github\.com/([^/]+/[^/]+)/pull/(\d+)")

# The shapes of the secrets that a finding is most likely to quote. The list is a net: a secret
# of another shape passes.
_SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{40,}"
    r"|sk-[A-Za-z0-9_-]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|KGAT_[A-Za-z0-9]{20,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
REDACTED = "[redacted secret]"


# The runs, from neorc's manager.


async def runs_of(client: httpx.AsyncClient, flow: str) -> list[dict[str, Any]]:
    """Every run of a flow, sub-flow runs too, as neorc's manager holds them."""
    found: list[dict[str, Any]] = []
    before: str | None = None
    while True:
        params: dict[str, Any] = {"flow": flow, "root_only": "false", "limit": PAGE}
        if before:
            params["before"] = before
        answer = await client.get("/neorc/runs", params=params)
        if not answer.is_success:
            raise RuntimeError(
                f"neorc's manager answered {answer.status_code} for the runs of {flow}: "
                f"{answer.text[:300]}"
            )
        page = answer.json()["runs"]
        found += page
        if len(page) < PAGE:
            return found
        before = page[-1]["id"]


async def read_runs() -> list[dict[str, Any]]:
    """Every run of the pack's flows, the oldest first."""
    address = os.environ.get("NEORC_MANAGER_ADDRESS", "").rstrip("/")
    token = os.environ.get("NEORC_API_TOKEN", "")
    if not address or not token:
        raise RuntimeError(
            "NEORC_MANAGER_ADDRESS and NEORC_API_TOKEN name no manager of neorc to read the runs of"
        )
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=address, headers=headers, timeout=60.0) as client:
        runs = [run for flow in FLOWS for run in await runs_of(client, flow)]
    return sorted(runs, key=lambda run: (run.get("created_at") or "", run["id"]))


# The tables, from the runs.


def redact(value: Any) -> tuple[Any, int]:
    """A value with each text that looks like a secret replaced, and how many were."""
    if isinstance(value, str):
        return _SECRETS.subn(REDACTED, value)
    if isinstance(value, list):
        items = [redact(item) for item in value]
        return [item for item, _ in items], sum(count for _, count in items)
    if isinstance(value, dict):
        pairs = {key: redact(item) for key, item in value.items()}
        return {key: item for key, (item, _) in pairs.items()}, sum(n for _, n in pairs.values())
    return value, 0


def kept(run: dict[str, Any]) -> dict[str, Any]:
    """A run as the dataset keeps it: without the person who started it."""
    return {key: value for key, value in run.items() if key != "started_by"}


def tables(runs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The dataset's tables, from the runs that succeeded. A run that failed, or still runs,
    stays in ``runs.jsonl`` alone."""
    by_id = {run["id"]: run for run in runs}
    rows: dict[str, list[dict[str, Any]]] = {name: [] for name in TABLES}
    for run in runs:
        if run.get("status") != "succeeded" or not isinstance(run.get("output"), dict):
            continue
        if run["flow"] == "multi_review":
            _review(run, by_id.get(run.get("parent_id") or ""), rows)
        elif run["flow"] == "quick_review_round":
            rows["work"].append(_work(run))
        elif run["flow"] == "full_cycle_code_review_round":
            rows["decisions"] += _decisions(run)
    return rows


def _lineage(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "root_run": run.get("root_id"),
        "parent_run": run.get("parent_id"),
        "started_at": run.get("created_at"),
        "finished_at": run.get("finished_at"),
    }


def _review(
    run: dict[str, Any], parent: dict[str, Any] | None, rows: dict[str, list[dict[str, Any]]]
) -> None:
    """A run of multi_review, as one review, its reviewers, their findings and the groups."""
    output = run["output"]
    review = run["id"]
    commits = output.get("commits") or {}
    consolidation = output.get("consolidation") or {}
    consolidator = consolidation.get("agent") or output.get("consolidated_by") or {}
    pull = _PULL.search(str(output.get("pull_request") or ""))
    own = output.get("reviews") or {}
    rows["reviews"].append(
        {
            "review": review,
            **_lineage(run),
            "tier": TIERS.get(parent["flow"] if parent else "", "direct"),
            "flow_version": run.get("version"),
            "pull_request": output.get("pull_request"),
            "repository": pull.group(1) if pull else None,
            "number": int(pull.group(2)) if pull else None,
            # The code that the review is about. one_head is false when two reviewers read two
            # heads, or when an agent named none: such a review compares no reviewers.
            "one_head": bool(commits.get("head")),
            "head": commits.get("head"),
            "base_branch": commits.get("base_branch"),
            "base": commits.get("base"),
            "merge_base": commits.get("merge_base"),
            "reviewers": len(output.get("reviewers") or {}),
            "groups": len(output.get("findings") or []),
            "instructions": (run.get("inputs") or {}).get("instructions"),
            "consolidator_model": consolidator.get("model"),
            "consolidator_effort": consolidator.get("effort"),
            "consolidation_questions": consolidation.get("questions"),
        }
    )
    models: dict[str, Any] = {}
    grouped: dict[tuple[str, int], str] = {}
    for group in output.get("findings") or []:
        for reviewer, link in group["links"].items():
            grouped[reviewer, link["finding"]] = group["key"]
    for reviewer, told in sorted((output.get("reviewers") or {}).items()):
        wrote = own.get(reviewer) or {}
        agent = wrote.get("agent") or {}
        usage = wrote.get("usage") or {}
        models[reviewer] = agent.get("model") or told.get("model")
        rows["reviewers"].append(
            {
                "review": review,
                "reviewer": reviewer,
                "harness": agent.get("harness"),
                "provider": agent.get("provider"),
                # The model's own id, or the pack's name of it in a review before the id was kept.
                "model": models[reviewer],
                "effort": agent.get("effort") or told.get("effort"),
                "question": wrote.get("question"),
                "head": (wrote.get("commits") or {}).get("head"),
                "findings": len(wrote.get("findings") or []),
                **{
                    name: usage.get(name)
                    for name in (
                        "input_tokens",
                        "cached_input_tokens",
                        "output_tokens",
                        "total_tokens",
                        "cost_usd",
                    )
                },
                "summary": wrote.get("summary"),
            }
        )
        for finding in wrote.get("findings") or []:
            rows["findings"].append(
                {
                    "review": review,
                    "reviewer": reviewer,
                    "finding": finding["finding"],
                    "group": grouped.get((reviewer, finding["finding"])),
                    **{k: finding.get(k) for k in ("severity", "title", "file", "line")},
                    "detail": finding.get("detail"),
                    "fix": finding.get("fix"),
                }
            )
    for group in output.get("findings") or []:
        found_by = sorted(group["links"])
        rows["groups"].append(
            {
                "review": review,
                "key": group["key"],
                "severity": group["severity"],
                "title": group["title"],
                "description": group["description"],
                # How many reviewers found it, of how many, and which: an observation. Whether
                # the finding is right is another matter, which decisions.jsonl starts on.
                "found": len(found_by),
                "of": len(output.get("reviewers") or {}),
                "found_by": found_by,
                "models": sorted({str(models.get(reviewer)) for reviewer in found_by}),
            }
        )


def _work(run: dict[str, Any]) -> dict[str, Any]:
    """A round of the quick loop: what the agent did, and the review that read it."""
    output = run["output"]
    review = output.get("review") or {}
    return {
        "round": run["id"],
        **_lineage(run),
        "pull_request": output.get("pull_request"),
        "work": output.get("work"),
        "pushed": output.get("pushed"),
        # The review whose unanimous findings the agent was asked to fix.
        "fixes": output.get("fixes"),
        "state": output.get("state"),
        "tier": output.get("tier"),
        # The review that read the work, or the one that a stuck round holds.
        "review": review.get("id"),
        "head": (review.get("commits") or {}).get("head"),
    }


def _decisions(run: dict[str, Any]) -> list[dict[str, Any]]:
    """A round of the person: one line per finding that the person decided on."""
    output = run["output"]
    review = output.get("review") or {}
    return [
        {
            "round": run["id"],
            "root_run": run.get("root_id"),
            "review": review.get("id"),
            "tier": review.get("tier"),
            "head": (review.get("commits") or {}).get("head"),
            **{k: finding.get(k) for k in ("key", "found", "severity", "title", "where")},
            "decision": finding.get("decision"),
            "note": finding.get("note"),
            "verdict": output.get("verdict"),
            # stuck: the reviews ended on findings of every reviewer, which the person decides.
            "state": output.get("state"),
            "decided_at": run.get("finished_at"),
        }
        for finding in output.get("findings") or []
    ]


# The folder.


def _lines(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)


def write(folder: Path, runs: list[dict[str, Any]], dataset: str, title: str) -> dict[str, Any]:
    """Write the dataset in the folder, and return its manifest."""
    folder.mkdir(parents=True, exist_ok=True)
    held, redacted = redact([kept(run) for run in runs])
    files = {"runs.jsonl": _lines(held)}
    made = tables(held)
    for name in TABLES:
        files[f"{name}.jsonl"] = _lines(made[name])
    flows: dict[str, dict[str, Any]] = {}
    for run in held:
        flow = flows.setdefault(run["flow"], {"runs": 0, "versions": []})
        flow["runs"] += 1
        if run.get("version") not in flow["versions"]:
            flow["versions"].append(run.get("version"))
    manifest = {
        "schema": SCHEMA,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "runs": len(held),
        "last_run_at": max((run.get("created_at") or "" for run in held), default="") or None,
        "rows": {name: len(made[name]) for name in TABLES},
        "flows": flows,
        "redacted": redacted,
        "sha256": {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()},
    }
    files["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    files["README.md"] = _card(manifest)
    if dataset:
        metadata = {"title": title, "id": dataset, "licenses": [{"name": "other"}]}
        files["dataset-metadata.json"] = json.dumps(metadata, indent=2) + "\n"
    for name, text in files.items():
        (folder / name).write_text(text)
    return manifest


def _card(manifest: dict[str, Any]) -> str:
    rows = manifest["rows"]
    return "\n".join(
        [
            "# multi-review: reviewers of pull requests",
            "",
            "Several agents review one pull request on their own, and one more merges their",
            "findings. This dataset keeps each review, the commits that it read, and what people",
            "decided on its findings. m3-factory's pack multi-review writes it, with its flow",
            "`review_dataset_backup`.",
            "",
            f"Exported at {manifest['exported_at']}, from {manifest['runs']} runs. The columns",
            f"are at version {manifest['schema']}.",
            "",
            "| file | one line per | lines |",
            "|---|---|---|",
            f"| `runs.jsonl` | run of the pack's flows, as neorc holds it | {manifest['runs']} |",
            f"| `reviews.jsonl` | review, with its commits | {rows['reviews']} |",
            f"| `reviewers.jsonl` | reviewer of a review | {rows['reviewers']} |",
            f"| `findings.jsonl` | finding of a reviewer | {rows['findings']} |",
            f"| `groups.jsonl` | merged finding | {rows['groups']} |",
            f"| `work.jsonl` | round of the agent's work | {rows['work']} |",
            f"| `decisions.jsonl` | finding that a person triaged | {rows['decisions']} |",
            "",
            "- A review is named by the id of its run, and a merged finding by that id and its",
            "  key, such as `G1`.",
            "- `found` of `groups.jsonl` counts the reviewers that found a finding. A count is",
            "  an observation, and says nothing final on whether the finding is right.",
            "- A review whose `one_head` is false compares no reviewers: they read two heads.",
            "- The texts are the agents' and the people's own. A text that looks like a secret is",
            f"  replaced: {manifest['redacted']} in this version.",
            "",
        ]
    )


# Kaggle.


async def _kaggle(*arguments: str) -> tuple[int, str]:
    """Run Kaggle's command, and return its exit status and what it printed."""
    command = os.environ.get(KAGGLE) or "kaggle"
    try:
        process = await asyncio.create_subprocess_exec(
            command,
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as error:
        raise RuntimeError(
            f"the worker's image holds no command {command} of Kaggle's: {error.strerror}"
        ) from None
    try:
        said, _ = await asyncio.wait_for(process.communicate(), KAGGLE_SECONDS)
    except TimeoutError:
        process.kill()
        raise RuntimeError(f"{command} {' '.join(arguments[:2])} did not end in time") from None
    return process.returncode or 0, said.decode(errors="replace").strip()


async def upload(folder: Path, dataset: str, notes: str) -> dict[str, Any]:
    """Upload the folder as a new version of the dataset. Kaggle gets the dataset itself the
    first time, as a private one: making it public is a person's step, on Kaggle."""
    status, _ = await _kaggle("datasets", "status", dataset)
    if status == 0:
        did = "version"
        asked = ["datasets", "version", "-p", str(folder), "-m", notes, "-q", "-t"]
    else:
        did = "create"
        asked = ["datasets", "create", "-p", str(folder), "-q", "-t"]
    status, said = await _kaggle(*asked)
    if status != 0 or CREATED not in said:
        raise RuntimeError(f"kaggle datasets {did} of {dataset} failed: {said[-1500:]}")
    return {"dataset": dataset, "did": did, "said": said[-500:]}


# review_dataset_backup


async def backup(notes: str = "") -> dict[str, Any]:
    """The one task of review_dataset_backup: the dataset, written and uploaded.

    ``notes`` are the version's notes on Kaggle, the date by default. The result holds the
    manifest, and what Kaggle's command did.
    """
    dataset = os.environ.get(DATASET, "").strip()
    if dataset and not _DATASET.match(dataset):
        raise ValueError(f"{DATASET}: expected owner/slug, not {dataset!r}")
    title = os.environ.get(TITLE, "").strip() or DEFAULT_TITLE
    if not 6 <= len(title) <= 50:
        raise ValueError(f"{TITLE}: Kaggle takes a title of 6 to 50 characters")
    runs = await read_runs()
    kept_in = os.environ.get(FOLDER, "").strip()
    with tempfile.TemporaryDirectory(prefix="multi-review-dataset-") as temporary:
        folder = Path(kept_in or temporary)
        manifest = write(folder, runs, dataset, title)
        said = notes.strip() or f"Backup of {manifest['exported_at'][:10]}"
        uploaded = await upload(folder, dataset, said) if dataset else None
    return {
        "manifest": {key: value for key, value in manifest.items() if key != "sha256"},
        "folder": kept_in or None,
        "kaggle": uploaded,
    }
