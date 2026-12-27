# Public registry upload disconnects — 2026-12-12

Scope: intermittent `Publish verified SPI image` failures on a green `main`.
Investigation only. No ingress, network or Traefik configuration was changed here.

## Conclusion

The failure is the upload path, not the build. A re-run of the same job published
successfully, so the defect is not in the workflow, the image, or credentials.

Both earlier explanations were wrong, including the uplink-saturation one that gave this
file its name, and the measurement that settles it is the pairing of the CI job duration
with `harbor-registry`'s own disconnect log.

For every failed push the upload ends at the moment the registry reports
`client disconnected`, within 0.7 s:

| run | push duration | bytes copied when it died | implied throughput |
| --- | --- | --- | --- |
| 48990081492 | 62.1 s | 2.77 MB | 0.045 MB/s |
| 48990730278 | 63.1 s | 1.49 MB | 0.024 MB/s |
| 48992110964 | 62.5 s | 12.94 MB | 0.207 MB/s |
| 48990592602 | 63.8 s | 18.30 MB | 0.287 MB/s |

Successes finish in 9.8 s, 14.0 s, 16.1 s, 23.5 s and 31.4 s, and produce no disconnect
line at all.

The implied throughput spans a 12x range while every CI-measured push dies in a five-second
band, 62.1 s to 63.8 s (a later registry-side measurement narrows it further, below). That is
the signature of a fixed deadline, not of contention: if the uplink were
saturated, elapsed time would spread and depth would be the stable quantity. Here the
clock is stable and the depth is what varies, so the client dies on a timer at roughly 60 s
wherever the byte stream happens to be. The build side is identical across these runs,
which is why the same image pushes in 10 s at one hour and fails at 62 s in another.

So the defect is a deadline on the upload path, and the registry log names it exactly. The
`harbor-registry` structured line `client disconnected during blob PUT` carries
`http.response.duration` and `copied`, so the deadline can be read without the CI job at all.
Across all 15 disconnects in a 9 h window the duration is 59.918 s to 59.998 s, while the
bytes copied at the cut ranges from 1.49 MB to 18.30 MB and the fraction copied from 0.08 to
0.97. Same wall-clock cut every time, depth all over the place: a fixed 60 s cap, not
contention and not a slow trickle.

The line also carries `error="unexpected EOF"`, `http.request.remoteaddr` of a
`kube-system/traefik` pod IP (both replicas appear), and `contentLength` of the whole blob.
TLS is terminated at Traefik and Traefik multiplexes upstream, so "client" in that log means
the Traefik-to-core connection, and `unexpected EOF` on the read side means the downstream
(buildkit, through Traefik) went away. It is not the registry closing on its own. The 15
disconnects in the window, read straight from the registry log:

| cut (UTC) | contentLength | copied | fraction | duration |
| --- | --- | --- | --- | --- |
| 13:22:13 | 15.78 MB | 12.12 MB | 0.77 | 59.998 s |
| 13:59:21 | 4.25 MB | 1.85 MB | 0.44 | 59.918 s |
| 14:11:25 | 4.05 MB | 2.00 MB | 0.49 | 59.996 s |
| 14:11:27 | 18.89 MB | 1.54 MB | 0.08 | 59.992 s |
| 14:46:39 | 15.78 MB | 12.73 MB | 0.81 | 59.995 s |
| 15:15:55 | 4.25 MB | 2.77 MB | 0.65 | 59.992 s |
| 15:20:57 | 18.89 MB | 18.30 MB | 0.97 | 59.998 s |
| 15:23:28 | 15.78 MB | 1.49 MB | 0.09 | 59.991 s |
| 15:30:02 | 15.78 MB | 1.80 MB | 0.11 | 59.994 s |
| 15:30:03 | 18.89 MB | 7.85 MB | 0.42 | 59.995 s |
| 15:35:38 | 18.89 MB | 12.94 MB | 0.69 | 59.990 s |
| 15:41:42 | 18.89 MB | 2.05 MB | 0.11 | 59.996 s |
| 15:58:03 | 4.05 MB | 2.15 MB | 0.53 | 59.995 s |
| 18:21:35 | 15.78 MB | 10.17 MB | 0.64 | 59.996 s |
| 18:27:51 | 15.78 MB | 10.29 MB | 0.65 | 59.993 s |

The duration column is the whole story: it does not move, and everything else does.

So the 60 s cap sits between buildkit and Traefik, on the client/uplink side of the public
edge, in a place no server config in this repo reaches. `readTimeout` is already 0 s on both
websecure and web, and there is no other timeout knob on either Traefik, which is consistent
with the deadline surviving every change on the server side.

The Traefik HTTP router on `harbor.socrat` is also not the owner, which is worth stating
because `forwardingTimeouts` defaults to 30 s and would look like a candidate. The Harbor
route is a plain networking `Ingress` with no Traefik CRD in the namespace, and no
Traefik instance declares `forwardingTimeouts`, so the router timeout is the default of
no limit. No server layer sets a body deadline between 1.2 s and 60 s.

That leaves the client side. The measurement fixes the length of the cut but not its
mechanism or its owner. Similar durations do not by themselves rule out variable bandwidth,
and they do not identify which component cancels the request; the registry log only shows the
connection Traefik holds to core closing. Successful pushes have no recorded byte count or
per-blob timing here, so slow-throughout and stall-then-cut are not separated by this data.
A plausible shape is a few seconds of good throughput followed by a stall that runs out the
window, which fits 2.77 MB in 62 s and 1.49 MB in 63 s better than a flat 0.03 MB/s, but that
is inference. The stall and the timer that fires are not in any log available here, so the
mechanism and the owner both stay hypotheses until the client is measured directly.

## A removed timeout is not the same as no timeout

The section this one replaces argued that a scattered disconnect depth ruled out a fixed
read timeout. The depth argument was sound and the conclusion drawn from it was not, and
that is what cost the extra investigation: depth varies because the client is the thing
that dies, and it dies mid-stream wherever the bytes happen to be at 60 s. Elapsed time,
not depth, is the discriminator, and elapsed time is constant. Kept as a note because the
inverse mistake is easy to repeat here.

What `496bc2aa` removed was Traefik's default 60 s body-read deadline on `web` and
`websecure`, pinned by
`test_home_ingress_disables_request_body_deadline_preserving_arguments` in
`tests/medium/test_harbor_gitops_runtime.py`. That change stands and is correct; it is
simply not the whole path. Do not revert it. The remaining 60 s belongs to another layer
and needs its own fix.

## Every server layer is read, not assumed

The push path is `harbor.socrat.alchemmist.xyz` -> `kube-system/traefik` -> `harbor-core` ->
`harbor-registry`. Each hop was read from the live cluster:

- Traefik `3.7.13`, args contain `respondingTimeouts.readTimeout=0s` on both `web` and
  `websecure`. Upstream defaults are `readTimeout` 60s, `writeTimeout` 0s, `idleTimeout`
  180s, so the one default that could cut a request body was already disabled and the two
  that remain cannot: `writeTimeout` is off and `idleTimeout` only fires on an idle
  connection, which a streaming upload is not.
- `harbor-ingress` has no timeout annotations, only `proxy-body-size: 0`, and its class is
  the in-cluster Traefik controller.
- Harbor core carries no timeout configuration at all.
- Harbor's front nginx sets `proxy_read_timeout 900` and `proxy_send_timeout 900`.
- The registry's `idletimeout: 60s` is in the redis pool block, not the HTTP server. Do not
  read that as the upload deadline; it is not.

Corroborating this, `harbor-core` logs `http: proxy error: context canceled` at each failure
timestamp. That is Go's phrase for the downstream going away, so the cancellation arrives
from the client side of Traefik rather than from anything in Harbor.

## Evidence against the OOMKill

`traefik-edge` had ten restarts, last OOMKilled at 13:28:39 UTC on 2026-12-12. The disconnects
recorded in the conclusion table run 13:22 to 18:27 UTC the same day: the first one is actually
before that restart, so it cannot be caused by it, and the rest are one to five hours later.
No disconnect lines up with a restart. Correlation is absent. The 00:00-09:00 UTC window is
clean. The daytime clustering looked like contention when this was written; the duration
table in the conclusion shows a fixed deadline instead, so what clusters is other people's
pushes, not bandwidth.

## Correction to an earlier claim in this same record

This record first said the repeated
`middleware "identity-socrat-password-self-service@kubernetescrd" does not exist` line
was only an informer/logger message and that nothing was wrong. That was wrong, and the
cause was tooling, not the cluster: `kubectl get ingress identity/foo -o jsonpath=...` is
malformed, kubectl rejects it, and the empty result was read as "annotation absent".
Re-read namespace-scoped, the annotation is present and does reference that middleware.

The reference is unresolvable as written, and there are two distinct problems, not one.
`Middleware` is namespaced. The annotation `identity-socrat-password-self-service@kubernetescrd`
on an Ingress in namespace `X` names a Middleware literally called
`identity-socrat-password-self-service` in namespace `X`. The real object is `socrat-password
-self-service` in namespace `identity` (verified present). So the reference misses on two
counts: the leading `identity-` is not stripped, and the namespace it resolves into is the
Ingress namespace, not `identity`. The two fixes are therefore not equivalent. Moving or
copying the Middleware into the Ingress namespace does not help on its own, because the object
is still named `socrat-password-self-service`, not the `identity-`-prefixed name the annotation
asks for; and relabelling it `identity-`-prefixed without moving it into the Ingress namespace
still leaves it in `identity`, which a non-cross-namespace reference cannot read. With
`allowCrossNamespace=false`, a working reference needs the correct name in the Ingress's own
namespace.
The generated manifests carrying the reference trace to these chart/source locations
(the runtime `Ingress` objects are rendered from them, so name the source, not a manifest
line a reviewer cannot open):

- `ansible/roles/authentik/files/password_self_service.py`
- `charts/rustfs/templates/browser-routes.yaml:32`
- `charts/traefik-edge/templates/vpn-transit.yaml:31`

### What the objects actually look like

`traefik-edge` starts with `--providers.kubernetescrd.namespaces=argocd` and
`--providers.kubernetescrd.labelselector=homelab.alchemmist.xyz/edge-transport=argocd`.
A Middleware outside `argocd` with that label is never watched, so it is unavailable
whatever name a router asks for. That is the second reason the self-service reference is
dead: the name is wrong and the object is out of scope.

Its ClusterRole is narrower than the args imply and grants only `ingressclasses` and
`nodes`, but that is not the whole permission set: `charts/traefik-edge/templates/crd-rbac.yaml`
renders one `Role` per entry in `kubernetesCRD.namespaces`, and that list is exactly `[argocd]`
in `charts/traefik-edge/values.yaml`. The live cluster confirms it: a single Role
`traefik-edge-crd` and its RoleBinding exist in namespace `argocd` and nowhere else. That Role
gives the service account `get`/`list`/`watch` on `middlewares`, `ingressroutes` and the other
Traefik CRDs, but only inside `argocd`. The ClusterRole governs cluster-scoped types; the Role is
what lets the provider read the CRDs inside its one watched namespace. So the dead self-service
reference is not an RBAC gap; the object is in `identity`, which is outside the watched set.

### Why it is not a security gap, and what it does cost

Both affected hosts stay authenticated, checked from outside:

- `rustfs.socrat.alchemmist.xyz` still 302s to the Authentik OAuth authorize endpoint;
  its `goauthentik` proxy enforces authentication on its own.
- `auth.socrat.alchemmist.xyz` answers `server: nginx`. The 302 from `/change-password`
  carries `?next=%2Fchange-password`, which is Authentik's own redirect and not what the
  Traefik `redirectRegex` would produce.

The cost is log volume: about 5 `ERR` per second for the self-service route plus one
`WRN` per second for `maxResponseBodySize`, continuous. That is what makes the
`traefik-edge` log hard to read during an incident.

## Do not apply the obvious-looking fix to those three references

The name prefix looks like a typo and the same-namespace spelling looks like the standard
answer. Both are traps here, and rendering the chart is what shows it:

- `rustfs-browser-auth` is a ForwardAuth to the Authentik outpost. Resolving it needs the
  consuming Ingress in `argocd`, which changes the ArgoCD application owner and the
  namespace those `identity`-host routes are reconciled from.
- `traefik-edge-vpn-msk-only` is an `ipAllowList` that gates
  `/connect-4e15326936f20a7a4f2cac67` on `vpn.alchemmist.xyz` to `10.250.0.40/32` and
  `127.0.0.1/32`. Today the reference is unresolved, and a Traefik router whose middleware
  is missing does not build its handler chain, so this is not a silently-open gate; what
  reaches that path instead (a catch-all, or a connection reset) is a Traefik behaviour this
  record does not claim to have pinned. Fixing the reference changes that path either way and
  applies a real restriction, and the backend on port 32087 is a Trojan listener
  rather than HTTP, so a working gate may not behave the way an HTTP test suggests.

Three tests assert the current references
(`tests/medium/test_rustfs_unified_origin.py`,
`tests/medium/network/test_traefik_edge_crd.py`,
`tests/integration/apps/test_xui_auth_gateway.py`). They are not stale expectations to
rewrite: they record that these routes ship this way on purpose, so changing one needs
the VPN path exercised, not just a green render.

## Open items, all outside the CI task

- The 60 s cap is on the client/uplink side of the public edge, where no config in this repo
  reaches. Mitigations that do not touch the ingress: push from inside the cluster (the CI
  runner path is the one that hits the cap), split the build into smaller layers so each PUT
  finishes inside 60 s, or find and raise the client-side timer on the runner. A server-side
  fix is not available; do not spend a rollout looking for one.
- `traefik-edge` is capped at 192 Mi in `charts/traefik-edge/values.yaml` and warns that
  `maxResponseBodySize` is unset. Real memory-exhaustion path, but on a controller that
  carries no registry traffic, so it is hygiene rather than incident work. Raising the
  limit means a rollout of the ingress that fronts about twenty hosts, so it needs an
  explicit operator go-ahead plus an update to
  `docs/platform/kubernetes/resource-budgets.md`.

## Which controller carries registry traffic, and what can still be measured

`harbor.socrat.alchemmist.xyz` resolves to the LoadBalancer addresses `192.168.0.23` and
`192.168.0.24`. Those belong to `kube-system/traefik` (two replicas, `websecure` on
`:8443`, memory limit 512Mi). It is not `traefik-edge`, which binds `:443` on one node and
whose ClusterRole reaches only `ingressclasses` and `nodes`.

That matters for three earlier conclusions:

- `--entryPoints.websecure.transport.respondingTimeouts.readTimeout=0s` and the matching
  `web` setting are live on `kube-system/traefik`. `charts/traefik-edge` renders no such
  argument, so the "uncommitted drift on the live server against `origin/main`" noted
  above was a comparison against the wrong chart. There is no drift to reconcile there.
- `kube-system/traefik` sets no `maxResponseBodyBytes` at all, so the 18 Mi figure quoted
  earlier does not describe the path registry pushes take either.
- The `maxResponseBodySize` warning and the 192Mi limit belong to a controller that never
  sees a registry blob. They are worth fixing on their own merits, not as incident work.

## Dead ends, recorded so nobody re-walks them

Each was checked and produced nothing:

- No OOM and no kill in `journalctl -u k3s` or `dmesg` on either node across the failure
  window; no `tc` qdisc shaping on the uplink.
- `svclb-traefik-*` restarts look alarming but are old: last ones 2026-11-30 and
  2026-12-01, reason `Unknown` exit 255, which is node restart rather than OOMKill.
- `kube-system/traefik` logs at INFO with access logs off, so its log contains the word
  `harbor` zero times, and Harbor pushes produce no Traefik log line at all. Its `ERR`
  lines look relevant and are not: `Error while handling TCP connection ... read:
  connection reset by peer` appears at 18:15:50, 18:21:36 and 18:27:52, and two of those
  sit about a second after two confirmed push failures. Wrong traffic. The upstream is
  `10.43.25.232:443`, which is `public-entry-private/local-entrance`, on listener `:19443`
  (`sharedweb`); Harbor core is `10.43.2.168` and arrives over `websecure`.
- Prometheus is reachable and useful, but not where the old record said and not for the
  series you would reach for first. It lives in `cattle-monitoring-system`, not
  `monitoring`; the fastest read is
  `kubectl -n cattle-monitoring-system port-forward svc/prometheus-operated 9090:9090`
  then `curl -G localhost:9090/api/v1/query --data-urlencode 'query=up'` (the endpoint
  returns a bad-data error with no `query` parameter); `exec` into the Prometheus pod fails because
  the distroless image has no shell. Three traps in the Traefik metrics there:
  `traefik_entrypoint_requests_bytes_total` is the request-side counter, distinct from
  `traefik_entrypoint_responses_bytes_total`. On this entrypoint it reads ~35 bytes per request
  with 100-plus requests completing while its 30-minute increase is 0, which means it does not
  reflect in-flight or cut-off upload bodies; query the responses counter if you meant response
  volume, and neither one shows an interrupted request body, so a rate of 0 does not mean an
  idle listener. `traefik_router_*`
  series are absent, so nothing can be attributed to a host or service. And the histogram
  `traefik_entrypoint_request_duration_seconds`.bucket carries method labels `GET`, `POST`,
  `HEAD`, `OPTIONS`, `DELETE`, `CONNECT` and `EXTENSION_METHOD`, and no `PUT` series exists on
  any entrypoint over a 24 h window (this Traefik keeps `PUT` as a method label, so its absence
  here is an observation worth noting, not a proven Traefik limitation). Either way the registry
  blob upload is invisible to that histogram, which is the practical point. Read it as requests
  Traefik finished, not traffic it carried. A cluster-wide query for the `le=60` bucket returns
  only apiserver and etcd families, and a query for any family whose `+Inf` count exceeds its
  300s count returns nothing at all. No HTTP histogram in this cluster spans 60 seconds, so a
  62 s request is not recorded anywhere and its absence from the Traefik metrics is expected,
  not exculpatory.

Every server layer is now read rather than assumed, so there is nothing left to read on
the home side. What would actually advance this is measuring the client: a push from inside
the cluster, or one push with Traefik access logging on, to see whether the connection stalls
or runs slow throughout. Without that, the client-side explanation is the best remaining but
is not proven, and no config change in this repo is justified by it.

## Repro notes

Registry logs are in namespace `harbor`; the failure signature is
`client disconnected` during blob `PUT`. `harbor.socrat.alchemmist.xyz` resolves to a
single address, so there is no second path to compare against from outside.
