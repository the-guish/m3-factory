# full_cycle_code_review

`full_cycle_code_review` takes a task from its description to a pull request that a person
calls ready. A code agent works on a branch of its own, under `m3/`, with a draft pull request
into the person's branch. It implements the task, then fixes what every reviewer of a review
agrees on, then what a person asks for. CI and the reviews follow each piece of that work. A
person decides the rest, and squashes the pull request into their branch.

It reuses `ci_fix` and `multi_review` as sub-flows, as they are ([README](../README.md)).
[The decisions](#the-decisions) lists the choices that the flow is built on, each with the other
way.

Start a run in neorc's UI, on the flow's page.

## The inputs

| input | what |
|---|---|
| `task` | the task's description, as the agent reads it |
| `branch` | the person's branch, such as `feature/health-check`. The work starts from it, and the draft pull request goes into it. The flow creates it from `main` when GitHub has none |
| `repository` | the repository on GitHub, as `owner/name`. A branch names no repository, so the flow needs it ([The decisions](#the-decisions), 4) |

## The branches

The agent works on a branch of its own, `m3/<branch>`, such as `m3/feature/health-check`. The
code worker pushes to a branch under `m3/` alone, and never to a person's branch.

```mermaid
flowchart LR
    main[main] -- "1 · created from main, when missing" --> base[the person's branch<br/>feature/health-check]
    base -- "2 · the agent's branch starts here" --> work[the agent's branch<br/>m3/feature/health-check]:::agent
    work -- "the flow's draft pull request" --> base
    base -- "the person's pull request" --> main

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
```

- **The flow's pull request** goes from the agent's branch into the person's branch. The
  implementation and every fix are commits of the agent's branch.
- **After Ready, the person squashes** that pull request into their branch. Then the person
  opens a pull request from their branch to `main`.
- **The squash is why.** An agent holds no signing key, so its commits carry no sign-off and no
  signature that GitHub verifies. The squashed commit is the person's, signed off and signed,
  so `main` gets commits that pass both checks.
- `ci_fix` skips those two checks on the flow's pull request, as it does today.
- The flow merges nothing, and marks no pull request ready.

## At a glance

Three loops are nested: the quick review runs inside the deep review, and both run inside the
person's loop. The agent's work is the first step of the innermost round, so a review follows
it every time.

```mermaid
flowchart TD
    in([task · branch · repository]) --> s1[1 · create the branch<br/>if GitHub has none]
    s1 --> s2

    subgraph person["person's loop · max 20"]
        subgraph deep["deep loop · max 3"]
            subgraph quick["quick loop · max 5"]
                s2[2 · the code agent works<br/>on its own m3/ branch]:::agent --> s3[[3 · ci_fix]]:::flow
                s3 --> s4[[4 · quick review<br/>2 Sonnet + 1 Opus · high]]:::flow
                s4 --> q{a 3/3 finding?}
            end
            q -- no --> s5[[5 · deep review<br/>2 Opus + 1 Fable · xhigh]]:::flow
            s5 --> d{a 3/3 finding?}
        end
        d -- no --> s6{{6 · a person triages<br/>the unsettled findings}}:::person
    end

    s6 -- Ready --> out([report])
    q -. "yes · next quick round:<br/>the agent fixes the 3/3 findings" .-> s2
    d -. "yes · next deep round:<br/>the agent fixes the 3/3 findings" .-> s2
    s6 -. "Rework · next round:<br/>the agent fixes what the person marked Fix" .-> s2

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef person fill:#fef3c7,stroke:#d97706,color:#451a03
    style person fill:transparent,stroke:#d97706
    style deep fill:transparent,stroke:#7c3aed
    style quick fill:transparent,stroke:#2563eb
```

- **3/3** is a merged finding, `G1`, `G2`, ..., that every reviewer of the review found. Its
  severity does not count.
- **Unsettled** is a merged finding that one or two reviewers found.
- **Step 2 is the agent's work**, whatever sent the flow there: the task at the start, the 3/3
  findings of a review, or the findings that a person marked Fix.
- A fix is the first step of the next round. So CI runs on the fix, and the quick review reads
  it. A fix of the deep review goes through the quick review before the deep review runs again.
- **The person triages what a review just read.** No agent runs between the last review and
  the triage.

The same, as code:

```python
work = implement(task)
while True:  # the person's loop, 20 rounds
    for _ in range(3):  # the deep loop
        for _ in range(5):  # the quick loop
            committed = agent(work)
            if work.fixes_a_review and not committed:
                state = "stuck"  # the same code would get the same findings
                break
            ci_fix()
            review = quick_review()
            state = "found" if review.unanimous else "clean"
            if state == "clean":
                break
            work = fix(review.unanimous)
        if state != "clean":
            break  # stuck: to the person, with no deep review
        review = deep_review()
        if not review.unanimous:
            break  # clean
        work = fix(review.unanimous)
    ready, marked = triage(review)  # a person
    if ready:
        break
    work = rework(marked)
```

## The agent's work

A round's **work** is what the agent does first in it. The work has a kind:

| kind | what the agent does | whose work it is |
|---|---|---|
| `implement` | implements the task, as a code task on `m3/<branch>` | the run's first round |
| `review` | fixes the 3/3 findings of a review, on the pull request's branch | the round after that review |
| `rework` | fixes the findings that a person marked Fix, each with its note | the round after a Rework |
| `none` | nothing: the reviews read the branch as it stands | the round after a Rework with no finding marked Fix |

The work travels from a round to the next one, in the round's outcome:

- **A round's outcome holds `next`**: the work that the round after it starts with. A quick
  review with a 3/3 finding leaves their fix, and so does a deep review. A person's Rework
  leaves the rework.
- **A loop hands its round the rounds before it**, with neorc's `past.`:
  `rounds: past.flows.quick_round`. The first round gets none.
- **work**, the first step of every round, picks the work: the loop's first work in its first
  round, and then the `next` of the round before.
- **The first work of a loop is the work of the round around it.** So the fix of a deep review
  is the first work of the next deep round, and of its first quick round. The agent does it
  there, before CI and the quick review.

The work is one string of JSON, such as `{"kind": "review", "pull_request": "...",
"findings": [...]}`: a flow's input holds no object ([What neorc gives](#what-neorc-gives)).

## The flows

A loop's round is a sub-flow of its own ([What neorc gives](#what-neorc-gives)). So the flow is
four new flows, around the two that exist:

```
full_cycle_code_review              the run a person starts
└─ full_cycle_code_review_round     a round of the person's loop, 20 at most
   └─ deep_review_round             a round of the deep loop, 3 at most
      ├─ quick_review_round         a round of the quick loop, 5 at most
      │  ├─ ci_fix                  as it is
      │  │  └─ ci_fix_round         as it is, 5 at most
      │  └─ multi_review            as it is: the quick review, 2 Sonnet + 1 Opus, high
      └─ multi_review               as it is: the deep review, 2 Opus + 1 Fable, xhigh
```

Each flow's file holds a comment per step. The diagrams below draw each flow as neorc's UI
does. A sub-flow is one element, and its own diagram follows. A loop and a switch are boxes
around their steps. An arrow goes from a step to the step that reads its result.

- A loop's box names its `max_cycles`, as `max 20`, and its exit condition is marked.
- A dotted arrow from a round to itself is `past.`: the round reads the rounds before it.
- A switch's box holds one box per case. The arrow `on` comes from the task that names the case.

| element | what |
|---|---|
| plain box | a Python function of the pack, on `m3-functions` |
| blue box | a code agent, on the code worker's queue `m3-code` |
| purple box, double sides | a sub-flow |
| yellow hexagon | a task for a person, on an external queue |

### `full_cycle_code_review`

```mermaid
flowchart TD
    prepare --> work_branch
    prepare --> start_from
    prepare --> first_work

    subgraph rounds["rounds · loop · max 20"]
        round[[round<br/>sub-flow<br/>full_cycle_code_review_round]]:::flow --> approved[approved<br/>exit condition]
        round -. "past." .-> round
    end

    work_branch --> round
    start_from --> round
    first_work --> round
    round --> report

    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    style rounds fill:transparent,stroke:#d97706
```

1. **prepare** checks the inputs, and reads the person's branch on GitHub. It creates the
   branch from `main` when GitHub has none. It finds the open pull request of the agent's
   branch, when a run before left one.
2. **work_branch** names the agent's branch: `m3/<branch>`.
3. **start_from** names where the agent starts: the person's branch, or the agent's own branch
   when its pull request is open.
4. **first_work** is the work of the first round: the agent implements the task.
5. **rounds** is the person's loop. Each round is a run of `full_cycle_code_review_round`, which
   takes the rounds before it. **approved** ends the loop once a person pressed Ready.
6. **report** writes every round in Markdown: the reviews, the fixes, and what the person
   decided. It is the run's output.

A run carries on from the agent's branch while its pull request is open. So a person starts the
flow again after a failed run, with the same branch. Any other run starts the agent's branch
from the person's branch, and the code worker pushes over what `m3/<branch>` held
([The decisions](#the-decisions), 6).

### `full_cycle_code_review_round`

One round of the person's loop: the agent's work and the reviews, in the deep loop, then the
person's triage.

```mermaid
flowchart TD
    work --> ledger
    work --> deep_round
    ledger --> deep_round

    subgraph deep["deep · loop · max 3"]
        deep_round[[deep_round<br/>sub-flow deep_review_round]]:::flow --> deep_settled[deep_settled<br/>exit condition]
        deep_round -. "past." .-> deep_round
    end

    deep_round --> triage_brief
    triage_brief --> triage{{triage<br/>a person, on review-triage}}:::person
    triage_brief --> record
    triage --> record
    deep_round --> round_outcome
    triage --> round_outcome
    record --> round_outcome

    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef person fill:#fef3c7,stroke:#d97706,color:#451a03
    style deep fill:transparent,stroke:#7c3aed
```

1. **work** is what the agent does first in this round: the implementation in the run's first
   round, and then what the person asked for in the round before.
2. **ledger** reads what people decided in the rounds before: the findings they ignored and
   deferred. With the task's description, it becomes the reviewers' instructions: do not report
   these again ([The ledger](#the-ledger)).
3. **deep** is the deep loop. Each round is a run of `deep_review_round`, which takes the rounds
   before it. **deep_settled** ends it once a round is clean, or stuck, or the third.
4. **triage_brief** lists what is left for the person: the unsettled findings of the last deep
   review, and the 3/3 findings of a stuck loop.
5. **triage** waits for a person ([The triage](#the-triage)). No agent ran since the last
   review.
6. **record** writes the person's decisions to the ledger.
7. **round_outcome** is the round: the reviews, the decisions, and Ready or Rework. On Rework it
   holds the next round's work: the findings that the person marked Fix, each with its note.

### `deep_review_round`

One round of the deep loop: the agent's work and the quick review, in the quick loop, then the
deep review.

```mermaid
flowchart TD
    work --> quick_round

    subgraph quick["quick · loop · max 5"]
        quick_round[[quick_round<br/>sub-flow quick_review_round]]:::flow --> quick_settled[quick_settled<br/>exit condition]
        quick_round -. "past." .-> quick_round
    end

    quick_round --> quick_gate
    quick_gate -- on --> deep
    quick_round --> pull_request

    subgraph deep["deep · switch"]
        subgraph deep_clean_case["case clean"]
            pull_request --> review_deadline
            pull_request --> review[[review<br/>sub-flow multi_review<br/>2 Opus + 1 Fable · xhigh]]:::flow
            review_deadline --> review
            review --> agreed
        end
        subgraph deep_stuck_case["case stuck"]
            none1[no step]:::none
        end
    end

    quick_round --> deep_outcome
    deep --> deep_outcome

    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef none fill:transparent,stroke:transparent
    style quick fill:transparent,stroke:#2563eb
    style deep fill:transparent,stroke:#888
    style deep_clean_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style deep_stuck_case fill:transparent,stroke:#888,stroke-dasharray:4 3
```

1. **work** is what the agent does first in this round: the loop's first work in its first
   round, and then the fix of the 3/3 findings of the deep review before.
2. **quick** is the quick loop. Each round is a run of `quick_review_round`, which takes the
   rounds before it. **quick_settled** ends it once a round is clean, or stuck, or the fifth.
3. **quick_gate** names the case of the switch: `clean` when the last quick review found no 3/3
   finding, `stuck` otherwise.
4. **deep**, on `clean`: **review** is `multi_review`, as it is, with 2 Opus and 1 Fable at
   `xhigh`. **agreed** splits its merged findings: the 3/3 ones, and the unsettled ones. On
   `stuck` the deep review does not run: the round goes to the person.
5. **deep_outcome** is the round: `clean`, `found` or `stuck`. `found` is a deep review with a
   3/3 finding. It holds their fix as `next`, and sends the deep loop around: the next round
   starts with the fix, and the fix goes through CI and the quick review first.

### `quick_review_round`

One round of the quick loop: the agent's work, then CI, then the quick review. Every code task
of the flow's agent runs here.

```mermaid
flowchart TD
    work --> work_kind
    work_kind -- on --> implementer

    subgraph implementer["implementer · switch"]
        subgraph implement_case["case implement"]
            implement_deadline --> implement:::agent
        end
        subgraph fix_case["case fix"]
            fix_brief --> fix_pull_request
            fix_brief --> fix_deadline
            fix_pull_request --> fix:::agent
            fix_deadline --> fix
            fix --> fix_pushed
        end
        subgraph none_case["case none"]
            none1[no step]:::none
        end
    end

    work --> review_gate
    implementer --> review_gate
    review_gate -- on --> reviewers
    implementer --> pull_request

    subgraph reviewers["reviewers · switch"]
        subgraph review_case["case review"]
            pull_request --> ci[[ci<br/>sub-flow ci_fix]]:::flow
            ci --> ci_passed
            ci_passed --> review_deadline
            ci_passed --> review[[review<br/>sub-flow multi_review<br/>2 Sonnet + 1 Opus · high]]:::flow
            review_deadline --> review
            review --> agreed
        end
        subgraph stuck_case["case stuck"]
            none2[no step]:::none
        end
    end

    implementer --> outcome
    reviewers --> outcome

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef none fill:transparent,stroke:transparent
    style implementer fill:transparent,stroke:#888
    style implement_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style fix_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style none_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style reviewers fill:transparent,stroke:#888
    style review_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style stuck_case fill:transparent,stroke:#888,stroke-dasharray:4 3
```

1. **work** is what the agent does in this round: the loop's first work in its first round, and
   then the fix of the 3/3 findings of the quick review before.
2. **work_kind** names the case of the switch `implementer`: `implement`, `fix` or `none`.
3. **implementer** is the agent's work:
   - On `implement`, **implement** is a code task, as the console's "+ Code Task" starts one.
     The agent reads `task`, and commits on its branch. The code worker pushes that branch, and
     opens its draft pull request into the person's branch. **implement_deadline** gives it its
     time limit.
   - On `fix`, **fix_brief** holds the findings to fix. A review's fix holds its 3/3 findings
     alone, each with every reviewer's place, detail and fix. A person's rework holds the
     findings marked Fix, each with the person's note, and the task. **fix** has the code agent
     fix them on the pull request's branch, as a fix of `ci_fix` does, and the code worker
     pushes. **fix_pushed** waits until the pull request's head holds the fix.
   - On `none`, no step runs.
4. **review_gate** names the case of the switch `reviewers`: `stuck` when the agent committed
   no fix for a review's findings, `review` otherwise.
5. **reviewers**, on `review`, is CI and the quick review of what the agent did:
   - **pull_request** is the pull request's link: the one that `implement` opened, or the one
     that the work names. No pull request fails the run: the agent committed nothing.
   - **ci** is `ci_fix`, as it is: it waits for CI on the pull request's head, and has the
     agent fix what fails, five times at most. **ci_passed** hands the pull request's link on,
     once CI passed. It puts the review after CI.
   - **review** is `multi_review`, as it is, with 2 Sonnet and 1 Opus at `high`: the reviewers
     in parallel, then the consolidation. **review_deadline** gives it its time limit.
   - **agreed** splits the merged findings: the 3/3 ones, which every reviewer's findings link
     to, and the unsettled ones.
6. **outcome** is the round: `clean`, `found` or `stuck`. `found` is a review with a 3/3
   finding. It holds their fix as `next`, and sends the quick loop around.

The agent of a review's fix reads the 3/3 findings alone. It never sees an unsettled finding.

## The triage

`triage` is a task on `review-triage`, an external queue: no worker takes it. A person opens it
from the console's My Queue, in neorc's UI, which draws its form. The form shows the pull
request, how the reviews ended, and one card per finding:

| on a card | what |
|---|---|
| the finding | its key, how many reviewers found it, such as `2/3`, its severity, title, place and description |
| Fix, Ignore, Defer | three buttons, one pressed at a time |
| notes | free text, which may stay empty |

Two buttons end the form, Rework and Ready. The person decides on every card first. The result:

```json
{"decision": ["fix", "ignore", "defer"],
 "notes": ["use the helper of auth.py", "", "after the migration"],
 "verdict": "rework"}
```

| choice | what it does |
|---|---|
| Fix | on Rework, the code agent fixes the finding, and reads the note as the person's instruction |
| Ignore | drops the finding. The reviewers of the next rounds are told not to report it again |
| Defer | as Ignore, in this run. The report and the pull request list it as work for later, with its note |
| Rework | starts the next round. The code agent fixes the findings marked Fix, then come CI, the quick review, the deep review, and the triage again. With no finding marked Fix, the round reviews again as the branch stands |
| Ready | ends the run with its report. Nothing more changes. A finding still marked Fix is listed as not done. The person then squashes the pull request into their branch ([The branches](#the-branches)) |

- The form is a neorc form, as `examples/review_loop` of neorc has one. neorc's manager holds
  every completion to it: one decision and one note per finding, and a verdict of the two.
- The cards come from the round's last review: the deep review, unless the quick loop is stuck.
  They hold its unsettled findings, and its 3/3 findings when a loop is stuck.
- The unsettled findings of the reviews before it are left out: the last review read the code
  after them.
- A round with no finding left still waits for the person, with no card: Ready or Rework.

## The rules

- **A fix takes the 3/3 findings alone**, of the review that just ran.
- **A round works, then reviews.** The agent's work is the first step of a quick round, and the
  round's reviews are its check. So a person triages code that a review read.
- **Every piece of work gets `ci_fix`**, before its quick review: the implementation, a
  review's fix, and the person's rework.
- **A loop at its last round is stuck, and goes to the person.** The quick loop after its fifth
  review with a 3/3 finding, and the deep loop after its third, end there, on that review. The
  deep review does not run after a stuck quick loop. The triage shows the 3/3 findings that
  stay, beside the unsettled ones. Rework starts the loops again, with all their rounds
  ([The decisions](#the-decisions), 1 and 14).
- **A review's fix with no commit is stuck too.** The same code would get the same findings.
  So the round runs no review, and the person gets the findings of the review before.
- **A rework with no commit still gets its reviews.** Their reviewers read the person's new
  decisions.
- **The person's loop has 20 rounds.** A run that reaches the twentieth without Ready fails.
- **A failed task fails the run**, as in every neorc flow: a reviewer that fails, CI that still
  fails after `ci_fix`'s fifth fix. The agent's branch and its pull request stay, and a new run
  with the same branch carries on.
- **One round of the person runs 15 quick reviews and 3 deep reviews at most.** Each review has
  three reviewers and one consolidation. The agent works once per quick round at most, before
  the round's review.

### The ledger

Ignore and Defer must hold in the next rounds. Otherwise the reviewers find the same problem
again, the person decides it again, and a finding that three reviewers find this time is fixed
against the person's decision.

The decisions are kept on the pull request, in one comment that the flow writes and reads. So
they outlive the run: a later run of the same branch reads them, and people read them there.

- **record** writes it after each triage: the ignored and deferred findings, each with its
  title, its place and the person's note.
- **ledger** reads it at the start of each round, and hands it to every reviewer as
  `multi_review`'s `instructions`, after the task's description.
- People read it on the pull request: what was decided, and what is deferred.
- The ledger keeps the last decision of a finding, by its title.
- The ledger fits in one comment: GitHub takes 65,536 characters, and the flow keeps the ledger
  under 60,000 bytes. A decision's title is cut at 200 characters, its place at 300 and its
  note at 500. The oldest decisions leave first, and hold no longer.
- A reviewer may still report a decided finding. The instructions ask, and nothing checks.
- The ledger is the pull request's first comment that starts with the flow's marker. Whoever
  may comment may write one, so the reviewers read it as they read the pull request itself.
- A ledger that the flow cannot read fails the round. A lost decision would let a fix go
  against a person.

## Three runs

`tests/test_multi_review_full_cycle.py` runs the flow on neorc's in-memory cluster, with a
stand-in for GitHub and one scripted agent for the implementer, the reviewers and the fixes. The
lines below are three of its runs: what ran, in order, with what each review found.

A fix of each review, a rework, then Ready:

```
prepare
implement                       on m3/feature/health-check, from feature/health-check
ci_fix
quick review                    one 3/3 finding
fix G1                          first in the next quick round
ci_fix
quick review                    clean
deep review                     one 3/3 finding
fix G1                          first in the next deep round
ci_fix
quick review                    clean
deep review                     clean, two unsettled findings
triage                          cards G1 2/3 and G2 1/3: Fix, Ignore, then Rework
fix G1                          the person's Fix, with its note, first in the next round
ci_fix
quick review                    told to leave the ignored finding out
deep review                     told the same; clean, one unsettled finding
triage                          card G1 2/3: Defer, then Ready
report
```

The quick loop is stuck after five rounds, and the person ignores its finding:

```
implement, ci_fix, quick review          one 3/3 finding
fix G1, ci_fix, quick review             four times, each with one 3/3 finding
triage                                   card G1 3/3, stuck: Ignore, then Rework
ci_fix
quick review                             told to leave the ignored finding out; clean
deep review                              clean
triage                                   no card: Ready
report
```

The deep loop is stuck after three rounds:

```
implement, ci_fix, quick review, deep review     one 3/3 finding
fix G1, ci_fix, quick review, deep review        twice, each with one 3/3 finding
triage                                           cards G1 3/3 and G2 1/3, stuck: Defer, Fix, then Ready
report                                           lists G2 as marked Fix, and not done
```

Each of the three ends its loops on a review: the person triages what that review read.

The tests also show that neorc's manager refuses each wrong completion of the triage: a
decision missing, a decision off the three, a verdict off the two, no notes.

One fact of neorc shapes the end of each review loop, as a skeleton of the flow showed before
it was built. A loop whose exit condition never says true fails its run: `still not done after
max_cycles`.

## What neorc gives

The flow's shape follows what neorc's loops, switches and sub-flows do
(neorc's `docs/specs/flows.md` and `docs/specs/switch.md`).

| neorc | the fact | what the flow does |
|---|---|---|
| loop | The body runs until its exit condition, a task of the loop, returns true. `max_cycles` is required | Three loops, of 20, 3 and 5 |
| loop | A loop that is not done after `max_cycles` fails the run, and its whole tree | The exit task of each review loop returns true at its last round, and the round goes to the person |
| loop | A step reads another step of its loop as a list: every round so far | A loop's body is one sub-flow. Inside it, a step reads this round's value alone |
| loop | `past.` reads the rounds before a step's own, `[]` in the first round. A step may read itself | A round's sub-flow takes `past.flows.<itself>`. Its first step picks the work that the round before left |
| loop | `neorc.loop_count` goes to a task, and not to a sub-flow | The exit task counts the rounds |
| loop | No step jumps back | "Back to the agent" is the next round of a loop |
| reference | It names a whole result, `tasks.prepare`, and never a field of it | A small Python task hands each string on: `work_branch`, `start_from`, `pull_request`, `fix_pull_request` |
| switch | It runs one case, named by a string: a task's result, an input, a sub-flow's or another switch's output | What the agent does, review or not, deep review or not. A small Python task names each case |
| switch | A case may hold no step, with `null` as its output | The cases `none` and `stuck` |
| sub-flow | Its inputs are strings, numbers, booleans, datetimes, and lists of strings, numbers or objects. No input is one object | The rounds before travel as `list[dict]`. The work, the reviewers, the briefs and the ledger travel as one string each |
| sub-flow | One step follows another by reading its result | `ci_passed` hands the link from `ci_fix` to the review |
| sub-flow | It runs the latest version. A new version of a flow cancels its runs, and the runs that call it | An upload of `multi_review` or `ci_fix` cancels the runs of `full_cycle_code_review` |
| external queue | Its task waits for a person. A form draws a card per item, with choices, a text field and buttons, and the manager checks the result | The triage |

## Where it is

In the pack:

| part | what |
|---|---|
| `flows/full_cycle_code_review.yaml`, `full_cycle_code_review_round.yaml`, `deep_review_round.yaml`, `quick_review_round.yaml` | the four flows |
| `flows/triage.form.json` | the form of the triage |
| `flows/queues.toml` | the external queue `review-triage` |
| `functions/multi_review_full_cycle.py` | the Python tasks: the branches, the work of each round, the 3/3 split, the briefs, the exit conditions, the ledger, the report |
| `runners/multi_review_fix.py` | the runner `multi-review-fix`, beside `multi-review-ci-fix`: a code agent fixes findings on the pull request's branch |

Outside the pack:

| part | what |
|---|---|
| `components/worker-basic/src/m3_worker_basic/github.py` | writes to GitHub's API, beside its reads: the branch, the ledger's comment |
| the functions worker's GitHub token | `contents: write` to create the person's branch, and `pull_requests: write` for the ledger. Every pack's functions see the token |
| `examples/extensions/compose.yaml`, `neorc/roles.toml` | `review-triage` in `M3_FACTORY_CONSOLE_MY_QUEUES`, and the console's caller as its responder |
| `tests/test_multi_review_full_cycle.py` | the flows on neorc's in-memory cluster, with stand-ins for GitHub and the agents |

The time limits, as variables of the functions worker:

| variable | default | what |
|---|---|---|
| `MULTI_REVIEW_TASK_MINUTES` | `120` | how long the agent implements, and reworks |
| `MULTI_REVIEW_REVIEW_MINUTES` | `60` | one multi review: its reviewers and its consolidation |
| `MULTI_REVIEW_FIX_MINUTES` | `60` | how long the agent fixes a review's findings |

The flow takes the real agent, as `ci_fix` does: the stand-in agent of `examples/extensions`
answers no code task.

## The decisions

The flow is built on these choices. Each line holds what the flow does, then the other way.

1. **A loop at its cap.** The loop ends as stuck, on its last review, and the person gets the
   3/3 findings of that review. The person breaks the tie: Ignore, or Fix with a note. Other
   way: the run fails, as neorc's `max_cycles` does and as `ci_fix` does, and a person starts
   it again on the branch.
2. **The ledger.** Ignore and Defer hold in the next rounds, kept in a comment of the pull
   request. Other way: no memory, and the person may decide a finding twice.
3. **Ready with a finding marked Fix.** Ready ends the run, and the report lists the finding as
   not done. Other way: the agent fixes it, CI runs, and the run ends with no review of that
   fix.
4. **The inputs.** `task`, `branch` and `repository`. The agent is Claude Code on Opus 5.5 at
   `high`, for the implementation, the fixes and `ci_fix`, fixed in the flows. Other way:
   `agent` and `effort` as inputs, as `ci_fix` takes them.
5. **The agent's branch.** `m3/<branch>`, such as `m3/feature/health-check`, so one person's
   branch has one pull request of the flow at a time. Other way: a name per run, such as
   `m3/<branch>-<run>`, and a pull request per run.
6. **A second run with the same branch.** It carries on from the agent's branch while its pull
   request is open, so a failed run loses no work. After the squash, it starts from the
   person's branch. Other way: every run starts over from the person's branch, as every code
   task does.
7. **The triage's page.** neorc's form, which neorc's UI draws and its manager checks. A
   screen of the console, with each reviewer's own finding as `ui/ack.ts` shows them, can
   follow.
8. **The token.** The functions worker's GitHub token has write access, which every pack's
   functions then hold. With it the flow creates a person's branch, when GitHub has none.
9. **`ci_fix` that fails.** It fails the run, as before. Other way: a change to `ci_fix`, so
   that CI that still fails goes to the person too.
10. **The reviewers read the task.** The task's description goes into their instructions, so
    they judge the change against it.
11. **The start.** neorc's UI, on the flow's page, as for `ci_fix`. A screen of the console can
    follow.
12. **The names** of the sub-flows and of the queue: `full_cycle_code_review_round`,
    `deep_review_round`, `quick_review_round`, `review-triage`.
13. **The agent's work is first in its round.** A round is the agent's work, then its reviews,
    so every loop ends on a review. Other way: a round reviews, then fixes, and a loop at its
    cap hands the person a fix that no review read.
14. **A stuck quick loop.** The round goes to the person with the quick review's findings, and
    the deep review does not run. Other way: the deep review runs after every quick loop, and
    the triage shows the findings of both reviews.
