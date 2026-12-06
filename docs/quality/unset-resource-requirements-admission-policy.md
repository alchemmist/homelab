# Unset CPU and memory requirements: the admission policy already owns these

The gate reports 50 blocking findings for `kube-linter-unset-cpu-requirements` and
`kube-linter-unset-memory-requirements` across 21 distinct rendered workloads. This
note explains why the correct fix is not to add `resources:` to the charts, and what
the residual decision actually is.

## The finding is measured on the chart, the budget is applied on the Pod

`ci/quality/charts.py` renders each release with `helm template` and pipes the result
into `kube-linter`. That render is the state of the object *before admission*.

The cluster owns one admission-time resource authority:

- `ansible/roles/container_resource_policy/templates/resource-policy.yaml.j2` defines a
  `MutatingAdmissionPolicy` named `socrat-container-resource-defaults`. It matches
  `pods` on `CREATE`, `scope: Namespaced`, `failurePolicy: Fail`.
- `templates/resource-policy-binding.yaml.j2` binds it with **no** `matchResources`,
  `namespaceSelector` or `objectSelector` — so every namespaced Pod in the cluster.
- Unmatched containers fall through to the role defaults in `defaults/main.yml`:
  `requests: {cpu: 10m, memory: 32Mi, ephemeral-storage: 16Mi}` and
  `limits: {memory: 1Gi, ephemeral-storage: 4Gi}` — with the CPU *limit* dropped.
  (The spelling above is `defaults/main.yml`; the rendered object is what matters.)
- Matched containers get per-container measured budgets from
  `ansible/vars/container-resources.yml`, which holds **65 profiles**.

The `ApplyConfiguration` mutation writes `resources.requests` and `resources.limits`
for every entry of `containers` and `initContainers`, not only the profiled ones, which
is why a container absent from a profile still lands on the defaults.

So no Pod in this cluster is ever scheduled with a zero CPU request or a zero memory
limit. The finding describes a gap in the source of truth, not in the running cluster.

## Proven, not asserted

1. **The check disappears once the injected values are present.** A `umami` Deployment
   carrying exactly the role defaults renders `0` unset findings under the project
   config, where the same Deployment as charted renders two:

   ```console
   $ kube-linter lint <umami as charted> --config ci/quality/kube-linter.yaml
   unset-cpu-requirements    container "umami" has cpu request 0
   unset-memory-requirements container "umami" has memory limit 0

   $ kube-linter lint <same + requests 10m/32Mi, limits memory 1Gi> --config ...
   unset findings: 0
   ```

2. **The repo asserts this contract for live Pods.**
   `ansible/roles/container_resource_policy/files/check_profiles.py` appends a
   deliberately resource-less container named `unprofiled` to a `--dry-run=server` Pod
   for **every** profile, and `_verify_unprofiled_fallback()` raises unless admission
   injected positive `requests.{cpu,memory,ephemeral-storage}` and
   `limits.{memory,ephemeral-storage}` and dropped the CPU limit. `main()` then refuses
   to activate the role while any profile has no live owner to probe. That is a
   first-party test of exactly the fallback these 50 findings allege is missing.

3. **The checks are weaker than they look.** The memory diagnostic is *"has memory
   limit 0"*, not "has memory request 0". `unset-cpu-requirements` reads
   `requests.cpu`; `unset-memory-requirements` reads `limits.memory`. Both are supplied
   by the defaults. The memory *request* and `limits.cpu` are deliberately absent from
   the fallback and from most profiles — and no check fires on them.

## Split of the 50 findings

`reports/manifests.json` attributes them as follows. `initContainers` are covered by the
same mutation, so the container kind is not a caveat.

| Source | Workload | Containers | Budget source |
| --- | --- | --- | --- |
| `deploy/argocd/apps/monori.yaml` | `monori` | `front` | profile `^monori-[a-z0-9]+$` |
| | `monori-back` | `back`, `require-monori-ledger` | profile `^monori\-back-[a-z0-9]+$` |
| | `monori-sync` | `sync`, `require-existing-sync` | profile `^monori\-sync-[a-z0-9]+$` |
| | `monori-schema` | `migrate` | role defaults |
| `deploy/argocd/apps/umami.yaml` | `umami` | `umami` | profile `^umami-[a-z0-9]+$` |
| `deploy/argocd/apps/remark42.yaml` | `remark42` | `prepare-theme` | role defaults |
| `deploy/argocd/apps/open-webui.yaml` | `open-webui` | `prepare-tool-guard`, `require-verified-migration` | profile `^open\-webui-[a-z0-9]+$` names `prepare-tool-guard`; `require-verified-migration` → defaults |
| `deploy/argocd/apps/open-terminal.yaml` | `open-terminal` | `require-verified-migration` | role defaults |
| `deploy/argocd/apps/format-quorum.yaml` | `format-quorum` | `require-existing-format-data` | role defaults |
| `deploy/argocd/apps/litellm*.yaml` | `litellm-branding`, `litellm-env-test`, `litellm-test-connection` | gate/init containers | role defaults |
| `deploy/argocd/apps/spi-triage.yaml` | `spi-triage` | 2 containers + init | role defaults |
| `deploy/argocd/apps/wishlist.yaml` | `wishlist` | app container | role defaults |
| `deploy/argocd/apps/rancher.yaml` | `rancher-post-delete`, `rancher-pre-upgrade` | hook containers | role defaults |
| `charts/grafana`, `charts/litellm/charts/{postgresql,redis}` | `quality-check-*` | vendored subchart Pods | **not deployed** — chart-default sweep renders only |

One caveat that has to stay visible: profile matching is by
`namespace` + controller `kind` + controller `name`. A `Job` never matches a
`ReplicaSet` pattern, so e.g. the `format-quorum` gate init container and the
`litellm-branding` Job resolve to the generic `10m / 32Mi / 1Gi` defaults rather than a
measured budget. Those workloads are covered, but at the floor rather than at a measured
value. That is the genuine, narrow residue.

The `quality-check-*` rows come from `default_targets()` rendering vendored subcharts
with chart defaults; those Pods are never created, and the parent releases
(`grafana`, `litellm`) are the deployed objects.

## Why the charts must not be edited to clear these

Adding `resources:` to `charts/monori`, `charts/umami`, `charts/remark42`,
`charts/wishlist`, `charts/spi-triage` and the litellm hooks would turn a single
cluster-wide authority into a per-chart guess, and would be actively wrong here:

- `charts/monori` pins all three workloads to one node
  (`statefulNodeName: socrat-5` / `frontNodeName: socrat-5`). Per
  `docs/quality/monori-manifest-residuals.md`, these values need measured floors from
  representative sync, ledger-check and page-load runs, plus a candidate render checked
  against that node's allocatable capacity. Inventing `100m/128Mi` to silence a report
  is the failure mode the audit exists to catch.
- The role's profiled budgets deliberately **drop `limits.cpu`** (`removeCpuLimit: true`
  on 75 of the 79 profiled containers, and the fallback drops it outright). A chart-set
  CPU limit would be deleted at admission, so the chart would carry a value the cluster
  overrides — the divergence this whole programme is meant to remove.
- Values placed in the chart are *also* the fallback of record: `check_profiles.py`
  compares the admitted Pod against the profile, so chart values that disagree with a
  profile become a second, contradictory source of truth.

## Decision

Not a code change. Two options for the owner, and they are not equivalent:

1. **Keep the policy authoritative (recommended).** Leave the charts free of
   `resources:`, and record these 50 as a known, explained residual: they measure the
   pre-admission render, and the admission policy plus `check_profiles.py` prove every
   real Pod carries a budget. This preserves the single authority.
2. **Extend measured profiles.** Add profiles for the workloads currently riding the
   generic fallback — `spi-triage`, `wishlist`, `rancher-post-delete` /
   `rancher-pre-upgrade`, the litellm gate/test Jobs, and the `Job`-kind gates that
   today cannot match a `ReplicaSet` pattern. This needs measured usage per workload,
   the same evidence bar as option 1's monori note.

Either way, the honest gate change is to make the harness state its own limitation
instead of reporting 50 apparent gaps as unowned. That means attributing the pre-admission
render explicitly, which is a harness design decision rather than a fix that can be
shipped inside this sweep, and it is deliberately not done here: changing how findings
are attributed moves a CI metric, and the `parent-autonomy-source-boundary-review`
checkpoint forbids hiding or omitting a target set. No finding is suppressed in this
branch, and the count stays at 762.
