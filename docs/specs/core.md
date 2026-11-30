All the base images and versions are vendor agnostic, they should not reference AWS, GCP, Azure or any cloud provider.

neorc runs m3-factory's tasks: its manager holds the flows and their runs, and the neorc worker runs each task with m3-factory's runner. m3-factory holds no queue service of its own.

The worker keeps its ports (`TaskApi`, `TaskSource`, `Runner`) and its own loop, so the worker runs alone on another queue, such as SQS or Redis, once someone writes that queue's adapters.

The console offers the lists of values of a task (repositories, branches, agents, models), and its backend starts the task as a run of a neorc flow.
