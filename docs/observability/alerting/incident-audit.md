# Socrat incident audit — 2027-01-01 UTC

Read-only observations around 11:18–11:24 UTC, not an activation receipt. Counts from different calls are not atomic. No subscriptions, silences, rules, workflow state or workloads were changed. Do not treat this report as clearance to enable delivery.

## Where the volume comes from

The local Prometheus rules API returned 263 healthy alert definitions with 227 names: 53 critical, 201 warning, seven info and two none. Healthy evaluation does not prove correct coverage. [Inventory](rule-inventory.csv) records the source, Argo tracking application, interval, hold period and SHA-256 of expression plus labels. There were no identical expression/label hashes. Repeated names include 16 per-CronJob RabbitMQ checks and four API burn rules. Two observer rules lack Argo tracking; see `deploy/platform/rancher/public-entry/templates/observer-alerts.yaml`. Tracking identifies deployment ownership, not an on-call person.

Rancher service endpoints point at the dashboard proxy. The stack endpoints expose one Prometheus pod and two Alertmanager pods. Do not count proxies as independent evaluators. `monitoring-k3s-shared-registry` owns the replacement `KubeNodeNotReady` (`charts/monitoring-k3s/templates/rules.yaml`); the disabled bundled rule is not evidence of drift. `prometheus` owns `general.rules` including Watchdog and the custom Job rule. `monitoring-k3s` was Synced/Progressing, while `prometheus`, `alertmanager` and `rabbitmq-platform` were Synced/Healthy.

A single Alertmanager groups response contained 86 active members in 45 groups, including 18 groups of pod readiness alerts. An adjacent alerts response had ten suppressed entries. The earlier 83-active snapshot is a separate baseline, not a second population. Neither count measures sends. The Git route groups by namespace and alert name with 30s wait, 5m interval, 12h repeat and resolved notifications. Verify effective routes, silences and any extra receivers before cutover.

| Observation | Evidence and operator action |
| --- | --- |
| Node and pods | Five of six nodes Ready. `socrat-3` Ready condition changed at 2026-12-30 07:25:47 UTC. 31 of 37 pod alerts matched current assignments there. Six pods had no assignment; separate Pending inspection showed Unschedulable. Check constraints and capacity independently. Historical UID binding is still required. |
| RabbitMQ | Eight Pending delivery pods on that node were created at 07:25:00 UTC, 47 seconds before the Ready transition. The alert checks missing or older-than-600s CronJob success, **not queue lag**. The SPI delivery schedule uses Forbid and last succeeded at 07:20:28 UTC. Review blocked runs and credential expiry separately before remediation. Do not manually replay delivery. |
| Failed jobs | 11 firing instances at a later query: monitoring 4, RabbitMQ 3, monori-beta 2, kosm-platform 2. The rule already excludes superseded failures for selected owners. Check each owner and deadline before generalizing that logic. |
| Service and network | Both negative service probes reported `vllm`. This is not two proven independent failures. Check service expectations and endpoint readiness. Five peer alarms and incomplete mesh measurements require path evidence; do not infer loss of every service. |
| Thanos | Cascade stale and compactor scaled down were firing. Historical gaps remain unknown, not zero. Check freshness separately from local evaluation. |

## From webhook to recipient

`services/spi/integrations/n8n/alert-workflow.json` selects the custom AMQP webhook with publication disabled. Its node validates up to 200 alerts and 512000 bytes, submits `/enqueue-group` to SPI and only conditionally submits `/group` to the publisher. A partial failure returns 503, so retries must be idempotent on both legs. The HTTP reference workflow instead splits one item per alert. The deployed n8n workflow revision is not attested by these files.

Both `automation/bot-alerts` and `bot-failures` had zero desired and ready replicas. `socrat_amqp_up` was zero for those lanes and one for `bot-spi` and `bot-wishlist`. Pending, uncertain and quarantined metrics summed to zero at inspection. These are not proof of empty upstream ledgers or user receipt. SPI and n8n each had one ready deployment replica.

The deployed bot image pin matches [the handoff](../../socrat-bot/amqp.md). At bot commit `fd2f6d39`, `src/socrat_bot/escalation.py:route` already locks the incident key, snapshots recipients on a fresh firing generation and treats resolved SPI keys as terminal. Keep its recipient ledger, forum policy and outbox; do not create a second fan-out path. This code alone does not establish subscription behavior across all callers. Neither historical Telegram sends nor human acknowledgements were measured.

## History and reproduction

Run from the homelab root with read-only Socrat access:

```sh
python3 scripts/alert_audit.py
python3 scripts/alert_audit.py --days 30
python3 scripts/alert_audit.py --days 30 --thanos
python3 scripts/alert_node_preview.py
```

The daily queries end at the last full UTC hour. Use the same ending hour for comparisons. The Thanos query requests raw resolution, deduplication and no partial responses. `unknown` means a failed or warned query, null means no samples. Watchdog counts are a coverage indicator only. Five-minute firing series samples measure occupancy, not unique episodes; short events may be missed. Hourly webhook counter increases are extrapolated across instances, not counts of Telegram messages. Never add local and Thanos results together.

[Thirty-day coverage](history-coverage.csv): local firing series were present in two daily windows. Thanos returned firing data for 11 windows, no series for ten and unknown results for nine. Only six Thanos windows had both firing data and 288 Watchdog points. The largest observed peak was 189 firing series in the window ending December 28 at 11:00 UTC, with an estimated 2,861 webhook counter increase but unknown Watchdog and failure coverage. This is not a complete monthly maximum. In the CSV, `absent` denotes an empty result.

For the day ending 2027-01-01 11:00 UTC local Watchdog had 288/288 points. Peak firing series were 108. Pod readiness contributed 10,782 series samples, failed jobs 2,477 and RabbitMQ delivery 2,304. Estimated webhook notification counter increase was 301.4 with 2.0 failed. A separate raw 24h check found 12 critical alert series across ten names including RabbitMQ, LMS, Alertmanager, Redis and PostgreSQL despite none firing at inspection. Review those cases before reducing urgency. No claim about true positive rates is possible yet.

## Shadow boundary

`services/spi/backend/incident_shadow.py` is an offline library, not a sender. The snapshot command estimates current placement candidates and label-only priorities. For the 86-active snapshot it returned 82 P2, two P3 and two Info. It has no impact input in this mode. This is **not** proof that zero pages are warranted. The replay functions require verified facts, complete episode assessments, immutable episode IDs and ordered per-recipient intents; they never authorize publication. The application allowlist is intentionally empty pending review.

Before enabling any path, verify live workflow and direct publishers, actual receipt coverage, historical bindings, deadlines and user impact. Obtain review of the application catalog, implement transactional persistence and exclusive sender fencing, run the isolated shadow comparison for 14 days and require opt-in before a pilot. Keep paused lanes paused. This audit does not start the observation clock.

## SPI observation rollout

The optional Helm value `incidentShadow: true` sets `SPI_INCIDENT_SHADOW=true` on a compatible worker. It defaults off. Do not turn it on against an older image. Require a verified build digest, an isolated database test and a recoverable PostgreSQL backup before enabling. Never change bot transport, dispatch mode or subscriber settings with this switch.

The intake transaction projects accepted normalized events into separate `shadow_*` tables. A savepoint isolates projection failures; failed batches create a gap marker, never an alert delivery job. Original admission, analysis and delivery are unchanged. Urgent decisions create simulated opens only. Replayed events update member freshness, not intent count. Resolved-before-firing leaves a terminal member. The last member resolving enters recovery pending; it is **not** positive confirmation of recovery. No historical import is performed. Do not use this ledger as an active-health source or send its contents to Telegram.

Use the existing operator login → Incident review → Load observations. The same-origin POST `/api/incidents` accepts `{ "offset": 0 }` in pages of ten under existing SSO, CSRF and queue-token controls. Results contain bounded status metadata, not Alertmanager payloads. Metrics: `socrat_spi_shadow_incidents` by state and priority, `socrat_spi_shadow_candidate_opens` and `socrat_spi_shadow_failed_batches`. These are ledger gauges, not recipient counts. A gap requires investigation and a fresh observation window. Roll back by disabling the switch without removing the tables or replaying webhooks.

This observation version does not collect historical Kubernetes UID bindings or user-impact evidence; only the offline replay accepts those facts. The HTTP snapshot and incoming SPI groups may differ. The app allowlist is empty. The mandatory comparison period starts only after all observation inputs are verified, not at merge or deployment. The external bot's private summary is a delivered-card view, not a bypass around this boundary.

### Shadow recovery and reconciliation

`services/spi/backend/incident_recovery.py` provides an **in-process shadow check**, not a webhook, operator mutation or sender. There is no live telemetry adapter or scheduler in this change. Without independently approved readers, recoveries stay pending. Enabling observation alone does not start verification.

- `reconcile(store, probe=…, readiness=…)` checks up to 50 recovering incidents, unchecked first, then least recently checked. It returns the number closed. A disabled shadow store does nothing. Callers must supply two separately trusted, time-bounded readers: an independent probe and authoritative readiness. Each must authenticate its own origin, verify coverage of the entire `Target(incident_id, revision)` and use the original sample time in UTC epoch seconds. A source name is not proof of trust. Never adapt incoming labels, annotations, Alertmanager absence, mirrors of the same evaluator or user submissions into positive readings. Return `None` or `unknown` for any missing, partial, ambiguous or unsupported assessment.
- Both readers must report fresh `healthy` samples after the **last** member resolves. Both sample streams must reach 300 seconds beyond the first successful check. No sample or check gap may exceed 60 seconds. A cached result cannot advance that witness's clock. A firing, unknown, unseen, expired, mistargeted, stale or future reading, or a failed projection, requires a new window. Schedule sufficient checks for every page well inside the one-minute bound in an isolated trial.
- Collection runs outside the writer transaction. The intake lock fences verification against concurrent intake and duplicate checks. A new member in the same scope reopens the incident and discards verification progress; terminal episode replays remain terminal. A verified close increments the revision and records one `resolve` decision. It creates no job, intent, card or delivery. Progress survives restarts; elapsed time alone cannot close anything.

Use the existing metrics endpoint with the `socrat_spi_shadow_` prefix. These are aggregate gauges, not health assertions:

| Gauge | Action |
| --- | --- |
| `unseen_members`, `expired_members`, `oldest_active_seconds` | Check routing, evaluator freshness and missed resolved receipts. Unseen means no repeat for more than 12 hours plus one five-minute group interval. Expired means a supplied firing `endsAt` has passed. Counts can overlap. Neither changes membership. The age is since the oldest active member's last receipt. |
| `recovery{status}`, `oldest_recovering_seconds` | `pending` has no check; `verifying` awaits continuous positives. Investigate `stale` checks or samples, `unknown` coverage, `unseen` or `expired` evidence and `firing` contradictions against both independent sources. Age starts at the last member's resolution, not the most recent check. |
| `incidents{state="resolved",priority}`, `failed_batches` | Compare verified closures by priority with the private ledger. Investigate any increase in missed batches before trusting comparison results. Never repair counts with synthetic webhook replays. |

Run `python -m pytest services/spi/tests/backend/test_incident_ledger.py` from the repository root for isolated fixtures. Do not use live incidents as test inputs.
