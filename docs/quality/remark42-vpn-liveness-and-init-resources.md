# remark42: service-vpn liveness and prepare-theme resource bounds

## What was wrong

1. The `remark42` Pod has a `service-vpn` sidecar (Xray VPN) and an
   `prepare-theme` init container. The sidecar had a readiness probe but no
   liveness probe, so a hung Xray process remained in the Pod indefinitely.
   The init container had no CPU or memory bounds.

## Fixes

### service-vpn liveness probe

Mirror the existing TCP socket check as a liveness probe with a conservative
grace window (`initialDelaySeconds: 30`, `periodSeconds: 30`,
`failureThreshold: 5`). Xray briefly closes the listener during config reloads;
the threshold prevents a restart for a single transient miss.

This is the same pattern applied to `img-proxy` in PR #909.

### prepare-theme resource bounds

`prepare-theme` copies and concatenates two small CSS files. The same
`20m/32Mi → 200m/128Mi` budget used by the adjacent `prepare-service-vpn`
init container applies: it performs a comparable amount of I/O with files
bounded by a 2 Mi `emptyDir`.

## Closed-root owner digest

`remark42` is a closed-root native owner. The Deployment SHA256 in
`ci/quality/closed_root_owners.eligible()` was refreshed to match the new
rendered shape.

## Metric impact

Closes three kube-linter findings for `remark42`:

- `no-liveness-probe` (service-vpn sidecar)
- `unset-cpu-requirements` (prepare-theme init container)
- `unset-memory-requirements` (prepare-theme init container)

Net: **−3** blocking findings.
