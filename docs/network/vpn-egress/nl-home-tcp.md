# NL-initiated TCP to HOME: 2026-12-10 incident

The failure is directional. Do not infer a country-wide outage from the NL VPS, or TCP reachability from public ICMP probes.

| Observation | Result |
| --- | --- |
| NL host eth0 → HOME public IPv4 | ICMP 5/5, about 47 ms; TCP 80, 443 and recovery SSH 2222 timed out. |
| Moscow → same HOME destinations | Wishlist HTTPS succeeded; recovery SSH returned a banner. |
| Simultaneous TCP 2222 control, different fixed source ports | HOME saw the NL attempt in SYN-RECV with retransmissions and the Moscow control in ESTAB. Rotek presented its LAN address as the source, preserving the chosen ports in this trial. Filtering HOME socket state by the public client IP would miss both. |
| Separate capture, 14:07:04–14:07:08 UTC | On NL eth0, `109.120.141.60:49269 → 109.173.40.247:2222`: three outbound SYNs, no reverse packet captured, zero packets dropped by kernel. No simultaneous WAN2 capture. |
| Existing HOME direct public-IP exporter → NL TCP 443 | Success (68 ms). A new connection in the opposite direction does not test the original NAT state or port tuple. |

Subsequent paired captures on HOME0 `eno1` established the LAN-side response:

- SSH/2222: NL source port 49281 produced three SYNs and five outbound SYN-ACKs on the HOME LAN NIC, with no completing ACK. Moscow port 49282 completed the handshake on the same capture.
- Wishlist/443, 14:28:26–14:28:35 UTC: NL port 49301 produced three SYNs and six SYN-ACKs from the ingress VIP to the router, no completing ACK; Moscow port 49302 completed TLS and received HTTP 200. This failure occurs before TLS and is not an application 502.
- Four additional source ports all timed out from NL; the same four from Moscow returned HTTP after verified TLS. These are samples, not proof about every flow or route.

Neither host capture is a WAN capture. For the HTTPS sample the expected reverse WAN tuple is `109.173.40.247:443 → 109.120.141.60:49301`. The NL eth0 capture above belongs to a different SSH trial; do not present these as simultaneous observations of one packet.

The router reported enabled WAN2 forwards for 80/443 to the ingress VIP and 2222 to HOME0:22. Its displayed default route was via WAN2. This is configuration evidence, not proof of WAN transmission. No firewall, router or cluster repair was applied. The Happ DirectSites change is a client workaround, not a repair of this TCP path.

## Paired HTTPS result: partial, not a blanket TCP outage

Later NL tests against HOME:443 produced both outcomes in the same seconds. In three paired series on December 10 (including rounds starting 17:05:08 and 17:05:14 UTC), verified Wishlist HTTPS from NL source port 49513 returned 200 each time. Ports 49511, 49515 and 49517 failed to connect each time. These samples supersede any interpretation that all NL-initiated TCP was blocked. They do not prove a port rule, ECMP, a specific carrier, or a permanent working port.

Fixed-tuple TTL probes after TIME-WAIT cleared received ICMP replies from the same addresses at TTLs 2–4. At TTLs 9, 10 and 12 only the 49513 trial received TTL-exceeded from the HOME public address; with ordinary TTL only 49513 connected in the sample. ICMP silence does not locate a drop. In a separate concurrent pair Traefik on HOME1 showed ESTABLISHED for 49513; other half-open sockets could not be attributed to 49511 after NAT. Exclude local bind errors (EADDRINUSE) from all network outcomes.

For the next wire sample compare these two flows **in the same window**, before and after WAN2 NAT if available. Use a confirmed-free source socket on NL; record both SYN and SYN-ACK directions, MACs on the HOME LAN if available, and whether the client acknowledged. Do not equate older captures (ports 49269 or 49301) with the failing 49511 flow. Do not reset NAT, disable protection, or change cluster routing to obtain evidence.

## SSH control and provider correlation window (UTC)

In one 16-port series to HOME:2222, HOME0 saw all source ports 49622–49637 in SYN-RECV from its LAN gateway. Only 49622 established and returned an SSH banner. For the other 15 attempts, loss of the initial SYN before the server is excluded **in that series**. Socket state is not evidence that the router transmitted a translated SYN-ACK. Cross-checking destination ports also matters: 49513 completed HTTPS but timed out on SSH; 49622 completed SSH but timed out on HTTPS after its local socket became free.

For upstream correlation use **2026-12-10 18:40:44.338–18:40:48.343 UTC**, NL `109.120.141.60` to HOME `109.173.40.247:2222`. Both connections started within one millisecond. NL received a banner on 49622; HOME0 sampled ESTAB at 18:40:44.534. NL timed out during connect on 49623. This later HOME socket poll did **not** record 49623; do not transplant its earlier SYN-RECV into this window. Neither WAN2 nor NL guest packet capture was running in this paired trial.

Compare inbound SYN and outbound translated SYN-ACK at the subscriber edge for each source port; at the VPS edge compare outbound SYN and inbound SYN-ACK. Establish capture direction, coverage, and the working control before interpreting a missing packet. If historical telemetry is unavailable, coordinate a fresh paired window rather than inferring a drop. Provider requests were drafted, not sent.

## Server-side workaround qualification (not deployed)

On NL, a loopback-only copy matching the deployed Xray 26.10.21 binary reached the NL HTTPS ingress without using the failing public HOME path. Exact TCP/443 rules for Wishlist, Monori and Authentik selected a dedicated `freedom` outbound redirected only to `127.0.0.1:443`, with a final allow for that socket and a block otherwise. Verified TLS requests returned 200, including the Authentik redirect chain. For an IP destination with TLS SNI, route-only TLS sniffing was necessary in the VLESS trial. No blanket HOME-IP or private-network allow was tested or authorized by this result.

An isolated Trojan/WebSocket trial also tested dynamic user admission and withdrawal: adding one synthetic account raised the trial inbound count from one to two. Appending a uniquely tagged rule limited to that account, inbound, three names and TCP/443 retained the preceding private block. The test account succeeded for the three names; the other account did not gain the route. Removing the test user denied a new connection **before** removing its route; the inbound count and rule/outbound listings returned to baseline. This is not immediate eviction of existing streams or automatic cleanup on controller failure. Production `adrules` without `-append` would replace existing rules. Never restore an entire snapshot over concurrent panel edits.

Separately, the public Moscow TLS/WebSocket entry returned a verified 101 upgrade. It was not the authenticated transport of the isolated trial. That isolated trial did not install a production runtime account, outbound or routing rule. See the later bounded live trial below. This workaround is not WAN2 repair and is independent of Happ DirectSites.

### Live canary preconditions and abort conditions

The production runtime reported `HandlerService` and `RoutingService` on NL loopback. Its routing listing contained the API route and private-address block; its outbound listing also contained a metrics handler not present in the two static outbound definitions. Do not treat the panel template as a complete snapshot of live handlers, or restore it over concurrent changes. The existing Trojan/WS inbound already uses TLS sniffing with `routeOnly`; VLESS does not necessarily pass a hostname. Scope any canary to the test account, exact inbound, TCP/443 and the three exact authorities. Preserve all default routes for other users. Do not substitute a human subscription.

In isolated NL trials a separate cleanup process armed before admission restored the initial user count and route/handler listings after controller SIGKILL at each acknowledged mutation. An 8-second BOOTTIME deadline also revoked new access after controller SIGSTOP and after a simulated channel EOF with the controller still alive. This does not cover an in-flight unacknowledged add, loss of the cleanup process, an established stream, or logout of the last real SSH session. NL reported an active user timer target **but `Linger=no`**: a transient user timer alone is not evidence that cleanup survives logout. Do not enable linger or install a persistent privileged service merely for this test.

Before issuing a production canary credential, establish a cleanup owner independent of the operator login, bind cleanup to the observed runtime incarnation and unique trial identifiers, and verify that expiry cannot race a late add. Start with a negative control and keep an independent non-canary connection as control. Acceptance requires verified HTTPS via the **public Moscow entry** plus correlation to the owned NL outbound, and unchanged unrelated routing after targeted withdrawal. No public client endpoint, extra recovery account or lasting runtime change is justified by a loopback-only success.

### Moscow relay: destination restriction is not an HTTP authority restriction

The bounded Moscow relay fixture accepts the NL WG peer and dials only the public HOME HTTPS socket. It does not terminate TLS. Positive verified HTTPS and a denied ordinary request for an unrelated domain qualify destination routing only. In an isolated Trojan runtime with default direct egress, install the exact test-user route **and** a subsequent test-user catch-all deny before attaching that user. The control user retained ordinary HTTPS; removing the positive route blocked both fresh test-user requests before the user was removed. These controls do not establish which virtual host a client can request inside the allowed TLS stream.

Tested from Moscow directly against the same fixed public HOME:443 target as the relay, using only two public application roots. A connection verified for Wishlist with HTTP authority Monori returned 200 and a body matching the contemporaneous Monori control, on both HTTP/1.1 and HTTP/2. This was not an authenticated user session or evidence of an SSO bypass. Do not describe the relay as authorizing only Wishlist at HTTP level. If a single-application authorization boundary is required, enforce it at TLS termination and require a negative mismatched-authority test before issuing the production credential. Do not attach this boundary to a shared public ingress without evaluating the impact on existing routes.

### Bounded public Trojan canary (withdrawn, not a rollout)

A system-owned marker timer on NL produced the expected journal receipt after disconnect/reconnect. Two separate runtime canary windows used unique temporary identifiers, a per-account deny behind the Wishlist rule and targeted service stop cleanup. The direct NL-origin connection to Moscow public TCP/443 did not complete in the first window. In the successful window the disposable client used an SSH forward through the operator to reach Moscow public TCP/443, preserving the verified VPN TLS name. The **real public Trojan entry and working NL Xray** processed the session. A dedicated outbound traversed WG to a temporary Moscow relay forwarding only to HOME public TCP/443. Wishlist returned verified HTTP 200; an unrelated HTTPS destination failed for this account. One NL acceptance record matched its unique outbound and exact Wishlist destination. Both windows restored runtime listings and user count, and the Moscow listener was stopped. This is not a phone test, permanent panel setting, direct NL→HOME repair or proof for UDP.

A separate Moscow trial used the installed socat 1.8.0.3 with a WG-address bind, exact NL peer range, fixed public HOME TCP/443 destination and bounded child count. A Moscow-source connection was rejected by the source range. A user service (`Linger=no`) stopped about ten seconds after loss of the test login; a held HTTPS stream then failed. With a login held, two GETs on the same verified TLS socket 16 seconds apart both returned 200. Do not deploy the login-dependent user service or the short-lived Python fixture as a permanent relay. Production supervision must survive logout, retain the peer/destination restrictions and support tested withdrawal and health monitoring before ordinary users are routed through it.

### System relay and three-authority live canary

On Moscow the Git-staged system unit `socrat-vpn-home-web-relay.service` was started after verifying its digest, ownership, empty drop-in list and unused socket. It remained active after disconnecting SSH; the NL WG peer obtained verified 200s from Wishlist, Monori and the Authentik redirect chain, and a Moscow-source connection was refused before TLS. The unit is active but not enabled for boot. This replaces the short-lived relay in the following trial only; it is not itself a client routing change.

A fresh, runtime-only Trojan account exercised the **working public Moscow entry and NL Xray** with the same operator-assisted TCP approach as the earlier trial. Exact-name HTTPS returned 200 with certificate verification for all three authorities. A separate local-resolution SOCKS request sent the HOME IPv4 destination with Wishlist TLS SNI and also obtained verified 200. This is the Trojan route-only sniffing case, not proof for every VLESS or WireGuard profile. The unrelated-domain negative control failed; one acceptance record matched the canary identity, NL outbound and Wishlist domain. Targeted cleanup removed the temporary account, rules and outbound and verified the runtime baseline. No standing entitlement, ordinary-user rollout, panel persistence, phone activation or HOME WAN repair is claimed.

The Moscow system unit was subsequently enabled for boot after rechecking the unit digest, no drop-ins, and the enabled WireGuard dependency. Its serving PID did not change; NL still obtained verified Wishlist 200. No reboot was performed.

A separate runtime-only VLESS/XHTTP/REALITY canary then traversed the public Moscow 32053 entry using the operator-assisted TCP approach. With production sniffing left disabled, local-resolution SOCKS requests explicitly sent HOME IPv4, retaining each original HTTPS authority for TLS. An exact HOME `/32`, TCP/443 rule limited to the fresh VLESS test account selected the dedicated relay. Wishlist, Monori and the Authentik redirect chain returned verified 200s; an unrelated-domain control failed. Three NL access records matched the unique account, outbound and IP destination. Targeted cleanup restored the preceding live rule/outbound listings and inbound user count. This qualifies the IP-destination case on **one** real VLESS inbound, not all profiles, phone activation or a persistent routing change.

### Native panel save and rollback rehearsal (fixture only)

Used a disposable amd64 container of the exact deployed 3x-ui image digest with no external network, no production DB or credentials. Against its localhost native API, seeded a fixture template with the reviewed routing baseline and two default outbounds. `POST /panel/api/xray/update` takes **form** fields `xraySetting` and `outboundTestUrl`; retain the existing test URL rather than letting an omitted field silently reset it. After applying the planned delta, and again after restoring the fixture preimage, the stored template and generated routing/outbounds matched expectations and the Xray PID/start time was unchanged. This demonstrates a hot-apply path on this build, not a guarantee of no restart or proof of packet delivery in production.

The 3.11.0 controller saves the template, then saves the test URL, then asks the running core to reconcile. These steps are not one transaction. Reconciliation may fall back to restarting Xray; an error or missing acknowledgement is not proof of no write. Before any real save, protect the private preimage, check both panel/runtime baseline and the relay, inspect after one request, and roll back only the exact owned postimage. Do not copy fixture credentials or the complete live template into Git.
