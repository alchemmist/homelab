# Shared Happ cluster entries: removal gate

**Outcome:** the 45 temporary shared exceptions were subsequently withdrawn; the original 50 were retained. One client reported success. The table and staged gates below are historical evidence, not instructions to republish exceptions. See [shared subscription state](happ.md).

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

### Production activation after PR 947

The three-name statement above describes the pre-expansion audit. The native panel now persists the 41 exact HOME authorities on the same two inbounds. Immediately before saving, the 41 DNS answers, old template/generated configuration, existing rule order, handlers, pod identity and API listener were checked; the private preimage was retained. The panel acknowledged the save, readback matched the candidate, the generated configuration matched, the core API socket remained unchanged and the exact-postimage withdrawal check passed. The existing HOME IP rule and default egress were unchanged.

Two fresh synthetic accounts exercised the public Moscow Trojan and VLESS 32053 entrances with operator-assisted TCP transport. Each connected to all 41 authorities by name with verified TLS and received an HTTP response; 41 matching relay records were observed per account. No temporary positive routing rule or outbound was added. A temporary per-account deny after the permanent rules rejected an unrelated domain. Both accounts and deny rules were removed and the production baseline verified after each run. These HEAD requests establish transport, not interactive login or endpoint-specific business health. The four other panel inbounds, external Schoolbot name, phone activation and shared Happ profile are outside this activation.

### Remaining profile activation

The two permanent HOME TCP/443 rules now also select VLESS 32083 (XHTTP), VLESS 32084 (gRPC), WireGuard 32085 and the generated loopback SOCKS input of embedded AmneziaWG 32086. The panel acknowledged the guarded save. The stored and generated configurations matched, the core API socket did not change and unrelated rules/handlers remained intact. The four added tags can be withdrawn from the exact postimage without modifying the domain list or relay. This concerns decrypted TCP, not arbitrary outer UDP or all public HTTPS traffic.

Fresh authenticated VLESS accounts through the public Moscow 32083 and 32084 entries each reached all 41 HOME authorities with verified TLS, using operator-assisted TCP to the public entry. Both had 41 matching relay access records, passed the scoped negative control and restored the post-deployment baseline. For each of the four new tags, live core TestRoute selected the relay for HOME TCP/443, blocked a private IP, and did not select either rule for HOME UDP/443, HOME TCP/80 or unrelated public TCP/443. These decisions are not encrypted WireGuard/AmneziaWG client payload tests. No peer keys were exported or rotated; shared subscription and external Schoolbot policy unchanged.
