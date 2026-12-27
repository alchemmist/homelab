# PostgreSQL independent copy options

Decision requested under [#963](https://github.com/alchemmist/homelab/issues/963).
No destination, recovery objective, expenditure or deployment is approved.
Keep the [recovery register](recovery-register.md) unchanged in status until
an independent restore succeeds. This proposal does not reopen #372.

## What the sizing sample measures

13 December 2026, 17:17 UTC. Select one instance per CNPG cluster using
`status.currentPrimary`, not the presumed preferred node. Sum the exported
`cnpg_pg_database_size_bytes` by Pod for the `cattle-monitoring-system/tablet-postgres-pulse`
job. Check the primary mapping again and discard samples spanning a role change.
Check series counts and oldest sample age separately. The follow-up age check
was under seven seconds for each selected Pod. These reads are not atomic.

| Cluster | Primary | Exported series | Database bytes |
| --- | --- | ---: | ---: |
| pg-critical | pg-critical-1 | 8 | 282,875,384 |
| pg-common | pg-common-2 | 20 | 3,260,737,260 |
| pg-internal | pg-internal-1 | 3 | 26,215,485 |
| Total | One primary each | 31 | 3,569,828,129 |

Series counts include system databases and are not an application inventory.
Do not sum replicas. The total is neither an export size nor a bound on a
physical backup. In particular, kubelet reported hundreds of GB used for each
20 GiB common claim, consistent with underlying filesystem accounting. Never
size a copy from those figures. Slot lag, temporary bytes and net database
growth cannot substitute for generated or archived WAL. No usable CNPG WAL
volume counter was found in the sampled series. Actual change rate is unknown.

## Two choices for the operator

1. **Lower operational cost, longer data loss window.** Periodic logical
   copies plus roles, grants, extensions, schema versions and a database
   manifest. Separate dumps need an explicit consistency boundary with other
   databases and files. A daily job can lose over a day including transfer
   and verification delays. Use only with a documented exception to the
   critical/common objectives; decide internal separately with schoolbot files.
2. **Preserve the proposed 5/15-minute objectives.** Evaluate independent
   physical bases and continuous WAL per cluster. Require matching major
   versions, timeline history, complete segments, tested replay and a bounded
   archive delay even during low activity. Include transfer and verification
   in the lag budget. Alert on the age of the latest *continuous recoverable*
   point and on missing observations, not just the newest uploaded object.
   No rate estimate or transfer success demonstrates continuity.

For either choice, require a destination outside the source power, storage and
administrative failure domains. Neither another bucket on the same RustFS nor
the NFS server on 0 qualifies. Prefer an isolated account with retention that
the production writer cannot shorten, restricted append access and separate
restore authority. Verify that encryption keys, application secrets and the
restore procedure remain available without this cluster or its SSO. Preserve
current access controls. Price stored byte-months, requests, egress and drill
compute separately after selecting a candidate, not from PVC requests.

## Reproducible sensitivity check

Use `scripts/recovery_capacity.py` with **packaged** bytes when measured. For
illustration only, substitute the database sum as one aggregate stream and
reserve half an hour of a hypothetical one-hour simultaneous restore for
provisioning, decryption, replay and checks. This is not a proposed common RTO.

```sh
python3 scripts/recovery_capacity.py --base-bytes 3569828129 \
  --retention-days 7 --base-interval-days 1 \
  --rto-seconds 3600 --nontransfer-seconds 1800
```

| Assumed daily log envelope | Base + log bytes | Average upload bit/s | Latest restore bit/s |
| --- | ---: | ---: | ---: |
| Unknown (omit flag) | Unknown | Unknown | Unknown |
| `--daily-log-bytes 1073741824` | 40,718,387,753 | 429,961 | 20,638,089 |
| `--daily-log-bytes 10737418240` | 118,027,799,081 | 1,324,746 | 63,587,762 |

Nine full slots (eight completed bases and one staging copy)
require 32,128,453,161 bytes in this example. Base-only transfer requires
15,865,903 bit/s of payload. For retention R days and base interval I days,
reserve `ceil(R/I) + 2` slots and `R + I` days of log coverage. The predecessor
is the latest base **at or before** the retention cutoff. At an exact daily
boundary, day 0 anchors the window, days 1–7 are newer and day 8 is staging.
No earlier base is required. Even when R is shorter than I, keep logs from
the anchor through the present: a one-day window with weekly bases can need
up to eight days of logs.

Restore assumes the latest completed, verified base is always at most I days
old, measured from its required replay start, not its upload completion.
This bound includes staging and verification of the next base. If it cannot
be guaranteed, budget additional replay bytes and time separately; the
scheduled cadence alone is insufficient. Assume no missed bases, one staging
copy and a conservative envelope for any rolling day. Do not use this estimate as an expiration policy: failed bases,
object lock, overhead, bursts, retries and slow verification need extra space
and throughput. Average upload does not bound peak archive delay.

Before choosing: obtain approved per-cluster packaged sizes and rolling WAL
volumes including busy periods, establish a destination and key custodian,
then measure isolated recovery at the selected point. Stop if timelines are
incomplete or external callbacks cannot be blocked. Record actual elapsed time,
verified source timestamp, consistency checks and an owner-approved next drill.

## Measure generated WAL separately from archive storage

For [#963](https://github.com/alchemmist/homelab/issues/963), use an authorized
read-only monitoring connection to one confirmed primary at a time. Run
[wal_sample.sql](../../../scripts/wal_sample.sql) twice in separate fresh
sessions (`psql -XAtq -v ON_ERROR_STOP=1`), saving only the two JSON rows in
order in a private file (0700 directory, 0600 file). The query does not read
WAL contents or request a switch. Do not grant extra privileges for a sample.
Check CNPG primary identity, Pod UID, role transition time and timeline before
and after. Discard on any change, error, missing row, clock adjustment or
uncertain continuity. Keep identifiers and raw samples out of Git and issues.

```sh
python3 scripts/wal_interval.py < "$PRIVATE_PAIR"
```

Keep exactly two nonempty JSON lines; a final line terminator is fine. Use the
unmodified SQL output: `timeline` is an eight-digit uppercase hexadecimal
string. All other fields, including both byte counters, must be JSON integers.
Do not quote numbers or round large identifiers through floating-point tools.
The offline reader exits 2 on invalid samples, server restarts, counter resets,
timeline changes or regressions. It cannot detect every failover or distinguish
all physical clones. `pg_stat_wal.wal_bytes` counts records, whereas the WAL
insert position also advances across page overhead and segment padding. Stats
can lag and the counters are not sampled atomically. Neither measures flushed,
replicated or uploaded bytes. Zero growth in a short interval is not a forecast.

14 December 2026, approximately 20:16:11–20:17:21 UTC. Same CNPG primary names,
transition times and timelines on either side; sampled sequentially, not a
simultaneous load test or a continuous role audit. Rates rounded to bytes/s.

| Cluster | Elapsed seconds | Record bytes | Record bytes/s | Insert advance bytes/s |
| --- | ---: | ---: | ---: | ---: |
| pg-common | 67.841 | 5,171,588 | 76,231 | 77,213 |
| pg-critical | 67.882 | 270,037 | 3,978 | 4,025 |
| pg-internal | 67.696 | 246 | 4 | 4 |

Do **not** multiply these rates by 86,400 for `--daily-log-bytes`. Measure
rolling complete days including busy periods and reconcile with actual
packaged archive objects, failed uploads and retention before sizing.
