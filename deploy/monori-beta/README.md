# Monori PR previews

The protected Kosm controller targets `monori-beta` only. Each eligible same-repository PR gets its own database on `pg-internal`, retains it across updates and requests deletion of the preview and database on the first confirmed closure, merged or not. The Monori preview image bundles the frontend, API and a loopback sync worker. In addition to cluster DNS and PostgreSQL, preview workloads can reach public IPv4 destinations on TCP port 443 for provider APIs and browser sign-in. This is a port rule, not TLS inspection or a domain allowlist: PR code can send data to arbitrary public servers. Use only trusted revisions and test data. The [CIDR exclusions](preview-https.yaml) cover private, shared, loopback, link-local, documentation, benchmarking, multicast and reserved ranges. They are not a complete registry of special-purpose addresses.

Like `isolate-beta`, `preview-https` selects every pod in `monori-beta` with the `platform.kosm.io/service-uid` label. [Admission](admission.yaml) restricts KosmService names in this namespace to numbered Monori previews. The policy does not verify pod ownership: any other pod carrying that label also gets TCP/443 egress. Keep the label exclusive to preview pods here.

The reconciler runs every ten minutes. Anonymous sweeps stop before cleanup if eight full open pages leave discovery incomplete. Six sweeps use at most 54 requests per hour; other clients sharing the IP can still exhaust the quota. The main-only `socrat-beta` Actions environment holds the dedicated Harbor writer. The namespace uses a separate pull-only robot via `beta-harbor-pull`. Rotate both robots before expiry.

Provision `beta-github-pulls-read` in `monori-beta` through the operator secret channel, with key `token` scoped to `alchemmist/monori` and Pull requests: read. Only the reconciler mounts it. Without it, GitHub requests use the shared anonymous quota. Do not copy a personal CLI session or publisher credential.

When the credential is absent, each sweep checks at most one individual
cleanup candidate against the individual pull request endpoint. Backlogs drain over
multiple sweeps. GitHub quota exhaustion during cleanup defers removal and
leaves a warning in the job log. Failure to discover open heads, ordinary
permission errors and Kubernetes errors still fail reconciliation.

## Preview workload evidence

`GET https://monori-rollout-status.kosm.socrat.alchemmist.xyz/status/monori-pr-<number>`
retains `sha`, `argoSync`, `argoHealth` and `ready`. These fields describe controller
state, not browser success. For a healthy, synced and ready service, `workload`
can additionally report:

- `digest`: the digest of the pinned PR image confirmed against every matching
  ready app container's runtime `imageID`. A tag or bare config digest is insufficient.
- `generation`: an opaque fingerprint of service UID and generation plus the sorted
  pod and container identities. Replacements and restarts invalidate earlier evidence.
- `sample`: Unix milliseconds at collection, not request time. The observer refreshes
  every 12 seconds and refuses snapshots older than 35 seconds. Poll for a **new**
  sample after the browser suite. Do not treat repeated reads as fresh observations.

The observer lists pods in `monori-beta` only, selecting the Kosm service UID label.
The selector limits the query, not RBAC: the service account can list all pods in
that namespace. It gets no Secret access, logs, exec or writes. The public response
never includes raw pod identifiers or pod specs. A failed pod lookup, no matching
pods, mixed versions or a terminating replica leave workload evidence unavailable.
Consumers must reject absent or null `workload` for remote E2E, not fall back to `ready`.

After rollout, compare `workload.digest` to the matching Monori `beta-candidate`
artifact and verify the HTTPS preview revision separately. Confirm the runtime's
`imageID` format before enabling enforcement. The snapshot does not test the public
route, application behavior or database ownership. See [Monori #824](https://github.com/alchemmist/monori/issues/824).

## Preview capacity

The reconciler counts retained services toward a ceiling of 14. It defers new
previews at capacity, logs the PR number and retries on a later sweep. Existing
previews still update. Confirmed closure or merge still triggers cleanup; no
preview is removed to make room. A waiting PR may time out in CI.

The namespace quota budgets 16 app pods (320 MiB requested and 1 GiB limit
each), including two surge slots above steady state, plus the 24 MiB request
and 64 MiB limit of the status observer. Concurrent rollouts can wait for
slots. The reconciler sets a deadline on the pod itself as well as the Job so
`NotTerminating` excludes cleanup even at capacity. This is a
namespace budget, not a per-node guarantee or an increase to per-pod limits.
Check `kubectl -n monori-beta describe quota preview-memory` and reconciler
logs when investigating a delayed preview. Revert the change and reconcile
only monori-beta to roll back; verify whether the quota remains before any
separate targeted removal.
