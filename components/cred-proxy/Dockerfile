# cred-proxy: Envoy, with the configuration of this folder.
#
#     docker build -t m3-cred-proxy components/cred-proxy
#
# The image holds no certificate. A deployment mounts /etc/m3/tls/, as envoy.yaml lists.
FROM envoyproxy/envoy:distroless-v1.40.2

COPY envoy.yaml /etc/envoy/envoy.yaml
COPY lua/ /etc/envoy/lua/

EXPOSE 8443
