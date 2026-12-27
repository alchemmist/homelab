# Recovery evidence register

[Issue #963](https://github.com/alchemmist/homelab/issues/963) · Owner for
unaccepted budgets and copy destinations: homelab operator. Initial read-only
sample on 13 December 2026 around 16:57 UTC, not a live dashboard. **No row
has passed an independent restore in this review.** Preserve every source,
including released volumes. Binding, replication and local snapshots answer
different questions from recovery after a site or credential loss.

## Current evidence and outstanding gates

`Unprotected` means no accepted independent protection for this source in the
reviewed scope. `Unverified` means a potential recovery path needs evidence.
Neither status excludes an out-of-band copy. RPO/RTO are proposals, not SLOs.
All rows have unknown newest independently recoverable time and restore duration.

| Dataset | Observed location or authority | Status | Proposed RPO / RTO | Required evidence before acceptance |
| --- | --- | --- | --- | --- |
| Embedded etcd | Voters 0/2/4, local files on each | Unverified | 1h / 2h | Independent snapshot plus matching server token, integrity and synthetic isolated API reads |
| pg-critical | Primary 1, replicas 5 and 0, including Authentik | Unprotected | 5m / 1h | Independent base and continuity proof for chosen recovery point, roles and identity checks |
| pg-common | Primary 5, replica 0, includes n8n, bot and Grafana | Unprotected | 15m / 2h | Restore databases and grants, verify application data without active consumers |
| pg-internal | Single primary on 5; schoolbot database | Unprotected | Owner decision | Recover database with consistent attachment manifest and access policy |
| n8n | pg-common plus separate encryption key; not the historical SQLite claims | Unprotected | Inherits database target | Recover a matching key and encrypted records in an offline clone with triggers disabled |
| Wiki | Runtime claim on 5; three other bound claims without current Pod references | Unverified | 24h / 4h | Compare last edited revision with Git and verify clone-only read/write without publishing |
| NFS data | Single server on 0, includes schoolbot attachments and both Alertmanager state claims | Unverified | User files 24h / 4h | Independent file manifest and ACL restore; confirm notification state separately |
| RustFS | Data claim on 0; distinct from the Thanos claim using the same storage class | Unverified | By bucket | Independent object versions, checksums and IAM/key recovery, not same-host duplication |
| Historical metrics | Prometheus claim on 5, warm candidates on 1 and 5, NFS dependency | Unverified | 24h / 24h | Check complete blocks and read continuity across resolutions; preserve #905 holds |
| MariaDB | Two referenced local claims on 0 and 5 | Unverified | Owner decision | Map current writer and consistency boundary; verify independent database restore |

Use the [PostgreSQL catalog](../../data/postgresql/pgadmin-catalog.md) for
database scope and [platform guide](../../data/postgresql/postgres-platform.md)
for writer routing. Primary locations above are observations, not endpoint
settings. The released pg-critical async volume on 3 is **not** a fourth
current instance. [Retention #216](https://github.com/alchemmist/homelab/issues/216)
remains separate from proof of recovery.

- All three CNPG clusters reported the expected ready instances (3/3, 2/2,
  1/1). None exposed a configured backup section, plugin or successful backup
  timestamp. The Backup and ScheduledBackup lists were empty. The snapshot
  API was not served; that is not an exhaustive audit of storage appliances.
- K3s reported 25 ready local file records: 14 on 0, five on 2 and six on 4.
  The newest `status.creationTime` on each was around 09:00 UTC, almost eight
  hours before review. Even local metadata did not demonstrate the proposed
  one-hour freshness. No files opened, copied or paired with secrets.
- The old n8n backup CronJob was suspended. Leave it suspended. Its historical
  restore does not cover the current PostgreSQL source. No credential exports,
  test sends, paid inference, live workflows or restore into a live namespace.

## Repeat the storage identity check

From the repository root with the approved `Socrat` context and a private
0700 directory outside Git, select a new output file. Keep the report private.

```sh
(umask 077; set -C; python3 scripts/audit_storage.py --metadata-only > "$PRIVATE_REPORT")
```

This mode performs only PV, Pod and PVC API reads. It does not use SSH, inspect
filesystem contents or include backend paths. It is PV-centric; list unbound
PVCs independently. The three lists are sequential, not an atomic snapshot.
Recheck after churn and before drawing any conclusion about a writer. Preserve
PV UID and claim UID privately. Verify both Bound phases, claim namespace/name,
UID and reverse volume name. Nonterminal references include pending and
terminating Pods, not proof of a mount or write. Missing references are **not**
a deletion signal; host services and future consumers may still need the data.

| Sample | With nonterminal Pod reference | Without | Total |
| --- | ---: | ---: | ---: |
| Verified Bound, Retain | 43 | 23 | 66 |
| Verified Bound, Delete | 10 | 5 | 15 |
| Released, Retain | Not attributed | Not attributed | 6 |

All 17 NFS PVs named the same server on 0 (15 bound, two released). Six released
sources comprise four LMS volumes, the former PostgreSQL replica and an NFS
test claim. Delete-policy references include the primary Prometheus TSDB,
NetBird state and OpenHands data. Do not patch reclaim policies or delete
claims based on this register. Complete disk, host-path, site, key and writer
mapping privately before any storage change.

## Decision before a restore exercise

A periodic independent logical export has a smaller operational surface but
cannot demonstrate five-minute recovery points on its own. More frequent
physical copies plus continuous log retention require independent storage,
key custody, monitoring and restore drills. Measure data size, change rate,
transfer time and restore throughput before choosing a budget. The retired
[#372](https://github.com/alchemmist/homelab/issues/372) platform is not an
approved implementation. Do not recreate archives, credentials or schedules.

For each approved source record the sanitized copy ID, failure domain, source
time, restore start/end, verification result, newest proven record and next
exercise date separately from last backup success. Require an isolated target
with no production routes, callbacks or real external integrations. Stop on
uncertain authority, missing matching keys or ambiguous isolation. No restore
exercise is scheduled until the operator approves the source and destination.

See the [PostgreSQL copy options and capacity scenarios](postgres-copy-options.md)
for the first sizing sample. These calculations are not restore receipts.

See the [PostgreSQL maintenance stop conditions and reconciliation tests](postgres-failover.md) before host or relay work.
