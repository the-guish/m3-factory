# OpenShell's command line, which imports the provider profile into the gateway. OpenShell
# publishes no image of it, so this one holds the release's own binary, checked by its SHA-256.
# OPENSHELL_VERSION is the version of the gateway's image in compose.yaml.
#
#     docker build -f deploy/compose/openshell/cli.Dockerfile -t m3-openshell-cli deploy/compose/openshell

ARG OPENSHELL_VERSION=0.1.2

FROM alpine:3.22 AS release-amd64
ARG OPENSHELL_VERSION
ADD --checksum=sha256:7eb6917285331a09e3300266a0558616481a5e9927cae2612ea07c4045b6dd6f \
    https://github.com/NVIDIA/OpenShell/releases/download/v${OPENSHELL_VERSION}/openshell-x86_64-unknown-linux-musl.tar.gz \
    /openshell.tar.gz

FROM alpine:3.22 AS release-arm64
ARG OPENSHELL_VERSION
ADD --checksum=sha256:9880c5776688231d5242deb046cdee361734f94901b9123949a0baf29fdadd9e \
    https://github.com/NVIDIA/OpenShell/releases/download/v${OPENSHELL_VERSION}/openshell-aarch64-unknown-linux-musl.tar.gz \
    /openshell.tar.gz

FROM release-${TARGETARCH} AS release
RUN tar -xzf /openshell.tar.gz -C /usr/local/bin openshell

FROM alpine:3.22
COPY --from=release /usr/local/bin/openshell /usr/local/bin/openshell
COPY --chmod=0755 import-profile.sh /usr/local/bin/import-profile
RUN adduser -D -u 10001 m3
USER m3
CMD ["import-profile"]
