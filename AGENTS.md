# For coding agents working in this repository

## Commits and pull requests

- A commit mentions no AI: no `Co-Authored-By` line for an AI, no session link, no "generated
  with" line. The author is the developer.
- A commit is signed off by its author, with `git commit -s`.
- A commit is signed with a key GitHub verifies, with `git commit -S`. `scripts/check-signatures.sh`
  checks the commits of a pull request. CI runs it on every pull request.
- `scripts/check-commits.sh` checks the commits of a branch for both rules. CI runs it on every
  pull request.
- A pull request description ends with a line holding `---`, then `Generated with <tools>`, with
  no link.

## Code agents

Code agents run m3-factory's tasks: implementers commit, and reviewers read the pull request. A
person signs off and signs their commits afterwards.

- A code agent ignores the sign-off and the signature of a commit. CI's checks "DCO sign-off and
  no AI" and "verified signatures" fail on them, and the person handles those failures.
- A reviewer reports no missing sign-off and no missing signature.
- A code agent's commit still mentions no AI.
