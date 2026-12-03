# Rancher chart 2.15.3

Upstream: https://releases.rancher.com/server-charts/stable/rancher-2.15.3.tgz
UPSTREAM-SHA256.json records every original packaged file. All packaged scripts,
templates and README retained. No standalone license file shipped in that chart;
upstream licensing is not changed here. The optional Pod hostAliases extension is retired; only scoped
namespace fields on resource metadata remain. Render with actual kube1.36.5; do not
bypass upstream kubeVersion. No bootstrap/user/AuthConfig/TLS changes.
