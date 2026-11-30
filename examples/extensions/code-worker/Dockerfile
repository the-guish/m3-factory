# The code worker of this deployment: m3-factory's neorc worker, on the queue m3-code, with
# runners of its own beside the built-in ones. It replaces m3-factory's code worker. Its build.sh
# builds it, with this folder as its context.
#
# m3-factory's handler of code tasks runs each task on the runner that the task's `runner` input
# names: fabric-openshell, receipt, or a runner that M3_RUNNERS lists here. Without one, the
# task runs on M3_RUNNER, the default: "+ Code Task" runs there.
FROM m3-worker-neorc
# The runners of this deployment: modules on the import path. A runner in a package of its own
# registers under m3.runners, and is installed with `uv pip install --python /app/.venv/bin/python`.
COPY runners/ /app/runners/
ENV PYTHONPATH=/app/runners \
    M3_RUNNERS=acme-checked=acme_runner:CheckedCodeRunner
