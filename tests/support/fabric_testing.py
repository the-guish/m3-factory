"""What the tests of the ``fabric-openshell`` runner share: its settings, and a code task."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from m3_worker.fabric import Settings

CLAUDE = "nvidia.fabric.claude"
CODEX = "nvidia.fabric.codex"
OPENCODE = "nvidia.fabric.opencode"

SETTINGS = f"""
policy_file = "sandbox-policy.yaml"

[connection]
gateway = "https://openshell-gateway:8080"
workspace = "default"

[harnesses."{CLAUDE}"]
image = "sha256:{"a" * 64}"
settings = {{ permission_mode = "bypassPermissions" }}

[harnesses."{CLAUDE}".models.anthropic]
api_key_env = "ANTHROPIC_API_KEY"
openshell_providers = ["anthropic"]

[harnesses."{CODEX}"]
image = "sha256:{"b" * 64}"
settings = {{ sandbox = "danger-full-access", reasoning_effort = "medium" }}

[harnesses."{CODEX}".models.openai]
api_key_env = "OPENAI_API_KEY"
openshell_providers = ["openai"]

[harnesses."{OPENCODE}"]
image = "sha256:{"c" * 64}"
task_discovery_paths = ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"]

[harnesses."{OPENCODE}".models.openai]
api_key_env = "OPENAI_API_KEY"
base_url = "https://api.openai.com/v1"
openshell_providers = ["openai"]
"""

POLICY = "version: 1\nnetwork_policies: {}\n"


def settings_file(folder: Path) -> Path:
    """A settings file with the three harnesses, and the sandbox's policy next to it."""
    (folder / "sandbox-policy.yaml").write_text(POLICY)
    file = folder / "fabric-openshell.toml"
    file.write_text(SETTINGS)
    return file


def settings(folder: Path) -> Settings:
    return Settings.from_file(settings_file(folder))


def inputs(adapter_id: str = CLAUDE, provider: str = "anthropic", **chosen: str) -> dict[str, Any]:
    """The inputs of a code task on this harness. ``chosen`` holds the task's harness settings."""
    return {
        "kind": "code",
        "repository": "the-guish/m3-factory",
        "base_branch": "main",
        "prompt": "Make the flaky test steady.",
        "harness": {"adapter_id": adapter_id, "settings": chosen},
        "model": {"provider": provider, "model": "a-model"},
    }
