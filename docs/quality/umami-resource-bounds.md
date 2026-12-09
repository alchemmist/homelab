# umami: add resource bounds to the main container

## What was wrong

The `umami` main container in `charts/umami` had no CPU or memory requests or
limits. kube-linter reported `unset-cpu-requirements` and
`unset-memory-requirements` for the release.

## Fix

Apply the exact numbers already recorded for the umami container in the
project's own reviewed resource catalog,
`ansible/vars/container-resources.yml`:

```yaml
resources:
  requests:
    cpu: 10m
    memory: 384Mi
    ephemeral-storage: 64Mi
  limits:
    memory: 768Mi
    ephemeral-storage: 1Gi
```

CPU is requested but **not capped** (`removeCpuLimit: true` in the catalog):
Umami is bursty analytics traffic; a hard CPU cap would throttle ingest spikes
without protecting the node (memory is the real risk).

## Closed-root owner digest

`umami` is a closed-root native owner (`services/public_entry/routes/umami.py`).
The Deployment `DEPLOYMENT_SHA256` was refreshed from
`aa980e6ebb22292047e7ac8b2eba48f72d6ca413ba327a8707c67c3475e4562c` to
`ab294888671edc8f6b6c4594bfd93cac3f79262ed3f67f595715ee31adce5911`.

The only new field in the render is the `resources` block; image, env, envFrom,
probes, ports, node pin, Ingress and Service are unchanged, so the native HTTPS
route rule, priority and backend still describe the same workload.

## Metric impact

Closes two kube-linter findings for `umami`:

- `unset-cpu-requirements`
- `unset-memory-requirements`

Net: **−2** blocking findings.
