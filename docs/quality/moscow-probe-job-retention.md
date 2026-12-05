# Moscow probe Job: retained evidence before automatic cleanup

`deploy/public-web/moscow-wire-check/job.yaml` renders
`moscow-private-off-check`, a one-shot operator check that is not an Argo
Application. Kustomize renders it in four directories and each rendering is the
same Job:

| Render path | Extra argument appended to the check command |
| --- | --- |
| `deploy/public-web/moscow-wire-check` | none |
| `deploy/public-web/moscow-wire-active` | `active` |
| `deploy/public-web/moscow-vpn-tls-check` | `vpn-tls` |
| `deploy/public-web/moscow-solver-wire/client` | `solver` |

The three derived kustomizations patch only
`/spec/template/spec/containers/0/command/-`, so every rendered Job now carries
the `ttlSecondsAfterFinished: 3600` added to the base Job.

## Why a TTL is safe here

The Job has no evidence that outlives it. Its verdict is a single line printed
by the container at `check.py:136`, `restartPolicy: Never` keeps that output in
the Pod until the Job is deleted, and the rendered bundle holds no other
finished Job. The directory's `README.md` already tells the operator to "Read
the verdict and remove the Job and its Pods before removing the policy and
script." So retention is bounded by the operator reading the log, not by
anything stored in the Job object.

`ttlSecondsAfterFinished` is counted from the moment the Job finishes, not from
the moment the bundle is applied. It removes the Job object and the Pod that
holds the verdict log; it does not touch the NetworkPolicy, the ConfigMap
holding the script, or any cluster state the check reads. The base Job is
already capped by `activeDeadlineSeconds: 100` and `backoffLimit: 0`, so it
reaches a finished state within about 100 seconds in every path, and one hour
after that is generous room to read the verdict.

What the window costs if it is missed is the Pod log, not only the Job object.
An operator who reads later than the TTL finds neither and has to re-run the
probe; nothing else in the bundle disappears with them. Deletion itself is not a
deadline: expiry only makes the Job eligible for removal, and controller
processing can delay the actual deletion by an unknown amount.

The three sibling directories hold only a `kustomization.yaml` that points back
at this base, so the inherited value is the only TTL anywhere under
`deploy/public-web/`; a 3600-second TTL is the same retention already used by
other one-shot render paths such as
`deploy/monitoring/otel-application-credentials.yaml:219`.

## Evidence and limits

Checked offline in this worktree, with the repository toolchain
(`.quality-tools/bin`) on `PATH`:

```sh
kubectl kustomize deploy/public-web/moscow-wire-check > /tmp/render.yaml
kube-linter lint /tmp/render.yaml
```

Before the change each of the four render paths reported one blocking error,
`job-ttl-seconds-after-finished`, and no other error; kube-linter 0.8.3 is the
same version the `manifests` gate uses. After the change each path reports zero
errors, and `kubectl kustomize` still renders the same Job with the appended
argument in the expected position.

This change does not touch the `manifests` gate count. That gate renders only
the paths listed in `deploy/argocd/apps`, and these four directories are not
among them, so the Job was never counted by the gate. The
`job-ttl-seconds-after-finished` findings the gate does report are inside
rendered releases (`cert-manager`, `monori`, `rancher`, `thanos`) and stay with
their chart owners.

Correction to an earlier revision of this note: it stated the gate's total there
as "787 findings" and said the remaining findings were among those four releases.
Both are now measured rather than recalled. On `origin/main` (`2af601aa0`) the
gate reports 777 blocking findings across 72 targets, of which
`job-ttl-seconds-after-finished` accounts for four, all of them in the releases
named above. Use the gate output as the source for any count, and note that
`make manifests` is currently not scheduled in CI
(`docs/quality/ci-manifests-gate-scheduling.md`), so a green pull request is not
evidence about this number.
The `yaml` gate and its formatting checks are unaffected: the added line is one
plain integer field well under the line-length limit.

Runtime confirmation still belongs to the operator who runs the probe: apply the
rendered bundle, read the verdict from the Pod log, then check for cleanup only
after the hour has passed since the Job reported completion. Measuring from
application, or finding the Job still present shortly after expiry, is not a
failure of this change. A private-off verdict from this Job does not prove
public termination, and that limitation is unchanged.
