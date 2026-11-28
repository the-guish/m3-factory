# OpenShell's supervisor, with the local CA among its roots. The supervisor of a sandbox ends the
# sandbox's TLS and calls cred-proxy itself, and trusts the roots of its own image alone.
# make-certs.sh builds the image, with the CA's folder as its context.
#
# OPENSHELL_VERSION is the version of the gateway's image in compose.yaml.

ARG OPENSHELL_VERSION=0.1.2

FROM ghcr.io/nvidia/openshell/supervisor:${OPENSHELL_VERSION} AS supervisor

FROM alpine:3.22 AS roots
COPY --from=supervisor /etc/ssl/certs/ca-certificates.crt /roots.crt
COPY ca.crt /ca.crt
RUN cat /ca.crt >> /roots.crt

FROM supervisor
COPY --from=roots /roots.crt /etc/ssl/certs/ca-certificates.crt
