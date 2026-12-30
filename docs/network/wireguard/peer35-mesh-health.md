# Worker 3 to node 5: transport and acceptance

Both endpoints are behind NAT. Do not pin an observed WAN source port as an ingress endpoint. Node 3 had no learned endpoint for node 5; node 5 was repeatedly pinned to a historical mapping for node 3. Before repair only these two directed paths failed. The individual NAT device responsible was not established.

The private UDP relay on node 0 forwards unchanged WireGuard ciphertext between fixed peers. Node 5 sends to `10.250.0.1:51837`; node 3 sends to `10.250.0.1:51838`. Both reach node 0 through their independent WireGuard peers. No public port, private key, route, or AllowedIPs expansion is needed. This transport depends on node 0; it is not independent failover.

Install the relay and per-node measurement with `ansible/playbooks/wg-mesh-health.yml`. Install the relay before applying the endpoint inventory to nodes 3 and 5. If reverting, establish and verify an alternate path before disabling the relay. Local pre-change WG configuration is root-only; do not print it. The existing endpoint pin timers enforce the new persistent settings without restarting WG.

Every minute, each host pings every other inventory mesh IP through `wg-socrat`. The node exporter textfile collector publishes `socrat_wg_mesh_reachable{source,target}` and `socrat_wg_mesh_checked_seconds{source}`. Zero means all three attempts failed. `SocratWireGuardPeerUnreachable` detects a persistent directed failure; `SocratWireGuardMeshProbesIncomplete` detects missing or stale coverage. Adjust the expected topology in the Prometheus rule when admitting or retiring nodes. The probe does not test every application protocol or guarantee WAN availability.

For incident acceptance also test larger DF pings both ways and establish PostgreSQL TLS from a Schoolbot-labelled diagnostic Pod on node 3 through the RW Service. Keep diagnostic Pods outside the application Service selector and delete them afterwards.

## Required observation matrix (#966)

All six nodes `socrat-0` through `socrat-5` are required observers and targets.
For each row, require the five other nodes as columns. The only intentional
non-edges are the six diagonal cells. A relayed direction still counts as a
required observation, not as evidence of direct transport. Client devices and
retired identities cannot replace a missing node. Update the two endpoint
selectors, diagonal exclusion, source clock selector, counts and fixtures
together when the inventory changes.

Coverage counts distinct directed pairs, including observed zeroes, and
separately requires a check timestamp newer than 180 seconds for each source.
This assumes synchronized clocks and does not prove all rows came from the
same sweep. `SocratWireGuardPeerUnreachable` evaluates the actual zeroes.
Compare the independent Kubernetes Node Lease, API readiness and voter progress
before maintenance: a host can still publish mesh checks after its kubelet
stops renewing its Lease. Neither a fresh matrix nor a stale Lease establishes
whether a workload has stopped or is safe to replace.
