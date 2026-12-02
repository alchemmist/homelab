# MariaDB common operations

Argo applications `mariadb-operator` (controller and CRDs) and `mariadb-platform` (data plane, including `mariadb-common`) own the deployment. Keep the CRDs installed: deleting them deletes their custom resources. Do not prune or remove claims to troubleshoot. Use Git and reconcile only the affected application.

## Check the live topology

```sh
kubectl -n mariadb get mariadbs.k8s.mariadb.com,pods,pvc -o wide
kubectl -n mariadb get endpointslices -l kubernetes.io/service-name=mariadb-common-primary
kubectl -n mariadb get events --sort-by=.lastTimestamp
```

Ordinal 0 starts on socrat-0 NVMe, ordinal 1 on socrat-5 HDD. The selected-node PVC annotations are provisioning hints; confirm the bound PV node affinity and underlying device. Never assume ordinal 0 is still primary after a switchover. Check `SHOW REPLICA STATUS` on the actual replica for running IO/SQL threads, execution position and lag. Check available disk and inode capacity on the backing filesystem; PVC capacity is not a quota.

## Recovery boundaries

Replication uses GTID and is asynchronous. Keep automatic emergency promotion disabled pending a partition/fencing drill. If the primary becomes unreachable, first distinguish loss of connectivity from loss of the server; isolate the old writer before any promotion. Check the surviving replica position and errors, agree the potential data loss with owners, and use the pinned operator's replication procedure. Verify the writer EndpointSlice, a fresh TLS connection, a committed test marker replicated to the standby, and a single writable instance before resuming clients. Do not return an old divergent primary to traffic.

No independent scheduled backup, restore rehearsal or PITR is established by this bootstrap. Before admitting real data, agree retention and recovery targets, choose a separate destination, restore a test backup in isolation and validate it with the owner. Files managed outside MariaDB require coordinated application-level recovery. See [project onboarding](../../../wiki/content/platform/mariadb.md).

## Bootstrap acceptance, 2 December 2026

All three Argo applications reported Synced/Healthy. Both database pods were 2/2 Ready. From ordinal 1, a fresh MariaDB client connection to the primary Service FQDN verified the server certificate and negotiated TLS 1.3. SQL reported ordinal 0 writable with semi-sync disabled. A committed marker in a disposable database was read back via the secondary Service on ordinal 1, where `read_only` was enabled. The disposable database was dropped. This is steady-state replication acceptance, not a failover or restore drill.
