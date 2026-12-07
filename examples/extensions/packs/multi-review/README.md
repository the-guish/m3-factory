# multi-review

Several agents review one pull request in parallel. Then one more agent merges their findings
into one list, and grades each merged finding by the reviewers' majority vote.

The pack has two flows, two ways to use the same review, a flow that fixes a pull request's
CI, and a flow that takes a task through all of it:

| flow | what |
|---|---|
| `multi_review` | the review itself. It has no screen: other flows call it as a sub-flow |
| `review_with_report` | `multi_review` as a sub-flow, then a task for a person to acknowledge the report, on neorc's external queue `review-ack`. The screen "Review with report" starts it |
| `ci_fix` | waits for CI on a pull request, has a code agent fix what fails, and loops until CI passes. Each round is a run of the sub-flow `ci_fix_round`. neorc's UI starts it |
| `full_cycle_code_review` | takes a task from its description to a pull request that a person calls ready: a code agent implements it, `ci_fix` and two multi reviews run in nested loops, each review checked by a verifier, with the fixes of what every reviewer found or the verifier confirmed, and a person triages the rest on neorc's external queue `review-triage`. The screen "Full cycle code review" starts it |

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
   effort, agent, and the instructions.
2. **review**: a fan-out over the briefs. Each branch is one reviewer, on the code worker, with
   its own model and effort. It answers a list of findings.
3. **collect**: waits for every branch, and puts the reviews and the consolidator in one brief for
   the consolidation.
4. **consolidate**: one agent, in one task, merges the findings and grades them. It also runs on
   the code worker.
5. **report**: the merged findings in Markdown, beside the structured output: the run's output.

`plan`, `collect` and `report` are Python functions of the pack's `functions/`
(`multi_review_functions.py`), which the functions worker runs on the queue `m3-functions`.
`review` and `consolidate` run m3-factory's `m3_tasks:review_task` on the code worker's queue,
`m3-code`, with the pack's runners `multi-review` and `multi-review-consolidate`.

`multi_review` takes the rows of the form as `reviewers`, and its consolidator as
`consolidator`: one row of the same JSON, empty for Opus 5.5 at medium. A row may also name its
harness, with a model and an effort of that harness:

```json
{"harness": "nvidia.fabric.codex", "model_provider": "openrouter", "model": "openai/gpt-6.2-sol", "effort": "high"}
```

| harness | models | efforts |
|---|---|---|
| `nvidia.fabric.claude`, Claude Code | `anthropic`: `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `claude-fable-5-2` | `low`, `medium`, `high`, `xhigh`, `max` |
| `nvidia.fabric.codex`, Codex | `openrouter`: `openai/gpt-6.2-sol`, `openai/gpt-6.1-terra`; `openai`, on a ChatGPT plan: `gpt-5.6-luna`, `gpt-5.6-terra` | `low`, `medium`, `high` |
| `nvidia.fabric.opencode`, OpenCode | `openrouter`: `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nemotron-3.5-super-vl`, `nvidia/nemotron-3.5-lightning`, `google/gemini-4-neon`, `google/gemini-4-hydrogen`, `mistralai/mistral-large-4-0` | none: the effort is empty, the harness's default |
| `nvidia.fabric.hermes`, Hermes | `openrouter`: `google/gemini-4-neon`, `google/gemini-4-hydrogen`, `google/gemini-4-carbon`, `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nemotron-3.5-super-vl`, `nvidia/nemotron-3.5-lightning` | `low`, `medium`, `high` |

`multi_review_functions.AGENTS` holds the list, and the screens' `ui/agents.ts` the same. A
harness and a provider also need the code worker's settings: `examples/extensions/agent.yaml`
runs Codex, OpenCode and Hermes with an OpenRouter key.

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
- The consolidation runs on the flow's `consolidator`. `review_with_report` names Opus 5.5, at
  medium effort.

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
| `agent` | `claude`, Claude Code on Opus 5.5; or `codex`, Codex on GPT-6.2 Sol, through OpenRouter. Or a row of harness, provider and model, as JSON, as `multi_review`'s rows name them: `full_cycle_code_review` passes its implementer so |
| `effort` | `low`, `medium`, `high`, `xhigh` or `max` for `claude`; `low`, `medium` or `high` for `codex`; for a row, one of its harness's, or empty for the harness's default |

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
| `implementer_harness`, `implementer_provider`, `implementer_model`, `implementer_effort` | the implementer: the agent of every code task of the run, the implementation, the fixes and the reworks. A harness, a model and an effort, as `multi_review`'s rows name them |
| `quick_reviewers`, `quick_consolidator` | the quick review's reviewers and consolidator, as `multi_review`'s `reviewers` and `consolidator` |
| `deep_reviewers`, `deep_consolidator` | the deep review's, the same way |

```
full_cycle_code_review:        prepare ──► round (full_cycle_code_review_round, in a loop of 20) ──► report
full_cycle_code_review_round:  ledger ──► deep_round (deep_review_round, in a loop of 3) ──► triage (review-triage, external) ──► record
deep_review_round:             quick_round (quick_review_round, in a loop of 5) ──► deep review (switch: multi_review ──► verify)
quick_review_round:            the agent's work (switch) ──► ci (ci_fix) ──► review (multi_review) ──► verify
```

1. **prepare** creates the person's branch from `main` when GitHub has none. The agent's branch
   is `m3/<branch>`, such as `m3/feature/health-check`.
2. **The agent's work** is the first step of every quick round. The first one implements the
   task: a code task on the agent's branch, which starts from the person's branch. The code
   worker opens its draft pull request into the person's branch. A later one fixes what the
   round before left: a review's findings to fix, or the findings that a person marked Fix.
3. **The quick loop**, 5 rounds at most: the agent's work, `ci_fix`, then the quick review, a
   multi review with the quick reviewers: 2 Sonnet and 1 Opus at `high` by default. The
   verifier follows it. A review with a finding to fix sends the loop around, and the next
   round starts with their fix.
4. **The deep loop**, 3 rounds at most: the quick loop, then the deep review, a multi review with
   the deep reviewers: 2 Opus and 1 Fable at `xhigh` by default, and its verifier. Its fix
   starts the next round, and goes through the quick loop before the deep review runs again.
5. **The triage**, 20 rounds at most: a person decides Fix, Ignore or Defer on each finding
   that is left, with a note, then presses Ready or Rework. Rework starts the next round: the
   agent fixes the findings marked Fix, and the reviews run again.

- **The verifier checks each review's medium, high and blocker findings**, whatever their
  votes: `confirmed`, `refuted` or `unsure`, with its reason. It is a review task on the
  implementer's model, in a session of its own, with the runner `multi-review-verify`. It
  checks no low finding.
- **A fix reads the findings to fix alone**: the unanimous findings that the verifier did not
  refute, and the findings that it confirmed. The others go to the person, each with the
  verifier's verdict: a refuted one, a unanimous one too, and an unsure or low one that fewer
  reviewers found.
- **A review follows every piece of the agent's work.** A person triages what the last review
  and its verifier read.
- **A loop at its last round goes to the person**, with the findings to fix of its last review,
  where neorc would fail the run.
- **Ignore and Defer hold in the next rounds.** The flow keeps them in one comment of the pull
  request, its ledger, and tells them to every reviewer.
- **After Ready, the person squashes** the pull request into their branch, and opens a pull
  request from it to `main`. An agent's commits carry no sign-off and no verified signature.
  The flow merges nothing.
- **The triage** is a task on `review-triage`. The console's My Queue opens it on the pack's
  screen "Triage a review", `ui/triage.ts`, which the task's fixed param
  `m3_screen: x/multi-review/triage` names. The screen shows the pull request, how the reviews
  ended, and a card per finding. A card's line holds its key, severity, title and how many
  reviewers found it, and opens to its place, its description and a note, as a merged finding
  of "Acknowledge a review" opens. Its three buttons, Fix, Ignore and Defer, stay under the line,
  folded or not. Rework and Ready complete the
  task, once every card has its decision. `examples/extensions` adds `review-triage` to
  `M3_FACTORY_CONSOLE_MY_QUEUES`, and gives the console's caller
  `neorc/queues/review-triage:respond`.
- **The triage has no neorc form.** neorc takes any result, so `record` checks it: one decision
  of the three and one note per card, and a verdict of `rework` or `ready`. A wrong result fails
  the run, with the reason. Opened in neorc's own UI, the task offers a text field for its
  result.
- **The agent** is the person's implementer, Claude Code on Opus 5.5 at `high` by default. Its
  work is one code task, on the code worker's default runner. The fix of `ci_fix` runs on the
  implementer too, on the agent of `MULTI_REVIEW_AGENT`: `ci_agent` hands `ci_fix` the
  implementer as a row. `prepare` checks every agent of the run, so a wrong one fails the run
  before any agent works.
  The stand-in agent answers no code task, so the flow takes the real agent, as `ci_fix` does.
- **The token** is the functions worker's, as for `ci_fix`. The flow also creates the person's
  branch and writes the ledger: a fine-grained token takes `contents: write` and
  `pull_requests: write` too.

| variable of the functions worker | default | what |
|---|---|---|
| `MULTI_REVIEW_TASK_MINUTES` | `120` | how long the agent implements, and reworks |
| `MULTI_REVIEW_REVIEW_MINUTES` | `60` | one multi review: its reviewers and its consolidation |
| `MULTI_REVIEW_FIX_MINUTES` | `60` | how long the agent fixes a review's findings |

The console's screen "Full cycle code review", `ui/cycle.ts`, starts a run. It takes the task,
the repository and the branch, checks the last two as `prepare` does, and sends the person to My
Runs. Each triage then comes to My Queue.

- **The implementer** is a row of harness, model and effort. The models and the efforts follow
  the harness.
- **Each review** is a panel, folded under one line that names its reviewers and its
  consolidator, as a merged finding of "Acknowledge a review" folds. The panel opens to a table:
  a row per reviewer, which the person edits, removes or adds to, from 1 to 10, and the
  consolidator's row last. A new reviewer starts as the last one.

## The run's output

`report` returns `multi_review`'s output, which is also `review_with_report`'s:

```json
{
  "pull_request": "https://github.com/owner/name/pull/7",
  "reviewers": {
    "reviewer-1": {"harness": "nvidia.fabric.claude", "model": "haiku", "effort": "medium", "findings": 3},
    "reviewer-2": {"harness": "nvidia.fabric.claude", "model": "sonnet", "effort": "medium", "findings": 2},
    "reviewer-3": {"harness": "nvidia.fabric.claude", "model": "opus", "effort": "medium", "findings": 4}
  },
  "consolidated_by": {"harness": "nvidia.fabric.claude", "model": "opus", "effort": "medium"},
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
| `flows/review_with_report.yaml` | the review, then a person's acknowledgement |
| `flows/ci_fix.yaml`, `flows/ci_fix_round.yaml` | CI fixed until it passes, and one round of it |
| `flows/full_cycle_code_review.yaml`, `full_cycle_code_review_round.yaml`, `deep_review_round.yaml`, `quick_review_round.yaml` | a task to a ready pull request, and the rounds of its three loops |
| `flows/queues.toml` | the worker queue `m3-functions`, of every pack's functions, and the external queues `review-ack` and `review-triage` |
| `runners/` | `multi-review`, `multi-review-consolidate`, `multi-review-verify` and `multi-review-ci-fix`, which `runners.toml` lists |
| `functions/` | `multi_review_functions.py`, with `plan`, `collect` and `report`; `multi_review_ci.py`, with `ci_fix`'s CI reads; and `multi_review_full_cycle.py`, with the tasks of `full_cycle_code_review`. The functions worker runs them |
| `ui/` | the screens "Review with report", which starts `review_with_report`, and "Full cycle code review", which starts `full_cycle_code_review`, with `agents.ts`, its choices of agents. Off the menu, "Acknowledge a review" completes the task `acknowledge`, and "Triage a review" the task `triage` |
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
