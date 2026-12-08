# Reproducing the projected schemas

The native Kubernetes schemas are unmodified, locked files. For the CRD object
itself and the custom resources, `quality/schemas.lock.json` also records the
exact source, input bytes (SHA-256), GVK and output SHA-256. Do not substitute a
schema catalog's `main` for the installed controller version.

Extract the specified member from the repository's locked Prometheus chart, or
render the indicated cert-manager template with Helm 3.19.0. Rancher's release
is v2.15.2. CNPG chart 0.29.2 packages controller 1.30.2. Use the immutable
raw file URLs in the lock. The Traefik CRD comes from the K3s v1.36.5+k3s1
bundled chart, not from guessing based on a Traefik container tag:
`https://k3s.io/k3s-charts/assets/traefik-crd/traefik-crd-40.1.5+up40.1.0.tgz`
(SHA-256 `749676684b53240c9024578b8e211053d4e6881c3d54dccb66d5308a01bcb489`).
Acquisition is separate from CI. The CloudNativePG `Database` schema is projected from
the raw CRD committed at the operator commit `30cca36d32328a78dc96c51db966ce629d5b72db`
(the same one that owns the locked `Cluster` schema), whose file SHA-256 is recorded in
`ci/quality/schemas.lock.json`; the upstream-generated CRD YAML is not checked in because
it does not follow the repository yamllint style, only its locked projection is, exactly
as for `Cluster`. Render with the pinned Helm 3.19.0, not a newer
major: the projected schema bytes are Helm-version independent, but the rendered CRD
input bytes are not (Helm 4 emits them two bytes longer), so the lock records the
pinned-toolchain `inputSha256` that CI reproduces. Verify the input digest, then run
locally:

```sh
uv run python scripts/quality/project_schema.py INPUT API_VERSION KIND > output.json
```

For `CustomResourceDefinition` pass `--component` with the locked Kubernetes
OpenAPI component. Compare output bytes to the lock. Projection closes structured
objects, preserves dictionary values, recursive references and free-form
extensions, and validates standard ObjectMeta. JSON Schema alone does not run
Kubernetes CEL, defaulting, conversion, or admission webhooks. Native schema,
Helm and lint errors still block; no resource is approved or skipped here.

## Grafana dependency review

The 14.5.0 grafana-community chart release archive has SHA-256
`e243e77eba1bf3078e6adc0979d694c0e00b998e07875cfb7800a7f5fb69c245`.
The unpacked dependency retains the upstream template and file bytes; chart
metadata and default values are YAML-style normalized, not runtime overrides.
The parent values keep the verified 13.2.4-distroless Grafana and 2.14.1 sidecar
images. Do not silently take a Grafana database migration with a chart update.
All 16 release objects were compared with identical Argo inputs: ten chart
version labels changed and upstream no longer attaches the chart version label
to the Grafana pod. The selector, pod spec, RBAC, OIDC/TLS, PVC, dashboards and
renderer are unchanged. The new opt-in repository-sync sidecar is not rendered.

The pinned Kubernetes v1.36 standalone ValidatingAdmissionPolicy schema checks
structure, not every API-server admission constraint. In particular it does not
require `spec.matchConstraints` or enumerate `failurePolicy`, `matchPolicy`, and
validation `reason` values. Offline schema success is not API-server acceptance;
keep the upstream bytes intact rather than patching the receipt locally.
