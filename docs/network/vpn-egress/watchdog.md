# VPN watchdog: ownership, recovery and operations

Use this runbook for the production client path **client → Moscow relay (`socrat-4`) → NL backend (`socrat-2`) → internet**. Each node can serve its part from Kubernetes or from native systemd units. The two nodes need not be in the same mode. A timer starts a short-lived controller; it is not an in-cluster operator. The design prioritizes keeping a working VPN owner over making a Kubernetes dashboard green.

## Hosts and trust boundaries

| Host | Role | What failure means |
|---|---|---|
| `socrat-2` | K3s server/etcd voter; `x-ui` and `traefik-edge`, or native 3x-ui and Caddy | Losing the backend breaks the public tunnel. Fencing K3s stops other pods on this VPS and removes its etcd vote. |
| `socrat-4` | K3s worker; production `vpn-transit` relay, or native Xray relay | Losing the frontend breaks client access even when NL is healthy. The rehearsal pod is not a production owner. DNS and management relays are separate and must not be restarted as part of VPN recovery. |
| `socrat-0` | Optional external client, not a user-traffic hop | An unreachable client cannot confirm health; this alone is not evidence to stop a working VPN. The host has separate cluster/quorum responsibilities. |
| `socrat-1` | Required shared coordinator for coordinated **returns**; separate from the external client | A busy or unavailable coordinator defers return. Existing traffic does not traverse it. Do not create a second independent lock. |

With voters 0/1/2, two votes are required. If `socrat-2` is native and either home voter is down, native VPN may still serve while Kubernetes cannot make progress. See [K3s HA](../../platform/kubernetes/k3s-ha.md). A healthy API is neither a tunnel test nor proof of datastore recovery.

## From Kubernetes to native service

**Backend.** After boot grace (default 180 s), four consecutive *fencing-eligible* samples and two confirmation checks are required by default. Eligibility requires all of: failure of the workload TCP port (default 32087), failure of the local TLS/WebSocket probe, inactive/failed K3s, and no surviving Kubernetes Xray/x-ui process detected. A TLS timeout alone is recorded but does not count. An active or starting K3s is allowed to repair its pod; a hung but nominally active service can therefore require operator diagnosis. The controller checks recovery assets and the database, persists the native latch, fences K3s and its residual workloads, then starts native 3x-ui and Caddy. Both modes use the same live database: never allow two writers.

**NL first-start exception.** Only the server timer on `socrat-2` may opt in
with `HOMELAB_NL_BOOT_RECOVERY=socrat-2`. The classic coordinated warm-return
controller can count a failed sample after five continuous monotonic minutes
in the first K3s `activating/start` attempt (or a new attempt that has also
waited five minutes without ever reaching active this boot). Any configured
listener blocks the exception. Both path failures, the surviving-process veto,
the existing consecutive samples, confirmations, preflight, latch, full fence
and native guard still apply. Running, previously active, restarting and
interlocked owners do not get this exception. The five minutes are not a
recovery deadline. This deliberately prioritizes VPN availability over the
unavailable third vote; keep both surviving voters online. Do not copy the
setting to Moscow or use it to bypass the coordinated warm return.

**Moscow relay.** After four failed data-path samples the controller tests the upstream path directly from Moscow over the mesh. If upstream or the mesh path also fails, it records the diagnosis rather than fencing the worker. The controller acts locally only when upstream is healthy but the local path still fails: it can stop the worker agent, terminate verified production relay processes, check that the public TCP/UDP ports are free, and start the native relay. Unknown port ownership blocks activation. API loss alone does not qualify. The external witness and shared return lock are not prerequisites for emergency local activation.

## From native service back to Kubernetes

1. **Wait, while serving.** Warm return is opt-in. Healthy native fallback must pass a 30-minute cooldown. On NL the window is tied to the boot and active-marker generation; a deferred preflight may be checked again by the next tick after expiry. Moscow records a retry time before attempting, so a deferred automatic attempt waits another window. `native-primary` on Moscow is an explicit operator mode, not ordinary fallback.
2. **Obtain exclusive ownership of the transition.** Both controllers use a dedicated SSH key with a forced command on `socrat-1`. The coordinator takes a local `flock`, creates and fsyncs `transition.claim`, and only then acknowledges `LOCKED`. Explicit `COMMIT` or `ABORT` releases the durable claim. EOF, crash or an ambiguous disconnect does not. This serializes coordinated returns; it is not a distributed lock around every local health probe or emergency activation.
3. **Prepare without stopping native traffic.** Check load (one-minute load no higher than CPU count), free disk (at least 2 GiB) and available memory (NL 512 MiB, Moscow 256 MiB). NL checks the API and guarded workload specs, starts K3s, waits for node readiness and guarded containers. Moscow checks the upstream path, starts the worker under its same-boot warm-up exception, and verifies the waiting process against the installed relay-gate executable. Catching up etcd can take minutes. A pod can look ready because a host-network probe sees the native listener: readiness alone is not acceptance.
4. **Transfer.** Stop native services, verify release, then publish the local permit. On NL it admits the image entrypoints of 3x-ui and Traefik. On Moscow the gate execs Xray in the serving container. Verify local data path and external confirmation when available. Native units must no longer own the ports. Persist acceptance and release the coordinator claim. If acceptance fails, withdraw permission, fence the cluster runtime and recover native ownership. Do not manually start a second writer to speed this up.

This is **not** live session migration. A client may need to reconnect. Neither a two-second outage bound nor end-to-end UDP acceptance follows from a successful fresh Trojan connection. Probe deadlines are not downtime guarantees.

## Optional external validation

`socrat-0` uses a dedicated 3x-ui identity, `socrat-0-watchdog-trojan`, in group `Socrat`. The forced-command witness starts a private Xray client and requests HTTPS through the public Trojan/TLS/WebSocket tunnel. The deployment used a 90-day expiry and 1 GiB quota: check the expiry, traffic used and configured limit in the 3x-ui panel under the `Socrat` group on the `socrat-0-watchdog-trojan` client record. Renew the technical identity before exhaustion. Never substitute a human subscription. SSH authentication for invoking the witness is separate from its VPN credential and from the coordinator keys.

A successful authenticated invocation is required for coordinated return acceptance. A missing probe executable or SSH transport exit 255 is recorded as unavailable: it is neither a failed VPN tunnel nor permission to transfer ownership. A reachable witness reporting tunnel failure rejects acceptance. Other errors (including timeouts) are not blanket-ignored. Check SSH identity, certificate validity, client expiry/quota, public ingress and the HTTPS destination before blaming one node. The public test traverses both nodes and cannot by itself localize a fault.

## Read-only inspection

Run the matching commands on each host; use the explicit Kubernetes context from an operator workstation:

```sh
# socrat-2
sudo homelab-watchdog server status
systemctl is-active k3s homelab-vpn-primary homelab-vpn-caddy
systemctl list-timers homelab-vpn-watchdog.timer
journalctl -u homelab-vpn-watchdog.service -n 30 --no-pager

# socrat-4
sudo homelab-watchdog relay status
systemctl is-active k3s-agent homelab-vpn-transit-native
systemctl list-timers homelab-vpn-transit-watchdog.timer
journalctl -u homelab-vpn-transit-watchdog.service -n 30 --no-pager

# Either controller: fresh, authenticated data-path check; exit 0 means success.
sudo /usr/local/sbin/homelab-vpn-external-probe

# Operator workstation
kubectl --context Socrat get nodes socrat-2 socrat-4
kubectl --context Socrat -n x-ui get pods -o wide
kubectl --context Socrat -n traefik-edge get pods -o wide
kubectl --context Socrat -n vpn-transit get pods -o wide
```

A oneshot service normally becomes inactive after success: inspect `systemctl show UNIT.service -p Result` and the **timer**, not just whether the oneshot is running. `tick`, `activate`, `failback` and starting the watchdog oneshot are **not** read-only checks.

| Evidence | Backend (`socrat-2`) | Moscow (`socrat-4`) |
|---|---|---|
| Configuration | `/etc/homelab-vpn-failover/config.json` | `/etc/homelab-vpn-transit/failover.json` |
| Local state | `/var/lib/homelab-vpn-failover/`: `active`, `warming`, `return-window.json`, `last_failure.json` | `/var/lib/homelab-vpn-transit/relay-failover/`: `state.json`, `fallback.active`, timestamped receipts |
| Cluster permission | `/var/lib/homelab-vpn-owner/cluster` | `/var/lib/homelab-vpn-transit/port-owner/cluster` |
| Restart scope | `k3s.service` on the VPS; not a worker-only agent | `k3s-agent.service` on Moscow; not the DNS or management units |

## When recovery does not finish

- **Working native service, node NotReady:** first verify the tunnel, then the latch, cooldown, resources, upstream/API, guarded pod spec and coordinator. Do not reboot or delete the latch just to clear NotReady.
- **Persistent claim on `socrat-1`:** `/var/lib/homelab-vpn-witness/transition.claim` is a safety hold, not a stale PID file. Identify the owner and inspect **both** nodes' timers, running transactions, markers, actual listeners, serving runtime and tunnel. Exclude any in-flight transfer and collect receipts before operator reconciliation. Never automate claim deletion by age or switch to the obsolete EOF-only protocol.
- **Interrupted warm-up:** preserve the serving path. Check the local transaction state and watchdog journal before retrying. If the pod, native service and port evidence disagree, stop making ownership changes. Preserve the database, backups, WG routes and operator access.
- **Maintenance:** stop only the relevant timer and wait for its in-flight service/transaction to finish; stopping a timer does not cancel an executing oneshot. Restore that timer after maintenance. The backend `inhibit` marker is not a general two-node maintenance lock. The backend's legacy manual `failback` stops native services **before** starting K3s; it is not a shortcut to exercise the coordinated warm return.

## Source, installation and acceptance

The canonical standalone distribution is [tools/watchdog](../../../tools/watchdog/README.md): `runtime/server.py`, `relay.py`, `witness.py`, `coordinator.py`, the SSH wrapper, Go relay gate and systemd drop-ins. Follow its detached install/test instructions. No checkout or Ansible is needed to execute the installed CLI. `make install` alone does not provision keys, VPN assets, gates, timer policy or host configuration. Do not run two schedulers. Ansible compatibility paths are not independent implementations. Check effective units with `systemctl cat` and the installed entrypoint with `readlink -f /usr/local/bin/homelab-watchdog`; a Git merge is not a live upgrade.

For a planned change: preserve configs and state privately; verify a single owner and a baseline tunnel; test both controllers and the detached CLI; roll out compatible coordinator/clients together; verify actual gated workloads before enabling automated returns. After handoff require the expected mode, correct single owner, working timer, released global claim and fresh end-to-end tunnel. See [backend recovery assets and historical evidence](vpn-failover.md), [Moscow incident](../../records/incidents/moscow-relay-recovery-20261112.md) and [transport topology](vpn-hardening.md). Historical live transitions demonstrated new connections in each mode, not continuity of existing sessions, automatic timing under all faults or full-site disaster recovery.

`cluster_public_owner: traefik-direct` is a distinct, opt-in Moscow cold-owner
policy. It requires persistent coordination, `warm_return_enabled` and
`verify_cni_release` just like the CNI alternative; legacy configuration is
unchanged. For direct ownership the CNI result must be **released even while
serving**. Claim instead comes from the unique ready `moscow-direct-owner`
CRI sandbox, its single container, the pinned image and exact host socket
inodes. Public VPN SNI is checked between two claims for the same sandbox.
After fencing the agent, only EADDRINUSE and re-verification of the same ID
permit stopping that specific sandbox. Any other bind error, changed identity,
unknown NAT or incomplete release blocks native start. Agent return is cold
under the persistent coordinator; verify the same sandbox again after the
external VPN control and before clearing the marker. Never set direct owner
policy while the legacy public owner is serving.

In public direct mode **two different startup permits** exist under `port-owner/`:
`cluster` admits the old Xray and `direct` admits only the pinned Traefik
bootstrap when `cluster` is absent. Never grant both. Removing a permit does
not terminate an existing process. Retain the independent UID, CRI sandbox,
CNI release, socket and authenticated wire gates. Cold return grants `direct`
only under the existing coordinator after native release. A failed return
revokes that permit before recording inspection-required state. Native fallback
also verifies the captured direct sandbox and any possible replacement are no
longer Ready before attempting to start native.

The public bootstrap is `tools/watchdog/direct-gate/main.c`, built statically
on Linux. With a 1024 unprivileged-port threshold, asking containerd for only
NET_BIND_SERVICE on a non-root exec did **not** make it effective. Instead this
small, single-threaded bootstrap binds only the compiled IPs/ports under an
exclusive permit, drops supplementary groups and all three UID/GID identities,
clears capabilities, and execs the fixed controller with named socket activation
FDs. No configuration argument can select a different socket or binary. Only
the bootstrap has NET_BIND_SERVICE/SETUID/SETGID; verify UID/GID 65532, empty
groups, zero effective/permitted/inheritable/ambient caps and NoNewPrivs on
the serving Traefik PID. No change to host sysctls or application permissions.

For an intentional public **round trip**, pre-position both rollback executors
before removing the Xray permit. `ansible/scripts/moscow-direct-rollback.py`
captures the exact live template hashes and Deployment UIDs; its HOME rollback
checks both child fences and CAS-scales only the reviewed templates. It waits
for observed zero and actual direct Pod absence before requesting gated Xray.
`moscow-direct-permits.py` is the complementary root-only Moscow operation
under the normal watchdog lock. Its unique transaction records the original
permit and a monotonic expiry tied to the boot ID. On rollback it first revokes
direct, then checks CRI, fresh binds and both NAT implementations before it
restores that original Xray permit. Neither helper establishes authenticated
service; require independent external controls and reconciliation afterwards.
Do not treat a timer as armed until verified by systemd on its own host. If
using the explicit early rollback flag, it can only shorten the window.

### Direct Moscow activation policy

In steady-state direct mode the failure counter samples Moscow's own public
TCP/443 TLS/WebSocket route, not CRI ownership, API health, HOME witness or
ancillary TCP ports. After the failure window, require a fresh connection
refusal on the public listener and a successful direct upstream control before
requesting fenced activation. Timeout or ambiguous TLS/application failure is
not permission to interrupt other protocols. A successful upgrade is transport
evidence, not a subscriber tunnel receipt. Transition ownership checks and the
independent authenticated return gate remain mandatory. NL separately requires
both local workload listener and VPN handshake failures, absent self-repair and
confirmation; unavailable HOME evidence does not increment its counter.
Neither policy authorizes making the supervised k3s unit an etcd voter: first
separate VPN port withdrawal from stopping the k3s server process.

### NL writer interlock (uncommissioned; defaults off)

`writerInterlock` (Helm) and `vpn_failover_writer_interlock` (host) are a
paired maintenance migration, not independent rollout toggles. The old writer
never acquired this lock: success of `flock` alone cannot authorize adoption.
Do not enable on a live owner or replace `writer.lock` to resolve contention.

Before either side is admitted, retain the existing full fence, arrange the
maintenance window and rollback, inhibit automated starts on both sides, drain
the old owner, verify service/cgroup termination and database inode idleness.
Hold admission closed across staging both launch paths. Provision the reviewed
static launcher and one stable root-owned regular file (0444, one link);
record launcher SHA-256, filesystem device and inode independently for host
validation. Neither the chart nor role creates the lock. Inspect rendered and
installed commands, mount identities, and every automatic restart path before
admitting exactly one owner. Validate the running x-ui holds both inodes,
then require authenticated VPN acceptance. On ambiguity stay fenced; never
roll one side back to direct exec while the other can still start. Existing
whole-K3s fencing remains mandatory even with these options enabled.

In the candidate Moscow timer, `failures` measures failed path samples;
`direct_refusals` counts only consecutive ECONNREFUSED at the actual public
TCP/443 connect stage. HTTP 403, TLS errors and timeouts cannot build fencing
credit. The old counter is not adopted across upgrade. A failed exact ownership
precheck records `withdrawal-deferred-owner-unverified` once per hold and leaves
the worker, marker and permits unchanged. The hold is evidence, not a bypass.

The optional `observe_direct_exit: true` observer, off by default, records a
positive same-boot serving identity at most once per minute on healthy direct
ticks. On an ownership hold `previous_owner_exit` distinguishes a confirmed
terminal CRI record from missing/unverified evidence. This field is diagnostic
only: a dead old container says nothing about a waiting or newly serving
replacement. Observer failure cannot add credit to `direct_refusals`.

NL partial commissioning: the inactive primary has the drop-in recorded in
`ansible/files/nl-writer-commissioning/20-writer-interlock.conf`. It adds the
verified DB-idle prestart without clearing the original full-fence prestart,
and executes the lifetime gate with the commissioned read-only bind paths.
Its prestart references a root-owned pinned release: do not clean this release
or enable the role's final interlock independently. The watchdog timer was
paused around the unit installation only and resumed after verifying the same
Pod process and K3s PID. This does not admit native with K3s running. Do not
start this unit to test the installation. Do not roll out the Pod command
until stale replacement denial, local withdrawal and rollback are ready.

The NL activation coordinator uses `/usr/local/sbin/homelab-vpn-fresh-tunnels`
on **socrat-2**, not the separately installed Moscow copy. NL now has its own
0600 Ed25519 key, created on NL; HOME admits that public key only from the
NL mesh address, with `restrict` and the fixed request executable. The client
pins the HOME host key and accepts only `fresh-wg-awg-ok`. Invoking the actual
installed NL client verified both fresh HOME-to-Moscow tunnels with NL HTTPS
egress on the unchanged Kubernetes owner. This is a prerequisite for native
acceptance, not a handshake after ownership transfer. Do not copy the Moscow
identity, allow root SSH, or infer ownership from this return code alone.

NL writer-only withdrawals must not unlink the legacy `cluster` file: it also
controls the public Traefik entry and the staged TLS reader's health check.
The interlocked writer template additionally waits for `writer-cluster` in
the same read-only directory. This second permit applies only to x-ui. Do not
create it as an installation side effect or infer a grant from its absence.
It is an admission signal, not the lifetime flock or coordinator. Existing
ungated Pods ignore it and must be positively retired before native starts.

First migration: a closed permit (`writer-cluster.held`, NL `2049:140386`)
was created exclusively by `ansible/scripts/nl-prepare-held-writer-permit.py`.
No open `writer-cluster` grant exists. The legacy Pod still owns the live DB;
the legacy and staged executable SHA-256 matched. The held file is not proof
of old-owner exit. Do not remove/recreate it or use the ordinary native-to-Pod
return as the initial grant. A Git change enabling the interlock on the existing
Recreate Deployment alone would take down the old Pod before the gated Pod
can pass readiness. Stage an exact retirement and bounded recovery executor
before changing that Deployment. Never withdraw the shared Traefik signal.

The first granted Pod must be accepted as the exact waiter (UID, CRI ID,
PID, process start) with unchanged database and lifetime-lock identity on
both sides of the installed dual-tunnel probe. Its timeout is capped by the
remaining decision margin; no second grant on a timeout or changed identity.
Live NL Pod API inspection shows real scheduler host-port reservations on
18082/12096/32087, node selector socrat-2, and 30 s termination grace. A
RollingUpdate surge of the unchanged Pod cannot pre-schedule a replacement
there while the original still occupies those ports. Do not count unscheduled
Pods as rollback capacity or infer a 60 s WAN bound from readiness alone.

First migration Argo maintenance hold: the parent-owned `x-ui` Application is
pinned to the full serving revision beginning `3a25b67e6`, with **no**
automated sync. The parent still reconciles the Application definition; the
child will not automatically roll its Deployment on new main commits. The
observed serving Deployment generation was 64, one Ready replica, unchanged
Pod UID and zero container restarts. `charts/x-ui/values-first-writer.yaml`
is an opt-in commissioning input, not selected by the live Application.
Keep the hold until explicit reconciliation and wire receipts agree with the
intended owner. Do not manually sync the pinned old template after granting
the replacement. Recovery must keep native fenced, deny stale templates, and
target only the reviewed Deployment revision. Restore normal Git tracking and
automated policy explicitly after acceptance (or cancellation before transfer).

NL exec-time admission, partial isolated test on socrat-2: systemd serializes
`BindReadOnlyPaths` with an explicit `:rbind` suffix. Normalize only that
suffix without dropping either path check. With synthetic retirement evidence,
the temporary service reached the exec authorization, but its synthetic binary
under `/run` could not execute (permission denied); the PID disappeared and
the controller refused ownership. A subsequent fixture with a separately bound
executable did not pass unit commissioning before start. Neither test is a
successful end-to-end handoff. No production Pod, permit or database used.

Follow-up: the original fixture name remained failed (`Result=exit-code`)
after removal, not a clean inactive unit. A new uniquely named service and
private executable `/var/tmp` root completed the controller-to-systemd test:
SO_PEERCRED, MainPID/start, pinned gate and exclusive flock before EXEC;
same process, synthetic DB descriptor and lifetime flock after EXEC. The
service and root were removed. The coordinator liveness and old Pod retirement
inputs were fixtures, not a production ownership claim.

Installed the separate static `homelab-vpn-workload-primary.service` on NL;
the legacy fenced service and watchdog do not reference or start it. The
controller requires the legacy unit masked before commissioning an actual
workload start. No boot target, automatic restart or native admission socket
was enabled. This systemd ignored ConditionPathIsSocket: the initial negative
test instead failed at 226/NAMESPACE before executing the launcher. Replaced
that directive with ConditionPathExists; a missing socket now skips the unit
(ConditionResult=no, inactive, MainPID=0). The mandatory socket bind and the
launcher's lock/peer protocol still apply; existence is not an exec grant.

Commissioning on NL: the legacy unit is a real fragment in `/etc/systemd/system`,
not a vendor unit that can simply be overlaid with `systemctl mask`. Under the
watchdog mutex with its timer paused, exchanged the checksum- and inode-pinned
inactive legacy fragment with a `/dev/null` symlink via `RENAME_EXCHANGE`,
fsynced the directory, and verified masked LoadState and UnitFileState. Restored
the exact inode and gated ExecStart, confirmed both native units inactive, same
Pod and K3s PID, then resumed the timer. The hold was not left in place. A
broad job-list precheck stopped before any exchange; inspection of the specific
watchdog, writer, caddy and timer Job properties preceded the actual operation.
No workload withdrawal or permit publication occurred.

First migration fence applied: one selective Argo operation, at the pinned
candidate revision, reconciled only the policy and binding. Held the NL node
transaction mutex and received LOCKED from its configured SSH coordinator.
After Argo Succeeded, server-side Pod creates denied the exact old chart
(`nl-writer-mount-requires-reviewed-gate`) and accepted the exact gated chart.
COMMIT/RELEASED concluded the policy operation only. Deployment generation 64
and the serving Pod UID remained unchanged. While this fence is enforced a
new Pod from the old ReplicaSet cannot be scheduled as a replacement. Do not
leave this maintenance state unattended; cancel to the verified audit policy
if the bounded rollout cannot proceed. No native handoff or voter change.

### NL catch-up budget (16 December 2026)

Six leader-side snapshot transfers to the NL voter took 3,335 seconds in
aggregate. The last transfer took 549 seconds. At 18:17:56 UTC the local
applied index advanced from 60,947,241 to 60,995,871. The leader was already
at 61,004,143 at 18:18:05; the 600-second warm start ended at about 18:18:24.
The 840-second NL start budget leaves about 290 seconds after a similar
transfer while remaining below the observed 15-minute server readiness
failure. The outer oneshot needs 1,140 seconds including rollback margin.
This does not change Raft, network throughput or the retained log window.

On the pinned standalone installation, the local `warm-return-timeout.conf`
overrides the base unit. During idle healthy native fallback only, preserve
private rollback copies and update both the existing JSON start deadline and
that drop-in together. Do not redeploy the whole role over the pinned build.
Verify `TimeoutStartUSec` after daemon-reload, restore the timer and let the
coordinator decide when to return. Never clear a claim or start K3s directly.
Verify native health until ownership transfers. Compare applied indexes on
all three members across multiple samples and check Node readiness. If a
second snapshot starts instead of log catch-up, investigate leader log
availability and transport rather than extending the deadline again. Revert
both settings together only while the controller is idle and fenced.
