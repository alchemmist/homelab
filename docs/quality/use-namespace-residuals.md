# `use-namespace` residuals: an offline review

Eighteen `kube-linter-use-namespace` findings survive the offline lane (down from
139 at the `a651f1f17` review point in `docs/quality/strict-status.md`; the drop came
from asserting `metadata.namespace` on `charts/syncthing`,
`deploy/wiki-runtime/chart`, `charts/schoolbot` and others). This note records what
the rule is actually reporting, and why the survivors are not closable offline.

Method: render each target through the checked harness (`ci/quality/charts.py`) and
re-run pinned kube-linter 0.8.3 with `ci/quality/kube-linter.yaml` against the render
both as-is and with only the namespace string rewritten. Nothing here suppresses,
waives, or claims green.

## The rule reports a namespace *string*, not a missing field

The check is kube-linter's `defaultnamespace` rule. It fires when an object's
resolved namespace is the literal string `"default"` — not when `metadata.namespace`
is absent. Measured on `charts/uptime-kuma/charts/gatus`, whose templates already
state the namespace on all four objects:

| input | `use-namespace` findings |
| --- | --- |
| objects as rendered, namespace `default` | **2** |
| byte-identical objects, namespace string rewritten | **0** |

`default_targets()` renders every chart root not consumed by an Argo CD Application
with `"namespace": "default"`, so those roots report the finding however well the
chart is written. `charts/venice-agent-lab` is the cleanest case: all six of its
objects pin `metadata.namespace`, and `docs/quality/venice-manifest-residuals.md`
already lists the item under **"Closed safely"**, yet the finding persisted.

**Sixteen of the eighteen are this render context, not chart defects:**

| chart | findings | notes |
| --- | --- | --- |
| `charts/litellm/charts/redis` | 5 | already itemised in `litellm-vendored-dependency-decisions.md` |
| `charts/litellm/charts/postgresql` | 3 | same document |
| `charts/grafana/charts/grafana` | 3 | vendored subchart |
| `charts/uptime-kuma/charts/gatus` | 2 | fully pinned; probe above |
| `charts/authwall` | 2 | see below — genuinely unpinned |
| `charts/lms-database-ha` | 1 | `CronJob` already pins from `.Release.Namespace` |
| `charts/venice-agent-lab` | 1 | fully pinned; already "Closed safely" in its doc |

Changing only the defaults-target namespace to a placeholder measures 780 → **765**
(−15), same 72 targets, zero new rules, no render or schema failures. That change is
**deliberately not made here.** `docs/quality/checkpoints/
parent-autonomy-source-boundary-review.md` requires that the unconsumed-root target
set "must not be hidden or omitted"; retargeting the namespace those roots render into
is close to that boundary, and it improves a number rather than a chart, so it needs
an owner decision rather than an automated commit. Two defensible outcomes:

1. Give the defaults targets a namespace that is not a real namespace name, on the
   basis that the value is a render input and not a placement claim.
2. Keep the render context and stop treating those findings as open debt, since no
   chart is wrong.

## The two that are real, and why each still stays

- **`charts/authwall` (2).** The chart renders no `metadata.namespace` at all and
  there is **no Argo CD Application** for it here, so the defaults target is its only
  gate and `{{ .Release.Namespace }}` would take the harness placeholder either way.
  Writing a literal would invent a destination. Docs describe the service running as
  `identity/authwall` (`docs/applications/authwall/README.md`,
  `docs/records/handoffs/public-ingress-backend-placement-20261203.md`), but this repo
  does not deploy it, so that is not a value to copy from. Required: the owner's
  actual destination namespace, or an Application whose `destination.namespace` can be
  read. Note this chart is the one case where the finding is *also* a real defect: the
  objects are unpinned, so the two causes overlap.
- **`charts/litellm` (1) — the release Deployment's namespace, addable only via the
  fork patch, and deliberately not taken.** An earlier version of this note said
  this was "held for the vendored-chart decision". There is no such open decision
  blocking it: `charts/litellm` is a **tracked in-tree fork** with its own reviewed
  patch, `deploy/platform/litellm/fork/helm-tests-and-namespace.patch`, whose very name
  covers namespace pinning, and which already adds
  `namespace: {{ .Release.Namespace | quote }}` to `ingress.yaml`, `service.yaml`, the
  `-helm-test` ServiceAccount and both test Pods. Extending it is routine, not blocked.

  Measured with the harness's own `render()`/`kube_lint()` on target `litellm-0`
  (namespace `llm`, 8 objects, 5 of them stating no namespace):

  | mutation | `use-namespace` | total lint findings |
  | --- | --- | --- |
  | as-is | 1 | 38 |
  | pin `ServiceAccount/litellm` only | 1 | **39 (new `non-existent-service-account`)** |
  | pin `ConfigMap/litellm-config` only | 1 | 38 |
  | pin `Deployment/litellm` only | **0** | 38 |
  | pin all three | 0 | 37 |

  Three corrections to what was assumed here. First, the finding is attached to the
  **Deployment**, not the main ServiceAccount. Second, `kube-linter` resolves namespace
  per object by falling back to the render namespace, so it reports the literal string
  `"default"` **only for defaults targets**: rendering this chart into `llm` gives 0 even
  though `Deployment/litellm` states no namespace. So this is not a pod-level defect and
  a `Pod`/`Deployment` fix is not what the rule is asking for. Third, pinning the
  ServiceAccount **alone is a regression**: it breaks kube-linter's ServiceAccount→Pod
  name match and adds `non-existent-service-account`. Only the Deployment-only or
  whole-chart variants are clean.

  The honest reason this stays is that it is a **test-infrastructure** change, not a
  chart fix: the patch is asserted byte-exact against
  `charts/litellm/upstream-file-sha256.json` by
  `test_vendor_preserves_every_upstream_file_after_reversing_local_extensions`, and
  `templates/deployment.yaml` is in that 165-file manifest, so the patch, the reversed-
  digest test and the `27b15dba…` render pin in `services/public_entry/litellm_fixture.py`
  must move together. That is defensible and small, but it buys one finding whose only
  observable effect is a harness render context, and it touches a production LLM proxy's
  pod spec (`metadata.namespace` on the Deployment is a real emitted field). Authoring
  an upstream-template edit plus a contract change for a lint-only gain is the same
  counter-chasing this branch already rejected for `unset-*-requirements`, so it is left
  for an owner call rather than done unilaterally. `README.vm105.md` already tells future
  upgraders to "review the remaining local extensions", which is where this belongs.

## Half-pinning is the trap this rule punishes

`charts/syncthing` demonstrated it twice. With eight of fourteen objects namespaced
and six not, the release reported `use-namespace` ×2 **plus** a `dangling-ingress`
manufactured by the mismatch: the Ingress was namespaced, its backend Service was not,
so nothing matched the pair. Pinning only `templates/oidc.yaml` measured **net zero** —
`use-namespace` closed and `dangling-service` appeared. Whole-chart pinning closed all
three. `tests/test_syncthing_namespace_pinning.py` pins that invariant so a future
object cannot dodge it, and separately asserts the one finding whole-chart pinning
legitimately leaves behind: the selector-less `syncthing-sync-0/1` Services are a
StatefulSet headless-service hand-off backed by Endpoints, which kube-linter cannot
resolve, so `dangling-service` there is expected rather than a bug to chase.

## See also

The selectorless `syncthing-sync-0/1` Services that whole-chart pinning legitimately
leaves behind here belong to a wider family: seven selectorless Services in total
(these two, plus four `traefik-edge` routes and `monitoring-etcd-metrics`) are
`dangling-service` false positives, catalogued with their cross-release siblings in
`docs/quality/dangling-service-residuals.md`.

## Not a waiver

No finding above is suppressed or accepted. Each stays blocking until the stated owner
input arrives.
