# The reviewers' study

Several agents review each pull request of `full_cycle_code_review`, and a person triages what
they leave ([full_cycle_code_review.md](full_cycle_code_review.md)). This study asks how well
each reviewer does that work. It is exploratory: its first aim is to learn whether the data
carries a paper.

The pack keeps a dataset of every review, and copies it to Kaggle once a week
([The dataset](#the-dataset)). [The decisions](#the-decisions) lists the choices of the study,
each with the other way.

## The questions

1. **What is agreement worth?** How often a finding is right, given that 1, 2 or 3 of 3
   reviewers found it.
2. **What is each reviewer worth?** Its right findings, its wrong ones, the findings that it
   alone found, and its cost.
3. **What does a seat add?** The right findings that a panel loses without one reviewer. A
   second seat of the same model is compared with a seat of another model.
4. **What does the flow's rule cost?** The flow fixes a 3/3 finding without a person, and
   sends the rest to one. The study counts the wrong findings that were fixed, and the right
   ones that waited.
5. **How steady is the consolidation?** One agent decides which findings are the same problem.
   Every count rests on that decision.

## What a review records

A review is one run of `multi_review`: a panel of reviewers, on one pull request, at one moment.
A pull request moves after it. So the review's output names what was read
([README](../README.md), "The run's output"):

| field | what |
|---|---|
| `id` | the run. A merged finding is named by this id and its key, such as `G1` |
| `commits` | the `head` that the reviewers read, its `base_branch`, that branch's commit as `base`, and their `merge_base` |
| `reviews.<reviewer>.agent` | the harness, the provider, the model's own id and the effort |
| `reviews.<reviewer>.question` | the SHA-256 of the question that the reviewer read |
| `reviews.<reviewer>.usage` | the tokens and the cost, as Fabric counts them |
| `consolidation.questions` | 2 when the consolidation's first answer was wrong |

- **The code worker reads the commits from the workspace**, after the checkout. They name the
  code that the agent read, whatever GitHub holds by then.
- **Each reviewer checks the pull request out on its own.** A push between two checkouts gives
  two reviewers two heads. Such a review has `commits: null`, and the study leaves it out of
  every comparison of reviewers.
- **A model's short name changes its meaning.** `opus` names another model one day, so the
  dataset keeps the model's own id.
- **Two reviews compare when their questions match.** The question holds the pack's own text,
  the task's description and the ledger's decisions.
- **A triage names its review.** A person's Fix, Ignore or Defer is kept with the review's id
  and the finding's key, at the review's commits.

## An observation, a label and a score

The study keeps three things apart.

| thing | what | where |
|---|---|---|
| an observation | which reviewers found a finding: `found`, `of`, `found_by`, `models` | `groups.jsonl` |
| a label | evidence on whether a finding is right, with its source | `decisions.jsonl` today |
| a score | a number about a reviewer, computed from the two | a script, with a version |

"3/3" is an observation. The dataset stores each count as it happened, and stores no verdict
that comes from a vote. A score is computed again whenever the labels grow.

## Is a 3/3 finding true?

It is likely true. The study measures how likely, and writes the number beside the claim.

- **Agreement is strong evidence between independent reviewers.** The reviewers of this flow
  share a vendor, a question and often a model. Kim et al. (2025) find that two models give
  the same wrong answer 60% of the time when both are wrong, and more often when they share a
  provider.
- **The quick panel holds two seats of one model**: 2 Sonnet and 1 Opus. The deep panel holds
  2 Opus and 1 Fable. Two seats of a model that agree show that the model is steady.
- **Correlated reviewers count for fewer.** `n` reviewers whose errors correlate by `ρ` weigh
  as `n / (1 + (n − 1)ρ)` independent ones (Clemen and Winkler, 1985). Three reviewers at
  `ρ = 0.5` weigh as 1.5.
- **Other benchmarks met the same limit.** CodeReviewBench found 41 clusters of wrong findings
  that three or more families of tools reported, and calls agreement "suggestive but not
  conclusive". SWR-Bench shows the gain: ten merged runs of one model raise F1 by 44%, through
  recall.
- **The flow asks no person about a 3/3 finding.** An agent fixes it at once. So a 3/3
  finding has no label today, and its truth is an assumption.
- **A latent-class model needs a judged sample too.** Three raters give seven parameters for
  seven degrees of freedom, so the data cannot test whether the raters err together. Albert
  and Dodd (2008) show that a small judged part makes the estimates hold.

So the study audits. A sample of the findings of each count, 1/3, 2/3 and 3/3, in each tier,
gets a judgement that is blind to the count and to the models. The paper then says: "a finding
of 3 of 3 reviewers was right in p% of the judged sample", with its interval.

| in the dataset | in the paper |
|---|---|
| `found: 3, of: 3` | "unanimous": an observation |
| a label `right` from the audit | "confirmed" |
| no label | "unjudged", and never "true" |

A sample of about 140 unanimous findings gives ±5 points at 90% right. About 200 single
findings give ±7 points at 50% right.

## A finding that one reviewer alone found

A vote fails this finding, and a reviewer's worth shows in it. A panel of three that agrees on
everything could be a panel of one.

- **Its truth takes the same evidence as any finding.** The count plays no part in a label.
- **A right finding is a hit for each reviewer that found it.** It is a miss for each other
  reviewer of the same review, at the same commits.
- **A right finding is worth 1, split between its finders.** One finder of three takes 1/3,
  and a single finder takes 1. This is the Shapley value of each seat in the game "the right
  findings that a panel finds", by symmetry and additivity.
- **A reviewer's row shows four numbers**: its precision, its hits, its hits that no other
  seat found, and its split credit. The cost of a hit comes from `usage`.
- **A single finding costs a person's time when it is wrong.** The precision of a reviewer's
  single findings stands beside its count of them.
- **A model is scored over its seats.** A finding is "unique to a model" when seats of that
  model alone found it. Two seats of one model that disagree measure the model's noise from
  run to run.

The triage labels the single findings of a round's last review. The single findings of the
reviews before it get no card. The audit samples them.

## What nobody found

The study knows the findings of the reviewers alone. So recall against their union is an upper
bound of the real recall (Zobel, 1998).

- **Capture-recapture needs more reviewers.** It estimates the defects that all inspectors
  missed from their overlap. Briand et al. (2000) find it inaccurate under four inspectors.
  Their best estimator is 27% too low with three, at the median. The study reports it as a
  lower bound.
- **A clean quick loop gives six reviewers of one head.** The deep review reads the commit that
  the last quick review read. The dataset shows it: the two reviews hold the same `head`.
- **A later fix shows a miss.** A person's Fix on a finding of a later round, or a fix after
  Ready, names a problem that earlier reviews read and missed.
- **A seeded defect is known.** [The replay](#the-replay-with-harbor-and-fabric) can plant
  some.

## The labels

A label is one piece of evidence about one merged finding. It names its source, so a score
chooses which sources it trusts.

| source | what it says | kept |
|---|---|---|
| the person's triage | Fix, Ignore or Defer, with a note | yes, `decisions.jsonl` |
| the agent's fix | the fix changed the finding's place, and the next review is silent on it | the chain, in `work.jsonl` |
| an audit | right, wrong or unsure, by a person or by an agent of another family, blind | to add |
| a test | it fails at the review's head, and passes after the fix | to add |
| after Ready | a later fix or a revert of the same lines | to add |

- **Ignore is two answers.** A person ignores a wrong finding, and also a right one that is
  not worth a fix. The triage's form would ask which ([The decisions](#the-decisions), 8).
- **An ignored finding is still unjudged.** A change of the code follows 35% to 46% of people's
  own comments in two industrial studies (Sun et al., 2025; Tantithamthavorn et al., 2026).
- **The triage sees the count.** A card shows `2/3`, so a person's decision leans on the
  agreement that the study wants to measure. The audit hides the count.
- **A change near a comment predicts its use.** Bosu et al. (2015) find 88% precision for a
  change within one line. An agent complies more than a person, so the study keeps this label
  apart from a person's.
- **A test is the strongest label.** c-CRAB turns each human comment into a test. An agent can
  write one for a finding, and a finding with no testable claim keeps its other labels.

## The scores

A score belongs to a reviewer's configuration: the harness, the model, the effort and the
question.

| score | what |
|---|---|
| precision | the right findings among the judged ones, weighted by each sample's rate |
| hits, and hits alone | the right findings per review, and those that no other seat found |
| split credit | each right finding's 1, split between its finders |
| recall against the union | an upper bound |
| cost of a hit | the usage, divided by the hits |
| severity | how far the reviewer's grade is from the judged one |

- **Findings of one pull request go together.** The intervals cluster by pull request: Miller
  (2024) finds clustered errors up to three times the naive ones.
- **Two reviewers compare on the same commits.** The comparison is paired, finding by finding.
- **A mixed model separates the reviewer from the finding.** Reviewer and finding are crossed
  random effects (Baayen et al., 2008).
- **A small sample gets an exact interval** (Bowyer et al., 2025).
- **The score for the flow's rule is its own**: the wrong 3/3 findings that an agent fixed,
  and the right findings of 1 or 2 that waited for a person.

## What the flow's runs cannot say

The runs are observations of a flow that was built to ship code. Four facts tie its variables
together.

- **Model, effort and tier move together.** Sonnet reviews at `high` in the quick tier alone.
  Fable reviews at `xhigh` in the deep tier alone. Opus sits in both.
- **The deep tier reads easier code.** It runs after a clean quick loop, so the quick panel's
  3/3 findings are fixed by then.
- **The reviewers read the same hints**: the task's description, and the ledger of what a
  person ignored.
- **One family wrote and judged the code.** The implementer, the fixer and the consolidation
  are Opus, and the reviewers are its siblings. A defect that the family misses stays unseen.

The runs answer questions 1 and 4 for this flow as it is. Questions 2 and 3 compare models, and
need the replay.

## The replay, with Harbor and Fabric

A review with labels is a task that any agent can take again: the commits, the question, and
the judged findings as its key. Harbor runs such tasks, and Fabric gives Harbor every harness.

- **A Harbor task is a folder**: `instruction.md`, `task.toml`, `environment/`,
  `tests/test.sh` and `solution/solve.sh`. Its verifier writes the rewards, by name, to
  `/logs/verifier/reward.json`.
- **Fabric is Harbor's agent.** `nemo_fabric.integrations.harbor:FabricAgent` runs the harness
  that `fabric_adapter_id` names, with the task and the verifier fixed. So Claude Code, Codex
  and OpenCode review the same commits, on the models of the worker's catalog.
- **Harbor holds no code review benchmark of its own yet.** Two outside sets use its format:
  LangChain's ReviewBench and `aacr-bench-harbor`.

The study takes its rigor from the practices of Terminal-Bench (Merrill et al., 2026) and of
Harbor's adapters (Shi et al., 2026):

| their practice | here |
|---|---|
| The oracle passes each task, and an agent that does nothing fails it | The key as the answer scores 1, and an empty review scores 0 |
| At least 5 trials per agent and model; 3 for an adapter's parity | 5 trials per reviewer and commit |
| The judge is checked against people: 92.4% on 66 pairs | The matcher of a finding to the key is checked on a judged sample |
| A pinned agent version and a dated model id | `agent` in the dataset, with the harness's version |
| A canary string in every file | The same, in every file of a public set |
| Every trial's trajectory is published | Fabric's Relay writes each trial's, in ATIF |
| A mixed model separates the model from the harness | The same, with the commit as a random effect |
| A new version reuses, regrades or reruns each trial | The reviewers' answers are kept, so new labels regrade them |

The replay breaks the ties of the flow's runs. Every model reviews every commit, at every
effort, with the same question.

## The dataset

`review_dataset_backup` writes the dataset from neorc's runs, and uploads it to Kaggle as a
new version ([README](../README.md), "The flow, `review_dataset_backup`").

| file | one line per |
|---|---|
| `runs.jsonl` | run of the pack's flows, as neorc holds it |
| `reviews.jsonl` | review, with its tier and commits |
| `reviewers.jsonl` | reviewer of a review, with its agent, question and usage |
| `findings.jsonl` | finding of a reviewer, with the group that holds it |
| `groups.jsonl` | merged finding, with the reviewers and models that found it |
| `work.jsonl` | round of the agent's work: what it fixed, and the review after |
| `decisions.jsonl` | finding that a person triaged |

- **Each version is the whole dataset.** The tables are made again from the runs, so a better
  table needs no migration. `manifest.json` counts the lines and holds each file's SHA-256.
- **`runs.jsonl` is the backup.** It holds what neorc holds. The other tables are views of it.
- **The dataset is private on Kaggle.** Its texts quote the code under review. A person makes
  a public set later, from the repositories that are open.
- **A text that looks like a secret is replaced.** The list of shapes is a net, and a secret
  of another shape passes.
- **The person who started a run stays out.** neorc keeps no name of who triaged.
- **The commits stay on GitHub.** GitHub keeps a pull request's last head for good, and each
  earlier head while it is an ancestor of the last. A public set would carry a bundle of each
  review's commits.

## The steps

1. **Record.** Each review names its commits, agents, questions and usage. The dataset and its
   weekly copy exist. This is done.
2. **Label.** The audit's queue and form, the reason of an Ignore, and one answer per finding
   from the agent of a fix.
3. **Score.** The script of the scores, and the first table of agreement against truth.
4. **Replay.** The judged reviews as Harbor tasks, with Fabric's harnesses and other vendors'
   models.

## The decisions

1. **A count is an observation.** The dataset stores who found what, and no verdict from a
   vote. Other way: a 3/3 finding is stored as true, and every score inherits the assumption.
2. **A right finding's credit is split between its finders.** A single finder takes it all.
   Other way: a majority's weight, which pays a reviewer for agreeing.
3. **Each reviewer reports the commits that it read.** A review of two heads is marked, and
   left out. Other way: the plan reads the head once, and every reviewer checks that commit
   out.
4. **The dataset is made from neorc's runs.** The flows gain a few fields, and no step that
   writes. Other way: each review appends to a log of its own, which outlives neorc's
   database.
5. **The tables are JSON Lines.** The functions worker needs no new package, and a long text
   keeps its line breaks. Other way: Parquet, with types and smaller files.
6. **The functions worker reads the runs and holds Kaggle's token.** Every pack's functions
   see both. Other way: a job of its own, with its own caller.
7. **Kaggle gets the whole dataset, private, once a week.** Other way: a public dataset, or a
   bucket beside neorc's database.
8. **Pending: the triage's Ignore asks why.** Wrong, not worth a fix, or out of scope. Other
   way: the form stays, and an audit judges the ignored findings.
9. **Pending: a person audits, or an agent of another family does.** A person is the stronger
   label, and the slower one.

## References

- Albert and Dodd (2008). On Estimating Diagnostic Accuracy From Studies With Multiple Raters
  and Partial Gold Standard Evaluation. JASA 103(481). doi:10.1198/016214507000000329
- Baayen, Davidson and Bates (2008). Mixed-effects modeling with crossed random effects for
  subjects and items. Journal of Memory and Language 59(4).
- Bosu, Greiler and Bird (2015). Characteristics of Useful Code Reviews. MSR 2015.
  doi:10.1109/MSR.2015.21
- Bowyer, Aitchison and Ivanova (2025). Position: Don't Use the CLT in LLM Evals With Fewer
  Than a Few Hundred Datapoints. ICML 2025. arXiv:2503.01747
- Briand, El Emam, Freimut and Laitenberger (2000). A Comprehensive Evaluation of
  Capture-Recapture Models for Estimating Software Defect Content. IEEE TSE 26(6).
  doi:10.1109/32.852741
- Clemen and Winkler (1985). Limits for the Precision and Value of Information from Dependent
  Sources. Operations Research 33(2). doi:10.1287/opre.33.2.427
- Kim, Garg, Peng and Garg (2025). Correlated Errors in Large Language Models. ICML 2025.
  arXiv:2506.07962
- Merrill, Shaw, Carlini et al. (2026). Terminal-Bench: Benchmarking Agents on Hard, Realistic
  Tasks in Command Line Interfaces. ICLR 2026. arXiv:2601.11868
- Miller (2024). Adding Error Bars to Evals. arXiv:2411.00640
- Shi, Lin, Zhu et al. (2026). Harbor Adapters and Harbor-Index. arXiv:2609.04298
- Sun, Xu, Li et al. (2025). BitsAI-CR: Automated Code Review via LLM in Practice.
  arXiv:2501.15134
- Tantithamthavorn, Zou, Wong et al. (2026). RovoDev Code Reviewer. ICSE-SEIP 2026.
  arXiv:2601.01129
- Zeng, Shi, Han et al. (2026). SWR-Bench. FSE 2026. arXiv:2509.01494
- Zhang, Oozeer, Zverianskii et al. (2026). CodeReviewBench. arXiv:2611.26942
- Zhang, Pan, Yusuf et al. (2026). Code Review Agent Benchmark (c-CRAB). arXiv:2603.23448
- Zobel (1998). How Reliable Are the Results of Large-Scale Information Retrieval Experiments?
  SIGIR 1998. doi:10.1145/290941.291014
