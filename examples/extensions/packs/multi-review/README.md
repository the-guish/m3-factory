# multi-review

Several agents review one pull request in parallel. Then one more agent merges their findings
into one list, and grades each merged finding by the reviewers' majority vote.

The pack has three flows. Two are ways to use the same review, and `code_with_ci` is an agent's
change that fixes itself until CI passes:

| flow | what |
|---|---|
| `multi_review` | the review itself. It has no screen: other flows call it as a sub-flow |
| `code_with_ci` | an agent does a task on a new branch, opens a draft pull request, and fixes it in a neorc loop until its CI passes: [below](#the-flow-code_with_ci) |
| `review_with_report` | `multi_review` as a sub-flow, then a task for a person to acknowledge the report, on neorc's external queue `review-ack`. The screen "Review with report" starts it |

## The form

The screen "Review with report" takes:

| field | what |
|---|---|
| pull request | its link, such as `https://github.com/owner/name/pull/7` |
| reviewers | rows of model and effort, which the person edits, deletes or adds to |
| instructions | optional text for every reviewer, empty by default |

The rows start as:

| model | effort |
|---|---|
| haiku | medium |
| sonnet | medium |
| opus | medium |

- A row's model is one of `haiku`, `sonnet`, `opus` and `fable`: Claude Haiku 5.5, Sonnet 5.5,
  Opus 5.5 and Fable 5.2.
- A row's effort is one of `low`, `medium`, `high`, `xhigh` and `max`.
- The run needs one row at least. The same model may appear twice, at the same effort or not.
- Reviewers are named by their row: `reviewer-1` is the first row, `reviewer-2` the second.

## The flow, `multi_review`

```
plan ──► review (fan-out, one per row) ──► collect ──► consolidate ──► report
```

1. **plan**: checks the rows, and turns them into one brief per reviewer: its key, model,
   effort, and the instructions.
2. **review**: a fan-out over the briefs. Each branch is one reviewer, on the code worker, with
   its own model and effort. It answers a list of findings.
3. **collect**: waits for every branch, and puts the reviews in one brief for the consolidation.
4. **consolidate**: one agent, in one task, merges the findings and grades them. It also runs on
   the code worker.
5. **report**: the merged findings in Markdown, beside the structured output: the run's output.

`plan`, `collect` and `report` are executables of the pack's worker, `multi-review-functions`.
`review` and `consolidate` run m3-factory's `m3_tasks:review_task` on the code worker's queue,
`m3-code`, with the pack's runners `multi-review` and `multi-review-consolidate`.

### A reviewer

Each reviewer reads the pull request's diff, and the code the diff touches. It changes no file
and runs nothing of the pull request's: no tests. The instructions, when given, go after the
pack's own question. It answers:

```json
{
  "summary": "...",
  "findings": [
    {"finding": 1, "severity": "high", "title": "...", "file": "src/auth.py", "line": 42,
     "detail": "what is wrong, and why it matters", "fix": "..."}
  ]
}
```

- `finding` numbers the reviewer's findings from 1, in order. The runner numbers them: the
  agent answers the list alone.
- `severity` is one of `blocker`, `high`, `medium` and `low`.
- A reviewer may find nothing: `findings` is then empty.

### The consolidation

The consolidation agent gets the pull request and every reviewer's findings. In one task, it:

1. **Groups** the findings that describe the same problem into one merged finding, `G1`, `G2`,
   and on. Each reviewer's finding lands in exactly one group. A group may have no finding of
   some reviewers, since a reviewer may miss a problem.
2. **Grades** each group by majority vote: the severity that most of its linked findings gave.
   A tie goes to the more severe.
3. **Links** each group to its reviewers' findings, with the severity each gave.

It answers, for example:

```json
{
  "findings": [
    {
      "key": "G1",
      "title": "Session token compared in variable time",
      "description": "...",
      "severity": "blocker",
      "links": {
        "reviewer-1": {"finding": 2, "severity": "blocker"},
        "reviewer-2": {"finding": 2, "severity": "high"},
        "reviewer-3": {"finding": 1, "severity": "blocker"}
      }
    },
    {
      "key": "G2",
      "title": "...",
      "description": "...",
      "severity": "medium",
      "links": {
        "reviewer-1": {"finding": 1, "severity": "medium"}
      }
    }
  ]
}
```

- `links` holds one finding per reviewer at most. A reviewer whose two findings describe the
  same problem still lands each in one group: the agent keeps them in two groups.
- The runner checks the answer before it accepts it. Every reviewer's finding is in exactly one
  group, each link names a real finding with the severity its reviewer gave, and each group's
  severity is the majority of its links. A wrong answer gets one more question, with what is
  wrong in it. A second wrong answer fails the task, with the reason.
- The consolidation runs on Opus 5.5, at medium effort.

## The flow, `review_with_report`

```
review (the sub-flow multi_review) ──► acknowledge (review-ack, external)
```

1. **review**: `multi_review`, with the run's inputs. Its output is the report below.
2. **acknowledge**: a task on `review-ack`, an external queue: no worker takes it. A
   person opens it from the console's My Queue, on the pack's screen "Acknowledge a review",
   `ui/ack.ts`, which the task's fixed param `m3_screen: x/multi-review/ack` names. The screen
   shows the pull request and the merged findings. Its button,
   Acknowledge, completes the task with
   `{"status": "acknowledged", "completed_by": {"name": ..., "email": ...}}`.

Until then the task is pending and the run stays active. So the queue's pending tasks are the
reports that nobody has acknowledged yet. The run's output is the report.

- The screen shows each merged finding with its key, grade and title. It also shows how many
  reviewers found it, such as `2/3`, and the range of their severities, such as `low-high`.
  Reviewers who agree show one severity, such as `medium`.
- A merged finding opens to its reviewers' own findings. Each one's line shows the reviewer's
  key, model, effort and severity. The line opens to the finding's title, place, detail and fix.
- `examples/extensions` sets `M3_FACTORY_CONSOLE_MY_QUEUES` to `review-ack`, and gives the
  console's caller at neorc `neorc/queues/review-ack:respond`: the console completes the task
  for the person signed in.
- The task has no neorc form: neorc takes any result. Opened in neorc's own UI, the task offers
  a text field for its result.
- `completed_by` is the person signed in to the console, as the screen reads it: neorc does not
  record who completed a task. **Pending:** the browser sets it, and nothing checks it, so a
  call to the console's API can name anyone. To validate it, the console's server should set it,
  or check it against the person signed in.
- The wait has no deadline.

## The flow, `code_with_ci`

```
implement ──► pull_request ──► fix_prompt ──► rounds (loop, at most 5): check ──► state, passed ──► route
                                                                                          └─ failed: fix
                                                                    ──► report
```

Its inputs are flat, as `m3_code_task`'s: `repository`, `base_branch`, `branch` (a new branch
under `m3/`), `prompt` (the task), `harness`, `model_provider` and `model` (the agent),
`reasoning_effort`, `deadline` and `runner` (`""` for the worker's default).

1. **implement**: m3-factory's code task (`m3_tasks:code_task`). The agent does the task on
   `branch`, and the worker pushes it and opens the draft pull request.
2. **pull_request**: the draft's link, from the code task's result. A task with no draft fails
   the run.
3. **fix_prompt**: the prompt of every fix, from the task and the draft's link.
4. **rounds**: a neorc loop, 5 rounds at most, that ends when `passed` is true.
   - **check**: `m3_tasks:review_task` on the pack's runner `code-ci-check` (`runners/code_ci.py`).
     An agent, with the code task's harness, model and effort, polls the draft head's check runs
     through the GitHub API until they end, 25 minutes at most. It answers `passed`, `failed`
     with each failing check, `no_checks` or `timeout`.
   - **state** and **passed**: executables of the pack's worker that read the last check, for the
     switch and for the loop's exit. `no_checks` and `timeout` fail the task, and so the run:
     a fix could not mend them.
   - **route**: a switch on `state`. `passed` runs nothing. `failed` runs the fix: a code task
     whose `base_branch` and `branch` are both the draft's branch, so the agent commits on it, the
     worker pushes over it, and GitHub's existing draft stays the one pull request. The fix agent
     reads the failing checks itself: in a loop, a task reads another task of the loop as the
     list of the rounds, which a prompt is not.
5. **report**: the pull request, the checks of each round and the number of fixes, with a report
   in Markdown: the run's output.

The run fails when the 5 rounds end with CI red, when CI gives no verdict, and when a task
fails. The check's agent is the code worker's: `CODE_CI_AGENT` names one, `fabric-openshell` by
default, or `stand-in-agent`, which answers that CI passed. **Not verified against a live
gateway:** that the sandbox's access reaches GitHub's check runs. The tests answer for the agents.
The flow needs a code worker with the real agent: the `receipt` runner opens no draft.

## The run's output

`report` returns `multi_review`'s output, which is also `review_with_report`'s:

```json
{
  "pull_request": "https://github.com/owner/name/pull/7",
  "reviewers": {
    "reviewer-1": {"model": "haiku", "effort": "medium", "findings": 3},
    "reviewer-2": {"model": "sonnet", "effort": "medium", "findings": 2},
    "reviewer-3": {"model": "opus", "effort": "medium", "findings": 4}
  },
  "consolidated_by": {"model": "opus", "effort": "medium"},
  "findings": [{"key": "G1", "...": "..."}],
  "reviews": {"reviewer-1": {"summary": "...", "findings": ["..."]}},
  "report": "## Multi review of ...\n..."
}
```

`findings` is the consolidation's answer, most severe first, and `reviews` keeps each reviewer's
own findings, so a link can be followed to its finding. `report` is the same in Markdown: each
group, with a table of its links and where each finding is.

The screen starts a run of `review_with_report`, and sends the person to the console's My Queue,
where the report comes once the reviewers end. The run's output is read in neorc's UI. The console offers a screen no way to read a run yet.

## The pack's files

| part | what |
|---|---|
| `flows/multi_review.yaml` | the review, called as a sub-flow |
| `flows/code_with_ci.yaml` | the code task, then the CI loop |
| `flows/review_with_report.yaml` | the review, then a person's acknowledgement |
| `flows/queues.toml` | the worker queue `multi-review-functions`, and the external queue `review-ack` |
| `runners/` | `multi-review`, `multi-review-consolidate` and `code-ci-check`, which `runners.toml` lists |
| `workers/multi-review-functions/` | the worker of `plan`, `collect` and `report`, `FROM m3-worker-basic` |
| `ui/` | the screen "Review with report", which starts `review_with_report`; and "Acknowledge a review", off the menu, which completes the task `acknowledge` |

## Why it is built this way

- **The briefs.** A flow's inputs are strings, numbers, booleans and datetimes: no lists. A
  fan-out needs a list, so `plan` makes it from the rows, which the form sends as JSON in one
  string.
- **The reviewer's settings travel in `prompt`.** `review_task` takes fixed params, and a
  reference can't reach into the fan-out's item (`neorc.item.model` is no reference). Each brief
  is one string of JSON, handed to the runner as `prompt`. The runner reads its model, effort and
  instructions from it.
- **Parallel takes the code worker's concurrency.** The code worker runs up to
  `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks at once, 3 in `examples/extensions`. With 1, the
  branches queue and run one after another. Each task at once has a workspace of its own in the
  worker's sandbox.
- **One failing reviewer fails the run.** A branch that fails fails the fan-out, and the run
  ends without a consolidation.
- **The agents** are the code worker's, as in sec-triage: `MULTI_REVIEW_AGENT` names one,
  `fabric-openshell` by default, or `stand-in-agent`, which answers without a gateway.

## Run it

`examples/extensions` builds and runs every pack in `packs/`. With the real agent, see
`examples/extensions/README.md`. Then open the screen "Review with report" in the console, and
acknowledge the report from the console's My Queue, which opens it on the screen ack.
