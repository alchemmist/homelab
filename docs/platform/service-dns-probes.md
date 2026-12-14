# Blackbox exporter dependency sample

## December 13 scheduled readback

Run `python3 scripts/check-nfs-probe-dns.py --catalog` from the reviewed checkout with PyYAML and the explicit Socrat context. The check reads Kubernetes and Prometheus only. It compares `(service_id, target, module)` with both the live ServiceMonitor and frozen `otel-cluster-config/scrape.yaml`, then requires one successful sample per target per Ready exporter, no more than 30 seconds old. It rejects fresh duplicates, unexpected instances and stale-only pairs. Exit 0 means accepted; 1 means a measured mismatch; 2 means the observation or contract could not be validated. No probe requests are initiated.

Two checks matched all 38 targets and 76 fresh results. 34 targets use Service FQDNs, LMS uses a public HTTPS identity, and `edge-home`, `edge-vps`, `edge-moscow` deliberately check distinct public IPv4 addresses on TCP 443. Replacing those three with a shared domain could check the same entrance multiple times. Their TCP success does not attest DNS, TLS or application health. Historical IP samples for the socrat-0 gateway aged out of the acceptance window. These counts apply only to this probe catalog.

### Verify which address a successful headless probe reached

Use `python3 scripts/check-nfs-probe-dns.py --address-audit` for NFS and add `--gateway` for the socrat-0 gateway. Both are read-only and require PyYAML. Compare the address from the storage play or gateway chart with the live selectorless Service and its sole EndpointSlice. The gateway additionally requires the current Service UID in the slice owner reference, since Argo excludes slices. The check compares the scheduled `probe_ip_addr_hash` with Blackbox v0.29.0's FNV-1a over the IPv4 bytes and requires a successful sample with the same labels and scrape timestamp on both Ready Pods. Both checks passed 2/2 on December 13. This is a drift check, not cryptographic identity, proof of Syncthing device health or permission to change NFS mounts.

## December 11 snapshot

**Historical snapshot.** The later NFS and `syncthing-0` scheduled targets now use Service DNS; see the [current rollout register](service-dns-register.md).

Socrat snapshot: 2026-12-11 19:37 UTC. Consumer: monitoring-service-probes pods. Configuration: `charts/monitoring-k3s/values.yaml` and the live `cattle-monitoring-system/monitoring-service-probes` ServiceMonitor. Values below are observed Prometheus `probe_success` samples grouped by service_id (not application transactions). HTTP paths omitted. No scheduled probes changed.

| ID | Target authority | Module | Address role | Sample values |
| --- | --- | --- | --- | --- |
| blog | blog.blog.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| cats | cats.cats.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| format-quorum | format-quorum.format-quorum.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| image-proxy | img-proxy.img-proxy.svc.cluster.local:80 | tcp_connect | Service DNS | 1, 1 |
| lms | lms.alchemmist.xyz:443 | http_3xx | public redirect probe | 1, 1 |
| monori | monori.monori.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| monori-api | back.monori.svc.cluster.local:8000 | http_2xx | Service DNS | 1, 1 |
| monori-sync | monori-sync.monori.svc.cluster.local:8010 | http_2xx | Service DNS | 1, 1 |
| remark42 | remark42.remark42.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| socrat-home | socrat-home.socrat-home.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| umami | umami.umami.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| status | gatus.uptime-kuma.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| wiki | wiki-runtime-wiki.wiki.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| litellm | litellm.llm.svc.cluster.local:4000 | http_2xx | Service DNS | 1, 1 |
| open-terminal | open-terminal.llm.svc.cluster.local:8000 | http_2xx | Service DNS | 1, 1 |
| open-webui | open-webui.llm.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| searxng | searxng.llm.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| vllm | vllm.llm.svc.cluster.local:8000 | http_2xx | Service DNS | 1, 1 |
| rancher | rancher.cattle-system.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| grafana | kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| prometheus | kube-prometheus-stack-prometheus.cattle-monitoring-system.svc.cluster.local:9090 | http_2xx | Service DNS | 1, 1 |
| alertmanager | kube-prometheus-stack-alertmanager.cattle-monitoring-system.svc.cluster.local:9093 | http_2xx | Service DNS | 1, 1 |
| grafana-mcp | monitoring-grafana-mcp-health.cattle-monitoring-system.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| edge-home | 109.173.40.247:443 | tcp_connect | specific entrance TCP check | 1, 1 |
| edge-vps | 109.120.141.60:443 | tcp_connect | specific entrance TCP check | 1, 1 |
| vpn | traefik-edge-trojan.traefik-edge.svc.cluster.local:32087 | tcp_connect | Service DNS | 1, 1 |
| x-ui | x-ui.x-ui.svc.cluster.local:2053 | tcp_connect | Service DNS | 1, 1 |
| litellm-db | pg-common-rw.postgres.svc.cluster.local:5432 | tcp_connect | Service DNS | 1, 1 |
| umami-db | pg-common-rw.postgres.svc.cluster.local:5432 | tcp_connect | Service DNS | 1, 1 |
| litellm-branding | litellm-branding.llm.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| syncthing-0 | 10.250.0.1:18444 | http_2xx | fixed host | 1, 1 |
| nfs | 192.168.0.23:2049 | tcp_connect | fixed host | 1, 1 |
| n8n | n8n.automation.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| authentik | authentik-server.identity.svc.cluster.local:80 | http_2xx | Service DNS | 0, 1 |
| harbor | harbor-core.harbor.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| argocd | argo-cd-argocd-server.argocd.svc.cluster.local:80 | http_3xx | Service DNS | 1, 1 |
| socrat-bot | socrat-bot.socrat-bot.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| edge-moscow | 91.189.82.238:443 | tcp_connect | specific entrance TCP check | 1, 1 |

## Service probe resolver order

The two `monitoring-service-probes` Pods retain `ClusterFirst` and set
`ndots:4`. The 34 current Service hosts have four dots. A resolver using the
usual `ndots:5` tries search suffixes before these names. Four lets the
exporter try the complete Service name first without changing the HTTP Host,
TLS name, redirects, target labels, IP controls or three-second probe budget.
This changes lookup order, not the nameserver. Search fallback remains possible
on a miss. Redirect destinations with four dots also use the new order. The
separate public-IP exporter and CoreDNS configuration are unchanged.

### Evidence and limits

On 13 December 2026 from 20:03 to 20:08 UTC, join raw scheduled samples on
exporter Pod, service ID, target and scrape timestamp. Of 80 negative results
outside Gatus and the three IP controls, 60 spent over 2.5 seconds in
`probe_dns_lookup_time_seconds`. All 361 sampled IP controls succeeded. For
Gatus, 43 of 44 failures had `probe_http_status_code` 200 near the probe
deadline. Headers alone do not prove a complete response. Do not attribute
these failures solely to DNS. Client lookup time includes transport and retry
time; it does not measure CoreDNS processing in isolation.

In a network-disabled Linux container, the pinned v0.29.0 amd64 exporter
binary queried a synthetic loopback DNS server with three search suffixes
(`demo.svc.cluster.local`, `svc.cluster.local`, `cluster.local`). It answered
A for `test.demo.svc.cluster.local`, returned no AAAA records for that name
and NXDOMAIN for suffix-expanded candidates. Both HTTP and TCP probes went
from four candidate names (eight queries) to one (two queries) for this
successful lookup. A two-dot control retained four candidates, literal IPv4
used none, and a nonexistent Service still failed under both settings. This
is not a packet capture of the live Pods or a production latency guarantee.

### Rollout and rollback

Use the reviewed GitOps rollout with zero unavailable and one surge replica.
Allow temporary extra series during overlap. Require both replacement Pods
Ready on distinct hosts and a fresh `--catalog` result after convergence.
Compare at least 15 minutes per exporter before and after: sample counts,
negative results, lookup times above 2.5 seconds and HTTP transfer times.
Use matching service IDs rather than assuming old Pod names survive. Check
LMS, the three IP controls and Gatus separately. A gap is not a success.
If target identity, resolution or delivery regresses, revert the Pod DNS
change through Git. Do not change global DNS, deadlines or alert routing.

## Compare two scheduled probe windows

Run this from a reviewed checkout for each settled 15-minute window. Use an
integer UTC end time in seconds, after the last scrape has been ingested. Use
an instant query with a range selector, not `query_range`: resampling can
repeat an old gauge or match measurements from different scrapes. No requests
to the monitored targets are needed.

```bash
end=1797197100
query='{job="service-probes",__name__=~"probe_success|probe_dns_lookup_time_seconds|probe_http_status_code|probe_http_duration_seconds",phase=~"|transfer"}[15m]'
encoded=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$query")
proxy=/api/v1/namespaces/cattle-monitoring-system/services/http:kube-prometheus-stack-prometheus:9090/proxy
kubectl --context Socrat --request-timeout=25s get --raw "$proxy/api/v1/query?query=$encoded&time=$end" |
  uv run --locked python scripts/probe_window.py "$end"
```

Exit 2 means invalid input or unverified coverage, 1 means complete coverage
with observed failures, and 0 means no observed failures with complete
coverage. Require two stable exporter Pod names, 180 samples per catalog
entry per Pod, spacing of 2.5–7.5 seconds and no boundary gap above 7.5
seconds. Even benign jitter or rollout overlap can invalidate a comparison.
The report does not verify historical Pod readiness, module identity or node
placement. Check those separately and use `--catalog` for current identity.
Do not compare counts across catalog changes or count a rejected window as
healthy. Missing raw history is not recoverable from a downsampled graph.

The join uses Pod, service ID, exact configured target and exact sample time.
A failed HTTP request with status zero can lack a transfer phase. Other HTTP
samples require it. `internal` excludes Gatus (`status`), LMS and literal IP
controls (`edge`). Absent counter keys mean zero within a covered group.
Failure counters overlap: a probe can receive 200 and fail while reading the
body. Lookup above 2.5 seconds and transfer above one second are diagnostic
cuts, not alert thresholds. Neither proves which component caused a timeout.
Use `failed_http_zero_slow_lookup` for failed probes with both an explicit
zero HTTP status and slow lookup, and `failed_http_200_transfer_over_1s` for
failures with status 200 and a long transfer. These are same-sample subsets
of `failed_http_zero` and `failed_http_200`, not additional failures. TCP
probes and missing status samples never count as observed HTTP zeros. A zero
means no HTTP status was recorded, not necessarily that DNS failed.

## Gatus read cache acceptance (#965)

The singleton uses PostgreSQL, not memory-only storage. The pinned
[Gatus SQL store](https://github.com/TwiN/gatus/blob/d255d0cd4d69ce818574cfdb3a7e82407e6559d7/storage/store/sql/sql.go)
loads keys in a transaction and looks up each status in turn. Write-through
caching can reduce repeated reads across the relay when the writer moves.
Cold reads still need SQL. Refresh adds work on writes and happens before
commit; a failed commit can leave an uncommitted observation visible in
memory. The cache TTL is ten minutes, not a freshness guarantee. Never use
HTTP 200 alone to infer that observations were saved.

After an approved merge expect a monitoring gap during singleton Recreate.
Record placement and writer before and after; a move to the writer host
confounds a latency comparison. Separate warm-up, then compare two complete
15-minute windows with the same check cadence and placement. Count 53300 by
API versus watchdog, negative status probes, transfer time, memory and restarts.
Check that every configured endpoint advances across polls and compare latest
sample times against persisted results privately. Missing or stale results,
divergence, OOM or increased watchdog failures veto acceptance. Revert the
cache change via Git and verify fresh results after the next Recreate. Do not
raise connection limits or suppress checks to make the comparison pass.
