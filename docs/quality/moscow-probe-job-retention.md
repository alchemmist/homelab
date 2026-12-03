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

`ttlSecondsAfterFinished` removes the Job object, and its Pods, one hour after
the Job finishes. It does not touch the NetworkPolicy, the ConfigMap holding the
script, or any cluster state the check reads. The base Job is already capped by
`activeDeadlineSeconds: 100` and `backoffLimit: 0`, so it reaches a finished
state within about 100 seconds in every path. One hour is therefore generous
room to read the verdict. The three sibling directories hold only a
`kustomization.yaml` that points back at this base, so the inherited value is
the only TTL anywhere under `deploy/public-web/`; a 3600-second TTL is the same
retention already used by other one-shot render paths such as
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
among them, so the Job was never in the gate's 787 findings. The remaining
`job-ttl-seconds-after-finished` findings are inside rendered releases
(`cert-manager`, `monori`, `rancher`, `thanos`) and stay with their chart owners.
The `yaml` gate and its formatting checks are unaffected: the added line is one
plain integer field well under the line-length limit.

Runtime confirmation still belongs to the operator who runs the probe: apply the
rendered bundle, read the verdict from the Pod log, and note that the Job object
is gone within the hour. A private-off verdict from this Job does not prove
public termination, and that limitation is unchanged.
