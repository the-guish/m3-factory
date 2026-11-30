"""m3-worker-basic: neorc's worker, on a queue of an extension's, with no agent.

Its tasks are the executables and the Python handlers of the image's code location
(docs/architecture/extensions.md). The neorc worker of the code tasks, m3-worker-neorc, starts
with the same command.
"""

from m3_worker_basic.__main__ import DEFAULT_CODE_LOCATION, command

__all__ = ["DEFAULT_CODE_LOCATION", "command"]
