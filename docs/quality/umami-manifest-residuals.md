# Umami manifest findings: residual decisions

The offline manifest audit reports eight blocking findings for the rendered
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

The eight findings are: `default-service-account`, `env-value-from`,
`no-read-only-root-fs`, `non-isolated-pod`, `read-secret-from-env-var`,
`run-as-non-root`, `unset-cpu-requirements`, and `unset-memory-requirements`.
None is safely fixable by guessing a template value.

## Residual decisions — not approved by this change

- **`default-service-account`:** the Pod runs with the namespace `default`
  ServiceAccount because the chart declares no ServiceAccount and no
  `automountServiceAccountToken` setting. Unlike `venice-api`, whose chart
  proves it has no Kubernetes API use, the Umami application's runtime need for
  the API is not evidenced by this chart. Replace the implicit default
  ServiceAccount with a release-named one and disable token automount only
  after confirming the Umami process makes no in-cluster API calls; a candidate
  render plus a disposable startup check must prove it still boots and serves.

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
