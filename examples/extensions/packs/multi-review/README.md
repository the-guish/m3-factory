# multi-review

Several agents review one pull request in parallel. Then one more agent merges their findings
into one list, and grades each merged finding by the reviewers' majority vote.

The pack has two flows, two ways to use the same review, a flow that fixes a pull request's
CI, a flow that takes a task through all of it, and a flow that keeps every review as a
dataset:

| flow | what |
|---|---|
| `multi_review` | the review itself. It has no screen: other flows call it as a sub-flow |
| `review_with_report` | `multi_review` as a sub-flow, then a task for a person to acknowledge the report, on neorc's external queue `review-ack`. The screen "Review with report" starts it |
| `ci_fix` | waits for CI on a pull request, has a code agent fix what fails, and loops until CI passes. Each round is a run of the sub-flow `ci_fix_round`. neorc's UI starts it |
| `full_cycle_code_review` | takes a task from its description to a pull request that a person calls ready: a code agent implements it, `ci_fix` and two multi reviews run in nested loops with the fixes of what every reviewer found, and a person triages the rest on neorc's external queue `review-triage`. neorc's UI starts it |
| `review_dataset_backup` | writes every review of the pack as a dataset, and uploads it to Kaggle as a new version. A cron outside neorc starts it, once a week |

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

`plan`, `collect` and `report` are Python functions of the pack's `functions/`
(`multi_review_functions.py`), which the functions worker runs on the queue `m3-functions`.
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
- A reviewer's result also names what it read and what it cost. `commits` holds the pull
  request's head, its base branch, that branch's commit and their merge base, as the code
  worker checked them out. `usage` holds the tokens and the cost, as Fabric counts them.
- A reviewer's result names who answered. `agent` holds the harness, the provider, the model's
  own id and the effort. `question` is the SHA-256 of the question that the agent read: two
  reviewers with one `question` read the same text.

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
- Its result counts the questions it took: `usages` holds one usage per question, two when the
  first answer was wrong. `agent` and `commits` are a reviewer's.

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

## The flow, `ci_fix`

`ci_fix` takes a pull request's CI to green. It waits for CI on the pull request's head. When CI
fails, a code agent fixes the failures on the pull request's own branch, and the flow waits for
CI on the fix. It loops until CI passes.

| input | what |
|---|---|
| `pull_request` | its link, such as `https://github.com/owner/name/pull/7` |
| `agent` | `claude`, Claude Code on Opus 5.5; or `codex`, Codex on GPT-6.2 Sol, through OpenRouter |
| `effort` | `low`, `medium`, `high`, `xhigh` or `max` for `claude`; `low`, `medium` or `high` for `codex` |

The run has no deadline. A round waits as long as CI runs, and each fix's agent works for
`MULTI_REVIEW_CI_FIX_MINUTES`, 60 by default.

```
ci_fix:        round (the sub-flow ci_fix_round, in a loop) ──► ci_report
ci_fix_round:  ci_plan ──► ci ──► ci_verdict ──► fix (switch) ──► ci_round
                                                  failed: fix_brief ──► fix_deadline ──► fix_ci ──► fix_pushed ──► fix_checked
                                                  passed: nothing
```

1. **ci_plan**: checks the inputs.
2. **ci**: waits until every check of the pull request's head has ended: its check runs and
   its commit statuses. It reads them every 30 seconds, and starts again on a new head. It
   answers `passed` or `failed`, with each failed check's summary, annotations and the end of its
   failed step's log: GitHub's log of the job up to the step's error line.
3. **ci_verdict**: `passed` or `failed`, the case of the switch.
4. **fix**, on `failed`:
   - **fix_brief** puts the failures in a brief, one string of JSON.
   - **fix_deadline** gives the fix its time limit, `MULTI_REVIEW_CI_FIX_MINUTES` from then. The
     code worker ends each code task at a deadline, so the fix alone has one.
   - **fix_ci** runs the pack's runner `multi-review-ci-fix` on the code worker. The runner
     turns the brief into a code task whose base and branch are both the pull request's branch.
     The agent commits the fix there, and the code worker pushes the branch.
   - **fix_pushed** waits until the pull request's head holds the fix, 5 minutes at most.
   - **fix_checked** waits for CI on the fix, as `ci` does.
5. **ci_round**: the round, the sub-flow's output. Its state is CI's on the fix, when there is
   one.

The loop ends once a round's CI passes. **ci_report** writes the rounds in Markdown, the run's
output.

- **The checks of DCO sign-offs and of signatures are skipped.** The agent's commits carry
  neither, so those checks fail on every fix. A check is skipped by its name: `DCO`, a
  sign-off, a signature, signed or verified commits (`SKIPPED` in
  `functions/multi_review_ci.py`). The checks of
  `.github/workflows/commits.yml`, `DCO sign-off and no AI` and `verified signatures`, are two.
- **A pull request on a branch under `m3/`, in its own repository.** The code worker pushes a
  task's branch alone, and a task's branch is under `m3/`: m3-factory never pushes over a
  person's branch. So `ci_fix` takes the pull requests of m3-factory's code tasks. A pull
  request from a fork, or on another branch, fails the run at its first round.
- **The code worker pushes by force**, as for any code task. A commit that a person pushes to the
  branch while the agent works is lost.
- **Five fixes at most.** CI that still fails after the fifth fails the run, with the checks
  that fail. Each fix gets its CI: no fix is left unchecked.
- **A fix with no commit fails the run.** The agent found nothing to change, so another round
  would find the same failures.
- **A head with no check fails the round** after 10 minutes, as a CI that never started. The
  skipped checks count for nothing there.
- **A check that never ends holds the run.** The run has no deadline, so neorc's UI cancels
  such a run.
- **A round of a head whose CI has ended reads it at once.** So the next round of a failed fix
  starts with the fix's CI.
- **The token** is the functions worker's, which every pack's functions share:
  `M3_GITHUB_TOKEN_FILE`, read by `m3_worker_basic.github` (docs/architecture/extensions.md,
  "The functions worker"). `ci_fix` reads the pull request, its checks, its statuses and its
  jobs' logs: a fine-grained token takes `pull_requests: read`, `checks: read`,
  `statuses: read` and `actions: read`. The code worker pushes with its own credentials, as for
  any code task. `agent.yaml` hands `.env`'s `GITHUB_TOKEN` to the worker, as a file.
- **The functions worker runs 50 tasks at once**: a round waits as long as CI runs, and holds
  one place of the worker meanwhile. Every pack's functions share those places, and see the
  token too: the worker runs them in one process.
- **GitHub's rate limit.** A round reads 3 times every 30 seconds, some 360 requests an hour,
  so a token of 5,000 an hour serves about 13 rounds that wait at once.
  `MULTI_REVIEW_CI_POLL_SECONDS` spaces the reads.
- `MULTI_REVIEW_AGENT` names the agent of the fixes too. The stand-in agent answers no code
  task, so a fix takes the real agent: `agent.yaml`, with the harness of the chosen agent in the
  worker's settings.

| variable of the functions worker | default | what |
|---|---|---|
| `M3_GITHUB_TOKEN_FILE`, or `M3_GITHUB_TOKEN` | none | the worker's GitHub token, every pack's |
| `M3_GITHUB_API_URL` | `https://api.github.com` | GitHub's API, every pack's |
| `MULTI_REVIEW_CI_POLL_SECONDS` | `30` | the time between two reads of the checks |
| `MULTI_REVIEW_CI_QUIET_SECONDS` | `600` | how long a head may show no check before its round fails |
| `MULTI_REVIEW_CI_FIX_MINUTES` | `60` | how long a fix's agent works |

The fix's agent reads the code task's own instructions, then the failures:

> CI fails on the pull request ...: its title. Its branch, `m3/...`, is checked out at its head.
> Fix the code so that the failed checks below pass. ... Do not skip, disable or delete a test,
> and do not weaken the CI's workflows, to make a check pass. ... Commit the fix on the branch.
> The worker pushes it to the pull request.

`ci_fix`'s output:

```json
{
  "pull_request": "https://github.com/owner/name/pull/7",
  "state": "passed",
  "head": "<the commit where CI passed>",
  "rounds": [
    {
      "state": "passed",
      "head": "...",
      "ci": {"head": "...", "state": "failed", "checks": ["..."], "skipped": ["DCO"]},
      "fix": {"before": "...", "after": "...", "fixed": ["tests"], "summary": "...",
              "usage": {}, "ci": {"head": "...", "state": "passed", "checks": ["..."]}},
      "failed": []
    }
  ],
  "report": "## CI fix of ...\n..."
}
```

`fix` is `null` in a round whose CI passed without one.

Start a run in neorc's UI, on the flow's page, as `ada` in `examples/extensions`. The console
has no screen for it yet.

## The flow, `full_cycle_code_review`

`full_cycle_code_review` takes a task from its description to a pull request that a person calls
ready. [docs/full_cycle_code_review.md](docs/full_cycle_code_review.md) draws the flow and its
sub-flows, and holds its rules.

| input | what |
|---|---|
| `task` | the task's description, as the agent reads it |
| `branch` | the person's branch, such as `feature/health-check`. The flow creates it from `main` when GitHub has none |
| `repository` | the repository on GitHub, as `owner/name` |

```
full_cycle_code_review:        prepare ──► round (full_cycle_code_review_round, in a loop of 20) ──► report
full_cycle_code_review_round:  ledger ──► deep_round (deep_review_round, in a loop of 3) ──► triage (review-triage, external) ──► record
deep_review_round:             quick_round (quick_review_round, in a loop of 5) ──► deep review (switch: multi_review)
quick_review_round:            the agent's work (switch) ──► ci (ci_fix) ──► review (multi_review)
```

1. **prepare** creates the person's branch from `main` when GitHub has none. The agent's branch
   is `m3/<branch>`, such as `m3/feature/health-check`.
2. **The agent's work** is the first step of every quick round. The first one implements the
   task: a code task on the agent's branch, which starts from the person's branch. The code
   worker opens its draft pull request into the person's branch. A later one fixes what the
   round before left: the findings that all three reviewers of a review found, or the findings
   that a person marked Fix.
3. **The quick loop**, 5 rounds at most: the agent's work, `ci_fix`, then a multi review with 2
   Sonnet and 1 Opus at `high`. A review with a 3/3 finding sends the loop around, and the next
   round starts with their fix.
4. **The deep loop**, 3 rounds at most: the quick loop, then a multi review with 2 Opus and 1
   Fable at `xhigh`. Its fix of the 3/3 findings starts the next round, and goes through the
   quick loop before the deep review runs again.
5. **The triage**, 20 rounds at most: a person decides Fix, Ignore or Defer on each finding
   that is left, with a note, then presses Ready or Rework. Rework starts the next round: the
   agent fixes the findings marked Fix, and the reviews run again.

- **A fix reads the 3/3 findings alone.** The findings that one or two reviewers found go to
  the person.
- **A review follows every piece of the agent's work.** A person triages what the last review
  read: no agent runs in between.
- **A loop at its last round goes to the person**, with the 3/3 findings of its last review,
  where neorc would fail the run.
- **Ignore and Defer hold in the next rounds.** The flow keeps them in one comment of the pull
  request, its ledger, and tells them to every reviewer.
- **After Ready, the person squashes** the pull request into their branch, and opens a pull
  request from it to `main`. An agent's commits carry no sign-off and no verified signature.
  The flow merges nothing.
- **The triage** is a task with a neorc form, `flows/triage.form.json`. The console's My Queue
  lists it, and opens it in neorc's UI. `examples/extensions` adds `review-triage` to
  `M3_FACTORY_CONSOLE_MY_QUEUES`, and gives the console's caller
  `neorc/queues/review-triage:respond`.
- **The agent** is Claude Code on Opus 5.5 at `high`. Its work is one code task, on the code
  worker's default runner, and the fix of `ci_fix` runs on the agent of `MULTI_REVIEW_AGENT`.
  The stand-in agent answers no code task, so the flow takes the real agent, as `ci_fix` does.
- **The token** is the functions worker's, as for `ci_fix`. The flow also creates the person's
  branch and writes the ledger: a fine-grained token takes `contents: write` and
  `pull_requests: write` too.

| variable of the functions worker | default | what |
|---|---|---|
| `MULTI_REVIEW_TASK_MINUTES` | `120` | how long the agent implements, and reworks |
| `MULTI_REVIEW_REVIEW_MINUTES` | `60` | one multi review: its reviewers and its consolidation |
| `MULTI_REVIEW_FIX_MINUTES` | `60` | how long the agent fixes a review's findings |

Start a run in neorc's UI, on the flow's page, as `ada` in `examples/extensions`. The console
has no screen for it yet.

## The flow, `review_dataset_backup`

`review_dataset_backup` keeps the pack's reviews as a dataset, to study how well each reviewer
does.

```
backup
```

1. **backup**, a function of `functions/multi_review_dataset.py`, reads every run of the pack's
   flows from neorc's manager. It writes them as a folder of tables, and uploads the folder to
   Kaggle as a new version of one dataset.

| input | what |
|---|---|
| `notes` | the notes of the version on Kaggle; empty for the date of the backup |

The folder holds one file of JSON Lines per table:

| file | one line per |
|---|---|
| `runs.jsonl` | run of the pack's flows, as neorc holds it |
| `reviews.jsonl` | review, with its tier and commits |
| `reviewers.jsonl` | reviewer of a review, with its agent, question and usage |
| `findings.jsonl` | finding of a reviewer, with the group that holds it |
| `groups.jsonl` | merged finding, with the reviewers and models that found it |
| `work.jsonl` | round of the agent's work: what it fixed, and the review after |
| `decisions.jsonl` | finding that a person triaged |

`manifest.json` counts the lines and holds each file's SHA-256. `README.md` is the dataset's
card, and `dataset-metadata.json` is Kaggle's.

- **A line names its review by the id of the review's run.** A merged finding is named by that
  id and its key, such as `G1`.
- **`found` counts the reviewers that found a merged finding.** The count is an observation.
  The dataset holds no verdict on whether a finding is right.
- **`runs.jsonl` is the backup.** The other tables are views of it, for the runs that
  succeeded.

- **neorc starts no run on a schedule.** A cron outside it starts a run once a week, with the
  secret of a caller that may start runs:

      7 3 * * 1  curl -fsS -X POST "$NEORC/neorc/flows/review_dataset_backup/runs" \
                     -H "Authorization: Bearer $SECRET" -H 'Content-Type: application/json' \
                     -d '{"inputs": {"notes": ""}}'

- **Each version is the whole dataset.** The tables are made again from the runs, every time.
  So neorc's database stays the source, and Kaggle holds a copy of each week.
- **The dataset is private.** The task creates it the first time, with Kaggle's default. A
  person makes a dataset public, on Kaggle.
- **A text that looks like a secret is replaced**, and the manifest counts them. The list of
  shapes is a net: a secret of another shape passes.
- **The person who started a run stays out** of the dataset.
- **The functions worker reads the runs.** Its role holds `neorc/runs:read` in
  `examples/extensions/neorc/roles.toml`. Every pack's functions share that caller, and
  Kaggle's token.
- **The functions worker's image holds Kaggle's command.** A deployment adds the package
  `kaggle` to its own image, the `BASE` of `components/worker-basic/extensions/Dockerfile`.
  `examples/extensions` adds none, and sets no dataset.
- **Without `MULTI_REVIEW_DATASET` the task writes the folder alone**, and runs no command of
  Kaggle's.
- **A refused upload fails the run.** Kaggle's command ends with 0 after some errors, so the
  task reads what the command printed.

| variable of the functions worker | default | what |
|---|---|---|
| `MULTI_REVIEW_DATASET` | none | the dataset on Kaggle, as `owner/slug` |
| `MULTI_REVIEW_DATASET_TITLE` | `multi-review: reviewers of pull requests` | the dataset's title, 6 to 50 characters |
| `MULTI_REVIEW_DATASET_DIR` | a temporary folder | where the folder is written, and kept |
| `MULTI_REVIEW_KAGGLE` | `kaggle` | Kaggle's command |
| `KAGGLE_API_TOKEN` | none | Kaggle's token, which its command reads |
| `NEORC_MANAGER_ADDRESS`, `NEORC_API_TOKEN` | the worker's own | neorc's manager and the worker's secret |

The run's output holds the manifest: the runs, the lines of each table, and how many texts were
replaced. `kaggle` says what the command did, `create` or `version`.

## The run's output

`report` returns `multi_review`'s output, which is also `review_with_report`'s:

```json
{
  "id": "<the run of multi_review>",
  "pull_request": "https://github.com/owner/name/pull/7",
  "commits": {"head": "<commit>", "base_branch": "main", "base": "<commit>",
              "merge_base": "<commit>"},
  "reviewers": {
    "reviewer-1": {"model": "haiku", "effort": "medium", "findings": 3},
    "reviewer-2": {"model": "sonnet", "effort": "medium", "findings": 2},
    "reviewer-3": {"model": "opus", "effort": "medium", "findings": 4}
  },
  "consolidated_by": {"model": "opus", "effort": "medium"},
  "consolidation": {"agent": {"...": "..."}, "questions": 1, "commits": {"...": "..."},
                    "usages": [{"...": "..."}]},
  "findings": [{"key": "G1", "...": "..."}],
  "reviews": {"reviewer-1": {"summary": "...", "findings": ["..."],
                             "agent": {"harness": "nvidia.fabric.claude",
                                       "provider": "anthropic", "model": "<the model's id>",
                                       "effort": "medium"},
                             "question": "<SHA-256>",
                             "commits": {"...": "..."}, "usage": {"...": "..."}}},
  "report": "## Multi review of ...\n..."
}
```

`findings` is the consolidation's answer, most severe first, and `reviews` keeps each reviewer's
own findings, so a link can be followed to its finding. `report` is the same in Markdown: each
group, with a table of its links and where each finding is.

- **A pull request moves, so a review names its commits.** `id` is the run's own, and a
  finding's key, such as `G1`, is its own in that run. `commits` is the code that the reviewers
  read: the pull request's `head`, its `base_branch`, that branch's commit as `base`, and
  `merge_base`, where the head left the base branch.
- **Each reviewer checks the pull request out on its own.** A push between two checkouts gives
  two reviewers two heads, and a finding that 2 of 3 found says little then. `commits` is
  `null` for such a review, and the report says which reviewer read which head. Each
  reviewer's own commits stay under `reviews`.
- `commits` is `null` too when the agent names none, as the stand-in agent does.
- `reviews` keeps each reviewer's `usage`, and `consolidation` the consolidation's: the tokens
  and the cost of each agent, where Fabric counts them.
- **A model's short name moves to another model one day.** `reviewers` holds the row's name,
  such as `opus`. `reviews` holds each reviewer's `agent`, with the model's own id.

The screen starts a run of `review_with_report`, and sends the person to the console's My Queue,
where the report comes once the reviewers end. The run's output is read in neorc's UI. The console offers a screen no way to read a run yet.

## The pack's files

| part | what |
|---|---|
| `flows/multi_review.yaml` | the review, called as a sub-flow |
| `flows/review_with_report.yaml` | the review, then a person's acknowledgement |
| `flows/ci_fix.yaml`, `flows/ci_fix_round.yaml` | CI fixed until it passes, and one round of it |
| `flows/full_cycle_code_review.yaml`, `full_cycle_code_review_round.yaml`, `deep_review_round.yaml`, `quick_review_round.yaml` | a task to a ready pull request, and the rounds of its three loops |
| `flows/review_dataset_backup.yaml` | the dataset of the reviews, written and uploaded to Kaggle |
| `flows/triage.form.json` | the form of the task `triage`: a card per finding, then Ready or Rework |
| `flows/queues.toml` | the worker queue `m3-functions`, of every pack's functions, and the external queues `review-ack` and `review-triage` |
| `runners/` | `multi-review`, `multi-review-consolidate` and `multi-review-ci-fix`, which `runners.toml` lists |
| `functions/` | `multi_review_functions.py`, with `plan`, `collect` and `report`; `multi_review_ci.py`, with `ci_fix`'s CI reads; `multi_review_full_cycle.py`, with the tasks of `full_cycle_code_review`; and `multi_review_dataset.py`, with `backup`. The functions worker runs them |
| `ui/` | the screen "Review with report", which starts `review_with_report`; and "Acknowledge a review", off the menu, which completes the task `acknowledge` |
| `docs/` | `full_cycle_code_review.md`: the flow's diagrams, rules and decisions |

## Why it is built this way

- **A round is a sub-flow.** Inside a loop, a step reads another step of the loop as a list of
  the rounds so far, and a handler of the code worker takes a string. Inside the sub-flow, each
  step reads this round's value alone.
- **A round fixes, then checks.** A sub-flow takes no `neorc.loop_count`, so a round does not
  know whether it is the last. A round that waits for CI on its own fix leaves no fix unchecked,
  and the loop's exit condition, which knows the count, ends the run after the fifth.
- **The pack's tasks are Python functions**: `ci_fix`'s CI reads share a client of GitHub's
  API, and wait with `asyncio`. They take `httpx` from neorc's worker.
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
