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
