# The deployment's own code worker: m3-factory's neorc worker, on the queue m3-code, with what
# every pack and every instance of this deployment shares. Its build.sh builds it, with this
# folder as its context, and the packs' build.sh (../build.sh) then adds each pack's runners on
# top of it, from the pack's own runners/: this image holds none of a pack's.
#
# Here, it adds one runner of the deployment's own, stand-in-agent, which answers any runner's
# question in its schema without a gateway. A deployment adds what all its packs need the same
# way: system packages, certificates, settings, or a runner.
#
# m3-factory's handler of code tasks runs each task on the runner that the task's `runner` input
# names: fabric-openshell, receipt, a runner that M3_RUNNERS lists here, or a pack's. Without
# one, the task runs on M3_RUNNER, the default: "+ Code Task" runs there.
FROM m3-worker-neorc
# The deployment's runners are modules on the import path. A runner in a package of its own
# registers under m3.runners, and is installed with `uv pip install --python /app/.venv/bin/python`.
COPY runners/ /app/runners/
ENV PYTHONPATH=/app/runners \
    M3_RUNNERS=stand-in-agent=stand_in_agent:StandInAgent
