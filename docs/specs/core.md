All the base images and versions are vendor agnostic, they should not reference AWS, GCP, Azure or any cloud provider.

neorc runs m3-factory's tasks: its manager holds the flows and their runs, and the neorc worker runs each task with m3-factory's runner. m3-factory holds no queue service of its own.

The worker keeps its ports (`TaskApi`, `TaskSource`, `Runner`) and its own loop, so the worker runs alone on another queue, such as SQS or Redis, once someone writes that queue's adapters.

A `Task` holds its inputs, its deadline, its `id`, and the `run_id` and the `attempt` of its neorc task. The neorc worker gives a task neorc's id of the task, the id of the flow's run, and neorc's count of its attempts, from 1.

An `Outcome` holds a result or an error, never both, and an optional `usage` beside either one. The `usage` holds what the task's agent used, invocation by invocation: its tokens and the cost that its harness reports. m3-factory collects the usage alone: it keeps no prices and no store of its own.

The console offers the lists of values of a task (repositories, branches, agents, models), and its backend starts the task as a run of a neorc flow.
