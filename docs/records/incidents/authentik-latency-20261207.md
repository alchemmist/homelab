# Authentik availability, December 7

Deployment availability fluctuated from 1/3 to 3/3. In three rounds from each web pod, eight sequential read-only SELECT 1 operations on one verified application connection took 3 ms on `socrat-5` (the node hosting the database primary), 167–675 ms on `socrat-0` and 192–516 ms on `socrat-1`. Anonymous local executor GETs succeeded in 205–368 ms on `socrat-5`, timed out once in three rounds on `socrat-0` and exceeded six seconds in all three rounds on `socrat-1`. The primary showed no ungranted locks at the sampled instant. These samples do not establish link-level cause or successful interactive login.

Both replicas were streaming in quorum with zero replay byte gap at the sampled instant. Continuous archiving was healthy, but no pg-critical CNPG Backup object, last successful backup or first recoverability point was observed. This is not proof that external backups do not exist. Do not switch primary on these observations alone. Verify an independent restore and apply the maintenance and rollback gates in the [November incident](authentik-latency-20261122.md).

### December 8: concurrent first-hop controls under production load

Forty 1-second rounds, independent concurrent small ICMP probes from each guest, no saturation test. RTT milliseconds (median / nearest-rank p95):

| Source | Destination | Median / p95 |
|---|---|---:|
| 0 | LAN gateway 192.168.0.1 | 0.4 / 1 |
| 0 | WG address of 5 | 87 / 174 |
| 5 | ens18 default gateway 172.18.84.1 | 79 / 180 |
| 5 | next routed hop 10.143.66.85 | 90 / 185 |
| 5 | underlay destination 109.173.40.247 | 93 / 185 |
| 5 | WG address of 0 | 94 / 186 |

Loopback p95 was below 1 ms on both guests, all ping samples returned and neither guest-facing NIC accumulated RX/TX drops during this window. On 5 the paired gateway/WG RTT correlation was 0.993 and the median paired difference was 7.3 ms. RTT did not track the same-second guest byte rate well. This bounds the investigation to a delay already visible on the guest-to-first-gateway round trip; it does not identify a direction, physical link, ICMP prioritization or queue owner. Before modifying WG, SQL or a router, compare VM105-to-host-bridge, host-to-gateway and an independent LAN client-to-gateway concurrently; collect bridge/uplink queue, shaping and NIC deltas. Guest privileges are not hypervisor privileges.
