# Service DNS dependency register (partial)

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
