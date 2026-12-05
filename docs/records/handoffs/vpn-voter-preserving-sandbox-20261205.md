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
