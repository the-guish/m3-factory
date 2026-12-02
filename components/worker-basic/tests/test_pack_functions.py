"""Every pack's ``functions/``, gathered into one code location for the functions worker."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from m3_worker_basic.packs import PackFunctionsError, install_functions, pack_functions


def _pack(packs: Path, pack: str, *files: str) -> None:
    for name in files:
        path = packs / pack / "functions" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def run() -> str:\n    return 'ran'\n")


def test_the_modules_of_every_pack_land_at_the_code_location_s_root(tmp_path: Path) -> None:
    packs, code = tmp_path / "packs", tmp_path / "code"
    _pack(packs, "sec-triage", "sec_triage_functions.py")
    _pack(packs, "multi-review", "multi_review_functions.py", "multi_review_ci/__init__.py")
    # A pack without functions/ brings none; caches and notes are no modules.
    (packs / "no-functions" / "flows").mkdir(parents=True)
    _pack(packs, "multi-review", "README.md", "__pycache__/x.cpython-312.pyc")

    names = install_functions(packs, code)

    assert names == ["multi_review_ci", "multi_review_functions", "sec_triage_functions"]
    assert sorted(p.name for p in code.iterdir()) == [
        "multi_review_ci",
        "multi_review_functions.py",
        "sec_triage_functions.py",
    ]


def test_a_module_two_packs_hold_is_refused_and_nothing_is_copied(tmp_path: Path) -> None:
    packs, code = tmp_path / "packs", tmp_path / "code"
    _pack(packs, "one", "report.py", "one_functions.py")
    _pack(packs, "two", "report.py")

    with pytest.raises(PackFunctionsError, match="the pack one holds the module 'report' too"):
        install_functions(packs, code)

    assert not code.exists()


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("sec-triage.py", "'sec-triage' is no Python module's name"),
        ("executables/__init__.py", "'executables' is the code location's own folder"),
    ],
)
def test_a_wrong_name_is_refused(tmp_path: Path, name: str, error: str) -> None:
    _pack(tmp_path, "pack", name)

    with pytest.raises(PackFunctionsError, match=error):
        pack_functions(tmp_path)


def test_a_name_the_code_location_holds_is_refused(tmp_path: Path) -> None:
    packs, code = tmp_path / "packs", tmp_path / "code"
    _pack(packs, "pack", "m3_tasks.py")
    code.mkdir()
    (code / "m3_tasks.py").write_text("")

    with pytest.raises(PackFunctionsError, match="already holds m3_tasks"):
        install_functions(packs, code)


def test_the_command_imports_every_module_and_fails_on_one_that_does_not(tmp_path: Path) -> None:
    packs = tmp_path / "packs"
    _pack(packs, "pack", "pack_functions.py")

    done = subprocess.run(
        [sys.executable, "-m", "m3_worker_basic.packs", str(packs), str(tmp_path / "ok")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout == "functions: pack_functions\n"

    (packs / "pack" / "functions" / "pack_broken.py").write_text("import no_such_module\n")
    failed = subprocess.run(
        [sys.executable, "-m", "m3_worker_basic.packs", str(packs), str(tmp_path / "broken")],
        capture_output=True,
        text=True,
    )
    assert failed.returncode != 0
    assert "no_such_module" in failed.stderr
