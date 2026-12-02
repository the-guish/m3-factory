# multi-review's worker without an agent, on the queue multi-review-functions: neorc's worker with
# the executables of executables/, which plan the reviewers, collect their reviews and write the
# report, and the Python handlers of handlers/, which read CI on GitHub for the flow ci_fix. Its
# build.sh builds it, with this folder as its context.
FROM m3-worker-basic
COPY executables/ /app/neorc-code/executables/
COPY handlers/ /app/neorc-code/
