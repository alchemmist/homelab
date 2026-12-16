# Independent heartbeat acceptance

[Alert delivery](README.md) and [#965](https://github.com/alchemmist/homelab/issues/965).
This is an offline receiver rehearsal, **not an installed watchdog**.

## Why two receipts

The default route in `charts/alertmanager/values.yaml` groups by namespace and
alert name, waits 30 seconds, groups updates every five minutes and repeats
a notification after 12 hours. It has one webhook receiver. A firing Watchdog
series proves local evaluation, not receipt. A webhook success does not prove
that the worker completed, the bot sent a message or the subscriber received it.
Do not shorten the default route or send test alerts through production.

A future external observer needs two separately authenticated streams:

- `monitor`: a fresh evaluator pulse via a dedicated path bypassing the primary
  notification workflow. Never re-timestamp a cached firing alert as a pulse.
- `primary`: a matched end-receiver acknowledgement for a dedicated canary
  following the primary delivery chain. Use the original canary time, not
  webhook acceptance, provider enqueue time or receipt of an unrelated alert.

Both streams require a dedicated cadence (proposed 60 seconds), not the
existing repeat interval. Place the observer, clock, durable receipt store and
fallback notifier outside the monitored cluster and its power domain. Avoid
shared dependencies on cluster DNS, ingress, mesh relay, pg-common, Redis,
Grafana, Thanos, SPI, n8n and the primary messaging provider. A remote VM using
the same tunnel and notification route is not independent. Verify loss of the
observer separately from another location before accepting the design.

| Monitor | Primary | Interpretation |
| --- | --- | --- |
| Fresh | Fresh | Both canaries observed, not proof of every subscriber |
| Fresh | Missing | Investigate primary transport and its acknowledgement path |
| Missing | Fresh | Investigate evaluator and dedicated pulse path |
| Missing | Missing | Shared outage or observer connectivity possible; use independent escalation |
| Unknown | Either | No monitor verdict; check receiver coverage and preserve other evidence |

## Replay sanitized receipts

Run `python3 scripts/heartbeat_audit.py < private-ticks.json` offline. Input is
an ordered JSON array, one row per receiver tick. `at` is the observer's UTC
Unix second. Optional `monitor` and `primary` are the newest **verified original
send seconds** received by that tick. Supply empty ticks even during total loss.
Do not generate ticks from silence in a sender log. Before export verify source,
nonce, clock synchronization and acknowledgement binding in the trusted receiver.
The script does not authenticate data. Never include request bodies or secrets.

```json
[{"at":1797120000,"monitor":1797120000,"primary":1797120000},
 {"at":1797120030},
 {"at":1797120060,"monitor":1797120060}]
```

Replay starts unknown. A receipt must be at most 60 seconds old. Late or
repeated delivery cannot extend freshness. Future timestamps invalidate the
input. Age reaches missing at 270 seconds; ticks at most 30 seconds apart bound
**detection** to five minutes, not external escalation latency. Gaps over 30
seconds restart both paths unknown, requiring new evidence. Subsequent silence
is measured from restart. Use `through` to check export freshness independently:
a stopped observer cannot report its own death. Exit zero means valid replay,
not healthy paths. Exit two means invalid input.

## Fixture evidence and outstanding acceptance

Run `uv run --locked pytest -q tests/medium/test_heartbeat_audit.py`. A child
process receives only synthetic ticks on stdin. The simulated UTC timeline on
2026-12-13 starts fresh at 00:00:00. Withhold monitor, primary or both: only
withheld streams go missing at 00:04:30, then recover at 00:06:00. With both
streams present there is no loss transition. A six-minute receiver gap instead
returns unknown. No Grafana or Thanos query is used in the decision.

Still required: approved receiver location and alternate transport, authenticated
isolated sender and receiver trials, actual failure and recovery timestamps,
independent fallback acknowledgements and latency, clock-skew and restart tests,
and a reviewed production rollout. Store private receipts outside Git. The
fixture timestamps are not production observations or notification receipts.

## Match fallback delivery separately from detection

Use `python3 -m scripts.heartbeat_receipts < private-trial.json` from the
repository root for one isolated trial. This is a comparator, **not** a
receiver or authentication mechanism. First verify at the independent fallback
recipient that each receipt binds the trial nonce, path, original transition
and final delivery. Exclude unrelated messages. Confirm clock synchronization
and one-second resolution, then project only these fields into a private file:

- `withheld`: predeclared path names (`["primary"]`, `["monitor"]` or both).
- `ticks`: the receiver tick array above. Begin with both streams fresh, retain
  every tick through the final receipt and reject observer gaps over 30 seconds.
- `receipts`: array of `{ "path": "primary", "event": "firing", "observed":
  1797206670, "received": 1797206677 }` objects. `observed` is the original
  receiver transition second, not retry time. `received` is the fallback end
  receipt second. Use `recovery` only for a return from missing to fresh.

Exit 0 requires at least one full firing/recovery cycle on each planned path,
no other paths cycling and one matched receipt per transition in nondecreasing
receipt time per path. Exit 1 means incomplete, unexpected or reordered cycles;
a missing receipt has null delay. Exit 2 rejects malformed evidence, unbound or
duplicate receipts, receipts before detection or beyond the last tick, missing
baseline or coverage gaps. Preserve the private originals for investigation.
No delay budget is assumed: compare each delay separately against the approved
objective. A late notification can match without being timely.

`tests/medium/test_heartbeat_receipts.py` uses synthetic UTC 2026-12-14
00:00:00 baseline, 00:04:30 firing and 00:06:00 recovery, with simulated
receipt delays of 7 and 4 seconds. No network or provider is involved. These
numbers are not evidence of delivery outside the cluster.
