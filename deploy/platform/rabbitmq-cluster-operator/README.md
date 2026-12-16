# Upstream operator release

`release.manifest` is the unmodified [official release asset](https://github.com/rabbitmq/cluster-operator/releases/download/v2.23.3/cluster-operator.yml).
SHA-256: `3ccd8a7c8a7f319ff21c444f3599829242f3cc1c18ae2dedea170cfcefeb8681`.
Keep this input local so Argo and the offline entrance inventory render identical resources. Review RBAC, webhooks, image references, licensing and CRD compatibility before replacing the asset. Rebuild with `kubectl kustomize .`. The digest records the downloaded bytes, not independent provenance.
