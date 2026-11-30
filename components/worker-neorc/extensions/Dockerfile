# The runners of the extensions' packs, on top of a code worker: each <pack>/runners/ of a folder
# of packs, which the build context `extensions` holds (docs/architecture/extensions.md, "The
# code worker"). BASE is the code worker it starts from: m3-worker-neorc, or a deployment's own,
# which adds what every pack shares. Build it from this folder:
#
#     docker build -f components/worker-neorc/extensions/Dockerfile \
#         --build-arg BASE=m3-worker-neorc --build-context extensions=extensions/packs \
#         -t m3-code-worker components/worker-neorc/extensions
#
# Each pack's runners/runners.toml lists its runners. The worker reads them at start, from
# M3_RUNNER_PACKS, beside the built-in ones and the M3_RUNNERS of BASE.
ARG BASE=m3-worker-neorc

# The packs of the extensions: none, unless the build context `extensions` replaces this stage.
FROM scratch AS extensions

# Each pack's runners/ alone: its flows, screens and workers belong to other images.
FROM ${BASE} AS runners
USER root
COPY --from=extensions / /packs
RUN mkdir -p /out && for runners in /packs/*/runners; do \
        [ -d "$runners" ] || continue; \
        pack=$(basename "$(dirname "$runners")"); \
        mkdir -p "/out/$pack" && cp -R "$runners" "/out/$pack/runners"; \
    done

FROM ${BASE}
COPY --from=runners /out /app/packs
ENV M3_RUNNER_PACKS=/app/packs
# Refuses a wrong runners.toml, a name two runners offer, a module two packs hold, now rather
# than at the first task. It prints the runners the image offers.
RUN ["/app/.venv/bin/python", "-c", "from m3_worker_neorc import runner_names; print('runners:', *sorted(runner_names()))"]
