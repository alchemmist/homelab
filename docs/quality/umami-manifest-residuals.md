# Umami manifest findings: residual decisions

The offline manifest audit reports seven blocking findings for the rendered
`umami` Deployment (`deploy/argocd/apps/umami.yaml`, source `charts/umami`).
This note is a source/render review only. No credential transport, database
connection, network access, pod identity, or storage behavior was changed to
produce it, and no finding is suppressed, waived, or claimed green.

The rendered container is a single `umami` container (pinned image
`ghcr.io/umami-software/umami@sha256:e69d1a79…`) that already carries HTTP
readiness and liveness probes on `/api/heartbeat` (verified against
`helm template umami charts/umami --set publicWeb=true`: `httpGet` on path
`/api/heartbeat`, port `http`, `periodSeconds: 5` and `10` respectively), a
read-only `pg-ca` ConfigMap mount, and an externally provisioned credential
Secret referenced by `envFrom` (`secretName: umami-env`). The probe path is
therefore recorded as what the chart renders today, not as an assumption about
the image: it is a rendered fact, and the closing check listed below only asks
whether those probe *semantics* are still the right readiness contract. The
chart deliberately never renders that Secret
(`charts/umami/templates/secret.yaml`), because Argo CD renders offline
and an empty desired Secret would erase real credentials. Those contracts are
intentional and are not lint targets.

## Findings

The seven remaining findings are: `env-value-from`, `no-read-only-root-fs`,
`non-isolated-pod`, `read-secret-from-env-var`, `run-as-non-root`,
`unset-cpu-requirements`, and `unset-memory-requirements`.
None is safely fixable by guessing a template value.

## Closed by this change

- **`default-service-account`.** The chart declared no ServiceAccount and no
  `automountServiceAccountToken` setting, so the Pod ran with the namespace `default`
  account and whatever token automount that account happens to have. The chart renders
  no `Role`, `RoleBinding`, `ClusterRole` or `ClusterRoleBinding` for Umami and grants it
  nothing, so the former blocker — "the Umami process must first be confirmed to make no
  in-cluster API calls" — no longer gates this change: the release now renders its own
  `umami` ServiceAccount with `automountServiceAccountToken: false`, and the Pod names it
  and disables automount itself, so no API credential exists for the process to use even
  if it tried. `tests/fast/test_zero_rbac_workload_accounts.py` pins the account, the absence
  of those RBAC kinds, and that `envFrom` on `umami-env`, the `pg-ca` mount, both
  `/api/heartbeat` probes and the node pin are untouched. This mirrors the `venice-api`,
  `private-gateway`, `cats` and `monori` fixes. A disposable boot-and-serve check remains
  appropriate at rollout time, as for any chart change.

## Residual decisions — not approved by this change

- **`read-secret-from-env-var` and `env-value-from`:** the database URL arrives
  through `DATABASE_URL` (a `secretKeyRef` to `umami-pg-common`) and the
  remaining configuration arrives through `envFrom` on the externally owned
  `umami-env` Secret. Keep this transport until the Umami image is shown to
  support a file-based credential (including its config resolution and reload
  behavior), and until the secret owner demonstrates supported delivery,
  rotation, and restart. No secret values belong in this repository; do not
  inline or expose them to clear a lint rule.

- **`no-read-only-root-fs`:** before setting `readOnlyRootFilesystem`, establish
  every writable path the Umami node process actually needs at runtime and add
  explicit writable volumes for them. The chart notes a legacy DB `hostPath`
  (`/srv/umami`) still on the pinned node, so the writable surface must be
  proven for the exact pinned image before any root filesystem is sealed.
  Require a candidate render plus a disposable positive/negative write and
  restart check. No mount is added speculatively.

- **`run-as-non-root`:** the pinned image declares its runtime user, not a
  numeric UID asserted by this chart. Before setting `runAsNonRoot` or a numeric
  `runAsUser`, verify the image's effective UID and that it can bind port 3000
  and write the paths above under that UID. Assert the identity only with
  authoritative image/runtime evidence, not by assumption.

- **`unset-cpu-requirements` and `unset-memory-requirements`:** explicit
  requests and limits change runtime scheduling and OOM/CPU-throttling
  behavior. Obtain measured floors from representative Umami traffic before
  setting values; do not copy another workload's numbers. A change needs a
  candidate render checked against the target node's allocatable resources.

- **`non-isolated-pod`:** there is no NetworkPolicy for this workload, so the
  Pod is treated as non-isolated. Do not add a default-deny or guessed-peer
  policy. A reviewed policy needs the actual ingress *source* as that Pod's
  NetworkPolicy implementation observes it, which is not the `umami` Service:
  the Service is the destination of the proxied request, so naming it (or
  Traefik's Service) as a `from` peer would describe the wrong identity and can
  deny legitimate traffic. Establish first which Pod or IP the CNI attributes
  the request to, and whether the proxy path preserves or rewrites the source
  address; then pair it with the Postgres egress on the `pg-common` path, DNS,
  and any telemetry-disabled egress expectations, plus positive/negative tests
  that prove allowed traffic still flows and unrelated traffic is denied.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (startup, DB connection,
credential rotation, writable paths, probe semantics, or network allow/deny).
No production rollout or cluster operation is part of this review.
