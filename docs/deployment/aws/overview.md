# AWS deployment: overview

m3-factory runs coding agents as batch tasks on Amazon EKS. A task runs the harness it names:
Claude Code, Codex or OpenCode. A code task ends with draft pull requests, and a review task with
a review.

The steps below name Claude Code. Codex and OpenCode follow the same steps, and reach OpenAI
through the route `/openai/` of `cred-proxy`.

## Goals

1. **The agent holds no secret.** The agent sees placeholders. A credential proxy outside its
   VM adds the real credentials.
2. **One VM per part.** Every part runs in an EKS pod on AWS Fargate. Fargate runs each pod in a
   VM of its own, with its own kernel.
3. **TLS on every hop.** The parts talk over HTTPS. A private CA signs the certificates of the
   internal services.
4. **One sandbox per worker.** A worker keeps one sandbox, with a clone of each repository and
   a workspace per task in hand. The tasks of a worker share it, so a task waits for no clone.

## The parts

Each part is its own pod, so each runs in its own VM.

| part | kind | what it runs | what it holds |
|---|---|---|---|
| `neorc-manager`, `neorc-scheduler` | Deployments | neorc's manager and scheduler, as neorc's documentation deploys them | the flows and their runs; the secrets of neorc's callers |
| `console` | Deployment | the console ([components.md](../../architecture/components.md)) | the secret of its neorc caller, which starts runs |
| `worker` | Deployment | the neorc worker, with the SDKs of NeMo Fabric and OpenShell | the secret of its neorc caller, and its token for `cred-authz` |
| `openshell-gateway` | Deployment, from OpenShell's Helm chart | the OpenShell gateway, with the `kubernetes` compute driver | the sandbox policies, and a provider per sandbox |
| `sandbox-<worker>` | one pod per worker, created by the gateway | the OpenShell supervisor and the workload: Fabric's runtime server, the three harnesses, the clones and the workspaces | placeholders |
| `cred-proxy` | Deployment, 2 replicas or more | Envoy, as a reverse proxy | the TLS certificate of `cred-proxy` |
| `cred-authz` | Deployment, 2 replicas or more | the authorization service of Envoy (`ext_authz`) | the Anthropic API key, the OpenAI API key, the GitHub App's private key, the task tokens |

- The Agent Sandbox controller (kubernetes-sigs/agent-sandbox) runs beside the gateway. The
  gateway's `kubernetes` driver needs it.
- A Fargate profile selects every namespace of m3-factory.
- neorc's manager keeps the flows, the runs and their tasks in PostgreSQL, on Amazon RDS.
- neorc's deployment holds m3-factory's queue, flow and three callers
  ([components/worker-neorc/README.md](../../../components/worker-neorc/README.md)).
- `cred-authz` reads its secrets from AWS Secrets Manager, through its `SecretSource` adapter for
  AWS and EKS Pod Identity ([ports-and-adapters.md](../../architecture/ports-and-adapters.md)).

```
 console ──► neorc-manager ◄──► worker ───► openshell-gateway ──creates──► sandbox-<worker>
                 ▲               │  Fabric SDK                           │  supervisor
   neorc-scheduler               │  its token ───► cred-authz             │  workload: Fabric runtime,
                                 │                    ▲                  │            the harnesses
                                 │                    │ ext_authz        │
                                 │                cred-proxy (Envoy) ◄─HTTPS─┘
                               │
                               └──HTTPS──► api.anthropic.com, api.openai.com, github.com,
                                           api.github.com
```

## A task

A worker makes its sandbox at its first task, and keeps it.

1. The worker asks `cred-authz` for a token, for every repository of its list. The worker extends
   the token while the sandbox lives.
2. The worker gives the gateway the token, as a provider of the sandbox.
3. The worker makes the sandbox with Fabric's `prepare_environment`, and clones its repositories
   there, through `cred-proxy`.

Each task then takes these steps.

1. A person starts a code task in the console, which starts a run of the neorc flow
   `m3_code_task`. The neorc worker receives and claims the run's task from the manager.
2. The worker reserves a workspace in the sandbox, and checks the task's repositories out there.
3. The worker runs a code task's `prepare_env_exec`, then its `run_tests_exec`, in the workspace.
   A review leaves both to its agent.
4. The worker attaches to the sandbox with Fabric, and starts the task's harness in the
   workspace. The harness reaches its model through `cred-proxy`.
5. Fabric returns the invocation result. The worker pushes the branches of a code task, and opens
   its draft pull requests, through `cred-proxy`.
6. The worker reports the result to neorc's manager, and frees the workspace.

The worker revokes the token, deletes the provider and ends the sandbox as it stops.
[components.md](../../architecture/components.md) describes each step, under "Worker".

Fabric's OpenShell environment returns a buffered result. A task reports its result when it
ends.

## Credentials

The agent sees only the task token's placeholder, such as `openshell:resolve:env:TASK_TOKEN`. A
client sends the placeholder where it sends a credential of its own. The supervisor swaps the
placeholder for the real task token there, on requests to `cred-proxy` alone.

| client | where it sends the task token |
|---|---|
| Claude Code | `x-api-key` |
| Codex, OpenCode | `Authorization`, as Bearer |
| git | `Authorization`, as Basic, with the token as the password |
| GitHub's REST API | `Authorization`, as Bearer or as `token` |
| a client that writes its own headers | `x-task-token` |

- The supervisor swaps a placeholder that the client itself sent, in `Authorization` or in one
  declared header such as `x-api-key`. The supervisor adds no header, so `cred-authz` reads the
  token in the client's own header.
- `x-task-token` goes before the two other headers. A request carries the token in one header
  alone.

`cred-proxy` checks each request with `cred-authz`. `cred-authz` finds the task token, picks the
route's credential, and returns the header that Envoy sets in the place of the client's own.

| route on `cred-proxy` | upstream | credential added |
|---|---|---|
| `/anthropic/` | `https://api.anthropic.com` | the Anthropic API key, in `x-api-key` |
| `/openai/` | `https://api.openai.com` | the OpenAI API key, in `Authorization` as Bearer |
| `/git/github.com/` | `https://github.com` | a GitHub App token for the path's repository, in `Authorization` as Basic `x-access-token:<token>` |
| `/github-api/` | `https://api.github.com` | the same GitHub App token, in `Authorization` as Bearer |

- A task token names a list of repositories. `/git/github.com/` and `/github-api/` accept only
  the repositories that the token names.
- `cred-authz` mints a GitHub App installation token per repository of a task token. The App
  token reaches that repository alone, and expires within an hour.
- An upstream gets the route's credential alone. Envoy removes the task token, whichever header
  the client sent it in.
- `cred-authz` refuses a request without a valid task token. Envoy answers it with 403.
- Envoy logs each request with its task, route, method, path and status.

The workload points each client at `cred-proxy`:

| client | setting |
|---|---|
| Claude Code | `ANTHROPIC_BASE_URL=https://cred-proxy.m3.internal/anthropic` |
| Codex, OpenCode | base URL `https://cred-proxy.m3.internal/openai/v1` |
| git | `url."https://cred-proxy.m3.internal/git/github.com/".insteadOf https://github.com/` |
| GitHub's REST API | base URL `https://cred-proxy.m3.internal/github-api` |

Clients with a fixed address, such as `gh`, have no route. A new client gets a route of its own.

## TLS

The private CA is an AWS Private CA. cert-manager, with the AWS Private CA issuer, signs the
certificates of `cred-proxy` and `cred-authz`, and renews them.

| hop | TLS | trusted through |
|---|---|---|
| workload → supervisor | OpenShell's local channel; the supervisor terminates the workload's TLS | OpenShell's generated trust bundle |
| supervisor → `cred-proxy` | HTTPS, with the certificate of `cred-proxy` | the private CA, in the supervisor's `additional_ca_bundle` |
| `cred-proxy` → `cred-authz` | HTTPS | the private CA, in Envoy's cluster for `cred-authz` |
| `cred-proxy` → upstream | public TLS | the system's roots |

The supervisor reads the private CA from the gateway's configuration:

```toml
[openshell.supervisor.network]
additional_ca_bundle = "/etc/openshell/certs/m3-private-ca.pem"
```

`cred-proxy` listens on HTTPS alone. A change of the CA restarts the sandboxes, since the
supervisor reads the bundle as it starts.

## Network

Fargate pods take their security groups from a `SecurityGroupPolicy`. The security groups are
the fence between the pods.

| security group | pods | outbound allowed |
|---|---|---|
| `sandbox-sg` | `sandbox-<worker>` | `cred-proxy-sg` on 443, the gateway's supervisor port, DNS |
| `cred-proxy-sg` | `cred-proxy` | `cred-authz-sg` on its port, the internet on 443 |
| `cred-authz-sg` | `cred-authz` | Secrets Manager and GitHub's API on 443 |
| `worker-sg` | `worker` | neorc's manager, the gateway and `cred-authz` |
| `gateway-sg` | `openshell-gateway` | the Kubernetes API |

- The sandbox reaches the internet only through `cred-proxy`. OpenShell's policy allows
  `cred-proxy.m3.internal` alone, with its addresses in `allowed_ips`.
- Secrets Manager has a VPC endpoint. The other outbound traffic leaves through a
  NAT gateway.

## Open

- **OpenShell on Fargate.** A sandbox needs Landlock ABI 3 (Linux 6.2) and seccomp user
  notification, and fails closed without them. AWS does not publish Fargate's kernel, so a first
  sandbox on Fargate settles it.
- **NetworkPolicy on Fargate.** OpenShell's `kubernetes` driver fences a sandbox with a
  NetworkPolicy. The VPC CNI does not enforce NetworkPolicy on Fargate, so the security groups
  replace it.
- **Fabric's OpenShell environment for the three harnesses.** Fabric's docs show OpenShell with
  the Hermes harness alone. The first task of each harness on OpenShell checks its adapter there.
- **A sandbox's size.** A sandbox holds every task of its worker, with their tests. Its CPU and
  its memory are yet to be set against `M3_FACTORY_WORKER_MAX_CONCURRENCY`.
- **A sandbox's disk.** The clones and the workspaces live on the sandbox's own disk, and go with
  the pod. Fargate's ephemeral storage is yet to be sized for them.
- **The supervisor's placement.** OpenShell's docs describe the supervisor's channel on
  Kubernetes over TCP. The pod layout of the supervisor and the workload comes from the driver.
- **NeMo Relay.** Relay sets `ANTHROPIC_BASE_URL` for its own gateway. Enabling Relay chains it
  before `cred-proxy`.
- **neorc's database.** neorc's manager needs PostgreSQL on Amazon RDS. The instance, its
  security group and the manager's credentials for it are yet to be described.

## Sources

- [OpenShell: architecture](https://docs.nvidia.com/openshell/latest/about/architecture.md)
- [OpenShell: providers](https://docs.nvidia.com/openshell/latest/how-it-works/providers/overview.md)
- [OpenShell: network rules](https://docs.nvidia.com/openshell/latest/how-it-works/policies/network-rules.md)
- [OpenShell: runtimes](https://docs.nvidia.com/openshell/latest/how-it-works/sandboxes/runtimes.md)
- [OpenShell: support matrix](https://docs.nvidia.com/openshell/latest/about/support-matrix.md)
- [OpenShell: Kubernetes setup](https://docs.nvidia.com/openshell/latest/kubernetes/setup.md)
- [NeMo Fabric: Python SDK](https://docs.nvidia.com/nemo/fabric/latest/sdk/python-sdk.md)
- [NeMo Fabric: environments](https://docs.nvidia.com/nemo/fabric/latest/sdk/environments-and-shared-services.md)
- [NeMo Fabric: Claude Code adapter](https://docs.nvidia.com/nemo/fabric/latest/integrations/harness-integrations/claude-code.md)
- [Amazon EKS: Fargate](https://docs.aws.amazon.com/eks/latest/userguide/fargate.html)
- [Amazon EKS: security groups for pods](https://docs.aws.amazon.com/eks/latest/best-practices/sgpp.html)
- [Envoy: external authorization](https://www.envoyproxy.io/docs/envoy/latest/configuration/http/http_filters/ext_authz_filter)
- [cert-manager: AWS Private CA issuer](https://github.com/cert-manager/aws-privateca-issuer)
