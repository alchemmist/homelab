# Schoolbot manifest findings: residual decisions

The offline manifest audit reports fourteen blocking findings for the rendered
`schoolbot` release (`deploy/argocd/apps/schoolbot.yaml`, source
`charts/schoolbot`): the `schoolbot` Deployment and its Service, Ingress and
attachments PVC. This note is a source/render review only. No credential transport,
database connection, network access, pod identity, or storage behavior was changed to
produce it, and no finding is suppressed, waived, or claimed green.

The rendered container is a single `schoolbot` container that already carries
startup, readiness and liveness probes on `/api/health`, a pinned non-root pod
identity (`runAsNonRoot: true`, `runAsUser: 10001`, `runAsGroup`/`fsGroup` 10001), an
explicit CPU/memory request set, and per-key `secretKeyRef` credentials from the
externally owned `schoolbot-env` Secret. Those contracts are rendered facts, are
intentional, and are not lint targets.

Per-rule counts, re-derived from the current gate report for
`deploy/argocd/apps/schoolbot.yaml`: `env-value-from` 6, `read-secret-from-env-var` 6,
`no-read-only-root-fs` 1, `non-isolated-pod` 1 — 14 total.

Three findings are closed by this change:

- **`default-service-account` — closed offline.** The chart declared no
  ServiceAccount, so the Pod ran with the namespace `default` account and whatever
  token automount that account happens to have. Every input in this chart is a
  `secretKeyRef` credential or the attachments PVC, and the only outbound calls are
  HTTPS (the Russian CA bundle) and PostgreSQL, so the release now renders its own
  `schoolbot` ServiceAccount with `automountServiceAccountToken: false` and the Pod
  names it and disables automount itself. No token is projected and the render still
  creates no Role, RoleBinding, ClusterRole or ClusterRoleBinding
  (`tests/fast/test_zero_rbac_workload_accounts.py` asserts the account, the absence of
  those kinds, and that probes, pinned identity, mounts and placement are untouched).
  With automount disabled there is no credential this workload could use for
  in-cluster API calls, so no prior runtime confirmation gates the change; a
  disposable boot-and-serve check remains appropriate at rollout time.
- **`use-namespace` (2 occurrences, both closed) — closed offline.** The Deployment,
  Service, Ingress and PVC rendered no `metadata.namespace`, so their placement was
  only implied by the Argo CD destination. All four objects now set it explicitly from
  the release namespace. This is a literal, same-value pin for the deployed release
  (`deploy/argocd/apps/schoolbot.yaml` targets `namespace: schoolbot`) and is also what
  makes the kube-linter cross-object resolver able to see the new ServiceAccount in the
  same namespace as its consumer.

## Residual decisions — not approved by this change

- **`read-secret-from-env-var` ×6 and `env-value-from` ×6.** `DATABASE_USERNAME`,
  `DATABASE_PASSWORD`, `APP_MASTER_KEY`, `SESSION_SECRET`, `ADMIN_USERNAME` and
  `ADMIN_PASSWORD` arrive as `secretKeyRef` environment entries, and `DATABASE_URL` is
  assembled in the template from two of them plus the host, port and database name.
  Keep this transport until the image is shown to accept a file-based credential,
  including its config resolution, `$(VAR)` expansion replacement and reload/restart
  behavior, and until the Secret owner demonstrates supported delivery and rotation.
  The `DATABASE_URL` construction is load-bearing: the chart comments record that the
  entrypoint passes this DSN to `asyncpg.connect` and that the image rewrites `sslmode`
  to `ssl`, so no value may be reordered or inlined to satisfy a lint rule. No secret
  value belongs in this repository.
- **`no-read-only-root-fs`.** Before setting `readOnlyRootFilesystem`, establish every
  writable path the process actually needs beyond the mounted `/data/attachments`
  (temporary, cache, and any startup-generated file) and add explicit writable volumes
  for them, proven for the exact pinned image. Require a candidate render plus a
  disposable positive/negative write and restart check. No mount is added speculatively.
- **`non-isolated-pod`.** The release ships no NetworkPolicy, so the Pod is
  non-isolated. Do not add a default-deny or guessed-peer policy. A reviewed policy
  needs the actual ingress source as the CNI observes it — not the `schoolbot` Service,
  which is the destination of the proxied request — plus the PostgreSQL egress, DNS and
  the HTTPS egress the Russian CA bundle implies, with positive and negative tests.
