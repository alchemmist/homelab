# cert-manager startupapicheck Job: TTL opt-in

`make manifests` reported one `job-ttl-seconds-after-finished` finding under
`deploy/argocd/apps/cert-manager.yaml`: the standalone `cert-manager-startupapicheck`
Job set no `ttlSecondsAfterFinished`, so a finished Job object stayed in the
`cert-manager` namespace forever.

`deploy/platform/cert-manager/values.yaml` now sets `startupapicheck.ttlSecondsAfterFinished: 3600`.

## The chart already provides a sanctioned, upstream path for this

`charts/cert-manager` is at `version: v1.21.3`. Upstream issue
[cert-manager#8363](https://github.com/cert-manager/cert-manager/issues/8363)
asked for exactly this lint fix; upstream maintainers agreed but required it be
gated behind an opt-in Helm value "so that [...] otherwise systems like Argo
will attempt to recreate the job after it has been garbage collected". That
value shipped in PR
[cert-manager#8523](https://github.com/cert-manager/cert-manager/pull/8523)
(released in v1.21.0).

The vendored `charts/cert-manager/templates/startupapicheck-job.yaml` is
byte-identical to that merged PR:

```gotpl
  backoffLimit: {{ .Values.startupapicheck.backoffLimit }}
  {{- if hasKey .Values.startupapicheck "ttlSecondsAfterFinished" }}
  ttlSecondsAfterFinished: {{ .Values.startupapicheck.ttlSecondsAfterFinished }}
  {{- end }}
```

So this fix is one value in our own values file. No template, no upstream
provenance file, and no lint configuration was edited. `charts/rancher` is the
counter-example: its hook Jobs have no values path reaching `Job.spec`, so the
same fix is not available there without editing vendored templates recorded in
`charts/rancher/UPSTREAM-SHA256.json` (see
`docs/quality/rancher-manifest-residuals.md`).

## Why 3600

- `cert-manager-startupapicheck` runs `check api --wait=1m` and the template
  caps it with `backoffLimit` from `.Values.startupapicheck.backoffLimit`, so it
  reaches a finished state within about a minute. One hour is the same generous
  read window used for the Moscow probe Job.
- 3600 is the value already used by the other first-party Jobs in this
  repository (`charts/monori`, `charts/tavrik`, `charts/thanos`) and by the
  probe Jobs in `deploy/public-web`, so it introduces no new constant.
- Upstream ships the value commented out, which is why the field was simply
  unset rather than set to something else. Any positive value clears the check.

## The Argo CD interaction, stated plainly

This is the part to watch, and it is the reason the value exists at all.
`deploy/argocd/apps/cert-manager.yaml` has:

```yaml
syncPolicy:
  automated:
    prune: false
    selfHeal: true
```

with no `syncOptions` and no `ignoreDifferences` entry for `batch/Job`.
Argo CD tracks an application's `prune` flag separately from `selfHeal`: a
missing resource is re-applied under `selfHeal` even when `prune: false`. Once
the TTL garbage-collects the finished Job, Argo can re-create it, and because
`helm.sh/hook-delete-policy: before-hook-creation` deletes the previous object
first, that re-creation re-runs the `check api` Job on a loop bounded only by
the sync interval.

The same interaction exists for every Job that carries a TTL in this repository
already, so the behaviour is not new to the cluster. If churn is observed, the
contained fix is to stop Argo managing that one Job rather than to remove the
TTL, for example by extending the Application's `ignoreDifferences` for
`batch/Job`/`cert-manager-startupapicheck`, or by adding
`SyncOptions: PruneLast`/resource-exclusion settings. That is an Argo Application
change and is deliberately not made here.

Runtime confirmation belongs to the operator: after the next sync that changes
this Application, let the Job finish, wait an hour, and check both that the Job
object is gone and that it has not been re-created on subsequent syncs. Measuring
immediately, or before a sync, shows nothing either way.

## Evidence

Checked offline in this worktree with the repository toolchain
(`.quality-tools/bin`) on `PATH`, kube-linter 0.8.3 - the same version the
`manifests` gate uses:

```sh
# render just the Job through the gate's own renderer, then lint it
kube-linter lint /tmp/cm-job.yaml --format json
```

Before the change that render reported
`job-ttl-seconds-after-finished` ("Standalone Job does not specify
ttlSecondsAfterFinished"). After the change the Job renders with
`ttlSecondsAfterFinished: 3600` and that check reports nothing; the only finding
left in the isolated single-object file is `non-existent-service-account`, which
is an artefact of linting the Job on its own without the ServiceAccount object
that the same release renders.

`make manifests` should therefore move from 777 blocking findings to 776 across
the same 72 targets, with every other finding unchanged.

For reference, the same change measured on a branch that also renders the
unconsumed chart roots in a placeholder namespace instead of `default` reads
762 became 761; the 15-finding offset is that unrelated change removing
`use-namespace` findings, not this one.

## Not changed here: the other three job-ttl findings

The rule's official description is "Indicates when standalone jobs do not set
ttlSecondsAfterFinished **and when jobs managed by cronjob do set
ttlSecondsAfterFinished**", with remediation "Set `Job.spec.ttlSecondsAfterFinished`.
Unset `CronJob.Spec.JobTemplate.Spec.ttlSecondsAfterFinished`." So the four
findings in this class are not the same problem:

| Object | Kind | Current state | Finding text |
| --- | --- | --- | --- |
| `cert-manager-startupapicheck` | Job | was unset, now 3600 | fixed by this change |
| `rancher-post-delete` | Job | unset | "Standalone Job does not specify" |
| `rancher-pre-upgrade` | Job | unset | "Standalone Job does not specify" |
| `observer-membership` | CronJob | `jobTemplate` already 600 | "Managed Job specifies ttlSecondsAfterFinished which might conflict..." |

`observer-membership` is the inverted case: kube-linter wants the TTL **removed**
because `successfulJobsHistoryLimit: 1` / `failedJobsHistoryLimit: 2` already
prune history, and it flags *any* TTL inside a CronJob `jobTemplate`. A synthetic
render confirms both directions: a `CronJob` with the TTL reports the "Managed
Job" variant and one without reports nothing. Clearing it therefore means
deleting a working retention setting, which is a behaviour change to a CronJob
whose TTL is currently the only thing bounding its finished Job objects, and is
left to the owner alongside the two vendored rancher hook Jobs.
