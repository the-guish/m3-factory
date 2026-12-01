#!/bin/sh
# Builds the image of this worker, and tags the image that IMAGE names.
#
#     IMAGE=registry.example/m3-ext-multi-review-functions:1.0 ./build.sh
#
# The packs' build.sh (../../../build.sh) calls it, with IMAGE set, after m3-factory's base
# images. M3_BUILD_ARGS holds more arguments for docker build, such as --platform.
set -eu

cd "$(dirname -- "$0")"
# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build ${M3_BUILD_ARGS:-} --tag "${IMAGE:-m3-ext-multi-review-functions}" .
