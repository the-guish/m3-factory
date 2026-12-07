# full_cycle_code_review

`full_cycle_code_review` takes a task from its description to a pull request that a person
calls ready. A code agent works on a branch of its own, under `m3/`, with a draft pull request
into the person's branch. It implements the task, then fixes what every reviewer of a review
agrees on and what a verifier confirms, then what a person asks for. CI and the reviews follow each piece of that work. A
person decides the rest, and squashes the pull request into their branch.

It reuses `ci_fix` and `multi_review` as sub-flows, as they are ([README](../README.md)).
[The decisions](#the-decisions) lists the choices that the flow is built on, each with the other
way.

Start a run on the console's screen "Full cycle code review", `ui/cycle.ts`.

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
                s3 --> s4[[4 · quick review<br/>the quick reviewers]]:::flow
                s4 --> v4[5 · the verifier checks<br/>the medium+ findings]:::agent
                v4 --> q{a finding to fix?}
            end
            q -- no --> s5[[6 · deep review<br/>the deep reviewers]]:::flow
            s5 --> v5[7 · the verifier checks<br/>the medium+ findings]:::agent
            v5 --> d{a finding to fix?}
        end
        d -- no --> s6{{8 · a person triages<br/>the findings left}}:::person
    end

    s6 -- Ready --> out([report])
    q -. "yes · next quick round:<br/>the agent fixes the findings to fix" .-> s2
    d -. "yes · next deep round:<br/>the agent fixes the findings to fix" .-> s2
    s6 -. "Rework · next round:<br/>the agent fixes what the person marked Fix" .-> s2

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef person fill:#fef3c7,stroke:#d97706,color:#451a03
    style person fill:transparent,stroke:#d97706
    style deep fill:transparent,stroke:#7c3aed
    style quick fill:transparent,stroke:#2563eb
```

- **3/3**, or **unanimous**, is a merged finding, `G1`, `G2`, ..., that every reviewer of the
  review found. **Unsettled** is a merged finding that fewer reviewers found. A finding's
  severity is its reviewers' majority vote.
- **The verifier** checks every medium, high and blocker finding of a review against the code,
  whatever its votes: `confirmed`, `refuted` or `unsure`, with its reason. It is an agent on the
  implementer's model, in a session of its own, which reads the code and changes nothing. It
  checks no low finding ([The verifier](#the-verifier)).
- **To fix** is a finding that the agent fixes in the next round: a unanimous finding that the
  verifier did not refute, and any finding that the verifier confirmed.
- **Left** is every other finding. It goes to the person's triage, with the verifier's verdict.
- **Step 2 is the agent's work**, whatever sent the flow there: the task at the start, the
  findings to fix of a review, or the findings that a person marked Fix.
- A fix is the first step of the next round. So CI runs on the fix, and the quick review reads
  it. A fix of the deep review goes through the quick review before the deep review runs again.

The same, as code:

```python
while not ready:  # the person's loop, 20 rounds
    for _ in range(3):  # the deep loop
        for _ in range(5):  # the quick loop
            agent_works()  # the task, the fix of the last review, or the person's rework
            ci_fix()
            review = verify(quick_review())
            if not review.to_fix:
                break
        if review.to_fix:
            break  # stuck: to the person, with no deep review
        review = verify(deep_review())
        if not review.to_fix:
            break
    ready = triage(review)  # a person, on the findings left
```

## The agent's work

**work**, the first step of a quick round, says what the agent does in it. It reads the rounds
before this one, the nearest loop first:

| the round before | kind | what the agent does |
|---|---|---|
| a quick review with a finding to fix | `review` | fixes those findings |
| else a deep review with a finding to fix | `review` | fixes those findings |
| else a person's Rework | `rework` | fixes the findings marked Fix, each with its note |
| else a person's Rework with no finding marked Fix | `none` | nothing: the reviews read the branch as it stands |
| none: the run's first round | `implement` | implements the task |

- **A loop hands its round the rounds before it**, with neorc's `past.`:
  `quick_rounds: past.flows.quick_round`. The first round gets none. A round's sub-flow hands
  the lists of the loops around it down, to the quick round.
- **Every kind is the same code task**, on `m3/<branch>`. The agent reads the task, or a question
  with the findings. It starts from the person's branch, and from its own branch once its pull
  request is open.
- **The pull request is read from GitHub**, by the agent's branch, where a step needs it. No
  flow hands its link down.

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
      │  └─ multi_review            as it is: the quick review, with the quick reviewers
      └─ multi_review               as it is: the deep review, with the deep reviewers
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
    subgraph rounds["rounds · loop · max 20"]
        round[[round<br/>sub-flow<br/>full_cycle_code_review_round]]:::flow --> approved[approved<br/>exit condition]
        round -. "past." .-> round
    end

    prepare --> round
    round --> report

    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    style rounds fill:transparent,stroke:#d97706
```

1. **prepare** checks the inputs, and reads the person's branch on GitHub. It creates the
   branch from `main` when GitHub has none. Its result is the agent's branch, `m3/<branch>`.
2. **rounds** is the person's loop. Each round is a run of `full_cycle_code_review_round`, which
   takes the rounds before it. **approved** ends the loop once a person pressed Ready.
3. **report** writes every round in Markdown: the reviews, the fixes, and what the person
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

1. **ledger** reads what people decided in the rounds before: the findings they ignored and
   deferred. With the task's description, it becomes the reviewers' instructions: do not report
   these again ([The ledger](#the-ledger)).
2. **deep** is the deep loop. Each round is a run of `deep_review_round`, which takes the rounds
   before it. **deep_settled** ends it once a round is clean, or stuck, or the third.
3. **triage_brief** lists what is left for the person: the findings left of the last deep
   review, and the findings to fix of a stuck loop, each with the verifier's verdict.
4. **triage** waits for a person ([The triage](#the-triage)).
5. **record** writes the person's decisions to the ledger.
6. **round_outcome** is the round: the reviews, the decisions, and Ready or Rework. It holds
   the findings that the person marked Fix, each with its note: on Rework, the agent of the
   next round starts with them.

### `deep_review_round`

One round of the deep loop: the agent's work and the quick review, in the quick loop, then the
deep review.

```mermaid
flowchart TD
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
            pull_request --> review[[review<br/>sub-flow multi_review<br/>the deep reviewers]]:::flow
            review_deadline --> review
            review --> verify_brief
            review --> verify_deadline
            verify_brief --> verify[verify<br/>the verifier]:::agent
            verify_deadline --> verify
            review --> verified
            verify --> verified
        end
        subgraph deep_stuck_case["case stuck"]
            none1[no step]:::none
        end
    end

    quick_round --> deep_outcome
    deep --> deep_outcome

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef none fill:transparent,stroke:transparent
    style quick fill:transparent,stroke:#2563eb
    style deep fill:transparent,stroke:#888
    style deep_clean_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style deep_stuck_case fill:transparent,stroke:#888,stroke-dasharray:4 3
```

1. **quick** is the quick loop. Each round is a run of `quick_review_round`, which takes the
   rounds before it. **quick_settled** ends it once a round is clean, or stuck, or the fifth.
2. **quick_gate** names the case of the switch: `clean` when the last quick review left no
   finding to fix, `stuck` otherwise.
3. **deep**, on `clean`: **review** is `multi_review`, as it is, with the deep reviewers and
   consolidator, the run's `deep_reviewers` and `deep_consolidator`: 2 Opus and 1 Fable at
   `xhigh` by default. **verify_brief**, **verify_deadline**, **verify** and **verified** are
   its verifier, as in `quick_review_round`. On `stuck` neither runs: the round goes to the
   person.
4. **deep_outcome** is the round: `clean`, `found` or `stuck`, with its last review. `found` is
   a deep review with a finding to fix. It sends the deep loop around: the agent of the next
   round starts with their fix, and the fix goes through CI and the quick review first.

### `quick_review_round`

One round of the quick loop: the agent's work, then CI, then the quick review and its verifier.
The flow's one code task is here.

```mermaid
flowchart TD
    work --> work_kind
    work_kind -- on --> implementer
    work --> prompt
    work --> deadline

    subgraph implementer["implementer · switch"]
        subgraph work_case["case work"]
            base --> implement:::agent
            prompt --> implement
            deadline --> implement
        end
        subgraph none_case["case none"]
            none1[no step]:::none
        end
    end

    implementer --> pull_request
    implementer --> review_gate
    review_gate -- on --> reviewers
    pull_request --> ci

    subgraph reviewers["reviewers · switch"]
        subgraph review_case["case review"]
            ci[[ci<br/>sub-flow ci_fix]]:::flow --> review_deadline
            review_deadline --> review[[review<br/>sub-flow multi_review<br/>the quick reviewers]]:::flow
            review --> verify_brief
            review --> verify_deadline
            verify_brief --> verify[verify<br/>the verifier]:::agent
            verify_deadline --> verify
            review --> verified
            verify --> verified
        end
        subgraph stuck_case["case stuck"]
            none2[no step]:::none
        end
    end

    pull_request --> outcome
    reviewers --> outcome

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0b2545
    classDef flow fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef none fill:transparent,stroke:transparent
    style implementer fill:transparent,stroke:#888
    style work_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style none_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style reviewers fill:transparent,stroke:#888
    style review_case fill:transparent,stroke:#888,stroke-dasharray:4 3
    style stuck_case fill:transparent,stroke:#888,stroke-dasharray:4 3
```

1. **work** is what the agent does in this round ([The agent's work](#the-agents-work)), and
   **work_kind** names the case of the switch `implementer`: `work` or `none`.
2. **implementer**, on `work`, is the agent's work:
   - **base** is where the agent starts: the person's branch, or its own branch once its pull
     request is open.
   - **prompt** is what the agent reads: the task, or a question with the findings. A review's
     fix holds its findings to fix alone, each with every reviewer's place, detail and fix, and
     the verifier's verdict and reason. A person's rework holds the findings marked Fix, each
     with the person's note, and the task.
   - **implement** is a code task, as the console's "+ Code Task" starts one. The agent commits
     on its branch, and the code worker pushes it. The first push opens the draft pull request
     into the person's branch. **deadline** gives it its time limit.
3. **pull_request** is the link of the agent's pull request, once it holds the head of the
   agent's branch. No pull request fails the run: the agent committed nothing.
4. **review_gate** names the case of the switch `reviewers`: `stuck` when the agent committed
   no fix for a review's findings, `review` otherwise.
5. **reviewers**, on `review`, is CI, the quick review and its verifier, of what the agent did:
   - **ci_agent** is the implementer, as one row of JSON, which `ci_fix` takes as its `agent`.
   - **ci** is `ci_fix`, as it is: it waits for CI on the pull request's head, and has the
     implementer fix what fails, at the implementer's effort, five times at most.
   - **review** is `multi_review`, as it is, with the quick reviewers and consolidator, the run's
     `quick_reviewers` and `quick_consolidator`: 2 Sonnet and 1 Opus at `high` by default. The
     reviewers run in parallel, then the consolidation. **review_deadline** gives it its time
     limit, from when CI passed. It puts the review after CI.
   - **verify_brief** is the verifier's brief: the review's medium, high and blocker findings,
     each with its reviewers' own findings, the implementer as the verifier's agent, and the
     reviewers' instructions. **verify_deadline** gives the verifier its time limit,
     `MULTI_REVIEW_REVIEW_MINUTES` from the review's end.
   - **verify** is a review task on the code worker, with the pack's runner
     `multi-review-verify`. It reads the pull request's head and gives each finding of its
     brief a verdict and a reason. A brief with no finding asks no agent.
   - **verified** joins the verdicts to the review. A verdict on a finding that the review has
     not fails the round.
6. **outcome** is the round: the agent's work, then `clean`, `found` or `stuck`, with the
   review split into its findings to fix and its findings left. `found` is a review with a
   finding to fix, and sends the quick loop around. A stuck round holds the review whose
   findings got no fix.

The agent of a review's fix reads the findings to fix alone. It never sees a finding left.

## The verifier

A finding that one reviewer of three found may be true, and a finding that all three found may
be wrong. The verifier checks each one against the code before anything acts on it: the agent's
fix or the person's triage.

- It checks the **medium, high and blocker** findings of each review, the quick one and the
  deep one, whatever their votes. A finding's severity is its reviewers' majority vote. A low
  finding gets no verdict.
- It runs on the **implementer's** harness, model and effort, in a **session of its own**: a
  review task, which reads the pull request's head and changes nothing. The runner
  `multi-review-verify`, of `runners/multi_review.py`, asks it one question in a schema, and asks
  once more when its answer misses a finding or names one twice.
- Its verdicts are `confirmed`, `refuted` and `unsure`, each with a reason that names the code.

| severity | found by | verdict | where it goes |
|---|---|---|---|
| low | every reviewer | none | the agent's fix |
| low | fewer | none | the person's triage |
| medium or more | any | `confirmed` | the agent's fix |
| medium or more | every reviewer | `unsure` | the agent's fix |
| medium or more | fewer | `unsure` | the person's triage |
| medium or more | any | `refuted` | the person's triage |

- **A refuted finding goes to the person**, a unanimous one too, whichever review of the round
  refuted it. The person may still mark it Fix.
- **Each round hands on the refuted findings**, of its own review and of the reviews before it
  in the person's round. The triage shows the findings left of the last review alone, so a
  refuted finding of an earlier review would be lost there. The triage adds each one that no
  card holds yet, by title, keyed `E1`, `E2`, ..., with the review it comes from.
- **A refuted finding leaves the list** when a later review finds it again, by title, and
  refutes it again, which keeps the later one, or sends it to the fix.

## The triage

`triage` is a task on `review-triage`, an external queue: no worker takes it. A person opens it
from the console's My Queue, on the pack's screen "Triage a review", `ui/triage.ts`: the
task's fixed param `m3_screen: x/multi-review/triage` names it. The screen shows the pull
request, how the reviews ended, and one card per finding:

| on a card | what |
|---|---|
| the finding | its key, how many reviewers found it, such as `2/3`, its severity, title, place and description |
| the verifier | its verdict on the card's line, `Confirmed`, `Refuted`, `Unsure` or `Not verified` for a low finding, and its reason under the description. A card of an earlier review names that review |
| Fix, Ignore, Defer | three buttons, one pressed at a time |
| notes | free text, which may stay empty |

Two buttons end the screen, Rework and Ready. The person decides on every card first. The result:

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

- The task has no neorc form: neorc takes any result. `record` checks it before it writes
  anything: one decision of the three and one note per finding, and a verdict of the two. A
  wrong result fails the run, with the reason.
- The cards come from the round's last review: the deep review, unless the quick loop is stuck.
  They hold its findings left, and its findings to fix when a loop is stuck.
- The findings left of the reviews before it are left out: the last review read the code after
  them. A refuted finding of an earlier review is the exception: it comes as a card of its own,
  keyed `E1`, `E2`, ..., which names its review ([The verifier](#the-verifier)).
- A round with no finding left still waits for the person, with no card: Ready or Rework.

## The rules

- **A fix takes the findings to fix alone**, of the review that just ran: the unanimous findings
  that the verifier did not refute, and the findings that it confirmed.
- **The verifier follows every review**, quick and deep, before the fix and before the triage.
- **A round works, then reviews.** The agent's work is the first step of a quick round, and the
  round's reviews are its check. So a person triages code that a review read.
- **Every piece of work gets `ci_fix`**, before its quick review: the implementation, a
  review's fix, and the person's rework.
- **A loop at its last round is stuck, and goes to the person.** The quick loop after its fifth
  review with a finding to fix, and the deep loop after its third, end there, on that review.
  The deep review does not run after a stuck quick loop. The triage shows the findings to fix
  that stay, beside the findings left. Rework starts the loops again, with all their rounds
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
  its reviewers, 3 by default, one consolidation and one verification. The agent works once per
  quick round at most, before the round's review.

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
stand-in for GitHub and one scripted agent for the implementer, the reviewers, the verifier and
the fixes. The lines below are four of its runs: what ran, in order, with what each review
found. The verifier follows every review, and is unsure of every finding in the first three.

A fix of each review, a rework, then Ready:

```
prepare
implement                       on m3/feature/health-check, from feature/health-check
ci_fix
quick review, verify            one 3/3 finding: to fix
fix G1                          first in the next quick round
ci_fix
quick review                    clean
deep review, verify             one 3/3 finding: to fix
fix G1                          first in the next deep round
ci_fix
quick review                    clean
deep review, verify             clean: two unsettled findings left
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
implement, ci_fix, quick review          one 3/3 finding to fix
fix G1, ci_fix, quick review             four times, each with one 3/3 finding to fix
triage                                   card G1 3/3, stuck: Ignore, then Rework
ci_fix
quick review                             told to leave the ignored finding out; clean
deep review                              clean
triage                                   no card: Ready
report
```

The deep loop is stuck after three rounds:

```
implement, ci_fix, quick review, deep review     one 3/3 finding to fix
fix G1, ci_fix, quick review, deep review        twice, each with one 3/3 finding to fix
triage                                           cards G1 3/3 and G2 1/3, stuck: Defer, Fix, then Ready
report                                           lists G2 as marked Fix, and not done
```

The verifier refutes a 3/3 finding of the deep review, and confirms a 1/3 one:

```
implement, ci_fix, quick review                  clean
deep review                                      G1 3/3 high, G2 1/3 high, G3 2/3 medium, G4 3/3 low
verify                                           G1 refuted, G2 confirmed, G3 unsure; G4 is low
fix G2 and G4                                    the confirmed one, and the low 3/3 one
ci_fix, quick review                             clean
deep review, verify                              G1 3/3 refuted again, G3 2/3 unsure again
triage                                           cards G1 refuted and G3 unsure: Fix, Ignore, then Ready
```

Each of them ends its loops on a review and its verifier: the person triages what that review
read.

The tests also show that each wrong completion of the triage fails the run, with the reason:
a decision missing, a decision off the three, a verdict off the two, no notes.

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
| loop | `past.` reads the rounds before a step's own, `[]` in the first round. A step may read itself | A round's sub-flow takes `past.flows.<itself>`, and hands the list down. **work** reads the three lists |
| loop | `neorc.loop_count` goes to a task, and not to a sub-flow | The exit task counts the rounds |
| loop | No step jumps back | "Back to the agent" is the next round of a loop |
| reference | It names a whole result, `tasks.prepare`, and never a field of it | A small Python task hands each string on: `base`, `prompt`, `pull_request` |
| switch | It runs one case, named by a string: a task's result, an input, a sub-flow's or another switch's output | Work or not, review or not, deep review or not. A small Python task names each case |
| switch | A case may hold no step, with `null` as its output | The cases `none` and `stuck` |
| sub-flow | Its inputs are strings, numbers, booleans, datetimes, and lists of strings, numbers or objects. No input is one object | The rounds before travel as `list[dict]`. The reviewers and their instructions travel as one string each. A review is one object, so the verifier's steps sit in each round, and are no sub-flow |
| sub-flow | One step follows another by reading its result | `review_deadline` reads `ci_fix`'s result, and the review reads the deadline |
| sub-flow | It runs the latest version. A new version of a flow cancels its runs, and the runs that call it | An upload of `multi_review` or `ci_fix` cancels the runs of `full_cycle_code_review` |
| external queue | Its task waits for a person, and neorc takes any result when the task has no form | The triage, on the pack's screen, and `record` checks the result |

## Where it is

In the pack:

| part | what |
|---|---|
| `flows/full_cycle_code_review.yaml`, `full_cycle_code_review_round.yaml`, `deep_review_round.yaml`, `quick_review_round.yaml` | the four flows |
| `ui/cycle.ts`, `ui/triage.ts` | the console's screens: the start, and the triage |
| `flows/queues.toml` | the external queue `review-triage` |
| `functions/multi_review_full_cycle.py` | the Python tasks: the branches, the work of each round and its questions, the verifier's brief, the split into findings to fix and left, the exit conditions, the ledger, the report |
| `runners/multi_review.py` | the runner `multi-review-verify`, the verifier, beside the reviewers' and the consolidation's |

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
| `MULTI_REVIEW_REVIEW_MINUTES` | `60` | one multi review: its reviewers and its consolidation. The verifier of a review gets as long again |
| `MULTI_REVIEW_FIX_MINUTES` | `60` | how long the agent fixes a review's findings |

The flow takes the real agent, as `ci_fix` does: the stand-in agent of `examples/extensions`
answers no code task.

## The decisions

The flow is built on these choices. Each line holds what the flow does, then the other way.

1. **A loop at its cap.** The loop ends as stuck, on its last review, and the person gets the
   findings to fix of that review. The person breaks the tie: Ignore, or Fix with a note. Other
   way: the run fails, as neorc's `max_cycles` does and as `ci_fix` does, and a person starts
   it again on the branch.
2. **The ledger.** Ignore and Defer hold in the next rounds, kept in a comment of the pull
   request. Other way: no memory, and the person may decide a finding twice.
3. **Ready with a finding marked Fix.** Ready ends the run, and the report lists the finding as
   not done. Other way: the agent fixes it, CI runs, and the run ends with no review of that
   fix.
4. **The inputs.** `task`, `branch`, `repository`, and the agents: the implementer, as four
   strings, since `m3_tasks:code_task` takes its harness, provider, model and effort apart; and
   each review's reviewers and consolidator, as JSON, as `multi_review` takes them. The screen
   offers Claude Code on Opus 5.5 at `high` as the implementer by default. `ci_fix` runs on the
   implementer too: its `agent` takes a row of harness, provider and model. Other way: `ci_fix`
   on an agent of its own, by name.
5. **The agent's branch.** `m3/<branch>`, such as `m3/feature/health-check`, so one person's
   branch has one pull request of the flow at a time. Other way: a name per run, such as
   `m3/<branch>-<run>`, and a pull request per run.
6. **A second run with the same branch.** It carries on from the agent's branch while its pull
   request is open, so a failed run loses no work. After the squash, it starts from the
   person's branch. Other way: every run starts over from the person's branch, as every code
   task does.
7. **The triage's page.** A screen of the pack, in the console, which My Queue opens, as
   `ui/ack.ts` is for `review_with_report`. `record` checks the result. Other way: a neorc form,
   which neorc's UI draws and its manager checks.
8. **The token.** The functions worker's GitHub token has write access, which every pack's
   functions then hold. With it the flow creates a person's branch, when GitHub has none.
9. **`ci_fix` that fails.** It fails the run, as before. Other way: a change to `ci_fix`, so
   that CI that still fails goes to the person too.
10. **The reviewers read the task.** The task's description goes into their instructions, so
    they judge the change against it.
11. **The start.** A screen of the pack, in the console, as "Review with report" is. Other
    way: neorc's UI, on the flow's page, as for `ci_fix`.
12. **The names** of the sub-flows and of the queue: `full_cycle_code_review_round`,
    `deep_review_round`, `quick_review_round`, `review-triage`.
13. **The agent's work is first in its round.** A round is the agent's work, then its reviews,
    so every loop ends on a review. Other way: a round reviews, then fixes, and a loop at its
    cap hands the person a fix that no review read.
14. **A stuck quick loop.** The round goes to the person with the quick review's findings, and
    the deep review does not run. Other way: the deep review runs after every quick loop, and
    the triage shows the findings of both reviews.
15. **One code task.** The implementation, each fix and each rework are the same code task, on
    the worker's default runner, and each step reads the pull request from GitHub by the
    agent's branch. Other way: a runner of the pack's own for the fixes, whose question names
    the pull request, its title and its head.
16. **The verifier.** It checks the medium, high and blocker findings of every review, whatever
    their votes. A unanimous finding goes to the fix unless refuted, and any finding goes to it
    once confirmed. Other way: the votes alone decide, and a true finding of one reviewer waits
    for a person.
17. **The verifier's agent.** The implementer's harness, model and effort, in a session of its
    own, which reads the code with no memory of writing it. Other way: an agent of its own,
    chosen on the screen.
18. **A refuted finding.** It goes to the person, with its reason, a unanimous one too, from
    any review of the round: each round hands the refuted findings on to the triage. Other way:
    the flow drops it, or keeps the last review's alone, and a wrong verdict loses a true
    finding.
19. **A low finding.** The verifier checks none: the votes alone decide, as before. Other way:
    it checks every finding, at the cost of an agent's time on findings that are worth a look.
