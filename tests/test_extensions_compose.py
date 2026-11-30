"""scripts/extensions-compose.py: the Compose overlay of a folder of extension packs."""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # neorc brings PyYAML, without its stubs

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "extensions"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "extensions_compose", ROOT / "scripts" / "extensions-compose.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


compose_script = _script()


@pytest.fixture
def packs(tmp_path: Path) -> Path:
    """A copy of examples/extensions, which the test may change."""
    folder = tmp_path / "extensions"
    shutil.copytree(EXAMPLE, folder, ignore=shutil.ignore_patterns(".generated"))
    return folder


def overlay(packs: Path) -> dict[str, Any]:
    written = compose_script.write(packs, environ={})
    assert written == packs.resolve() / ".generated" / "compose.yaml"
    loaded: dict[str, Any] = yaml.safe_load(written.read_text())
    return loaded


def test_each_worker_serves_the_queue_of_its_folder_on_its_built_image(packs: Path) -> None:
    services = overlay(packs)["services"]

    tools, coder = services["ext-acme-tools"], services["ext-acme-coder"]
    assert tools["image"] == "m3-ext-acme-tools:latest"
    assert coder["image"] == "m3-ext-acme-coder:latest"
    assert "build" not in tools and "build" not in coder
    assert tools["environment"]["M3_NEORC_QUEUE"] == "acme-tools"
    assert tools["environment"]["M3_NEORC_TOKEN_FILE"] == "/run/secrets/worker-acme-tools"
    assert coder["environment"]["M3_NEORC_QUEUE"] == "acme-coder"
    assert coder["environment"]["M3_RUNNER"] == "${M3_EXTENSIONS_RUNNER:-receipt}"
    assert set(tools["depends_on"]) == {"extensions-upload"}
    assert services["console"] == {"image": "m3-console-extensions:latest"}


def test_the_images_are_the_build_s_names_with_its_prefix_and_tag(packs: Path) -> None:
    environ = {"M3_IMAGE_PREFIX": "registry.example/acme/", "M3_IMAGE_TAG": "1.4.0"}

    compose_script.write(packs, environ=environ)
    services = yaml.safe_load((packs / ".generated" / "compose.yaml").read_text())["services"]

    assert services["ext-acme-tools"]["image"] == "registry.example/acme/m3-ext-acme-tools:1.4.0"
    assert services["console"]["image"] == "registry.example/acme/m3-console-extensions:1.4.0"


def test_the_flows_of_every_pack_are_uploaded(packs: Path) -> None:
    upload = overlay(packs)["services"]["extensions-upload"]

    assert upload["volumes"] == [f"{packs.resolve()}:/packs:ro"]
    assert "neorc flows upload" in upload["command"][0]


def test_each_worker_has_a_caller_whose_role_works_its_queue_alone(packs: Path) -> None:
    services = overlay(packs)["services"]
    neorc = packs / ".generated" / "neorc"

    oneberth = tomllib.loads((neorc / "oneberth.toml").read_text())
    roles = tomllib.loads((neorc / "roles.toml").read_text())
    assert oneberth["callers"]["worker-acme-tools"] == {
        "secret_env": "NEORC_CALLER_WORKER_ACME_TOOLS_SECRET"
    }
    assert roles["roles"]["worker-acme-tools"] == {
        "permissions": ["neorc/queues/acme-tools:work"],
        "applications": ["worker-acme-tools"],
    }
    # examples/docker's callers and roles stay.
    assert {"scheduler", "m3-ci", "m3-worker", "m3-console"} <= set(oneberth["callers"])
    assert roles["roles"]["m3-worker"]["permissions"] == ["neorc/queues/m3-code:work"]
    secret = services["neorc-manager"]["environment"]["NEORC_CALLER_WORKER_ACME_TOOLS_SECRET"]
    assert (packs / ".generated" / "secrets" / "worker-acme-tools").read_text() == secret + "\n"


def test_a_second_writing_keeps_the_secrets(packs: Path) -> None:
    first = overlay(packs)["services"]["neorc-manager"]["environment"]
    second = overlay(packs)["services"]["neorc-manager"]["environment"]

    assert first == second


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (
            lambda p: (p / "acme" / "flows" / "queues.toml").write_text(""),
            "no flows/queues.toml declares the queue acme-tools",
        ),
        (
            lambda p: shutil.copytree(p / "acme", p / "other"),
            "other/workers/acme-coder: acme has a worker on this queue already",
        ),
        (
            lambda p: (p / "acme" / "workers" / "acme-tools" / "build.sh").unlink(),
            "acme/workers/acme-tools: no build.sh builds its image",
        ),
        (lambda p: (p / "Acme").mkdir(), "Acme: a pack's name"),
    ],
)
def test_a_folder_the_overlay_cannot_run_says_why(packs: Path, change: Any, says: str) -> None:
    change(packs)

    with pytest.raises(compose_script.PackError, match=says):
        compose_script.write(packs)
