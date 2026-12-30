# The 761: per-rule counts, re-derived from the gate's own report

> Historical record: the `make manifests` gate was removed in 51a1fb2. Counts, findings and commands below predate that removal and are not runnable today; the remaining offline checks are `python -m ci.quality.charts --schema-inventory` and the focused tests named in each note.


Every count in this table was read out of `reports/manifests.json` produced by
`make manifests` on `fix/manifests-use-namespace-placeholder` at `2f8e95c15`
(merged with `origin/main` at `40bb48f9f`). It is the authoritative cross-check
for the prose counts scattered through the other notes in this directory, several
of which disagree with each other because they were written against different
baselines.

Gate line: `manifests: 72 targets, 761 blocking findings, 0 reviewed matches,
409 historical entries ignored`.

| Findings | Rule |
| --- | --- |
| 125 | `kube-linter-read-secret-from-env-var` |
| 104 | `kube-linter-env-value-from` |
| 89 | `kube-linter-non-isolated-pod` |
| 73 | `kube-linter-no-liveness-probe` |
| 68 | `kube-linter-no-read-only-root-fs` |
| 49 | `kube-linter-no-readiness-probe` |
| 48 | `kube-linter-run-as-non-root` |
| 38 | `kube-linter-access-to-secrets` |
| 25 | `kube-linter-unset-cpu-requirements` |
| 25 | `kube-linter-unset-memory-requirements` |
| 17 | `kube-linter-host-network` |
| 16 | `kube-linter-dangling-service` |
| 16 | `kube-linter-writable-host-mount` |
| 13 | `kube-linter-dangling-networkpolicy` |
| 11 | `kube-linter-privileged-ports` |
| 8 | `kube-linter-dangling-networkpolicypeer-podselector` |
| 7 | `image-digest` |
| 7 | `kube-linter-drop-net-raw-capability` |
| 3 | `kube-linter-no-anti-affinity` |
| 3 | `kube-linter-access-to-create-pods` |
| 3 | `kube-linter-use-namespace` |
| 3 | `kube-linter-sensitive-host-mounts` |
| 3 | `kube-linter-job-ttl-seconds-after-finished` |
| 2 | `kube-linter-dangling-servicemonitor` |
| 1 | `kube-linter-host-pid` |
| 1 | `kube-linter-cluster-admin-role-binding` |
| 1 | `cluster-admin-role-binding` |
| 1 | `kube-linter-readiness-port` |
| 1 | `kube-linter-env-var-secret` |

Sum: 761. `no-anti-affinity` = 3 and `use-namespace` = 3 confirm the corrections in
[manifest-cross-render-sweep.md](manifest-cross-render-sweep.md); the "12 remaining"
and "1 remaining" figures that circulated earlier were wrong.

**Correction to this table's first published version (caught by re-derivation).** The
table originally stopped after `sensitive-host-mounts` and still asserted "Sum: 761", but
those 22 rows add to **751**. Seven rule ids carrying 10 findings were missing, and all
10 were *already live* in the report this table was transcribed from - they were
omissions, not drift. The last seven rows above restore them, so the table is the
complete per-rule census it claims to be. Two look odd but are real as rendered: the
cluster-admin finding is emitted under both the plain `cluster-admin-role-binding` and
the `kube-linter-` prefixed id, and `readiness-port` is the `traefik-moscow`
`hostNetwork` design point already analysed in
[traefik-moscow-readiness-port.md](traefik-moscow-readiness-port.md).

**Independently re-verified on the merged tip.** This table was first read from
`2f8e95c15`; after #874 merged (tip `2d97bda54`) the gate was re-run against that
tip and still reports `72 targets, 761 blocking findings`, `use-namespace` = 3, and
every per-rule count above unchanged — so 761 is the post-merge baseline, not just a
pre-merge snapshot.

**This is a dated snapshot, not a frozen invariant - and it has since drifted by two.**
The gate now reports `72 targets, 763 blocking findings`. Diffed rule-by-rule against the
report regenerated at `2d97bda54`, **every rule in the table above is still at its
recorded count**, and exactly one rule class changed:

| Rule | `2d97bda54` | now | why |
| --- | --- | --- | --- |
| `schema-unavailable` | 0 | 2 | `x-ui` now renders `admissionregistration.k8s.io/v1` `ValidatingAdmissionPolicy` and `ValidatingAdmissionPolicyBinding` (added by `6e86b331e` / `ac1db96b9`); neither kind has a reviewed offline schema |

That is the whole of the +2. Re-derive before treating any single number here as live:
the authoritative figure is whatever the gate reports, not this table.

## Two counting traps that caused those disagreements

**A rule's raw count is not the number of workloads.** The report has one entry per
container, and a workload with several offending containers repeats. `image-digest`
is 7 entries but **5 distinct workloads**:

```console
charts/authwall/Chart.yaml                      app
charts/litellm/charts/postgresql/Chart.yaml     postgresql
charts/litellm/charts/redis/Chart.yaml          redis      (x2)
deploy/argocd/apps/nvidia-device-plugin.yaml    nvidia-device-plugin
deploy/argocd/apps/vpn-transit.yaml             relay      (x2)
```

So "pinning authwall clears the finding, 7 to 5" is right about *workloads* and
wrong about *entries*: one authwall pin removes exactly one entry, taking 7 to 6.

**`message` is not a stable key.** `kube-linter` emits the generic
`<rule>: <container> (rendered object; inspect locally)` string, so grouping by
message prefix collapses unrelated workloads. Use `location.path` plus the container
token after the colon. An early pass over these reports grouped on the message
prefix and reported 25 findings across "2 workloads" for the unset-requirements
rules, which is nonsense: the real answer is 50 entries across the workloads
attributed in
[unset-resource-requirements-admission-policy.md](unset-resource-requirements-admission-policy.md).

## The `privileged-ports` decision is six workloads, not one

`kube-linter-privileged-ports` is 11 entries across 6 workloads:

| Entries | Workload | Container |
| --- | --- | --- |
| 3 | `rancher` | `rancher` (vendored chart) |
| 3 | `traefik-edge` | `traefik-edge` |
| 1 | `netbird` | `dashboard` |
| 1 | `netbird` | `server` |
| 1 | `socrat-home` | `socrat-home` |
| 1 | `vpn-transit` | `relay` (production and rehearsal renders) |

The open question was framed as "move the NetBird dashboard to 8080". That framing
understates the scope but overstates how fixable the neighbours are, and the
correction matters more than the count.

`traefik-edge` (the public listener) and `vpn-transit` bind privileged **host**
ports; `rancher`, `socrat-home` and `netbird` expose privileged **container**
ports with no host binding. All six are on the same `privileged-ports` rule, so a
NetBird-only answer leaves 9 of the 11 entries in place, and the two real
host-port moves are argued out in
[manifest-cross-render-sweep.md](manifest-cross-render-sweep.md):

- `traefik-edge` binds 80 and 443 with `containerPort` and `hostPort` rendered from
  the *same* values (`charts/traefik-edge/templates/deployment.yaml:88-95`, from
  `httpPort: 80` / `httpsPort: 443`), so there is no mismatch to reconcile here - and
  it is the public listener, which is why `privileged-ports` fires on three containers.
- `vpn-transit/relay` binds 443 because it *is* the public front door for
  `109.120.141.60`: `hostNetwork: true` on `socrat-4`, the xray inbound on `0.0.0.0:443`,
  and `private-dns` pointing roughly twenty hostnames at that IP. Moving it to 8443
  moves every client. The pod already drops `ALL` capabilities and adds back only
  `NET_BIND_SERVICE`, which is the mitigated shape `privileged-ports` is usually a
  proxy for.

So the coherent decision is a cluster-wide policy statement - "is binding a
privileged host port from a Pod allowed here, and for which workloads?" - rather than
a per-workload port move. Of the six workloads, only NetBird is a straightforward
mover. `vpn-transit` and `traefik-edge` are public listeners where the port is the
contract, `socrat-home` is not fixable from the chart at all (it renders
`containerPort: 80` from `service.targetPort` in
`charts/socrat-home/templates/deployment.yaml:81` with `service.port: 8080`, and the
finding is on the container port, so the image is what binds 80), and `rancher` is a
vendored chart.

Refinement on NetBird specifically, verified by rendering `charts/netbird` with
`deploy/netbird/values.yaml`: the two netbird findings (`dashboard`, `server`) are
**not** `hostPort` bindings. Neither container sets a `hostPort` (the render has zero
`hostPort` fields) and both are `hostNetwork: false`; the rule fires on
`containerPort: 80` (port name `http`). Only `traefik-edge` and `vpn-transit` bind
privileged *host* ports; `rancher` (vendored) and `socrat-home` are also
container-port findings, so netbird shares the question with those two rather than
being the lone container-port case. `charts/netbird` is a first-party chart (`type:
application`, no subchart dependency), and the dashboard's `containerPort: 80` is
declared inline in `deploy/netbird/values.yaml` (dashboard container, port name
`http`, with the HTTP probe also on `80`), so it *is* editable in-repo. But it is not
the one-value "move to 8080" the original framing implied: the `netbirdio/dashboard`
image binds 80 internally, so a move must change the containerPort, the HTTP probe, and
the Service `targetPort` together and confirm the image can be told to listen
elevated. A named `targetPort: http` follows the rename, but the
`deny-cluster-signup` NetworkPolicy in the same file allows TCP `80` to these pods
both from the identity-namespace `netbird-edge-forwarder` and from fixed ipBlocks, so
that policy's port must move too or an enforcing CNI will drop the forwarder once the
listener changes. It is the *most* tractable of the six because no client or public
contract is attached, not a free change.

Correction note: an earlier draft of this page asserted that `traefik-edge` declared
`ports: 8000/8443` against `hostPort: 80/443`. That was wrong - I had misattributed
the `vpn-transit` 8443 discussion to `traefik-edge` and never checked the template.
The ports match. Kept here because the mistake is exactly the failure mode this
baseline exists to prevent.

## `env-value-from` and `read-secret-from-env-var` are the top two, and they are not the same check

These two rules contribute 104 + 125 = **229 of the 761** findings (30%), so they
dominate the report. Earlier notes lumped them together as "env/secret false
positives". They are different checks, they measure different things, and both are
structurally un-fixable in this harness — which is worth stating exactly, because
"false positive" undersells it.

**`env-value-from` is a dangling-reference check, not a secret check.** Verified with
a two-container fixture in one render: a `configMapKeyRef` pointing at a ConfigMap
that *is* in the same render produced **no** finding; the same ref pointing at a
ConfigMap that is *absent* produced
`"referring to an unknown config map"`.
`ci/quality/charts.py:render()` runs `helm template` on **one chart at a time**, so
the Secrets and ConfigMaps these workloads consume — all created outside the chart
(SOPS, external-secrets, or a sibling release) — are never in the render scope.
Every `secretKeyRef`/`configMapKeyRef` is therefore "unknown" by construction. The
104 findings collapse to 40 workload-containers (histogram 1×19 up to 9 for grafana)
precisely because it fires per unresolved reference.

**`read-secret-from-env-var` is the real design signal.** It fires on
`environment variable "X" in container "c" uses SecretKeyRef` — it is telling you the
app takes a secret through `env`, not a mounted file. The remediation ("rewrite
application code to read secrets from mounted secret files") is upstream's, not
ours: litellm, authentik and pr-agent read `OPENAI__KEY`, `GITHUB__PRIVATE_KEY` etc.
from the environment because that is the contract those images ship. It is 125
findings over 46 workload-containers (up to 17 for litellm).

The structural facts, counted:

- **40** workload-containers trip **both** rules (they use `secretKeyRef`, so the
  ref is dangling *and* it is a secret-in-env).
- **0** containers trip `env-value-from` **without** `read-secret-from-env-var` —
  every one of the 40 `env-value-from` containers also uses `SecretKeyRef`, proving
  each dangling ref is a secret/config that lives outside the chart, none is a
  genuine typo'd in-chart reference.
- **6** containers trip only `read-secret-from-env-var` (46 total − 40 shared) — a
  secret `env` whose ref *does* resolve in-render (so not dangling), the pure
  "should be a mounted file" subset.

Why 5 new plain env vars in pr-agent (`88329abf7`→`c5ac9f451`, five
`PR_REVIEWER__*="true"/"false"` literals) moved the total **0→0**: neither rule reads
`value:` strings. `env-value-from` only inspects `valueFrom` refs and
`read-secret-from-env-var` only `SecretKeyRef`; a bare literal is invisible to both.
That is the mechanism, not a coincidence.

**Consequence for the owner decision.** 229 findings cannot be driven to zero without
either (a) teaching the harness to render cross-release secret/config dependencies it
deliberately excludes, or (b) rewriting upstream application contracts. Neither is a
chart edit. There is no third lever: the harness gives **no suppression path** for
these two rules. `ci/quality/debt/manifests.json` does carry 409 historical findings
(`schema-unavailable`, `no-read-only-root-fs`, `image-digest`, `run-as-non-root`, …) but
is hard-marked `acceptance: false`, and `ci/quality/common.py` refuses to let it decide
success (`"Baseline regeneration is forbidden"`, `"No debt baseline or approval can hide
it"`). Crucially `env-value-from` and `read-secret-from-env-var` are **not** in that
historical set - the 229 sit in the live 761, and adding them to the debt file is exactly
what the harness forbids. The manifests gate also has no reviewed / allow-list
path that could hold them. `classify` in `ci/quality/common.py` sorts matches into
a non-blocking `reviewed` bucket only for the `secrets` check, and the manifests
gate reports as `report("manifests", ...)`, so the
exact-identity `secret-false-positives.json` allow-list is never consulted here and
its manifests count is permanently `0 reviewed matches`. So the `env-value-from` half
(104) is a harness-scope artifact with no annotation/waiver mechanism available, and the
`read-secret-from-env-var` half (125) is a genuine, accepted application design choice with
the same absence of a waiver. One per-container exception worth recording: Grafana's
`GF_DATABASE_PASSWORD` reaches the pod through `envValueFrom.secretKeyRef`
(`deploy/grafana/values.yaml:23`), yet its own vendored chart documents a file-provider
alternative (`charts/grafana/.../README.md:109,116`, `GF_DATABASE_PASSWORD__FILE` +
`$__file{...}`) that the chart already uses elsewhere for the Postgres CA. Swapping
that one reference is a values-only change that drops a single
`read-secret-from-env-var` entry without touching the harness or upstream code - it
clears one of the 125, not the class. The same `secretKeyRef` keeps the
`env-value-from` entry for Grafana, because the `grafana-postgres` Secret is created
outside the chart and is still unresolvable at single-chart render scope.
The only real exits for the class remain (a) and (b); they should not be dispositioned as one bucket, and
neither can be resolved by suppressing the scanner.

## `unset-cpu/memory-requirements` is a real single authority, verified

The claim in
[unset-resource-requirements-admission-policy.md](unset-resource-requirements-admission-policy.md)
that an admission policy, not the charts, owns these budgets checks out against the
files, independently of that doc:

- `ansible/roles/container_resource_policy/templates/resource-policy.yaml.j2` —
  `MutatingAdmissionPolicy`, `failurePolicy: Fail`, `scope: Namespaced`, matches `pods` on `CREATE`.
- `templates/resource-policy-binding.yaml.j2` — 6 lines, and `grep -c` for
  `matchResources|namespaceSelector|objectSelector` returns **0**, so it binds cluster-wide
  to every namespaced Pod.
- `defaults/main.yml` — fallback `requests: {cpu: 10m, memory: 32Mi,
  ephemeral-storage: 16Mi}`, `limits: {memory: 1Gi, ephemeral-storage: 4Gi}`, no CPU limit.
- `ansible/vars/container-resources.yml` — **65** profile blocks (24 distinct
  namespaces), **79** profiled containers, of which **75** set `removeCpuLimit: true`.

Those four numbers (65 / 79 / 75 / 4) are stated in that doc and all four are
correct as counted from the YAML. `check_profiles.py` exists and is the first-party
test for the fallback. This is the one large finding class where "the charts must not
be edited" is a proven position rather than an excuse, which is why it stays 50 open
findings by decision and not by neglect.

## Also fixed by this pass: the gate harness in this worktree

`.quality-tools` in this worktree was a symlink to
`/Users/antonmoss/code/hl-workload-contract/.quality-tools`, and that worktree was
removed after #877 merged. The link went dangling, and `make manifests` failed with
`charts: FileNotFoundError; no fallback or live access` — a misleading message for a
missing binary, because `ci/quality/charts.py:main()` catches `OSError` and prints
that one line. Re-pointed at `/Users/antonmoss/code/homelab/.quality-tools`, which
holds the real binaries (kube-linter 0.8.3, kubeconform, trivy, gitleaks, actionlint);
the gate reproduces 72 targets / 761 findings again.

Worth a follow-up: a dangling `.quality-tools` should fail with the missing tool name,
not with "no fallback or live access", which reads like a cluster-access problem.
