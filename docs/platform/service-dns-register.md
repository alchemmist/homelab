# Service DNS dependency register (partial)

## Last observed rollout state

This is a partial inventory, not a cluster-wide completion claim. Later readbacks supersede earlier successful trials. Do not combine counts from [ingress](service-dns-ingress.md), [monitoring probes](service-dns-probes.md) and workload samples into a completion percentage.

| Connection | Applied and verified | Outstanding acceptance |
| --- | --- | --- |
| Grafana → Loki / Tempo | **Persistent cutover accepted**: both effective URLs use Service DNS with verified client TLS. Viewer reads passed across three distinct successful host timer receipts. | Preserve the installed writer backup; no production rollback exercised. |
| Scheduled NFS probe | **Applied and accepted on socrat-5.** Both exporters returned fresh successful samples for the storage Service DNS name; zero fresh legacy matches. Alert healthy and Viewer panel query healthy. | Keep the private rollback preimage; no production rollback exercised. Mounts are a separate contract and were not changed. |
| HOME application ingress → global sampler | **Applied and accepted on socrat-1.** The running collector uses the gateway Service FQDN on 44317, unit-private DNS, existing mTLS identity and persistent queue. Natural intake and forwarding resumed. | Retain private preimages; no host-wide resolver change. See the production rollback and restart receipts below. |
| Operators and K3s → private API | Direct backend TLS/readiness verified. No permanent listeners at the three candidate entrances; private resolvers returned NXDOMAIN. | Not published. Keep current clients and follow the separate [HA plan](../plans/private-kubernetes-api-ha.md). |

## Initial workload sample (historical)

Read-only sample on 2026-12-11 UTC, context `Socrat`, source revision `ee6224442`. The live Deployment pod templates below specify `OTEL_EXPORTER_OTLP_ENDPOINT` as HTTPS to `otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318`. Preserve its TLS hostname and existing client identity. No address change or rollback was applied.

| Pod consumer (llm namespace) | Configuration source | Status and remaining acceptance check |
| --- | --- | --- |
| Deployment/litellm | `deploy/platform/litellm/values.yaml` | DNS configured; correlate a natural SDK export with collector intake and storage |
| Deployment/open-webui | `deploy/monitoring/otel-open-webui-sdk-values.yaml` | DNS configured; correlate a natural SDK export with collector intake and storage |
| Deployment/vllm | `deploy/monitoring/otel-vllm-sdk-values.yaml` | DNS configured; correlate a natural SDK export with collector intake and storage; do not generate paid traffic |

Service port and `EndpointSlice/otel-application-ingress-host` exist in `cattle-monitoring-system`. Neither object proves delivery. Literal IPv4 URL hosts in Deployment, StatefulSet and DaemonSet env values in this pass were loopback or wildcard (including proxy endpoints and a listener), not confirmed remote cutover candidates. This excludes indirect configuration, embedded addresses, workflow definitions, host units and public DNS detours. The IPv4 pattern matched 293 tracked files under ansible, services, scripts and ci, not 293 dependencies.

| Separate path | Source | Status / next gate |
| --- | --- | --- |
| Operators and K3s agents → private API | [HA plan](../plans/private-kubernetes-api-ha.md) | Unknown live publication state; reattest backends, listeners and resolvers separately before client changes. No rollback exercised. |

## Grafana: public identity versus internal rendering

Live Deployment: `cattle-monitoring-system/kube-prometheus-stack-grafana` (2026-12-11 UTC). Short Kubernetes service names below include the namespace. The two rendering Services each had one ready Endpoints address; no render job was triggered.

| Consumer → destination | Owner/source | Assessment and verification gate |
| --- | --- | --- |
| Grafana pod → kube-prometheus-stack-grafana-image-renderer.cattle-monitoring-system:8081 HTTP | Grafana chart `_pod.tpl`, `GF_RENDERING_SERVER_URL` | Service DNS; verify a natural render in both services |
| Renderer pod → kube-prometheus-stack-grafana.cattle-monitoring-system:80 HTTP | Same template, Grafana supplies `GF_RENDERING_CALLBACK_URL` | Service DNS; verify the callback in the same render |
| Browser → auth.socrat.alchemmist.xyz:443 HTTPS authorize | `deploy/identity/grafana-oidc-values.yaml`, `GF_AUTH_GENERIC_OAUTH_AUTH_URL` | Keep public; browser-facing redirect, not a pod transport |
| Grafana pod → auth.socrat.alchemmist.xyz:443 HTTPS token | Same values, `GF_AUTH_GENERIC_OAUTH_TOKEN_URL` | Public name; actual route unknown. Preserve SNI/Host. Verify a natural token exchange without logging tokens |
| Grafana pod → auth.socrat.alchemmist.xyz:443 HTTPS userinfo | Same values, `GF_AUTH_GENERIC_OAUTH_API_URL` | Same route question; verify successful natural userinfo at the identity provider |

`identity/authentik-server` exposes 443, but that does not prove that its serving certificate matches the public hostname. The Grafana container has no `getent` or `sh`; the attempted diagnostics did not reach DNS or TLS. No login, identity change or rollback performed. Do not substitute the Service name for the public URLs on this evidence.

Follow-up from the existing `grafana-sc-dashboard` sidecar in that same pod/network namespace: the public hostname resolved to a public IPv4 address and negotiated verified TLS 1.3. The Service FQDN resolved to its ClusterIP, but a connection to Service port 443 **with the original public SNI** failed verification (`self-signed certificate`) under the sidecar's default Python trust store. This tests pod routing and that trust store, not Grafana's own CA bundle or an OAuth transaction. Direct Service cutover is not qualified; retain current settings and certificate verification.

**Internal ingress alternative (same Grafana pod, dashboard sidecar).** With TCP destination `traefik.kube-system.svc.cluster.local.` on 443, public SNI and HTTP Host `auth.socrat.alchemmist.xyz`, a credential-free GET of `/application/o/grafana/.well-known/openid-configuration` returned 200 over verified TLS 1.3. Its issuer matched `https://auth.socrat.alchemmist.xyz/application/o/grafana/`. The public destination gave the same result. An initial lookup without a trailing dot returned temporary resolver failure; the successful absolute-name samples are not a DNS reliability test. No tokens or userinfo were requested.

The live Grafana Deployment had no explicit OAuth TLS env override, no envFrom and no cert/ssl/pki-named mount path. The mounted Grafana ConfigMap's `grafana.ini` had no generic OAuth TLS keys. The explicit database CA setting is unrelated. These checks do not attest the image trust bundle. Internal ingress is therefore a verified **discovery transport candidate**, not an accepted login path. Do not change the token URL to the Traefik hostname: that changes the default SNI and Host. Before cutover, qualify a consumer-scoped DNS override that retains the public hostname, verify against the exact Grafana trust bundle, and rehearse removal in isolation. Do not alter cluster-wide auth DNS based on this sample.

**Image trust check.** Matched the amd64 OCI child config digest `sha256:34501eea506419a2cc4da2e9cf980617c4472b98d06f310da331334ff0ab7a65` to the running Grafana image. Read `/etc/ssl/certs/ca-certificates.crt` from its layers (148 certificates, SHA-256 `e9c7b63ee2623386e9b0a3ee32f499d01a8ea23dc83b8383ddff9f8e749543b7`); no Deployment volume covers that path. Loaded only that bundle in a fresh verifying client TLS context in the existing dashboard sidecar. Public → internal Traefik Service DNS → public connections each returned TLS 1.3, HTTP 200 and the expected issuer for the discovery GET with unchanged public Host/SNI. No files written in the pod. This removes the sidecar CA-bundle ambiguity for these handshakes. Destination selection was per connection, **not** a DNS override or rollback of a running Grafana configuration. Grafana's own OAuth exchange and resolver behavior remain unverified.

**Scoped resolver fixture.** Run `COREDNS=/absolute/path/to/coredns bash tests/fixtures/grafana-identity-dns/check.sh` with `dig` and local UDP/TCP ports 31553 and 31554 free. Tested with CoreDNS 1.15.0 on loopback; no cluster DNS or OS resolver edits. An exact rewrite forwards to the synthetic ingress name and restores the public answer owner. A client selecting upstream → scoped → upstream gets the original, internal, then original A record. An unrelated name stays unchanged. All addresses are documentation placeholders; the upstream resolver is unchanged throughout. This exercises per-query resolver selection, not Kubernetes dnsPolicy rollout, search suffixes, AAAA, caching or existing connections. Before adopting a separate resolver, assess failure behavior: a resolver outage could break every lookup by Grafana, not only OAuth. Do not deploy it solely on the strength of the A-record test.

**Disposable Kubernetes resolver failure check.** In an isolated namespace with no mounted API token and deny-all NetworkPolicy, a pod with `dnsPolicy: None` and sole nameserver `127.0.0.1` ran `tests/fixtures/grafana-identity-dns/pod_resolver.py`. The image was the pinned dashboard-sidecar image, not Grafana. Both synthetic absolute A names resolved, both returned `EAI_AGAIN` with the local responder stopped, and both resolved when it returned. A separate `ClusterFirst` pod on the same node resolved `kubernetes.default.svc.cluster.local.` with only DNS egress allowed. The first attempted pod on a different node waited for an image pull; only the completed runs count. This confirms the failure affects unrelated lookups too: do not introduce a sole pod-local resolver without availability and recovery provisions. Replacement with ordinary cluster DNS was tested in the fixture, not as a Grafana rollout or rollback. No production client was changed.

## Scheduled monitoring traffic

[Probe dependency snapshot](service-dns-probes.md) covers the 38 configured blackbox target IDs. A zero is a failing sample, not a DNS diagnosis. Retain the individual edge entrance checks: generic service discovery could hide a failed entrance. The two database checks exercise TCP reachability from the exporter, not from either named application.

The `nfs` TCP probe is a low-impact candidate for an address-only change, distinct from changing mounts. The scheduled job returned success at its fixed LAN address. CoreDNS NodeHosts maps that address to `socrat-0`; three bounded requests through the actual exporter using the same tcp_connect module succeeded in order: current IP:2049, `socrat-0.:2049`, original IP:2049. This checks both destination choices, not rollback of the schedule. The node name is **not** a durable NFS service identity; do not promote it as the final configuration. First establish a storage-owned service name and confirm how its address follows the active server. Retain the current URL as rollback and update dashboard target descriptions with any cutover. No mounts, exports or alert rules changed.

**NFS follow-up, December 11.** Storage Ansible now owns `nfs-server.storage.svc.cluster.local:2049` (headless Service and explicit LAN EndpointSlice; address comes from the same `nfs_server_ip` as provisioning). Both objects were created and the existing exporter returned probe_success=1 for the service name and the original IP. No automatic storage failover is implied. The host mount path is separate: 15 Bound and two Released `nfs-shared` PVs still specify the LAN IP; do not rewrite them or use pod DNS for kubelet mounts.

The monitoring chart change `d775cdd8f` synced; the live ServiceMonitor contains the DNS target. **Scheduled migration is not accepted:** both observed `service_id="nfs"` series still had the IP instance after reconciliation. Native OTel uses a frozen scrape configuration, not just the current ServiceMonitor. The generator now refreshes the owned legacy target on rebuild and refuses an unknown preimage. Before activating the native bundle, inspect its exact current hash, diff only this job, validate with the installed collector and preserve a private rollback copy. Require fresh successful samples for the DNS instance from both exporter pods. To undo the chart change revert `d775cdd8f`; keep the service identity until no clients depend on it. No collector restart or storage remount was performed.

**Frozen config preflight (no write).** `otel-cluster-config/scrape.yaml` contained exactly one literal old target: owned pool `monitoring-service-probes/33`, module `tcp_connect`, service ID `nfs`. A private byte-preserving candidate changed only that authority; parsed configs were identical after the one field update. SHA-256 before `a337db94663e50da39caeac6d29f2f5d178c5cd636de5c05790058d581a8f9e6`, after `fe30804f2c06e6e2f1f802b541ae300f096fbbf8e307a0ada9144b3a429089ab`. The installed collector validated both the unchanged config and the candidate. Include **both** running config inputs (`collector.yaml` and the software-updates overlay); the base alone has an unresolved receiver. For candidate validation only, stream the private scrape YAML on stdin to a separate `otelcol-contrib validate` process in the collector container and append the literal argument `--config=yaml:receivers::prometheus::config: ${file:/dev/stdin}`. This neither reloads nor starts a collector. The pinned host login did not have noninteractive sudo; do not stage the ConfigMap without an available guarded activation and recovery path. See `ansible/playbooks/otel-cluster-logs-activate.yml` for projection hash, pod/container identity and binary checks.

## Passive OTLP receipts (December 11, UTC)

| Natural traffic hop | Read-only observation | Scope and remaining gate |
| --- | --- | --- |
| SDK clients → HOME application ingress | `otel-application-ingress-host` points to socrat-1:44318; active host listener. On localhost:18889, 19:45:03–19:45:18, accepted OTLP/HTTP spans rose by 44; sent spans on `otlp/global-sampler` rose by 63. | Actual aggregate intake and forward progress, not attribution to each SDK. Batches may span sample boundaries. |
| Host ingress → global sampler | Git `deploy/monitoring/otel/application-ingress.yaml` specifies trace-gateway Service DNS. Ingress exporter telemetry reports the numeric gateway address; on socrat-0:8888 at 19:46:15–19:46:30, accepted gRPC spans rose by 53. | Non-simultaneous samples; no per-span correlation. The ingress config was not readable by the SSH user and the running unit did not report the expected resolver bind; do not infer applied DNS transport from Git alone. |
| Global sampler → Tempo | Same 15s sample: `otelcol_exporter_sent_spans` for `otlp/tempo` rose by 4, with server address matching Tempo's current Service VIP on 4317. | Exporter-reported successful delivery after tail sampling; not a storage query or a restart durability test. The numeric label alone does not distinguish configured IP from resolved name. |

Grafana `/ready` and `/api/health` both returned HTTP 200 on localhost:3000 from the existing dashboard sidecar. This does not attest a host updater, public ingress or historic 503 cause. Plain HTTP Tempo `/ready` did not yield readiness evidence (400); no TLS or authorization bypass attempted. No test spans, inference or production changes. The two scheduled NFS probe series still reported the old IP and success at this check.

**Tempo readback, not just exporter counters.** Through the existing Grafana Viewer datasource proxy, searched the 19:32:39–19:47:39 UTC window for each exact `resource.service.name`, limit one. For `open-webui`, `vllm` and `lms-backend`, each search found a candidate and the separate trace-by-ID read returned a batch with the expected resource name. For `litellm`, the search returned HTTP 200 with no matches; no inference was triggered to fill the gap. This proves these three services had queryable traces in Tempo in that window. It does not prove which collector carried each span, post-restart persistence, or a LiteLLM outage. Only boolean results retained; no trace IDs, bodies or attributes published.

## Private Kubernetes API reattestation (December 11, read only)

| Role | Fresh result | Meaning |
| --- | --- | --- |
| Backends `10.250.0.{1,3,41}:6443` | From both operator and `socrat-3`, hostname-verified TLS and exact `/cacerts` byte comparison succeeded on all three. From the operator, each of the three impersonated regional readiness identities received `ok` from each backend, after the script's denial checks. | Direct backend baseline only. Impersonation is not evidence that independently issued regional credentials work. |
| Candidate entrances `10.250.0.{1,40,2}:16443` | Operator connections failed on all three. Check-mode pinned SSH inventory confirmed address ownership and zero listening TCP sockets on 16443 on `socrat-0`, `socrat-4` and `socrat-2`. | No permanent listener currently provides this service. A connection timeout alone would not have established the cause. |
| Private resolvers `10.250.0.{1,3,2}:53` | Each answered NXDOMAIN for the absolute A query for `api.socrat.alchemmist.xyz.` | The name is not published by these resolvers. Do not migrate kubeconfigs or `K3S_URL`. |

Evidence commands: `scripts/private-api-cacerts-preflight.sh backends operator` and `backends socrat-3`, `candidates operator`, `scripts/private-api-readyz-preflight.sh` once per regional identity, `scripts/private-api-listener-inventory.py`, and direct `dig @RESOLVER api.socrat.alchemmist.xyz. A`. No listener, certificate, DNS record, client or worker registration was changed. The [HA plan](../plans/private-kubernetes-api-ha.md) and its independent witness, fencing and recovery prerequisites still apply.

### Registration authorities reported by K3s

Read-only December 11 snapshot: all six Nodes were Ready. Extracted only the HTTPS authority of the server option from `k3s.io/node-args`, not the complete argument or environment annotations. These are node-reported registration settings, not proof of the backend used by each existing connection or how a node would recover after reboot.

| Node consumer | Current role | Reported registration destination (HTTPS) |
| --- | --- | --- |
| socrat-0 | Control plane and etcd voter | 10.250.0.3:6443 |
| socrat-1 | Control plane | 10.250.0.1:6443 |
| socrat-2 | Etcd-only server with workload agent | 10.250.0.1:6443 |
| socrat-3 | Worker (`k3s-agent.service` active) | 10.250.0.1:6443 |
| socrat-4 | Etcd-only server (`k3s.service` active) | 10.250.0.1:6443 |
| socrat-5 | Control plane | 10.250.0.1:6443 |

Owner: K3s platform; [live topology and quorum boundaries](kubernetes/k3s-ha.md). All six are deferred bootstrap dependencies, not ordinary service URL substitutions. The `K3S_URL` installer in `ansible/playbooks/k3s.yml` has a binary-existence guard and an agent inventory broader than today's worker role: do not infer live consumers from it or rerun it to implement this migration. On the worker, established host TCP sessions included multiple API addresses; this is not evidence that the bootstrap authority itself is redundant. Preserve each node's own original authority for a future staged rollback, and distinguish worker registration from control-plane and voter recovery. No registration changes or reboots tested.

### Syncthing: the existing probe checks the gateway, not the device

| Consumer → current target | Actual contract and baseline | Candidate / rollback |
| --- | --- | --- |
| Blackbox exporter → socrat-0 WG address:18444 HTTP `/healthz` (`service_id=syncthing-0`) | Both scheduled samples returned 1. The live `syncthing/private-gateway-private-nginx` ConfigMap serving the two ready gateway DaemonSet pods defines a constant `return 200` for this path; no upstream request. Source: `charts/private-gateway/templates/private-nginx.yaml`. | Node-specific gateway listener check, **not application acceptance**. Retain until monitoring owners separate gateway availability from device health. |
| Blackbox exporter → `syncthing-sync-0.syncthing.svc.cluster.local:80` HTTP `/rest/noauth/health` | One bounded `http_2xx` probe from the existing exporter returned HTTP 200 and `probe_success=1`. This is the path in the running Syncthing Deployment readiness probe. Service port 80 maps to node 0 GUI port 8384 via EndpointSlice. | Verified candidate for a device-health signal, not an address-only replacement of `/healthz`. No credentials or file/sync operations needed. No schedule changed; no new alert enabled. |
| Blackbox exporter → `public-web-syncthing-0.syncthing.svc.cluster.local:80` HTTP `/ready` | One comparison returned 410. `charts/syncthing/files/syncthing-policy.conf` separates the default retired GUI on 8080 from the internal readiness listener on 8082. | Reject this URL; do not disable virtual-host checks or change browser auth to make it green. |

### Private gateway upstreams

Sources: `charts/private-gateway/templates/private-nginx.yaml`, chart values and live `syncthing/private-gateway-private-nginx`. One row per node and virtual host. Each route keeps the incoming HTTP Host; the public-facing name is not the transport name. The configured resolver address is the `kube-system/kube-dns` Service VIP, a resolver bootstrap dependency, not an application IP pin.

| Gateway node | Incoming Host | Configured upstream | Explicit resolver lookup and TCP from gateway pod |
| --- | --- | --- | --- |
| socrat-0 | `search.socrat.alchemmist.xyz` | `http://searxng.llm.svc.cluster.local:8080` | pass |
| socrat-0 | `llm.socrat.alchemmist.xyz` | `http://open-webui.llm.svc.cluster.local:8080` | pass |
| socrat-0 | `litellm.socrat.alchemmist.xyz` | `http://litellm.llm.svc.cluster.local:4000` | pass |
| socrat-0 | `rancher.socrat.alchemmist.xyz` | `http://rancher.cattle-system.svc.cluster.local:80` | pass |
| socrat-0 | `n8n.socrat.alchemmist.xyz` | `https://traefik.kube-system.svc.cluster.local:443` | pass |
| socrat-1 | `grafana.socrat.alchemmist.xyz` | `http://kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local:80` | pass |
| socrat-1 | `grafana-mcp.socrat.alchemmist.xyz` | `http://grafana-mcp.cattle-monitoring-system.svc.cluster.local:8000` | pass |
| socrat-1 | `rancher.socrat.alchemmist.xyz` | `http://rancher.cattle-system.svc.cluster.local:80` | pass |

These are transport checks, not authenticated browser transactions or proof of a particular proxied request. The n8n hop goes to Traefik over HTTPS rather than directly to n8n; the lookup and TCP result alone do not attest upstream SNI or certificate validation. No request bodies, logins, workflow execution or configuration changes.

Diagnostic detail: the first TCP command re-resolved the hostname using the container system resolver and did not verify connectivity. The gateway uses an explicit Nginx resolver instead. Rechecked each absolute A name against that configured resolver and connected to its returned address without a second lookup. On socrat-0 the container resolver listed public DNS, so shell client failures there are not evidence of an Nginx DNS outage.

**n8n gateway identity check.** The private gateway → Traefik → n8n health route returned HTTP 200 on `/healthz` with verified frontend TLS. Separately, the same gateway pod resolved the Traefik Service against the configured DNS VIP, connected to the result with public n8n SNI/Host and the image CA bundle, and received verified HTTP 200. No workflow endpoint was invoked. The effective Nginx config (`nginx -T -c /var/run/nginx/nginx.conf`) has no upstream certificate verification or upstream SNI directive: verified curl is not proof of verified proxy TLS.

The gateway template now supports a per-vhost `verifyUpstreamTLS: true` for HTTPS, using that configured public vhost's name for SNI/verification and the image CA bundle. An n8n-only candidate passed `nginx -t` in the running image without reloading it; default Helm render remained byte-identical. Not enabled: changing the shared config checksum rolls both private gateway pods. Before activation arrange a bounded gateway maintenance window, preserve the preimage and watch health/auth routes on both nodes. Rollback removes the opt-in from that vhost, not TLS from the frontend.

### MariaDB client transport

| Consumer | Authority and owner | Live verification | Status / rollback |
| --- | --- | --- | --- |
| `mariadb/phpmyadmin`, PHP container | `PMA_HOST` → `mariadb-common-primary.mariadb.svc.cluster.local:3306`, MariaDB platform (`deploy/platform/mariadb-platform/phpmyadmin/ui.yaml`) | Connected from PHP using the configured hostname and received a protocol-10 server greeting | Service DNS verified through handshake; no UI login, query or configuration change |
| `tavrik/tavrik`, backend container | `DB_DSN` hostname → same primary Service:3306 (`deploy/tavrik/values.yaml`, Tavrik chart) | From the backend PHP runtime, extracted only the host in process, connected and verified the protocol-10 greeting | Service DNS verified through handshake; no DSN disclosure, SQL, database mutation or rollback |

`mariadb-common-primary` had one ready endpoint targeting `mariadb-common-0`, matching the operator's reported current primary index 0. `mariadb-common-secondary` is a separate operator-owned selectorless Service with a ready Pod target. Its EndpointSlice's numeric address is infrastructure, not an IP pin in either client. A switch to secondary would change database semantics; do not make that substitution. No failover, authenticated session, TLS negotiation or replication durability claim follows from the greeting.

### n8n main and queue worker: persistent dependencies

| Consumer (automation namespace) | Configured transport and TLS name | Source | Fresh verification |
| --- | --- | --- | --- |
| n8n main | `redis-common-haproxy.redis.svc.cluster.local:6379` | `charts/n8n/templates/_helpers.tpl`, queue values | TLS 1.3, server identity verified |
| n8n-worker | `redis-common-haproxy.redis.svc.cluster.local:6379` | Same queue helper | TLS 1.3, server identity verified |
| n8n main | `pg-common-rw.postgres.svc.cluster.local:5432` | `charts/n8n/templates/deployment.yaml` | PostgreSQL SSLRequest accepted; TLS 1.3, server identity verified |
| n8n-worker | `pg-common-rw.postgres.svc.cluster.local:5432` | `charts/n8n/templates/queue-worker.yaml` | PostgreSQL SSLRequest accepted; TLS 1.3, server identity verified |

Each handshake ran in a separate Node process in the actual consumer container using the configured hostname as SNI, with normal certificate verification and the consumer CA settings. No Redis command, DB login, SQL or workflow execution. The Redis client Service had two ready HAProxy endpoints; the PostgreSQL write Service had one ready endpoint (`pg-common-1`). Pod address churn belongs to the service layer. These four paths need no address migration or rollback. The checks do not prove queue processing, transaction commit, replication or recovery from a backup.

### Object storage and inference frontend transports

| Live consumer | Configured service authority | Source | Fresh check from consumer |
| --- | --- | --- | --- |
| `automation/n8n` main | `http://rustfs.rustfs.svc.cluster.local:9000` | `charts/n8n/templates/deployment.yaml`, S3 protocol + host | RustFS `/health/ready` HTTP 200 |
| `automation/n8n-worker` | Same RustFS authority | `charts/n8n/templates/queue-worker.yaml` | RustFS `/health/ready` HTTP 200 |
| `wishlist/wishlist` | Same RustFS authority | `charts/wishlist/templates/deployment.yaml`, `S3_ENDPOINT` | RustFS `/health/ready` HTTP 200 |
| `llm/open-webui` | `http://litellm.llm.svc.cluster.local:4000` | Live Deployment, `OPENAI_API_BASE_URL` | LiteLLM `/health/liveliness` HTTP 200 |

Each request used the authority from the workload's configuration and an unauthenticated health path only. RustFS had one ready Service endpoint, and `/health/ready` is its configured readiness path. n8n main declares S3 as its default binary data mode. These routes already use Service DNS; no address change or rollback required. They use internal HTTP, not verified TLS. No S3 listing, object reads/writes, workflow or inference. These results do not attest S3 authorization or an OpenAI-compatible generation request.

### Authentik → critical PostgreSQL

| Consumer | Destination | Native configuration | Verification |
| --- | --- | --- | --- |
| `identity/authentik-server` | `pg-critical-rw.postgres.svc.cluster.local:5432` | `AUTHENTIK_POSTGRESQL__HOST`, `SSLMODE=verify-full`, mounted cluster CA | One server pod passed PostgreSQL SSLRequest and hostname-verified TLS 1.3. On the primary, 13 established TCP sessions had source addresses matching all three server pods. |
| `identity/authentik-worker` | Same read-write Service and port | Same host and verify-full settings | One worker pod passed the same handshake. On the primary, 16 established sessions matched both worker pod addresses. |

Source: `deploy/platform/authentik/values.yaml` and the live Deployment templates. `pg-critical` reported 3/3 ready and primary `pg-critical-1`; the Service's single ready endpoint matched. The passive sample counted established sockets with local port 5432 in the primary pod's network namespace after the diagnostic connections were closed, without reading queries or using DB credentials. Counts are point-in-time evidence of connectivity, not proof of any particular transaction, SSO login or failover. Both links already use the primary service identity; no migration or rollback required.

### Additional observability clients and scheduled jobs

| Consumer | Destination | Evidence and limits |
| --- | --- | --- |
| LMS pod | `http://pyroscope.cattle-monitoring-system.svc.cluster.local:4040` | `LMS_PROFILING_ENDPOINT`, `charts/lms/templates/deployment.yaml`; GET `/ready` from the LMS container returned 200. No profile was generated or read. |
| Socrat Bot pod | `http://kube-prometheus-stack-alertmanager.cattle-monitoring-system.svc:9093` | `ALERTMANAGER_URL`, `charts/socrat-bot/templates/deployment.yaml`; GET `/-/ready` from the bot container returned 200. No alert, silence or Telegram action. The `.svc` name works in this pod; not a host DNS assertion. |
| `cattle-monitoring-system/metrics-evidence-canary-v1` CronJob | `http://kube-prometheus-stack-prometheus:9090` | Live `URL` uses same-namespace Service DNS. Job runs every five minutes and reported a successful completion at 20:10:14 UTC. No replay. No matching name found in tracked Git; source/owner unconfirmed. Job success alone does not establish a particular query result. |
| `fleet-local/rke2-machineconfig-cleanup-cronjob` | `https://rancher.socrat.alchemmist.xyz` | Live `CATTLE_SERVER` is a public-form hostname. Actual DNS route and CA/Host requirements from the job remain unverified. Do not rerun cleanup or replace the Rancher authority based on its spelling. |

No change or rollback for these four observations. The live CronJob list contained 12 jobs, including the suspended n8n SQLite backup. A literal FQDN-only filter on env values found none; the short Prometheus name demonstrates why that is not an inventory denominator. Other jobs can source destinations from scripts, mounted configuration or clients' defaults. Do not count the suspended backup as active.

**Rancher cleanup job route follow-up.** The live CronJob uses `ClusterFirst` with no custom DNS or host networking. Its three retained successful pods ran on `socrat-3`. The `kube-system/coredns-custom` key `rancher-private.server` serves the Rancher hostname with the private WireGuard entrance addresses `.1` and `.3` (source: `ansible/roles/rancher_wg_access/tasks/cluster_dns.yml`). From a running ClusterFirst pod the name resolved to both addresses. Each answered `/ping` with HTTP 200 and `pong` over verified TLS 1.3, keeping the Rancher hostname as SNI and Host. This is split DNS, not evidence of a WAN detour. Keep `CATTLE_SERVER` and its trust settings unchanged. The finished cleanup pods cannot provide a live same-process connection receipt; no job replay, authentication or cleanup was attempted. Separately, cert-manager's live HTTP-01 self-check nameservers are explicitly public by design; do not fold that validation path into this private zone.

### Additional worker and tool clients

| Consumer and config owner | Destination | Read-only check from the configured container |
| --- | --- | --- |
| `automation/spi-triage`, `charts/spi-triage/templates/worker.yaml` | `GRAFANA_URL` → `http://kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local:80` | `/api/health` returned 200; no triage execution or datasource query |
| `cattle-monitoring-system/grafana-mcp`, `charts/grafana-mcp/templates/deployment.yaml` | `GRAFANA_URL` → same Grafana Service | `/api/health` request; no Viewer credential used |
| `pr-agent/pr-agent`, `charts/pr-agent/templates/deployment.yaml` | `OPENAI__API_BASE` → `http://litellm.llm.svc.cluster.local:4000/v1` | Same authority, `/health/liveliness` returned 200; not an inference or webhook test |
| `tavrik/tavrik` backend, `charts/tavrik/templates/web.yaml` | `PHOTO_SMB_SERVER` and `PHOTO_SMB_PORT` → `tavrik-smb.tavrik.svc.cluster.local:445` | TCP connected to the configured endpoint. The Service maps 445 to Samba port 1445. No login, share listing or photo access |

These paths are configured with Service DNS, with no pending address edit or rollback. The checks do not attest authorization, data operations or external callers.

### Namespace-local service names and indirect parameters

| Consumer | Target in same namespace | Source and fresh check |
| --- | --- | --- |
| Monori backend | `monori-sync:8010` HTTP | `MONORI_SYNC_URL`, `charts/monori/templates/deployment.yaml`; backend GET of target readiness path `/health` returned 200 |
| Wishlist | `wishlist-image-optimizer:8081` HTTP | `IMAGE_OPTIMIZER_URL`, `charts/wishlist/templates/deployment.yaml`; Wishlist GET of target readiness path `/health` returned 200 |
| Argo CD ApplicationSet controller | `argo-cd-argocd-repo-server:8081` | `repo.server`; TCP connected |
| Argo CD repo-server | `argo-cd-argocd-redis:6379` | `redis.server`; TCP connected |
| Argo CD API server | `argo-cd-argocd-repo-server:8081` | `repo.server`; TCP connected |
| Argo CD API server | `argo-cd-argocd-redis:6379` | `redis.server`; TCP connected |
| Argo CD application controller | `argo-cd-argocd-repo-server:8081` | `repo.server`; TCP connected |
| Argo CD application controller | `argo-cd-argocd-redis:6379` | `redis.server`; TCP connected |

For Argo CD the live source is `argocd/argocd-cmd-params-cm` via workload `env.valueFrom.configMapKeyRef`, not a literal URL in the Deployment. Each TCP check used the resulting environment variable in that consumer's container and wrote no protocol data. No Redis operations, repo fetches, syncs, image processing or Monori sync jobs were triggered. These names resolve in their consumer namespaces; no address edit or rollback needed.

### Harbor ConfigMap imports and KOSM builder transport

Harbor core and jobservice import entire ConfigMaps with `envFrom`. The table records responses obtained from their own containers using the active URL variables, no credentials, redirects or response-body logging. Sources: `charts/harbor/templates/core/core-cm.yaml`, `charts/harbor/templates/jobservice/jobservice-cm-env.yaml`, live `harbor-core` and `harbor-jobservice-env` ConfigMaps.

| Consumer | Target (HTTP) | Observation |
| --- | --- | --- |
| Harbor core | `harbor-core:80` | `/api/v2.0/ping` 200 (self via Service) |
| Harbor core | `harbor-jobservice:80` | `/api/v1/stats` 200 |
| Harbor core | `harbor-portal:80` | `/` 200 |
| Harbor core | `harbor-registry:8080` | Registry controller `/api/health` 200 |
| Harbor core | `harbor-registry:5000` | OCI `/v2/` 401 without credentials; reachable, no pull/push acceptance implied |
| Harbor core | `harbor-trivy:8080` | `/probe/healthy` 200; no scan triggered |
| Harbor jobservice | `harbor-core:80` | `/api/v2.0/ping` 200 |
| Harbor jobservice | `harbor-registry:8080` | Registry controller `/api/health` 200 |
| Harbor jobservice | `harbor-registry:5000` | OCI `/v2/` 401 without credentials |

These nine paths already use Service DNS. `EXT_ENDPOINT` (public registry identity) and `CORE_LOCAL_URL` (loopback) serve different roles. Neither token issuance nor the PostgreSQL connection was tested in this sample. No registry operations, configuration edits or rollbacks performed.

Separately, `kosm-test/kosm-api` imports `KOSM_BUILDKIT_ADDR` from `kosm-builder/address`: `tcp://kosm-buildkit.kosm-test.svc.cluster.local:1234`. The Service has a ready BuildKit endpoint. The API container lacks `sh`; no in-process RPC was verified and no build was started. Status: DNS configured, not end-to-end accepted.

### Thanos Query → StoreAPI endpoints

The four `--endpoint` authorities in `charts/thanos/values.yaml` matched the running `cattle-monitoring-system/thanos-query` Deployment and Thanos's own `/api/v1/stores` report. The following are separate gRPC dependencies; all use port 10901 in `cattle-monitoring-system.svc.cluster.local`.

| Consumer | Service name | Thanos component | Native observation |
| --- | --- | --- | --- |
| Thanos Query | `kube-prometheus-stack-thanos-discovery` | sidecar | Last check 20:26:11 UTC, empty lastError |
| Thanos Query | `thanos-store` | raw store | Same second, empty lastError |
| Thanos Query | `thanos-store-5m` | five-minute store | Same second, empty lastError |
| Thanos Query | `thanos-store-1h` | hourly store | Same second, empty lastError |

The report was read via the in-cluster query Service from the Grafana pod. A separate Kubernetes API service-proxy attempt got a 502 while dialing the pod; this did not reproduce on the in-cluster path and is not evidence that StoreAPI DNS failed. These four transports already use Service DNS. Health metadata is not proof of block integrity, historical coverage at every resolution or recovery after a node loss. No compaction, retention or workload changes.

### OpenHands OIDC proxy dependencies

| Consumer | Target and identity | Live evidence | Acceptance boundary |
| --- | --- | --- | --- |
| `identity/openhands-oidc` (oauth2-proxy) | `redis://openhands-oidc-sessions.identity.svc.cluster.local:6379` | Deployed session-store argument uses Service DNS; one established connection on Redis port 6379 matched the actual proxy pod IP | Transport observed; no session reads, login or Redis commands |
| Same proxy | `http://openhands.openhands.svc.cluster.local:8000` | Deployed upstream argument; Service had a ready endpoint for `openhands-0`. No established connection from proxy at sample time | Configured, not verified by a natural authenticated request |

Source: `charts/openhands/templates/socrat-oidc.yaml`. Keep public Authentik issuer and OpenHands `/oauth2/callback` separate from the internal upstream. The frontend is a StatefulSet, not a Deployment. Bounded HTTP attempts from an unrelated Grafana sidecar to proxy `/ready` and frontend `/alive` both got connection refused; that is not the proxy's traffic context or proof of a DNS outage. No policy relaxation, synthetic session or interactive login. No address edit or rollback performed.

### Startup gates versus runtime clients

| Consumer and phase | Actual authority | Evidence / status |
| --- | --- | --- |
| Grafana `require-imported-grafana-db` init | `pg-common-rw.postgres.svc.cluster.local:5432` | `deploy/grafana/values.yaml`: verify-full psql gate requires imported dashboard resources and organization membership. The running pod recorded successful completion on December 8, not a new SQL or backup-restore test. |
| Grafana server, steady state | Same PostgreSQL read-write Service | Live `GF_DATABASE_HOST` and `GF_DATABASE_SSL_MODE=verify-full`. On December 11 the reported primary `pg-common-1` had 12 established port-5432 connections from the Grafana pod address. No credentials or queries inspected. |
| SPI triage worker → Socrat Bot | `https://bot.socrat.alchemmist.xyz` on 443 | `charts/spi-triage/templates/worker.yaml`: the `retarget-bot` init step transforms client source; it does not call the bot. Parsed the `BASE` constant in the worker's mounted `/app/telegram_delivery.py` without importing it. The live authority is public-form HTTPS, not the legacy literal IP or Service DNS found among the accepted input strings. Preserve the separate authentication contract. No Telegram call, route acceptance or address change. |

**SPI bot HTTPS transport baseline, from the worker.** The configured public hostname resolved to `109.173.40.247`; a verified TLS 1.3 handshake with the bot hostname as SNI succeeded before and after the private-path checks. No HTTP request, token or Telegram traffic. The Traefik Service name resolved to its ClusterIP but TCP/443 was refused before TLS. The HOME private address `10.250.0.1:443` also did not complete TLS with that SNI. Neither is an accepted transparent replacement. This establishes the destination address chosen by DNS, not each WAN hop or a successful bot API transaction.

The worker's `spi-triage` NetworkPolicy has public TCP/443 egress with RFC1918 exclusions, narrow private exceptions, and no explicit allow for kube-system Traefik's ready websecure endpoints on 19443. That is consistent with the observed reachability difference, not proof of which rule rejected a packet. Keep the current authority, bearer contract and policy. A future scoped ingress trial must qualify policy at the actual target port, SNI and bot routing without sending a delivery. Do not copy the Grafana pod's ingress test result to this worker.

**Recheck after the SPI client release (December 12).** Deployment generation 82 had one ready worker on the digest promoted in `fac45cf2f`. The updated init template (`30bdf4839`) recognizes the new client source layout. In the actual worker, parsing the mounted client without importing it returned exactly one `BASE` equal to `https://bot.socrat.alchemmist.xyz/api`. From that worker the configured authority passed CA/hostname verification with TLS 1.3. Connecting instead to the Traefik Service on 443 with the same intended bot SNI still failed at TCP with connection refused. This is not a bot API or bearer acceptance test. No payload, bot request, token lookup or policy change. The new release does not clear the private transport gate.

### Kubernetes admission, conversion and aggregated API transports

Consumer: kube-apiserver. These links use Kubernetes **Service references** (namespace/name/port) instead of client-configured URLs or hard-coded IPs. The apiserver's Service resolution is not equivalent to a pod libc DNS lookup. Counts below are configuration entries, not requests. No admission objects were submitted, deleted or deliberately rejected to test the path.

| Owner / live source | Destination | Entries / ready endpoints | Status |
| --- | --- | --- | --- |
| CAPI mutating and validating webhook configurations | `capi-webhook-service.cattle-capi-system:443` | 21 / 1 | Service reference and CA bundle present |
| cert-manager admission webhooks | `cert-manager-webhook.cert-manager:443` | 2 / 2 | Same |
| CNPG mutating and validating webhook configurations | `cnpg-webhook-service.cnpg-system:443` | 9 / 2 | Same |
| kube-prometheus-stack admission | `kube-prometheus-stack-operator.cattle-monitoring-system:443` | 3 / 1 | Same |
| Rancher admission (`rancher.cattle.io`) | `rancher-webhook.cattle-system:443` | 44 / 2 | Same |
| CAPI CRD conversion (`spec.conversion.webhook.clientConfig`) | `capi-webhook-service.cattle-capi-system:443` | 13 CRDs / same endpoint | Separate use of the CAPI transport, CA bundles present; conversion not exercised |
| `APIService/v1.ext.cattle.io` | `imperative-api-extension.cattle-system:6666` | 1 ready endpoint | Available, CA bundle present, peer verification not disabled; group discovery returned six resources |
| `APIService/v1beta1.metrics.k8s.io` | `metrics-server.kube-system:443` | 1 ready endpoint | Available; a read through the aggregated API returned NodeMetrics CPU and memory fields. **Peer verification disabled** in the APIService; not verified TLS |

No address change needed for these Service references. Presence of a CA bundle and ready endpoints is not evidence that every admission or conversion handler ran successfully. Metrics API hardening is independent: qualify a serving certificate for the Service identity and trusted bundle before changing verification. Do not edit admission failure policy or API aggregation just to exercise a dependency. No production configuration changed.

### Prometheus alert discovery and Alertmanager peer membership

| Consumer | Authority and protocol | Live evidence | Interpretation |
| --- | --- | --- | --- |
| `cattle-monitoring-system/kube-prometheus-stack-prometheus` | Prometheus CR `spec.alerting.alertmanagers`: `kube-prometheus-stack-alertmanager`, port `http-web`, v2 | Native `/api/v1/alertmanagers` listed two active pod addresses on 9093, exactly the two ready Service endpoints. `prometheus_notifications_alertmanagers_discovered` was 2. | Operator-managed discovery, not client-side IP pins. Keep individual replica discovery rather than replacing it with a single load-balanced address. |
| Both Alertmanager replicas | `alertmanager-kube-prometheus-stack-alertmanager-{0,1}.alertmanager-operated:9094` | StatefulSet `--cluster.peer` args use ordinal DNS through the headless Service. Local `amtool cluster show` returned ready on both replicas. | Stable peer discovery; runtime peer addresses are not a reason to edit the StatefulSet. |

Discovery and ready membership do not prove downstream notification delivery or correct deduplication. No alert, silence, receiver test, cluster membership change or restart was issued. No rollback required.

### Declarative Ingress backends

[Ingress backend inventory](service-dns-ingress.md): all 125 references in the 60 native Ingress objects resolved to declared Service ports across 57 distinct destinations, each with a matching explicitly ready endpoint at snapshot time. This is a complete denominator **only for native Ingress backend references**. It does not imply 57 working external sites or certify any HTTP transaction. No address migration or rollback was performed.

### PostgreSQL monitoring: two distinct scrape consumers

| Consumer | Target identity | Active evidence |
| --- | --- | --- |
| Cluster OTel collector, `otel-cluster-config/scrape.yaml`, `postgres-platform` | `pg-common-primary-metrics.postgres.svc:9187` | Named static scrape target, 15s job; current `up=1` |
| Same collector/job | `pg-critical-primary-metrics.postgres.svc:9187` | Named static scrape target, current `up=1` |
| Primary Prometheus itself, `PodMonitor/tablet-postgres-pulse` | Pod discovery by `cnpg.io/cluster` across `pg-common`, `pg-critical`, `pg-internal` in `postgres`, named port `metrics` | Native `/api/v1/targets?state=active` reported six targets, all up, solely this pool. This monitor carries the exact scrape-owner label selected by the live Prometheus CR and uses a 15s interval. Pod addresses in discovery are not client configuration pins. |

The cluster collector ConfigMap had 60 scrape jobs and no pool named `tablet-postgres-pulse`. This is a distinction between named configurations, not proof of no overlap in exported metric names. The rescue guide [already distinguishes the direct pulse scrape](metrics-rescue.md). Do not use the six native targets as the denominator for all monitoring, or start a duplicate scraper. No monitoring, database or alert configuration changed.

### Bounded metrics rescue receiver (separate from primary Prometheus)

| Consumer | Target | Current evidence and classification |
| --- | --- | --- |
| Grafana pod → rescue query reader | `http://metrics-shadow-query-v1:8080` | Non-default datasource Service; a bounded query from the Grafana pod returned both expected source `up` series |
| Query reader → rescue TSDB | `http://metrics-shadow-v1:9090` | Nginx `proxy_pass` uses same-namespace Service DNS; the same read traversed the reader |
| Rescue receiver → n8n activity exporter | `pg-common-primary-metrics.postgres.svc:9187` | Independent scheduled scrape; rescue `up=1`. This is not a query to the n8n API or database |
| Rescue receiver → socrat-2 node exporter | Fixed WG host address on TCP 9100 | Scheduled `rescue-vpn-source` reported `up=1`. Node-specific witness of the designated exporter's textfile, not a fungible node-exporter service. Retain the current target pending monitoring-owner acceptance as a host-specific exception. |

Sources: `charts/prometheus/files/metrics-rescue/{datasource,reader,receiver}.yaml` and [rescue semantics](metrics-rescue.md). The shared node-exporter Service spans multiple nodes; using it here could silently observe the wrong host. Although a node DNS alias exists, switching to it would add resolver dependence and change the default `instance` label. Do not silently break time-series continuity or the scope of the existing single-host egress rule. Only `up` was queried, not account counts or identities. No scrape changes, mirror replay or VPN modifications.

### Pod-local hostname overrides and address families

`hostAliases` is distinct from a DNS record and can change what a consumer sees even when its URL has a public hostname. The live Deployment/StatefulSet/DaemonSet pod templates had three overrides:

| Pod template | Hostname → address class | Owner and assessment |
| --- | --- | --- |
| `public-entry-private/shared-entry-green` | RustFS public hostname → loopback | Shared-entry deployment; local routing, not a public DNS answer. Do not extrapolate the kube-system Traefik pod's public lookup to this entry. |
| `public-entry-private/shared-entry-moscow` | Same hostname → loopback | Same distinction, scoped to this pod template. No browser transaction tested. |
| `socrat-bot/socrat-bot` | `api.telegram.org` → reserved relay Service VIP | The bot container resolved both the external name and `socrat-telegram-relay.socrat-bot.svc.cluster.local` to the same VIP. The chart uses the same `telegramRelay.clusterIP` for its Service and host alias. The Service had a ready endpoint on target port 8443. Preserve the external TLS identity and scoped relay path; do not replace the URL with a `.svc` hostname or change global DNS. No Telegram request made. |

IPv6 inventory: 218 Services advertised IPv4; four of those also advertised IPv6, all headless (`otel-application-ingress`, `otel-trace-gateway`, `kube-prometheus-stack-kubelet`, `nfs-server`). All 218 live EndpointSlices were IPv4. A same-time address-family lookup from the Grafana sidecar returned IPv4 results for all four and no IPv6 address for any. `RequireDualStack` in these Service objects is not evidence that these clients have a working IPv6 transport. This does not cover host, external, or constructed IPv6 endpoints. No Service, relay, DNS or routing edits.

### Argo CD deployment destinations versus repository sources

All 70 live `Application` objects set `spec.destination.server` to `https://kubernetes.default.svc` (no alternate named destination); all had a reconciliation timestamp. These are 70 declarations of one in-cluster API identity, not 70 different network transports. From the application-controller pod, the name resolved to the Kubernetes Service VIP. A credential-free request over TLS with SNI, hostname verification and the mounted public cluster CA received HTTP 401. No service-account token used, no sync triggered. This establishes transport and an authentication boundary, not application-by-application successful deployment.

The Service's 443 maps to 6443; four ready addresses correspond to the [three API machines](../plans/private-kubernetes-api-ha.md), including two addresses for node 0. Keep this in-cluster authority separate from the unpublished host/operator API name. Neither duplicate node reachability nor a ready endpoint proves independent HA.

The same objects reference 78 HTTPS sources (five multi-source Applications): 74 GitHub references and one each for the Argo, CNPG, MariaDB and Redis-HA chart repositories. These are external source dependencies handled by repo-server, not candidates to replace with a cluster Service URL. This count does not establish a fresh network fetch: cached manifests and repository credentials were not inspected. No Git/Helm source, destination, credentials or application tracking changed.

### NFS mount consumers, separate from the DNS health probe

Read-only PV → claim → **running pod** join: 15 Bound `nfs-shared` PVs referred to the fixed LAN NFS server. Nine claims were referenced by running pods (11 pod-volume references); six had no running pod reference at snapshot time. Two additional Released PVs were excluded. No export paths or volume content inspected.

| Claim group | Running consumers' nodes | Running pod-volume references |
| --- | --- | ---: |
| Two Alertmanager state claims | socrat-0, socrat-1 | 2 |
| Loki, Pyroscope and Tempo candidate-named claims | socrat-1 | 3 |
| Thanos five-minute candidate-named claim | socrat-1 | 3 |
| Harbor Trivy, Remark42 and Schoolbot (one claim each) | socrat-1 | 3 |

A candidate-looking name does not make storage inactive. Conversely, Bound claims for Format Quorum (three), LMS (two) and Wishlist (one) had no running pod reference in this sample; this does not authorize removal. Separately, the ready NFS subdir provisioner on socrat-2 uses a direct NFS volume and `NFS_SERVER` set to the same LAN address. It is not counted among the nine claims.

On socrat-0 and socrat-1, unprivileged mountinfo inspection found respectively two and fifteen NFS kubelet mount rows with that server. These are mount rows, **not counts of unique PVs**. This confirms live host-level dependence, not merely an old manifest. The probe's pod-facing Service name is not a tested kubelet resolver or storage failover contract. Do not edit PVs, recreate claims, change exports or remount workloads for this DNS inventory. No mounts on socrat-2 were inspected in this check.

### Resolver bootstrap and policy coverage

Snapshot of all live Deployment/StatefulSet/DaemonSet pod templates and, separately, all pods whose phase was Running. These are counts of DNS configurations, not counts of application dependencies; templates and pods are different populations.

| Host network | DNS policy | Templates | Running pods |
| --- | --- | ---: | ---: |
| No | ClusterFirst | 155 | 193 |
| No | Default | 1 | 2 |
| Yes | ClusterFirstWithHostNet | 12 | 14 |
| Yes | Default | 4 | 4 |
| Yes | ClusterFirst | 1 | 6 |

The only non-host-network `Default` template was CoreDNS. Its default-zone Corefile serves `cluster.local`, imports custom configuration and forwards remaining queries to `/etc/resolv.conf`; forcing CoreDNS itself to consume cluster DNS could introduce a loop. The host-network `ClusterFirst` template was node-exporter: Kubernetes normally falls back to `Default` in that combination; the image lacked `cat`, so no resolver-file readback was obtained there. Do not equate that case with `ClusterFirstWithHostNet`. Host-network `Default` templates included private-gateway, Syncthing, x-ui and vpn-transit; not all templates had a running pod.

From the Grafana sidecar, `/etc/resolv.conf` named the `kube-system/kube-dns` VIP. An A query for `kubernetes.default.svc.cluster.local.` through that VIP returned NOERROR and an answer over both UDP/53 and TCP/53. The corresponding EndpointSlice had two ready endpoints on socrat-0 and socrat-5. This is resolver bootstrap infrastructure, not an application IP to replace with a DNS name. One successful sample does not test failover or upstream recursion. No DNS policy, forwarding, VPN or host resolver changes.

### Certificate-controller dependencies and name coverage

Live inventory: 11 namespace Issuers and one ClusterIssuer, all reporting Ready. Four are ACME clients of `acme-v02.api.letsencrypt.org` over HTTPS; the other eight are local CA/self-signed issuers, not connections to an external CA service. The 110 Certificate resources all reported Ready at this snapshot; that is neither a fresh renewal test nor proof that every client trusts its peer.

| Consumer / configuration | Destination | Role and boundary |
| --- | --- | --- |
| cert-manager, `letsencrypt-http01` ClusterIssuer and the `rancher` and `traefik-edge-letsencrypt` Issuers | Public Let's Encrypt ACME directory | Intentional external service identity; HTTP-01 solver. No order created or challenge replayed. |
| cert-manager, `kosm-test/kosm-public-dns01` | Same public ACME directory | External issuance with a separate DNS-01 solver. |
| Same DNS-01 solver | `kosm-acme-dns.kosm-test.svc.cluster.local:53` | RFC2136 nameserver configured via Service DNS, ready endpoint on 1053 TCP/UDP. No DNS update or TSIG material accessed. |

Seven Certificate specs explicitly include `.svc` names: OTel backends, cluster collector, both host ingress certificates, both Thanos warm APIs and Redis HAProxy. Some OTel certificates also request IP SANs: compatibility metadata, not client-side IP pins. Conversely `kosm-test/kosm-buildkit-server` requests only `kosm-buildkit`, whereas the API's configured transport uses the FQDN. A separate client-auth certificate has no DNS SAN requirement for that server name. Do not equate transport FQDN with verified SNI: check the effective client server-name selection before declaring a mismatch or changing certificates. No Secret contents read, issuance forced or TLS settings changed.

**BuildKit identity resolved.** Deployment commit `0d2eca87a` associates the live API image digest with `markmelix/kosm@062b403b54fc8c615ee05eddbfffd6d9084f23ea`. In that exact revision, `cmd/kosm-api/build.go` passes `--addr` from the configured builder and explicitly sets `--tlsservername kosm-buildkit`. From the running `kosm-api` container, the shipped `buildctl` used the Service FQDN on 1234, that short TLS name and the existing mounted CA/client credentials for a read-only `debug info` RPC. The server returned BuildKit v0.27.1. No credential contents were read out and no build, push or release was started. This supersedes the earlier unverified transport note: the DNS destination and short server SAN are intentional, and no certificate or URL change is required. The RPC does not attest an end-to-end build.

### Literal address candidates: comparison values, callbacks and listeners

| Configured field | Actual role | Decision |
| --- | --- | --- |
| `automation/service-path-socrat-3` and `service-path-socrat-5`: `BOT_SERVICE_VIP` | Expected DNS answer, also scoped egress policy input. The probe resolves `socrat-bot.socrat-bot.svc`, compares the result to the expected VIP, then checks `/healthz` both by Service name and against discovered EndpointSlice targets. | Do not replace the comparison value with a hostname or remove the direct comparison arm: this would stop measuring DNS/VIP drift. Source: `charts/monitoring-k3s/files/service_paths.py` and `templates/service-paths.yaml`. |
| Socrat Bot `TELEGRAM_WEBHOOK_IP` | Explicit public address setting paired with `TELEGRAM_WEBHOOK_URL`; distinct from bot outbound traffic to the Telegram API via its relay | External callback configuration; preserve separately pending provider-side attestation. No registration or delivery attempted. Source: `deploy/socrat-bot/values.yaml`. |
| `socrat-public-ip-probes` `--web.listen-address` | Host listener on 19116 | Bind address, not outbound scrape target. |
| `nl-staged-reader` and `traefik-edge` `--entrypoints.nl-public.address` | Two distinct node-local TCP entrypoints on 19445 and 19444 | Listener settings, not service discovery. No traffic or configuration changes. |

### Kubelet health-check addresses

Across the live Deployment, StatefulSet and DaemonSet **regular container templates**, 298 startup/readiness/liveness probe declarations comprised 196 HTTP, 56 TCP and 46 exec checks. Twelve HTTP/TCP declarations specified an explicit host; all twelve belonged to host-network Deployments pinned to a single node. A missing host in a native probe targets the pod by default, not a Service. Exec probes run in the container and may implement other checks; do not infer their dependencies from this count.

| Workload | Explicit target / probe purpose | Observed placement |
| --- | --- | --- |
| `socrat-public-ip-probes` | LAN listener, named `http-metrics` port; readiness and liveness | socrat-0 |
| `open-webui-gateway` | WG listener at port 18080; startup, readiness and liveness | socrat-0 |
| `traefik-edge` | Loopback `health` port; readiness and liveness | socrat-2 |
| `moscow-direct-owner` | Moscow entrance IP on 443; TCP readiness | socrat-4 |
| `vpn-transit` | Loopback 443; TCP readiness in template, zero ready replicas at sample | socrat-4 selector |
| `x-ui` | Loopback `primary-panel` or `primary-trojan`; three lifecycle checks | socrat-2 |

These host literals are **inbound listener tests from the kubelet**, not addresses used by an application to find another service. A Service URL could test another replica or the wrong listener; TCP success would still not prove that the expected certificate or application is serving. No probes, placements, VPN or restarts changed. Counts describe declarations, not successful executions.

### NetworkPolicy IP fields are packet filters, not transport authorities

Read-only cross-check of all 139 live Kubernetes NetworkPolicies and current Service ClusterIPs. 82 policies included `Egress` in `policyTypes`. Across both directions, 33 policies contained an `ipBlock`: 56 egress peer occurrences (49 `/32`, one `/16`, six `/0`) and 35 ingress peer occurrences (all `/32`). All were IPv4. Counts refer to `ipBlock.cidr`, not unique hosts, `except` subnets, permitted routes or actual flows.

Five egress `/32` occurrences exactly matched current Service VIPs:

| Policy (`namespace/name`) | Destination VIP belongs to | Allowed port |
| --- | --- | --- |
| `automation/socrat-service-path` | `socrat-bot/socrat-bot` | TCP 8080 |
| `automation/socrat-service-path` | `default/kubernetes` | TCP 443 |
| `automation/spi-triage` | `socrat-bot/socrat-bot` | TCP 8080 |
| `automation/spi-triage` | `default/kubernetes` | TCP 443 |
| `socrat-bot/socrat-telegram-relay` | `kube-system/kube-dns` | UDP/TCP 53 |

These are policy dependencies on VIP allocation; they are not evidence that the consumer bypasses DNS. If a VIP changes, review the owning policy and consumer together. Native `ipBlock` is not a DNS-name field; do not broaden to an entire CIDR or remove a rule as a string substitution. Ingress IPs can instead describe observed source identities (for example the flannel source documented in `charts/rustfs/templates/public-reader.yaml`). A config join alone does not establish packet ordering around Service translation or that every rule is required. No allow/deny tests, policy edits or application traffic generated.

### PostgreSQL service roles and single-instance read-only endpoint

All three `postgresql.cnpg.io/Cluster` resources in `postgres` had their desired instance count ready. EndpointSlice comparison for TCP/5432:

| Cluster | Ready instances | `-r` (any) | `-ro` (replicas) | `-rw` (primary) |
| --- | ---: | ---: | ---: | --- |
| pg-common | 2 | 2 | 1 | pg-common-1 |
| pg-critical | 3 | 3 | 2 | pg-critical-1 |
| pg-internal | 1 | 1 | 0 | pg-internal-1 |

`pg-internal-ro` exists but its slice is empty, consistent with a single primary and no replicas. This is not a DNS failure. Do not silently substitute `-r`/`-rw` for a replica-only client or increase replicas to make an inventory check green.

| Consumer | Destination | Evidence and scope |
| --- | --- | --- |
| Schoolbot | `pg-internal-rw.postgres.svc.cluster.local:5432` | `deploy/schoolbot/values.yaml` and the live `DATABASE_URL` authority. PostgreSQL SSLRequest from the application container received `S`; this tests protocol reachability, not TLS identity or authentication. No DSN logged or SQL issued. |
| pgAdmin | `pg-common-rw.postgres.svc.cluster.local:5432` | Server definition in live `postgres/pgadmin-config-browser-v4`, configured `verify-full` with common cluster CA reference |
| pgAdmin | `pg-critical-rw.postgres.svc.cluster.local:5432` | Same, with critical cluster CA reference |
| pgAdmin | `pg-internal-rw.postgres.svc.cluster.local:5432` | Same, with internal cluster CA reference |

pgAdmin entries are configured browser choices, not proof of an active administrator session. All point at service identities; no DB login, failover or address change performed.

### Grafana backend datasource drift: Loki and Tempo

| Consumer / UID | Live HTTPS authority | Git generator authority | Baseline / candidate |
| --- | --- | --- | --- |
| Grafana / `loki` | `10.250.0.3:3100` | `otel-loki.cattle-monitoring-system.svc.cluster.local:3100` | Viewer datasource proxy `/ready` returned 200; candidate TCP connected from Grafana pod |
| Grafana / `tempo` | `10.250.0.3:3200` | `otel-tempo.cattle-monitoring-system.svc.cluster.local:3200` | Same; earlier bounded trace readback also succeeded on the live datasource |

Both effective Grafana API URLs agree with the live provisioning resource `otel-grafana-datasources`; its TLS options enable client auth and CA verification and do not skip peer verification. Only nonsecret endpoint and boolean fields reported. The address is an externalIP shared by the two Services, **not** their ClusterIP. Unlike a numeric exporter telemetry label this is direct evidence of configured client IPs. `scripts/otel-production-grafana.py` already generates the desired Service names but also materializes credentials and other resources: do not rerun it as an address-only update. Preserve UIDs, CA/client material, derived fields and cross-datasource correlations. Before changing one URL, validate mTLS on that exact DNS name, capture a private preimage, guard against concurrent edits, account for provisioning reload and verify the same Viewer read afterwards. Rollback is the original URL on the same UID, not datasource recreation. No secret values printed, reload or configuration write performed.

**Loki datasource cutover applied and read back.** Before the change, tested both candidate Service FQDNs over mTLS from Grafana's existing datasource sidecar, using its mounted datasource trust and client identity without exporting keys: TLS 1.3, `/ready` 200 on both. Retained a private mode-0600 preimage. After checking that the parsed provisioning document differed only at UID `loki` URL, issued one UID/resourceVersion-guarded update to `otel-grafana-datasources`; exact byte readback matched. The existing watch/reload sidecar picked it up without a manual reload or restart. The authenticated Grafana API now reports `https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100`. Through the same Viewer proxy, Loki `/ready` returned 200 and a five-minute label metadata query returned success with eight labels; no log lines requested. Tempo stayed at the original IP and `/ready` remained 200. This is acceptance by the configured Grafana datasource proxy, not a human dashboard acceptance or new log ingestion test. The generator already specifies this Loki URL. Rollback if required: compare the current Loki URL and resourceVersion before reverting only this URL to its recorded preimage, preserve unrelated changes, and repeat proxy readback. Do not apply a stale entire Secret.

**Correction after reconciliation: Loki DNS acceptance was transient, not durable.** A follow-up read found the provisioning Secret back at the original IP for both UIDs. The Loki-preimage guard stopped the proposed Tempo patch before any write. Subsequent Viewer API readback confirmed both effective IP URLs and `/ready` 200. A baseline Open WebUI trace was readable through Tempo; the planned post-DNS comparison was not reached. Do not retry the Secret patch.

The persistent writer is the socrat-0 `homelab-otel-credentials.timer` path documented in [LMS observability](../applications/ai/lms-observability.md). The host refresher reconstructs both definitions; the resource manager reported a new Python-urllib update. Git already contains the DNS renderer in `ansible/scripts/otel-host-credentials.py` (`dabc9f046`). The installed root-owned script was not hash-attested or changed in this check. `ansible-playbook playbooks/otel-production-credentials.yml --limit socrat-0 --tags grafana-datasource-dns --list-tasks` selected just the backed-up refresher installation. Before deployment compare the installed script against the reviewed source (it manages more than these URLs). After deployment require both verified URL readbacks across multiple timer cycles, the same datasource reads, and unchanged TLS/correlation settings. If reverting, restore the reviewed previous host script as well; the Secret alone is not a durable rollback. Current status: both DNS transports qualified, both effective URLs still IP, persistent activation outstanding.

**Guarded writer installation.** The dedicated `grafana-datasource-dns` tag now checks the single-host limit, installed regular file ownership/mode, exact reviewed old/new SHA-256 and exact candidate hash before the backed-up copy. Other tag paths are unchanged. The accepted preimage is the immediate parent of `dabc9f046`; any older or locally modified refresher requires a separate private diff, not overriding the check. From `ansible/`, run `ansible-playbook playbooks/otel-production-credentials.yml --limit socrat-0 --tags grafana-datasource-dns --ask-become-pass --check` first, then the identical invocation without `--check` only after successful preflight. Use an interactive private prompt, not a password in command arguments. Syntax, task selection and the synthetic datasource renderer test passed. The host refused noninteractive sudo, so neither the installed digest nor an activation is claimed. Do not retry the live Secret patch.

**Writer payload rehearsal, no cluster write.** Ran the Git refresher's datasource function against an in-memory adapter initialized from the current provisioning data and matching Grafana leaf. Compared the entire parsed output without emitting values: exactly the two `url` fields changed, no Secret data key changed, and a second simulated tick made no additional patch. The synthetic regression also checks a subsequent client-certificate change: only the client certificate values change, DNS URLs and correlations persist, and another tick is a no-op. This qualifies the candidate renderer, not the installed host binary, kubelet projection, reload timing or production rotation. Recheck the live preimage immediately before installation.

**Repeatable NFS acceptance check:** `python3 scripts/check-nfs-probe-dns.py` reads current Ready exporter pods and scheduled `probe_success` plus its original sample timestamp at one Prometheus evaluation instant. It does not invoke `/probe`. Exit zero requires two matching Ready pods, each with a successful DNS-instance sample at most 30 seconds old and no extra fresh series. A pre-cutover run returned two ready pods, two fresh samples and zero successful DNS-instance pods (exit 1, expected). This checks scheduled reachability, not filesystem operations.

For frozen scrape activation, capture `otel_cluster_software_updates_sha256` from the exact second input used in successful two-input candidate validation. The guarded playbook now also checks the kubelet projection of `software-update-otel/collector.yaml` against that receipt before inspecting/stopping the collector. The live pod declares this ConfigMap mount and both `--config` arguments. Do not substitute a newly observed hash if the validated input changed; repeat validation. No lifecycle action was invoked to test this guard.

**December 12 stop condition: collector unhealthy before cutover.** The Prometheus Service proxy returned ServiceUnavailable; its sole EndpointSlice endpoint was not Ready or serving. The pod was 3/4: Prometheus, config reloader and Thanos sidecar Ready; `otel-cluster` in CrashLoopBackOff (51 restarts at inspection, previous exit 2 after one second, panic in previous container log). No config write or restart was issued. A failed API query is **unknown** probe status, not a DNS failure. Suspend frozen-scrape activation; first recover the collector through the owning monitoring incident process, verify stable container identity, healthy Service endpoint and fresh baseline samples, then revalidate both inputs. Do not delete storage or restart the pod as a DNS workaround.

Follow-up while the monitoring state was changing: the collector had a writable mount on the 10 GiB local-path Prometheus PVC (`prometheus-db` subPath). Metrics, Loki and trace exporters reference the same file-storage extension. Neither the stack nor the bound PVC identifies a particular damaged queue. Later the previously identified pod was NotFound; the Prometheus CR still requested one replica, but no matching Prometheus pod or StatefulSet was listed at that instant. Do not reuse the previous container or pod receipts. The NFS checker distinguishes an unavailable observation path (exit 2, unknown) from a successful read that rejects cutover (exit 1) and acceptance (exit 0).

**Recovery blocker narrowed (read-only).** The Ready Prometheus operator reported `Reconciled=False` on the unpaused CR: StatefulSet creation was rejected because the `otel-cluster` volumeMount still names `prometheus-kube-prometheus-stack-prometheus-db`, which the new `metrics-s5-tsdb` claim template does not declare. Both local-path PVCs were Bound. The CR still selected `socrat-0`, while the new PVC's selected-node annotation named `socrat-5`; the old PVC named `socrat-0`. A volume-name-only patch is not a storage migration. Coordinate with the monitoring relocation owner to reconcile claim identity, node placement, TSDB provenance and collector queue recovery as one decision. Do not mix the two claims, delete either, or patch the generated StatefulSet. This rejection explains why there was no replacement pod; it does not explain the earlier collector panic. The Service had zero endpoints and the NFS check again returned unknown (2).

**Recovery observed on socrat-5 (December 12).** Chart change `c5bf6e1c7` selects the fresh `metrics-s5-tsdb` claim. CR generation 48 was Available/Reconciled; the replacement pod was 4/4 with zero restarts at inspection. This is not proof of previous TSDB or queue continuity. NFS observation resumed: two ready exporters and two fresh samples, zero successful DNS-instance pods (exit 1, no longer unknown). The same one-target candidate validated with both inputs using the replacement collector, with unchanged container ID across the check. No ConfigMap patch or lifecycle action. For any activation or rollback re-read the live pod node, pass it explicitly as `-e otel_cluster_node=<node> --limit <node>`, and reacquire all hashes and identities. The playbook no longer silently targets socrat-0. Syntax and single-host selection checked for socrat-5; its noninteractive sudo was unavailable.

**NFS alert and panel baseline after relocation (before scrape change).** Read the running Prometheus rule API: `SocratServiceNfsUnavailable` was healthy/inactive, 120-second duration, selecting `job="service-probes",service_id="nfs"`, not an instance address. Executed the repository overview panel's complete expression against this Prometheus: `0` (healthy). Current dashboard ConfigMaps contain the NFS panel (ID 333 in overview and traffic-light). The first Viewer dashboard API read timed out. A bounded retry returned 200 for effective dashboard `socrat-overview`: panel 333 uses datasource UID `prometheus` and its expression exactly matched the repository. Running that effective expression through the same Viewer datasource proxy returned HTTP 200 and value `0`. This is a Grafana API and datasource readback, not a browser render. The rule selects per-series and a change of instance starts a different alert identity; the overview uses `max` plus freshness guards and can look healthy with only one exporter succeeding. Neither result replaces the two-exporter acceptance check. At this baseline that check still rejected the cutover: two fresh series, zero successful DNS-instance pods. Recheck all three after activation; do not generate a synthetic failure just to test the rule.

### PostgreSQL recoverability is a separate open check

December 12 read-only CNPG metadata: `pg-common`, `pg-critical` and `pg-internal` all reported healthy. None exposed a last successful backup or first recoverability point in cluster status; no `spec.backup` fields or plugins were present. There were no CNPG Backup objects in `postgres` or ScheduledBackup objects across namespaces. This does **not** exclude external backups or establish data loss. The [historical backup coverage handoff](../records/handoffs/backup-coverage-20261116.md) distinguishes application archives from independent restore evidence; do not extend an SQLite or prior Grafana restore receipt to the current PostgreSQL databases. Leave restore status unverified until the backup owner identifies an independent artifact and validates an isolated restore with representative readback. No dumps, database connections, restore jobs or alert changes were made for this check. Do not block or accept a Service DNS cutover on the strength of these findings.

**Rollback observation criterion.** Before activation, run `python3 scripts/check-nfs-probe-dns.py --legacy-baseline`; also use it after an intentional rollback once old samples have aged out. It requires the same two live exporter identities, freshness and success as the default DNS check, but matches only the reviewed original IP. On the recovered metrics service, legacy returned 0 (2/2 successful); default DNS returned 1 (0/2). This verifies that the rollback target is measurable and healthy, not that a production rollback was executed. Do not treat either observer errors (2) or an exit 0 in legacy mode as DNS acceptance.

**LiteLLM OTLP follow-up, December 12.** The Ready `llm/litellm` pod was configured with service name `litellm` and `always_on` sampling. From that container, using the configured CA, client certificate and key without exposing them, the exact application-ingress Service FQDN on 44318 passed hostname-verified TLS 1.3. No OTLP payload or inference was sent. The Grafana Viewer Tempo search for exact `resource.service.name="litellm"` returned no hit in the hour ending 06:54:36 UTC. In the identical window the `open-webui` control returned a trace whose separate ID lookup contained a matching resource with spans. This separates LiteLLM transport reachability from actual SDK delivery; neither DNS failure nor application inactivity is established. The mounted configuration's source ConfigMap had `litellm_settings.callbacks` but neither literal `otel` nor `opentelemetry` was a list entry; absence of those literals does not rule out custom instrumentation. Reconcile instrumentation ownership or observe natural application exports before claiming end-to-end coverage. No callback changes.

**LiteLLM callback ownership reconciled.** `deploy/platform/litellm/values.yaml` explicitly sets the OTLP URL for transport only and lists `prometheus` alone under `proxy_config.litellm_settings.callbacks`. The Argo-tracked `llm/litellm-config` and the actual `/etc/litellm/config.yaml` mounted with `subPath` in the Ready proxy agree: exactly `[prometheus]`, no separate success/failure callbacks. The Deployment passes that path as its config argument. Thus the native `otel` callback is not enabled by this configuration; a TLS handshake or `always_on` setting cannot establish proxy span emission. The separate `ansible/playbooks/otel-litellm-sdk.yml` rollout appends the callback only after dedicated proxy privacy and credential-renewal proofs. Do not apply it or patch the generated ConfigMap as a DNS repair. Future SDK enablement must account for the Argo values owner and pass the existing gates before functional acceptance. No model call or callback enablement performed.

**NFS API admission rehearsal (server dry-run only).** The ConfigMap had no Argo tracking annotation or owner reference; managed fields attributed `scrape.yaml` to `kubectl-patch`. This does not exclude other writers. The API accepted a server-side dry run of a JSON Patch testing both object UID and resourceVersion before replacing only `/data/scrape.yaml`. Its returned `data` exactly matched the reviewed candidate with `collector.yaml` untouched. An immediate separate GET verified original UID, version and full data unchanged; the legacy scheduled baseline still passed in this session. No candidate was staged, no container was restarted and no rollback was executed. Rebuild the patch against a new read rather than reusing a dry-run receipt for activation.


**December 12 production NFS probe cutover.** Reattested the original private scrape preimage, ConfigMap UID/version, both projected collector inputs, installed binary, container and pod on socrat-5; validated the reviewed replacement in the running image. Applied only `/data/scrape.yaml` using UID/version tests; exact API readback and host projection matched. The local Ansible invocation timed out awaiting completion; no blind stop retry. A subsequent identity/readiness guard aborted before a second stop. Readback showed the same pod UID and one collector restart, all four containers Ready, other restart counts unchanged. During series turnover the strict acceptance gate correctly rejected mixed IP/DNS observations; subsequent reads passed with two fresh successful DNS-instance pods and no matching legacy pod. `SocratServiceNfsUnavailable` remained healthy/inactive. The previously attested panel expression returned `0` via the Grafana Viewer datasource proxy (200). No NFS mount/export or alert policy changed. Rollback remains a guarded one-field reverse patch, projected preimage validation and exact current collector activation followed by `--legacy-baseline`; no production rollback was executed.


**December 12 persistent Grafana cutover.** The broad source-install preflight correctly refused the deployed 125-line legacy writer, distinct from the 350-line reviewed source. Did not relax the whole-file copy guard. The separate `ansible/playbooks/otel-grafana-legacy-writer-dns.yml` pins the exact installed root-owned file, takes a private backup, replaces only the URL expression in the Loki/Tempo comprehension, validates Python syntax and checks the full expected candidate hash. Check mode and application passed on socrat-0. The host timer produced both DNS URLs in the Secret and the sidecar file, but automatic Grafana provisioning reported `context canceled` and left Tempo's effective URL on the old IP. A single authenticated local datasource provisioning reload returned 200; no restart, database edit or datasource recreation. Across three distinct successful service completion timestamps the Viewer API confirmed both effective DNS URLs, client TLS + CA checks enabled, peer verification not skipped, both `/ready` responses successful, a recent Loki label query nonempty, and the same naturally occurring Open WebUI trace retrievable by ID with a matching resource. No payloads or credentials reported. To roll back, guard the current writer hash, restore the private original file and verify its original SHA, wait for the timer/projection, reload if necessary and verify both effective URLs and the same functional reads. Do not restore an entire stale Secret. This action does not reconcile the legacy writer's unrelated renewal logic to the current source.

**HOME application ingress → global sampler: confirmed live IP pin (December 12).** On socrat-1 the running unit's process selects `/etc/homelab-otel/application-ingress.yaml`; its installed `otlp/global-sampler` exporter specifies `10.250.0.1:44317` rather than the Service FQDN in Git. Its process resolver contents match the host; the repo's unit-specific resolver file was absent and systemd reported no read-only resolver bind. A bounded natural 12-second observation recorded +15 accepted and +21 forwarded spans (aggregate asynchronous counters, not a per-trace receipt). The candidate headless Service and its slice expose the same address/port; querying cluster DNS directly on the host resolved it. Do not equate that with process DNS availability. Qualify per-unit DNS and TLS with the existing client identity and retain CA/peer verification before changing this live exporter. A host-wide resolver change or replacement of unrelated collector configuration is not required by this finding. No configuration change, signal, credential output or test span.

**Host exporter per-unit DNS/TLS preflight.** On socrat-1 a temporary systemd service bound the candidate resolver file over its own `/etc/resolv.conf`. A reduced egress allowlist (cluster DNS VIP and gateway network only) failed name resolution. Rehearsing the complete repository IP allowlist, including loopback and pod CIDR, returned the expected headless address via `dig`, explicit DNS NSS and normal `getent`. Connecting by the Service FQDN on 44317 using the live exporter-configured CA/client identity verified TLS 1.3 and negotiated ALPN `h2`. This is a transport handshake from an isolated unit, not an accepted OTLP export from the real Go process. The trials differed in more than one sandbox setting; do not infer which individual allowance caused the difference. Temporary resolver files and units were removed. The production resolver and collector PID were unchanged; no payload, unit restart or host-wide DNS change. Before activation validate the exact running collector/config delta, sandbox and queue persistence, prepare private preimages, and require natural intake/forward progress after restart.

**Production unit trial rolled back; do not redeploy the current resolver bind as-is.** On socrat-1 the installed collector validated the old configuration with only the exporter authority changed. Its other live settings differ from Git and were preserved. Queue size and exporter send failures were zero at baseline. Saved root-only preimages in `/var/backups/application-ingress-dns-g0vca7kw`, added only the reviewed resolver bind and DNS allowance to the unit, and restarted only the application ingress. Acceptance failed: systemd reported `226/NAMESPACE`, unable to set up the mount at `/./run/NetworkManager/resolv.conf` (host `/etc/resolv.conf` is a symlink). This was a process startup failure, not a backend TLS failure. The transient handshake did not reproduce the full sandbox. Restored original config and unit byte-for-byte, removed the candidate resolver file and restarted the original unit. A 10-second post-rollback read showed +48 accepted / +47 sent spans, zero send-failure delta and empty queue. These asynchronous counters do not prove zero loss during restart. The live exporter remains on the original IP. Next qualify the actual full unit hardening and symlink target in a disposable unit, including successful exec, without restarting production or modifying the host resolver.

**Namespace incident follow-up (no production restart).** On the same host, disposable units using the charted service hardening, network allowlist, private writable test directory and temporary resolver verified normal DNS, client-authenticated hostname TLS and HTTP/2 both when binding to `/etc/resolv.conf` and when binding to its resolved NetworkManager path. A file-backed test unit separately ran the deployed collector binary's `validate` in `ExecStartPre` and a DNS/TLS probe in `ExecStart`, carrying the original sandbox properties but using a one-shot probe and isolated queue directory. All three sequential starts succeeded; no production listener or queue opened. Removed temporary units and files and checked unchanged host resolver contents and production PID. This **did not reproduce** the production failure and does not justify changing the mount destination. The initial production acceptance read immediately after a `Type=simple` restart was not a readiness fence; path traversal through `/proc/PID/root/etc/resolv.conf` is also unsuitable for an absolute symlink. Before any further production trial, wait for the real process health and inspect from its mount namespace, hold the resolver source until all candidate processes have stopped during rollback, and correlate the journal by invocation ID. Do not assign the historical namespace error to a particular start phase without that evidence.


**December 12 HOME gateway cutover accepted.** Journal correlation separated the prior failed candidate invocation (`226/NAMESPACE` after systemd reported Started) from its healthy rollback. Reattested the original files against the root-only backup, validated the one-field collector candidate with the installed binary and verified health and empty queue before activation. Applied only the destination authority in the collector config and the reviewed per-unit resolver bind/DNS egress allowance. Waited for the actual health endpoint before using `nsenter` on the new process: its `/etc/resolv.conf` matched the candidate byte-for-byte, host resolver bytes remained unchanged, and the same PID remained healthy after natural traffic. In one observation interval both accepted and forwarded spans rose by 21, failed sends remained zero and queue size was zero. This confirms exporter progress, not per-span backend readback. The original bind destination works; the precise cause of the earlier namespace setup failure remains unproven. Rollback: guard current files, stop this unit before removing its resolver source, restore the verified original config and unit from `/var/backups/application-ingress-dns-g0vca7kw`, reload systemd, start only this service and repeat health plus natural forwarding checks. No global DNS, queue content or downstream collector changes.

**Downstream readback after the HOME gateway cutover.** Confirmed the same collector invocation was active on socrat-1. From 07:28:55 through 07:31:06 UTC, strictly after activation, the Grafana Viewer Tempo datasource found natural `open-webui` and `lms-backend` traces. For each, a separate trace-by-ID read verified the exact resource service name and at least one span whose own start timestamp fell inside this interval (not merely an older trace returned by search). Open WebUI's Deployment still configured the HOME application-ingress Service URL. No `vllm` match in this short window; not evidence of failure. No IDs, attributes beyond the checked service name, or payloads reported. These are storage/read-path receipts for the named clients alongside collector flow counters, not a hop-by-hop attribution for every span. No requests to the applications or inference endpoints.

**Native agents → cluster OTLP receiver (4317), separate from trace gateway (44317).** Chart change `e5ee75896` retains the VPN-facing `10.250.0.1:4317` as a Service externalIP and selects the relocated collector. Live `otel-native-agent-ingress` had one ready endpoint, the Prometheus pod on socrat-5. On socrat-1 the native agent unit still configures the VPN IP as its transport destination, matching `ansible/playbooks/otel-production-agents.yml`; adding the Service did not migrate the client. The agent exporter configuration separately sets `server_name_override` to `kube-prometheus-stack-prometheus.cattle-monitoring-system.svc`, which the cluster certificate requests. The new Service name is not that TLS identity. Cluster DNS returned the new Service ClusterIP, whereas the host's default resolver did not resolve its FQDN. A future one-host trial must preserve the existing verified SNI, test the ClusterIP route and real agent's unit policy, queues and metrics/log forwarding separately. Do not copy the trace-ingress resolver rollout to all agents or change DNS/IP SANs solely on this evidence. No agent or receiver change made.

**Native agent socrat-1: transport qualified, activation deferred on queue pressure.** An isolated systemd unit used the agent's three client `LoadCredential` sources, a unit-private cluster resolver, restricted filesystem, private tmp and no-new-privileges. The new Service FQDN resolved to its ClusterIP. With the existing Prometheus TLS identity as SNI, both the original VPN address and the DNS destination completed verified TLS 1.3 and negotiated `h2`. No OTLP requests sent and no production agent restart; host resolver and agent PID unchanged. The real agent's loopback telemetry on 8888 showed both exporters progressing over eight seconds (+142 log records and +45,214 metric points), but `otlp/logs` occupied over 99.98% of its 134,217,728-unit reported queue capacity at both reads; the other queue also had substantial backlog. Do not copy the near-empty trace ingress rollout assumptions to this host agent. Check sustained queue headroom, enqueue failures, receiver capacity and queue persistence with the metrics owner before restarting even one agent. A handshake cannot establish that the receiver can drain this workload. No queue deletion, resizing or changes to logging policy.

**Queue pressure follow-up, two non-simultaneous read-only windows.** On socrat-1 seven samples five seconds apart kept the logs queue above 134,200,000 / 134,217,728 throughout. Journald accepted +2,384 records, filelog accepted +0, and the logs exporter sent +734. Metrics backlog meanwhile fell by 33,486,794 queue units; its cumulative enqueue-failure counter was nonzero but did not increase. Agent journal category counts over three minutes included `sending queue is full` and `connection refused`; these counts are not lost-record totals or proof of the failing hop. From socrat-5 the actual cluster collector's telemetry showed OTLP accepted +10,467 log records, refused +0 and the Loki exporter sent +843 over a separate ten seconds; its queue grew from 47,669,499 to 52,141,771 of 268,435,456. These are aggregate samples across clients and processing stages, not an end-to-end loss equation or proof Loki itself is at capacity. Both layers show backlog despite forward progress. Hold the agent DNS restart; investigate sustained Loki exporter throughput, retries and ingestion response classes before any queue or filtering change. No raw application logs or payloads reported, no configuration changes.

**Collector/Loki follow-up, no writes.** In a 60-second collector series (five reads 15 seconds apart), the Loki exporter queue increased at every sample: 101,926,854 → 125,269,739 of 268,435,456 units. OTLP accepted +56,577 and refused +0 log records; the Loki exporter sent +3,496. Do not equate receiver-minus-exporter directly with losses. In a separate 20-second pair of authenticated Loki `/metrics` reads through the Viewer datasource proxy, `otlp_v1_logs` returned +206 HTTP 204s with no increment in the observed 400 or 503 series. Distributor received +2,122 lines across ingestion paths; the discarded samples counter did not increase. A bounded recent collector log tail had no `otlp_http/loki`-named lines; this is not proof of no retries. The observation establishes an increasing upstream queue despite successful ingestion, not that Loki rejected the bulk of sends. Leave the host cutover deferred and inspect batching, queue consumer concurrency, processing throughput and disk/receiver saturation before changing limits. These windows are not a capacity benchmark. No synthetic pushes, data sampling or queue edits.

**Request size and latency check.** The public Grafana Viewer path timed out before returning metrics. Read Loki's `/metrics` directly over its verified Service name using the provisioned datasource identity in the existing Grafana sidecar, no HTTP writes. Across 30 seconds the `otlp_v1_logs` route counted 238 requests / 350,522 request bytes (about 1.47 kB per request), 238 HTTP 204s with summed server duration 0.2227 s (about 0.94 ms/request), no increase in the observed 400 or 503 counters. These server-side means are neither tail latency nor client queue wait/network duration and cannot attribute each request to a specific exporter. The actual collector logs pipeline has no batch processor and no explicit queue batching config; two configured consumers do not prove two continuously active senders. A separate 10-second collector window saw +793 records sent while the exporter queue rose from 191,662,336 to 191,965,756 bytes (about 72% of capacity). Small successful requests plus a large backlog warrant measuring local persistent queue I/O and client-side send overhead before concluding server overload or changing batching. No config, retention, privacy filters or queue data changed.

**Queue-device and collector pressure sample, socrat-5.** Using the exact running CRI container and pod UID, mapped the collector's `/var/lib/otel-data/otel-cluster/cluster` mount to `sdb1` (parent `sdb`). In 30 seconds the collector process's `write_bytes` rose by 2,497,679,360; its cgroup reported some I/O pressure for 5.0% of the interval and no CPU-throttled time. Shared device counters: 39.1% busy, mean completed write time 1.24 ms, 4,894 completed flushes averaging 0.19 ms. Concurrently the Loki queue grew from 194,805,530 to 195,961,296 bytes while +1,740 records were sent. Process writes include other pipelines; disk totals include other users. No sender duration series with the Loki exporter label was exposed in this sample. These means show write activity and some stalls but cannot identify per-queue I/O amplification, tail latency, or prove disk saturation. Do not disable fsync, remove queue files or increase concurrency on this basis. Next compare enqueue/dequeue batching in an isolated representative test, retaining the durability and privacy settings. Read-only counters only, no queue database inspection.

**Isolated queue batching comparison (no production export).** Two disposable unprivileged 0.164.0 collector instances ran sequentially on socrat-1 using a loopback OTLP/HTTP JSON receiver and loopback counting sink, separate empty file-storage directories, `fsync: true`, two consumers and the repository cluster log pipeline processors (including the ingestion cut and privacy transform). Sent 64 one-record synthetic requests with distinct body IDs and a synthetic sensitive attribute. Without explicit queue batching the sink saw 64 requests of one record; with `sending_queue.batch` (`sizer: items`, min 16, max 32, timeout 300ms) it saw four requests of 16. In both runs all 64 IDs arrived exactly once in the observation and the sensitive marker was absent. Temporary processes and files removed; no live queue, credential or application traffic used. This isolates downstream request coalescing, **not** pre-enqueue disk write reduction, durability across crashes, or sustained throughput on the production PVC. Do not infer queue relief from these counts. Measure enqueue-side writes and drain latency under a bounded slow synthetic sink before any production change.

**Slow-sink follow-up.** Kept the synthetic sink gated until all 64 single-record HTTP submissions had returned, then imposed 25 ms per serialized sink request. Both arms preserved all IDs and removed the synthetic sensitive attribute. The initial `/tmp` trial was tmpfs and its zero `write_bytes` was not disk evidence. Repeated in disposable private directories on socrat-1's ext4 host filesystem, not the production PVC. No explicit batching: 64 sink requests, 1.659 s from gate release to observation of the last record, +1,961,984 process `write_bytes` before release and +6,414,336 overall. Queue batching: 4 sink requests, 0.150 s, +3,948,544 before release and +6,893,568 overall. These are one run per arm, 50 ms completion polling, flat synthetic traffic, and process-wide counters (not physical device bytes or writes exclusively attributable to enqueue). Batching amortized the imposed per-request delay; no reduction in accounted write bytes observed. Do not extrapolate the artificial 25 ms cost to the measured sub-millisecond Loki server mean or use this as a production rollout gate. No production service, queue or workload touched.

**Native-agent rollout scope check.** The default play targets socrat-0/1/2/3 serially, but serial order is not a queue safety criterion. During overlapping bounded reads on socrat-0 and socrat-1, each log exporter was at 99.99% of 128 MiB at the final read while both metric queues were empty. Both agents sent logs and metrics over ten seconds. A separate socrat-3 read found its log queue at 44,031,818 of 134,217,728 bytes and metric queue empty. The pinned socrat-2 SSH route timed out; node Ready is not an exporter receipt. On socrat-5 the shared Loki exporter remained backlogged at 202,467,360 / 268,435,456 bytes and sent +890 records over a separate ten seconds. The pressure is not confined to the initially investigated agent. Do not select another host for restart merely because its queue is less full; first establish sustained headroom and an accepted drain/rollback criterion. No changes to routing, agents or queues.

**Cluster collector → Loki transport is already on Service DNS.** The `otel-cluster` container in the Prometheus pod on socrat-5 sets `OTEL_LOKI_ENDPOINT=https://otel-loki.cattle-monitoring-system.svc:3100/otlp`, matching `charts/prometheus/values.yaml`. The active ConfigMap routes the logs pipeline only to `otlp_http/loki`, consumes that environment endpoint, and configures CA/client certificate/key without skipping peer verification. To distinguish an actual collector socket from a pod-network peer, matched the running CRI collector PID's socket fd inodes against its network namespace's established TCP entries. Three consecutive samples each showed three owned connections to `10.43.76.97:3100`, the Service ClusterIP, not the externalIP `10.250.0.3`. No packet contents inspected. Together with successful Loki ingestion and collector send counters, this qualifies the normal backend path without claiming individual request attribution. Do not retarget this exporter to a Pod IP or externalIP to address queue pressure. No address change or rollback required for this hop.

**Collector metric writers: the two port-9090 targets are not interchangeable.** In pod `prometheus-kube-prometheus-stack-prometheus-0`, production `otlp_http/metrics` targets `http://127.0.0.1:9090/api/v1/otlp`: a deliberate same-pod hop to Prometheus with `--web.enable-otlp-receiver`, not a remote address to migrate. Separately, `otlp_http/shadow_canary` targets `http://metrics-shadow-v1:9090/api/v1/otlp`, same-namespace Service DNS with one Ready rescue TSDB endpoint. This is the write side, distinct from the previously audited query reader. Inspected both collector config inputs: the software-update overlay contributes receiver wiring; it does not redirect the production exporter to the rescue TSDB. In one ten-second collector sample production reported +159,550 sent metric points and shadow +237; their queue sizes were zero at both reads. Counts are per exporter, not proof of data parity or long-term retention. Neither path requires an address change; routing production through the shadow Service would change the storage contract. The separate `otlp/traces` exporter is configured for the trace-gateway Service FQDN but had no sent-span series in this read, so this check does not attest its delivery.

**Global tail sampler → Tempo, separate from the migrated HOME ingress and Grafana reader.** The active `homelab-otel-traces` unit on socrat-0 explicitly sets `OTEL_TEMPO_ENDPOINT=10.43.12.201:4317`; `ansible/playbooks/otel-production-agents.yml` reads the Service's current ClusterIP and renders it into the unit. This is a confirmed client pin to a Service VIP, not merely a numeric metric label. The exporter separately verifies `otel-tempo.cattle-monitoring-system.svc.cluster.local` via `server_name_override`. The same FQDN resolved to the VIP when querying cluster DNS directly but not using the host default resolver. The sampler metrics listener uses the VPN address, not the native agent's loopback 8888. Candidate: per-unit resolution and DNS endpoint, retaining mTLS identity. Unlike a stateless forwarding proxy this is the single tail sampler: the repository specifies a 30-second decision wait. An empty persistent exporter queue cannot establish that in-memory undecided traces are drained. Require a plan for upstream intake and pending sampling decisions before restarting; do not create a second independent tail sampler or change global host DNS as a shortcut. No unit changes, synthetic spans or restart.

**Sampler → Tempo unit-scoped transport qualified, not activated.** On socrat-0 a disposable systemd unit used cluster DNS bound only over its resolver, the sampler's three `LoadCredential` client sources, `ProtectSystem=strict`, `ProtectHome=yes`, private tmp and no-new-privileges. Connecting to the Tempo FQDN on 4317 with the same hostname for verification resolved to the expected ClusterIP, verified TLS 1.3 and negotiated `h2`. Sent no gRPC payload. The host resolver and production sampler PID remained unchanged. On the real sampler's VPN metrics listener three reads over 32 seconds showed 80 new trace IDs, zero increment to early drops, and `sampling_traces_on_memory=20000` throughout. The retained-trace gauge is not a count of undecided traces; waiting 30 seconds with intake still active is not a drain. Do not equate 20,000 retained entries with projected loss. Before restart, verify the deployed collector version's shutdown semantics with a synthetic isolated tail sampler and delayed spans; identify all input senders and their retry/queue guarantees. No changes to production routing or sampler state.

**0.164.0 sampler graceful shutdown trial.** Ran `tests/fixtures/otel-tail-shutdown/check.py` unprivileged on socrat-0 with the installed binary and repository `trace-gateway.yaml` tail policies/batch settings. Loopback-only synthetic parent and child share a trace ID across two collector processes; each run uses its own temporary fsync-enabled exporter queue reused across that run's restart, not the live queue. SIGTERM one second after accepting an ERROR parent (before its 30-second decision): nothing reached the sink before the signal, the parent arrived by clean exit, and the ERROR child arrived after restart. With `--late-error`, the short OK parent was accepted but did not reach the sink on shutdown or later; only the ERROR child received after restart arrived. Both processes exited cleanly in both trials. This distinguishes flushing already eligible work from retaining a complete trace when its keep reason arrives later. Do not equate clean exit or exporter persistence with tail decision continuity. Keep the production sampler on its current VIP until intake can be coordinated across senders or an explicit partial-trace window is accepted. No production service restart or telemetry generated.
