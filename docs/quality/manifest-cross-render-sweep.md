# Offline cross-render correctness sweep

Second pass over the open manifests lane after the defaults-target namespace
change in `use-namespace-residuals.md` (777 → 762 at `11974025c`). The lane is
still open debt, so `make manifests` exits non-zero both before and after; this
note records what a whole-inventory sweep found and, more usefully, what it
ruled out, so the next pass does not re-derive it.

Method: every target in `ci.quality.charts.targets()` is rendered offline
through the checked harness and inspected as parsed objects. No cluster, no
registry, no secret, no live read. Pinned kube-linter 0.8.3 with
`ci/quality/kube-linter.yaml`, Helm 3.19.0. Nothing here suppresses, waives or
claims green; no rule was disabled and no baseline was edited.

## Ruled out with measurement

Each row is a defect class a reasonable reader would expect to be real. None is.

| check | result | why |
| --- | --- | --- |
| probe `port` names not declared by the container | **0** | every named probe port resolves to a declared port |
| numeric probe port outside `containerPort` | **0** | same, first-party charts only |
| exec probe on a container that declares no port | 3, valid | `closed-health` uses `exec` + `wget` against localhost, which needs no declared port |
| `readinessProbe` without `livenessProbe` on a ported container | 0 | remaining `no-liveness-probe` are Jobs, CronJobs and portless sidecars |
| `secretKeyRef` key absent from a chart-owned Secret | **0** | all keys exist |
| `serviceAccountName` with no ServiceAccount in the render | 2 | both `authentik-0`, both from `deploy/authentik/foundation.yaml`, which `FOUNDATION_STUB` already composes |
| Service `targetPort` that no matching workload exposes | 152 flagged, **all false** | matching by `spec.selector` alone crosses releases and sidecars in shared namespaces (`llm`, `cattle-monitoring-system`); numeric `targetPort` is legal without a matching `containerPort` |
| `resources.requests` above `limits` | **0** | — |
| Egress-denying NetworkPolicy while the spec uses `.svc.cluster.local` | 1 | vendored `charts/litellm/charts/redis` |
| cross-chart `X.svc` reference to a Service no render creates | 5 | 3 are `closed-health` probing external hosts, 2 match a `<ns>.svc` form, not a Service name |
| probe timeout/failureThreshold arithmetic contradictions | 0 | first-party charts |
| NodePort collisions in the kube-linter-checked set | 0 | no first-party Service uses `type: NodePort` |
| hard-coded nodePort in the `30000-32767` range | 1 | `wiki-runtime` static ConfigMap, offline data, not a Service |
| pod missing `automountServiceAccountToken` | 1, **must stay** | see below |
| `default-service-account` | 0 | no pod runs on the namespace default account |

### The one pod without automount disabled is correct

`observer-membership` (`rancher-2`) is the only first-party pod that omits
`automountServiceAccountToken: false`. It is not an oversight and must not be
"hardened". `deploy/platform/rancher/public-entry/files/observer_membership.py`
reads `/var/run/secrets/kubernetes.io/serviceaccount/token` and uses it as a
Bearer token to `get`/`patch` `management.cattle.io` UserAttributes; the
projected token **is** the workload's credential, and the ClusterRole it binds
grants exactly those verbs. Setting the flag `false` would silently stop
observer revocation, the same failure `docs/records/handoffs/storage-followup-20261120.md`
had to diagnose once already (`Existing scheduled Jobs succeeded after the fix`).
The cluster-wide baseline lives in `deploy/kubernetes/bundle.d/`, which this
harness does not render, so 225 in-chart automount settings are the norm and this
pod is the deliberate exception, not the other way round.

## Categories deliberately not re-derived

These were measured before this pass and are recorded elsewhere; the numbers
below are the current inventory so a future pass can start from them.

- `read-secret-from-env-var` 125. Of the references resolvable offline, 115
  point at Secrets the chart does not create (ExternalSecret / SOPS), so the
  value's shape cannot be inspected here, and 10 are plain scalars that are
  genuinely secrets. The rule fires on file-path variables too
  (`OBSERVER_IDP_READ_TOKEN_FILE`, `WIKI_BOOTSTRAP_SECRET_FILE`), where the
  env var holds a **path**, not a value. See
  `docs/quality/strict-policy.md` and the per-release residuals notes.
- `non-isolated-pod` 89. 92 pods match no NetworkPolicy at all, 7 match an
  Ingress-only policy. Closing the class means authoring policies per workload,
  which is a placement decision, not a lint fix.
- `dangling-service` 16 (plus the 17th standalone-only diagnostic),
  `dangling-networkpolicy` 13, `dangling-servicemonitor` 2: cross-release and
  operator-managed targets. See `dangling-service-residuals.md`.
- `no-anti-affinity` 3. `thanos-query` and `monitoring-service-probes` already
  carry `topologySpreadConstraints` with `whenUnsatisfiable: DoNotSchedule` per
  `476ebbd2e`; kube-linter does not treat that as anti-affinity. Silencing the
  rule means adding a redundant `podAntiAffinity` block, which is counter
  chasing against a documented placement design.
- `image-digest` 7: `harbor.socrat.alchemmist.xyz` answers 401 to an anonymous
  pull, `nvcr.io` 403, and `localhost/homelab/vpn-transit` is a node-local build
  artifact unreachable from this environment. Digests cannot be resolved offline.
- `charts/litellm` Deployment namespace pin: metadata-only, and the only clean
  variant (pin the Deployment, or all three objects) needs
  `deploy/platform/litellm/fork/helm-tests-and-namespace.patch`, the byte-exact
  reversed-digest test and the render pin moved together. Pinning the main
  ServiceAccount alone is a measured regression: it adds
  `non-existent-service-account`. Confirmed again here, and still the reason it
  stays open. See `litellm-infra-manifest-followup.md`.
- `RELEASE_PEERS`: adding a peer to satisfy a cross-release `dangling-*` finding
  brings that peer's own findings with it. Injecting `grafana-mcp-0` into
  `monitoring-k3s-0` closes one `dangling-service` and adds
  `non-isolated-pod`, `env-value-from` and `read-secret-from-env-var`. It is not
  a free lever.

## Gate state

`make manifests` at `11974025c` with the defaults-target namespace change:
**72 targets, 762 blocking findings**. `use-namespace` is 3. `docs-language`
517 targets, 0 blocking findings. Test selection for
`chart or manifest or quality or namespace or render`: 680 passed; one failure
(`test_netbird_host_router`) and one collection error reproduce on clean
`origin/main` in this sandbox and are unrelated to manifests.
