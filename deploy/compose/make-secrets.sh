#!/bin/sh
# Makes the secrets of the local Compose project, in files that git ignores:
#
#     secrets/admin-token    the admin's token, for the requests of a person
#     secrets/worker-token   the worker's token
#     secrets/queue-tokens   the SHA-256 of both, with their roles, for the task queue
#     secrets/keys/          the folder of the keys that cred-authz reads, which a person fills
#     .env                   the database's password, which Compose reads
#
# The script keeps the secrets it finds. Delete secrets/ and .env to make new ones, then
# `docker compose down --volumes`: the database keeps its first password.
set -eu

cd "$(dirname "$0")"

if [ -e secrets ] || [ -e .env ]; then
    printf 'secrets/ or .env is already here; nothing made.\n'
    exit 0
fi

random() {
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
}

sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        printf %s "$1" | sha256sum | cut -d' ' -f1
    else
        printf %s "$1" | shasum -a 256 | cut -d' ' -f1
    fi
}

admin=$(random)
worker=$(random)

# The folder is closed to other users of this host. The files stay readable, since the
# containers read them as a user of their own.
mkdir -m 700 secrets
printf '%s\n' "$admin" >secrets/admin-token
printf '%s\n' "$worker" >secrets/worker-token
printf 'admin  %s\nworker %s\n' "$(sha256 "$admin")" "$(sha256 "$worker")" >secrets/queue-tokens
# anthropic-api-key, openai-api-key and github-app-private-key go here, one file each.
mkdir secrets/keys

(umask 077 && printf 'M3_POSTGRES_PASSWORD=%s\n' "$(random)" >.env)

printf 'Made secrets/ and .env.\n'
