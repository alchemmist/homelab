# API to etcd: measuring slow requests after an incident

Use the Prometheus instant query view at a fixed UTC end time. Compare two
one-hour windows excluding the intervention. Record the sampled leader,
process starts, successful scrapes, traffic by operation, applied progress and
client outcomes. Do not equate scrape count with availability. For the three
current API instances (0, 1, 5), expect 120 successful 30-second scrapes each.
Check `sum_over_time(up{job="apiserver"}[1h])` and
`changes(process_start_time_seconds{job="apiserver"}[1h])` separately.
Do not treat a partial pre-incident window as a controlled baseline.

## Which requests took more than ten seconds?

```promql
sum by (instance, operation, group, resource) (
  increase(etcd_request_duration_seconds_bucket{job="apiserver",le="+Inf"}[1h])
  - ignoring (le)
  increase(etcd_request_duration_seconds_bucket{job="apiserver",le="10"}[1h])
) > 0
```

This lists positive estimates only. Classic buckets are cumulative and include
the boundary. Subtract matched buckets **before** aggregating, not one
instance's aggregate from another. `increase` handles observed resets per
series but extrapolates, so these are estimates, not individual audit events.
Blank results do not prove zero. Missing pairs do not participate. Inspect
coverage for the threshold in question before interpreting absence.

## Are Lease operations also slow?

```promql
sum by (instance, operation) (
  increase(etcd_request_duration_seconds_bucket{job="apiserver",resource="leases",le="+Inf"}[1h])
  - ignoring (le)
  increase(etcd_request_duration_seconds_bucket{job="apiserver",resource="leases",le="1"}[1h])
)
```

This includes **all** Lease objects. Neither controller identity nor the
end-to-end renewal duration can be inferred. Compare GET and update separately
with renewal timestamps and the first exiting controller's journal. A slow
LIST of another resource is not a failed renewal. Repeat with `le="5"` to
separate longer stalls. Do not change election deadlines based on these counts.

## Which observed Lease series lack a usable bucket pair?

```promql
count_over_time(etcd_request_duration_seconds_bucket{job="apiserver",resource="leases",le="+Inf"}[1h])
unless ignoring (le)
(
  (count_over_time(etcd_request_duration_seconds_bucket{job="apiserver",resource="leases",le="1"}[1h]) >= 2)
  == ignoring (le)
  count_over_time(etcd_request_duration_seconds_bucket{job="apiserver",resource="leases",le="+Inf"}[1h])
)
```

This flags observed total buckets without the same number of threshold
samples or with fewer than two observations. Apply identical selector changes
to the coverage check when changing resource or boundary. It cannot detect
entirely absent totals, equal counts with different timestamps or shared gaps.
Verify expected instances, traffic and fresh successful scrapes independently;
unknown coverage is not a clean result. Use the [HA runbook](k3s-ha.md) for
native checks. No request bodies, object names or secret values are required.

## Is the watch cache checker contributing to LIST latency?

In Grafana **Nodes → Control plane**, compare the ConfigMap and Secret LIST
panel with consistency checks for the same API instance and resource. Compare
Lease GET and update separately. Use the `apiserver` job only: K3s can expose
similar counters on a kubelet scrape. These are rolling two-minute estimates,
not distinct incidents. Do not sum successive chart points. An idle counter
can produce zero. A missing bucket, unequal sample counts or a failed scrape
can remove data. Check coverage and traffic before drawing conclusions.

The [K3s Kubernetes fork](https://github.com/k3s-io/kubernetes/blob/v1.36.5-k3s1/staging/src/k8s.io/apiserver/pkg/storage/cacher/delegator.go#L319-L394)
schedules jittered checks with a five-minute base interval. The checker reads
cache and storage at a matching revision and compares digests. A successful
check can still involve slow storage reads. A checker error is not the same
as a digest mismatch. Investigate either independently of request latency.

For time attribution, use the same end times on a 30-second grid and shorten
both chart windows to one minute. Require two samples per counter. Compare
**positive steps**, not extrapolated magnitudes. In the 13 December 2026
18:48–20:21 UTC replay (excluding the first evaluation), all 29 positive
(instance 5, resource, time) steps for these slow LISTs coincided with successful
checks of that resource. The reverse also held in this sample. This is a lead
for investigation, not a request trace: other callers can share a scrape,
checks may page, and separate counters can cross scrape boundaries. It does
not explain the underlying transfer time or establish a cause of lease loss.
Do not disable consistency checking or change election settings on this basis.
