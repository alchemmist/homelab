# Monori manifest findings: residual decisions

The offline manifest audit reports forty-five blocking findings across the five
rendered workloads of the `monori` release (`deploy/argocd/apps/monori.yaml`,
source `charts/monori`): the `monori` front Deployment, the `monori-back` and
`monori-sync` Deployments, the `monori-schema` PreSync Job, and the
`monori-sync-image-cache` Job. This note is a source/render review only. No
workload contract, credential transport, data mount, or sync-gate behavior was
changed to produce it, and no finding is suppressed, waived, or claimed green.

Per-workload counts, from the gate report for
`deploy/argocd/apps/monori.yaml`: `monori` 8, `monori-back` 12, `monori-sync` 12,
`monori-schema` 9, `monori-sync-image-cache` 4 — 45 total, which is what the
breakdown below sums to.

Both splits are per finding, not per workload, so a workload may contribute more
than one finding to the same rule. That is why a rule can outcount the five
workloads: `run-as-non-root` is 7 because `monori-back` and `monori-sync` each
carry two (an app container plus its handoff-gate init container), and
`no-read-only-root-fs` is 6 for the same reason: `require-monori-ledger` in
`monori-back` and `require-existing-sync` in `monori-sync` are each a second
container in a Pod that already has one flagged app container. The full
per-workload, per-rule matrix, which is what a reviewer needs in order to
re-derive either total:

| workload | findings | rules |
| --- | --- | --- |
| `monori` | 8 | `default-service-account`, `no-liveness-probe`, `no-read-only-root-fs`, `no-readiness-probe`, `non-isolated-pod`, `run-as-non-root`, `unset-cpu-requirements`, `unset-memory-requirements` |
| `monori-back` | 12 | `default-service-account` 1, `no-liveness-probe` 1, `no-read-only-root-fs` 2, `non-isolated-pod` 1, `read-secret-from-env-var` 1, `run-as-non-root` 2, `unset-cpu-requirements` 2, `unset-memory-requirements` 2 |
| `monori-sync` | 12 | `default-service-account` 1, `no-liveness-probe` 1, `no-read-only-root-fs` 2, `no-readiness-probe` 1, `non-isolated-pod` 1, `run-as-non-root` 2, `unset-cpu-requirements` 2, `unset-memory-requirements` 2 |
| `monori-schema` | 9 | `env-value-from` 1, `no-liveness-probe` 1, `no-read-only-root-fs` 1, `no-readiness-probe` 1, `non-isolated-pod` 1, `read-secret-from-env-var` 1, `run-as-non-root` 1, `unset-cpu-requirements` 1, `unset-memory-requirements` 1 |
| `monori-sync-image-cache` | 4 | `no-liveness-probe`, `no-readiness-probe`, `non-isolated-pod`, `run-as-non-root` |

Summing each rule down that matrix reproduces the breakdown verbatim, and
column totals give `8 + 12 + 12 + 9 + 4 = 45`.

The two `job-ttl-seconds-after-finished` findings on `monori-schema` and
`monori-sync-image-cache` are deliberately absent from the matrix. This note was
first written against `main`, where that release reports 47 findings; a sibling
change adds `ttlSecondsAfterFinished` to both Jobs and this branch is stacked on
it, so the matrix and the 45 total exclude those two and match the gate on this
branch exactly. A reviewer comparing against an unstacked `main` should expect
two extra `job-ttl-seconds-after-finished` rows and nothing else.

## Findings by rule

`run-as-non-root` ×7, `no-read-only-root-fs` ×6, `unset-cpu-requirements` ×6,
`unset-memory-requirements` ×6, `no-liveness-probe` ×5, `non-isolated-pod` ×5,
`no-readiness-probe` ×4, `default-service-account` ×3,
`read-secret-from-env-var` ×2, `env-value-from` ×1.

None is safely fixed by guessing a template value.

## Contracts this review preserves

- **Data handoff gates.** The `require-existing-sync`, `require-monori-ledger`,
  and `require-existing-back` init containers assert a verified data restore or
  an exact Alembic/SQLite ledger state before the app containers start. They are
  deliberate; no finding justifies weakening or removing them.
- **Credential transport.** `monori-back` consumes `{{ .Values.secretName }}`
  and `monori-postgres` through `envFrom`, and OIDC client secret through a
  `secretKeyRef`. The chart's Secret template never renders placeholder data
  over an existing Secret. This transport stays until file-based delivery is
  proven for the application.
- **Sync image-cache Job.** Its `cache` container already sets a read-only root
  filesystem, a non-escalating security context, and explicit small resource
  requests/limits, so it carries no root-fs, identity-assertion or resource
  finding. It is the model for what a hardened monori workload looks like once
  the evidence for the others exists. Its remaining four findings are not a
  contract to change: `run-as-non-root` shares the image-identity blocker below,
  because the rendered Pod sets no `runAsUser`/`runAsNonRoot` and asserts no
  numeric UID (verified: its `cache` container securityContext contains only
  `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true` and
  `capabilities.drop: [ALL]`), and `no-liveness-probe`, `no-readiness-probe` and
  `non-isolated-pod` are expected for a Job that runs to completion and for a
  workload with no reviewed NetworkPolicy. No change is needed there, and no
  finding is claimed green.
- **Schema Job.** It runs as an Argo PreSync hook with
  `hook-delete-policy: BeforeHookCreation,HookSucceeded`, disables ServiceAccount
  token automount, and pins a 240-second deadline. Its remaining findings share
  the image-identity blocker below.

## Residual decisions — not approved by this change

- **`run-as-non-root` and `no-read-only-root-fs` (all five workloads).** The
  three app images render from repository-or-digest values with no numeric UID
  asserted by this chart, and the workloads write `/app/data` (hostPath or PVC
  handoff volumes; `monori-back` also runs the ledger check against it). Before
  sealing a root filesystem or asserting an identity, identify each pinned
  image's effective UID and every path its process writes at runtime, then add
  explicit writable volumes and a candidate render plus disposable
  positive/negative write and restart check per image. No mount or identity is
  added speculatively.
- **`unset-cpu-requirements` and `unset-memory-requirements`.** Requests and
  limits change scheduling and OOM/CPU-throttle behavior on the single pinned
  stateful node. Obtain measured floors from representative sync, ledger-check,
  and page-load runs before setting values; the image-cache Job's small bounds
  are not evidence for the app containers. A change needs a candidate render
  checked against the node's allocatable resources.
- **`no-liveness-probe` and `no-readiness-probe`.** Only `monori-back` carries a
  readiness probe, and only under `postgresEnabled`. Before adding probes to
  `monori` (front) or `monori-sync`, or a liveness probe anywhere, verify each
  image actually serves a meaningful HTTP path on its declared port and define
  failure semantics that do not restart a workload merely because its upstream
  (database or sync peer) is briefly unavailable. A TCP probe on a port that the
  init gate protects would restart pods that are correctly blocked.
- **`default-service-account` (`monori`, `monori-back`, `monori-sync`).** The
  chart declares no ServiceAccount and no `automountServiceAccountToken` for
  these three Deployments (the two Jobs already disable automount). Replace the
  implicit default ServiceAccount and disable automount only after confirming
  the monori front/back/sync processes make no in-cluster API calls; a candidate
  render plus a disposable boot-and-serve check must prove it.
- **`non-isolated-pod`.** The release ships no NetworkPolicy, so every pod is
  non-isolated. Do not add a default-deny or guessed-peer policy. A reviewed
  policy needs the real peer matrix — Traefik ingress to the Services, back→sync
  on 8010, sync/back→Postgres on the `pg-common` path, OIDC issuer egress, and
  DNS — plus positive/negative tests in a disposable environment.
- **`read-secret-from-env-var` and `env-value-from`.** Covered by the credential
  transport contract above: keep the `envFrom`/`secretKeyRef` behavior until the
  application and secret owners demonstrate supported file delivery, rotation,
  and restart. No secret values belong in this repository.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (image UID and writable paths,
probe endpoints and failure semantics, measured resource floors, ServiceAccount
non-use, or network allow/deny). The data handoff and ledger init gates must
pass in every such check. No production rollout or cluster operation is part of
this review.
