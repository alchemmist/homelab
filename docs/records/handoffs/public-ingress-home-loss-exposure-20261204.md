# Direct backend exposure to HOME loss — 4 December 2026, 13:27 UTC

This counts all Ingress paths, including HTTP-01 bridges; it is not an application-only count. Of 45 distinct Service port references, 45 had ready endpoints and 37 had endpoints on only one node. For 33/36 hosts no referenced port had a ready endpoint on either VPS. These counts are not directly comparable to the December 3 app-route inventory.

Read-only sequential snapshot of class `traefik` routes for the 36 managed names. Each Service port is joined to a matching TCP EndpointSlice port and Service owner UID; only ready, non-terminating endpoints with nodeName count. Remaining endpoints mean only placement on socrat-2 or socrat-4, not that any backend, data or entrance survived. No outage was induced.

| Host | Direct Service ports with an endpoint outside HOME / total |
|---|---:|
| `0.socrat.alchemmist.xyz` | 0/2 |
| `1.socrat.alchemmist.xyz` | 0/2 |
| `alchemmist.xyz` | 0/2 |
| `argocd.socrat.alchemmist.xyz` | 0/2 |
| `auth.socrat.alchemmist.xyz` | 1/5 |
| `bot.socrat.alchemmist.xyz` | 0/2 |
| `cats.alchemmist.xyz` | 0/2 |
| `chat.alchemmist.xyz` | 0/2 |
| `fq.alchemmist.xyz` | 0/2 |
| `grafana-mcp.socrat.alchemmist.xyz` | 0/2 |
| `grafana.socrat.alchemmist.xyz` | 0/2 |
| `harbor.socrat.alchemmist.xyz` | 0/3 |
| `img.alchemmist.xyz` | 0/2 |
| `kuma.socrat.alchemmist.xyz` | 1/2 |
| `litellm.socrat.alchemmist.xyz` | 0/2 |
| `llm.alchemmist.xyz` | 0/3 |
| `llm.socrat.alchemmist.xyz` | 0/2 |
| `lms.alchemmist.xyz` | 0/2 |
| `monori.alchemmist.xyz` | 0/2 |
| `n8n.socrat.alchemmist.xyz` | 0/2 |
| `netbird.socrat.alchemmist.xyz` | 0/4 |
| `openhands.socrat.alchemmist.xyz` | 0/2 |
| `pr-agent.socrat.alchemmist.xyz` | 0/2 |
| `rancher.socrat.alchemmist.xyz` | 0/2 |
| `remark42.alchemmist.xyz` | 0/2 |
| `rustfs.socrat.alchemmist.xyz` | 0/6 |
| `search.socrat.alchemmist.xyz` | 0/2 |
| `socrat.alchemmist.xyz` | 0/4 |
| `spi-evidence.socrat.alchemmist.xyz` | 0/2 |
| `spi.socrat.alchemmist.xyz` | 0/2 |
| `status.alchemmist.xyz` | 1/2 |
| `umami.alchemmist.xyz` | 0/2 |
| `venice.socrat.alchemmist.xyz` | 0/2 |
| `wiki.socrat.alchemmist.xyz` | 0/2 |
| `wishlist.alchemmist.xyz` | 0/2 |
| `www.alchemmist.xyz` | 0/2 |

A zero numerator means loss of all current direct endpoints for that host if HOME disappears, before any rescheduling. Nonzero rows may still depend on HOME for storage, authentication, upstreams or control-plane recovery. Two of three etcd voters are at HOME: do not infer continued scheduling after that loss. Physical failure and recovery remain untested.
