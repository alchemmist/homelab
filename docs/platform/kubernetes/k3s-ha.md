# Socrat control plane and home ingress HA

See the [controller lease rehearsal](controller-lease-rehearsal.md) for
API process exits during datastore delays and the failover trade-off.

[Check API to etcd request tails](etcd-request-tails.md) to distinguish slow LISTs from Lease operations.

## Current production topology (2026-12-07)

| Node | Kubernetes role | Embedded etcd |
| --- | --- | --- |
| `socrat-0` | Control plane | Voter |
| `socrat-1` | Control plane | None |
| `socrat-2` | Etcd-only server with workload agent | Voter |
| `socrat-3` | Worker | None |
| `socrat-4` | Etcd-only server with workload agent; cordoned | Voter |
| `socrat-5` | Control plane | None |

API servers run on **0/1/5**; embedded etcd needs two communicating voters
out of **0/2/4**. A surviving API must be able to reach quorum, and clients
must be able to reach that API. If 2 and 4 are isolated together they can
keep quorum but neither provides a local API. If 4 fails, 0 and 2 must
communicate; peer interruptions on that link have been observed. This is
not a guarantee of application, VPN or site-level failover. Client endpoint
resilience is tracked in [issue #900](https://github.com/alchemmist/homelab/issues/900).

See the [failure matrix](control-plane-failure-matrix.md) before maintenance:
losing the entire host 4 can also remove the configured 0–2 transport relay.
A process restart with the relay intact is not a host-loss test.

On December 7, after verifying an off-node snapshot and transferring leadership
to 0, only `k3s.service` on 4 was restarted with `disable-apiserver`,
`disable-controller-manager` and `disable-scheduler`. The voter kept its member
ID; no member or data directory was removed. All 16 API write canaries during
the change passed. The agent and VPN remained in place, the stale control-plane
label was removed, and the cordon was retained. At 67 minutes the K3s RSS was
632 MiB (previously 2.49 GiB), with 2260 MiB available. The WG/AWG and external
path checks passed; no physical node-loss or automatic VPN cutover was tested.
Leadership can move back to 4: etcd leadership does not require an API server.

### Verifying voter coverage

[Monitoring change #894](https://github.com/alchemmist/homelab/pull/894)
tracks voters, not API nodes. `monitoring-etcd-metrics` in
`cattle-monitoring-system` should expose `10.250.0.1`, `.2` and `.40` on TCP
9238. Verify the actual addresses after Argo recreation: this Endpoints object
has previously disappeared while the Application reported Healthy. The
`socrat-[024]` safety rule counts distinct voters reporting
`etcd_server_has_leader == 1` with samples less than 90 seconds old.
`SocratEtcdVoterHealthUnavailable` and `SocratEtcdQuorumHealthUnproven`
indicate missing evidence, not proof that members have left the cluster.

```sh
kubectl --context Socrat get nodes
kubectl --context Socrat -n cattle-monitoring-system get endpoints monitoring-etcd-metrics -o wide
kubectl --context Socrat -n default get endpointslice -l kubernetes.io/service-name=kubernetes -o wide
```

Compare telemetry with direct member observations, applied-index progress and
an authenticated API write/read check. A successful scrape or a `Ready` node
alone is not a quorum test. For the preceding voter transfer see the
[December 6 record](#production-voter-transfer-2026-12-06); earlier topologies
below are historical, not instructions for restoring current membership.

## Clustered voter starts

`SocratEtcdVoterStartsClustered` is a maintenance stop signal, not a quorum
verdict. It counts distinct current voter targets reporting process starts in
one rolling five-minute window. Samples must be less than 90 seconds old.
The window is a review threshold, not a measured safe restart interval. Normal
planned starts can also match. Loss of telemetry, clock skew and a stopped
Prometheus can hide a match. Expiry is **not** evidence of recovery.

1. Pause disruptive work across operators and automation. Identify the owner of
   any active maintenance. Do not stop a surviving process, reset membership or
   change restart policies in response to this warning.
2. Compare `process_start_time_seconds{job="kube-etcd"}` by node against
   `node_boot_time_seconds` and the API process starts. A K3s process can expose
   multiple endpoints. Do not count those as separate failures. Check authorized
   host journals for the **first** service exit, exit code, lease renewal errors
   and systemd restart sequence. A restart counter alone does not date an exit.
3. Align leader samples, scrape gaps, WAL latency and API 5xx by instance in UTC.
   Inspect the non-restarted API separately; counter extrapolation across a
   restart does not give exact request counts. K3s lease loss is distinct from
   an etcd Raft election and can be a consequence rather than a trigger.
4. Before another planned change require fresh evidence for all voters, a stable
   leader and progressing applied indexes, API readiness and an authorized
   client read. Check for any other maintenance execution. If evidence is
   missing keep the hold and use the [recovery guide](../../cluster-recovery-20261109.md).
   Do not treat a green TCP probe as datastore progress.

See the [December incident timeline](https://github.com/alchemmist/homelab/issues/964#issuecomment-7673501804).

## Historical topology after retiring the socrat-3 voter (2026-11-01)

Socrat-3 is now an ordinary worker. The HDD/Wi-Fi host no longer runs embedded
etcd, the API server, scheduler or controller manager. Existing workload storage
and containers were preserved; desktop and OTel were not reconfigured.

| Node | Kubernetes services | etcd role |
| --- | --- | --- |
| `socrat-0` | API server, scheduler, controller manager, agent | Voter |
| `socrat-1` | API server, scheduler, controller manager, agent | Voter |
| `socrat-2` | etcd-only server with workload agent | Voter |
| `socrat-3` | Worker agent only | None |

At that time quorum was two of socrat-0/1/2, so whole-home failure would remove both home votes.
Socrat-3 no longer provides an API endpoint at `10.250.0.5:6443`.

Migration order: snapshot on socrat-0; promote socrat-1 and verify its healthy,
synchronized vote; stop only the socrat-3 server while 0/1/2 sustain the temporary
four-member quorum; commit removal of socrat-3; start its agent with the same node
identity, data paths and worker settings. No uninstall, cluster reset or database
deletion was used. Final membership and health were verified before snapshotting.

Private configuration/unit backups are under `/var/lib/homelab-k3s-worker-20261101`
on modified hosts. Socrat-3's former database is retained as
`/var/lib/rancher/k3s/server/db/etcd-retired-worker-20261101`; it must not be reused
as an active member or restored automatically. Its disabled server service has
a worker-mode condition guard; `k3s-agent.service` is the enabled boot service.
The worker-topology markers block the superseded rebalance playbook.

Use `ansible/playbooks/k3s-worker-topology-verify.yml` for read-only role/quorum
checks (it refreshes verification scripts only). See `docs/records/handoffs/socrat3-worker.md`
for the before/after evidence and migration details.

## Historical external-voter topology (superseded on 2026-11-01)

All four nodes run `v1.36.5+k3s1`. On 2026-10-18, socrat-3 was promoted without deleting its agent runtime, and socrat-1 retained its API/controller/scheduler services while relinquishing its etcd vote.

| Node | Kubernetes services | etcd role |
| --- | --- | --- |
| `socrat-0` | API server, scheduler, controller manager, agent | Voter |
| `socrat-1` | API server, scheduler, controller manager, agent | None; dedicated control plane |
| `socrat-2` | etcd-only server with workload agent | Voter |
| `socrat-3` | API server, scheduler, controller manager, agent | Voter |

Quorum is two of three voters: socrat-0, socrat-2 and socrat-3. The two external nodes can maintain quorum after both home nodes fail, provided their direct WireGuard path and disks are healthy. Socrat-3 supplies an external API at `https://10.250.0.5:6443`. CoreDNS has one replica on socrat-0 and one on socrat-2. Rancher webhook and each cert-manager component have one replica on socrat-0 and one on socrat-3. Rancher UI, public ingress and application storage have separate placement and availability constraints; this is not a claim that every application survives loss of the home site.

The migration supports socrat-2 being temporarily unavailable: first add socrat-3 as a learner, wait for its promotion, then remove socrat-1 while its original etcd process still runs. Four voters need three votes, so stopping socrat-1 before removing its membership would lose quorum when socrat-2 is down. The helper verifies known names, peer URLs, member IDs and healthy online endpoints; it transfers leadership to socrat-0 before removing socrat-1 if necessary. Only afterward is socrat-1 restarted with `disable-etcd: true`. The final check is read-only. While socrat-2 is unavailable, both socrat-0 and socrat-3 are required and there is no spare vote.

Before and after snapshots plus the server token are retained privately on socrat-3 under `/var/lib/homelab-k3s-rebalance/`; original configuration/service archives remain on each modified node. Snapshot restoration is disaster recovery, not a routine rollback, because it discards later cluster changes. Once socrat-1 is removed, do not restore its old etcd configuration as an automatic rollback. Preserve the archived database and inspect committed membership first.

WireGuard remains the management and flannel network. Socrat-3 uses a direct peer endpoint `176.98.185.59:51830` for socrat-2 and has public egress distinct from the home connection. Its `/32` routes to the home LAN node addresses remain necessary for socrat-0's etcd peer URL. Administrative SSH to socrat-3 currently uses a jump through socrat-0; that administrative path is not the data path between the external voters. Joined embedded-etcd servers can restart using their existing datastore without the original bootstrap server; fresh joins or restores with an empty datastore still require a reachable join endpoint.

The following transport and home-ingress sections describe the existing home-node HA setup and its earlier tests. A physical whole-home power-off test was not performed during the role rebalance.

### Home laptop to VPS transport

**16Nov follow-up:** the same direct WAN UDP failure class also affects1↔5.
A matched two-end capture found missing encrypted packets before node1 WireGuard
decryption; the existing TLS workaround below protects only1↔2, not other peers.
See [measurements, exact limits and next decisions](../../records/incidents/wireguard-1-5-packet-loss-20261116.md).
No physical fault repair, relay expansion or network restart was done in that investigation.

Direct WAN UDP between `socrat-1` and the VPS exhibited severe 40–100% packet loss, including raw UDP probes. The `socrat-0`–VPS path and local LAN UDP were healthy. MTU, offload, port and 2.4 GHz experiments did not resolve this; the original Wi-Fi configuration was restored. A TCP probe completed twenty 16 KiB transfers cleanly. The underlying router/Wi-Fi fault is not repaired.

The `wireguard_tcp_transport` role is deployed as a transport workaround for the independent `socrat-1`–VPS path. It uses GOST 3.3.0 with authenticated TLS and a fixed UDP relay:

- The laptop's WireGuard peer for the VPS uses `127.0.0.1:51840`.
- The client reaches `176.98.185.59:51840` over TCP/TLS.
- The VPS relay forwards only to `127.0.0.1:51830`; it is not a general-purpose UDP proxy.
- The VPS WireGuard peer for the laptop learns the relay's ephemeral loopback endpoint.
- TLS verifies the pinned self-signed CA and server name. Authentication material is stored with mode `0600` and must never enter the repository.
- A 15-second health timer restarts the client after three failures, with a 60-second restart cooldown.

This path has no runtime dependency on `socrat-0`. It is necessary for the intended HA topology while the direct UDP fault persists. Carrying WireGuard inside TCP can introduce head-of-line blocking and reduce throughput under loss; it is a reliability workaround, not a repaired native UDP path. Live transport verification passed: twenty WireGuard pings in each direction had zero loss at approximately 45 ms, all three etcd voters were healthy, and the status page through `socrat-1` returned its full 57,056-byte body in approximately 0.35 seconds instead of the previous eight-second timeouts. Wrong CA, wrong server name, missing authentication and wrong password were rejected. An authenticated request for a different UDP target remained pinned to the configured `127.0.0.1:51830` destination, verified through socket inspection. The controlled `socrat-0` API service-stop test passed as described below.

A separate persistent `wireguard-tcp-transport-guard.service` on `socrat-1` blocks only inbound UDP on `wlan0` from `176.98.185.59`, source port `51830`, destination port `51830`, with comment `homelab-wg-tcp-direct-guard`. Authenticated packets arriving through the old direct path could otherwise cause WireGuard endpoint roaming away from loopback. The client requires and starts after the guard, which remains active during client restarts. There is no automatic fallback to the faulty direct UDP path.

To deliberately roll back this transport, first disable and stop its health timer, then its client and guard service on `socrat-1`. Use the following order on `socrat-1`; remove the matching rule only if it remains after stopping the guard:

```bash
sudo systemctl disable --now wireguard-tcp-transport-health.timer
sudo systemctl stop wireguard-tcp-transport-health.service
sudo systemctl disable --now wireguard-tcp-transport.service
sudo systemctl disable --now wireguard-tcp-transport-guard.service
sudo iptables -D INPUT -i wlan0 -s 176.98.185.59 -p udp --sport 51830 --dport 51830 -m comment --comment homelab-wg-tcp-direct-guard -j DROP
```

Restore the VPS peer endpoint in the laptop's persistent `/etc/wireguard/wg-socrat.conf` to `176.98.185.59:51830`, and set that same endpoint in the running interface with `wg set wg-socrat peer <VPS_PUBLIC_KEY> endpoint 176.98.185.59:51830`. Use the existing verified public key from configuration; do not regenerate identities. On the VPS, restore the laptop peer's public UDP endpoint or let it learn that endpoint from an authenticated laptop handshake. Confirm traffic uses the intended path before stopping the VPS relay. Reflect the rollback in the managed transport settings before reapplying Ansible, otherwise it will reinstate the transport. This rollback deliberately returns to the diagnosed unreliable link and is not an availability recovery procedure.

`ansible/playbooks/wireguard-tcp-transport.yml` owns this configuration and is imported by the canonical HA, mesh and administrative-access workflows. Preserve it when reapplying WireGuard: reverting only the peer endpoint to direct WAN UDP reintroduces the observed loss.

VPS `traefik-edge` now uses `https://127.0.0.1:6444`, the standard k3s agent API load balancer with both home API servers as backends. Five authenticated requests returned HTTP 200 and the Helm change was deployed. This validates current connectivity, not a node outage.

## Deployed home ingress

`ansible/playbooks/home-ingress-ha.yml` configures home Traefik redundancy and keepalived. Two home Traefik replicas and keepalived are deployed on the home nodes. Router WAN2 TCP 80/443 now target the VIP; the seven other live forwarding rules were preserved. No physical node-loss test has been performed.

- Two home Traefik replicas serve ingress in this dated checkpoint. Rancher placement was superseded on16November: one replica on `socrat-5`, not HA; `rancher-placement.yml` only refreshes/verifies the Git-owned deployment. See [management handoff](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/vm105-management-20261116.md).
- Keepalived owns `192.168.0.250/32` on either `socrat-0` (`eno1`) or `socrat-1` (`wlan0`). This is outside the DHCP pool `192.168.0.10`–`192.168.0.200`.
- Unicast VRRP uses existing LAN addresses, without a virtual MAC on Wi-Fi.
- Both instances start as `BACKUP` with `nopreempt`; a recovered higher-priority node does not take the VIP away from a healthy owner.
- The health script checks authenticated local API readiness and certificate-validated Rancher `/ping` through the node's own ingress address.
- Persistent router WAN2 TCP 80/443 forwards target the VIP. DNS retains the same home public address; this is not DNS failover.

See [router operations](../../network/lan/router-static-mappings.md). Verify exactly one VIP owner, both direct ingress endpoints and public Rancher before and after cutover. A keepalived handover checks ingress, not complete node-loss recovery.

### Keepalived startup ordering

On 2026-10-30 socrat-1's keepalived failed at boot because `wlan0` did not
exist yet, despite `network-online.target`. The home_ingress_ha role now
installs a bounded interface wait (60 seconds) as ExecStartPre and a systemd
override with Restart=on-failure / RestartSec=15s. Missing devices can recover
without manual reset; configuration errors still remain visible in the journal.
The override was applied only to socrat-1 during recovery, without restarting
the active socrat-0 instance. Socrat-1 passed its health probe and entered
BACKUP; the VIP remained solely on socrat-0. No outage/failover test was run.
Reapplying the role manages the startup policy on both home nodes.

### Wi-Fi ARP recovery

The home access point drops wired-to-Wi-Fi broadcast ARP for both `socrat-1`'s physical address and the VIP. Directed unicast ARP succeeded in all three probes. The managed helper therefore announces the node's physical address and, only when locally owned, the VIP directly to the router and peer. Keepalived invokes this repair through its health check every three seconds. Actual local VIP ownership is checked before announcing it, avoiding announcements from the standby node.

The helper depends on the router and peer MAC addresses in inventory. Update these after replacing hardware or changing the relevant network interface. Five deliberate neighbor-cache clears recovered within three seconds. Graceful keepalived handovers in both directions subsequently completed in under one second. These verify neighbor recovery and controlled ingress handover; they are not physical power-off tests. The API service-stop test below also passed.

### Controlled API service-stop verification

With `k3s.service` stopped on `socrat-0` and its containers preserved, all of these checks passed while the service was confirmed inactive:

- The local API on `socrat-1` created and read a test ConfigMap.
- The Rancher pod on `socrat-1` returned `pong` from `/ping`.
- The VPS agent API load balancer at `127.0.0.1:6444` returned authenticated HTTP 200 for `/version`.
- The two surviving etcd voters on `socrat-1` and `socrat-2` were healthy.
- The ingress VIP automatically moved from `socrat-0` to `socrat-1`.
- The public Rancher domain returned `pong` from `/ping` when requested from the VPS.

The verification sequence took 8.18 seconds; this is not a measurement of the exact outage duration. `socrat-0` was restarted afterward and verified active. This was a controlled service-stop test with containers retained, not physical node power-off or whole-home failure.

### Final recovery and external verification

After restarting `socrat-0`, all three nodes were `Ready` and all three etcd voters healthy. CoreDNS, Traefik, Rancher, webhooks and cert-manager components retained two ready replicas. All 79 baseline pod UIDs were preserved, and an etcd snapshot named `homelab-ha-validated` was saved. With the VIP still on `socrat-1`, fifteen external rounds from the VPS returned all 45 complete HTTP 200 responses over approximately one minute: Rancher `/ping` (4 bytes), Rancher `/` (6,508 bytes), and status `/` (57,056 bytes). An authenticated Trojan TLS/WebSocket VPN probe also returned HTTPS 200. Transport health had zero failures, required units were verified enabled, and `socrat-1` had 48 GiB free. These checks confirm recovery and the tested external paths; they do not extend the physical-failure coverage above.

## Ansible source of truth

Run from `ansible/` with the appropriate reachable inventory overlay:

```bash
ansible-playbook -i inventory/hosts.yml playbooks/k3s-role-rebalance.yml --ask-become-pass
ansible-playbook -i inventory/hosts.yml playbooks/k3s-ha-dependencies.yml --ask-become-pass
ansible-playbook playbooks/home-ingress-ha.yml --ask-become-pass
ansible-playbook playbooks/rancher-placement.yml --ask-become-pass
```

`k3s-role-rebalance.yml` is the historical external-voter migration, not the current desired topology. It refuses to run when the newer worker-topology marker exists. Use `k3s-worker-topology-verify.yml` to check the current state. `k3s-ha.yml` is the original bootstrap migration and refuses to run once the external-quorum completion marker exists, preventing an accidental return to home-majority etcd. `k3s.yml` refuses the legacy topology while `k3s_ha_enabled` is true. Do not use a legacy worker installer to repair a promoted server.

All current nodes use `k3s.service`. The VPS watchdog fences both server and legacy agent units during native recovery and starts the configured primary server unit on manual failback. The `socrat-1` disk reserve policy targets the server service. Its MDB backup folder remains paused; over 40 GiB free was verified before migration after removing only seven redundant archives on that node.

## Recovery and backups

The pre-conversion archive on `socrat-0` is under `/var/backups/homelab-k3s/pre-ha-*`. It includes original server state (`server.tar`) and token/configuration material, is root-only, and must stay private. Preserve the server token with etcd snapshots for recovery of encrypted bootstrap data. Never commit these artifacts or print their contents.

SQLite rollback applies only before other etcd members join. Once this is a three-member etcd cluster, removing `cluster-init` or restoring old SQLite files is not a safe rollback. Datastore incidents require coordinated etcd snapshot recovery with the matching token and explicit handling of all members. Do not reset a member into a competing cluster or delete live server data as a repair shortcut. Verify membership, snapshot integrity and surviving quorum before selecting a procedure.

## Availability limits

- One failed voter is tolerated; two are not. Keep two voters healthy during maintenance.
- Native VPN failover stops the VPS etcd voter. Two healthy home voters retain quorum; a simultaneous home-node failure loses quorum. Native VPN can still serve independently. See [VPN failover](../../network/vpn-egress/vpn-failover.md).
- Router, home WAN and shared power remain common dependencies. The VIP covers a home node failure, not a site failure.
- NFS at `/srv/k8s-nfs` remains on `socrat-0`; dependent applications are not made highly available.
- The public VPS SSH relay still depends on `socrat-0`; retain direct VPS SSH.
- Uptime Kuma remains one active VPS instance with local SQLite. No multi-site status replication or DNS failover is added.
- No whole-home shutdown, WAN isolation or real VPN failover was tested in this migration.

### Essential service configuration persistence

The `k3s_ha_dependencies` role stores cert-manager replica, placement and rolling-update settings in its existing Helm release, using the same chart version and preserving other release values. Rancher webhook settings use the supported `cattle-system/rancher-config` configuration key. Re-run this role after installing or upgrading these charts.

CoreDNS is managed through `homelab-coredns-ha.yaml` on both home servers. Its complete existing Deployment specification is preserved, with two replicas placed on socrat-0 and socrat-2. The second replica is on the VPS so a socrat-3 outage does not leave a dead CoreDNS address in kube-dns. Webhook and cert-manager stay on socrat-0 and socrat-3. `coredns.yaml.skip` prevents K3s from reapplying its packaged singleton manifest on restart. The etcd-only VPS does not write packaged component manifests. Skipping the packaged manifest also means CoreDNS image, RBAC, Service and ConfigMap upgrades require deliberate review and application; upgrading K3s alone no longer upgrades these resources. Do not use `--disable=coredns`, which would uninstall the DNS resources. To return to the packaged configuration, first transfer management deliberately, then remove the custom manifest and skip files; this is not an automatic rollback operation.

### socrat-0 voter rejoin, 4 December 2026 UTC

After a bbolt freepage panic, the stopped member's original etcd directory
and config were retained privately on socrat-0. socrat-1 had a fresh snapshot
with checked archive CRC. Both surviving members reported cluster ID
`bad1ba5b7c02516f` and leader `7a9ae48d307cebdd`. Only the failed voting
member `41288d8b1c42bfe5` was removed, after checking its exact peer URL.
The original host rejoined via socrat-1 using its existing token and identity.
The replacement member `5ea0cf700a6b5018` reported the same cluster ID and
leader and was promoted to voter. Both surviving member IDs were unchanged.
All six Kubernetes nodes became Ready; RustFS on its original local volume
and all four shared-entry endpoints recovered. No cluster reset, snapshot
restore, token rotation, application data repair or peer restart was performed.
The primary's inventory now selects the rejoin seed instead of cluster-init.

## Target topology qualification (2026-12-05; not deployed)

The target is 0/2/4 voting, with a routable, authenticated API outside HOME.
`tools/rehearsals/quorum-site-loss.py` exercised the transition in a disposable
Linux VM with separate mount/network namespaces, K3s v1.36.5+k3s1 and etcd
v3.6.5 processes on distinct loopback addresses. Used synthetic cluster state
only. The harness kept the new node a learner until applied-index catch-up,
promoted it, required healthy endpoints and common leadership over a window,
then removed 1 before stopping it. With 0 also stopped and only 2/4 running,
the simulated external API accepted a ConfigMap write and read pre-loss data.
A snapshot from 4 was restored into a separate one-member datastore after
stopping the original processes. The API read the post-loss object from the
restore and accepted a fresh write. Temporary state removed after shutdown.

This is an external-etcd harness, not a procedure for manually editing live K3s
embedded membership. It does not certify the production token/snapshots,
physical VPS links, access paths or VPN ownership. Initial strict member-add
refusal on the newly started fixture was not overridden: an endpoint-health
point sample is not sustained peer health. Do not retry membership mutations
until lucky or disable etcd strict reconfiguration checks.

### Live external API and peer-route preflight (read-only)

Do **not** use the NL TCP listener as an external Kubernetes API today. From
an administrative client `10.250.0.2:6443` presented a cluster-CA-valid TLS
certificate for the address, but the explicit authenticated `/readyz` request
returned `ServiceUnavailable: apiserver disabled`. The regular Socrat endpoint
returned `ok`. On Moscow no TCP 6443 listener was observed. The live Kubernetes
Service EndpointSlice advertised `10.250.0.1`, `.3`, `.41` and `192.168.0.23`,
not NL or Moscow. A load balancer pointing only to those HOME endpoints would
not repair HOME loss. Require local API service backed by surviving quorum and
verified through an independently reachable client route before publishing a
new endpoint. Do not copy admin credentials onto either VPS to perform this test.

Node roles reported 0/1/2 etcd, 0/1/5 control plane; all six Ready. Short
bidirectional VPS probes selected `wg-socrat` with the expected source: NL→Moscow
5/5, average 49.6 ms; Moscow→NL 5/5, average 50.2 ms. No peer-key or credential
material collected. These probes are not WAN stability, HA or physical routing
proof during HOME isolation. Point-in-time available memory was about 489 MiB
on NL and 2.58 GiB on Moscow, filesystem available about 7.8/48 GiB. Free disk
space is not WAL fsync evidence. Do not infer sufficient capacity to add an API
server to NL solely from its existing listening port or from etcd membership.

### Embedded target-shape rehearsal (not a deployed-state receipt)

`tools/rehearsals/embedded-vps-quorum.sh` formed a fresh three-member **embedded**
K3s datastore in isolated VM namespaces: 0 bootstrapped; 2 joined etcd-only;
4 joined with API. K3s performed joining/promotion; checked member counts and
non-learner state after each join. A separate client namespace verified the
API on 4 using the synthetic cluster CA/client cert and created a ConfigMap.
Disconnected the simulated HOME bridge port in both directions, confirmed HOME
unreachable from the client, read the original object, created/read a new one
through 4, and committed etcd health proposals locally on 2 and 4. Both K3s
processes remained alive and a synthetic kernel WG peer on 4 answered tunnel
pings before and after the partition. No production config, keys or workload
used. VM cleanup removed namespace links and synthetic datastore/credentials.

This used agentless servers and a separate WG dataplane; it is not proof of
subscriber traffic through Moscow→NL, kubelet re-registration, physical WAN
quorum, production snapshot recovery or a live `0/1/2` migration. It qualifies
the target shape, not conversion of existing workload-bearing nodes. In
particular, registered agents must not depend solely on HOME for rediscovery
and a new API on 4 needs an independently reachable, authenticated address.

Agent reconnect extension: a fourth namespace ran a real K3s agent, kubelet
and embedded containerd with its own data, retained node password and **explicit
VPS registration URL**. Registered Ready before the partition. With the HOME
link down, stopped its entire transient service cgroup and confirmed previous
PID gone. After surviving API readiness, sampled the Lease, restarted the
agent and required a different PID, same Kubernetes Node UID, changed renewal
time, Ready status and an established connection from agent namespace to the
VPS address on 6443. Post-loss API write/read, both etcd proposals and separate
WG tunnel pings passed. This is not a claim that agents configured solely for
HOME will rediscover this URL, or that kubelet preserved running sessions.

Fixture qualification exposed distinct startup boundaries: promoted membership
can precede local etcd-client readiness, network namespaces need cgroup2 and
systemd visibility for a real kubelet, and immediate API reads at partition
can time out. Wait for readiness before a bounded assertion; do not treat a
failed sample as evidence to restart a voting server. The final run used
three consecutive successful local proposals on each newly joined member.

### Registration address inventory (deployed evidence, read-only)

Queried all six K3s Node registration annotations via the Socrat API. The
endpoint projection (`tools/rehearsals/k3s-registration-inventory.py`) never
prints raw args/environment. Independently checked active service names over
strict SSH: servers on 0/1/2/5, agents on 3/4. The running process argv did not
supply an explicit server; local config and process environment were not
readable without privilege. The annotation is last registered configuration,
not proof of the next boot config or the upstream serving a particular request.

| Node | Reported registration endpoint | Target implication |
| --- | --- | --- |
| 0 | 10.250.0.3:6443 (HOME 1) | Existing initialized voter; do not casually rewrite bootstrap. |
| 1 | 10.250.0.1:6443 (HOME 0) | Retained HOME server; removing its vote is a separate operation. |
| 2 | 10.250.0.1:6443 | Preserve voter and VPN writer. Qualify restart with existing datastore and HOME absent. |
| 3 | 10.250.0.1:6443 | Worker; needs a surviving URL if expected to reconnect without HOME API. |
| 4 | 10.250.0.1:6443 | Worker to be joined/promoted while current quorum exists. Do not configure its initial join against itself. |
| 5 | 10.250.0.1:6443 | Non-voting API server; its configured registration path is also HOME. |

None reports an off-site registration endpoint. Endpoint discovery and existing
connections may differ from cold bootstrap. Do not switch any registration URL
until the outside API actually passes strict TLS, authenticated read/write and
independent routing checks. The external-agent test does not establish how an
already initialized embedded voter or an API server restarts while its original
join URL is down. Test that case with preserved node identities in isolation
before deciding whether any server registration config must change.

### Initialized server restart during the partition: not qualified

The optional `embedded-vps-quorum.sh --restart-voters` is a fault experiment,
not a passing acceptance test. In the 0/2/4 embedded fixture, after proved
external API writes with HOME isolated, stopped only the etcd-only K3s process
on 2. With one available vote a health proposal failed as expected, while the
independent kernel WG ping still worked. Restarted 2 with the same data dir,
name, IP, local token file and original HOME registration URL. The external API
on 4 **did not return Ready within the test window**. A diagnostic repeat
reported bootstrap and connection/timeout messages but no specific failed CA
fetch. In the control run, reconnecting HOME's bridge port alone **also did not
restore API 4 readiness in the observation window**. Consequently neither the
registration URL nor HOME reachability is established as the sole cause; full
membership recovery and an independent restart of 4 were not verified. Do not
reset etcd, alter quorum rules or change production join URLs on this evidence.
The earlier successful continuously running voter / separately restarted agent
tests stand and do not imply server-restart recovery. Next discriminate component
failures via per-member status/leader/term/applied index, process liveness,
actual link reachability and local API readiness on 0 and 4 during recovery.

### Supervised server restart control

Instrumented the unsupervised negative case. While 2 could ping 4, local etcd
status was unavailable on both. Both 0 and 4 server processes were **gone**,
with `leaderelection lost` in their logs. Reconnecting HOME restored all six
pairwise ICMP paths but did not resurrect either process. This explains why a
network-only control could not restore API availability; it does not identify
a registration URL failure. No leader or applied index can be inferred when a
status endpoint does not respond.

`--supervised-restart` runs servers as separate disposable systemd services
with Restart=always. With HOME still isolated, restarted initialized members
2 then 4, separately; required failed health proposal while only one vote was
available, successful proposals on **both** external endpoints after each
restart, all original member IDs/names/peer URLs, original ConfigMap UID and
data, and a new confirmed write/read via API 4 after **each** restart. No member
added, removed or reset; original join URL remained HOME. Backend DB inode
changed on startup; file inode continuity is not etcd member identity.
This is recovery after a temporary quorum outage, not uninterrupted writes or
a host reboot. Supervision is a fixture condition; its exact production units,
rate limits and interactions with the workload watchdog still need qualification.

### Production systemd envelope vs. VPN start fences (read-only audit)

Effective NL `k3s.service` and Moscow `k3s-agent.service` both reported
`Restart=always`, `RestartSec=5s`, start limit 5 per 10s, `KillMode=process`,
unlimited start timeout, 90s stop timeout and `WatchdogUSec=0`. Both running
and enabled; restart counters 1/0 at observation (not incident attribution).
VPN watchdog timers enabled/waiting, most recent oneshots successful/inactive;
installed watchdog targets still NL `48b0fb288`, Moscow `16d400b23`. The K3s
systemd watchdog timeout is distinct from the separate VPN timer.

The NL unit still uses OR-ed `ConditionPathExists` checks: no fallback `active`
marker **or** `warming` present. It also Wants/After `wireguard-tcp-transport`.
Moscow's current **worker** still has `ExecCondition=... relay agent-allowed`.
`Restart=always` is not a workaround for an intentional stop or denied start;
`KillMode=process` does not prove socket, CRI or DB-writer withdrawal. Never
copy those worker-level fences to a new voter or remove them early just to
permit a restart. Commission both workload-exclusive paths and boot behavior
before disentangling the node service. No live timer tick or unit restart.

Reran the supervised embedded restart experiment using these observed restart,
rate limit, kill mode and timeout properties on the fixture server units. With
HOME isolated, restarting 2 then 4 still recovered quorum and authenticated API
writes after each, with unchanged logical membership. Separate synthetic agent
reconnected and WG pings passed. This does **not** simulate the production VPN
drop-ins, their state directories, the transport unit, or container descendants
on a workload-bearing voter. A passing fixture is not authorization to change
the installed fences or membership.

### Isolated embedded snapshot recovery control

`embedded-vps-quorum.sh --restore-snapshot` used K3s's own compressed snapshot
from fixture 4 **after** a successful external API write with HOME disconnected.
Restored to a fresh data directory in a network namespace with only loopback
and a dummy interface, not attached to the original bridge. K3s v1.36.5+k3s1
initially refused a fresh restore with the separate `--token-file` alone;
installed the original synthetic server token 0600 at the restore data dir's
`server/token` before cluster-reset/restore. No token supplied on argv or
printed. The reset process exited, then normal startup produced one healthy
voter. The original fixture CA/client accepted the recovered API. Pre-snapshot
ConfigMap kept UID and data, a later source-only object was absent, and a new
restore-only write/read succeeded without appearing on the source. Original
source still reported three members. This is a **synthetic restore procedure
receipt**, not an accepted production snapshot, recovery of PV contents or
a rollback of live etcd membership. Never point this reset at a live datastore.

### Current passive etcd window

Run `tools/rehearsals/etcd-wal-window.py` with unprivileged Python on each
current voter (0, 2 and 4) using the existing authorized SSH access. The helper
reads only loopback metrics twice, 60 seconds apart. No Kubernetes API,
Prometheus, service restart, active write or copy of cluster credentials is
required. Do not substitute API-only node 1 when a voter is unreachable.

Compare `start_unix` and `elapsed_s` before aligning observations. Report missing
hosts as unknown. Compare the within-process `committed_delta` and `applied_delta`
with the WAL bucket ceilings. Inspect `failed_delta` separately, even with a
stable leader: it is the local increase in failed proposals, not a count of
failed client requests. Missing or regressing failure counters invalidate the
window. A zero delta cannot clear earlier failures in a longer recovery period.
Positive commit and apply deltas show observed local progress,
not that the node caught up, every client could write or the leader was present
throughout. Zero progress alone cannot distinguish idle traffic from a stall.
Reject changed processes or regressing counters. Do not combine independent
windows into a cluster percentile. Verify API readiness separately from the
client path and check service state even when local etcd is progressing.

### Historical snapshot inventory and passive WAL sample (before voter migration)

Read `EtcdSnapshotFile` metadata only: 24 Ready local-file records (0: 13,
1: 6, 2: 5). Latest per node 2026-12-05 21:00:03/02/01 UTC, respectively
83,726,063 / 83,652,559 / 83,774,389 bytes. No snapshot opened or copied and
no server token read; these records do not certify a restorable pair or an
off-host backup. The Thanos query via API Service proxy returned 502; this
is not an etcd verdict. Instead sampled each voter's loopback etcd metrics
in parallel over strict SSH, read-only and unprivileged.

| Voter at capture | Seconds | WAL fsync observations | p95 upper | p99 upper | Max upper |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 | 60.4 | 758 | 16 ms | 64 ms | 64 ms |
| 1 | 60.1 | 753 | 4 ms | 4 ms | 8 ms |
| 2 | 60.2 | 744 | 8 ms | 16 ms | 32 ms |

`tools/rehearsals/etcd-wal-window.py` uses cumulative histogram *differences*,
not lifetime percentiles; figures are bucket ceilings, not exact latencies.
Process birth times unchanged, leader present at both ends and zero recorded
leader changes on all three. No induced writes. One minute cannot qualify WAN
quorum or future load; no WAL evidence for 4 because it was not yet a voter. Do
not add a voter to measure it or export live credentials to a lab VM.

### Embedded membership transition from an existing three-voter set

`embedded-vps-quorum.sh --shift-vote` (fresh disposable Linux namespaces only):
first established 0/1/2, recorded their exact member IDs and peer URLs, wrote
a canary and saved a compressed pre-change K3s snapshot. Joined 4 using K3s;
verified the original three IDs still present and exactly one new non-learner
at 4. After a post-promotion write, required five consecutive all-four health
windows and a local applied index on 4 at least the sampled commit watermark.
Removed only the ID resolved for 1, once, while all four were live. All three
survivors agreed on the remaining original 0/2 IDs and promoted 4. No automatic
retry or rollback of a membership mutation. With HOME subsequently isolated,
external API on 4 served the original canary UID and accepted a new write;
agent reconnected (new process, same Node UID, fresh Lease) and separate WG
ping passed. The source and destination here were synthetic voters. Member 1
was etcd-only and retired in the fixture, not converted back to an API server;
4 did not start as a workload-bearing worker. This is not qualification of
those two in-place role changes or permission to operate on live member IDs.

Retained HOME API extension to `--shift-vote`: 1 started as a voting API,
accepted an authenticated canary before 4 joined, and continued until committed
removal of its exact vote. Only after survivor membership and health agreed,
stopped the old process and archived its etcd directory without deleting it.
Restarted the same synthetic server data path, name and address with etcd
disabled. API 1 returned the original canary UID and accepted a write visible
through 4; no local TCP 2380 listener, and 0 still reported exactly 0/2/4.
Then isolated **both** HOME interfaces (0 and 1); a restarted agent reconnected
to 4, accepted API writes and two surviving etcd proposals plus separate WG
ping passed. The role restart interrupts API 1 itself, not a seamless endpoint
handoff. Servers in this test are agentless: workload-bearing node identity,
existing containers/storage on 1, and worker-to-voting-server conversion on 4
remain separate qualifications. Do not copy fixture commands onto production.

In-place worker role extension to `--shift-vote`: registered 4 as an actual
Ready K3s agent before its server datastore existed. Quiesced that process,
started K3s server with agent enabled on the same address, node name, data
directory and private node-password directory. Required changed process PID,
unchanged Node UID/password, Ready status, etcd role label, caught-up voting
member and authenticated API 4 write before relinquishing vote 1. Independent
kernel WG tunnel pings passed before, between and after the role services.
After 1 returned as an API without a vote, isolated both HOME links: the same
Node UID renewed its kubelet Lease, API 4 read pre-migration state and accepted
a write, 2/4 committed health proposals, WG ping passed. A first run stopped
on a fixture loop-variable collision checking the wrong namespace; fixed the
helper scope and reran from fresh state. No production data. This fixture uses
a private netns kernel VPN owner; it does not qualify preserving existing
production sandboxes, a Traefik/Xray cold transfer during conversion, public
WAN paths or application data. The separate-agent reconnect remains covered
by the target-shape mode, not by this combined migration run.

Native UDP owner extension: in the `LAB_SHIFT_XRAY=1` shift rehearsal, a
chart-image Xray process in namespace 4 owned UDP 32085/32086 under an exclusive
lifetime flock. Fresh synthetic WG/AWG peers reached the backends in namespace
2 before conversion, with the old worker process stopped, after API/voter
promotion and after isolating both HOME interfaces. The Xray PID, executable,
lock and socket owners were checked. This does not certify existing sessions,
production credentials, WAN routing or the production watchdog installation.

### Production voter transfer, 2026-12-06

Embedded etcd voters are now **0/2/4**, not 0/1/2. Moscow runs `k3s.service`
(server with agent); its API binds to 10.250.0.40. Node 1 runs a nonvoting API
with `disable-etcd: true`, retired DB retained as `server/db.retired-vote`.
Before removal, 4 completed learner promotion and all four endpoints committed
proposals. Removed only member 7a9ae48d307cebdd. All three final endpoints
committed; API write on 4 read through 1. Pre-change snapshot on 0:
`before-move-vote-1-to-4-socrat-0-1796583532.zip`. Do not reapply the legacy
Moscow worker role or enable its agent-oriented transit watchdog timer: both
remain disabled; workload-only automation is a separate cutover. No HOME
partition was performed in this operation.

## Voter memory stalls

`SocratEtcdVoterMemoryStalls` is a host warning, not an etcd health check.
On voters 0, 2 and 4, the five-minute rate of Linux full memory PSI measures
how much time all non-idle tasks were stalled on memory. A stall fraction above 0.1 (10% of wall time) for
two minutes warrants checking the voter even if the kernel has killed nothing.
The rate and host identity must both have samples younger than 90 seconds.
A warning already firing stays active for 15 minutes after the last match to
bridge intermittent scrapes. A held alert need not reflect current pressure;
expiry without fresh data is **not** recovery. The independent leader-health
and quorum rules still apply. Update the voter selector with any membership change.

1. Compare the graph with fresh `node_vmstat_pswpin`, `node_vmstat_pswpout`
   and `node_pressure_io_stalled_seconds_total` rates on the other voters.
   Do not add PSI fractions: stalls can overlap. Check sample counts and time
   of last kubelet scrape before attributing pressure to any container.
2. Compare Node Lease renewal, API readiness, fresh leader reports, applied
   progress and failed proposals. If only two voters are verified, protect
   both and defer maintenance. An active systemd unit is not proof of progress.
3. Review host headroom and workload placement with the owner. Never reset
   etcd, drop caches, disable swap or evict workloads in response to PSI alone.
   Verify sustained pressure relief and independent voter progress before
   declaring the incident over.

The initial threshold comes from the [December 16 pressure incident](https://github.com/alchemmist/homelab/issues/969#issuecomment-7764918080).
At one-minute evaluation points the candidate exceeded 10% on voter 2 from
07:49 through 07:54 UTC; the last Lease was at 07:53:29. This is retrospective
calibration, not proof of notification lead time. Review repeated warnings and
scrape gaps before tuning the threshold or hold.

### NL memory stalls and first-start recovery (16 December 2026 UTC)

The 1,966.9 MiB `socrat-2` host advertised its entire 2,014,132 KiB to the
scheduler. In both incidents local one-minute sysstat records show paging
before heartbeat loss. Disk reads briefly exceeded 100 MiB/s and then stayed
near 40,000 KiB/s; this plateau is not proof of a provider limit. At 07:55
and 14:02, full memory stall averaged 52% and 57%, CPU I/O wait 60% and 64%.
The last leases were at 07:53:29 and 14:00:32. There was no observed rise
in `node_vmstat_oom_kill` around either onset. Look at pressure and major
faults, not just free RAM, CPU or container OOM terminations.

* 07:41: 29 Running/Pending pods requested 1,380 MiB. The x-ui container's
  working set grew from 167 MiB at 07:30 to 386 MiB at 07:50, still below
  its 448 MiB request. This is not evidence of a specific process leak.
* 13:25: 16 Running/Pending pods requested 1,052 MiB. Authentik started on
  NL at 13:35:10 with a 768 MiB request. The server used 522 MiB at 14:00;
  at 14:02 total requests were 1,820 MiB. Exclude completed Jobs from sums.
  The gap in cluster telemetry during the buildup prevents precise attribution.
* After reboot, available memory exceeded 1 GiB, but the first etcd snapshot
  took 549 seconds. K3s exited before readiness twice after approximately
  15 minutes each, reporting deadline exceeded while waiting for the server.
  This is distinct from paging. Never reset a voter or reboot simply to repeat
  catch-up. Keep both surviving voters available and verify VPN independently.

Use `ansible/playbooks/socrat-2-memory-reserve.yml` only during healthy native
fallback with K3s already inactive. It stages a kubelet drop-in for the next
guarded start, without restart, swap changes or eviction overrides. Reserve
512 MiB for Kubernetes and 384 MiB for system services; this is a scheduling
budget, not a measured upper bound for native use. With the observed defaults
approximately 1,071 MiB remains for pods, enough for the observed 1,052 MiB
baseline but not either incident mix. Placement order still matters: the
reserve is not a dedicated slot for VPN or an exclusion policy for Authentik.
Do not force a return to test it. Verify the effective Node allocatable and
workload admission after natural rejoin, then monitor pressure under load.
Rollback only while fenced: verify the staged SHA-256 against the repository,
remove only `85-homelab-memory-reserve.conf` from the kubelet drop-in directory
and recheck on the next guarded start. Never edit `00-k3s-defaults.conf`.

## socrat-1: image cache on the PostgreSQL filesystem

Kubelet image GC starts at 83% usage and targets 80%. On the shared 369 GiB
filesystem this leaves about 63 GiB at trigger and aims for 74 GiB available,
ahead of the 15% free-space warning. This is not a reservation: only unused
images can be reclaimed. Do not remove PVCs, WAL, snapshots or active images.

Merging inventory does not apply the policy. Before the next site or disk
reserve run, schedule a maintenance window: the role also pauses the
`pg-mdb-backups` Syncthing folder and restarts `k3s.service` on config change.
Stop if that pause is not intended, an API server is unstable, a PostgreSQL
cluster is degraded, or the remaining authentication replicas are not ready.
From `ansible/`, limit `playbooks/node-disk-reserve.yml` to `socrat-1` only.
Check the live kubelet `configz`, node readiness, database replication and
`nodefs` free bytes across two GC cycles. If space stays low, inspect non-image
consumers and collection errors rather than lowering the threshold repeatedly.
To roll back, revert these inventory values and reapply under the same gates;
collected images must be pulled again. Verify the folder state separately.
