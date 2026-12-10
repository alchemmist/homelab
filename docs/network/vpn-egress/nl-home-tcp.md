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

For the next coordinated sample, record UTC time and a new fixed NL source port. Compare HOME WAN2 egress and provider edge/hypervisor ingress for the **reverse** translated tuple (`109.173.40.247:2222 → 109.120.141.60:<port>`). A capture on the HOME LAN NIC alone cannot prove WAN egress. Ask which observation point was used and whether absence means a negative capture or unavailable historical telemetry. Do not reset NAT, disable protection, or change cluster routing to obtain evidence.
