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

## Licence

The repository is "all rights reserved" (LICENSE), and Luis Castro is its only author. The
project takes no outside contributions yet. The licence is settled before a second contributor
joins (docs/legal/licensing.md).
