# Querying the bounded metrics rescue receiver

In Grafana Explore, select **Metrics rescue (VPN, n8n, OTel up; 24h)**.
This is not the default datasource and is not connected to production Thanos.
It holds at most 24 hours (also capped at 8 GB). It is not a permanent archive.

Two paths on socrat-5 answer different questions:

- The `socrat_vpn_*`, `cnpg_n8n_activity_starts` and OTel `up` mirror receives
  the same samples as the primary. This survives loss of samples in the
  primary TSDB, not loss of the collector on socrat-0. It does not duplicate
  the primary's native `tablet-postgres-pulse` scrapes.
- `rescue_source_vpn_*` reads the socrat-2 node exporter's textfile collector
  directly, without socrat-0 or the primary collector. It retains only three
  aggregate gauges; never account identities. Its sampling timestamps are
  independent; do not sum it with the mirror. Its own scrape health is
  `up{job="rescue-vpn-source"}`; exclude this job when comparing mirror parity.

### Distinguish scrape failure from a missing target

Use this instant query in the rescue datasource. With one expected witness,
`1` means a fresh successful scrape, `0` a fresh failed scrape, and an empty
vector means unknown (absent, stale, future timestamp or multiple series).
A query error is also unknown. Never convert missing data to zero. The 15s
window is three 5s intervals and does not attest textfile freshness.

```promql
up{job="rescue-vpn-source"}
and (time() - timestamp(up{job="rescue-vpn-source"}) >= 0)
and (time() - timestamp(up{job="rescue-vpn-source"}) < 15)
and on() (count(up{job="rescue-vpn-source"}) == 1)
```

This is a manual diagnostic, not an installed rule. A zero does not identify
DNS as the cause. Check the target error separately and use the following
validity checks only after confirming a fresh successful scrape.

For an independent observation of active accounts, retain both validity checks:

```promql
rescue_source_vpn_active_clients
and on(instance) (rescue_source_vpn_collection_success == 1)
and on(instance) (time() - rescue_source_vpn_collection_timestamp_seconds < 90)
```

A missing result means unknown, not zero. Source loss, a stale textfile, or
loss of socrat-5 still affects this path. This query cannot reconstruct an
interval from before the receiver started. Do not copy its results into the
historical primary under primary labels. Keep n8n reconstructions from
retained execution records separate from observed metric samples as well.

For workflow activity, `rescue_source_n8n_activity_starts` is an independent
30-second scrape of the existing CNPG metrics Service. It uses no database
credentials and only retains success/error/other counts for the source's
five-minute window. Do not interpret these overlapping windows as additive
counters. Require `up{job="rescue-n8n-source"} == 1` and fresh samples;
exclude both `rescue-.*-source` jobs from OTLP mirror parity. Independence
here is from the collector and primary *Prometheus*, not from PostgreSQL:
if the DB primary or its exporter fails there can still be a gap until the
metrics Service follows a healthy primary. Do not fill that interval with zero.
