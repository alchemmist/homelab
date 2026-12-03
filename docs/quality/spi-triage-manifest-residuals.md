# SPI Triage manifest findings: residual decisions

The offline manifest audit reports sixteen blocking findings for the rendered
`spi-triage` release (`deploy/argocd/apps/spi-triage.yaml`, source
`charts/spi-triage`): seven on the `spi-triage` worker Deployment, eight on the
`spi-github-broker` CronJob, and one `access-to-secrets` finding on the
`spi-github-token-writer` Role. This note is a source/render review only. No
credential transport, RBAC rule, data gate, or broker contract was changed to
produce it, and no finding is suppressed, waived, or claimed green.

## Findings by workload

- **`spi-triage` worker (7):** `no-read-only-root-fs` ×2,
  `unset-cpu-requirements` ×2, `unset-memory-requirements` ×2,
  `read-secret-from-env-var` ×1 (the `env-value-from` finding on this workload
  is the `BOT_INTERNAL_TOKEN` `secretKeyRef`).
- **`spi-github-broker` CronJob (8):** `env-value-from` ×2,
  `read-secret-from-env-var` ×2, `no-liveness-probe`, `no-readiness-probe`,
  `non-isolated-pod`, and the pod-level identity inputs.
- **`spi-github-token-writer` Role (1):** `access-to-secrets`.

## Contracts this review preserves

- **Already-hardened surfaces.** The worker main container is non-root (UID
  1000, seccomp `RuntimeDefault`) with a read-only root filesystem, dropped
  capabilities, HTTP readiness/liveness on `/healthz`, and explicit resource
  bounds. The queue-UI Deployment is similarly hardened with `RuntimeDefault`
  seccomp, automount disabled, probes, and its own NetworkPolicy. No change is
  needed on those containers.
- **Data and bot-base init gates.** `require-existing-spi` asserts the exact
  Postgres or SQLite job-database state before the worker starts, and
  `retarget-bot` rewrites the Telegram delivery base URL only after asserting
  the expected source shape. Both fail closed. They are deliberate and are not
  lint targets.
- **Scoped GitHub broker RBAC.** `spi-github-token-writer` grants exactly
  `patch` on the single `spi-github-installation` Secret in the broker
  namespace. This is the narrowest possible form of the capability the broker
  exists to provide.
- **Broker placement is deliberate.** The broker CronJob runs under its own
  `spi-github-broker` ServiceAccount in a dedicated broker namespace, separate
  from the worker, with its own affinity so it can use the reviewed proxy/egress
  path there. That is why it carries its own findings instead of inheriting the
  worker's scoped policy: the worker policy also carries a reviewed broad-egress
  allowance (public `:443` with private/link-local ranges excluded) plus pinned
  bot and control-plane endpoints, and neither that allowance nor the worker's
  ingress peer set is the broker's contract. Do not merge the two policies or
  copy the worker's rules to "fix" the broker finding.
- **Worker network policy.** `spi-triage` has a scoped ingress/egress policy
  (n8n/monitoring ingress; Postgres, graphs, RustFS, DNS, and n8n egress). It
  stays as designed.

## Residual decisions — not approved by this change

- **`no-read-only-root-fs` ×2 (worker init containers).** `require-existing-spi`
  runs with a writable root, and `retarget-bot` must write its patched module to
  the `/patch` emptyDir. Before sealing either root, enumerate what each script
  genuinely writes (the bot-base patch target, SQLite/psycopg scratch paths,
  `__pycache__` suppression) and mount explicit writable volumes instead.
  Require a candidate render plus a disposable run where both gates pass with
  sealed roots and an unrelated write fails.
- **`unset-cpu-requirements` and `unset-memory-requirements` ×2 (worker init
  containers).** Obtain measured floors from representative gate runs — the
  ledger check connects to Postgres with a 5-second timeout, which is the
  timing budget any CPU/memory bound must respect — before setting values. Do
  not copy the main container's bounds by assumption.
- **`read-secret-from-env-var` and `env-value-from` (worker and broker).** The
  worker consumes the general env Secret and `spi-triage-postgres` through
  `envFrom`, and `BOT_INTERNAL_TOKEN` through a `secretKeyRef`; the broker
  consumes the GitHub app ID and private key through `secretKeyRef` (already
  file-mounted for the token itself via `/github/token`). Keep these transports
  until each application is shown to support file-based delivery with proven
  rotation and restart behavior. Several credentials are already delivered as
  read-only Secret volumes, which is the migration target; do not inline or
  expose any value to clear a lint rule.
- **`no-liveness-probe` and `no-readiness-probe` (broker CronJob).** The broker
  is a short-lived batch Job (120-second deadline, bounded backoff) whose
  success is defined by the patched installation token, not by a serving
  endpoint. Adding synthetic probes would add restart semantics without a real
  readiness signal. Define what a failed broker run means (stale token versus
  dead process) before adding any probe.
- **`non-isolated-pod` (broker CronJob).** The broker has no NetworkPolicy of
  its own, yet it needs GitHub API egress and the API-server write path it
  exists for (which a NetworkPolicy cannot express). A scoped broker policy
  needs its real GitHub egress endpoints measured from the broker's own node,
  the API-server path documented as out-of-band, and positive/negative tests
  proving token renewal still succeeds; do not guess a deny-all and do not
  borrow the worker's allowance.
- **`access-to-secrets` (`spi-github-token-writer` Role).** The rule flags any
  Secret write capability. This Role is already minimally scoped (single
  resource name, single verb, namespace-local). Closing the finding means an
  owner decision that the broker's token-renewal model is the accepted pattern
  — not broadening or removing the grant.
- **Pod identity for the broker and worker.** Both already assert numeric
  non-root UIDs; the chart deliberately does not add `runAsNonRoot`-er or
  stricter identity than the images support. Any tightening needs the pinned
  image's supported UID range and a disposable restart check.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (init-gate runs with sealed
roots and measured bounds, credential-file support and rotation, broker failure
semantics, or network allow/deny). The `require-existing-spi` and `retarget-bot`
gates must pass in every such check. No production rollout or cluster operation
is part of this review.
