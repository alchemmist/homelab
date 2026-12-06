# The 761: per-rule counts, re-derived from the gate's own report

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

Sum: 761. `no-anti-affinity` = 3 and `use-namespace` = 3 confirm the corrections in
[manifest-cross-render-sweep.md](manifest-cross-render-sweep.md); the "12 remaining"
and "1 remaining" figures that circulated earlier were wrong.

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

`traefik-edge` and `vpn-transit` are on this same list, so a NetBird-only answer
leaves 9 of the 11 entries in place. But neither of those is a free move, and both
are argued out in [manifest-cross-render-sweep.md](manifest-cross-render-sweep.md):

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

Correction note: an earlier draft of this page asserted that `traefik-edge` declared
`ports: 8000/8443` against `hostPort: 80/443`. That was wrong - I had misattributed
the `vpn-transit` 8443 discussion to `traefik-edge` and never checked the template.
The ports match. Kept here because the mistake is exactly the failure mode this
baseline exists to prevent.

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
