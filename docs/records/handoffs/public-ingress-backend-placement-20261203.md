# Direct public Ingress backends — 3 December 2026, 02:23 UTC

The [external run](https://github.com/alchemmist/homelab/actions/runs/47018604123)
matched all 108 native HTTPS samples at `541ee0c38`. Separately joined the 36
managed names in that revision to live class-traefik Ingress rules, namespaced
Service ports, and matching TCP EndpointSlice ports. Required the slice's Service
owner UID, `ready=true`, no terminating flag and an endpoint nodeName. All 41
distinct namespace/Service/port references resolved to at least one such endpoint;
32 had endpoints on only one node. The reads were sequential, not an atomic
cluster snapshot. Node numbers below mean socrat-N, not independent data copies.

| Managed host | Direct Ingress Service:port → ready nodes |
|---|---|
| `0.socrat.alchemmist.xyz` | `syncthing/public-web-syncthing-0:80` → 0 |
| `1.socrat.alchemmist.xyz` | `syncthing/public-web-syncthing-1:80` → 0 |
| `alchemmist.xyz` | `blog/blog:80` → 0,5 |
| `argocd.socrat.alchemmist.xyz` | `argocd/argo-cd-argocd-server:443` → 0 |
| `auth.socrat.alchemmist.xyz` | `identity/authentik-server:80` → 0,1,5; `identity/authwall:80` → 1; `identity/password-self-service:80` → 1; `identity/socrat-authentik-theme:80` → 1,4,5 |
| `bot.socrat.alchemmist.xyz` | `socrat-bot/socrat-bot:8080` → 1 |
| `cats.alchemmist.xyz` | `cats/cats:80` → 1,5 |
| `chat.alchemmist.xyz` | `llm/open-webui:8080` → 5 |
| `fq.alchemmist.xyz` | `format-quorum/format-quorum:80` → 5 |
| `grafana-mcp.socrat.alchemmist.xyz` | `cattle-monitoring-system/grafana-mcp:8000` → 5 |
| `grafana.socrat.alchemmist.xyz` | `identity/public-web-grafana-proxy:80` → 0 |
| `harbor.socrat.alchemmist.xyz` | `harbor/harbor-core:80` → 0; `harbor/harbor-portal:80` → 0 |
| `img.alchemmist.xyz` | `img-proxy/img-proxy:80` → 1 |
| `kuma.socrat.alchemmist.xyz` | `uptime-kuma/public-web-kuma-proxy:80` → 0,2 |
| `litellm.socrat.alchemmist.xyz` | `llm/litellm:4000` → 5 |
| `llm.alchemmist.xyz` | `llm/litellm-branding:8080` → 5; `llm/litellm:4000` → 5 |
| `llm.socrat.alchemmist.xyz` | `llm/open-webui:8080` → 5 |
| `lms.alchemmist.xyz` | `lms/lms:80` → 5 |
| `monori.alchemmist.xyz` | `monori/monori:80` → 5 |
| `n8n.socrat.alchemmist.xyz` | `automation/n8n:80` → 0,5 |
| `netbird.socrat.alchemmist.xyz` | `identity/netbird-edge-forwarder-grpc:8082` → 0; `identity/netbird-edge-forwarder:8080` → 0; `identity/netbird-relay-home:33080` → 0 |
| `openhands.socrat.alchemmist.xyz` | `identity/openhands-oidc:4180` → 5 |
| `pr-agent.socrat.alchemmist.xyz` | `pr-agent/pr-agent:80` → 5 |
| `rancher.socrat.alchemmist.xyz` | `cattle-system/public-web-rancher-proxy:80` → 0 |
| `remark42.alchemmist.xyz` | `remark42/remark42:80` → 1 |
| `rustfs.socrat.alchemmist.xyz` | `identity/authentik-server:80` → 0,1,5; `identity/rustfs-console-http:80` → 1; `identity/rustfs-gateway:8080` → 2; `identity/rustfs-public-reader:80` → 1,2; `rustfs/rustfs:9000` → 0 |
| `search.socrat.alchemmist.xyz` | `llm/searxng:8080` → 5 |
| `socrat.alchemmist.xyz` | `identity/rustfs-public-reader:80` → 1,2; `rustfs/rustfs:9000` → 0; `socrat-home/socrat-home:8080` → 1,5 |
| `spi-evidence.socrat.alchemmist.xyz` | `identity/rustfs-gateway:8080` → 2 |
| `spi.socrat.alchemmist.xyz` | `automation/spi-queue-ui:8080` → 5 |
| `status.alchemmist.xyz` | `uptime-kuma/public-web-kuma-proxy:80` → 0,2 |
| `umami.alchemmist.xyz` | `umami/umami:80` → 5 |
| `venice.socrat.alchemmist.xyz` | `venice-api/venice-api:8080` → 5 |
| `wiki.socrat.alchemmist.xyz` | `wiki/wiki-runtime-wiki:http` → 5 |
| `wishlist.alchemmist.xyz` | `wishlist/wishlist:80` → 5 |
| `www.alchemmist.xyz` | `blog/blog:80` → 0,5 |

For **30/36 names** none of the listed backends had a Ready endpoint on either
socrat-2 or socrat-4. The only socrat-4 endpoint among these references was an
Authentik theme replica, not `authentik-server`. Monori's Ingress frontend was
only on socrat-5. RustFS reader placement included NL but the chart's reader
upstream and the legacy public route target `rustfs/rustfs`, observed only on
socrat-0. Reader placement alone does not demonstrate local object availability.

A surviving *entrance* can still reach a remote healthy backend. Losing other
*sites* is a stronger failure; distinguish the two experiments. The table does
not resolve route priority, class-specific watch filters, CRDs, OIDC, databases,
PVCs, app replication, TLS termination or reachability after a partition. Do not
move state or scale single writers to turn this inventory into an availability claim.
