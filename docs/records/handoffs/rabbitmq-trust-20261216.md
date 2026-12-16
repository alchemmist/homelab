# RabbitMQ bootstrap receipt — 16 December 2026

Scope: `Socrat`, revision `5099e7db5901f49aa3b28121ce763b8d6ea3d358`, 14:42–14:48 UTC. This is a snapshot, not evidence that a broker or HA is available. See the [runbook](../../data/rabbitmq/README.md) for promotion and rollback.

## Applied

- The storage owner had reconciled the three `rabbitmq-local-retain` paths. Both vendored release checksums matched; registry manifests were reachable for the controllers, delivery runtime and broker.
- Reconciled only `rabbitmq-cluster-operator`, `rabbitmq-platform` at `trust`, then `rabbitmq-topology-operator`, pinned to the merge revision with pruning off. No other applications were synced manually. Both controller deployments became available without restarts. All 14 CRDs reported Established. Both webhook EndpointSlices reported ready backends. All three applications reported Synced and Healthy.
- Both scheduled trust deliveries completed. The SHA-256 fingerprints of the public certificate in the issuing Secret and the two delivered public CA files matched. Both issuers and the CA Certificate were Ready. The cert-manager exporter exposed the expected expiration metric for `rabbitmq-ca`. No private key or client credential was exported.
- The proposed Common render passed server-side dry run for 46 resources using the installed admission webhooks. This did not create a broker, PV or tenant. The first attempt before webhook readiness did not validate the topology; only the subsequent namespace-aware check is counted.

## Capacity and promotion boundaries

| Node | CPU / memory requested before rollout | Root filesystem available | Root fsync p95 / p99 |
| --- | --- | --- | --- |
| socrat-0 | 29% / 70% | 535 GiB | 1.705 / 2.877 ms |
| socrat-1 | 21% / 60% | 38 GiB | 1.498 / 1.724 ms |
| socrat-5 | 65% / 62% | 76 GiB | 3.719 / 20.380 ms |

The fsync smoke sample used 100 paced 4 KiB writes to an anonymous temporary file on each root filesystem at ambient load. The local storage paths on 0 and 1 map to root NVMe. The restricted fast-storage path on 5 was **not** verified directly; root figures there do not qualify its volume. Inode and kubelet pressure checks showed no pressure on the three target nodes. Five ICMP probes per direction showed mean RTT ranges of 2.5–4.2 ms (0/1), 11.6–17.1 ms (0/5) and 11.6–18.6 ms (1/5). Neither the sample nor Ready proves independent paths.

Only Common on 0 is proposed, for synthetic traffic. Before reconciling it verify control-plane health again: `socrat-2` (etcd) was NotReady although API readiness and etcd readiness returned OK. Do not induce faults, restart the monitoring stack or touch VPNs as part of this rollout. Verify active receiver reload separately; a projected ConfigMap is not proof of scraping.

Hold Critical: root on 1 was 90% used, leaving little margin above eviction thresholds. Verify disk headroom, the real path on 5, joint-load latency, client budgets and the independent 1–5 path under separately approved maintenance. UI, human identity acceptance, client isolation tests and disaster recovery remain outstanding. Do not close #1047 on bootstrap alone.
