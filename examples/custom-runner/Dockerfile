# A neorc worker with a runner of one's own, on the queue acme. Build m3-worker and
# m3-worker-neorc first (components/worker-neorc/README.md), then this one, from the
# repository's root:
#
#     docker build -f examples/custom-runner/Dockerfile -t acme-worker .
ARG WORKER_NEORC_IMAGE=m3-worker-neorc
FROM ${WORKER_NEORC_IMAGE}
# The runner: a module on the import path. A package of its own would `uv pip install` instead.
COPY examples/custom-runner/runners /app/runners
ENV PYTHONPATH=/app/runners
# The handler joins m3-factory's own in the code location.
COPY examples/custom-runner/neorc-code/acme_tasks.py /app/neorc-code/acme_tasks.py
# This worker serves the example's queue. Its caller's role needs neorc/queues/acme:work.
ENV M3_NEORC_QUEUE=acme
