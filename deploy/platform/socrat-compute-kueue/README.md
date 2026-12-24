# Staged Kueue canary

Not registered with Argo CD. Never sync upstream values alone: the chart automatically expands existing admin, edit and view roles. Generate a reviewed static bundle with Python and PyYAML before registering a separate manual-sync Application. Run with pipefail and discard incomplete output. Verify the chart digest `sha256:9d0ccf8a758e8fdf92912d2313ef6bc746b44259e2012c26051987048a67eb39` before rendering.

```sh
set -euo pipefail
work=$(mktemp -d)
helm pull oci://registry.k8s.io/kueue/charts/kueue --version 0.21.2 --untar --untardir "$work"
helm template kueue "$work/kueue" -n kueue-system -f values.yaml | python3 render.py > "$work/bundle.yaml"
python3 verify.py < "$work/bundle.yaml"
```

The chart with these values passed a kind 1.34 test with the canary hostname and image architecture adapted to the local node. A labelled Job was suspended on admission, admitted, finished and released quota. Outside the canary a server dry run did not suspend the Job. A manually suspended control Job in default produced no Workload during observation. This is not a controller security boundary: Kueue has cluster-wide watches and privileges. Seven unscoped hooks target Kueue resources only. The production API accepted 83 cluster-scoped objects in create dry-run both before and after removing aggregation labels. No writes. Repeat the runtime test on the sanitized bundle before promotion. Review controller RBAC, visibility API availability and certificate rotation independently. Stage queue.yaml only after controller readiness. The direct report probe bypasses the queue; explicitly suspend queued Jobs and label with kueue.x-k8s.io/queue-name=compute. Do not mix direct and queued probes. Keep the existing namespace limits and hosted CI. Do not prune shared CRDs on rollback.
