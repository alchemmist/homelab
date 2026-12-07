# Isolated voter-preserving socket withdrawal, 2026-12-05

Disposable Lima, K3s v1.36.5+k3s1 with `--cluster-init`, one Ready embedded
etcd voter. No production cluster credentials or subscriber material used.
A host-network BusyBox workload bound a synthetic loopback TCP port only
after its read-only hostPath admission permit existed. Removed permit, stopped
exact CRI sandbox, verified socket release, started native HTTP owner under
systemd and fetched its unique response. Stopped native, verified release,
restored admission, observed a different Ready CRI sandbox and a listener.
All 16 sequential API ConfigMap writes succeeded; final value read back as 16.
K3s MainPID unchanged; node Ready. Stopped transient server and lab VM.

This proves the basic handoff primitive with a live kubelet and embedded etcd,
not the production controller or VPN protocols. Do not promote socrat-4 on this
result. Production acceptance still requires boot-persistent fail-closed grants,
all workload restart paths, exact TCP/UDP ownership, external authentication,
crash recovery at every transition, and on NL exclusive database writer fencing.
The current NL fence stops K3s and traverses Kubernetes processes; it is not
voter-preserving. Do not simply skip its fence() or retarget Moscow's agent
start/stop to k3s.service. Verify offsite quorum and API access separately.

Follow-up NL writer rehearsal: `tools/rehearsals/nl-voter-writer.sh` ran against
fresh single-voter K3s with a Recreate Deployment, read-only host permit and a
synthetic SQLite writer. First revoked the permit and replaced the active pod;
then replaced its held successor again while the native writer was inserting.
The replacement ran but did not open the fixture database; only native rows
advanced. A Kubernetes API write succeeded, remained readable after readmission,
and the server PID was unchanged. After native stop and readmission only cluster
rows advanced. This proves admission on normal replacement, not crash fencing of
an unacknowledged old writer, real 3x-ui identity, or a production failover.

Old-writer follow-up: staged the candidate server controller in the disposable
VM. Revoked admission while leaving the old SQLite writer running. The host
inode check vetoed native startup evidence despite revocation. After acknowledged
pod deletion the same check passed, and the replacement/return exercise passed.
The candidate systemd primary pre-start runs both the original Kubernetes fence
and the new database check; it does not depend on container name, PID namespace
or in-container filename. A missing database or unreadable process table blocks
admission. This check is an additional veto, **not** a lifetime interlock: a
process can close/reopen a database, and a snapshot does not fence future opens.
Do not remove the service fence based on this evidence.

Lifetime writer interlock candidate: `tools/watchdog/writer-gate/main.go`
opens one preprovisioned root-owned inode read-only (no creation or truncation),
requires exclusive nonblocking flock, then execs only the designated entrypoint.
Isolated arm64 containerd trial (`tools/rehearsals/nl-writer-image-lock.sh`):
used the primary chart's pinned multiarch image, an empty fixture directory,
no host network, no production data. Both the shell entrypoint path and native
`/app/x-ui` entrypoint produced a real x-ui process holding **both** the SQLite
inode and lock inode. In both directions a separate contender exited at lock
acquisition. On termination of the owner task and children the lock released.
Also cross-built linux/amd64; did not run that variant. No production chart or
service references the candidate. Keep the existing permit, process fence and
socket/witness checks. Rollout requires pinning one stable, never replaced lock
inode into both roots, verifying all start/restart paths, draining legacy
ungated processes, and checking lock retention on upgrades and reloads. A busy
lock is not authority to terminate a process or replace the lock file.

On an isolated **x86_64** Debian QEMU guest with checksum-verified K3s
v1.36.5+k3s1 and embedded etcd, exercised the pinned image and amd64 gate in
a Recreate Deployment and a real isolated systemd RootDirectory service.
Both mounted the same lock inode read-only and the same synthetic DB writable.
The Deployment survived rollout restart. A competing native start was denied;
after pod withdrawal the native writer held both inodes. Recreating the pod
while native owned the lock failed at the gate. After native stop Kubernetes
reacquired ownership. API write/read succeeded across native ownership, K3s
PID unchanged, /readyz OK. Deleted the disposable VM. This tests the two launch
paths, not the live controller, a new image version, VPN availability or HA.

Legacy conversion negative control (`tools/rehearsals/nl-legacy-writer.sh`):
started the pinned 3x-ui entrypoint without the gate in an isolated Linux VM.
While the real x-ui held the synthetic DB, the proposed file lock was freely
acquirable. The candidate database inode check correctly vetoed admission.
After explicit old-task/children removal (no restarter in this fixture) the
DB check passed. The gated native process then opened that same DB and excluded
a competing flock; the single embedded voter accepted a write with unchanged
server PID. After owner exit the DB and lock were free. This does not model an
asynchronous legacy kubelet/systemd restart and is not live migration authority.

Read-only production baseline (Dec 5): six Ready nodes; APIs advertised at
10.250.0.1, 10.250.0.3, 10.250.0.41 and 192.168.0.23, none on either VPS.
K3s snapshot inventory reports ready local snapshots at 09:00 UTC on nodes
0/1/2; no restore performed. Both VPS route to each other's mesh address via
wg-socrat, which is not an isolated HOME-loss test. NL CLI remains release
48b0fb288, Moscow 16d400b23. Do not equate Git defaults with live releases.

Additional Moscow blocker: in direct mode admission to withdrawal uses the
full `direct_sockets.py public claim-id` check. A missing public TCP/443 socket
can itself make the required full claim unprovable. An inconclusive claim must
not be interpreted as permission to stop the sandbox. A future workload-only
handoff needs separately rehearsed evidence for an already-gone owner, with
replacement admission fenced and all potential competing sockets accounted for;
never relax the full positive claim used for acceptance.

Moscow replacement-admission race: built the opt-in `voter-gate` C target and
ran `tools/rehearsals/moscow-admission-race.py` under isolated Linux mount and
network namespaces. The launcher had seen the permit but was demonstrably
blocked on the admission file (`/proc/locks`). Revocation before unlock made
it exit before its first bind. All nine bind probes succeeded. Re-admission
then delivered all nine FDs to an unprivileged fixture; the admission barrier
released on exec while the public TCP socket remained owned. **Free barrier is
not evidence of a free port.** This is a node-local startup barrier, not a
second return coordinator. The existing worker binary is not rebuilt or changed
by this opt-in build. No production service uses this protocol. A live-voter
controller must verify every eligible launcher uses the pinned barrier inode,
account separately for already-running processes/CRI, portmap release, exact
socket ownership, interrupted transactions and the external authenticated path.

Native socket and tunnel phase: staged `runtime/voter_admission.py` into the
Moscow namespace rehearsal. Its exclusive host barrier fails immediately on
contention or unexpected inode/type/permissions; it never creates or replaces
the file. With direct admission revoked and the queued launcher denied, ran
Xray 26.10.21 extracted from the pinned 3x-ui fixture image. Verified the same
PID owned all five public TCP and three UDP sockets. A fresh synthetic Trojan
CONNECT over TLS with verified localhost SAN and fixture CA fetched a random
origin response; a second fresh credential was rejected. Closed native, then
readmitted the direct gate and verified nine inherited sockets. A real K3s
embedded voter outside the network namespace kept its PID and accepted a
ConfigMap update after the exercise. The origin was bound to a namespace-only
public address, not loopback (Xray correctly rejected a loopback destination).
No route from the fixture to the Internet, production subscriber or private
production key was used. This is native-path evidence in a lab; direct used a
socket-activation fixture, not production Traefik. No WG/AWG payload, real
coordinator return or continuous-session claim follows from the port census.

Real direct executable and UDP witnesses: extended the namespace run to exec
Traefik from the pinned `direct_sockets.py` image, not the FD fixture. A
separate client network namespace established new WireGuard and AmneziaWG
peers and carried an ICMP response through public UDP 32085/32086 in each of
three phases: direct, native, direct. Checked handshake timestamps, synthetic
in-memory keys, a separate internal backend port per protocol. AWG userspace
binary cross-built from the documented pinned 08fe3d33 commit after `go mod
verify`. Before the single direct acceptance probe, used a separate UDP nonce
route as a positive control for dynamic provider readiness. The first attempted
fixture used FD readiness alone and missed the data plane. Native additionally
passed strict TLS/Trojan and wrong-credential controls. Used the real coordinator
`serve` implementation on local pipes: LOCKED under native ownership, COMMIT
and RELEASED only after direct tunnel success. Same K3s PID and successful API
update/read after the exercise. Not a real SSH coordinator session, CRI-driven
withdrawal, unattended watchdog tick, or continuity proof. Production unchanged.

CRI + SSH follow-up: in a disposable single-voter K3s VM rendered the real
Moscow direct Deployment, adapting nodeSelector and route ConfigMap only for
the fixture and using the cached pinned image. Its gate bound the eight public
sockets plus loopback. Used both portmap tables and `direct_sockets.py public
claim-id`, including exact image/process/socket ownership before stopping just
the verified CRI sandbox. The worker remained running. A separate systemd Xray
served a fresh challenge/response over a forwarded TCP path and the API accepted
a ConfigMap write under native ownership. Used the watchdog SSH transport with
strict pinned host key, ephemeral restricted key, no forwarding, loopback-only
sshd and forced coordinator command. Voter readmission stopped only native,
verified release, admitted a different sandbox, repeated wire/ownership checks,
and required COMMIT/RELEASED. The K3s MainPID did not change. This candidate
method is not yet a production tick policy. WG/AWG were verified in the prior
namespace fixture, not in this CRI/SSH test.

Two informative refusals: an executable coordinator script on noexec /run gave
no LOCKED acknowledgement and left native serving (corrected the fixture to
invoke the script via the interpreter, not by changing mount permissions).
During disposable teardown/recreation, rollout Ready coexisted briefly with two
Ready CRI sandboxes. Exact claim verification refused to select either. Never
use Deployment Ready alone as confirmed socket or sandbox ownership. Unknown
post-stop states revoke the grant and retain the transaction for inspection.

Timer trigger negative controls: ran the candidate relay tick via a real systemd
timer in an isolated Linux network namespace. The actual strict TLS probe saw
403s at the public address, a single refusal, another 403, then sustained
refusals while the direct upstream TLS/WebSocket control returned 101. Confirmed
no activation credit for the 403 series, reset after the isolated refusal,
explicit single deferral on four refusals without an exact owner, and clearing
on recovery. No fallback marker or owner transfer. This tests the real timer's
non-destructive decisions, not unattended activation after an owner disappears.

Previous-owner exit evidence (candidate `observe_direct_exit`, default off):
ran the real timer against the pinned direct Deployment on an isolated K3s
voter, with a TLS/WS upstream fixture in another netns. While healthy, recorded
same-boot sandbox ID, pod UID, container ID, process PID/start ticks only after
full socket ownership verification. Revoked the fixture admission permit and
stopped only that container (not the sandbox or K3s). Four TCP refusals and a
healthy upstream produced a durable hold; CRI terminal status matched the image,
container, pod, sandbox and start/finish times; no previous PID/cgroup survived.
The real crictl renders UTC RFC3339Nano timestamps; the parser preserves ns order.
An unchanged node could still accept a ConfigMap write. Kubelet had already
started a **different container in the same sandbox**, waiting on the same host
gate without a permit. After explicit lab readmission, full socket verification
passed with unchanged sandbox ID and a new container ID. A changed sandbox is
therefore sufficient in the prior cold test but is not necessary evidence of a
container replacement. Do not waive identity checks or authorize native start
from exit evidence alone. Missing/garbage-collected CRI records remain unknown.

Same-sandbox coordinated readmission: ran `moscow-cri-coordinated.py
--same-sandbox` on the isolated embedded voter. After the previously observed
Traefik container exited, required the exact replacement in the same pod and
sandbox to be running the pinned launcher behind the closed, mounted host gate.
The verifier requires its calling transaction to hold the exact inode's
exclusive flock (not a pending request, shared lock or another owner's lock).
Verified CRI exit and waiting identity before stopping native, and again before
issuing the grant. After exec, full socket verification and an independent path
sample must identify the same container ID, process start time, PID, pod UID,
sandbox and boot, not merely a matching sandbox name. Same-sandbox mode is
explicit and not enabled by the production timer. Native Xray carried a fresh
HMAC path probe, the API accepted a write under native ownership, K3s retained
its PID, and the fixture SSH coordinator acknowledged release only after the
readmitted path passed. Fault tests deny ambiguous old exit, changed waiter,
PID replacement before and container replacement after the wire check.

Automatic timer cycle (lab only): `runtime/voter_cycle.py` is not dispatched by
any production timer. Its disposable systemd adapter used a real K3s Deployment,
barrier, loopback-only forced-command SSH coordinator, pinned Traefik and native
Xray. The injector added a 24-second replacement startup delay and stopped only
the positively observed serving container. From that point the injector only
observed state and performed an API write. No manual permit removal, failback
command, boot ticket or rewritten timer deadline. Four refusals, upstream TLS/WS
101 and the exact terminal CRI receipt preceded barrier-protected withdrawal.
The independently verified waiting process, release, same-boot marker generation,
native socket PID and HMAC traffic check gated native acceptance. After the lab
12-second cooldown the timer returned via the SSH coordinator; exact same-sandbox
successor carried traffic. On the final run native acceptance was observed at
+52.1s, direct at +68.2s from fault injection; not downtime measurements. K3s
PID unchanged, API write readable, durable claim and marker clear. Runtime
default cooldown is 1800 seconds, not 12. This combined test did not simulate a
real HOME outage or use production accounts. A production entrypoint must pin
unit/gate provenance, prevent all competing start paths and qualify crash/reboot
handling before enabling this policy. Ambiguous intermediate states are held,
not replayed. Precommit witness unavailability is an acknowledged abort only
if native identity, marker, permits and SSH session still agree.

Native start condition and real VM boot: the candidate
`runtime/voter_native_start.py` checks the same-boot transaction generation,
`voter-starting-native` state, closed permits and the transaction PID's exclusive
flock on the commissioned barrier inode. In the isolated Lima VM a persistent,
enabled systemd oneshot with that ExecCondition touched a witness file while the
synthetic starter actually held the lock. Removed that file and SIGKILLed the
starter, preserving its state and marker. Same-boot systemctl start skipped the
witness with condition exit 1. Stopped the fixture K3s service and powered the
VM off/on: boot ID changed, boot activation skipped the witness (exit 1). After
starting the same K3s datastore, CRI showed a running replacement whose process
executable matched the mounted waiting gate inode. No public socket or private
49544 was observed in three samples; API accepted a new ConfigMap. This tests
systemd admission with a sentinel, not a production Xray restart or automatic
service restoration after an ambiguous handoff. The guard is not installed on
either VPS. Earlier timer timing observations predate this guard.

**Commissioning blocker: systemd start condition is only a point-in-time check.**
With the candidate ExecCondition on the real pinned Xray fixture unit, a normal
timer round trip accepted native at +28.8s and direct at +45.2s (API write,
unchanged voter PID, same sandbox with a new container, coordinator released).
In a separate crash run, a disposable ExecStartPre signalled `prestart` and
waited for `continue` in `/run/relay-timer-test`, strictly after ExecCondition.
`moscow-voter-timer-fault.py --interrupt-after-condition` killed the exact
transaction process and verified its exit before releasing that prestart hook.
Systemd then launched real Xray and its PID bound public TCP/443, although the
transaction no longer held the barrier. State remained `voter-starting-native`,
no direct permit, no automatic acceptance, voter API write and PID preserved.
This is not evidence of duplicate owners, nor does the earlier reboot test
exclude this in-flight job. Do not commission the unit. Require an exclusion
mechanism retained by the actual owner across exec and bind, with reciprocal
admission and a return path that cannot deadlock on native's lifetime lock;
rechecking once in another short-lived prestart hook is insufficient.

Opt-in lifetime-owner candidate: the barrier-aware direct launcher can now
inherit an exclusive `serving.lock` outside its socket activation FD range;
`voter_native_exec.py` takes the same lock nonblocking, rechecks transaction
admission and execs only fixed Xray/user.json. The transaction barrier remains
separate (return can acquire it before stopping native). Initial Type=simple
run exposed early systemctl success: the starter dropped authorization before
native exec. Candidate now waits under the barrier for native owner proof. The
isolated voter verified Xray PID, full public sockets and kernel lifetime flock;
API write succeeded. An idle connection blocked the fixture's single-threaded
HMAC responder; return correctly aborted and kept native until the corrected
concurrent responder was running. Subsequent coordinated direct return receipt
and cleared claim observed. Not an uninterrupted unattended full-window pass.
Repeating the exact post-condition SIGKILL with `--interrupt-lifetime` now
vetoed exec, left all sockets released and the direct grant closed; voter PID
unchanged and API write succeeded. Separate explicitly readmitted lab direct
process had full socket proof and held the exact lifetime flock after exec;
competing nonblocking acquisition failed. Production gate builds, services,
settings and host permits unchanged. Deployment needs two-sided inode and image
commissioning, proof on both steady owners and at return, durable admission
and restart exclusion across all paths. A kill after final native admission may
leave an unaccepted but exclusively locked owner: do not infer acceptance or
reopen direct admission from transaction death.

Complete lifetime-lock run without operator assistance after fault injection:
when either lifetime inode pin is configured, `locked-live-receipt` requires the
exact serving PID's exclusive kernel flock on the commissioned host inode and
its identical mount in the container, before and after the full socket proof.
This covers sampling and both exact-process checks around return authentication.
The disposable embedded voter timer accepted native at +28.9s and direct at
+45.1s (12-second lab cooldown); native API write read back, K3s PID unchanged,
new container/same sandbox, no remaining claim or fallback marker. No manual
witness restart, state edit, grant change or coordinator intervention during the
cycle. Read-only negative control after return: altered only the verifier's
in-memory inode pin; same serving PID failed verification, then passed with the
original pin. Not a WAN, external WG/AWG, production upgrade or HA quorum test.

UDP-gated automatic timer cycle: `moscow-voter-udp-stage.sh` adds a backend
namespace and isolated fresh client namespaces to the lifetime-owner voter lab.
Initial direct, native acceptance, native precommit and final direct admission
all passed fresh kernel WireGuard and user-space AmneziaWG handshakes and ping
through UDP 32085/32086. The last three phases were required by the timer's
wire callback alongside its TCP HMAC, with ordered `fixture-tunnels-verified`
receipts (`voter-checking-native`, `native`, `voter-direct-admitting`). No
operator restarts or permit edits after stopping the observed container.
Native accepted +29.2s, direct +45.9s including 12s lab cooldown; native API
write survived, same voter PID and new direct container/same sandbox, no claim
or marker. Host UDP ingress exception restricted to synthetic veth client,
removed at cleanup. No WAN outage, subscriber keys or session migration test.

NL legacy writer with actual restarters (`nl-legacy-restarters.sh`): isolated
arm64 embedded K3s voter, real pinned 3x-ui Recreate Deployment, synthetic DB.
Observed ungated x-ui holding DB while interlock was free. Masked fixture legacy
systemd start, namespace-selected deny-all Pod CREATE admission (fixture only),
confirmed server-side denial, drained the existing pod, then requested one
replica of the unchanged legacy template. ReplicaSet FailedCreate contained the
exact freeze denial; no pod, no observed writer, inode idle verifier passed.
Staged gated template at zero replicas. Native gated x-ui held DB and lifetime
lock; API accepted a ConfigMap. After explicit fixture admission withdrawal,
real kubelet launched gated primary but it refused the occupied lock. Stopped
native; gated x-ui with DB and lock appeared in kubepods; API readback and voter
PID unchanged. VM stopped and fixture removed. This covers migration with a
real reconciling ReplicaSet and systemd start attempt, not Argo reverting the
new template, unmanaged writers, reboot during commissioning or a live NL
upgrade. The temporary namespace-wide fence and its removal are not a production
recipe. Production still requires lasting rejection of stale ungated variants.

NL stale-template replay: extended `nl-legacy-restarters.sh` with an independent
namespace-selected validating policy kept active through handback. First test
stopped before withdrawing the freeze because the API reported only the freeze's
denial, not the second policy's verdict. Added a disposable control namespace
matched by the same second binding but not by the freeze: required its named
denial before moving on. After removing the freeze, reverted the real fixture
Deployment to its previously working ungated command and requested one replica.
The resulting ReplicaSet FailedCreate cited the lasting gated-primary policy;
no Pod existed, and gated native retained the DB. Restored the gated Deployment
with policy still in force: Pod creation succeeded, writer contention refused
startup, and after native stopped, kubepods held DB and lock. API readback and
voter PID unchanged. Namespace, both policies and VM fixture cleaned. This
replayed a stale Pod template, not an actual Argo sync or production chart;
production namespace contains other workload shapes, so do not apply this
fixture-wide allowlist there or treat it as a complete hostPath security policy.

NL rendered-template policy rehearsal (`tools/rehearsals/nl-rendered-writer-policy.py`):
rendered x-ui and node-exporter from their Argo source path, release, namespace
and value files. Disposable server-side Pod CREATE dry-runs with the real
node-exporter service account name present. Baselines admitted before policy;
with candidate policy, current ungated primary and incorrect writer-lock hostPath
denied by the named check. Opt-in gated render and the real node-exporter
DaemonSet template with read-only root were admitted. Changing just that root
mount to writable was denied. No workload scheduled, no live API used. This is
a stale-manifest regression guard, not a host security boundary or approval to
install cluster-wide: aliases, other access mechanisms, unrelated nodes, other
apps, existing containers and real Argo reconciliation need separate scope and
evidence. Policy lives only in rehearsal fixtures; default Helm render unchanged.

Read-only production scope inventory for the candidate NL writer admission rule
(`nl-writer-scope-audit.py`, explicit Socrat context): 377 Pods on six nodes
(188/74/24/26/9/56 on 0..5), 147 Deployments, 6 DaemonSets, 8 StatefulSets,
831 ReplicaSets including rollout history, 51 Jobs and 10 CronJobs; no RCs.
Only ten records had a writable hostPath mount matching the proposed DB path
scope: x-ui Deployment, its live Pod and eight retained ReplicaSets, all pinned
to socrat-2. These are not ten active writers. Seven records had read-only
matches and no writable match. No production changes or server-side admission
test; list calls made separately, not an atomic cluster snapshot. This screens
Pod templates and actual Pods, not host symlinks, bind aliases, CSI, static
manifests not represented in the API, future manifests or other host actors.
Do not enable enforcement while the current ungated primary may need to restart.

NL production, metadata-only preflight (no sudo, no Pod exec): verified strict
SSH over the inventory mesh route to socrat-2. At observation time the canonical
`/srv/x-ui-lab/db` directory and DB/WAL/SHM were on device 2049, inodes
128021/128177/128185/128186 respectively. The three files were 0600, single
link. `/proc/locks` showed POSIX READ locks on DB and SHM attributed to x-ui
PID 793121; its mountinfo reported `/srv/x-ui-lab/db` mounted at `/etc/x-ui`.
This identifies a serving DB user, **not** absence of other writers, a backup,
or continuous writer ownership. Permit directory inode 128293; neither the
proposed `writer.lock` nor `/usr/local/libexec/vpn-writer-gate` existed. No
inodes created or database contents read. Do not reuse these ephemeral IDs as
commissioning pins; capture fresh evidence under the maintenance fence.

Maintenance ordering (not an instruction to start production changes):

1. Require an accepted cold workload outage window and approved, restore-tested
   rollback of DB/keys/config. Identify exact active Pod and all native units,
   kubelet/CRI sandboxes, controller revisions and independent reconciliation
   sources. Keep quorum service out of every stop/restart operation.
2. Stage verified gate binary and stable root-owned lifetime inode without
   granting a second writer. Preserve exact prior settings. Before draining,
   inhibit legacy native starts and reconcile loops; demonstrate actual named
   denials for new ungated Pods. Pod admission alone does not stop kubelet
   restarting a container in the existing sandbox. Confirm old serving owner
   remains sole writer until the acknowledged drain. If pre-drain evidence or
   backup is missing, do not drain or start native.
3. Drain only the workload; require positive old process/sandbox withdrawal,
   idle DB/WAL/SHM/journal inode audit and verified exclusion of future legacy
   starts. Admit one gated writer, verify its exact DB + flock ownership,
   listeners, authenticated VPN traffic and independent API write. Restore
   reconciliation only against the reviewed gated revision with stale rollback
   denied. Verify return under the same coordinator before removing any
   maintenance-only inhibition; retain the permanent interlock and policy.
4. On ambiguity after drain, keep permits closed to new owners; do not unlock
   by age, overwrite DB or reactivate the old ReplicaSet. Reversion to an
   ungated binary needs its own exclusive maintenance handoff: inhibit both
   restarters, prove gated owner exit, prove DB idle and rollback compatibility,
   then admit only the explicitly selected legacy owner. Do not disable the
   writer check while a competing process could restart. If a verified owner
   still serves, preserve it rather than bouncing K3s or guessing a rollback.

NL rollback mechanics, synthetic data only (`nl-synthetic-writer-restore.sh`):
booted the chart-pinned 3x-ui image in a private network namespace with a new
empty DB directory; checked panel HTTP and actual x-ui executable. With source
running in WAL mode, committed a fresh synthetic sentinel after checkpoint. A
main-file-only copy lacked that sentinel. SQLite online backup retained it and
passed integrity_check. Started the restored DB in a separate private network
namespace on a different inode using the same pinned image, verified panel,
sentinel and integrity, then independently wrote the restored DB. The source
remained available and did not see the restored write. Embedded voter PID
unchanged. No real database, subscriber material, private keys or certificates
used. This demonstrates a WAL-safe DB procedure, not an accepted production
recovery point, complete asset restore or authenticated VPN client recovery.

NL workload-bearing restart (`nl-legacy-restarters.sh --restart-voter`): in the
single embedded-voter VM, real kubelet/containerd and real chart-pinned x-ui,
restarted only the synthetic K3s service with process kill mode while the native
x-ui writer held DB and lifetime lock. Native PID/DB inode stayed unchanged,
competing flock was denied, private panel HTTP answered the restart-loop
samples. New K3s PID, old PID gone, same etcd member ID serving as leader,
original ConfigMap UID and successful fresh API write. Explicitly recreated
the blocked primary Pod after restart; required different Pod UID and fresh
writer-lock refusal, then stopped native and verified gated Kubernetes handback.
No production changes. This proves single-node writer exclusion, not replicated
quorum or authenticated subscriber traffic; the panel is not a VPN probe. The
separate 0/2/4 quorum and Moscow UDP receipts must not be presented as one run.

Moscow workload-bearing restart (`moscow-voter-timer-fault.py --restart-voter`):
real synthetic Xray serving under the lifetime interlock, gated chart Deployment,
single embedded voter with kubelet/containerd and `KillMode=process`. After
native acceptance, explicitly paused the disposable return timer and stopped
only the lab K3s service. Before stop, with its old PID gone, and after restart
with a different K3s PID, required identical native PID/executable, exclusive
kernel flock, unchanged marker, absent direct grant, and all five public TCP /
three UDP sockets owned by that Xray. Fresh kernel WireGuard and AmneziaWG
peers completed handshake and ping in each of these three phases. API read
back original ConfigMap UID and accepted a new write. Resumed return timer;
coordinated return to a new direct container in the same sandbox passed with
no claim or marker left. Native observed at +29.1s, final direct +46.6s from
injection, not downtime. This was an intentionally managed K3s restart during
native ownership, not a fully unattended fault run, existing-session continuity,
three-site partition or power-cycle. No production service or client involved.

Missing HOME coordinator (`--coordinator-loss`): rejected only the disposable
loopback SSH coordinator connection before the direct-container fault. Direct
still authenticated fresh WG/AWG peers. After the separately injected container
stop, native acceptance +28.2s. Two different automatic return attempts recorded
`witness-lock-not-granted`; after each, same native PID and marker, grant closed,
no coordinator claim, fresh WG/AWG handshakes and ping succeeded. Removed only
the fixture connection rejection. Timer completed authenticated same-sandbox
return at +69.9s and released the SSH claim; K3s PID unchanged and earlier API
write readable. No state edits, invented ticket or claim deletion. Not a whole
HOME outage, an interrupted already-held claim, or continuity of old sessions.

Already-held coordinator disconnect (`--interrupt-held-claim`): paused the lab
adapter immediately after real same-sandbox waiting-process proof while the SSH
session held LOCKED, killed that exact client, and verified terminal process
state before resuming the controller. Candidate now rechecks session liveness
after the potentially slow verifier before native shutdown, grant publication
and final acceptance. The first boundary was exercised here: inspection hold,
no native stop, unchanged PID/marker, no direct grant, no return acceptance.
Fresh WG and AWG client handshakes and ping succeeded. The durable claim's
inode and content were unchanged; a second strict SSH session got denial, not
LOCKED. No claim cleared to permit another transfer. Fixture resources removed
only at teardown after stopping the scheduler and owners. Process polling is
not a distributed atomic commit; no assertion that later disconnects cannot
interrupt service or that an ambiguous claim may be cleared automatically.

Post-stop coordinator loss (`--interrupt-stopped-claim`): interrupted the same
acknowledged SSH session only after native stopped, all sockets were released,
and the waiting replacement was reverified, but before granting direct. This
case really lost service: old native PID gone, public TCP/443 explicitly
refused, neither permit present, no direct acceptance. State records
`voter-return-needs-inspection`, `healthy=false`, and the interrupted phase
`voter-stopping-native`; the next timer invocation did not replay the transfer.
Exact claim persisted and a second session was refused. Same voting K3s PID,
new API write succeeded. No automatic claim removal or native restart; fixture
teardown is not recovery proof. This differs from a pre-stop disconnect where
native is still serving, despite the identical need for transaction inspection.

Operator-only post-stop reconciliation (`--reconcile-stopped-claim`), disposable
single-participant installation. Initial fixture setup WG ping failed before
fault injection; mounted route hash matched source on inspection and public UDP
listeners existed. Cause not established; separate baseline with fresh peers
passed. After the injected disconnect, reproduced the outage, denied second
session and persistent exact claim. Stopped the timer, took the local transaction
lock plus exclusive gate barrier and coordinator mutex. Verified old boot,
generation, exact exited process and positively identified waiting replacement,
closed grants and released sockets/CNI; archived only the observed orphan inode.
A **new** strict SSH session acquired a distinct claim and repeated closed-state
and exact replacement proof before granting. Verified the same replacement's
live lock and sockets before and after fresh HMAC/WG/AWG proofs. Same-session
COMMIT/RELEASED, archive unchanged, timer restored. No invented return ticket
or age expiry. This fixture has no second installed controller; it cannot
authorize a production orphan archive without independent checks on both VPSes.

Two-client coordinator protocol (`dual-return-coordinator.py` in private Lima
netns): actual backend `coordinated_return` and Moscow `_coordinated_return`
connected to the same loopback sshd with distinct keys/forced commands. While
Moscow held its live claim NL deferred before the handoff; reversed roles and
verified Moscow likewise never entered handoff. Both clean, deliberately
precommit aborts received RELEASED. For the backend, require explicit successful
warm return or explicit fallback deferral rather than mapping any unrecognized
result to ABORT. Injected an unknown result after LOCKED; both roles were then
refused and exact NL claim persisted. These are protocol callbacks, not two
concurrently running VPN stacks or a production orphan-recovery authorization.

After restoring the combined Xray migration fixture to Git and applying the
strict shell rules, ran `LAB_SHIFT_XRAY=1 embedded-vps-quorum.sh --shift-vote`
again on the disposable VM. Four independent fresh WG/AWG probes passed:
registered worker, worker stopped, promoted API/voter, and both HOME links
isolated. The native Xray PID, exclusive lock inode and UDP owners were the
same. Both surviving etcd endpoints committed proposals; the external API
accepted the post-loss write. No production recovery credentials or maintenance
window were used. This is not a live watchdog installation receipt.

In the embedded shift rehearsal, stage `tools/watchdog/runtime` as
`/run/shift-xray/runtime` in the disposable guest when using `LAB_SHIFT_XRAY=1`.
The first full native census raced Type=simple startup. Bound the initial wait
for the last UDP listener, then require the exact eight-socket census and reject
a wrong lifetime inode. Four censuses took 54–82 ms, each with a fresh WG/AWG
exchange. This measures inspection of a stable Xray, not transfer downtime.

`tools/rehearsals/nl-existing-pod-restart.py` demonstrated the existing-Pod
boundary on the disposable workload-bearing voter. The persistent writer policy
rejected a new ungated Pod, but stopping the exact legacy container let kubelet
start the pinned x-ui again with the same Pod UID and a new container ID. Only
after retiring the Pod itself did the local running CRI inventory lose that UID
while stale Pod creation remained denied. Neither observation grants a writer
permit or proves native systemd admission; do not infer them from container exit.

NL combined synthetic handoff: stage `runtime/{server.py,writer_retirement.py}`
under `/run/{writer-controller.py,writer-retirement.py}` respectively and
`tools/rehearsals/nl-fixture-prestart.py` under `/run` on the disposable VM.
`nl-legacy-restarters.sh` now calls the retirement verifier in the real native
unit pre-start, not just before requesting the unit. The private network's own
loopback refused the API and vetoed native start. In the successful test, only
the fixture's read-only API inventory and admission dry-run used the guest
host network namespace; the x-ui process retained PrivateNetwork. With the
legacy systemd unit masked and fixture Pod admission frozen, the native writer
held the interlock, the gated Pod failed to take it, and stopping native let
the new Pod open the synthetic database. The voter PID was unchanged. This
fixture grant is not the production coordinator or a client-outage measurement.

NL coordinated fixture handback is **not accepted**. Stage `runtime/coordinator.py`
as `/run/writer-coordinator.py` and `tools/rehearsals/nl-coordinated-handback.py`
under `/run`. The singleton protocol and pinned SSH client reached LOCKED; after
native withdrawal the API's running projection referred first to CRI PID 0. A
separate disposable transaction that required CRI running and a positive PID
still saw a process not yet named x-ui. Both refused COMMIT; later observation
of x-ui and its flock did not retroactively grant release. No successful client
outage timing or production admission follows. Inspect held fixture claims;
never dispatch a fresh transfer to recover this state. Candidate needs a bounded,
read-only wait for the same container's real exec/DB ownership transition and
post-traffic verification. Do not equate Pod Ready with writer acceptance.

Fresh independent Lima guest (separate Lima home and machine ID, fresh K3s
state, synthetic DB, public images only): the workload-only NL tick reached
LOCKED, stopped the native writer once and confirmed a new Pod writer, DB
inode, lifetime lock and panel in **11.59 seconds** from the stop request.
The voter PID was unchanged and the SSH client received RELEASED. The first
preflight on this clean guest correctly vetoed native activation: the fixture
uses a non-default K3s data directory and crictl could not select its config.
Pinning the fixture's generated CRI config fixed that dependency. Original
ambiguous guest claims remained untouched. Panel acceptance is not client
VPN traffic or a 60-second WAN outage guarantee.

NL fresh client extension (`LAB_NL_WIRE=1`, opt-in on a separate guest):
added two synthetic 3x-ui UDP forwarding inbounds on 32085/32086 targeting
WG/AWG backends in a separate namespace. Pre-withdrawal WireGuard ping failed;
there was no request to stop the verified native owner, no WG/AWG acceptance
and no client downtime measurement. Actual Xray bound both sockets, but its
render contained `geoip:private -> blocked` and the fixture had chosen a
benchmark-range backend address (198.18.30.2). Do not relax the real route
policy. Qualify an isolated, explicitly locally routed destination before
entering another transaction. Keep the ambiguous fixture claim (inode 1685).

Fresh independent NL wire cycle: preserved the 3x-ui private-address block.
On the disposable VM alone, two synthetic `dokodemo-door` UDP inbounds on
32085/32086 forwarded to WG/AWG in a veth-only backend namespace. The backend
/32 was routed only via `voter-up`, with a reject rule against other egress.
Packet headers exposed that AWG initially replied from the transit address,
not the configured backend /32. An explicit namespace route to the proxy with
the backend /32 as preferred source fixed that; both fresh handshakes and
payloads passed on the unchanged native owner. The prior fixture claim was
not released. In another clean VM we ran the coordinated native-to-Pod
handback: parallel client pings (150 ms between samples, 1 s loss timeout),
11 failed and 4 successful probes per protocol; largest successful reply gaps
12.837 s WG and 12.839 s AWG. Fresh independent peers passed on the new owner
before COMMIT; stop request to acceptance 13.56 s, RELEASED acknowledged.
This exercises a fixed synthetic proxy endpoint, not production 3x-ui WG/AWG
inbounds, a public WAN client, the outbound transfer, or a rollback bound.

Both-direction NL fixture run: seeded a new synthetic database with the two
UDP forwards before the legacy Pod started. Required successful fresh WG/AWG
on the Pod, then sampled both peer paths across Pod retirement and native
admission. Largest inter-reply gaps 2.461/2.460 s; new peers passed 3.02 s
after the withdrawal request. On native-to-Pod return the reply gaps were
15.141/15.143 s; fresh acceptance and writer verification took 15.86 s and
the coordinator acknowledged release. Voter PID unchanged. An earlier setup
attempt stopped before withdrawal because the temporary AWG binary had been
removed by guest reboot. These are isolated proxy fixture measurements, not
production elapsed times, commissioning of production units or a guaranteed
rollback budget.

On socrat-2 two transient private-network systemd services used an empty
RootDirectory with no production database mount. The first executed the
installed static `/writer-gate` without a role, deliberately exercising only
its argument check (status 2), not acquiring the live lock. The second saw
`/writer-gate` at `2049:139777` mode 0755 and `/run/vpn-owner/writer.lock`
at `2049:140353` mode 0444 through the candidate read-only bind paths. The
native primary remained inactive and Kubernetes x-ui PID 793121 was unchanged.
This verifies systemd bind/exec behavior, not admission, workload handoff or
traffic. Neither service used the active native unit or Pod template.

First migration negative deployment experiment (isolated embedded voter,
chart-pinned 3x-ui image, synthetic DB, hostNetwork/three scheduler-reserved
ports and Recreate). With native masked, a separate admission binding denied
recreation of the legacy writer; a deliberately invalid gated launcher role
caused the replacement to exit 1. After verifying the new Pod UID, exact
fault command and terminal status, one recovery patch tested Deployment UID,
generation and failed command, replacing only that command with the valid
lifetime-lock launcher. No rollback to the ungated binary. The same voter PID
survived. Decision at +1.282 s; maximum successful-reply gaps 3.614 s each
(WG and AWG); new peers and both payloads passed at +4.363 s. This fixture
measures a known, pre-admission launcher failure and workload-local CAS, not
Argo reconciliation latency, production masked-unit commissioning, a stuck
terminating Pod, or a return after a writer already received its grant. It
does not license replay of an uncertain production patch.

Post-grant Recreate fault in the isolated embedded-voter VM: installed the
valid gated Pod template on the synthetic DB. After observing the Pod writer
holding the DB and lock, injected an OUTPUT drop matching only that writer's
exact cgroup, the fixture backend /32 and its two UDP ports. Panel still
answered; both client probes failed and the matching rule counted drops. Kept
stale template creation denied, froze new Pod starts, scaled down once, required
failed UID gone, old PID gone, DB idle, unchanged lock and checked prestart.
Started the **gated native** writer, not the failed Pod template. Decision
+3.552 s, largest WG/AWG reply gaps 5.919/5.918 s; fresh independent peers and
payloads accepted +6.613 s from original withdrawal. Same K3s PID. No host
or production firewall change. This is a rollback measurement for an explicitly
Pod-local fault only: path failure on an unknown hop is not evidence that a
native takeover is appropriate. The production native prestart still requires
whole-K3s fencing; this experiment does not authorize bypassing that guard.

Post-grant local-listener-loss trial of `writer_postgrant.recover`: synthetic
Recreate on an embedded voter; an empty Pod-local Xray runtime mount removed
both UDP listeners while 3x-ui still served its panel and held DB and lifetime
lock. Used fixture owner/admission, native startup and witness adapters with
real processes, CRI, systemd and DB; coordinator liveness was a fixture, not a
production SSH claim. The actual recovery function closed the pinned permit,
issued one UID/resourceVersion-preconditioned API deletion and entered native
recovery. Decision at +2.477 s; existing WG/AWG peers resumed with bounding
reply gaps 4.763/4.764 s (only two successful samples each). Fresh acceptance
in the transaction **failed**: testing only that `wgtest` disappeared raced
with cleanup of the monitor's `uplink` veth. No success receipt or COMMIT.
Later independent fresh WG/AWG payloads passed on the unchanged native PID;
this cannot repair the transaction or establish an accepted cutover duration.
For a new trial wait for the monitor process to exit successfully before
reusing its namespace, as the coordinated handback fixture already does.

Separate clean Lima machine and synthetic DB, post-grant recovery: same
Pod-local missing-Xray fault, controller `writer_postgrant.recover`, actual
UID/resourceVersion-conditional deletion and read-only stale admission veto.
The monitoring shell published a completion marker only after waiting for a
zero process exit, so the subsequent fresh peers did not race veth cleanup.
A separate local process ran the actual coordinator `serve` protocol over pipes
(not production SSH): retained the claim inode until the native writer held
the DB and lifetime lock and fresh WG/AWG payloads passed, then acknowledged
COMMIT/RELEASED at +6.574 s. Decision +3.553 s, successful reply gaps
5.914/5.915 s; additional fresh peers passed by +6.915 s. The voter PID did
not change. This is a timed acceptance for this fault and fixture adapters,
not a production rollout. The prior failed guest was not replayed or used to
supply evidence for this transaction.

First joint timer trial did not reach the transfer: the generic dry-run Pod
matched both denials and the API reported the stale-command veto, not the
fixture freeze. The isolated qualified gate command was actually denied by the
freeze. In a separate diagnostic transaction with the failed writer still
running, both local listeners were absent, the timer obtained LOCKED, then
failed on its first direct Pod inventory because it invoked standalone kubectl
(which was not installed in the disposable guest). No permit movement, stop,
release or failback occurred. The local coordinator claim and locked journal
were left intact. The PATH dependency is removed for direct CLI uses; the
production node does have kubectl, so this is not evidence of a production
failure. Neither transaction supplies an accepted round-trip time.

Fresh independent joint timer guest at 0007622d2: real Pod-local listener loss,
real DB/lifetime lock, bounded client observations, fixture-specific adapters
and local coordinator protocol. Activation accepted at +7.662 s from fixture
withdrawal; WG/AWG bounding inter-reply gaps 7.072/7.072 s. An observer-file
cross-device rename failed *between* transactions after acknowledged native
release. The independent return used that exact acknowledged journal, without
repeating activation or modifying the claim. With the fixture cooldown clock
advanced, native precommit traffic passed and the waiter was granted once.
Ready was projected before the granted PID held the DB and lock: acceptance
refused. Native stopped, voter active, later WG/AWG replies from the Pod; no
return COMMIT, no replay, retain claim. Bound passive owner observation before
the single fresh acceptance; a new independent cycle is required to validate
that change. Do not treat later replies as transaction success.

At 6a9715bf9 a new independent Lima guest exercised both actual timer branches
in sequence. Synthetic missing-Xray fault, isolated WG/AWG peers, real K3s
voter/CRI/Pod, systemd native process, SQLite and lifetime flock. Local
coordinator protocol, fixture paths and identity/witness adapters, shortened
cooldown via fixture clock; this is not production SSH/Argo/WAN acceptance.
Activation decision +3.539 s; accepted fresh tunnels and native ownership at
+7.689 s; bounding reply gaps WG/AWG 7.071/7.071 s. Return tick through fresh
peers and acknowledged Kubernetes return 3.336 s including preflight, gaps
1.309/1.305 s. Same voter PID, native inactive at end, no coordinator claim,
return-released in archived journal. Guest stopped after inspection. Earlier
uncertain guests were not replayed. Production has not been switched.

Pre-withdrawal production baseline, unchanged NL Pod: six prescheduled HOME
WG/AWG pairs ten seconds apart, alternating protocol order. Each peer was
fresh and used the normal Moscow endpoint, 3-second HTTPS limit, TLS and NL
egress/host checks. WG accepted 3/6; AWG 4/6. Both failed rounds 1 and 2;
round 3 only AWG passed; both passed rounds 4–6. All five failed samples had
no fresh handshake at inspection, no completed TCP connection, HTTP 000 and
zero response bytes. Every accepted sample completed HTTPS 200 with NL egress.
Last-round success is not a cutover gate. This isolates the observed failure
stage, not the failing hop or owner. No service, route or policy change.

Pre-withdrawal hop correlation from HOME: short-lived keyed UDP payload hashes
(no packet captures or credentials saved), HOME physical uplink, Moscow eth0,
Moscow and NL wg-socrat. First six-pair interval had only Ethernet captures
(mesh link type is raw IP); next six-pair interval with all four taps passed
12/12. Separate prescheduled 16-pair interval passed WG 9/16, AWG 10/16.
For all 13 failed three-second probes the outbound HOME datagram fingerprints
were present at Moscow eth0. In 12 failures none of these requests appeared
on Moscow wg-socrat even searching the full capture for delayed delivery. In
one failed AWG probe all eight reached Moscow mesh and six were observed at
NL. This narrows the dominant observed loss to the Moscow ingress-to-mesh
path; not proof of Traefik, Xray, conntrack, or any one cause. Port-only
return counts are not witness-specific. No ownership or dataplane changes.

Moscow inner-hop sample: 16 prescheduled WG/AWG pairs with HOME uplink,
Moscow public interface, Xray Pod eth0 (endpoint and NL-directed filters),
and Moscow mesh sampled together. The Service had one Ready local endpoint
10.42.7.93 and Traefik owned the public WG socket. WG and AWG each passed
13/16. In all six failed samples every outbound HOME fingerprint reached
Moscow eth0 (one per failed WG, eight per failed AWG); none appeared on the
Xray endpoint or Moscow mesh, even searching the full window. In the 26
successful samples matching datagrams appeared inside Xray and on the mesh.
This bounds these six failures before Xray's Pod interface, not necessarily
inside Traefik: packet arrival on eth0 does not prove process receipt. No
lines in the sampled direct-owner log; mounted Service target uses a DNS
name, neither fact proves DNS failure. No restart, route or policy change.

Moscow process boundary: separate 16-pair fixed window, stable direct Traefik
PID/threads, public UDP FDs 8/9. A temporary PID-filtered tracefs instance
observed successful UDP reads and connected writes to the Service IP/ports;
only timestamps, role and byte counts retained. Removed instance verified.
WG 11/16, AWG 13/16 accepted. Five failed WG requests (one datagram each)
and three failed AWG requests (eight each): every observed public packet had
a same-size read on the corresponding Traefik FD within 15 ms, zero same-size
Service writes within 20 ms, zero matching payload fingerprints at the Xray
Pod over the entire window. Read matching is timing/length correlation, not
process-buffer inspection. Successful Service writes were observed in the
same window. Strong evidence against loss before Traefik read or inside
Xray in these eight failures, not yet proof of DNS, Go scheduling or a UDP
session fault. Direct-owner resolver has four search suffixes, ndots:5, and
the upstream Service name has no terminal dot; correlate actual DNS queries
and replies before changing that configuration. No workload mutation.

Resolver attribution window: 16 alternating WG/AWG pairs. PID-filtered
Traefik DNS writes coincide in timing/length with UDP queries for the exact
backend name. Source ports differ at the capture point; this is correlation,
not per-client DNS transaction attribution. Each of four search forms had
106 queries and 106 NXDOMAIN replies; the absolute form had 106 queries and
106 NOERROR replies (A and AAAA combined). WG 13/16, AWG 9/16 accepted. Of
ten failures, seven had no fresh handshake or observed matching-port Service
write; first positive absolute A answers within those windows were already
visible 0.466–0.836 s after probe start, before the three-second deadline.
Three other AWG failures had Service writes; two had fresh handshakes, one
had even completed TLS. Search amplification is real, but a missing DNS
answer cannot explain the whole outage. Do not equate packet-level DNS reply
with process acceptance, or assume a shorter upstream dial deadline without
checking the deployed version. Production left unchanged.

Inspected the serving Moscow executable: Traefik 3.7.19 (Go 1.27.4), no WG
or AWG entrypoint timeout override. Upstream tag `v3.7.19/pkg/udp/proxy.go`
uses `net.Dial("udp", target)` per session, not a configured short backend
dial timeout. `pkg/udp/conn.go` separately checks session activity every
`timeout/10`; default 3 s, thus 300 ms cadence. A new Conn has zero-valued
lastActivity before the Read/Write path updates it. A DNS response visible
before the client's 3 s timeout need not imply the listener session was still
alive. This is a plausible mechanism, not a production per-flow verdict.

Same serving executable, separate Moscow network/mount namespaces, loopback
listeners and nonce echo only, no default route. Resolver relay used real
cluster DNS for the exact Service name and its normal search forms, replacing
only the backend IPv4 destination with loopback for the fixture. Twelve
alternating pairs with distinct UDP clients: both 12/12. Search form issued
8 suffix plus 2 exact questions every time, first reply 38–153 ms; absolute
form issued only 2 exact questions, 7–20 ms. No delay injection; no failed
session in this fixture. This validates removing suffix expansion, not a cure
for every production failure. No live ConfigMap or owner mutation.

Production Moscow `d6c59d81e`: live render diff exactly two backend strings,
WG 32085 and AWG 32086 only. Argo Synced/Healthy; exact projected file hash
observed under the serving PID 1527863; unchanged direct-owner Pod UID and
zero restarts. Fixed post-change window, 16 pairs: WG 16/16 and AWG 15/16
verified fresh handshake and complete NL-egress HTTPS 200. One AWG failure
(round 12) had fresh handshake but no completed TCP connection or HTTP bytes
within the original limit. Concurrent node-wide backend DNS included both
absolute and suffix forms; it covers other routes too and is not per-flow
proof of which config every session used. Not uninterrupted VPN acceptance
or an NL owner migration. No timeout or firewall changes.

Post-change NL egress correlation: fixed 16 fresh pairs, inner witness TCP
header metadata, keyed outer UDP fingerprints HOME/NL mesh and NL IP egress
TCP headers restricted to the test HTTPS destination. WG 15/16, AWG 14/16.
For the AWG post-handshake failure, curl reported zero completed timing fields
on timeout, but packet observation in the specific fresh TUN showed SYN,
SYN-ACK, ACK and payload in both directions. The single candidate NL HTTPS
flow that opened in this interval sent 1575 and received 3717 TCP payload
bytes (time correlation, not an end-to-end tuple guarantee). Six of eleven
NL return UDP fingerprints from the correlated relay tuple appeared at HOME;
four unmatched were 1336 bytes at +0.403/+0.777/+1.177/+1.978 s, one was
148 bytes. Absence of a whole-datagram fingerprint is not proof of on-wire
loss versus fragmentation/offload at a capture point. No HTTP acceptance.
Separately round 9 WG/AWG had no fresh handshake or matching outbound HOME
fingerprints at the NL mesh, a distinct pre-NL failure. Do not treat zero curl
time_connect on error as a packet-level absence of TCP establishment, and do
not tune MTU on this evidence. Production ownership unchanged.

Four-point return-path window with IPv4 reassembly before fingerprinting:
16 pairs, WG 16/16, AWG 14/16. In the two failed AWG attempts every matched
NL response reached the HOME physical interface (8/8 and 2/2). Observed 101
reassembled datagrams on each mesh tap and none on public-interface taps;
previous missing whole-packet fingerprints are not reliable loss evidence.
The two attempts did not share handshake status. No MTU or policy changes.

Return adapter audit: production panel/Trojan probes use host-network TCP,
so native can answer while the Pod is still a blocked shell. Unlike the lab
adapter, the prior production waiter required Ready=false even during native
return. Readiness is now non-authoritative only on that return path, which
still checks exact gated command, API/CRI/process/lock mounts, closed permit,
and native ownership before stop. First commissioning remains strict, and
post-grant readiness alone still cannot accept a writer.

Fresh embedded voter fixture at de90b7647: actual chart-matching gated shell,
node name, pinned image, host-network Ready=true while native serves, real
API/CRI and production waiter implementation. Pod-to-native accepted at
+7.681 s (WG/AWG inter-reply gaps 7.070/7.069 s). Before any return transaction
the strict first grant correctly refused Ready, but the native return check
found `/proc/PID/root/bin/sh` dangling from the host view: the pinned image
uses an absolute symlink to `/bin/busybox`. No return intent/claim existed;
native was still holding the DB. Resolved that exact reviewed target inside
the process root, refusing alternate symlinks or executable inode mismatch.
A separate return then used the original acknowledged activation receipt,
matched real waiter UID/CID/PID/start with Ready=true, used fresh WG/AWG,
confirmed release and archived the journal. Return tick 3.413 s, reply gaps
1.304/1.305 s, voter PID unchanged; guest stopped. Fixture adapters still
cover the coordinator transport, cooldown, witness and synthetic DB paths.

Separate ingress-source diagnostic, not independent off-HOME acceptance:
12 fixed pairs of fresh AWG sessions, alternating order and keeping the
same sealed HOME client, public Moscow listener and NL HTTPS egress check.
Direct HOME-to-Moscow passed 12/12. For the other leg only encrypted AWG
outer datagrams went across the mesh to a short-lived source-restricted,
authenticated NL relay with fixed Moscow destination: 3/12 passed, four
failures with a fresh handshake and five without. All nine discordant pairs
favored direct. This leg adds both encapsulation and a different source/path;
it neither isolates a faulty hop nor witnesses service during HOME loss. No
profile or client key was copied. The temporary socket closed and no service
or forwarding policy was installed. Do not select this leg as a replacement
commissioning gate or infer a stable baseline from the direct successes.

NL capacity inspection: all 16 guest memory blocks of 128 MiB are online;
there is a virtio balloon device, not evidence that the guest can increase
its own allocation. Physical MemAvailable near 359 MiB; swap in use and
nonzero memory PSI despite Kubernetes Ready/MemoryPressure=False. A read-only
smaps_rollup PSS census joined to local Pod UIDs (one sample, not additive
with the kernel's MemAvailable estimate): K3s service group 508 MiB,
x-ui 169 MiB, serving Traefik edge 166 MiB, node OTel service 145 MiB,
Redis HAProxy 88 MiB. Shared-entry readers and the staged NL reader remain
intentional. No safe idle 160+ MiB identified. No cgroup reclaim, forced
swap, cache drop, service eviction or resource-limit change. Installed
f6744ce59 inactive under root ownership; on the real guest require_capacity
refused before claim or withdrawal. Restore physical reserve before the next
voluntary transfer. A provider-side RAM increase is a proposed infrastructure
change, not evidence of online resize or permission to reboot the voter.
