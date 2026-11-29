#!/bin/sh
# The one-shot setup of the local neorc manager, run by the service neorc-setup once the manager
# answers. It declares the queue of the code tasks, makes a token for each process, and uploads
# m3-factory's flows. It keeps the tokens it finds, so a second `docker compose up` changes
# nothing but the flows.
#
#     /data/neorc.db          the manager's database, which the manager made
#     /data/tokens/ci         the token that uploads the flows, neorc/ci
#     /data/tokens/scheduler  the scheduler's, neorc/scheduler
#     /data/tokens/worker     the neorc worker's, neorc/worker on the queue m3-code
#     /data/tokens/console    the console's, neorc/external-trigger: it starts runs
set -eu

db=/data/neorc.db
tokens=/data/tokens
mkdir -p -m 700 "$tokens"

neorc queues declare m3-code --kind worker --database-file "$db"

# Makes the token NAME with the rest of the arguments, unless its file is there. The secret is
# printed once, on standard output.
token() {
    name=$1
    shift
    [ -s "$tokens/$name" ] && return 0
    (umask 077 && neorc tokens create "m3-$name" "$@" --database-file "$db" >"$tokens/$name.new")
    mv "$tokens/$name.new" "$tokens/$name"
    printf 'made the token m3-%s\n' "$name"
}

token ci --role neorc/ci
token scheduler --role neorc/scheduler
token worker --role neorc/worker --resource m3-code
token console --role neorc/external-trigger

NEORC_API_TOKEN=$(cat "$tokens/ci") neorc flows upload /flows
