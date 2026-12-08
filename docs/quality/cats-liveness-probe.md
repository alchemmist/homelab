# cats: add a liveness probe

## What was wrong

The `cats` Deployment had a readiness probe (`GET /` on port 5173) but no
liveness probe. If nginx enters a state where it holds the port but stops
serving (file-descriptor exhaustion, worker-process wedge), the Pod stays
"Ready" forever and kubelet never restarts it.

## Fix

Add a liveness probe with the same `GET /` target as the existing readiness
probe, with a looser period (30 s vs 5 s) to avoid restart storms on transient
stalls.

The image is nginx with `try_files $uri $uri/ /index.html` (verified in the
pinned digest's `conf.d/default.conf`), so `GET /` returns the SPA's
`index.html` (200) — the exact endpoint the readiness probe already exercises
in production. A liveness failure therefore means "index.html is no longer
reachable", which is a real unhealthy signal.

## native_bundle digest refresh

`cats` is a native HTTPS owner in `services/public_entry/native_bundle.py`
(`PINS["cats"]`). The `fragment()` function hashes the rendered docs and raises
`ValueError(DRIFT)` when the digest does not match, so `test_native_web_bundle`
failed for `cats` immediately after the liveness was added. The pin was updated
from `f908771a1236132654fa9fd74137a728ec333db46b8b106378ff73c8a72a5fee` to
`d186471096f17ed57e9c5b656c26a9659c1e1cc24f3d59619f3e607f6ae5659c`. The only
change in the render is the new `livenessProbe` block; image, ports, resources,
Service, Ingress and TLS are unchanged, so the native route rule and backend
still describe the same workload.

## Metric impact

Closes one kube-linter finding: `no-liveness-probe: cats`.

Net: **−1** blocking finding (761 → 760).
