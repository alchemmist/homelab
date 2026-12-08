# img-proxy: service-vpn sidecar liveness probe

## What was wrong

The `img-proxy` Pod has two containers: `nginx` (the image-resize proxy) and
`service-vpn` (an Xray sidecar that routes outbound requests through a VPN
tunnel). `service-vpn` had a readiness probe but no liveness probe.

Without a liveness probe a crashed or hung Xray process stays in the Pod
indefinitely. Readiness removes the Pod from the Service endpoint but does not
restart the container, so the Pod never recovers without a manual rollout.

## Why the TCP exec probe is safe here

`service-vpn` has no HTTP interface. The existing readiness probe uses a
`python3 -c` socket check against `127.0.0.1:18443` (the Xray local SOCKS
listener). Reusing the same command as a liveness probe is correct: if Xray
is no longer listening on that port, the process is not serving traffic and
the Pod should restart.

## Graceful threshold

Xray briefly closes the listener during configuration reloads. The liveness
probe uses `initialDelaySeconds: 30`, `periodSeconds: 30`, and
`failureThreshold: 5`, so the container must be unreachable for a continuous
2.5-minute window before Kubernetes restarts it. This is well outside the
reload window observed in production.

## What was deliberately not changed

- **`non-isolated-pod`**: img-proxy has no NetworkPolicy. Adding one would
  require auditing all callers of the image-resize endpoint across the
  cluster, which is a separate policy change.
- **Probe port 18443 is not declared as a `containerPort`**: `service-vpn`
  listens only on `127.0.0.1` (loopback). Declaring a `containerPort` for a
  loopback-only port adds no observable benefit to Service routing and would
  mislead readers into thinking the port is exposed.

## Metric impact

Closes one kube-linter finding for `img-proxy`: `no-liveness-probe`.
