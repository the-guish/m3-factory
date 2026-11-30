#!/bin/sh
# Builds every image of a folder of extension packs, packs/, and tags each under a known name.
# The images that the local Compose project runs are the images a deployment runs: the
# deployment's own pipeline pushes them to its registry (docs/architecture/extensions.md,
# "Images").
#
#     ./build.sh
#
# Copy it beside your own packs, and adapt it. It builds, in order:
#
# 1. m3-factory's base images, from the checkout in M3_FACTORY_DIR: m3-worker, m3-worker-neorc
#    and m3-worker-basic, which the workers' Dockerfiles start FROM.
# 2. m3-neorc, neorc's manager and scheduler for the local Compose project, compose.yaml.
#    A deployment runs neorc as neorc's own documentation says, so this image stays local.
# 3. The code worker: the deployment's own, with code-worker/build.sh, as m3-code-worker-own; then
#    every pack's runners/ on top of it, with m3-factory's components/worker-neorc/extensions,
#    as <prefix>m3-code-worker:<tag>: the one code worker of the deployment.
# 4. The console, with the screens of every pack's ui/, as <prefix>m3-console-extensions:<tag>.
# 5. Each worker of the packs, with its own packs/<pack>/workers/<queue>/build.sh, as
#    <prefix>m3-ext-<queue>:<tag>.
#
# It prints the images of the packs last: the ones a deployment pushes and runs.
#
# Variables:
#
#     M3_FACTORY_DIR      the checkout of m3-factory; this folder's ../.. by default
#     M3_IMAGE_PREFIX     put before each image's name, such as registry.example/team/
#     M3_IMAGE_TAG        each image's tag, latest by default
#     M3_BUILD_ARGS       more arguments for docker build, such as --platform linux/amd64
#
# compose.yaml runs the same images, by the same variables.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
packs=$here/packs
m3=$(CDPATH= cd -- "${M3_FACTORY_DIR:-$here/../..}" && pwd)
prefix=${M3_IMAGE_PREFIX:-}
tag=${M3_IMAGE_TAG:-latest}

build() {
    printf '== %s\n' "$1"
    shift
    # shellcheck disable=SC2086  # the extra arguments split on purpose
    docker build --quiet ${M3_BUILD_ARGS:-} "$@" >/dev/null
}

build 'm3-factory: m3-worker' -f "$m3/components/worker/Dockerfile" -t m3-worker "$m3"
build 'm3-factory: m3-worker-neorc' -f "$m3/components/worker-neorc/Dockerfile" \
    -t m3-worker-neorc "$m3"
build 'm3-factory: m3-worker-basic' -f "$m3/components/worker-basic/Dockerfile" \
    -t m3-worker-basic "$m3"
build 'neorc, for the local Compose project' -f "$m3/examples/docker/neorc/Dockerfile" \
    -t m3-neorc "$m3"

printf "== the deployment's code worker: m3-code-worker-own\n"
IMAGE=m3-code-worker-own sh "$here/code-worker/build.sh"
code_worker="${prefix}m3-code-worker:$tag"
build "the code worker, with the packs' runners: $code_worker" \
    -f "$m3/components/worker-neorc/extensions/Dockerfile" --build-arg BASE=m3-code-worker-own \
    --build-context "extensions=$packs" -t "$code_worker" "$m3/components/worker-neorc/extensions"

console="${prefix}m3-console-extensions:$tag"
build "the console, with the packs' screens: $console" -f "$m3/components/console/Dockerfile" \
    --build-context "extensions=$packs" -t "$console" "$m3"
built="$code_worker $console"

for script in "$packs"/*/workers/*/build.sh; do
    [ -f "$script" ] || continue
    queue=$(basename "$(dirname "$script")")
    image="${prefix}m3-ext-$queue:$tag"
    printf '== the worker of %s: %s\n' "$queue" "$image"
    IMAGE=$image sh "$script"
    built="$built $image"
done

printf "\nThe packs' images:\n"
for image in $built; do
    printf '  %s\n' "$image"
done
