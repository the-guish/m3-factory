# Contributing to m3-factory

## Branching

`main` is the only long-lived branch. Changes reach it through pull requests, from a short-lived
branch prefixed `feature/`, `fix/` or `docs/`.

## Developer Certificate of Origin

Every commit carries a `Signed-off-by` trailer: `git commit -s` adds it. The trailer certifies the
[Developer Certificate of Origin 1.1](https://developercertificate.org/) for that commit.

    Signed-off-by: Jane Doe <jane@example.com>

The sign-off uses a real name and a reachable email address. The sign-off may be the author's or
the committer's: the DCO is certified by whoever puts the commit here.

`scripts/check-commits.sh` checks the commits of a branch. CI runs it on every pull request.

## Signed commits

Every commit carries a signature that GitHub shows as "Verified". A GPG, SSH or S/MIME key does it,
once the key is added to the GitHub account of the commit's author or committer.

    git config --global gpg.format ssh
    git config --global user.signingkey ~/.ssh/id_ed25519.pub
    git config --global commit.gpgsign true

The sign-off and the signature are two things. `-s` certifies the DCO; `-S` proves who made the
commit. A commit needs both: `git commit -s -S`, or `git commit -s` with `commit.gpgsign` set.

`scripts/check-signatures.sh` asks GitHub about the commits of a pull request. CI runs it on
every pull request.

## AI-assisted contributions

A commit mentions no AI: no `Co-Authored-By` line for an AI, no session link, no "generated with"
line. The author is the developer, who signs off and answers for the change.

A pull request names the tools instead. Its description ends with a line holding `---`, then
`Generated with <tools>`, with no link.

## Tests

The Python packages share one uv workspace, on Python 3.12.

    uv sync
    uv run ruff format --check . && uv run ruff check . && uv run mypy
    uv run pytest
    tests/e2e/run.sh
    tests/proxy/run.sh
    uv run playwright install chromium && tests/browser/run.sh
    tests/extensions/run.sh

- `uv run pytest` runs the tests of every package, of the console with neorc, and of the flow
  `m3_code_task` on neorc's in-memory cluster. `uv sync` builds neorc from the commit that the
  root `pyproject.toml` pins, with git.
- `tests/e2e/run.sh` builds the images and starts a code task through the Compose project of the
  tests, `examples/extensions/`: the console, neorc's manager and scheduler, the upload of the
  flows, and the code worker. A change to a Dockerfile, to `examples/extensions/`, to a flow or to
  an endpoint runs it before it is done.
- `tests/proxy/run.sh` builds the images of `cred-proxy` and `cred-authz`, and sends a task's
  requests through them to a stand-in for Anthropic, OpenAI, GitHub and the tools server. A
  change to either component runs it before it is done.
- `tests/browser/run.sh` opens the console of the Compose project of the tests in Chromium,
  starts a code task on "+ Code Task", and sees the run succeed. The person finds the run in My
  Runs, then signs in to neorc's UI as `ada`, at the Keycloak of the tests, and sees the run
  there. The script takes the host's ports 8420 and 8080. A change to the console's UI runs it
  before it is done.
- `tests/extensions/run.sh` builds the images with `examples/extensions/build.sh`, runs them with
  `examples/extensions/compose.yaml`, and checks the pack `sec-triage`: its flow through the code
  worker's runners and the functions worker, both reviewers, a person's run in My Runs, and its
  screen in Chromium. A change to `components/worker-basic/`, to the extensions' parts of the
  console or to `examples/extensions/` runs it before it is done.

CI runs them on every pull request.

## Licence

m3-factory is under the Apache License 2.0 (LICENSE, docs/legal/licensing.md). A contribution
comes in under Apache-2.0, and its contributor keeps the copyright.

The copyright line names "The m3-factory Authors" (NOTICE), and AUTHORS.md lists them. A
contributor who keeps the copyright of their work adds a line there in their first pull request.
