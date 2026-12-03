# Provider escalation draft: bidirectional public TCP/443 loss

Not sent. Request correlation at **both** provider edges; these samples do not
assign fault. No customer profiles, payload captures or private routing data
are required. All times are UTC on 3 December 2026. Destinations use TCP/443.

| Start | Source IP:port | Destination IP | Client observation |
|---|---|---|---|
| 02:56:09.590 | 91.189.82.238:33289 | 109.120.141.60 | No connect in 4 s |
| 02:56:13.592 | 91.189.82.238:39039 | 109.173.40.247 | Verified TLS, HEAD 200, 104 ms |
| 02:56:13.697 | 91.189.82.238:36115 | 109.120.141.60 | No connect in 4 s |
| 02:56:09.974 | 109.120.141.60:41397 | 91.189.82.238 | No connect in 4 s |
| 02:56:13.976 | 109.120.141.60:39439 | 109.173.40.247 | Verified TLS, HEAD 200, 284 ms |
| 02:56:14.260 | 109.120.141.60:53959 | 91.189.82.238 | No connect in 4 s |

Each host bound its own public IPv4 and initiated two independent connections
to the remote public IPv4 with a HOME control between them. The four failures
preceded TLS. At timeout the local Linux TCP_INFO retransmits field was 3 on
Moscow and 2 on NL, not a count of packets received at the peer. An earlier
paired capture on 2 December around 23:03 UTC showed three SYNs leaving Moscow
eth0 for 91.189.82.238:41783 → 109.120.141.60:443 and none at NL eth0.
The newer samples do not contain a simultaneous capture. Neither series proves
that all clients lose packets or that the blog's separate mid-body timeout has
the same cause.

**Support request:** For these tuples and timestamps, check both directions
of forwarding and any filtering or mitigation events. Which edge saw the
outbound SYN, inbound SYN and return SYN-ACK? Please identify the last observed
hop/direction or suggest a coordinated capture window. Do not disable shared
firewalls or change production DNS to run this check. After a reported repair,
repeat both directions with fresh connections and unchanged controls; record
TLS and HTTP separately from TCP. A single green probe is not outage acceptance.
