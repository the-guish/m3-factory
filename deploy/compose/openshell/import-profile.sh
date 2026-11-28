#!/bin/sh
# Imports the provider profile of a sandbox's token into the gateway, for every workspace. The
# gateway holds the profiles that it was given alone, and keeps them in its own volume.
#
#     M3_GATEWAY_URL         the gateway's address, such as http://openshell-gateway:17670
#     M3_PROFILE             the profile's file, deploy/openshell/m3-cred-proxy.yaml
#     M3_CRED_PROXY_HOST     the name a sandbox calls cred-proxy by
#     M3_CRED_PROXY_PORT     the port of cred-proxy there
set -eu

# The profile names cred-proxy as a deployment's sandboxes reach it. Here that is the host's
# loopback, under the name that OpenShell gives the gateway's host.
profile=/tmp/m3-cred-proxy.yaml
sed -e "s/^  - host: .*/  - host: $M3_CRED_PROXY_HOST/" \
    -e "s/^    port: .*/    port: $M3_CRED_PROXY_PORT/" "$M3_PROFILE" >"$profile"
id=$(sed -n 's/^id: *//p' "$profile")

openshell() {
    command openshell --gateway-endpoint "$M3_GATEWAY_URL" "$@"
}

# The gateway starts beside this script, and has no health check of its own.
tries=0
until openshell provider profile list --global >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 60 ]; then
        printf 'the gateway at %s did not answer\n' "$M3_GATEWAY_URL" >&2
        openshell provider profile list --global >&2 || true
        exit 1
    fi
    sleep 1
done

openshell provider profile lint -f "$profile"
# A gateway that holds the profile takes it again as an update of the version that it holds. So
# a second `docker compose up` passes here, and brings a changed profile.
held=$(openshell provider profile export "$id" --global 2>/dev/null |
    sed -n 's/^resource_version: *//p')
if [ -n "$held" ]; then
    printf 'resource_version: %s\n' "$held" >>"$profile"
    openshell provider profile update "$id" -f "$profile" --global
else
    openshell provider profile import -f "$profile" --global
fi
printf 'the gateway holds the profile %s, for %s:%s\n' "$id" "$M3_CRED_PROXY_HOST" "$M3_CRED_PROXY_PORT"
