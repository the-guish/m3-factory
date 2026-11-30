#!/usr/bin/env python3
"""Writes the Compose overlay that runs a folder of extension packs on examples/docker.

    python3 scripts/extensions-compose.py <extensions>

A folder of packs (docs/architecture/extensions.md):

    <extensions>/<pack>/workers/<queue>/Dockerfile   a worker, serving the queue of its name
    <extensions>/<pack>/flows/                       the pack's flows, and queues.toml
    <extensions>/<pack>/ui/                          the pack's screens, in TypeScript

It writes <extensions>/.generated/, which git ignores:

- compose.yaml: the overlay. A service per worker, built from its folder; the upload of every
  pack's flows, as the caller m3-ci; the console, built with every pack's ui/.
- neorc/oneberth.toml and neorc/roles.toml: examples/docker's, with a caller and a role per
  worker, whose role works the worker's queue alone.

Then, from the repository's root:

    docker compose --project-directory examples/docker -f examples/docker/compose.yaml \\
        -f <extensions>/.generated/compose.yaml --env-file examples/docker/test.env up --build

The overlay holds a secret per worker, made at its first writing and kept after: it is for one
host and its tests alone, as examples/docker/test.env is. It needs Python 3.11 or later alone.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
BASE = REPOSITORY / "examples" / "docker"
GENERATED = ".generated"

# The images that the base project builds, which a worker's Dockerfile may start FROM. Each
# worker's build takes the service that builds its base image as a build context of the same
# name, so Compose builds the base image first.
BASE_IMAGES = {
    "m3-worker-neorc": "worker",
    "m3-worker-basic": "worker-basic",
}

_PACK = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_QUEUE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)", re.IGNORECASE | re.MULTILINE)


class PackError(Exception):
    """A folder of packs that the overlay cannot run."""


@dataclass(frozen=True)
class Worker:
    pack: str
    queue: str
    folder: Path
    base: str | None
    """The image its Dockerfile starts FROM, when the base project builds it."""

    @property
    def caller(self) -> str:
        return f"worker-{self.queue}".lower()

    @property
    def secret_env(self) -> str:
        return f"NEORC_CALLER_{re.sub(r'[^A-Z0-9]', '_', self.caller.upper())}_SECRET"

    @property
    def service(self) -> str:
        return f"ext-{self.queue}".lower().replace("_", "-")


def scan(extensions: Path) -> tuple[list[str], list[Worker]]:
    """The packs of the folder, and their workers. Raises ``PackError`` with every fault."""
    if not extensions.is_dir():
        raise PackError(f"{extensions} is not a folder")
    faults: list[str] = []
    packs: list[str] = []
    workers: list[Worker] = []
    declared: dict[str, str] = {}
    for folder in sorted(p for p in extensions.iterdir() if p.is_dir()):
        if folder.name.startswith("."):
            continue
        pack = folder.name
        if not _PACK.match(pack):
            faults.append(f"{pack}: a pack's name is lowercase letters, digits and '-'")
            continue
        packs.append(pack)
        queues_file = folder / "flows" / "queues.toml"
        if queues_file.is_file():
            try:
                queues = tomllib.loads(queues_file.read_text()).get("queues", {})
            except tomllib.TOMLDecodeError as error:
                faults.append(f"{pack}/flows/queues.toml: {error}")
                queues = {}
            for queue in queues:
                if queue in declared:
                    faults.append(f"{pack}: the queue {queue} is {declared[queue]}'s already")
                declared[queue] = pack
        for worker in sorted(p for p in (folder / "workers").glob("*") if p.is_dir()):
            dockerfile = worker / "Dockerfile"
            where = f"{pack}/workers/{worker.name}"
            if not _QUEUE.match(worker.name):
                faults.append(f"{where}: a worker's folder is the name of its queue")
                continue
            if not dockerfile.is_file():
                faults.append(f"{where}: no Dockerfile")
                continue
            found = _FROM.findall(dockerfile.read_text())
            base = found[0] if found and found[0] in BASE_IMAGES else None
            workers.append(Worker(pack, worker.name, worker, base))
    seen: dict[str, Worker] = {}
    for worker in workers:
        if worker.queue in seen:
            faults.append(
                f"{worker.pack}/workers/{worker.queue}: {seen[worker.queue].pack} has a worker "
                "on this queue already"
            )
        seen[worker.queue] = worker
        if worker.queue not in declared:
            faults.append(
                f"{worker.pack}/workers/{worker.queue}: no flows/queues.toml declares the queue "
                f"{worker.queue}, and the worker exits at start without it"
            )
    if faults:
        raise PackError("\n".join(faults))
    return packs, workers


def write(extensions: Path, base: Path = BASE) -> Path:
    """Write the overlay of the folder's packs, and return its compose.yaml."""
    extensions = extensions.resolve()
    _packs, workers = scan(extensions)
    out = extensions / GENERATED
    (out / "neorc").mkdir(parents=True, exist_ok=True)
    (out / ".gitignore").write_text("# Written by scripts/extensions-compose.py.\n*\n")
    kept = _secrets(out / "secrets.json", workers)

    oneberth = (base / "neorc" / "oneberth.toml").read_text()
    roles = (base / "neorc" / "roles.toml").read_text()
    for worker in workers:
        oneberth += (
            f"\n# The worker of the queue {worker.queue}, of the pack {worker.pack}.\n"
            f'[callers.{worker.caller}]\nsecret_env = "{worker.secret_env}"\n'
        )
        roles += (
            f"\n# The worker of the queue {worker.queue}, of the pack {worker.pack}.\n"
            f"[roles.{worker.caller}]\n"
            f'permissions = ["neorc/queues/{worker.queue}:work"]\n'
            f'applications = ["{worker.caller}"]\n'
        )
    (out / "neorc" / "oneberth.toml").write_text(oneberth)
    (out / "neorc" / "roles.toml").write_text(roles)

    neorc_client = {
        "NEORC_MANAGER_ADDRESS": "http://neorc-manager:8420",
        "NEORC_ALLOW_INSECURE_HTTP": "1",
    }
    services: dict[str, object] = {
        "neorc-manager": {
            "environment": {worker.secret_env: kept[worker.caller] for worker in workers},
            # In place of examples/docker's files, at the same paths.
            "volumes": [
                f"{out / 'neorc' / 'oneberth.toml'}:/etc/neorc/oneberth.toml:ro",
                f"{out / 'neorc' / 'roles.toml'}:/etc/neorc/roles.toml:ro",
            ],
        },
        # Uploads every pack's flows as the caller m3-ci, as CI would, then exits. Each upload
        # declares the pack's queues first.
        "extensions-upload": {
            "image": "m3-neorc",
            "depends_on": {
                "neorc-manager": {"condition": "service_healthy"},
                "flows-upload": {"condition": "service_completed_successfully"},
            },
            "entrypoint": ["sh", "-c"],
            "command": [
                'for flows in /packs/*/flows; do neorc flows upload "$$flows" || exit 1; done'
            ],
            "environment": {
                **neorc_client,
                "NEORC_API_TOKEN": (
                    "${NEORC_CALLER_M3_CI_SECRET:?pass --env-file examples/docker/test.env}"
                ),
            },
            "volumes": [f"{extensions}:/packs:ro"],
        },
        # The console, with every pack's screens compiled in.
        "console": {"build": {"additional_contexts": {"extensions": str(extensions)}}},
    }
    if any(worker.base == "m3-worker-basic" for worker in workers):
        # Builds the base image of the workers without an agent, then exits.
        services["worker-basic"] = {
            "image": "m3-worker-basic",
            "build": {
                "context": str(REPOSITORY),
                "dockerfile": "components/worker-basic/Dockerfile",
            },
            "entrypoint": ["true"],
            "restart": "no",
        }
    for worker in workers:
        build: dict[str, object] = {"context": str(worker.folder)}
        if worker.base is not None:
            build["additional_contexts"] = {worker.base: f"service:{BASE_IMAGES[worker.base]}"}
        environment = {
            **neorc_client,
            "M3_NEORC_TOKEN_FILE": f"/run/secrets/{worker.caller}",
            "M3_NEORC_QUEUE": worker.queue,
        }
        if worker.base == "m3-worker-neorc":
            # The stand-in runner, as examples/docker's worker has: a real agent takes the
            # settings that examples/docker/agent.yaml gives the worker.
            environment["M3_RUNNER"] = "${M3_EXTENSIONS_RUNNER:-receipt}"
        depends_on: dict[str, object] = {
            "extensions-upload": {"condition": "service_completed_successfully"}
        }
        if worker.base == "m3-worker-basic":
            depends_on["worker-basic"] = {"condition": "service_completed_successfully"}
        services[worker.service] = {
            "image": f"m3-{worker.service}",
            "build": build,
            "depends_on": depends_on,
            "environment": environment,
            "secrets": [worker.caller],
        }
    overlay: dict[str, object] = {"services": services}
    if workers:
        # Each worker reads its secret from a file under /run/secrets/, as m3-factory's do.
        overlay["secrets"] = {
            worker.caller: {"file": str(out / "secrets" / worker.caller)} for worker in workers
        }
        (out / "secrets").mkdir(exist_ok=True)
        for worker in workers:
            (out / "secrets" / worker.caller).write_text(kept[worker.caller] + "\n")
    compose = out / "compose.yaml"
    compose.write_text(
        "# Written by scripts/extensions-compose.py from the packs of "
        f"{extensions}: write it again after a change, rather than editing it.\n" + _yaml(overlay)
    )
    return compose


def _secrets(path: Path, workers: list[Worker]) -> dict[str, str]:
    """A secret per worker's caller: the ones written before, and a new one for a new worker."""
    try:
        kept: dict[str, str] = json.loads(path.read_text())
    except (OSError, ValueError):
        kept = {}
    for worker in workers:
        kept.setdefault(worker.caller, f"m3-local-{secrets.token_urlsafe(24)}")
    path.write_text(json.dumps(kept, indent=2) + "\n")
    path.chmod(0o600)
    return kept


def _yaml(value: object, indent: int = 0) -> str:
    """YAML of mappings, lists and strings: each string as a JSON string, which YAML reads."""
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{key}:")
                lines.append(_yaml(item, indent + 1))
            else:
                lines.append(f"{pad}{key}: {_scalar(item)}")
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)) and item:
                nested = _yaml(item, indent + 1).lstrip()
                lines.append(f"{pad}- {nested}")
            else:
                lines.append(f"{pad}- {_scalar(item)}")
    return "\n".join(lines) + ("\n" if indent == 0 else "")


def _scalar(value: object) -> str:
    if isinstance(value, dict):
        return "{}"
    if isinstance(value, list):
        return "[]"
    return json.dumps(str(value))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("extensions", type=Path, help="the folder of the packs")
    args = parser.parse_args(argv)
    try:
        compose = write(args.extensions)
    except PackError as error:
        print(f"extensions-compose: {error}", file=sys.stderr)
        return 1
    print(compose)
    return 0


if __name__ == "__main__":
    sys.exit(main())
