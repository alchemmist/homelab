# Socrat PostgreSQL operations — 2026-11-20 cutover

For new projects, register the database in the [access catalog](pgadmin-catalog.md) and verify SQL grants after migrations. See [pgAdmin](pgadmin.md) for human access. The cutover list below is historical.

All application writes use the cluster `-rw.postgres.svc.cluster.local` endpoint with verified TLS, never a pod or a fixed node. `pg-common` owns `umami`, `certification`, `lms`, `socrat`, `litellm`, `registry`, `n8n`, `grafana`; `pg-critical` owns `authentik`. Common normally starts on socrat-0 NVMe with an asynchronous socrat-5 HDD copy. Critical uses ANY 1 of two standbys across 0/1/5. Ask CNPG for `.status.currentPrimary` before any primary-only operation. LMS HA is hibernated, not a production source; its old dump schedule is suspended. Neither cluster has a recurring independent backup or PITR.

Acceptance receipts: Umami 27 table counts; Certification 3 table digests and advancing workflow heartbeats; LMS 11 table digests; Socrat Bot 17 table digests and sequence values (final transfer Job timed out after restore; contents independently compared); LiteLLM 91 table counts and sequences; Authentik 230 table counts and sequences, worker/server TLS and OIDC discovery (first rehearsal failed, retry succeeded); Harbor 49 table digests, sequences and separate robot push/pull. Application ACL audit: each of the seven runtime roles has CONNECT only on its own *application* database, excluding built-in/maintenance databases. This is not CPU, I/O or superuser isolation.

Browser acceptance: use a private window, open LMS, log in using your own MFA and verify a protected page. Discovery, HTTP redirects and existing sessions do not prove a new login. Do not share credentials or MFA codes.

## CA rotation

Inventory deployed volume refs before rotating. Sources are `postgres/pg-common-ca` and `postgres/pg-critical-ca`. Distribute ONLY the public `ca.crt` to the actual client ConfigMap/Secret: Umami and n8n/Certification use `pg-common-ca` ConfigMaps, Harbor uses the same ConfigMap name; LMS uses secret `lms-pg-common-ca`, Socrat Bot and LiteLLM use secret `pg-common-ca`; Authentik uses secret `pg-critical-ca`. Preserve their namespaces and object types; never propagate `ca.key`. Prefer staged overlap: trust old+new PEM first, restart/reload clients as required (Node reads NODE_EXTRA_CA_CERTS on startup; drain n8n), then rotate the server chain using the CNPG procedure for the installed version. Verify new connections by service DNS with strict hostname validation and wrong-CA rejection, app readiness and worker writes. Remove the old CA only after every client and standby has reconnected. Do not restart every consumer together or disable verification.

## Retention

Exception authorized 2026-11-22 for six individually verified legacy source claims (Certification, Harbor database, Authentik, LiteLLM, standalone LMS and Socrat Bot) and the old Umami PGDATA only. No exception for lms-ha, shared volumes, archives, NetBird, Secrets, or current database storage.

Original retention policy: never prune all retained volumes. Keep source PVCs and Umami `/srv/umami/postgres` on socrat-0 for at least 14 full days after the corresponding cutover. For this batch do not review for disposal before **2026-12-05 UTC**. No automatic deletion. Compare the recorded PVC UID, PV name, mount/host, live consumers and Git references first. Decide explicitly whether a separate restorable copy is needed; no ongoing PITR. Deleting a retained source is not rollback; restoring the old DSN would discard subsequent writes. Do not delete working CA/DSN/robot/OIDC secrets, registry blobs or backup archives.

## Monitoring after cutover

LiteLLM and Umami keep separate TCP probe identities but both check `pg-common-rw:5432`; neither probe authenticates to its database. The active OTel scrape bundle (not just the ServiceMonitor) must use the new endpoint. The production LMS web rule stays enabled. Its experimental `lms-ha` readiness and dump rules apply only when that experiment is active. The production replication rules check the current primary of each tier. The former LMS dump tile now shows the common primary’s streaming standby count (expected 1; missing telemetry is unknown). Neither this count nor retained LMS dumps certify a backup.
## Live checks and troubleshooting

`kubectl get clusters.postgresql.cnpg.io -n postgres` reports instances and primary. Check `pg_stat_replication` on that primary; `pg-common` normally has one streaming async peer and `pg-critical` two streaming candidates in quorum mode. Cluster-local ingress policies in `charts/postgres-platform` allow same-cluster CNPG traffic, operator management, native metrics scraping and designated client workloads. The bot is hostNetwork: host-source exceptions are not per-process authorization. TLS and per-database grants remain necessary. Test new clients with a fresh connection, since an existing pool is not proof that a policy permits new connections.

## Offline manifest finding disposition — 2026-11-22

The manifest scan reports five dangling policies/peer selectors and two dangling primary-metrics Services for this owner. They are not safe to "fix" by broadening selectors, adding placeholder Pods, or deleting isolation. CNPG creates the database Pods from the four Cluster CRs; generated Pods carry `cnpg.io/cluster` and `cnpg.io/instanceRole` labels. The primary-metrics Services intentionally select only the current primary, so CNPG failover transfers the selected endpoint by changing the role label. The four tier policies intentionally select all Pods in their CNPG cluster to retain replication and failover traffic. These generated Pods are absent from static Helm output, which explains the dangling-object findings; do not treat a rendered CNPG CR as a Pod.

`tests/medium/test_postgres_platform_render.py` renders the actual enabled chart and checks those generated-label contracts, primary-to-replica role selection, all five policy identities, intended client namespace set, and the restricted probe peer/port. This is offline selector-contract coverage, not a NetworkPolicy/CNI or live failover test. Cross-owner app pod labels/connection paths and CNPG runtime promotion still require source/runtime evidence before any selector change. Keep the findings as explicit residual scanner limitations pending an owner-approved way to validate operator-generated resources; no policy or Service was weakened to clear them.

The native otel-cluster Prometheus receiver scrapes primary-only services; `up{job="postgres-platform"}` must report two live targets. Six `socrat-postgres-platform` rules cover missing data, replica availability, delay/retained WAL, required sync observations and host root disks (0/1). Existing socrat-storage rules cover root and the HDD on node 5. Confirm rule health in Prometheus, not only a green Argo application. These are availability signals, not proof of backup integrity or a tested page to the operator.

Retention follow-up: [issue #216](https://github.com/alchemmist/homelab/issues/216). Hold is intentional; the issue is a review, not a deletion timer.

`pg-critical-async` is a single-instance CNPG replica cluster pinned to socrat-3. It follows `pg-critical-rw` over verified TLS, outside the two local quorum candidates. Expect three streaming peers on the source primary. The extra peer is neither a synchronous acknowledgement nor an independent backup.

## n8n cutover receipt — 2026-11-21

Production commit `efe90e16` switches n8n to `pg-common/n8n`. With the source stopped, verification matched 12 workflows, 15 encrypted credentials and 10,189 execution/history rows in each of `execution_entity` and `execution_data`. Workflow and encrypted credential content matched. Five ID sequences were advanced before startup. Import required `SET ON PARAMETER session_replication_role`; the temporary import role and Secret were removed. Do not grant that permission to the runtime role.

Acceptance: 7 active workflows, runtime connections over TLS 1.3, new executions in PostgreSQL, readiness HTTP 200 and Argo Synced/Healthy. The PVC remains mounted for non-database files. Its SQLite file is stale after cutover: do not revert the Helm switch as a rollback without reconciling subsequent writes. The SQLite-specific CronJob is suspended.

## Grafana cutover — 2026-11-21

`9d62ca67` selects `pg-common/grafana` via verify-full; `06470aec` narrows the network grant to the Grafana workload in the monitoring namespace. A cold-source SQLite transfer preserved all 87 application table counts (15,793 rows), using PostgreSQL-native schema/migration history and reseeding sequences. Production readback after provisioning: 59 dashboards, 8 folders, 859 permissions, 7 rules and 5 datasources. Resource, permissions, dashboard ACL and alert-rule digests matched; datasource provisioning rewrote ciphertext. Real Thanos and Loki reads via Grafana Viewer passed, runtime PG sessions used TLS 1.3, and the public health endpoint reported `database: ok`. No synthetic notification or interactive SSO login was used.

Keep `grafana-socrat5` for plugins/files; its SQLite file is stale, not a rollback for new writes. The startup guard now checks for imported PG data. For future maintenance, note that the identity-namespace public Grafana proxy is in an earlier Argo wave and its readiness depends on Grafana. When resuming from zero this can block the backend rollout; reconcile the exact committed backend Deployment before waiting on proxy readiness.

## Open WebUI cutover — 2026-11-21

`1cf4d2ed` starts Open WebUI on `pg-common/open_webui` after a cold SQLite transfer. PostgreSQL-native Alembic schema at `0bd252b206fb`; all 48 tables / 802 retained rows matched before startup. Only approved FK orphans excluded: 4 OAuth sessions without users and 14 file links without chats. Production readback: 6 users, 24 chats, 129 chat messages, 117 file links, 4 notes and 131/131 referenced files on `open-webui-socrat5`. Runtime PostgreSQL sessions from the app pod used TLS 1.3 with verify-full configured. `/health/db` and `/api/config` returned 200; anonymous chat access returned 401. No interactive user login or model generation was performed. Keep the PVC for uploads; its SQLite file is stale after cutover. Do not roll back onto that file without reconciling newer writes.

## Wishlist cutover — 2026-11-21

App `da985ad` and GitOps `4af380e3` run Wishlist on `pg-common/wishlist`, verify-full TLS, with the SQLite PVC retained but no longer authoritative. After quiescence, the importer checked integrity and every retained field across all 100 rows / six tables, added Unicode lookup keys, and reset identity sequences. Production public wishlist API returned 19 items and 69 photo references; inventory metrics read the new backend successfully. Synthetic competing reservations on a separate PostgreSQL test returned 200/409. Do not revert to stale SQLite after new writes.

## Monori cutover — 2026-11-21

Application `98bad5e`, GitOps `093df221`. Cold import compared all fields in 16 SQLite tables to native PostgreSQL, and checked keyed receipts for 23 account totals, 22,030 transactions and both legs of 59 transfers. Four users. Live Monori backend and separate SQL-console login verified with TLS 1.3. Console is an audited single-statement PostgreSQL data console (read-only reads, confirmation, dry run, result limits, scratch DDL); not a cluster or application-schema administration shell. Local tests: 268 PG integration cases including 16 console cases, 699 original backend tests. Preserve the existing PVC for session/encryption keys. SQLite is stale: never switch back without reconciling subsequent PG writes. No real banking sync or interactive SSO performed. The import owner is NOLOGIN with no password; the server and console logins are not database owners.

## Wiki accounts — 2026-11-21

Theme/runtime `alchemmist/hugo-docs@dea0a89`, GitOps switch `3c0c68db`. Stopped the single writer, transferred and compared every field in 7 tables (3 users, 1 preference, 6 sessions, 1 API token, 2 OIDC identities, 5 OIDC session links, 1 schema metadata row). Dedicated `pg-common/wiki`, verify-full, TLS 1.3 verified from live runtime. Read accounts with production observer overlay; public native OIDC redirect preserves Authentik groups scope. First provider discovery timed out; subsequent check succeeded. No interactive user login or content write. Original PVC retains Git repository, generated site and files. SQLite snapshots are historical, not fallback databases. Rehearsal database and temporary access removed.

## OpenHands Automations — 2026-11-21

GitOps `b6d787c6`, native Agent Canvas automation backend 1.32.1 on `pg-common/openhands_automations`. One writer stopped; native Alembic revision 037 matched and every field in the 13 application tables matched in a single transfer transaction. 1 automation, 2 runs; verified authenticated list/detail/run history on the running application before and after. No job was triggered. Both migration and runtime drivers rejected wrong CA and wrong hostname in rehearsal. Verify-full TLS, dedicated Secret/role, bounded connection pool. Startup migrations disabled: for upgrades run native Alembic with a validated SSLContext, not a weaker SSL mode. Keep the existing PVC for conversations, workspaces and files. SQLite is historical only. Temporary rehearsal DB and network grants removed.

## NetBird — pg-critical only

`2debaa7c` moves management, activity, reverse-proxy access logs and embedded Dex to `netbird`, `netbird_activity`, `netbird_access`, `netbird_idp` on `pg-critical-rw`. Never use `pg-common` for these stores. Server v0.83.2, dashboard v2.98.0. Cold pre-start comparison: 40 management tables / 86 rows, 2 activity tables / 167 rows, 1 empty access log table and 12 Dex application tables / 10 rows. Retained the PostgreSQL-native Dex migration ledger (22 vs SQLite's 23); preserved the three historical peer-status columns. PG timestamps have microsecond precision. TLS 1.3 observed for all four; Dex verifies the critical CA via SSL_CERT_DIR because the upstream DSN translator drops sslrootcert. Unchanged public OIDC signing keys; all five managed peers reconnected to management and signal. `netbird-runtime-pg` is now the authoritative server config Secret, preserving the original encryption/session secrets. Do not switch back to the stale SQLite files. Geolocation assets and original PVC retained.

## Legacy workload cleanup — 2026-11-22

Removed only verified zero-replica controllers for the former LiteLLM, LMS, LMS certification, Umami, Authentik and Socrat Bot DBs, plus retired Kuma and its MariaDB. Removed their dead Services and dedicated policy/config objects. The pre/post Helm rendering diff for live applications contained only deletions of retired objects; no active workload or PVC changed. Removed the Kuma-only DB Secret. On socrat-0 verified MariaDB markers and absence of live path consumers, then emptied only `/srv/uptime-kuma-mariadb` (216700 KiB). Gatus still returns 45 monitored endpoints and its Argo application is Synced. Other DB source storage is under the retention rule above. The three currently bound lms-ha PVC UIDs differ from the historical inventory: do not match them for disposal by name alone. NetBird source data remains intact pending data-plane acceptance. No backup archives, source SQLite files on shared application volumes, or working credentials were deleted.

Early-disposal receipt, 2026-11-22: each of the six named legacy PVC UIDs and PV claimRefs matched the inventory. Checked namespace consumers, node/path, PG_VERSION/global/pg_control, absence of running postmaster, external tablespaces and nested mounts, and the expected dedicated PGDATA layout. Old data directories were emptied and verified; removed all six PVCs/PVs using UID preconditions. Disk usage before erasure (KiB, `du -sk`): certification 66128, Harbor DB 98432, Authentik 267780, LiteLLM 883896, standalone LMS 64632, Socrat Bot 192764, Umami 148368. Registry object data, current CNPG volumes, all lms-ha volumes, NetBird, shared application PVCs, archives and live Secrets excluded.

## Boardgames

Only production uses `pg-common/boardgames`. The database owner `boardgames_migrator`
and restricted runtime `boardgames_api` have separate basic-auth Secrets in
`postgres` and matching client service files in `boardgames`. Keep the CNPG and
client copies aligned during rotation. The public CA is `boardgames/pg-common-ca`.
The access catalog reserves non-login groups only. No human admission or dev
connectivity is implied. See the [cutover runbook](../../applications/boardgames/production-db.md).
