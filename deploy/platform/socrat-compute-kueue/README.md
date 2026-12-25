# Staged Kueue canary

Argo CD builds the upstream Kustomize base at the Git commit for Kueue v0.21.2.
The repo-server needs HTTPS access to github.com/kubernetes-sigs/kueue at render time.
No Helm plugin, generated bundle or cluster-wide build flags are needed.
The upstream base points at a staging image: keep the release image in `manager.yaml`
in sync with the commit in `kustomization.yaml`. Preserve the existing Deployment
selector on upgrades; it is immutable.

## Review before manual sync

Run from this directory with kubectl and PyYAML. Inspect the complete render,
not just the patches, especially when updating the upstream commit.

```sh
set -euo pipefail
bundle=$(mktemp)
trap 'rm -f "$bundle"' EXIT
kubectl kustomize . > "$bundle"
python3 verify.py < "$bundle"
```

The overlay removes aggregation into admin, edit and view. `manager-role.yaml`
replaces the full ClusterRole rule list, while `job-writer.yaml` grants Job writes
only in `socrat-compute-canary`. The manager still watches resources cluster-wide,
writes events and Kueue resources, and updates named certificate targets.
Review new upstream rules rather than copying them. Check all webhook names on
upgrade: 38 hooks select the canary, seven target only Kueue resources. This is
not a controller security boundary.

## Rollout

Require the pre-existing restricted canary namespace. Sync only `socrat-compute-kueue`
without prune. Argo CD creates the destination namespace; the overlay drops the
upstream Namespace object. The two empty Secrets receive certificates at runtime.
Restart the controller after configuration-only changes; there is no Helm checksum.
Check rollout, APIService availability, certificate rotation and effective RBAC.
Verify Job patch is allowed only in the canary and Pod deletion is denied.

Stage `queue.yaml` separately. Explicitly suspend queued Jobs and label them with
`kueue.x-k8s.io/queue-name=compute`. Confirm admission, completion and quota release.
The direct report probe bypasses the queue; do not mix direct and queued probes.
Keep the existing namespace limits and hosted CI. Do not prune shared CRDs on rollback.
