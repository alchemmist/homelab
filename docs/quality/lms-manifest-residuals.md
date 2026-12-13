# LMS manifest findings: residual decisions

The offline manifest audit reports eight blocking findings for the rendered `lms`
release (`deploy/argocd/apps/lms.yaml`, source `charts/lms`): the `lms` Deployment and
its Service, Ingress, PVC, Secret, ConfigMap and PrometheusRule. This note is a
source/render review only. No credential transport, database connection, network
access, pod identity, tracing, or storage behavior was changed to produce it, and no
finding is suppressed, waived, or claimed green.

The rendered container is a single `lms` container that already carries a readiness
probe on `/healthz`, an `fsGroup: 10001` pod security context with
`OnRootMismatch`, per-key `secretKeyRef` credentials (`LMS_DATABASE_URL` from
`lms-pg-common`, the OIDC client id and secret from `socrat-authentik-lms`, all read as
file paths for the OTel client material), and an OTLP trace endpoint using the private Service
`https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318/v1/traces`. Those contracts are rendered facts, are intentional, and are not
lint targets.

Per-rule counts, re-derived from the current gate report for
`deploy/argocd/apps/lms.yaml`: `read-secret-from-env-var` 3, `env-value-from` 1,
`no-liveness-probe` 1, `no-read-only-root-fs` 1, `non-isolated-pod` 1,
`run-as-non-root` 1 — 8 total.

`default-service-account` is closed by this change: the chart declared no
ServiceAccount, so the Pod ran with the namespace `default` account and whatever token
automount that account happens to have. Every input in this chart is a mounted Secret
or a `secretKeyRef` credential, and the only outbound calls are PostgreSQL, OIDC and
the OTLP collector, so the release now renders its own `lms` ServiceAccount with
`automountServiceAccountToken: false` and the Pod names it and disables automount
itself. No token is projected and the render still creates no Role, RoleBinding,
ClusterRole or ClusterRoleBinding (`tests/fast/test_zero_rbac_workload_accounts.py` asserts
the account, the absence of those kinds, and that mounts, `fsGroup`, probes and the
credential references are untouched). With automount disabled there is no credential
this workload could use for in-cluster API calls, so no prior runtime confirmation
gates the change; a disposable boot-and-serve check remains appropriate at rollout
time, as for any chart change.

## Residual decisions — not approved by this change

- **`read-secret-from-env-var` ×3 and `env-value-from`.** `LMS_DATABASE_URL`,
  `LMS_OIDC_CLIENT_ID` and `LMS_OIDC_CLIENT_SECRET` arrive as `secretKeyRef`
  environment entries. Keep this transport until the LMS image is shown to accept a
  file-based database and OIDC credential, including its resolution order and reload
  behavior, and until each Secret owner demonstrates supported delivery, rotation and
  restart. The two OIDC references are deliberately `optional: true`, so a change must
  preserve first-boot behavior before Authentik provisions the client. No secret value
  belongs in this repository; do not inline or expose one to clear a lint rule.
- **`run-as-non-root`.** `fsGroup: 10001` is the only asserted identity and it does not
  imply the container's effective UID. Before setting `runAsNonRoot` or a numeric
  `runAsUser`, verify the pinned image's effective UID and that it can serve the app
  port and write the mounted paths under it; the `fsGroupChangePolicy: OnRootMismatch`
  choice assumes that GID owns the volume. Assert identity only from authoritative
  image or runtime evidence for the exact digest, and re-check the PVC ownership on the
  target node afterwards.
- **`no-read-only-root-fs`.** Establish every writable path the process needs beyond the
  mounts the chart already renders (temporary, cache, profiling and OTel buffers) and
  add explicit writable volumes for them, proven for the exact pinned digest. Require a
  candidate render plus a disposable positive/negative write and restart check. No mount
  is added speculatively.
- **`no-liveness-probe`.** The readiness check on `/healthz` exists; the absence is only
  the liveness one. Choose a liveness signal whose failure genuinely distinguishes a dead
  process from an unavailable PostgreSQL or OIDC upstream, otherwise a dependent outage
  restarts the container in a loop. Reuse `/healthz` only after its semantics are proven
  to be process-local; a probe aimed at a dependency-backed path is the risky change.
- **`non-isolated-pod`.** The release ships no NetworkPolicy, so the Pod is
  non-isolated. Do not add a default-deny or guessed-peer policy. A reviewed policy needs
  the actual ingress source as the CNI observes it — not the `lms` Service, which is the
  destination of the proxied request — paired with the PostgreSQL, OIDC and OTLP egress
  plus DNS, with positive and negative tests.
