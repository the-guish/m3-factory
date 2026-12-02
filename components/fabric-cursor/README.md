# Fabric's adapter of Cursor

`m3-fabric-cursor` is a NeMo Fabric adapter, `m3.cursor`. It runs an agent's task on Cursor's CLI,
`cursor-agent`, in the worker's sandbox, beside Fabric's own adapters of Claude Code, Codex and
OpenCode. A task names it in `harness.adapter_id`, and the same worker runs it.

Fabric ships no adapter of Cursor. This one is written against Fabric's public adapter contract,
`fabric.adapter/v1alpha2`, at the version of the worker's SDK and the sandbox's runtime server.
fa1's Cursor worker (`workers/cursor/` of fa1) runs the same CLI, and this adapter takes its
reading of the CLI's lines.

## A run

A Fabric runtime is one Cursor chat. An invocation is one run of the CLI in print mode, in the
runtime's workspace:

```sh
cursor-agent --print --output-format stream-json --trust [--force] \
    --workspace <the workspace> --model <the model> [--resume=<chat>] <the input>
```

- The first invocation starts the chat. The CLI names it in its first line.
- A later invocation resumes the chat with `--resume`. The worker asks its agent once more when
  it refuses the first answer, and the second answer follows the first.
- The answer is the agent's last words: its messages after its last tool call. The CLI's own
  result joins every message of the turn, with nothing between them.
- The usage is the result's: input, output and cached input tokens.
- A run past Fabric's deadline ends the CLI and every command that it started, and fails with
  `cursor_timeout`. A run that the CLI fails ends with `cursor_cli_failed`, and the CLI's last
  words on its standard error, without the token.
- The runtime deletes its chats as it stops, from `~/.cursor/chats/`. A workspace outlives its
  runtime, and nothing resumes a chat of an earlier one.

## The token, and no key

The CLI gets a session's token in `CURSOR_AUTH_TOKEN`, and never a Cursor API key.

- The CLI trades a key for a token, and Cursor answers with the token in the response's body. A
  key in the sandbox, even a gateway's placeholder of one, would bring a real token into it.
- So m3-factory's token keeper holds the key, outside every sandbox
  (`components/worker/src/m3_worker/cursor_token.py`). It trades the key, and gives the gateway
  each new token. The sandbox holds the token's placeholder, which the gateway swaps on its way to
  Cursor.
- The adapter takes `CURSOR_API_KEY` out of the CLI's environment. With a key, the CLI would trade
  it for a fresh token as it thinks its own is about to end.
- The CLI keeps its credentials in memory, with `AGENT_CLI_CREDENTIAL_STORE=memory`, a variable of
  CLI 2026.11.22: it writes no token in its home.
- A placeholder is no JWT, so the CLI takes it for a token about to end. Without a key it keeps
  sending it, and the gateway swaps the token of the moment.

## Settings and model

| field | holds |
|---|---|
| `harness.settings.force` | `true` runs every command and tool, as the CLI's `--force`. Without it, the CLI rejects shell commands. `false` by default |
| `models.default.provider` | `cursor`, alone: the CLI reaches Cursor alone |
| `models.default.model` | a name that `cursor-agent models` lists, such as `auto`. The name holds the effort, and the adapter takes no `reasoning_effort` |
| `models.default.api_key_env` | the variable with a Cursor session's token, `CURSOR_AUTH_TOKEN` by default. The adapter hands it to the CLI as `CURSOR_AUTH_TOKEN` |

The descriptor, `cursor.fabric-adapter.json`, holds the closed schemas of both. Fabric refuses a
task whose settings they refuse, before the worker takes a workspace for it.

## Where it is installed

- The package installs the descriptor under `share/nemo-fabric/adapters/m3-cursor/` of its
  environment, where Fabric's discovery finds it.
- The sandbox image installs the package into Fabric's environment, `/opt/fabric`, and Cursor's
  CLI under `/opt/cursor`, at one version, checked against its sum
  (`components/sandbox/Dockerfile`).
- `m3-worker` depends on the package, for the descriptor alone. The worker plans a run with it,
  as it plans Fabric's own adapters with Fabric's catalog.

## Tests

    uv run pytest components/fabric-cursor

The tests run the adapter on a stand-in for the CLI, `tests/stand_in_cursor.py`, which prints the
lines of CLI 2026.11.22. One of them runs it through Fabric's own runtime, as a program, found by
its installed descriptor.
