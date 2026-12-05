# m3-factory on Docker

m3-factory and neorc on one host, with Docker Compose: a folder of extension packs, `packs/`,
with the packs `sec-triage` and `multi-review`, the deployment's own code worker, and all it
takes to run them
([docs/architecture/extensions.md](../../docs/architecture/extensions.md)).

`sec-triage` triages a pull request for security. Claude Haiku decides whether it touches
authentication, authorization, roles, sessions, tokens, secrets or cryptography. Then Claude
Fable, at extra-high effort, reviews it for security when it does, and Claude Opus, at medium
effort, when it does not. The run ends with a report of the findings, in Markdown.

| part | what |
|---|---|
| `code-worker/` | the deployment's own code worker, `FROM m3-worker-neorc`, for every pack and every instance: here, it adds `stand-in-agent`, a runner that answers in a question's schema without a gateway |
| `packs/sec-triage/runners/` | sec-triage's runners, `sec-triage`, `sec-review` and `sec-review-deep`, which ask the agent one question in a JSON Schema and run no tests; `runners.toml` lists them |
| `packs/sec-triage/functions/` | sec-triage's Python tasks, for the functions worker: `pick_reviewer` turns the triage into the reviewer's runner, and `report` writes the report |
| `packs/sec-triage/flows/` | `sec_triage`: triage, pick_reviewer, review and report; and `queues.toml` |
| `packs/sec-triage/ui/` | the screen "Security triage", which takes a pull request's link |
| `packs/multi-review/` | several reviewers of a pull request in parallel, and their findings merged by majority vote; `review_with_report` then waits for a person to acknowledge the report, on an external queue; `ci_fix` has a code agent fix a pull request's CI until it passes; `full_cycle_code_review` takes a task to a pull request that a person calls ready, through CI, two reviews and their fixes: its [README](packs/multi-review/README.md) |
| `agent.yaml`, `openshell/`, `make-sandbox.sh`, `chatgpt.sh` | the real agent: Claude Code, Codex and OpenCode in an OpenShell sandbox |
| `neorc/` | neorc's image for this host, and its manager's settings |
| `test.env` | the fixed secrets of the tests |
| `.env` | your tokens, which git ignores |

## Run it

This folder runs alone, with one Compose file: build every image, then run them.

    ./build.sh
    docker compose --env-file test.env up

| address | what |
|---|---|
| `http://127.0.0.1:8081/ui/#/x/sec-triage/triage` | the screen "Security triage"; sign in as `ada`, password `ada` |
| `http://127.0.0.1:8420` | neorc's manager and its UI, with each run's report; sign in as `ada`, password `ada` |
| `http://127.0.0.1:8000` | oneberth's shell, over both |

- `compose.yaml` builds nothing, and pulls none of m3-factory's images: it runs what `build.sh`
  built.
- **Without an agent**, sec-triage's runners ask `stand-in-agent`, which answers in their schemas:
  a pull request of an odd number touches authentication, and Fable's review blocks it; one of
  an even number goes to Opus, which finds nothing. "+ Code Task" runs on the stand-in `receipt`.
- **With the agent.** `agent.yaml` goes on top of `compose.yaml`. sec-triage's runners then ask
  Claude in the code worker's OpenShell sandbox, and "+ Code Task" runs there, as "A real
  agent" says.
- A change to a pack builds again: `./build.sh`, then `docker compose --env-file test.env up`.
- `M3_FACTORY_DIR` names the checkout of m3-factory, `../..` by default: `build.sh` builds its
  base images, and the upload of the flows reads m3-factory's own there.
- `tests/extensions/run.sh` runs all of it, and checks each run. `tests/e2e/run.sh` and
  `tests/browser/run.sh` run the same project, for "+ Code Task" and My Runs.

## A real agent

`.env` holds two tokens, and a key for Codex and OpenCode when "+ Code Task" offers them:

    GITHUB_TOKEN=...              pushes to the repositories and opens pull requests
    CLAUDE_CODE_OAUTH_TOKEN=...   a Claude subscription, from `claude setup-token`
    OPENROUTER_API_KEY=...        optional: an OpenRouter API key, for Codex and OpenCode
    M3_CHATGPT_ACCESS_TOKEN=...   optional: Codex on your ChatGPT plan, which chatgpt.sh writes

    ./build.sh
    M3_REPOSITORIES=owner/name ./make-sandbox.sh
    docker compose -f compose.yaml -f agent.yaml --env-file test.env --env-file .env up

- `make-sandbox.sh` builds the sandbox image, and writes `worker/settings.toml`. The worker takes
  tasks on the repositories of `M3_REPOSITORIES` alone.
- With `OPENROUTER_API_KEY` in `.env`, the settings add Codex and OpenCode, on the models of
  OpenRouter that `catalog.toml` lists. Codex speaks OpenAI's Responses API to OpenRouter, and
  OpenCode its chat completions. Run `make-sandbox.sh` again after adding or removing the key.
- With `M3_CHATGPT_ACCESS_TOKEN` in `.env`, the settings add Codex on your ChatGPT plan, on the
  models of the provider `openai` that `catalog.toml` lists. "Codex on a ChatGPT plan" below
  says how.
- The gateway makes each sandbox as a container of this host, through the Docker socket, which
  gives it root on the host. It takes Docker 28 or later: Docker 26, as Debian packages it,
  refuses the gateway's copies into a container whose user is `uid:gid`. Docker's own packages
  are at https://docs.docker.com/engine/install/.
- The console lists the repositories that `GITHUB_TOKEN` pushes to. Pick one of
  `M3_REPOSITORIES`, and a model of Claude Code.
- The sandbox outlives a restart of the gateway, with the providers. `openshell-setup` then
  fails with "provider already exists": delete the sandbox, and start again.

### The tokens

Only OpenShell's gateway holds the tokens. The worker and the agent hold placeholders.

- `openshell-setup` imports the profiles `openshell/github.yaml`, `openshell/claude.yaml` and
  `openshell/openrouter.yaml`, and makes the providers `m3-github` and `m3-claude` of the tokens,
  and `m3-openrouter` of the OpenRouter key when `.env` holds one.
- The sandbox gets both providers. Its `GITHUB_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` hold
  placeholders.
- The gateway swaps a placeholder for its token on a request to its service alone: GitHub's
  token for `github.com` and `api.github.com`, Claude's for `api.anthropic.com`, OpenRouter's for
  `openrouter.ai`. A placeholder sent elsewhere gets a 403.
- git sends `x-access-token:<placeholder>` in Basic, and the gateway swaps it inside. The
  worker's API calls send it as a Bearer.
- The sandbox's `fabric-agent-ctl` writes the Claude placeholder in Claude Code's credentials
  file, since Fabric's adapter hands Claude Code no `CLAUDE_CODE_OAUTH_TOKEN`.
- The console reads `GITHUB_TOKEN` itself, to list the repositories.

### Signed commits

The agent's commits are unsigned unless the worker has a key. A repository that asks for verified
commits needs one.

Put the private key in `.env`, as one line with escaped newlines, with the name and the address of
the commits' author. Then add `signing.yaml` to the command:

    printf 'M3_GIT_SIGNING_KEY="%s"\n' "$(awk '{printf "%s\\n", $0}' ~/.ssh/signing-key)" >> .env
    printf 'M3_GIT_USER_NAME="Your Name"\nM3_GIT_USER_EMAIL=you@example.com\n' >> .env
    M3_REPOSITORIES=owner/name ./make-sandbox.sh
    docker compose -f compose.yaml -f agent.yaml -f signing.yaml --env-file test.env --env-file .env up

- The key has no passphrase. Its public half is a signing key on a GitHub account. GitHub verifies
  a commit when its committer address is a verified email of that account.
- `signing.yaml` gives the worker the key as the secret `git-signing-key`. `make-sandbox.sh` names
  it in the settings as `git.signing_key_file`.
- The worker writes the key into the sandbox, and turns on signing in each clone. The agent signs
  each commit with no flag.
- The agent's sign-off, `Signed-off-by:`, takes `M3_GIT_USER_NAME` and `M3_GIT_USER_EMAIL`.
- The agent can read the key. Use a key that you can revoke.
- The sandbox outlives a restart of the gateway. Delete it to give it a new key or a new author.

### Codex on a ChatGPT plan

Codex runs on your ChatGPT plan, as it does on your computer, with no token of the plan in the
sandbox.

    ./build.sh
    ./chatgpt.sh login
    ./chatgpt.sh token
    M3_REPOSITORIES=owner/name ./make-sandbox.sh
    docker compose -f compose.yaml -f agent.yaml --env-file test.env --env-file .env up

- `chatgpt.sh login` signs Codex in, with a code that you enter at auth.openai.com, into
  `M3_CODEX_HOME`, `~/.codex` by default. ChatGPT's security settings may ask you to allow sign-in
  by code for Codex first. The sign-in, with its refresh token, stays there.
- `chatgpt.sh token` writes the access token, the account's id and the plan to `.env`, and gives
  the token to the gateway as the provider `m3-chatgpt`, of `openshell/chatgpt.yaml`. The gateway
  swaps its placeholder on the way to `chatgpt.com` alone.
- The access token lasts 10 days. `chatgpt.sh token` refreshes it when it ends within 3 days, as
  Codex does, and gives the gateway the new one: run it once a day, such as from cron.
- Before each run of Codex on the provider `openai`, the worker runs the sandbox's
  `m3-codex-chatgpt-sign-in`, from the settings' `sign_in_exec`. It writes Codex's `auth.json`
  with the placeholder, a stand-in ID token that names the account and the plan, and no refresh
  token. Each new token of the gateway has a new placeholder, so the file is written again for
  each run.
- Each task on the plan counts against its limits, whoever starts it.

## The builds

`build.sh` builds m3-factory's base images, the local neorc of `neorc/Dockerfile`, and one image
of each kind from every pack's folder of that kind. It prints the folders each image took.

| image | from every pack's | with m3-factory's |
|---|---|---|
| `m3-code-worker` | `runners/` | `components/worker-neorc/extensions/Dockerfile`, on the deployment's own of `code-worker/build.sh` |
| `m3-functions-worker` | `functions/` | `components/worker-basic/extensions/Dockerfile`, on `m3-worker-basic` |
| `m3-console-extensions` | `ui/` | `components/console/Dockerfile` |

A pack's own worker, for tasks in another language, has its folder in `workers/<queue>/`, whose
`build.sh` tags the image that `IMAGE` names: `m3-ext-<queue>`. The example's packs have none.
`M3_IMAGE_PREFIX` goes before each image's name, and `M3_IMAGE_TAG` after.

A deployment builds the same images under its registry's names, and its own pipeline pushes the
packs' images that `build.sh` lists last:

    M3_IMAGE_PREFIX=registry.example/team/ M3_IMAGE_TAG=1.4.0 examples/extensions/build.sh

## A folder of your own

Copy this folder, replace `packs/sec-triage/` with packs of your own, and set `M3_FACTORY_DIR` to
your checkout of m3-factory. A pack holds all of its own: its runners, functions, flows and
screens; `build.sh` gathers them from `packs/`. `code-worker/` holds what every pack shares. A
pack's runners go in its `runners/`, which `runners.toml` lists. Its Python tasks go in its
`functions/`, as modules named after the pack, and its flows name them `module:function` on the
queue `m3-functions`, which its `flows/queues.toml` declares. A new pack needs no change to
`compose.yaml` or to `neorc/`.
