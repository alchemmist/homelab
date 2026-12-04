# Moscow private relay rehearsal

Bare chart defaults render only the existing host-network Deployment. The
production Application enables `podRehearsal`, which renders a second Pod on socrat-4 and a ClusterIP Service
`vpn-transit.vpn-transit.svc`. The Service selects only that Pod. Its config
contains fixed destinations, not client profiles. It must not mount the host
configuration or request host sockets. No change to DNS, NL ACLs, the public
port owner or the native watchdog is part of this stage.

Review the opt-in render offline with `helm template vpn-transit charts/vpn-transit
-n vpn-transit --set podRehearsal=true` (one command). Do not enable it until
socrat-4 has capacity for both replicas and the private Moscow Traefik, the
local relay image is available, and NetworkPolicy enforcement is confirmed.
The future private Traefik Pod must match both selectors in the policy.
Observe the source address at NL and verify authenticated TCP **and UDP** via
the private path; a successful connect probe is not acceptance. Do not widen
NL ACLs if Pod egress identity differs. Keep the old path throughout rehearsal.

The config is immutable. Before changing a deployed rehearsal config, retire
the rehearsal resources explicitly and verify their deletion: the production
Application does not automatically prune. Never delete the legacy Deployment
as part of rehearsal cleanup. Public port handover is a separate fenced window.

## Prepare the public owner's release and return (offline only)

The Application keeps `legacyPortOwner: serving` via chart defaults. In a future
approved handoff, `legacyPortOwner: parked` declares **zero replicas on the old
host-network Deployment only**; the Pod-network relay must still have one replica.
Do not use the shared `replicas: 0`, delete a Deployment, or rely on prune.
Parking is a desired state, not proof that the node has released any sockets.

Before allowing this change in GitOps: verify authenticated profiles on the
private path, prepare and review both Applications' rollback revisions, fence
the native watchdog and automated reconciliation (including parent and in-flight
syncs) as specified in the [handoff plan](../../docs/plans/independent-public-ingress.md).
Confirm the private Service has a Ready endpoint. With the old owner parked, wait
for its Pod to terminate; verify TCP 80/443/32053/32083/32084 and UDP
443/32085/32086 are free before enabling a new host-level listener. The chart
neither performs these checks nor activates a public Traefik.

Rollback keeps the Pod-network relay available: first stop the new public
listener, confirm its ports are free, then restore `legacyPortOwner: serving`
with one replica. Verify old socket ownership and real client traffic before
restoring reconciliation and watchdog policy. Never run two public owners at once.

Server admission rehearsal (2026-12-03 UTC, chart inputs `fd0e17b1f`): the
Socrat API accepted **dry-run only** patches for the old owner's replicas 1→0
and the private controller's container port list. Each JSON patch tested both
resourceVersion and the existing field; the pod-network relay was not a patch
target. A separate server-side dry-run Pod CREATE from the admitted controller
template retained exactly eight hostPort bindings on 91.189.82.238: TCP
80/443/32053/32083/32084 and UDP 443/32085/32086. No witness CIDR was added.
After each rehearsal, the live Deployment spec and resourceVersion were unchanged
(vpn-transit generation 14, traefik-moscow generation 2; each desired/Ready 1).
This only tests API admission, not Argo's apply method, scheduling, CNI forwarding,
socket release, watchdog fencing, public clients, outage duration or rollback.
It does not authorize applying the patches; the old owner remained serving.

Disposable k3s v1.36.5 CNI rollback rehearsal (2026-12-03 UTC): used separate
hostNetwork and Pod-network marker processes in sequence, not production relay
images. Read the eight hostPort/containerPort/protocol tuples from the Moscow
chart; substituted the local test address `192.0.2.44` only. A separate Linux
network namespace reached the VM through a veth (not node loopback or a
port-forward). Each new TCP/UDP exchange required the correct owner and fresh
nonce in the reply. All eight agreed in each phase: absent → legacy → absent →
candidate → absent → legacy. The second local address `192.0.2.45` never
answered on any of the eight. This covers CNI destination-address selection,
port translation and fresh wire return after deleting the candidate Pod. It
does not test production scheduling, VPN payload/authentication, ongoing UDP
flows, watchdog, Argo or outage duration. Removed Pods, fixture namespace and
veth namespace; stopped the VM. No changes to Moscow or the operator network.

**Rollback caveat for UDP clients that retain their source port.** Two local
repetitions using the same marker setup kept the source and destination IPs,
UDP ports and protocol fixed across samples (fresh nonce; socket rebound to
the same source port). On 443/32085/32086 the legacy tuples reached the new
candidate, but after deleting the candidate and restoring the legacy owner,
all three candidate-used tuples failed five consecutive samples over >11 s
while fresh tuples reached legacy. In the second run a different fixed source
port succeeded immediately on all three. After 128 s without traffic on the
affected tuples, both earlier source-port sets reached legacy on all three.
VM UDP conntrack timeout/stream settings were 30/120 s; the observations are
consistent with stale NAT state, not a measured expiry deadline or proof of
production behavior. No conntrack table was flushed and no sysctl changed.

For the real window, keep the same authorized synthetic client endpoint across
rollback **as well as** a fresh-tuple control. Check actual tunnel payload, not
socket presence or the fresh control alone. Record rebind/reconnect separately
from transparent recovery; do not promise a 128 s bound or flush shared state.
The local namespace, Pods and veth were removed and VM stopped after each run.

Follow-up isolated causality check: for each fixed client tuple, conntrack
showed exactly one UDP entry whose reply source was the candidate Pod IP,
with reply ports 8443, 32085 and 32086 respectively. All three still named
that Pod **after** it was deleted and the fresh control reached legacy. In the
disposable VM only, removed one fixture entry at a time, checking its original
five-tuple and retired reply endpoint. Only the corresponding fixed tuple
recovered on each next sample (32085 → 32086 → 443); each replacement entry
had the legacy test address and port as reply source. The independent fresh
control kept working throughout. This identifies retained DNAT state as causal
in this CNI fixture, not a production diagnosis, cleanup command or permission
to inspect or flush other clients' flows. Namespace/Pods/veth removed; VM stopped.

Read-only Moscow comparison: socrat-4 reported k3s v1.36.5+k3s1 and UDP
conntrack timeouts 30/120 s, matching the VM values. Its kernel was Debian
6.12.118+deb13-amd64 and the iptables client reported nf_tables. The active
CNI conflist was not visible to the unprivileged reader. Matching timeouts and
k3s version alone do not prove identical hostPort handling. No production
flows were read, removed or generated by this comparison.

### Moscow window operator sequence (not a standing authorization)

1. Record the current Git revision, live desired specs and sync policies of
   `argocd/root`, `vpn-transit` and `traefik-moscow`. The children track `main`;
   a Git SHA alone cannot restore their live state. Root manages the child
   Application definitions. Do not pause all cluster reconciliation or sync root.
   Prefer a reviewed, targeted Git change to the **two child definitions**
   disabling their auto-sync while leaving their workloads unchanged. Wait for
   root to reconcile that change and verify both live policies, no pending
   `.operation`, and no Running/Terminating operation on parent or children.
   Freeze other writes to these definitions for the window. Drift or another
   operation invalidates the checkpoint. An auto-sync fence does not block a
   human manual sync.
2. Check both management paths, ready private endpoints, absence of ACME
   Challenges, and old authenticated service. Prepare fresh per-inbound test
   profiles: the December private proof clients were revoked. Establish the
   old public baseline including fixed outer source ports and fresh controls.
   Set an operator-owned rollback deadline before the first disruptive step.
3. Follow the [watchdog maintenance procedure](../../docs/network/vpn-egress/watchdog.md):
   record initial timer states, coordinate the two sites, stop affected timers
   only for the approved window and drain any running oneshots. Verify no active
   transfer, coordinator claim or fallback owner. Do not clear latches, revoke
   cluster permits or stop K3s. If fencing cannot be verified, keep the old owner.
4. Perform the release/claim gates above one at a time. Never sync a revision
   containing both ownership transitions as one operation. Abort on ambiguous
   port ownership, lost management, unexpected reconciliation, or failed client
   controls. Check the external marker body and real tunnel payloads; a Ready
   Pod or HTTPS redirect is not the public acceptance test.
5. On rollback withdraw the candidate bindings first, independently verify
   release, then restore the old owner. Verify old authenticated TCP plus both
   UDP payloads (fixed and fresh tuples) and a surviving unaffected service.
   If fixed tuples fail, record degraded continuity; do not flush conntrack.
   Align Git with the verified serving state before restoring child policies.
   Restore the previously active timers and verify their next tick, ownership
   and client traffic. Revoke test peers, remove files and record residuals.

Direct-socket alternative: `charts/traefik-moscow` also renders a separate,
file-only `moscow-direct-owner`. Its default `directOwner: disabled` changes
nothing. `parked` retains the Deployment at zero (no reliance on pruning);
`mesh` uses the rehearsed high mesh ports; `public` is an admission-tested
candidate only. Never set `public` until both controllers/watchdogs are fenced,
the old owner is parked, CNI and real sockets are released, independent cold
recovery is ready and the planned rollback is pre-positioned. The direct front
needs no API token, Secret watch or other host capability except binding low
ports in public mode. It is not selected by the private controller Service.
`direct_sockets.py mesh|public POD_UID` checks exact socket inodes against the
pinned running CRI process in the host network namespace. A read-only pass
neither releases a prior owner nor proves the authenticated data path. Do not
use CNI sandbox withdrawal logic as a direct-owner watchdog implementation.
