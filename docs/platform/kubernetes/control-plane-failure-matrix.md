# Socrat control-plane failure matrix

Decision owner: homelab operator. Keep API 0/1/5, voters 0/2/4 and the cordon
on 4. **Do not approve loss of machine 4 on the strength of a process-only
rehearsal.** Two remaining processes are insufficient without a working peer
path. No fault was injected. This is a conservative dependency review for
[#964](https://github.com/alchemmist/homelab/issues/964), not a live health check.

## Transport evidence

The [mesh inventory](../../../ansible/inventory/group_vars/Socrat/cluster.yml)
selects the Moscow management relay on 4 for the path from 0 to 2. The
[relay configuration](../../../deploy/vpn-hardening/moscow-management.json)
forwards that traffic over the 4–2 mesh. This service is separate from the
[user VPN workload](../../network/README.md). Neither the three-member vote
count nor distinct VPS locations prove that Raft has independent paths.

The 13 December 2026 read-only check found the management relay running on 4
and its UDP and TCP listeners present. On 0 both the 1–5 and 3–5 relays were
running. Host routes on 0, 1 and 4 selected the mesh for 2. These checks do
not identify the live outer endpoint of every encrypted peer, prove reverse
routing, or rule out an independently learned fallback. The [November audit](../../records/handoffs/network-dependency-audit-20261112.md)
also observed the 0–2 relay; its 5–2 observation predates the current override.

All 15 distinct pairs require checks in **both** directions. The table counts
a path only if both directions work. A dash means no extra relay assumed here,
not verified physical independence. A failed relay removes credit for its
listed paths, not proof that every alternative transport failed.

| Additional dependency | Pairs |
| --- | --- |
| 4 management relay and onward 4-2 path | 02 12 23 25 |
| 0 peer relays | 15 35 45 |
| — | 01 03 04 05 13 14 24 34 |

## Structural expectations, not measured failover

Digits denote node suffixes. Pairs are possible two-vote sets, not simultaneous
leaders. Count each pair only with a usable round trip. API candidates have a
local member in a pair or a possible client connection to at least one member
of a pair. This is an upper bound: local proxy discovery, registration,
readiness, credentials, lease renewal and request deadlines can all remove
candidates. Pinned means the client needs API 0; `possible` still requires a
working route. No transitive routing through arbitrary peers is assumed.

| Scenario | Voter pairs | API candidates | Pinned | Residual risk |
| --- | --- | --- | --- | --- |
| Baseline | 02 04 24 | 015 | possible | Three API scrapes do not certify a client transaction |
| Host 0 | 24 | 15 | blocked | Loss of the 1–5, 3–5 and 4–5 relays; client pin and workload paths at risk |
| Host 1 | 02 04 24 | 05 | possible | HOME ingress and workflow worker exposure |
| Host 2 | 04 | 015 | possible | No spare vote; NL dependencies affected |
| Host 3 | 02 04 24 | 015 | possible | Worker loss still needs workload capacity |
| Host 4 | — | — | blocked | Cannot credit 02 without independent transport |
| Host 5 | 02 04 24 | 01 | possible | Single application controller, dashboard and local volumes at risk |
| Voter 4 process only | 02 | 015 | possible | Requires management relay and host 4 networking to remain operational |
| Slow voter 2 excluded | 04 | 015 | possible | Only if 0 and 4 make progress within budget; elections may still stall |
| Moscow to NL transport lost | 04 | 015 | possible | Loss of 24 can also remove relay-dependent 02, 12, 23 and 25 |
| One-way 0 to 2 loss | 04 24 | 015 | possible | Do not count the reverse path as sufficient |
| Voter 4 stopped and 02 impaired | — | — | blocked | Combined fault, two voters but no confirmed round trip |
| External voters isolated together | 24 | — | blocked | Majority separated from all APIs |
| HOME loss | 24 | — | blocked | Assume 0/1/3/5 unavailable, not a single machine test |
| APIs 0 and 1 unavailable | 02 04 24 | 5 | blocked | API process layer only; keeps all voters in the model |
| Operator path lost | 02 04 24 | 015 | blocked | Client outage can coexist with serving APIs |

The model is checked against Git by `tests/medium/test_control_plane_matrix.py`.
The Moscow-to-NL case removes the onward link itself. A one-way 0 to 2
fault instead affects only that logical peer. Host 4 and its relay are a **single shared failure domain**, not two statistically
independent faults. HOME is a conservative common-site envelope, not a verified
UPS/circuit map. Map actual power, WAN and provider dependencies under
[#967](https://github.com/alchemmist/homelab/issues/967). No new roles proposed.

## Incident counterexample, 13 December 2026 UTC

Local Prometheus, 201 evaluations every 15 seconds from 15:06 through 15:56.
A missing series is not a failed request. Windows below are first matching
and first subsequent nonmatching evaluations, not precise outage durations.

- Voter 2 reported leadership throughout. Voters 2 and 4 had fresh positive
  leader samples throughout (under 30 seconds). All 30 mesh directions reported
  reachable and all six sources reported a check within 180 seconds at each
  evaluation. This does not exclude short stalls, loss on another protocol or
  delayed Service rule programming.
- API 5 had a separate scrape gap at 15:09:30–15:11. At 15:21:45 the API 0 and
  1 scrape series disappeared until 15:49:15 and 15:37:45 respectively. API 5
  continued reporting a positive one-minute rate of successful PUT/PATCH/POST
  responses during their shared gap. That does not prove a specific client or
  an uninterrupted durable write. Node Ready was **Unknown** for 0 and 1 from
  15:22:45 until 15:48:45 and 15:37:45 respectively. The [service timeline](https://github.com/alchemmist/homelab/issues/964#issuecomment-7675371154)
  includes a lease failure on 1. Host boot times did not change in the check.
- Firing `KubePodNotReady` instances rose from one to 109 at 15:43:30. Authentik
  redundancy and Redis redundancy warnings coincided with the event. An
  Authentik endpoint alert fired 15:41:30–15:52:30. Neither 109 individual
  outages nor a specific authentication failure follows from those counts.
- Around 16:02 all three authenticated API readiness reads succeeded from the
  operator path. Each returned matching node Lease renewals for 0/1/5 on a
  separate read, all less than ten seconds old at comparison. All six nodes
  were Ready. No write canary, integration replay or restart was performed.

## Raft-only rehearsal, 13 December 2026 around 16:33 UTC

The [disposable fixture](../../../tests/fixtures/control-plane/relayraft/relay_test.go)
uses `go.etcd.io/raft/v3` v3.6.0, matching the dependency in the
[K3s v1.36.5+k3s1 manifest](https://github.com/k3s-io/k3s/blob/v1.36.5%2Bk3s1/go.mod).
The HOME voter 0 uses synthetic Raft ID **1** because zero means no leader;
IDs 2 and 4 represent NL and Moscow. No API-only node is a voter. Start each
case from three fresh `RawNode` instances and memory stores, elect each possible
initial leader in turn and apply a baseline proposal to all three members.
No cluster endpoint, live snapshot, persistent state or network is needed.

Observed in 100 repetitions of all 18 cases in a network-disabled Linux
container (1,800 subtest executions, no failures):

- Suspend only voter 4. With the 0–2 round trip preserved, both survivors
  apply a new entry even when the previous leader was 4.
- Suspend 4 and drop both directions of 0–2, or drop just one direction in
  either order. Neither survivor advances its commit index or applies the
  attempted write during 100 logical ticks. Neither remains leader at the end.
  Restore **only** message delivery while keeping 4 suspended. Both apply a
  new entry and converge on the same history. A proposal unacknowledged during
  a partition may still commit after healing; do not infer a safe retry.
- Pause 0 or 2 separately, dropping messages to the paused process. The other
  pair commits and applies an entry. On resumption the lagging member catches
  up, and all three apply another entry in order. Membership never shrinks.

To repeat, use the checked-in module and checksums. Populate the module cache
on a build machine first, then run offline with Go 1.26 or newer:

```sh
cd tests/fixtures/control-plane/relayraft
go mod download
go mod verify
GOPROXY=off go test -mod=readonly -count=100 -timeout=30s ./...
```

This tests consensus **given** the message paths. It does not determine whether
Moscow loss actually breaks the 0–2 path. It models neither disk flush delay
nor packet transport, application availability or real election durations.

## Transport rehearsal: endpoint learning, 13 December 2026

The [WireGuard fixture](../../../tests/fixtures/control-plane/relaywire/transport_test.go)
uses two wireguard-go devices, ephemeral keys, channel TUNs and an in-memory
transport. The two endpoint labels denote a relay and a hypothetical independent
path. No system interface, route, UDP socket, production key or cluster client
is used. The alternative is supplied by the experiment, not discovered on the
real network. WireGuard here is userspace, not the deployed kernel dataplane.

- **Warm: HOME initiates via relay, NL initially configured for the
  alternative.** Both directions use the relay. After withdrawal both send into
  the lost path. A configured starting endpoint was not a persistent fallback.
- **Same session, explicitly reselect alternative on NL.** Authenticated traffic
  from NL restores both directions. With the return direction then cut, only NL
  to HOME delivers. Restoring it permits the return packet.
- **Cold: only HOME has a configured endpoint and relay is unavailable.** The
  first handshake is observed dropping on the relay path. No inference about
  indefinite retry timing.
- **Cold: explicit independent initiator on NL.** A new handshake and payloads
  in both directions succeed without the relay.
- **Cold: same alternative but missing return path.** The handshake reply is
  observed dropping; the outgoing initiation alone is insufficient.

Four tests passed in 100 repetitions on Linux with external networking disabled
and no host mounts. Ten repetitions passed with the Go race detector. Each
negative check waits for an observed path drop, not a timeout interpreted as
success. Repeat with Go 1.26 or newer, fetching modules only on a build host:

```sh
cd tests/fixtures/control-plane/relaywire
go mod download
go mod verify
GOPROXY=off go test -mod=readonly -count=100 -timeout=45s ./...
GOPROXY=off go test -mod=readonly -race -count=10 -timeout=45s ./...
```

**Decision:** do not credit a static second starting endpoint as automatic
failover. Before choosing a fallback, demonstrate an independent underlay and
an initiator that still knows where to send after both peers have learned the
relay. Require cold and warm authenticated round trips, including NAT expiry,
plus actual commit progress during relay withdrawal in a disposable lab.
These are separate transport and Raft experiments, not integrated K3s tests.
Never stop the production relay to validate the premise.

## Acceptance still required

For every row record expected versus observed vote progress, each API's
readiness, a real client read and Lease age, EndpointSlice versus backend
and Service observations, and an independent application outcome. Unmeasured
columns remain unknown, including Service propagation for the incident above.
Use [the HA runbook](k3s-ha.md) and [placement register](workload-placement.md).

Next reproduce with disposable identities and storage, identical roles and
relay dependencies. Compare stopping only the voter with withdrawing the
whole simulated relay host. Test asymmetric loss and a slow peer independently.
Capture an independent clock, observe recovery after restoring only the lab
fault and discard the lab. Stop on missing evidence, unexpected membership,
production reachability or ambiguous isolation. No production trial until an
independent restore is verified and a separate maintenance plan is approved.
Track relay independence under [#966](https://github.com/alchemmist/homelab/issues/966),
slow storage under [#552](https://github.com/alchemmist/homelab/issues/552),
client access under [#900](https://github.com/alchemmist/homelab/issues/900)
and Service convergence under [#404](https://github.com/alchemmist/homelab/issues/404).

## What happens after a leadership transfer?

The [handoff fixture](../../../tests/fixtures/control-plane/relayraft/election_test.go)
starts with NL leading, uses Raft's `TransferLeader` to hand off to HOME,
commits a marker and pauses HOME. Both survivors keep ticking. For five
nominal election intervals the harness drops only the competing candidate's
pre-vote requests, then restores unrestricted delivery. This deliberately
selects two possible schedules, not their relative likelihood. It is not a
production traffic policy. Run it with the Raft-only commands above.

In one schedule NL wins, in the other Moscow wins. Both apply another marker
without HOME. Once HOME resumes, all three converge on the new term, leader
and ordered history and apply a final marker. HOME does **not** reclaim
leadership just because it previously received a transfer. This tests a paused
process with intact memory, not a disk restart or the quality of a WAN link.

After an unplanned election, check fresh leader observations and proposal
progress on all voters, API latency and volume per server, controller lease
renewals and client outcomes. If latency rises, preserve the incident window
and check peer RTT, disk stalls and resource pressure before attributing it to
placement. An NL leader alone is not a failure. Do not schedule failback or
retry a transfer on an ambiguous result. Any future transfer needs separate
approval, verified membership, healthy endpoints, a caught-up target and a
recovery plan. Keep the existing voter placement and election timers.
