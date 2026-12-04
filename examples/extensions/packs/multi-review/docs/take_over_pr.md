# take_over_pr

`take_over_pr` takes over a person's pull request that is already open. It reads the pull
request as it stands: whether it merges into its base, how CI ended on its head, and a multi
review of it. A person triages the findings. On Rework, `full_cycle_code_review` takes the rest,
as a sub-flow, with the conflicts, CI's failures and the findings marked Fix as its task.

The flow reuses `multi_review` and `full_cycle_code_review` as they are
([full_cycle_code_review.md](full_cycle_code_review.md)). [The decisions](#the-decisions) lists
the choices that the flow is built on, each with the other way.

Start a run in neorc's UI, on the flow's page.

## The inputs

| input | what |
|---|---|
| `pull_request` | the link of the person's pull request, such as `https://github.com/owner/name/pull/3` |
| `reviewers` | the reviewers, as `multi_review` takes them: a JSON list of rows such as `[{"model": "sonnet", "effort": "xhigh"}]`. Empty for 2 Sonnet and 1 Opus at `xhigh` |
| `task` | what the pull request does, as the reviewers and the agent read it. Empty for the pull request's title and description |

## The branches

```mermaid
flowchart LR
    work[the agent's branch<br/>m3/feature/health-check]:::agent -- "full_cycle_code_review's draft pull request" --> branch[the person's branch<br/>feature/health-check]
    branch -- "the person's pull request, taken over" --> main[main]

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
```

- **The person's pull request stays as it is.** The flow reads it, and pushes nothing to its
  branch: the code worker pushes to a branch under `m3/` alone.
- **The agent works on `m3/<branch>`**, which starts from the person's branch. Its draft pull
  request goes into the person's branch, as in every run of `full_cycle_code_review`.
- **After Ready, the person squashes** the agent's pull request into their branch. The squashed
  commit is the person's, signed off and signed, and the person's pull request gets it.

## At a glance

```mermaid
flowchart TD
    in([pull_request · reviewers · task]) --> prepare
    prepare --> mergeable
    prepare --> ci[ci<br/>CI on the head, no fix]
    ci --> review[[review<br/>multi_review on the person's pull request]]:::flow
    mergeable --> brief[triage_brief]
    ci --> brief
    review --> brief
    brief --> gate{nothing to do?}
    gate -- "no finding, CI passed, no conflict" --> report([report · clean])
    gate -- otherwise --> triage{{triage<br/>a person, on review-triage}}:::person
    triage -- Ready --> report2([report · ready])
    triage -- "Rework, with something to do" --> full[[full_cycle_code_review<br/>on m3/branch]]:::flow
    full --> report3([report · fixed])

    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef person fill:#fef3c7,stroke:#d97706,color:#451a03
```

1. **prepare** checks the inputs and the pull request: open, on a branch of its own repository,
   with no pull request of `m3/<branch>` into another branch. A wrong input fails the run before
   any wait.
2. **mergeable** waits for GitHub to say whether the pull request merges into its base with no
   conflict, 5 minutes at most.
3. **ci** waits until every check of the pull request's head has ended, as `ci_fix` waits. It
   fixes nothing.
4. **review** is `multi_review` on the person's pull request, after CI, with the run's
   reviewers. The reviewers read the task, and the findings that a person ignored or deferred
   in an earlier run, from the ledger of `m3/<branch>`'s pull request when one is open.
5. **triage_brief** and **gate**: a pull request with no finding, CI passed and no conflict
   ends the run as `clean`, with no person and no agent.
6. **triage** waits for a person, on `full_cycle_code_review`'s form: a card per finding, then
   Rework or Ready. The summary names CI's failures and the conflicts.
7. **take_over**, on Rework with something to do, is `full_cycle_code_review`, as it is. Its task
   is the pull request's, then the steps: merge the base and resolve the conflicts, make CI pass,
   fix the findings marked Fix with their notes. The findings that the person ignored or deferred
   are in it too: neither its agent nor its reviewers act on them.
8. **report** is the run's output: `clean`, `ready` or `fixed`, with the decisions, and
   `full_cycle_code_review`'s report on `fixed`.

## The triage

The cards hold every finding of the review: the findings of every reviewer first, then the
others. Each card is decided as in `full_cycle_code_review`'s triage.

| choice | what it does |
|---|---|
| Fix | on Rework, the agent fixes the finding, and reads the note as the person's instruction |
| Ignore, Defer | the agent leaves the finding, and the reviewers of `full_cycle_code_review` are told not to report it again |
| Rework | starts `full_cycle_code_review`, with the findings marked Fix, CI's failures and the conflicts. With none of the three, the run ends as `ready` |
| Ready | ends the run as `ready`. What is left is listed in the report |

## The rules

- **The flow pushes nothing to the person's branch.** CI's failures and the conflicts go to the
  agent, which works on `m3/<branch>`.
- **A conflict is merged by the agent**, on `m3/<branch>`: it merges `origin/<base>` there. CI
  of a pull request already runs on its merge with the base, so a pull request with no conflict
  needs no merge.
- **A failed check of sign-offs or of signatures fails the run.** It reads the person's own
  commits, which no agent mends. The person signs off and signs them, then starts the run again.
- **The review reads the whole pull request.** `full_cycle_code_review`'s reviews read the
  agent's pull request afterwards: the agent's work alone.
- **Every rule of `full_cycle_code_review` holds** after Rework: its loops, its triages, its
  ledger, and a failed `ci_fix` that fails the run.
- **CI on the agent's pull request** is CI of a pull request into the person's branch. A
  workflow that runs on pull requests into `main` alone runs no check there, and `ci_fix` fails
  its first round after `MULTI_REVIEW_CI_QUIET_SECONDS`.

## The decisions

1. **Read first, then take over.** The flow reads the pull request, and the agent runs only when
   a person asks for a fix. Other way: the agent merges the base into the pull request first,
   and the flow fails when the agent commits nothing.
2. **A triage before any agent.** The person decides on every finding of the first review. Other
   way: the agent fixes all of them, or the 3/3 findings alone.
3. **The reviewers.** An input of the run, 2 Sonnet and 1 Opus at `xhigh` when empty. Other way:
   the reviewers of `full_cycle_code_review`'s quick or deep review, fixed in the flow.
4. **CI that the agent cannot fix fails the run**, as in `full_cycle_code_review`. Other way: it
   goes to the person.
5. **The decisions of the triage travel in the task.** The agent's pull request has no ledger
   before its first push, so the task tells the agent and the reviewers what the person left.
   Other way: a ledger on the person's pull request, which `full_cycle_code_review` reads.
6. **The name.** To take over a pull request is to carry on someone's work on it, as a person
   would.
