# `dangling-service` residuals: an offline review

Sixteen `kube-linter-dangling-service` findings survive the offline lane at any head
whose charts match this one (the count is a property of the charts and the standalone
target inventory, not of a particular commit; re-render at the head you are reading to
refresh it), and a **seventeenth** standalone-only diagnostic on
`monitoring-grafana-mcp-health` joins them whenever the gate is run without the composed
peer the shipped gate does provide -- it is deliberately excluded from the sixteen and
described separately below. This note records what the rule is actually reporting on this
render, which of the sixteen are the **same false positive**, and why none of the sixteen
is closable offline. Nothing here suppresses, waives, or claims green.

Method: render each target through the checked harness (`ci/quality.charts.check` /
`render()` / `kube_lint()`) and re-run pinned **kube-linter 0.8.3** with
`ci/quality/kube-linter.yaml` against the render both as-is and with a composed peer
injected. Counts here were reproduced locally with the gate's own `check()` (72
targets, `kube-linter-dangling-service` = **16**; the CI total in `reports/manifests.json`
is 786 at the review head, of which these sixteen are the `dangling-service` slice). The
verbatim diagnostic message for each of the sixteen is captured from the real render,
which is the only trustworthy source here — hand-written micro-manifests make
kube-linter 0.8.3 emit
"no valid objects found" and suppress the check, so no synthetic-case table is quoted
below.

## The rule fires on a missing Pod match, not a broken link

`dangling-service` checks, per Service, whether any rendered **workload Pod template**
matches `spec.selector`. Its two diagnostic branches are:

- `service has no selector specified` — the Service has no `spec.selector` at all.
- `no pods found matching service labels (…) <selector>` — the Service has a selector
  but no rendered Pod in the same release carries those labels.

It does **not** resolve a Service against `Endpoints` / `EndpointSlice` objects: a
Service is judged only against rendered Pod templates. That is the verbatim reason all
sixteen fire, captured from the real render branch by branch (see the tables below; no
synthetic micro-manifest is used because those suppress the check). So the finding is
about "the rule could not resolve a selector against a Pod", never about whether traffic
will actually flow.

## Seven of the sixteen are one documented design, reported identically

All seven read `service has no selector specified`. Each is a **selectorless Service
deliberately backed by a same-named `Endpoints`/`EndpointSlice`** that pins the
ClusterIP to a fixed node-local backend. kube-linter's Pod-only resolution cannot see
that backing, so it reports the rule even though the Service is wired correctly.

| release | Services | backing object | rationale already on file |
| --- | --- | --- | --- |
| `syncthing-0` | `syncthing-sync-0`, `syncthing-sync-1` | `Endpoints` | `docs/quality/syncthing-manifest-findings.md` ("do not replace it with a broad selector") |
| `traefik-edge-0` | `traefik-edge-panel`, `-subscriptions`, `-subscriptions-json`, `-trojan` | `EndpointSlice` | this note (the four routes are `charts/traefik-edge/templates/services.yaml`'s `routes` range; no per-release doc existed before now) |
| `monitoring-k3s-0` | `monitoring-etcd-metrics` | `Endpoints` (node-local etcd, `host-network`) | `docs/quality/checkpoints/monitoring-k3s-findings-494.md` |

`charts/traefik-edge/templates/services.yaml` is the clearest single example: each
`{{ .Release.Name }}-{{ .name }}` Service is paired with an `EndpointSlice` whose
`kubernetes.io/service-name` label and `endpoints.addresses` point at
`.Values.backendIP` / `.Values.nodeName`. Replacing the selector with one that matches a
real Pod (the only "fix" kube-linter's message suggests) would turn a single fixed
backend into a load-balanced one and break the per-node / per-route pinning that is the
whole point of the object — exactly what `docs/quality/syncthing-manifest-findings.md`
and `docs/quality/checkpoints/monitoring-k3s-findings-494.md` forbid.

## Nine cross-release selector references (grafana-mcp is a separate, composed-away case)

Eight of the sixteen read `no pods found matching service labels (…)`; the
standalone-only `monitoring-grafana-mcp-health` case at the end of this section would make
that branch nine, but the sixteen counted here keep 16 = 7 selectorless + 9
cross-release. Each selector targets a Pod that **exists**, but in a release the
standalone render does not compose.

| release | Services | selector points at (owned elsewhere) |
| --- | --- | --- |
| `alertmanager-0` | `kube-prometheus-stack-alertmanager` | the kube-prometheus-stack Alertmanager StatefulSet |
| `prometheus-0` | `kube-prometheus-stack-coredns`, `-prometheus`, `-thanos-discovery` | CoreDNS / Prometheus / Thanos workloads in other releases |
| `monitoring-k3s-0` | `socrat-argocd-metrics`, `socrat-tv-otlp-receiver`, `monitoring-traefik-metrics` | the argo-cd app controller, the Prometheus OTLP receiver, `kube-system` Traefik |
| `postgres-platform-0` | `pg-common-primary-metrics`, `pg-critical-primary-metrics` | CloudNativePG primary instances (`cnpg.io/cluster`) |

`monitoring-grafana-mcp-health` (release `monitoring-k3s-0`, selector
`{app.kubernetes.io/name: grafana-mcp, app.kubernetes.io/instance: grafana-mcp}`) is the
proof the mechanism is composable rather than a hard defect: the gate already has
`RELEASE_PEERS` (`ci/quality/charts.py`) which renders one release's provider object into
a consumer's lint input, and `monitoring-k3s-0` **is** mapped to
`grafana-mcp-0/Deployment/grafana-mcp` — the exact workload its selector wants. Yet the
finding still appears in the standalone `manifests` gate, so that gate evidently lints the
per-release render and composes peers only in the separate `provider-verification` gate
(both are `blocking: true` but distinct graph nodes; see the "rendered object; inspect
locally" hedge in `ci/quality/charts.py`). Either way the point holds: the backing
workload exists and is even registered as a peer, but this lane's inventory does not use
it. The other **eight** cross-release Services (`RELEASE_PEERS` carries only that single
grafana-mcp edge today — `_assert_provider_registry` / `provider-verification`) have no
peer entry at all; adding one for each would mean the gate asserting a provider it does
not actually own, and `docs/quality/litellm-infra-manifest-followup.md` and
`docs/quality/checkpoints/monitoring-k3s-findings-494.md` both require a **composed
offline inventory** for those external targets before any selector or peer change. None of
these selectors is wrong today; the inventory that proves them is what is missing.

## Adjacent rules, same root cause

- **`dangling-servicemonitor` × 2** (`kube-prometheus-stack-apiserver` →
  `default/apiserver`, `-kubelet` → `kube-system/kubelet`): cluster-scoped control-plane
  Services referenced with `namespaceSelector.matchNames`. Not chart-owned, not
  composable offline; same class as the vendored `kube-prometheus-stack` items in
  `docs/quality/prometheus-operator-findings.md`.
- **`dangling-networkpolicy` × 13 + `dangling-networkpolicypeer-podselector` × 8**: the
  composed-inventory class explained in `docs/quality/monitoring-llm-network-policy.md`
  and `docs/quality/litellm-infra-manifest-followup.md` — selectors whose matching
  workloads live in separately owned releases. Nothing to edit here without the composed
  render those docs ask for.

## What would actually close them (owner evidence, not an edit)

1. For the nine cross-release Services: the composed offline inventory the checkpoint
   and litellm notes already demand (provider charts + rendered workload labels +
   namespace), then either an explicit `RELEASE_PEERS`-style composition that the gate
   owns, or confirmation the scrape target is retired.
2. For the seven selectorless Services: acceptance that `Endpoints`/`EndpointSlice`
   backends are the intended contract, so the finding is treated as the rule's known
   limitation rather than open debt. Changing the selector would break node pinning and
   is already refused by two on-file docs.

Note the interaction with `docs/quality/use-namespace-residuals.md`: whole-chart namespace
pinning (the fix for that rule) is exactly what exposes these selectorless Services, so the
two notes cover the same objects from opposite sides and should be read together.

## Not a waiver

No finding above is suppressed or accepted. Each stays blocking until the stated owner
input arrives.
