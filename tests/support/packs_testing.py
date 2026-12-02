"""The code location of a test's neorc cluster, as the images of examples/extensions hold it.

One code location holds the handlers of both workers: m3-factory's, which the code worker runs,
and every pack's functions/, which the functions worker runs. It is built as the functions
worker's image builds it, with m3_worker_basic.packs.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from m3_worker_basic.packs import install_functions, pack_functions

ROOT = Path(__file__).parents[2]
PACKS = ROOT / "examples" / "extensions" / "packs"

MODULES = ("m3_tasks", *pack_functions(PACKS))
"""The modules of the code location: neorc imports each once a process."""


def code_location(folder: Path) -> Path:
    """A new code location in ``folder``, with m3-factory's handlers and every pack's
    functions."""
    code = folder / "neorc-code"
    shutil.copytree(ROOT / "components" / "worker-neorc" / "neorc-code", code)
    install_functions(PACKS, code)
    forget_modules()
    return code


def forget_modules() -> None:
    """Forget the code location's modules, so the next test's location is imported anew."""
    for module in MODULES:
        sys.modules.pop(module, None)
