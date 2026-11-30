#!/bin/sh
# Builds every image of a folder of extension packs: the images that the local Compose project
# runs are the images a deployment runs (docs/architecture/extensions.md, "Images").
#
#     ./build.sh                    build them, as m3-ext-<queue> and m3-console-extensions
#     ./build.sh --with-neorc       and neorc's image of examples/docker, to run them locally
#     ./build.sh --push             and push the packs' images, with M3_IMAGE_PREFIX
#
# Copy it beside your own packs, and adapt it. It builds, in order:
#
# 1. m3-factory's base images, from the checkout in M3_FACTORY_DIR: m3-worker, m3-worker-neorc
#    and m3-worker-basic, which the workers' Dockerfiles start FROM.
# 2. The console, with the screens of every pack's ui/, as <prefix>m3-console-extensions.
# 3. Each worker, with its own workers/<queue>/build.sh, as <prefix>m3-ext-<queue>.
#
# Variables:
#
#     M3_FACTORY_DIR      the checkout of m3-factory; this folder's ../.. by default
#     M3_IMAGE_PREFIX     put before each image's name, such as registry.example/team/
#     M3_IMAGE_TAG        each image's tag, latest by default
#     M3_BUILD_ARGS       more arguments for docker build, such as --platform linux/amd64
#
# scripts/extensions-compose.py names the same images, from the same variables.
set -eu

packs=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
m3=$(CDPATH= cd -- "${M3_FACTORY_DIR:-$packs/../..}" && pwd)
prefix=${M3_IMAGE_PREFIX:-}
tag=${M3_IMAGE_TAG:-latest}
with_neorc=0
push=0
for argument in "$@"; do
    case $argument in
    --with-neorc) with_neorc=1 ;;
    --push) push=1 ;;
    *) echo "build.sh: unknown argument $argument" >&2; exit 2 ;;
    esac
done

build() {
    printf '== %s\n' "$1"
    shift
    # shellcheck disable=SC2086  # the extra arguments split on purpose
    docker build --quiet ${M3_BUILD_ARGS:-} "$@" >/dev/null
}

built=""

build 'm3-factory: m3-worker' -f "$m3/components/worker/Dockerfile" -t m3-worker "$m3"
build 'm3-factory: m3-worker-neorc' -f "$m3/components/worker-neorc/Dockerfile" \
    -t m3-worker-neorc "$m3"
build 'm3-factory: m3-worker-basic' -f "$m3/components/worker-basic/Dockerfile" \
    -t m3-worker-basic "$m3"
if [ "$with_neorc" = 1 ]; then
    build 'neorc, for examples/docker' -f "$m3/examples/docker/neorc/Dockerfile" -t m3-neorc "$m3"
fi

console="${prefix}m3-console-extensions:$tag"
build "the console, with the packs' screens: $console" -f "$m3/components/console/Dockerfile" \
    --build-context "extensions=$packs" -t "$console" "$m3"
built="$console"

for script in "$packs"/*/workers/*/build.sh; do
    [ -f "$script" ] || continue
    queue=$(basename "$(dirname "$script")")
    image="${prefix}m3-ext-$queue:$tag"
    printf '== the worker of %s: %s\n' "$queue" "$image"
    IMAGE=$image sh "$script"
    built="$built $image"
done

if [ "$push" = 1 ]; then
    for image in $built; do
        printf '== push %s\n' "$image"
        docker push --quiet "$image"
    done
fi
printf '\nbuilt:%s\n' "$(printf ' %s' $built)"
