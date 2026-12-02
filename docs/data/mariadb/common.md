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

## Tenant provisioning checklist

The only offered tier is `mariadb-common`. Desired state is under `deploy/platform/mariadb-platform/`; its Argo directory is recursive. Do not put draft manifests there: merging to main reconciles them. App authors request a database, owner, namespace/selector, growth, privileges, RPO/RTO and restore acceptance. Do not create a new MariaDB CR, public Service, second operator or bundled application database for an ordinary tenant.

Example CR specs (illustrative, not deployed). Use `apiVersion: k8s.mariadb.com/v1alpha1` and namespace `mariadb` for each:

| Kind / metadata.name | spec |
|---|---|
| `Database/catalog` | `mariaDbRef: {name: mariadb-common}`, `name: catalog` |
| `User/catalog-app` | `mariaDbRef: {name: mariadb-common}`, `name: catalog_app`, `require: {ssl: true}`, `passwordSecretKeyRef: {name: catalog-app-db, key: password}` |
| `Grant/catalog-app-dml` | `mariaDbRef: {name: mariadb-common}`, `username: catalog_app`, `database: catalog`, `table: '*'`, `privileges: [SELECT, INSERT, UPDATE, DELETE]`, `grantOption: false` |

Create random credentials privately before reconciliation. Secret references are namespace-local: deliver the runtime credential separately into the tenant namespace, never the operator root Secret. Distribute only the public `ca.crt` from `mariadb-common-ca-bundle`. Keep migration credentials out of runtime pods; a personal UI reader needs its own User and SELECT-only Grant. Do not grant `*.*`. Review cleanup policy, especially before renaming or deleting CRs; don't use prune as a database retirement procedure.

The bootstrap DB NetworkPolicy permits sources in the `mariadb` namespace. For a tenant add a rule selecting its namespace **and** pod labels in the same peer and TCP 3306 only, without removing internal replication/operator access. If the tenant isolates egress, allow its DNS resolver and DB pods too. Check Ready on Database/User/Grant, inspect `SHOW GRANTS FOR CURRENT_USER`, verify the writer endpoint with the actual client, exercise one expected operation and one denied operation. A Ready CR alone doesn't test credentials, policy or TLS from another namespace.

## Browser access and revocation

`deploy/platform/mariadb-platform/phpmyadmin/` owns the UI, proxy, network policy and personal SQL User manifest. HOME HTTPS → Traefik → oauth2-proxy → loopback Apache. The proxy checks the Authentik issuer and groups; PHP maps the proxy-provided subject to a fixed SQL login and reads its mounted Secret. Never select a login from a query parameter or client-supplied identity. No mapping must return 403; do not fall back to a shared owner login. TLS to the database is separate from browser HTTPS.

For a new reader verify the immutable Authentik UUID, create a distinct TLS-only SQL User/Secret, add a database-scoped Grant, then extend the PHP mapping **with that user's own login and Secret**, not just the list of subjects for the existing account. Roll the Deployment after a subPath config change. Grant `phpmyadmin-reader` and test access after fresh sign-in. On departure revoke SQL privileges, remove the mapping and group membership, and handle active sessions if immediate revocation is required. Never ask for a user's MFA to perform acceptance.

Troubleshoot in order: verify public DNS and Certificate Ready; anonymous HTTPS must redirect to Authentik, not display phpMyAdmin. For 403 distinguish gateway group denial from missing PHP mapping. For an empty schema list check the mapped SQL user's grants; for DB connection errors check writer EndpointSlice, CA, hostname and credential rotation. Never fix a TLS error by disabling verification. See the [tenant guide](../../../wiki/content/platform/mariadb.md) for connection checks and request examples.
