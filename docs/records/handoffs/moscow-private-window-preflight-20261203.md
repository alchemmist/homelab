# Moscow window preflight: do not hand off public ports

3 December 2026 UTC, inputs `5e4138855`. No production ownership or DNS change.

## Existing private web listener

Forwarded loopback to `traefik-moscow` Service port 443 (Pod port 8443). Used
canonical SNI and system CA verification for the same 36 names as the public
wire witness. Only `alchemmist.xyz` and `www.alchemmist.xyz` passed; the other
34 failed certificate verification. No HTTP request was made to those 34.
On the two trusted names a subsequent GET `/` returned 200 and 38200 bytes on
each (no body equivalence claim). An earlier GET before port-forward readiness
was excluded. Removed the port-forward. This is different from reaching the
current public Moscow relay. Compiling all 11 supported native route adapters
together yielded 12 HTTP routers and 11 services offline; not installed, not
a complete catalog or a TLS source. Do not solve this by opening Secret watches.

## Separate address: continuous transport control (not authenticated VPN)

Disposable Lima k3s v1.36.5, address 192.0.2.44, second address .45 closed.
Replayed the eight rendered Moscow port pairs with echo owners: hostNetwork
legacy and Pod-network hostPort candidate. In both directions deleted the old
Pod, verified release on the wire, then created the new Pod. Independent probes
required owner marker plus matching request nonce. Monotonic gaps are from the
last matching response to the first response from the other owner, not Pod
readiness. Both UDP sockets with a fixed source port stayed open; fresh UDP and
TCP probes opened new sockets. One run, no persistent TCP session measured.

| Transport | Legacy to candidate | Candidate to legacy |
|---|---:|---:|
| Fresh TCP 32083 | 3.02 s | 2.62 s |
| Fresh UDP 32085 | 2.97 s | 2.85 s |
| Fresh UDP 32086 | 2.97 s | 2.75 s |
| Fixed UDP 32085 and 32086 | 2.97 s each | No matching response during >61 s of continued probes after legacy returned |

Verified all eight fresh probes returned to legacy; control IP stayed closed.
Removed fixture namespace/network namespace, stopped VM. This is not a real
Xray handshake or a measurement of DNS/application traffic through encrypted
peers. Do not treat 3 s as a public downtime estimate or 61 s as recovery time.

## Operations checkpoint

SSH to HOME and Moscow and the Socrat API worked. NL and Moscow nodes Ready,
all eight legacy sockets present, no active ACME Challenges. Both watchdog
timers active; Moscow oneshot inactive with last Result=success. Parent and
two child Argo Applications Synced/Healthy with no requested operation. These
are observations, not fences. No verified current public authenticated baseline:
non-interactive sudo for the external witness required authentication. No new
clients were provisioned in this preflight. Previously revoked private-test
clients cannot be used as standing rollback controls. Prepare disposable control
peers and test the actual encrypted fixed-tuple path in isolation before asking
for a live window; creating production clients can itself trigger Xray restart.

## Encrypted peer and persistent TCP follow-up (isolated VM)

Used two fresh in-memory X25519 peer pairs and the pinned amneziawg-go build:
plain WireGuard and AmneziaWG with junk, padding and header parameters. Both
clients had a route to the fixture endpoint only plus their inner subnet. A
separate persistent TCP connection in each tunnel exchanged numbered echoes;
no reconnect code. A hostNetwork relay and a hostPort Pod forwarded encrypted
UDP on 32085/32086 to the same unchanged local VPN server processes. This tests
CNI ownership and transport, not production Traefik, Xray or the real WAN.

Excluded initial trials: the simulated backend replied from the CNI bridge IP
instead of the address chosen by the proxy's connected UDP socket. A direct
candidate-first trial likewise lacked a successful baseline. Packet headers
confirmed the mismatch. Used the bridge IP as the stable synthetic backend in
the counted trial, without changing production or flushing any flow table.

One run at 192.0.2.74: legacy to candidate retained each client outer port and
TCP connection. Largest inter-response gaps: WG 0.98 s, AWG 1.81 s. Verified
inner ping, changed each client to a fresh outer port on the candidate and
verified inner ping again before rollback. Returning to legacy, those now-fixed
ports had no TCP echo for 66.59 / 66.56 s, and inner ping failed on both. A
deliberate move to previously unused client ports restored both inner pings.
The original TCP connections eventually resumed without reconnect: full
last-to-next echo gaps 106.98 / 106.94 s (includes waiting before intervention;
not a predicted recovery deadline). An extra rebind back to previously used
ports had no TCP echoes in the following 12 s; not counted as recovery.

Conclusion: fresh-port reachability does not satisfy the 60 s requirement for
existing encrypted clients. No public trial on this evidence. Destroyed fixture
peers/processes, namespace, test files and stopped the VM. No panel write or
production change. No change to the private web TLS result above.

## Fixed UDP listener, alternating internal paths (isolated Lima)

Source baseline `0e5dc2a6da7197f68d11bebdbde624731c176e35`. One loopback
UDP frontend socket per trial remained bound for all six transitions. Two
alternating relay workers each retained a distinct upstream UDP socket per
client tuple, to one unchanged encrypted backend in another network namespace.
Synthetic keys only. One numbered inner TCP echo stream never reconnected;
its peer kept the same outer port. Each transition also introduced a previously
unused peer with a distinct key, port and inner address. Plain and obfuscated
modes used the pinned userspace implementation. Echo interval 80 ms.

| Mode | Maximum inter-response gaps, forward/return repeated three times (s) | Fresh process start to first inner echo and exit (s) |
|---|---|---|
| WG | .086/.086, .089/.086, .090/.087 | .065–.066 |
| AWG | .086/.087, .086/.087, .086/.086 | .032–.066 |

Initial fixture failures (UAPI directory, namespace setup, fresh-client exit)
excluded. Removed fixture namespaces, processes and VM files and stopped the VM.
These are local worker queues in one process, not Kubernetes relay deployments,
not separate WAN paths and not a migration of the existing eight socket owners.
They support changing the internal path behind a stable owner, **not** transferring
public hostPorts or promising this bound in production. No production action.

## First public socket replacement: hostNetwork-to-hostNetwork control

Disposable single-node k3s v1.36.5, inputs `f1d8515e6`. Rendered the eight
protocol/port pairs and substituted a documentation-range fixture address.
Both echo Pods bound the exact same IP directly, without CNI hostPort rules.
Deleted the old Pod before creating the next. A separate network namespace
sent nonces; all eight fresh probes returned the expected new owner's label
and nonce after every transition. All eight on the adjacent IP stayed closed.
Rebinding the same three UDP client ports before and after each transition
returned the new owner's response without conntrack intervention. Elapsed
before/after fixed-probe brackets (seconds), three forward/return pairs:
3.44/3.57, 3.56/3.65, 3.73/3.73. These include client invocation and Pod
replacement; they are not persistent encrypted TCP stream gaps. This is a
potential stable frontend bootstrap, not the existing hostPort chart or an
approved production revision. Namespace deletion timed out; removed the
witness network namespace and stopped the isolated VM. No production changes.

## Encrypted first replacement on k3s

Single-node Lima k3s, no production routes. Two separately created hostNetwork
Pod identities bound the same documentation-range IP and protocol-specific UDP
port in turn (32085 WG, 32086 AWG). Both ran the same synthetic per-peer UDP
forwarder; each replacement lost its forwarding sockets. Encrypted backend and
clients used synthetic keys. One continuously numbered TCP echo stream kept
its original connection and client port throughout each protocol trial. Each
transition also used an independent new peer/port for a fresh inner connection.
No flow edits, reconnect logic or simultaneous public owners.

| Mode | Largest inter-echo gaps in three forward/return pairs (seconds) | Start of handoff through successful fresh peer echo and exit |
|---|---|---|
| WG | 0.493/1.746, 1.738/0.937, 1.746/1.751 | 7.375–8.046 s |
| AWG | 0.921/0.910, 1.761/1.765, 1.756/1.753 | 7.828–8.085 s |

Fresh measurement includes old Pod deletion, replacement creation, and a new
client process; not just handshake latency. Both persistent processes were
still running after their last measured echo. Broken pipe at teardown occurred
after their observers exited. Fixture namespace deleted, temporary peers and
VM files removed, VM stopped. This tests real Pod replacement and encrypted
payload, not the production Xray image, cross-site WAN, TCP/443, Argo order,
or an approved rollout/rollback revision.

### New TCP admission without stopping the old process: rejected trial

In two isolated Lima Linux network namespaces connected by a veth, the old TCP
and UDP listeners stayed on 443, with a second TCP listener on 8443. Numbered
payloads identified the backend without relying on process readiness. Redirecting
incoming TCP/443 to the candidate with a PREROUTING REDIRECT produced a reset
on the first old connection probe after insertion. A repeated trial with a SYN-
only rule kept the old TCP stream, fixed UDP socket and new candidate TCP probes
working for ten rounds, but an independently retained candidate TCP connection
reset on the first round after rule removal (round 21). Kernel 6.12.115, iptables
1.8.11 nf_tables; no production firewall change, no global conntrack flush.
This does not identify the kernel cause or test encrypted peers. Do not prescribe
rule insertion/removal as a hitless handoff or rollback. The fixture namespaces
were removed and the Lima VM stopped.
