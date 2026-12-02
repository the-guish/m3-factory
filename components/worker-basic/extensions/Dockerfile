# The functions worker of the extensions' packs: m3-worker-basic, with every <pack>/functions/ of
# a folder of packs, which the build context `extensions` holds (docs/architecture/extensions.md,
# "The functions worker"). One worker runs every pack's Python tasks, on the queue m3-functions.
# BASE is the image it starts from: m3-worker-basic, or a deployment's own, which adds what every
# pack's functions share, such as a Python package. Build it from this folder:
#
#     docker build -f components/worker-basic/extensions/Dockerfile \
#         --build-arg BASE=m3-worker-basic --build-context extensions=extensions/packs \
#         -t m3-functions-worker components/worker-basic/extensions
#
# Each module of a pack's functions/ lands at the root of the code location, where a flow names
# its handlers as module:function. m3_worker_basic.packs refuses a module that two packs hold,
# and imports each one: a wrong module fails the build, rather than a task.
ARG BASE=m3-worker-basic

# The packs of the extensions: none, unless the build context `extensions` replaces this stage.
FROM scratch AS extensions

# Each pack's functions/ alone: its flows, runners and screens belong to other images.
FROM ${BASE} AS functions
USER root
COPY --from=extensions / /packs
RUN ["/app/.venv/bin/python", "-m", "m3_worker_basic.packs", "/packs", "/out"]

FROM ${BASE}
COPY --from=functions /out/ /app/neorc-code/
ENV M3_NEORC_QUEUE=m3-functions
# 50 tasks at once: a pack's function is light, and a long one, such as ci_fix's wait for CI,
# mostly waits. A command of `m3-worker-basic --concurrency <n>` changes it.
CMD ["m3-worker-basic", "--concurrency", "50"]
