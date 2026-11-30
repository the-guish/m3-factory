#!/bin/sh
# Builds the image of this worker. Copy it into a worker's folder of your own, and adapt it: it
# may build the image any way, as long as it tags the image that IMAGE names.
#
#     IMAGE=registry.example/m3-ext-sec-triage-functions:1.0 ./build.sh
#
# The packs' build.sh (../../../build.sh) calls it, with IMAGE set, after m3-factory's base
# images. M3_BUILD_ARGS holds more arguments for docker build, such as --platform.
set -eu

cd "$(dirname -- "$0")"
# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build ${M3_BUILD_ARGS:-} --tag "${IMAGE:-m3-ext-sec-triage-functions}" .
