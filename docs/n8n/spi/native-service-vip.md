# Native SPI DNS failure correction

## Current endpoint and enrollment status

The desired five native workflow URLs use `http://spi-triage.automation.svc.cluster.local:8080` with unchanged paths and credentials. Membership checks still verify the existing Service UID, selector, VIP and port; that identity check does not route calls by IP. Both n8n main pods and the worker completed eight native lookups each and TCP connection checks. An unpaid GET of `/healthz` from the worker returned 200. No stage POST was sent. The native management API read failed during enrollment preflight, so the active workflow was neither changed nor verified. Reconcile only the five URLs via the approved API, preserving execution snapshots, then verify the published definition before claiming live migration.

## Historical IP workaround


18606 returned EAI_AGAIN before connecting to spi-triage.automation.svc.
Read-only probes from the n8n Pod confirmed intermittent CoreDNS timeouts and
5–10s libc lookups. Broader DNS/network recovery is NOT claimed.

The five SPI native POST URLs use the existing Service VIP10.43.194.185:8080.
serviceClusterIP pins the already allocated Service address in the owning chart;
no Pod IP/public edge, DNS monkeypatch, TLS/auth bypass or generic POST retry.
The canonical alchemmist/spi-triage integration worker-service.json records the
Service UID/namespace/selector/port and service_endpoint.py validates identity
before enrollment. Recreated/drifted Service identity needs operator review.

Before/after Helm rendering proves the sole rendered difference is the existing
Service.spec.clusterIP declaration. Every Deployment/Pod template stays identical;
no occupied worker/n8n Pod replacement is required. Native enrollment changes only
five URL parameters through the authenticated API, retaining credentials, graph,
settings, static/pin data and immutable execution snapshots. No historical replay
or paid probe. Later worker image rollout still requires NEW natural drain proof.

Enrollment preflight subsequently reached the n8n main container directly using the existing management key in memory. `/healthz` returned 200, but an authenticated GET to `/api/v1/workflows?limit=1` returned 404 even on loopback. This is not evidence that the five SPI endpoints failed or that the key needs rotation. No mutation, replay, database edit or workflow activation was attempted. Verify the supported management route and its availability on the installed instance before updating the published workflow.

### Why management reads return 404 on the deployed build

On December 9 both main pods returned 404 for the unauthenticated loopback `/api/v1/openapi.yml` route and had the same installed `dist/license.js` hash prefix (`38f75373bd7e95a8`). In this build `isLicensed(_feature)` unconditionally returns true, including for the *negative* `API_DISABLED` feature. `isAPIDisabled()` therefore returns true, `isApiEnabled()` returns false, and `server.js` skips mounting the public API routers. Authentication is not reached. Key rotation, DNS and ingress changes will not mount these routes.

Read-only inspection of the stored workflow definition still found all five HTTP nodes using the VIP. Do not edit the database, patch license checks, or deploy an untested replacement image. Use the existing authenticated editor with its normal publish and rollback controls, or separately qualify a supported image with working management routes and the existing SSO/queue configuration. Verify the published version and observe a naturally triggered run before declaring the migration complete.

The installed `import:workflow` command is not a version-conditional publisher. Even with `--activeState=fromJson` in queue mode, its service removes the active registration, upserts by workflow ID rather than expected revision, and activates after the import transaction. Do not use it as an online compare-and-swap. For acceptance, `services/spi/integrations/n8n/verify_service_dns.py` accepts private `before`, `after` (both including the active version's nodes and connections) and `service` objects on stdin. It reconstructs the five URL substitutions from Git and checks both graphs, credential bindings, settings, pin and static data; it prints only IDs and the change count. It does not publish or replay anything. Independently observe a natural execution after acceptance.

The authenticated editor REST route is not an uninterrupted alternative on the current deployment either. Both main pods load `workflows.draftPublishEnabled=false` (the feature flag is unset). In the installed workflow service, saving an active workflow in this mode removes its active registration before the update and adds it back afterwards. SPI has a custom dispatch webhook: zero running executions at preflight do not prevent an inbound request during that gap. Do not send a speculative PATCH or enable the instance-wide draft/publish feature solely for SPI. Qualify a supported build and publishing path with a disposable webhook and concurrent ingress, keeping production SSO, queue workers, and dispatch untouched; otherwise explicitly plan a maintenance interval with durable upstream buffering and no automatic business replay.

**Isolated draft visibility check (December 9): failed.** A disposable single-process instance of the production image digest used fresh SQLite, a synthetic owner, loopback-only listener, no ServiceAccount token, ingress/egress deny policy, no production workflows or application credentials, and `N8N_ENV_FEAT_WORKFLOWS_DRAFT_PUBLISH_ENABLED=true`. A native GET webhook returned a constant `old` via a Set node. After activation of that baseline, a version-bearing REST PATCH changed the Set value to `new` while a loop sent GETs. Before any activation request for the new version, the post-save webhook already returned `new` (observed totals: two HTTP 200 old, one HTTP 200 new). The check stopped at this failed isolation invariant; explicit new-version activation and rollback were not tested. Fixtures were removed. This is not a queue-mode or custom SPI trigger reproduction, nor evidence of dropped requests. Do not rely on that feature flag alone to stage a production change.

**Queue-mode repetition: failed before publication.** On the same production n8n digest, the fixture ran fresh PostgreSQL 18, Redis 8.2, a main process and a separate queue worker, with the draft/publish flag enabled. All four containers shared only a disposable pod network; services were loopback-bound, there was no production data, service account token, persistent volume, or external route. The baseline GET returned `old`. After a revision-bearing draft save, the test GET returned `new` before any activation of that revision. Across concurrent and assertion requests the client observed two `200 old`, two `200 new`, and one request failure (not proof of event loss); the worker logged five completed jobs. Stop criterion reached; no further publish or rollback was attempted. This reproduces the draft visibility failure for a standard webhook with a real queue worker, not the production custom SPI webhook. The fixture and policy were removed. Do not enable the flag on production as a remedy.

### Dispatch continuity during a triage-only webhook gap

SPI commits the event to `jobs` at intake, before it reserves a wake. The dispatcher sends `{}` to n8n, not the event. A 2xx, timeout or rejection does not acknowledge the reservation. A fresh `/claim` clears it transactionally and leases a runnable job; a missing callback leaves a durable wake deadline with 30-second initial backoff capped at 300 seconds. A reopened synthetic store retained an unclaimed job across a rejected wake and a subsequent accepted wake, then allowed exactly one processing claim. This regression uses SQLite; the running worker has PostgreSQL configured, with the dispatch singleton handled by the adapter. A read-only live observation found zero dispatch rows, queued and processing jobs, and ready/waiting/running owners. This is a point-in-time observation, not a drain lock.

This supports a bounded gap **only for already committed SPI intake**, not arbitrary webhooks, in-flight stage responses or events lost before enqueue. Do not pause all n8n or replay stage POSTs. Before any triage-only cutover, recheck all runnable/deferred states, durable owners and active n8n executions, preserve the current revision, and separately qualify import/publish and rollback with the custom trigger and PostgreSQL queue. On recovery observe a natural claim; do not generate business traffic to clear the reservation.

### Isolated custom-trigger forward and reverse save

A disposable single-main / queue-worker fixture with PostgreSQL 18 and Redis 8.2 ran the pinned production n8n digest, the Git-owned `SocratSpiDispatchWebhook.node.js` on both processes, and the production-mode draft flag (`false`). It used a synthetic local owner and header credential, no production application data, no service-account token, no external listener, and deny-all pod networking. A Git-shaped synthetic workflow contained the real trigger and a Set node only, not SPI stages. A wrong header returned 401. The baseline valid wake returned 202 and its worker execution contained marker A. A native authenticated workflow PATCH supplied the current version ID, copied nodes with one changed marker, and `active: true`. Readback showed a new current and active revision with equal IDs; a second wake returned 202 and its successful execution contained B. Reversing the change with the new expected version produced another active revision; a third 202 execution contained A. The synthetic header token was absent from those three execution payloads. Disposable pod, source ConfigMap and policy were removed.

This proves a **compensating save** at steady-state checkpoints, not atomic rollback to an existing version ID, seamless registration under concurrent input, five live SPI endpoint changes, or authorization through production SSO. There were no wake requests during either PATCH in this run. Keep the durable-intake and drain preconditions and require an independently authorized publishing identity before a production write; never reuse fixture credentials.

### Committed job across a controlled registration gap

An isolated pod combined the deployed SPI image's `Store` and `Dispatcher` with a disposable UTF-8 PostgreSQL database, Redis, the deployed n8n image, a separate queue worker and the custom SPI dispatch trigger. No production application credentials, production DB, model calls or stage requests were used. A fixture adapter sent wakes over loopback and used `Store.claim()` plus a dry-run checkpoint on callback. An active workflow save moved the synthetic webhook path away; one synthetic job was committed while the old path was absent. Its first wake returned 404, leaving it queued with zero claims. A second version-checked save restored the route. Without manually replaying the wake, the dispatcher got 202, the worker called back, and the ledger reached dry_run with one claim. After another 32 seconds there were still only two wakes (404, 202), one claim and one successful n8n execution. The pod, ConfigMap and deny policy were removed. The first fixture attempt had a non-UTF-8 test DB and an unreadable adapter receipt; it was discarded, not counted as successful evidence.

This forced a reproducible outage *between* saves; it did not measure the duration of a natural PATCH gap or prove exactly-once behavior for all races. The fixture used the basic claim method, not the full durable workflow owner and paid stage chain. The production plan still needs a scoped publishing identity, rollback preimage, drain checks, and readback of the active revision.
