# Shared Happ cluster entries: removal gate

Transport sample from the NL host, not from a phone. `direct` is a verified HTTPS HEAD to `/` via the ordinary resolver; `relay` uses the same TLS authority but connects to the fixed Moscow-to-HOME relay, only for names resolving to HOME. No credentials, webhook calls or POSTs. A 4xx still proves TLS/HTTP reachability, not application acceptance. A timeout is one observation, not proof of permanent blocking.

| Exact authority | NL direct | HOME relay |
| --- | --- | --- |
| `alchemmist.xyz` | timeout | 200 |
| `argocd.socrat.alchemmist.xyz` | timeout | 200 |
| `auth.socrat.alchemmist.xyz` | timeout | 302 |
| `bot.socrat.alchemmist.xyz` | timeout | 405 |
| `canary.apps.socrat.alchemmist.xyz` | timeout | 404 |
| `cats.alchemmist.xyz` | timeout | 200 |
| `chat.alchemmist.xyz` | timeout | 200 |
| `fq.alchemmist.xyz` | timeout | 405 |
| `grafana-mcp.socrat.alchemmist.xyz` | timeout | 404 |
| `grafana.socrat.alchemmist.xyz` | timeout | 302 |
| `harbor.socrat.alchemmist.xyz` | timeout | 200 |
| `img.alchemmist.xyz` | timeout | 301 |
| `inform.sch1357.ru` | timeout | not tested (not HOME) |
| `ingress-canary-moscow.alchemmist.xyz` | no DNS answer | not tested (not HOME) |
| `kosm.apps.socrat.alchemmist.xyz` | timeout | 404 |
| `kuma.socrat.alchemmist.xyz` | timeout | 302 |
| `litellm.socrat.alchemmist.xyz` | timeout | 200 |
| `llm.alchemmist.xyz` | timeout | 200 |
| `llm.socrat.alchemmist.xyz` | timeout | 200 |
| `lms.alchemmist.xyz` | 303 | 303 |
| `mariadb.socrat.alchemmist.xyz` | timeout | 302 |
| `monori.alchemmist.xyz` | timeout | 200 |
| `n8n.socrat.alchemmist.xyz` | timeout | 200 |
| `netbird-relay-vps.socrat.alchemmist.xyz` | 404 | not tested (not HOME) |
| `netbird.socrat.alchemmist.xyz` | timeout | 200 |
| `openhands.socrat.alchemmist.xyz` | timeout | 302 |
| `pg.socrat.alchemmist.xyz` | timeout | 302 |
| `pr-agent.socrat.alchemmist.xyz` | timeout | 405 |
| `rancher.socrat.alchemmist.xyz` | timeout | 200 |
| `redis.socrat.alchemmist.xyz` | timeout | 302 |
| `remark42.alchemmist.xyz` | timeout | 404 |
| `rustfs.socrat.alchemmist.xyz` | timeout | 302 |
| `search.socrat.alchemmist.xyz` | timeout | 200 |
| `socrat.alchemmist.xyz` | timeout | 200 |
| `spi-evidence.socrat.alchemmist.xyz` | timeout | 404 |
| `spi.socrat.alchemmist.xyz` | timeout | 400 |
| `status.alchemmist.xyz` | timeout | 200 |
| `sync.socrat.alchemmist.xyz` | timeout | 302 |
| `tavrik.antropophag.ru` | timeout | 200 |
| `umami.alchemmist.xyz` | timeout | 200 |
| `venice.socrat.alchemmist.xyz` | timeout | 405 |
| `vpn.alchemmist.xyz` | 404 | not tested (not HOME) |
| `wiki.socrat.alchemmist.xyz` | timeout | 200 |
| `wishlist.alchemmist.xyz` | timeout | 405 |
| `www.alchemmist.xyz` | timeout | 200 |

Only Wishlist, Monori and Authentik are named in the deployed domain rule; explicit HOME IP traffic is a separate rule on the same two VPN inbounds. Do not equate this relay column with end-to-end VPN acceptance. `inform.sch1357.ru` uses an external DNS target: `/api/health` returned 200 from Moscow but no HTTP response from NL. The Moscow ingress canary is intentionally private; do not publish DNS to make a client test pass. VPN and NetBird relay names are infrastructure endpoints rather than ordinary browser homes. Preserve shared DirectSites until each intended client profile and application path has an acceptance check; do not redirect this list wholesale to HOME.
