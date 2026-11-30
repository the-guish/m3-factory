#!/bin/sh
# Builds the deployment's own code worker, before the packs' runners. Adapt it: it may build the
# image any way, as long as it starts FROM m3-worker-neorc and tags the image that IMAGE names.
#
#     IMAGE=m3-code-worker-own ./build.sh
#
# The packs' build.sh (../build.sh) calls it, with IMAGE set, after m3-factory's base images, and
# then builds the code worker that runs FROM it, with every pack's runners/. M3_BUILD_ARGS holds
# more arguments for docker build, such as --platform.
set -eu

cd "$(dirname -- "$0")"
# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build ${M3_BUILD_ARGS:-} --tag "${IMAGE:-m3-code-worker-own}" .
