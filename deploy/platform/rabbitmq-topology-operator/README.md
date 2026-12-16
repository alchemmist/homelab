# Upstream operator release

`release.manifest` is the unmodified [official release asset](https://github.com/rabbitmq/messaging-topology-operator/releases/download/v1.20.6/messaging-topology-operator-with-certmanager.yaml).
SHA-256: `1c58de4f838fe49a156cd67b3c6f00ecb2782eef4f6fa9cf95f664fc19f4164f`.
Keep this input local so Argo and the offline entrance inventory render identical resources. Review RBAC, webhooks, image references, licensing and CRD compatibility before replacing the asset. Rebuild with `kubectl kustomize .`. The digest records the downloaded bytes, not independent provenance.
