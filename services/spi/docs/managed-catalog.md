# Managed SPI workstreams

## Contract

There are at most20 managed open SPI issues. **Automation creates zero issues**:
every production GitHub client rejects POST /issues, including alternate slash /
query spellings, before transport. This is stronger than a count-then-create cap
(which cannot be atomic against independent human GitHub writes). Humans must
free a slot before opening/promoting another SPI and update the reviewed registry.
The application does not police or silently close unrelated human-created issues.

`backend/managed_catalog.json` binds20 distinct anchors and historical source
aliases. Each anchor must be open, must be a non-PR SPI in the existing repository,
and must carry its exact `socrat-spi-catalog:v1:<topic>` marker. Missing/closed/
wrong targets fail closed; they never authorize creating a replacement issue.

## Bounded fast path

Managed Match makes no model call, no full issue snapshot and no comment-history
read. Stable service/workload identities select a fixed investigation topic;
changing a pod hash, alert expression or observed root-cause uncertainty does not
create another tracking issue. Unknown/critical unmatched events enter review#17.
Availability signals use#50, but a report assessed high/critical promotes to#17
without a second paid analysis. A topic is NOT a declaration of common cause.
The model may retain issue_number=0 in its independent report; publication routes
that report to the configured topic with an explicit organizational-routing banner.

Collect, evidence citation validation, diagnostic logs/traces/metric samples,
immutable S3 verification and SSO graph/evidence links remain intact. Analysis
still has its original request/token/repair/owner budgets. Publication is an
idempotency-marked comment, never a new issue. Comment churn does not invalidate a
paid report or trigger a catalog-wide snapshot rewind. An ambiguous POST retains
its original write intent and reconciliation rules; it is never blindly repeated.
Normal work therefore does not become more expensive as topic comment history grows.
This removes catalog-size latency; provider contention can still delay analysis.

## History and migration

Migration consolidates152 source reports into20 open topics,132 standalone
closures. Closures use not_planned plus an explicit consolidated comment, NOT a
claim of remediation. Each target lists its sources; each source points back.
Original source bodies/comments/graph URLs/S3 objects remain unchanged. Anchor
bodies preserve their original reports verbatim under a new index. Different
symptoms and unknown causes remain separate subcases within a workstream.
Old completed/cancelled/dead jobs and evidence ledgers are not migrated or reset.
Recovery events can follow historical source aliases without rewriting old jobs.
Existing ambiguous publication intents always reconcile their original target first.

Do not change the GitHub catalog underneath an active legacy snapshot. Pause only
new SPI intake, allow the current native execution (including persisted Waits)
to finish, and verify WAL-aware job/owner/paid state plus native pending readback.
Queued admissions remain durable; an empty queue is not required. Only then
consolidate, publish an immutable full-service image and use the existing explicit
SPI workflow_dispatch -> deploy-to-socrat@v1 -> image-only GitOps -> existing Argo
owner. Ordinary push never deploys the stateful worker. Restore the original
workflow activity after healthy runtime/registry verification. No manual test
execution, historical replay, terminal retry, quota reset or alert muting is used.

## Open topics

- #6 Registry bootstrap and external image availability
- #9 Telemetry, collector reliability and monitoring blind spots
- #12 SPI processing, ownership, queue and publication reliability
- #16 Node CPU and I/O resource contention
- #17 Unclassified incidents and high-impact promotion queue
- #18 Cluster memory capacity and overcommitment
- #19 Alert delivery and notification transport
- #21 LMS availability and authentication failures
- #25 Harbor jobservice and registry runtime reliability
- #42 Prometheus availability and TSDB integrity
- #50 Availability checks and rollout readiness investigations
- #51 Calendar session and announcement reliability
- #56 n8n memory and execution runtime stability
- #72 Uptime Kuma application and database reliability
- #79 NetBird, STUN and VPN transport reliability
- #112 Storage provisioner and RustFS access reliability
- #135 Cluster node reachability and readiness
- #146 Image proxy upstream network and IPv6 failures
- #174 Cluster observer membership reconciliation
- #176 Kubernetes aggregated Metrics API availability

## Capacity and controlled rotation (#959)

Treat 2,500 comments as a **local safety ceiling**, not evidence that every
HTTP 403 is a capacity failure. Check all registered targets, not just review.
Run the independent [capacity check](../../../scripts/spi_anchor_capacity.py)
from the repository root using an authorized `gh` session. It makes one fixed
GraphQL read of the registered issues on github.com. No comment bodies, SPI
worker, database, write token from the worker or model are needed. Issue titles
and bodies are checked in memory; do not enable HTTP debugging or print raw
responses. Run only from a reviewed checkout matching the deployed catalog.

```bash
PYTHONPATH=services/spi/backend python3 scripts/spi_anchor_capacity.py
```

Capture JSON and the exit status separately. `observed_at` is the probe clock,
not the last successful publication. Status 0 means all targets below 2,000;
1 means at least one requires rotation planning; 2 means blocked or unknown
(including full, locked, closed, missing, wrong marker or API failure). The worst
status wins. `coverage` is `unavailable` for a failed read or unusable envelope,
`partial` if any target fails validation, and `complete` for validated rows
(including locked or full anchors). Complete does not mean writable.
An empty list, non-JSON output, missing run, stale timestamp or
fewer than 20 rows is a coverage failure, never an empty catalog. A positive
remaining count on a locked target does not make it writable. Escalate via an
independent operator channel, not the affected anchor. Plan earlier if recent
traffic leaves less time than a reviewed cutover. No automatic rotation.

This preflight is not a continuous monitor or a write permission test. Compare
worker `queue_health`, `stage_failed` and `publication_ok` timestamps with the
last accepted marker. Check broker permissions and throttling separately. Never
copy evidence or credential-bearing error bodies into an issue.

1. Record a private reconciliation ledger by event marker, original target,
   stage, intent and outcome. Separate never attempted, definitive rejection,
   ambiguous, primary confirmed and complete. Stop if any rows are unaccounted
   for. Do not retry dead jobs as a batch.
2. Before changing the catalog, drain or fence old writers under an approved
   maintenance plan. Preserve intake, receipts and the database. A config
   change does not fence another running process. Confirm a free slot first:
   **do not create a 21st anchor**. If archival approval is pending, leave the
   old issue open and escalate the blocked route out of band.
3. After human approval, validate the successor title and exact topic marker.
   Require one `socrat-spi-catalog:` occurrence in the raw body and the exact
   declaration on its own line (LF or CRLF). A substring check alone is not
   sufficient. Inspect the rendered context separately: a standalone line in
   a fenced example is not proof of ownership.
   Change `issue` in the same topic and retain both numbers in `members`.
   Review the registry, fixture expectations and image together. Never deploy
   a guessed issue number. Confirm all 20 targets and the active revision.
4. Without a write intent, the next stage refreshes the destination using
   same-topic aliases, including pending resolutions, without rewriting match
   evidence or the paid report. With an intent, reconcile the original marker
   on the **original** issue, even after closure. An absent marker on an
   ambiguous write requires review; never send a second POST to the successor.
5. Verify the first natural publication and late recovery, reconcile all ledger
   rows and monitor age and errors. A route change does not requeue dead jobs.
   On mismatched markers, unexpected writes or rising backlog, fence publication
   again. Roll back only to a validated writable target retaining both aliases;
   otherwise hold the route for review. Never roll back the database or erase
   evidence to make counters match.

## Attribute managed primary requests after promotion

Verify the running worker digest contains this instrumentation before using it.
The worker resolves the **actual POST target** just before dispatch against the current catalog's
20 allowed topic names. A probe promoted to review emits `review`, not
`probes`. No issue number, marker, job ID, response body or workflow execution
ID is added to these two records.

- `primary_post_failed` records a handled primary request failure, with
  `HTTP_4xx` or `HTTP_5xx` as the exact three-digit code, otherwise
  `OTHER_FAILURE`. `HTTP_403` alone cannot distinguish policy, permission,
  throttling or target rejection. Inspect authorized metadata separately.
- `primary_post_returned` means the request returned before artifact and
  delivery bookkeeping. It is not `publication_ok`, a durable receipt or proof
  of subscriber delivery. A lost response can hide an accepted write.

If the numeric POST target no longer has a current mapping, the event omits
`topic`. Count these separately as unattributed attempts; do not relabel them
using a replacement anchor or the original workflow topic.

Group records by event, topic and code in a fixed window. Compare counts with
queue age, dead jobs and catalog capacity. Count attempts, not distinct jobs;
never add these failures to `stage_failed` as separate incidents. Catalog
preflight reads, intent reconciliation and artifact uploads are not primary
POSTs. No primary records may mean no traffic, earlier failure, unavailable
logs or an old worker. Never infer a green route from silence. Reconcile
ambiguous writes on the original issue even if today's topic maps elsewhere.

## Offline transition check

Before promotion, compare the policy from the verified deployed revision with
its proposed replacement and a **separately reviewed** JSON plan. Key the plan
by changed topic only; each value must contain exactly `from` (current issue)
and `to` (verified replacement), both positive integer issue numbers. Never
infer the plan from the proposed diff. Keep all inputs private.

```bash
PYTHONPATH=services/spi/backend python3 scripts/spi_catalog_transition.py \
  "$DEPLOYED_POLICY" "$CANDIDATE_POLICY" "$REVIEWED_PLAN"
```

Require exit 0 and the expected changed-topic count. A structural match allows
only planned target changes and appending each new number to its own members.
On rollback, reverse the plan against the actual deployed policy and retain
**both** aliases; a plain revert can strand pending recoveries. A historical
alias is not necessarily writable. Never revert to a full or closed anchor.

This offline comparison cannot verify issue identity, available slots, live
metadata, writer fencing, intent reconciliation or approval. Repeat those gates
at cutover. Stop on any drift, invalid input or nonzero exit. The tool does not
write the candidate, create issues, move traffic or retry jobs.

## Offline reconciliation before rollover

Use [publication_audit.py](../scripts/publication_audit.py) locally, never in the
worker. It does not open a database, read credentials, contact GitHub, invoke a
provider, retry or authorize a write. Keep projections and findings private
(0700 directory, 0600 files). A snapshot without a job export verifies only
receipt uniqueness, **not** queue coverage.

1. Record the repository, database generation, deployed digest, catalog
   revision, observation window and authorized snapshot boundaries privately.
   Use an approved consistent read-only projection of `jobs`. Construct
   `project_job(id, state, stage, issue, intent)` per distinct row using the
   original nullable intent **text**, not a JSONB cast or reserialized object
   (either can erase duplicate keys). Keep the result private.
   Only SQL NULL intent maps to `None, False`. Otherwise require a JSON object
   with a positive integer `number` and optional boolean `primary_done` (default
   false). Stop on malformed or duplicate fields or legacy create intents.
   Never export payloads, result bodies, error text, execution IDs or tokens.
2. Include original targets, closed aliases and successors. Independently
   verify full pagination, object identity, repository and the worker's
   `trusted_comment` author check. Require one exact primary marker per primary
   object, not an evidence part, quote or substring. Stop on ambiguous objects.
   Construct `Receipt(key, issue_number, kind, object_id)` using `issue` or
   `comment` and the GitHub object ID, not a page index or issue number as ID.
   For selected primary comment candidates, set `PYTHONPATH=services/spi/backend`
   from the repository root and use `project_comment(raw, original_issue)` from
   `services.spi.scripts.comment_receipt`. Supply the original REST comment
   JSON text and the independently established issue number, never a successor
   substituted for the original. Verify the local `GITHUB_APP_ID` and
   `GITHUB_BOT_USER_ID` settings or defaults match the deployed identity first.
   The helper checks canonical REST URLs, object ID, worker author policy and
   a single standalone primary marker. A fence before the marker requires
   manual inspection even if closed. Any rejection is a hold, not an absent
   receipt. It cannot authenticate the export, interpret arbitrary Markdown,
   verify pagination or cover issue bodies; inspect those independently.
3. Run `audit(jobs, receipts)` from `services.spi.scripts.publication_audit`.
   Compare the returned distinct keys with the union of both input sets and
   the receipt total with the sum of finding receipt counts. Overlapping pages
   and duplicate job IDs invalidate the projection. Refresh both sides after
   concurrent changes. Empty inputs do not establish an empty queue.

| Finding | Interpretation and hold point |
| --- | --- |
| `complete_confirmed` | Complete row plus one matching original primary. Does not verify artifacts, notification or recovery. |
| `primary_pending_artifacts` | Persisted primary completion and matching receipt. Check artifact progress; do not repost the primary. |
| `primary_found_for_intent` | Ambiguous local intent has a unique matching receipt. Preserve original target and review completion. |
| `ambiguous_write`, `missing_confirmation` | No receipt seen. Check coverage and original target, including closed issues. Absence never permits another POST. |
| `no_persisted_intent` | No primary observed. Could be pre-publication or a cleared rejection; distinguish only with independent attempt evidence. |
| `verify_cancellation` | Terminal cancellation without observed primary. Check operator audit and absence of a retained publication; not proof of no write. |
| `verify_no_publication` | Complete with issue zero and no observed primary. Verify the resolved-without-open-issue path separately; never count as confirmed delivery. |
| `multiple_primaries`, `target_conflict`, `unexpected_primary` | Stop and reconcile all objects. Do not select one by recency or alias. |
| `outside_job_snapshot`, `inconsistent_job` | Resolve history coverage or invalid local state before sign-off. |

A dead job can have a published primary. Count job states separately from
findings. No finding mutates the source, clears an intent or permits analysis.
