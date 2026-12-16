# Trace a Socrat request from the client that failed

Start with the client, not the hostname. Record the time and timezone, source (phone, pod, host or VPN exit), selected profile, original authority, resolved destination, port and first failing step. Do not collect subscription links, cookies or peer keys. Two clients opening the same URL can use different resolvers, first hops, identities and return paths.

## When a browser works directly but fails on VPN

| Traffic | Path in the December HOME HTTPS configuration |
| --- | --- |
| Ordinary VPN destination | Client → Moscow `vpn-transit` → NL Xray → destination. Xray `direct` means **from NL**, not from the client. |
| Selected HOME TCP/443 | Same client ingress and NL termination → separate Moscow relay on `10.250.0.40:19449` → public HOME:443 → ingress. No second VPN termination. |
| Happ `DirectSites` match | Bypasses the VPN for that destination at the client. Refreshing a subscription and activating its routing profile are distinct. |

The relay accepts the NL mesh source and has a fixed destination; it is not a general proxy. It selects a **transport**, not an authorized virtual host: HOME ingress is shared. Test with the original TLS SNI and HTTP authority and keep certificate validation enabled. A request to a node or mesh IP with a substituted Host header alone is not equivalent. A 302 to Authentik proves neither the callback nor application authorization.

1. Check the [subscription state](vpn-egress/happ.md) and [authority table](vpn-egress/happ-cluster-audit.md). Distinguish exact domain selection from the explicit HOME IP rule. Do not map the shared external Schoolbot IP to HOME, publish the private ingress canary, or send the VPN and NetBird endpoints to the web relay.
2. Compare the same authority directly from NL and via the fixed relay. Compare with Moscow at the same time. If only some connections stall, record source port as well as destination and direction; one HTTP 200 or successful ping does not clear a TCP path. A SYN-ACK observed on HOME LAN does not prove it left WAN2 after NAT. Localization needs matched captures of a working and a failing tuple across the missing boundary. See [NL → HOME evidence](vpn-egress/nl-home-tcp.md) before changing any firewall or port forward.
3. For public VLESS/Trojan acceptance, distinguish a live routing decision from an authenticated transport, and correlate the latter with a relay record. For WG/AWG the rule sees the **decrypted** connection. AWG enters Xray via the panel's loopback SOCKS bridge; a successful bridge request is not an encrypted client test. Verify from the tunnel interface, not with the host resolver and default route. Never reuse a subscriber key for a probe.
4. Check an unrelated destination still uses ordinary egress. Synthetic per-user deny controls must be removed after the test; they are not production isolation. Do not replace the live rule list when intending to append. For a persistent panel change, compare stored template, generated config, ordered rules and handlers by unique tag; preserve the outbound test URL. If save acknowledgement is uncertain, read back before retrying. Do not restore an entire snapshot over concurrent changes.

## When a pod, node agent or automation fails

| Symptom | First useful distinction | Evidence that closes the check |
| --- | --- | --- |
| Pod calls a public name for an internal service | Transport address versus public identity. Changing an OIDC issuer to a `.svc` name can break token validation even when routing works. Host resolvers need not see pod DNS. | From the actual consumer: DNS, expected TLS/SAN and authority, then a normal call accepted by the target. Start with the [service dependency register](../platform/service-dns-register.md). |
| n8n can resolve SPI but the integration seems idle | A successful manual GET does not show that the published workflow revision uses that address. | Match the published revision and a naturally scheduled execution. Do not replay a production workflow. [SPI Service DNS](../n8n/spi/native-service-vip.md) |
| Exporter reaches its collector but telemetry is missing | A listener, TLS handshake and collector readiness test different things from ingestion. | Correlate a natural signal with downstream storage/query. An alert webhook receipt is not a human acknowledgement. [Observability](../observability/README.md) |
| Private Kubernetes API health appears green | Backend `:6443` readiness, frontend `:16443` availability, private DNS publication and client convergence are independent gates. | Validate each from its intended location. Expiry of DNS does not evict healthy TLS connections. An isolated survivor test is not a production failover. [Private API plan and gates](../plans/private-kubernetes-api-ha.md) |

Report the strongest result actually observed (route selected, TLS/HTTP, application transaction, or user confirmation) and name the missing layer. A workaround that restores service is worth recording even when it does not localize the fault. Keep break-glass paths and unrelated traffic intact; see [operational boundaries](../platform/operational-boundaries.md).

## Distinguish partial mesh loss from successful reachability

The existing timer runs one `ping -n -I wg-socrat -q -c 3 -W 2` per directed
inventory pair each minute. `socrat_wg_mesh_reachable` reflects exit status:
one reply can yield 1. Zero can also mean a local command error. After an
approved update of the [probe script](../../ansible/scripts/wg-mesh-probe.py),
the same invocation supplies optional gauges for the latest batch:

- `socrat_wg_mesh_replies`: received packets out of three, not a counter.
- `socrat_wg_mesh_rtt_mean_seconds` and `socrat_wg_mesh_rtt_max_seconds`:
  round trips for replies only. A timeout does not contribute a zero RTT.

Unrecognized iputils summaries and execution errors can leave details absent.
Require fresh source checks and inspect missing pairs separately. For example,
show batches with partial replies on the API triangle:

```promql
(socrat_wg_mesh_replies{source=~"socrat-[015]",target=~"socrat-[015]"} > 0)
and (socrat_wg_mesh_replies < 3)
and on(source) (socrat_wg_mesh_checked_seconds > time() - 180)
```

Compare 0→5 and 1→5 with 0→1 and reverse observations at the same time.
The configured 1–5 relay depends on 0. Look for simultaneous increases in
round trips, Gatus connection and transfer times, and API 5 storage GET time.
A round trip includes the return path, not just the named direction. Compare
with source load and interface traffic. Never add forwarded Pod and host
bytes together. `noqueue` on a wireless interface does not exclude queues in
the driver, access point or upstream path. Multiple scrapes of one textfile
are not independent batches. These sparse ICMP samples cannot establish TCP
throughput, DNS success or the location of congestion.

Merge does not install host files. The full mesh playbook also manages a
relay and starts probes. Do not run it for telemetry alone. During an
approved host change, limit Ansible to the script copy on an eligible source,
leave units and routes alone, and wait for the existing timer. Check fresh
source time, unchanged reachability labels, reply counts, nonnegative mean
no greater than maximum where available, and textfile scrape errors before
expanding. Roll back by restoring the previous reviewed script through the
same scoped copy and waiting for the next scheduled publication.

## Service VPN bootstrap stalls before application startup (#1040)

When `prepare-service-vpn` fails, check init termination times, ready Service
endpoints and the actual source node. A healthy existing client may already
have a prepared runtime config. Do not restart it to test bootstrap. A Ready
node, successful mesh ping or TCP connection does not verify HTTPS.

For an approved source with Python 3, run one copy of the reviewed
[bootstrap diagnostic](../../scripts/service_vpn_bootstrap.py) from the
repository root. Prefer the same image digest and network policy on affected
and control nodes. Verify placement and Pod identity before and after.

```bash
kubectl --context Socrat --request-timeout=30s -n "$NS" exec -i "$POD" -c "$CONTAINER" -- \
  python -I -B -S - < scripts/service_vpn_bootstrap.py
```

This opens at most one TCP connection to the pinned public IPv4 address on
443 after checking the A answers. It uses the original hostname for SNI and
certificate verification, sends no HTTP request and never reads a subscription.
Record UTC, placement and the bounded phase timings only. TCP and TLS each
have an eight-second socket timeout; DNS uses the system resolver timeout.
A missing result or exec failure is unknown, not a negative TLS observation.

`verified_tls` (exit 0) does not test HTTP, panel health, credentials, the VPN
tunnel or IPv6. Other reported outcomes exit 1. For `unexpected_ipv4`, check
address ownership and DNS before proceeding. Distinguish trust store problems
from certificate rejection. A `tls_timeout` after TCP success warrants matching
source and ingress transport evidence, not disabling verification or changing
MTU on speculation. Check actual init completion and ready endpoints separately.
