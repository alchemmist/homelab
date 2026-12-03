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

## DNS transport comparison — 02:57–02:58 UTC

Same two public source addresses; identical 32-byte nonrecursive `alchemmist.xyz`
SOA questions, no EDNS, no retries, UDP/53 and TCP/53. Each success returned
an 83-byte authoritative answer. Times below are UTC; all target ports are 53.

| Start | Source IP:port | Target IP | Transport | Observation |
|---|---|---|---|---|
| 02:57:56.887 | 91.189.82.238:58302 | 109.120.141.60 | UDP | no UDP reply in 3 s |
| 02:57:57.094 | 109.120.141.60:53853 | 91.189.82.238 | UDP | no UDP reply in 3 s |
| 02:57:59.888 | 91.189.82.238:36983 | 109.120.141.60 | TCP | no TCP connect in 3 s |
| 02:58:00.096 | 109.120.141.60:43295 | 91.189.82.238 | TCP | AA SOA, 98 ms |
| 02:58:00.195 | 109.120.141.60:53150 | 109.173.40.247 | UDP | AA SOA, 47 ms |
| 02:58:00.243 | 109.120.141.60:35623 | 109.173.40.247 | TCP | AA SOA, 103 ms |
| 02:58:00.346 | 109.120.141.60:46471 | 91.189.82.238 | UDP | no UDP reply in 3 s |
| 02:58:02.890 | 91.189.82.238:51446 | 109.173.40.247 | UDP | AA SOA, 4 ms |
| 02:58:02.894 | 91.189.82.238:46639 | 109.173.40.247 | TCP | AA SOA, 7 ms |
| 02:58:02.902 | 91.189.82.238:58364 | 109.120.141.60 | UDP | no UDP reply in 3 s |
| 02:58:03.349 | 109.120.141.60:49911 | 91.189.82.238 | TCP | no TCP connect in 3 s |
| 02:58:05.904 | 91.189.82.238:41453 | 109.120.141.60 | TCP | no TCP connect in 3 s |

All four inter-provider UDP questions timed out. Three of four TCP connections
timed out before the DNS exchange; the other NL→Moscow TCP connection returned
a valid answer. All four HOME controls succeeded. This also occurs with very
small requests; it is not evidence that EDNS, DNS record selection or large
responses caused the loss. No simultaneous packet capture or MTU change.
Please correlate these tuples separately from TCP/443 and distinguish outbound
query loss from return-path loss. No provider has yet attributed the fault.
