# acme's coding worker, on the queue acme-coder: m3-factory's neorc worker, with acme's runner
# and the handler of acme's code tasks. The extensions' Compose file builds it, with this folder
# as its context.
FROM m3-worker-neorc
# The runner: a module on the import path. A runner in a package of its own registers under
# m3.runners, and is installed with `uv pip install --python /app/.venv/bin/python`.
COPY runners/ /app/runners/
ENV PYTHONPATH=/app/runners
# The handler joins m3-factory's own in the code location.
COPY neorc-code/ /app/neorc-code/
