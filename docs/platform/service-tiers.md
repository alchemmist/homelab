# Socrat reliability objectives

The [machine-readable register](service-tiers.yaml) is the initial scope of
[#968](https://github.com/alchemmist/homelab/issues/968). Tiers describe required
outcomes, not present availability, replica counts or scheduling priorities.
The homelab owner (`alchemmist`) decides objectives and exceptions. Each row
identifies the owning Git sources, operator guide, diagnostic dashboard, client
outcome and the issue responsible for closing the evidence gap. Dashboard keys
refer to `charts/monitoring-k3s/dashboards/<key>.json`; those dashboards are
starting points, **not** end-to-end availability measurements.

## Proposed budgets, not measured SLOs

| Tier | Rolling 30-day target | Maximum entire bad minutes | Acceptance in addition to the budget |
| --- | ---: | ---: | --- |
| T0 | 99.90% | 43 | Critical function survives any single machine loss |
| T1 | 99.90% | 43 | Client failover and integrity verified |
| T2 | 99.50% | 216 | Bounded service recovery verified |
| T3 | None | Not scored | Owner can recover manually |

Floor the permitted bad slots to whole minutes: 43.2 permits 43, not 44.
Use a 14-day baseline to review targets before enabling burn alerts. One UTC
minute is a slot for continuously observed paths. Record **good** only when all
required observations meet the stated outcome and time bound. Any confirmed
failure makes that slot **bad**. Missing, stale, partial or contradictory
observations without confirmed failure are **unknown**. A failed observer alone
is not an application failure. For 43,200 expected slots, the lower and upper
success bounds are `good / 43200` and `(good + unknown) / 43200`. Report coverage
alongside both bounds. Mark breached if even the upper bound misses the target;
otherwise mark unknown if any slot is unknown. Green requires 100% coverage
and a lower bound at or above target. Never shrink the denominator
because data is missing. Count planned maintenance exactly like unplanned downtime.
T0 survival is an independent gate: a single-machine outage that breaks the
critical function fails that gate even if the monthly budget still passes.

For event-driven paths (workflow, bot, login and SPI), use eligible events,
not minutes without traffic. Count a missing receipt as unknown unless a missed
deadline is independently established. Zero eligible events is unobserved, not
100%. The minute budgets above do not apply to those paths. No synthetic login,
payment, workflow, message, inference or production write is authorized here.
Backup freshness, independent restore and RPO/RTO remain separate gates under
[#963](https://github.com/alchemmist/homelab/issues/963).

## Dependencies that change the decision

Failure domains identify selected shared risks, not an exhaustive topology.
Use the same host ID across services: losing `socrat-5` affects both an API
endpoint and the single Prometheus placement. A component label such as
`prometheus-5` alone would hide that overlap. The `recovery_owner` coordinates
restoration and verifies the client outcome; `decision_owner` approves targets
and exceptions. Neither field grants access.
The register models selected serving and recovery dependencies, not every RPC.
A lower-tier edge needs an explicit issue in `weaker_dependencies`. Trace the
full path before claiming failover; an exception documents work, not acceptance.

- **Alert delivery is T0, not every application involved.** The current route is
  Prometheus → Alertmanager → n8n → Socrat Bot → Telegram. Both Alertmanager state
  claims use shared NFS. Two n8n mains do not duplicate the one workflow worker.
  The [n8n chart](../../charts/n8n/templates/_helpers.tpl) requests queue mode.
  Treat Redis as a notification dependency until runtime execution mode and
  worker consumption are verified; a configured variable and a Ready worker
  alone do not prove this route. Both n8n and the bot depend on pg-common.
  Until an independent receiver verifies loss of this chain, T0 is unproven.
  Track [#965](https://github.com/alchemmist/homelab/issues/965), including the
  single Prometheus placement on socrat-5. Do not use SPI or Grafana as the only
  witness of this failure.
- **API and quorum are distinct.** Preserve API nodes 0/1/5 and voter nodes 0/2/4.
  A surviving majority needs an API path and a reachable client. Single-machine
  loss is not site loss. See the [failure matrix scope](kubernetes/k3s-ha.md).
- **Ingress and login are distinct.** Correct TLS and redirects are not proof of
  successful MFA or a functioning PostgreSQL writer. Login acceptance needs an
  approved owner observation, not an unattended browser.

## Read-only baseline, 2026-12-13 around 12:58 UTC

Local Prometheus showed three fresh voter leader observations (90-second bound),
three API scrape targets up, two CoreDNS and two probe exporter targets up,
30/30 mesh directions reporting reachable and one observed synchronous standby
for pg-critical. Kubernetes showed Authentik 3/3, CoreDNS 2/2, n8n main 2/2,
n8n worker 1/1 and bot 1/1. This snapshot proves neither historical coverage nor
N−1. No control-plane, database or routing changes were made to measure it.

Next collect independent, timestamped outcomes for each T0/T1 path. Record
expected vs observed clients, observation age, failure domain, maintenance,
missing slots and the accountable follow-up. Keep private receipts out of Git.
Revisit weaker dependencies after the baseline and before any tier promotion.
