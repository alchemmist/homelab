# Native n8n workflow failure notifications

Staged AMQP source: `workflow-failure-alerts.json`; [cutover and rollback](bot-publishers.md). Operator enrollment:
`scripts/n8n/sync_failure_alerts.py` (default read-only plan, explicit `--apply --transport amqp|http --credential-id ID` after the reviewed handler is installed).
This is a native Error Trigger workflow, NOT a Prometheus error-count threshold.
The six current business workflows are enrolled through `settings.errorWorkflow`.
No business graph, credential reference, application static data, execution history
or active state is intentionally changed. Native re-registration can replace a
GitHub trigger subscription ID/signing secret; its event selection and other
node/global state must remain unchanged. Verify a single active replacement hook
and removal of the old one; do not restore obsolete hook secrets. New workflows must also be enrolled; this is not an
instance-wide automatic default. Run the plan/sync after provisioning new ones.

## Delivery and privacy

`Workflow Failed → Prepare Safe Notification → Send Failure Alert` admits only safe metadata to the dedicated `bot-failures` ledger with its own encrypted `X-Publisher-Token` Header Auth reference. It does NOT call the Socrat Alerts webhook, queue SPI analysis, share another publisher's grant or depend on the failing workflow's credentials. The pre-cutover scoped bot HTTP template in `scripts/n8n/rollback/failures.json` uses a separate `Authorization: Bearer …` credential. Never enable both.

The English notification includes workflow name, original execution ID, failed
node if available and a fixed-origin authenticated execution link. It never
forwards raw error.message/stack/context, credentials, headers, node input/output
or caller-provided execution URL. Trigger failures without an execution ID link
to the workflow instead. Normal failures have a stable per-execution fingerprint;
trigger-only events use the handler execution ID. These are notifications, not
continuous incidents: no invented Resolved event or 20-minute recovery window.

Native n8n necessarily hands its private error payload to Error Trigger. The
handler disables success/error/manual execution-body retention and execution
progress saving; that is not a guarantee against transient storage on a crash.
Raw original failure details remain behind the existing n8n SSO, not in Telegram.
The AMQP template retries only idempotent local admission, never an alternate transport. The publisher retries the original immutable bytes until expiry. HTTP rollback does not retry an ambiguous send. Neither path promises exactly-once Telegram delivery.

## Runtime semantics and limits

- Normal automatic production execution errors invoke Error Trigger. Manual test
  executions do not, as implemented by n8n's native lifecycle hooks. Waiting,
  cancellation and a caught/continued error that ends in success are not failed
  executions. Process crashes/total n8n outages may prevent native notification.
- The handler needs no schedule/webhook activation; native error hooks invoke it
  while it is inactive. It has no `errorWorkflow` target. It cannot report its own
  broken transport through that same transport; retain independent service-health
  monitoring. Existing SPI/Grafana alert rules are untouched.
- Settings apply to newly registered/new executions after enrollment. Existing
  in-flight/Wait executions carry saved workflow settings and are not rewritten.
- Active business workflows are updated/published with their IDENTICAL graph/settings
  plus the one error target so cached timer/trigger registrations see it. Inactive
  ones stay inactive. Existing drafts differing from published graphs, competing
  handlers, concurrent changes or unexpected readback drift cause a stop. There
  is no API CAS; immediate pre-write comparison reduces but does not eliminate
  the race. No manual execution, forced retry or deactivate call is used.
- Native API key stays stdin/in memory over approved private SSH and same-instance
  localhost API; no secret-bearing argv/env, auth fallback or database mutation.

## Acceptance

Offline tests exercise safe payload projection, stable IDs, trigger-only failures,
no raw-error/URL forwarding, no recursive/SPI ingress, update guards/idempotence,
preserved active state, only-settings changes and the narrow native GitHub
registration lifecycle exception (no broad static-data drift suppression). Live setting/published-version
readback and the first NATURAL delivery are separate acceptance steps. Do not
manufacture a failed production execution or send a test alert without approval.


## Enrollment receipt — 9 November 2026

Created native handler **`iZn7biFh6321a1w8`** (`Workflow Failure Alerts`), with no
recursive error target. Six native settings read back correctly:

| Workflow | ID | Active state retained |
| --- | --- | --- |
| Yandex Session Maintenance | `BJczDRwqaikJBnyo` | active |
| Calendar → Yandex Station Voice Reminder | `Cdr4tggOc0kVAzx8` | active |
| Wiki OpenAPI | `GQgoxYmgWBRZRgcQ` | active |
| SPI Incident Triage | `J9akzlydrf9XZiID` | **inactive already before this task** |
| Blog Updates | `R1wSeHmw3yPdqKKI` | active |
| Socrat Alerts | `b2TlucyOTiZP9CzN` | active |

Active workflows have their new settings version published. Native GitHub
registration recreated Wiki and Blog subscriptions: old hook absent, replacement
active, exactly one hook for each URL, same event selection. No manual credential
rotation, duplicate hook adoption or application-state restore was performed.
Each write checked that its fresh graph/credentials were unchanged. During this
window a separate change to SPI Route JS was observed relative to the initial
snapshot; it was already present before final resume and was not reverted by this
settings-only task. SPI still has ten nodes, unchanged credentials and remains off.
Do not activate SPI just to test error delivery.

Nine offline regression tests pass. Final enrollment/active-version/credential
readback passed; no synthetic failed execution, test Telegram message, workflow
retry or model call was made. This is configuration acceptance, not a claimed
first natural Telegram delivery or exactly-once guarantee.


## New workflows in source

Use the [offline policy and Quality Graph workflow](workflow-policy.md). CI
checks every discovered template; explicit `--fix` adds a missing target locally.
No CronJob or live n8n mutation is involved in generation.
