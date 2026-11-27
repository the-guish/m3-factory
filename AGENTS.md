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
