# Kubernetes controller lease rehearsal

[Incident #964](https://github.com/alchemmist/homelab/issues/964), 13 December
2026. A K3s server can lose its API process when an embedded controller stops
leading. This is different from an etcd Raft election. Repeated controller
exits are not evidence of a lost etcd majority.

## Evidence and limits

At 18:30:11 UTC all three API readiness checks failed `etcd-readiness`.
At 18:30:15 one sampled pending proposal gauge reached 39 on 0, with zero
on 2 and 4. At 18:30:26 the scheduler and controller-manager on 1 failed to
renew, K3s exited with status 1 and systemd scheduled restart 7. At 18:30:26
and 18:31:02 the local applied counters on 0 and 4 agreed at 57,517,306 and
57,517,684 respectively. Both reported a leader. During recovery the API on
1 passed its etcd checks but had not finished RBAC bootstrap. By 18:31:50
all three readiness requests succeeded. Do not repair RBAC on this evidence.
The earlier [17:53 incident](https://github.com/alchemmist/homelab/issues/964#issuecomment-7677609267)
also included lease loss after controllers moved to new holders.

The observed Kubernetes Lease objects for `kube-scheduler`,
`kube-controller-manager` and `k3s-cloud-controller-manager` advertised 15s.
`k3s` and `k3s-etcd` advertised 45s. Lease duration is not the renew deadline.
The [K3s server](https://github.com/k3s-io/k3s/blob/v1.36.5%2Bk3s1/pkg/server/server.go)
also uses [Wrangler](https://github.com/rancher/wrangler/blob/v3.7.0/pkg/leader/leader.go).
Changing Kubernetes component arguments would not cover all exit paths.

## Isolated test

The fixture uses the [K3s client-go fork](https://github.com/k3s-io/kubernetes/blob/v1.36.5-k3s1/staging/src/k8s.io/client-go/tools/leaderelection/leaderelection.go)
with a synthetic in-memory lock and Go virtual time. No kubeconfig, network,
real identities, etcd data, credentials or runtime changes are needed. With a
verified module cache and Go 1.26 or later, from the repository root:

```sh
cd tests/fixtures/control-plane/leasehandoff
export GOPROXY=off
go mod verify
go vet -mod=readonly ./...
go test -mod=readonly -count=100 -timeout=40s ./...
go test -race -mod=readonly -count=10 -timeout=40s ./...
```

Each stall starts at the next renewal attempt after initial acquisition.
The synthetic store blocks both reads and writes until recovery or cancellation.
The second experiment starts one candidate with a silent holder's record and
an immediately available store. All nine old/new duration combinations are
checked. Retry period is 2s. These are scenarios, not measured production
request durations or proposed settings.

| Lease / renew | Retains leadership for stalls | Loses leadership for stalls | Silent holder wait from first observation in fixture |
| --- | --- | --- | --- |
| 15s / 10s | 8s | 11s, 18s, 24s, 35s | 15–20s |
| 30s / 20s | 8s, 11s, 18s | 24s, 35s | 30–35s |
| 45s / 30s | 8s, 11s, 18s, 24s | 35s | 45–50s |

The wait bounds are test assertions allowing polling jitter, not an RTO.
The previous holder's recorded duration governs expiry even after rollback.
The test does not model competing writers, optimistic conflicts, fencing,
clock-rate skew, a write succeeding with a lost reply, startup or Raft delays.
A longer deadline cannot make an unavailable API ready. No assumption that a
particular budget would have prevented the observed crashes is justified.

## Production hold

Keep election enabled. Do not deploy longer deadlines or restart controllers
on these results. First measure API-to-quorum latency, peer retransmission
**deltas**, leader disk and memory pressure, and client recovery. Any change
needs explicit approval, independent recovery access, a verified off-node
snapshot, a mixed-version handoff drill and an accepted failover budget.
Stop on a readiness failure or non-progressing applied counters. Preserve
membership and the [failure matrix](control-plane-failure-matrix.md).
