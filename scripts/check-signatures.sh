#!/bin/sh
# Every commit of a pull request carries a signature that GitHub verifies: GPG, SSH or S/MIME,
# with a key on its author's or committer's GitHub account (CONTRIBUTING.md, "Signed commits").
#
# GitHub checks the signature against the keys of the accounts, which a clone does not hold, so
# the check asks GitHub's API. It needs gh, and GH_TOKEN in CI.
#
#     scripts/check-signatures.sh <owner/repo> <pull request number>
set -eu

if [ $# -ne 2 ]; then
    printf 'usage: %s <owner/repo> <pull request number>\n' "$0" >&2
    exit 2
fi
repo=$1
pr=$2

# One line per commit: verified, reason, short sha, subject. Merge commits that GitHub makes are
# signed by GitHub, so they need no exception.
lines=$(gh api --paginate "repos/$repo/pulls/$pr/commits" --jq \
    '.[] | [(.commit.verification.verified | tostring), .commit.verification.reason,
             .sha[0:7], (.commit.message | split("\n")[0])] | @tsv')

if [ -z "$lines" ]; then
    printf 'Pull request %s of %s holds no commits.\n' "$pr" "$repo"
    exit 1
fi

checked=0
failed=0
tab=$(printf '\t')
while IFS="$tab" read -r verified reason sha subject; do
    checked=$((checked + 1))
    if [ "$verified" != true ]; then
        failed=$((failed + 1))
        printf 'FAIL %s %s\n     not verified (%s); sign it with git commit -S\n' \
            "$sha" "$subject" "$reason"
    fi
done <<LINES
$lines
LINES

if [ "$failed" -ne 0 ]; then
    printf '\n%d of %d commit(s) of pull request %s carry no verified signature.\n' \
        "$failed" "$checked" "$pr"
    exit 1
fi
printf 'All %d commit(s) of pull request %s carry a verified signature.\n' "$checked" "$pr"
