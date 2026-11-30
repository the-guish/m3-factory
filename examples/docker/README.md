# m3-factory on Docker

m3-factory and neorc on one host, with Docker Compose. Each command runs from this folder.

| file | what it adds |
|---|---|
| `compose.yaml` | neorc's manager and scheduler, Keycloak, the console, oneberth's shell, and the neorc worker with the stand-in runner |
| `agent.yaml` | the worker's real runner: Claude Code in an OpenShell sandbox, which opens a draft pull request |
| `test.env` | the fixed secrets of the tests |
| `.env` | your tokens, which git ignores |

| address | what |
|---|---|
| `http://127.0.0.1:8000` | the shell: an icon rail over the console and neorc |
| `http://127.0.0.1:8081` | the console |
| `http://127.0.0.1:8420` | neorc's manager and its UI; sign in as `ada`, password `ada` |

## The tests' project

`tests/e2e/run.sh` and `tests/browser/run.sh` run `compose.yaml` alone. The worker's runner then
answers `received`, and reads no repository.

    docker build -f ../../components/worker/Dockerfile -t m3-worker ../..
    docker compose --env-file test.env up --build

## A real agent

`.env` holds two tokens:

    GITHUB_TOKEN=...              pushes to the repositories and opens pull requests
    CLAUDE_CODE_OAUTH_TOKEN=...   a Claude subscription, from `claude setup-token`

    docker build -f ../../components/worker/Dockerfile -t m3-worker ../..
    M3_REPOSITORIES=owner/name ./make-sandbox.sh
    docker compose -f compose.yaml -f agent.yaml --env-file test.env --env-file .env up --build

- `make-sandbox.sh` builds the sandbox image, and writes `worker/settings.toml`. The worker takes
  tasks on the repositories of `M3_REPOSITORIES` alone.
- The gateway runs its sandboxes on a Docker daemon of its own, `openshell-docker` (Docker in
  Docker, privileged). `sandbox-image` loads the sandbox image there from this host's Docker.
  The gateway then holds no socket of this host. Docker 26, as Debian packages it, also refuses
  the gateway's copies into a container whose user is `uid:gid`.
- The console lists the repositories that `GITHUB_TOKEN` pushes to. Pick one of
  `M3_REPOSITORIES`, and a model of Claude Code.

## The tokens

Only OpenShell's gateway holds the tokens. The worker and the agent hold placeholders.

- `openshell-setup` imports the profiles `openshell/github.yaml` and `openshell/claude.yaml`,
  and makes the providers `m3-github` and `m3-claude` of the tokens.
- The sandbox gets both providers. Its `GITHUB_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` hold
  placeholders.
- The gateway swaps a placeholder for its token on a request to its service alone: GitHub's
  token for `github.com` and `api.github.com`, Claude's for `api.anthropic.com`. A placeholder
  sent elsewhere gets a 403.
- git sends `x-access-token:<placeholder>` in Basic, and the gateway swaps it inside. The
  worker's API calls send it as a Bearer.
- The sandbox's `fabric-agent-ctl` writes the Claude placeholder in Claude Code's credentials
  file, since Fabric's adapter hands Claude Code no `CLAUDE_CODE_OAUTH_TOKEN`.
- The console reads `GITHUB_TOKEN` itself, to list the repositories.
