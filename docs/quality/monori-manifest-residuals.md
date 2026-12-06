# Monori manifest findings: residual decisions

The offline manifest audit reports forty-two blocking findings across the five
rendered workloads of the `monori` release (`deploy/argocd/apps/monori.yaml`,
source `charts/monori`): the `monori` front Deployment, the `monori-back` and
`monori-sync` Deployments, the `monori-schema` PreSync Job, and the
`monori-sync-image-cache` Job, plus two one-shot Job TTL findings listed below.
This note is a source/render review only. No
workload contract, credential transport, data mount, or sync-gate behavior was
changed to produce it, and no finding is suppressed, waived, or claimed green.

Per-workload counts, re-derived from the current gate report for
`deploy/argocd/apps/monori.yaml` with the deployed `deploy/monori/values.yaml`
(which sets `postgresEnabled: true`, so the SQLite `require-existing-back` gate is
not part of the deployed render): `monori` 7, `monori-back` 11, `monori-sync` 11,
`monori-schema` 9, `monori-sync-image-cache` 4 — 42 total, which is what the
breakdown below sums to. The gate itself reports 44 findings for this release at
the chart default values, because its render also carries the two alternative
SQLite `require-existing-back` init-container findings
(`no-read-only-root-fs`, `run-as-non-root`); those two are excluded below as
non-deployed paths, and the arithmetic in this note uses 42.

The `default-service-account` findings are closed: the release now renders a
dedicated `monori` ServiceAccount with `automountServiceAccountToken: false`, and
the `monori`, `monori-back` and `monori-sync` Pod specs name it and disable
automount themselves (`tests/fast/test_monori_service_account.py`). The per-workload
counts above already exclude those three.

Both splits are per finding, not per workload, so a workload may contribute more
than one finding to the same rule. That is why a rule can outcount the five
workloads: `run-as-non-root` is 7 because `monori-back` and `monori-sync` each
carry two (an app container plus its handoff-gate init container), and
`no-read-only-root-fs` is 6 for the same reason: `require-monori-ledger` in
`monori-back` and `require-existing-sync` in `monori-sync` are each a second
container in a Pod that already has one flagged app container. Both totals are
re-derivable from the two tables below without assuming that an unprinted count
means 1, which is exactly the ambiguity the first version of this note had. The
per-workload matrix lists each workload's rules with explicit counts; the
cross-check table repeats the same 45 findings tallied the other way, per rule and
per workload, with zeros printed so no cell is inferred:

| workload | findings | rules |
| --- | --- | --- |
| `monori` | 7 | `no-liveness-probe` 1, `no-read-only-root-fs` 1, `no-readiness-probe` 1, `non-isolated-pod` 1, `run-as-non-root` 1, `unset-cpu-requirements` 1, `unset-memory-requirements` 1 |
| `monori-back` | 11 | `no-liveness-probe` 1, `no-read-only-root-fs` 2, `non-isolated-pod` 1, `read-secret-from-env-var` 1, `run-as-non-root` 2, `unset-cpu-requirements` 2, `unset-memory-requirements` 2 |
| `monori-sync` | 11 | `no-liveness-probe` 1, `no-read-only-root-fs` 2, `no-readiness-probe` 1, `non-isolated-pod` 1, `run-as-non-root` 2, `unset-cpu-requirements` 2, `unset-memory-requirements` 2 |
| `monori-schema` | 9 | `env-value-from` 1, `no-liveness-probe` 1, `no-read-only-root-fs` 1, `no-readiness-probe` 1, `non-isolated-pod` 1, `read-secret-from-env-var` 1, `run-as-non-root` 1, `unset-cpu-requirements` 1, `unset-memory-requirements` 1 |
| `monori-sync-image-cache` | 4 | `no-liveness-probe` 1, `no-readiness-probe` 1, `non-isolated-pod` 1, `run-as-non-root` 1 |

The matrix is re-derivable without assuming that an unprinted count means 1,
which is the only way the earlier prose form could be read one short. The same 42
findings, tallied per rule and per workload:

| rule | monori | monori-back | monori-sync | monori-schema | monori-sync-image-cache | total |
| --- | --- | --- | --- | --- | --- | --- |
| `run-as-non-root` | 1 | 2 | 2 | 1 | 1 | 7 |
| `no-read-only-root-fs` | 1 | 2 | 2 | 1 | 0 | 6 |
| `unset-cpu-requirements` | 1 | 2 | 2 | 1 | 0 | 6 |
| `unset-memory-requirements` | 1 | 2 | 2 | 1 | 0 | 6 |
| `no-liveness-probe` | 1 | 1 | 1 | 1 | 1 | 5 |
| `non-isolated-pod` | 1 | 1 | 1 | 1 | 1 | 5 |
| `no-readiness-probe` | 1 | 0 | 1 | 1 | 1 | 4 |
| `read-secret-from-env-var` | 0 | 1 | 0 | 1 | 0 | 2 |
| `env-value-from` | 0 | 0 | 0 | 1 | 0 | 1 |
| **workload total** | 7 | 11 | 11 | 9 | 4 | **42** |

Column sums give the rule breakdown verbatim, `7 + 6 + 6 + 6 + 5 + 5 + 4 + 2
+ 1 = 42`, and the bottom row gives `7 + 11 + 11 + 9 + 4 = 42`. Zeros are printed
so no cell is ambiguous. At the chart default values the gate reports 44 findings
for this release: the two extra are the non-deployed SQLite `require-existing-back`
findings explained above, and two further ones are
`job-ttl-seconds-after-finished` on `monori-schema` and on
`monori-sync-image-cache`, tracked in the residual section below.

## Findings by rule

`run-as-non-root` ×7, `no-read-only-root-fs` ×6, `unset-cpu-requirements` ×6,
`unset-memory-requirements` ×6, `no-liveness-probe` ×5, `non-isolated-pod` ×5,
`no-readiness-probe` ×4,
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
  requests/limits, so it carries no root-fs or resource finding; the identity
  assertion is the exception and is listed below. It is the model for what a
  hardened monori workload looks like once the evidence for the others exists.
  Its remaining four findings are not a contract to change: `run-as-non-root`
  shares the image-identity blocker below, because the rendered Pod sets no
  `runAsUser`/`runAsNonRoot` and asserts no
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
  checked against the node's allocatable resources. Note also that the deployed
  Pods already carry budgets that are absent from this render: a cluster-wide
  `MutatingAdmissionPolicy` injects them at admission, and the charts are not
  where they belong. See
  `docs/quality/unset-resource-requirements-admission-policy.md`.
- **`no-liveness-probe` and `no-readiness-probe`.** Only `monori-back` carries a
  readiness probe, and only under `postgresEnabled`. Before adding probes to
  `monori` (front) or `monori-sync`, or a liveness probe anywhere, verify each
  image actually serves a meaningful HTTP path on its declared port and define
  failure semantics that do not restart a workload merely because its upstream
  (database or sync peer) is briefly unavailable. Note the probe semantics that
  apply here: the kubelet does not start app-container probes until every init
  container has completed, so while the init gate blocks a Pod no probe runs at
  all and nothing restarts; once the app container is running, a failing
  readiness probe only removes its Pod from Service endpoints, and only a
  failing liveness probe restarts the container. A liveness probe aimed at an
  upstream-dependent path is therefore the risky change, because it can restart
  a Pod whose upstream is briefly unavailable.
- **`default-service-account` (`monori`, `monori-back`, `monori-sync`) — closed
  offline.** The release now renders its own `monori` ServiceAccount with
  `automountServiceAccountToken: false`, and the three Deployments name it and set
  `automountServiceAccountToken: false` on the Pod, so no API token is projected at
  all and the render still creates no Role, RoleBinding, ClusterRole or
  ClusterRoleBinding (`tests/fast/test_monori_service_account.py` asserts the account,
  the absence of those kinds, and that the handoff gates, mounts and node placement
  are untouched). With automount disabled there is no credential these workloads
  could use for in-cluster API calls, so the former "confirm no in-cluster API
  calls" blocker no longer gates this change; a disposable boot-and-serve check
  remains appropriate at rollout time, as for any chart change.
- **`non-isolated-pod`.** The release ships no NetworkPolicy, so every pod is
  non-isolated. Do not add a default-deny or guessed-peer policy. A reviewed
  policy needs the real peer matrix — Traefik ingress to the Services, back→sync
  on 8010, sync/back→Postgres on the `pg-common` path, OIDC issuer egress, and
  DNS — plus positive/negative tests in a disposable environment.
- **`read-secret-from-env-var` and `env-value-from`.** Covered by the credential
  transport contract above: keep the `envFrom`/`secretKeyRef` behavior until the
  application and secret owners demonstrate supported file delivery, rotation,
  and restart. No secret values belong in this repository.
- **`job-ttl-seconds-after-finished` (`monori-schema`,
  `monori-sync-image-cache`).** Neither standalone Job sets
  `ttlSecondsAfterFinished`. Both are Argo `PreSync` hooks with
  `BeforeHookCreation,HookSucceeded` deletion policies, so a successful run of
  either is deleted by the hook policy and no TTL is needed for it; what a TTL
  still governs is a finished Job whose hook policy did not delete it, chiefly a
  failed run, which would otherwise persist indefinitely. These are the only
  two findings on this release that a mechanical template edit does resolve, and
  they are tracked for resolution in the dedicated one-shot Job TTL PR rather
  than here: this note stays docs-only, that PR owns the template change and its
  test, and counting one finding in two PRs would overstate the resolved total.
  Both findings remain open and both Jobs still render without a TTL on this
  branch, so the gate flags both here.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (image UID and writable paths,
probe endpoints and failure semantics, measured resource floors, ServiceAccount
non-use, or network allow/deny). The data handoff and ledger init gates must
pass in every such check. No production rollout or cluster operation is part of
this review.
