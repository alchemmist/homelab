# SPI in homelab

Edit `backend/` (worker, storage, broker) and `frontend/` (web UI and Python web server). `integrations/`, `build/`, `tests/` and `scripts/` accompany the same release. Initial import matches production source `d91f72f269030d620c2cc2b21a546cb017da01ce`. Build from the homelab root with `docker build --target release services/spi`.

`tokenizer/` builds an offline smoke test for the same counter used by the backend, not a second service image.

## Production release ownership

`services/spi` in homelab owns the application. Pushes to `main` run
`.github/workflows/spi-release.yml`: native image tests and PostgreSQL queue
contracts precede publication. A successful build alone does not promote an
image. Update both SPI values files with the verified immutable digest and
verify the worker and queue UI image IDs after Argo reconciliation.

First verified production promotion: homelab build `3fe608fb9`, release run
`48764996026`, GitOps promotion `fac45cf2f`, HTTPS adapter fix `30bdf4839`.
Both roles were Ready on digest
`sha256:88357b7a74bb5075f906029e37264e4d90bd35f3e790569a079febf28dc35281`.
The previous image remains a rollback reference in Harbor; it does not require
a standalone source checkout. The retired standalone publisher is disabled.
The historical PR #1 graph proposal is preserved for reference, not adopted
as a second CI graph. Historical source and CI links below are not deploy inputs.

## Historical upstream notes

# SPI triage service

The complete SPI incident-triage application: **durable backend + English
operator frontend**, one repository, one versioned image and one Argo CD owner.
This is not a frontend-only wrapper or a submodule pointing back to homelab.
Public source does **not** make incident data, queue APIs or evidence public.

## Application code

For Job diagnostics see [attempt identity and evidence gaps](docs/job-evidence.md).

* `backend/`: PostgreSQL job ledger (SQLite fallback) and checkpoints; owner/fence/deadline handling;
  Match/Collect/Analyze/Publish; model/token admission and offline tokenizer;
  read-only evidence collection; immutable private S3 publication; GitHub intent
  reconciliation and scoped broker; Telegram receipt/link delivery; queue admin.
* `frontend/`: native HTML5, monospace CSS, plain JS and a standard-library BFF.
  Labels, errors, confirmations and dates are English. Original alert data is not
  rewritten or model-translated. Existing owner/platform-operator SSO only.
* `tests/backend/`, `tests/test_*.py`: complete extracted backend suite plus UI
  and authentication/language regressions; temporary local databases and mocks.
* `integrations/n8n/`: existing authenticated webhook/workflow contracts and
  custom nodes. n8n is an external orchestrator, not a second queue or database.
* `integrations/evidence/`: reader/download contract snapshots for offline tests;
  the existing RustFS/SSO infrastructure remains external and is not redeployed.
* `build/`: immutable upstream tokenizer/wheel pins and license provenance.
  Downloads happen at **image build time only**; no model weights or runtime
  downloads. Broker dependencies are wheel/hash locked too.

## One image, isolated runtime roles

The release image contains `/app` (backend), `/ui` (frontend), the pinned native
counter and broker dependencies. Existing isolated roles select an entrypoint:

| Role | Command | State / credentials |
| --- | --- | --- |
| Worker/API | `python -B /app/service.py` | PostgreSQL and private `/data/graphs` checkpoints in production; existing worker/evidence credentials |
| Web | `python -B /ui/queue_web.py` | No PVC, worker/model/GitHub/S3 secrets or service-account token; dedicated queue-control token only |
| Token broker | `python -B /app/spi/github_broker.py` | Existing scoped App identity, one-hour repository token and exact Secret-patch RBAC |

These are roles of **one service/release**, not independent frontend/backend
repositories or unrelated image versions. Keeping existing Kubernetes identities
and credential isolation avoids creating a second consumer or exposing privileged
backend credentials in the browser/web container.

## Preserved behavior

Existing jobs, immutable evidence, checkpoints, delivery receipts and finite
failure charges are retained. Cancellation is an audited expected-version CAS
for eligible pending jobs only; no active/Wait/terminal resurrection, force retry,
physical deletion or issue closure. Browser cookies go only to the fixed trusted
TLS auth endpoint, never the worker API. Caller identity headers cannot authorize.
Existing n8n workflow/node/credential IDs and same-execution Wait remain unchanged.
Do not switch storage or recreate the PVC during packaging.

### Socrat Bot commands (staged)

[Cutover and rollback](../../docs/applications/spi/spi-incident-triage.md#bot-spi-card-commands-staged) are independent of alert dispatch. `botTransport: legacy` preserves the deployed HTTP image and old init patch. For this **new** image select `botTransport: http` and `publicBotApi: true` on first promotion; use its native HTTPS bearer client, not the legacy hash-gated patch. Do not select `amqp` until the responder, producer Secret, result handling and recovery have been accepted in isolation. No n8n change or second service is required.

`bot_commands.py` uses the SPI writer lock to stage `listCards` and `addCardLink` from durable publications and callbacks and to apply replies to the same receipt/link tables. `bot_transport.py` uses the existing pinned Pika 1.3.2 and ten-second polling-loop deadline, but a separate TLS connection, credential and vhost. The worker reloads one Kubernetes `..data` generation for each bounded poll. A failed poll backs off 30–39 seconds. The API, n8n ticket lane and model budget do not depend on a bot connection. Run `python scripts/test_all.py` to exercise the fake-wire restart, expiry and rollback cases. Native image testing, PostgreSQL and staging with real broker ACLs remain release gates.

### RabbitMQ alert dispatch (opt-in)

The chart defaults to database-only dispatch. The production catalog requests RabbitMQ Common. `rabbitDispatchEnabled` requires an image containing the AMQP adapter, PostgreSQL, the durable v1 workflow and a boolean `dispatchEnabled` in `automation`. It projects only the dedicated user, password and CA into the worker and allows AMQPS to Common. It does not configure n8n as an AMQP client or touch n8n's own execution queue.

The PostgreSQL ledger retains pending jobs, timing, priority, retries and audit history. Its singleton `dispatch` row doubles as a transactional outbox for the one runnable slot. Each reservation commits a random generation and event digest before publishing those two fields to `events` / `work`. No alert content or credentials enter messages. The dispatcher wakes n8n only after mandatory persistent publish confirmation. A timeout, including an ambiguous confirmation, leaves the reservation for the existing 30–300 second backoff and a new generation. Older deliveries are stale. A bounded cleanup before each publication frees capacity even under reject-publish pressure, verifying the reservation before settling stale work. A webhook response alone never settles work.

Each broker handoff has a ten-second AMQP budget, including connection setup, confirmations, pulls, settlement and close. Pre-publish cleanup and publication share that budget. The adapter uses the pinned Pika 1.3.2 polling loop, not deferred blocking-client callbacks. Re-run stalled confirm, get and close tests before changing Pika. This timer does not interrupt a database transaction; after an owner commits, settlement failure must still return its receipt to n8n.

A fresh `/claim` pulls from `work` without auto-ack. It rechecks generation and eligible job under the writer lock. A different eligible job cannot be substituted. A committed workflow owner takes responsibility for retries and stage completion before the broker ACK. Previously committed execution IDs replay without needing RabbitMQ. Stale generations are acknowledged, malformed tickets go to `dead`, and a competing replay releases its unclaimed delivery. Each callback checks at most 16 deliveries. The SPI UI, not the RabbitMQ ready count, shows the entire scheduled backlog. Business failures remain in the SPI ledger; `dead` is not a copy of every failed job.

Apply the [cutover checks](../../docs/applications/spi/spi-incident-triage.md#rabbitmq-common-migration) before promoting the catalog. This transport does not migrate graph files, remove the PVC, enable parallel processing or change the workflow. To pause new reservations for rollback, keep `rabbitDispatchEnabled: true` and set `dispatchEnabled: false` through a reviewed release. Confirm `socrat_spi_dispatch_enabled` is zero and keep broker access for in-flight ticket-aware claims. Reconcile outstanding generations, queue counts and workflow owners before disabling RabbitMQ mode; retained messages must not be replayed manually.
Actual model quota remains30000TPM/3RPM/parallel1; no inference probes in tests.

## Checks and build

See [offline incident replay](docs/episode-replay.md) for historical attribution and the experimental admission policy.

```sh
python3 scripts/test_all.py
node --check frontend/app.js
docker build --platform linux/amd64 --target test -t spi-triage:test .
docker run --rm --network none --read-only --cpus 1 --memory 384m \
  --memory-swap 384m --pids-limit 256 --tmpfs /tmp:rw,size=64m \
  -e SPI_REQUIRE_NATIVE_TESTS=true spi-triage:test
docker build --platform linux/amd64 --target release -t spi-triage:local .
```

Host-only discovery may skip the three optional native-runtime tests. The image
run requires **zero skips**, verifies the pinned native assets/library and has no
external network or production credentials. Production image has no Node/test
runner, no automatic credentials, and a non-root default user. Kubernetes keeps
existing role-specific uid/security contexts and resource limits.

## Single Socrat release

`.github/workflows/ci.yml`: backend + frontend tests and native constrained image
checks, then one protected `publish-and-deploy` job:

**full commit SHA → Harbor `homelab/spi-triage` → build output digest →
`alchemmist/deploy-to-socrat@v1` (`app: spi-triage`) → homelab image-only commit →
existing Argo `spi-triage`.** No frontend-specific publisher/Application.

Cluster chart, public configuration and secret *references* stay in homelab:
`charts/spi-triage`, `deploy/spi-triage/values.yaml`,
`deploy/argocd/apps/spi-triage.yaml`. No Argo token, direct sync, Helm upgrade or
Kubernetes image override is used by CI. CI credentials use existing scoped
Harbor robot secrets and the documented release deploy key, never human SSH keys.

### Stateful release gate

Production environment `spi-triage-production` requires owner approval. Before
approving a backend replacement, prevent new SPI claims using the existing native
workflow control, let the current execution/Wait and paid calls finish naturally,
and verify zero logical owners/processing/inflight/paid calls. Intake remains
durable and unrelated automations stay active. Approval alone is not evidence
of idle state. After exact-digest Argo reconciliation, restore the same workflow.
No forced termination, lease/budget reset or terminal retry is authorized.
This gate protects in-progress work; it does **not** reinstate a backup requirement.
The owner explicitly said backups are not a prerequisite for this extraction.

### Migration state and activation

Full-service image activation completed on2026-11-09 after natural drain and
verified idle checkpoint. `PUBLISH_ENABLED=true`; canonical Harbor publication
succeeded using existing credentials and bounded isolated BuildKit TLS
compatibility. The initial release used source `b70462d` at immutable
digest `sha256:eb830c98ccd6d19ef8535fcb5be003d783cb4aeb98d18fe64e66c1f51a37f64a`.
Worker/frontend/broker no longer mount legacy source ConfigMaps. Graph gateway
and both consumers are enabled; native private2-PNG storage/Reader integrity
and natural Telegram photo receipts passed. Original workflow is active again
with additive `GRAPH_CAPTURE_DEFERRED`, historical state retained. See
`docs/alert-graphs.md` for proof and the explicit positive browser-SSO test limit.

The worker, frontend and broker always share a release image. Roll back only to a
reviewed compatible image by restoring its full source tag and immutable digest
in both values files. Verify pull access in both namespaces, schema compatibility,
queue drain and retained private artifacts before a reviewed GitOps promotion.
Never recreate queue identities, replay work or reset spent allowances.

The mistakenly bootstrapped `spi-queue-ui` Application was empty/disabled; its
source is retired, not adopted as a separate service. The former repository URL
redirects to this renamed full-service repository; release secrets/history stay
with the same GitHub repository identity.

### Standalone queue frontend / native OIDC (prepared, not deployed)

The queue is being moved off the RustFS hostname to
`https://spi.socrat.alchemmist.xyz/queue/`, with native confidential Authentik
OIDC in the BFF, not a proxy-auth facade. Source, native tests and the matching
homelab deployment/identity configuration are prepared. Live activation still
requires restored trusted operator access, runtime client Secret and protected
naturally drained shared-image release. See [queue OIDC](docs/queue-oidc.md) for
protocol, role/session limits and the honest runtime acceptance status.

### Homelab publisher cutover

Every push to `main` triggers `spi-release.yml`. After native and PostgreSQL tests pass,
the publisher pushes the commit-tagged image without a manual release approval. A manual
dispatch on `main` can retry a release. Restrict `spi-triage-production` to `main` and
provide scoped Harbor publisher credentials (`HARBOR_USERNAME`, `HARBOR_PASSWORD`).
Do not reuse pull secrets.
Use the digest in the successful publish job summary in a reviewed GitOps PR;
never dispatch a stateful replacement directly from the image build. Verify the
worker and UI image IDs after idle-gated promotion. Roll back through the same GitOps values, not the standalone publisher.
