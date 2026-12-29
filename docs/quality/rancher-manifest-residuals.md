# Rancher manifest findings: job retention residuals

> Historical record: the `make manifests` gate was removed in 51a1fb2. Counts, findings and commands below predate that removal and are not runnable today; the remaining offline checks are `python -m ci.quality.charts --schema-inventory` and the focused tests named in each note.


Current `make manifests` reports three `job-ttl-seconds-after-finished` findings
under `deploy/argocd/apps/rancher.yaml`: `rancher-post-delete`,
`rancher-pre-upgrade`, and `observer-membership`. This note records why none is
changed by a guessed TTL value.

A fourth finding in the same rule class lives under
`deploy/argocd/apps/cert-manager.yaml` (`cert-manager-startupapicheck`) and is
fixed in `docs/quality/cert-manager-startupapicheck-ttl.md`; that chart ships an
opt-in values path that `charts/rancher` does not have.

`rancher-post-delete` and `rancher-pre-upgrade` are Helm hook Jobs in the
vendored `charts/rancher` chart. Both templates already declare
`"helm.sh/hook-delete-policy": before-hook-creation,hook-succeeded`. The post-delete
hook runs after Application removal, and its Argo Application has
`post-delete-finalizer.argocd.argoproj.io` plus
`post-delete-finalizer.argocd.argoproj.io/cleanup`. Setting
`ttlSecondsAfterFinished` from repository values would require editing the
vendored templates because no values path reaches `Job.spec`; adding one without
an upstream-compatible chart change would make the next Rancher chart refresh
harder to review. The remaining risk is bounded by the hook policy and the Argo
finalizers, not by the lint check.

`observer-membership` is different. It is a CronJob in
`deploy/platform/rancher/public-entry/templates/observer-membership.yaml`, and its
`jobTemplate.spec` already has `ttlSecondsAfterFinished: 600`. Kube-linter 0.8.3
reports the finding because the check wants the CronJob-managed TTL unset when
`successfulJobsHistoryLimit` and `failedJobsHistoryLimit` control history for the
CronJob. A local standalone render confirms that changing the history limits does
not remove the finding: kube-linter flags any TTL inside `CronJob` job templates.
The safe next decision is therefore between deleting the TTL and relying only on
history limits, or recording a check exception with the exact CronJob conflict.
Deleting the TTL is a behavior change, so it is not made here.

No chart template, Argo Application, CronJob spec, lint config, or pin was
changed in this branch. The finding count is expected to remain unchanged.
