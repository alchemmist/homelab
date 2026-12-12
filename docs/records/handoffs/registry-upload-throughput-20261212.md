# Public registry upload disconnects — 2026-12-12

Scope: intermittent `Publish verified SPI image` failures on a green `main`.
Investigation only. No ingress, network or Traefik configuration was changed here.

## Conclusion

The failure is the upload path, not the build. A re-run of the same job published
successfully, so the defect is not in the workflow, the image, or credentials.

The remaining explanation is throughput-related loss while pushing large blobs to
`harbor.socrat.alchemmist.xyz`, and it sits on `kube-system/traefik`, the LoadBalancer
controller that owns those addresses (see below). Two candidates were tested and
eliminated: a request-body deadline, and the `traefik-edge` OOMKill. This is a strong
inference from failure timing and copied byte counts, not a measurement; what would be
needed to measure it is listed under dead ends.

## Evidence against a timeout

Disconnects land at scattered fractions of the blob, between 1.49 MB and 18.3 MB of
roughly 15 MB and 19 MB layers, i.e. 10 % to 97 % copied. A fixed read timeout would
produce a consistent elapsed time, not a random depth. The earlier 60 s home-Traefik
timeout was already removed in `496bc2aa` on 2026-11-04, and that setting is pinned by
the `test_home_ingress_disables_request_body_deadline_preserving_arguments` test in
`tests/medium/test_harbor_gitops_runtime.py`;
`web` and `websecure` currently carry no body-read deadline. Reverting it would
reintroduce a known bug and is not a candidate fix.

## Evidence against the OOMKill

`traefik-edge` had ten restarts, last OOMKilled at 13:28:39 UTC. Fifteen of the sixteen
observed registry disconnects happened between roughly 15:00 and 15:58 UTC, two to
fourteen hours after that restart. Correlation is absent. The 00:00-09:00 UTC window is
clean, and the failures cluster in daytime hours, which matches uplink contention
rather than a process lifetime.

## Correction to an earlier claim in this same record

This record first said the repeated
`middleware "identity-socrat-password-self-service@kubernetescrd" does not exist` line
was only an informer/logger message and that nothing was wrong. That was wrong, and the
cause was my own tooling: `kubectl get ingress identity/foo -o jsonpath=...` is
malformed, kubectl rejects it, and I read the empty result as "annotation absent".
Re-read namespace-scoped, the annotation is present and does reference that middleware.

The reference is genuinely unresolvable. `Middleware` is namespaced, and this chart
family resolves `identity-<name>@kubernetescrd` to a Middleware named `identity-<name>`
rather than `<name>`, so `identity/socrat-password-self-service` is never matched.
`allowcrossnamespace=false` rules out the cross-namespace spelling as a workaround.
Three generated manifests share the bug:

- `ansible/roles/authentik/files/password_self_service.py:58`
- `charts/rustfs/templates/browser-routes.yaml:32`
- `charts/traefik-edge/templates/vpn-transit.yaml:31`

### What the objects actually look like

`traefik-edge` starts with `--providers.kubernetescrd.namespaces=argocd` and
`--providers.kubernetescrd.labelselector=homelab.alchemmist.xyz/edge-transport=argocd`.
A Middleware outside `argocd` with that label is never watched, so it is unavailable
whatever name a router asks for. That is the second reason the self-service reference is
dead: the name is wrong and the object is out of scope.

Its ClusterRole is narrower than the args imply. `traefik-edge-traefik-edge` grants only
`ingressclasses` and `nodes`, so it can list no Middleware, IngressRoute or TCPRoute at
all. The three `ERR` lines are the whole extent of what that provider can misbehave with.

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
  `127.0.0.1/32`. Today that router runs with no gate. Fixing the reference applies a
  real restriction to a live VPN path, and the backend on port 32087 is a Trojan listener
  rather than HTTP, so a working gate may not behave the way an HTTP test suggests.

Three tests assert the current references
(`tests/medium/test_rustfs_unified_origin.py`,
`tests/medium/network/test_traefik_edge_crd.py`,
`tests/integration/apps/test_xui_auth_gateway.py`). They are not stale expectations to
rewrite: they record that these routes ship this way on purpose, so changing one needs
the VPN path exercised, not just a green render.

## Open items, all outside the CI task

- Uplink capacity for large registry pushes is a network decision, not a code change.
  Reducing layer size or pushing from inside the cluster are the available mitigations.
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
- `kube-system/traefik` logs at INFO with access logs off: 3.3k lines in 96h, zero
  containing `harbor`. A proxy disconnect at that level is silent by design.
- The Prometheus token used in this session (`monitoring/prometheus-access`, group
  `ci-reader`) is read-only and returns empty for every query including
  `up`, so no metric-backed throughput or memory series could be pulled. Nothing in this
  record rests on a metric except the values read earlier through the working path.

To go further the next session needs one of: a token that actually returns series, access
logging or at least `log.level=DEBUG` on `kube-system/traefik` websecure for one push, or
a push performed from inside the cluster to separate uplink from proxy. Without one of
those, "uplink saturation" stays an inference from failure timing and copied byte counts,
not a measurement.

## Repro notes

Registry logs are in namespace `harbor`; the failure signature is
`client disconnected` during blob `PUT`. `harbor.socrat.alchemmist.xyz` resolves to a
single address, so there is no second path to compare against from outside.
