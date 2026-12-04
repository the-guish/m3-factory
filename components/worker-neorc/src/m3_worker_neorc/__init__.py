"""m3-worker-neorc: m3-factory's tasks, as neorc's worker runs them.

neorc's worker keeps the leases, the heartbeats and the startup checks. Its handler,
``m3_tasks:code_task`` in ``neorc-code/``, calls ``run_code_task``, which hands the task to the
worker's ``Runner`` (docs/architecture/ports-and-adapters.md, "The neorc worker"). The handler
of a flow of one's own calls ``run_task``, with a runner of its own if it names one ("A runner
of your own").
"""

from m3_worker_neorc.code_task import (
    CODE_TASK_FLOW,
    CODE_TASK_QUEUE,
    CodeTaskFailedError,
    run_code_task,
)
from m3_worker_neorc.review_task import ReviewTaskFailedError, run_review_task
from m3_worker_neorc.runs import (
    RunFailedError,
    RunnerRefusedError,
    close_runner,
    run_outcome,
    run_task,
    runner_names,
    the_runner,
    use_runner,
)

__all__ = [
    "CODE_TASK_FLOW",
    "CODE_TASK_QUEUE",
    "CodeTaskFailedError",
    "ReviewTaskFailedError",
    "RunFailedError",
    "RunnerRefusedError",
    "close_runner",
    "run_code_task",
    "run_outcome",
    "run_review_task",
    "run_task",
    "runner_names",
    "the_runner",
    "use_runner",
]
